#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Single-pass audio_io regression probe with a mock LLM node and a WAV feed.

Starts the installed audio_io with speaker_volume=0, mutes the real microphone
input and feeds one WAV through the MB_ASR_SELFTEST_WAV path. It does not start
the production controller, cloud LLM or TTS output. The exit code is the
audio_io exit code; RESULT_JSON and the saved log summarise what happened
(prompt texts, ASR phases, sessions, crashes). It does not assert transcript
content by itself.

Device-only: requires a private ROS domain, the production voice idle, the built
audio_io under app/ros_ws/install and the ASR/TTS/KWS model assets. See
tests/asr/README.md. Nothing is written into the repository; logs go to
MAGICBOX_TEST_ARTIFACTS (default /userdata/magicbox-tests/asr).

Usage:
    python3 -B tests/asr/vtn_audio_regression.py <wav> [wake_required:0|1]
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
        raise SystemExit('usage: vtn_audio_regression.py <wav> [wake_required:0|1]')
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
    sub = node.create_subscription(String, '/prompt_text', lambda m: prompts.append(m.data), 10)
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
        'MB_STRESS_DIR': str(artifacts),
        'MB_ASR_DEBUG': '1',
    })
    proc = sp.Popen(args, env=env, stdout=sp.PIPE, stderr=sp.STDOUT)

    def logger():
        for raw in proc.stdout:
            line = raw.decode(errors='replace').rstrip()
            logs.append(line)
            if any(t in line for t in ('asr_ready ->', '自测：', 'recv cmd',
                                       'PHASE audio=', 'SESSION', 'NOFINAL',
                                       'AUDIO CRASH', 'ERROR', 'error')):
                print(line[-200:], flush=True)

    th = threading.Thread(target=logger, daemon=True)
    th.start()
    deadline = time.monotonic() + 100
    finished = False
    try:
        while time.monotonic() < deadline and proc.poll() is None:
            rclpy.spin_once(node, timeout_sec=0.05)
            if any('自测：第 1/1 遍灌完' in l for l in logs):
                finished = True
                # Allow any final ASR callback to drain.
                for _ in range(40):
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
        'asr_phases': [l for l in logs if 'PHASE audio=' in l],
    }, ensure_ascii=False))
    out = pathlib.Path(os.environ.get('VTN_REGRESSION_LOG') or (artifacts / 'vtn_audio_regression.log'))
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(text + '\n', encoding='utf-8')
    print('full log ->', out)
    return 0 if rc == 0 else rc


if __name__ == '__main__':
    raise SystemExit(main())
