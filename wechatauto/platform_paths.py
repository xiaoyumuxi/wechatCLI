# -*- coding: utf-8 -*-
"""跨平台应用数据目录。"""
from __future__ import annotations

import os
import sys


def app_support_dir(app_name: str = "wechatauto-macos") -> str:
    """返回平台对应的应用状态目录。

    macOS 保持原有 ``~/Library/Application Support/<app_name>`` 不变；
    Windows 使用 ``%LOCALAPPDATA%\\<app_name>``。
    """
    if sys.platform == "win32":
        base = (os.environ.get("LOCALAPPDATA")
                or os.environ.get("APPDATA")
                or os.path.expanduser("~"))
        return os.path.join(base, app_name)
    return os.path.join(
        os.path.expanduser("~"), "Library", "Application Support", app_name)
