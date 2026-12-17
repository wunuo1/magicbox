from launch import LaunchDescription
from launch.actions import DeclareLaunchArgument
from launch.substitutions import LaunchConfiguration
from launch_ros.actions import Node


def generate_launch_description():
    port = LaunchConfiguration('port')
    return LaunchDescription([
        DeclareLaunchArgument('port', default_value='8081',
                              description='HTTP 服务端口'),
        Node(
            package='magicbox_voice_web',
            executable='voice_web_node',
            name='voice_web_node',
            output='screen',
            parameters=[{
                'port': port,
                'asr_topic': '/prompt_text',
                'reply_topic': '/tts_text',
            }],
        ),
    ])
