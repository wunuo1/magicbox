#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""MagicBox 网页服务（独立进程，systemd 单元 magicbox-web.service）。

    /                控制台（功能卡片 / 日志 / 参数）
    /static/*        页面资源
    /api/state       转发到控制器 127.0.0.1:<api_port>
    /api/mode        启停功能（同名即切换）
    /api/config      GET 读配置 / POST 存配置（launch/web/config.json）
    /api/logs        journalctl -u <unit> -n <lines>（支持"清空"标记）
    /api/stats       CPU / BPU / 内存 / 温度 快照（1 秒缓存）
    /api/stats/history  CPU / BPU / 内存 的历史采样（后台每 1 秒一个点，只留最近 ~90 秒，附带相对 age）
    /api/services    两个 unit 的 active 状态
    /api/action      对 controller / web 做 start|stop|restart
    /api/wifi/*      无线网络：status 状态 / scan 扫描 / connect 连接 / disconnect 断开 /
                     task 连接进度（nmcli；连接/断开是异步的，靠 task 轮询结果）

本进程不碰机器人逻辑：启停靠控制器暴露的本地接口，配置靠共享的 config.json，
日志靠 journalctl。所以控制器重启/崩溃时本页面依然可以打开、看日志、改配置。
"""

import json
from collections import deque
import logging
import mimetypes
import os
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import config as mbconfig          # launch/web/config.py（网页与控制器共用）  # noqa: E402
import vlm_models as vlmm          # launch/web/vlm_models.py（支持的 VLM 模型清单）  # noqa: E402

STATIC = os.path.join(HERE, "static")

logging.basicConfig(stream=sys.stdout, level=logging.INFO,
                    format="%(asctime)s [web] %(levelname)s %(message)s",
                    datefmt="%H:%M:%S")
log = logging.getLogger("magicbox.web")

UNITS = {"controller": "magicbox-start.service", "web": "magicbox-web.service"}
ACTIONS = ("start", "stop", "restart")

# 日志"清空"用时间标记实现：不删 journal（保留现场），只是不再显示标记之前的行
MARKS = os.path.join(HERE, "log_marks.json")


def _load_marks():
    try:
        with open(MARKS, encoding="utf-8") as fp:
            data = json.load(fp)
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _save_marks(marks):
    tmp = MARKS + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fp:
        json.dump(marks, fp, ensure_ascii=False, indent=2)
    os.replace(tmp, MARKS)


def log_mark(unit):
    try:
        ts = int(_load_marks().get(unit) or 0)
    except (TypeError, ValueError):
        return None
    # 板子 RTC 会跳时间：标记在未来就当没清空过，免得日志永远空着
    if not ts or ts > time.time() + 300:
        return None
    return ts


def set_log_mark(unit, reset=False):
    marks = _load_marks()
    if reset:
        marks.pop(unit, None)
    else:
        marks[unit] = int(time.time())
    _save_marks(marks)
    return None if reset else marks[unit]


# ---------------- 视觉问答模型：下载 / 删除 / 选择 ----------------
_VLM_LOCK = threading.Lock()
_VLM_DL = {}       # model_id -> {"state", "done", "total", "file", "error"}


def vlm_state():
    """模型清单 + 已下载状态 + 下载进度 + 当前选中项。"""
    conf = mbconfig.load()
    sel = (conf.get("vlm") or {}).get("model") or vlmm.DEFAULT_ID
    sel_model = vlmm.get(sel)
    if sel_model is None:
        sel_model = vlmm.get(vlmm.DEFAULT_ID)
    sel = sel_model["id"] if sel_model else vlmm.DEFAULT_ID
    out = []
    ion = vlmm.ion_total_mb()
    with _VLM_LOCK:
        for model in vlmm.MODELS:
            prog = dict(_VLM_DL.get(model["id"]) or {})
            reason = vlmm.unavailable_reason(model, ion)
            out.append({
                "available": reason is None,
                "reason": reason,
                "id": model["id"],
                "name": model["name"],
                "params": model["params"],
                "model_type": model["model_type"],
                "desc": model["desc"],
                "size_mb": model["size_mb"],
                "installed": vlmm.installed(model),
                "bytes": vlmm.local_size(model),
                "selected": model["id"] == sel,
                "progress": prog or None,
            })
    return {"ok": True, "models": out, "selected": sel, "dir": vlmm.MODEL_ROOT,
            "ion_mb": ion}


def _vlm_worker(model):
    mid = model["id"]
    files = vlmm.files_of(model)
    os.makedirs(vlmm.model_dir(model), exist_ok=True)
    done = 0
    total = 0
    try:
        for url, dest in files:
            part = dest + ".part"
            with _VLM_LOCK:
                _VLM_DL[mid].update({"state": "downloading",
                                     "file": os.path.basename(dest)})
            req = urllib.request.Request(url, headers={"User-Agent": "MagicBox/1.0"})
            with urllib.request.urlopen(req, timeout=60) as resp:
                expected = int(resp.headers.get("Content-Length") or 0)
                total += expected
                written = 0
                with open(part, "wb") as fp:
                    while True:
                        chunk = resp.read(1 << 20)
                        if not chunk:
                            break
                        fp.write(chunk)
                        written += len(chunk)
                        done += len(chunk)
                        with _VLM_LOCK:
                            _VLM_DL[mid].update({"done": done, "total": total})
            if expected and written != expected:
                raise RuntimeError("下载中断：%s 只收到 %d/%d 字节" % (
                    os.path.basename(dest), written, expected))
            os.replace(part, dest)
        with _VLM_LOCK:
            _VLM_DL[mid].update({"state": "done", "done": done, "total": total})
        log.info("VLM 模型下载完成：%s", mid)
    except Exception as exc:                      # noqa: BLE001
        log.warning("VLM 模型下载失败 %s: %s", mid, exc)
        with _VLM_LOCK:
            _VLM_DL[mid].update({"state": "failed", "error": str(exc)})


def vlm_download(model_id):
    model = vlmm.get(model_id)
    if model is None:
        return 400, {"ok": False, "error": "未知模型"}
    with _VLM_LOCK:
        prog = _VLM_DL.get(model_id)
        if prog and prog.get("state") == "downloading":
            return 409, {"ok": False, "error": "这个模型正在下载"}
        _VLM_DL[model_id] = {"state": "downloading", "done": 0, "total": 0, "file": ""}
    threading.Thread(target=_vlm_worker, args=(model,), daemon=True).start()
    note = "开始下载 %s（约 %d MB）" % (model["name"], model["size_mb"])
    reason = vlmm.unavailable_reason(model)
    if reason:
        note += "；注意本机跑不了它：" + reason
    return 200, {"ok": True, "note": note}


def vlm_delete(model_id):
    model = vlmm.get(model_id)
    if model is None:
        return 400, {"ok": False, "error": "未知模型"}
    conf = mbconfig.load()
    sel = (conf.get("vlm") or {}).get("model")
    if sel == model_id:
        return 400, {"ok": False, "error": "这个模型正在使用，先切换到别的模型再删"}
    with _VLM_LOCK:
        prog = _VLM_DL.get(model_id)
    if prog and prog.get("state") == "downloading":
        return 400, {"ok": False, "error": "还在下载，先等它下完"}
    removed = vlmm.remove(model)
    with _VLM_LOCK:
        _VLM_DL.pop(model_id, None)
    return 200, {"ok": True, "removed": bool(removed),
                 "note": "已删除 %s 的本地文件" % model["name"] if removed else "本地没有这个模型的文件"}


def vlm_backend_get():
    conf = mbconfig.load()
    vlm = conf.get("vlm") or {}
    cloud = vlm.get("cloud") or {}
    return {"ok": True, "backend": vlm.get("backend") or "local",
            "cloud": {"base_url": cloud.get("base_url") or "",
                      "model": cloud.get("model") or "",
                      "timeout": cloud.get("timeout") or 60,
                      "max_tokens": int(cloud.get("max_tokens") or 4096),
                      "has_key": bool((cloud.get("api_key") or "").strip())}}


def vlm_backend_save(payload):
    # backend 只在显式传了的时候才改（否则改云端参数会把本地/云端模式一起重置）
    backend = (payload.get("backend") or "").strip().lower()
    if backend and backend not in ("local", "cloud"):
        return 400, {"ok": False, "error": "backend 只能是 local 或 cloud"}
    conf = mbconfig.load()
    vlm = conf.setdefault("vlm", {})
    if backend:
        vlm["backend"] = backend
    current = (vlm.get("backend") or "local")
    if any(k in payload for k in ("base_url", "model", "api_key", "timeout", "max_tokens")):
        cloud = vlm.setdefault("cloud", {})
        if "base_url" in payload:
            cloud["base_url"] = str(payload.get("base_url") or "").strip()
        if "model" in payload:
            cloud["model"] = str(payload.get("model") or "").strip()
        if "api_key" in payload:
            # 输入框留空 = 保持原来的 Key（页面上写的就是这个意思）；
            # 真要清掉得显式传 clear_key
            key = str(payload.get("api_key") or "").strip()
            if key:
                cloud["api_key"] = key
            elif payload.get("clear_key"):
                cloud["api_key"] = ""
        if payload.get("timeout"):
            try:
                cloud["timeout"] = max(5, min(300, int(float(payload["timeout"]))))
            except (TypeError, ValueError):
                pass
        if payload.get("max_tokens"):
            try:
                cloud["max_tokens"] = max(64, min(8192, int(float(payload["max_tokens"]))))
            except (TypeError, ValueError):
                pass
    mbconfig.save(conf)
    if not backend:
        note = "云端参数已保存（当前跑的还是 %s，改完点「保存并重启视觉问答」才生效）" % (
            "云端" if current == "cloud" else "本地")
    elif backend == "cloud":
        note = "已切换到云端大模型，点下面的「保存并重启视觉问答」才生效"
    else:
        note = "已切换到本地模型，点下面的「保存并重启视觉问答」才生效（启动时要把模型读进内存）"
    return 200, {"ok": True, "backend": current, "note": note}


def vlm_prefs_get():
    conf = mbconfig.load()
    vlm = conf.get("vlm") or {}
    presets = [p for p in (vlm.get("presets") or []) if str(p).strip()]
    return {"ok": True, "presets": presets,
            "system_prompt": vlm.get("system_prompt") or ""}


def vlm_prefs_save(payload):
    conf = mbconfig.load()
    vlm = conf.setdefault("vlm", {})
    if "presets" in payload:
        raw = payload.get("presets")
        if isinstance(raw, str):
            raw = raw.splitlines()
        clean = []
        for line in (raw or []):
            text = str(line).strip()[:200]
            if text and text not in clean:
                clean.append(text)
        vlm["presets"] = clean[:8]
    if "system_prompt" in payload:
        vlm["system_prompt"] = str(payload.get("system_prompt") or "").strip()[:600]
    mbconfig.save(conf)
    return 200, {"ok": True, "presets": vlm.get("presets") or [],
                 "system_prompt": vlm.get("system_prompt") or "",
                 "note": "已保存，下一问就生效（对话页的按钮几秒内刷新）"}


def vlm_cloud_test(payload):
    """直接用这里的 HTTP 客户端试一次，不依赖视觉问答卡片是否在跑。

    以前是转发给 :8092 的对话服务，卡片没启动就报「Connection refused」，
    但测试连接本身跟卡片在不在跑没有关系。
    """
    saved = ((mbconfig.load().get("vlm") or {}).get("cloud") or {})
    cloud = dict(payload.get("cloud") or {}) or dict(saved)
    # 输入框留空 = 用已保存的 Key（页面上写的就是这个意思）
    if not str(cloud.get("api_key") or "").strip():
        cloud["api_key"] = saved.get("api_key") or ""
    try:
        reply = _cloud_chat(cloud, [{"role": "user", "content": "只回复两个字：连通"}], 64)
        return 200, {"ok": True, "reply": reply}
    except Exception as exc:                       # noqa: BLE001
        return 200, {"ok": False, "error": str(exc)}


def vlm_select(model_id):
    model = vlmm.get(model_id)
    if model is None:
        return 400, {"ok": False, "error": "未知模型"}
    if not vlmm.installed(model):
        return 400, {"ok": False, "error": "这个模型还没下载完，不能选"}
    conf = mbconfig.load()
    conf.setdefault("vlm", {})["model"] = model_id
    mbconfig.save(conf)
    note = "已切换到 %s，点下面的「保存并重启视觉问答」才生效" % model["name"]
    reason = vlmm.unavailable_reason(model)
    if reason:
        note += "；但本机跑不了它（%s），提问会报错" % reason
    return 200, {"ok": True, "selected": model_id, "note": note}


# ---------------------------------------------------------------------------
# 语音对话：本地 gguf / 云端接口二选一
# ---------------------------------------------------------------------------
VOICE_ASR_PREFIX = "sense-voice"          # 这几个 gguf 是 ASR 模型，不当对话模型列出来


def _voice_local_models(voice=None):
    """列出 config/ 里能当对话模型的 gguf（ASR 模型排除掉）。"""
    if voice is None:
        voice = (mbconfig.load().get("voice") or {})
    cur = os.path.basename(str(voice.get("llm_model") or ""))
    out = []
    folder = os.path.join(mbconfig.ROOT, "config")
    try:
        names = sorted(os.listdir(folder))
    except OSError:
        names = []
    for name in names:
        if not name.endswith(".gguf") or name.startswith(VOICE_ASR_PREFIX):
            continue
        try:
            size = os.path.getsize(os.path.join(folder, name))
        except OSError:
            size = 0
        out.append({"file": "config/" + name, "name": name[:-5], "bytes": size,
                    "selected": name == cur})
    return out


# 地瓜官方 speech_agent_tts（思必驰 xtts）里实测能合成的音色；
# 名字取自 /opt/tros/<distro>/lib/speech_agent_tts/resource/engine/tts/xtts30/*.irf。
# (vcn, 显示名, 语言)：语言用来在界面上分组/加说明，中文音色读英文单词会带口音
# 只留一套音色：这几个中文音色读英文也没问题；
# x3_EnGam_* 那套英文音色高频偏闷、听起来发糊，已经去掉了
SA_TTS_VOICES = (
    ("x_yezi_cpu5_10", "叶子（默认）", "zh"),
    ("x3_yifei", "依菲", "zh"),
    ("x3_xiaoyuan", "小媛", "zh"),
    ("x3_lingfeichen_assist", "凌飞尘（助手）", "zh"),
)
SA_TTS_VOICE_IDS = {v[0] for v in SA_TTS_VOICES}


def _tts_sdk_root():
    """和 start.py 里同一套：/opt/tros/<distro>/lib/speech_agent_tts。"""
    distro = os.environ.get("TROS_DISTRO") or "humble"
    return "/opt/tros/%s/lib/speech_agent_tts" % distro


SA_ASR_ENGINES = (
    ("sensevoice", "sense-voice（板上内置，秒起）"),
    ("speech_agent", "官方引擎（更准，启动慢）"),
)


def asr_sdk_root():
    distro = os.environ.get("TROS_DISTRO") or "humble"
    return "/opt/tros/%s/lib/speech_agent_asr" % distro


def voice_license_files():
    # 只检查本机文件元数据，不读取授权内容，也不代表 SDK 已验签。
    def check(root, paths):
        count = 0
        for rel in paths:
            try:
                import stat
                info = os.stat(os.path.join(root, rel))
                if stat.S_ISREG(info.st_mode) and info.st_size > 0:
                    count += 1
            except FileNotFoundError:
                continue
            except OSError:
                return 'unknown'
        return 'present' if count == len(paths) else ('partial' if count else 'missing')

    return {'asr': check(asr_sdk_root(), ['logs/device_license']),
            'tts': check(_tts_sdk_root(), ['logs/device_license',
                                          'resource/engine/tts/license/device_license'])}


def voice_asr_get():
    voice = (mbconfig.load().get("voice") or {})
    engine = (voice.get("asr_engine") or "sensevoice").strip().lower()
    if engine not in ("sensevoice", "speech_agent"):
        engine = "sensevoice"
    root = asr_sdk_root()
    return {"ok": True,
            "engine": engine,
            "engines": [{"id": i, "name": n} for i, n in SA_ASR_ENGINES],
            "sdk_root": root,
            "sdk_installed": os.path.isdir(os.path.join(root, "lib"))}


def voice_asr_save(payload):
    engine = (payload.get("engine") or "").strip().lower()
    if engine and engine not in ("sensevoice", "speech_agent"):
        return 400, {"ok": False, "error": "engine 只能是 sensevoice 或 speech_agent"}
    conf = mbconfig.load()
    voice = conf.setdefault("voice", {})
    old_engine = (voice.get("asr_engine") or "sensevoice").strip().lower()
    changed = bool(engine and engine != old_engine)
    if engine:
        voice["asr_engine"] = engine
    mbconfig.save(conf)
    cur = voice.get("asr_engine") or "sensevoice"
    label = "官方引擎" if cur == "speech_agent" else "sense-voice"
    note = ("识别引擎已改为「%s」，点上面的「保存并重启语音功能」才会生效" % label) \
        if changed else "已保存（当前 %s）" % label
    return 200, {"ok": True, "engine": cur, "note": note}


def voice_end_silence_get():
    voice = (mbconfig.load().get("voice") or {})
    return {"ok": True, "ms": int(voice.get("end_silence_ms") or 250),
            "min": 100, "max": 2000, "step": 10}


def _publish_asr_config(text):
    """把运行参数发给 audio_io（/asr_config 话题）。

    控制台（magicbox-web）不是 ROS 节点，这里借 ros2 CLI 发一次；
    语音没在跑时没有订阅者，消息会被丢掉——配置已经存盘，下次启动生效。
    """
    # 连发几条而不是 --once：CLI 进程刚起来时 DDS 还没发现 audio_io，
    # 单发一次很容易在 discovery 完成前就发出去（表现就是"点了没反应"）。
    cmd = ("source /opt/tros/humble/setup.bash >/dev/null 2>&1; "
           "ros2 topic pub -r 10 -t 5 /asr_config std_msgs/msg/String "
           "\"{data: '%s'}\"" % text)
    # 服务里 HOME/ROS_LOG_DIR 未必可用（ros2 CLI 建日志目录失败会直接退出），显式给一份
    env = dict(os.environ)
    env.setdefault("HOME", "/root")
    try:
        os.makedirs("/tmp/ros2_log", exist_ok=True)
        env["ROS_LOG_DIR"] = "/tmp/ros2_log"
    except OSError:
        pass
    try:
        r = subprocess.run(["bash", "-lc", cmd], timeout=12, env=env,
                           stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        if r.returncode != 0:
            log.warning("asr_config 发布失败 rc=%s: %s", r.returncode,
                        (r.stdout or "").strip()[-300:])
            return False
        return True
    except Exception as exc:  # noqa: BLE001
        log.warning("asr_config 发布失败: %s", exc)
        return False


def voice_end_silence_save(payload):
    try:
        ms = int(round(float(payload.get("ms"))))
    except (TypeError, ValueError):
        return 400, {"ok": False, "error": "ms 需要数字（毫秒）"}
    if not 100 <= ms <= 2000:
        return 400, {"ok": False, "error": "断句时间要在 100~2000 毫秒之间"}
    conf = mbconfig.load()
    conf.setdefault("voice", {})["end_silence_ms"] = ms
    mbconfig.save(conf)
    # ros2 topic pub 在没有订阅者时也会返回 0，所以"是否真生效"要看语音在不在跑
    running = False
    try:
        code, body = upstream("GET", "/api/state", timeout=2)
        if code == 200:
            running = json.loads(body).get("mode") == "voice"
    except Exception:  # noqa: BLE001
        running = False
    published = _publish_asr_config("end_silence_ms=%d" % ms) if running else False
    applied = bool(running and published)
    log.info("断句时间 %d ms: 语音在跑=%s 已发布=%s", ms, running, published)
    note = ("已生效（下一句就按 %d ms 断句）" % ms) if applied else \
           ("已保存，语音功能没在跑（下次启动按 %d ms 断句）" % ms)
    return 200, {"ok": True, "ms": ms, "applied": applied, "note": note}


def voice_tts_get():
    voice = (mbconfig.load().get("voice") or {})
    engine = (voice.get("tts_engine") or "matcha").strip().lower()
    if engine not in ("matcha", "speech_agent"):
        engine = "matcha"
    root = _tts_sdk_root()
    cur = voice.get("tts_voice") or "x_yezi_cpu5_10"
    names = {i: n for i, n, _ in SA_TTS_VOICES}
    return {"ok": True,
            "engine": engine,
            "voice": cur,
            "voice_name": names.get(cur, cur),
            "speed": int(voice.get("tts_speed") or 75),
            "pitch": int(voice.get("tts_pitch") or 80),
            "voices": [{"id": i, "name": n, "lang": lang}
                       for i, n, lang in SA_TTS_VOICES],
            "sdk_root": root,
            "sdk_installed": os.path.isdir(os.path.join(root, "lib"))}


def voice_tts_save(payload):
    engine = (payload.get("engine") or "").strip().lower()
    if engine and engine not in ("matcha", "speech_agent"):
        return 400, {"ok": False, "error": "engine 只能是 matcha 或 speech_agent"}
    conf = mbconfig.load()
    voice = conf.setdefault("voice", {})
    old_engine = (voice.get("tts_engine") or "matcha").strip().lower()
    if engine:
        voice["tts_engine"] = engine
    changed = bool(engine and engine != old_engine)
    name = (payload.get("voice") or "").strip()
    if name:
        if name not in SA_TTS_VOICE_IDS:
            return 400, {"ok": False, "error": "不支持的音色：%s" % name}
        if name != (voice.get("tts_voice") or ""):
            changed = True
        voice["tts_voice"] = name
    # 只有一套音色：不再接受英文音色，自动切语言固定关掉
    voice.pop("tts_voice_en", None)
    voice["tts_auto_lang"] = False
    for key, lo, hi in (("speed", 1, 100), ("pitch", 1, 100)):
        if key in payload:
            try:
                val = int(float(payload.get(key)))
            except (TypeError, ValueError):
                continue
            val = max(lo, min(hi, val))
            if val != voice.get("tts_" + key):
                changed = True
            voice["tts_" + key] = val
    mbconfig.save(conf)
    cur = (voice.get("tts_engine") or "matcha")
    label = "官方 xtts 引擎" if cur == "speech_agent" else "matcha"
    if engine and engine != old_engine:
        note = "音色引擎已改为「%s」，点上面的「保存并重启语音功能」才会生效" % label
    elif changed:
        note = "设置已保存（当前 %s），点上面的「保存并重启语音功能」才会生效" % label
    else:
        note = "已保存（当前 %s）" % label
    return 200, {"ok": True, "engine": cur,
                 "voice": voice.get("tts_voice") or "",
                 "note": note}


def voice_backend_get():
    conf = mbconfig.load()
    voice = conf.get("voice") or {}
    cloud = voice.get("cloud") or {}
    models = _voice_local_models(voice)
    cur = os.path.basename(str(voice.get("llm_model") or ""))
    try:
        history_turns = int(voice.get("history_turns", 3))
    except (TypeError, ValueError):
        history_turns = 3
    return {"ok": True,
            "backend": (voice.get("backend") or "local"),
            "cloud": {"base_url": cloud.get("base_url") or "",
                      "model": cloud.get("model") or "",
                      "timeout": cloud.get("timeout") or 60,
                      "max_tokens": int(cloud.get("max_tokens") or 1024),
                      "has_key": bool((cloud.get("api_key") or "").strip())},
            "system_prompt": voice.get("system_prompt") or "",
            "history_turns": history_turns,
            "greeting": voice.get("cute_words") or "",
            "continuous_wake_mode": bool(voice.get("continuous_wake_mode", False)),
            "local_model": ("config/" + cur) if cur else "",
            "models": models,
            "dir": os.path.join(mbconfig.ROOT, "config")}


def voice_backend_save(payload):
    backend = (payload.get("backend") or "").strip().lower()
    if backend and backend not in ("local", "cloud"):
        return 400, {"ok": False, "error": "backend 只能是 local 或 cloud"}
    conf = mbconfig.load()
    voice = conf.setdefault("voice", {})
    old_backend = (voice.get("backend") or "local")
    old_model = os.path.basename(str(voice.get("llm_model") or ""))
    if backend:
        voice["backend"] = backend
    switched_model = False
    greeting_changed = False
    wake_changed = False
    if "continuous_wake_mode" in payload:
        wake = payload["continuous_wake_mode"]
        if not isinstance(wake, bool):
            return 400, {"ok": False, "error": "唤醒词设置必须为布尔值"}
        wake_changed = wake != voice.get("continuous_wake_mode", False)
        voice["continuous_wake_mode"] = wake
    local_model = (payload.get("local_model") or "").strip()
    if local_model:
        name = os.path.basename(local_model)
        if name.startswith(VOICE_ASR_PREFIX) or not name.endswith(".gguf"):
            return 400, {"ok": False, "error": "这个文件不能当对话模型"}
        if not os.path.isfile(os.path.join(mbconfig.ROOT, "config", name)):
            return 400, {"ok": False, "error": "config/ 里没有这个模型文件"}
        voice["llm_model"] = "config/" + name
        switched_model = name != old_model
    if any(k in payload for k in ("base_url", "model", "api_key", "timeout", "max_tokens")):
        cloud = voice.setdefault("cloud", {})
        if "base_url" in payload:
            cloud["base_url"] = str(payload.get("base_url") or "").strip()
        if "model" in payload:
            cloud["model"] = str(payload.get("model") or "").strip()
        if "api_key" in payload:
            # 输入框留空 = 保持原来的 Key（页面上写的就是这个意思）；
            # 真要清掉得显式传 clear_key
            key = str(payload.get("api_key") or "").strip()
            if key:
                cloud["api_key"] = key
            elif payload.get("clear_key"):
                cloud["api_key"] = ""
        if payload.get("timeout"):
            try:
                cloud["timeout"] = max(5, min(300, int(float(payload["timeout"]))))
            except (TypeError, ValueError):
                pass
        if payload.get("max_tokens"):
            try:
                cloud["max_tokens"] = max(64, min(8192, int(float(payload["max_tokens"]))))
            except (TypeError, ValueError):
                pass
    if "system_prompt" in payload:
        voice["system_prompt"] = str(payload.get("system_prompt") or "").strip()[:600]
    if "greeting" in payload:
        # 开场白：启动后说的第一句；留空 = 不说话（本地节点和网页都不开口）
        old_greeting = str(voice.get("cute_words") or "")
        new_greeting = " ".join(str(payload.get("greeting") or "").split())[:200]
        greeting_changed = new_greeting != old_greeting
        voice["cute_words"] = new_greeting
    if "history_turns" in payload:
        try:
            voice["history_turns"] = max(0, min(10, int(float(payload["history_turns"]))))
        except (TypeError, ValueError):
            pass
    mbconfig.save(conf)

    cur = (voice.get("backend") or "local")
    if backend and backend != old_backend:
        note = ("已切换到云端大模型。本地/云端是两个不同的进程，"
                "点下面的「保存并重启语音功能」才会生效" if cur == "cloud"
                else "已切换到本地模型，点下面的「保存并重启语音功能」才会生效")
    elif switched_model:
        note = "本地模型已切换，点下面的「保存并重启语音功能」才会生效"
    elif wake_changed:
        note = "对话设定已保存，重启语音功能后生效"
    elif greeting_changed:
        note = "开场白已保存，重启语音功能后生效"
    else:
        note = "已保存（当前 %s）" % ("云端" if cur == "cloud" else "本地")
    return 200, {"ok": True, "backend": cur, "note": note}


def _cloud_chat(cloud, messages, max_tokens):
    """调 OpenAI 兼容接口（测试连接用，和语音节点里的逻辑一致）。"""
    base = (cloud.get("base_url") or "").strip().rstrip("/")
    if not base:
        raise RuntimeError("接口地址没填")
    model = (cloud.get("model") or "").strip()
    if not model:
        raise RuntimeError("模型名没填")
    url = base if base.endswith("/chat/completions") else base + "/chat/completions"
    payload = {"model": model, "messages": messages,
               "max_tokens": int(max_tokens or 1024), "temperature": 0.3, "stream": False}
    headers = {"Content-Type": "application/json", "User-Agent": "MagicBox/1.0"}
    key = (cloud.get("api_key") or "").strip()
    if key:
        headers["Authorization"] = "Bearer " + key
    req = urllib.request.Request(url, data=json.dumps(payload).encode("utf-8"),
                                 headers=headers, method="POST")
    timeout = float(cloud.get("timeout") or 60)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            data = json.loads(resp.read().decode("utf-8", "replace"))
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", "replace")[:200]
        raise RuntimeError("云端返回 HTTP %s：%s" % (exc.code, body))
    except urllib.error.URLError as exc:
        raise RuntimeError("连不上云端接口：%s" % exc.reason)
    except ValueError:
        raise RuntimeError("云端返回的不是 JSON，检查接口地址是不是 /v1 兼容接口")
    choices = data.get("choices") or []
    if not choices:
        raise RuntimeError("云端返回里没有 choices：%s" % str(data)[:200])
    choice = choices[0]
    msg = choice.get("message") or {}
    content = msg.get("content")
    if isinstance(content, list):
        content = "".join(p.get("text", "") for p in content if isinstance(p, dict))
    content = (content or "").strip()
    if not content and msg.get("reasoning_content"):
        return "连通（该模型是推理型，返回的是思考内容）"
    if not content:
        finish = choice.get("finish_reason") or "空"
        raise RuntimeError("云端返回空内容（finish_reason=%s），请检查模型或参数" % finish)
    return content


def voice_copy_vlm():
    """把视觉问答的云端配置（含 Key）抄到语音对话，省得重填一遍。"""
    conf = mbconfig.load()
    vlm_cloud = ((conf.get("vlm") or {}).get("cloud") or {})
    if not (vlm_cloud.get("base_url") or vlm_cloud.get("model")):
        return 400, {"ok": False, "error": "视觉问答那边还没配云端接口"}
    voice = conf.setdefault("voice", {})
    cloud = voice.setdefault("cloud", {})
    for key in ("base_url", "api_key", "model", "timeout", "max_tokens"):
        if key in vlm_cloud:
            cloud[key] = vlm_cloud[key]
    mbconfig.save(conf)
    return 200, {"ok": True,
                 "note": "已沿用视觉问答的接口 / 模型 / Key，点「保存并重启语音功能」后生效"}


def voice_cloud_test(payload):
    saved = ((mbconfig.load().get("voice") or {}).get("cloud") or {})
    cloud = payload.get("cloud")
    cloud = dict(cloud) if isinstance(cloud, dict) and cloud else dict(saved)
    # Key 留空 = 用已保存的那个（页面上写的就是这个意思）
    if not str(cloud.get("api_key") or "").strip():
        cloud["api_key"] = saved.get("api_key") or ""
    try:
        reply = _cloud_chat(cloud, [{"role": "user", "content": "只回复两个字：连通"}], 256)
        return 200, {"ok": True, "reply": reply}
    except Exception as exc:                  # noqa: BLE001
        return 200, {"ok": False, "error": str(exc)}


def cfg():
    return mbconfig.load()


def api_base():
    return "http://127.0.0.1:%d" % int(cfg()["controller"]["api_port"])


def run_cmd(argv, timeout=10):
    try:
        r = subprocess.run(argv, capture_output=True, text=True, timeout=timeout)
        return r.returncode, ((r.stdout or "") + (r.stderr or "")).strip()
    except subprocess.TimeoutExpired:
        return 124, "命令超时：%s" % " ".join(argv)
    except Exception as exc:
        return 1, str(exc)


def unit_state(unit):
    _code, out = run_cmd(["systemctl", "is-active", unit], timeout=3)
    return out or "unknown"


def journal_text(unit, lines, since=None):
    argv = ["journalctl", "-u", unit, "-n", str(lines),
            "--no-pager", "--output=short-iso"]
    if since:
        argv += ["--since", "@%d" % int(since)]
    code, out = run_cmd(argv, timeout=8)
    return out if code == 0 else "读取日志失败：%s" % out


# ---------------- 无线网络（WiFi 扫描 / 连接，走 NetworkManager） ----------------
# 板子上是 NetworkManager，直接用 nmcli：不额外引依赖，密码只在内存里过一遍，
# 不写 config.json、不进日志。
WIFI_LOCK = threading.Lock()


def _nmcli(args, timeout=15):
    """跑一条 nmcli，返回 (rc, stdout, stderr)。"""
    argv = ["nmcli"] + list(args)
    try:
        r = subprocess.run(argv, capture_output=True, text=True, timeout=timeout)
        return r.returncode, (r.stdout or ""), (r.stderr or "")
    except subprocess.TimeoutExpired:
        return 124, "", "nmcli 超时（%d 秒）" % timeout
    except FileNotFoundError:
        return 127, "", "这台机器上没有 nmcli（NetworkManager 未安装）"
    except Exception as exc:  # noqa: BLE001
        return 1, "", str(exc)


def wifi_iface():
    """第一块 wifi 设备（跳过 p2p-dev-*）。"""
    code, out, _err = _nmcli(["-t", "-f", "DEVICE,TYPE", "device"], timeout=8)
    if code == 0:
        for line in out.splitlines():
            parts = line.split(":")
            if len(parts) >= 2 and parts[1] == "wifi" and not parts[0].startswith("p2p-"):
                return parts[0]
    return "wlan0"


def _device_info(iface):
    """某个网卡的连接状态 / 连接名 / IP。"""
    code, out, err = _nmcli(["--mode", "multiline", "-f",
                             "GENERAL.STATE,GENERAL.CONNECTION,IP4.ADDRESS",
                             "device", "show", iface], timeout=8)
    info = {"iface": iface, "state": "unknown", "name": "", "ip": ""}
    if code != 0:
        info["error"] = err.strip()
        return info
    for line in out.splitlines():
        if ":" not in line:
            continue
        key, val = line.split(":", 1)
        key, val = key.strip(), val.strip()
        if key == "GENERAL.STATE":
            # "100 (connected)" → connected
            info["state"] = val.split("(")[-1].rstrip(")") if "(" in val else val
        elif key == "GENERAL.CONNECTION":
            info["name"] = "" if val in ("--", "") else val
        elif key.startswith("IP4.ADDRESS"):
            info["ip"] = val.split("/")[0]
    return info


def _signal_bars(signal):
    try:
        s = int(signal)
    except (TypeError, ValueError):
        return 0
    if s >= 75:
        return 4
    if s >= 50:
        return 3
    if s >= 25:
        return 2
    return 1


def wifi_status():
    wifi = _device_info(wifi_iface())
    eth = _device_info("eth0")
    return {"ok": True, "wifi": wifi, "eth": eth,
            "nmcli_ok": "error" not in wifi}


def wifi_scan(rescan=True):
    """扫一圈：SSID / 信号 / 加密 / 是否已连。"""
    with WIFI_LOCK:
        args = ["--mode", "multiline", "-f", "IN-USE,SSID,SIGNAL,SECURITY,FREQ,CHAN",
                "device", "wifi", "list"]
        if rescan:
            args += ["--rescan", "yes"]
        code, out, err = _nmcli(args, timeout=30)
    if code != 0:
        return {"ok": False, "error": (err or out).strip() or "扫描失败", "networks": []}
    seen, networks = set(), []
    cur = {}
    for line in out.splitlines():
        if ":" not in line:
            continue
        key, val = line.split(":", 1)
        # multiline 模式会补齐空格，值要先 strip
        cur[key.strip()] = val.strip()
        if key.strip() != "CHAN":
            continue
        ssid = cur.get("SSID", "")
        if not ssid:
            cur = {}
            continue  # 隐藏热点没名字，直接跳过
        if ssid in seen:
            cur = {}
            continue
        seen.add(ssid)
        try:
            sig = int(cur.get("SIGNAL", "0"))
        except ValueError:
            sig = 0
        freq = cur.get("FREQ", "")
        sec = cur.get("SECURITY", "").strip()
        if sec in ("--", "", "无"):
            sec = ""
        band = ""
        try:
            band = "5G" if int(freq.split()[0]) > 3000 else "2.4G"
        except (ValueError, IndexError):
            band = ""
        networks.append({
            "ssid": ssid,
            "signal": sig,
            "bars": _signal_bars(sig),
            "security": sec,
            "open": not bool(sec),
            "in_use": cur.get("IN-USE", "").strip() == "*",
            "band": band,
            "chan": cur.get("CHAN", ""),
        })
        cur = {}
    networks.sort(key=lambda n: (not n["in_use"], -n["signal"]))
    iface = wifi_iface()
    return {"ok": True, "iface": iface, "networks": networks,
            "current": _device_info(iface)}


def _wifi_fail_reason(msg):
    """把 nmcli 的英文报错翻成人话（它会往 stdout 打 "Error: ..."，退出码还是 0）。"""
    low = (msg or "").lower()
    if "secrets were required" in low or "no secrets" in low:
        return "密码不对"
    if "no network with ssid" in low:
        return "没找到这个热点：可能超出范围或刚被关掉"
    if "not authorized" in low:
        return "没有权限（nmcli 需要 root 或 polkit 授权）"
    if "no wifi device" in low:
        return "这台机器没有可用的无线网卡"
    if "timeout" in low or "timed out" in low:
        return "连接超时：信号太弱或热点拒绝"
    if "activation failed" in low:
        return "连接失败（热点拒绝，密码或加密方式不对）"
    return "连接失败"


# 连接/断开都要动网卡，浏览器（Firefox 等）在链路状态变化时会把「进行中的请求」
# 判成 NetworkError 直接取消，所以这里一律改成异步：接口立刻返回，
# 页面再用 /api/wifi/task 轮询结果。轮询请求很短，被打断也不影响。
WIFI_TASK = {"state": "idle", "action": "", "ssid": "", "note": "", "error": "",
             "detail": "", "ip": "", "ts": 0.0}
WIFI_TASK_LOCK = threading.Lock()


def _wifi_task_mark(**kw):
    with WIFI_TASK_LOCK:
        WIFI_TASK.update(kw)
        WIFI_TASK["ts"] = time.time()


def wifi_task_get():
    with WIFI_TASK_LOCK:
        task = dict(WIFI_TASK)
    task["ok"] = True
    task["age"] = round(time.time() - task.get("ts", time.time()), 1)
    return task


def _wifi_connect_blocking(ssid, password, hidden):
    """真正干活的那段（原来是 wifi_connect 的主体）。"""
    iface = wifi_iface()
    prev = _device_info(iface).get("name") or ""
    _code, profiles, _err = _nmcli(["-t", "-f", "NAME", "connection", "show"], timeout=8)
    had_profile = any(ssid == line.split(":")[0] for line in profiles.splitlines())

    args = ["device", "wifi", "connect", ssid, "ifname", iface]
    if password:
        args += ["password", password]
    if hidden:
        args += ["hidden", "yes"]
    with WIFI_LOCK:
        code, out, err = _nmcli(args, timeout=60)

    blob = ((out or "") + (err or "")).strip()
    # nmcli 的坑：激活失败时退出码也是 0，错误只打在 stdout 里
    failed = code != 0 or "error:" in blob.lower() or "failed" in blob.lower()
    info = {}
    if not failed:
        for _ in range(15):
            info = _device_info(iface)
            if info.get("state") == "connected" and info.get("ip") and \
                    (info.get("name") == ssid or info.get("name", "").startswith(ssid)):
                break
            time.sleep(1)
        if not info.get("ip"):
            failed = True
            blob = blob or "激活后没拿到 IP"

    if failed:
        # 失败时把原来的无线恢复回来（换热点会先断开当前无线，有线不受影响）
        if not had_profile:
            _nmcli(["connection", "delete", ssid], timeout=10)
        restored = ""
        if prev and prev != ssid:
            with WIFI_LOCK:
                rc2, _o2, _e2 = _nmcli(["connection", "up", prev], timeout=30)
            restored = "（已恢复原来的 WiFi：%s）" % prev if rc2 == 0 else \
                       "（原来那个 WiFi 也没能恢复，可以在列表里手动点一下）"
        return False, {"error": _wifi_fail_reason(blob) + restored, "detail": blob[:300]}

    return True, {"iface": iface, "ssid": info.get("name") or ssid,
                  "ip": info.get("ip", ""),
                  "note": "已连接到 %s（IP %s），可以拔掉网线试试" %
                          (ssid, info.get("ip", "-"))}


def _wifi_worker(action, fn, *args):
    try:
        ok, payload = fn(*args)
    except Exception as exc:  # noqa: BLE001
        ok, payload = False, {"error": "连接时出错了：%s" % exc}
    if ok:
        _wifi_task_mark(state="done", note=payload.get("note", ""),
                        ip=payload.get("ip", ""), error="", detail="")
    else:
        _wifi_task_mark(state="failed", error=payload.get("error", "连接失败"),
                        detail=payload.get("detail", ""), note="", ip="")


def wifi_connect(payload):
    """校验参数后立刻返回，真正的连接在后台线程里做。"""
    ssid = (payload.get("ssid") or "").strip()
    password = payload.get("password") or ""
    if not ssid:
        return 400, {"ok": False, "error": "缺少 SSID"}
    if len(ssid) > 32:
        return 400, {"ok": False, "error": "SSID 太长（最多 32 字节）"}
    if "\n" in ssid or "\r" in ssid:
        return 400, {"ok": False, "error": "SSID 含非法字符"}
    if password and not (8 <= len(password) <= 63):
        return 400, {"ok": False, "error": "WPA 密码长度应为 8~63 位"}
    with WIFI_TASK_LOCK:
        if WIFI_TASK.get("state") == "running":
            return 409, {"ok": False, "error": "上一次连接还没结束，等一下再点"}
    _wifi_task_mark(state="running", action="connect", ssid=ssid, note="", error="",
                    detail="", ip="")
    threading.Thread(target=_wifi_worker,
                     args=("connect", _wifi_connect_blocking, ssid, password,
                           bool(payload.get("hidden"))),
                     daemon=True).start()
    return 200, {"ok": True, "state": "running", "ssid": ssid}


def _wifi_disconnect_blocking():
    iface = wifi_iface()
    with WIFI_LOCK:
        code, out, err = _nmcli(["device", "disconnect", iface], timeout=20)
    if code != 0:
        return False, {"error": (err or out).strip() or "断开失败"}
    return True, {"iface": iface, "note": "已断开 %s（有线连接不受影响）" % iface}


def wifi_disconnect():
    with WIFI_TASK_LOCK:
        if WIFI_TASK.get("state") == "running":
            return 409, {"ok": False, "error": "上一次操作还没结束，等一下再点"}
    _wifi_task_mark(state="running", action="disconnect", ssid="", note="", error="",
                    detail="", ip="")
    threading.Thread(target=_wifi_worker,
                     args=("disconnect", _wifi_disconnect_blocking), daemon=True).start()
    return 200, {"ok": True, "state": "running"}


# ---------------- 系统监控（CPU / BPU / 内存） ----------------
STATS_LOCK = threading.Lock()
# BPU 占用：/sys 里的 ratio 是瞬时值，视觉编码器在视觉问答里只跑 1~2 秒，
# 而监控页 1.5 秒才取一次样，很容易正好错过。这里后台每 0.2 秒采一次，
# stats() 报「最近 1.5 秒内的峰值」，短促的占用也能在曲线上看到。
_BPU_RING = deque(maxlen=300)          # (time, ratio)
_BPU_LOCK = threading.Lock()
_BPU_THREAD = None
_BPU_PATH = "/sys/devices/system/bpu/bpu0/ratio"


def _bpu_sampler():
    while True:
        try:
            with open(_BPU_PATH) as f:
                val = int(f.read().strip())
            with _BPU_LOCK:
                _BPU_RING.append((time.time(), val))
        except (OSError, ValueError):
            pass
        time.sleep(0.2)


def _bpu_start():
    global _BPU_THREAD
    if _BPU_THREAD is None:
        _BPU_THREAD = threading.Thread(target=_bpu_sampler, daemon=True)
        _BPU_THREAD.start()


def _bpu_peak(window=1.5):
    now = time.time()
    with _BPU_LOCK:
        vals = [v for t, v in _BPU_RING if now - t <= window]
    return max(vals) if vals else None


# 监控页的历史曲线由服务端后台记录：切到别的标签、甚至关掉浏览器也一直在采，
# 回来时把这段时间的曲线补上。（以前历史只是前端数组，一离开就清零。）
# 只要最近 1 分钟：曲线就是 60 秒窗口，攒多了没用还占内存。
_MON_HIST = deque(maxlen=90)           # ~90 秒 @ 1 秒（多留半分钟给窗口滚动用）
_MON_LOCK = threading.Lock()
_MON_INTERVAL = 1.0
_MON_THREAD = None


def _mon_sampler():
    prev = _cpu_times()
    while True:
        time.sleep(_MON_INTERVAL)
        try:
            cur = _cpu_times()
            rec = {
                "t": round(time.time(), 1),
                # 用单调时钟记录采样时刻，接口下发相对 age，避免浏览器与板端
                # 系统时间不一致（或校时跳变）时把历史点全部筛掉。
                "mono": time.monotonic(),
                "cpu": _pct(prev[0], cur[0]),
                "bpu": _bpu_peak(_MON_INTERVAL + 0.3),
                "mem": _meminfo()["percent"],
            }
            prev = cur
            with _MON_LOCK:
                _MON_HIST.append(rec)
        except Exception:                  # noqa: BLE001 采不到就跳过，线程别死
            pass


def _mon_start():
    global _MON_THREAD
    if _MON_THREAD is None:
        _MON_THREAD = threading.Thread(target=_mon_sampler, daemon=True)
        _MON_THREAD.start()


def mon_history(limit=90):
    """最近 limit 个采样点（旧的在前），够页面把离开时的曲线补齐。"""
    try:
        limit = max(1, min(int(limit), _MON_HIST.maxlen))
    except (TypeError, ValueError):
        limit = 90
    now_mono = time.monotonic()
    with _MON_LOCK:
        raw = list(_MON_HIST)[-limit:]
    pts = []
    for rec in raw:
        point = dict(rec)
        sampled_mono = point.pop("mono", now_mono)
        point["age"] = round(max(0.0, now_mono - sampled_mono), 3)
        pts.append(point)
    return {"ok": True, "interval": _MON_INTERVAL, "points": pts,
            "span": round(pts[-1]["t"] - pts[0]["t"], 1) if len(pts) > 1 else 0}


_STATS_CACHE = {"t": 0.0, "data": None}
_CPU_PREV = {"t": 0.0, "all": None, "per": None}
_STATS_TTL = 1.0          # 秒；多个页面同时看时复用同一次采集
_SOM_TTL = 1.0


def _cpu_times():
    """读 /proc/stat，返回 (总占用时间, 总时间, 每核[(busy,total)])，单位 jiffies。"""
    per = []
    total_busy = total_all = 0
    with open("/proc/stat") as fp:
        for line in fp:
            if not line.startswith("cpu"):
                continue
            parts = line.split()
            if parts[0] == "cpu":
                continue
            vals = [int(v) for v in parts[1:]]
            idle = vals[3] + (vals[4] if len(vals) > 4 else 0)      # idle + iowait
            busy = sum(vals) - idle
            per.append((busy, sum(vals)))
            total_busy += busy
            total_all += sum(vals)
    return (total_busy, total_all), per


def _pct(prev, cur):
    dt = cur[1] - prev[1]
    if dt <= 0:
        return 0.0
    return round(100.0 * (cur[0] - prev[0]) / dt, 1)


def _meminfo():
    info = {}
    with open("/proc/meminfo") as fp:
        for line in fp:
            k, _, v = line.partition(":")
            info[k] = int(v.split()[0]) if v.strip() else 0
    total = info.get("MemTotal", 0)
    avail = info.get("MemAvailable", info.get("MemFree", 0))
    used = total - avail
    return {
        "total_kb": total,
        "used_kb": used,
        "avail_kb": avail,
        "cached_kb": info.get("Cached", 0),
        "buffers_kb": info.get("Buffers", 0),
        "swap_total_kb": info.get("SwapTotal", 0),
        "swap_used_kb": info.get("SwapTotal", 0) - info.get("SwapFree", 0),
        "percent": round(100.0 * used / total, 1) if total else 0.0,
    }


def _somstatus():
    """hrut_somstatus：BPU 占用率 + 各路温度 + 频率。失败时返回空 dict。"""
    code, out = run_cmd(["hrut_somstatus"], timeout=3)
    if code != 0:
        return {}
    res = {"bpu_ratio": None, "temps": {}, "cpu_freq": [], "bpu_freq": None,
           "bpu_freq_max": None, "ddr_freq": None}
    section = ""
    for raw in out.splitlines():
        line = raw.strip()
        low = line.lower()
        if low.startswith("temperature"):
            section = "temp"
            continue
        if low.startswith("cpu frequency"):
            section = "cpufreq"
            continue
        if low.startswith("bpu status"):
            section = "bpu"
            continue
        if low.startswith("ddr frequency"):
            section = "ddr"
            continue
        if not line or line.startswith("====") or line.startswith("min("):
            continue
        if section == "temp" and ":" in line:
            name, val = line.split(":", 1)
            try:
                res["temps"][name.strip().lower()] = float(val.strip().split()[0])
            except (ValueError, IndexError):
                pass
        elif section == "cpufreq" and line.startswith("cpu"):
            parts = line.split()
            if len(parts) >= 4:
                try:
                    res["cpu_freq"].append(int(parts[2]))
                except ValueError:
                    pass
        elif section == "bpu" and line.startswith("bpu"):
            parts = line.split()
            if len(parts) >= 5:
                try:
                    res["bpu_freq"] = int(parts[2])
                    res["bpu_freq_max"] = int(parts[3])
                    res["bpu_ratio"] = int(parts[4])
                except ValueError:
                    pass
        elif section == "ddr" and line.startswith("ddr"):
            parts = line.split()
            if len(parts) >= 3:
                try:
                    res["ddr_freq"] = int(parts[2])
                except ValueError:
                    pass
    return res


def _read_first(path, cast=str, default=None):
    try:
        with open(path) as fp:
            return cast(fp.read().strip())
    except Exception:
        return default


def stats():
    """CPU / BPU / 内存 / 温度 快照（带 1 秒缓存，多处轮询也不会打爆板子）。"""
    now = time.time()
    with STATS_LOCK:
        cached = _STATS_CACHE
        if cached["data"] is not None and now - cached["t"] < _STATS_TTL:
            data = dict(cached["data"])
            data["age"] = round(now - cached["t"], 2)
            return data

        (busy, total), per = _cpu_times()
        prev = _CPU_PREV
        if prev["all"] is None:
            cpu_pct, cores = 0.0, [0.0 for _ in per]
        else:
            dt = total - prev["all"][1]
            cpu_pct = _pct(prev["all"], (busy, total)) if dt > 0 else 0.0
            cores = [_pct(p, c) for p, c in zip(prev["per"], per)]
        prev.update({"t": now, "all": (busy, total), "per": per})

        som = _somstatus()
        load = _read_first("/proc/loadavg", default="")
        try:
            up = float((_read_first("/proc/uptime", default="0") or "0").split()[0])
        except (ValueError, IndexError):
            up = 0.0
        data = {
            "t": round(now, 2),
            "cpu": {
                "percent": cpu_pct,
                "cores": cores,
                "count": len(per),
                "freq": som.get("cpu_freq") or [],
                "load": [float(x) for x in load.split()[:3]] if load else [],
                "uptime": int(up),
            },
            "bpu": {
                "percent": (_bpu_peak() if _bpu_peak() is not None else som.get("bpu_ratio")),
                "freq": som.get("bpu_freq"),
                "freq_max": som.get("bpu_freq_max"),
            },
            "mem": _meminfo(),
            "temp": som.get("temps") or {},
        }
        _STATS_CACHE["t"] = now
        _STATS_CACHE["data"] = data
        return data


def upstream(method, path, payload=None, ctype=None, timeout=8):
    """转发到控制器的本地接口（127.0.0.1:<api_port>），返回 (code, body)。"""
    data = None
    headers = {}
    if payload is not None:
        data = payload.encode("utf-8") if isinstance(payload, str) else payload
        if ctype:
            headers["Content-Type"] = ctype
    req = urllib.request.Request(api_base() + path, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status, resp.read()
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read()
    except Exception as exc:
        return 502, json.dumps({"ok": False, "error": "控制器接口不可用：%s" % exc},
                               ensure_ascii=False).encode("utf-8")


# ---------------- 卡片上显示的「当前模型」 ----------------
_VLM_RUN = {"t": 0.0, "path": ""}


def _vlm_running_path():
    """/api/state 里带出视觉问答卡片实际加载的模型文件（缓存 3 秒）。"""
    now = time.time()
    if now - _VLM_RUN["t"] < 3.0:
        return _VLM_RUN["path"]
    path = ""
    try:
        with urllib.request.urlopen("http://127.0.0.1:8092/state", timeout=0.8) as resp:
            path = (json.loads(resp.read()) or {}).get("gguf") or ""
    except Exception:
        path = ""
    _VLM_RUN.update(t=now, path=path)
    return path


def _decorate_state(raw):
    """给 /api/state 的 vlm 卡片补上 model/model_id，前端直接显示在卡片上。"""
    try:
        data = json.loads(raw)
    except Exception:
        return raw
    conf = mbconfig.load()
    sel = vlmm.get((conf.get("vlm") or {}).get("model") or "") or vlmm.get(vlmm.DEFAULT_ID)
    running = _vlm_running_path()
    shown, live = sel, False
    if running:
        base = os.path.basename(running)
        for cand in vlmm.MODELS:
            if any(os.path.basename(p) == base for p in vlmm.local_paths(cand)):
                shown, live = cand, True
                break
    vlm_cfg = conf.get("vlm") or {}
    if (vlm_cfg.get("backend") or "local") == "cloud":
        cloud = vlm_cfg.get("cloud") or {}
        shown = {"id": "cloud", "name": "云端 · " + (cloud.get("model") or "未配置模型")}
        live = False
        sel = None            # 云端不看本地模型的一致性
    for mode in (data.get("modes") or []):
        if mode.get("name") != "vlm":
            continue
        if shown:
            mode["model"] = shown["name"]
            mode["model_id"] = shown["id"]
            # 配置里选的、和卡片上真正加载的不一致时（换完没重开卡片）标出来
            mode["model_pending"] = bool(live and sel and sel["id"] != shown["id"])

    # 语音对话：卡片上标一下现在走本地模型还是云端
    voice_cfg = conf.get("voice") or {}
    voice_backend = (voice_cfg.get("backend") or "local")
    if voice_backend == "cloud":
        voice_name = "云端 · " + ((voice_cfg.get("cloud") or {}).get("model") or "未配置模型")
    else:
        name = os.path.basename(str(voice_cfg.get("llm_model") or ""))
        voice_name = "本地 · " + (name[:-5] if name.endswith(".gguf") else (name or "未配置模型"))
    for mode in (data.get("modes") or []):
        if mode.get("name") == "voice":
            mode["model"] = voice_name
            mode["model_id"] = voice_backend
    return json.dumps(data, ensure_ascii=False).encode("utf-8")


# ---------------- 设备诊断（每张功能卡片一份） ----------------
# 双目模组：两颗 SC132GS + 一颗模组 EEPROM（读到 "UNION" 标识）。
# 通道号是实测出来的：mipi_channel:=0 只有 i2c-6/0x32 出图，:=2 只有 i2c-4/0x30 出图。
CAM_CHANNELS = (
    # key, 显示名, 总线, 7位地址, 说明
    ("cam1", "目 1", 4, 0x30, "i2c-4 / 0x30 · mipi 通道 2"),
    ("cam2", "目 2", 6, 0x32, "i2c-6 / 0x32 · mipi 通道 0（单目功能用这颗）"),
)
CAM_EEPROM = ("eeprom", "EEPROM", 6, 0x50, "i2c-6 / 0x50（模组信息）")

# 每个功能占哪些相机：双目两颗都要，单目卡只用通道 0 那颗
MODE_CAMERAS = {
    "stereo": ("cam1", "cam2", "eeprom"),
    "gesture": ("cam2",),
    "yolo": ("cam2",),
    "vlm": ("cam2",),
    "game": ("cam2",),
    "voice": (),
}
MODE_LABELS = {
    "stereo": "双目深度",
    "gesture": "手势控制",
    "voice": "语音对话",
    "yolo": "YOLO26s 检测",
    "game": "手势游戏",
    "vlm": "视觉问答",
}
# 各功能的网页端口（功能没启动时不开，属正常）
MODE_PORTS = {
    "voice": (("语音对话页", 8081),),
    "vlm": (("对话页", 8092),),
    "game": (("游戏页", 8088), ("游戏 websocket", 8765)),
}

ROOT = os.path.dirname(os.path.dirname(HERE))          # /userdata/magicbox
WS_INSTALL = os.path.join(ROOT, "app", "ros_ws", "install")
TROS = "/opt/tros/humble"


def _i2c_read(bus, addr, reg, n, timeout=1.5):
    """读传感器寄存器：i2ctransfer -f 允许对已绑定的地址强读。"""
    cmd = ["i2ctransfer", "-y", "-f", str(bus), "w2@0x%02x" % addr,
           "0x%02x" % ((reg >> 8) & 0xFF), "0x%02x" % (reg & 0xFF), "r%d" % n]
    try:
        out = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        return None, "读取超时（总线被占或不响应）"
    except FileNotFoundError:
        return None, "没有 i2ctransfer（缺 i2c-tools）"
    except Exception as exc:  # noqa: BLE001
        return None, str(exc)
    if out.returncode != 0:
        msg = (out.stderr or out.stdout or "").strip().splitlines()
        raw = msg[-1] if msg else "i2ctransfer 失败"
        low = raw.lower()
        if "remote i/o error" in low or "connection refused" in low:
            return None, "没有应答（地址不应答）：排线/供电/模组问题"
        if "no such file" in low:
            return None, "总线上找不到这个地址（或该 I2C 总线不存在）"
        if "busy" in low:
            return None, "I2C 总线忙（相机正在初始化），稍后重试"
        return None, raw
    try:
        return bytes(int(x, 16) for x in out.stdout.split()), ""
    except ValueError:
        return None, "返回数据解析失败"


def _item(name, level, detail, **extra):
    """level: ok / bad / idle（idle = 这项现在没跑，不算错）。"""
    d = {"name": name, "ok": level == "ok", "level": level, "detail": detail}
    d.update(extra)
    return d


def _file_item(name, path, hint="", min_kb=0):
    path = path or ""
    try:
        size = os.path.getsize(path)
    except OSError:
        return _item(name, "bad", "文件不存在", path=path,
                     hint=hint or "路径：%s" % path)
    if size < max(1, min_kb * 1024):
        return _item(name, "bad", "文件是空的" if size <= 1 else
                     ("文件太小（%d 字节）" % size), path=path, hint=hint)
    if size < 1024:
        return _item(name, "ok", "%d 字节" % size, path=path)
    mb = size / 1048576.0
    return _item(name, "ok", ("%.0f MB" % mb) if mb >= 1 else ("%d KB" % (size // 1024)),
                 path=path)


def _dir_item(name, path, hint=""):
    path = path or ""
    if not os.path.isdir(path):
        return _item(name, "bad", "目录不存在", path=path,
                     hint=hint or "路径：%s" % path)
    return _item(name, "ok", "已就位", path=path)


def _tcp_ok(port, timeout=0.4):
    import socket
    try:
        with socket.create_connection(("127.0.0.1", int(port)), timeout=timeout):
            return True
    except Exception:  # noqa: BLE001
        return False


def _port_item(name, port, running):
    if _tcp_ok(port):
        return _item(name, "ok", "端口 %d 在监听" % port)
    return _item(name, "bad" if running else "idle", "端口 %d 没起来" % port,
                 hint="" if running else "功能没启动时端口不开，属正常")


def _hbm_item(name, *pkgs):
    for pkg in pkgs:
        for base in ("lib", "share"):
            d = os.path.join(TROS, base, pkg, "config")
            if not os.path.isdir(d):
                continue
            files = sorted(f for f in os.listdir(d) if f.endswith(".hbm"))
            if files:
                return _item(name, "ok", "%s（%s）" % (files[0], pkg),
                             path=os.path.join(d, files[0]))
    return _item(name, "bad", "找不到模型文件",
                 hint="查 %s 里 %s 这几个包是否装好" % (TROS, "/".join(pkgs)))


def _audio_item(kind):
    import glob as _glob
    if kind == "capture":
        name, pat = "麦克风（采集）", "/dev/snd/pcmC*D*c"
    else:
        name, pat = "扬声器（播放）", "/dev/snd/pcmC*D*p"
    devs = sorted(_glob.glob(pat))
    if not devs:
        return _item(name, "bad", "没有声卡设备",
                     hint="查 voicehat / 音频排线是否插好（/proc/asound/cards）")
    return _item(name, "ok", os.path.basename(devs[0]) + " 可用")


def _cloud_item(name, cloud):
    cloud = cloud or {}
    url = (cloud.get("base_url") or "").strip()
    model = (cloud.get("model") or "").strip()
    if not url:
        return _item(name, "bad", "没填接口地址",
                     hint="配置 → 功能配置 → 识别方式里填 OpenAI 兼容接口")
    if not model:
        return _item(name, "bad", "没填模型名", hint="接口地址：%s" % url)
    key = "已填 API Key" if cloud.get("api_key") else "无需 Key"
    return _item(name, "ok", "%s · %s · %s" % (url, model, key))


def _cam_item(key, running):
    entry = CAM_EEPROM if key == "eeprom" else next(c for c in CAM_CHANNELS if c[0] == key)
    _k, name, bus, addr, where = entry
    if key == "eeprom":
        data, err = _i2c_read(bus, addr, 0x0000, 8)
        if data is None:
            return _item(name, "bad", err or "没有回应", where=where,
                         hint="模组信息/标定读不到：双目仍能出图，但畸变校正可能回退默认值")
        text = "".join(chr(b) if 32 <= b < 127 else "." for b in data[:6]).rstrip(".")
        ok = (text == "UNION")
        return _item(name, "ok" if ok else "bad", "模组标识 " + (text or "（空）"),
                     where=where, hint="" if ok else "读到的不是预期标识 UNION，可能换了模组")
    data, err = _i2c_read(bus, addr, 0x3107, 2)
    if data is None:
        return _item(name, "bad", err or "没有回应", where=where,
                     hint="查 FPC 排线是否插到底、接口方向、模组供电")
    chip = "0x%02x%02x" % (data[0], data[1]) if len(data) >= 2 else ""
    detail = "芯片 ID " + chip + (" · 正在出图" if running else "")
    return _item(name, "ok", detail, where=where, streaming=running)


def _active_camera_mode():
    """问控制器：现在有没有用相机的功能在跑（返回 模式名, 显示名）。

    相机进程退出时 sensor 不会回到待机（0x0100 一直是 1），所以能不能靠
    寄存器判断“在出图”，只能看控制器状态。
    """
    code, body = upstream("GET", "/api/state", timeout=2)
    if code != 200:
        return None, ""
    try:
        st = json.loads(body)
    except Exception:  # noqa: BLE001
        return None, ""
    for m in st.get("modes") or []:
        name = m.get("name")
        if name in MODE_CAMERAS and m.get("status") == "ready":
            return name, m.get("label") or name
    return None, ""


def mode_diag(mode):
    """按功能给出设备检查清单。"""
    mode = (mode or "").strip()
    if mode not in MODE_CAMERAS:
        return {"ok": False, "error": "未知功能：%s" % (mode or "（空）")}
    active, active_label = _active_camera_mode()
    running = (active == mode)
    items = [_cam_item(k, running) for k in MODE_CAMERAS[mode]]
    vcfg = cfg()

    if mode == "stereo":
        items.append(_file_item(
            "双目标定文件",
            os.path.join(WS_INSTALL, "mipi_cam/lib/mipi_cam/config/SC132gs_dual_calibration.yaml")))
        items.append(_file_item(
            "启动脚本", os.path.join(ROOT, "app/ros_ws/src/magicbox/hobot_stereonet/script/run_stereo.sh")))
        items.append(_file_item(
            "深度模型 v2.4_int8",
            os.path.join(WS_INSTALL,
                         "hobot_stereonet/share/hobot_stereonet/config/"
                         "dstereo_s100_320_640_352_v2.4.hbm")))
        items.append(_item("合成分辨率", "ok", "640×352 @30fps · 最大视差 80"))

    elif mode in ("gesture", "game"):
        if mode == "gesture":
            items.append(_file_item("启动文件", os.path.join(
                WS_INSTALL, "gesture_interaction/share/gesture_interaction/launch/"
                            "gesture_interaction.launch.py")))
        else:
            items.append(_file_item("启动文件", os.path.join(
                WS_INSTALL, "gesture_game_web/share/gesture_game_web/launch/"
                            "gesture_game.launch.py")))
        items.append(_hbm_item("人体关键点模型", "mono2d_body_detection"))
        items.append(_hbm_item("手部关键点模型", "hand_lmk_detection"))
        items.append(_hbm_item("手势分类模型", "hand_gesture_detection"))

    elif mode == "yolo":
        wc = mbconfig.abspath(vcfg["yolo"]["workconfig"])
        items.append(_file_item("推理配置", wc))
        conf = {}
        try:
            with open(wc, encoding="utf-8") as fp:
                conf = json.load(fp)
        except Exception as exc:  # noqa: BLE001
            items.append(_item("配置内容", "bad", "解析失败：%s" % exc))
        if isinstance(conf, dict) and conf:
            items.append(_file_item("检测模型", conf.get("model_file") or "", min_kb=512))
            cls = conf.get("cls_names_list") or ""
            if cls:
                path = cls if os.path.isabs(cls) else os.path.join(ROOT, cls)
                items.append(_file_item("类别标签", path))
            items.append(_item("输入尺寸", "ok", "%d×%d · 阈值 %.2f" % (
                int(vcfg["yolo"]["width"]), int(vcfg["yolo"]["height"]),
                float(conf.get("score_threshold") or 0))))

    elif mode == "vlm":
        items.append(_file_item("启动文件", os.path.join(
            WS_INSTALL, "magicbox_vlm/share/magicbox_vlm/launch/magicbox_vlm.launch.py")))
        model = vlmm.get(vcfg["vlm"].get("model") or "") or vlmm.get(vlmm.DEFAULT_ID)
        vit, gguf = vlmm.local_paths(model)
        items.append(_file_item("视觉编码模型", vit, min_kb=512))
        items.append(_file_item("语言模型", gguf, min_kb=512))
        reason = vlmm.unavailable_reason(model)
        if reason:
            items.append(_item("BPU/ION 内存", "bad", reason))
        else:
            items.append(_item("BPU/ION 内存", "ok", "ION 共 %d MB，装得下" % vlmm.ion_total_mb()))
        if (vcfg["vlm"].get("backend") or "local") == "cloud":
            items.append(_cloud_item("云端大模型", vcfg["vlm"].get("cloud")))
        else:
            items.append(_item("识别方式", "ok", "本地模型 · %s" % model["name"]))

    elif mode == "voice":
        v = vcfg["voice"]
        items.append(_audio_item("capture"))
        items.append(_audio_item("playback"))
        if (v.get("asr_engine") or "sense_voice") == "speech_agent":
            items.append(_dir_item("识别引擎（官方）", os.path.join(TROS, "lib/speech_agent_asr"),
                                   hint="官方支持包没装的话把识别改成 sense-voice"))
        else:
            items.append(_file_item("识别模型（sense-voice）",
                                    mbconfig.abspath(v.get("asr_model") or ""), min_kb=512))
        if (v.get("tts_engine") or "matcha") == "speech_agent":
            items.append(_dir_item("合成引擎（官方）", os.path.join(TROS, "lib/speech_agent_tts"),
                                   hint="官方支持包没装的话把音色改成 matcha"))
        else:
            items.append(_dir_item("合成模型（matcha）",
                                   mbconfig.abspath(v.get("tts_config") or "")))
        items.append(_dir_item("唤醒词模型", mbconfig.abspath(v.get("kws_config") or "")))
        if (v.get("backend") or "local") == "cloud":
            items.append(_cloud_item("云端大模型", v.get("cloud")))
        else:
            items.append(_file_item("本地大模型", mbconfig.abspath(v.get("llm_model") or ""),
                                    min_kb=512))

    for pname, port in MODE_PORTS.get(mode, ()):
        items.append(_port_item(pname, port, running))

    bad = [i for i in items if i["level"] == "bad"]
    return {"ok": True, "mode": mode, "label": MODE_LABELS[mode], "ts": time.strftime("%H:%M:%S"),
            "running": running, "active": active, "active_label": active_label,
            "bad": len(bad), "items": items}


def camera_diag():
    """兼容老接口：双目卡片的三件套。"""
    return mode_diag("stereo")


class Handler(BaseHTTPRequestHandler):
    server_version = "MagicBoxWeb/1.0"

    def log_message(self, fmt, *args):
        log.info("%s %s", self.address_string(), fmt % args)

    # ---------------- 基础 ----------------
    def _send(self, code, data, ctype="application/json; charset=utf-8"):
        if isinstance(data, str):
            data = data.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        try:
            self.wfile.write(data)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def _json(self, code, obj):
        self._send(code, json.dumps(obj, ensure_ascii=False))

    def _body(self):
        length = int(self.headers.get("Content-Length") or 0)
        return self.rfile.read(length).decode("utf-8", "replace") if length else ""

    def _static(self, rel):
        base = os.path.realpath(STATIC)
        path = os.path.realpath(os.path.join(base, rel.lstrip("/")))
        if path != base and not path.startswith(base + os.sep):
            return self._send(404, "not found", "text/plain; charset=utf-8")
        if not os.path.isfile(path):
            return self._send(404, "not found", "text/plain; charset=utf-8")
        ctype = mimetypes.guess_type(path)[0] or "application/octet-stream"
        if ctype.startswith("text/") or ctype in ("application/javascript", "application/json"):
            ctype += "; charset=utf-8"
        with open(path, "rb") as fp:
            self._send(200, fp.read(), ctype)


    # ---------------- GET ----------------
    def do_GET(self):
        parsed = urlparse(self.path)
        path = parsed.path
        if path in ("/", "/index.html"):
            return self._static("index.html")
        if path.startswith("/static/"):
            return self._static(path[len("/static/"):])
        if path == "/api/state":
            code, body = upstream("GET", "/api/state")
            if code == 200:
                body = _decorate_state(body)
            return self._send(code, body)
        if path == "/api/bindings":
            code, body = upstream("GET", "/api/bindings")
            return self._send(code, body)
        if path == "/api/config":
            return self._json(200, mbconfig.public())
        if path == "/api/stats":
            try:
                return self._json(200, stats())
            except Exception as exc:
                return self._json(500, {"ok": False, "error": str(exc)})
        if path == "/api/stats/history":
            try:
                limit = (parse_qs(parsed.query).get("limit") or ["90"])[0]
                return self._json(200, mon_history(limit))
            except Exception as exc:
                return self._json(500, {"ok": False, "error": str(exc)})
        if path == "/api/vlm/prefs":
            return self._json(200, vlm_prefs_get())
        if path == "/api/vlm/backend":
            return self._json(200, vlm_backend_get())
        if path == "/api/vlm/models":
            return self._json(200, vlm_state())
        if path == "/api/voice/backend":
            return self._json(200, voice_backend_get())
        if path == "/api/voice/license-files":
            return self._json(200, voice_license_files())
        if path == "/api/voice/tts":
            return self._json(200, voice_tts_get())
        if path == "/api/voice/asr":
            return self._json(200, voice_asr_get())
        if path == "/api/voice/end_silence":
            return self._json(200, voice_end_silence_get())
        if path == "/api/wifi/status":
            return self._json(200, wifi_status())
        if path == "/api/wifi/task":
            return self._json(200, wifi_task_get())
        if path == "/api/wifi/scan":
            qs = parse_qs(parsed.query)
            return self._json(200, wifi_scan(rescan=(qs.get("rescan") or ["1"])[0] != "0"))
        if path == "/api/mode/diag":
            qs = parse_qs(parsed.query)
            try:
                return self._json(200, mode_diag((qs.get("mode") or [""])[0]))
            except Exception as exc:  # noqa: BLE001
                return self._json(500, {"ok": False, "error": str(exc)})
        if path == "/api/camera/diag":
            try:
                return self._json(200, camera_diag())
            except Exception as exc:  # noqa: BLE001
                return self._json(500, {"ok": False, "error": str(exc)})
        if path == "/api/services":
            return self._json(200, {k: unit_state(v) for k, v in UNITS.items()})
        if path == "/api/logs":
            qs = parse_qs(parsed.query)
            key = (qs.get("unit") or ["controller"])[0]
            unit = UNITS.get(key, key)
            try:
                lines = max(20, min(3000, int((qs.get("lines") or ["200"])[0])))
            except ValueError:
                lines = 200
            since = log_mark(unit)
            return self._json(200, {"ok": True, "unit": unit, "since": since,
                                    "text": journal_text(unit, lines, since)})
        return self._send(404, "not found", "text/plain; charset=utf-8")

    # ---------------- POST ----------------
    def do_POST(self):
        parsed = urlparse(self.path)
        path = parsed.path
        raw = self._body()
        if path == "/api/mode":
            form = parse_qs(raw or "")
            mode = (form.get("mode") or [""])[0].strip()
            if not mode:
                return self._json(400, {"ok": False, "error": "缺少 mode 参数"})
            code, body = upstream("POST", "/api/mode",
                                  raw or ("mode=" + mode),
                                  self.headers.get("Content-Type")
                                  or "application/x-www-form-urlencoded")
            return self._send(code, body)
        if path == "/api/bindings":
            code, body = upstream("POST", "/api/bindings", raw or "{}",
                                  "application/json; charset=utf-8")
            return self._send(code, body)
        if path == "/api/config":
            try:
                payload = json.loads(raw or "{}")
                values = payload.get("values") or {}
                saved = mbconfig.apply_patch(mbconfig.load(), values)
            except Exception as exc:
                return self._json(400, {"ok": False, "error": str(exc)})
            return self._json(200, {"ok": True, "values": saved,
                                    "note": "已保存到 config.json，重启对应服务后生效"})
        if path.startswith("/api/vlm/"):
            try:
                payload = json.loads(raw or "{}")
            except Exception:
                payload = {"id": (parse_qs(raw or "").get("id") or [""])[0]}
            mid = (payload.get("id") or "").strip()
            action = path.rsplit("/", 1)[-1]
            if action == "backend":
                code, body = vlm_backend_save(payload)
            elif action == "prefs":
                code, body = vlm_prefs_save(payload)
            elif action == "cloud-test":
                code, body = vlm_cloud_test(payload)
            elif action == "download":
                code, body = vlm_download(mid)
            elif action == "delete":
                code, body = vlm_delete(mid)
            elif action == "select":
                code, body = vlm_select(mid)
            else:
                return self._json(404, {"ok": False, "error": "not found"})
            return self._json(code, body)
        if path.startswith("/api/voice/"):
            try:
                payload = json.loads(raw or "{}")
            except Exception:
                payload = {}
            action = path.rsplit("/", 1)[-1]
            if action == "backend":
                code, body = voice_backend_save(payload)
            elif action == "tts":
                code, body = voice_tts_save(payload)
            elif action == "asr":
                code, body = voice_asr_save(payload)
            elif action == "cloud-test":
                code, body = voice_cloud_test(payload)
            elif action == "end_silence":
                code, body = voice_end_silence_save(payload)
            else:
                return self._json(404, {"ok": False, "error": "not found"})
            return self._json(code, body)
        if path == "/api/wifi/connect":
            try:
                payload = json.loads(raw or "{}")
            except Exception:
                return self._json(400, {"ok": False, "error": "请求体不是 JSON"})
            try:
                code, body = wifi_connect(payload)
            except Exception as exc:  # noqa: BLE001
                code, body = 500, {"ok": False, "error": str(exc)}
            return self._json(code, body)
        if path == "/api/wifi/disconnect":
            code, body = wifi_disconnect()
            return self._json(code, body)
        if path == "/api/logs/clear":
            qs = parse_qs(urlparse(self.path).query)
            payload = {}
            if raw:
                try:
                    payload = json.loads(raw) or {}
                except Exception:
                    payload = {}
            key = payload.get("unit") or (qs.get("unit") or ["controller"])[0]
            name = UNITS.get(key, key)
            if name not in UNITS.values():
                return self._json(400, {"ok": False, "error": "未知单元"})
            reset = bool(payload.get("reset")) or (qs.get("reset") or ["0"])[0] in ("1", "true")
            since = set_log_mark(name, reset=reset)
            log.info("日志标记 %s -> %s", name, "全部" if reset else time.strftime(
                "%H:%M:%S", time.localtime(since)))
            return self._json(200, {"ok": True, "unit": name, "since": since})
        if path == "/api/action":
            try:
                payload = json.loads(raw or "{}")
            except Exception:
                return self._json(400, {"ok": False, "error": "请求体需要 JSON"})
            name, action = payload.get("name"), payload.get("action")
            unit = UNITS.get(name)
            if unit is None or action not in ACTIONS:
                return self._json(400, {"ok": False, "error": "非法操作"})
            if unit == UNITS["web"] and action in ("stop", "restart"):
                # 自重启：先回包再执行，否则浏览器收不到响应
                self._json(200, {"ok": True, "note": "网页服务即将重启，几秒后自动重连"})
                threading.Thread(
                    target=lambda: (time.sleep(0.8), run_cmd(["systemctl", action, unit], 30)),
                    daemon=True).start()
                return
            code, out = run_cmd(["systemctl", action, unit], timeout=30)
            return self._json(200, {"ok": code == 0, "output": out})
        return self._send(404, "not found", "text/plain; charset=utf-8")


def main():
    _bpu_start()
    _mon_start()
    conf = mbconfig.load()
    sel = vlmm.get((conf.get("vlm") or {}).get("model") or "")
    if sel and vlmm.unavailable_reason(sel):
        log.warning("当前选中的 VLM 模型在本机不可用：%s", vlmm.unavailable_reason(sel))
    try:
        if vlmm.migrate_legacy():
            log.info("已把旧的 VLM 模型文件归位到 %s", vlmm.MODEL_ROOT)
    except Exception as exc:                      # noqa: BLE001
        log.warning("迁移旧 VLM 文件失败: %s", exc)
    host = os.environ.get("MAGICBOX_WEB_HOST", "0.0.0.0")
    port = int(os.environ.get("MAGICBOX_WEB_PORT") or cfg()["web"]["port"])
    httpd = ThreadingHTTPServer((host, port), Handler)
    httpd.daemon_threads = True
    log.info("magicbox web on http://%s:%d/  (controller api: %s)", host, port, api_base())
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        httpd.server_close()
        log.info("magicbox web stopped")


if __name__ == "__main__":
    main()
