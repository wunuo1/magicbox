#!/usr/bin/env python3
# Phase A 专项：外放响一点的语音，统计 ASR 段数/耗时/overrun
import re, subprocess, sys, threading, time
import rclpy
from std_msgs.msg import String

WAV = '/userdata/magicbox/.bench/echo_loud.wav'
N = int(sys.argv[1]) if len(sys.argv) > 1 else 3


def journal(pat, secs=180):
    out = subprocess.run(['journalctl', '-u', 'magicbox-start.service',
                          '--since', '-%ds' % secs, '--no-pager'],
                         capture_output=True, text=True, timeout=25).stdout
    return re.findall(pat, out)


def main():
    rclpy.init()
    node = rclpy.create_node('bench_a')
    pub = node.create_publisher(String, '/tts_text', 10)
    threading.Thread(target=rclpy.spin, args=(node,), daemon=True).start()
    time.sleep(2.0)
    pub.publish(String(data='end'))   # 老代码：放开麦克风
    time.sleep(2.0)

    t0 = time.time()
    for i in range(N):
        subprocess.run(['aplay', '-D', 'plughw:0,0', WAV],
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=30)
        time.sleep(4.0)
    time.sleep(3.0)

    costs = [int(x) for x in journal(r'cost time :(\d+)', 180)]
    over = len(journal(r'overrun occurred', 180))
    print('window=%.1fs asr_segments=%d overruns=%d' % (time.time() - t0, len(costs), over))
    print('asr_cost_ms=%s' % costs)
    if costs:
        print('median=%d max=%d' % (sorted(costs)[len(costs) // 2], max(costs)))
    rclpy.shutdown()


if __name__ == '__main__':
    main()
