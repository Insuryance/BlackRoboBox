import json
import shutil
from pathlib import Path

import pytest

from robot_blackbox import BlackBox, Custom, Delta, Equals, Stale, Threshold, blackbox_from_config
from robot_blackbox.buffer import ChannelBuffer
from robot_blackbox.buffer import make_record as Record
from robot_blackbox.bundle import find_bundles, iter_messages, load_manifest
from robot_blackbox.cli import main as cli
from robot_blackbox.signing import generate_keypair, verify_signature
from robot_blackbox.triggers import get_field

T0 = 1_760_000_000.0  # seconds


def make_bb(tmp_path, **kw):
    kw.setdefault("background", False)
    kw.setdefault("auto_tick", False)
    kw.setdefault("pre_seconds", 2)
    kw.setdefault("post_seconds", 1)
    return BlackBox(robot={"id": "r1", "model": "test"}, out_dir=tmp_path / "inc", **kw)


def run_collision(bb, n=500, hz=100, spike_at=300):
    for i in range(n):
        t = T0 + i / hz
        f = 200.0 if i == spike_at else 1.0
        bb.log("/wrench", {"force": [f, 0.0, 0.0]}, t=t)
        bb.log("/joints", {"effort": [i * 0.01, 2.0]}, t=t)
    return bb.close()


# ------------------------------------------------------------------ buffer


def test_ring_buffer_evicts_by_time():
    buf = ChannelBuffer("c", max_seconds=1.0, max_bytes=10**9)
    for i in range(1000):
        buf.append(Record(int(i * 1e7), b"x"))  # 100 Hz for 10 s
    # whole segments are evicted: at most a quarter window of extra history
    assert 1.0 <= buf.span_seconds() <= 1.26
    assert len(buf.snapshot(int(9e9), int(10e9))) == 100


def test_slow_channel_ages_out():
    buf = ChannelBuffer("c", max_seconds=10.0, max_bytes=10**9)
    for i in range(600):
        buf.append(Record(int(i * 1e9), b"x"))  # 1 Hz for 10 minutes
    assert buf.span_seconds() <= 12.6


def test_ring_buffer_evicts_by_memory():
    buf = ChannelBuffer("c", max_seconds=100, max_bytes=1000)
    for i in range(100):
        buf.append(Record(i, b"x" * 100))
    assert buf.bytes <= 1000
    assert buf.dropped_messages > 0


def test_out_of_order_messages_are_sorted():
    buf = ChannelBuffer("c", max_seconds=100, max_bytes=10**9)
    for t in (1, 3, 2, 5, 4):
        buf.append(Record(t, b"x"))
    assert [r[0] for r in buf] == [1, 2, 3, 4, 5]


# ------------------------------------------------------------------ triggers


def test_get_field_paths():
    d = {"a": {"b": [1, {"c": 7}]}}
    assert get_field(d, "a.b[1].c") == 7
    assert get_field(d, "a.b[0]") == 1


def test_threshold_norm_and_cooldown():
    trig = Threshold("hit", "/w", field="force", reduce="norm", op=">", value=10, cooldown=1.0)
    assert trig.on_message(0, {"force": [3, 4, 0]}) is None
    ev = trig.on_message(1, {"force": [30, 40, 0]})
    assert ev and ev.value == 50
    assert trig.on_message(2, {"force": [30, 40, 0]}) is None  # cooling down
    assert trig.on_message(int(2e9), {"force": [30, 40, 0]}) is not None


def test_threshold_for_seconds():
    trig = Threshold("hot", "/m", field="temp", op=">", value=80, for_seconds=1.0)
    assert trig.on_message(0, {"temp": 90}) is None
    assert trig.on_message(int(0.5e9), {"temp": 90}) is None
    assert trig.on_message(int(1.1e9), {"temp": 90}) is not None


def test_equals_fires_on_transition_only():
    trig = Equals("estop", "/s", field="estop", value=True, cooldown=0)
    assert trig.on_message(0, {"estop": False}) is None
    assert trig.on_message(1, {"estop": True}) is not None
    assert trig.on_message(2, {"estop": True}) is None
    trig.on_message(3, {"estop": False})
    assert trig.on_message(4, {"estop": True}) is not None


def test_delta_and_stale_and_custom():
    d = Delta("jump", "/p", field="z", max_change=0.5, window=0.1)
    assert d.on_message(0, {"z": 0.0}) is None
    assert d.on_message(int(0.05e9), {"z": 1.0}) is not None

    s = Stale("hb", "/hb", timeout=0.5)
    assert s.on_tick(int(0.4e9), 0) is None
    assert s.on_tick(int(0.6e9), 0) is not None
    assert s.on_tick(int(0.7e9), 0) is None  # fires once until the channel resumes

    c = Custom("fell", "/imu", fn=lambda m: "tilted" if abs(m["roll"]) > 1.0 else None)
    ev = c.on_message(0, {"roll": 1.4})
    assert ev and ev.message == "tilted"


def test_bad_trigger_config():
    with pytest.raises(ValueError):
        Threshold("x", "/a", field="v", op="~", value=1)
    with pytest.raises(ValueError):
        Threshold("x", "/a", field="v", op=">", value=1, severity="huge")


# ------------------------------------------------------------------ recorder + bundle


def test_incident_bundle_contents(tmp_path):
    bb = make_bb(tmp_path)
    bb.add_trigger(Threshold("collision", "/wrench", field="force", reduce="norm", op=">", value=50,
                             category="collision", severity="critical"))
    bb.set_context(mode="autonomous")
    folders = run_collision(bb)
    assert len(folders) == 1
    folder = folders[0]
    for name in ("recording.mcap", "incident.json", "report.html", "report.md"):
        assert (folder / name).exists(), name

    m = load_manifest(folder)
    assert m["category"] == "collision" and m["severity"] == "critical"
    assert m["robot"]["id"] == "r1" and m["context"]["mode"] == "autonomous"
    w = m["window"]
    assert w["trigger_ns"] - w["start_ns"] == 2_000_000_000
    assert w["end_ns"] - w["trigger_ns"] == 1_000_000_000

    msgs = list(iter_messages(folder))
    times = [t for _, t, _ in msgs]
    assert min(times) >= w["start_ns"] and max(times) <= w["end_ns"]
    assert {c for c, _, _ in msgs} == {"/wrench", "/joints"}
    assert times == sorted(times)
    # 2 s before + 1 s after at 100 Hz on 2 channels
    assert 550 <= len(msgs) <= 610


def test_schema_validates(tmp_path):
    jsonschema = pytest.importorskip("jsonschema")
    bb = make_bb(tmp_path)
    bb.add_trigger(Threshold("collision", "/wrench", field="force", reduce="norm", op=">", value=50))
    folder = run_collision(bb)[0]
    schema = json.loads((Path(__file__).parents[1] / "src/robot_blackbox/schema/incident-0.1.schema.json").read_text())
    jsonschema.validate(load_manifest(folder), schema)


def test_events_in_window_merge_into_one_incident(tmp_path):
    bb = make_bb(tmp_path)
    bb.add_trigger(Threshold("collision", "/wrench", field="force", reduce="norm", op=">", value=50))
    bb.add_trigger(Equals("e_stop", "/safety", field="estop", value=True, category="e_stop"))
    for i in range(500):
        t = T0 + i / 100
        bb.log("/wrench", {"force": [200.0 if i == 300 else 1.0]}, t=t)
        bb.log("/safety", {"estop": i >= 320}, t=t)
    folders = bb.close()
    assert len(folders) == 1
    names = [e["name"] for e in load_manifest(folders[0])["events"]]
    assert names == ["collision", "e_stop"]


def test_manual_trigger_and_context_manager(tmp_path):
    with make_bb(tmp_path) as bb:
        for i in range(100):
            bb.log("/x", {"v": i}, t=T0 + i / 10)
        bb.trigger("operator_button", message="operator saw smoke", t=T0 + 9.9)
    folder = bb.incidents[0]
    m = load_manifest(folder)
    assert m["trigger"]["type"] == "manual" and m["trigger"]["message"] == "operator saw smoke"


def test_exception_inside_context_records_fault(tmp_path):
    with pytest.raises(RuntimeError):
        with make_bb(tmp_path) as bb:
            bb.log("/x", {"v": 1}, t=T0)
            raise RuntimeError("motor driver timeout")
    m = load_manifest(bb.incidents[0])
    assert m["category"] == "fault" and "motor driver timeout" in m["trigger"]["message"]


def test_background_writer(tmp_path):
    bb = make_bb(tmp_path, background=True)
    bb.add_trigger(Threshold("c", "/wrench", field="force", reduce="norm", op=">", value=50))
    folders = run_collision(bb)
    assert len(folders) == 1 and (folders[0] / "incident.json").exists()


def test_signing_and_tamper_detection(tmp_path):
    key, pub = generate_keypair(tmp_path / "k.pem")
    bb = make_bb(tmp_path, signing_key=str(key))
    bb.add_trigger(Threshold("c", "/wrench", field="force", reduce="norm", op=">", value=50))
    folder = run_collision(bb)[0]
    m = load_manifest(folder)
    assert verify_signature(m)[0]
    assert cli(["verify", str(folder), "--pubkey", str(pub)]) == 0

    # edit the manifest -> signature fails
    m["severity"] = "info"
    (folder / "incident.json").write_text(json.dumps(m))
    assert cli(["verify", str(folder)]) == 2


def test_recording_tamper_detected(tmp_path):
    bb = make_bb(tmp_path)
    bb.add_trigger(Threshold("c", "/wrench", field="force", reduce="norm", op=">", value=50))
    folder = run_collision(bb)[0]
    data = bytearray((folder / "recording.mcap").read_bytes())
    data[len(data) // 2] ^= 0xFF
    (folder / "recording.mcap").write_bytes(bytes(data))
    assert cli(["verify", str(folder)]) == 2


def test_hash_chain_detects_deleted_incident(tmp_path):
    bb = make_bb(tmp_path)
    bb.add_trigger(Threshold("c", "/wrench", field="force", reduce="norm", op=">", value=50, cooldown=0))
    for i in range(1500):
        t = T0 + i / 100
        bb.log("/wrench", {"force": [200.0 if i in (300, 700, 1100) else 1.0]}, t=t)
    folders = bb.close()
    assert len(folders) == 3
    root = tmp_path / "inc"
    assert cli(["verify", str(root)]) == 0
    shutil.rmtree(folders[1])
    assert cli(["verify", str(root)]) == 2


def test_retention_keeps_last(tmp_path):
    bb = make_bb(tmp_path, keep_last=2)
    bb.add_trigger(Threshold("c", "/wrench", field="force", reduce="norm", op=">", value=50, cooldown=0))
    for i in range(1500):
        bb.log("/wrench", {"force": [200.0 if i in (300, 700, 1100) else 1.0]}, t=T0 + i / 100)
    bb.close()
    assert len(find_bundles(tmp_path / "inc")) == 2


def test_nan_and_numpy_like_values_are_kept(tmp_path):
    class Arr:
        def tolist(self):
            return [1, 2, 3]

    with make_bb(tmp_path) as bb:
        bb.log("/x", {"v": float("nan"), "arr": Arr()}, t=T0)
        bb.trigger("t", t=T0 + 0.1)
    msgs = list(iter_messages(bb.incidents[0]))
    assert msgs[0][2] == {"v": "nan", "arr": [1, 2, 3]}


def test_config_file(tmp_path):
    cfg = tmp_path / "bb.yaml"
    cfg.write_text(f"""
robot: {{id: amr-1, model: TestBot}}
buffer: {{pre_seconds: 2, post_seconds: 1}}
output: {{dir: {tmp_path / 'out'}}}
triggers:
  - {{name: collision, type: threshold, channel: /wrench, field: force, reduce: norm, op: ">", value: 50,
      category: collision, severity: critical}}
""")
    bb = blackbox_from_config(cfg, background=False, auto_tick=False)
    folders = run_collision(bb)
    assert load_manifest(folders[0])["robot"]["id"] == "amr-1"


def test_unknown_config_section(tmp_path):
    cfg = tmp_path / "bb.yaml"
    cfg.write_text("robots: {}\n")
    with pytest.raises(ValueError):
        blackbox_from_config(cfg)


# ------------------------------------------------------------------ cli


def test_cli_demo_and_tools(tmp_path, capsys):
    out = tmp_path / "demo"
    assert cli(["demo", "--out", str(out)]) == 0
    folder = find_bundles(out)[0]
    m = load_manifest(folder)
    assert m["category"] == "collision"
    assert [e["name"] for e in m["events"]] == ["collision", "e_stop"]
    assert cli(["verify", str(out)]) == 0
    assert cli(["ls", str(out)]) == 0
    capsys.readouterr()
    assert cli(["show", str(folder), "--json"]) == 0
    summary = json.loads(capsys.readouterr().out)
    assert summary["integrity"]["hash_ok"] and summary["leading_indicators"]
    assert cli(["report", str(folder)]) == 0
    assert cli(["pack", str(folder), "--out", str(tmp_path / "pack")]) == 0
    assert (tmp_path / "pack.zip").exists()
    report = (folder / "report.html").read_text()
    assert "Leading indicators" in report and "confidence" in report


def test_cli_pipe(tmp_path, monkeypatch, capsys):
    import io

    cfg = tmp_path / "bb.yaml"
    cfg.write_text("""
buffer: {pre_seconds: 1, post_seconds: 0.5}
triggers:
  - {name: overheat, type: threshold, channel: /motor, field: temp_c, op: ">", value: 90, category: fault}
""")
    lines = [json.dumps({"channel": "/motor", "t": T0 + i / 10, "data": {"temp_c": 60 + i}}) for i in range(40)]
    monkeypatch.setattr("sys.stdin", io.StringIO("\n".join(lines) + "\n"))
    assert cli(["pipe", "--config", str(cfg), "--out", str(tmp_path / "o")]) == 0
    folder = find_bundles(tmp_path / "o")[0]
    assert load_manifest(folder)["trigger"]["name"] == "overheat"


def test_ros2_helpers_without_ros():
    from types import SimpleNamespace

    from robot_blackbox.ros2 import shrink, stamp_ns

    assert shrink({"data": list(range(1000)), "k": [1, 2]}, 256) == {"data": {"_truncated_len": 1000}, "k": [1, 2]}
    msg = SimpleNamespace(header=SimpleNamespace(stamp=SimpleNamespace(sec=5, nanosec=7)))
    assert stamp_ns(msg) == 5_000_000_007
    assert stamp_ns(SimpleNamespace()) is None


def test_published_schema_copy_in_sync():
    root = Path(__file__).parents[1]
    assert (root / "schema/incident-0.1.schema.json").read_text() == \
        (root / "src/robot_blackbox/schema/incident-0.1.schema.json").read_text()


def test_clock_jump_back_resets_buffer(tmp_path):
    bb = make_bb(tmp_path)
    for i in range(500):
        bb.log("/x", {"v": i}, t=T0 + i / 100)
    for i in range(300):  # simulator reset: time restarts near zero
        bb.log("/x", {"v": i}, t=i / 100)
    bb.trigger("after_reset", t=2.99)
    bb.close()
    assert bb.clock_resets == 1
    msgs = list(iter_messages(bb.incidents[0]))
    assert all(t < 10e9 for _, t, _ in msgs)  # no pre-reset history mixed in


def test_write_failure_is_counted_and_cleaned(tmp_path, monkeypatch):
    import robot_blackbox.bundle as bundle_mod

    def boom(*a, **k):
        raise OSError(28, "No space left on device")

    bb = make_bb(tmp_path)
    monkeypatch.setattr(bundle_mod, "sha256_file", boom)
    for i in range(100):
        bb.log("/x", {"v": i}, t=T0 + i / 10)
    bb.trigger("t1", t=T0 + 9.9)
    bb.tick(T0 + 20)
    assert bb.write_errors == 1 and not bb.incidents
    assert not list((tmp_path / "inc").glob(".tmp-*"))  # no half bundle left behind
    monkeypatch.undo()  # disk "freed": the next incident is written normally
    bb.trigger("t2", t=T0 + 20)
    bb.close()
    assert len(bb.incidents) == 1


def test_verify_rejects_hostile_manifest(tmp_path):
    bb = make_bb(tmp_path)
    bb.add_trigger(Threshold("c", "/wrench", field="force", reduce="norm", op=">", value=50))
    folder = run_collision(bb)[0]
    m = load_manifest(folder)
    m["files"]["recording"]["path"] = "../../../etc/passwd"   # path traversal
    (folder / "incident.json").write_text(json.dumps(m))
    assert cli(["verify", str(folder)]) == 2
    (folder / "incident.json").write_text("{not json")          # garbage
    assert cli(["verify", str(folder)]) == 2


def test_verify_catches_duplicated_bundle(tmp_path):
    bb = make_bb(tmp_path)
    bb.add_trigger(Threshold("c", "/wrench", field="force", reduce="norm", op=">", value=50, cooldown=0))
    for i in range(1100):
        bb.log("/wrench", {"force": [200.0 if i in (300, 700) else 1.0]}, t=T0 + i / 100)
    folders = bb.close()
    shutil.copytree(folders[0], folders[0].parent / (folders[0].name + "_copy"))
    assert cli(["verify", str(tmp_path / "inc")]) == 2


def test_incident_storm_is_bounded(tmp_path):
    bb = make_bb(tmp_path, background=True, max_pending=1)
    bb.add_trigger(Threshold("storm", "/x", field="v", op=">", value=0, cooldown=0))
    import threading

    gate = threading.Event()
    real_write = bb._write
    bb._write = lambda inc: (gate.wait(5), real_write(inc))  # stall the writer
    for i in range(2000):
        bb.log("/x", {"v": 1}, t=T0 + i / 100)
    assert bb.status()["incidents_dropped"] > 0  # overflow dropped, not queued without bound
    gate.set()
    bb.close()
    m = load_manifest(bb.incidents[-1]) if bb.incidents else None
    assert m is None or "incidents_dropped_before" in m["recorder"]
