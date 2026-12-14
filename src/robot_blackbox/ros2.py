"""ROS 2 recorder node.

Run with ``rbb ros2 --config blackbox.yaml`` (inside a sourced ROS 2 environment).
It subscribes to the configured topics (or every topic), feeds them into a
:class:`~robot_blackbox.BlackBox`, listens for manual triggers on
``/blackbox/trigger`` (``std_msgs/String``) and announces every incident on
``/blackbox/incident`` as JSON.

Works with Humble, Iron, Jazzy and Kilted; needs ``rclpy`` and ``rosidl_runtime_py``.
"""

from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

from .config import blackbox_from_config, load_config

DEFAULT_EXCLUDE = ["/rosout", "/parameter_events", "/blackbox/incident", "/blackbox/trigger"]
HEAVY_TYPES = ("sensor_msgs/msg/Image", "sensor_msgs/msg/PointCloud2", "sensor_msgs/msg/CompressedImage")


def shrink(obj: Any, max_array: int) -> Any:
    """Keep messages small: long arrays (images, point clouds) become a summary."""
    if isinstance(obj, dict):
        return {k: shrink(v, max_array) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        if len(obj) > max_array:
            return {"_truncated_len": len(obj)}
        return [shrink(v, max_array) for v in obj]
    if isinstance(obj, (bytes, bytearray)):
        return {"_bytes_len": len(obj)} if len(obj) > max_array else list(obj)
    return obj


def stamp_ns(msg: Any) -> Optional[int]:
    header = getattr(msg, "header", None)
    st = getattr(header, "stamp", None) if header is not None else None
    if st is None:
        return None
    ns = int(st.sec) * 1_000_000_000 + int(st.nanosec)
    return ns or None


def main(config_path: str) -> int:  # pragma: no cover - needs a ROS 2 install
    try:
        import rclpy
        from rclpy.node import Node
        from rclpy.qos import QoSProfile, ReliabilityPolicy, qos_profile_sensor_data
        from rosidl_runtime_py.convert import message_to_ordereddict
        from rosidl_runtime_py.utilities import get_message
        from std_msgs.msg import String
    except ImportError as e:
        raise SystemExit(f"ROS 2 is not available ({e}). Source your ROS 2 setup.bash first.") from e

    cfg = load_config(config_path)
    rcfg: Dict[str, Any] = cfg.get("ros2", {}) or {}
    wanted: List[Dict[str, Any]] = rcfg.get("topics", []) or []
    record_all = bool(rcfg.get("all_topics", not wanted))
    exclude = set(rcfg.get("exclude", [])) | set(DEFAULT_EXCLUDE)
    include_heavy = bool(rcfg.get("include_images", False))
    max_array = int(rcfg.get("max_array", 256))
    use_header = bool(rcfg.get("use_header_stamp", False))

    rclpy.init()

    class BlackBoxNode(Node):
        def __init__(self) -> None:
            super().__init__(rcfg.get("node_name", "robot_blackbox"))
            self.incident_pub = self.create_publisher(String, rcfg.get("incident_topic", "/blackbox/incident"), 10)
            self.bb = blackbox_from_config(cfg, on_incident=self._announce)
            self.subs: Dict[str, Any] = {}
            self.last_t: Dict[str, int] = {}
            self.specs = {w["topic"]: w for w in wanted}
            self.create_subscription(String, rcfg.get("manual_trigger_topic", "/blackbox/trigger"), self._manual, 10)
            self.create_timer(2.0, self._discover)
            self._discover()
            self.get_logger().info(
                f"robot_blackbox recording {'all topics' if record_all else f'{len(wanted)} topics'}; "
                f"incidents -> {self.bb.out_dir}"
            )

        def _now(self) -> int:
            return self.get_clock().now().nanoseconds or time.time_ns()

        def _announce(self, folder: Path) -> None:
            m = json.loads((folder / "incident.json").read_text(encoding="utf-8"))
            out = String()
            out.data = json.dumps({"incident_id": m["incident_id"], "path": str(folder.resolve()),
                                   "category": m["category"], "severity": m["severity"], "title": m["title"]})
            self.incident_pub.publish(out)
            self.get_logger().warn(f"incident recorded: {folder}")

        def _manual(self, msg: Any) -> None:
            self.bb.trigger(msg.data or "manual", message=f"manual trigger: {msg.data}", t=self._now() / 1e9)

        def _discover(self) -> None:
            for topic, types in self.get_topic_names_and_types():
                if topic in self.subs or topic in exclude or not types:
                    continue
                spec = self.specs.get(topic)
                if spec is None and not record_all:
                    continue
                ttype = (spec or {}).get("type") or types[0]
                if ttype in HEAVY_TYPES and not include_heavy and not spec:
                    continue
                try:
                    cls = get_message(ttype)
                except (AttributeError, ModuleNotFoundError, ValueError) as e:
                    self.get_logger().warn(f"cannot record {topic} ({ttype}): {e}")
                    continue
                qos_name = (spec or {}).get("qos", "sensor")
                qos = qos_profile_sensor_data if qos_name == "sensor" else QoSProfile(
                    depth=50, reliability=ReliabilityPolicy.RELIABLE)
                channel = (spec or {}).get("channel", topic)
                min_dt = int(1e9 / float(spec["max_rate_hz"])) if spec and spec.get("max_rate_hz") else 0
                self.subs[topic] = self.create_subscription(
                    cls, topic, self._make_cb(channel, min_dt), qos)
                self.get_logger().info(f"recording {topic} [{ttype}] as {channel}")

        def _make_cb(self, channel: str, min_dt: int):
            def cb(msg: Any) -> None:
                t = (stamp_ns(msg) if use_header else None) or self._now()
                if min_dt and t - self.last_t.get(channel, 0) < min_dt:
                    return
                self.last_t[channel] = t
                data = shrink(message_to_ordereddict(msg), max_array)
                self.bb.log(channel, data, t=t / 1e9)
            return cb

    try:  # Humble+: Ctrl-C shuts the context down and spin() raises this instead of KeyboardInterrupt
        from rclpy.executors import ExternalShutdownException
    except ImportError:  # pragma: no cover - very old rclpy
        ExternalShutdownException = KeyboardInterrupt  # type: ignore[misc,assignment]  # noqa: N806

    node = BlackBoxNode()
    try:
        rclpy.spin(node)
    except (KeyboardInterrupt, ExternalShutdownException):
        node.get_logger().info("shutting down; finishing any capture in progress")
    finally:
        written = node.bb.close()  # finishes an open capture, waits for the writer and reports
        print(f"robot_blackbox: {len(written)} incident(s) recorded this session", flush=True)
        node.destroy_node()
        if rclpy.ok():
            rclpy.shutdown()
    return 0
