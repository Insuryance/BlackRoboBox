# Robot Black Box for ROS 2, as a container next to your robot's other nodes.
#
#   docker build -t blackrobobox:ros2 -f integration/ros2/Dockerfile .
#   docker run --rm --net=host --ipc=host \
#     -v $PWD/blackbox.yaml:/config/blackbox.yaml:ro -v $PWD/incidents:/data/incidents \
#     blackrobobox:ros2 ros2 --config /config/blackbox.yaml
#
# --net=host and --ipc=host let DDS discover the robot's topics like a native node.
ARG ROS_DISTRO=jazzy
FROM ros:${ROS_DISTRO}
RUN apt-get update && apt-get install -y --no-install-recommends python3-pip \
    && rm -rf /var/lib/apt/lists/*
COPY pyproject.toml README.md LICENSE /opt/blackrobobox/
COPY src /opt/blackrobobox/src
RUN pip install --no-cache-dir --break-system-packages /opt/blackrobobox
WORKDIR /data
COPY integration/ros2/entrypoint.sh /entrypoint.sh
ENTRYPOINT ["/entrypoint.sh"]
CMD ["ros2", "--config", "/config/blackbox.yaml"]
