# Copyright (c) 2024，D-Robotics.
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

import os

from launch import LaunchDescription
from launch_ros.actions import Node
from launch_ros.parameter_descriptions import ParameterValue

from launch.actions import DeclareLaunchArgument, IncludeLaunchDescription
from launch.launch_description_sources import PythonLaunchDescriptionSource
from launch.substitutions import LaunchConfiguration
from ament_index_python import get_package_share_directory


def generate_launch_description():
    # 舵机中位（PWM 占空比），控制台「配置 -> 功能配置 -> 手势控制」里改；
    # 不传就用驱动里的默认值
    left_duty_arg = DeclareLaunchArgument(
        'left_duty', default_value='9.0',
        description='左腿舵机中位（PWM 占空比 0~100）')
    right_duty_arg = DeclareLaunchArgument(
        'right_duty', default_value='7.0',
        description='右腿舵机中位（PWM 占空比 0~100）')

    gesture_control_node = Node(
        package='gesture_interaction',
        executable='gesture_interaction',
        output='screen',
        parameters=[
            {"need_exchange": True},
            {"left_duty": ParameterValue(LaunchConfiguration('left_duty'), value_type=float)},
            {"right_duty": ParameterValue(LaunchConfiguration('right_duty'), value_type=float)},
        ],
        arguments=['--ros-args', '--log-level', 'error']
    )

    hand_gesture_det_node = IncludeLaunchDescription(
        PythonLaunchDescriptionSource(
            os.path.join(
                get_package_share_directory('hand_gesture_detection'),
                'launch/hand_gesture_fusion.launch.py'))
    )

    return LaunchDescription([
        left_duty_arg,
        right_duty_arg,
        hand_gesture_det_node,
        gesture_control_node
    ])