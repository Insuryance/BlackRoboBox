# ROS 2

`rbb ros2 --config blackbox.yaml` starts a node named `robot_blackbox`. It needs
a sourced ROS 2 environment (`rclpy` and `rosidl_runtime_py`). It has been
written for Humble, Iron, Jazzy and Kilted.

```bash
source /opt/ros/jazzy/setup.bash
pip install robot-blackbox
rbb keygen
rbb ros2 --config blackbox.yaml
```

To start it with your bringup, use [`examples/ros2/blackbox.launch.py`](../examples/ros2/blackbox.launch.py)
(it respawns the recorder if it exits).

## What the node does

- Every 2 s it discovers topics. It records the ones listed under `ros2.topics`, or everything when `all_topics: true`.
- It converts each message to a dict (`message_to_ordereddict`). Arrays longer than `max_array` (default 256) are replaced by `{"_truncated_len": N}`, so images and point clouds don't flood the buffer. Set `include_images: true` to keep them.
- It applies `max_rate_hz` per topic, `qos: sensor | reliable`, and an optional `channel` rename.
- It timestamps with the node clock (sim time works). Set `use_header_stamp: true` to use `msg.header.stamp`.
- It subscribes to `/blackbox/trigger` (`std_msgs/String`) for manual triggers.
- It publishes `/blackbox/incident` (`std_msgs/String`, JSON with `incident_id`, `path`, `category`, `severity`, `title`) after each bundle is written.

## Tips

- Trigger fields are paths into the converted message, e.g. `wrench.force` for `geometry_msgs/WrenchStamped`, `effort[2]` for `sensor_msgs/JointState`, `linear_acceleration.z` for `sensor_msgs/Imu`.
- For a safety PLC exposed as a topic, use an `equals` trigger on its stop flag.
- For `nav2` takeovers or recoveries, add an `equals` trigger on your mode topic, or a `threshold` on recovery counts.
- Throttle 1 kHz topics (`max_rate_hz: 200`). Incident analysis rarely needs more than that, and you can keep a longer history in the same memory.

## Run it as a container

```bash
docker build -t blackrobobox:ros2 -f integration/ros2/Dockerfile .          # ROS 2 Jazzy by default
docker build -t blackrobobox:ros2-humble --build-arg ROS_DISTRO=humble -f integration/ros2/Dockerfile .
docker run --rm --net=host --ipc=host \
  -v $PWD/blackbox.yaml:/config/blackbox.yaml:ro -v $PWD/incidents:/data/incidents \
  blackrobobox:ros2 ros2 --config /config/blackbox.yaml
```

`--net=host --ipc=host` let DDS discover your topics like any native node. The image's
entrypoint is `rbb`, so `docker run ... blackrobobox:ros2 verify /data/incidents` works too.

## How this is tested

Every CI run starts the real node inside the official `ros:jazzy` image and drives it with
real publishers (`integration/ros2/live_test.sh`): JointState at 100 Hz, a WrenchStamped force
spike to 150 N, a mode topic, a manual trigger on `/blackbox/trigger`, then Ctrl-C. It asserts
that both incidents were written, signed and verifiable, that the collision holds several
seconds of joint history, that the announcement arrived on `/blackbox/incident`, and that the
node exits cleanly. Use `integration/ros2/live.yaml` as a minimal starting config.
