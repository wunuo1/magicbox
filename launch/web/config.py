#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""MagicBox 统一配置：默认值 + 表单元数据 + 读写。

配置文件：launch/web/config.json（不存在时用默认值，保存时自动生成）
改动后需要重启对应服务才生效：
    控制器参数 -> systemctl restart magicbox-start
    网页参数   -> systemctl restart magicbox-web
"""

import json
import os

HERE = os.path.dirname(os.path.abspath(__file__))          # launch/web
ROOT = os.path.dirname(os.path.dirname(HERE))              # 工程根 /userdata/magicbox
PATH = os.path.join(HERE, "config.json")

DEFAULTS = {
    "controller": {
        "led": True,
        "startup_sound": False,
        "voice_start_timeout": 70.0,
        "api_port": 8091,
        # 语音常驻（默认关）：开 = 开机就把语音组拉起来加载模型并预热，按语音键只做
        # "开闸"，唤醒后秒回；代价是常驻 ~3 GB 内存、麦克风一直被占用。
        # 关 = 按语音键时才启动语音链路（默认行为）。
        "voice_resident": False,
        # 开机自动删除旧日志（默认关）：清 journal 归档段 + ROS 日志目录，只保留本次启动之后的
        "clear_logs_on_boot": False,
    },
    "voice": {
        "audio_device": "plughw:0,0",
        "llm_model": "config/qwen2.5-1.5b-instruct-q5_k_m.gguf",
        "cute_words": "你好，请问有什么可以帮你的吗？",
        "asr_model": "config/sense-voice-small-fp16.gguf",
        "tts_config": "dep/sherpa-onnx/matcha-icefall-zh-baker",
        # 音色引擎：matcha = 板上 sherpa-onnx（默认，单音色）；
        # speech_agent = 地瓜官方 speech_agent_tts（思必驰 xtts）离线引擎，
        # 多个音色、韵律更自然。SDK 没装/授权失败时 audio_io 自动退回 matcha。
        "tts_engine": "matcha",
        "tts_voice": "x_yezi_cpu5_10",
        "tts_speed": 75,
        "tts_pitch": 80,
        # 只有一套音色：思必驰这几个中文音色本身中英文都能读，
        # 那套高频偏闷的英文音色（x3_EnGam_*）已经不提供了。
        "tts_auto_lang": False,
        # 识别引擎：sensevoice = 板上原有的 sense-voice（默认，随语音功能一起加载）；
        # speech_agent = 地瓜官方 speech_agent_asr（思必驰离线引擎，识别更准，
        # 但要占 1GB 内存、启动时后台加载约 50s，加载完之前仍走 sense-voice）
        "asr_engine": "sensevoice",
        # 思必驰识别的加载策略：先等这么多秒（避开 qwen 加载期），
        # 且只剩不足这么多 MB 可用内存时不加载（继续用 sense-voice）
        "asr_warmup_delay": 5,
        "asr_min_free_mb": 1800,
        "kws_config": "dep/speech_agent_audio",
        "continuous_wake_mode": False,
        # 扬声器音量 0~100（voicehat 的功放没有 ALSA 音量控件，
        # 播放前按这个比例做软件增益；语音页右上角能实时拖）
        "speaker_volume": 100,
        # 对话用的大模型：local = 板上跑上面这个 gguf；cloud = 调 OpenAI 兼容接口
        # （改完要重启一次语音功能，本地/云端是两个不同的节点进程）
        "backend": "local",
        "cloud": {
            # 兼容 /v1/chat/completions；填到 /v1 就行
            "base_url": "https://api.openai.com/v1",
            "api_key": "",
            "model": "gpt-4o-mini",
            "timeout": 60,
            # 语音回答本来就短，给大了反而容易让推理型模型先写一长段思考
            "max_tokens": 1024,
        },
        # 断句时间（毫秒）：说完之后静默这么久就算一句说完。
        # 说太快/句子被切碎就调大，反应慢就调小；控制台「效果展示」页可实时调
        "end_silence_ms": 250,
        # 带着最近几轮上下文提问（0 = 每次都是新话题）
        "history_turns": 3,
        # 人设：本地和云端都生效；留空用内置默认（短句、口语、适合朗读）
        "system_prompt": "",
    },
    "web": {
        "port": 8090,
    },
    # 视觉问答：model 是 vlm_models.py 里的模型 id，可在「配置」页下载/切换
    "vlm": {
        "model": "internvl3-1b",
        "prompt": "请用一句中文描述画面内容。",
        "llm_threads": 6,
        # 对话页的快捷提问按钮（每行一条）
        "presets": ["描述一下画面。", "画面里有几个人？",
                    "画面里最显眼的东西是什么颜色？"],
        # 喂给模型的人设/指令（本地和云端都生效）
        "system_prompt": "你是一个中文视觉助手，请用简体中文回答。",
        # backend: local = 板上跑模型；cloud = 调云端大模型（OpenAI 兼容接口）
        "backend": "local",
        "cloud": {
            "base_url": "https://api.openai.com/v1",
            "api_key": "",
            "model": "gpt-4o-mini",
            "timeout": 60,
            # 推理型模型（deepseek-flash 之类）会先写思考再写正文，给小了会截断
            "max_tokens": 4096,
        },
    },
    # 手势控制：两只手臂舵机的初始位置（Hobot.GPIO ChangeDutyCycle 的占空比
    # 0~100，50Hz 下 1% ≈ 0.2ms 脉宽）。所有动作都是在这两个值上加减，所以调这里
    # 相当于给两只舵机调零；机器人装配差异会让两只手臂的合适值不一样。
    "gesture": {
        "left_duty": 9.0,
        "right_duty": 7.0,
    },
    "yolo": {
        # 模型/阈值都在这个 json 里（model_file、score_threshold…），改完重启控制器生效。
        # 名字别和 dnn_node_example 自带的 workconfig 重名：它的 launch 会把
        # /opt/tros/humble/lib/dnn_node_example/config 整个 cp 到当前目录，同名会被覆盖。
        "workconfig": "config/yolo26s_workconfig.json",
        # 相机输出尺寸：dnn_example_image_width / dnn_example_image_height
        "width": 960,
        "height": 544,
    },
    # 物理按键 -> 功能 key（功能表在 start.py 的 MODE_META / build_modes）
    "buttons": [{"pin": 22, "mode": 1}, {"pin": 16, "mode": 2}, {"pin": 26, "mode": 4}],
}

# 可绑定的 BCM 引脚范围（树莓派/RDK 40pin 里 0-27 是 GPIO）
BIND_PIN_MIN, BIND_PIN_MAX = 0, 27

# 板子上三个物理按键的叫法：左 / 中 / 右
PIN_LABELS = {22: "左", 16: "中", 26: "右"}

# 网页「参数」页按这个渲染表单，写回时也按这个校验；不在这里的 key 一律拒绝
SCHEMA = [
    # 网页「配置」页只保留这一个开关；其余参数仍可手改 config.json（DEFAULTS 里全都在）
    {"path": "controller.startup_sound", "label": "开机提示音", "type": "bool",
     "help": "关闭后开机只闪灯不出声"},
    {"path": "controller.clear_logs_on_boot", "label": "开机自动删除旧日志", "type": "bool",
     "help": "开启后每次控制器启动（含开机、含\"保存并重启控制器\"）清空 journal 归档和 ROS 日志目录，只保留本次启动之后的日志"},
    # 下面两条不在「运行参数」页渲染（pane 字段非空 -> 由「功能配置 -> 手势控制」
    # 单独渲染），但写回时仍按这里校验类型和范围
    {"path": "gesture.left_duty", "label": "左臂初始位置", "type": "number",
     "min": 2.5, "max": 12.5, "step": 0.1, "pane": "gesture",
     "help": "左臂舵机静止时的占空比（默认 9.0，1% ≈ 0.2ms 脉宽）"},
    {"path": "gesture.right_duty", "label": "右臂初始位置", "type": "number",
     "min": 2.5, "max": 12.5, "step": 0.1, "pane": "gesture",
     "help": "右臂舵机静止时的占空比（默认 7.0，1% ≈ 0.2ms 脉宽）"},
    # 断句时间：滑块在「效果展示」页（语音对话模式），不在这里渲染
    {"path": "voice.end_silence_ms", "label": "断句时间", "type": "number",
     "min": 100, "max": 2000, "step": 10, "pane": "view",
     "help": "说完后静默多久算一句话（毫秒）"},
    # 开场白：在「功能配置 -> 语音对话 -> 对话设定」里改；留空 = 启动后不说话
    {"path": "voice.cute_words", "label": "开场白", "type": "text",
     "pane": "voice", "allow_empty": True, "max_len": 200,
     "help": "语音功能启动后说的第一句话；留空就不说"},
]

_INDEX = {f["path"]: f for f in SCHEMA}


def _merge(base, override):
    out = dict(base)
    for key, value in (override or {}).items():
        if isinstance(value, dict) and isinstance(base.get(key), dict):
            out[key] = _merge(base[key], value)
        else:
            out[key] = value
    return out


def load():
    data = {}
    if os.path.exists(PATH):
        try:
            with open(PATH, encoding="utf-8") as fp:
                data = json.load(fp)
        except Exception:
            data = {}
    return _merge(DEFAULTS, data if isinstance(data, dict) else {})


def get(cfg, path, default=None):
    cur = cfg
    for part in path.split("."):
        if not isinstance(cur, dict) or part not in cur:
            return default
        cur = cur[part]
    return cur


def abspath(value):
    """配置里的相对路径一律相对 /userdata/magicbox。"""
    value = os.path.expanduser(str(value))
    return value if os.path.isabs(value) else os.path.join(ROOT, value)


def _coerce(field, value):
    kind = field["type"]
    if kind == "bool":
        if isinstance(value, bool):
            return value
        text = str(value).strip().lower()
        if text in ("true", "1", "on", "yes"):
            return True
        if text in ("false", "0", "off", "no"):
            return False
        raise ValueError("%s 需要布尔值" % field["path"])
    if kind == "number":
        try:
            num = float(value)
        except (TypeError, ValueError):
            raise ValueError("%s 需要数字" % field["path"])
        if field.get("min") is not None and num < field["min"]:
            raise ValueError("%s 不能小于 %s" % (field["path"], field["min"]))
        if field.get("max") is not None and num > field["max"]:
            raise ValueError("%s 不能大于 %s" % (field["path"], field["max"]))
        return int(num) if float(num).is_integer() else num
    text = str(value if value is not None else "").strip()
    if field.get("max_len"):
        text = text[:int(field["max_len"])]
    if not text and not field.get("allow_empty"):
        raise ValueError("%s 不能为空" % field["path"])
    return text


def save(cfg):
    tmp = PATH + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fp:
        json.dump(cfg, fp, ensure_ascii=False, indent=2)
        fp.write("\n")
    os.replace(tmp, PATH)


def apply_patch(cfg, patch):
    """按 SCHEMA 校验后写盘，返回新配置。patch: {path: value}"""
    new = json.loads(json.dumps(cfg))
    for path, value in (patch or {}).items():
        field = _INDEX.get(path)
        if field is None:
            raise ValueError("未知参数：%s" % path)
        value = _coerce(field, value)
        parts = path.split(".")
        cur = new
        for part in parts[:-1]:
            cur = cur.setdefault(part, {})
        cur[parts[-1]] = value
    save(new)
    return new


def _public_values(cfg):
    """只暴露 SCHEMA 中网页表单需要的字段，避免把云端 Key 等配置下发给浏览器。"""
    out = {}
    for field in SCHEMA:
        parts = field["path"].split(".")
        cur = cfg
        for part in parts:
            if not isinstance(cur, dict) or part not in cur:
                cur = None
                break
            cur = cur[part]
        if cur is None:
            continue
        dst = out
        for part in parts[:-1]:
            if not isinstance(dst.get(part), dict):
                dst[part] = {}
            dst = dst[part]
        dst[parts[-1]] = cur
    return out


def public():
    return {"schema": SCHEMA, "values": _public_values(load()), "path": PATH}


def normalize_bindings(items):
    """校验按键绑定列表 -> [{"pin": 22, "mode": 1}, ...]；不合法抛 ValueError。"""
    out = []
    for item in items or []:
        if not isinstance(item, dict):
            raise ValueError("绑定项格式错误：%r" % (item,))
        try:
            pin = int(item.get("pin"))
            mode = int(item.get("mode"))
        except (TypeError, ValueError):
            raise ValueError("绑定项需要 pin / mode 两个整数")
        if not (BIND_PIN_MIN <= pin <= BIND_PIN_MAX):
            raise ValueError("BCM %d 超出可用范围（%d-%d）"
                             % (pin, BIND_PIN_MIN, BIND_PIN_MAX))
        out.append({"pin": pin, "mode": mode})
    out.sort(key=lambda x: x["pin"])
    return out


def set_bindings(items):
    """按键绑定落到 config.json（先经过校验）。"""
    cfg = load()
    cfg["buttons"] = normalize_bindings(items)
    save(cfg)
    return cfg["buttons"]
