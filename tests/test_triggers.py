import json

import pytest
from helpers import T0, make_bb, run_collision  # noqa: F401

from robot_blackbox import Custom, Delta, Equals, Stale, Threshold
from robot_blackbox.triggers import get_field


def test_get_field_paths():
    d = {"a": {"b": [1, {"c": 7}]}}
    assert get_field(d, "a.b[1].c") == 7
    assert get_field(d, "a.b[0]") == 1


def test_threshold_norm_and_cooldown():
    trig = Threshold("hit", "/w", field="force", reduce="norm", op=">", value=10, cooldown=1.0)
    hit, calm = {"force": [30, 40, 0]}, {"force": [3, 4, 0]}
    assert trig.on_message(0, calm) is None
    ev = trig.on_message(1, hit)
    assert ev and ev.value == 50
    assert trig.on_message(2, hit) is None                    # same excursion: fires once
    trig.on_message(3, calm)
    assert trig.on_message(4, hit) is None                    # new excursion, but cooling down
    trig.on_message(int(1.5e9), calm)
    assert trig.on_message(int(2e9), hit) is not None         # new excursion after the cooldown


def test_threshold_sustained_and_repeat():
    once = Threshold("hot", "/m", field="t", op=">", value=90, cooldown=1)
    rep = Threshold("hot", "/m", field="t", op=">", value=90, repeat_every=2)
    fired_once = [i for i in range(10) if once.on_message(int(i * 1e9), {"t": 95})]
    fired_rep = [i for i in range(10) if rep.on_message(int(i * 1e9), {"t": 95})]
    assert fired_once == [0]
    assert fired_rep == [0, 2, 4, 6, 8]


def test_equals_does_not_confuse_true_and_one():
    trig = Equals("flag", "/c", field="f", value=True, cooldown=0)
    assert trig.on_message(0, {"f": 1}) is None
    assert trig.on_message(1, {"f": True}) is not None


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


def test_boundaries_are_exact():
    # for_seconds: fires when the hold reaches exactly the duration, not a sample later
    hold = Threshold("hold", "/a", field="v", op=">", value=1, for_seconds=0.1, cooldown=0)
    assert hold.on_message(0, {"v": 2}) is None
    assert hold.on_message(int(0.099e9), {"v": 2}) is None
    assert hold.on_message(int(0.1e9), {"v": 2}) is not None

    # stale: a gap of exactly the timeout fires; just under does not
    st = Stale("hb", "/hb", timeout=0.5)
    assert st.on_tick(int(0.499e9), 0) is None
    assert st.on_tick(int(0.5e9), 0) is not None

    # repeat_every: re-fires exactly on the period
    rep = Threshold("rep", "/a", field="v", op=">", value=1, repeat_every=1.0)
    assert rep.on_message(0, {"v": 2}) is not None
    assert rep.on_message(int(0.999e9), {"v": 2}) is None
    assert rep.on_message(int(1.0e9), {"v": 2}) is not None

    # delta: only changes inside the window count
    d = Delta("jump", "/p", field="x", max_change=0.5, window=0.1)
    assert d.on_message(0, {"x": 0.0}) is None
    assert d.on_message(int(0.15e9), {"x": 1.0}) is None   # the 0.0 sample has aged out
    assert d.on_message(int(0.2e9), {"x": 1.7}) is not None


def test_equals_fires_if_already_true_at_start():
    # a robot that boots with the e-stop pressed should still produce an incident
    trig = Equals("estop", "/s", field="estop", value=True)
    assert trig.on_message(0, {"estop": True}) is not None


def test_reset_rearms_everything():
    st = Stale("hb", "/hb", timeout=0.5)
    assert st.on_tick(int(1e9), 0) is not None
    assert st.on_tick(int(2e9), 0) is None
    st.reset()
    assert st.on_tick(int(3e9), 0) is not None
    eq = Equals("e", "/s", field="on", value=True, cooldown=0)
    eq.on_message(0, {"on": True})
    eq.reset()
    assert eq.on_message(1, {"on": True}) is not None


def test_default_messages_describe_the_event():
    th = Threshold("hot", "/m", field="temp_c", op=">", value=90)
    assert th.on_message(0, {"temp_c": 95.5}).message == "temp_c = 95.5 > 90"
    eq = Equals("mode", "/m", field="data", value="teleop")
    assert eq.on_message(0, {"data": "teleop"}).message == "data became 'teleop'"
    de = Delta("jump", "/p", field="x", max_change=0.5, window=0.2)
    de.on_message(0, {"x": 0.0})
    assert de.on_message(int(0.1e9), {"x": 2.0}).message == "x changed by 2 within 0.2s"
    st = Stale("hb", "/hb", timeout=0.5)
    assert st.on_tick(int(0.75e9), 0).message == "no messages on /hb for 0.75s"


def test_get_field_edge_paths():
    assert get_field([10, 20], "[1]") == 20
    assert get_field({"a": [{"b": 1}]}, "a[0].b") == 1
    from robot_blackbox.triggers import _MISSING

    assert get_field({"a": 1}, "a.b") is _MISSING
    assert get_field({"a": [1]}, "a[5]") is _MISSING


def test_event_values_are_json_safe():
    from robot_blackbox.triggers import TriggerEvent

    ev = TriggerEvent("n", "custom", "other", "major", 0, value=float("nan"), context={"obj": object(), "ok": [1, None]})
    d = ev.to_dict()
    json.dumps(d)  # must not raise
    assert d["value"] == "nan" and d["context"]["ok"] == [1, None]
