#!/usr/bin/env python3
"""Isolated HTTP/readiness contract test for the VLM chat server.

Useful cases preserved from the original R08 probe:
  * an engine that exits immediately marks the server ready via fallback;
  * a hanging engine is treated as a load timeout and stopped;
  * /ask validation, single-flight busy rejection, /shot/<id>.jpg, /reset and
    /state after cloud-backed turns behave as documented.

Everything runs against an in-process ChatServer skeleton with mocked cloud
inference and fake engine commands (/bin/false and /bin/sleep).  No real VLM,
camera, ROS node or controller API is used.  The only listening socket is an
ephemeral 127.0.0.1:0 loopback server; port 8091/8092 is never contacted and no
config or artifact file is written.
"""
import json
import pathlib
import runpy
import threading
import time
import types
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from unittest.mock import Mock

import cv2
import numpy as np

ROOT = pathlib.Path(__file__).resolve().parents[2]
VLM_SCRIPT = ROOT / 'app/ros_ws/src/magicbox_vlm/scripts/vlm_chat_server'


def wait_until_idle(server):
    for _ in range(100):
        if not server.busy:
            return
        time.sleep(0.01)
    raise AssertionError('server stayed busy')


def main():
    module = runpy.run_path(str(VLM_SCRIPT))
    chat_server_cls = module['ChatServer']
    server = object.__new__(chat_server_cls)
    server.get_logger = lambda: Mock()
    server.engine = None
    server.lock = threading.Lock()
    server.engine_cond = threading.Condition()
    server.engine_ready = threading.Event()
    server.engine_fallback = False
    server.round_active = False
    server.ready_sent = False
    server.frame = b'image'
    server.backend = 'local'
    server.vit = server.gguf = 'x'
    server.count_subscribers = lambda topic: 0
    server.engine_cmd = lambda: ['/bin/false']
    server.start_engine()
    server.maybe_ready()
    early_answer = server.ask_local(b'', 'X')
    print('early exit ready', server.ready_sent, 'fallback', early_answer is None, flush=True)
    assert server.ready_sent and server.engine_fallback and early_answer is None

    # A still-running engine must hit the 45 s load timeout and be terminated.
    server.ready_sent = False
    server.engine_fallback = False
    server.engine_cmd = lambda: ['/bin/sleep', '80']
    server.engine = None
    globals_ = chat_server_cls.start_engine.__globals__
    old_time = globals_['time']
    globals_['time'] = types.SimpleNamespace(
        time=Mock(side_effect=[0, 181, 181, 181]), sleep=time.sleep)
    try:
        try:
            server.start_engine()
        finally:
            globals_['time'] = old_time
        server.maybe_ready()
        stopped = server.engine is not None and server.engine.poll() is not None
        print('slow ready', server.ready_sent, 'stopped', stopped, flush=True)
        assert server.ready_sent and stopped
    finally:
        server.stop_engine()

    # Cloud-backed HTTP contract.  Reuse the skeleton, as the original probe did.
    server.engine = None
    server.backend = 'cloud'
    server.busy = False
    server.seq = 0
    server.turns = []
    server.history_turns = 0
    server.model_type = 0
    server.frame = None
    server.load_config = lambda: dict(
        presets=[], system_prompt='', cloud={'model': 'stub'})
    server.model_label = 'stub'
    wait = threading.Event()
    red, blue = [
        cv2.imencode('.jpg', np.full((96, 96, 3), colour, np.uint8))[1].tobytes()
        for colour in [(0, 0, 255), (255, 0, 0)]
    ]

    def fake_cloud(frame, question, cloud):
        wait.wait(3)
        return ('red' if frame == red else 'blue', False)

    server.run_cloud = fake_cloud
    http = ThreadingHTTPServer(('127.0.0.1', 0), module['make_handler'](server))
    threading.Thread(target=http.serve_forever, daemon=True).start()

    def req(path, data=None, status=200):
        try:
            response = urllib.request.urlopen(
                'http://127.0.0.1:%s/%s' % (http.server_port, path),
                None if data is None else json.dumps(data).encode(),
                timeout=5)
        except urllib.error.HTTPError as exc:
            response = exc
        assert response.code == status, (path, response.code)
        return response.read()

    try:
        req('ask', {}, 400)
        req('ask', {'q': 'X'}, 503)
        server.frame = red
        req('ask', {'q': 'color'})
        server.frame = blue
        req('ask', {'q': 'busy'}, 503)
        assert req('shot/1.jpg') == red
        req('shot/999.jpg', status=404)
        req('reset', {})
        wait.set()
        wait_until_idle(server)
        assert not server.turns
        req('shot/1.jpg', status=404)

        for number, (frame, answer) in enumerate(
                [(blue, 'blue'), (red, 'red')], start=2):
            server.frame = frame
            req('ask', {'q': 'color'})
            server.frame = red if frame == blue else blue
            wait_until_idle(server)
            assert req('shot/%d.jpg' % number) == frame
            assert json.loads(req('state'))['turns'][-1]['a'] == answer
        print('R08 HTTP PASS', flush=True)
    finally:
        wait.set()
        http.shutdown()
        http.server_close()


if __name__ == '__main__':
    main()
