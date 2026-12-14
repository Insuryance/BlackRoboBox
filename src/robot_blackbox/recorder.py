"""The BlackBox: an always-on flight recorder for robots.

Typical use::

    from robot_blackbox import BlackBox, Threshold

    bb = BlackBox(robot={"id": "arm-07", "model": "UR10e"}, pre_seconds=20, post_seconds=5)
    bb.add_trigger(Threshold("collision", "/wrench", field="force", reduce="norm", op=">", value=80,
                             category="collision", severity="critical"))
    while running:
        bb.log("/joint_states", {"position": q, "effort": tau})
        bb.log("/wrench", {"force": [fx, fy, fz]})
    bb.close()

``log`` is cheap (a JSON encode and a deque append). Writing to disk happens
on a background thread, so the control loop never blocks on I/O.
"""

from __future__ import annotations

import json
import logging
import math
import queue
import threading
import time
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Union

from .buffer import BufferSet
from .bundle import PendingIncident, new_incident_id, wait_for_reports, write_bundle
from .signing import load_private_key
from .triggers import Trigger, TriggerEvent

log = logging.getLogger("robot_blackbox")

TimeLike = Union[int, float, None]


def _to_ns(t: TimeLike, t_ns: Optional[int] = None) -> int:
    if t_ns is not None:
        return int(t_ns)
    if t is None:
        return time.time_ns()
    if isinstance(t, int) and t > 10**14:  # already nanoseconds
        return t
    return int(float(t) * 1e9)


def _default(o: Any) -> Any:
    # numpy arrays/scalars and other array-likes without importing numpy
    if hasattr(o, "tolist"):
        return o.tolist()
    if hasattr(o, "__dict__"):
        return o.__dict__
    return str(o)


def _encode(data: Any) -> bytes:
    try:
        return json.dumps(data, separators=(",", ":"), allow_nan=False, default=_default).encode()
    except ValueError:  # NaN / inf -> strings, keep the evidence
        return json.dumps(_sanitize(data), separators=(",", ":"), default=_default).encode()


def _sanitize(v: Any) -> Any:
    if isinstance(v, float) and (math.isnan(v) or math.isinf(v)):
        return str(v)
    if isinstance(v, dict):
        return {k: _sanitize(x) for k, x in v.items()}
    if isinstance(v, (list, tuple)):
        return [_sanitize(x) for x in v]
    return v


class BlackBox:
    """Ring-buffer recorder that turns trigger events into incident bundles.

    Args:
        robot: identity of the robot (``id``, ``model``, ``manufacturer``,
            ``software_version``, ``policy_version``, ``site`` ...). Written into
            every incident so bundles from many robots can be compared.
        out_dir: where incident folders are written.
        pre_seconds: how much history before the trigger to keep.
        post_seconds: how long to keep recording after the trigger.
        max_memory_mb: total buffer budget across channels.
        signing_key: path to an Ed25519 private key (``rbb keygen``) or a loaded key.
        background: write bundles on a background thread (default) or inline.
        reports: also render ``report.html`` and ``report.md``. ``True`` renders them in a
            low-priority child process (never competes with your loop); ``"inline"`` renders
            them on the writer thread; ``False`` skips them (``rbb report`` can make them later).
        on_incident: callback ``fn(folder: Path, manifest_path: Path)`` after each write.
        keep_last: delete the oldest bundles beyond this count (``None`` keeps all).
        max_pending: incidents allowed to wait for the writer. Each holds a copy of the
            buffer, so during an incident storm extra incidents are dropped (and counted
            in ``status()`` and the next manifest) instead of exhausting memory.
    """

    def __init__(
        self,
        robot: Optional[Dict[str, Any]] = None,
        out_dir: Union[str, Path] = "incidents",
        pre_seconds: float = 20.0,
        post_seconds: float = 5.0,
        max_memory_mb: float = 256.0,
        signing_key: Any = None,
        background: bool = True,
        reports: Union[bool, str] = True,
        on_incident: Optional[Callable[[Path], None]] = None,
        keep_last: Optional[int] = None,
        compression: str = "zstd",
        auto_tick: bool = True,
        max_pending: int = 4,
    ):
        if pre_seconds < 0 or post_seconds < 0:
            raise ValueError("pre_seconds and post_seconds must be >= 0")
        self.robot = dict(robot or {})
        self.out_dir = Path(out_dir)
        self.pre_ns = int(pre_seconds * 1e9)
        self.post_ns = int(post_seconds * 1e9)
        self.buffers = BufferSet(pre_seconds + post_seconds + 1.0, int(max_memory_mb * 1024 * 1024))
        self.triggers: List[Trigger] = []
        self._by_channel: Dict[str, List[Trigger]] = {}
        self._context: Dict[str, Any] = {}
        self._lock = threading.RLock()
        self._pending: Optional[Dict[str, Any]] = None
        self._last_t_ns: Optional[int] = None
        self._last_wall_ns: Optional[int] = None
        self.reports = reports
        self.compression = compression
        self.on_incident = on_incident
        self.keep_last = keep_last
        self.incidents: List[Path] = []
        self.write_errors = 0
        self.clock_resets = 0
        if isinstance(signing_key, (str, Path)):
            signing_key = load_private_key(Path(signing_key))
        self.signing_key = signing_key

        self._background = background
        self._queue: queue.Queue[Optional[PendingIncident]] = queue.Queue(maxsize=max(1, max_pending))
        self.incidents_dropped = 0
        self._closed = False
        self._writer_thread: Optional[threading.Thread] = None
        self._ticker: Optional[threading.Thread] = None
        self._stop = threading.Event()
        if background:
            self._writer_thread = threading.Thread(target=self._writer_loop, name="rbb-writer", daemon=True)
            self._writer_thread.start()
        if auto_tick:
            self._ticker = threading.Thread(target=self._tick_loop, name="rbb-ticker", daemon=True)
            self._ticker.start()

    # ------------------------------------------------------------ config API

    def add_trigger(self, trigger: Trigger) -> BlackBox:
        with self._lock:
            self.triggers.append(trigger)
            if trigger.channel:
                self._by_channel.setdefault(trigger.channel, []).append(trigger)
        return self

    def set_context(self, **context: Any) -> None:
        """Operating context stored with the next incidents (mode, operator, task, zone ...)."""
        with self._lock:
            self._context.update(context)

    # ------------------------------------------------------------- hot path

    def log(self, channel: str, data: Any, t: TimeLike = None, t_ns: Optional[int] = None) -> Optional[TriggerEvent]:
        """Record one message.

        Pass the robot's timestamp as ``t`` (seconds, float) or ``t_ns`` (integer nanoseconds).
        Default: wall-clock now. (An int ``t`` above 1e14 is also read as nanoseconds.)
        Returns the trigger event if this message fired one.
        """
        t_ns = _to_ns(t, t_ns)
        payload = data if isinstance(data, (bytes, bytearray)) else _encode(data)
        with self._lock:
            if self._closed:
                return None
            self._advance(t_ns)
            # raw bytes (e.g. serialized ROS messages) are stored as opaque "raw" channels, never labelled JSON
            buf = self.buffers.get(channel, "raw" if isinstance(data, (bytes, bytearray)) else "json")
            buf.append((t_ns, bytes(payload)))
            fired = None
            for trig in self._by_channel.get(channel, ()):
                ev = trig.on_message(t_ns, data)
                if ev is not None:
                    self._on_event(ev)
                    fired = fired or ev
            self._maybe_finalize(t_ns)
            return fired

    def trigger(self, name: str = "manual", message: str = "", severity: str = "major",
                category: str = "manual", t: TimeLike = None, t_ns: Optional[int] = None,
                **context: Any) -> TriggerEvent:
        """Fire an incident from code (an exception handler, an operator button, a test).

        Without ``t``/``t_ns`` the time is "now" on the robot's own timebase (the last logged
        time plus elapsed wall time), so sim-time or ROS-time recordings are not mistaken for a
        clock jump.
        """
        t_ns = self._now_ns(t, t_ns)
        ev = TriggerEvent(name=name, type="manual", category=category, severity=severity,
                          t_ns=t_ns, message=message or name, context=context)
        with self._lock:
            self._advance(t_ns)
            self._on_event(ev)
            self._maybe_finalize(t_ns)
        return ev

    def tick(self, t: TimeLike = None, t_ns: Optional[int] = None) -> None:
        """Advance time without a message: checks stale channels and finishes captures."""
        t_ns = self._now_ns(t, t_ns)
        with self._lock:
            self._advance(t_ns)
            self._check_stale(t_ns)
            self._maybe_finalize(t_ns)

    # ------------------------------------------------------------ internals

    def _now_ns(self, t: TimeLike, t_ns: Optional[int]) -> int:
        """An explicit time, else "now" extrapolated on the timebase the robot logs in."""
        if t is not None or t_ns is not None:
            return _to_ns(t, t_ns)
        with self._lock:
            if self._last_t_ns is not None and self._last_wall_ns is not None:
                return self._last_t_ns + (time.monotonic_ns() - self._last_wall_ns)
        return _to_ns(None)

    def _advance(self, t_ns: int) -> None:
        if self._last_t_ns is not None and t_ns < self._last_t_ns - self.buffers.max_seconds * 1e9:
            # the clock jumped far backwards (simulator reset, bag replay restarted, RTC fix):
            # old history would mix with new, so start a fresh buffer
            log.warning("clock jumped back %.1f s; clearing the buffer", (self._last_t_ns - t_ns) / 1e9)
            self.clock_resets += 1
            self.buffers.channels.clear()
            self._pending = None
            self._last_t_ns = None
            for trig in self.triggers:
                trig.reset()
        if self._last_t_ns is None or t_ns >= self._last_t_ns:
            self._last_t_ns = t_ns
            self._last_wall_ns = time.monotonic_ns()

    def _check_stale(self, now_ns: int) -> None:
        for trig in self.triggers:
            buf = self.buffers.channels.get(trig.channel or "")
            ev = trig.on_tick(now_ns, buf.last_t_ns if buf else None)
            if ev is not None:
                self._on_event(ev)

    def _on_event(self, ev: TriggerEvent) -> None:
        log.info("trigger %s fired: %s", ev.name, ev.message)
        if self._pending is None:
            self._pending = {
                "events": [ev],
                "trigger_ns": ev.t_ns,
                "deadline_ns": ev.t_ns + self.post_ns,
                "context": dict(self._context),
            }
        else:
            self._pending["events"].append(ev)

    def _maybe_finalize(self, now_ns: int, force: bool = False) -> None:
        p = self._pending
        if p is None or (not force and now_ns < p["deadline_ns"]):
            return
        self._pending = None
        start = p["trigger_ns"] - self.pre_ns
        end = p["deadline_ns"]
        # Only a fast C-level copy of each buffer happens under the lock; trimming to the
        # window, encoding and hashing all happen on the writer thread.
        raw = self.buffers.raw()
        primary = p["events"][0]
        events = [e.to_dict() for e in sorted(p["events"], key=lambda e: e.t_ns)]
        # keep the primary event first, others in time order
        events.sort(key=lambda e: (e["time_ns"] != primary.t_ns or e["name"] != primary.name, e["time_ns"]))
        inc = PendingIncident(
            incident_id=new_incident_id(primary.t_ns, primary.name),
            events=events,
            window={
                "start_ns": start,
                "end_ns": end,
                "trigger_ns": p["trigger_ns"],
                "pre_seconds": self.pre_ns / 1e9,
                "post_seconds": self.post_ns / 1e9,
            },
            robot=dict(self.robot),
            context=p["context"],
            snapshot=raw,
            encodings={k: b.encoding for k, b in self.buffers.channels.items()},
            dropped={k: b.dropped_messages for k, b in self.buffers.channels.items()},
        )
        inc.recorder_stats = {"incidents_dropped_before": self.incidents_dropped}
        if self._background:
            try:
                self._queue.put_nowait(inc)
            except queue.Full:
                # never block the control loop and never grow memory without bound
                self.incidents_dropped += 1
                log.error("incident %s dropped: writer is %d incidents behind", inc.incident_id, self._queue.qsize())
        else:
            self._write(inc)

    def _write(self, inc: PendingIncident) -> None:
        try:
            folder = write_bundle(inc, self.out_dir, self.signing_key, self.reports, self.compression)
        except Exception:  # never crash the robot because of the recorder
            self.write_errors += 1
            log.exception("failed to write incident %s", inc.incident_id)
            return
        self.incidents.append(folder)
        log.info("incident recorded: %s", folder)
        self._enforce_retention()
        if self.on_incident:
            try:
                self.on_incident(folder)
            except Exception:
                log.exception("on_incident callback failed")

    def _enforce_retention(self) -> None:
        if not self.keep_last:
            return
        import shutil

        from .bundle import find_bundles

        bundles = find_bundles(self.out_dir)
        for old in bundles[: max(0, len(bundles) - self.keep_last)]:
            shutil.rmtree(old, ignore_errors=True)

    def _writer_loop(self) -> None:
        while True:
            inc = self._queue.get()
            if inc is None:
                self._queue.task_done()
                return
            self._write(inc)
            self._queue.task_done()

    def _tick_loop(self) -> None:
        # Maps wall-clock progress onto the robot's clock, so this also works with sim time.
        while not self._stop.wait(0.05):
            with self._lock:
                if self._last_t_ns is None or self._last_wall_ns is None:
                    continue
                now = self._last_t_ns + (time.monotonic_ns() - self._last_wall_ns)
                self._check_stale(now)
                self._maybe_finalize(now)

    # ------------------------------------------------------------- lifecycle

    def flush(self) -> List[Path]:
        """Finish any capture in progress and wait until all bundles are on disk."""
        with self._lock:
            self._maybe_finalize(self._last_t_ns or time.time_ns(), force=True)
        if self._background:
            self._queue.join()
        return list(self.incidents)

    def wait_until_written(self, timeout: Optional[float] = None) -> bool:
        """Block until every queued incident is on disk (captures still in progress are not forced).

        Returns ``False`` if ``timeout`` (seconds) passed first.
        """
        if not self._background:
            return True
        deadline = None if timeout is None else time.monotonic() + timeout
        while self._queue.unfinished_tasks:
            if deadline is not None and time.monotonic() > deadline:
                return False
            time.sleep(0.01)
        return True

    def close(self) -> List[Path]:
        if self._closed:
            return list(self.incidents)
        out = self.flush()
        if self.reports:
            wait_for_reports()
        with self._lock:
            self._closed = True
        self._stop.set()
        if self._background:
            self._queue.put(None)
            if self._writer_thread:
                self._writer_thread.join(timeout=30)
        return out

    def __enter__(self) -> BlackBox:
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        if exc is not None and not isinstance(exc, KeyboardInterrupt):
            self.trigger("unhandled_exception", message=f"{exc_type.__name__}: {exc}",
                         category="fault", severity="major")
        self.close()

    # ------------------------------------------------------------- status

    def status(self) -> Dict[str, Any]:
        with self._lock:
            return {
                "channels": {n: {"messages": len(b), "bytes": b.bytes, "seconds": round(b.span_seconds(), 2)}
                             for n, b in self.buffers.channels.items()},
                "capturing": self._pending is not None,
                "incidents": len(self.incidents),
                "write_errors": self.write_errors,
                "incidents_dropped": self.incidents_dropped,
                "pending_writes": self._queue.qsize(),
                "clock_resets": self.clock_resets,
            }
