from launch import LaunchDescription
from launch.actions import ExecuteProcess, IncludeLaunchDescription
from launch.launch_description_sources import PythonLaunchDescriptionSource
from launch.substitutions import PathJoinSubstitution
from launch_ros.actions import Node
from launch_ros.substitutions import FindPackageShare


def generate_launch_description():
    hand_gesture_launch = IncludeLaunchDescription(
        PythonLaunchDescriptionSource(
            PathJoinSubstitution([
                FindPackageShare('hand_gesture_detection'),
                'launch',
                'hand_gesture_fusion.launch.py',
            ])
        )
    )

    gesture_game_server = Node(
        package='gesture_game_web',
        executable='gesture_game_server',
        name='gesture_game_server',
        output='screen',
        parameters=[{
            'topic': '/tros_perc_fusion',
            'http_port': 8088,
            'ws_port': 8765,
        }],
        arguments=[
            '--ros-args',
            '--log-level',
            'WARN',
    ]
    )

    return LaunchDescription([
        hand_gesture_launch,
        gesture_game_server,
    ])
