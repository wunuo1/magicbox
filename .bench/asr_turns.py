#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Run in a private ROS domain with idle controller and real RDK audio SDK.

Usage: python3 .bench/asr_turns.py /path/to/paired.wav 0
Each pair: long_5.6s.raw, 1.5s zeros, short_1.2s.raw, 1.5s zeros (16 kHz s16le).
Set MB_ASR_SELFTEST_SLEEP_MS=40 or 20; VTN_REGRESSION_LOG must be private.
"""
import json
import os
import pathlib
import signal
import subprocess as sp
import sys
import threading
import time
import urllib.request

import rclpy
from std_msgs.msg import String

sys.path.insert(0, '/userdata/magicbox/launch')
import start  # noqa: E402


def main():
    if os.getenv('ROS_DOMAIN_ID','0') == '0' or os.getenv('ROS_LOCALHOST_ONLY') != '1':
        raise SystemExit('Use a private ROS_DOMAIN_ID and ROS_LOCALHOST_ONLY=1')
    if not os.getenv('VTN_REGRESSION_LOG'):
        raise SystemExit('Set VTN_REGRESSION_LOG to a private log path')
    if len(sys.argv) < 2:
        raise SystemExit('usage: asr_turns.py <wav> [wake_required:0|1]')
    wav = pathlib.Path(sys.argv[1])
    wake_required = bool(int(sys.argv[2])) if len(sys.argv) > 2 else False
    state = json.load(urllib.request.urlopen('http://127.0.0.1:8091/api/state'))
    if state.get('mode') != 'idle':
        raise SystemExit('controller is not idle: %r' % state.get('mode'))

    rclpy.init()
    node = rclpy.create_node('pcm_probe')
    prompts = []
    pub = node.create_publisher(String, '/tts_text', 10)

    def reply(m):
        prompts.append(m.data)
        pub.publish(String(data='end'))

    node.create_subscription(String, '/prompt_text', reply, 10)
    logs = []
    # Keep the process alive (wait_for_llm=true in the production argv).
    args = []
    for a in start.audio_argv():
        if a.startswith('speaker_volume:='):
            a = 'speaker_volume:=0'
        elif a.startswith('llm_node_name:='):
            a = 'llm_node_name:=/pcm_probe'
        elif a.startswith('continuous_wake_mode:='):
            a = 'continuous_wake_mode:=%s' % ('True' if wake_required else 'False')
        args.append(a)
    env = dict(os.environ)
    env.update(start.audio_env())
    env.update({
        'MB_STRESS_MUTE_MIC': '1',
        'MB_ASR_SELFTEST_WAV': str(wav),
        'MB_ASR_SELFTEST_FRAME': '640',
        'MB_ASR_SELFTEST_REPEAT': '10',
        'MB_STRESS_DIR': '/userdata/magicbox/audio_test',
        'MB_ASR_DEBUG': '1',
    })
    proc = sp.Popen(args, env=env, stdout=sp.PIPE, stderr=sp.STDOUT)

    def logger():
        for raw in proc.stdout:
            line = raw.decode(errors='replace').rstrip()
            logs.append(line)
            if any(t in line for t in ('asr_ready ->', '自测：', 'recv cmd',
                                       'PHASE\taudio=', 'SESSION', 'NOFINAL',
                                       'AUDIO CRASH', 'ERROR', 'error')):
                print(line[-200:], flush=True)

    th = threading.Thread(target=logger, daemon=True)
    th.start()
    deadline = time.monotonic() + 240
    finished = False
    try:
        while time.monotonic() < deadline and proc.poll() is None:
            rclpy.spin_once(node, timeout_sec=0.05)
            if any('自测：第 10/10 遍灌完' in l for l in logs):
                finished = True
                # Allow any final ASR callback to drain.
                for _ in range(180):
                    rclpy.spin_once(node, timeout_sec=0.05)
                break
    finally:
        if proc.poll() is None:
            proc.send_signal(signal.SIGINT)
        rc = proc.wait(timeout=30)
        th.join(timeout=3)
        node.destroy_node()
        rclpy.shutdown()

    # A human-readable summary used by the report.
    text = '\n'.join(logs)
    print('RESULT_JSON=' + json.dumps({
        'wav': str(wav),
        'wake_required': wake_required,
        'finished': finished,
        'exit': rc,
        'prompts': prompts,
        'asr_ready': 'asr_ready -> true' in text,
        'selftest_started': '自测：把 ' in text,
        'selftest_finished': '遍灌完' in text,
        'crash': 'AUDIO CRASH' in text,
        'nofinal': 'NOFINAL' in text,
        'session_count': text.count('SESSION'),
        'asr_phases': [l for l in logs if 'PHASE\taudio=' in l],
    }, ensure_ascii=False))
    out = pathlib.Path(os.environ.get('VTN_REGRESSION_LOG', '/tmp/vtn_audio_regression.log'))
    out.write_text(text + '\n', encoding='utf-8')
    print('full log ->', out)
    expected = len(prompts) == 20 and all(
        '介绍' in line and (('感兴趣' in line) == (i % 2 == 0))
        for i, line in enumerate(prompts))
    faults = ['NOFINAL', 'FINALTIMEOUT', 'AUDIO CRASH', 'session already active', '落后实时']
    return 0 if rc == 0 and finished and expected and not any(k in text for k in faults) else 1


if __name__ == '__main__':
    raise SystemExit(main())
