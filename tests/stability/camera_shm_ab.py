#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""相机共享内存残留诊断工具（手工、非自动回归）。

默认拒绝启动真实 YOLO 相机。只有同时满足以下条件才会启动：
  * 环境变量 MAGICBOX_CAMERA_DIAG=1 且命令行 --confirm-camera-diagnostic；
  * 已明确获得独占相机/BPU 的诊断授权，控制器当前所有模式 idle；
  * 显式 --ros-domain 是 1..232，与生产控制器进程的 ROS_DOMAIN_ID 不同；
  * 子进程强制使用该独立 ROS 域、ROS_LOCALHOST_ONLY=1 和独立 ROS_LOG_DIR。

工具只观察并报告新出现的 fast_datasharing_* 残留，不删除 /dev/shm 中任何文件，
不调用任何外部共享内存清理器，不切换控制器模式。清理仅针对本次启动的独立会话/进程组。
"""
from __future__ import annotations

import argparse
import json
import os
import signal
import subprocess as sp
import sys
import time
import traceback
import urllib.request as u
from pathlib import Path
from time import monotonic as clock

sys.dont_write_bytecode = True
ROOT = Path(__file__).resolve().parents[2]
from _stability_common import new_run_dir, require_repo_root

SHM = Path("/dev/shm")
STATE_URL = "http://127.0.0.1:8091/api/state"


def _controller_state():
    with u.urlopen(STATE_URL, timeout=6) as response:
        return json.load(response)


def _require_controller_idle(where):
    state = _controller_state()
    modes = state.get("modes")
    if state.get("mode") != "idle" or not modes or any(
        item.get("status") != "idle" for item in modes
    ):
        raise RuntimeError("%s 控制器不是全空闲状态，拒绝碰相机" % where)


def _production_ros_domain():
    """只从 magicbox-start 主进程 environ 读取 ROS_DOMAIN_ID，默认 0。"""
    raw_pid = sp.check_output(
        ["systemctl", "show", "magicbox-start", "-p", "MainPID", "--value"], text=True
    ).strip()
    try:
        pid = int(raw_pid)
    except ValueError as exc:
        raise RuntimeError("无法解析 magicbox-start MainPID: %r" % raw_pid) from exc
    if pid <= 0:
        raise RuntimeError("magicbox-start 没有活动 MainPID，无法确认生产 ROS 域")
    try:
        environ = (Path("/proc") / str(pid) / "environ").read_bytes()
    except OSError as exc:
        raise RuntimeError("无法读取 magicbox-start 环境以确认生产 ROS 域: %s" % exc) from exc
    raw_domain = None
    for item in environ.split(b"\0"):
        if item.startswith(b"ROS_DOMAIN_ID="):
            raw_domain = item.split(b"=", 1)[1]
            break
    if raw_domain is None:
        return 0
    try:
        return int(raw_domain)
    except ValueError as exc:
        raise RuntimeError("生产 ROS_DOMAIN_ID 不是整数，拒绝诊断") from exc


def _group_alive(pgid):
    try:
        os.killpg(pgid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True


def _cleanup_own_group(proc):
    """只处理本次 Popen(start_new_session=True) 启动的进程组。"""
    pgid = proc.pid
    try:
        proc.wait(timeout=10)
    except sp.TimeoutExpired:
        pass
    # leader 可能先退出而子节点仍在（模拟泄漏场景）；继续收尾同一个自建组。
    if _group_alive(pgid):
        try:
            os.killpg(pgid, signal.SIGTERM)
        except ProcessLookupError:
            pass
        deadline = clock() + 5.0
        while _group_alive(pgid) and clock() < deadline:
            proc.poll()
            time.sleep(0.1)
    if _group_alive(pgid):
        try:
            os.killpg(pgid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        deadline = clock() + 1.0
        while _group_alive(pgid) and clock() < deadline:
            proc.poll()
            time.sleep(0.05)
    try:
        proc.wait(timeout=5)
    except sp.TimeoutExpired:
        try:
            os.killpg(pgid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        proc.wait(timeout=3)


def _snapshot_datasharing():
    result = {}
    for path in SHM.glob("fast_datasharing_*"):
        try:
            result[path.name] = path.stat().st_size
        except FileNotFoundError:
            continue
    return result


def _new_datasharing(before_names):
    now = _snapshot_datasharing()
    return [[name, size] for name, size in sorted(now.items()) if name not in before_names]


def _send_initial_signal(proc, mode):
    if proc.poll() is not None:
        return
    if mode == "leader":
        proc.send_signal(signal.SIGINT)  # 只发给 launch 领导进程
    elif mode == "int":
        os.killpg(proc.pid, signal.SIGINT)  # 发给自己启动的整组
    else:
        os.killpg(proc.pid, signal.SIGTERM)


def main():
    parser = argparse.ArgumentParser(
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument(
        "modes", nargs="+", choices=("leader", "int", "term"),
        help="leader=仅向 launch 领导进程发 SIGINT；int=向自建组发 SIGINT；term=向自建组发 SIGTERM",
    )
    parser.add_argument(
        "--ros-domain", type=int,
        help="独立诊断 ROS_DOMAIN_ID（1..232，且不能等于生产域；未提供则拒绝启动）",
    )
    parser.add_argument("--run-id", help="产物根目录下的新运行目录名")
    parser.add_argument(
        "--confirm-camera-diagnostic", action="store_true",
        help="确认已获独占相机/BPU 授权且愿意启动真实 YOLO 相机",
    )
    args = parser.parse_args()

    if os.environ.get("MAGICBOX_CAMERA_DIAG") != "1" or not args.confirm_camera_diagnostic:
        parser.error(
            "默认拒绝启动真实相机；仅在明确授权的诊断窗口设置 MAGICBOX_CAMERA_DIAG=1 "
            "并同时传 --confirm-camera-diagnostic"
        )
    if args.ros_domain is None or not 1 <= args.ros_domain <= 232:
        parser.error("必须提供 --ros-domain，范围为 1..232 的私有域")
    domain = args.ros_domain

    root = require_repo_root(ROOT)
    config_path = root / "launch" / "web" / "config.json"
    if not config_path.is_file():
        raise SystemExit("缺少 MagicBox 配置，拒绝启动相机: %s" % config_path)
    if not (root / "launch" / "start.py").is_file():
        raise SystemExit("缺少 launch/start.py，拒绝启动相机: %s" % root)
    _require_controller_idle("启动前")
    try:
        production_domain = _production_ros_domain()
    except RuntimeError as exc:
        raise SystemExit("无法确认生产 ROS 域，拒绝启动相机: %s" % exc)
    if domain == production_domain:
        raise SystemExit(
            "诊断域 %d 与生产域相同，拒绝启动相机；请选择另一个 ROS_DOMAIN_ID" % domain
        )

    # 导入只读启动配置与 yolo_argv()，绝不调用控制器 main 或模式切换。
    sys.path.insert(0, str(root / "launch"))
    import start

    argv = start.yolo_argv()
    run_dir = new_run_dir(root, "camera-shm", args.run_id)
    ros_log_dir = run_dir / "ros_log"
    ros_log_dir.mkdir(mode=0o700, exist_ok=False)

    child_env = os.environ.copy()
    child_env.update(
        {
            "ROS_DOMAIN_ID": str(domain),
            "ROS_LOCALHOST_ONLY": "1",
            "ROS_LOG_DIR": str(ros_log_dir),
            "RMW_IMPLEMENTATION": "rmw_fastrtps_cpp",
            "CAM_TYPE": "mipi",
            "PYTHONUNBUFFERED": "1",
        }
    )

    def terminate(*_args):
        raise InterruptedError("cancelled")

    signal.signal(signal.SIGTERM, terminate)
    signal.signal(signal.SIGINT, terminate)

    started = clock()
    events_path = run_dir / "events.jsonl"
    with events_path.open("x", buffering=1, encoding="utf-8") as events:
        def emit(kind, **kw):
            events.write(
                json.dumps(
                    {
                        "time": time.strftime("%F %T"),
                        "elapsed": round(clock() - started, 2),
                        "kind": kind,
                        **kw,
                    },
                    ensure_ascii=False,
                )
                + "\n"
            )

        emit(
            "diagnostic_start",
            run_dir=str(run_dir),
            ros_domain_id=domain,
            production_ros_domain_id=production_domain,
            ros_localhost_only=True,
            modes=args.modes,
            yolo_argv=argv,
        )
        print("run_dir=%s" % run_dir, flush=True)
        print("events=%s" % events_path, flush=True)
        print(
            "independent ROS domain %d (production=%d, localhost only)"
            % (domain, production_domain),
            flush=True,
        )
        try:
            for index, mode in enumerate(args.modes, 1):
                _require_controller_idle("模式 %s 前" % mode)
                tag = "%02d-%s" % (index, mode)
                log_path = run_dir / ("camera-" + tag + ".log")
                work_dir = run_dir / ("work-" + tag)
                work_dir.mkdir(mode=0o700, exist_ok=False)
                before = set(_snapshot_datasharing())
                mode_started = clock()
                proc = None
                log = None
                try:
                    log = log_path.open("x", encoding="utf-8")
                    emit("launch", mode=mode, tag=tag, log=str(log_path), cwd=str(work_dir))
                    proc = sp.Popen(
                        argv,
                        cwd=str(work_dir),
                        env=child_env,
                        stdout=log,
                        stderr=sp.STDOUT,
                        start_new_session=True,
                    )
                    for _ in range(100):
                        if set(_snapshot_datasharing()) - before and clock() - mode_started >= 9:
                            break
                        if proc.poll() is not None:
                            break
                        time.sleep(0.2)
                    new_entries = _new_datasharing(before)
                    print(mode, "new", new_entries, flush=True)
                    emit("new_shm", mode=mode, elapsed=clock() - mode_started, entries=new_entries)
                finally:
                    if proc is not None:
                        try:
                            _send_initial_signal(proc, mode)
                        except ProcessLookupError:
                            pass
                        _cleanup_own_group(proc)
                    if log is not None:
                        log.close()

                # 给相机驱动/内核释放一点时间，只观察残留，不删除任何共享内存。
                time.sleep(1.0)
                leaks = _new_datasharing(before)
                exit_info = {
                    "mode": mode,
                    "tag": tag,
                    "returncode": proc.returncode if proc is not None else None,
                    "elapsed": round(clock() - mode_started, 2),
                    "leaks": leaks,
                }
                print(
                    "exit", exit_info["returncode"], exit_info["elapsed"],
                    "leaks", leaks, flush=True,
                )
                emit("exit", **exit_info)
        except BaseException as exc:
            emit("failure", error=str(exc)[:200])
            traceback.print_exc()
            raise


if __name__ == "__main__":
    main()
