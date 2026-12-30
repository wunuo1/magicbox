#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""F08 (automatable part): preset CRUD/order/limits/system prompt, readback,
next-question prompt usage, reasoning/length retry behavior."""

import json
import os
import sys
import threading
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import lib  # noqa: E402

OUT = []
VERSION = "e698061"
TEST_KEY = "F08-TEST-KEY-0005"


def rec(branch, expected, observed, passed, evidence):
    OUT.append({
        "id": "F08/" + branch,
        "version": VERSION,
        "input": branch,
        "expected": expected,
        "observed": observed,
        "result": "通过" if passed is True else ("失败" if passed is False else str(passed)),
        "evidence": evidence,
        "recovery": "仅临时配置/内存桩，无需恢复",
    })


def make_srv(mod, cfg_path):
    srv = object.__new__(mod.ChatServer)
    srv.config_path = cfg_path
    srv.history_turns = 0
    srv.system_prompt = "默认视觉人设"
    srv.backend = "cloud"
    srv.lock = threading.RLock()
    srv.cond = threading.Condition(srv.lock)
    srv.busy = False
    srv.frame = b"\xff\xd8\xff\xe0isolated-f08-frame"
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


def ask(srv, q, timeout=20):
    tid, err = srv.start_ask(q)
    if tid is None:
        return {"start_error": err}
    deadline = time.time() + timeout
    while time.time() < deadline:
        st = srv.state()
        turn = next((t for t in st["turns"] if t["id"] == tid), None)
        if turn is not None and turn["status"] in ("done", "error"):
            return {"turn": turn, "busy": st["busy"], "state": st}
        time.sleep(0.01)
    return {"poll_timeout": True}


def main():
    mock = lib.MockCloud()
    work, mbconfig, vlmm, webapp = lib.prepare_web("f08", {
        "controller": {"api_port": lib.free_port()}})
    httpd, port = lib.start_app_server(webapp)
    base = "http://127.0.0.1:%d" % port
    cfg_path = mbconfig.PATH
    vlm_mod = lib.load_vision_server()
    srv = make_srv(vlm_mod, cfg_path)

    # cloud backend config for actual vision ask path
    code, b = lib.http_json("POST", base + "/api/vlm/backend", {
        "backend": "cloud", "base_url": mock.base_url, "model": "mock-vlm",
        "api_key": TEST_KEY, "timeout": 3, "max_tokens": 512})
    if code != 200:
        raise SystemExit("vision backend save failed: %s" % b)

    try:
        # 1) order + blank lines + dedupe
        code, b = lib.http_json("POST", base + "/api/vlm/prefs", {
            "presets": ["第一", "", "   ", "第二", "第一"],
            "system_prompt": "初始提示"})
        code2, g = lib.http_json("GET", base + "/api/vlm/prefs")
        rec("预设增删/空行/去重/顺序", "空行与重复被丢弃，保留输入顺序；刷新回读一致",
            {"post_http": code, "post_presets": b.get("presets"),
             "get_presets": g.get("presets")},
            code == 200 and b.get("presets") == ["第一", "第二"] and
            g.get("presets") == ["第一", "第二"],
            "results/f08_presets.json")

        lib.http_json("POST", base + "/api/vlm/prefs",
                      {"presets": ["B", "A", "C"], "system_prompt": "初始提示"})
        _, g1 = lib.http_json("GET", base + "/api/vlm/prefs")
        lib.http_json("POST", base + "/api/vlm/prefs",
                      {"presets": ["A", "C"], "system_prompt": "初始提示"})
        _, g2 = lib.http_json("GET", base + "/api/vlm/prefs")
        lib.http_json("POST", base + "/api/vlm/prefs",
                      {"presets": ["C", "A"], "system_prompt": "初始提示"})
        _, g3 = lib.http_json("GET", base + "/api/vlm/prefs")
        rec("预设删除与排序", "按输入顺序保存；删除一条后回读无该条；重排后回读顺序一致",
            {"order_initial": g1.get("presets"),
             "after_remove": g2.get("presets"),
             "after_reorder": g3.get("presets")},
            g1.get("presets") == ["B", "A", "C"] and
            g2.get("presets") == ["A", "C"] and
            g3.get("presets") == ["C", "A"],
            "results/f08_presets.json")

        # string form (newline separated)
        code, b = lib.http_json("POST", base + "/api/vlm/prefs", {
            "presets": "one\n\n  two  \nthree\none", "system_prompt": "初始提示"})
        rec("预设按行文本提交", "字符串按行切分、去空白、去重",
            {"http": code, "presets": b.get("presets")},
            b.get("presets") == ["one", "two", "three"],
            "results/f08_presets.json")

        # 8 vs 9
        nine = ["预设%d" % i for i in range(1, 10)]
        code, b = lib.http_json("POST", base + "/api/vlm/prefs",
                                {"presets": nine, "system_prompt": "初始提示"})
        eight = ["预设%d" % i for i in range(1, 9)]
        lib.http_json("POST", base + "/api/vlm/prefs",
                      {"presets": eight, "system_prompt": "初始提示"})
        _, g8 = lib.http_json("GET", base + "/api/vlm/prefs")
        rec("8/9条预设", "8 条完整保存；9 条只保留前 8 条（记录是否明确提示）",
            {"nine_response_presets": b.get("presets"),
             "nine_count": len(b.get("presets") or []),
             "eight_response": g8.get("presets")},
            b.get("presets") == eight and g8.get("presets") == eight,
            "results/f08_presets.json")

        # item 200/201 and dedupe-after-truncation
        s200 = "甲" * 200
        s201 = "乙" * 201
        lib.http_json("POST", base + "/api/vlm/prefs",
                      {"presets": [s200, s201], "system_prompt": "初始提示"})
        _, g = lib.http_json("GET", base + "/api/vlm/prefs")
        presets = g.get("presets") or []
        rec("单条预设200/201字", "200 字保留；201 字被截为 200（记录是否提示）",
            {"lengths": [len(x) for x in presets],
             "first_is_200": len(presets) > 0 and presets[0] == s200,
             "second_is_200": len(presets) > 1 and len(presets[1]) == 200},
            len(presets) == 2 and presets[0] == s200 and len(presets[1]) == 200,
            "results/f08_presets.json")

        a = "丙" * 200 + "A"
        c = "丙" * 200 + "B"
        code, b = lib.http_json("POST", base + "/api/vlm/prefs",
                                {"presets": [a, c], "system_prompt": "初始提示"})
        got = b.get("presets") or []
        rec("截断后去重边界", "两个 201 字不同输入截断后不应产生重复预设",
            {"returned_lengths": [len(x) for x in got],
             "returned_equal_after_truncation": len(got) == 2 and got[0] == got[1]},
            not (len(got) == 2 and got[0] == got[1]),
            "results/f08_presets.json")

        # system_prompt 600/601
        p600 = "甲" * 600
        lib.http_json("POST", base + "/api/vlm/prefs",
                      {"presets": ["x"], "system_prompt": p600})
        _, g600 = lib.http_json("GET", base + "/api/vlm/prefs")
        p601 = "乙" * 601
        lib.http_json("POST", base + "/api/vlm/prefs",
                      {"presets": ["x"], "system_prompt": p601})
        _, g601 = lib.http_json("GET", base + "/api/vlm/prefs")
        rec("系统提示词600/601字", "600 字完整保存；601 字截为 600（记录是否提示）",
            {"len_600": len(g600.get("system_prompt") or ""),
             "len_601": len(g601.get("system_prompt") or ""),
             "600_matches": (g600.get("system_prompt") or "") == p600,
             "601_prefix_kept": (g601.get("system_prompt") or "") == p601[:600]},
            len(g600.get("system_prompt") or "") == 600 and
            (g600.get("system_prompt") or "") == p600 and
            len(g601.get("system_prompt") or "") == 600 and
            (g601.get("system_prompt") or "") == p601[:600],
            "results/f08_presets.json")

        # whitespace trim + empty prompt
        code, b = lib.http_json("POST", base + "/api/vlm/prefs",
                                {"presets": ["  x  "], "system_prompt": "   "})
        rec("系统提示词去空白/空值", "首尾空白被去除；空提示词可保存为空串",
            {"http": code, "presets": b.get("presets"),
             "system_prompt": repr(b.get("system_prompt"))},
            code == 200 and b.get("presets") == ["x"] and b.get("system_prompt") == "",
            "results/f08_presets.json")

        # empty presets: console vs chat page
        code, b = lib.http_json("POST", base + "/api/vlm/prefs",
                                {"presets": [], "system_prompt": "初始提示"})
        _, g = lib.http_json("GET", base + "/api/vlm/prefs")
        st = srv.state()
        rec("清空全部预设后的页面行为", "控制台与视觉对话页都应为空预设（不自动回填默认值）",
            {"post_presets": b.get("presets"), "get_presets": g.get("presets"),
             "chat_page_presets": st.get("presets"),
             "chat_page_uses_defaults": st.get("presets") ==
             ["描述一下画面。", "画面里有几个人？", "画面里最显眼的东西是什么颜色？"]},
            g.get("presets") == [] and st.get("presets") == [],
            "results/f08_presets.json")  # finding: chat page falls back to defaults

        # button ask uses preset + next-turn system prompt update
        lib.http_json("POST", base + "/api/vlm/prefs", {
            "presets": ["按钮预设一问"], "system_prompt": "提示A"})
        st = srv.state()
        mock.set_scenario("ok")
        r1 = ask(srv, "按钮预设一问")
        req1 = mock.requests[-1]
        sys1 = req1["messages"][0].get("content")
        user1 = req1["messages"][1].get("content")
        text1 = None
        if isinstance(user1, list):
            text1 = next((p.get("text") for p in user1 if p.get("type") == "text"), None)
        # change system prompt, next question must use new prompt
        lib.http_json("POST", base + "/api/vlm/prefs", {
            "presets": ["按钮预设一问"], "system_prompt": "提示B"})
        mock.set_scenario("ok")
        r2 = ask(srv, "下一问")
        req2 = mock.requests[-1]
        sys2 = req2["messages"][0].get("content")
        rec("按钮预设发问与下一轮提示词", "预设按钮文本作为问题发出；保存后下一问使用新 system_prompt",
            {"state_presets": st.get("presets"),
             "ask1": {"status": r1["turn"]["status"], "system": sys1,
                      "question_text": text1, "has_image": req1["has_image"]},
             "ask2": {"status": r2["turn"]["status"], "system": sys2}},
            st.get("presets") == ["按钮预设一问"] and
            r1["turn"]["status"] == "done" and sys1 == "提示A" and
            text1 == "按钮预设一问" and req1["has_image"] is True and
            r2["turn"]["status"] == "done" and sys2 == "提示B",
            "results/f08_presets.json")

        # reasoning-only / length truncation finite retry (vision actual methods)
        lib.http_json("POST", base + "/api/vlm/prefs", {
            "presets": ["x"], "system_prompt": "提示B"})
        code, _ = lib.http_json("POST", base + "/api/vlm/backend",
                                {"max_tokens": 4096})
        mock.set_scenario("reasoning_only")
        r = ask(srv, "仅思考")
        budgets = [x["max_tokens"] for x in mock.requests]
        rec("推理仅返回思考的有限重试", "有界重试并最终给出错误，不无限循环",
            {"status": r["turn"]["status"], "error": r["turn"]["error"],
             "budgets": budgets},
            r["turn"]["status"] == "error" and budgets == [4096, 8192],
            "results/f08_presets.json")

        code, _ = lib.http_json("POST", base + "/api/vlm/backend",
                                {"max_tokens": 4096})
        mock.set_scenario("length_cut")
        r = ask(srv, "长度截断")
        budgets = [x["max_tokens"] for x in mock.requests]
        rec("长度截断的有限重试与截断提示", "有界重试，返回部分正文并给出截断 note",
            {"status": r["turn"]["status"], "answer": r["turn"]["a"],
             "note": r["turn"]["note"], "budgets": budgets},
            r["turn"]["status"] == "done" and r["turn"]["a"] == "部分回答" and
            "长度上限" in (r["turn"]["note"] or "") and budgets == [4096, 8192],
            "results/f08_presets.json")

        # persistence: fresh interpreter read after saving 8 presets
        eight = ["P%d" % i for i in range(1, 9)]
        lib.http_json("POST", base + "/api/vlm/prefs",
                      {"presets": eight, "system_prompt": "P" * 600})
        code_str = (
            "import sys, json; sys.path.insert(0, %r); import config; "
            "config.PATH = %r; c = config.load(); "
            "print(json.dumps({'n': len(c['vlm']['presets']), "
            "'first': c['vlm']['presets'][0], "
            "'syslen': len(c['vlm']['system_prompt'])}))"
            % (lib.WEB_DIR, cfg_path)
        )
        import subprocess
        pr = subprocess.run([sys.executable, "-B", "-c", code_str],
                            capture_output=True, text=True, timeout=20)
        fresh = json.loads((pr.stdout or "").strip().splitlines()[-1]) if pr.returncode == 0 else {}
        rec("刷新/重启持久化", "新进程读到 8 条预设与 600 字提示词",
            {"fresh": fresh, "rc": pr.returncode},
            fresh == {"n": 8, "first": "P1", "syslen": 600},
            "results/f08_presets.json")

    finally:
        httpd.shutdown()
        httpd.server_close()
        mock.stop()

    path = lib.write_result("f08_presets", lib.scrub_secrets(OUT, [TEST_KEY]))
    print(json.dumps({"result_file": path, "counts": {
        "pass": sum(1 for x in OUT if x["result"] == "通过"),
        "fail": sum(1 for x in OUT if x["result"] == "失败"),
    }}, ensure_ascii=False))


if __name__ == "__main__":
    main()
