#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""R06 (web config paths): independence of voice/VLM cloud config, blank-key
save, clear_key, API/log secret exposure, cloud-test behavior."""

import json
import logging
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import lib  # noqa: E402

OUT = []
VERSION = "e698061"
VLM_OLD = "VLM-OLD-SECRET-0001"
VOICE_OLD = "VOICE-OLD-SECRET-0002"
VLM_NEW = "VLM-NEW-SECRET-0003"
VOICE_NEW = "VOICE-NEW-SECRET-0004"


def rec(branch, expected, observed, passed, evidence):
    OUT.append({
        "id": "R06/" + branch,
        "version": VERSION,
        "input": branch,
        "expected": expected,
        "observed": observed,
        "result": "通过" if passed is True else ("失败" if passed is False else str(passed)),
        "evidence": evidence,
        "recovery": "仅临时配置/临时进程，无需恢复",
    })


def main():
    mock = lib.MockCloud()
    work, mbconfig, vlmm, webapp = lib.prepare_web("r06_web", {
        "controller": {"api_port": lib.free_port()},
        "vlm": {"backend": "local", "system_prompt": "V初始人设", "presets": ["V初始预设"],
                "cloud": {"base_url": "http://127.0.0.1:1/v1", "api_key": VLM_OLD,
                          "model": "vlm-old", "timeout": 60, "max_tokens": 4096}},
        "voice": {"backend": "local", "system_prompt": "语音初始人设",
                  "cloud": {"base_url": "http://127.0.0.1:1/v1", "api_key": VOICE_OLD,
                            "model": "voice-old", "timeout": 60, "max_tokens": 1024}},
    })
    cfg_path = mbconfig.PATH
    httpd, port = lib.start_app_server(webapp)
    base = "http://127.0.0.1:%d" % port
    records = []

    class Cap(logging.Handler):
        def emit(self, record):
            records.append(record.getMessage())

    cap = Cap()
    webapp.log.addHandler(cap)
    secrets = (VLM_OLD, VOICE_OLD, VLM_NEW, VOICE_NEW)

    def body_has_secret(body):
        text = body if isinstance(body, str) else json.dumps(body, ensure_ascii=False)
        return any(s in text for s in secrets)

    try:
        # ---------- baseline secret exposure across read endpoints ----------
        code, b = lib.http_json("GET", base + "/api/vlm/backend")
        rec("视觉后端状态不回显Key", "has_key 布尔值、无 api_key、响应不含任何测试Key",
            {"http": code, "body": b, "contains_secret": body_has_secret(b)},
            code == 200 and b.get("cloud", {}).get("has_key") is True and
            b["cloud"].get("api_key") is None and not body_has_secret(b),
            "results/r06_web.json")

        code, b = lib.http_json("GET", base + "/api/voice/backend")
        rec("语音后端状态不回显Key", "has_key 布尔值、无 api_key、响应不含任何测试Key",
            {"http": code, "body": b, "contains_secret": body_has_secret(b)},
            code == 200 and b.get("cloud", {}).get("has_key") is True and
            b["cloud"].get("api_key") is None and not body_has_secret(b),
            "results/r06_web.json")

        # all non-config read endpoints
        leak_endpoints = ["/api/vlm/backend", "/api/voice/backend", "/api/vlm/prefs",
                          "/api/vlm/models", "/api/voice/tts", "/api/voice/asr"]
        leaks = {}
        for ep in leak_endpoints:
            c, bb = lib.http_json("GET", base + ep)
            leaks[ep] = {"http": c, "contains_secret": body_has_secret(bb)}
        rec("常规页面接口不回显Key", "后端/预设/模型/声音/识别接口响应均不含测试Key",
            leaks, all(not v["contains_secret"] for v in leaks.values()),
            "results/r06_web.json")

        # /api/config is what the page calls on config tabs
        code, b = lib.http_json("GET", base + "/api/config")
        contains = body_has_secret(b)
        rec("配置读取接口(/api/config)不回显Key",
            "页面用于读取配置的接口不应把 vlm/voice cloud api_key 下发给浏览器",
            {"http": code, "contains_secret": contains,
             "exposed_fields": sorted({
                 ("vlm.cloud.api_key" if VLM_OLD in json.dumps(b, ensure_ascii=False) else ""),
                 ("voice.cloud.api_key" if VOICE_OLD in json.dumps(b, ensure_ascii=False) else ""),
             } - {""})},
            not contains, "results/r06_web.json")  # finding: /api/config exposes keys

        # ---------- independence: saving VLM does not touch voice ----------
        code, b = lib.http_json("POST", base + "/api/vlm/backend", {
            "backend": "cloud", "base_url": mock.base_url, "model": "vlm-new",
            "api_key": VLM_NEW, "timeout": 7, "max_tokens": 2048})
        saved = lib.read_json(cfg_path)
        ok = (code == 200 and saved["vlm"]["cloud"]["model"] == "vlm-new" and
              saved["vlm"]["cloud"]["api_key"] == VLM_NEW and
              saved["vlm"]["cloud"]["timeout"] == 7 and
              saved["vlm"]["cloud"]["max_tokens"] == 2048 and
              saved["voice"]["cloud"]["model"] == "voice-old" and
              saved["voice"]["cloud"]["api_key"] == VOICE_OLD and
              saved["voice"]["cloud"]["base_url"] == "http://127.0.0.1:1/v1" and
              saved["voice"]["backend"] == "local")
        rec("视觉保存云端配置不污染语音", "只改 vlm.cloud 与 vlm.backend；voice 字段完全不变",
            {"http": code, "vlm": saved["vlm"]["cloud"], "voice": saved["voice"]["cloud"],
             "vlm_backend": saved["vlm"]["backend"], "voice_backend": saved["voice"]["backend"]},
            ok, "results/r06_web.json")

        code, b = lib.http_json("POST", base + "/api/voice/backend", {
            "backend": "cloud", "base_url": mock.base_url, "model": "voice-new",
            "api_key": VOICE_NEW, "timeout": 5, "max_tokens": 512})
        saved = lib.read_json(cfg_path)
        ok = (code == 200 and saved["voice"]["cloud"]["model"] == "voice-new" and
              saved["voice"]["cloud"]["api_key"] == VOICE_NEW and
              saved["vlm"]["cloud"]["model"] == "vlm-new" and
              saved["vlm"]["cloud"]["api_key"] == VLM_NEW and
              saved["vlm"]["cloud"]["base_url"] == mock.base_url and
              saved["vlm"]["backend"] == "cloud")
        rec("语音保存云端配置不污染视觉", "只改 voice.cloud 与 voice.backend；vlm 字段完全不变",
            {"http": code, "vlm": saved["vlm"]["cloud"], "voice": saved["voice"]["cloud"]},
            ok, "results/r06_web.json")

        # ---------- blank key save keeps saved keys on both sides ----------
        code1, b1 = lib.http_json("POST", base + "/api/vlm/backend",
                                  {"model": "vlm-new2", "api_key": ""})
        saved = lib.read_json(cfg_path)
        ok1 = (code1 == 200 and saved["vlm"]["cloud"]["model"] == "vlm-new2" and
               saved["vlm"]["cloud"]["api_key"] == VLM_NEW)
        code2, b2 = lib.http_json("POST", base + "/api/voice/backend",
                                  {"model": "voice-new2", "api_key": ""})
        saved = lib.read_json(cfg_path)
        ok2 = (code2 == 200 and saved["voice"]["cloud"]["model"] == "voice-new2" and
               saved["voice"]["cloud"]["api_key"] == VOICE_NEW)
        rec("留空保存不丢Key(两路)", "api_key 留空时各自保留原Key，模型名更新",
            {"vlm": {"http": code1, "key_preserved": ok1,
                     "model": saved["vlm"]["cloud"]["model"]},
             "voice": {"http": code2, "key_preserved": ok2,
                       "model": saved["voice"]["cloud"]["model"]}},
            ok1 and ok2, "results/r06_web.json")

        # timeout-only save keeps backend/model/key
        code, b = lib.http_json("POST", base + "/api/vlm/backend", {"timeout": 11})
        saved = lib.read_json(cfg_path)
        ok = (code == 200 and saved["vlm"]["cloud"]["timeout"] == 11 and
              saved["vlm"]["cloud"]["model"] == "vlm-new2" and
              saved["vlm"]["cloud"]["api_key"] == VLM_NEW and
              saved["vlm"]["backend"] == "cloud")
        rec("仅改超时不影响后端/模型/Key", "timeout 更新且 backend/model/key 保持不变",
            {"http": code, "backend": saved["vlm"]["backend"],
             "model": saved["vlm"]["cloud"]["model"], "timeout": saved["vlm"]["cloud"]["timeout"]},
            ok, "results/r06_web.json")

        # ---------- prefs/system prompt independence ----------
        code, _ = lib.http_json("POST", base + "/api/vlm/prefs", {
            "presets": ["V预设1", "V预设2"], "system_prompt": "V新视觉人设"})
        saved = lib.read_json(cfg_path)
        ok = (code == 200 and saved["vlm"]["system_prompt"] == "V新视觉人设" and
              saved["vlm"]["presets"] == ["V预设1", "V预设2"] and
              saved["voice"]["system_prompt"] == "语音初始人设" and
              saved["voice"]["cloud"]["api_key"] == VOICE_NEW)
        rec("视觉预设/人设保存不污染语音", "只改 vlm.presets/system_prompt；voice 人设/Key不变",
            {"vlm": {"presets": saved["vlm"]["presets"],
                     "system_prompt": saved["vlm"]["system_prompt"]},
             "voice_system_prompt": saved["voice"]["system_prompt"]},
            ok, "results/r06_web.json")

        code, _ = lib.http_json("POST", base + "/api/voice/backend", {
            "system_prompt": "V新语音人设", "greeting": "你好语音", "history_turns": 5})
        saved = lib.read_json(cfg_path)
        ok = (code == 200 and saved["voice"]["system_prompt"] == "V新语音人设" and
              saved["voice"]["cute_words"] == "你好语音" and
              saved["voice"]["history_turns"] == 5 and
              saved["vlm"]["system_prompt"] == "V新视觉人设" and
              saved["vlm"]["cloud"]["api_key"] == VLM_NEW and
              saved["voice"]["cloud"]["api_key"] == VOICE_NEW and
              saved["voice"]["backend"] == "cloud")
        rec("语音人设/开场白/历史保存不污染视觉", "只改 voice；vlm 人设/Key不变",
            {"voice": {"system_prompt": saved["voice"]["system_prompt"],
                       "history_turns": saved["voice"]["history_turns"]},
             "vlm_system_prompt": saved["vlm"]["system_prompt"]},
            ok, "results/r06_web.json")

        # ---------- cloud-test endpoints use saved key when blank ----------
        mock.set_scenario("ok")
        code, b = lib.http_json("POST", base + "/api/vlm/cloud-test", {"cloud": {}})
        auth_ok = bool(mock.requests) and mock.requests[-1]["auth"] == "Bearer " + VLM_NEW
        rec("视觉测试连接留空Key用已保存Key", "请求携带已保存Key、无image_url、响应ok",
            {"http": code, "body": b, "saved_key_used": auth_ok,
             "request_has_image": bool(mock.requests and mock.requests[-1]["has_image"])},
            code == 200 and b.get("ok") and auth_ok and not mock.requests[-1]["has_image"] and
            not body_has_secret(b), "results/r06_web.json")

        mock.set_scenario("ok")
        code, b = lib.http_json("POST", base + "/api/voice/cloud-test", {"cloud": {}})
        auth_ok = bool(mock.requests) and mock.requests[-1]["auth"] == "Bearer " + VOICE_NEW
        rec("语音测试连接留空Key用已保存Key", "请求携带已保存Key、响应ok",
            {"http": code, "body": b, "saved_key_used": auth_ok},
            code == 200 and b.get("ok") and auth_ok and not body_has_secret(b),
            "results/r06_web.json")

        mock.set_scenario("reject_image")
        code, b = lib.http_json("POST", base + "/api/vlm/cloud-test", {"cloud": {}})
        rec("视觉测试连接只发文字", "测试连接只能是文字连通验证，不能代表带图请求可用",
            {"http": code, "body": b,
             "request_has_image": mock.requests[-1]["has_image"]},
            code == 200 and b.get("ok") is True and mock.requests[-1]["has_image"] is False,
            "results/r06_web.json")

        mock.set_scenario("401")
        code, b = lib.http_json("POST", base + "/api/vlm/cloud-test", {"cloud": {}})
        rec("视觉测试连接401", "返回 ok=false 且错误带 HTTP 401",
            {"http": code, "body": b},
            code == 200 and b.get("ok") is False and "401" in (b.get("error") or ""),
            "results/r06_web.json")

        # ---------- clear_key independence ----------
        code, _ = lib.http_json("POST", base + "/api/vlm/backend",
                                {"api_key": "", "clear_key": True})
        saved = lib.read_json(cfg_path)
        ok1 = (code == 200 and saved["vlm"]["cloud"]["api_key"] == "" and
               saved["voice"]["cloud"]["api_key"] == VOICE_NEW)
        code, _ = lib.http_json("POST", base + "/api/voice/backend",
                                {"api_key": "", "clear_key": True})
        saved = lib.read_json(cfg_path)
        ok2 = (code == 200 and saved["voice"]["cloud"]["api_key"] == "" and
               saved["vlm"]["cloud"]["api_key"] == "")
        rec("显式clear_key只清对应一路", "clear_key 只清当前路的Key；另一路不受影响（再清另一路）",
            {"vlm_clear_voice_kept": ok1, "voice_clear_after": ok2,
             "vlm_key": saved["vlm"]["cloud"]["api_key"],
             "voice_key": saved["voice"]["cloud"]["api_key"]},
            ok1 and ok2, "results/r06_web.json")

        # ---------- logs do not contain keys ----------
        # exercise a few more endpoints so access/save logs are produced
        lib.http_json("GET", base + "/api/vlm/backend")
        lib.http_json("GET", base + "/api/voice/backend")
        log_text = "\n".join(records)
        leaked = [s for s in secrets if s in log_text]
        rec("服务日志不回显Key", "本轮 HTTP 访问/保存/测试连接日志不含任何测试Key",
            {"log_lines": len(records), "leaked_secret_count": len(leaked),
             "sample": records[:3]},
            len(leaked) == 0, "results/r06_web.json")

        # restore all secrets in temp config to '' and backend local
        saved = lib.read_json(cfg_path)
        for side in ("vlm", "voice"):
            saved[side]["cloud"]["api_key"] = ""
            saved[side]["backend"] = "local"
        lib.write_json(cfg_path, saved)

    finally:
        webapp.log.removeHandler(cap)
        httpd.shutdown()
        httpd.server_close()
        mock.stop()

    path = lib.write_result("r06_web", lib.scrub_secrets(OUT, secrets))
    print(json.dumps({"result_file": path, "counts": {
        "pass": sum(1 for x in OUT if x["result"] == "通过"),
        "fail": sum(1 for x in OUT if x["result"] == "失败"),
    }}, ensure_ascii=False))


if __name__ == "__main__":
    main()
