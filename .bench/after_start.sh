#!/bin/bash
# 启动服务并验证：麦克风采集是否自动启动（无需再发布 TTS "end"）
source /opt/tros/humble/setup.bash
source /userdata/magicbox/app/ros_ws/install/local_setup.bash
export RMW_IMPLEMENTATION=rmw_cyclonedds_cpp

systemctl start magicbox-start.service
echo "service=$(systemctl is-active magicbox-start.service)" > /tmp/after_state.log
for i in $(seq 1 24); do
  s=$(head -1 /proc/asound/card0/pcm0c/sub0/status 2>/dev/null)
  echo "t=$i capture_state=$s" >> /tmp/after_state.log
  sleep 0.5
done
echo "=== 采集线程就绪判定结束 ===" >> /tmp/after_state.log
