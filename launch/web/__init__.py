# -*- coding: utf-8 -*-
"""MagicBox 网页相关模块。

    api.py    控制器进程内的本地控制接口（127.0.0.1）
    app.py    独立网页服务（magicbox-web.service，0.0.0.0）
    static/   页面资源
"""

from .api import ControlServer  # noqa: F401
