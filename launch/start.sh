#!/bin/bash
# MagicBox 启动入口。
# 这里只做“准备环境 + exec”：进程编排、能力启停、崩溃恢复全部在 launch/start.py 里。
set -e
cd /userdata/magicbox

export ROS_LOG_DIR=/userdata/magicbox/log
export PYTHONUNBUFFERED=1
export RMW_IMPLEMENTATION=rmw_fastrtps_cpp
mkdir -p "$ROS_LOG_DIR"

# 开机灯效：三段提示 source 进度
python3 launch/lamp/power_on_prompt.py --startup_phase 1 || true
source /opt/tros/humble/setup.bash
python3 launch/lamp/power_on_prompt.py --startup_phase 2 || true
source app/ros_ws/install/local_setup.bash
python3 launch/lamp/power_on_prompt.py --startup_phase 3 || true

# 子进程运行环境（必须在 source 之后再追加，否则会被 TROS 覆盖）
export PYTHONPATH="/userdata/magicbox/launch/python-libs${PYTHONPATH:+:$PYTHONPATH}"
export LD_LIBRARY_PATH="/userdata/magicbox/app/ros_ws/install/audio_io/lib${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}"

# 开机提示音不在这里播：由 launch/start.py 播放，和灯效一起（边闪边响）。
echo "MagicBox controller starting (launch/start.py)."
exec python3 -u launch/start.py
