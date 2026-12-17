#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""支持的视觉问答（VLM）模型清单 + 本地文件管理。

每个模型放在 <MODEL_ROOT>/<id>/ 下，文件按原文件名保存。
hobot_llamacpp 只有两种 VLM 结构：
    model_type=1 -> SmolVLM 系列（SigLIP 视觉塔 + gguf 语言模型）
    model_type=0 -> InternVL 系列（InternViT 视觉塔 + Qwen2.5 gguf）

模型都来自 D-Robotics 的 GGUF-BPU 仓库，板子上访问 huggingface.co 不通，
默认走 hf-mirror.com（可用环境变量 MAGICBOX_VLM_MIRROR 覆盖）。
"""

import os
import shutil

HERE = os.path.dirname(os.path.abspath(__file__))          # launch/web
ROOT = os.path.dirname(os.path.dirname(HERE))              # 工程根 /userdata/magicbox
MODEL_ROOT = os.environ.get("MAGICBOX_VLM_DIR", os.path.join(ROOT, "dep", "vlm"))
MIRROR = os.environ.get("MAGICBOX_VLM_MIRROR", "https://hf-mirror.com").rstrip("/")

DEFAULT_ID = "internvl3-1b"

MODELS = [
    {
        "id": "internvl3-1b",
        "name": "InternVL3-1B (Q8)",
        "params": "1B",
        "model_type": 0,
        "repo": "D-Robotics/InternVL3-1B-Instruct-GGUF-BPU",
        "vit": "rdkx5/vit_model_int16_VL3_1B_Instruct_X5.bin",
        "gguf": "qwen2_5_q8_0_InternVL3_1B_Instruct.gguf",
        "size_mb": 1084,
        "needs_ion_mb": 800,
        "desc": "中文可答，这代最准；Q8 体积大、慢一些；需要 800 MB 以上 ION 内存",
    },
]

_BY_ID = {m["id"]: m for m in MODELS}

# 已下线的型号：旧配置里还选着它时自动落到 InternVL3-1B。
# - smolvlm2-500m / 256m：只支持英文（系统提示词管不住），中文问答没法用；
# - internvl2_5-1b：vit + Q4 语言塔那一对的视觉对齐太差（同一张图时而描述正确、
#   时而答「看不到图像」），交叉换件验证过是那对权重本身的问题。
# 细节见 app/ros_ws/src/magicbox_vlm/README.md。
LEGACY_IDS = {
    "smolvlm2-500m": "internvl3-1b",
    "smolvlm2-256m": "internvl3-1b",
    "internvl2_5-1b": "internvl3-1b",
}


ION_INFO = "/sys/kernel/debug/ion/heaps/all_heap_info"


def ion_total_mb():
    """cma_reserved（ION）堆总大小，单位 MB；读不到返回 None。

    hobot_llamacpp 加载视觉塔时要把模型整个搬进 BPU 可访问的内存，
    InternVL 的视觉塔 400+ MB，X5 默认 320 MB 的 ION 堆装不下会报
    hbrtErrorBPUMemAllocFail，所以按 needs_ion_mb 提前拦掉。
    """
    try:
        with open(ION_INFO) as fp:
            for line in fp:
                if "heap total size" in line:
                    return int(line.split()[-1]) // (1024 * 1024)
    except (OSError, ValueError):
        return None
    return None


def unavailable_reason(model, ion_mb=None):
    """本机跑不了这个模型的原因；能跑返回 None。"""
    need = int(model.get("needs_ion_mb") or 0)
    if not need:
        return None
    have = ion_total_mb() if ion_mb is None else ion_mb
    if have is None or have >= need:
        return None
    return "视觉塔需要约 %d MB BPU 内存，本机 ION 堆只有 %d MB" % (need, have)


def get(model_id):
    model = _BY_ID.get(model_id)
    if model is None:
        model = _BY_ID.get(LEGACY_IDS.get(model_id))
    return model


def model_dir(model):
    return os.path.join(MODEL_ROOT, model["id"])


def files_of(model):
    """[(下载 URL, 本地路径), ...]；顺序：先视觉塔，再语言模型。"""
    base = "%s/%s/resolve/main/" % (MIRROR, model["repo"])
    out = []
    for rel in (model["vit"], model["gguf"]):
        name = os.path.basename(rel)
        out.append((base + rel, os.path.join(model_dir(model), name)))
    return out


def local_paths(model):
    return [path for _url, path in files_of(model)]


def installed(model):
    for path in local_paths(model):
        try:
            if os.path.getsize(path) <= 0:
                return False
        except OSError:
            return False
    return True


def local_size(model):
    total = 0
    for path in local_paths(model):
        try:
            total += os.path.getsize(path)
        except OSError:
            pass
    return total


def remove(model):
    """删除本地文件；模型正在被选中时由调用方把关。"""
    path = model_dir(model)
    if os.path.isdir(path):
        shutil.rmtree(path)
        return True
    # 老版本把文件直接放在 dep/vlm 根目录，删除时一起清掉
    removed = False
    for _url, dest in files_of(model):
        if os.path.exists(dest):
            os.remove(dest)
            removed = True
    return removed


def migrate_legacy():
    """把早期直接放在 dep/vlm 根目录的模型文件挪进 <id>/ 子目录。"""
    model = get(DEFAULT_ID)
    target = model_dir(model)
    moved = False
    for _url, dest in files_of(model):
        legacy = os.path.join(MODEL_ROOT, os.path.basename(dest))
        if os.path.exists(legacy) and not os.path.exists(dest):
            os.makedirs(target, exist_ok=True)
            shutil.move(legacy, dest)
            moved = True
    return moved
