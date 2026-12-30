#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""MagicBox 稳定性测试的公共运行器（由 endurance.py / verify_switch.py 调用）。

这里保留原板端长测夹具的核心流程与保护线：
  * 30 轮，每轮 stereo -> yolo -> vlm -> game；
  * 每轮请求到 ready 的计口径不变，超时 85 秒，ready 后停 1 秒；
  * 温度 >=85C、MemAvailable <=500 MiB、/dev/shm 余量 <=600 MiB 中止；
  * 完整长测在切换后单独启动 YOLO，按其第一帧起满 7200 秒，30 秒一窗；
  * YOLO 消息中断 >10 秒或模式被外部接管即失败；
  * 只通过控制器的同名再发接口关闭本夹具拥有的模式，不按进程名杀进程。

产物只写 MAGICBOX_TEST_ARTIFACTS（默认 /userdata/magicbox-tests/stability）
下的新运行目录，运行目录不可已存在，避免覆盖历史证据。
"""
from __future__ import annotations

import argparse
import json
import os
import re
import signal
import subprocess as sp
import time
import traceback
import urllib.request as u
from pathlib import Path
from time import monotonic as clock

MODES = ("stereo", "yolo", "vlm", "game")
SWITCH_CYCLES = 30
SOAK_SECONDS = 7200
DEFAULT_ARTIFACTS = "/userdata/magicbox-tests/stability"
_RUN_ID_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}")


def require_repo_root(root):
    """校验脚本位于预期仓库内，并要求在仓库根目录执行。"""
    root = Path(root).resolve()
    if not root.is_dir():
        raise SystemExit("仓库根目录不存在: %s" % root)
    if Path.cwd().resolve() != root:
        raise SystemExit(
            "请在 MagicBox 仓库根目录执行（期望 %s，当前 %s）"
            % (root, Path.cwd().resolve())
        )
    return root


def artifact_base(root):
    """返回产物根目录；默认与仓库分离，且拒绝落在仓库内。"""
    root = Path(root).resolve()
    raw = os.environ.get("MAGICBOX_TEST_ARTIFACTS") or DEFAULT_ARTIFACTS
    base = Path(raw).expanduser().resolve()
    if base == root or root in base.parents:
        raise SystemExit("MAGICBOX_TEST_ARTIFACTS 不能位于仓库内: %s" % base)
    base.mkdir(parents=True, exist_ok=True, mode=0o700)
    return base


def new_run_dir(root, prefix, run_id=None):
    """在产物根目录下独占新建一个运行目录，不覆盖旧目录。"""
    base = artifact_base(root)
    if run_id is None:
        run_id = "%s-%s-%s" % (prefix, time.strftime("%Y%m%d-%H%M%S"), os.getpid())
    elif not isinstance(run_id, str) or not _RUN_ID_RE.fullmatch(run_id):
        raise SystemExit("run-id 只能是单个安全目录名 [A-Za-z0-9._-]，且不超过 128 字符")
    run_dir = base / run_id
    run_dir.mkdir(mode=0o700, exist_ok=False)
    return run_dir


class StabilityRunner:
    """保留原夹具状态机、采样字段与保护线的长测执行器。"""

    def __init__(self, root, run_dir, config_path, config_before, with_soak):
        self.root = Path(root)
        self.run_dir = Path(run_dir)
        self.config_path = Path(config_path)
        self.config_before = config_before
        self.with_soak = bool(with_soak)
        self.events_path = self.run_dir / "events.jsonl"
        self.stream = None
        self.started = clock()
        self.last_sample = -100.0
        self.cycles = []
        self.rounds = 0
        self.own = None

    def log(self, kind, **kw):
        record = {
            "time": time.strftime("%F %T"),
            "elapsed": round(clock() - self.started, 2),
            "kind": kind,
            **kw,
        }
        self.stream.write(json.dumps(record, ensure_ascii=False) + "\n")
        state = json.dumps(record, ensure_ascii=False)
        (self.run_dir / "state.tmp").write_text(state, encoding="utf-8")
        (self.run_dir / "latest.json").write_text(state, encoding="utf-8")

    def api(self, path="api/state", port=8091, data=None):
        with u.urlopen("http://127.0.0.1:%d/%s" % (port, path), data, timeout=6) as response:
            return json.load(response)

    def idle(self):
        state = self.api()
        return state["mode"] == "idle" and all(
            item["status"] == "idle" for item in state["modes"]
        )

    def toggle(self, name):
        self.api(data=("mode=" + name).encode(), path="api/mode")

    def info(self, name):
        raw = sp.check_output(
            ["systemctl", "show", "magicbox-" + name, "-p", "MainPID", "--value"]
        )
        pid = int(raw)
        assert pid > 0
        proc = Path("/proc") / str(pid)
        rss_kib = int((proc / "statm").read_text().split()[1]) * os.sysconf("SC_PAGE_SIZE") // 1024
        return [pid, len(list((proc / "fd").iterdir())), rss_kib]

    def metrics(self, tag):
        stats = self.api("api/stats", 8090)
        temps = stats["temp"]
        available = int(
            Path("/proc/meminfo").read_text().split("MemAvailable:")[1].split()[0]
        ) // 1024
        shm = os.statvfs("/dev/shm")
        shm_free = shm.f_bavail * shm.f_frsize // 1048576
        self.log(
            "sample",
            tag=tag,
            shm_free=shm_free,
            temps=temps,
            available=available,
            controller=self.info("start"),
            web=self.info("web"),
            bpu=stats["bpu"],
        )
        self.last_sample = clock()
        # 历史保护线：达到/超过即中止，所以通过条件保持严格不等式。
        assert shm_free > 600 and max(temps.values()) < 85 and available > 500, \
            "thermal/memory guard"

    def verify(self, name):
        state = self.api()
        return state["mode"] == name and [
            item["name"] for item in state["modes"] if item["status"] == "ready"
        ] == [name]

    def activate(self, name, cycle):
        if self.own:
            assert self.verify(self.own), "mode changed outside test"
        else:
            assert self.idle()
        self.own = name
        started = clock()
        self.log("request", mode=name, cycle=cycle)
        self.toggle(name)
        while not self.verify(name):
            if clock() - started > 85:
                raise TimeoutError(name)
            if clock() - self.last_sample >= 15:
                self.metrics("transition")
            time.sleep(0.45)
        seconds = round(clock() - started, 2)
        self.cycles.append((name, seconds))
        self.log("ready", mode=name, cycle=cycle, seconds=seconds)
        if name == "vlm":
            assert self.api("state", 8092)["ready"]
        if name == "game":
            assert u.urlopen("http://127.0.0.1:8088/", timeout=5).status == 200
        if clock() - self.last_sample >= 15:
            self.metrics(name)
        time.sleep(1)

    def stop(self):
        if self.own is None:
            return
        for _ in range(100):
            state = self.api()
            mode = state["mode"]
            if self.idle():
                self.own = None
                return
            if mode == self.own and any(
                item["name"] == self.own and item["status"] in ("ready", "starting")
                for item in state["modes"]
            ):
                self.toggle(self.own)
                break
            if mode not in ("idle", self.own):
                raise RuntimeError("external intervention: " + mode)
            time.sleep(0.5)
        for _ in range(80):
            if self.idle():
                self.own = None
                return
            time.sleep(0.5)
        raise TimeoutError("stop")

    def _soak(self):
        self.activate("yolo", 31)
        import rclpy
        from ai_msgs.msg import PerceptionTargets
        from rclpy.qos import qos_profile_sensor_data

        rclpy.init()
        node = rclpy.create_node("magicbox_stability_observer")
        count = [0]
        last = [clock()]
        gap = [0.0]

        def frame(_message):
            now = clock()
            count[0] += 1
            gap[0] = max(gap[0], now - last[0])
            last[0] = now

        node.create_subscription(
            PerceptionTargets, "/hobot_dnn_detection", frame, qos_profile_sensor_data
        )
        try:
            while not count[0] and clock() - last[0] < 25:
                rclpy.spin_once(node, timeout_sec=0.3)
            assert count[0], "no YOLO messages"
            begin = window = clock()
            prev = count[0]
            gap[0] = 0.0
            self.log("soak_start")
            while clock() - begin < SOAK_SECONDS:
                rclpy.spin_once(node, timeout_sec=0.5)
                now = clock()
                if now - last[0] > 10:
                    raise RuntimeError("no YOLO data for 10s")
                if now - window >= 30:
                    assert self.verify("yolo")
                    self.metrics("soak")
                    self.log(
                        "rate",
                        duration=round(now - begin, 2),
                        count=count[0],
                        hz=round((count[0] - prev) / (now - window), 2),
                        max_gap=round(gap[0], 3),
                    )
                    prev = count[0]
                    window = now
                    gap[0] = 0.0
            self.log(
                "soak_complete",
                duration=clock() - begin,
                messages=count[0],
                max_gap=gap[0],
            )
        finally:
            node.destroy_node()
            rclpy.try_shutdown()

    def run(self):
        def terminate(*_args):
            raise InterruptedError("cancelled")

        signal.signal(signal.SIGTERM, terminate)
        signal.signal(signal.SIGINT, terminate)
        self.started = clock()
        self.stream = self.events_path.open("x", buffering=1, encoding="utf-8")
        print("events=%s" % self.events_path, flush=True)
        try:
            assert self.idle(), "controller not idle"
            self.metrics("baseline")
            for cycle in range(1, SWITCH_CYCLES + 1):
                for name in MODES:
                    self.activate(name, cycle)
                self.rounds = cycle
                self.metrics("cycle")
                self.log("cycle_done", cycle=cycle)
            self.stop()
            self.metrics("idle_after_switches")
            self.log("switches_complete", rounds=self.rounds, ready=len(self.cycles))
            if self.with_soak:
                self._soak()
        except BaseException as exc:
            self.log("failure", error=str(exc)[:200])
            traceback.print_exc()
            raise
        finally:
            self.stop()
            self.metrics("final")
            assert self.config_before == self.config_path.read_bytes()
            self.log(
                "cleanup",
                idle=self.idle(),
                rounds=self.rounds,
                config_unchanged=True,
            )
            self.stream.close()


def main(root, with_soak):
    label = "endurance" if with_soak else "switches"
    desc = (
        "MagicBox 30 轮切换 + 2 小时 YOLO soak（会真实切换模式，需要独占授权）"
        if with_soak
        else "MagicBox 仅 30 轮 stereo/yolo/vlm/game 切换（会真实切换模式，需要独占授权）"
    )
    parser = argparse.ArgumentParser(description=desc)
    parser.add_argument(
        "--run-id",
        help="产物根目录下的运行目录名；省略则生成 %s-时间-PID" % label,
    )
    args = parser.parse_args()
    root = require_repo_root(root)
    config_path = root / "launch" / "web" / "config.json"
    config_before = config_path.read_bytes()
    run_dir = new_run_dir(root, label, args.run_id)
    StabilityRunner(root, run_dir, config_path, config_before, with_soak).run()
