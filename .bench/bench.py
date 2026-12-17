#!/usr/bin/env python3
# MagicBox 语音链路基准：首音延迟 / 自触发 / ASR 耗时 / overrun / 资源
# 用法: bench.py <tag>
import re, subprocess, sys, threading, time

import rclpy
from std_msgs.msg import String

PCM = '/proc/asound/card0/pcm0p/sub0/status'
WAV = '/userdata/magicbox/.bench/echo_loud.wav'
OUT = '/userdata/magicbox/.bench/%s.txt' % sys.argv[1]
UNIT = 'magicbox-start.service'


def pcm():
    try:
        with open(PCM) as f:
            return f.readline().strip()
    except Exception:
        return 'unavailable'


def journal(pat, secs=400):
    try:
        out = subprocess.run(['journalctl', '-u', UNIT, '--since', '-%ds' % secs, '--no-pager'],
                             capture_output=True, text=True, timeout=25).stdout
        return re.findall(pat, out)
    except Exception:
        return []


def wait_until(pred, timeout):
    end = time.time() + timeout
    while time.time() < end:
        if pred():
            return True
        time.sleep(0.02)
    return False


def settle(idle=2.0, timeout=60.0):
    """等到 PCM 连续 idle 秒没有 RUNNING（其间可有多句连播）"""
    end = time.time() + timeout
    quiet_since = None
    while time.time() < end:
        if 'RUNNING' in pcm():
            quiet_since = None
        else:
            if quiet_since is None:
                quiet_since = time.time()
            elif time.time() - quiet_since >= idle:
                return True
        time.sleep(0.05)
    return False


def main():
    tag = sys.argv[1]
    rclpy.init()
    node = rclpy.create_node('magicbox_bench')
    pub_prompt = node.create_publisher(String, '/prompt_text', 10)
    pub_tts = node.create_publisher(String, '/tts_text', 10)
    hits = []
    node.create_subscription(String, '/prompt_text', lambda m: hits.append((time.time(), m.data)), 10)
    threading.Thread(target=rclpy.spin, args=(node,), daemon=True).start()
    time.sleep(2.5)

    res = []
    def p(s):
        res.append(s)
        print(s, flush=True)

    p('=== bench %s @ %s ===' % (tag, time.strftime('%F %T')))

    # 让采集线程启动（老代码要等一次 TTS "end" 才放开麦克风）
    # 老代码必须收到一次 TTS "end" 才放开麦克风；用 CLI 发布更可靠
    subprocess.run(['ros2', 'topic', 'pub', '--once', '/tts_text',
                    'std_msgs/msg/String', '{data: "end"}'],
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=15)
    time.sleep(1.5)

    # ---------- Phase A: 环境声学负载 ----------
    p('--- Phase A: 外放语音 x5 ---')
    hits.clear()
    t_a = time.time()
    for _ in range(5):
        r = subprocess.run(['aplay', '-D', 'plughw:0,0', WAV],
                           stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, timeout=30)
        time.sleep(4.0)
    time.sleep(3.0)
    p('phase_a_window_s=%.1f aplay_rc=%d' % (time.time() - t_a, r.returncode))
    p('phase_a_asr_results=%d texts=%s' % (len(hits), [h[1][:10] for h in hits]))

    costs = [int(x) for x in journal(r'cost time :(\d+)', 600)]
    p('asr_cost_ms_recent=%s' % costs[-10:])
    p('overruns_5min=%d' % len(journal(r'overrun occurred', 300)))

    # ---------- Phase B: 3 轮问答 ----------
    p('--- Phase B: 3 轮问答 ---')
    for qi, q in enumerate(['用一句话介绍你自己', '今天天气怎么样', '讲个短笑话'], 1):
        settle(2.0, 60)
        hits.clear()
        t0 = time.time()
        pub_prompt.publish(String(data=q))
        ok = wait_until(lambda: 'RUNNING' in pcm(), 30.0)
        if not ok:
            p('q%d first_audio=timeout' % qi)
            continue
        first = time.time() - t0
        settle(2.0, 60)
        total = time.time() - t0
        time.sleep(3.0)
        ext = [(t, d) for (t, d) in hits if d != q and t > t0 + 0.8]
        p('q%d first_audio=%.2fs reply_total=%.2fs self_trigger=%d %s'
          % (qi, first, total, len(ext), [d[:10] for _, d in ext]))

    # ---------- Phase C: 资源 ----------
    p('--- Phase C: 资源 ---')
    for name in ('audio_io', 'qwen_llm'):
        try:
            pid = subprocess.run(['pgrep', '-f', 'install/%s/lib/%s/%s' % (name, name, name)],
                                 capture_output=True, text=True).stdout.split()[0]
            rss = int(re.search(r'VmRSS:\s+(\d+)', open('/proc/%s/status' % pid).read()).group(1)) // 1024
            cpu = subprocess.run(['ps', '-o', '%%cpu=', '-p', pid],
                                 capture_output=True, text=True).stdout.strip()
            p('%s rss_mb=%d cpu_pct=%s' % (name, rss, cpu))
        except Exception as e:
            p('%s metric_error=%s' % (name, e))
    mi = dict(l.split(':') for l in open('/proc/meminfo').read().splitlines() if ':' in l)
    total = int(mi['MemTotal'].split()[0]) // 1024
    avail = int(mi['MemAvailable'].split()[0]) // 1024
    p('mem_used_mb=%d' % (total - avail))

    with open(OUT, 'w') as f:
        f.write('\n'.join(res) + '\n')
    p('=== done %s ===' % time.strftime('%T'))
    node.destroy_node()
    rclpy.shutdown()


if __name__ == '__main__':
    main()
