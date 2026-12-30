#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""F10 (automatable part): voice settings bounds/persistence, greeting,
history/system prompt request effects, license-file states, next-sentence
publish payloads.  Real audio synthesis/recognition is NOT run (no device use).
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
TEST_KEY = "F10-TEST-KEY-0006"


def rec(branch, expected, observed, passed, evidence, recovery="仅临时配置/桩，无需恢复"):
    OUT.append({
        "id": "F10/" + branch,
        "version": VERSION,
        "input": branch,
        "expected": expected,
        "observed": observed,
        "result": "通过" if passed is True else ("失败" if passed is False else str(passed)),
        "evidence": evidence,
        "recovery": recovery,
    })


def make_vnode(mod, cfg_path):
    n = object.__new__(mod.VoiceWebNode)
    n.config_path = cfg_path
    n.fake_logger = lib._FakeLogger()
    n._config_write = threading.Lock()
    n._vol_lock = threading.Lock()
    n._tts_lock = threading.Lock()
    n._vad_lock = threading.Lock()
    n.vol_pub = lib._FakePub()
    n.tts_cfg_pub = lib._FakePub()
    n.asr_cfg_pub = lib._FakePub()
    n.volume = n._load_volume()
    n.tts = n._load_tts()
    n.end_silence_ms = n._load_end_silence()
    return n


def make_voice_cloud(mod, cfg_path, history=None):
    n = object.__new__(mod.VoiceCloudNode)
    n.config_path = cfg_path
    n.fake_logger = lib._FakeLogger()
    n.get_parameter = lambda name: SimpleNamespace(value="")
    n.pub = lib._FakePub()
    n.history = list(history or [])
    n.started = True
    n.audio_checked = True
    n.queue = queue.Queue()
    return n


def voice_question(node, question):
    node.queue = queue.Queue()
    node.queue.put(question)
    node.queue.put(None)
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        node._loop()
    return {"pub": list(node.pub.published), "stdout": buf.getvalue()}


def main():
    mock = lib.MockCloud()
    work, mbconfig, vlmm, webapp = lib.prepare_web("f10", {
        "controller": {"api_port": lib.free_port()},
        "voice": {"cloud": {"base_url": mock.base_url, "api_key": TEST_KEY,
                            "model": "mock-voice", "timeout": 3, "max_tokens": 256},
                  "backend": "cloud", "history_turns": 3, "system_prompt": "初始人设",
                  "cute_words": "初始问候"},
    })
    cfg_path = mbconfig.PATH
    voice_web_mod = lib.load_voice_web()
    voice_cloud_mod = lib.load_voice_cloud()

    # ---------------- Part A: main console voice endpoints ----------------
    code, b = webapp.voice_tts_save({"engine": "matcha", "voice": "x3_yifei",
                                     "speed": 75, "pitch": 80})
    g = webapp.voice_tts_get()
    rec("控制台声音设置保存/回读", "音色/语速/音调保存并回读",
        {"http": code, "get": {"engine": g["engine"], "voice": g["voice"],
                               "speed": g["speed"], "pitch": g["pitch"]}},
        code == 200 and g["voice"] == "x3_yifei" and g["speed"] == 75 and g["pitch"] == 80,
        "results/f10_settings.json")

    webapp.voice_tts_save({"speed": 0, "pitch": 101})
    g1 = webapp.voice_tts_get()
    webapp.voice_tts_save({"speed": 101, "pitch": 0})
    g2 = webapp.voice_tts_get()
    webapp.voice_tts_save({"speed": "-5", "pitch": "abc"})
    g3 = webapp.voice_tts_get()
    rec("控制台语速/音调越界", "1..100 夹紧；非数字忽略；记录实际结果",
        {"speed0_pitch101": [g1["speed"], g1["pitch"]],
         "speed101_pitch0": [g2["speed"], g2["pitch"]],
         "speedNeg_pitchNaN": [g3["speed"], g3["pitch"]]},
        [g1["speed"], g1["pitch"]] == [1, 100] and
        [g2["speed"], g2["pitch"]] == [100, 1] and
        [g3["speed"], g3["pitch"]] == [1, 1],
        "results/f10_settings.json")

    code, b = webapp.voice_tts_save({"engine": "bogus"})
    rec("控制台非法引擎值", "400 拒绝", {"http": code, "body": b},
        code == 400 and b.get("ok") is False, "results/f10_settings.json")

    code, b = webapp.voice_tts_save({"voice": "not-a-real-voice"})
    saved = lib.read_json(cfg_path)
    rec("控制台非法音色id校验", "不应接受不存在的音色 id（或应明确提示）",
        {"http": code, "saved_voice": saved["voice"].get("tts_voice")},
        code == 400 or saved["voice"].get("tts_voice") != "not-a-real-voice",
        "results/f10_settings.json")  # finding: accepted

    # restore valid voice
    webapp.voice_tts_save({"voice": "x_yezi_cpu5_10", "speed": 75, "pitch": 80})

    # greeting / history / system prompt via voice_backend_save
    code, b = webapp.voice_backend_save({
        "greeting": "  你好   世界  ", "history_turns": "5", "system_prompt": "  人设  "})
    g = webapp.voice_backend_get()
    rec("开场白/历史/人设保存回读", "开场白空白压缩、去首尾；历史=5；人设去首尾",
        {"http": code, "greeting": g["greeting"],
         "history_turns": g["history_turns"], "system_prompt": g["system_prompt"]},
        code == 200 and g["greeting"] == "你好 世界" and
        g["history_turns"] == 5 and g["system_prompt"] == "人设",
        "results/f10_settings.json")

    webapp.voice_backend_save({"greeting": "", "history_turns": "-1",
                               "system_prompt": ""})
    g = webapp.voice_backend_get()
    raw_hist = lib.read_json(cfg_path)["voice"].get("history_turns")
    rec("空开场白与空人设", "空开场白/空人设可保存并回读为空",
        {"greeting": g["greeting"], "system_prompt": g["system_prompt"]},
        g["greeting"] == "" and g["system_prompt"] == "",
        "results/f10_settings.json")
    rec("历史轮数0的回读", "history_turns=-1 夹到 0 并原样回读 0（0=不带历史）",
        {"stored": raw_hist, "get_returns": g["history_turns"]},
        raw_hist == 0 and g["history_turns"] == 0,
        "results/f10_settings.json")  # finding: getter `or 3` masks 0 as 3

    webapp.voice_backend_save({"history_turns": "11"})
    h11 = webapp.voice_backend_get()["history_turns"]
    webapp.voice_backend_save({"history_turns": "abc"})
    hbad = webapp.voice_backend_get()["history_turns"]
    rec("历史轮数越界/非数字", "11 夹到 10；非数字不改为非法值（记录实际结果）",
        {"11": h11, "abc": hbad},
        h11 == 10 and hbad in (0, 1, 2, 3, 4, 5, 6, 7, 8, 9, 10),
        "results/f10_settings.json")

    p600 = "甲" * 600
    webapp.voice_backend_save({"system_prompt": p600})
    s600 = webapp.voice_backend_get()["system_prompt"]
    p601 = "乙" * 601
    webapp.voice_backend_save({"system_prompt": p601})
    s601 = webapp.voice_backend_get()["system_prompt"]
    rec("系统提示词600/601字", "600 完整；601 截断至 600（记录是否提示）",
        {"len600": len(s600), "len601": len(s601),
         "601_prefix": s601 == p601[:600]},
        len(s600) == 600 and len(s601) == 600 and s601 == p601[:600],
        "results/f10_settings.json")

    g200 = "长" * 200
    g201 = "长" * 201
    webapp.voice_backend_save({"greeting": g200})
    c200 = len(webapp.voice_backend_get()["greeting"])
    webapp.voice_backend_save({"greeting": g201})
    c201 = len(webapp.voice_backend_get()["greeting"])
    rec("开场白长度200/201字", "200 保留；201 截断至 200",
        {"len200": c200, "len201": c201},
        c200 == 200 and c201 == 200, "results/f10_settings.json")

    # end silence main console endpoint (voice not running -> saved only)
    codes = {}
    webapp.voice_end_silence_save({"ms": 100})
    codes["100"] = webapp.voice_end_silence_get()["ms"]
    webapp.voice_end_silence_save({"ms": 2000})
    codes["2000"] = webapp.voice_end_silence_get()["ms"]
    c99, b99 = webapp.voice_end_silence_save({"ms": 99})
    codes["99"] = [c99, b99.get("error"), webapp.voice_end_silence_get()["ms"]]
    c2001, b2001 = webapp.voice_end_silence_save({"ms": 2001})
    codes["2001"] = [c2001, b2001.get("error"), webapp.voice_end_silence_get()["ms"]]
    rec("控制台断句100/2000及越界", "边界保存成功；99/2001 返回400且不改变已存值",
        codes, codes["100"] == 100 and codes["2000"] == 2000 and
        codes["99"][0] == 400 and codes["2001"][0] == 400 and
        codes["99"][2] == 2000 and codes["2001"][2] == 2000,
        "results/f10_settings.json")

    # ---------------- Part B: voice page setters (actual VoiceWebNode methods) ----------------
    vn = make_vnode(voice_web_mod, cfg_path)
    t = vn.set_tts({"voice": "x3_yifei", "speed": 75, "pitch": 80})
    pub = vn.tts_cfg_pub.published[-1]
    t2 = vn.set_tts({"voice": "bogus", "speed": 101, "pitch": 0})
    pub2 = vn.tts_cfg_pub.published[-1]
    t3 = vn.set_tts({"voice": "x3_xiaoyuan", "speed": "abc"})
    pub3 = vn.tts_cfg_pub.published[-1]
    rec("语音页音色/语速/音调(越界夹紧+发布)", "有效音色生效；越界夹到1/100；非法音色忽略；发布payload与状态一致",
        {"set1": t, "pub1": pub, "set2": t2, "pub2": pub2,
         "set3": t3, "pub3": pub3},
        t["voice"] == "x3_yifei" and t["speed"] == 75 and t["pitch"] == 80 and
        "voice=x3_yifei" in pub and "speed=75" in pub and "pitch=80" in pub and
        t2["voice"] == "x3_yifei" and t2["speed"] == 100 and t2["pitch"] == 1 and
        "speed=100" in pub2 and "pitch=1" in pub2 and
        t3["voice"] == "x3_xiaoyuan" and t3["speed"] == 100 and
        "voice=x3_xiaoyuan" in pub3,
        "results/f10_settings.json")

    v1 = vn.set_volume(-5)
    p1 = vn.vol_pub.published[-1]
    v2 = vn.set_volume(150)
    p2 = vn.vol_pub.published[-1]
    v3 = vn.set_volume(37)
    p3 = vn.vol_pub.published[-1]
    rec("语音页音量越界", "-5→0、150→100、37→37；发布 Int32 与状态一致",
        {"values": [v1, v2, v3], "published": [p1, p2, p3]},
        [v1, v2, v3] == [0, 100, 37] and [p1, p2, p3] == [0, 100, 37],
        "results/f10_settings.json")

    e1 = vn.set_end_silence(100)
    a1 = vn.asr_cfg_pub.published[-1]
    e2 = vn.set_end_silence(2000)
    a2 = vn.asr_cfg_pub.published[-1]
    e3 = vn.set_end_silence(99)
    a3 = vn.asr_cfg_pub.published[-1]
    e4 = vn.set_end_silence(2001)
    a4 = vn.asr_cfg_pub.published[-1]
    e5 = vn.set_end_silence("abc")
    a5 = vn.asr_cfg_pub.published[-1]
    rec("语音页断句100/2000/越界/非数字", "边界生效；越界夹紧；非数字保持当前值；发布 end_silence_ms",
        {"values": [e1, e2, e3, e4, e5],
         "published": [a1, a2, a3, a4, a5]},
        [e1, e2, e3, e4, e5] == [100, 2000, 100, 2000, 2000] and
        a1 == "end_silence_ms=100" and a2 == "end_silence_ms=2000" and
        a3 == "end_silence_ms=100" and a4 == "end_silence_ms=2000" and
        a5 == "end_silence_ms=2000",
        "results/f10_settings.json")

    saved = lib.read_json(cfg_path)
    rec("语音页设置落盘", "tts/volume/end_silence 均写入临时配置",
        {"tts_voice": saved["voice"].get("tts_voice"),
         "tts_speed": saved["voice"].get("tts_speed"),
         "tts_pitch": saved["voice"].get("tts_pitch"),
         "speaker_volume": saved["voice"].get("speaker_volume"),
         "end_silence_ms": saved["voice"].get("end_silence_ms")},
        saved["voice"].get("tts_voice") == "x3_xiaoyuan" and
        saved["voice"].get("speaker_volume") == 37 and
        saved["voice"].get("end_silence_ms") == 2000,
        "results/f10_settings.json")

    vn2 = make_vnode(voice_web_mod, cfg_path)
    rec("语音页设置刷新/重建后持久化", "新节点实例从临时配置读回相同设置",
        {"tts": vn2.tts, "volume": vn2.volume, "end_silence_ms": vn2.end_silence_ms},
        vn2.tts["voice"] == "x3_xiaoyuan" and vn2.volume == 37 and
        vn2.end_silence_ms == 2000,
        "results/f10_settings.json")

    # ---------------- Part C: greeting derivation + actual publish ----------------

    def instantiate(overrides, backend, cute_words):
        saved = lib.read_json(cfg_path)
        saved["voice"]["backend"] = backend
        saved["voice"]["cute_words"] = cute_words
        lib.write_json(cfg_path, saved)
        voice_web_mod.DEFAULT_CONFIG = cfg_path
        node_cls = sys.modules["rclpy.node"].Node
        node_cls.param_overrides = dict(overrides)
        try:
            node = voice_web_mod.VoiceWebNode()
        finally:
            node_cls.param_overrides = {}
        time.sleep(0.1)  # let background _greet_when_ready (fake client returns False) finish
        return node

    n_cloud = instantiate({}, "cloud", "你好小盒子")
    n_cloud.asr_ready = True
    n_cloud.audio_client = lib._FakeClient(wait_result=True)
    n_cloud.tts_pub.published.clear()
    n_cloud._greet_when_ready()
    rec("开场白非空(云端)", "greeting=配置开场白；enabled=True；实际发布 开场白+end+end",
        {"greeting": n_cloud.greeting, "enabled": n_cloud.greeting_enabled,
         "published": n_cloud.tts_pub.published},
        n_cloud.greeting == "你好小盒子" and n_cloud.greeting_enabled is True and
        n_cloud.tts_pub.published == ["你好小盒子", "end", "end"],
        "results/f10_settings.json")

    n_empty = instantiate({}, "cloud", "")
    rec("开场白空(云端)", "enabled=False，不自动播报",
        {"greeting": n_empty.greeting, "enabled": n_empty.greeting_enabled},
        n_empty.greeting == "" and n_empty.greeting_enabled is False,
        "results/f10_settings.json")

    n_local = instantiate({}, "local", "本地问候")
    rec("开场白非空但本地后端", "本地模型节点自报开场白，voice_web 不重复说(enabled=False)",
        {"greeting": n_local.greeting, "enabled": n_local.greeting_enabled},
        n_local.greeting == "本地问候" and n_local.greeting_enabled is False,
        "results/f10_settings.json")

    n_explicit = instantiate({"greeting": "显式开场"}, "local", "忽略的开场")
    rec("显式greeting参数覆盖", "显式 greeting 优先且即使本地后端也 enabled=True",
        {"greeting": n_explicit.greeting, "enabled": n_explicit.greeting_enabled},
        n_explicit.greeting == "显式开场" and n_explicit.greeting_enabled is True,
        "results/f10_settings.json")

    # ---------------- Part D: history/system prompt actual request ----------------
    lib.write_json(cfg_path, lib._deep_merge(lib.read_json(cfg_path), {"voice": {
        "backend": "cloud", "history_turns": 2, "system_prompt": "F10人设",
        "cloud": {"base_url": mock.base_url, "api_key": TEST_KEY,
                  "model": "mock-voice", "timeout": 3, "max_tokens": 256}}}))
    mock.set_scenario("ok")
    vnode = make_voice_cloud(voice_cloud_mod, cfg_path,
                             history=[("问1", "答1"), ("问2", "答2"), ("问3", "答3")])
    voice_question(vnode, "问4")
    msgs = mock.requests[-1]["messages"]
    rec("历史轮数2+自定义人设进入实际请求", "system=F10人设；只带问2/答2、问3/答3；末尾问4",
        {"roles": [m["role"] for m in msgs],
         "contents": [m.get("content") for m in msgs[1:]],
         "system": msgs[0].get("content")},
        msgs[0]["content"] == "F10人设" and
        [m["content"] for m in msgs[1:]] == ["问2", "答2", "问3", "答3", "问4"],
        "results/f10_settings.json")

    lib.write_json(cfg_path, lib._deep_merge(lib.read_json(cfg_path), {"voice": {
        "history_turns": 0, "system_prompt": ""}}))
    stored_turns = lib.read_json(cfg_path)["voice"].get("history_turns")
    mock.set_scenario("ok")
    vnode = make_voice_cloud(voice_cloud_mod, cfg_path,
                             history=[("问1", "答1")])
    voice_question(vnode, "问X")
    msgs = mock.requests[-1]["messages"]
    rec("历史轮数0+空人设", "history_turns=0 时不带历史；空人设回退内置默认系统提示词",
        {"stored_history_turns": stored_turns,
         "roles": [m["role"] for m in msgs],
         "system": msgs[0].get("content")},
        stored_turns == 0 and [m["role"] for m in msgs] == ["system", "user"] and
        bool(msgs[0].get("content")) and msgs[0]["content"] != "F10人设",
        "results/f10_settings.json")  # finding: history[-0:] sends all history

    # ---------------- Part E: license file state machine ----------------
    sdk = lib.fresh_dir("f10_sdk")
    asr_root = os.path.join(sdk, "asr")
    tts_root = os.path.join(sdk, "tts")
    os.makedirs(asr_root)
    os.makedirs(tts_root)
    orig_asr = webapp.asr_sdk_root
    orig_tts = webapp._tts_sdk_root
    webapp.asr_sdk_root = lambda: asr_root
    webapp._tts_sdk_root = lambda: tts_root
    try:
        def write_file(rel, size=1):
            p = os.path.join(rel)
            os.makedirs(os.path.dirname(p), exist_ok=True)
            with open(p, "w", encoding="utf-8") as f:
                f.write("x" * size)

        st_missing = webapp.voice_license_files()

        asr_lic = os.path.join(asr_root, "logs", "device_license")
        tts_log = os.path.join(tts_root, "logs", "device_license")
        tts_res = os.path.join(tts_root, "resource", "engine", "tts", "license", "device_license")
        write_file(asr_lic, 0)
        write_file(tts_log, 0)
        write_file(tts_res, 0)
        st_empty = webapp.voice_license_files()

        write_file(asr_lic, 8)
        write_file(tts_log, 8)
        st_partial = webapp.voice_license_files()

        write_file(tts_res, 8)
        st_full = webapp.voice_license_files()
    finally:
        webapp.asr_sdk_root = orig_asr
        webapp._tts_sdk_root = orig_tts

    rec("授权样本文件缺失/空/部分/完整", "仅按文件元数据：缺失=missing；0字节=missing；部分=partial；完整=present",
        {"missing": st_missing, "empty_files": st_empty,
         "partial": st_partial, "complete": st_full},
        st_missing == {"asr": "missing", "tts": "missing"} and
        st_empty == {"asr": "missing", "tts": "missing"} and
        st_partial == {"asr": "present", "tts": "partial"} and
        st_full == {"asr": "present", "tts": "present"},
        "results/f10_settings.json; tmp/f10_sdk")

    rec("真实合成与识别(授权恢复后)", "需要真实设备 SDK/音频与真实授权文件，本轮按约束不执行",
        {"executed": False, "reason": "约束禁止使用真实授权/设备/服务；仅验证文件状态机与发布payload"},
        "未测（设备/真实授权不可用）",
        "results/f10_settings.json", "未触碰设备")

    rec("下一句真实声音/停顿分句", "需要真实 TTS/ASR 与麦克风回放验收，本轮按约束不执行",
        {"executed": False, "publishes_verified": ["tts_config payload", "speaker_volume Int32",
                                                   "end_silence_ms payload"]},
        "未测（设备/音频不可用）",
        "results/f10_settings.json", "未触碰设备")

    # restore a benign state in temp config and clear test key
    saved = lib.read_json(cfg_path)
    saved["voice"]["cloud"]["api_key"] = ""
    saved["voice"]["backend"] = "local"
    lib.write_json(cfg_path, saved)
    mock.stop()

    path = lib.write_result("f10_settings", lib.scrub_secrets(OUT, [TEST_KEY]))
    print(json.dumps({"result_file": path, "counts": {
        "pass": sum(1 for x in OUT if x["result"] == "通过"),
        "fail": sum(1 for x in OUT if x["result"] == "失败"),
        "not_run": sum(1 for x in OUT if x["result"] not in ("通过", "失败")),
    }}, ensure_ascii=False))


if __name__ == "__main__":
    main()
