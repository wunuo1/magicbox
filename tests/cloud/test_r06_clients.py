#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""R06 (cloud client paths): voice_cloud_node.py and vlm_chat_server actual methods
against a local mock OpenAI-compatible HTTP endpoint.

No real keys, no real network, no device/service/config/model touched.
"""

import contextlib
import io
import json
import os
import queue
import sys
import threading
import time
from types import SimpleNamespace

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import lib  # noqa: E402

OUT = []
VERSION = "e698061"


def rec(branch, expected, observed, passed, evidence, recovery="临时目录/进程内桩，无需恢复"):
    OUT.append({
        "id": "R06/" + branch,
        "version": VERSION,
        "input": branch,
        "expected": expected,
        "observed": observed,
        "result": "通过" if passed is True else ("失败" if passed is False else str(passed)),
        "evidence": evidence,
        "recovery": recovery,
    })


def write_vision_cfg(path, base_url, timeout=2.0, max_tokens=4096,
                     api_key="TEST-VISION-KEY", system_prompt="视觉测试人设"):
    lib.write_json(path, {"vlm": {
        "backend": "cloud",
        "presets": ["测试预设"],
        "system_prompt": system_prompt,
        "model": "internvl3-1b",
        "cloud": {"base_url": base_url, "api_key": api_key,
                  "model": "mock-vlm", "timeout": timeout,
                  "max_tokens": max_tokens},
    }})


def write_voice_cfg(path, base_url, timeout=2.0, max_tokens=1024,
                    api_key="TEST-VOICE-KEY", history_turns=3,
                    system_prompt="语音测试人设", backend="cloud"):
    lib.write_json(path, {"voice": {
        "backend": backend,
        "cloud": {"base_url": base_url, "api_key": api_key,
                  "model": "mock-voice", "timeout": timeout,
                  "max_tokens": max_tokens},
        "system_prompt": system_prompt,
        "history_turns": history_turns,
        "cute_words": "",
    }})


def make_vision(mod, cfg_path):
    srv = object.__new__(mod.ChatServer)
    srv.config_path = cfg_path
    srv.history_turns = 0
    srv.system_prompt = "默认视觉人设"
    srv.backend = "cloud"
    srv.lock = threading.RLock()
    srv.cond = threading.Condition(srv.lock)
    srv.busy = False
    srv.frame = b"\xff\xd8\xff\xe0isolated-test-frame"
    srv.frame_time = 0.0
    srv.frame_ver = 1
    srv.seq = 0
    srv.turns = []
    srv.gguf = "mock.gguf"
    srv.model_type = 0
    srv.model_label = "mock"
    srv.ready_sent = False
    srv.engine_ready = threading.Event()
    return srv


def vision_ask(srv, question, timeout=20):
    tid, err = srv.start_ask(question)
    if tid is None:
        return {"start_error": err, "busy": srv.busy}
    deadline = time.time() + timeout
    while time.time() < deadline:
        st = srv.state()
        turn = next((t for t in st["turns"] if t["id"] == tid), None)
        if turn is not None and turn["status"] in ("done", "error"):
            return {"turn": turn, "busy": st["busy"],
                    "turns_total": len(st["turns"])}
        time.sleep(0.01)
    return {"poll_timeout": True, "busy": srv.busy}


def make_voice(mod, cfg_path, history=None):
    n = object.__new__(mod.VoiceCloudNode)
    n.config_path = cfg_path
    n.fake_logger = lib._FakeLogger()
    n.get_parameter = lambda name: SimpleNamespace(value="")
    n.pub = lib._FakePub()
    n.history = list(history or [])
    n.started = True
    n.audio_checked = True
    n.queue = queue.Queue()
    n.started = True
    return n


def voice_question(node, question, timeout=20):
    node.queue = queue.Queue()
    node.queue.put(question)
    node.queue.put(None)
    buf = io.StringIO()
    t0 = time.time()
    with contextlib.redirect_stdout(buf):
        node._loop()
    return {"pub": list(node.pub.published), "stdout": buf.getvalue(),
            "cost": round(time.time() - t0, 3)}


def main():
    work = lib.fresh_dir("r06_clients")
    mock = lib.MockCloud()
    vlm_mod = lib.load_vision_server()
    voice_mod = lib.load_voice_cloud()
    vlm_cfg = os.path.join(work, "vlm_config.json")
    voice_cfg = os.path.join(work, "voice_config.json")
    srv = make_vision(vlm_mod, vlm_cfg)

    # ====================== VISION ======================
    vision_scenarios = [
        ("超时", "timeout", {"timeout": 0.5, "delay": 1.8}),
        ("鉴权失败(401)", "401", {}),
        ("限流(429)", "429", {}),
        ("服务错误(500)", "500", {}),
        ("服务错误(503)", "503", {}),
        ("空正文(200+空content)", "empty", {}),
        ("空响应体(200+0字节)", "empty_body", {}),
        ("非JSON响应", "not_json", {}),
        ("中途断流", "cut_stream", {}),
    ]
    for name, scenario, extra in vision_scenarios:
        write_vision_cfg(vlm_cfg, mock.base_url,
                         timeout=extra.get("timeout", 2.0))
        mock.set_scenario(scenario, delay=extra.get("delay", 1.5))
        res = vision_ask(srv, "测试问题-" + name)
        turn = res.get("turn") or {}
        ok_fail = (turn.get("status") == "error" and turn.get("a") == "" and
                   bool(turn.get("error")) and res.get("busy") is False)
        # recovery: same server instance, next question must succeed
        mock.set_scenario("ok")
        rec_res = vision_ask(srv, "恢复问题-" + name)
        rturn = rec_res.get("turn") or {}
        ok_rec = (rturn.get("status") == "done" and
                  rturn.get("a") == "成功回答" and rec_res.get("busy") is False)
        observed = {
            "failure": {"status": turn.get("status"), "answer": turn.get("a"),
                        "error": turn.get("error"), "busy_after": res.get("busy"),
                        "http_calls": len(mock.requests) if scenario == "ok" else None},
            "recovery": {"status": rturn.get("status"), "answer": rturn.get("a"),
                         "busy_after": rec_res.get("busy")},
        }
        rec("视觉/" + name, "失败给出提示、busy 释放、不沿用旧答案；恢复后下一问成功",
            observed, ok_fail and ok_rec, "results/r06_clients.json")

    # previous-answer isolation + busy reset on 500
    write_vision_cfg(vlm_cfg, mock.base_url)
    mock.set_scenario("ok")
    first = vision_ask(srv, "第一问正常")
    mock.set_scenario("500")
    failed = vision_ask(srv, "第二问失败")
    mock.set_scenario("ok")
    third = vision_ask(srv, "第三问恢复")
    ok = (first["turn"]["status"] == "done" and failed["turn"]["status"] == "error" and
          failed["turn"]["a"] == "" and failed["busy"] is False and
          third["turn"]["status"] == "done" and third["turn"]["a"] == "成功回答")
    rec("视觉/旧答案不串到失败轮", "前一轮成功、当前轮失败时当前轮 a 为空且显示错误，不显示旧答",
        {"first": first["turn"], "failed": failed["turn"],
         "third": third["turn"], "failed_busy": failed["busy"]},
        ok, "results/r06_clients.json")

    # vision retry / truncation (F08 overlap)
    write_vision_cfg(vlm_cfg, mock.base_url, max_tokens=4096)
    mock.set_scenario("reasoning_only")
    res = vision_ask(srv, "只返回思考")
    budgets = [r["max_tokens"] for r in mock.requests]
    rec("视觉/仅思考有限重试(初始4096)", "预算翻倍重试且次数有界，最终失败提示",
        {"status": res["turn"]["status"], "error": res["turn"]["error"],
         "budgets": budgets, "calls": len(budgets)},
        res["turn"]["status"] == "error" and budgets == [4096, 8192] and len(budgets) == 2,
        "results/r06_clients.json")
    write_vision_cfg(vlm_cfg, mock.base_url, max_tokens=1024)
    mock.set_scenario("reasoning_only")
    res = vision_ask(srv, "只返回思考-1024")
    budgets = [r["max_tokens"] for r in mock.requests]
    rec("视觉/仅思考有限重试(初始1024)", "1024->2048->4096，最多3次后失败",
        {"status": res["turn"]["status"], "error": res["turn"]["error"],
         "budgets": budgets, "calls": len(budgets)},
        res["turn"]["status"] == "error" and budgets == [1024, 2048, 4096] and len(budgets) == 3,
        "results/r06_clients.json")
    write_vision_cfg(vlm_cfg, mock.base_url, max_tokens=4096)
    mock.set_scenario("length_cut")
    res = vision_ask(srv, "长度截断")
    budgets = [r["max_tokens"] for r in mock.requests]
    rec("视觉/长度截断有限重试与提示", "有界重试后返回已有正文并给出截断 note",
        {"status": res["turn"]["status"], "answer": res["turn"]["a"],
         "note": res["turn"]["note"], "budgets": budgets},
        (res["turn"]["status"] == "done" and res["turn"]["a"] == "部分回答" and
         "长度上限" in (res["turn"]["note"] or "") and budgets == [4096, 8192]),
        "results/r06_clients.json")
    write_vision_cfg(vlm_cfg, mock.base_url, max_tokens=4096)
    mock.set_scenario("reasoning_then_ok")
    res = vision_ask(srv, "思考后正文")
    budgets = [r["max_tokens"] for r in mock.requests]
    rec("视觉/仅思考后正常返回", "第一次思考-only 触发一次重试后成功",
        {"status": res["turn"]["status"], "answer": res["turn"]["a"], "budgets": budgets},
        res["turn"]["status"] == "done" and res["turn"]["a"] == "成功回答" and
        budgets == [4096, 8192], "results/r06_clients.json")

    # vision: text-only cloud test succeeds but image request rejected
    write_vision_cfg(vlm_cfg, mock.base_url)
    mock.set_scenario("reject_image")
    cloud = lib.read_json(vlm_cfg)["vlm"]["cloud"]
    try:
        test_reply = srv.cloud_test(cloud)
        test_ok = True
    except Exception as exc:  # noqa: BLE001
        test_reply = str(exc)
        test_ok = False
    res_img = vision_ask(srv, "带图提问")
    rec("视觉/仅文字成功但图片被拒", "文字测试可成功，但带图实际请求失败并显示错误",
        {"cloud_test_ok": test_ok, "cloud_test_reply": test_reply,
         "image_request_status": res_img["turn"]["status"],
         "image_request_error": res_img["turn"]["error"],
         "text_request_had_image": any(r["has_image"] for r in mock.requests[:-1])},
        test_ok and res_img["turn"]["status"] == "error" and
        "image" in (res_img["turn"]["error"] or "").lower() and
        res_img["busy"] is False, "results/r06_clients.json")

    # ====================== VOICE ======================
    voice_scenarios = [
        ("超时", "timeout", {"timeout": 0.5, "delay": 1.8}),
        ("鉴权失败(401)", "401", {}),
        ("限流(429)", "429", {}),
        ("服务错误(500)", "500", {}),
        ("服务错误(503)", "503", {}),
        ("空正文(200+空content)", "empty", {}),
        ("空响应体(200+0字节)", "empty_body", {}),
        ("非JSON响应", "not_json", {}),
        ("中途断流", "cut_stream", {}),
    ]
    for name, scenario, extra in voice_scenarios:
        write_voice_cfg(voice_cfg, mock.base_url, timeout=extra.get("timeout", 2.0))
        mock.set_scenario(scenario, delay=extra.get("delay", 1.5))
        node = make_voice(voice_mod, voice_cfg, history=[("历史问", "历史答")])
        out = voice_question(node, "语音测试-" + name)
        warns = [m for lvl, m in node.fake_logger.lines if lvl == "warn"]
        fallback = "云端暂时没连上，请稍后再试。"
        ok_fail = (fallback in out["pub"] and "历史答" not in out["pub"] and
                   node.history == [("历史问", "历史答")] and
                   out["pub"][-1] == "end" and bool(warns))
        hist_after_failure = [list(x) for x in node.history]
        # recovery with same node
        mock.set_scenario("ok")
        out2 = voice_question(node, "恢复问题-" + name)
        ok_rec = ("成功回答" in out2["pub"] and node.history[-1] == ("恢复问题-" + name, "成功回答"))
        rec("语音/" + name, "失败播报固定提示、不重播历史旧答、保留历史；恢复后下一问成功",
            {"published": out["pub"], "warn": warns, "history_after_failure": hist_after_failure,
             "recovery_published": out2["pub"], "history_after_recovery": [list(x) for x in node.history]},
            ok_fail and ok_rec, "results/r06_clients.json")

    # voice retry / truncation
    write_voice_cfg(voice_cfg, mock.base_url, max_tokens=1024)
    mock.set_scenario("reasoning_only")
    node = make_voice(voice_mod, voice_cfg)
    out = voice_question(node, "只有思考")
    budgets = [r["max_tokens"] for r in mock.requests]
    rec("语音/仅思考有限重试", "1024->2048->4096 共 3 次后失败提示",
        {"published": out["pub"], "budgets": budgets,
         "history": node.history},
        budgets == [1024, 2048, 4096] and len(budgets) == 3 and
        "云端暂时没连上，请稍后再试。" in out["pub"] and node.history == [],
        "results/r06_clients.json")
    write_voice_cfg(voice_cfg, mock.base_url, max_tokens=1024)
    mock.set_scenario("length_cut")
    node = make_voice(voice_mod, voice_cfg)
    out = voice_question(node, "长度截断")
    budgets = [r["max_tokens"] for r in mock.requests]
    ok = (len(budgets) == 3 and "部分回答" in out["pub"] and
          node.history == [("长度截断", "部分回答")] and
          "长度上限" in out["stdout"])
    rec("语音/长度截断有限重试与提示", "有界重试后播报已有正文，并在日志给出截断提示",
        {"published": out["pub"], "budgets": budgets,
         "stdout_has_length_note": "长度上限" in out["stdout"],
         "history": node.history},
        ok, "results/r06_clients.json")

    # voice answer published exactly once (one answer + two end markers)
    write_voice_cfg(voice_cfg, mock.base_url)
    mock.set_scenario("ok")
    node_once = make_voice(voice_mod, voice_cfg)
    out_once = voice_question(node_once, "只播报一次")
    rec("语音/回答只播报一遍", "一次成功回答只发布一次正文，随后两个 end（不混入旧答/重复正文）",
        {"published": out_once["pub"]},
        out_once["pub"] == ["成功回答", "end", "end"],
        "results/r06_clients.json")

    # vision timeout / cut-stream error wording for end user
    write_vision_cfg(vlm_cfg, mock.base_url, timeout=0.5)
    mock.set_scenario("timeout", delay=1.8)
    r_txt = vision_ask(srv, "文案超时")
    write_vision_cfg(vlm_cfg, mock.base_url, timeout=2.0)
    mock.set_scenario("cut_stream")
    r_cut = vision_ask(srv, "文案断流")
    rec("视觉/超时与断流错误文案", "应给出面向用户的中文失败提示，而不是原始异常",
        {"timeout": r_txt["turn"]["error"], "cut": r_cut["turn"]["error"]},
        bool(r_txt["turn"]["error"]) and "超时" in (r_txt["turn"]["error"] or "") and
        "timed out" not in (r_txt["turn"]["error"] or "").lower() and
        bool(r_cut["turn"]["error"]) and "中断" in (r_cut["turn"]["error"] or "") and
        "IncompleteRead" not in (r_cut["turn"]["error"] or ""),
        "results/r06_clients.json")

    # voice history_turns + system_prompt actually used in request messages
    write_voice_cfg(voice_cfg, mock.base_url, history_turns=2,
                    system_prompt="语音测试人设")
    mock.set_scenario("ok")
    node = make_voice(voice_mod, voice_cfg,
                      history=[("旧问1", "旧答1"), ("旧问2", "旧答2"), ("旧问3", "旧答3")])
    voice_question(node, "当前问题")
    msgs = mock.requests[-1]["messages"]
    rec("语音/历史轮数与人设进入请求", "system 使用配置人设；只带最近2轮历史；当前问题在末尾",
        {"roles": [m["role"] for m in msgs],
         "contents": [m.get("content") for m in msgs if m["role"] != "system"],
         "system": msgs[0].get("content")},
        msgs[0]["content"] == "语音测试人设" and
        [m["content"] for m in msgs[1:]] == [
            "旧问2", "旧答2", "旧问3", "旧答3", "当前问题"],
        "results/r06_clients.json")

    # ====================== WEB CONSOLE cloud-test / saved-key fallback ======================
    web_cfg_patch = {
        "vlm": {"backend": "cloud", "cloud": {
            "base_url": mock.base_url, "api_key": "WEB-VLM-SAVED-KEY",
            "model": "mock-vlm", "timeout": 2, "max_tokens": 256}},
        "voice": {"backend": "cloud", "cloud": {
            "base_url": mock.base_url, "api_key": "WEB-VOICE-SAVED-KEY",
            "model": "mock-voice", "timeout": 2, "max_tokens": 256}},
        "controller": {"api_port": lib.free_port()},
    }
    web_work, mbconfig, vlmm, webapp = lib.prepare_web("r06_clients_web", web_cfg_patch)

    mock.set_scenario("ok")
    vlm_test = webapp.vlm_cloud_test({"cloud": {}})
    vlm_auth_ok = bool(mock.requests and
                       mock.requests[-1]["auth"] == "Bearer WEB-VLM-SAVED-KEY")
    rec("控制台/视觉测试连接留空Key沿用已存Key", "POST 空 cloud 使用已保存 Key 并成功",
        {"http_like_return_code": vlm_test[0], "body_ok": vlm_test[1].get("ok"),
         "reply": vlm_test[1].get("reply"), "saved_key_used": vlm_auth_ok},
        vlm_test[0] == 200 and vlm_test[1].get("ok") and vlm_auth_ok,
        "results/r06_clients.json")

    mock.set_scenario("ok")
    voice_test = webapp.voice_cloud_test({"cloud": {}})
    voice_auth_ok = bool(mock.requests and
                         mock.requests[-1]["auth"] == "Bearer WEB-VOICE-SAVED-KEY")
    rec("控制台/语音测试连接留空Key沿用已存Key", "空 cloud 使用已保存 Key 并成功",
        {"code": voice_test[0], "body_ok": voice_test[1].get("ok"),
         "reply": voice_test[1].get("reply"), "saved_key_used": voice_auth_ok},
        voice_test[1].get("ok") and voice_auth_ok,
        "results/r06_clients.json")

    # cloud-test behavior for image-rejected / empty-body / 401 / timeout / cut-stream
    mock.set_scenario("reject_image")
    t1 = webapp.vlm_cloud_test({"cloud": {}})
    rec("控制台/视觉测试连接仅文字(图片被拒场景)", "文字请求成功、无 image_url；不能证明带图可用",
        {"ok": t1[1].get("ok"), "reply": t1[1].get("reply"),
         "request_has_image": mock.requests[-1]["has_image"]},
        t1[1].get("ok") is True and mock.requests[-1]["has_image"] is False,
        "results/r06_clients.json")

    mock.set_scenario("empty")
    t2 = webapp.vlm_cloud_test({"cloud": {}})
    t3 = webapp.voice_cloud_test({"cloud": {}})
    rec("控制台/空正文时测试连接的结果",
        "空正文的测试连接必须返回 ok=false 并提示空内容（不能误报成功）",
        {"vlm": {"ok": t2[1].get("ok"), "reply": t2[1].get("reply"),
                 "error": t2[1].get("error")},
         "voice": {"ok": t3[1].get("ok"), "reply": t3[1].get("reply"),
                   "error": t3[1].get("error")}},
        t2[1].get("ok") is False and t3[1].get("ok") is False and
        bool(t2[1].get("error")) and bool(t3[1].get("error")) and
        "空内容" in (t2[1].get("error") or "") and
        "空内容" in (t3[1].get("error") or ""),
        "results/r06_clients.json")

    mock.set_scenario("401")
    t4 = webapp.vlm_cloud_test({"cloud": {}})
    t5 = webapp.voice_cloud_test({"cloud": {}})
    rec("控制台/鉴权失败测试连接", "返回 ok=false 且带 HTTP 401 提示",
        {"vlm": t4[1], "voice": t5[1]},
        t4[1].get("ok") is False and "401" in (t4[1].get("error") or "") and
        t5[1].get("ok") is False and "401" in (t5[1].get("error") or ""),
        "results/r06_clients.json")

    # vision text-only test success + image request rejection via same web config
    write_vision_cfg(vlm_cfg, mock.base_url, timeout=0.5)
    mock.set_scenario("timeout", delay=1.8)
    vlm_srv2 = make_vision(vlm_mod, vlm_cfg)
    vlm_timeout_res = vision_ask(vlm_srv2, "视觉超时问题")
    write_voice_cfg(voice_cfg, mock.base_url, timeout=0.5)
    mock.set_scenario("timeout", delay=1.8)
    vnode2 = make_voice(voice_mod, voice_cfg)
    vout = voice_question(vnode2, "语音超时问题")
    rec("超时分支错误文本记录", "记录超时实际错误文本（视觉在 turn.error，语音统一提示+日志）",
        {"vision_error": vlm_timeout_res["turn"]["error"],
         "vision_busy": vlm_timeout_res["busy"],
         "voice_published": vout["pub"],
         "voice_warn": [m for lv, m in vnode2.fake_logger.lines if lv == "warn"]},
        vlm_timeout_res["turn"]["status"] == "error" and bool(vlm_timeout_res["turn"]["error"]) and
        vout["pub"][-1] == "end", "results/r06_clients.json")

    path = lib.write_result("r06_clients", OUT)
    print(json.dumps({"result_file": path, "counts": {
        "pass": sum(1 for x in OUT if x["result"] == "通过"),
        "fail": sum(1 for x in OUT if x["result"] == "失败"),
    }}, ensure_ascii=False))
    mock.stop()


if __name__ == "__main__":
    main()
