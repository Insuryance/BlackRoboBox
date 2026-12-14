
import pytest
from helpers import T0, make_bb, run_collision  # noqa: F401

from robot_blackbox import Equals, Threshold
from robot_blackbox.bundle import find_bundles, iter_messages, load_manifest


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


def test_incident_storm_is_bounded(tmp_path):
    bb = make_bb(tmp_path, background=True, max_pending=1)
    bb.add_trigger(Threshold("storm", "/x", field="v", op=">", value=0, cooldown=0, repeat_every=0.01))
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


def test_explicit_t_ns_and_wait_until_written(tmp_path):
    bb = make_bb(tmp_path, background=True)
    for i in range(300):
        bb.log("/x", {"v": i}, t_ns=int((T0 + i / 100) * 1e9))
    bb.trigger("t", t_ns=int((T0 + 2.99) * 1e9))
    bb.tick(t_ns=int((T0 + 5) * 1e9))
    assert bb.wait_until_written(timeout=30)
    assert len(bb.incidents) == 1
    bb.close()


def test_log_returns_the_event_and_reads_int_seconds(tmp_path):
    bb = make_bb(tmp_path)
    bb.add_trigger(Threshold("a", "/x", field="v", op=">", value=1))
    bb.add_trigger(Threshold("b", "/x", field="v", op=">", value=2))
    assert bb.log("/x", {"v": 0}, t=5) is None
    ev = bb.log("/x", {"v": 3}, t=6)          # both fire; the first one is returned
    assert ev is not None and ev.name == "a" and ev.t_ns == 6_000_000_000  # int 6 means 6 seconds
    bb.close()


def test_rejects_negative_windows(tmp_path):
    import pytest

    with pytest.raises(ValueError):
        make_bb(tmp_path, pre_seconds=-1, post_seconds=1)
    with pytest.raises(ValueError):
        make_bb(tmp_path, pre_seconds=1, post_seconds=-1)


def test_primary_event_is_listed_first_even_if_a_late_message_is_older(tmp_path):
    bb = make_bb(tmp_path)
    bb.add_trigger(Threshold("first", "/a", field="v", op=">", value=1))
    bb.add_trigger(Threshold("late", "/b", field="v", op=">", value=1))
    for i in range(300):
        bb.log("/a", {"v": 0}, t=T0 + i / 100)
    bb.log("/a", {"v": 5}, t=T0 + 3.0)
    bb.log("/b", {"v": 5}, t=T0 + 2.95)       # arrives later but is stamped earlier
    bb.close()
    names = [e["name"] for e in load_manifest(bb.incidents[0])["events"]]
    assert names == ["first", "late"]


def test_wait_until_written_times_out(tmp_path):
    import threading

    bb = make_bb(tmp_path, background=True)
    gate = threading.Event()
    real = bb._write
    bb._write = lambda inc: (gate.wait(5), real(inc))
    for i in range(300):
        bb.log("/x", {"v": i}, t=T0 + i / 100)
    bb.trigger("t", t=T0 + 2.99)
    bb.tick(T0 + 10)
    assert bb.wait_until_written(timeout=0.2) is False
    gate.set()
    assert bb.wait_until_written(timeout=10) is True
    bb.close()
    assert make_bb(tmp_path / "fg").wait_until_written() is True  # foreground recorders are always written


def test_trigger_without_time_uses_the_robots_timebase(tmp_path):
    """Regression: logging in sim time, then bb.trigger() with no t, used wall time and
    looked like a 56-year clock jump, which wiped the buffer it was meant to save."""
    from robot_blackbox import BlackBox

    bb = BlackBox(robot={"id": "sim"}, out_dir=tmp_path, pre_seconds=5, post_seconds=0,
                  background=False, reports=False, auto_tick=False)
    for i in range(300):
        bb.log("/joint", {"q": i}, t=i * 0.01)   # sim time starting at 0
    bb.trigger("operator_button")
    written = bb.close()
    assert bb.clock_resets == 0
    assert len(written) == 1
    from robot_blackbox.bundle import iter_messages
    assert sum(1 for _ in iter_messages(written[0])) >= 290


def test_context_manager_crash_keeps_sim_time_history(tmp_path):
    from robot_blackbox import BlackBox
    from robot_blackbox.bundle import iter_messages

    bb = BlackBox(robot={"id": "sim"}, out_dir=tmp_path, pre_seconds=5, post_seconds=0,
                  background=False, reports=False, auto_tick=False)
    try:
        with bb:
            for i in range(200):
                bb.log("/joint", {"q": i}, t=1000.0 + i * 0.01)
            raise RuntimeError("planner crashed")
    except RuntimeError:
        pass
    bundles = sorted(p for p in tmp_path.iterdir() if p.is_dir() and not p.name.startswith("."))
    assert len(bundles) == 1
    assert sum(1 for _ in iter_messages(bundles[0])) >= 190
