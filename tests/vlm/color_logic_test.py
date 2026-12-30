#!/usr/bin/env python3
"""Isolated colour-routing test for ChatServer.uniform_colour()/run_local().

This keeps the intent of the original colour logic probe:
  * every solid colour card is answered by pixel colour measurement;
  * mixed frames, object questions, non-colour prompts and invalid bytes fall
    through to the model dispatch path;
  * the dispatch path is mocked, so no real model, camera or controller is used.

It still imports the VLM server module (and therefore needs the TROS Python
environment) and resolves the local model manifest, but it executes no model.
The only output artifact is MAGICBOX_TEST_ARTIFACTS/query.jpg, written by
run_local() when the mocked dispatch path is exercised.
"""
import os
import pathlib
import runpy
import sys
import threading
from unittest.mock import Mock

import cv2
import numpy as np

ROOT = pathlib.Path(__file__).resolve().parents[2]
VLM_SCRIPT = ROOT / 'app/ros_ws/src/magicbox_vlm/scripts/vlm_chat_server'
ARTIFACTS = pathlib.Path(
    os.environ.get('MAGICBOX_TEST_ARTIFACTS', '/userdata/magicbox-tests/vlm')
).expanduser()


def jpg(image):
    ok, buf = cv2.imencode('.jpg', image)
    assert ok
    return buf.tobytes()


def main():
    sys.path.insert(0, str(ROOT / 'launch'))
    from web import vlm_models as models

    ARTIFACTS.mkdir(parents=True, exist_ok=True)
    chat_server_cls = runpy.run_path(str(VLM_SCRIPT))['ChatServer']
    server = object.__new__(chat_server_cls)
    server.engine = None
    server.engine_fallback = True
    server.engine_ready = threading.Event()
    server.lock = threading.Lock()
    server.ready_sent = True
    server.backend = 'local'
    model = models.get('internvl3-1b') or models.get(models.DEFAULT_ID)
    server.vit, server.gguf = models.local_paths(model)
    server.model_type = model['model_type']
    server.llm_threads = 6
    server.answer_timeout = 95
    server.load_config = lambda: dict(system_prompt='你是一个中文视觉助手。')
    chat_server_cls.run_local.__globals__['SHOT'] = str(ARTIFACTS / 'query.jpg')
    prompt = '这张纯色图片是什么颜色？只回复颜色。'

    for name, bgr in [
        ('红', (0, 0, 255)), ('绿', (0, 255, 0)), ('蓝', (255, 0, 0)),
        ('黑', (0, 0, 0)), ('白', (255, 255, 255)), ('黄', (0, 255, 255)),
        ('青', (255, 255, 0)), ('灰', (128, 128, 128)),
    ]:
        image = np.full((280, 416, 3), bgr, np.uint8)
        frame = jpg(image)
        answer = server.run_local(frame, prompt)
        print(name, answer, flush=True)
        assert name in answer[0] and not answer[1]
        assert server.uniform_colour(frame, '这个人穿的衣服是什么颜色？') is None
        assert server.uniform_colour(frame, '请用一句话描述画面。') is None
        assert server.uniform_colour(frame, '什么颜色？用英文回答') is None
        image[:100] = 0 if max(bgr) > 120 else 255
        assert server.uniform_colour(jpg(image), prompt) is None
    assert server.uniform_colour(b'bad', prompt) is None

    # Mixed frame and non-colour question must reach the fallback model path.
    server.run_model = Mock(return_value=('model', None))
    assert server.run_local(jpg(image), prompt) == ('model', None)
    assert server.run_local(frame, '请描述画面') == ('model', None)
    assert server.run_model.call_count == 2
    print('mixed/invalid/object/non-colour dispatch OK')


if __name__ == '__main__':
    main()
