#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Isolated harness for MagicBox docs/TEST-GAPS-2026-12-25.md.

Only reads product source from this repository and loads it with stubs.
No real processes, ROS, GPIO, cameras, audio, network, or config files are touched.
All outputs go to MAGICBOX_TEST_ARTIFACTS
(default: /userdata/magicbox-tests/control).
"""
import asyncio
import sys as _sys
_sys.dont_write_bytecode = True   # never create .pyc next to product sources
import contextlib
import importlib.util
import io
import json
import logging
import os
from pathlib import Path
import queue
import sys
import threading as real_threading
import time as real_time
import traceback
import types

ROOT = Path(__file__).resolve().parents[2]
OUT = Path(os.environ.get("MAGICBOX_TEST_ARTIFACTS",
                          "/userdata/magicbox-tests/control"))
START_PY = str(ROOT / "launch" / "start.py")
GAME_PY = str(ROOT / "app" / "ros_ws" / "src" / "gesture_game_web"
              / "gesture_game_web" / "gesture_game_server.py")

CHECKS = []
LOG_LINES = []


def check(cid, branch, expected, observed, passed, ref=""):
    CHECKS.append({
        "id": cid, "branch": branch, "expected": expected,
        "observed": observed, "passed": bool(passed), "source_ref": ref,
    })
    return bool(passed)


def load_log_handler(mod):
    class H(logging.Handler):
        def emit(self, record):
            try:
                LOG_LINES.append("%s %s %s" % (record.levelname, record.name,
                                               record.getMessage()))
            except Exception:
                pass
    mod.log.handlers = [H()]
    mod.log.propagate = False


# ---------------------------------------------------------------------------
# stubs
# ---------------------------------------------------------------------------
class BreakLoop(Exception):
    pass


EMPTY = object()


class FakeTime:
    def __init__(self, start=1000.0):
        self.now = float(start)
        self.sleeps = []
        self.break_flag = False

    def time(self):
        return self.now

    def sleep(self, dt):
        if self.break_flag:
            self.break_flag = False
            raise BreakLoop()
        self.sleeps.append(float(dt))
        self.now += float(dt)


class FakeP:
    def __init__(self, pid):
        self.pid = pid
        self.returncode = None
        self._alive = True

    def poll(self):
        return None if self._alive else self.returncode

    def wait(self, timeout=None):
        return self.returncode


class FakeProc:
    def __init__(self, spec, clock, auto_ready):
        self.spec = spec
        self.name = spec.name
        self.persistent = bool(getattr(spec, "persistent", False))
        self.critical = bool(getattr(spec, "critical", True))
        self.restart_delay = getattr(spec, "restart_delay", 10.0)
        self.stop_timeout = getattr(spec, "stop_timeout", 6.0)
        self.ready_marker = spec.ready_marker
        self.has_marker = spec.ready_marker is not None
        self.ready_after = spec.ready_after
        self.ready_at = None
        self.failed = False
        self.fail_reason = ""
        self.p = None
        self.exit_reported = True
        self.pump_done = True
        self.t_start = 0.0
        self.starts = 0
        self.stops = 0
        self.clock = clock
        self.auto_ready = auto_ready

    def _next_pid(self):
        self.starts += 1
        return 1000 + self.starts

    def start(self):
        if self.p is not None and self.p.poll() is None:
            return
        self.p = FakeP(self._next_pid())
        self.exit_reported = False
        self.pump_done = True
        self.t_start = self.clock.time()
        if self.auto_ready:
            self.ready_at = self.clock.time()
            self.ready_marker = None

    def alive(self):
        return self.p is not None and self.p.poll() is None

    def stop(self):
        self.stops += 1
        self.exit_reported = True
        if self.p is not None:
            self.p._alive = False
            self.p.returncode = 0

    def die(self, code=1):
        self.p._alive = False
        self.p.returncode = code
        self.exit_reported = False
        self.pump_done = True


class RecordingGate:
    def __init__(self, result=True):
        self.result = result
        self.calls = []

    def set_enabled(self, on):
        self.calls.append(bool(on))
        return self.result if self.result is not None else True


class StepQueue:
    def __init__(self):
        self.pending = []
        self.steps = []
        self.pos = 0
        self.puts = []

    def put(self, item):
        self.pending.append(item)
        self.puts.append(item)

    def get(self, timeout=None):
        if self.pending:
            return self.pending.pop(0)
        if self.pos < len(self.steps):
            fn = self.steps[self.pos]
            self.pos += 1
            r = fn()
            if r is EMPTY:
                raise queue.Empty()
            return r
        return None


class FakeThread:
    def __init__(self, *a, **kw):
        self.started = False

    def start(self):
        self.started = True

    def join(self, timeout=None):
        pass


TIMERS = []


class FakeTimer:
    def __init__(self, delay, fn):
        self.delay = delay
        self.fn = fn
        self.started = False

    def start(self):
        self.started = True
        TIMERS.append(self)


class FakeThreading:
    Thread = FakeThread
    Timer = FakeTimer
    Lock = real_threading.Lock
    Event = real_threading.Event


class FakeControlServer:
    def __init__(self, ctl, host=None, port=None):
        self.ctl = ctl
        self.starts = 0
        self.stops = 0

    def start(self):
        self.starts += 1

    def stop(self):
        self.stops += 1


def load_start(cfg_state):
    for name in ("web", "web.config", "web.vlm_models", "web.api", "lamp",
                 "lamp.ws2812b", "Hobot", "Hobot.GPIO"):
        sys.modules.pop(name, None)

    web = types.ModuleType("web")
    web.__path__ = []
    cfg = types.ModuleType("web.config")

    def config_load():
        return {
            "controller": {
                "voice_resident": cfg_state["resident"],
                "voice_start_timeout": 60.0,
                "api_port": 0,
                "led": False,
            },
            "voice": {
                "backend": cfg_state["backend"],
                "asr_engine": "",
                "llm_model": "fake-llm.gguf",
                "asr_model": "fake-asr.bin",
                "tts_config": "fake-tts",
                "kws_config": "fake-kws",
            },
            "vlm": {"backend": "local", "model": "", "prompt": "",
                    "llm_threads": 0},
            "yolo": {"workconfig": "fake.yaml", "width": 960, "height": 544},
            "gesture": {"left_duty": 9.0, "right_duty": 7.0},
        }

    cfg.load = config_load
    cfg.abspath = lambda p: "/nonexistent/" + str(p)
    cfg.PIN_LABELS = {}
    cfg.BIND_PIN_MIN = 1
    cfg.BIND_PIN_MAX = 27
    cfg.DEFAULTS = {"buttons": []}
    cfg.set_bindings = lambda *a, **k: None
    web.config = cfg

    vlmm = types.ModuleType("web.vlm_models")
    vlmm.DEFAULT_ID = "default"
    vlmm.get = lambda k: None
    vlmm.local_paths = lambda m: ("/nonexistent/a", "/nonexistent/b")
    vlmm.installed = lambda m: False
    vlmm.model_dir = lambda m: "/nonexistent"
    web.vlm_models = vlmm

    api = types.ModuleType("web.api")
    api.ControlServer = FakeControlServer
    web.api = api

    lamp = types.ModuleType("lamp")
    lamp.__path__ = []
    ws = types.ModuleType("lamp.ws2812b")

    class WS2812B:
        def __init__(self, *a, **kw):
            raise RuntimeError("no LED in isolated harness")

    ws.WS2812B = WS2812B
    lamp.ws2812b = ws

    hobot = types.ModuleType("Hobot")
    hobot.__path__ = []
    gpio = types.ModuleType("Hobot.GPIO")
    gpio.BCM = 11
    gpio.IN = 1
    gpio.FALLING = 2
    gpio.setmode = lambda *a, **k: None
    gpio.setwarnings = lambda *a, **k: None
    gpio.setup = lambda *a, **k: None
    gpio.wait_for_edge = lambda *a, **k: None
    gpio.cleanup = lambda *a, **k: None
    hobot.GPIO = gpio

    sys.modules.update({
        "web": web, "web.config": cfg, "web.vlm_models": vlmm,
        "web.api": api, "lamp": lamp, "lamp.ws2812b": ws,
        "Hobot": hobot, "Hobot.GPIO": gpio,
    })

    spec = importlib.util.spec_from_file_location("mb_start_under_test", START_PY)
    mod = importlib.util.module_from_spec(spec)
    sys.modules["mb_start_under_test"] = mod
    spec.loader.exec_module(mod)
    mod.has_package = lambda name: True          # every ROS package "exists"
    mod.mem_available_mb = lambda: 99999.0       # never touch /proc/meminfo
    mod.drop_caches = lambda: True               # never touch /proc
    mod._PREFETCH_FILES = []                     # prefetch becomes a no-op
    mod.threading = FakeThreading()
    load_log_handler(mod)
    return mod


VOICE_NAMES = {"audio", "qwen", "cloud", "voice_web"}


def new_controller(mod, clock, cfg_state, resident):
    cfg_state["resident"] = resident
    mod.VOICE_RESIDENT = resident
    ctl = mod.Controller.__new__(mod.Controller)
    ctl.strip = None
    ctl.led_lock = real_threading.Lock()
    ctl.cmds = StepQueue()
    ctl.done = real_threading.Event()
    ctl.need_idle = real_threading.Event()
    ctl._crash_times = []
    ctl._crash_restart = False
    ctl.modes = mod.build_modes()
    ctl.mode = "idle"
    ctl.active = []
    ctl.base = []
    ctl.gate = RecordingGate()
    ctl.voice_procs = []
    ctl.voice_backend_built = mod.voice_backend() if resident else None
    ctl.t_boot = clock.time()
    ctl._vr_ts, ctl._vr_val = 0.0, None
    ctl.retry_at = {}
    ctl.api = None
    ctl.start_at = 0.0
    ctl.last_result = None
    ctl.pending = None
    ctl.stopping = None
    ctl.bindings = {}
    ctl.pin_mode = {}
    ctl.pin_threads = {}
    ctl._led_calls = []
    ctl._make_proc = lambda spec: FakeProc(
        spec, clock, auto_ready=(spec.name in VOICE_NAMES))
    ctl._led = lambda color=None: ctl._led_calls.append(color)
    ctl.apply_bindings = lambda pairs, persist=True: None
    ctl._startup_animation = lambda: None
    if resident:
        ctl.voice_procs = [ctl._make_proc(s) for s in ctl.modes[3][1]]
        ctl.base.extend(ctl.voice_procs)
    return ctl


def activate_voice(ctl, clock, prestart=True):
    ctl.mode = "voice"
    ctl.active = list(ctl.voice_procs)
    ctl.start_at = clock.time()
    if prestart:
        for p in ctl.voice_procs:
            p.start()
            if p.ready_at is None:
                p.ready_at = clock.time()


def run_steps(ctl, steps):
    ctl.cmds.steps = list(steps)
    ctl.run()


def names(procs):
    return [p.name for p in procs]


# ---------------------------------------------------------------------------
# R02 camera retry / timeout / critical exit
# ---------------------------------------------------------------------------
def r02_first_timeout_recovers():
    cfg = {"resident": False, "backend": "local"}
    mod = load_start(cfg)
    clock = FakeTime()
    mod.time = clock
    ctl = new_controller(mod, clock, cfg, resident=False)
    state = {}

    def st_start():
        return 1

    def st_mark_timeout():
        p = ctl.active[0]
        state["p1"] = p
        state["t_fail"] = clock.time()
        p.failed = True
        p.fail_reason = "has not received image for more than 5 seconds"
        return EMPTY

    def st_noop():
        return EMPTY

    def st_verify_retry():
        p1 = state["p1"]
        p2 = ctl.active[0] if ctl.active else None
        state["p2"] = p2
        check("R02-1a", "首帧图像超时 -> 自动重试一次",
              "第 1 次图像超时触发一次原地重试（旧进程停止、同模式重新启动）",
              "mode=%s old.stops=%s new=%s starts=%s retry_at=%s puts=%s" % (
                  ctl.mode, p1.stops, names(ctl.active), p2.starts if p2 else None,
                  dict(ctl.retry_at), ctl.cmds.puts),
              p1.stops == 1 and p2 is not None and p2 is not p1 and p2.starts == 1
              and names(ctl.active) == ["stereo"] and ctl.cmds.puts == [1],
              "start.py:953-995,1379-1409")
        check("R02-1b", "首帧超时重试等待",
              "MODE_SETTLE 2.5s 后再启动",
              "fake sleeps=%s" % clock.sleeps,
              2.5 in clock.sleeps, "start.py:1406-1407")
        if p2:
            p2.ready_at = clock.time()
        return EMPTY

    def st_verify_ready_switch():
        p2 = state.get("p2")
        ready = ctl._cap_state(p2) if p2 else None
        check("R02-1c", "重试后恢复就绪",
              "新进程收到就绪标记后 _cap_state=ready，卡片为当前相机模式",
              "cap_state=%s mode=%s" % (ready, ctl.mode),
              ready == "ready" and ctl.mode == "stereo",
              "start.py:1429-1437")
        return 2

    def st_mark_gesture_ready():
        p = ctl.active[0]
        state["p_gesture"] = p
        p.ready_at = clock.time()
        return EMPTY

    def st_final():
        pg = state.get("p_gesture")
        check("R02-1d", "恢复后切另一相机模式出帧",
              "切换 gesture，旧 stereo 停止，gesture 启动并就绪",
              "mode=%s active=%s stereo_stops=%s gesture_starts=%s gesture_ready=%s" % (
                  ctl.mode, names(ctl.active), state["p2"].stops if state.get("p2") else None,
                  pg.starts if pg else None,
                  ctl._cap_state(pg) if pg else None),
              ctl.mode == "gesture" and names(ctl.active) == ["gesture"]
              and pg is not None and pg.starts == 1
              and ctl._cap_state(pg) == "ready",
              "start.py:1278-1329")
        return None

    run_steps(ctl, [st_start, st_mark_timeout, st_noop, st_verify_retry,
                    st_verify_ready_switch, st_mark_gesture_ready, st_final])


def r02_second_timeout_within_30s():
    cfg = {"resident": False, "backend": "local"}
    mod = load_start(cfg)
    clock = FakeTime()
    mod.time = clock
    ctl = new_controller(mod, clock, cfg, resident=False)
    state = {"starts": []}

    def st_start():
        state["p1"] = ctl.active[0] if ctl.active else None
        return 1

    def st_mark1():
        state["p1"] = ctl.active[0]
        state["p1"].failed = True
        state["p1"].fail_reason = "has not received image for more than 5 seconds"
        return EMPTY

    def st_noop():
        return EMPTY

    def st_mark2():
        p = ctl.active[0]
        state["p2"] = p
        p.failed = True
        p.fail_reason = "Websocket did not receive image data"
        return EMPTY

    def st_final():
        p1, p2 = state.get("p1"), state.get("p2")
        check("R02-2", "同模式 30 秒内再次超时",
              "不再重试，回 idle，卡片原因含图像超时",
              "mode=%s last_result=%s retry_count=%s starts=%s puts=%s" % (
                  ctl.mode, ctl.last_result, len(ctl.retry_at),
                  [p1.starts if p1 else None, p2.starts if p2 else None],
                  ctl.cmds.puts),
              ctl.mode == "idle" and ctl.last_result is not None
              and "image" in ctl.last_result.get("detail", "")
              and len(ctl.retry_at) == 1 and ctl.cmds.puts == [1]
              and p2 is not None and p2.starts == 1,
              "start.py:1388-1399")
        return None

    run_steps(ctl, [st_start, st_mark1, st_noop, st_mark2, st_noop, st_final])


def r02_normal_startup_timeout():
    cfg = {"resident": False, "backend": "local"}
    mod = load_start(cfg)
    clock = FakeTime()
    mod.time = clock
    ctl = new_controller(mod, clock, cfg, resident=False)
    state = {}

    def st_start():
        state["p"] = ctl.active[0] if ctl.active else None
        return 1

    def st_advance():
        state["p"] = ctl.active[0] if ctl.active else None
        clock.now += 31.0
        return EMPTY

    def st_noop():
        return EMPTY

    def st_final():
        p = state.get("p")
        check("R02-3", "普通启动超时（非图像超时）",
              "超过 STARTUP_TIMEOUT 未就绪 -> _fail -> 回 idle，不自动重试",
              "mode=%s last_result=%s starts=%s retry_at=%s" % (
                  ctl.mode, ctl.last_result, p.starts if p else None, ctl.retry_at),
              ctl.mode == "idle" and ctl.last_result is not None
              and "启动超时" in ctl.last_result.get("detail", "")
              and p is not None and p.starts == 1 and not ctl.retry_at,
              "start.py:1439-1447,1495-1501,970-981")
        return None

    run_steps(ctl, [st_start, st_advance, st_noop, st_final])


def r02_critical_exit():
    cfg = {"resident": False, "backend": "local"}
    mod = load_start(cfg)
    clock = FakeTime()
    mod.time = clock
    ctl = new_controller(mod, clock, cfg, resident=False)
    state = {}

    def st_start():
        return 1

    def st_kill():
        p = ctl.active[0]
        state["p"] = p
        p.die(1)
        clock.break_flag = True
        try:
            ctl._reaper()
        except BreakLoop:
            pass
        return EMPTY

    def st_final():
        p = state["p"]
        check("R02-4", "关键进程异常退出",
              "reaper 判定关键进程退出 -> 原因可见 -> 回 idle，不自动重试",
              "mode=%s last_result=%s need_idle=%s active=%s retry_at=%s" % (
                  ctl.mode, ctl.last_result, ctl.need_idle.is_set(),
                  names(ctl.active), ctl.retry_at),
              ctl.mode == "idle" and ctl.last_result is not None
              and "异常退出" in ctl.last_result.get("detail", "")
              and "stereo" in ctl.last_result.get("detail", "")
              and not ctl.active and not ctl.retry_at
              and p.starts == 1,
              "start.py:1504-1531,1495-1501")
        return None

    run_steps(ctl, [st_start, st_kill, st_final])


def r02_non_image_failure_no_retry():
    cfg = {"resident": False, "backend": "local"}
    mod = load_start(cfg)
    clock = FakeTime()
    mod.time = clock
    ctl = new_controller(mod, clock, cfg, resident=False)
    state = {}

    def st_start():
        return 1

    def st_mark():
        p = ctl.active[0]
        state["p"] = p
        p.failed = True
        p.fail_reason = "init failture"
        return EMPTY

    def st_noop():
        return EMPTY

    def st_final():
        p = state["p"]
        check("R02-5", "非图像超时的失败标记",
              "仅图像超时标记触发重试；init failture 不重试，回 idle 且有原因",
              "mode=%s last_result=%s starts=%s retry_at=%s puts=%s" % (
                  ctl.mode, ctl.last_result, p.starts, ctl.retry_at, ctl.cmds.puts),
              ctl.mode == "idle" and ctl.last_result is not None
              and "init failture" in ctl.last_result.get("detail", "")
              and p.starts == 1 and not ctl.retry_at and not ctl.cmds.puts,
              "start.py:1379-1399")
        return None

    run_steps(ctl, [st_start, st_mark, st_noop, st_final])


# ---------------------------------------------------------------------------
# R03 voice crash self-heal
# ---------------------------------------------------------------------------
def r03_59_and_60_restart():
    cfg = {"resident": True, "backend": "local"}
    mod = load_start(cfg)
    clock = FakeTime()
    mod.time = clock
    ctl = new_controller(mod, clock, cfg, resident=True)
    activate_voice(ctl, clock)
    state = {}
    for p in ctl.voice_procs:
        p.ready_at = clock.time()
    ctl.gate.calls.clear()
    ctl.iso_start = state

    def st_kill59():
        audio = [p for p in ctl.voice_procs if p.name == "audio"][0]
        state["audio"] = audio
        clock.now += 59.0
        audio.die(1)
        clock.break_flag = True
        try:
            ctl._reaper()
        except BreakLoop:
            pass
        return EMPTY

    def st_after59():
        audio = state["audio"]
        check("R03-1a", "关键语音进程就绪后 59 秒退出",
              "早退不自动重启（<60s），回 idle",
              "mode=%s crash_times=%s crash_restart=%s last_result=%s gate=%s audio.stops=%s" % (
                  ctl.mode, ctl._crash_times, ctl._crash_restart, ctl.last_result,
                  ctl.gate.calls, audio.stops),
              ctl.mode == "idle" and not ctl._crash_times
              and not ctl._crash_restart and audio.stops == 0
              and ctl.gate.calls and ctl.gate.calls[-1] is False,
              "start.py:1477-1493,981-995")
        # reset for the 60s case: revive audio and re-enable voice
        audio.start()
        audio.ready_at = clock.now
        ctl._switch(3)
        check("R03-1b", "恢复语音模式（常驻）",
              "再次进入 voice：就绪后直接开闸，不杀常驻进程",
              "mode=%s active=%s gate=%s audio.starts=%s audio.stops=%s" % (
                  ctl.mode, names(ctl.active), ctl.gate.calls,
                  audio.starts, audio.stops),
              ctl.mode == "voice" and ctl.gate.calls[-1] is True
              and audio.starts == 2 and audio.stops == 0,
              "start.py:1337-1377")
        return EMPTY

    def st_kill60():
        audio = state["audio"]
        audio.ready_at = clock.now - 60.0
        audio.die(1)
        clock.break_flag = True
        try:
            ctl._reaper()
        except BreakLoop:
            pass
        return EMPTY

    def st_final():
        audio = state["audio"]
        check("R03-2a", "关键语音进程就绪后 60 秒退出",
              "符合条件的异常：约 2 秒后自动重启 voice，窗口内第 1 次",
              "mode=%s crash_times=%s crash_restart=%s sleeps=%s last_result=%s" % (
                  ctl.mode, ctl._crash_times, ctl._crash_restart,
                  clock.sleeps, ctl.last_result),
              ctl.mode == "voice" and len(ctl._crash_times) == 1
              and not ctl._crash_restart and 2.0 in clock.sleeps,
              "start.py:1477-1493,981-995")
        check("R03-2b", "自愈后成功恢复、可再次问答",
              "voice 重新进入、闸门打开、音频进程已被拉起且常驻未被杀",
              "mode=%s gate=%s active=%s audio.starts=%s audio.stops=%s voice_stops=%s" % (
                  ctl.mode, ctl.gate.calls, names(ctl.active),
                  audio.starts, audio.stops,
                  {p.name: p.stops for p in ctl.voice_procs}),
              ctl.mode == "voice" and ctl.gate.calls and ctl.gate.calls[-1] is True
              and ctl.active == ctl.voice_procs and audio.starts == 3
              and audio.stops == 0
              and all(p.stops == 0 for p in ctl.voice_procs),
              "start.py:970-995,1359-1377")
        return None

    run_steps(ctl, [st_kill59, st_after59, st_kill60, st_final])


def r03_four_crashes_window():
    cfg = {"resident": True, "backend": "local"}
    mod = load_start(cfg)
    clock = FakeTime()
    mod.time = clock
    ctl = new_controller(mod, clock, cfg, resident=True)
    activate_voice(ctl, clock)
    proc = ctl.voice_procs[0]
    flags = []
    lens = []
    for i in range(4):
        clock.now += 100.0
        proc.ready_at = clock.now - 60.0
        ctl._crash_restart = False
        ctl._maybe_crash_restart(proc)
        flags.append(ctl._crash_restart)
        lens.append(len(ctl._crash_times))
    check("R03-3a", "30 分钟内连续 4 次符合条件的异常",
              "前 3 次允许自动重启，第 4 次拒绝",
              "restart_flags=%s crash_times_len=%s" % (flags, lens),
              flags == [True, True, True, False] and lens == [1, 2, 3, 3],
              "start.py:1486-1492")
    clock.now += 1801.0
    proc.ready_at = clock.now - 60.0
    ctl._crash_restart = False
    ctl._maybe_crash_restart(proc)
    check("R03-3b", "窗口过期（>1800s）",
              "旧崩溃记录被淘汰，窗口外可再次自愈",
              "restart_flag=%s crash_times_len=%s" % (
                  ctl._crash_restart, len(ctl._crash_times)),
              ctl._crash_restart is True and len(ctl._crash_times) == 1,
              "start.py:1486-1492")


def r03_page_disconnect_not_kill_audio():
    cfg = {"resident": True, "backend": "local"}
    mod = load_start(cfg)
    clock = FakeTime()
    mod.time = clock
    ctl = new_controller(mod, clock, cfg, resident=True)
    activate_voice(ctl, clock)
    TIMERS.clear()
    audio = [p for p in ctl.voice_procs if p.name == "audio"][0]
    web = [p for p in ctl.voice_procs if p.name == "voice_web"][0]
    web.die(1)
    clock.break_flag = True
    try:
        ctl._reaper()
    except BreakLoop:
        pass
    timer_ok = bool(TIMERS) and abs(TIMERS[-1].delay - 3.0) < 1e-6
    # let the scheduled delayed restart run (real lambda from _reaper)
    if TIMERS:
        TIMERS[-1].fn()
    check("R03-4", "非关键语音页面掉线",
              "voice_web 非关键：只按 restart_delay=3s 重启该页面，不误杀 audio 组",
              "voice_web.starts=%s timer_delays=%s audio.starts=%s audio.stops=%s "
              "audio_alive=%s mode=%s need_idle=%s last_result=%s" % (
                  web.starts, [t.delay for t in TIMERS], audio.starts, audio.stops,
                  audio.alive(), ctl.mode, ctl.need_idle.is_set(), ctl.last_result),
              web.starts == 2 and timer_ok and audio.starts == 1
              and audio.stops == 0 and audio.alive() and ctl.mode == "voice"
              and not ctl.need_idle.is_set() and ctl.last_result is None,
              "start.py:1517-1530,663-667")


def r03_user_stop_no_restart():
    cfg = {"resident": True, "backend": "local"}
    mod = load_start(cfg)
    clock = FakeTime()
    mod.time = clock
    ctl = new_controller(mod, clock, cfg, resident=True)
    activate_voice(ctl, clock)
    ctl.gate.calls.clear()
    ctl._switch(3)
    check("R03-5", "用户主动停止语音",
              "active 停止不改用崩溃自愈；常驻进程保留、闸门关闭、不自启",
              "mode=%s gate=%s crash_restart=%s crash_times=%s active=%s "
              "voice_procs_alive=%s voice_stops=%s" % (
                  ctl.mode, ctl.gate.calls, ctl._crash_restart, ctl._crash_times,
                  names(ctl.active), [p.alive() for p in ctl.voice_procs],
                  {p.name: p.stops for p in ctl.voice_procs}),
              ctl.mode == "idle" and ctl.gate.calls == [False]
              and not ctl._crash_restart and not ctl._crash_times
              and not ctl.active
              and all(p.alive() for p in ctl.voice_procs)
              and all(p.stops == 0 for p in ctl.voice_procs),
              "start.py:1259-1276,1411-1426")


# ---------------------------------------------------------------------------
# F16 simulatable: resident switch / backend rebuild / non-resident release
# ---------------------------------------------------------------------------
def f16_resident_switch():
    cfg = {"resident": True, "backend": "local"}
    mod = load_start(cfg)
    clock = FakeTime()
    mod.time = clock
    ctl = new_controller(mod, clock, cfg, resident=True)
    activate_voice(ctl, clock)
    for p in ctl.voice_procs:
        if p.ready_at is None:
            p.ready_at = clock.time()
    ctl.gate.calls.clear()
    starts_before = {p.name: p.starts for p in ctl.voice_procs}
    ctl._switch(1)
    check("F16-1a", "常驻时切走",
              "切到相机模式：只关语音闸门（切走不响应），常驻进程不停止",
              "mode=%s gate=%s voice_alive=%s voice_stops=%s base=%s active=%s" % (
                  ctl.mode, ctl.gate.calls,
                  [p.alive() for p in ctl.voice_procs],
                  {p.name: p.stops for p in ctl.voice_procs},
                  names(ctl.base), names(ctl.active)),
              ctl.mode == "stereo" and ctl.gate.calls == [False]
              and all(p.alive() for p in ctl.voice_procs)
              and all(p.stops == 0 for p in ctl.voice_procs)
              and all(p in ctl.base for p in ctl.voice_procs)
              and names(ctl.active) == ["stereo"],
              "start.py:1244-1257,1280-1281,1266-1267")
    ctl._switch(3)
    starts_after = {p.name: p.starts for p in ctl.voice_procs}
    check("F16-1b", "常驻时切回",
              "切回 voice：闸门打开、不重复加载（start 次数不变）、可再次服务",
              "mode=%s gate=%s starts_before=%s starts_after=%s stops=%s active=%s" % (
                  ctl.mode, ctl.gate.calls, starts_before, starts_after,
                  {p.name: p.stops for p in ctl.voice_procs}, names(ctl.active)),
              ctl.mode == "voice" and ctl.gate.calls == [False, True]
              and starts_after == starts_before
              and all(p.stops == 0 for p in ctl.voice_procs)
              and ctl.active == ctl.voice_procs,
              "start.py:1244-1257,1359-1377")


def f16_backend_rebuild():
    cfg = {"resident": True, "backend": "cloud"}
    mod = load_start(cfg)
    clock = FakeTime()
    mod.time = clock
    ctl = new_controller(mod, clock, cfg, resident=True)
    activate_voice(ctl, clock)
    for p in ctl.voice_procs:
        if p.ready_at is None:
            p.ready_at = clock.time()
    old_procs = list(ctl.voice_procs)
    old_specs = {p.name: p.spec.name for p in old_procs}
    ctl.gate.calls.clear()
    ctl._switch(1)                       # leave voice; resident procs kept
    cfg["backend"] = "local"             # save new backend while on camera
    ctl._switch(3)                       # switch back -> rebuild resident group
    new_names = names(ctl.voice_procs)
    new_specs = {p.name: p.spec.name for p in ctl.voice_procs}
    new_llm = [p for p in ctl.voice_procs if p.name in ("qwen", "cloud")]
    check("F16-2", "常驻切换云/本地后端后重建",
              "后端变化后重建常驻语音组：旧组停止，新后端 spec 正确且就绪",
              "old_specs=%s new_names=%s new_specs=%s backend_built=%s old_stops=%s "
              "mode=%s gate=%s active=%s new_starts=%s" % (
                  old_specs, new_names, new_specs, ctl.voice_backend_built,
                  {p.name: p.stops for p in old_procs}, ctl.mode, ctl.gate.calls,
                  names(ctl.active),
                  {p.name: p.starts for p in ctl.voice_procs}),
              ctl.voice_backend_built == "local"
              and [p.spec.name for p in new_llm] == ["qwen"]
              and "cloud" not in new_specs
              and all(p.stops == 1 for p in old_procs)
              and all(p not in ctl.base and p not in ctl.active for p in old_procs)
              and ctl.mode == "voice" and ctl.gate.calls[-1] is True
              and ctl.active == ctl.voice_procs
              and all(p.starts >= 1 for p in ctl.voice_procs),
              "start.py:1244-1257")
    check("F16-2b", "切换后端时旧常驻组先关闸",
              "重建前关闭语音闸门",
              "gate_calls=%s" % ctl.gate.calls,
              ctl.gate.calls[0] is False and ctl.gate.calls[-1] is True,
              "start.py:1245-1248")


def f16_backend_rebuild_local_to_cloud():
    cfg = {"resident": True, "backend": "local"}
    mod = load_start(cfg)
    clock = FakeTime()
    mod.time = clock
    ctl = new_controller(mod, clock, cfg, resident=True)
    activate_voice(ctl, clock)
    for p in ctl.voice_procs:
        if p.ready_at is None:
            p.ready_at = clock.time()
    old_procs = list(ctl.voice_procs)
    ctl.gate.calls.clear()
    ctl._switch(1)
    cfg["backend"] = "cloud"
    ctl._switch(3)
    new_llm = [p for p in ctl.voice_procs if p.name in ("qwen", "cloud")]
    check("F16-2c", "常驻：本地后端切到云后端后重建",
              "新常驻组使用 cloud spec，旧 qwen 组停止，语音恢复就绪",
              "old_specs=%s new_names=%s new_specs=%s backend_built=%s old_stops=%s "
              "mode=%s gate=%s active=%s" % (
                  {p.name: p.spec.name for p in old_procs}, names(ctl.voice_procs),
                  {p.name: p.spec.name for p in ctl.voice_procs},
                  ctl.voice_backend_built, {p.name: p.stops for p in old_procs},
                  ctl.mode, ctl.gate.calls, names(ctl.active)),
              ctl.voice_backend_built == "cloud"
              and [p.spec.name for p in new_llm] == ["cloud"]
              and all(p.stops == 1 for p in old_procs)
              and all(p not in ctl.base and p not in ctl.active for p in old_procs)
              and ctl.mode == "voice" and ctl.gate.calls[-1] is True
              and ctl.active == ctl.voice_procs,
              "start.py:1244-1257")


def f16_nonresident_release():
    cfg = {"resident": False, "backend": "local"}
    mod = load_start(cfg)
    clock = FakeTime()
    mod.time = clock
    ctl = new_controller(mod, clock, cfg, resident=False)
    ctl._switch(3)
    voice_active = list(ctl.active)
    audio = [p for p in voice_active if p.name == "audio"][0]
    check("F16-3a", "非常驻启动语音",
              "非驻留：语音按需启动，audio 等进程可正常启动，不使用常驻闸门",
              "mode=%s active=%s gate_calls=%s persistent=%s" % (
                  ctl.mode, names(ctl.active), ctl.gate.calls,
                  {p.name: p.persistent for p in ctl.active}),
              ctl.mode == "voice" and names(ctl.active)[:2] == ["audio", "qwen"]
              and not ctl.gate.calls
              and all(not p.persistent for p in ctl.active),
              "start.py:1244,1302-1329,641-667")
    ctl._switch(1)
    check("F16-3b", "非常驻切走释放音频",
              "切到相机模式：audio 等非常驻语音进程被停止释放",
              "mode=%s active=%s audio.stops=%s audio_alive=%s voice_active_stops=%s" % (
                  ctl.mode, names(ctl.active), audio.stops, audio.alive(),
                  {p.name: p.stops for p in voice_active}),
              ctl.mode == "stereo" and names(ctl.active) == ["stereo"]
              and audio.stops == 1 and not audio.alive()
              and all(p.stops == 1 for p in voice_active),
              "start.py:1411-1426,1280-1294")


def f16_gate_failure_observation():
    cfg = {"resident": True, "backend": "local"}
    mod = load_start(cfg)
    clock = FakeTime()
    mod.time = clock
    ctl = new_controller(mod, clock, cfg, resident=True)
    ctl.gate = RecordingGate(result=False)
    ctl._switch(3)
    check("F16-OBS", "常驻开闸失败（附加观察）",
              "记录行为：闸门 set_enabled 返回 False 时是否仍宣称 voice 就绪",
              "mode=%s gate_calls=%s last_result=%s active=%s" % (
                  ctl.mode, ctl.gate.calls, ctl.last_result, names(ctl.active)),
              ctl.mode == 'idle' and ctl.gate.calls == [True,False] and not ctl.active and ctl.last_result['mode']=='voice' and '启用失败' in ctl.last_result['detail'],
              'start.py:1362-1373（开闸失败不能误报就绪）')


# ---------------------------------------------------------------------------
# F14 gesture game events (real gesture_game_server.py methods)
# ---------------------------------------------------------------------------
class Rect:
    def __init__(self, w, h, x=0, y=0):
        self.width = w
        self.height = h
        self.x_offset = x
        self.y_offset = y


class Roi:
    def __init__(self, rtype, w, h, x=0, y=0):
        self.type = rtype
        self.rect = Rect(w, h, x, y)


class Attr:
    def __init__(self, atype, confidence, value):
        self.type = atype
        self.confidence = confidence
        self.value = value


class Target:
    def __init__(self, rois, attrs, track_id=1, ttype="person"):
        self.rois = rois
        self.attributes = attrs
        self.track_id = track_id
        self.type = ttype


class Msg:
    def __init__(self, targets):
        self.targets = targets


class FakeLogger:
    def __init__(self):
        self.lines = []

    def info(self, msg):
        self.lines.append(msg)


class FakeClient:
    def __init__(self):
        self.sent = []
        self.closed = False

    async def send(self, msg):
        if self.closed:
            raise RuntimeError("client closed")
        self.sent.append(msg)

    async def close(self):
        self.closed = True


class FakeLoop:
    def __init__(self):
        self.pending = []
        self.errors = []

    def flush(self):
        for coro in self.pending:
            try:
                asyncio.run(coro)
            except Exception as exc:
                self.errors.append(str(exc))
        self.pending = []


class AsyncioProxy:
    """Only the coroutine scheduling hook used by broadcast(); no real loop."""

    @staticmethod
    def run_coroutine_threadsafe(coro, loop=None):
        loop.pending.append(coro)


def load_game():
    for name in ("rclpy", "rclpy.node", "ai_msgs", "ai_msgs.msg", "websockets"):
        sys.modules.pop(name, None)
    rclpy = types.ModuleType("rclpy")
    rclpy.init = lambda *a, **k: None
    rclpy.spin = lambda *a, **k: None
    rclpy.ok = lambda: False
    rclpy.shutdown = lambda: None
    node = types.ModuleType("rclpy.node")

    class Node:
        def __init__(self, *a, **k):
            pass

        def declare_parameter(self, name, value):
            return types.SimpleNamespace(value=value)

        def create_subscription(self, *a, **k):
            pass

        def get_logger(self):
            return FakeLogger()

        def destroy_node(self):
            pass

    node.Node = Node
    ai = types.ModuleType("ai_msgs")
    aim = types.ModuleType("ai_msgs.msg")
    aim.PerceptionTargets = object
    websockets = types.ModuleType("websockets")
    websockets.serve = lambda *a, **k: None
    sys.modules.update({
        "rclpy": rclpy, "rclpy.node": node, "ai_msgs": ai,
        "ai_msgs.msg": aim, "websockets": websockets,
    })
    spec = importlib.util.spec_from_file_location("mb_game_under_test", GAME_PY)
    mod = importlib.util.module_from_spec(spec)
    sys.modules["mb_game_under_test"] = mod
    spec.loader.exec_module(mod)
    mod.asyncio = AsyncioProxy()
    return mod


def new_game_server(mod):
    srv = mod.GestureFlappyServer.__new__(mod.GestureFlappyServer)
    srv.topic = "/tros_perc_fusion"
    srv.http_port = 0
    srv.ws_port = 0
    srv.web_dir = "/nonexistent"
    srv._ws_clients = set()
    srv.loop = FakeLoop()
    srv.last_gesture = None
    srv.logger = FakeLogger()
    srv.get_logger = lambda: srv.logger
    return srv


def send_event(srv, msg):
    srv.loop.pending = []
    srv.on_gesture_msg(msg)
    srv.loop.flush()


def f14_events():
    mod = load_game()
    srv = new_game_server(mod)

    # --- multi-hand / multi-attribute / target selection ---
    t1 = Target(
        rois=[Roi("hand", 40, 50, 10, 20), Roi("hand", 10, 10)],
        attrs=[Attr("gesture", 0.60, 11.0), Attr("gesture", 0.95, 5.0),
               Attr("face", 0.99, 14.0)],
        track_id=7, ttype="person")
    t2 = Target(rois=[Roi("hand", 30, 30)], attrs=[Attr("gesture", 0.99, 14.0)],
                track_id=8, ttype="person")
    send_event(srv, Msg([t1, t2]))
    ev = srv.last_gesture
    check("F14-1a", "多手 + 多属性选择最大手框",
              "跨 target 选 hand 面积最大的手框；同 target 内选 confidence 最大的 gesture 属性",
              "event=%s" % json.dumps(ev, ensure_ascii=False, sort_keys=True),
              ev is not None and ev["track_id"] == 7 and ev["name"] == "Palm"
              and ev["value"] == 5 and ev["confidence"] == 0.95
              and ev["hand_area"] == 2000 and ev["flap"] is True
              and ev["target_type"] == "person" and ev["selected"] == "largest_hand"
              and ev["hand_center"] == {"x": 30.0, "y": 45.0,
                                        "width": 40, "height": 50},
              "gesture_game_server.py:99-159")
    check("F14-1b", "位置与动作字段",
              "hand_center = ROI offset + w/2,h/2；包含 name/value/confidence/track_id/target_type/flap/selected",
              "keys=%s center=%s" % (sorted(ev.keys()), ev.get("hand_center")),
              set(["type", "name", "value", "confidence", "track_id", "target_type",
                   "hand_area", "selected", "flap", "hand_center"]).issubset(ev.keys()),
              "gesture_game_server.py:136-153")

    # --- rounding / mapping / flap flags ---
    mapping = {2: "ThumbUp", 3: "Victory", 4: "Mute", 5: "Palm", 11: "Okay",
               12: "ThumbLeft", 13: "ThumbRight", 14: "Awesome", 15: "PinchMove",
               16: "PinchRotateAntiClockwise", 17: "PinchRotateClockwise"}
    flap_true = {"ThumbUp", "Victory", "Palm", "Okay", "Awesome"}
    bad = []
    for val in sorted(mapping):
        send_event(srv, Msg([Target([Roi("hand", 10, 10)],
                                    [Attr("gesture", 0.8, float(val))],
                                    track_id=val)]))
        e = srv.last_gesture
        if e["value"] != val or e["name"] != mapping[val] or e["flap"] != (mapping[val] in flap_true):
            bad.append((val, e))
    send_event(srv, Msg([Target([Roi("hand", 10, 10)],
                                [Attr("gesture", 0.8, 7.0)], track_id=99)]))
    unk = srv.last_gesture
    check("F14-2", "手势编号映射与 flap 标记",
              "2..17 映射正确；Unknown 保留 Unknown(n)；flap 仅 Palm/ThumbUp/Victory/Okay/Awesome",
              "bad=%s unknown=%s" % (bad, unk),
              not bad and unk["name"] == "Unknown(7)" and unk["value"] == 7
              and unk["flap"] is False,
              "gesture_game_server.py:14-28,134-145")

    rounding = []
    for raw, want in [(11.4, 11), (11.5, 12), (14.4, 14), (14.5, 15), (10.6, 11)]:
        send_event(srv, Msg([Target([Roi("hand", 10, 10)],
                                    [Attr("gesture", 0.66666, raw)], track_id=1)]))
        e = srv.last_gesture
        rounding.append((raw, e["value"], e["name"], e["confidence"]))
        if e["value"] != want:
            break
    check("F14-2b", "value 四舍五入（floor(x+0.5)）与置信度 4 位",
              "11.4->11, 11.5->12, 14.4->14, 14.5->15, 10.6->11；confidence=round(...,4)",
              "observed=%s" % rounding,
              rounding == [(11.4, 11, "Okay", 0.6667), (11.5, 12, "ThumbLeft", 0.6667),
                           (14.4, 14, "Awesome", 0.6667), (14.5, 15, "PinchMove", 0.6667),
                           (10.6, 11, "Okay", 0.6667)],
              "gesture_game_server.py:133-141")

    # --- empty frames / no gesture attributes ---
    before = json.dumps(srv.last_gesture, sort_keys=True)
    srv.loop.pending = []
    client = FakeClient()
    srv._ws_clients = {client}
    srv.on_gesture_msg(Msg([]))
    srv.on_gesture_msg(Msg([Target([Roi("hand", 10, 10)], [], track_id=2)]))
    srv.on_gesture_msg(Msg([Target([Roi("hand", 10, 10)],
                                   [Attr("face", 0.9, 11.0)], track_id=3)]))
    pending_before_flush = len(srv.loop.pending)
    srv.loop.flush()
    delivered = len(client.sent)
    srv._ws_clients.clear()
    after = json.dumps(srv.last_gesture, sort_keys=True)
    check("F14-3", "空帧 / 无 gesture 属性",
              "不更新 last_gesture、不广播（有在线客户端时也不发送）",
              "unchanged=%s pending_broadcasts=%s delivered=%s" % (
                  before == after, pending_before_flush, delivered),
              before == after and pending_before_flush == 0 and delivered == 0,
              "gesture_game_server.py:122-131")

    # --- gesture attr but no ROI ---
    srv.loop.pending = []
    srv._ws_clients = {FakeClient()}
    srv.on_gesture_msg(Msg([Target([], [Attr("gesture", 0.8, 11.0)], track_id=4)]))
    pending = len(srv.loop.pending)
    srv.loop.flush()
    client = list(srv._ws_clients)[0]
    delivered = len(client.sent)
    srv._ws_clients.clear()
    ev = srv.last_gesture
    check("F14-4", "有 gesture 属性但无 ROI",
              "仍广播事件：hand_area=0、无 hand_center、selected=largest_hand，客户端收到 1 条",
              "event=%s broadcasts=%s delivered=%s" % (
                  json.dumps(ev, sort_keys=True), pending, delivered),
              ev["track_id"] == 4 and ev["hand_area"] == 0
              and "hand_center" not in ev and ev["selected"] == "largest_hand"
              and pending == 1 and delivered == 1,
              "gesture_game_server.py:99-153")

    # --- no hand ROI: falls back to any ROI ---
    srv.loop.pending = []
    srv.on_gesture_msg(Msg([Target([Roi("face", 30, 40, 5, 6)],
                                   [Attr("gesture", 0.8, 2.0)], track_id=5)]))
    srv.loop.pending = []
    srv.on_gesture_msg(Msg([Target([Roi("face", 30, 40, 5, 6)],
                                   [Attr("gesture", 0.8, 2.0)], track_id=5)]))
    srv.loop.flush()
    ev = srv.last_gesture
    check("F14-OBS", "无手框时回退到任意 ROI（附加观察）",
              "记录行为：selected 仍为 largest_hand，hand_area/hand_center 来自 face ROI",
              "event=%s" % json.dumps(ev, sort_keys=True),
              ev["hand_area"] == 1200 and ev["selected"] == "largest_hand"
              and ev["hand_center"] == {"x": 20.0, "y": 26.0,
                                        "width": 30, "height": 40},
              "gesture_game_server.py:99-116,136-153（仅观察，非清单显式验收项）")

    return mod


def f14_ws_broadcast():
    mod = load_game()
    srv = new_game_server(mod)
    msg = Msg([Target([Roi("hand", 20, 30, 1, 2)],
                      [Attr("gesture", 0.9, 11.0)], track_id=10)])

    async def settle():
        for coro in list(srv.loop.pending):
            await coro
        srv.loop.pending.clear()

    async def ws_scenario():
        srv._ws_clients = set()
        srv.loop = FakeLoop()
        ev1, ev2, ev3 = asyncio.Event(), asyncio.Event(), asyncio.Event()
        ws1 = FakeWS(ev1)
        ws2 = FakeWS(ev2)
        t1 = asyncio.create_task(srv.ws_handler(ws1))
        t2 = asyncio.create_task(srv.ws_handler(ws2))
        await asyncio.sleep(0)
        await asyncio.sleep(0)
        two_registered = len(srv._ws_clients) == 2
        # broadcast to both connected clients (via broadcast(), scheduled by proxy)
        srv.on_gesture_msg(msg)
        await settle()
        both_got = len(ws1.sent) == 2 and len(ws2.sent) == 2
        # ws1 disconnects
        ev1.set()
        await t1
        after_disc = srv._ws_clients == {ws2}
        # ws3 reconnects
        ws3 = FakeWS(ev3)
        t3 = asyncio.create_task(srv.ws_handler(ws3))
        await asyncio.sleep(0)
        await asyncio.sleep(0)
        after_reconnect = srv._ws_clients == {ws2, ws3}
        srv.on_gesture_msg(msg)
        await settle()
        no_old_client = len(ws1.sent) == 2
        reconnect_got = len(ws2.sent) == 3 and len(ws3.sent) == 2
        ev2.set()
        ev3.set()
        await t2
        await t3
        return dict(two_registered=two_registered, both_got=both_got,
                    after_disc=after_disc, after_reconnect=after_reconnect,
                    no_old_client=no_old_client, reconnect_got=reconnect_got,
                    hello1=ws1.sent[0] if ws1.sent else None,
                    final_empty=not srv._ws_clients,
                    errors=[])

    r = asyncio.run(ws_scenario())
    hello = json.loads(r["hello1"]) if r["hello1"] else {}
    check("F14-5", "双客户端广播 / 断线 / 重连",
              "两个 WS 客户端都收到；一个断开后广播只给剩余；新连接收到后续广播；hello 含 topic",
              "result=%s" % json.dumps(r, ensure_ascii=False, sort_keys=True),
              all([r["two_registered"], r["both_got"], r["after_disc"],
                   r["after_reconnect"], r["no_old_client"], r["reconnect_got"],
                   r["final_empty"]])
              and hello.get("type") == "hello" and hello.get("topic") == "/tros_perc_fusion"
              and not r["errors"],
              "gesture_game_server.py:91-97,161-166")


class FakeWS:
    def __init__(self, event):
        self.event = event
        self.sent = []
        self.closed = False

    async def send(self, msg):
        self.sent.append(msg)

    async def wait_closed(self):
        await self.event.wait()

    async def close(self):
        self.closed = True


# ---------------------------------------------------------------------------
def safe_run(fn, cid, branch):
    try:
        fn()
    except Exception as exc:
        check(cid, branch, "场景无异常完成", "EXCEPTION: %r\n%s" % (
            exc, traceback.format_exc()), False, "harness")


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    scenarios = [
        (r02_first_timeout_recovers, "R02-A", "R02 首帧超时后恢复"),
        (r02_second_timeout_within_30s, "R02-B", "R02 30s 内再次超时"),
        (r02_normal_startup_timeout, "R02-C", "R02 普通启动超时"),
        (r02_critical_exit, "R02-D", "R02 关键进程退出"),
        (r02_non_image_failure_no_retry, "R02-E", "R02 非图像失败标记不重试"),
        (r03_59_and_60_restart, "R03-A", "R03 59s/60s 退出与恢复"),
        (r03_four_crashes_window, "R03-B", "R03 4 次上限与窗口过期"),
        (r03_page_disconnect_not_kill_audio, "R03-C", "R03 非关键页面掉线"),
        (r03_user_stop_no_restart, "R03-D", "R03 用户主动停止"),
        (f16_resident_switch, "F16-A", "F16 常驻切走/切回"),
        (f16_backend_rebuild, "F16-B", "F16 后端切换重建"),
        (f16_backend_rebuild_local_to_cloud, "F16-B2", "F16 本地到云重建"),
        (f16_nonresident_release, "F16-C", "F16 非常驻释放音频"),
        (f16_gate_failure_observation, "F16-OBS", "F16 附加观察"),
        (f14_events, "F14-E", "F14 手势游戏事件"),
        (f14_ws_broadcast, "F14-W", "F14 WebSocket 广播/重连"),
    ]
    for fn, cid, branch in scenarios:
        safe_run(fn, cid, branch)

    summary = {
        "total_checks": len(CHECKS),
        "passed": sum(1 for c in CHECKS if c["passed"]),
        "failed": sum(1 for c in CHECKS if not c["passed"]),
        "failed_ids": [c["id"] for c in CHECKS if not c["passed"]],
    }
    result = {
        "meta": {
            "generated_at": real_time.strftime("%Y-%m-%dT%H:%M:%S%z"),
            "host": os.uname().nodename,
            "python": sys.version.split()[0],
            "sources": [START_PY, GAME_PY],
            "isolation": "importlib load of real source with stub modules; "
                         "FakeTime/FakeProc/FakeGate/FakeQueue; no subprocess/ROS/"
                         "GPIO/network/config write",
            "output_dir": str(OUT),
        },
        "summary": summary,
        "checks": CHECKS,
        "log": LOG_LINES,
    }
    with open(OUT / "results.json", "w", encoding="utf-8") as fp:
        json.dump(result, fp, ensure_ascii=False, indent=2, sort_keys=False)
    with open(OUT / "run.log", "w", encoding="utf-8") as fp:
        fp.write("\n".join(LOG_LINES) + "\n")
    print(json.dumps(summary, ensure_ascii=False))
    for c in CHECKS:
        print("%-8s %s  %s" % (c["id"], "PASS" if c["passed"] else "FAIL",
                               c["branch"]))
    return 0 if summary["failed"] == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
