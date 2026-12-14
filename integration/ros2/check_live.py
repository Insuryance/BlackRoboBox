"""Assertions for the live ROS 2 test: what a robot team would check by hand."""

import sys
from pathlib import Path

from robot_blackbox.bundle import find_bundles, iter_messages, load_manifest

root, topic_file, node_exit = Path(sys.argv[1]), Path(sys.argv[2]), int(sys.argv[3])
problems = []
bundles = find_bundles(root)
manifests = {load_manifest(b)["trigger"]["name"]: (b, load_manifest(b)) for b in bundles}
print("incidents:", {k: v[1]["severity"] for k, v in manifests.items()})

if node_exit != 0:
    problems.append(f"rbb ros2 exited with {node_exit} on Ctrl-C (expected 0)")
for name in ("collision", "ci_manual"):
    if name not in manifests:
        problems.append(f"no '{name}' incident")

if "collision" in manifests:
    b, m = manifests["collision"]
    counts = {}
    for ch, _t, _data in iter_messages(b):
        counts[ch] = counts.get(ch, 0) + 1
    print("collision channels:", counts)
    if counts.get("/joint_states", 0) < 200:
        problems.append(f"expected several seconds of /joint_states before the collision, got {counts.get('/joint_states', 0)}")
    if m["trigger"].get("value", 0) < 140:
        problems.append(f"collision value {m['trigger'].get('value')} should be ~150 N")
    if m["robot"]["id"] != "ci-ros2" or m["context"].get("mode") != "autonomous":
        problems.append("robot identity or context missing")
    if not (b / "report.html").exists():
        problems.append("report.html missing")
    sample = next((d for ch, _t, d in iter_messages(b) if ch == "/joint_states"), None)
    if not sample or sample.get("name") != ["j1", "j2"]:
        problems.append(f"JointState not converted to a dict as expected: {sample}")

text = topic_file.read_text(errors="replace") if topic_file.exists() else ""
if "incident_id" not in text:
    problems.append("/blackbox/incident announcement not received")

if problems:
    print("LIVE ROS 2 TEST FAILED:\n  " + "\n  ".join(problems))
    sys.exit(1)
print("LIVE ROS 2 TEST PASSED")
