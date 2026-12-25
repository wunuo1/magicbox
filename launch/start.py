#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""MagicBox 启动控制器（launch/start.py）。

当前行为：
  * 开机不预启动 audio_io：start.sh 之后只剩本控制器 + 按键监听；
  * 按“语音键”一次性拉起语音所需的全部能力：
        audio_io（麦克风/ASR/TTS） + qwen（大模型） + 语音可视化页面；
  * 再按一次语音键、或切到别的模式，整组一起停掉；
  * 除了实体按键，也可以用网页控制台点功能卡片启停：http://<板卡IP>:8090/

层次职责：
  start.sh   只准备环境（source / export），然后 exec 本文件；
  本文件     唯一的状态机 + 进程生命周期；
  各节点     自己管理自己。
"""

import json
import logging
import os
import queue
import shutil
import signal
import subprocess
import sys
import threading
import time

import Hobot.GPIO as GPIO

from web import config as mbconfig
from web import vlm_models as vlmm  # 网页与控制器共用的配置，见 launch/web/config.json

from lamp.ws2812b import WS2812B

from web.api import ControlServer

ROOT = "/userdata/magicbox"
INSTALL = os.path.join(ROOT, "app", "ros_ws", "install")

# ---------------------------------------------------------------------------
# 开关
# ---------------------------------------------------------------------------
VOICE_WEB_IN_VOICE_GROUP = True    # 语音对话可视化页面(:8081)随语音键一起启停

CFG = mbconfig.load()              # 参数见 launch/web/config.json（网页「参数」页可改）
# 语音常驻：开机就加载模型 + 预热，按键只做开闸（参数页 controller.voice_resident 可关）
VOICE_RESIDENT = bool(CFG["controller"].get("voice_resident", True))
# 语音对话的大模型：local = 板上跑 qwen gguf；cloud = 调 OpenAI 兼容接口
# （「配置 → 功能配置 → 语音对话」里切）。注意下面两个函数每次都重新读
# config.json：网页里改完点「保存并重启语音功能」就该换进程，不该要求连控制器
# 一起重启（以前 VOICE_BACKEND 只在 import 时算一次，切了本地还是跑云端）。
def voice_cfg():
    try:
        return mbconfig.load().get("voice") or CFG["voice"]
    except Exception as exc:            # 配置坏了也别让控制器起不来
        log.warning("读取语音配置失败，沿用启动时的配置：%s", exc)
        return CFG["voice"]


def voice_backend():
    return (voice_cfg().get("backend") or "local").strip().lower()


VOICE_BACKEND = voice_backend()         # 仅用于启动日志/预热判断，运行时一律用函数

# 卡片标题 + 图标
MODE_META = {1: ("双目深度", "📷"), 2: ("手势控制", "✋"), 3: ("语音对话", "🎙"),
             4: ("YOLO26s 检测", "🎯"), 5: ("手势游戏", "🎮"),
             6: ("视觉问答", "🧠")}
# 启动超时（秒）：超过仍没就绪就判定启动失败
STARTUP_TIMEOUT = {"stereo": 30.0, "gesture": 30.0, "yolo": 30.0, "game": 45.0,
                   "vlm": 60.0,
                   "voice": float(CFG["controller"]["voice_start_timeout"])}

logging.basicConfig(
    stream=sys.stdout,
    level=logging.INFO,
    format="%(asctime)s.%(msecs)03d [ctrl] %(levelname)s %(message)s",
    datefmt="%H:%M:%S",
)
log = logging.getLogger("magicbox")


# ---------------------------------------------------------------------------
# 语音模型预热：冷启动要等 qwen 从 eMMC 读 1.2 GB gguf（实测 load time 10~56 s）、
# 音频节点还要读 450 MB ASR + 140 MB TTS。开机后先在后台把这几份文件读进 page
# cache，第一次按语音键就能省下 ~30 秒；已经在缓存里（fincore 判断）直接跳过。
# ---------------------------------------------------------------------------
_PREFETCH_LOCK = threading.Lock()
_PREFETCH_STATE = threading.Lock()
_PREFETCH_FILES = None
_PREFETCH_PROC = None        # 正在跑的 dd
_PREFETCH_GEN = 0            # 每取消一次 +1，跑着的线程看到对不上就收手


def _voice_model_files():
    """语音要用到的大文件：LLM / ASR / TTS / KWS，按大小从大到小。

    云端模式下没有本地 LLM 要读，只预热 ASR / TTS / KWS。
    """
    v = voice_cfg()
    files = []
    keys = ("asr_model",) if voice_backend() == "cloud" else ("llm_model", "asr_model")
    for key in keys:
        path = mbconfig.abspath(v[key])
        if os.path.isfile(path):
            files.append(path)
    for key in ("tts_config", "kws_config"):
        base = mbconfig.abspath(v[key])
        if not os.path.isdir(base):
            continue
        for root, _dirs, names in os.walk(base):
            for name in names:
                if not name.endswith((".onnx", ".gguf", ".bin", ".data")):
                    continue
                path = os.path.join(root, name)
                try:
                    if os.path.getsize(path) >= 4 * 1024 * 1024:
                        files.append(path)
                except OSError:
                    pass
    try:
        files.sort(key=lambda p: -os.path.getsize(p))
    except OSError:
        pass
    return files


def _cached_bytes(path):
    """fincore 报告该文件已驻留 page cache 的字节数；不可用返回 None。"""
    try:
        r = subprocess.run(["fincore", "-b", path], capture_output=True, text=True, timeout=5)
        if r.returncode == 0:
            rows = r.stdout.splitlines()
            if len(rows) >= 2:
                return int(rows[1].split()[0])
    except Exception:
        pass
    return None


def _dir_bytes(path):
    total = 0
    try:
        for root, _dirs, files in os.walk(path):
            for f in files:
                try:
                    total += os.path.getsize(os.path.join(root, f))
                except OSError:
                    pass
    except OSError:
        pass
    return total


def clear_old_logs():
    """开机清理旧日志：journal 归档段 + ROS 日志目录（config: controller.clear_logs_on_boot）。

    先 journalctl --rotate 把活动文件转成归档，再 vacuum 掉全部归档，
    "上一次开机/上一次运行"的日志被删掉，本次启动之后的日志照常保留。
    """
    before_j = _dir_bytes("/var/log/journal")
    for args in (["journalctl", "--rotate"], ["journalctl", "--vacuum-time=1s"]):
        try:
            r = subprocess.run(args, capture_output=True, text=True, timeout=60)
            if r.returncode != 0:
                log.warning("清理 journal 失败(%s): %s", " ".join(args),
                            (r.stderr or r.stdout or "").strip()[:160])
        except Exception as exc:                      # 命令不存在/超时都不影响开机
            log.warning("清理 journal 失败: %s", exc)
    after_j = _dir_bytes("/var/log/journal")

    log_dir = os.environ.get("ROS_LOG_DIR") or "/userdata/magicbox/log"
    before_r = _dir_bytes(log_dir)
    try:
        for name in os.listdir(log_dir):
            path = os.path.join(log_dir, name)
            try:
                if os.path.isdir(path) and not os.path.islink(path):
                    shutil.rmtree(path, ignore_errors=True)
                else:
                    os.remove(path)
            except OSError:
                pass
    except OSError as exc:
        log.warning("清理 ROS 日志失败: %s", exc)
    after_r = _dir_bytes(log_dir)
    log.info("开机清理旧日志：journal %.0f MB → %.0f MB，ROS 日志 %.0f MB → %.0f MB",
             before_j / 1048576, after_j / 1048576, before_r / 1048576, after_r / 1048576)


def prefetch_voice_models(why="启动"):
    """后台把语音模型读进 page cache（nice -n 10），不阻塞控制器。"""
    global _PREFETCH_FILES
    if _PREFETCH_FILES is None:
        _PREFETCH_FILES = _voice_model_files()
    todo = []
    for path in _PREFETCH_FILES:
        try:
            size = os.path.getsize(path)
        except OSError:
            continue
        cached = _cached_bytes(path)
        if cached is None or cached < size * 0.98:
            todo.append((path, size))
    if not todo:
        return
    if not _PREFETCH_LOCK.acquire(blocking=False):
        return                       # 已经有一轮在跑

    def _run():
        global _PREFETCH_PROC
        with _PREFETCH_STATE:
            gen = _PREFETCH_GEN
        t0 = time.time()
        total = sum(size for _p, size in todo)
        done = 0

        def _cancelled():
            with _PREFETCH_STATE:
                return gen != _PREFETCH_GEN

        try:
            log.info("语音模型预热（%s）：%.0f MB → page cache", why, total / 1048576.0)
            for path, size in todo:
                if _cancelled():
                    log.info("语音模型预热让路：剩余 %.0f MB 交给功能进程自己读",
                             (total - done) / 1048576.0)
                    return
                log.info("  读入 %s (%.0f MB)", os.path.basename(path), size / 1048576.0)
                proc = subprocess.Popen(
                    ["nice", "-n", "10", "dd", "if=" + path, "of=/dev/null", "bs=1M"],
                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                with _PREFETCH_STATE:
                    _PREFETCH_PROC = proc
                try:
                    rc = proc.wait(timeout=300)
                finally:
                    with _PREFETCH_STATE:
                        _PREFETCH_PROC = None
                if rc == 0:
                    done += size          # 被让路打断的文件不计入已完成，日志里的剩余量才准
            if _cancelled():
                log.info("语音模型预热让路（有功能启动）")
                return
            log.info("语音模型预热完成，耗时 %.1fs", time.time() - t0)
        except Exception as exc:
            log.warning("语音模型预热失败：%s", exc)
        finally:
            _PREFETCH_LOCK.release()

    threading.Thread(target=_run, name="model-prefetch", daemon=True).start()


def cancel_voice_prefetch():
    """有功能要启动了：预热立刻让路，别和 qwen / audio 抢 eMMC。"""
    global _PREFETCH_GEN
    with _PREFETCH_STATE:
        _PREFETCH_GEN += 1
        proc = _PREFETCH_PROC
    if proc is not None and proc.poll() is None:
        try:
            proc.kill()
            log.info("语音模型预热让路：已中止后台读取")
        except Exception as exc:
            log.warning("中止预热失败：%s", exc)


# ---------------------------------------------------------------------------
# 能力定义：一个能力 = 一条命令行
# 参数统一在 Python 里拼，不经过 shell，中文/空格/引号都不会被二次解析。
# ---------------------------------------------------------------------------
def tts_sdk_root():
    """思必驰 TTS SDK 的资源根目录（D-Robotics speech_agent_tts 包的解压位置）。"""
    distro = os.environ.get("TROS_DISTRO") or "humble"
    return "/opt/tros/%s/lib/speech_agent_tts" % distro


def asr_sdk_root():
    """思必驰 ASR SDK 的资源根目录。"""
    distro = os.environ.get("TROS_DISTRO") or "humble"
    return "/opt/tros/%s/lib/speech_agent_asr" % distro


def audio_env():
    """audio_io 的环境：用思必驰的 TTS / ASR 时要把它们那堆动态库目录带上。

    两个引擎都是按名字 dlopen 自己的 .so，进程起来之后再改 LD_LIBRARY_PATH 没用，
    所以必须在起进程时带上（等价于官方 setup_env.sh 干的事）。
    """
    env = dict(CYCLONE)
    voice = voice_cfg()
    want = []
    if (voice.get("tts_engine") or "matcha").strip().lower() == "speech_agent":
        root = tts_sdk_root()
        want += [os.path.join(root, "lib"),
                 os.path.join(root, "resource", "engine", "tts")]
    if (voice.get("asr_engine") or "sensevoice").strip().lower() == "speech_agent":
        root = asr_sdk_root()
        want += [os.path.join(root, "resource", "engine", "asr", "rspp", "bin"),
                 os.path.join(root, "resource", "engine", "asr", "rspp", "thirdparty"),
                 os.path.join(root, "resource", "engine", "asr"),
                 os.path.join(root, "lib")]
        # 官方 setup_env.sh 里的线程/算子设置：引擎是多线程 ONNX，
        # 板子上按它给的值跑更稳（不然会和 qwen 抢满 8 核）
        env["OMP_NUM_THREADS"] = "1"
        env["OMP_WAIT_POLICY"] = "PASSIVE"
        env["BLAS_NUM_THREADS"] = "4"
        # 压测总开关：MB_STRESS_DIR 指到 audio_test/ 时，才把「喂进 SDK 的 PCM 落盘」
        # 「每句 PHASE 时间线」「wav 注入」「静音真实麦克风」这些测试开关透传给 audio_io；
        # 不设则与生产一致（零埋点、零落盘）。
        stress_dir = os.environ.get("MB_STRESS_DIR")
        if stress_dir:
            run = os.environ.get("MB_STRESS_RUN") or "latest"
            dump_dir = os.path.join(stress_dir, "runs", run, "dump")
            try:
                os.makedirs(dump_dir, exist_ok=True)
            except OSError:
                pass
            env["MB_ASR_DUMP_PATH"] = os.path.join(dump_dir, "feed.raw")
            env["MB_ASR_DEBUG"] = "1"
            for k in ("MB_ASR_SELFTEST_WAV", "MB_ASR_SELFTEST_REPEAT",
                      "MB_ASR_SELFTEST_FRAME", "MB_ASR_SELFTEST_SLEEP_MS",
                      "MB_STRESS_MUTE_MIC"):
                if os.environ.get(k):
                    env[k] = os.environ[k]
    # 识别链路的行为旋钮（生产可调，不是埋点）：改完 systemctl restart 就生效
    for k in ("MB_ASR_MIN_SEGMENT_MS", "MB_ASR_FINISH_MIN_MS",
              "MB_ASR_FINISH_WAIT_MS", "MB_ASR_DESTROY_GRACE_MS",
              "MB_ASR_FINISH_SETTLE_MS", "MB_ASR_SETTLE_MS",
              "MB_ASR_DRAIN_MS", "MB_ASR_WRITE_RTF",
              "MB_ASR_GUARD_RETRIES"):
        if os.environ.get(k):
            env[k] = os.environ[k]
    if not want:
        return env
    cur = [p for p in (os.environ.get("LD_LIBRARY_PATH") or "").split(":") if p]
    env["LD_LIBRARY_PATH"] = ":".join(want + [p for p in cur if p not in want])
    return env


def audio_argv():
    v = voice_cfg()
    return [
        os.path.join(INSTALL, "audio_io", "lib", "audio_io", "audio_io"),
        "--ros-args", "--log-level", "warn",
        "-p", "micphone_name:=" + v["audio_device"],
        "-p", "asr_pub_topic_name:=/prompt_text",
        "-p", "tts_config_path:=" + mbconfig.abspath(v["tts_config"]),
        "-p", "asr_model_path:=" + mbconfig.abspath(v["asr_model"]),
        "-p", "kws_config_path:=" + mbconfig.abspath(v["kws_config"]),
        "-p", "continuous_wake_mode:=%s" % ("True" if v["continuous_wake_mode"] else "False"),
        "-p", "wait_for_llm:=True",
        # 扬声器音量（语音页右上角可实时调，controller 只负责给个初值）
        "-p", "speaker_volume:=%d" % int(v.get("speaker_volume", 100)),
        # 等哪个大模型节点上线才开麦：本地 qwen 叫 /llamacpp_node，
        # 云端节点叫 /voice_cloud_llm。写死成前者的话云端模式下麦克风永远不开，
        # 表现就是"说话完全没反应"。
        "-p", "llm_node_name:=%s" % ("/voice_cloud_llm" if voice_backend() == "cloud"
                                     else "/llamacpp_node"),
        # 音色引擎：matcha（板上 sherpa-onnx）/ speech_agent（思必驰 xtts）
        "-p", "tts_engine:=%s" % (v.get("tts_engine") or "matcha"),
        "-p", "tts_sdk_root:=%s" % tts_sdk_root(),
        "-p", "tts_voice:=%s" % (v.get("tts_voice") or "x_yezi_cpu5_10"),
        "-p", "tts_speed:=%d" % int(v.get("tts_speed") or 75),
        "-p", "tts_pitch:=%d" % int(v.get("tts_pitch") or 80),
        # 只有一套音色：思必驰那几个中文音色读英文也没问题，英文音色（x3_EnGam_*）
        # 高频偏闷已经去掉了，这里固定不切音色。
        "-p", "tts_auto_lang:=false",
        # 识别引擎：sensevoice（板上） / speech_agent（思必驰离线引擎）
        "-p", "asr_engine:=%s" % (v.get("asr_engine") or "sensevoice"),
        "-p", "asr_sdk_root:=%s" % asr_sdk_root(),
        # 思必驰识别初始化慢（50s）+ 吃 1GB：等音频/大模型先起来再加载，
        # 内存不够（< asr_min_free_mb）直接不加载，继续用 sense-voice
        "-p", "asr_warmup_delay:=%d" % int(v.get("asr_warmup_delay") or 45),
        "-p", "asr_min_free_mb:=%d" % int(v.get("asr_min_free_mb") or 1800),
        # 断句时间（毫秒）：说完静音多久算一句。控制台「效果展示」页可实时改，
        # 这里只是启动初值
        "-p", "end_silence_ms:=%d" % int(v.get("end_silence_ms") or 250),
    ]


def greeting_param():
    """开场白参数（voice.cute_words）。

    「留空 = 启动后不说话」要传空字符串，但 ros2 的 `--ros-args -p name:=`
    空值直接解析失败（Couldn't parse parameter override rule），整个语音节点起不来，
    所以用单个空格代替：audio_io 合成前只认中文/拉丁字母，纯空格直接跳过。
    """
    text = " ".join(str(voice_cfg().get("cute_words") or "").split())
    return text if text else " "


def llm_argv():
    v = voice_cfg()
    cfg_dir = os.path.join(INSTALL, "qwen_llm", "share", "qwen_llm", "config")
    return [
        os.path.join(INSTALL, "qwen_llm", "lib", "qwen_llm", "qwen_llm"),
        "--ros-args", "--log-level", "warn",
        "-p", "llm_model_path:=" + mbconfig.abspath(v["llm_model"]),
        "-p", "cute_words:=" + greeting_param(),
        "-p", "system_prompt_file_:=" + os.path.join(cfg_dir, "system_prompt.txt"),
        "-p", "system_prompt_function_call_file:=" + os.path.join(cfg_dir, "system_prompt_function_call.txt"),
        "-p", "enable_function_call:=False",
        "-p", "wait_for_audio:=True",
    ]


def voice_cloud_argv():
    """语音对话的云端版本：入口/出口和 qwen 一样，只把中间那段换成云接口。"""
    return [
        os.path.join(INSTALL, "magicbox_voice_web", "lib", "magicbox_voice_web",
                     "voice_cloud_node"),
        "--ros-args", "--log-level", "warn",
        "-p", "config_path:=" + mbconfig.PATH,
        "-p", "cute_words:=" + greeting_param(),
    ]


def voice_web_argv():
    return [
        os.path.join(INSTALL, "magicbox_voice_web", "lib", "magicbox_voice_web", "voice_web_node"),
        "--ros-args", "-p", "port:=8081",
        # 页面的音量滑块的初值和保存位置（和网页共用 config.json）
        "-p", "config_path:=" + mbconfig.PATH,
    ]


def stereo_argv():
    return [
        "bash",
        os.path.join(ROOT, "app", "ros_ws", "src", "magicbox", "hobot_stereonet", "script", "run_stereo.sh"),
        "--mipi_rotation", "0.0",
        "--stereonet_version", "v2.4_int8",
        "--camera_info_topic", "/image_combine_raw/right/camera_info",
    ]


def gesture_argv():
    # 舵机中位：配置页「功能配置 -> 手势控制」里改（gesture.left_duty /
    # gesture.right_duty），每次启动手势控制现读一次，改完重开卡片就生效
    argv = ["ros2", "launch", "gesture_interaction", "gesture_interaction.launch.py"]
    g = (mbconfig.load().get("gesture") or {})
    try:
        left = float(g.get("left_duty", 9.0))
        right = float(g.get("right_duty", 7.0))
    except (TypeError, ValueError):
        left, right = 9.0, 7.0
    argv.append("left_duty:=%.2f" % left)
    argv.append("right_duty:=%.2f" % right)
    return argv


def vlm_argv():
    # 视觉问答：mipi_cam 抓一帧 -> BPU 视觉编码器 + llama.cpp 解码。
    # 具体用哪个模型看 config.json 的 vlm.model（配置页里下载/切换）。
    argv = ["ros2", "launch", "magicbox_vlm", "magicbox_vlm.launch.py"]
    # 每次启动卡片都重新读配置：配置页换模型/换后端后要重开卡片（控制台里有
    # 「保存并重启视觉问答」按钮），不用重启整个控制器。
    vlm_cfg = mbconfig.load().get("vlm") or {}
    backend = (vlm_cfg.get("backend") or "local").strip().lower()
    # 只有本地模式才把模型路径传下去：云端模式根本不读本地模型，也就不该因为
    # 本地模型没下载而报警甚至起不来
    if backend != "cloud":
        model = vlmm.get(vlm_cfg.get("model") or "") or vlmm.get(vlmm.DEFAULT_ID)
        if model is None:
            log.warning("配置里的 VLM 模型不存在，回退到默认模型")
        else:
            files = vlmm.local_paths(model)
            argv.append("vlm_model_type:=%d" % int(model["model_type"]))
            argv.append("vlm_vit_model:=%s" % files[0])
            argv.append("vlm_gguf_model:=%s" % files[1])
            argv.append("vlm_model_label:=%s" % model["name"])
            if not vlmm.installed(model):
                log.warning("VLM 模型文件不完整：%s", vlmm.model_dir(model))
    if vlm_cfg.get("prompt"):
        argv.append("vlm_user_prompt:=%s" % vlm_cfg["prompt"])
    if vlm_cfg.get("llm_threads"):
        argv.append("vlm_llm_threads:=%d" % int(vlm_cfg["llm_threads"]))
    return argv


def yolo_argv():
    # .bak 里的写法：dnn_node_example.launch.py（共享内存零拷贝）+ 相机 960x544；
    # 模型配置换成哪份由 launch/web/config.json 的 yolo.workconfig 决定
    return ["ros2", "launch", "dnn_node_example", "dnn_node_example.launch.py",
            "dnn_example_config_file:=%s" % mbconfig.abspath(CFG["yolo"]["workconfig"]),
            "dnn_example_image_width:=%d" % int(CFG["yolo"]["width"]),
            "dnn_example_image_height:=%d" % int(CFG["yolo"]["height"])]


def game_argv():
    # 官方手势交互小游戏：mono2d_body_detection + hand_lmk_detection +
    # hand_gesture_detection（静/动态）+ 融合 -> /tros_perc_fusion，
    # 游戏服务再把这个话题推到 :8088 的网页（websocket :8765）。
    # 相机走 mipi（不是官方示例默认的 USB），环境变量在 CapSpec 里给。
    return ["ros2", "launch", "gesture_game_web", "gesture_game.launch.py"]


# 切换功能时留一点空档：双目要开两个相机通道，上一路释放不干净会 init 失败
MODE_SETTLE = 2.5

CYCLONE = {"RMW_IMPLEMENTATION": "rmw_cyclonedds_cpp"}

# 节点/launch 打出这些就说明链路已经坏了，立刻判失败，不用等超时
CRASH_MARKERS = (
    "terminate called after throwing",
    "double free or corruption",
    "Segmentation fault",
)
LAUNCH_FAIL_MARKERS = CRASH_MARKERS + (
    "process has died",
    "has not received image for more than",
    "init failture",
    "mipinode init failure",
    "Component constructor threw an exception",
)
# asr_worker 的 SDK 崩了会在 audio 的 stdout 里打出 terminate / Segmentation
# fault，但那只是子进程死了，audio_io 自己还活着、2s 后会拉起 worker。
# 这里不再把这两条当 audio 致命：真要 audio_io 自己挂了，reaper 看进程退出。
AUDIO_FAIL_MARKERS = (
    "===== AUDIO CRASH",
    "double free or corruption",
    "alsa device micphone init fail",
    "Init HBAudioIo failed",
)
QWEN_FAIL_MARKERS = CRASH_MARKERS + (
    "failed to load model",
    "unable to load model",
    "error loading model",
    "gguf_init_from_file: failed",
)


# 相机冷启动（传感器上电 + i2c 认 EEPROM + gdc 标定）实测要 7~10 秒，而 hobot_codec
# 里写死的看门狗是 5 秒，于是「启动后第 5 秒还没收到图」就报 has not received image。
# 这不是故障，是标定还没做完。启动后这段时间内只记一条 warning 不算致命；真没图的话
# 看门狗每 5 秒还会再报一次，宽限期一过照样判失败，_check_startup_timeout 还有 30 秒兜底。
CAMERA_SOFT_MARKERS = ("has not received image for more than",)
CAMERA_START_GRACE = 20.0

# 相机 + BPU 这类功能一开就是 1.5 GB 上下，板子只有 5 GB 且没有 swap：
# 启动前先看一眼可用内存，宁可卡片红一次，也别让内核 OOM 把整块板子拖死（OOM 时
# 连 SSH 都连不上，网页也打不开，只能拔电）。
MODE_MEM_MB = {"stereo": 1600, "gesture": 1600, "yolo": 1600,
               "game": 1800, "vlm": 2000}


def mem_available_mb():
    try:
        with open("/proc/meminfo") as fp:
            for line in fp:
                if line.startswith("MemAvailable:"):
                    return int(line.split()[1]) / 1024.0
    except OSError:
        pass
    return -1.0


def drop_caches():
    """把 page cache 让出来：语音模型预热会故意把 600 MB 模型读进缓存，
    内存不够时这部分是可回收的。"""
    try:
        subprocess.run(["sync"], check=False, timeout=10)
        with open("/proc/sys/vm/drop_caches", "w") as fp:
            fp.write("3\n")
        return True
    except (OSError, subprocess.SubprocessError) as exc:
        log.warning("释放 page cache 失败: %s", exc)
        return False


MIPI_CAM_WORKSPACE = "/userdata/magicbox/app/ros_ws/install/mipi_cam"


def check_mipi_cam():
    """双目/手势/yolo 共用同一个 mipi_cam：确认解析到工作区那份（v2.4.1）。

    板上另一份是 /opt/tros/humble 的原厂 2.5.2；工作区 overlay 在 start.sh 里后
    source，正常情况下会赢。这里只在启动时打一行日志，解析不对就告警，避免三条
    链路悄悄用上不同版本（曾导致一边 60fps 一边 30fps）。
    """
    try:
        from ament_index_python.packages import get_package_prefix
        prefix = get_package_prefix("mipi_cam")
    except Exception as exc:            # 包不存在 / ament 索引异常
        log.warning("mipi_cam 解析失败: %s", exc)
        return
    if os.path.realpath(prefix).startswith(os.path.realpath(MIPI_CAM_WORKSPACE)):
        log.info("mipi_cam: %s", prefix)
    else:
        log.warning("mipi_cam 解析到 %s，不是工作区那份 %s",
                    prefix, MIPI_CAM_WORKSPACE)


def has_package(name):
    """voice_web 是可选包，没编译就跳过。"""
    try:
        from ament_index_python.packages import get_package_prefix
        get_package_prefix(name)
        return True
    except Exception:
        return False


def _exit_desc(code):
    """把 returncode 变成人话：-6 -> SIGABRT(-6)"""
    if code is None:
        return "未知"
    if code < 0:
        try:
            return "%s(%d)" % (signal.Signals(-code).name, code)
        except ValueError:
            return "signal %d" % (-code)
    return "code=%d" % code


class CapSpec:
    """一个能力的静态描述；真正启动时再实例化成 Proc。"""

    def __init__(self, name, argv_fn, env=None, critical=True,
                 restart_delay=10.0, stop_timeout=6.0, ready_marker=None,
                 ready_after=3.0, cwd=None, fail_markers=None, persistent=False,
                 soft_markers=None, soft_grace=0.0):
        self.name = name
        self.argv_fn = argv_fn
        self.persistent = persistent
        self.env = env
        self.critical = critical
        self.restart_delay = restart_delay
        self.stop_timeout = stop_timeout
        self.ready_marker = ready_marker
        self.ready_after = ready_after
        self.cwd = cwd
        self.fail_markers = fail_markers
        self.soft_markers = soft_markers or ()
        self.soft_grace = soft_grace


def build_modes():
    # 本地 gguf / 云端接口二选一：两者订阅同一个 /prompt_text、发布同一个 /tts_text，
    # 所以 audio_io、TTS、可视化页面、按键流程都不用区分。
    cloud_llm = voice_backend() == "cloud" and has_package("magicbox_voice_web")
    if cloud_llm:
        llm_spec = CapSpec("cloud", voice_cloud_argv, env=CYCLONE, critical=True,
                           stop_timeout=6.0, ready_marker="云端对话已就绪",
                           fail_markers=CRASH_MARKERS, persistent=VOICE_RESIDENT)
    else:
        llm_spec = CapSpec("qwen", llm_argv, env=CYCLONE, critical=True,
                           stop_timeout=8.0, ready_marker="Chat: interactive mode on",
                           fail_markers=QWEN_FAIL_MARKERS, persistent=VOICE_RESIDENT)
    voice = [
        # audio_io 加载最慢（~28s），先起；大模型并行加载，它会等 audio_status 服务
        # 思必驰识别引擎在退出时不做卸载（销毁会卡住，见 hb_audio_io.cpp DeInit），
        # 但 TTS 的 sa_tts_destroy 还是要一点时间，给 10 秒兜底
        CapSpec("audio", audio_argv, env=audio_env(), critical=True,
                stop_timeout=10.0 if (voice_cfg().get("asr_engine") or "").strip().lower()
                == "speech_agent" else 6.0, ready_marker="init success",
                fail_markers=AUDIO_FAIL_MARKERS, persistent=VOICE_RESIDENT),
        llm_spec,
    ]
    if VOICE_WEB_IN_VOICE_GROUP and has_package("magicbox_voice_web"):
        voice.append(CapSpec("voice_web", voice_web_argv, env=CYCLONE,
                             critical=False, restart_delay=3.0, stop_timeout=3.0,
                             ready_marker="页面已就绪", fail_markers=CRASH_MARKERS,
                             persistent=VOICE_RESIDENT))

    # 按键号 -> (模式名, 能力列表, 灯色)
    # 1/2/4/5 都是相机 + BPU：给相机冷启动留宽限期，别被 codec 5 秒看门狗误杀
    cam = dict(fail_markers=LAUNCH_FAIL_MARKERS, soft_markers=CAMERA_SOFT_MARKERS,
               soft_grace=CAMERA_START_GRACE)
    return {
        1: ("stereo", [CapSpec("stereo", stereo_argv, stop_timeout=8.0,
                               ready_marker="publish result", **cam)], (255, 0, 0)),
        2: ("gesture", [CapSpec("gesture", gesture_argv, stop_timeout=8.0,
                                ready_marker="Pub smart fps", **cam)], (0, 255, 0)),
        3: ("voice", voice, (0, 0, 255)),
        4: ("yolo", [CapSpec("yolo", yolo_argv, stop_timeout=8.0,
                             ready_marker="Sub img fps", **cam)], (128, 0, 255)),
        # 手势游戏：整套 launch 的模型都在 cwd 的 config/ 里（.hbm 是软链到 tros），
        # 所以 cwd 必须是工程根目录；CAM_TYPE 显式给 mipi，免得环境里残留 usb。
        5: ("game", [CapSpec("game", game_argv, stop_timeout=10.0,
                             ready_marker="Pub smart fps",
                             cwd=ROOT, env={"CAM_TYPE": "mipi"}, **cam)], (0, 255, 255)),
        # 视觉问答：起相机 + 对话服务，对话服务再把推理引擎拉起来常驻，
        # 模型在启动时加载完（约 13~20 秒）才打「对话服务已就绪」，卡片才算启动成功。
        6: ("vlm", [CapSpec("vlm", vlm_argv, stop_timeout=8.0,
                            ready_marker="对话服务已就绪",
                            fail_markers=LAUNCH_FAIL_MARKERS)], (255, 140, 0)),
    }


# ---------------------------------------------------------------------------
# 一个能力 = 一个进程
# ---------------------------------------------------------------------------
class Proc:
    def __init__(self, name, argv, env=None, critical=True,
                 restart_delay=10.0, stop_timeout=6.0, ready_marker=None,
                 ready_after=3.0, cwd=None, fail_markers=None, persistent=False,
                 soft_markers=None, soft_grace=0.0):
        self.name = name
        self.persistent = persistent
        self.argv = argv
        self.env = dict(os.environ, **(env or {}))
        self.critical = critical
        self.restart_delay = restart_delay
        self.stop_timeout = stop_timeout
        self.ready_marker = ready_marker
        self.has_marker = ready_marker is not None
        self.ready_after = ready_after
        self.cwd = cwd
        self.fail_markers = tuple(fail_markers or ())
        self.soft_markers = tuple(soft_markers or ())
        self.soft_grace = soft_grace
        self.soft_warned = False
        self.failed = False
        self.fail_reason = ""
        self.ready_at = None
        self.p = None
        self.exit_reported = True
        self.pump_done = True
        self.t_start = 0.0

    def start(self):
        if self.p is not None and self.p.poll() is None:
            return
        if self.cwd:
            try:
                os.makedirs(self.cwd, exist_ok=True)
            except OSError as exc:
                log.warning("%s 工作目录创建失败 %s: %s", self.name, self.cwd, exc)
        self.p = subprocess.Popen(
            self.argv,
            cwd=self.cwd,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            errors="replace",
            bufsize=1,
            start_new_session=True,
            env=self.env,
        )
        self.exit_reported = False
        self.pump_done = False
        self.soft_warned = False
        self.t_start = time.time()
        threading.Thread(target=self._pump, args=(self.p.stdout,), daemon=True).start()
        log.info("start %-9s pid=%d", self.name, self.p.pid)

    def _pump(self, stream):
        try:
            for line in stream:
                sys.stdout.write("[%s] %s" % (self.name, line))
                if self.ready_marker and self.ready_marker in line:
                    log.info("%s ready after %.1fs", self.name, time.time() - self.t_start)
                    self.ready_marker = None
                    self.ready_at = time.time()
                if not self.failed:
                    for marker in self.fail_markers:
                        if marker in line:
                            if (marker in self.soft_markers
                                    and time.time() - self.t_start < self.soft_grace):
                                if not self.soft_warned:      # 只记一条，别刷屏
                                    self.soft_warned = True
                                    log.warning("%s 启动宽限期 %.0fs 内先不判失败: %s",
                                                self.name, self.soft_grace, line.strip()[:120])
                                break
                            self.failed = True
                            self.fail_reason = line.strip()
                            log.error("%s 致命错误: %s", self.name, self.fail_reason)
                            break
        finally:
            self.pump_done = True
            try:
                stream.close()
            except Exception:
                pass

    def alive(self):
        return self.p is not None and self.p.poll() is None

    @staticmethod
    def _group_alive(pgid):
        try:
            os.killpg(pgid, 0)
            return True
        except ProcessLookupError:
            return False
        except PermissionError:
            return True

    @staticmethod
    def _camera_segments(group):
        # 只记录本次进程组拥有的池。订阅者会映射其它组的传输段，不能
        # 仅凭 maps 清理；随机命名的段还必须找到本进程持有的同名 _el 锁。
        import re
        import stat
        from pathlib import Path
        segments = {}
        for proc in Path('/proc').glob('[0-9]*'):
            try:
                pid = int(proc.name)
                if os.getpgid(pid) != group:
                    continue
                locks = {}
                for fd in (proc / 'fd').iterdir():
                    try:
                        name = os.readlink(fd)
                        if re.fullmatch(r'/dev/shm/fastrtps_[0-9a-f]{16}_el', name):
                            locks[name[:-3]] = fd.stat().st_ino
                    except FileNotFoundError:
                        continue
                owner = (pid & 0xffff).to_bytes(2, 'little').hex('.')
                for line in (proc / 'maps').read_text().splitlines():
                    if '/dev/shm/fast' not in line:
                        continue
                    fields = line.split(None, 5)
                    name = fields[5]
                    lock_id = locks.get(name)
                    if lock_id is None and not re.fullmatch(
                            r'/dev/shm/fast_datasharing_01\.0f\.(?:[0-9a-f]{2}\.){2}'
                            + re.escape(owner) + r'(?:\.[0-9a-f]{2}){6}_0\.0\.[0-9a-f]+\.[0-9a-f]+', name):
                        continue
                    path = Path(name)
                    st = path.lstat()
                    if (stat.S_ISREG(st.st_mode) and path.resolve() == path and st.st_ino == int(fields[4])
                            and st.st_uid == os.geteuid() and st.st_nlink == 1):
                        segments[path] = (st.st_dev, st.st_ino, lock_id)
            except (OSError, ValueError, IndexError):
                continue
        return segments

    @staticmethod
    def _release_camera_segments(segments):
        if not segments:
            return
        import stat
        from pathlib import Path
        try:
            # 同一 ROS 域可能有其它应用。正在使用的池及其锁均保留。
            used = set()
            for proc in Path('/proc').glob('[0-9]*'):
                try:
                    for line in (proc / 'maps').read_text(errors='replace').splitlines():
                        if '/dev/shm/fast' in line:
                            used.add(line.split(None, 5)[5])
                    for fd in (proc / 'fd').iterdir():
                        try:
                            name = os.readlink(fd)
                            if name.startswith('/dev/shm/fast'):
                                used.add(name)
                        except FileNotFoundError:
                            continue
                except (FileNotFoundError, ProcessLookupError):
                    continue

            def unchanged(path, device, inode):
                st = path.lstat()
                return (stat.S_ISREG(st.st_mode) and st.st_nlink == 1 and st.st_uid == os.geteuid()
                        and path.parent == Path('/dev/shm') and path.resolve() == path
                        and (st.st_dev, st.st_ino) == (device, inode))

            reclaimed = 0
            for path, (device, inode, lock_id) in segments.items():
                try:
                    lock = Path(str(path) + '_el')
                    if str(path) in used or str(lock) in used:
                        continue
                    if lock_id is not None and not unchanged(lock, device, lock_id):
                        continue
                    if unchanged(path, device, inode):
                        path.unlink()
                        reclaimed += 1
                        if lock_id is not None and unchanged(lock, device, lock_id):
                            lock.unlink()
                except FileNotFoundError:
                    continue
            if reclaimed:
                log.info('已回收本组退出后的 Fast DDS 池 %d 个', reclaimed)
        except OSError as exc:
            log.warning('跳过相机共享内存回收: %s', exc)

    def stop(self):
        if self.p is None:
            return
        self.exit_reported = True        # 主动停止：不要让 reaper 当成崩溃再拉起来
        pid = self.p.pid
        segments = self._camera_segments(pid) if self.name in (
            'yolo', 'game', 'vlm', 'stereo', 'gesture') else {}
        # 一定要按进程组清：ros2 launch 自己是组长，它的子节点（mipi_cam / dnn /
        # component_container_isolated …）在 launch 提前退出后会被 init 收养继续跑，
        # 占着 fastrtps 的共享内存端口（fastrtps_port7411 …），下一次启动就会
        # "Websocket did not receive image data"，看起来像相机坏了，其实只是没杀干净。
        try:
            os.killpg(pid, signal.SIGTERM)      # start_new_session => pgid == pid
        except ProcessLookupError:
            return
        t0 = time.time()
        deadline = t0 + self.stop_timeout
        while time.time() < deadline:
            # 先 poll 一次回收本进程：不回收的话它是僵尸，而 killpg(pgid, 0)
            # 对僵尸一样返回成功，于是每个节点都白等满超时才 SIGKILL
            # （语音功能停一次要 15 秒、日志里一串 WARNING，就是这么来的）
            self.p.poll()
            if not self._group_alive(pid):
                break
            time.sleep(0.1)
        else:
            log.warning("%s 未在 %.0fs 内退出，SIGKILL", self.name, self.stop_timeout)
            try:
                os.killpg(pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
        if not self._group_alive(pid):
            self._release_camera_segments(segments)
            log.info("stop %-9s %.1fs", self.name, time.time() - t0)
            return
        try:
            self.p.wait(3)
        except subprocess.TimeoutExpired:
            log.error("%s 仍无法回收（pid=%d）", self.name, pid)


# ---------------------------------------------------------------------------
# 语音总开关：controller 进程里直接用 rclpy 调 /voice_enable，毫秒级
# ---------------------------------------------------------------------------
class VoiceGate:
    """把"语音功能开/关"发给 audio_io 的 /voice_enable 服务。

    常驻模式下这个开关是唯一的"开闸/关闸"动作：模型一直加载着，
    关闸时 audio_io 读空丢帧、不发布识别结果、不播报，机器人不会插话。
    """

    def __init__(self):
        self.lock = threading.Lock()
        self.node = None
        self.client = None
        self.rclpy = None

    def _ensure(self):
        if self.client is not None:
            return True
        try:
            # 语音节点（audio_io/qwen）跑在 CycloneDDS 上；开关客户端必须用同一个 RMW，
            # 否则服务调用能发出去但收不到响应（实测跨 RMW 直接超时）。
            for key, value in CYCLONE.items():
                os.environ[key] = value
            import rclpy
            from rclpy.signals import SignalHandlerOptions
            from std_srvs.srv import SetBool
            if not rclpy.ok():
                # 不要动信号处理：控制器的 SIGTERM/SIGUSR1 得留给 systemd 和重启用
                try:
                    rclpy.init(args=None, signal_handler_options=SignalHandlerOptions.NO)
                except TypeError:
                    rclpy.init(args=None)
            self.rclpy = rclpy
            self.node = rclpy.create_node("magicbox_voice_gate")
            self.client = self.node.create_client(SetBool, "voice_enable")
            log.info("语音开关通道就绪（/voice_enable）")
            return True
        except Exception as exc:
            log.warning("语音开关初始化失败（常驻语音将不可控）: %s", exc)
            self.client = None
            return False

    def set_enabled(self, on, timeout=5.0):
        with self.lock:
            if not self._ensure():
                return False
            try:
                from std_srvs.srv import SetBool
                if not self.client.wait_for_service(timeout_sec=timeout):
                    log.warning("/voice_enable 还没起来（语音进程没启动？）")
                    return False
                req = SetBool.Request()
                req.data = bool(on)
                fut = self.client.call_async(req)
                self.rclpy.spin_until_future_complete(self.node, fut, timeout_sec=timeout)
                res = fut.result() if fut.done() else None
                return bool(res and res.success)
            except Exception as exc:
                log.warning("语音开关调用失败: %s", exc)
                return False


# ---------------------------------------------------------------------------
# 控制器
# ---------------------------------------------------------------------------
class Controller:
    def __init__(self):
        try:
            self.strip = WS2812B(num_leds=4)
        except Exception as exc:          # 灯带挂了也不能拖垮整个控制器
            log.warning("LED 初始化失败，继续无灯效运行: %s", exc)
            self.strip = None
        self.led_lock = threading.Lock()
        self.cmds = queue.Queue()
        self.done = threading.Event()
        self.need_idle = threading.Event()
        self._crash_times = []        # 语音崩溃自愈的时间戳
        self._crash_restart = False

        self.modes = build_modes()
        self.mode = "idle"
        self.active = []                  # 当前模式启动起来的 Proc 列表
        self.base = []                    # 常驻能力（随开机启动，不随模式切换停下）
        self.gate = VoiceGate()           # 语音常驻时的开闸/关闸通道
        self.voice_procs = []             # 语音常驻组：开机就加载模型+预热
        self.voice_backend_built = voice_backend() if VOICE_RESIDENT else None
        if VOICE_RESIDENT:
            try:
                self.voice_procs = [self._make_proc(spec) for spec in self.modes[3][1]]
            except Exception as exc:
                log.warning("语音常驻组创建失败，退回按需启动: %s", exc)
                self.voice_procs = []
            self.base.extend(self.voice_procs)
        self.t_boot = time.time()
        self._vr_ts, self._vr_val = 0.0, None   # 语音"真就绪"缓存（见 _voice_ready）
        # 相机冷启动慢导致 codec 看门狗误伤时，自动重试一次
        # （见 _retry_after_image_timeout）
        self.retry_at = {}
        self.api = None
        self.start_at = 0.0
        self.last_result = None           # 最近一次失败：{"mode","detail","at"}
        self.pending = None               # 正在切换/准备启动的模式 key（卡片先显示启动中）
        self.stopping = None              # 正在停止的模式 key（卡片显示停止中）
        self.bindings = {}                # pin -> mode key（可热改）
        self.pin_mode = {}                # pin -> mode key，监听线程实时读这个
        self.pin_threads = {}             # pin -> 常驻监听线程（按引脚，不按绑定）

    # ----------------------------- 主流程 -----------------------------
    def _make_proc(self, spec):
        return Proc(spec.name, spec.argv_fn(), env=spec.env, critical=spec.critical,
                    restart_delay=spec.restart_delay, stop_timeout=spec.stop_timeout,
                    ready_marker=spec.ready_marker, ready_after=spec.ready_after,
                    cwd=spec.cwd, fail_markers=spec.fail_markers,
                    persistent=getattr(spec, "persistent", False),
                    soft_markers=getattr(spec, "soft_markers", None),
                    soft_grace=getattr(spec, "soft_grace", 0.0))

    def run(self):
        for proc in self.base:
            proc.start()
        if self.voice_procs:
            log.info("语音常驻组随开机启动（%s）：模型加载+预热在后台做，按语音键只开闸",
                     ", ".join(p.name for p in self.voice_procs))

        try:
            self.apply_bindings(CFG.get("buttons"), persist=False)
        except ValueError as exc:              # 配置被手改坏也不能起不来
            log.error("按键绑定不合法（%s），改用默认 22/16/26", exc)
            self.apply_bindings(mbconfig.DEFAULTS["buttons"], persist=False)
        threading.Thread(target=self._reaper, daemon=True).start()
        log.info("buttons ready: %s", self._bind_desc())
        # 只监听 127.0.0.1 的控制接口，给独立网页服务调用，不对局域网暴露
        self.api = ControlServer(self, host="127.0.0.1",
                                 port=int(CFG["controller"]["api_port"]))
        self.api.start()

        self._startup_animation()

        while not self.done.is_set():
            if self.need_idle.is_set():
                self.need_idle.clear()
                if self._retry_after_image_timeout():
                    continue
                log.error("关键能力退出 -> 停掉当前模式，回到 idle")
                if self.voice_procs:          # 语音组是常驻的，回 idle 时得把闸关上
                    self._voice_gate(False)
                self._stop_active()
                self.mode = "idle"
                self._led((255, 0, 0) if self.last_result else None)
                if self._crash_restart:
                    self._crash_restart = False
                    # modes 的 key 是模式编号（语音=3），这里按名字找回来
                    key = next((k for k, v in self.modes.items() if v[0] == "voice"), None)
                    log.warning("语音崩了，2 秒后自动重启语音功能（半小时内第 %d 次）",
                                len(self._crash_times))
                    time.sleep(2.0)
                    try:
                        if key is None:
                            log.error("自动重启语音失败：找不到 voice 模式")
                        else:
                            self._switch(key)
                    except Exception as exc:
                        log.error("自动重启语音失败：%s", exc)
                    continue

            self._check_startup_timeout()

            bad = [p for p in self.active if p.failed]
            if bad:
                self._fail("%s：%s" % (bad[0].name, bad[0].fail_reason))

            try:
                mode = self.cmds.get(timeout=0.3)
            except queue.Empty:
                continue
            if mode is None:
                break
            try:
                self._switch(mode)
            except Exception as exc:                 # 状态机自身不能死
                log.exception("switch(%s) 失败: %s", mode, exc)

        self._shutdown()

    # ----------------------------- 按键 -----------------------------
    # ----------------------------- 按键绑定 -----------------------------
    def _mode_label(self, key):
        return MODE_META.get(key, ("key=%s" % key, ""))[0]

    def _pin_name(self, pin):
        label = mbconfig.PIN_LABELS.get(pin)
        return "%s键 BCM %d" % (label, pin) if label else "BCM %d" % pin

    def _pin_short(self, pin):
        label = mbconfig.PIN_LABELS.get(pin)
        return "%s(%d)" % (label, pin) if label else "BCM %d" % pin

    def _bind_desc(self):
        if not self.bindings:
            return "(没有绑定按键)"
        return " ".join("%s=%s" % (self._pin_short(p), self._mode_label(m))
                        for p, m in sorted(self.bindings.items()))

    def bindings_state(self):
        return {
            "bindings": [{"pin": p, "mode": m} for p, m in sorted(self.bindings.items())],
            "modes": [{"key": k, "name": n, "label": MODE_META.get(k, (n, ""))[0]}
                      for k, (n, _specs, _color) in self.modes.items()],
            "pin_range": [mbconfig.BIND_PIN_MIN, mbconfig.BIND_PIN_MAX],
            "pin_labels": {str(p): v for p, v in mbconfig.PIN_LABELS.items()},
        }

    def apply_bindings(self, pairs, persist=True):
        """校验并立即生效；有冲突抛 ValueError，当前绑定保持不变。

        监听线程按【引脚】常驻，改绑只更新 pin -> mode 映射：
        Hobot 的 GPIO.wait_for_edge(timeout=...) 超时后不会返回（内部 epoll 一直
        轮询），所以线程停不下来；一旦为了改绑去“停线程/cleanup 引脚”，旧线程就会
        和新线程抢同一根引脚，表现就是改绑之后按键再也点不动。
        """
        wanted = {}
        for item in pairs or []:
            try:
                pin = int(item["pin"])
                mode = int(item["mode"])
            except (TypeError, ValueError, KeyError, IndexError):
                raise ValueError("绑定项需要 pin / mode 两个整数")
            if mode not in self.modes:
                raise ValueError("没有 key=%d 这个功能" % mode)
            if not (mbconfig.BIND_PIN_MIN <= pin <= mbconfig.BIND_PIN_MAX):
                raise ValueError("BCM %d 超出可用范围（%d-%d）"
                                 % (pin, mbconfig.BIND_PIN_MIN, mbconfig.BIND_PIN_MAX))
            if pin in wanted:
                raise ValueError("%s 不能同时绑定「%s」和「%s」"
                                 % (self._pin_name(pin), self._mode_label(wanted[pin]),
                                    self._mode_label(mode)))
            wanted[pin] = mode

        # 1) 先让已有线程看到新映射（线程每轮都重新读 self.pin_mode）
        self.pin_mode = dict(wanted)
        # 2) 没监听过的引脚补一个常驻线程；解绑的引脚线程留着，只是不再响应
        for pin in sorted(wanted):
            if pin in self.pin_threads:
                continue
            try:
                GPIO.setup(pin, GPIO.IN)
            except Exception as exc:
                log.error("按键 %s 初始化失败: %s", self._pin_short(pin), exc)
                continue
            th = threading.Thread(target=self._edge, args=(pin,), daemon=True)
            self.pin_threads[pin] = th
            th.start()
        self.bindings = dict(wanted)
        if persist:
            mbconfig.set_bindings([{"pin": p, "mode": m} for p, m in sorted(wanted.items())])
        log.info("按键绑定: %s", self._bind_desc())
        return self.bindings

    def _edge(self, pin):
        """一根引脚一个常驻线程：阻塞等下降沿，按下后查当前绑定的功能。

        用不带超时的 wait_for_edge（有 timeout 的版本超时后不返回，还会空转），
        进程退出时线程随 daemon 一起结束，GPIO 由 main() 统一 cleanup。
        """
        log.info("按键 %s 监听已启动", self._pin_short(pin))
        while not self.done.is_set():
            if self.pin_mode.get(pin) is None:
                time.sleep(0.2)                 # 当前没绑定：留着线程，别去碰引脚
                continue
            try:
                GPIO.wait_for_edge(pin, GPIO.FALLING)
            except Exception as exc:
                if self.done.is_set():
                    return
                log.warning("按键 %s 监听异常: %s（500ms 后重试）",
                            self._pin_short(pin), exc)
                time.sleep(0.5)
                continue
            if self.done.is_set() or self.pin_mode.get(pin) is None:
                continue
            time.sleep(0.3)                     # 消抖，不持任何锁
            mode = self.pin_mode.get(pin)       # 消抖期间可能又被改绑
            if mode is not None and not self.done.is_set():
                self.request_mode(mode)

    # ----------------------------- 网页控制台 -----------------------------
    def mode_key(self, name):
        if not name:
            return None
        if name.isdigit():
            key = int(name)
            return key if key in self.modes else None
        for key, (mode_name, _specs, _color) in self.modes.items():
            if mode_name == name:
                return key
        return None

    def _voice_ready(self):
        """语音模式：问候播完、麦克风已打开才算真能说话（voice_web 的 voice_ready）。
        进程起来不算数 —— 思必驰识别要后台加载约 1 分半，这段时间说话等于白说。"""
        now = time.time()
        if now - self._vr_ts < 1.0:
            return self._vr_val
        val = None
        try:
            import urllib.request
            with urllib.request.urlopen("http://127.0.0.1:8081/api/state", timeout=0.5) as resp:
                val = json.loads(resp.read().decode("utf-8")).get("voice_ready")
        except Exception:
            val = None
        self._vr_ts, self._vr_val = now, val
        return val

    def state(self):
        modes = []
        for key, (name, _specs, _color) in self.modes.items():
            label, icon = MODE_META.get(key, (name, "•"))
            hint = ""
            if self.mode == name and self.stopping == key:
                caps = [{"name": p.name, "state": self._cap_state(p),
                         "pid": p.p.pid if p.p else None} for p in self.active]
                status, detail = "stopping", ""
            elif self.mode == name:
                caps = [{"name": p.name, "state": self._cap_state(p),
                         "pid": p.p.pid if p.p else None} for p in self.active]
                if any(c["state"] == "dead" for c in caps):
                    bad = [p for p in self.active if p.failed or not p.alive()]
                    if bad:
                        status = "failed"
                        detail = bad[0].fail_reason or ("%s 意外退出" % bad[0].name)
                    else:
                        status, detail = "failed", "进程意外退出"
                elif caps and all(c["state"] == "ready" for c in caps):
                    status, detail = "ready", ""
                    if key == 3 and self._voice_ready() is not True:
                        # 进程都在了，但识别引擎还在加载/问候还没播：不算启动成功
                        status = "starting"
                        # 开场白可在「配置 -> 功能配置 -> 语音对话」里改，留空就不说
                        greeting = str(voice_cfg().get("cute_words") or "").strip()
                        hint = ("识别引擎加载中（约 1 分钟），加载完会自动说"
                                "「%s」，听到问候再说话" % greeting) if greeting else \
                               "识别引擎加载中（约 1 分钟），加载完就能开口"
                        # audio 进程起来了不等于能识别：思必驰模型在 audio 里
                        # 后台异步加载。把这一颗也标成加载中，别让人以为"三个都绿了"。
                        for c in caps:
                            if c["name"] == "audio":
                                c["state"] = "waiting"
                                c["name"] = "audio · 识别加载中"
        
                else:
                    status, detail = "starting", ""
            elif self.last_result and self.last_result.get("mode") == name:
                caps, status = [], "failed"
                detail = self.last_result.get("detail", "")
            else:
                caps, status, detail = [], "idle", ""
                if self.pending == key:
                    status = "starting"      # 已在切换流程里，进程还没起来
                elif self.stopping == key:
                    status = "stopping"      # 旧进程正在收尾（相机/驱动还没释放完）
                elif key == 3 and self.voice_procs:
                    # 常驻组开机就在加载：卡片显示"待命"或"加载中"，点一下就开闸
                    if all(self._cap_state(p) == "ready" for p in self.voice_procs):
                        hint = "常驻待命 · 点一下立即开始"
                    else:
                        hint = "模型加载/预热中 · 就绪后点一下立即开始"
            modes.append({"key": key, "name": name, "label": label, "icon": icon,
                          "status": status, "detail": detail, "caps": caps,
                          "hint": hint,
                          # 该功能点亮灯带用的 RGB（前端画小圆点用）
                          "color": list(_color) if _color else None,
                          "pins": sorted(p for p, m in self.bindings.items() if m == key)})
        return {"mode": self.mode, "modes": modes,
                "pin_labels": {str(p): v for p, v in mbconfig.PIN_LABELS.items()},
                "uptime": round(time.time() - self.t_boot, 1)}

    # ----------------------------- 状态机 -----------------------------
    def _led(self, color=None):
        if self.strip is None or not CFG["controller"]["led"]:
            return
        try:
            with self.led_lock:
                if color is None:
                    self.strip.clear()
                else:
                    self.strip.set_all_same_color(*color)
        except Exception as exc:
            log.warning("led update failed: %s", exc)

    def request_mode(self, mode):
        """网页/按键的统一入口：先把卡片状态改过来再排队。

        关掉一个功能时进程收尾要好几秒（相机/音频驱动释放），主循环会一直卡在
        _stop_active() 里；如果等它空闲了才处理下一条命令，这期间新功能的卡片
        还显示"未启动"，用户会以为没点上。所以在这里立刻把 pending/stopping 标好。
        """
        if mode not in self.modes:
            return False
        name = self.modes[mode][0]
        if self.mode == name:                 # 再按一次 = 关闭
            self.stopping = mode
        else:
            self.pending = mode
            self.last_result = None
        self.cmds.put(mode)
        return True

    def _switch(self, mode):
        # 网页里可能刚改过配置（后端/本地模型/音量…），这里重算一遍能力表：
        # 「保存并重启语音功能」走的就是 stop + start，重新 build 后命令行才是新的。
        self.modes = build_modes()
        name, specs, color = self.modes[mode]
        resident = bool(self.voice_procs) and mode == 3
        if resident and self.mode != name and voice_backend() != self.voice_backend_built:
            # 语音常驻：进程开机就起来了，改了后端要重建常驻组（不然还是旧进程）
            log.info("语音后端改为 %s，重建常驻语音组", voice_backend())
            self._voice_gate(False)
            for proc in list(self.voice_procs):
                proc.stop()
            self.base = [p for p in self.base if p not in self.voice_procs]
            self.active = [p for p in self.active if p not in self.voice_procs]
            self.voice_procs = [self._make_proc(spec) for spec in specs]
            self.voice_backend_built = voice_backend()
            self.base.extend(self.voice_procs)
            for proc in self.voice_procs:
                proc.start()

        if self.mode == name:                    # 再按一次 = 关
            log.info("toggle off %s", name)
            self.mode = "idle"                   # 先摘掉当前模式，停的时候别显示成“启动失败”
            if self.pending == mode:             # 只清自己的；别把用户刚点的新功能清掉
                self.pending = None
            self.last_result = None
            self.stopping = mode
            if resident:
                self._voice_gate(False)          # 常驻：只关闸，进程/模型留着
            try:
                self._stop_active()
            finally:
                self.stopping = None
            self._led()
            if resident:
                log.info("语音已关闭，常驻组继续待命（模型不再重复加载）")
            prefetch_voice_models("空闲")         # 若缓存被回收，趁空闲补回去
            return

        prev = self.mode
        log.info("switch %s -> %s", prev, name)
        if self.voice_procs and name != "voice":
            self._voice_gate(False)              # 切去别的功能：先让语音闭嘴
        cancel_voice_prefetch()                  # 开机预热还没读完时，先把带宽让给要启动的功能
        # 先摘掉“当前模式”再停旧进程：停的过程中旧进程在陆续退出，如果这时还认为
        # 它是当前模式，状态判定里的“有进程 dead”就会把它显示成启动失败；停完到新
        # 模式起来之前又会显示成启动中。现在改成：旧卡片显示“停止中”→回到空闲，
        # 新卡片立刻显示“启动中”（pending）。
        self.mode = "idle"
        self.pending = mode                      # 新卡片立刻显示“启动中”，别让用户以为没点上
        self.last_result = None
        self.stopping = self.mode_key(prev) if prev != "idle" else None
        try:
            self._stop_active()
        finally:
            self.stopping = None
        if prev != "idle" and MODE_SETTLE > 0:
            time.sleep(MODE_SETTLE)              # 等相机/驱动把上一路彻底释放
        self.need_idle.clear()                   # 刚停掉的旧组不要影响新模式

        if not self._ensure_memory(name):
            return

        if resident:
            self._start_voice_resident(name, color)
            return

        self.start_at = time.time()
        self._led(color)

        procs = []
        try:
            for spec in specs:
                proc = self._make_proc(spec)
                proc.start()
                procs.append(proc)
        except Exception as exc:
            log.exception("%s 启动失败: %s", name, exc)
            for proc in procs:
                proc.stop()
            self.active = []
            self.mode = "idle"
            self.pending = None
            self.last_result = {"mode": name, "detail": str(exc), "at": time.time()}
            self._led((255, 0, 0))
            return

        self.active = procs
        self.mode = name
        self.pending = None
        log.info("%s 启动中: %s", name, ", ".join(p.name for p in procs))

    # ----------------------------- 语音常驻 -----------------------------
    def _voice_gate(self, on):
        ok = self.gate.set_enabled(on)
        log.info("语音开关 -> %s（%s）", "开" if on else "关", "成功" if ok else "失败")
        return ok

    def _wait_voice_ready(self, timeout, poll=0.5):
        """等开机就起来的常驻组把模型加载 + 预热做完；期间若进程挂了就拉一把。"""
        t0 = time.time()
        notified = False
        while time.time() - t0 < timeout:
            if self.done.is_set():
                return False, "控制器正在退出"
            bad = [p for p in self.voice_procs if p.failed]
            if bad:
                return False, "%s：%s" % (bad[0].name, bad[0].fail_reason or "启动失败")
            if all(self._cap_state(p) == "ready" for p in self.voice_procs):
                return True, ""
            if not notified:
                left = timeout
                log.info("语音常驻组还在加载模型/预热，等它完成后再开始（最多 %.0fs）", left)
                notified = True
            for proc in self.voice_procs:              # 进程没起来/被重启中 → 拉一把
                if proc.p is None or not proc.alive():
                    proc.start()
            time.sleep(poll)
        return False, "等待模型加载/预热超时（>%.0fs）" % timeout

    def _start_voice_resident(self, name, color):
        wait_s = float(CFG["controller"]["voice_start_timeout"])
        t0 = time.time()
        ok, detail = self._wait_voice_ready(wait_s)
        if ok and not self._voice_gate(True):
            # 服务超时时请求可能已经送达，尽力关闸，不能把失败显示成就绪。
            self._voice_gate(False)
            ok, detail = False, "常驻语音开关启用失败，请检查音频服务后重试"
        if not ok:
            self.pending = None
            self.mode = "idle"
            self.last_result = {"mode": name, "detail": detail, "at": time.time()}
            self._led((255, 0, 0))
            log.error("voice 失败: %s", detail)
            return
        waited = time.time() - t0
        self.active = list(self.voice_procs)           # 认领常驻组（切走时不会被杀）
        self.mode = name
        self.pending = None
        self.start_at = time.time()
        self._led(color)
        log.info("voice 就绪（常驻组，等待 %.1fs，无需重新加载模型）", waited)

    IMAGE_TIMEOUT_MARKERS = ("has not received image for more than",
                             "Websocket did not receive image data")

    def _retry_after_image_timeout(self):
        """相机冷启动慢（i2c 认 EEPROM + gdc 标定要 3~5 秒），hobot_codec 里
        写死的 5 秒看门狗会先炸掉，报 "has not received image for more than
        5 seconds"。这时图像栈其实没坏，第二次启动相机已经热了就能起来，所以
        原地自动重试一次；30 秒内又失败就认输回 idle。
        """
        if self.mode == "idle":
            return False
        bad = [p for p in self.active if p.failed and p.fail_reason
               and any(m in p.fail_reason for m in self.IMAGE_TIMEOUT_MARKERS)]
        if not bad:
            return False
        name = self.mode
        now = time.time()
        if now - self.retry_at.get(name, 0.0) < 30.0:
            return False
        self.retry_at[name] = now
        key = self.mode_key(name)
        log.warning("%s 图像流超时（相机冷启动慢），自动重试一次", name)
        try:
            self._stop_active()
        finally:
            self.mode = "idle"
        self.last_result = None
        if MODE_SETTLE > 0:
            time.sleep(MODE_SETTLE)
        self.cmds.put(key)
        return True

    def _stop_active(self):
        if not self.active:
            return
        # 常驻能力（语音组）切走时不杀：留在 self.base 里继续跑，模型不重复加载
        procs = [p for p in self.active if not getattr(p, "persistent", False)]
        kept = [p for p in self.active if getattr(p, "persistent", False)]
        self.active = []
        if kept:
            log.info("常驻组保留: %s", ", ".join(p.name for p in kept))
        if not procs:
            return
        names = ", ".join(p.name for p in procs)
        t0 = time.time()
        for proc in reversed(procs):
            proc.stop()
        log.info("stopped [%s] in %.1fs", names, time.time() - t0)

    # ----------------------------- 状态判定 -----------------------------
    def _cap_state(self, proc):
        """ready / waiting / dead"""
        if proc.failed or not proc.alive():
            return "dead"
        if proc.ready_at is not None:
            return "ready"
        if not proc.has_marker and time.time() - proc.t_start >= proc.ready_after:
            return "ready"               # 无就绪标记的能力：稳定运行一段时间视为就绪
        return "waiting"

    def _check_startup_timeout(self):
        if self.mode == "idle" or not self.active:
            return
        limit = STARTUP_TIMEOUT.get(self.mode, 60.0)
        if time.time() - self.start_at <= limit:
            return
        if all(self._cap_state(p) == "ready" for p in self.active):
            return
        self._fail("启动超时（>%.0fs）" % limit)

    def _ensure_memory(self, name):
        """相机 + BPU 功能启动前先要内存；不够就先把 page cache 让出来，
        还不够就干脆不启动。真让内核 OOM 的话是整块板子卡死（连 SSH 都断），
        比卡片报一次「内存不足」严重得多。"""
        need = MODE_MEM_MB.get(name)
        if not need:
            return True
        avail = mem_available_mb()
        if avail >= need:
            return True
        log.info("%s 启动前释放 page cache（可用 %.0f MB，需要 %.0f MB）", name, avail, need)
        drop_caches()
        avail = mem_available_mb()
        if avail >= need:
            return True
        detail = ("内存不足：可用 %.0f MB，至少需要 %.0f MB。"
                  "先关掉语音/其他功能，或把桌面上没用的窗口关掉再试" % (avail, need))
        log.error("%s 失败: %s", name, detail)
        self.pending = None
        self.mode = "idle"
        self.last_result = {"mode": name, "detail": detail, "at": time.time()}
        self._led((255, 0, 0))
        return False

    AUTO_RESTART_MAX = 3             # 半小时内最多自愈几次
    AUTO_RESTART_WINDOW = 1800.0
    AUTO_RESTART_MIN_UPTIME = 60.0   # 至少正常跑了这么久，才当“跑着跑着崩了”

    def _maybe_crash_restart(self, proc):
        """关键能力（尤其 audio）崩了：能自愈就自动重启一次语音模式，
        免得一崩就得用户自己再点一次。启动就失败的（<60s）不重启，那是配置问题。"""
        if self.mode != "voice":
            return
        up = time.time() - (proc.ready_at or proc.t_start or time.time())
        if up < self.AUTO_RESTART_MIN_UPTIME:
            log.warning("%s 启动 %.0fs 就退出，不自动重启", proc.name, up)
            return
        now = time.time()
        self._crash_times = [t for t in self._crash_times
                             if now - t < self.AUTO_RESTART_WINDOW]
        if len(self._crash_times) >= self.AUTO_RESTART_MAX:
            log.error("语音半小时内已崩 %d 次，不再自动重启", len(self._crash_times))
            return
        self._crash_times.append(now)
        self._crash_restart = True

    def _fail(self, detail):
        name = self.mode
        self.pending = None
        log.error("%s 失败: %s", name, detail)
        self.last_result = {"mode": name, "detail": detail, "at": time.time()}
        self.need_idle.set()
        self._led((255, 0, 0))

    # ----------------------------- 监督 -----------------------------
    def _reaper(self):
        while not self.done.is_set():
            for proc in list(self.base) + list(self.active):
                if proc.p is None or proc.alive() or proc.exit_reported:
                    continue
                proc.exit_reported = True
                # 等日志线程把最后几行（往往就是错误原因）读完再下结论
                for _ in range(10):
                    if proc.pump_done:
                        break
                    time.sleep(0.05)
                code = proc.p.returncode
                desc = _exit_desc(code)
                if proc.critical and proc in self.active:
                    log.error("关键能力 %s 退出 (%s)", proc.name, desc)
                    if proc.failed:
                        self._fail("%s：%s" % (proc.name, proc.fail_reason))
                    else:
                        self._fail("%s 异常退出 %s" % (proc.name, desc))
                    self._maybe_crash_restart(proc)
                else:
                    log.error("能力 %s 退出 (%s); restart in %.0fs",
                              proc.name, desc, proc.restart_delay)
                    threading.Timer(
                        proc.restart_delay,
                        lambda p=proc: None if self.done.is_set() else p.start(),
                    ).start()
            time.sleep(0.3)

    # ----------------------------- 收尾 -----------------------------
    def play_mp3(self, file, gain=10, card="plughw:0,0"):
        if os.environ.get("MAGICBOX_SKIP_STARTUP_SOUND") == "1":
            return True
        cmd = ["mpg123", "-a", card, "--gain", str(gain), file]
        try:
            p = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            threading.Thread(target=p.wait, daemon=True).start()   # 回收子进程，避免僵尸
            return True
        except FileNotFoundError:
            return False
        except Exception as exc:
            log.warning("启动 mpg123 失败：%s", exc)
            return False

    def _blink(self, color, times=10):
        for i in range(times):
            self._led(None if i % 2 == 0 else color)
            time.sleep(0.2)

    def _startup_animation(self):
        # 提示音与灯效是一组：播放成功闪白，失败闪黄
        # startup_sound 默认关闭（只闪灯）；在网页「参数」页打开后会播放 voice/wakeup.mp3
        if not CFG["controller"]["startup_sound"]:
            self._blink((255, 225, 255))
            return
        if self.play_mp3("/userdata/magicbox/voice/wakeup.mp3"):
            self._blink((255, 225, 255))
        else:
            self._blink((255, 225, 0))

    def _shutdown(self):
        log.info("shutting down")
        self._stop_active()
        for proc in self.base:
            proc.stop()
        if self.api is not None:
            self.api.stop()
        self._led()
        if self.strip is not None:
            try:
                with self.led_lock:
                    self.strip.close()
            except Exception:
                pass
        try:
            GPIO.cleanup()
        except Exception:
            pass


def main():
    GPIO.setmode(GPIO.BCM)
    GPIO.setwarnings(False)
    check_mipi_cam()

    ctl = Controller()
    if CFG["controller"].get("clear_logs_on_boot"):
        clear_old_logs()                   # 先清旧日志，本次启动之后的日志照常保留
    log.info("语音后端: %s", voice_backend())
    if not VOICE_RESIDENT:
        prefetch_voice_models("开机")      # 常驻模式由语音组自己加载模型，不用再读一遍

    def _term(signum, _frame):
        log.info("signal %d -> shutdown", signum)
        ctl.done.set()
        ctl.cmds.put(None)

    signal.signal(signal.SIGTERM, _term)
    signal.signal(signal.SIGINT, _term)

    def _voice(_signum, _frame):
        # 没有实体按键时的测试钩子：kill -USR1 <MainPID> 等同于按一次语音键
        log.info("SIGUSR1 -> 模拟语音键")
        ctl.cmds.put(3)

    signal.signal(signal.SIGUSR1, _voice)

    try:
        ctl.run()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
