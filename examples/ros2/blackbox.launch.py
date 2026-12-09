"""ROS 2 launch file: start the black box next to your robot bringup.

    ros2 launch examples/ros2/blackbox.launch.py config:=/path/to/blackbox.yaml
"""

from launch import LaunchDescription
from launch.actions import DeclareLaunchArgument, ExecuteProcess
from launch.substitutions import LaunchConfiguration


def generate_launch_description():
    return LaunchDescription([
        DeclareLaunchArgument("config", default_value="blackbox.yaml"),
        ExecuteProcess(
            cmd=["rbb", "ros2", "--config", LaunchConfiguration("config")],
            output="screen",
            respawn=True,  # the recorder should always be running
        ),
    ])
