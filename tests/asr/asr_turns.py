#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Replay an ASR multi-turn WAV pair through the installed audio_io selftest path.

The input is one fixed pair: 5.6 s long phrase + 1.5 s silence + 1.2 s short
phrase + 1.5 s silence (16 kHz mono s16le). audio_io repeats that pair 10 times
while a mock LLM node (/pcm_probe) answers every /prompt_text with "end".
Expected: 20 prompts, alternating a long reply containing "介绍" and "感兴趣"
and a short reply containing only "介绍".

Device-only: requires a private ROS domain, the production voice idle, the built
audio_io under app/ros_ws/install and the ASR/TTS/KWS model assets. See
tests/asr/README.md. Nothing is written into the repository; logs go to
MAGICBOX_TEST_ARTIFACTS (default /userdata/magicbox-tests/asr).

Usage:
    MB_ASR_SELFTEST_SLEEP_MS=40 python3 -B tests/asr/asr_turns.py <pair.wav> 0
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

PRODUCT_ROOT = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(PRODUCT_ROOT / "launch"))
import start  # noqa: E402

DEFAULT_ARTIFACTS = "/userdata/magicbox-tests/asr"


def _check_private_ros_domain():
    if os.getenv('ROS_DOMAIN_ID', '0') == '0' or os.getenv('ROS_LOCALHOST_ONLY') != '1':
        raise SystemExit('Use a private ROS_DOMAIN_ID (non-zero) and ROS_LOCALHOST_ONLY=1')


def main():
    _check_private_ros_domain()
    if len(sys.argv) < 2:
        raise SystemExit('usage: asr_turns.py <wav> [wake_required:0|1]')
    wav = pathlib.Path(sys.argv[1])
    if not wav.is_file():
        raise SystemExit('WAV not found: %s' % wav)
    wake_required = bool(int(sys.argv[2])) if len(sys.argv) > 2 else False
    state = json.load(urllib.request.urlopen('http://127.0.0.1:8091/api/state'))
    if state.get('mode') != 'idle':
        raise SystemExit('controller is not idle: %r' % state.get('mode'))

    artifacts = pathlib.Path(os.getenv('MAGICBOX_TEST_ARTIFACTS') or DEFAULT_ARTIFACTS).expanduser()
    artifacts.mkdir(parents=True, exist_ok=True)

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
    # start.audio_env() reads os.environ["MB_STRESS_DIR"] to derive its stress
    # dump path; point it at the artifact dir so dumps never land in the repo.
    os.environ['MB_STRESS_DIR'] = str(artifacts)
    env.update(start.audio_env())
    env.update({
        'MB_STRESS_MUTE_MIC': '1',
        'MB_ASR_SELFTEST_WAV': str(wav),
        'MB_ASR_SELFTEST_FRAME': '640',
        'MB_ASR_SELFTEST_REPEAT': '10',
        'MB_STRESS_DIR': str(artifacts),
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
    out = pathlib.Path(os.environ.get('VTN_REGRESSION_LOG') or (artifacts / 'asr_turns.log'))
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(text + '\n', encoding='utf-8')
    print('full log ->', out)
    expected = len(prompts) == 20 and all(
        '介绍' in line and (('感兴趣' in line) == (i % 2 == 0))
        for i, line in enumerate(prompts))
    faults = ['NOFINAL', 'FINALTIMEOUT', 'AUDIO CRASH', 'session already active', '落后实时']
    return 0 if rc == 0 and finished and expected and not any(k in text for k in faults) else 1


if __name__ == '__main__':
    raise SystemExit(main())
