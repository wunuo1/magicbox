# Copyright (c) 2026 MagicBox
#
# 视觉问答「对话」launch（MagicBox 功能卡片用）：
#   mipi_cam(共享内存) -> /hbmem_img
#   hobot_codec        -> /image (jpeg)
#   vlm_chat_server    -> 8092 端口的小网页：左相机画面、右对话，每次提问起一次推理进程
#
# 模型由控制器的 vlm_argv() 从 config.json 里选（vlm_vit_model / vlm_gguf_model /
# vlm_model_type，对应「配置」页里下载并选中的那个），这里只负责传下去。
#
# 为什么不做成常驻的 ROS 订阅式对话：
#  板子上这版 hobot_llamacpp 是「一进程一图一答」的 demo，实时订阅图像(feed_type=1)
#  对中文输出会逐 token 清洗（汉字变 �）；本地图片(feed_type=0)中文正常。
#  所以对话按轮起进程，上下文由 vlm_chat_server 拼进 prompt。

import os

from ament_index_python.packages import get_package_share_directory
from launch import LaunchDescription
from launch.actions import DeclareLaunchArgument, IncludeLaunchDescription
from launch.launch_description_sources import PythonLaunchDescriptionSource
from launch.substitutions import LaunchConfiguration
from launch_ros.actions import Node

MODEL_DIR = os.environ.get('MAGICBOX_VLM_DIR', '/userdata/magicbox/dep/vlm')
# 现在只保留 InternVL3-1B (Q8)；SmolVLM2 系列和 InternVL2.5-1B 已下线（见 README）
DEFAULT_MODEL_ID = 'internvl3-1b'
VIT_DEFAULT = os.path.join(
    MODEL_DIR, DEFAULT_MODEL_ID, 'vit_model_int16_VL3_1B_Instruct_X5.bin')
GGUF_DEFAULT = os.path.join(
    MODEL_DIR, DEFAULT_MODEL_ID, 'qwen2_5_q8_0_InternVL3_1B_Instruct.gguf')


def _include(pkg, launch_file, args=None):
    return IncludeLaunchDescription(
        PythonLaunchDescriptionSource(
            os.path.join(get_package_share_directory(pkg), 'launch', launch_file)),
        launch_arguments=(args or {}).items())


def generate_launch_description():
    width = DeclareLaunchArgument('vlm_image_width', default_value='960')
    height = DeclareLaunchArgument('vlm_image_height', default_value='544')
    device = DeclareLaunchArgument('vlm_video_device', default_value='F37')
    port = DeclareLaunchArgument('vlm_port', default_value='8092')
    turns = DeclareLaunchArgument('vlm_history_turns', default_value='0')
    timeout = DeclareLaunchArgument('vlm_answer_timeout', default_value='150.0')
    system_prompt = DeclareLaunchArgument(
        'vlm_system_prompt', default_value='你是一个中文视觉助手，请用简体中文回答。')
    model_type = DeclareLaunchArgument('vlm_model_type', default_value='1')
    vit = DeclareLaunchArgument('vlm_vit_model', default_value=VIT_DEFAULT)
    gguf = DeclareLaunchArgument('vlm_gguf_model', default_value=GGUF_DEFAULT)
    user_prompt = DeclareLaunchArgument('vlm_user_prompt', default_value='')
    threads = DeclareLaunchArgument('vlm_llm_threads', default_value='6')
    model_label = DeclareLaunchArgument('vlm_model_label', default_value='')
    config_path = DeclareLaunchArgument(
        'vlm_config_path', default_value='/userdata/magicbox/launch/web/config.json')

    shm = _include('hobot_shm', 'hobot_shm.launch.py')

    cam = _include('mipi_cam', 'mipi_cam.launch.py', {
        'mipi_image_width': LaunchConfiguration('vlm_image_width'),
        'mipi_image_height': LaunchConfiguration('vlm_image_height'),
        'mipi_io_method': 'shared_mem',
        'mipi_frame_ts_type': 'realtime',
        'mipi_video_device': LaunchConfiguration('vlm_video_device'),
    })

    codec = _include('hobot_codec', 'hobot_codec_encode.launch.py', {
        'codec_in_mode': 'shared_mem',
        'codec_out_mode': 'ros',
        'codec_in_format': 'nv12',
        'codec_out_format': 'jpeg',
        'codec_sub_topic': '/hbmem_img',
        'codec_pub_topic': '/image',
        'log_level': 'error',
    })

    chat = Node(
        package='magicbox_vlm',
        executable='vlm_chat_server',
        output='screen',
        parameters=[
            {'port': LaunchConfiguration('vlm_port')},
            {'history_turns': LaunchConfiguration('vlm_history_turns')},
            {'answer_timeout': LaunchConfiguration('vlm_answer_timeout')},
            {'system_prompt': LaunchConfiguration('vlm_system_prompt')},
            {'model_type': LaunchConfiguration('vlm_model_type')},
            {'vit_model': LaunchConfiguration('vlm_vit_model')},
            {'gguf_model': LaunchConfiguration('vlm_gguf_model')},
            {'user_prompt': LaunchConfiguration('vlm_user_prompt')},
            {'llm_threads': LaunchConfiguration('vlm_llm_threads')},
            {'model_label': LaunchConfiguration('vlm_model_label')},
            {'config_path': LaunchConfiguration('vlm_config_path')},
        ],
        arguments=['--ros-args', '--log-level', 'warn'],
    )

    return LaunchDescription([
        width, height, device, port, turns, timeout, system_prompt,
        model_type, vit, gguf, user_prompt, threads, model_label, config_path,
        shm, cam, codec, chat,
    ])
