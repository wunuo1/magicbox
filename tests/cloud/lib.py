#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Shared harness for MagicBox R06/F03/F07/F08/F10 isolated tests.

All product files inside the repository are opened read-only (or imported
with -B so no __pycache__ is written; bytecode writing is disabled below as
defense in depth).  All mutable state lives outside the repository under
MAGICBOX_TEST_ARTIFACTS (default /userdata/magicbox-tests/cloud).
"""

import copy
import importlib.machinery
import importlib.util
import json
import os
import shutil
import socket
import sys
import threading
import time
import types
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace

# Never write __pycache__ next to product code, even if the caller forgets -B.
sys.dont_write_bytecode = True

MAGICBOX = str(Path(__file__).resolve().parents[2])
BASE = os.environ.get("MAGICBOX_TEST_ARTIFACTS", "/userdata/magicbox-tests/cloud")
RESULTS = os.path.join(BASE, "results")
TMP = os.path.join(BASE, "tmp")
WEB_DIR = os.path.join(MAGICBOX, "launch", "web")
VLM_SCRIPT = os.path.join(MAGICBOX, "app", "ros_ws", "src", "magicbox_vlm",
                          "scripts", "vlm_chat_server")
VOICE_CLOUD = os.path.join(MAGICBOX, "app", "ros_ws", "src", "magicbox_voice_web",
                           "magicbox_voice_web", "voice_cloud_node.py")
VOICE_WEB = os.path.join(MAGICBOX, "app", "ros_ws", "src", "magicbox_voice_web",
                         "magicbox_voice_web", "voice_web_node.py")
START_PY = os.path.join(MAGICBOX, "launch", "start.py")


def ensure_dirs():
    for d in (RESULTS, TMP):
        os.makedirs(d, exist_ok=True)


def scrub_secrets(obj, needles):
    """Recursively replace anything that looks like a test key before saving evidence."""
    if isinstance(obj, str):
        for n in needles:
            if n:
                obj = obj.replace(n, "<test-key-redacted>")
        return obj
    if isinstance(obj, list):
        return [scrub_secrets(x, needles) for x in obj]
    if isinstance(obj, dict):
        return {k: scrub_secrets(v, needles) for k, v in obj.items()}
    return obj


def write_result(name, data):
    ensure_dirs()
    path = os.path.join(RESULTS, name + ".json")
    with open(path, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
        f.write("\n")
    return path


def fresh_dir(name):
    ensure_dirs()
    d = os.path.join(TMP, name)
    if os.path.isdir(d):
        shutil.rmtree(d)
    os.makedirs(d, exist_ok=True)
    return d


def write_json(path, data):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
        f.write("\n")


def read_json(path):
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


def _deep_merge(base, override):
    out = copy.deepcopy(base)
    for k, v in (override or {}).items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _deep_merge(out[k], v)
        else:
            out[k] = copy.deepcopy(v)
    return out


def load_config_module():
    if WEB_DIR not in sys.path:
        sys.path.insert(0, WEB_DIR)
    import config as mbconfig  # noqa: PLC0415
    return mbconfig


def prepare_web(tmp_name, config_patch=None):
    """Import product modules with a private config/model root.

    Returns (work, mbconfig, vlmm, webapp).  Caller must never call the
    product config path before this function redirects mbconfig.PATH.
    """
    ensure_dirs()
    work = fresh_dir(tmp_name)
    mbconfig = load_config_module()
    cfg = _deep_merge(mbconfig.DEFAULTS, config_patch or {})
    mbconfig.PATH = os.path.join(work, "config.json")
    mbconfig.ROOT = os.path.join(work, "root")
    os.makedirs(os.path.join(mbconfig.ROOT, "config"), exist_ok=True)
    write_json(mbconfig.PATH, cfg)
    import vlm_models as vlmm  # noqa: PLC0415
    vlmm.MODEL_ROOT = os.path.join(work, "models")
    os.makedirs(vlmm.MODEL_ROOT, exist_ok=True)
    import app as webapp  # noqa: PLC0415
    webapp.MARKS = os.path.join(work, "log_marks.json")
    return work, mbconfig, vlmm, webapp


def start_app_server(webapp):
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), webapp.Handler)
    httpd.daemon_threads = True
    t = threading.Thread(target=httpd.serve_forever, daemon=True)
    t.start()
    return httpd, httpd.server_address[1]


def http_json(method, url, payload=None, timeout=15):
    import urllib.error
    import urllib.request
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    headers = {"Content-Type": "application/json"} if data is not None else {}
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            body = r.read().decode("utf-8", "replace")
            return r.status, (json.loads(body) if body else None)
    except urllib.error.HTTPError as e:
        body = e.read().decode("utf-8", "replace")
        try:
            return e.code, json.loads(body)
        except ValueError:
            return e.code, body


def load_module_from(path, name):
    loader = importlib.machinery.SourceFileLoader(name, path)
    spec = importlib.util.spec_from_loader(name, loader)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    loader.exec_module(mod)
    return mod


# ---------------------------------------------------------------------------
# ROS / hardware stubs
# ---------------------------------------------------------------------------

class _StringMsg:
    def __init__(self, data=""):
        self.data = data


class _BoolMsg:
    def __init__(self, data=False):
        self.data = data


class _Int32Msg:
    def __init__(self, data=0):
        self.data = data


class _EmptyMsg:
    pass


class _Dummy:
    def __init__(self, *a, **k):
        pass

    def __getattr__(self, name):
        return _Dummy()

    def __call__(self, *a, **k):
        return _Dummy()


class _FakePub:
    def __init__(self):
        self.published = []

    def publish(self, msg):
        self.published.append(getattr(msg, "data", msg))


class _FakeLogger:
    def __init__(self):
        self.lines = []

    def info(self, msg):
        self.lines.append(("info", msg))

    def warn(self, msg):
        self.lines.append(("warn", msg))

    def error(self, msg):
        self.lines.append(("error", msg))

    def debug(self, msg):
        self.lines.append(("debug", msg))


class _FakeFuture:
    def __init__(self, result=None):
        self._result = result
        self._done = True

    def done(self):
        return self._done

    def result(self):
        return self._result

    def add_done_callback(self, cb):
        cb(self)


class _FakeClient:
    def __init__(self, wait_result=False, result=None):
        self.wait_result = wait_result
        self.result = result

    def wait_for_service(self, timeout_sec=0):
        return self.wait_result

    def call_async(self, req):
        return _FakeFuture(self.result)

    def remove_pending_request(self, fut):
        return None


class _FakeNode:
    """Minimal rclpy.node.Node. Parameter defaults can be overridden via
    FakeNode.param_overrides (set by tests)."""
    param_overrides = {}

    def __init__(self, name):
        self._node_name = name
        self._params = {}
        self.fake_logger = _FakeLogger()
        self.fake_publishers = []

    def declare_parameter(self, name, default=None):
        self._params[name] = self.param_overrides.get(name, default)

    def get_parameter(self, name):
        return SimpleNamespace(value=self._params.get(name))

    def create_publisher(self, msg_type, topic, depth):
        pub = _FakePub()
        pub.topic = topic
        self.fake_publishers.append(pub)
        return pub

    def create_subscription(self, *a, **k):
        return None

    def create_timer(self, *a, **k):
        return None

    def create_client(self, *a, **k):
        return _FakeClient(False)

    def get_logger(self):
        return self.fake_logger


def install_ros_stubs():
    """Install lightweight rclpy / message stubs (rclpy is absent on board env)."""
    rclpy = types.ModuleType("rclpy")
    rclpy.ok = lambda: True
    rclpy.init = lambda *a, **k: None
    rclpy.shutdown = lambda *a, **k: None
    rclpy.spin = lambda *a, **k: None

    executors = types.ModuleType("rclpy.executors")

    class ExternalShutdownException(Exception):
        pass

    executors.ExternalShutdownException = ExternalShutdownException
    rclpy.executors = executors

    node_mod = types.ModuleType("rclpy.node")
    node_mod.Node = _FakeNode
    rclpy.node = node_mod
    sys.modules["rclpy"] = rclpy
    sys.modules["rclpy.node"] = node_mod
    sys.modules["rclpy.executors"] = executors

    qos_mod = types.ModuleType("rclpy.qos")

    class _Enum:
        BEST_EFFORT = "BEST_EFFORT"
        RELIABLE = "RELIABLE"
        KEEP_LAST = "KEEP_LAST"
        TRANSIENT_LOCAL = "TRANSIENT_LOCAL"

    class QoSProfile:
        def __init__(self, *a, **k):
            self.depth = k.get("depth")
            self.reliability = k.get("reliability")
            self.history = k.get("history")
            self.durability = k.get("durability")

    qos_mod.QoSProfile = QoSProfile
    qos_mod.ReliabilityPolicy = _Enum
    qos_mod.HistoryPolicy = _Enum
    qos_mod.DurabilityPolicy = _Enum
    rclpy.qos = qos_mod
    sys.modules["rclpy.qos"] = qos_mod

    # message packages
    for pkg, names in {
        "std_msgs": ["String", "Bool", "Int32"],
        "sensor_msgs": ["CompressedImage", "Image"],
        "ai_msgs": ["PerceptionTargets"],
        "std_srvs": ["Trigger", "SetBool"],
    }.items():
        mod = types.ModuleType(pkg)
        msg_mod = types.ModuleType(pkg + ".msg")
        for n in names:
            cls = n
            if n == "String":
                cls = _StringMsg
            elif n == "Bool":
                cls = _BoolMsg
            elif n == "Int32":
                cls = _Int32Msg
            else:
                cls = type(n, (_Dummy,), {})
            setattr(msg_mod, n, cls)
        mod.msg = msg_mod
        sys.modules[pkg] = mod
        sys.modules[pkg + ".msg"] = msg_mod
        if pkg == "std_srvs":
            srv_mod = types.ModuleType("std_srvs.srv")
            for n in names:
                setattr(srv_mod, n, type(n, (_Dummy,), {"Request": _Dummy}))
            mod.srv = srv_mod
            sys.modules["std_srvs.srv"] = srv_mod

    ament = types.ModuleType("ament_index_python")
    packages = types.ModuleType("ament_index_python.packages")
    packages.get_package_share_directory = lambda name: os.path.join(
        "nonexistent", name)
    ament.packages = packages
    sys.modules["ament_index_python"] = ament
    sys.modules["ament_index_python.packages"] = packages


# ---------------------------------------------------------------------------
# Mock OpenAI-compatible cloud endpoint
# ---------------------------------------------------------------------------

def _has_image(payload):
    for m in payload.get("messages") or []:
        c = m.get("content")
        if isinstance(c, list):
            for part in c:
                if isinstance(part, dict) and part.get("type") == "image_url":
                    return True
    return False


class _QuietThreadingHTTPServer(ThreadingHTTPServer):
    daemon_threads = True

    def handle_error(self, request, client_address):
        pass


class MockCloud:
    """Configurable local /v1/chat/completions mock."""

    def __init__(self):
        self.state = {"scenario": "ok", "delay": 1.5, "calls": 0, "requests": []}
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def _json(self, code, obj):
                data = json.dumps(obj, ensure_ascii=False).encode("utf-8")
                self.send_response(code)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def do_POST(self):
                length = int(self.headers.get("Content-Length") or 0)
                raw = self.rfile.read(length) if length else b""
                try:
                    payload = json.loads(raw.decode("utf-8")) if raw else {}
                except ValueError:
                    payload = {}
                st = outer.state
                st["calls"] += 1
                call_no = st["calls"]
                rec = {
                    "path": self.path,
                    "model": payload.get("model"),
                    "max_tokens": payload.get("max_tokens"),
                    "stream": payload.get("stream"),
                    "has_image": _has_image(payload),
                    "messages": payload.get("messages") or [],
                    "auth": self.headers.get("Authorization") or "",
                    "call": call_no,
                }
                st["requests"].append(rec)
                sc = st["scenario"]
                if sc == "timeout":
                    time.sleep(float(st.get("delay", 1.5)))
                    return self._json(200, _ok_payload())
                if sc in ("401", "429", "500", "503"):
                    return self._json(int(sc), {"error": {"message": "synthetic upstream error"}})
                if sc == "reject_image" and _has_image(payload):
                    return self._json(400, {"error": {"message": "image input not supported"}})
                if sc == "empty":
                    return self._json(200, {"choices": [
                        {"message": {"content": ""}, "finish_reason": "stop"}]})
                if sc == "empty_body":
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                if sc == "not_json":
                    data = b"<html>oops</html>"
                    self.send_response(200)
                    self.send_header("Content-Type", "text/html")
                    self.send_header("Content-Length", str(len(data)))
                    self.end_headers()
                    self.wfile.write(data)
                    return
                if sc == "reasoning_only":
                    return self._json(200, {"choices": [{
                        "message": {"content": "", "reasoning_content": "思考中"},
                        "finish_reason": "stop"}]})
                if sc == "reasoning_then_ok":
                    if call_no == 1:
                        return self._json(200, {"choices": [{
                            "message": {"content": "", "reasoning_content": "思考中"},
                            "finish_reason": "stop"}]})
                    return self._json(200, _ok_payload())
                if sc == "length_cut":
                    return self._json(200, {"choices": [{
                        "message": {"content": "部分回答"},
                        "finish_reason": "length"}]})
                if sc == "cut_stream":
                    body = b'{"choices":['
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", "500")
                    self.end_headers()
                    self.wfile.write(body)
                    self.wfile.flush()
                    self.close_connection = True
                    try:
                        self.connection.shutdown(socket.SHUT_RDWR)
                    except OSError:
                        pass
                    return
                return self._json(200, _ok_payload())

        def _ok_payload():
            return {"choices": [{"message": {"content": "成功回答"},
                                 "finish_reason": "stop"}]}

        self.httpd = _QuietThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.httpd.daemon_threads = True
        self.port = self.httpd.server_address[1]
        self.base_url = "http://127.0.0.1:%d/v1" % self.port
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def set_scenario(self, name, reset_requests=True, delay=1.5):
        self.state["scenario"] = name
        self.state["calls"] = 0
        self.state["delay"] = delay
        if reset_requests:
            self.state["requests"] = []

    @property
    def requests(self):
        return self.state["requests"]

    def stop(self):
        try:
            self.httpd.shutdown()
            self.httpd.server_close()
        except Exception:
            pass


def _lock_down_default_config(mod):
    """Defense in depth: never let a product module fall back to the real config.

    Tests pass an explicit private config_path everywhere, but redirect the
    module-level default too so an accidental default construction cannot read
    the production configuration.
    """
    if hasattr(mod, "DEFAULT_CONFIG"):
        mod.DEFAULT_CONFIG = os.path.join(
            TMP, "_unused_isolated_default_config.json")
    return mod


def load_vision_server(stubs=True):
    if stubs:
        install_ros_stubs()
    return _lock_down_default_config(
        load_module_from(VLM_SCRIPT, "vlm_chat_server_test"))


def load_voice_cloud(stubs=True):
    if stubs:
        install_ros_stubs()
    return _lock_down_default_config(
        load_module_from(VOICE_CLOUD, "voice_cloud_node_test"))


def load_voice_web(stubs=True):
    if stubs:
        install_ros_stubs()
    return _lock_down_default_config(
        load_module_from(VOICE_WEB, "voice_web_node_test"))


def wait_thread_result(fn, timeout=15, interval=0.01):
    t0 = time.time()
    while time.time() - t0 < timeout:
        try:
            v = fn()
        except Exception as exc:  # noqa: BLE001
            return {"exc": str(exc)}
        if v:
            return v
        time.sleep(interval)
    return None
