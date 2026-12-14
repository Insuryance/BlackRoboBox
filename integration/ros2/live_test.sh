#!/usr/bin/env bash
# Live ROS 2 integration test: a real rclpy node, real topics, real triggers.
# Runs inside a ROS 2 environment (CI uses the official ros:jazzy image):
#   bash integration/ros2/live_test.sh
set -eo pipefail
source /opt/ros/${ROS_DISTRO:-jazzy}/setup.bash
set -u
HERE="$(cd "$(dirname "$0")" && pwd)"
WORK="$(mktemp -d)"
cd "$WORK"
export ROS_DOMAIN_ID=${ROS_DOMAIN_ID:-42}

echo "== starting rbb ros2"
rbb ros2 --config "$HERE/live.yaml" > node.log 2>&1 &
NODE=$!
ros2 topic echo --once /blackbox/incident std_msgs/msg/String > incident_topic.txt 2>&1 &
ECHO=$!

echo "== publishing robot topics"
ros2 topic pub -r 100 /joint_states sensor_msgs/msg/JointState \
  "{name: [j1, j2], position: [0.1, 0.2], velocity: [0.0, 0.0], effort: [1.5, 2.5]}" > /dev/null 2>&1 &
P1=$!
ros2 topic pub -r 50 /wrench geometry_msgs/msg/WrenchStamped "{wrench: {force: {x: 1.0, y: 0.0, z: -9.8}}}" > /dev/null 2>&1 &
P2=$!
ros2 topic pub -r 10 /mode std_msgs/msg/String "{data: autonomous}" > /dev/null 2>&1 &
P3=$!
sleep 10   # discovery (every 2 s) and 5 s of pre-trigger history

echo "== collision: a 150 N force spike"
kill $P2; wait $P2 2>/dev/null || true
ros2 topic pub -t 10 -r 50 /wrench geometry_msgs/msg/WrenchStamped "{wrench: {force: {x: 150.0, y: 0.0, z: -9.8}}}" > /dev/null 2>&1
ros2 topic pub -r 50 /wrench geometry_msgs/msg/WrenchStamped "{wrench: {force: {x: 1.0, y: 0.0, z: -9.8}}}" > /dev/null 2>&1 &
P2=$!
sleep 8    # post window, then cooldown

echo "== manual trigger from the command line"
ros2 topic pub --once /blackbox/trigger std_msgs/msg/String "{data: ci_manual}" > /dev/null 2>&1
sleep 5

echo "== stopping (Ctrl-C) the node"
kill -INT $NODE
NODE_EXIT=0; wait $NODE || NODE_EXIT=$?
kill $P1 $P2 $P3 $ECHO 2>/dev/null || true
echo "--- node log"; tail -20 node.log
echo "--- /blackbox/incident"; cat incident_topic.txt || true

rbb ls incidents
rbb verify incidents
python3 "$HERE/check_live.py" incidents incident_topic.txt "$NODE_EXIT"
