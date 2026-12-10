"""Physics-simulation validation of Robot Black Box with MuJoCo.

Three scenario families, each run as a seeded Monte Carlo:

* ``arm``  - a 2-joint arm sweeping a workcell. Episodes are either *hit*
  (an obstacle of random mass sits in the sweep path), *miss* (an obstacle
  out of reach) or *clear* (no obstacle). Ground truth comes from MuJoCo's
  contact solver, not from the signals the recorder sees.
* ``fall`` - a wheeled base driving on a raised platform. In *fall* episodes
  it drives off the edge; in *safe* episodes it brakes before the edge and
  crosses small bumps that jolt the IMU.
* ``wear`` - a joint whose bearing friction grows until the arm stalls. Used
  to check that the report's "leading indicators" point at the right joint.

Every episode streams noisy sensor data into a real ``BlackBox`` (same code
path as on a robot) and compares the incidents it writes with ground truth.
"""

from __future__ import annotations

import math
import random
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional

import mujoco
import numpy as np

from robot_blackbox import BlackBox, Threshold
from robot_blackbox.bundle import find_bundles, iter_messages, load_manifest
from robot_blackbox.report import leading_indicators, load_series

DT = 0.002          # 500 Hz physics and logging
RESIDUAL_LIMIT = 5.0  # N·m; clear runs peak near 1.3 N·m (sensor noise only), see calibration in the report
WARMUP = 1.5        # s of settling before logging starts
T0 = 1_765_000_000.0

ARM_XML = """
<mujoco>
 <option timestep="0.002"/>
 <worldbody>
  <geom type="plane" size="3 3 0.1"/>
  <body name="link1" pos="0 0 0.3">
   <joint name="j1" type="hinge" axis="0 0 1" damping="{d1}"/>
   <geom name="g1" type="capsule" fromto="0 0 0 0.5 0 0" size="0.04" mass="2"/>
   <body name="link2" pos="0.5 0 0">
    <joint name="j2" type="hinge" axis="0 0 1" damping="1"/>
    <geom name="g2" type="capsule" fromto="0 0 0 0.35 0 0" size="0.035" mass="1.2"/>
    <body name="tool" pos="0.4 0 0">
     <site name="ft" size="0.01"/>
     <geom name="tool" type="sphere" size="0.05" mass="0.3"/>
    </body>
   </body>
  </body>
  <body name="obstacle" pos="{ox} {oy} 0.2">
   <freejoint/>
   <geom name="obs" type="box" size="0.06 0.06 0.2" mass="{om}" friction="{fr} 0.005 0.0001"/>
  </body>
 </worldbody>
 <actuator>
  <position name="a1" joint="j1" kp="300" forcerange="-120 120"/>
  <position name="a2" joint="j2" kp="150" forcerange="-60 60"/>
 </actuator>
 <sensor>
  <force name="ft_force" site="ft"/>
  <torque name="ft_torque" site="ft"/>
 </sensor>
</mujoco>"""

FALL_XML = """
<mujoco>
 <option timestep="0.002"/>
 <worldbody>
  <geom type="plane" size="5 5 0.1"/>
  <geom name="platform" type="box" pos="0 0 0.25" size="1.0 1.0 0.25" condim="1"/>
  {bumps}
  <body name="robot" pos="-0.6 {y0} 0.58">
   <freejoint/>
   <geom name="chassis" type="box" size="0.15 0.10 0.06" mass="8" condim="1"/>
   <geom name="caster_f" type="sphere" pos="0.12 0 -0.05" size="0.02" mass="0.1" condim="1"/>
   <geom name="caster_r" type="sphere" pos="-0.12 0 -0.05" size="0.02" mass="0.1" condim="1"/>
   <site name="imu" pos="0 0 0" size="0.01"/>
  </body>
 </worldbody>
 <sensor>
  <accelerometer name="acc" site="imu"/>
  <gyro name="gyro" site="imu"/>
 </sensor>
</mujoco>"""


@dataclass
class Episode:
    family: str
    kind: str
    seed: int
    params: Dict[str, Any]
    truth_t: Optional[float] = None          # ground-truth event time (s, robot clock)
    truth_peak: float = 0.0                  # e.g. peak contact force
    incidents: List[Dict[str, Any]] = field(default_factory=list)
    expected_messages: int = 0
    recorded_messages: int = 0
    extra: Dict[str, Any] = field(default_factory=dict)


def _geom(m, name):
    return mujoco.mj_name2id(m, mujoco.mjtObj.mjOBJ_GEOM, name)


def _collect(out_dir: Path) -> List[Dict[str, Any]]:
    res = []
    for b in find_bundles(out_dir):
        m = load_manifest(b)
        n = sum(1 for _ in iter_messages(b))
        res.append({"manifest": m, "folder": str(b), "messages": n})
    return res


# ---------------------------------------------------------------- arm collisions


def run_arm(seed: int, kind: str, work: Path, duration: float = 10.0) -> Episode:
    rng = random.Random(seed)
    nrng = np.random.default_rng(seed)
    period = rng.uniform(4.0, 7.0)
    side = rng.choice([-1, 1])
    theta = side * rng.uniform(0.45, 1.05)
    radius = rng.uniform(0.74, 0.9) if kind == "hit" else rng.uniform(1.15, 1.4)
    mass = rng.choice([0.3, 0.8, 2.0, 4.0, 8.0])
    fr = rng.uniform(0.3, 1.0)
    ox, oy = (radius * math.cos(theta), radius * math.sin(theta)) if kind != "clear" else (3.0, 3.0)
    xml = ARM_XML.format(d1=2, ox=ox, oy=oy, om=mass, fr=fr)
    m = mujoco.MjModel.from_xml_string(xml)
    d = mujoco.MjData(m)
    # collision observer: a contact-free twin of the arm predicts the joint torques the motion
    # needs; the difference is the external torque (how cobots detect contact on any link)
    twin_m = mujoco.MjModel.from_xml_string(ARM_XML.format(d1=2, ox=3, oy=3, om=mass, fr=fr))
    twin = mujoco.MjData(twin_m)
    obs = _geom(m, "obs")
    arm = {_geom(m, n) for n in ("g1", "g2", "tool")}

    ep = Episode("arm", kind, seed, {"period": round(period, 2), "theta": round(theta, 3),
                                     "radius": round(radius, 3), "obstacle_kg": mass, "friction": round(fr, 2)})
    out = work / f"arm_{kind}_{seed}"
    bb = BlackBox(robot={"id": f"sim-arm-{seed}", "model": "MuJoCo 2-DoF arm"}, out_dir=out,
                  pre_seconds=8, post_seconds=2, background=False, auto_tick=False, reports=False)
    bb.add_trigger(Threshold("ft_collision", "/wrist/wrench", field="force", reduce="norm", op=">", value=25,
                             category="collision", severity="critical"))
    bb.add_trigger(Threshold("joint_collision", "/tracking", field="error", reduce="abs_max", op=">", value=0.07,
                             for_seconds=0.03, category="collision", severity="major"))
    bb.add_trigger(Threshold("torque_residual", "/collision_observer", field="residual", reduce="abs_max", op=">",
                             value=RESIDUAL_LIMIT, for_seconds=0.01, category="collision", severity="major"))
    n_steps = int((WARMUP + duration) / DT)
    logged = 0
    for i in range(n_steps):
        t = i * DT
        ramp = min(1.0, max(0.0, t - WARMUP) / 1.5)   # smooth start, like a real trajectory
        ramp = ramp * ramp * (3 - 2 * ramp)
        q1d = 1.2 * ramp * math.sin(2 * math.pi * max(0.0, t - WARMUP) / period)
        q2d = 0.3
        d.ctrl[0], d.ctrl[1] = q1d, q2d
        twin.ctrl[0], twin.ctrl[1] = q1d, q2d
        mujoco.mj_step(m, d)
        mujoco.mj_step(twin_m, twin)
        # ground truth from the contact solver
        for k in range(d.ncon):
            c = d.contact[k]
            if (c.geom1 == obs and c.geom2 in arm) or (c.geom2 == obs and c.geom1 in arm):
                fr6 = np.zeros(6)
                mujoco.mj_contactForce(m, d, k, fr6)
                if fr6[0] > 1.0 and t >= WARMUP:
                    if ep.truth_t is None:
                        ep.truth_t = T0 + t
                        ep.extra["first_contact_geom"] = mujoco.mj_id2name(
                            m, mujoco.mjtObj.mjOBJ_GEOM, c.geom2 if c.geom1 == obs else c.geom1)
                    ep.truth_peak = max(ep.truth_peak, float(fr6[0]))
        if t < WARMUP:
            continue
        ts = T0 + t
        q = d.qpos[:2] + nrng.normal(0, 0.001, 2)
        f = d.sensordata[0:3] + nrng.normal(0, 0.8, 3)
        tq = d.sensordata[3:6] + nrng.normal(0, 0.05, 3)
        bb.log("/joint_states", {"position": q.round(5).tolist(), "velocity": d.qvel[:2].round(4).tolist(),
                                 "effort": d.actuator_force[:2].round(3).tolist()}, t=ts)
        bb.log("/wrist/wrench", {"force": f.round(3).tolist(), "torque": tq.round(4).tolist()}, t=ts)
        bb.log("/tracking", {"error": [round(q1d - q[0], 5), round(q2d - q[1], 5)]}, t=ts)
        res = d.actuator_force[:2] - twin.actuator_force[:2] + nrng.normal(0, 0.3, 2)
        bb.log("/collision_observer", {"residual": res.round(3).tolist()}, t=ts)
        ep.extra["max_residual"] = max(ep.extra.get("max_residual", 0.0), float(abs(res).max()))
        logged += 4
    bb.tick(T0 + WARMUP + duration + 5)
    bb.close()
    ep.incidents = _collect(out)
    ep.expected_messages = logged
    ep.extra["log_span"] = (T0 + WARMUP, T0 + WARMUP + duration)
    return ep


# ---------------------------------------------------------------- falls


def run_fall(seed: int, kind: str, work: Path, duration: float = 9.0) -> Episode:
    rng = random.Random(seed)
    nrng = np.random.default_rng(seed)
    speed = rng.uniform(0.4, 1.2)
    y0 = rng.uniform(-0.5, 0.5)
    nb = rng.randint(2, 5)
    bump_list = []
    for _ in range(nb):
        r = rng.uniform(0.01, 0.025)  # bump height ~0.6 r = 6-15 mm (cables, door sills, pallet straps)
        bx = rng.uniform(-0.35, 0.45)
        bump_list.append(f'<geom type="capsule" fromto="{bx:.3f} -1 {0.5 - 0.4 * r:.4f} {bx:.3f} 1 {0.5 - 0.4 * r:.4f}" '
                         f'size="{r:.4f}" condim="1"/>')
    bumps = "\n".join(bump_list)
    m = mujoco.MjModel.from_xml_string(FALL_XML.format(bumps=bumps, y0=y0))
    d = mujoco.MjData(m)
    stop_x = 0.6 if kind == "safe" else 9.0
    ep = Episode("fall", kind, seed, {"speed": round(speed, 2), "bumps": nb})
    out = work / f"fall_{kind}_{seed}"
    bb = BlackBox(robot={"id": f"sim-amr-{seed}", "model": "MuJoCo AMR"}, out_dir=out,
                  pre_seconds=8, post_seconds=2, background=False, auto_tick=False, reports=False)
    # 100 ms of free fall = a drop of g*t^2/2 = 4.9 cm, the smallest drop worth calling a fall.
    # The 50 ms variant runs alongside so the report can show the trade-off.
    bb.add_trigger(Threshold("free_fall", "/imu", field="linear_acceleration", reduce="norm", op="<", value=3.0,
                             for_seconds=0.10, category="fall", severity="critical"))
    bb.add_trigger(Threshold("free_fall_50ms", "/imu", field="linear_acceleration", reduce="norm", op="<", value=3.0,
                             for_seconds=0.05, category="fall", severity="critical"))
    n_steps = int((WARMUP + duration) / DT)
    logged = 0
    body = mujoco.mj_name2id(m, mujoco.mjtObj.mjOBJ_BODY, "robot")
    for i in range(n_steps):
        t = i * DT
        x = d.qpos[0]
        vx = d.qvel[0]
        target = speed if (t > WARMUP and x < stop_x) else 0.0
        d.xfrc_applied[body, 0] = float(np.clip(120 * (target - vx), -80, 80))
        mujoco.mj_step(m, d)
        if ep.truth_t is None and d.qpos[2] < 0.52 and d.qvel[2] < -0.3 and t >= WARMUP:
            ep.truth_t = T0 + t  # left the platform and is falling
        if t < WARMUP:
            continue
        ts = T0 + t
        acc = d.sensordata[0:3] + nrng.normal(0, 0.15, 3)
        gyro = d.sensordata[3:6] + nrng.normal(0, 0.01, 3)
        bb.log("/imu", {"linear_acceleration": acc.round(4).tolist(), "angular_velocity": gyro.round(4).tolist()}, t=ts)
        if i % 10 == 0:
            bb.log("/odom", {"x": round(float(d.qpos[0]), 4), "vx": round(float(vx), 4)}, t=ts)
            logged += 1
        logged += 1
    bb.tick(T0 + WARMUP + duration + 5)
    bb.close()
    ep.incidents = _collect(out)
    ep.expected_messages = logged
    ep.extra["log_span"] = (T0 + WARMUP, T0 + WARMUP + duration)
    return ep


# ---------------------------------------------------------------- wear -> stall (leading indicators)


def run_wear(seed: int, work: Path) -> Episode:
    """Bearing friction on one joint ramps up until tracking error trips; check the report blames that joint."""
    rng = random.Random(seed)
    nrng = np.random.default_rng(seed)
    joint = rng.choice([0, 1])
    onset = rng.uniform(3.0, 5.0)        # s after logging starts when wear begins
    ramp = rng.uniform(3.0, 6.0)         # s to reach full damping
    max_damp = rng.uniform(60, 120)
    m = mujoco.MjModel.from_xml_string(ARM_XML.format(d1=2, ox=3, oy=3, om=1, fr=0.5))
    d = mujoco.MjData(m)
    period = rng.uniform(4.0, 6.0)
    base_damp = m.dof_damping[:2].copy()
    ep = Episode("wear", "stall", seed, {"joint": joint, "onset_s": round(onset, 2), "ramp_s": round(ramp, 2),
                                         "max_damping": round(max_damp, 1)})
    out = work / f"wear_{seed}"
    bb = BlackBox(robot={"id": f"sim-wear-{seed}"}, out_dir=out, pre_seconds=8, post_seconds=1,
                  background=False, auto_tick=False, reports=True)
    bb.add_trigger(Threshold("stall", "/tracking", field="error", reduce="abs_max", op=">", value=0.12,
                             for_seconds=0.05, category="stall", severity="major"))
    temp = 40.0
    for i in range(int((WARMUP + 16) / DT)):
        t = i * DT
        tl = t - WARMUP
        w = 0.0 if tl < onset else min(1.0, (tl - onset) / ramp)
        m.dof_damping[joint] = base_damp[joint] + w * max_damp
        q1d = 1.2 * math.sin(2 * math.pi * t / period)
        q2d = 0.3 + 0.4 * math.sin(2 * math.pi * t / (period * 0.7))
        d.ctrl[0], d.ctrl[1] = q1d, q2d
        mujoco.mj_step(m, d)
        if t < WARMUP:
            continue
        ts = T0 + t
        q = d.qpos[:2] + nrng.normal(0, 0.001, 2)
        if i % 5 == 0:
            bb.log("/joint_states", {"position": q.round(5).tolist(), "velocity": d.qvel[:2].round(4).tolist(),
                                     "effort": d.actuator_force[:2].round(3).tolist()}, t=ts)
            bb.log("/tracking", {"error": [round(q1d - q[0], 5), round(q2d - q[1], 5)]}, t=ts)
        if i % 50 == 0:  # distractors: unrelated signals that also wander
            temp += nrng.normal(0, 0.15)
            bb.log("/cabinet", {"temp_c": round(temp, 3), "fan_rpm": round(2400 + nrng.normal(0, 40), 1)}, t=ts)
            bb.log("/battery", {"voltage": round(48 + nrng.normal(0, 0.05), 3)}, t=ts)
        if ep.truth_t is None and w > 0:
            ep.truth_t = ts
    bb.close()
    ep.incidents = _collect(out)
    if ep.incidents:
        folder = Path(ep.incidents[0]["folder"])
        man = ep.incidents[0]["manifest"]
        series, _ = load_series(folder, man["trigger"]["time_ns"])
        ind = leading_indicators(series, trigger=man["trigger"])
        ep.extra["indicators"] = [(i["channel"], i["field"], round(i["score"], 1), i["onset_s"]) for i in ind[:5]]
        tag = f"[{joint}]"
        other = f"[{1 - joint}]"
        non_trigger = [i for i in ind if i["channel"] != "/tracking"]
        ep.extra["top1_correct_joint"] = bool(ind) and ind[0]["field"].endswith(tag)
        ep.extra["top_non_trigger_correct_joint"] = bool(non_trigger) and non_trigger[0]["field"].endswith(tag)
        ep.extra["top3_has_joint"] = any(i["field"].endswith(tag) and i["channel"] == "/joint_states" for i in ind[:3])
        ep.extra["wrong_joint_ranked_first"] = bool(ind) and ind[0]["field"].endswith(other)
        ep.extra["top3_distractor"] = any(i["channel"] in ("/cabinet", "/battery") for i in ind[:3])
        ep.extra["warning_s"] = (man["trigger"]["time_ns"] / 1e9) - ep.truth_t
    return ep


# ---------------------------------------------------------------- scoring


def _event_times(ep: Episode, names: Optional[set]) -> List[float]:
    out = []
    for inc in ep.incidents:
        for ev in inc["manifest"]["events"]:
            if names is None or ev["name"] in names:
                out.append(ev["time_ns"] / 1e9)
    return sorted(out)


def score_detection(eps: List[Episode], positive_kinds: set, min_peak: float = 0.0,
                    max_latency: float = 0.5, names: Optional[set] = None) -> Dict[str, Any]:
    """Score with only the triggers in ``names`` (None = all). Events merged into one incident count."""
    tp = fn = fp = tn = 0
    lat: List[float] = []
    coverage_ok = 0
    weak = {"n": 0, "detected": 0}
    complete: List[float] = []
    for ep in eps:
        times = _event_times(ep, names)
        if ep.kind in positive_kinds and ep.truth_t is not None and ep.truth_peak < min_peak:
            weak["n"] += 1
            weak["detected"] += int(any(-0.05 <= tt - ep.truth_t <= max_latency for tt in times))
            continue
        if ep.kind in positive_kinds and ep.truth_t is not None:
            hits = [tt - ep.truth_t for tt in times if -0.05 <= tt - ep.truth_t <= max_latency]
            if hits:
                tp += 1
                lat.append(min(hits) * 1000)
                inc = next((i for i in ep.incidents if i["manifest"]["window"]["start_ns"] / 1e9 <= ep.truth_t
                            <= i["manifest"]["window"]["end_ns"] / 1e9), ep.incidents[0])
                w = inc["manifest"]["window"]
                if w["start_ns"] / 1e9 <= ep.truth_t - 5.0:
                    coverage_ok += 1
                exp = _expected_in_window(ep, w)
                if exp:
                    complete.append(inc["messages"] / exp)
            else:
                fn += 1
            # events long before first contact are false alarms; after it the obstacle is still in play
            fp += sum(1 for tt in times if tt - ep.truth_t < -0.05)
        else:
            fp += len(times)
            tn += int(not times)
    n_pos = tp + fn
    return {
        "episodes": len(eps), "positives": n_pos, "tp": tp, "fn": fn, "fp_incidents": fp, "clean_negatives": tn,
        "recall": tp / n_pos if n_pos else None,
        "negatives": len([e for e in eps if e.kind not in positive_kinds or e.truth_t is None]),
        "latency_ms": _pct(lat), "latencies_ms": lat,
        "pre_window_covers_5s_before": coverage_ok / tp if tp else None,
        "message_completeness_min": min(complete) if complete else None,
        "weak_contacts": weak,
    }


def _expected_in_window(ep: Episode, w: Dict[str, Any]) -> int:
    """Messages the simulation actually logged inside the capture window."""
    lo, hi = ep.extra.get("log_span", (0, 0))
    a, b = max(lo, w["start_ns"] / 1e9), min(hi, w["end_ns"] / 1e9)
    dur = max(0.0, b - a)
    if ep.family == "arm":
        return int(round(dur / DT)) * 4
    if ep.family == "fall":
        return int(round(dur / DT)) + int(round(dur / (DT * 10)))
    return 0


def _pct(xs: List[float]) -> Optional[Dict[str, float]]:
    if not xs:
        return None
    a = np.array(xs)
    return {"p50": float(np.percentile(a, 50)), "p90": float(np.percentile(a, 90)),
            "max": float(a.max()), "mean": float(a.mean())}


def run_all(n_arm: int = 120, n_fall: int = 60, n_wear: int = 30, seed0: int = 1000,
            work: Optional[Path] = None, progress: bool = True) -> Dict[str, Any]:
    tmp = None
    if work is None:
        tmp = tempfile.TemporaryDirectory()
        work = Path(tmp.name)
    rng = random.Random(seed0)
    arm_eps, fall_eps, wear_eps = [], [], []
    for i in range(n_arm):
        kind = rng.choices(["hit", "miss", "clear"], weights=[0.6, 0.2, 0.2])[0]
        arm_eps.append(run_arm(seed0 + i, kind, work))
        if progress and i % 20 == 0:
            print(f"  arm {i}/{n_arm}", flush=True)
    for i in range(n_fall):
        kind = "fall" if i % 2 == 0 else "safe"
        fall_eps.append(run_fall(seed0 + 5000 + i, kind, work))
        if progress and i % 20 == 0:
            print(f"  fall {i}/{n_fall}", flush=True)
    for i in range(n_wear):
        wear_eps.append(run_wear(seed0 + 9000 + i, work))
    arm = score_detection(arm_eps, {"hit"}, min_peak=30.0)
    arm["without_torque_observer"] = {k: v for k, v in score_detection(
        arm_eps, {"hit"}, min_peak=30.0, names={"ft_collision", "joint_collision"}).items() if k != "latencies_ms"}
    arm["torque_observer_only"] = {k: v for k, v in score_detection(
        arm_eps, {"hit"}, min_peak=30.0, names={"torque_residual"}).items() if k != "latencies_ms"}
    clear_res = [e.extra.get("max_residual", 0) for e in arm_eps if e.truth_t is None]
    arm["residual_calibration"] = {"limit_nm": RESIDUAL_LIMIT,
                                   "max_residual_in_contact_free_runs_nm": round(max(clear_res), 2) if clear_res else None}
    fall = score_detection(fall_eps, {"fall"}, names={"free_fall"})
    fall["with_50ms_rule"] = {k: v for k, v in score_detection(fall_eps, {"fall"}, names={"free_fall_50ms"}).items()
                              if k != "latencies_ms"}
    wear_ok = [e for e in wear_eps if e.incidents]
    wear = {
        "episodes": len(wear_eps), "stalls_detected": len(wear_ok),
        "top1_correct_joint": sum(e.extra["top1_correct_joint"] for e in wear_ok) / max(1, len(wear_ok)),
        "top_non_trigger_signal_correct_joint": sum(e.extra["top_non_trigger_correct_joint"] for e in wear_ok) / max(1, len(wear_ok)),
        "wrong_joint_ranked_first": sum(e.extra["wrong_joint_ranked_first"] for e in wear_ok) / max(1, len(wear_ok)),
        "top3_has_joint": sum(e.extra["top3_has_joint"] for e in wear_ok) / max(1, len(wear_ok)),
        "top3_contains_distractor": sum(e.extra["top3_distractor"] for e in wear_ok) / max(1, len(wear_ok)),
        "warning_s": _pct([e.extra["warning_s"] for e in wear_ok]),
        "examples": [{"params": e.params, "indicators": e.extra["indicators"]} for e in wear_ok[:3]],
    }
    hits = [e for e in arm_eps if e.kind == "hit" and e.truth_t is not None]
    by_geom: Dict[str, int] = {}
    for e in hits:
        g = e.extra.get("first_contact_geom", "?")
        by_geom[g] = by_geom.get(g, 0) + 1
    arm["first_contact_by_link"] = by_geom
    arm["hit_episodes_without_contact"] = sum(1 for e in arm_eps if e.kind == "hit" and e.truth_t is None)
    arm["by_trigger"] = _by_trigger(arm_eps)
    def _lat(e: Episode) -> Optional[float]:
        ds = [tt - e.truth_t for tt in _event_times(e, None)]
        ds = [d for d in ds if -0.05 <= d <= 0.5]
        return round(min(ds) * 1000, 1) if ds else None

    arm["peak_force_and_latency"] = [(round(e.truth_peak, 1), _lat(e)) for e in hits]
    out = {"arm": arm, "fall": fall, "wear": wear}
    if tmp:
        tmp.cleanup()
    return out


def _by_trigger(eps: List[Episode]) -> Dict[str, int]:
    c: Dict[str, int] = {}
    for e in eps:
        for i in e.incidents:
            for ev in i["manifest"]["events"]:
                c[ev["name"]] = c.get(ev["name"], 0) + 1
    return c


if __name__ == "__main__":
    import json
    import sys

    n = int(sys.argv[1]) if len(sys.argv) > 1 else 20
    res = run_all(n_arm=n, n_fall=max(4, n // 2), n_wear=max(3, n // 4))
    for k in ("arm", "fall"):
        res[k].pop("latencies_ms", None)
        res[k].pop("peak_force_and_latency", None)
    print(json.dumps(res, indent=2, default=str))
