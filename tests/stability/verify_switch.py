#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""MagicBox 只做 30 轮 stereo -> yolo -> vlm -> game 切换，不做 2 小时 soak。

仅用于已明确授权并确认独占设备的实机窗口。默认产物写到
MAGICBOX_TEST_ARTIFACTS（/userdata/magicbox-tests/stability），不写仓库。
"""
import sys
from pathlib import Path

sys.dont_write_bytecode = True
ROOT = Path(__file__).resolve().parents[2]

from _stability_common import main

if __name__ == "__main__":
    main(ROOT, with_soak=False)
