#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Wake-word (KWS) probe for the installed audio_io streaming keyword path.

Feeds a WAV containing the configured wake word through audio_io's selftest
path with continuous_wake_mode=True and a mock LLM node (/pcm_probe). The probe
passes only when audio_io exits 0, the selftest feed finished, ASR became ready,
no crash/NOFINAL marker appeared and the audio_io/SDK log shows wake detection
evidence (a V3_WAKE_PARSER wake_info line or "got first prewake"). It reports
the wake keywords seen in the log but does not itself assert which phrase is
configured; use a recording that really contains the configured wake word.

Device-only: requires a private ROS domain, the production voice idle, the built
audio_io under app/ros_ws/install, the ASR/TTS/KWS model assets and a working
VTN/KWS config. See tests/asr/README.md. Nothing is written into the
repository; logs go to MAGICBOX_TEST_ARTIFACTS (default
/userdata/magicbox-tests/asr).

Usage:
    python3 -B tests/asr/kws_verify.py <wake_word.wav>
"""
import json
import os
import pathlib
import re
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

# Evidence emitted by the VTN/SDK log when the wake word is detected.
WAKE_INFO_RE = re.compile(r'V3_WAKE_PARSER:\s*wake_info\[\d+\]')
KEYWORD_RE = re.compile(r'keyword="([^"]+)"')


def _check_private_ros_domain():
    if os.getenv('ROS_DOMAIN_ID', '0') == '0' or os.getenv('ROS_LOCALHOST_ONLY') != '1':
        raise SystemExit('Use a private ROS_DOMAIN_ID (non-zero) and ROS_LOCALHOST_ONLY=1')


def main():
    _check_private_ros_domain()
    if len(sys.argv) < 2:
        raise SystemExit('usage: kws_verify.py <wake_word.wav>')
    wav = pathlib.Path(sys.argv[1])
    if not wav.is_file():
        raise SystemExit('WAV not found: %s' % wav)
    state = json.load(urllib.request.urlopen('http://127.0.0.1:8091/api/state'))
    if state.get('mode') != 'idle':
        raise SystemExit('controller is not idle: %r' % state.get('mode'))

    artifacts = pathlib.Path(os.getenv('MAGICBOX_TEST_ARTIFACTS') or DEFAULT_ARTIFACTS).expanduser()
    artifacts.mkdir(parents=True, exist_ok=True)

    rclpy.init()
    node = rclpy.create_node('pcm_probe')
    prompts = []
    node.create_subscription(String, '/prompt_text', lambda m: prompts.append(m.data), 10)
    logs = []
    args = []
    for a in start.audio_argv():
        if a.startswith('speaker_volume:='):
            a = 'speaker_volume:=0'
        elif a.startswith('llm_node_name:='):
            a = 'llm_node_name:=/pcm_probe'
        elif a.startswith('continuous_wake_mode:='):
            a = 'continuous_wake_mode:=True'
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
        'MB_ASR_SELFTEST_REPEAT': '1',
        'MB_STRESS_DIR': str(artifacts),
        'MB_ASR_DEBUG': '1',
    })
    proc = sp.Popen(args, env=env, stdout=sp.PIPE, stderr=sp.STDOUT)

    def logger():
        for raw in proc.stdout:
            line = raw.decode(errors='replace').rstrip()
            logs.append(line)
            if any(t in line for t in ('asr_ready ->', '自测：', 'recv cmd',
                                       '[KWS]', 'wake_info[', 'got first prewake',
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
                # Wait for the VTN wake callback and any follow-up log lines.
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

    text = '\n'.join(logs)
    wake_detected = bool(WAKE_INFO_RE.search(text)) or ('got first prewake' in text)
    kws_enabled = '[KWS] VTN 流式关键词已启用' in text
    keywords = sorted(set(KEYWORD_RE.findall(text)))
    faults = ('AUDIO CRASH', 'NOFINAL', 'FINALTIMEOUT')
    ok = (rc == 0 and finished and 'asr_ready -> true' in text and wake_detected
          and not any(k in text for k in faults))
    print('RESULT_JSON=' + json.dumps({
        'wav': str(wav),
        'ok': ok,
        'exit': rc,
        'finished': finished,
        'asr_ready': 'asr_ready -> true' in text,
        'kws_enabled': kws_enabled,
        'wake_detected': wake_detected,
        'keywords': keywords,
        'prompts': prompts,
        'crash': 'AUDIO CRASH' in text,
        'nofinal': 'NOFINAL' in text,
        'session_count': text.count('SESSION'),
    }, ensure_ascii=False))
    out = pathlib.Path(os.environ.get('VTN_REGRESSION_LOG') or (artifacts / 'kws_verify.log'))
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(text + '\n', encoding='utf-8')
    print('full log ->', out)
    return 0 if ok else 1


if __name__ == '__main__':
    raise SystemExit(main())
