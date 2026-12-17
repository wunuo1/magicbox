#!/usr/bin/env python3
# TTS 预合成缓存效果：同一构建内 A/B（命中缓存 vs 未命中）
import subprocess, threading, time
import rclpy
from std_msgs.msg import String

PCM = '/proc/asound/card0/pcm0p/sub0/status'


def state():
    try:
        return open(PCM).readline().strip()
    except Exception:
        return ''


def play_time(text, settle=3.0):
    while 'RUNNING' in state():
        time.sleep(0.05)
    time.sleep(settle)
    t0 = time.time()
    pub.publish(String(data=text))
    while time.time() - t0 < 20:
        if 'RUNNING' in state():
            return time.time() - t0
        time.sleep(0.01)
    return -1


rclpy.init()
node = rclpy.create_node('tts_cache_bench')
pub = node.create_publisher(String, '/tts_text', 10)
threading.Thread(target=rclpy.spin, args=(node,), daemon=True).start()
time.sleep(2.0)

print('缓存命中（启动时预合成）:')
for t in ['好的', '我在', '请再说一次']:
    print('  %-6s -> %.3fs' % (t, play_time(t)))

print('未命中（现场合成）:')
for t in ['今天阳光很好', '这是一句新的测试话']:
    print('  %-8s -> %.3fs' % (t, play_time(t)))
    print('  重复一次  -> %.3fs' % play_time(t))

rclpy.shutdown()
