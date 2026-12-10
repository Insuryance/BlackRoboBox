"""Labelled eval cases with known right answers.

Each case builds deterministic message streams, the triggers a user would set,
and the expected outcome. ``run.py`` feeds every case through a real
``BlackBox`` and scores it. Cases are small and run in seconds, so they gate
every pull request.

Add a case for every bug you fix or behaviour you add. A case marked
``known_gap=True`` documents a current weakness: it is reported but doesn't
fail the gate. Making one pass is a great first contribution.
"""

from __future__ import annotations

import math
import random
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional, Tuple

from robot_blackbox import Custom, Delta, Equals, Stale, Threshold, Trigger

T0 = 1_765_000_000.0
Stream = List[Tuple[str, float, Any]]  # (channel, t_seconds, data)


@dataclass
class Case:
    suite: str
    name: str
    why: str
    build: Callable[[], Stream]
    triggers: Callable[[], List[Trigger]] = lambda: []
    # trigger suite: expected incidents as (primary trigger name, time offset s) with tolerance
    expect_incidents: Optional[List[Tuple[str, float]]] = None
    expect_events_in_first: Optional[List[str]] = None
    tolerance_s: float = 0.02
    # indicator suite: expected top leading indicator (channel, field) or None to expect "no indicator"
    expect_top: Optional[Tuple[str, str]] = None
    expect_abstain: bool = False
    forbid_in_top3: List[str] = field(default_factory=list)  # channels that must not be blamed
    # narrative suite: substrings the auto-drafted summary must contain / must not contain
    must_say: List[str] = field(default_factory=list)
    must_not_say: List[str] = field(default_factory=list)
    manual_trigger_at: Optional[float] = None
    context: Dict[str, Any] = field(default_factory=dict)
    pre_seconds: float = 8.0
    post_seconds: float = 1.0
    known_gap: bool = False


def _rng(seed: int) -> random.Random:
    return random.Random(seed)


def series(channel: str, hz: float, seconds: float, fn: Callable[[float], Any], start: float = 0.0) -> Stream:
    n = int(seconds * hz)
    return [(channel, start + i / hz, fn(start + i / hz)) for i in range(n)]


def merge(*streams: Stream) -> Stream:
    out: Stream = [m for s in streams for m in s]
    out.sort(key=lambda m: m[1])
    return out


# ------------------------------------------------------------------ distractors


def noise(channel: str, field_name: str, seed: int, hz: float = 20, seconds: float = 12, level: float = 10.0,
          sigma: float = 0.2) -> Stream:
    r = _rng(seed)
    return series(channel, hz, seconds, lambda t: {field_name: round(level + r.gauss(0, sigma), 4)})


def random_walk(channel: str, field_name: str, seed: int, hz: float = 10, seconds: float = 12) -> Stream:
    r = _rng(seed)
    state = {"v": 40.0}

    def f(t: float) -> Dict[str, float]:
        state["v"] += r.gauss(0, 0.12)
        return {field_name: round(state["v"], 4)}

    return series(channel, hz, seconds, f)


def periodic(channel: str, field_name: str, hz: float = 50, seconds: float = 12, period: float = 3.0) -> Stream:
    return series(channel, hz, seconds, lambda t: {field_name: round(5 * math.sin(2 * math.pi * t / period), 4)})


def counter(channel: str, hz: float = 10, seconds: float = 12) -> Stream:
    return series(channel, hz, seconds, lambda t: {"seq": int(t * hz)})


def distractors(seed: int) -> Stream:
    return merge(random_walk("/cabinet", "temp_c", seed), noise("/battery", "voltage", seed + 1, level=48, sigma=0.05),
                 periodic("/conveyor", "phase"), counter("/heartbeat"))


# ------------------------------------------------------------------ trigger suite (exact behaviour)


def _thr(**kw: Any) -> Callable[[], List[Trigger]]:
    return lambda: [Threshold(**kw)]


TRIGGER_CASES: List[Case] = [
    Case("triggers", "spike_fires_once", "a single force spike above threshold is one incident at the spike",
         lambda: series("/w", 100, 10, lambda t: {"f": 120.0 if abs(t - 6.0) < 0.005 else 2.0}),
         _thr(name="hit", channel="/w", field="f", op=">", value=80), expect_incidents=[("hit", 6.0)]),
    Case("triggers", "noise_below_threshold", "noisy signal that never crosses the threshold: no incident",
         lambda: noise("/w", "f", 3, hz=100, seconds=10, level=50, sigma=5),
         _thr(name="hit", channel="/w", field="f", op=">", value=80), expect_incidents=[]),
    Case("triggers", "hold_filters_blip", "for_seconds ignores a 30 ms blip but catches a 300 ms excursion",
         lambda: series("/imu", 200, 10, lambda t: {"a": 0.5 if (2 < t < 2.03 or 6 < t < 6.3) else 9.8}),
         _thr(name="fall", channel="/imu", field="a", op="<", value=3, for_seconds=0.1),
         expect_incidents=[("fall", 6.1)], tolerance_s=0.02),
    Case("triggers", "norm_reducer", "norm of a 3-vector: only the combined force crosses 80 N",
         lambda: series("/w", 100, 10, lambda t: {"force": [60.0, 60.0, 30.0] if t > 7 else [60.0, 0.0, 30.0]}),
         _thr(name="hit", channel="/w", field="force", reduce="norm", op=">", value=80), expect_incidents=[("hit", 7.01)]),
    Case("triggers", "abs_max_negative", "abs_max catches a large negative effort",
         lambda: series("/j", 100, 10, lambda t: {"effort": [1.0, -9.0 if t > 5 else -1.0]}),
         _thr(name="overload", channel="/j", field="effort", reduce="abs_max", op=">", value=5),
         expect_incidents=[("overload", 5.0)]),
    Case("triggers", "nested_path", "paths reach into nested dicts and lists",
         lambda: series("/p", 50, 10, lambda t: {"pose": {"position": [0.0, 3.0 if t > 4 else 0.0, 0.0]}}),
         _thr(name="off_track", channel="/p", field="pose.position[1]", op=">", value=1), expect_incidents=[("off_track", 4.02)]),
    Case("triggers", "sustained_fires_once", "a motor that stays overheated for 8 s is one incident, not one per cooldown",
         lambda: series("/m", 20, 14, lambda t: {"temp_c": 95.0 if 3 < t < 11 else 60.0}),
         _thr(name="overheat", channel="/m", field="temp_c", op=">", value=90, cooldown=2), expect_incidents=[("overheat", 3.05)],
         tolerance_s=0.06),
    Case("triggers", "repeat_every_option", "repeat_every re-reports a persisting condition on purpose",
         lambda: series("/m", 20, 14, lambda t: {"temp_c": 95.0 if 3 < t < 11 else 60.0}),
         _thr(name="overheat", channel="/m", field="temp_c", op=">", value=90, repeat_every=4),
         expect_incidents=[("overheat", 3.05), ("overheat", 7.05)], tolerance_s=0.06),
    Case("triggers", "reenters_after_clearing", "a second, separate excursion after the first clears is a new incident",
         lambda: series("/m", 20, 16, lambda t: {"temp_c": 95.0 if (2 < t < 3 or 9 < t < 10) else 60.0}),
         _thr(name="overheat", channel="/m", field="temp_c", op=">", value=90, cooldown=2),
         expect_incidents=[("overheat", 2.05), ("overheat", 9.05)], tolerance_s=0.06),
    Case("triggers", "equals_edge_not_level", "a held e-stop is reported once, at the press",
         lambda: series("/s", 50, 10, lambda t: {"estop": t >= 3}),
         lambda: [Equals("estop", "/s", field="estop", value=True, cooldown=0)], expect_incidents=[("estop", 3.0)]),
    Case("triggers", "equals_repress_after_release", "press, release, press again 4 s later: two incidents",
         lambda: series("/s", 50, 12, lambda t: {"estop": 2 <= t < 3 or t >= 7}),
         lambda: [Equals("estop", "/s", field="estop", value=True, cooldown=1)],
         expect_incidents=[("estop", 2.0), ("estop", 7.0)]),
    Case("triggers", "equals_string_mode", "mode switch to teleop is a takeover",
         lambda: series("/mode", 10, 10, lambda t: {"data": "teleop" if t > 6 else "autonomous"}),
         lambda: [Equals("takeover", "/mode", field="data", value="teleop", category="takeover")],
         expect_incidents=[("takeover", 6.1)], tolerance_s=0.11),
    Case("triggers", "equals_true_is_not_one", "a counter reaching 1 must not match value: true",
         lambda: series("/c", 10, 10, lambda t: {"flag": 1 if t > 3 else 0}),
         lambda: [Equals("flag_true", "/c", field="flag", value=True)], expect_incidents=[]),
    Case("triggers", "delta_jump_vs_ramp", "a 0.6 m jump fires; a slow 3 m ramp does not",
         lambda: series("/pose", 50, 12, lambda t: {"x": (0.3 * t) + (0.6 if t > 8 else 0.0)}),
         lambda: [Delta("jump", "/pose", field="x", max_change=0.5, window=0.2)], expect_incidents=[("jump", 8.0)],
         tolerance_s=0.03),
    Case("triggers", "stale_gap", "heartbeat silent for 0.8 s fires; a 0.3 s gap does not",
         lambda: [m for m in series("/hb", 100, 12, lambda t: {"seq": t}) if not (3 < m[1] < 3.3 or 7 < m[1] < 7.8)],
         lambda: [Stale("hb_lost", "/hb", timeout=0.5)], expect_incidents=[("hb_lost", 7.5)], tolerance_s=0.06),
    Case("triggers", "merge_follow_on", "collision then e-stop 150 ms later is ONE incident with both events",
         lambda: merge(series("/w", 100, 10, lambda t: {"f": 120.0 if 5 < t < 5.05 else 1.0}),
                       series("/s", 100, 10, lambda t: {"estop": t > 5.15})),
         lambda: [Threshold("hit", "/w", field="f", op=">", value=80), Equals("estop", "/s", field="estop", value=True)],
         expect_incidents=[("hit", 5.01)], expect_events_in_first=["hit", "estop"], tolerance_s=0.02),
    Case("triggers", "cooldown_suppresses_repeat", "two spikes 1 s apart with 5 s cooldown: one trigger event",
         lambda: series("/w", 100, 12, lambda t: {"f": 120.0 if (abs(t - 4) < 0.005 or abs(t - 5) < 0.005) else 1.0}),
         _thr(name="hit", channel="/w", field="f", op=">", value=80, cooldown=5), expect_incidents=[("hit", 4.0)]),
    Case("triggers", "missing_field_and_nan", "messages without the field, NaN or strings never crash or fire",
         lambda: series("/w", 50, 10, lambda t: [{"f": float("nan")}, {}, {"f": "high"}, {"g": 999}][int(t * 50) % 4]),
         _thr(name="hit", channel="/w", field="f", op=">", value=80), expect_incidents=[]),
    Case("triggers", "custom_function", "a custom rule flags NaN in an action vector",
         lambda: series("/policy", 30, 10, lambda t: {"action": [0.1, float("nan") if t > 6 else 0.2]}),
         lambda: [Custom("nan_action", "/policy", fn=lambda m: any(a != a for a in m["action"]))],
         expect_incidents=[("nan_action", 6.0)], tolerance_s=0.04),
    Case("triggers", "manual_trigger", "bb.trigger() from code records an incident at that time",
         lambda: series("/x", 50, 10, lambda t: {"v": t}), expect_incidents=[("manual", 7.0)], manual_trigger_at=7.0),
    Case("triggers", "out_of_order_messages", "late-arriving messages still land inside the right window",
         lambda: sorted(series("/w", 100, 10, lambda t: {"f": 120.0 if abs(t - 6.0) < 0.005 else 2.0}),
                        key=lambda m: m[1] + (0.05 if int(m[1] * 100) % 7 == 0 else 0)),
         _thr(name="hit", channel="/w", field="f", op=">", value=80), expect_incidents=[("hit", 6.0)]),
]


# ------------------------------------------------------------------ indicator suite (does the report blame the cause?)


def _stall(seed: int) -> Stream:
    return series("/tracking", 50, 12, lambda t: {"error": 0.3 if t > 10 else 0.01})


STALL = lambda: [Threshold("stall", "/tracking", field="error", op=">", value=0.1)]  # noqa: E731


def _ind(name: str, why: str, cause: Stream, expect: Optional[Tuple[str, str]], seed: int = 0, **kw: Any) -> Case:
    return Case("indicators", name, why, lambda: merge(cause, _stall(seed), distractors(seed)), STALL,
                expect_top=expect, expect_abstain=expect is None, forbid_in_top3=["/cabinet", "/battery", "/conveyor",
                                                                                   "/heartbeat"], **kw)


def _osc(amp_fn: Callable[[float], float], period: float = 1.3) -> Callable[[float], Any]:
    return lambda t: {"effort": [round(amp_fn(t) * math.sin(2 * math.pi * t / period), 4), 1.0]}


INDICATOR_CASES: List[Case] = [
    _ind("step_up", "motor current steps up 1.5 s before the stall",
         series("/motor", 50, 12, lambda t: {"current_a": 4.0 + (3.0 if t > 8.5 else 0) + 0.05 * math.sin(t * 13)}),
         ("/motor", "current_a"), seed=1),
    _ind("ramp_down", "policy confidence ramps down over the last 2 s",
         series("/policy", 20, 12, lambda t: {"confidence": round(0.93 - (0.25 * (t - 8) / 2 if t > 8 else 0) + 0.005 * math.sin(t * 7), 4)}),
         ("/policy", "confidence"), seed=2),
    _ind("oscillation_grows", "joint effort swings 3x wider as friction rises (mean unchanged)",
         series("/joints", 50, 12, _osc(lambda t: 2.0 * (3.0 if t > 8.2 else 1.0))), ("/joints", "effort[0]"), seed=3),
    _ind("goes_quiet", "wheel velocity stops oscillating: the drive stalled",
         series("/wheel", 50, 12, lambda t: {"vel": round((0.05 if t > 8.3 else 1.0) * math.sin(2 * math.pi * t / 0.9) + 2.0, 4)}),
         ("/wheel", "vel"), seed=4),
    _ind("low_rate_precursor", "a 5 Hz temperature sensor jumps 1.5 s before the stall",
         series("/motor_temp", 5, 12, lambda t: {"temp_c": 55.0 + (12.0 if t > 8.4 else 0) + 0.1 * math.sin(t)}),
         ("/motor_temp", "temp_c"), seed=5),
    _ind("sudden_no_precursor", "external hit with no warning: the report should not invent a cause",
         [], None, seed=6),
    _ind("precursor_among_many_joints", "joint 4 of 7 drifts; the other six keep moving normally",
         series("/joints", 50, 12, lambda t: {"effort": [round(math.sin(t * (1 + j * 0.3)) + (2.5 if (j == 3 and t > 8.4) else 0), 4) for j in range(7)]}),
         ("/joints", "effort[3]"), seed=7, known_gap=True),  # step ~2.5x the oscillation; drift guard too cautious
    _ind("slow_precursor_outside_window", "wear starts 6 s before the stall and is already 'normal' by the last 2 s",
         series("/motor", 50, 12, lambda t: {"current_a": 4.0 + (min(1.0, max(0.0, (t - 4) / 1.0)) * 3.0)}),
         ("/motor", "current_a"), seed=8, known_gap=True),
]


# ------------------------------------------------------------------ narrative suite (is the report right and honest?)


def _narr(name: str, why: str, build: Callable[[], Stream], trig: Callable[[], List[Trigger]], say: List[str],
          not_say: Optional[List[str]] = None, **kw: Any) -> Case:
    return Case("narrative", name, why, build, trig, must_say=say, must_not_say=not_say or ["nan", "None", "{", "Traceback"], **kw)


NARRATIVE_CASES: List[Case] = [
    _narr("states_trigger_and_value", "the first sentence names the trigger, field and value",
          lambda: series("/w", 100, 10, lambda t: {"force": [120.0 if abs(t - 6) < 0.005 else 2.0, 0.0, 0.0]}),
          lambda: [Threshold("collision", "/w", field="force", reduce="norm", op=">", value=80, category="collision")],
          ["`collision` fired", "norm(force) = 120 > 80"]),
    _narr("follow_on_timing", "follow-on events are listed with their time after the trigger",
          lambda: merge(series("/w", 100, 10, lambda t: {"f": 120.0 if 5 < t < 5.05 else 1.0}),
                        series("/s", 100, 10, lambda t: {"estop": t > 5.25})),
          lambda: [Threshold("hit", "/w", field="f", op=">", value=80), Equals("estop", "/s", field="estop", value=True)],
          ["1 more event followed", "`estop` at +0.2"]),
    _narr("direction_words", "a falling signal is described as falling",
          lambda: merge(series("/policy", 20, 12, lambda t: {"confidence": round(0.93 - (0.3 * (t - 8) / 2 if t > 8 else 0), 4)}),
                        _stall(0)), STALL, ["confidence` on /policy fell from 0.93"], ["rose from 0.93", "nan"]),
    _narr("spread_words", "a widening oscillation is described as swinging wider, not as a level shift",
          lambda: merge(series("/joints", 50, 12, _osc(lambda t: 2.0 * (3.0 if t > 8.2 else 1.0))), _stall(0)), STALL,
          ["swung", "wider than baseline"], ["nan"]),
    _narr("honest_when_unsure", "with no precursor the report says so instead of guessing",
          lambda: merge(_stall(0), noise("/battery", "voltage", 2, level=48, sigma=0.05)), STALL,
          ["No recorded signal shifted strongly"]),
    _narr("includes_context", "operating context is part of the story",
          lambda: series("/w", 100, 10, lambda t: {"f": 120.0 if abs(t - 6) < 0.005 else 2.0}),
          _thr(name="hit", channel="/w", field="f", op=">", value=80), ["mode = teleop", "operator = ops-7"],
          context={"mode": "teleop", "operator": "ops-7"}),
]

ALL_CASES = TRIGGER_CASES + INDICATOR_CASES + NARRATIVE_CASES
