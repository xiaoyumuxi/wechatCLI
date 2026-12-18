"""wechatauto —— 微信 4.x 本地数据读取与界面发送库（macOS / Windows）。

读路径：SQLCipher 数据库解密、消息/会话/联系人、媒体本地解密、朋友圈读取、
Listener 监听；macOS 用 ``wechatauto.macos_keys`` 提取密钥，Windows 从
Weixin.exe 进程内存只读扫描密钥。
可选发送：``WeChatSender`` 操作已登录的微信窗口发送文本/附件/图片/语音；
macOS 额外支持发表朋友圈，默认不会触发。
"""

from __future__ import annotations

import importlib
from typing import Any

from .param import WxParam, WxResponse, PROJECT_NAME
from .logger import wxlog
from .exceptions import NetWorkError, WechatautoError
from .utils.lock import LockManager, uilock

__version__ = "1.3.0.10"

# 导出名 -> (子模块, 属性名)；延迟到首次访问，避免 import wechatauto 拉起大模块。
_LAZY_ATTRS = {
    "WeChatDB": (".db", "WeChatDB"),
    "GroupMemberWatcher": (".db", "GroupMemberWatcher"),
    "Listener": (".db", "Listener"),
    "auto_detect_db_dir": (".db", "auto_detect_db_dir"),
    "list_accounts": (".db", "list_accounts"),
    "MediaDownloader": (".media", "MediaDownloader"),
    "AutoFileDownloader": (".auto_download", "AutoFileDownloader"),
    "RecallGuard": (".recall", "RecallGuard"),
    "MomentDB": (".moment", "MomentDB"),
    "MomentComment": (".moment", "MomentComment"),
    "MomentObserver": (".moment_observer", "MomentObserver"),
    "WeChatSender": (".sender", "WeChatSender"),
}


def __getattr__(name: str) -> Any:
    target = _LAZY_ATTRS.get(name)
    if target is None:
        raise AttributeError("module %r has no attribute %r" % (__name__, name))
    mod_name, attr = target
    mod = importlib.import_module(mod_name, __name__)
    value = getattr(mod, attr)
    globals()[name] = value
    return value


def __dir__():
    return sorted(set(globals()) | set(_LAZY_ATTRS) | set(__all__))


__all__ = [
    "WeChatDB",
    "GroupMemberWatcher",
    "Listener",
    "auto_detect_db_dir",
    "list_accounts",
    "MediaDownloader",
    "AutoFileDownloader",
    "RecallGuard",
    "MomentDB",
    "MomentComment",
    "MomentObserver",
    "WeChatSender",
    "WxParam",
    "WxResponse",
    "wxlog",
    "LockManager",
    "uilock",
    "WechatautoError",
    "NetWorkError",
    "PROJECT_NAME",
    "__version__",
]
