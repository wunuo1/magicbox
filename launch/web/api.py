#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""控制器侧的本地控制接口（只监听 127.0.0.1，不对外网暴露）。

由 start.py 在控制器进程内启动；独立的网页服务（web/app.py）通过它读状态、发指令。

    GET  /api/state     当前各功能状态
    GET  /api/bindings  物理按键绑定
    POST /api/mode      mode=voice|stereo|gesture|yolo 或 1|2|3|4
    POST /api/bindings  {"bindings":[{"pin":22,"mode":1}, ...]}（冲突返回 409）
"""

import json
import logging
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

log = logging.getLogger("magicbox.api")


class ControlHandler(BaseHTTPRequestHandler):
    controller = None

    def log_message(self, fmt, *args):        # 不刷屏
        return

    def _send(self, code, data, ctype="application/json; charset=utf-8"):
        if isinstance(data, str):
            data = data.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        path = urlparse(self.path).path
        if path == "/api/state":
            self._send(200, json.dumps(self.controller.state(), ensure_ascii=False))
        elif path == "/api/bindings":
            self._send(200, json.dumps(self.controller.bindings_state(), ensure_ascii=False))
        elif path == "/api/ping":
            self._send(200, json.dumps({"ok": True}))
        else:
            self._send(404, json.dumps({"error": "not found"}))

    def do_POST(self):
        path = urlparse(self.path).path
        length = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(length).decode("utf-8", "replace") if length else ""
        if path == "/api/mode":
            name = (parse_qs(body).get("mode") or [""])[0].strip()
            key = self.controller.mode_key(name)
            if key is None:
                self._send(400, json.dumps({"ok": False, "error": "unknown mode: %s" % name},
                                           ensure_ascii=False))
                return
            self.controller.request_mode(key)
            log.info("api -> %s", name)
            self._send(200, json.dumps({"ok": True, "mode": name}, ensure_ascii=False))
        elif path == "/api/bindings":
            try:
                payload = json.loads(body or "{}")
            except ValueError:
                self._send(400, json.dumps({"ok": False, "error": "请求体需要 JSON"},
                                           ensure_ascii=False))
                return
            try:
                self.controller.apply_bindings(payload.get("bindings") or [])
            except (ValueError, KeyError, TypeError) as exc:
                log.error("按键绑定被拒绝: %s", exc)      # 冲突：不改动现状
                self._send(409, json.dumps({"ok": False, "error": str(exc)},
                                           ensure_ascii=False))
                return
            data = {"ok": True}
            data.update(self.controller.bindings_state())
            self._send(200, json.dumps(data, ensure_ascii=False))
        else:
            self._send(404, json.dumps({"error": "not found"}))


class ControlServer:
    """在控制器进程内起一个 HTTP 线程。controller 需提供 state()/mode_key()/cmds。"""

    def __init__(self, controller, host="127.0.0.1", port=8091):
        self.controller = controller
        self.host = host
        self.port = port
        self.httpd = None

    def start(self):
        handler = type("BoundHandler", (ControlHandler,), {"controller": self.controller})
        try:
            self.httpd = ThreadingHTTPServer((self.host, self.port), handler)
        except OSError as exc:
            log.error("控制接口启动失败（%s:%d）: %s", self.host, self.port, exc)
            return False
        self.httpd.daemon_threads = True
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        log.info("control api: http://%s:%d/", self.host, self.port)
        return True

    def stop(self):
        if self.httpd is None:
            return
        try:
            self.httpd.shutdown()
            self.httpd.server_close()
        except Exception as exc:
            log.warning("关闭控制接口失败: %s", exc)
        self.httpd = None
