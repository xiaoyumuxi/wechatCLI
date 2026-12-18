# -*- coding: utf-8 -*-
"""Windows 平台辅助：DPAPI 密钥缓存、微信数据目录候选。

只在 Windows 分支调用；模块顶层不导入 win32com/winreg，便于在非 Windows
环境做单元测试或其他平台安全导入。
"""
from __future__ import annotations

import base64
import glob
import json
import os
import re
from typing import List, Optional

_KEY_CACHE_PREFIX = b"dpapi1:"


def protect_key_cache(payload: bytes) -> bytes:
    """用当前 Windows 用户的 DPAPI 保护密钥缓存。"""
    try:
        import win32crypt
        blob = win32crypt.CryptProtectData(
            payload, "wechatauto-keys", None, None, None, 0)
        return _KEY_CACHE_PREFIX + base64.b64encode(blob)
    except Exception:
        return payload


def unprotect_key_cache(raw: bytes) -> bytes:
    """解开 DPAPI 缓存；无前缀视为旧明文缓存。"""
    if not raw.startswith(_KEY_CACHE_PREFIX):
        return raw
    try:
        import win32crypt
        blob = base64.b64decode(raw[len(_KEY_CACHE_PREFIX):])
        _desc, payload = win32crypt.CryptUnprotectData(
            blob, None, None, None, 0)
        return payload
    except Exception:
        return b""


def stable_key_dirs() -> List[str]:
    """稳定密钥缓存目录（与旧 Windows 实现兼容）。"""
    dirs = []
    env = os.environ.get("WECHATAUTO_KEYS_DIR")
    if env:
        dirs.append(env)
    base = os.environ.get("LOCALAPPDATA") or os.environ.get("USERPROFILE")
    if base:
        dirs.append(os.path.join(base, "wechatauto_keys"))
    return dirs


def _abs_root(path: str) -> str:
    p = os.path.normpath(path or "")
    if re.match(r"^[A-Za-z]:$", p):
        p = p + os.sep
    return p


def extract_path_from_config(content: str) -> Optional[str]:
    content = (content or "").strip().lstrip("\ufeff")
    if not content:
        return None
    try:
        obj = json.loads(content)
        if isinstance(obj, dict):
            for key in ("dataDir", "data_dir", "fileSavePath", "savePath",
                        "path", "defaultFileSavePath"):
                v = obj.get(key)
                if isinstance(v, str) and v.strip():
                    return v.strip()
        elif isinstance(obj, list):
            for item in obj:
                if isinstance(item, str) and re.match(r"^[A-Za-z]:[\\/]", item):
                    return item
    except Exception:
        pass
    if re.match(r"^[A-Za-z]:[\\/]", content):
        return content
    m = re.search(r"[A-Za-z]:[\\/][^\s\x00-\x1f\"']+", content)
    if m:
        return _abs_root(m.group(0))
    return None


def config_candidates() -> List[str]:
    out = []
    for env in ("APPDATA", "LOCALAPPDATA"):
        base = os.environ.get(env, "")
        if base:
            out.extend([
                os.path.join(base, "Tencent", "xwechat"),
                os.path.join(base, "Tencent", "xwechat", "config"),
                os.path.join(base, "Tencent", "WeChat"),
            ])
    return out


def registry_data_dirs() -> List[str]:
    try:
        import winreg
    except ImportError:
        return []
    dirs = []
    for hive, sub in (
        (winreg.HKEY_CURRENT_USER, r"Software\Tencent\xwechat"),
        (winreg.HKEY_CURRENT_USER, r"Software\Tencent\xwechat\config"),
        (winreg.HKEY_CURRENT_USER, r"Software\Tencent\WeChat"),
    ):
        try:
            key = winreg.OpenKey(hive, sub)
        except OSError:
            continue
        try:
            i = 0
            while True:
                try:
                    name, data, _ = winreg.EnumValue(key, i)
                except OSError:
                    break
                i += 1
                if not isinstance(data, str) or not data.strip():
                    continue
                low = name.lower()
                if "path" in low or "dir" in low or "save" in low:
                    dirs.append(data.strip())
        finally:
            winreg.CloseKey(key)
    return dirs


def _windows_documents_dir() -> Optional[str]:
    try:
        from pywintypes import error as ShellError
        from win32com.shell import shell
    except ImportError:
        return None
    try:
        return shell.SHGetKnownFolderPath(shell.FOLDERID_Documents)
    except (ShellError, OSError):
        return None


def data_root_candidates() -> List[str]:
    """按优先级返回可能包含账号目录的候选根（配置文件/注册表/文档/主目录）。"""
    out: List[str] = []
    # 1) 微信配置文件
    for cfg_dir in config_candidates():
        if not os.path.isdir(cfg_dir):
            continue
        for fp in glob.glob(os.path.join(cfg_dir, "*")):
            if os.path.isdir(fp):
                continue
            try:
                raw = open(fp, "r", encoding="utf-8").read(8192)
            except (UnicodeDecodeError, OSError):
                try:
                    raw = open(fp, "r", encoding="gbk").read(8192)
                except (UnicodeDecodeError, OSError):
                    continue
            path = extract_path_from_config(raw)
            if path:
                out.append(path)
    # 2) 注册表
    out.extend(registry_data_dirs())
    # 3) 当前用户文档与主目录
    userprofile = os.environ.get("USERPROFILE", "")
    documents = _windows_documents_dir()
    if documents:
        out.append(documents)
    if userprofile:
        out.append(os.path.join(userprofile, "Documents"))
        out.append(userprofile)
    return out
