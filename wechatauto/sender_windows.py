# -*- coding: utf-8 -*-
"""Windows 微信 4.x 界面发送适配器（兼容 Mac 的 WeChatSender 接口）。

底层复用旧 Windows 实现的坐标/OCR/UIA 混合驱动 ``wechatauto.guia.WeChatGUI``；
仅在发送命令实际调用时才导入，读取路径不会触发任何界面操作。

注意：Windows 界面路径会激活微信窗口并使用键鼠/剪贴板；若目标环境无法
接受前台操作，请使用旧版 ``windows-legacy`` 分支或 native send 方案。
"""
from __future__ import annotations

import os
import threading
from typing import Dict, List, Optional, Tuple

from .exceptions import WechatautoError

_MAX_TEXT_LEN = 4096
_IMAGE_EXTS = {
    ".jpg", ".jpeg", ".png", ".gif", ".webp", ".bmp", ".heic", ".heif", ".tif", ".tiff",
}
_SEND_LOCK = threading.Lock()


def _resolve_contacts(db, who: str) -> List[dict]:
    try:
        hits = db.search_contact(who) or []
    except Exception:
        return []
    return [h for h in hits if isinstance(h, dict)]


def resolve_target(db, chat: str) -> Tuple[str, str]:
    who = (chat or "").strip()
    if not who:
        raise WechatautoError("缺少会话名")
    username = ""
    if who == "filehelper" or who.startswith("wxid_") or who.endswith("@chatroom"):
        username = who
    else:
        hits = _resolve_contacts(db, who)
        exact = [h for h in hits if who in (h.get("nick_name"), h.get("remark"))]
        if len(exact) > 1:
            raise WechatautoError("「%s」同时匹配多个联系人，请改用 wxid 或群号" % who)
        if len(exact) == 1:
            username = str(exact[0].get("username") or "")
        if not username:
            try:
                gid = db.group_name_to_id(who)
            except Exception:
                gid = None
            if gid:
                try:
                    gname = db.group_id_to_name(gid) if hasattr(db, "group_id_to_name") else None
                except Exception:
                    gname = None
                if not gname or gname == who:
                    username = gid
    if not username:
        raise WechatautoError("无法把「%s」解析成唯一会话，请改用 wxid 或群号" % who)
    try:
        display = str(db.get_nickname(username) or username)
    except Exception:
        display = username
    if not display:
        display = username
    conflicts = []
    for hit in _resolve_contacts(db, display):
        h_user = str(hit.get("username") or "")
        if not h_user or h_user == username:
            continue
        eff = str(hit.get("remark") or hit.get("nick_name") or h_user)
        if eff == display:
            conflicts.append(h_user)
    if conflicts:
        raise WechatautoError(
            "显示名「%s」同时对应多个会话，界面无法安全地区分，请先改名/备注"
            % display)
    return username, display


def validate_text(text: str) -> str:
    if not isinstance(text, str) or not text.strip():
        raise WechatautoError("发送文本不能为空")
    if "\x00" in text:
        raise WechatautoError("发送文本不能包含 NUL 字符")
    if len(text) > _MAX_TEXT_LEN:
        raise WechatautoError("发送文本过长（最多 %d 字符）" % _MAX_TEXT_LEN)
    return text


def validate_attachment(path: str, image_only: bool = False) -> Tuple[str, str, int]:
    if not isinstance(path, str) or not path.strip():
        raise WechatautoError("缺少附件路径")
    full = os.path.abspath(os.path.expanduser(path.strip()))
    if not os.path.isfile(full):
        raise WechatautoError("附件不存在或不是文件：%s" % path)
    if not os.access(full, os.R_OK):
        raise WechatautoError("没有读取附件的权限：%s" % path)
    name = os.path.basename(full)
    if not name:
        raise WechatautoError("附件文件名无效")
    if image_only and os.path.splitext(name)[1].lower() not in _IMAGE_EXTS:
        raise WechatautoError("不是支持的图片格式：%s" % name)
    try:
        size = os.path.getsize(full)
    except OSError as exc:
        raise WechatautoError("读取附件大小失败：%s" % exc)
    return full, name, int(size)


class WeChatSender:
    """Windows 界面发送器：包装 ``WeChatGUI``，接口与 Mac 的 WeChatSender 一致。"""

    def __init__(self, db=None, app_path: Optional[str] = None, timeout: float = 5.0):
        self.db = db
        self.app_path = app_path
        self.timeout = float(timeout)

    def _db(self):
        if self.db is None:
            from .db import WeChatDB
            self.db = WeChatDB()
        return self.db

    @staticmethod
    def _gui():
        from .guia import WeChatGUI
        try:
            return WeChatGUI()
        except Exception as exc:
            raise WechatautoError("初始化 Windows 微信界面失败：%s" % exc)

    @staticmethod
    def _check_response(resp, action: str) -> None:
        if not resp:
            message = ""
            if isinstance(resp, dict):
                message = resp.get("message") or ""
            raise WechatautoError("%s失败：%s" % (action, message or "界面操作未成功"))

    def send_text(self, chat: str, text: str, dry_run: bool = False) -> Dict[str, object]:
        db = self._db()
        username, display = resolve_target(db, chat)
        validate_text(text)
        if dry_run:
            return {
                "sent": False, "dry_run": True, "username": username,
                "display_name": display, "text": text,
                "previous_chat": None, "restored_previous": True,
            }
        if not _SEND_LOCK.acquire(timeout=max(1.0, self.timeout * 2)):
            raise WechatautoError("另一个界面发送操作正在进行")
        gui = None
        try:
            gui = self._gui()
            resp = gui.send_msg(text, display, verify=False)
            self._check_response(resp, "发送文本")
            return {
                "sent": True, "dry_run": False, "username": username,
                "display_name": display, "text": text,
                "previous_chat": None, "restored_previous": True,
            }
        finally:
            if gui is not None:
                try:
                    gui.release_foreground()
                except Exception:
                    pass
            _SEND_LOCK.release()

    def send_file(self, chat: str, path: str, dry_run: bool = False) -> Dict[str, object]:
        return self._send_attachment(chat, path, dry_run, image_only=False)

    def send_image(self, chat: str, path: str, dry_run: bool = False) -> Dict[str, object]:
        return self._send_attachment(chat, path, dry_run, image_only=True)

    def _send_attachment(self, chat: str, path: str, dry_run: bool,
                         image_only: bool) -> Dict[str, object]:
        db = self._db()
        username, display = resolve_target(db, chat)
        full, name, size = validate_attachment(path, image_only=image_only)
        base = {
            "kind": "image" if image_only else "file",
            "username": username, "display_name": display,
            "path": full, "file_name": name, "size": size,
        }
        if dry_run:
            return {
                **base, "sent": False, "dry_run": True,
                "previous_chat": None, "restored_previous": True,
            }
        if not _SEND_LOCK.acquire(timeout=max(1.0, self.timeout * 2)):
            raise WechatautoError("另一个界面发送操作正在进行")
        gui = None
        try:
            gui = self._gui()
            fn = gui.send_image if image_only else gui.send_file
            resp = fn(full, display, verify=False)
            self._check_response(resp, "发送图片" if image_only else "发送附件")
            return {
                **base, "sent": True, "dry_run": False,
                "previous_chat": None, "restored_previous": True,
            }
        finally:
            if gui is not None:
                try:
                    gui.release_foreground()
                except Exception:
                    pass
            _SEND_LOCK.release()

    def send_voice(self, chat: str, duration: float = 3.0,
                   dry_run: bool = False) -> Dict[str, object]:
        raise WechatautoError("Windows 暂不支持从麦克风直接录制发送语音条；可改用 send-voice <会话> <音频文件>")

    def send_voice_file(self, chat: str, path: str, dry_run: bool = False,
                        fallback: bool = True) -> Dict[str, object]:
        reason = "Windows 暂不支持虚拟麦克风语音条发送"
        if not fallback:
            raise WechatautoError(reason)
        result = self.send_file(chat, path, dry_run=dry_run)
        result.update({
            "fallback": "attachment",
            "fallback_reason": reason,
            "requested_kind": "voice",
        })
        return result

    def post_moment(self, text: str = "", images=None,
                    dry_run: bool = False) -> Dict[str, object]:
        raise WechatautoError("Windows 暂不支持发表朋友圈（旧实现已舍弃自绘朋友圈发表）")


__all__ = ["WeChatSender", "resolve_target", "validate_text", "validate_attachment"]
