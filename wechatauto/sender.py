# -*- coding: utf-8 -*-
"""macOS 微信 4.x 界面发送（可选的发送能力）。

只通过 macOS Accessibility API 操作已登录的微信窗口：

1. 优先在当前会话列表里点开目标会话；不在可见范围时后台滚动会话列表查找；
2. 打开会话并确认当前会话名一致、输入框为空；
3. 文本：写入聊天输入框并点击「发送」；
4. 附件/图片：后台在文件选择框的列视图里选择本地文件，确认附件进入输入框后发送；
5. 语音：点击「发语音」按钮用当前麦克风录制指定秒数，再点击「发送语音」。

默认使用 SkyLight 进程定向事件(``SLEventPostToPid``)和 AX 远程 token：鼠标点击、
键盘输入只投递给微信进程，并可读取其他桌面的微信窗口，不移动系统鼠标、不切换
用户当前桌面或前台应用。后台无法定位目标且微信不在前台时直接报错，避免切走桌面。
不注入微信进程、不修改 /Applications/WeChat.app、不写微信数据库。
需要给运行 Python 的终端授予「辅助功能」权限。接收仍由只读数据库读取和
:class:`wechatauto.db.Listener` 提供。
"""
from __future__ import annotations

import ctypes
import os
import re
import struct
import subprocess
import sys
import threading
import time
from typing import Dict, List, Optional, Tuple

from .exceptions import WechatautoError

_MAX_TEXT_LEN = 4096
_MAX_VOICE_SECONDS = 60.0
_UTF8 = 0x08000100  # kCFStringEncodingUTF8
_SEND_LOCK = threading.Lock()
_IMAGE_EXTS = {
    ".jpg", ".jpeg", ".png", ".gif", ".webp", ".bmp", ".heic", ".heif", ".tif", ".tiff",
}
_CMD_MASK = 1 << 20      # kCGEventFlagMaskCommand
_SHIFT_MASK = 1 << 17    # kCGEventFlagMaskShift

_CF = None
_AS = None
_CG = None
_SL = None
_LIBS_READY = False
_SL_READY = False
_HAS_AX_WINDOW_ID = False
_HAS_REMOTE_TOKEN = False
_ATTRS: Dict[str, int] = {}
_REMOTE_WINDOWS: Dict[int, List[int]] = {}


class _CGPoint(ctypes.Structure):
    _fields_ = [("x", ctypes.c_double), ("y", ctypes.c_double)]


class _CGSize(ctypes.Structure):
    _fields_ = [("width", ctypes.c_double), ("height", ctypes.c_double)]


def _ensure_libs() -> None:
    """延迟加载 macOS 框架，避免仅导入模块就依赖运行环境。"""
    global _CF, _AS, _CG, _LIBS_READY, _HAS_AX_WINDOW_ID, _HAS_REMOTE_TOKEN
    if _LIBS_READY:
        return
    if sys.platform != "darwin":
        raise WechatautoError("界面发送仅支持 macOS")
    try:
        _CF = ctypes.CDLL("/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation")
        _AS = ctypes.CDLL(
            "/System/Library/Frameworks/ApplicationServices.framework/ApplicationServices")
        _CG = ctypes.CDLL("/System/Library/Frameworks/CoreGraphics.framework/CoreGraphics")
    except OSError as exc:
        raise WechatautoError("加载 macOS Accessibility 框架失败: %s" % exc)
    p = ctypes.c_void_p
    u32 = ctypes.c_uint32
    i32 = ctypes.c_int32
    i64 = ctypes.c_long
    u64 = ctypes.c_ulong
    dbl = ctypes.c_double

    _CF.CFRelease.argtypes = [p]
    _CF.CFRelease.restype = None
    _CF.CFRetain.argtypes = [p]
    _CF.CFRetain.restype = p
    _CF.CFGetTypeID.argtypes = [p]
    _CF.CFGetTypeID.restype = u64
    _CF.CFStringGetTypeID.argtypes = []
    _CF.CFStringGetTypeID.restype = u64
    _CF.CFArrayGetTypeID.argtypes = []
    _CF.CFArrayGetTypeID.restype = u64
    _CF.CFBooleanGetTypeID.argtypes = []
    _CF.CFBooleanGetTypeID.restype = u64
    _CF.CFStringCreateWithCString.argtypes = [p, ctypes.c_char_p, u32]
    _CF.CFStringCreateWithCString.restype = p
    _CF.CFStringGetLength.argtypes = [p]
    _CF.CFStringGetLength.restype = i64
    _CF.CFStringGetMaximumSizeForEncoding.argtypes = [i64, u32]
    _CF.CFStringGetMaximumSizeForEncoding.restype = i64
    _CF.CFStringGetCString.argtypes = [p, ctypes.c_char_p, i64, u32]
    _CF.CFStringGetCString.restype = ctypes.c_bool
    _CF.CFArrayGetCount.argtypes = [p]
    _CF.CFArrayGetCount.restype = i64
    _CF.CFArrayGetValueAtIndex.argtypes = [p, i64]
    _CF.CFArrayGetValueAtIndex.restype = p
    _CF.CFBooleanGetValue.argtypes = [p]
    _CF.CFBooleanGetValue.restype = ctypes.c_bool
    _CF.CFDataCreate.argtypes = [p, ctypes.c_char_p, ctypes.c_long]
    _CF.CFDataCreate.restype = p

    _AS.AXIsProcessTrusted.argtypes = []
    _AS.AXIsProcessTrusted.restype = ctypes.c_bool
    _AS.AXUIElementCreateApplication.argtypes = [i32]
    _AS.AXUIElementCreateApplication.restype = p
    _AS.AXUIElementCopyAttributeValue.argtypes = [p, p, ctypes.POINTER(p)]
    _AS.AXUIElementCopyAttributeValue.restype = i32
    _AS.AXUIElementSetAttributeValue.argtypes = [p, p, p]
    _AS.AXUIElementSetAttributeValue.restype = i32
    _AS.AXValueGetValue.argtypes = [p, i32, p]
    _AS.AXValueGetValue.restype = ctypes.c_bool
    _AS.AXUIElementPerformAction.argtypes = [p, p]
    _AS.AXUIElementPerformAction.restype = i32
    _AS.AXUIElementGetPid.argtypes = [p, ctypes.POINTER(i32)]
    _AS.AXUIElementGetPid.restype = i32
    remote_token = getattr(_AS, "_AXUIElementCreateWithRemoteToken", None)
    if remote_token is not None:
        remote_token.argtypes = [p]
        remote_token.restype = p
        timeout_fn = getattr(_AS, "AXUIElementSetMessagingTimeout", None)
        if timeout_fn is not None:
            timeout_fn.argtypes = [p, ctypes.c_float]
            timeout_fn.restype = i32
            _HAS_REMOTE_TOKEN = True
    get_window = getattr(_AS, "_AXUIElementGetWindow", None)
    if get_window is not None:
        get_window.argtypes = [p, ctypes.POINTER(u32)]
        get_window.restype = i32
        _HAS_AX_WINDOW_ID = True

    _CG.CGEventSourceCreate.argtypes = [u32]
    _CG.CGEventSourceCreate.restype = p
    _CG.CGEventSourceSetLocalEventsSuppressionInterval.argtypes = [p, dbl]
    _CG.CGEventSourceSetLocalEventsSuppressionInterval.restype = None
    _CG.CGEventCreateMouseEvent.argtypes = [p, u32, _CGPoint, u32]
    _CG.CGEventCreateMouseEvent.restype = p
    _CG.CGEventSetIntegerValueField.argtypes = [p, u32, ctypes.c_int64]
    _CG.CGEventSetIntegerValueField.restype = None
    _CG.CGEventSetDoubleValueField.argtypes = [p, u32, dbl]
    _CG.CGEventSetDoubleValueField.restype = None
    _CG.CGEventCreateKeyboardEvent.argtypes = [p, ctypes.c_uint16, ctypes.c_bool]
    _CG.CGEventCreateKeyboardEvent.restype = p
    _CG.CGEventKeyboardSetUnicodeString.argtypes = [p, u64, ctypes.POINTER(ctypes.c_uint16)]
    _CG.CGEventKeyboardSetUnicodeString.restype = None
    _CG.CGEventSetType.argtypes = [p, u32]
    _CG.CGEventSetType.restype = None
    _CG.CGEventSetFlags.argtypes = [p, ctypes.c_uint64]
    _CG.CGEventSetFlags.restype = None
    _CG.CGEventPost.argtypes = [u32, p]
    _CG.CGEventPost.restype = None
    _CG.CGEventPostToPid.argtypes = [i32, p]
    _CG.CGEventPostToPid.restype = None
    _CG.CGEventSetWindowLocation.argtypes = [p, dbl, dbl]
    _CG.CGEventSetWindowLocation.restype = None
    _CG.CGEventSetLocation.argtypes = [p, _CGPoint]
    _CG.CGEventSetLocation.restype = None
    _CG.CGEventCreateScrollWheelEvent2.argtypes = [p, u32, u32, i32, i32, i32]
    _CG.CGEventCreateScrollWheelEvent2.restype = p
    _LIBS_READY = True


def _attr_key(name: str) -> int:
    ref = _ATTRS.get(name)
    if ref is None:
        raw = name.encode("utf-8")
        ref = _CF.CFStringCreateWithCString(None, raw, _UTF8)
        if not ref:
            raise WechatautoError("无法创建 Accessibility 属性名: %s" % name)
        _ATTRS[name] = ref
    return ref


def _release(ref) -> None:
    if ref:
        _CF.CFRelease(ref)


def _release_all(refs) -> None:
    for ref in refs or ():
        _release(ref)


def _cf_to_str(ref) -> str:
    if not ref or _CF.CFGetTypeID(ref) != _CF.CFStringGetTypeID():
        return ""
    length = _CF.CFStringGetLength(ref)
    max_size = _CF.CFStringGetMaximumSizeForEncoding(length, _UTF8) + 1
    if max_size <= 0:
        return ""
    buf = ctypes.create_string_buffer(max_size)
    if _CF.CFStringGetCString(ref, buf, max_size, _UTF8):
        return buf.value.decode("utf-8", "replace")
    return ""


def _copy_attr(element, name: str):
    value = ctypes.c_void_p()
    err = _AS.AXUIElementCopyAttributeValue(element, _attr_key(name), ctypes.byref(value))
    if err != 0:
        return None
    return value.value


def _get_str(element, name: str) -> str:
    ref = _copy_attr(element, name)
    if not ref:
        return ""
    try:
        return _cf_to_str(ref)
    finally:
        _release(ref)


def _get_bool(element, name: str) -> Optional[bool]:
    ref = _copy_attr(element, name)
    if not ref:
        return None
    try:
        if _CF.CFGetTypeID(ref) == _CF.CFBooleanGetTypeID():
            return bool(_CF.CFBooleanGetValue(ref))
        return None
    finally:
        _release(ref)


def _get_array(element, name: str) -> List[int]:
    arr = _copy_attr(element, name)
    if not arr:
        return []
    out: List[int] = []
    try:
        if _CF.CFGetTypeID(arr) != _CF.CFArrayGetTypeID():
            return []
        for i in range(_CF.CFArrayGetCount(arr)):
            child = _CF.CFArrayGetValueAtIndex(arr, i)
            if child:
                _CF.CFRetain(child)
                out.append(child)
    finally:
        _release(arr)
    return out


def _set_str(element, name: str, value: str) -> bool:
    raw = (value or "").encode("utf-8")
    ref = _CF.CFStringCreateWithCString(None, raw, _UTF8)
    if not ref:
        return False
    try:
        return _AS.AXUIElementSetAttributeValue(element, _attr_key(name), ref) == 0
    finally:
        _release(ref)


def _perform_action(element, action: str = "AXPress") -> bool:
    """执行原生 Accessibility 动作(如 AXPress)，不移动鼠标。"""
    return _AS.AXUIElementPerformAction(element, _attr_key(action)) == 0


def _get_point(element, name: str):
    ref = _copy_attr(element, name)
    if not ref:
        return None
    try:
        if name == "AXPosition":
            point = _CGPoint()
            if _AS.AXValueGetValue(ref, 1, ctypes.byref(point)):  # kAXValueCGPointType
                return point.x, point.y
        else:
            size = _CGSize()
            if _AS.AXValueGetValue(ref, 2, ctypes.byref(size)):  # kAXValueCGSizeType
                return size.width, size.height
        return None
    finally:
        _release(ref)


def _element_center(element) -> Optional[Tuple[float, float]]:
    pos = _get_point(element, "AXPosition")
    size = _get_point(element, "AXSize")
    if not pos or not size:
        return None
    x, y = pos
    w, h = size
    if w <= 0 or h <= 0:
        return None
    return x + w / 2.0, y + h / 2.0


def _all_elements(root, skip_subtrees=("chat_message_list", "session_list")) -> List[int]:
    """遍历 Accessibility 树；跳过消息列表/会话列表的大子树以降低开销。"""
    out = [root]
    _CF.CFRetain(root)
    idx = 0
    while idx < len(out):
        element = out[idx]
        idx += 1
        ident = _get_str(element, "AXIdentifier")
        if ident in skip_subtrees:
            continue
        for child in _get_array(element, "AXChildren"):
            out.append(child)
    return out


def _app_pid(app) -> Optional[int]:
    if not _AS:
        return None
    pid = ctypes.c_int32()
    if _AS.AXUIElementGetPid(app, ctypes.byref(pid)) == 0:
        return int(pid.value)
    return None


def _window_id_of(element) -> Optional[int]:
    if not _HAS_AX_WINDOW_ID:
        return None
    wid = ctypes.c_uint32()
    if _AS._AXUIElementGetWindow(element, ctypes.byref(wid)) != 0:
        return None
    return int(wid.value)


def _remote_ax_windows(pid: int) -> List[int]:
    """通过 AX 远程 token 取得跨桌面(Space)的窗口元素并缓存。

    macOS 的 ``AXWindows`` 会省略其他桌面的窗口；_AXUIElementCreateWithRemoteToken
    可以按 (pid, cocoa magic, element id) 取得对应 AXWindow。
    """
    if pid in _REMOTE_WINDOWS:
        return _REMOTE_WINDOWS[pid]
    refs: List[int] = []
    if _HAS_REMOTE_TOKEN:
        deadline = time.monotonic() + 0.6
        for element_id in range(0, 2000):
            if time.monotonic() > deadline:
                break
            token = (struct.pack("<II", pid & 0xFFFFFFFF, 0)
                     + b"ococ"
                     + struct.pack("<Q", element_id))
            data = _CF.CFDataCreate(None, token, len(token))
            if not data:
                continue
            element = _AS._AXUIElementCreateWithRemoteToken(data)
            _release(data)
            if not element:
                continue
            _AS.AXUIElementSetMessagingTimeout(element, 0.05)
            if _get_str(element, "AXRole") == "AXWindow":
                _AS.AXUIElementSetMessagingTimeout(element, 0.0)
                refs.append(element)
            else:
                _release(element)
    _REMOTE_WINDOWS[pid] = refs
    return refs


def _application_windows(app) -> List[int]:
    """返回当前空间 AXWindows、App 属性窗口与其他桌面 AX 窗口的并集。"""
    windows = _get_array(app, "AXWindows")
    pid = _app_pid(app)
    if pid is None:
        return windows
    seen = set()
    for win in windows:
        wid = _window_id_of(win)
        if wid is not None:
            seen.add(wid)

    def add_window(ref) -> None:
        if _get_str(ref, "AXRole") == "AXWindow":
            wid = _window_id_of(ref)
            if wid is not None:
                if wid in seen:
                    _release(ref)
                    return
                seen.add(wid)
            windows.append(ref)
            return
        _release(ref)

    # AXFocusedWindow/AXMainWindow 不受 Space 过滤；AXChildren 也能补漏。
    for attr in ("AXFocusedWindow", "AXMainWindow"):
        ref = _copy_attr(app, attr)
        if ref:
            add_window(ref)
    focused = _copy_attr(app, "AXFocusedUIElement")
    if focused:
        ref = _copy_attr(focused, "AXWindow")
        _release(focused)
        if ref:
            add_window(ref)
    children = _get_array(app, "AXChildren")
    for child in children:
        add_window(child)
    for ref in _remote_ax_windows(pid):
        if _get_str(ref, "AXRole") != "AXWindow":
            continue
        wid = _window_id_of(ref)
        if wid is not None:
            if wid in seen:
                continue
            seen.add(wid)
        _CF.CFRetain(ref)
        windows.append(ref)
    return windows


def _main_window(app):
    windows = _application_windows(app)
    try:
        for win in windows:
            els = _all_elements(win)
            try:
                if any(_get_str(el, "AXIdentifier") in (
                        "session_list", "chat_input_field", "sns_list",
                        "main_window_main_splitter_view")
                       for el in els):
                    _CF.CFRetain(win)
                    return win
            finally:
                _release_all(els)
        # 发现页/朋友圈页没有会话列表，仍以标题识别主窗口。
        for win in windows:
            if (_get_str(win, "AXRole") == "AXWindow"
                    and _get_str(win, "AXTitle") in ("微信", "WeChat")):
                _CF.CFRetain(win)
                return win
    finally:
        _release_all(windows)
    return None


def _main_window_element(app, ident: str):
    win = _main_window(app)
    if not win:
        return None
    try:
        els = _all_elements(win)
        try:
            for el in els:
                if _get_str(el, "AXIdentifier") == ident:
                    _CF.CFRetain(el)
                    return el
            return None
        finally:
            _release_all(els)
    finally:
        _release(win)


def _main_state(app) -> Dict[str, object]:
    win = _main_window(app)
    if not win:
        return {"chat": "", "draft": None, "has_input": False}
    els = _all_elements(win)
    try:
        chat = ""
        draft: Optional[str] = None
        has_input = False
        for el in els:
            ident = _get_str(el, "AXIdentifier")
            if ident == "current_chat_name_label":
                chat = _get_str(el, "AXValue")
            elif ident == "chat_input_field":
                has_input = True
                draft = _get_str(el, "AXValue")
        return {"chat": chat, "draft": draft, "has_input": has_input}
    finally:
        _release_all(els)
        _release(win)


def _search_field_center(app) -> Optional[Tuple[float, float]]:
    win = _main_window(app)
    if not win:
        return None
    els = _all_elements(win)
    try:
        for el in els:
            role = _get_str(el, "AXRole")
            ident = _get_str(el, "AXIdentifier")
            if role == "AXTextArea" and ident != "chat_input_field":
                title = _get_str(el, "AXTitle")
                if ident == "" or title in ("搜索", "Search"):
                    return _element_center(el)
        return None
    finally:
        _release_all(els)
        _release(win)


def _clear_search_field(app) -> None:
    win = _main_window(app)
    if not win:
        return
    els = _all_elements(win)
    try:
        for el in els:
            role = _get_str(el, "AXRole")
            ident = _get_str(el, "AXIdentifier")
            if role == "AXTextArea" and ident != "chat_input_field":
                if _get_str(el, "AXValue"):
                    _set_str(el, "AXValue", "")
                break
    finally:
        _release_all(els)
        _release(win)


def _focused_textarea(app):
    """返回当前聚焦的文本区域 (identifier, value)，不是文本框时返回 None。"""
    ref = _copy_attr(app, "AXFocusedUIElement")
    if not ref:
        return None
    try:
        if _get_str(ref, "AXRole") != "AXTextArea":
            return None
        return _get_str(ref, "AXIdentifier"), _get_str(ref, "AXValue")
    finally:
        _release(ref)


def _ensure_skylight() -> bool:
    """延迟加载 SkyLight 私有事件投递接口；不可用时退回公开接口。"""
    global _SL, _SL_READY
    if _SL_READY:
        return _SL is not None
    _SL_READY = True
    if sys.platform != "darwin":
        return False
    try:
        lib = ctypes.CDLL(
            "/System/Library/PrivateFrameworks/SkyLight.framework/Versions/A/SkyLight")
        lib.SLEventPostToPid.argtypes = [ctypes.c_int32, ctypes.c_void_p]
        lib.SLEventPostToPid.restype = None
        for name, args, result in (
                ("CGSMainConnectionID", [], ctypes.c_uint32),
                ("SLSCopyManagedDisplays", [ctypes.c_uint32], ctypes.c_void_p),
                ("SLSManagedDisplayGetCurrentSpace",
                 [ctypes.c_uint32, ctypes.c_void_p], ctypes.c_uint64),
                ("SLSManagedDisplaySetCurrentSpace",
                 [ctypes.c_uint32, ctypes.c_void_p, ctypes.c_uint64], ctypes.c_int32)):
            func = getattr(lib, name, None)
            if func is not None:
                func.argtypes = args
                func.restype = result
        _SL = lib
    except OSError:
        _SL = None
    return _SL is not None


def _post_event_to_pid(pid: int, event) -> None:
    """把事件定向投递给微信进程；优先 SkyLight，不经过真实 HID 光标。"""
    if _ensure_skylight():
        _SL.SLEventPostToPid(pid, event)
    else:
        _CG.CGEventPostToPid(pid, event)


def _window_for_point(pid: int, x: float, y: float):
    """返回包含屏幕点的最小窗口 (window_id, (x0, y0))。

    AXSheet(朋友圈编辑器/系统文件选择框)有自己的 CGWindowID，必须按 sheet
    的局部坐标投递，否则事件会落到主窗口的错误位置。
    """
    if not _HAS_AX_WINDOW_ID:
        return None
    windows: List[int] = []
    try:
        with _AxApp(pid) as holder:
            windows = _get_array(holder.ref, "AXWindows")
            main = _main_window(holder.ref)
        if main:
            windows.append(main)
    except Exception:
        _release_all(windows)
        return None
    candidates: List[Tuple[float, int, Tuple[float, float]]] = []
    seen = set()
    try:
        def consider(element) -> None:
            pos = _get_point(element, "AXPosition")
            size = _get_point(element, "AXSize")
            if not pos or not size or size[0] <= 0 or size[1] <= 0:
                return
            if not (pos[0] <= x <= pos[0] + size[0]
                    and pos[1] <= y <= pos[1] + size[1]):
                return
            wid = ctypes.c_uint32()
            if _AS._AXUIElementGetWindow(element, ctypes.byref(wid)) != 0:
                return
            window_id = int(wid.value)
            if window_id in seen:
                return
            seen.add(window_id)
            candidates.append((size[0] * size[1], window_id, pos))

        for win in windows:
            consider(win)
            els = _all_elements(
                win, skip_subtrees=("chat_message_list", "session_list"))
            try:
                for el in els:
                    if _get_str(el, "AXRole") in ("AXSheet", "AXPopover"):
                        consider(el)
            finally:
                _release_all(els)
        if not candidates:
            return None
        candidates.sort(key=lambda item: item[0])
        _, window_id, pos = candidates[0]
        return window_id, pos
    finally:
        _release_all(windows)


def _background_click_point(x: float, y: float, pid: int,
                            button: int = 0) -> bool:
    """进程定向点击：不移动系统鼠标，也不要求微信在前台。"""
    target = _window_for_point(pid, x, y)
    if not target:
        return False
    window_id, origin = target
    source = _CG.CGEventSourceCreate(1)  # kCGEventSourceStateHIDSystemState
    if not source:
        return False
    right = button == 1
    cg_button = 1 if right else 0
    down_type = 3 if right else 1   # right/left MouseDown
    up_type = 4 if right else 2     # right/left MouseUp
    click_group = int(time.time() * 1000) & 0x7FFFFFFF
    local_x = x - origin[0]
    local_y = y - origin[1]
    try:
        _CG.CGEventSourceSetLocalEventsSuppressionInterval(source, 0.0)
        events = (
            (5, 2, 0.0, 0.03),          # MouseMoved
            (down_type, 3, 1.0, 0.05),
            (up_type, 3, 0.0, 0.03),
        )
        for kind, phase, pressure, delay in events:
            event = _CG.CGEventCreateMouseEvent(
                source, kind, _CGPoint(x, y), cg_button)
            if not event:
                return False
            try:
                fields = (
                    (0, phase), (1, 1 if kind != 5 else 0), (3, cg_button),
                    (7, 3), (40, pid), (51, window_id), (91, window_id),
                    (92, window_id), (58, click_group),
                )
                for field, value in fields:
                    _CG.CGEventSetIntegerValueField(event, field, value)
                _CG.CGEventSetDoubleValueField(event, 2, pressure)
                _CG.CGEventSetFlags(event, 0)
                _CG.CGEventSetWindowLocation(event, local_x, local_y)
                _post_event_to_pid(pid, event)
            finally:
                _release(event)
            time.sleep(delay)
        return True
    finally:
        _release(source)


def _click_point(x: float, y: float, pid: Optional[int] = None,
                 button: int = 0) -> None:
    if pid is None:
        raise WechatautoError("缺少微信进程 pid")
    _ensure_libs()
    if _background_click_point(x, y, pid, button=button):
        return
    raise WechatautoError("无法定位微信窗口中的点击目标，已取消操作")


def _scroll_point(x: float, y: float, delta: int, pid: int) -> bool:
    """向目标窗口内屏幕点投递滚轮事件，不移动鼠标、不切换桌面。"""
    _ensure_libs()
    target = _window_for_point(pid, x, y)
    if not target:
        return False
    window_id, origin = target
    source = _CG.CGEventSourceCreate(1)
    if not source:
        return False
    try:
        event = _CG.CGEventCreateScrollWheelEvent2(
            source, 1, 1, int(delta), 0, 0)
        if not event:
            return False
        try:
            for field, value in (
                    (40, pid), (51, window_id), (91, window_id),
                    (92, window_id), (7, 3)):
                _CG.CGEventSetIntegerValueField(event, field, value)
            _CG.CGEventSetFlags(event, 0)
            _CG.CGEventSetLocation(event, _CGPoint(x, y))
            _CG.CGEventSetWindowLocation(
                event, x - origin[0], y - origin[1])
            _post_event_to_pid(pid, event)
        finally:
            _release(event)
        return True
    finally:
        _release(source)


def _utf16_chunks(text: str, limit: int = 20) -> List[str]:
    """按 UTF-16 code unit 切分，避免截断代理对或超过 CGEvent 单次上限。"""
    chunks: List[str] = []
    current: List[str] = []
    units = 0
    for ch in text:
        n = len(ch.encode("utf-16-le")) // 2
        if current and units + n > limit:
            chunks.append("".join(current))
            current = []
            units = 0
        current.append(ch)
        units += n
    if current:
        chunks.append("".join(current))
    return chunks


def _post_text_chunk(pid: int, chunk: str) -> None:
    raw = chunk.encode("utf-16-le")
    n = len(raw) // 2
    if n <= 0:
        return
    units = (ctypes.c_uint16 * n)(*struct.unpack("<%dH" % n, raw))
    source = _CG.CGEventSourceCreate(1)
    event = _CG.CGEventCreateKeyboardEvent(source or None, 0, True)
    if not event:
        _release(source)
        raise WechatautoError("创建键盘事件失败")
    try:
        _CG.CGEventKeyboardSetUnicodeString(event, n, units)
        _post_event_to_pid(pid, event)
        _CG.CGEventSetType(event, 11)  # kCGEventKeyUp
        _post_event_to_pid(pid, event)
    finally:
        _release(event)
        _release(source)


def _type_text(pid: int, text: str) -> None:
    for chunk in _utf16_chunks(text):
        _post_text_chunk(pid, chunk)
        time.sleep(0.015)


def _press_key(pid: int, keycode: int) -> None:
    source = _CG.CGEventSourceCreate(1)
    down = _CG.CGEventCreateKeyboardEvent(source or None, keycode, True)
    up = _CG.CGEventCreateKeyboardEvent(source or None, keycode, False)
    try:
        if down:
            _post_event_to_pid(pid, down)
        if up:
            _post_event_to_pid(pid, up)
    finally:
        _release(down)
        _release(up)
        _release(source)


def _press_key_hid(pid: int, keycode: int, flags: int = 0) -> None:
    """发送快捷键/对话框按键，不移动鼠标。

    微信在前台时走全局 HID 事件，确保微信文件选择框等系统模态窗口收到；
    微信在后台时走进程定向事件，避免抢走用户当前应用的键盘焦点。
    """
    _ensure_libs()
    foreground = _frontmost_pid() == pid
    source = _CG.CGEventSourceCreate(1) if not foreground else None
    for down in (True, False):
        event = _CG.CGEventCreateKeyboardEvent(source, keycode, down)
        if not event:
            _release(source)
            raise WechatautoError("创建键盘事件失败")
        try:
            _CG.CGEventSetFlags(event, flags)
            if foreground:
                _CG.CGEventPost(0, event)  # kCGHIDEventTap，仅键盘不移动鼠标
            else:
                _post_event_to_pid(pid, event)
        finally:
            _release(event)
        time.sleep(0.04)
    _release(source)


def _chat_row_titles(app) -> List[str]:
    win = _main_window(app)
    if not win:
        return []
    els = _all_elements(win)
    try:
        for el in els:
            if _get_str(el, "AXIdentifier") != "chat_message_list":
                continue
            rows = _get_array(el, "AXChildren")
            try:
                out = []
                for row in rows:
                    title = _get_str(row, "AXTitle")
                    if title:
                        out.append(title)
                return out
            finally:
                _release_all(rows)
        return []
    finally:
        _release_all(els)
        _release(win)


def _confirm_voice_sent(app, before_rows: List[str], timeout: float) -> bool:
    deadline = time.monotonic() + max(1.0, timeout)
    while time.monotonic() < deadline:
        still = _find_voice_preview_send(app)
        still_present = bool(still)
        if still:
            _release(still)
        after_rows = _chat_row_titles(app)
        if (not still_present and after_rows and after_rows != before_rows
                and after_rows[-1].startswith("语音")):
            return True
        time.sleep(0.1)
    return False


def _find_identifier(app, ident: str):
    """在所有 AX 窗口中查找指定 identifier，返回 retain 后的元素。"""
    windows = _application_windows(app)
    try:
        for win in windows:
            els = _all_elements(win)
            try:
                for el in els:
                    if _get_str(el, "AXIdentifier") == ident:
                        _CF.CFRetain(el)
                        return el
            finally:
                _release_all(els)
        return None
    finally:
        _release_all(windows)


def _wait_identifier(app, ident: str, timeout: float):
    deadline = time.monotonic() + max(0.5, timeout)
    while time.monotonic() < deadline:
        ref = _find_identifier(app, ident)
        if ref:
            return ref
        time.sleep(0.1)
    return None


def _find_button(root, names=(), prefixes=()):
    """在当前 AX 子树中查找可用按钮，返回 retain 后的元素。"""
    els = _all_elements(root)
    try:
        for el in els:
            if _get_str(el, "AXRole") != "AXButton":
                continue
            if _get_bool(el, "AXEnabled") is False:
                continue
            labels = [v for v in (_get_str(el, "AXTitle"), _get_str(el, "AXDescription")) if v]
            matched = False
            for label in labels:
                if label in names:
                    matched = True
                    break
                for prefix in prefixes:
                    if label == prefix or label.startswith(prefix + " ") or label.startswith(prefix + "("):
                        matched = True
                        break
                if matched:
                    break
            if matched:
                _CF.CFRetain(el)
                return el
        return None
    finally:
        _release_all(els)


def _wait_sheet_button(app, sheet_ident: str, names, timeout: float):
    deadline = time.monotonic() + max(0.5, timeout)
    while time.monotonic() < deadline:
        sheet = _find_identifier(app, sheet_ident)
        if sheet:
            try:
                button = _find_button(sheet, names=names)
                if button:
                    return button
            finally:
                _release(sheet)
        time.sleep(0.1)
    return None


def _click_element(element, pid: int) -> None:
    center = _element_center(element)
    if not center:
        raise WechatautoError("无法定位界面控件")
    _click_point(center[0], center[1], pid)


def _frontmost_pid() -> Optional[int]:
    try:
        front = subprocess.run(
            ["/usr/bin/lsappinfo", "front"],
            capture_output=True, text=True, timeout=3, check=False).stdout.strip()
        if not front:
            return None
        info = subprocess.run(
            ["/usr/bin/lsappinfo", "info", front],
            capture_output=True, text=True, timeout=3, check=False).stdout
        match = re.search(r"\bpid\s*=\s*(\d+)", info)
        return int(match.group(1)) if match else None
    except (OSError, subprocess.SubprocessError, ValueError):
        return None


def _space_snapshot():
    if not _ensure_skylight():
        return None
    try:
        cid = _SL.CGSMainConnectionID()
        displays = _SL.SLSCopyManagedDisplays(cid)
        if not displays:
            return None
        try:
            result = []
            for index in range(_CF.CFArrayGetCount(displays)):
                display = _CF.CFArrayGetValueAtIndex(displays, index)
                space = _SL.SLSManagedDisplayGetCurrentSpace(cid, display)
                if space:
                    uuid = _cf_to_str(display)
                    if uuid:
                        result.append((uuid, int(space)))
            return tuple(result) if result else None
        finally:
            _release(displays)
    except Exception:
        return None


def _space_restore(snapshot, settle: float = 0.25) -> None:
    if not snapshot or not _ensure_skylight():
        return
    try:
        cid = _SL.CGSMainConnectionID()
        for uuid, space in snapshot:
            raw = uuid.encode("utf-8")
            ref = _CF.CFStringCreateWithCString(None, raw, _UTF8)
            if not ref:
                continue
            try:
                _SL.SLSManagedDisplaySetCurrentSpace(cid, ref, int(space))
            finally:
                _release(ref)
        time.sleep(max(0.0, settle))
    except Exception:
        pass


def _front_application_info():
    """返回 (pid, .app 路径, 当前显示桌面的 space 快照)。"""
    try:
        front = subprocess.run(
            ["/usr/bin/lsappinfo", "front"],
            capture_output=True, text=True, timeout=3, check=False).stdout.strip()
        if not front:
            return None
        info = subprocess.run(
            ["/usr/bin/lsappinfo", "info", front],
            capture_output=True, text=True, timeout=3, check=False).stdout
        matched = re.search(r"\bpid\s*=\s*(\d+)", info)
        if not matched:
            return None
        path = re.search(r'bundle path="([^"]+)"', info)
        return (int(matched.group(1)), path.group(1) if path else "",
                _space_snapshot())
    except (OSError, subprocess.SubprocessError, ValueError):
        return None


def _restore_front_application(info, timeout: float) -> None:
    if not info:
        return
    pid, bundle = info[0], info[1]
    space = info[2] if len(info) > 2 else None
    if pid and bundle and os.path.exists(bundle) and _frontmost_pid() != pid:
        try:
            _activate(pid, bundle, min(max(1.0, timeout), 3.0))
        except Exception:
            pass
    _space_restore(space)


def _restore_front_if_wechat(info, wechat_pid: int, timeout: float) -> None:
    """仅当操作意外把微信留在前台时恢复原应用与桌面；用户主动切换时不抢焦点。"""
    if not info or info[0] == wechat_pid:
        return
    if _frontmost_pid() != wechat_pid:
        return
    _restore_front_application(info, timeout)


def _find_wechat_process(app_path: Optional[str] = None) -> Tuple[int, str]:
    """返回 (主进程 pid, .app 路径)。只选择 /Contents/MacOS/WeChat 主进程。"""
    try:
        listing = subprocess.run(
            ["/bin/ps", "-axo", "pid=,args="],
            capture_output=True, text=True, timeout=5, check=False).stdout
    except (OSError, subprocess.SubprocessError) as exc:
        raise WechatautoError("无法枚举微信进程: %s" % exc)
    expected = None
    if app_path:
        expected = app_path.rstrip("/")
    found: List[Tuple[int, str]] = []
    for line in listing.splitlines():
        parts = line.strip().split(None, 1)
        if len(parts) != 2:
            continue
        pid_s, args = parts
        if not pid_s.isdigit():
            continue
        executable = args.split(None, 1)[0]
        marker = "/Contents/MacOS/WeChat"
        if not executable.endswith(marker):
            continue
        bundle = executable[:-len("/Contents/MacOS/WeChat")]
        if expected:
            if os.path.realpath(bundle) != os.path.realpath(expected):
                continue
        found.append((int(pid_s), bundle))
    if not found:
        raise WechatautoError("未找到正在运行的微信主进程，请先登录微信")
    if len(found) > 1:
        raise WechatautoError("检测到多个微信实例，请先退出多余的微信副本")
    return found[0]


def _activate(pid: int, app_path: str, timeout: float) -> None:
    try:
        subprocess.run(
            ["/usr/bin/open", "-a", app_path],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            timeout=5, check=False)
    except (OSError, subprocess.SubprocessError):
        pass
    deadline = time.monotonic() + max(0.5, timeout)
    while time.monotonic() < deadline:
        if _frontmost_pid() == pid:
            # 等窗口切换完成，避免紧随其后的点击被激活动画吞掉。
            time.sleep(0.35)
            return
        time.sleep(0.1)
    raise WechatautoError("无法把微信窗口切到前台，请先手动激活微信")


def _has_accessibility() -> bool:
    _ensure_libs()
    try:
        return bool(_AS.AXIsProcessTrusted())
    except Exception:
        return False


def search_item_identifier_matches(identifier: str, display_name: str) -> bool:
    """匹配微信搜索结果里的精确会话项（普通会话或功能入口）。"""
    if not identifier or not display_name:
        return False
    return identifier in (
        "search_item_" + display_name,
        "search_item_function_" + display_name,
    )


def _search_matches(app, display_name: str) -> List[Tuple[str, float, float]]:
    windows = _application_windows(app)
    matches: List[Tuple[str, float, float]] = []
    try:
        for win in windows:
            els = _all_elements(win)
            try:
                for el in els:
                    ident = _get_str(el, "AXIdentifier")
                    if not search_item_identifier_matches(ident, display_name):
                        continue
                    center = _element_center(el)
                    if center:
                        matches.append((ident, center[0], center[1]))
            finally:
                _release_all(els)
    finally:
        _release_all(windows)
    return matches


def _cancel_search(app, pid: int) -> None:
    try:
        _clear_search_field(app)
        _press_key(pid, 53)  # Escape
    except Exception:
        pass


def _visible_session_items(app) -> Dict[str, List[Tuple[float, float]]]:
    items: Dict[str, List[Tuple[float, float]]] = {}
    win = _main_window(app)
    if not win:
        return items
    try:
        els = _all_elements(win, skip_subtrees=("chat_message_list",))
        try:
            viewport = None
            for el in els:
                if _get_str(el, "AXIdentifier") == "session_list":
                    pos = _get_point(el, "AXPosition")
                    size = _get_point(el, "AXSize")
                    if pos and size and size[0] > 0 and size[1] > 0:
                        viewport = (pos[0], pos[1], pos[0] + size[0],
                                    pos[1] + size[1])
                    break
            for el in els:
                ident = _get_str(el, "AXIdentifier")
                if not ident.startswith("session_item_"):
                    continue
                center = _element_center(el)
                if not center:
                    continue
                if viewport and not (
                        viewport[0] <= center[0] <= viewport[2]
                        and viewport[1] <= center[1] <= viewport[3]):
                    continue
                items.setdefault(ident, []).append(center)
        finally:
            _release_all(els)
    finally:
        _release(win)
    return items


def _session_item_centers(app, display_name: str) -> List[Tuple[float, float]]:
    """返回主窗口当前可见会话列表中匹配名称的行中心。"""
    return _visible_session_items(app).get(
        "session_item_" + display_name, [])


def _scroll_to_find_session(app, pid: int, display_name: str,
                            timeout: float):
    """后台滚动会话列表查找目标，返回 (center, net_steps, list_center)。"""
    step_delta = 30
    target = "session_item_" + display_name
    items = _visible_session_items(app)
    if target in items:
        return items[target][0], 0, None
    list_el = _main_window_element(app, "session_list")
    if not list_el:
        return None, 0, None
    try:
        list_center = _element_center(list_el)
    finally:
        _release(list_el)
    if not list_center:
        return None, 0, None
    deadline = time.monotonic() + max(2.0, timeout * 1.8)
    sig = tuple(sorted(items))
    net = 0
    max_steps = 120
    for _ in range(max_steps):
        if time.monotonic() >= deadline:
            break
        if not _scroll_point(
                list_center[0], list_center[1], -step_delta, pid):
            break
        net -= 1
        time.sleep(0.07)
        items = _visible_session_items(app)
        if target in items:
            return items[target][0], net, list_center
        new_sig = tuple(sorted(items))
        if new_sig == sig:
            break
        sig = new_sig
    for _ in range(max_steps):
        if time.monotonic() >= deadline:
            break
        if not _scroll_point(
                list_center[0], list_center[1], step_delta, pid):
            break
        net += 1
        time.sleep(0.07)
        items = _visible_session_items(app)
        if target in items:
            return items[target][0], net, list_center
        new_sig = tuple(sorted(items))
        if new_sig == sig:
            break
        sig = new_sig
    return None, net, list_center


def _restore_session_scroll(pid: int, list_center, net: int) -> None:
    if not list_center or not net:
        return
    delta = -30 if net > 0 else 30
    for _ in range(min(abs(net), 240)):
        if not _scroll_point(list_center[0], list_center[1], delta, pid):
            break
        time.sleep(0.03)


def _ensure_chat_view(app, pid: int, timeout: float) -> bool:
    if _main_state(app)["has_input"]:
        return True
    win = _main_window(app)
    if not win:
        return False
    try:
        button = _find_button(win, names=("微信", "WeChat", "Chats"))
        if not button:
            return False
        try:
            _click_element(button, pid)
        finally:
            _release(button)
    finally:
        _release(win)
    deadline = time.monotonic() + max(0.5, timeout)
    while time.monotonic() < deadline:
        if _main_state(app)["has_input"]:
            return True
        time.sleep(0.1)
    return False


def _open_chat_via_search(app, pid: int, display_name: str,
                          timeout: float) -> None:
    if _frontmost_pid() != pid:
        raise WechatautoError(
            "目标会话「%s」不在可见会话列表；后台模式不会切换桌面，"
            "请先手动打开该会话或将其置顶后重试" % display_name)
    state = _main_state(app)
    if state["chat"] == display_name:
        return
    total = max(1.0, timeout)
    deadline = time.monotonic() + total
    attempts = 2 if total >= 1.5 else 1
    matches: List[Tuple[str, float, float]] = []
    for attempt in range(attempts):
        if attempt:
            _cancel_search(app, pid)
            time.sleep(0.25)
        center = _search_field_center(app)
        if not center:
            raise WechatautoError("微信主窗口里没有找到会话搜索框")
        _click_point(center[0], center[1], pid)
        focus_deadline = min(deadline, time.monotonic() + 1.0)
        focused = False
        while time.monotonic() < focus_deadline:
            info = _focused_textarea(app)
            if info is not None and info[0] != "chat_input_field":
                focused = True
                break
            time.sleep(0.05)
        if not focused:
            continue
        _clear_search_field(app)
        time.sleep(0.05)
        _type_text(pid, display_name)
        poll_deadline = min(deadline, time.monotonic() + max(1.0, total / 2.0))
        while time.monotonic() < poll_deadline:
            matches = _search_matches(app, display_name)
            if matches:
                break
            time.sleep(0.1)
        if matches:
            break
    if not matches:
        _cancel_search(app, pid)
        raise WechatautoError("未在微信搜索结果中找到会话「%s」" % display_name)
    if len(matches) != 1:
        _cancel_search(app, pid)
        raise WechatautoError(
            "搜索结果不唯一（%d 项），请先处理重名后再发送" % len(matches))
    _click_point(matches[0][1], matches[0][2], pid)

    deadline = time.monotonic() + max(0.5, timeout)
    while time.monotonic() < deadline:
        state = _main_state(app)
        if state["chat"] == display_name:
            return
        time.sleep(0.1)
    raise WechatautoError("打开会话「%s」后未能确认当前会话" % display_name)


def _open_chat(app, pid: int, display_name: str, timeout: float) -> None:
    state = _main_state(app)
    if state["chat"] == display_name:
        return
    if not state["has_input"]:
        _ensure_chat_view(app, pid, timeout)
        state = _main_state(app)
        if state["chat"] == display_name:
            return
    centers = _session_item_centers(app, display_name)
    if len(centers) == 1:
        _click_point(centers[0][0], centers[0][1], pid)
        deadline = time.monotonic() + min(1.0, max(0.3, timeout))
        while time.monotonic() < deadline:
            if _main_state(app)["chat"] == display_name:
                return
            time.sleep(0.05)
    center, net, list_center = _scroll_to_find_session(
        app, pid, display_name, timeout)
    if center:
        _click_point(center[0], center[1], pid)
        deadline = time.monotonic() + min(1.0, max(0.3, timeout))
        opened = False
        while time.monotonic() < deadline:
            if _main_state(app)["chat"] == display_name:
                opened = True
                break
            time.sleep(0.05)
        _restore_session_scroll(pid, list_center, net)
        if opened:
            return
    _open_chat_via_search(app, pid, display_name, timeout)


def _wait_main_window(app, timeout: float) -> bool:
    deadline = time.monotonic() + max(0.5, timeout)
    while time.monotonic() < deadline:
        win = _main_window(app)
        if win:
            _release(win)
            return True
        time.sleep(0.1)
    return False


def _ensure_main_window(app, pid: int, app_path: str, timeout: float) -> bool:
    """后台模式：只检查窗口，不自动激活微信或切换用户桌面。"""
    return _wait_main_window(app, min(max(0.15, timeout * 0.1), 0.5))


class _AxApp:
    def __init__(self, pid: int):
        _ensure_libs()
        self.pid = pid
        self.ref = _AS.AXUIElementCreateApplication(pid)
        if not self.ref:
            raise WechatautoError("无法连接微信 Accessibility 窗口")

    def close(self) -> None:
        _release(self.ref)
        self.ref = None

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        self.close()


def _resolve_contacts(db, who: str) -> List[dict]:
    try:
        hits = db.search_contact(who) or []
    except Exception:
        return []
    return [h for h in hits if isinstance(h, dict)]


def resolve_target(db, chat: str) -> Tuple[str, str]:
    """把会话名/昵称/备注/wxid/群号解析成 (username, 界面显示名)。

    与只读查询不同，发送要求目标显示名在本地联系人中唯一，避免界面搜索
    点到重名会话；无法唯一确定时直接拒绝。
    """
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
    # 检查同一显示名下是否有其他联系人（界面只能按显示名搜索）。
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
    """校验本地附件路径，返回 (绝对路径, 文件名, 字节数)。"""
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


def validate_voice_seconds(seconds) -> float:
    if isinstance(seconds, bool) or not isinstance(seconds, (int, float)):
        raise WechatautoError("语音时长必须是数字")
    value = float(seconds)
    if not (1.0 <= value <= _MAX_VOICE_SECONDS):
        raise WechatautoError("语音时长需在 1–60 秒之间")
    return value


def _has_identifier(app, ident: str) -> bool:
    ref = _find_identifier(app, ident)
    if ref:
        _release(ref)
        return True
    return False


def _dismiss_open_panel(app, pid: int) -> bool:
    """关闭本工具打开的文件选择框/前往文件夹窗口。"""
    for _ in range(6):
        goto = _find_identifier(app, "GoToWindow")
        if goto:
            _release(goto)
            try:
                _press_key_hid(pid, 53)  # Escape
            except Exception:
                pass
            time.sleep(0.15)
            continue
        panel = _find_identifier(app, "open-panel")
        if not panel:
            return True
        button = _find_button(panel, names=("取消", "Cancel"))
        if button:
            try:
                if not _perform_action(button):
                    _click_element(button, pid)
            except Exception:
                pass
            _release(button)
        _release(panel)
        if not _has_identifier(app, "open-panel"):
            return True
        time.sleep(0.2)
    return not _has_identifier(app, "open-panel")


def _click_main_send(app, pid: int) -> None:
    win = _main_window(app)
    if not win:
        raise WechatautoError("没有找到微信主窗口")
    try:
        button = _find_button(win, names=("发送", "Send"))
        if not button:
            raise WechatautoError("没有找到可用的「发送」按钮")
        try:
            _click_element(button, pid)
        finally:
            _release(button)
    finally:
        _release(win)


def _find_preview_send(app, file_name: str):
    """查找带文件名的发送确认窗口/表单上的发送按钮。"""
    windows = _application_windows(app)
    try:
        for win in windows:
            els = _all_elements(win)
            try:
                if any(_get_str(e, "AXIdentifier") == "chat_input_field" for e in els):
                    continue
                has_name = False
                for el in els:
                    if file_name in (
                        _get_str(el, "AXValue"),
                        _get_str(el, "AXTitle"),
                        _get_str(el, "AXDescription"),
                    ):
                        has_name = True
                        break
                if not has_name:
                    continue
                button = _find_button(win, names=("发送", "Send"))
                if button:
                    return button
            finally:
                _release_all(els)
        return None
    finally:
        _release_all(windows)


_PATH_COMPONENT_ALIASES = {
    "System": ("System", "系统"),
    "Applications": ("Applications", "应用程序"),
    "Users": ("Users", "用户"),
    "Library": ("Library", "资源库"),
    "Desktop": ("Desktop", "桌面"),
    "Documents": ("Documents", "文稿"),
    "Downloads": ("Downloads", "下载"),
    "Pictures": ("Pictures", "图片"),
    "Music": ("Music", "音乐"),
    "Movies": ("Movies", "影片"),
    "Public": ("Public", "公共"),
}


def _path_component_names(part: str, is_file: bool) -> Tuple[str, ...]:
    names = [part]
    names.extend(_PATH_COMPONENT_ALIASES.get(part, ()))
    if is_file:
        stem, ext = os.path.splitext(part)
        if ext and stem and stem not in names:
            names.append(stem)
    result = []
    for name in names:
        if name and name not in result:
            result.append(name)
    return tuple(result)


def _find_browser_item(browser, names: Tuple[str, ...]):
    """在 NSOpenPanel 的 ColumnView 中查找路径组件，返回 (element, center)。"""
    els = _all_elements(browser, skip_subtrees=())
    try:
        best = None
        best_x = -1.0e18
        for el in els:
            if _get_str(el, "AXRole") not in ("AXTextField", "AXStaticText"):
                continue
            value = _get_str(el, "AXValue") or _get_str(el, "AXTitle")
            if value not in names:
                continue
            center = _element_center(el)
            if center and center[0] > best_x:
                best = (el, center)
                best_x = center[0]
        if not best:
            return None
        _CF.CFRetain(best[0])
        return best[0], best[1]
    finally:
        _release_all(els)


def _choose_path_in_open_panel(app, pid: int, path: str,
                               timeout: float) -> None:
    """后台模式：用 ColumnView 的目录层级选择文件，不依赖前台焦点。"""
    parts = [part for part in os.path.abspath(path).split(os.sep) if part]
    if not parts:
        raise WechatautoError("文件路径无效：%s" % path)
    deadline = time.monotonic() + max(2.0, timeout * 2.0)
    for index, part in enumerate(parts):
        is_file = index == len(parts) - 1
        names = _path_component_names(part, is_file)
        item = None
        center = None
        while time.monotonic() < deadline:
            panel = _find_identifier(app, "open-panel")
            if not panel:
                raise WechatautoError("文件选择框已关闭")
            try:
                browser = _find_identifier(panel, "ColumnView")
                if not browser:
                    continue
                try:
                    found = _find_browser_item(browser, names)
                finally:
                    _release(browser)
            finally:
                _release(panel)
            if found:
                item, center = found
                break
            time.sleep(0.1)
        if not item or not center:
            raise WechatautoError("文件选择框中未找到路径组件：%s" % part)
        try:
            _perform_action(item, "AXScrollToVisible")
            time.sleep(0.15)
            panel = _find_identifier(app, "open-panel")
            if not panel:
                raise WechatautoError("文件选择框已关闭")
            try:
                panel_pos = _get_point(panel, "AXPosition")
                panel_size = _get_point(panel, "AXSize")
            finally:
                _release(panel)
            center = _element_center(item)
            if (not center or not panel_pos or not panel_size
                    or not (panel_pos[0] <= center[0] <= panel_pos[0] + panel_size[0]
                            and panel_pos[1] <= center[1] <= panel_pos[1] + panel_size[1])):
                raise WechatautoError("无法在文件选择框中显示：%s" % part)
            _click_point(center[0], center[1], pid)
            time.sleep(0.3 if not is_file else 0.2)
        finally:
            _release(item)
    ok = None
    while time.monotonic() < deadline:
        ok = _find_identifier(app, "OKButton")
        if ok:
            break
        time.sleep(0.1)
    if not ok:
        raise WechatautoError("没有找到文件选择框的「打开」按钮")
    try:
        if not _perform_action(ok):
            center = _element_center(ok)
            if center:
                _click_point(center[0], center[1], pid)
    finally:
        _release(ok)
    loop_deadline = time.monotonic() + max(1.0, timeout)
    while _has_identifier(app, "open-panel"):
        if time.monotonic() >= loop_deadline:
            raise WechatautoError("微信文件选择框未关闭")
        time.sleep(0.1)


def _select_file_with_picker(app, pid: int, path: str, file_name: str,
                             timeout: float) -> None:
    if _has_identifier(app, "open-panel") or _has_identifier(app, "GoToWindow"):
        raise WechatautoError("微信已有打开的文件选择框，请先关闭后再发送")
    win = _main_window(app)
    if not win:
        raise WechatautoError("没有找到微信主窗口")
    try:
        button = _find_button(win, names=("发送文件", "Send File"))
        if not button:
            raise WechatautoError("没有找到「发送文件」按钮")
        try:
            _click_element(button, pid)
        finally:
            _release(button)
    finally:
        _release(win)

    panel = _wait_identifier(app, "open-panel", timeout)
    if not panel:
        raise WechatautoError("微信没有打开文件选择框")
    _release(panel)

    if _frontmost_pid() != pid:
        _choose_path_in_open_panel(app, pid, path, timeout)
        return

    _press_key_hid(pid, 5, _CMD_MASK | _SHIFT_MASK)  # Cmd+Shift+G
    field = None
    deadline = time.monotonic() + max(1.0, timeout)
    while time.monotonic() < deadline:
        field = _find_identifier(app, "PathTextField")
        if field:
            break
        time.sleep(0.1)
    if not field:
        raise WechatautoError("没有找到文件选择框的路径输入栏")
    try:
        if not _set_str(field, "AXValue", path):
            raise WechatautoError("无法写入文件路径")
    finally:
        _release(field)

    resolved = False
    deadline = time.monotonic() + max(1.0, timeout)
    while time.monotonic() < deadline:
        goto = _find_identifier(app, "GoToWindow")
        if goto:
            els = _all_elements(goto)
            try:
                if any(_get_str(el, "AXValue") == path for el in els):
                    resolved = True
                    break
            finally:
                _release_all(els)
                _release(goto)
        time.sleep(0.1)
    if not resolved:
        raise WechatautoError("文件路径未在微信选择框中解析：%s" % path)

    _press_key_hid(pid, 36)  # Return
    deadline = time.monotonic() + max(1.0, timeout)
    while _has_identifier(app, "GoToWindow"):
        if time.monotonic() >= deadline:
            raise WechatautoError("文件路径跳转超时")
        time.sleep(0.1)

    open_button = _wait_sheet_button(
        app, "open-panel", ("打开", "Open", "Choose", "选择"), max(1.0, timeout))
    if not open_button:
        raise WechatautoError("没有找到文件选择框的「打开」按钮")
    try:
        if not _perform_action(open_button):
            _click_element(open_button, pid)
    finally:
        _release(open_button)

    deadline = time.monotonic() + max(1.0, timeout)
    while _has_identifier(app, "open-panel"):
        if time.monotonic() >= deadline:
            raise WechatautoError("微信文件选择框未关闭")
        time.sleep(0.1)


def _submit_selected_file(app, pid: int, display: str, file_name: str,
                          timeout: float) -> str:
    deadline = time.monotonic() + max(1.0, timeout)
    while time.monotonic() < deadline:
        preview = _find_preview_send(app, file_name)
        if preview:
            try:
                _click_element(preview, pid)
            finally:
                _release(preview)
            end = time.monotonic() + max(1.0, timeout)
            while time.monotonic() < end:
                again = _find_preview_send(app, file_name)
                if not again:
                    return "preview"
                _release(again)
                time.sleep(0.1)
            raise WechatautoError("点击文件发送后确认窗口未关闭，发送结果未知，请检查微信")
        state = _main_state(app)
        if state["chat"] == display and state["draft"] == "\ufffc":
            _click_main_send(app, pid)
            end = time.monotonic() + max(1.0, timeout)
            while time.monotonic() < end:
                if _main_state(app)["draft"] == "":
                    return "composer"
                time.sleep(0.1)
            raise WechatautoError("已点击发送文件但输入框未清空，发送结果未知，请检查微信")
        time.sleep(0.1)
    raise WechatautoError("选择文件后未检测到待发送附件（可能已自动发送或选择失败），请检查微信")


def _find_voice_start(app):
    win = _main_window(app)
    if not win:
        return None
    try:
        return _find_button(
            win, prefixes=("发语音", "Hold to", "Voice Message", "Send Voice"))
    finally:
        _release(win)


def _find_voice_preview_send(app):
    win = _main_window(app)
    if not win:
        return None
    try:
        return _find_button(win, names=("发送语音", "Send Voice"))
    finally:
        _release(win)


def _cancel_voice_preview(app, pid: int) -> None:
    win = _main_window(app)
    if not win:
        return
    try:
        button = _find_button(win, names=("取消", "Cancel"))
        if button:
            try:
                _click_element(button, pid)
            finally:
                _release(button)
            return
    finally:
        _release(win)
    _press_key(pid, 53)


class WeChatSender:
    """通过微信 macOS 界面发送文本/附件/图片/语音（可选能力）。

    Args:
        db: :class:`wechatauto.db.WeChatDB`，用于把 username 解析成界面显示名。
        app_path: 指定微信 .app 路径；默认从运行中的微信主进程推导。
        timeout: 搜索/切换会话的等待秒数。
    """

    def __init__(self, db=None, app_path: Optional[str] = None, timeout: float = 5.0):
        self.db = db
        self.app_path = app_path
        self.timeout = float(timeout)

    def _db(self):
        if self.db is None:
            from .db import WeChatDB
            self.db = WeChatDB()
        return self.db

    def send_text(self, chat: str, text: str, dry_run: bool = False) -> Dict[str, object]:
        """打开会话并发送文本；``dry_run=True`` 只校验输入与目标，不点击发送。"""
        db = self._db()
        username, display = resolve_target(db, chat)
        validate_text(text)
        if not _SEND_LOCK.acquire(timeout=max(1.0, self.timeout * 2)):
            raise WechatautoError("另一个界面发送操作正在进行")
        try:
            return self._send_locked(username, display, text, bool(dry_run))
        finally:
            _SEND_LOCK.release()

    def send_file(self, chat: str, path: str, dry_run: bool = False) -> Dict[str, object]:
        """通过微信文件选择框发送本地附件；``dry_run=True`` 只校验目标与文件。"""
        return self._send_file(chat, path, dry_run=dry_run, image_only=False)

    def send_image(self, chat: str, path: str, dry_run: bool = False) -> Dict[str, object]:
        """发送本地图片文件（校验常见图片扩展名）；``dry_run=True`` 只校验。"""
        return self._send_file(chat, path, dry_run=dry_run, image_only=True)

    def _send_file(self, chat: str, path: str, dry_run: bool,
                   image_only: bool) -> Dict[str, object]:
        db = self._db()
        username, display = resolve_target(db, chat)
        full, name, size = validate_attachment(path, image_only=image_only)
        if not _SEND_LOCK.acquire(timeout=max(1.0, self.timeout * 2)):
            raise WechatautoError("另一个界面发送操作正在进行")
        try:
            return self._send_file_locked(
                username, display, full, name, size, image_only, bool(dry_run))
        finally:
            _SEND_LOCK.release()

    def _send_file_locked(self, username: str, display: str, full: str,
                          name: str, size: int, image_only: bool,
                          dry_run: bool) -> Dict[str, object]:
        _ensure_libs()
        if not _has_accessibility():
            raise WechatautoError(
                "需要给运行 Python 的终端授予「辅助功能」权限（系统设置 → 隐私与安全性 → 辅助功能）")
        pid, app_path = _find_wechat_process(self.app_path)
        previous_front = _front_application_info()
        with _AxApp(pid) as holder:
            app = holder.ref
            if not _ensure_main_window(app, pid, app_path, self.timeout):
                raise WechatautoError("微信主窗口未就绪，请先打开微信主界面")
            before = _main_state(app)
            previous_chat = str(before.get("chat") or "")
            picker_started = False
            base = {
                "kind": "image" if image_only else "file",
                "username": username, "display_name": display,
                "path": full, "file_name": name, "size": size,
            }
            try:
                _open_chat(app, pid, display, self.timeout)
                state = _main_state(app)
                if state["chat"] != display:
                    raise WechatautoError("当前会话不是「%s」" % display)
                if not state["has_input"]:
                    raise WechatautoError("没有找到聊天输入框")
                if state["draft"]:
                    raise WechatautoError("目标会话输入框已有草稿，请先清空或保存")
                if dry_run:
                    return {
                        **base, "sent": False, "dry_run": True,
                        "previous_chat": previous_chat,
                        "restored_previous": self._restore(
                            app, pid, previous_chat, display),
                    }
                if _has_identifier(app, "open-panel") or _has_identifier(app, "GoToWindow"):
                    raise WechatautoError("微信已有打开的文件选择框，请先关闭后再发送")
                picker_started = True
                _select_file_with_picker(app, pid, full, name, self.timeout)
                mode = _submit_selected_file(app, pid, display, name, self.timeout)
                restored = self._restore(app, pid, previous_chat, display)
                return {
                    **base, "sent": True, "dry_run": False,
                    "submission": mode, "previous_chat": previous_chat,
                    "restored_previous": restored,
                }
            except Exception:
                try:
                    if picker_started:
                        _dismiss_open_panel(app, pid)
                        if _main_state(app)["draft"] == "\ufffc":
                            self._clear_draft(app)
                    self._restore(app, pid, previous_chat, display)
                except Exception:
                    pass
                raise
            finally:
                _restore_front_if_wechat(previous_front, pid, self.timeout)

    def send_voice(self, chat: str, duration: float = 3.0,
                   dry_run: bool = False) -> Dict[str, object]:
        """点击微信「发语音」按钮录制麦克风并发送语音消息。

        注意：这是实时录麦克风；发送本地音频文件为语音条请用
        :meth:`send_voice_file`。
        """
        db = self._db()
        username, display = resolve_target(db, chat)
        seconds = validate_voice_seconds(duration)
        if not _SEND_LOCK.acquire(timeout=max(1.0, self.timeout * 2)):
            raise WechatautoError("另一个界面发送操作正在进行")
        try:
            return self._send_voice_locked(
                username, display, seconds, bool(dry_run))
        finally:
            _SEND_LOCK.release()

    def send_voice_file(self, chat: str, path: str, dry_run: bool = False,
                        fallback: bool = True) -> Dict[str, object]:
        """把 1–60 秒本地音频文件切成微信语音条发送。

        优先自动识别 BlackHole/Soundflower/Loopback/VB-Cable 等回环虚拟声卡
        （可用 ``WECHATAUTO_VOICE_DEVICE`` 指定声卡名），通过临时切换默认输入
        让微信录制虚拟声卡的回环输出。支持 ffmpeg 可解码的 wav/mp3/m4a/aiff 等。

        Args:
            fallback: 缺少虚拟声卡或 ffmpeg 时回退为普通文件附件（默认 True），
                结果会带 ``fallback="attachment"`` 与原因；设 False 则直接报错。
        """
        from .voice_route import (
            VoiceRouteUnavailable, ffmpeg_output_device_index,
            find_ffmpeg, find_loopback_device, prepared_voice_audio,
        )
        db = self._db()
        username, display = resolve_target(db, chat)
        try:
            loopback = find_loopback_device()
            ffmpeg = find_ffmpeg()
            output_index = ffmpeg_output_device_index(
                str(ffmpeg), str(loopback["name"]))
        except VoiceRouteUnavailable as exc:
            if not fallback:
                raise
            result = self.send_file(chat, path, dry_run=dry_run)
            result.update({
                "fallback": "attachment",
                "fallback_reason": str(exc),
                "requested_kind": "voice",
            })
            return result
        if not _SEND_LOCK.acquire(timeout=max(1.0, self.timeout * 2)):
            raise WechatautoError("另一个界面发送操作正在进行")
        try:
            with prepared_voice_audio(path) as audio:
                return self._send_voice_file_locked(
                    username, display, audio, loopback, output_index,
                    bool(dry_run))
        finally:
            _SEND_LOCK.release()

    def post_moment(self, text: str = "", images=None,
                    dry_run: bool = False) -> Dict[str, object]:
        """发表一条微信朋友圈（纯文字或文字 + 1–9 张图片）。

        通过「发现 → 朋友圈」的发表入口操作微信界面；返回值含确认到的
        ``moment_id`` / ``create_time``。``dry_run=True`` 只校验参数并检查
        朋友圈发表入口，不打开编辑窗口、不发布。
        """
        from .moments_ui import post_moment
        if not _SEND_LOCK.acquire(timeout=max(1.0, self.timeout * 2)):
            raise WechatautoError("另一个界面发送操作正在进行")
        try:
            return post_moment(
                self._db(), text, images=images, dry_run=bool(dry_run),
                timeout=self.timeout, app_path=self.app_path)
        finally:
            _SEND_LOCK.release()

    def _send_voice_file_locked(self, username: str, display: str, audio: dict,
                                blackhole: dict, output_index: int,
                                dry_run: bool) -> Dict[str, object]:
        from .voice_route import (
            get_default_input_device_id, play_audio_to_device,
            set_default_input_device_id,
        )
        _ensure_libs()
        if not _has_accessibility():
            raise WechatautoError(
                "需要给运行 Python 的终端授予「辅助功能」权限（系统设置 → 隐私与安全性 → 辅助功能）")
        pid, app_path = _find_wechat_process(self.app_path)
        previous_front = _front_application_info()
        with _AxApp(pid) as holder:
            app = holder.ref
            if not _ensure_main_window(app, pid, app_path, self.timeout):
                raise WechatautoError("微信主窗口未就绪，请先打开微信主界面")
            before = _main_state(app)
            previous_chat = str(before.get("chat") or "")
            recording_started = False
            input_switched = False
            original_input = None
            base = {
                "kind": "voice", "source": "file",
                "username": username, "display_name": display,
                "path": audio["source_path"], "file_name": audio["file_name"],
                "source_size": audio["source_size"],
                "duration": audio["duration"],
                "virtual_device": blackhole["name"],
            }
            try:
                _open_chat(app, pid, display, self.timeout)
                state = _main_state(app)
                if state["chat"] != display:
                    raise WechatautoError("当前会话不是「%s」" % display)
                if not state["has_input"]:
                    raise WechatautoError("没有找到聊天输入框")
                if state["draft"]:
                    raise WechatautoError("目标会话输入框已有草稿，请先清空或保存")
                button = _find_voice_start(app)
                if not button:
                    raise WechatautoError("没有找到「发语音」按钮")
                try:
                    center = _element_center(button)
                finally:
                    _release(button)
                if not center:
                    raise WechatautoError("无法定位「发语音」按钮")
                if dry_run:
                    return {
                        **base, "sent": False, "dry_run": True,
                        "previous_chat": previous_chat,
                        "restored_previous": self._restore(
                            app, pid, previous_chat, display),
                    }
                original_input = get_default_input_device_id()
                set_default_input_device_id(int(blackhole["id"]))
                input_switched = True
                if get_default_input_device_id() != int(blackhole["id"]):
                    raise WechatautoError("切换默认输入设备到 BlackHole 失败")
                time.sleep(0.25)
                before_rows = _chat_row_titles(app)
                recording_started = True
                _click_point(center[0], center[1], pid)
                preview = None
                preview_found = False
                deadline = time.monotonic() + max(1.0, self.timeout)
                while time.monotonic() < deadline:
                    preview = _find_voice_preview_send(app)
                    if preview:
                        _release(preview)
                        preview = None
                        preview_found = True
                        break
                    time.sleep(0.05)
                if not preview_found:
                    raise WechatautoError(
                        "语音录制后未出现「发送语音」按钮，请检查麦克风权限与虚拟声卡")
                play_audio_to_device(
                    str(audio["ffmpeg"]), str(audio["wav_path"]),
                    int(output_index), float(audio["duration"]),
                    timeout=max(15.0, float(audio["duration"]) + 15.0))
                time.sleep(0.05)
                preview = _find_voice_preview_send(app)
                if preview:
                    try:
                        _click_element(preview, pid)
                    finally:
                        _release(preview)
                if not _confirm_voice_sent(app, before_rows, self.timeout):
                    raise WechatautoError(
                        "已播放音频并提交语音，但未确认新语音消息，发送结果未知，请检查微信")
                assert original_input is not None
                set_default_input_device_id(int(original_input))
                input_switched = False
                restored = self._restore(app, pid, previous_chat, display)
                return {
                    **base, "sent": True, "dry_run": False,
                    "previous_chat": previous_chat,
                    "restored_previous": restored,
                }
            except Exception:
                try:
                    if recording_started:
                        _cancel_voice_preview(app, pid)
                except Exception:
                    pass
                if input_switched and original_input is not None:
                    try:
                        set_default_input_device_id(int(original_input))
                        input_switched = False
                    except Exception:
                        pass
                try:
                    self._restore(app, pid, previous_chat, display)
                except Exception:
                    pass
                raise
            finally:
                if input_switched and original_input is not None:
                    try:
                        set_default_input_device_id(int(original_input))
                    except Exception:
                        pass
                _restore_front_if_wechat(previous_front, pid, self.timeout)

    def _send_voice_locked(self, username: str, display: str,
                           duration: float, dry_run: bool) -> Dict[str, object]:
        _ensure_libs()
        if not _has_accessibility():
            raise WechatautoError(
                "需要给运行 Python 的终端授予「辅助功能」权限（系统设置 → 隐私与安全性 → 辅助功能）")
        pid, app_path = _find_wechat_process(self.app_path)
        previous_front = _front_application_info()
        with _AxApp(pid) as holder:
            app = holder.ref
            if not _ensure_main_window(app, pid, app_path, self.timeout):
                raise WechatautoError("微信主窗口未就绪，请先打开微信主界面")
            before = _main_state(app)
            previous_chat = str(before.get("chat") or "")
            recording_started = False
            base = {
                "kind": "voice", "source": "microphone", "username": username,
                "display_name": display, "duration": duration,
            }
            try:
                _open_chat(app, pid, display, self.timeout)
                state = _main_state(app)
                if state["chat"] != display:
                    raise WechatautoError("当前会话不是「%s」" % display)
                if not state["has_input"]:
                    raise WechatautoError("没有找到聊天输入框")
                if state["draft"]:
                    raise WechatautoError("目标会话输入框已有草稿，请先清空或保存")
                button = _find_voice_start(app)
                if not button:
                    raise WechatautoError("没有找到「发语音」按钮")
                try:
                    center = _element_center(button)
                finally:
                    _release(button)
                if not center:
                    raise WechatautoError("无法定位「发语音」按钮")
                if dry_run:
                    return {
                        **base, "sent": False, "dry_run": True,
                        "previous_chat": previous_chat,
                        "restored_previous": self._restore(
                            app, pid, previous_chat, display),
                    }
                before_rows = _chat_row_titles(app)
                recording_started = True
                record_start = time.monotonic()
                _click_point(center[0], center[1], pid)
                preview = None
                deadline = time.monotonic() + max(1.0, self.timeout)
                while time.monotonic() < deadline:
                    preview = _find_voice_preview_send(app)
                    if preview:
                        break
                    time.sleep(0.1)
                if not preview:
                    raise WechatautoError(
                        "语音录制后未出现「发送语音」按钮，请检查麦克风权限与录制时长")
                try:
                    # 微信点击语音按钮后即开始录音，直到点击「发送语音」才结束。
                    remaining = duration - (time.monotonic() - record_start)
                    if remaining > 0:
                        time.sleep(remaining)
                    _release(preview)
                    preview = _find_voice_preview_send(app)
                    if not preview:
                        raise WechatautoError("语音录制过程中「发送语音」按钮消失")
                    _click_element(preview, pid)
                finally:
                    _release(preview)
                if not _confirm_voice_sent(app, before_rows, self.timeout):
                    raise WechatautoError(
                        "已点击发送语音但未确认新语音消息，发送结果未知，请检查微信")
                restored = self._restore(app, pid, previous_chat, display)
                return {
                    **base, "sent": True, "dry_run": False,
                    "previous_chat": previous_chat,
                    "restored_previous": restored,
                }
            except Exception:
                try:
                    if recording_started:
                        _cancel_voice_preview(app, pid)
                    self._restore(app, pid, previous_chat, display)
                except Exception:
                    pass
                raise
            finally:
                _restore_front_if_wechat(previous_front, pid, self.timeout)

    def _send_locked(self, username: str, display: str, text: str,
                     dry_run: bool) -> Dict[str, object]:
        _ensure_libs()
        if not _has_accessibility():
            raise WechatautoError(
                "需要给运行 Python 的终端授予「辅助功能」权限（系统设置 → 隐私与安全性 → 辅助功能）")
        pid, app_path = _find_wechat_process(self.app_path)
        previous_front = _front_application_info()
        with _AxApp(pid) as holder:
            app = holder.ref
            if not _ensure_main_window(app, pid, app_path, self.timeout):
                raise WechatautoError("微信主窗口未就绪，请先打开微信主界面")
            before = _main_state(app)
            previous_chat = str(before.get("chat") or "")
            draft_set = False
            try:
                _open_chat(app, pid, display, self.timeout)
                state = _main_state(app)
                if state["chat"] != display:
                    raise WechatautoError("当前会话不是「%s」" % display)
                if not state["has_input"]:
                    raise WechatautoError("没有找到聊天输入框")
                if state["draft"]:
                    raise WechatautoError("目标会话输入框已有草稿，请先清空或保存")
                field = _main_window_element(app, "chat_input_field")
                if not field:
                    raise WechatautoError("没有找到聊天输入框")
                try:
                    if not _set_str(field, "AXValue", text):
                        raise WechatautoError("写入聊天输入框失败")
                    draft_set = True
                finally:
                    _release(field)
                time.sleep(0.25)
                if _main_state(app)["draft"] != text:
                    self._clear_draft(app)
                    draft_set = False
                    raise WechatautoError("输入框内容与待发送文本不一致，已取消发送")
                if dry_run:
                    self._clear_draft(app)
                    draft_set = False
                    return {
                        "sent": False, "dry_run": True, "username": username,
                        "display_name": display, "text": text,
                        "previous_chat": previous_chat,
                        "restored_previous": self._restore(app, pid, previous_chat, display),
                    }
                self._click_send(app, pid)
                deadline = time.monotonic() + max(0.5, self.timeout)
                sent = False
                while time.monotonic() < deadline:
                    if _main_state(app)["draft"] == "":
                        sent = True
                        break
                    time.sleep(0.1)
                if not sent:
                    raise WechatautoError(
                        "已点击发送但输入框未清空，发送结果未知，请检查微信")
                restored = self._restore(app, pid, previous_chat, display)
                return {
                    "sent": True, "dry_run": False, "username": username,
                    "display_name": display, "text": text,
                    "previous_chat": previous_chat,
                    "restored_previous": restored,
                }
            except Exception:
                try:
                    if draft_set and _main_state(app)["draft"]:
                        self._clear_draft(app)
                    self._restore(app, pid, previous_chat, display)
                except Exception:
                    pass
                raise
            finally:
                _restore_front_if_wechat(previous_front, pid, self.timeout)

    @staticmethod
    def _clear_draft(app) -> None:
        field = _main_window_element(app, "chat_input_field")
        if not field:
            return
        try:
            _set_str(field, "AXValue", "")
        finally:
            _release(field)

    @staticmethod
    def _click_send(app, pid: int) -> None:
        win = _main_window(app)
        if not win:
            raise WechatautoError("没有找到微信主窗口")
        els = _all_elements(win)
        try:
            button = None
            for el in els:
                if _get_str(el, "AXRole") != "AXButton":
                    continue
                title = _get_str(el, "AXTitle")
                if title in ("发送", "Send"):
                    button = el
                    break
            if not button:
                raise WechatautoError("没有找到「发送」按钮")
            enabled = _get_bool(button, "AXEnabled")
            if enabled is False:
                raise WechatautoError("「发送」按钮当前不可用")
            center = _element_center(button)
            if not center:
                raise WechatautoError("无法定位「发送」按钮")
            _click_point(center[0], center[1], pid)
        finally:
            _release_all(els)
            _release(win)

    def _restore(self, app, pid: int, previous_chat: str, sent_to: str) -> bool:
        if not previous_chat or previous_chat == sent_to:
            return True
        try:
            _open_chat(app, pid, previous_chat, self.timeout)
            return _main_state(app)["chat"] == previous_chat
        except Exception:
            return False


if sys.platform == "win32":
    # Windows 下对外保持 WeChatSender 接口一致，具体驱动见 sender_windows。
    from wechatauto.sender_windows import WeChatSender  # noqa: F401


__all__ = [
    "WeChatSender",
    "resolve_target",
    "validate_attachment",
    "validate_text",
    "validate_voice_seconds",
    "search_item_identifier_matches",
]
