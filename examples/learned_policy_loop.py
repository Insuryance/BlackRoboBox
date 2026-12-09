"""Black box around a learned-policy (VLA / diffusion / ACT) control loop.

Records observations, actions and policy confidence, fires when the policy
gets unsure or the arm is overloaded, and turns any crash into an incident.
Works the same with LeRobot, openpi or your own stack: log plain dicts.

    python examples/learned_policy_loop.py
"""

import random

from robot_blackbox import BlackBox, Custom, Threshold

POLICY = "pick-vla-v3.2"

bb = BlackBox(
    robot={"id": "so101-lab-2", "model": "SO-101", "policy_version": POLICY},
    pre_seconds=10,
    post_seconds=2,
    out_dir="incidents",
    auto_tick=False,
    background=False,
)
bb.add_trigger(Threshold("policy_unsure", "/policy", field="confidence", op="<", value=0.4,
                         for_seconds=0.3, category="policy_anomaly", severity="minor"))
bb.add_trigger(Threshold("joint_overload", "/obs", field="state.effort", reduce="abs_max", op=">", value=4.5,
                         category="fault", severity="major"))
bb.add_trigger(Custom("action_nan", "/policy", fn=lambda m: "NaN in action" if any(a != a for a in m["action"]) else None,
                      category="policy_anomaly", severity="major"))


class FakePolicy:
    """Stand-in for your model: confidence decays as the scene drifts."""

    def __call__(self, obs, step):
        conf = max(0.05, 0.95 - max(0, step - 700) * 0.004 + random.gauss(0, 0.02))
        return [random.gauss(0, 0.1) for _ in range(6)], conf


policy = FakePolicy()
t0 = 1_760_000_000.0
hz = 30
with bb:  # an exception inside this block is recorded as a "fault" incident
    for step in range(1200):
        t = t0 + step / hz
        obs = {"state": {"position": [random.gauss(0, 0.2) for _ in range(6)],
                         "effort": [random.gauss(1.0, 0.3) for _ in range(6)]},
               "camera_frame_id": step}  # log a frame index, keep images in your dataset
        action, conf = policy(obs, step)
        bb.log("/obs", obs, t=t)
        bb.log("/policy", {"model": POLICY, "action": action, "confidence": round(conf, 3)}, t=t)

for folder in bb.incidents:
    print("incident:", folder.name)
