#!/usr/bin/env python3
"""Compare VLM answers for the same synthetic solid-colour cards.

Modes (mirroring the original probe):
  single    run_model(): one inference process per image
  resident  start ChatServer in-process with a temporary local config, then ask_local()
  cloud     run_cloud() with an explicitly supplied cloud config

The controller must already be running with mode == "idle".  This script only
checks that state; it never switches modes or starts/stops the controller or the
VLM service.  single/resident need a real local VLM model, a camera is not used.
cloud needs network access and an explicit config path (it never reads
launch/web/config.json by default and never prints config contents).

All images and the temporary local config are written under
MAGICBOX_TEST_ARTIFACTS (default /userdata/magicbox-tests/vlm).
"""
import argparse
import json
import os
import pathlib
import runpy
import sys
import time
import urllib.request

import cv2
import numpy as np

ROOT = pathlib.Path(__file__).resolve().parents[2]
VLM_SCRIPT = ROOT / 'app/ros_ws/src/magicbox_vlm/scripts/vlm_chat_server'
ARTIFACTS = pathlib.Path(
    os.environ.get('MAGICBOX_TEST_ARTIFACTS', '/userdata/magicbox-tests/vlm')
).expanduser()

# cv2 uses BGR order.
COLORS = {
    'red': (0, 0, 255),
    'blue': (255, 0, 0),
    'green': (0, 255, 0),
    'white': (255, 255, 255),
    'yellow': (0, 255, 255),
}
PROMPT = '这张纯色图片是什么颜色？只回复颜色。'
SYSTEM_PROMPT = '你是一个中文视觉助手。'


def require_idle_controller():
    try:
        with urllib.request.urlopen('http://127.0.0.1:8091/api/state', timeout=5) as resp:
            state = json.load(resp)
    except Exception as exc:  # noqa: BLE001 - report a clear precondition error
        raise SystemExit('无法读取控制器状态（127.0.0.1:8091）：%s' % exc)
    modes = state.get('modes') or []
    if state.get('mode') != 'idle' or any(m.get('status') != 'idle' for m in modes):
        raise SystemExit('控制器需要 mode=idle 且所有模块 idle（当前 mode=%r，模块=%s）；'
                         '本脚本不会切换控制器模式。'
                         % (state.get('mode'),
                            [(m.get('name'), m.get('status')) for m in modes]))


def load_cloud_config(path_text):
    """Read an operator-supplied {vlm: {cloud: {...}}} file; never echo it."""
    path = pathlib.Path(path_text).expanduser()
    try:
        data = json.loads(path.read_text(encoding='utf-8'))
    except (OSError, ValueError) as exc:
        raise SystemExit('读取云端测试配置失败 %s：%s' % (path, exc))
    vlm = data.get('vlm') if isinstance(data, dict) else None
    cloud = vlm.get('cloud') if isinstance(vlm, dict) else None
    if not isinstance(cloud, dict):
        raise SystemExit('云端测试配置需包含 vlm.cloud 对象：%s' % path)
    if not (cloud.get('base_url') and cloud.get('model')):
        raise SystemExit('云端测试配置缺少 base_url 或 model：%s' % path)
    return dict(cloud)


def local_model():
    # Import lazily so cloud mode does not depend on the local model manifest.
    sys.path.insert(0, str(ROOT / 'launch'))
    from web import vlm_models as models

    model = models.get('internvl3-1b') or models.get(models.DEFAULT_ID)
    vit, gguf = models.local_paths(model)
    missing = [p for p in (vit, gguf) if not pathlib.Path(p).is_file()]
    if missing:
        raise SystemExit('本地 VLM 模型文件缺失：%s' % ', '.join(missing))
    return model, vit, gguf


def main(argv=None):
    parser = argparse.ArgumentParser(
        description='Run synthetic solid-colour VLM comparisons in single/resident/cloud mode.')
    parser.add_argument('mode', choices=('single', 'resident', 'cloud'))
    parser.add_argument('colors', nargs='+', choices=sorted(COLORS),
                        help='colour card names: %s' % ', '.join(COLORS))
    parser.add_argument(
        '--cloud-config', default=os.environ.get('MAGICBOX_TEST_CLOUD_CONFIG'),
        help='cloud mode only: JSON with vlm.cloud; defaults to $MAGICBOX_TEST_CLOUD_CONFIG. '
             'The repository config.json is never used implicitly.')
    args = parser.parse_args(argv)

    if args.mode == 'cloud' and not args.cloud_config:
        parser.error('cloud 模式需要 --cloud-config PATH 或 MAGICBOX_TEST_CLOUD_CONFIG'
                     '（不会自动读取仓库 launch/web/config.json）')
    cloud = load_cloud_config(args.cloud_config) if args.mode == 'cloud' else None
    ARTIFACTS.mkdir(parents=True, exist_ok=True)
    require_idle_controller()

    module = runpy.run_path(str(VLM_SCRIPT))
    chat_server_cls = module['ChatServer']
    rclpy = module['rclpy']
    server = None
    rclpy_initialized = False

    try:
        if args.mode == 'resident':
            _, vit, gguf = local_model()
            conf = ARTIFACTS / 'vlm-local.json'
            conf.write_text(json.dumps({'vlm': {'backend': 'local'}}), encoding='utf-8')
            rclpy.init(args=[
                't', '--ros-args',
                '-p', 'config_path:=' + str(conf),
                '-p', 'vit_model:=' + vit,
                '-p', 'gguf_model:=' + gguf,
                '-p', 'port:=0',
            ])
            rclpy_initialized = True
            server = chat_server_cls()
            if not server.engine_ready.wait(52):
                raise SystemExit('常驻引擎 52 秒内未就绪')
        else:
            server = object.__new__(chat_server_cls)
            if args.mode == 'single':
                model, vit, gguf = local_model()
                server.vit, server.gguf = vit, gguf
                server.model_type = model['model_type']
            else:
                server.vit = server.gguf = ''
                server.model_type = 0
            server.llm_threads = 6
            server.answer_timeout = 95
            server.load_config = lambda: {'system_prompt': SYSTEM_PROMPT}

        for name in args.colors:
            frame = cv2.imencode(
                '.jpg', np.full((448, 448, 3), COLORS[name], np.uint8)
            )[1].tobytes()
            image = ARTIFACTS / ('probe-' + name + '.jpg')
            image.write_bytes(frame)
            started = time.time()
            if args.mode == 'resident':
                answer = server.ask_local(frame, PROMPT)
            elif args.mode == 'cloud':
                answer = server.run_cloud(frame, PROMPT, cloud)
            else:
                answer = server.run_model(str(image), PROMPT)
            print('RESULT', args.mode, name, answer,
                  round(time.time() - started, 1), flush=True)
    finally:
        if args.mode == 'resident':
            if server is not None:
                server.stop_engine()
                if getattr(server, 'http', None) is not None:
                    server.http.shutdown()
                    server.http.server_close()
                if hasattr(server, 'destroy_node'):
                    server.destroy_node()
            if rclpy_initialized and rclpy.ok():
                rclpy.shutdown()


if __name__ == '__main__':
    main()
