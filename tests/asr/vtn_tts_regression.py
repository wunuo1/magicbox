#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Isolated audio_io probe for TTS playback / microphone interaction regressions.

usage: vtn_tts_regression.py <wav> <tts_text> <expect:prompt|none>

Feeds a WAV through the selftest path. Once ASR is ready the mock LLM node
(/pcm_probe) publishes <tts_text> followed by "end" on /tts_text, so audio_io
synthesizes and plays it. TTS volume is 0, but the ALSA playback path still runs.
The probe passes when audio_io exits 0, "tts synthesized" appears in its log and
prompt presence matches <expect> (non-empty for "prompt", empty for "none").

Device-only: requires a private ROS domain, the production voice idle, the built
audio_io under app/ros_ws/install, the ASR/TTS/KWS model assets and a working
TTS engine. See tests/asr/README.md. Nothing is written into the repository;
logs go to MAGICBOX_TEST_ARTIFACTS (default /userdata/magicbox-tests/asr).

Usage:
    python3 -B tests/asr/vtn_tts_regression.py <wav> "<tts text>" prompt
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
    if len(sys.argv) < 4:
        raise SystemExit('usage: vtn_tts_regression.py <wav> <tts_text> <expect:prompt|none>')
    wav = pathlib.Path(sys.argv[1])
    if not wav.is_file():
        raise SystemExit('WAV not found: %s' % wav)
    tts_text = sys.argv[2]
    expect = sys.argv[3]
    if expect not in ('prompt', 'none'):
        raise SystemExit('expect must be "prompt" or "none", got %r' % expect)
    state = json.load(urllib.request.urlopen('http://127.0.0.1:8091/api/state'))
    if state.get('mode') != 'idle':
        raise SystemExit('controller is not idle: %r' % state.get('mode'))

    artifacts = pathlib.Path(os.getenv('MAGICBOX_TEST_ARTIFACTS') or DEFAULT_ARTIFACTS).expanduser()
    artifacts.mkdir(parents=True, exist_ok=True)

    rclpy.init()
    node = rclpy.create_node('pcm_probe')
    prompts = []
    node.create_subscription(String, '/prompt_text', lambda m: prompts.append(m.data), 10)
    tts_pub = node.create_publisher(String, '/tts_text', 20)
    logs = []
    args = []
    for a in start.audio_argv():
        if a.startswith('speaker_volume:='):
            a = 'speaker_volume:=0'
        elif a.startswith('llm_node_name:='):
            a = 'llm_node_name:=/pcm_probe'
        elif a.startswith('continuous_wake_mode:='):
            a = 'continuous_wake_mode:=False'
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
    })
    proc = sp.Popen(args, env=env, stdout=sp.PIPE, stderr=sp.STDOUT)

    def logger():
        for raw in proc.stdout:
            line = raw.decode(errors='replace').rstrip()
            logs.append(line)
            if any(t in line for t in ('asr_ready ->', '自测：', 'recv cmd', 'tts msg recv',
                                       'tts synthesized', 'ignore while playing',
                                       'ignore post-playback echo', '麦克风已恢复采集',
                                       'AUDIO CRASH', 'ERROR', 'error')):
                print(line[-180:], flush=True)

    th = threading.Thread(target=logger, daemon=True)
    th.start()
    sent = False
    finished_at = None
    deadline = time.monotonic() + 110
    try:
        while time.monotonic() < deadline and proc.poll() is None:
            rclpy.spin_once(node, timeout_sec=0.05)
            if not sent and any('asr_ready -> true' in l for l in logs):
                # The mock node's publisher needs DDS discovery; matcha also
                # pre-synthesizes its cached phrases before handling the queue.
                time.sleep(3.0)
                tts_pub.publish(String(data=tts_text))
                tts_pub.publish(String(data='end'))
                sent = True
                print('published tts', tts_text, flush=True)
            if any('遍灌完' in l for l in logs):
                if finished_at is None:
                    finished_at = time.monotonic()
                if time.monotonic() - finished_at > 4:
                    break
    finally:
        if proc.poll() is None:
            proc.send_signal(signal.SIGINT)
        rc = proc.wait(timeout=30)
        th.join(timeout=3)
        node.destroy_node()
        rclpy.shutdown()

    text = '\n'.join(logs)
    tts_ok = 'tts synthesized' in text
    ok = (bool(prompts) == (expect == 'prompt')) and tts_ok
    print('RESULT_JSON=' + json.dumps({
        'wav': str(wav),
        'tts_text': tts_text,
        'expect': expect,
        'ok': ok,
        'exit': rc,
        'prompts': prompts,
        'sent_tts': sent,
        'tts_synthesized': 'tts synthesized' in text,
        'ignore_while_playing': text.count('ignore while playing'),
        'ignore_post_playback_echo': text.count('ignore post-playback echo'),
        'mic_recovered': '麦克风已恢复采集' in text,
        'crash': 'AUDIO CRASH' in text,
        'nofinal': 'NOFINAL' in text,
        'asr_ready': 'asr_ready -> true' in text,
    }, ensure_ascii=False))
    out = pathlib.Path(os.environ.get('VTN_TTS_LOG') or (artifacts / 'vtn_tts_regression.log'))
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(text + '\n', encoding='utf-8')
    print('full log ->', out)
    return 0 if rc == 0 and ok else 1


if __name__ == '__main__':
    raise SystemExit(main())
