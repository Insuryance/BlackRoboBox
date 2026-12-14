"""A simulated mobile manipulator that hits an unexpected obstacle.

Runs in about a second (simulated time, no sleeping) and produces a real,
signed incident bundle so you can see what Robot Black Box gives you.
"""

from __future__ import annotations

import math
import random
import time
from pathlib import Path
from typing import Optional

from .recorder import BlackBox
from .signing import generate_keypair
from .triggers import Equals, Stale, Threshold

HZ = 100
DURATION = 30.0
OBSTACLE_T = 21.6   # a tote left in the workcell starts to occlude the target
CONTACT_T = 23.8    # the gripper hits it
ESTOP_DELAY = 0.14  # safety PLC trips the e-stop


def run_demo(out_dir: Path = Path("incidents"), seed: int = 7, sign: bool = True) -> Optional[Path]:
    rng = random.Random(seed)  # nosec B311 - simulated sensor noise, not security
    out_dir = Path(out_dir)
    key_path = out_dir / ".keys" / "demo-robot.pem"
    if sign and not key_path.exists():
        generate_keypair(key_path)

    bb = BlackBox(
        robot={
            "id": "mm-042",
            "model": "Demo Mobile Manipulator",
            "manufacturer": "Example Robotics",
            "software_version": "2.14.0",
            "policy_version": "pick-vla-v3.2",
            "site": "Warehouse B, cell 4",
            "fleet": "pilot-eu",
        },
        out_dir=out_dir,
        pre_seconds=15,
        post_seconds=3,
        signing_key=str(key_path) if sign else None,
        background=False,
        auto_tick=False,
    )
    bb.add_trigger(Threshold("collision", "/wrist/wrench", field="force", reduce="norm", op=">", value=80,
                             category="collision", severity="critical"))
    bb.add_trigger(Equals("e_stop", "/safety/state", field="estop", value=True,
                          category="e_stop", severity="major"))
    bb.add_trigger(Threshold("human_too_close", "/perception/humans", field="nearest_m", op="<", value=0.5,
                             category="near_miss", severity="major"))
    bb.add_trigger(Stale("controller_heartbeat", "/controller/heartbeat", timeout=0.5, severity="major"))
    bb.set_context(mode="autonomous", task="pick tote SKU-88213", operator="remote-ops-3", shift="night")

    t_start = time.time() - DURATION
    estop = False
    phase = 0.0
    for i in range(int(DURATION * HZ)):
        t = i / HZ
        ts = t_start + t
        if estop and t > CONTACT_T + ESTOP_DELAY + 0.4:
            # robot is stopped; keep logging state at a lower rate
            if i % 10:
                continue
        speed = 0.0 if estop else 1.0
        phase += speed * 2 * math.pi * 0.25 / HZ

        # obstacle: rising tracking error and falling policy confidence before contact
        occl = 0.0 if t < OBSTACLE_T else min(1.0, (t - OBSTACLE_T) / (CONTACT_T - OBSTACLE_T))
        pos = [round(0.6 * math.sin(phase + j * 0.7) + (0.05 * occl if j == 2 else 0), 5) for j in range(6)]
        vel = [round(speed * 0.6 * 2 * math.pi * 0.25 * math.cos(phase + j * 0.7), 5) for j in range(6)]
        effort = [round(8 + 3 * math.sin(phase + j) + rng.gauss(0, 0.25) + (14 * occl ** 2 if j == 2 else 0), 4)
                  for j in range(6)]
        bb.log("/joint_states", {"name": [f"joint_{j + 1}" for j in range(6)],
                                 "position": pos, "velocity": vel, "effort": effort}, t=ts)

        force = [rng.gauss(0, 1.2), rng.gauss(0, 1.2), -9.0 + rng.gauss(0, 1.0)]
        if CONTACT_T <= t < CONTACT_T + 0.18:
            k = (t - CONTACT_T) / 0.18
            force[0] += 132 * math.sin(math.pi * k)
            force[2] -= 40 * math.sin(math.pi * k)
        elif t >= OBSTACLE_T and t < CONTACT_T:
            force[0] += 9 * occl ** 3
        bb.log("/wrist/wrench", {"force": [round(f, 3) for f in force],
                                 "torque": [round(rng.gauss(0, 0.05), 4) for _ in range(3)]}, t=ts)

        if i % 5 == 0:  # 20 Hz policy
            conf = 0.93 + rng.gauss(0, 0.012) - 0.42 * occl
            bb.log("/policy/output", {"model": "pick-vla-v3.2", "confidence": round(conf, 4),
                                      "action_norm": round(0.8 * speed + rng.gauss(0, 0.02), 4),
                                      "grasp_state": "approach" if t < CONTACT_T else "blocked"}, t=ts)
        if i % 10 == 0:  # 10 Hz
            nearest = 3.2 - (1.9 * min(1.0, max(0.0, (t - 18) / 5)) if t > 18 else 0) + rng.gauss(0, 0.03)
            bb.log("/perception/humans", {"count": 1 if t > 18 else 0, "nearest_m": round(nearest, 3)}, t=ts)
            bb.log("/base/odom", {"vx": round(0.0 if estop else 0.05 * math.sin(t / 3), 4), "wz": 0.0}, t=ts)
            bb.log("/controller/heartbeat", {"seq": i // 10, "loop_ms": round(9.6 + rng.gauss(0, 0.3), 3)}, t=ts)
        if i % 100 == 0:  # 1 Hz
            bb.log("/battery", {"soc": round(0.81 - t * 0.0004, 4), "voltage": round(48.2 - t * 0.003, 3),
                                "current": round(6.5 + (4 if CONTACT_T <= t < CONTACT_T + 0.5 else 0), 2)}, t=ts)

        if not estop and t >= CONTACT_T + ESTOP_DELAY:
            estop = True
        if i % 2 == 0:
            bb.log("/safety/state", {"estop": estop, "speed_scale": 0.0 if estop else 1.0,
                                     "protective_stop": estop}, t=ts)

    bb.tick(t_start + DURATION)
    folders = bb.close()
    return folders[0] if folders else None
