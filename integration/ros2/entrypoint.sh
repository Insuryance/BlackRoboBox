#!/usr/bin/env bash
# Source ROS 2, then hand all arguments to rbb (so `docker run IMAGE ls`, `... verify`, `... ros2 --config X` all work).
set -e
source "/opt/ros/${ROS_DISTRO}/setup.bash"
exec rbb "$@"
