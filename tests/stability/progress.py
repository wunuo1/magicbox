#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""读取稳定性运行的 events.jsonl，输出进度、时延与资源指标摘要。

只读，不连接控制器、不改产物。它的汇总不是验收结论；正式证据仍用
skills/magicbox-regression/scripts/check.py endurance 核对。可在另一个终端运行。
"""
from __future__ import annotations

import argparse
import collections
import json
import os
import statistics
import sys
import time
from pathlib import Path

sys.dont_write_bytecode = True
DEFAULT_ARTIFACTS = "/userdata/magicbox-tests/stability"
TERMINAL_KINDS = ("failure", "cleanup")
MODES = ("stereo", "yolo", "vlm", "game")


def _base():
    raw = os.environ.get("MAGICBOX_TEST_ARTIFACTS") or DEFAULT_ARTIFACTS
    return Path(raw).expanduser().resolve()


def _is_camera_diagnostic(path):
    """相机诊断写独立 schema；默认“最新”不要让 progress 把它当成长测。"""
    try:
        for line in path.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            try:
                row = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(row, dict) and row.get("kind") in ("diagnostic_start", "new_shm"):
                return True
    except OSError:
        return False
    return False


def resolve_events(value, base):
    """接受 run-id、运行目录或 events.jsonl 路径；省略时取最新长测事件文件。"""
    if value is None:
        if not base.is_dir():
            raise SystemExit("产物根目录不存在: %s" % base)
        candidates = [
            item / "events.jsonl"
            for item in base.iterdir()
            if item.is_dir()
            and (item / "events.jsonl").is_file()
            and not _is_camera_diagnostic(item / "events.jsonl")
        ]
        if not candidates:
            raise SystemExit("没有找到长测 events.jsonl（相机诊断事件请传显式路径）: %s" % base)
        return max(candidates, key=lambda path: path.stat().st_mtime_ns), None
    candidate = Path(value).expanduser()
    if not candidate.exists():
        candidate = base / value / "events.jsonl"
    if candidate.is_dir():
        candidate = candidate / "events.jsonl"
    if not candidate.is_file():
        raise SystemExit("找不到事件文件（也不是产物根下的 run-id）: %s" % value)
    return candidate.resolve(), value


def read_events(path):
    """逐行读取；只容忍正在追加中的最后一行不完整，其余坏行直接报错。"""
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise SystemExit("无法读取事件文件 %s: %s" % (path, exc))
    lines = [line for line in text.splitlines() if line.strip()]
    rows = []
    for index, line in enumerate(lines):
        try:
            row = json.loads(line)
        except json.JSONDecodeError:
            if index == len(lines) - 1:
                break  # 即将写完的最后一行，下次轮询再读。
            raise SystemExit("事件文件非末尾行不是合法 JSON (第 %d 个非空行)" % (index + 1))
        if not isinstance(row, dict) or "kind" not in row:
            raise SystemExit("事件行缺少对象/kind (第 %d 个非空行)" % (index + 1))
        rows.append(row)
    return rows


def done(rows, initial_count, until_soak_start):
    if any(row.get("kind") in TERMINAL_KINDS for row in rows):
        return True
    if until_soak_start:
        return any(row.get("kind") == "soak_start" for row in rows[initial_count:])
    return False


def percentile95(values):
    # 与原 progress.py 相同：升序第 ceil(95% * n) 个（1-based）样本。
    ordered = sorted(values)
    return ordered[(95 * len(ordered) - 1) // 100]


def summary(rows, events_path, run_arg):
    print("events_file", events_path)
    if run_arg:
        print("run", run_arg)
    print("events", dict(collections.Counter(row.get("kind") for row in rows)))
    if not rows:
        print("no events yet")
        return
    print("latest", json.dumps(rows[-1], ensure_ascii=False))

    key_events = [
        row
        for row in rows
        if row.get("kind") in ("failure", "switches_complete", "soak_start",
                               "soak_complete", "cleanup")
    ]
    print("key_events", json.dumps(key_events, ensure_ascii=False))

    rounds_done = max(
        [row.get("cycle", 0) for row in rows if row.get("kind") == "cycle_done"] or [0]
    )
    ready_switches = sum(
        1
        for row in rows
        if row.get("kind") == "ready"
        and isinstance(row.get("cycle"), int)
        and row["cycle"] <= 30
        and row.get("mode") in MODES
    )
    print("rounds_done %s/30; ready_switches %s/120" % (rounds_done, ready_switches))

    samples = [row for row in rows if row.get("kind") == "sample"]
    if samples:
        peak_c = max(
            (max(float(value) for value in row["temps"].values())
             for row in samples if isinstance(row.get("temps"), dict) and row["temps"]),
            default=None,
        )
        min_available = min(
            (row["available"] for row in samples if isinstance(row.get("available"), (int, float))),
            default=None,
        )
        min_shm = min(
            (row["shm_free"] for row in samples if isinstance(row.get("shm_free"), (int, float))),
            default=None,
        )
        print("peak C", peak_c)
        print("min MemAvailable MiB", min_available)
        print("min shm_free MiB", min_shm)
        by_tag = {}
        for row in samples:
            by_tag.setdefault(row.get("tag"), row)
        if isinstance(by_tag.get("baseline", {}).get("shm_free"), (int, float)) and \
                isinstance(samples[-1].get("shm_free"), (int, float)):
            print(
                "shm_free baseline/last MiB",
                by_tag["baseline"]["shm_free"],
                samples[-1]["shm_free"],
                "delta MiB",
                samples[-1]["shm_free"] - by_tag["baseline"]["shm_free"],
            )
    else:
        print("peak C n/a; min MemAvailable/shm_free n/a (no samples)")

    for key in ("controller", "web"):
        values = [
            row[key] for row in samples
            if isinstance(row.get(key), list) and len(row[key]) >= 3
        ]
        if values:
            print(
                key,
                "PIDs", sorted({item[0] for item in values}),
                "fd min/max", min(item[1] for item in values), max(item[1] for item in values),
                "RSS KiB initial/final", values[0][2], values[-1][2],
            )
        else:
            print(key, "n/a")

    for mode in MODES:
        seconds = sorted(
            float(row["seconds"])
            for row in rows
            if row.get("kind") == "ready"
            and row.get("mode") == mode
            and isinstance(row.get("cycle"), int)
            and row["cycle"] <= 30
            and isinstance(row.get("seconds"), (int, float))
        )
        if seconds:
            print(
                mode,
                "n", len(seconds),
                "median_s", statistics.median(seconds),
                "p95_s", percentile95(seconds),
                "max_s", seconds[-1],
            )

    rates = [row for row in rows if row.get("kind") == "rate"]
    if rates:
        hz_values = [float(row["hz"]) for row in rates if isinstance(row.get("hz"), (int, float))]
        gaps = [
            float(row["max_gap"]) for row in rows
            if isinstance(row.get("max_gap"), (int, float))
        ]
        if hz_values:
            print(
                "Hz min/median/max", min(hz_values),
                statistics.median(hz_values), max(hz_values),
            )
        if gaps:
            print("max gap s", max(gaps))
    soak_start = next((row for row in rows if row.get("kind") == "soak_start"), None)
    if soak_start and isinstance(soak_start.get("elapsed"), (int, float)):
        latest_elapsed = rows[-1].get("elapsed")
        if isinstance(latest_elapsed, (int, float)):
            print(
                "soak elapsed_s", round(latest_elapsed - soak_start["elapsed"], 2),
                "status", "complete" if any(
                    row.get("kind") == "soak_complete" for row in rows
                ) else "running/incomplete",
            )
    if any(row.get("kind") == "failure" for row in rows):
        print("FAILURE present; stop and inspect this run")
    if any(row.get("kind") == "cleanup" for row in rows):
        print("terminal cleanup present; run finished")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run", nargs="?", help="run-id、运行目录或 events.jsonl；省略取最近一次")
    parser.add_argument(
        "--wait-seconds", type=float, default=0.0,
        help="最多继续观察多少秒（默认 0 只汇总一次）",
    )
    parser.add_argument(
        "--until-soak-start", action="store_true",
        help="保留旧观察口径：切换完成后出现新的 soak_start 就提前结束等待",
    )
    parser.add_argument("--poll", type=float, default=0.5, help="轮询间隔秒，默认 0.5")
    args = parser.parse_args()
    if args.wait_seconds < 0:
        parser.error("--wait-seconds 不能为负")
    if args.poll <= 0:
        parser.error("--poll 必须大于 0")
    events_path, run_arg = resolve_events(args.run, _base())
    rows = read_events(events_path)
    initial_count = len(rows)
    if args.wait_seconds > 0 and not done(rows, initial_count, args.until_soak_start):
        deadline = time.monotonic() + args.wait_seconds
        try:
            while time.monotonic() < deadline:
                time.sleep(min(args.poll, max(0.0, deadline - time.monotonic())))
                rows = read_events(events_path)
                if done(rows, initial_count, args.until_soak_start):
                    break
        except KeyboardInterrupt:
            print("watch interrupted; printing current summary", file=sys.stderr)
            rows = read_events(events_path)
    summary(rows, events_path, run_arg)


if __name__ == "__main__":
    main()
