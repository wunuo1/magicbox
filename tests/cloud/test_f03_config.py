#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""F03 (automatable part): parameter validation/persistence + boot log cleanup."""

import json
import logging
import os
import shutil
import subprocess
import sys
import types
from types import SimpleNamespace

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import lib  # noqa: E402

OUT = []
VERSION = "e698061"


def rec(branch, expected, observed, passed, evidence, restore="无需恢复（仅临时目录）"):
    OUT.append({
        "id": "F03/" + branch,
        "version": VERSION,
        "input": branch,
        "expected": expected,
        "observed": observed,
        "result": "通过" if passed is True else ("失败" if passed is False else str(passed)),
        "evidence": evidence,
        "recovery": restore,
    })


def snapshot(path):
    with open(path, "rb") as f:
        return f.read()


def main():
    work, mbconfig, vlmm, webapp = lib.prepare_web("f03_web", {
        "controller": {"api_port": lib.free_port()},
    })
    cfg_path = mbconfig.PATH
    httpd, port = lib.start_app_server(webapp)
    base = "http://127.0.0.1:%d" % port
    try:
        code, body = lib.http_json("GET", base + "/api/config")
        rec("初始读取", "/api/config 返回 schema 与当前临时配置", {
            "http": code,
            "has_schema": bool(body.get("schema")),
            "gesture": body["values"]["gesture"],
            "custom_clear": body["values"]["controller"]["clear_logs_on_boot"],
        }, code == 200 and body["values"]["gesture"]["left_duty"] == 9.0,
            "results/f03_config.json; tmp/f03_web/config.json")

        # legal boundary values
        patch = {
            "gesture.left_duty": 2.5, "gesture.right_duty": 12.5,
            "controller.startup_sound": True,
            "controller.clear_logs_on_boot": True,
            "voice.end_silence_ms": 2000,
            "voice.cute_words": "",
        }
        code, body = lib.http_json("POST", base + "/api/config", {"values": patch})
        saved = lib.read_json(cfg_path)
        ok = (code == 200 and body.get("ok") and
              saved["gesture"]["left_duty"] == 2.5 and
              saved["gesture"]["right_duty"] == 12.5 and
              saved["controller"]["startup_sound"] is True and
              saved["controller"]["clear_logs_on_boot"] is True and
              saved["voice"]["end_silence_ms"] == 2000 and
              saved["voice"]["cute_words"] == "")
        rec("合法边界混合提交(2.5/12.5/100-2000/空开场白)", "200 且全部写入临时配置", {
            "http": code,
            "gesture": saved["gesture"],
            "end_silence_ms": saved["voice"]["end_silence_ms"],
            "cute_words": saved["voice"]["cute_words"],
            "startup_sound": saved["controller"]["startup_sound"],
            "clear_logs_on_boot": saved["controller"]["clear_logs_on_boot"],
        }, ok, "results/f03_config.json")

        code, body = lib.http_json("POST", base + "/api/config",
                                   {"values": {"voice.end_silence_ms": 100}})
        saved = lib.read_json(cfg_path)
        rec("边界值100ms", "200 且落盘为100", {"http": code, "ms": saved["voice"]["end_silence_ms"]},
            code == 200 and saved["voice"]["end_silence_ms"] == 100, "results/f03_config.json")

        before = snapshot(cfg_path)
        bad_cases = [
            ("左臂2.49低于下限", {"gesture.left_duty": 2.49}),
            ("右臂12.51高于上限", {"gesture.right_duty": 12.51}),
            ("断句99低于下限", {"voice.end_silence_ms": 99}),
            ("断句2001高于上限", {"voice.end_silence_ms": 2001}),
            ("布尔非法值", {"controller.startup_sound": "maybe"}),
            ("数字非数字", {"gesture.left_duty": "abc"}),
            ("未知参数", {"gesture.middle": 5}),
            ("合法+非法混合", {"gesture.left_duty": 3.0, "gesture.right_duty": 13.0,
                              "voice.cute_words": "混合测试", "controller.startup_sound": False}),
        ]
        all_ok = True
        details = []
        for name, values in bad_cases:
            code, body = lib.http_json("POST", base + "/api/config", {"values": values})
            after = snapshot(cfg_path)
            unchanged = (after == before)
            good = (code == 400 and body.get("ok") is False and unchanged)
            all_ok = all_ok and good
            details.append({"case": name, "http": code, "error": body.get("error"),
                            "config_byte_unchanged": unchanged})
        rec("非法值/混合提交", "400 拒绝且整个配置文件字节不变（不部分写入/不污染其他字段）",
            details, all_ok, "results/f03_config.json")
        after_http = lib.http_json("GET", base + "/api/config")[1]
        rec("拒绝后回读", "回读值仍为边界合法值 100ms 等", {
            "left": after_http["values"]["gesture"]["left_duty"],
            "right": after_http["values"]["gesture"]["right_duty"],
            "ms": after_http["values"]["voice"]["end_silence_ms"],
            "cute_words": after_http["values"]["voice"]["cute_words"],
        }, after_http["values"]["voice"]["end_silence_ms"] == 100 and
            after_http["values"]["voice"]["cute_words"] == "",
            "results/f03_config.json")

        # persistence in a genuinely fresh interpreter (simulated restart)
        code_str = (
            "import sys, json; sys.path.insert(0, %r); import config; "
            "config.PATH = %r; cfg = config.load(); "
            "print(json.dumps({'left': cfg['gesture']['left_duty'], "
            "'right': cfg['gesture']['right_duty'], "
            "'ms': cfg['voice']['end_silence_ms'], "
            "'clear': cfg['controller']['clear_logs_on_boot']}))"
            % (lib.WEB_DIR, cfg_path)
        )
        r = subprocess.run([sys.executable, "-B", "-c", code_str],
                           capture_output=True, text=True, timeout=20)
        try:
            fresh = json.loads((r.stdout or "").strip().splitlines()[-1])
        except Exception:  # noqa: BLE001
            fresh = {"stdout": r.stdout, "stderr": r.stderr, "rc": r.returncode}
        rec("刷新/重启持久化", "新 Python 进程从同一临时配置读到 2.5/12.5/100/true", fresh,
            fresh.get("left") == 2.5 and fresh.get("right") == 12.5 and
            fresh.get("ms") == 100 and fresh.get("clear") is True and r.returncode == 0,
            "results/f03_config.json; fresh interpreter read")

        # /api/config must stay minimal and must not drop non-schema values on save
        sentinel_before = lib.read_json(cfg_path)
        sentinel_before.setdefault("voice", {}).setdefault("cloud", {})["api_key"] = \
            "F03-SENTINEL-TESTKEY"
        sentinel_before.setdefault("vlm", {})["presets"] = ["保留预设"]
        sentinel_before["vlm"]["system_prompt"] = "保留人设"
        sentinel_before.setdefault("web", {})["port"] = 9999
        lib.write_json(cfg_path, sentinel_before)
        code_get, get_body = lib.http_json("GET", base + "/api/config")
        get_text = json.dumps(get_body, ensure_ascii=False)

        def path_value(cfg, path):
            cur = cfg
            for part in path.split("."):
                if not isinstance(cur, dict) or part not in cur:
                    return None
                cur = cur[part]
            return cur

        schema_paths = [f["path"] for f in mbconfig.SCHEMA]
        schema_ok = all(path_value(get_body.get("values") or {}, p) ==
                        path_value(sentinel_before, p) for p in schema_paths)
        values_before = get_body.get("values") or {}
        saves_kept = False
        after_get = {}
        try:
            code_post, _ = lib.http_json("POST", base + "/api/config",
                                         {"values": {"gesture.left_duty": 4.0}})
            saved = lib.read_json(cfg_path)
            saves_kept = (
                saved["voice"]["cloud"].get("api_key") == "F03-SENTINEL-TESTKEY" and
                saved["vlm"].get("presets") == ["保留预设"] and
                saved["vlm"].get("system_prompt") == "保留人设" and
                saved["web"].get("port") == 9999 and
                saved["gesture"].get("left_duty") == 4.0)
            _, after_get = lib.http_json("GET", base + "/api/config")
        except Exception as exc:  # noqa: BLE001
            code_post = str(exc)
        rec("配置接口只暴露表单字段且保存不丢其他配置",
            "GET 仅含 SCHEMA 字段且不含 api_key/vlm 等；POST 只改提交字段，其余配置（含 Key）原样保留",
            {"get_ok": code_get == 200, "schema_fields_all_present": schema_ok,
             "values_keys": sorted(values_before.keys()),
             "exposes_vlm_or_key": "vlm" in values_before or
                                   "F03-SENTINEL-TESTKEY" in get_text,
             "post_ok": code_post == 200, "non_schema_preserved": saves_kept,
             "after_left": path_value(after_get.get("values") or {},
                                      "gesture.left_duty")},
            code_get == 200 and schema_ok and "vlm" not in values_before and
            "F03-SENTINEL-TESTKEY" not in get_text and code_post == 200 and saves_kept and
            path_value(after_get.get("values") or {}, "gesture.left_duty") == 4.0,
            "results/f03_config.json; temporary config only")
    finally:
        httpd.shutdown()
        httpd.server_close()

    # ---------------- boot log cleanup (isolated ROS_LOG_DIR + journalctl stub) ----------------
    # Prepare a fresh temp config and import start.py with hardware modules stubbed.
    work2 = lib.fresh_dir("f03_start")
    launch_dir = os.path.join(lib.MAGICBOX, "launch")
    if launch_dir not in sys.path:
        sys.path.insert(0, launch_dir)
    cfg2_path = os.path.join(work2, "config.json")
    cfg2 = lib._deep_merge(mbconfig.DEFAULTS, {
        "controller": {"clear_logs_on_boot": True, "api_port": lib.free_port()}})
    lib.write_json(cfg2_path, cfg2)

    # hardware stubs
    hobot = types.ModuleType("Hobot")
    hobot.GPIO = SimpleNamespace(setmode=lambda *a: None, setwarnings=lambda *a: None,
                                 cleanup=lambda: None, BCM=11)
    sys.modules["Hobot"] = hobot
    sys.modules["Hobot.GPIO"] = hobot.GPIO
    lamp = types.ModuleType("lamp")
    lamp_ws = types.ModuleType("lamp.ws2812b")
    lamp_ws.WS2812B = object
    lamp.ws2812b = lamp_ws
    sys.modules["lamp"] = lamp
    sys.modules["lamp.ws2812b"] = lamp_ws

    import web.config as web_config  # noqa: E402
    web_config.PATH = cfg2_path
    import start as startmod  # noqa: E402

    # Ensure the module loaded our temp config (never the real one).
    loaded_clear = startmod.CFG["controller"].get("clear_logs_on_boot")
    rec("clear_logs_on_boot 配置载入", "start.py 载入临时配置中的 true", {"loaded": loaded_clear},
        loaded_clear is True, "results/f03_config.json")

    log_dir = os.path.join(work2, "roslog")
    os.makedirs(os.path.join(log_dir, "old_subdir"), exist_ok=True)
    with open(os.path.join(log_dir, "old.log"), "w", encoding="utf-8") as f:
        f.write("old boot log\n")
    with open(os.path.join(log_dir, "old_subdir", "nested.log"), "w", encoding="utf-8") as f:
        f.write("nested old\n")

    calls = []

    def fake_run(args, **kw):
        calls.append(list(args))
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    orig_run = startmod.subprocess.run
    orig_dir_bytes = startmod._dir_bytes
    orig_env = os.environ.get("ROS_LOG_DIR")
    records = []

    class Cap(logging.Handler):
        def emit(self, record):
            records.append(record.getMessage())

    handler = Cap()
    startmod.log.addHandler(handler)
    try:
        startmod.subprocess.run = fake_run  # only journalctl calls inside clear_old_logs
        # avoid even stat'ing the real journal dir
        def safe_dir_bytes(path):
            # 只统计本次隔离工作目录内的日志；系统 journal 等其他路径一律视为 0，
            # 不 stat/walk 真实系统日志目录。
            root = os.path.abspath(work2)
            target = os.path.abspath(path)
            if os.path.commonpath([root, target]) != root:
                return 0
            return orig_dir_bytes(path)
        startmod._dir_bytes = safe_dir_bytes
        os.environ["ROS_LOG_DIR"] = log_dir
        startmod.clear_old_logs()
    finally:
        startmod.subprocess.run = orig_run
        startmod._dir_bytes = orig_dir_bytes
        startmod.log.removeHandler(handler)
        if orig_env is None:
            os.environ.pop("ROS_LOG_DIR", None)
        else:
            os.environ["ROS_LOG_DIR"] = orig_env

    remaining = []
    for root, _dirs, files in os.walk(log_dir):
        for n in files:
            remaining.append(os.path.relpath(os.path.join(root, n), log_dir))
    ok = (remaining == [] and
          calls == [["journalctl", "--rotate"], ["journalctl", "--vacuum-time=1s"]] and
          any("开机清理旧日志" in m for m in records))
    rec("开机清旧日志=开（隔离ROS_LOG_DIR，journalctl桩）",
        "仅清理测试日志目录，调用 rotate/vacuum，并输出清理日志",
        {"journalctl_calls": calls, "remaining_test_logs": remaining,
         "log_snippet": [m for m in records if "开机清理旧日志" in m]},
        ok, "results/f03_config.json; ROS_LOG_DIR=tmp/f03_start/roslog")

    # 关闭分支：main() 中的门控在 start.py:1590，直接运行 main() 会操作 GPIO/相机/服务，
    # 因此本脚本不执行 main；只验证配置关闭能被正确持久化，门控位置做静态记录。
    cfg2_off = lib._deep_merge(cfg2, {"controller": {"clear_logs_on_boot": False}})
    lib.write_json(cfg2_path, cfg2_off)
    fresh_cfg = lib.read_json(cfg2_path)
    rec("开机清旧日志=关（配置持久化）",
        "flag=false 能持久化；main() 不会调用 clear_old_logs（静态确认 start.py:1590 条件）",
        {"persisted": fresh_cfg["controller"]["clear_logs_on_boot"],
         "gate": "launch/start.py:1590 if CFG['controller'].get('clear_logs_on_boot'): clear_old_logs()",
         "main_executed": False},
        "未测（仅静态确认门控；不执行 main）",
        "results/f03_config.json; static gate only", "无需恢复")

    # restore config value to true for consistency of tmp artifact
    lib.write_json(cfg2_path, cfg2)
    path = lib.write_result("f03_config", OUT)
    print(json.dumps({"result_file": path, "counts": {
        "pass": sum(1 for x in OUT if x["result"] == "通过"),
        "fail": sum(1 for x in OUT if x["result"] == "失败"),
        "not_run": sum(1 for x in OUT if x["result"] not in ("通过", "失败")),
    }}, ensure_ascii=False))


if __name__ == "__main__":
    main()
