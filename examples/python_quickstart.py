"""Add a black box to any Python control loop in 6 lines.

    python examples/python_quickstart.py
"""

import math
import random
import time

from robot_blackbox import BlackBox, Equals, Threshold

bb = BlackBox(robot={"id": "arm-07", "model": "UR10e"}, pre_seconds=5, post_seconds=2, out_dir="incidents")
bb.add_trigger(Threshold("collision", "/wrench", field="force", reduce="norm", op=">", value=80,
                         category="collision", severity="critical"))
bb.add_trigger(Equals("e_stop", "/safety", field="estop", value=True, category="e_stop"))
bb.set_context(mode="autonomous", task="palletizing")

start = time.time()
estop = False
while time.time() - start < 8:
    t = time.time() - start
    q = [math.sin(t + j) for j in range(6)]
    force = [random.gauss(0, 1), random.gauss(0, 1), -9.8]
    if 6.0 < t < 6.05:
        force[0] = 120.0          # something hit the tool
        estop = True
    bb.log("/joint_states", {"position": q})
    bb.log("/wrench", {"force": force})
    bb.log("/safety", {"estop": estop})
    time.sleep(0.01)              # 100 Hz

for folder in bb.close():
    print("incident:", folder / "report.html")
