# -*- coding: utf-8 -*-
"""macOS 微信 4.x 朋友圈发表（UI Accessibility 驱动，可选能力）。

流程：
- 切到微信「发现 → 朋友圈」，确认没有已有草稿/文件选择框；
- 纯文字：右键「发表」→「发表文字」→ 填写正文 → 点击「发表」；
- 图文：点击「发表」→ 文件选择框选图（最多 9 张，后续通过「添加图片」）→
  填写正文 → 点击「发表」；
- 通过本地朋友圈库快照确认新动态出现，并恢复原来的主界面（如会话页）。

不注入微信进程、不修改微信数据；需要终端有「辅助功能」权限。
测试发朋友圈后可用 :func:`delete_latest_own_moment` 删除刚发布的动态。
"""
from __future__ import annotations

import time
from typing import Dict, List, Optional, Tuple

from . import sender as ui
from .exceptions import WechatautoError

MAX_MOMENT_TEXT_UTF16 = 8192
MAX_MOMENT_IMAGES = 9

_TITLE_POST = ("发表", "Post")
_TITLE_CANCEL = ("取消", "Cancel")
_TITLE_DISCOVER = ("发现", "Discover")
_TITLE_MOMENTS = ("朋友圈", "Moments")
_TITLE_CHAT_TAB = ("微信", "Chats")
_TITLE_POST_TEXT = ("发表文字", "Post Text")
_TITLE_ADD_IMAGE = ("添加图片", "Add Image")
_TITLE_IMAGE = ("图片", "Image")
_TITLE_DISCARD = ("不保留", "Discard", "Don't Keep", "Delete Draft")


# ---------------------------------------------------------------------------
# 输入校验
# ---------------------------------------------------------------------------
def validate_moment_text(text) -> str:
    if text is None:
        return ""
    if not isinstance(text, str):
        raise WechatautoError("朋友圈文字必须是字符串")
    if "\x00" in text:
        raise WechatautoError("朋友圈文字不能包含 NUL 字符")
    units = len(text.encode("utf-16-le")) // 2
    if units > MAX_MOMENT_TEXT_UTF16:
        raise WechatautoError(
            "朋友圈文字过长（最多 %d 个 UTF-16 字符）" % MAX_MOMENT_TEXT_UTF16)
    return text


def validate_moment_images(images) -> List[str]:
    if images is None:
        return []
    if isinstance(images, (str, bytes)):
        raise WechatautoError("images 必须是文件路径列表")
    try:
        items = list(images)
    except TypeError:
        raise WechatautoError("images 必须是文件路径列表")
    if len(items) > MAX_MOMENT_IMAGES:
        raise WechatautoError("朋友圈最多支持 %d 张图片" % MAX_MOMENT_IMAGES)
    out = []
    for path in items:
        full, _, _ = ui.validate_attachment(path, image_only=True)
        out.append(full)
    return out


def _normalize_input(text, images) -> Tuple[str, List[str]]:
    normalized = validate_moment_text(text)
    normalized_images = validate_moment_images(images)
    if not normalized_images and not normalized.strip():
        raise WechatautoError("朋友圈内容不能为空：请提供文字或图片")
    if not normalized.strip():
        normalized = ""
    return normalized, normalized_images


# ---------------------------------------------------------------------------
# AX 基础操作
# ---------------------------------------------------------------------------
def _find_in_any_window(app, predicate):
    windows = ui._get_array(app, "AXWindows")
    try:
        for win in windows:
            els = ui._all_elements(win)
            try:
                for el in els:
                    if predicate(el):
                        ui._CF.CFRetain(el)
                        return el
            finally:
                ui._release_all(els)
        return None
    finally:
        ui._release_all(windows)


def _main_app_window(app):
    windows = ui._get_array(app, "AXWindows")
    try:
        for win in windows:
            if ui._get_str(win, "AXTitle") in ("微信", "WeChat"):
                ui._CF.CFRetain(win)
                return win
        for win in windows:
            if ui._get_str(win, "AXRole") == "AXWindow":
                els = ui._all_elements(win)
                try:
                    if any(ui._get_str(e, "AXIdentifier") == "sns_list" for e in els):
                        ui._CF.CFRetain(win)
                        return win
                finally:
                    ui._release_all(els)
        return None
    finally:
        ui._release_all(windows)


def _wait_identifier(app, ident: str, timeout: float):
    deadline = time.monotonic() + max(0.5, timeout)
    while time.monotonic() < deadline:
        ref = ui._find_identifier(app, ident)
        if ref:
            return ref
        time.sleep(0.1)
    return None


def _has_moments_feed(app) -> bool:
    ref = ui._find_identifier(app, "sns_list")
    if ref:
        ui._release(ref)
        return True
    return False


def _wait_moments_feed(app, timeout: float) -> bool:
    deadline = time.monotonic() + max(0.5, timeout)
    while time.monotonic() < deadline:
        if _has_moments_feed(app):
            return True
        time.sleep(0.1)
    return False


def _wait_chat_view(app, timeout: float) -> bool:
    deadline = time.monotonic() + max(0.5, timeout)
    while time.monotonic() < deadline:
        ref = ui._find_identifier(app, "chat_input_field")
        if ref:
            ui._release(ref)
            return True
        ref = ui._find_identifier(app, "session_list")
        if ref:
            ui._release(ref)
            return True
        time.sleep(0.1)
    return False


def _click_button_in(win, names, pid: int) -> bool:
    button = ui._find_button(win, names=names)
    if not button:
        return False
    try:
        ui._click_element(button, pid)
        return True
    finally:
        ui._release(button)


def _ensure_moments_feed(app, pid: int, timeout: float) -> bool:
    """确保当前显示朋友圈列表；返回是否由本函数切换了视图。"""
    if _has_moments_feed(app):
        return False
    deadline = time.monotonic() + max(1.0, timeout)
    clicked_discover = False
    while time.monotonic() < deadline:
        if _has_moments_feed(app):
            return True
        win = _main_app_window(app)
        if not win:
            raise WechatautoError("没有找到微信主窗口")
        try:
            moments_button = ui._find_button(win, names=_TITLE_MOMENTS)
            if moments_button:
                center = ui._element_center(moments_button)
                ui._release(moments_button)
                if center:
                    ui._click_point(center[0], center[1], pid)
                    if _wait_moments_feed(
                            app, max(1.0, deadline - time.monotonic())):
                        return True
                    continue
            if not clicked_discover:
                if not _click_button_in(win, _TITLE_DISCOVER, pid):
                    raise WechatautoError("没有找到「发现」侧栏按钮")
                clicked_discover = True
        finally:
            ui._release(win)
        time.sleep(0.1)
    raise WechatautoError("未能打开微信「朋友圈」页面")


def _restore_chat_view(app, pid: int, timeout: float) -> bool:
    win = _main_app_window(app)
    if not win:
        return False
    try:
        if _click_button_in(win, _TITLE_CHAT_TAB, pid):
            return _wait_chat_view(app, timeout)
        return False
    finally:
        ui._release(win)


def _right_click_point(x: float, y: float, pid: int) -> None:
    ui._click_point(x, y, pid, button=1)


# ---------------------------------------------------------------------------
# 朋友圈发表窗口
# ---------------------------------------------------------------------------
def _find_moment_composer(app):
    """查找正在编辑朋友圈的 AXSheet（包含输入框 + 发表/取消按钮）。"""
    windows = ui._get_array(app, "AXWindows")
    sheets = []
    try:
        for win in windows:
            els = ui._all_elements(win)
            try:
                for el in els:
                    if ui._get_str(el, "AXRole") == "AXSheet":
                        ui._CF.CFRetain(el)
                        sheets.append(el)
            finally:
                ui._release_all(els)
        for sheet in sheets:
            rel = ui._all_elements(sheet)
            try:
                has_text = any(ui._get_str(x, "AXRole") == "AXTextArea" for x in rel)
                has_post = any(
                    ui._get_str(x, "AXRole") == "AXButton"
                    and ui._get_str(x, "AXTitle") in _TITLE_POST for x in rel)
                has_cancel = any(
                    ui._get_str(x, "AXRole") == "AXButton"
                    and ui._get_str(x, "AXTitle") in _TITLE_CANCEL for x in rel)
                if has_text and has_post and has_cancel:
                    ui._CF.CFRetain(sheet)
                    return sheet
            finally:
                ui._release_all(rel)
        return None
    finally:
        ui._release_all(sheets)
        ui._release_all(windows)


def _composer_present(app) -> bool:
    composer = _find_moment_composer(app)
    if composer:
        ui._release(composer)
        return True
    return False


def _wait_moment_composer(app, timeout: float):
    deadline = time.monotonic() + max(0.5, timeout)
    while time.monotonic() < deadline:
        composer = _find_moment_composer(app)
        if composer:
            return composer
        time.sleep(0.1)
    return None


def _composer_caption(composer):
    els = ui._all_elements(composer)
    try:
        for el in els:
            if ui._get_str(el, "AXRole") == "AXTextArea":
                ui._CF.CFRetain(el)
                return el
        return None
    finally:
        ui._release_all(els)


def _composer_image_count(composer) -> int:
    els = ui._all_elements(composer)
    try:
        count = 0
        for el in els:
            role = ui._get_str(el, "AXRole")
            if role not in ("AXStaticText", "AXButton"):
                continue
            title = ui._get_str(el, "AXTitle")
            value = ui._get_str(el, "AXValue")
            if title in _TITLE_IMAGE or value in _TITLE_IMAGE:
                count += 1
        return count
    finally:
        ui._release_all(els)


def _find_add_image(composer):
    els = ui._all_elements(composer)
    try:
        for el in els:
            role = ui._get_str(el, "AXRole")
            if role not in ("AXButton", "AXStaticText"):
                continue
            title = ui._get_str(el, "AXTitle")
            value = ui._get_str(el, "AXValue")
            if title in _TITLE_ADD_IMAGE or value in _TITLE_ADD_IMAGE:
                ui._CF.CFRetain(el)
                return el
        return None
    finally:
        ui._release_all(els)


def _toolbar_post_button(app):
    win = _main_app_window(app)
    if not win:
        return None
    try:
        return ui._find_button(win, names=_TITLE_POST)
    finally:
        ui._release(win)


def _pick_path_in_open_panel(app, pid: int, path: str, timeout: float) -> None:
    panel = _wait_identifier(app, "open-panel", timeout)
    if not panel:
        raise WechatautoError("微信没有打开文件选择框")
    ui._release(panel)
    ui._press_key_hid(pid, 5, ui._CMD_MASK | ui._SHIFT_MASK)
    field = None
    deadline = time.monotonic() + max(1.0, timeout)
    while time.monotonic() < deadline:
        field = ui._find_identifier(app, "PathTextField")
        if field:
            break
        time.sleep(0.1)
    if not field:
        raise WechatautoError("没有找到文件选择框的路径输入栏")
    try:
        if not ui._set_str(field, "AXValue", path):
            raise WechatautoError("无法写入文件路径")
    finally:
        ui._release(field)

    resolved = False
    deadline = time.monotonic() + max(1.0, timeout)
    while time.monotonic() < deadline:
        goto = ui._find_identifier(app, "GoToWindow")
        if goto:
            els = ui._all_elements(goto)
            try:
                if any(ui._get_str(el, "AXValue") == path for el in els):
                    resolved = True
                    break
            finally:
                ui._release_all(els)
                ui._release(goto)
        time.sleep(0.1)
    if not resolved:
        raise WechatautoError("文件路径未在微信选择框中解析：%s" % path)

    ui._press_key_hid(pid, 36)
    deadline = time.monotonic() + max(1.0, timeout)
    while ui._has_identifier(app, "GoToWindow"):
        if time.monotonic() >= deadline:
            raise WechatautoError("文件路径跳转超时")
        time.sleep(0.1)

    open_button = ui._wait_sheet_button(
        app, "open-panel", ("打开", "Open", "Choose", "选择"), max(1.0, timeout))
    if not open_button:
        raise WechatautoError("没有找到文件选择框的「打开」按钮")
    try:
        if not ui._perform_action(open_button):
            ui._click_element(open_button, pid)
    finally:
        ui._release(open_button)
    deadline = time.monotonic() + max(1.0, timeout)
    while ui._has_identifier(app, "open-panel"):
        if time.monotonic() >= deadline:
            raise WechatautoError("微信文件选择框未关闭")
        time.sleep(0.1)


def _open_text_composer(app, pid: int, timeout: float):
    button = _toolbar_post_button(app)
    if not button:
        raise WechatautoError("没有找到朋友圈「发表」按钮")
    try:
        center = ui._element_center(button)
    finally:
        ui._release(button)
    if not center:
        raise WechatautoError("无法定位朋友圈「发表」按钮")
    _right_click_point(center[0], center[1], pid)
    item = None
    deadline = time.monotonic() + max(1.0, timeout)
    while time.monotonic() < deadline:
        item = _find_in_any_window(
            app, lambda e: ui._get_str(e, "AXRole") == "AXMenuItem"
            and ui._get_str(e, "AXTitle") in _TITLE_POST_TEXT)
        if item:
            break
        time.sleep(0.1)
    if not item:
        raise WechatautoError("右键「发表」后没有找到「发表文字」菜单")
    try:
        ic = ui._element_center(item)
    finally:
        ui._release(item)
    if not ic:
        raise WechatautoError("无法定位「发表文字」菜单")
    ui._click_point(ic[0], ic[1], pid)
    composer = _wait_moment_composer(app, timeout)
    if not composer:
        raise WechatautoError("没有打开微信朋友圈文字发表窗口")
    return composer


def _open_image_composer(app, pid: int, images: List[str],
                         timeout: float):
    button = _toolbar_post_button(app)
    if not button:
        raise WechatautoError("没有找到朋友圈「发表」按钮")
    try:
        center = ui._element_center(button)
    finally:
        ui._release(button)
    if not center:
        raise WechatautoError("无法定位朋友圈「发表」按钮")
    ui._click_point(center[0], center[1], pid)
    _pick_path_in_open_panel(app, pid, images[0], timeout)
    composer = _wait_moment_composer(app, timeout)
    if not composer:
        raise WechatautoError("选择图片后没有打开微信朋友圈发表窗口")

    for index, image in enumerate(images[1:], start=2):
        added = _find_add_image(composer)
        if not added:
            ui._release(composer)
            raise WechatautoError("没有找到朋友圈「添加图片」控件")
        try:
            ac = ui._element_center(added)
        finally:
            ui._release(added)
        if not ac:
            ui._release(composer)
            raise WechatautoError("无法定位朋友圈「添加图片」控件")
        ui._click_point(ac[0], ac[1], pid)
        _pick_path_in_open_panel(app, pid, image, timeout)
        ui._release(composer)
        composer = _wait_moment_composer(app, timeout)
        if not composer:
            raise WechatautoError("添加第 %d 张图片后发表窗口消失" % index)
        # 等缩略图数量加载出来（允许微信稍后异步更新）。
        deadline = time.monotonic() + max(1.0, timeout)
        while time.monotonic() < deadline:
            if _composer_image_count(composer) >= index:
                break
            time.sleep(0.1)
    return composer


def _cancel_moment_composer(app, pid: int, timeout: float = 2.0) -> bool:
    composer = _find_moment_composer(app)
    if not composer:
        return True
    try:
        cancel = ui._find_button(composer, names=_TITLE_CANCEL)
        if cancel:
            try:
                ui._click_element(cancel, pid)
            finally:
                ui._release(cancel)
        time.sleep(0.35)
        deadline = time.monotonic() + max(0.5, timeout)
        while time.monotonic() < deadline:
            if not _composer_present(app):
                return True
            discard = _find_in_any_window(
                app, lambda e: ui._get_str(e, "AXRole") == "AXButton"
                and ui._get_str(e, "AXTitle") in _TITLE_DISCARD)
            if discard:
                try:
                    dc = ui._element_center(discard)
                finally:
                    ui._release(discard)
                if dc:
                    ui._click_point(dc[0], dc[1], pid)
                time.sleep(0.3)
            else:
                time.sleep(0.1)
        return not _composer_present(app)
    finally:
        ui._release(composer)


def _cancel_drafts_and_picker(app, pid: int, timeout: float) -> None:
    try:
        if ui._has_identifier(app, "open-panel") or ui._has_identifier(app, "GoToWindow"):
            ui._dismiss_open_panel(app, pid)
    except Exception:
        pass
    try:
        _cancel_moment_composer(app, pid, timeout)
    except Exception:
        pass


def _own_moments(db):
    from .moment import MomentDB
    return MomentDB(db).get_my_moments(limit=20)


def _moment_snapshot(db) -> Optional[set]:
    try:
        return {m.get("id") for m in _own_moments(db) if m.get("id")}
    except Exception:
        return None


def _wait_new_moment(db, before_ids: set, text: str, timeout: float):
    deadline = time.monotonic() + max(1.0, timeout)
    while time.monotonic() < deadline:
        try:
            items = _own_moments(db)
        except Exception:
            items = []
        for item in items:
            moment_id = item.get("id")
            if not moment_id or moment_id in before_ids:
                continue
            item_text = item.get("text") or ""
            if text and item_text != text:
                continue
            return item
        time.sleep(0.2)
    return None


# ---------------------------------------------------------------------------
# 发表 / 测试清理
# ---------------------------------------------------------------------------
def post_moment(db, text: str = "", images=None, dry_run: bool = False,
                timeout: float = 5.0, app_path: Optional[str] = None) -> Dict[str, object]:
    """发表一条朋友圈（文字和/或 1–9 张图片）。

    调用方需持有 ``sender._SEND_LOCK``（``WeChatSender.post_moment`` 已处理）。
    返回包含 ``sent``、``dry_run``、``text``、``images``、``image_count``，
    真实发布时附带确认到的 ``moment_id`` / ``create_time``。
    """
    normalized_text, normalized_images = _normalize_input(text, images)
    ui._ensure_libs()
    if not ui._has_accessibility():
        raise WechatautoError(
            "需要给运行 Python 的终端授予「辅助功能」权限（系统设置 → 隐私与安全性 → 辅助功能）")
    pid, app_path_actual = ui._find_wechat_process(app_path)
    previous_front = ui._front_application_info()
    with ui._AxApp(pid) as holder:
        app = holder.ref
        if not ui._ensure_main_window(app, pid, app_path_actual, timeout):
            raise WechatautoError("微信主窗口未就绪，请先打开微信主界面")
        was_moments = _has_moments_feed(app)
        navigated = False
        published_clicked = False
        try:
            if not was_moments:
                navigated = _ensure_moments_feed(app, pid, timeout)
            if _composer_present(app):
                raise WechatautoError("微信已有朋友圈发表窗口/草稿，请先处理")
            if ui._has_identifier(app, "open-panel") or ui._has_identifier(app, "GoToWindow"):
                raise WechatautoError("微信已有打开的文件选择框，请先关闭")
            base = {
                "kind": "moment",
                "text": normalized_text,
                "images": list(normalized_images),
                "image_count": len(normalized_images),
            }
            if dry_run:
                button = _toolbar_post_button(app)
                if not button:
                    raise WechatautoError("没有找到朋友圈「发表」按钮")
                ui._release(button)
                restored = True if was_moments else _restore_chat_view(app, pid, timeout)
                return {
                    **base, "sent": False, "dry_run": True,
                    "navigated_moments": navigated,
                    "restored_previous": restored,
                }

            before_ids = _moment_snapshot(db)
            if normalized_images:
                if ui._frontmost_pid() != pid:
                    ui._activate(pid, app_path_actual, timeout)
                composer = _open_image_composer(
                    app, pid, normalized_images, timeout)
            else:
                composer = _open_text_composer(app, pid, timeout)
            try:
                caption = _composer_caption(composer)
                if not caption:
                    raise WechatautoError("没有找到朋友圈正文输入框")
                try:
                    if ui._get_str(caption, "AXValue"):
                        raise WechatautoError("朋友圈正文输入框已有内容，已取消发表")
                    if normalized_text:
                        if not ui._set_str(caption, "AXValue", normalized_text):
                            raise WechatautoError("写入朋友圈正文失败")
                finally:
                    ui._release(caption)
                time.sleep(0.25)
                caption = _composer_caption(composer)
                if not caption:
                    raise WechatautoError("朋友圈正文输入框消失")
                try:
                    if ui._get_str(caption, "AXValue") != normalized_text:
                        raise WechatautoError("朋友圈正文回读不一致，已取消发表")
                finally:
                    ui._release(caption)
                post_button = ui._find_button(composer, names=_TITLE_POST)
                if not post_button:
                    raise WechatautoError("没有找到朋友圈发布窗口里的「发表」按钮")
                try:
                    ui._click_element(post_button, pid)
                    published_clicked = True
                finally:
                    ui._release(post_button)
            finally:
                ui._release(composer)

            deadline = time.monotonic() + max(1.0, timeout)
            while _composer_present(app):
                if time.monotonic() >= deadline:
                    raise WechatautoError(
                        "点击发表后朋友圈编辑窗口未关闭，发送结果未知，请检查微信")
                time.sleep(0.1)

            new_moment = None
            if before_ids is not None:
                new_moment = _wait_new_moment(
                    db, before_ids, normalized_text, max(timeout, 6.0))
                if not new_moment:
                    raise WechatautoError(
                        "已点击发表但未确认新朋友圈，发送结果未知，请检查微信")
            restored = True if was_moments else _restore_chat_view(app, pid, timeout)
            result = {
                **base, "sent": True, "dry_run": False,
                "navigated_moments": navigated,
                "restored_previous": restored,
                "confirmed_via": "db" if new_moment else "ui",
            }
            if new_moment:
                result["moment_id"] = new_moment.get("id")
                result["create_time"] = new_moment.get("create_time")
            return result
        except Exception:
            try:
                if published_clicked:
                    # 发布动作已经触发；不强行取消可能正在提交的发表窗口。
                    pass
                else:
                    _cancel_drafts_and_picker(app, pid, timeout)
                if not was_moments:
                    _restore_chat_view(app, pid, timeout)
            except Exception:
                pass
            raise
        finally:
            ui._restore_front_if_wechat(previous_front, pid, timeout)


def delete_latest_own_moment(db, marker_text: Optional[str] = None,
                             timeout: float = 5.0,
                             app_path: Optional[str] = None) -> Dict[str, object]:
    """删除最新一条自己的朋友圈（可选按正文标记匹配），用于测试清理。

    通过界面底部垃圾桶图标删除，并用本地朋友圈库确认已消失。
    """
    ui._ensure_libs()
    if not ui._has_accessibility():
        raise WechatautoError(
            "需要给运行 Python 的终端授予「辅助功能」权限（系统设置 → 隐私与安全性 → 辅助功能）")
    if not ui._SEND_LOCK.acquire(timeout=max(1.0, timeout * 2)):
        raise WechatautoError("另一个界面发送操作正在进行")
    try:
        pid, app_path_actual = ui._find_wechat_process(app_path)
        previous_front = ui._front_application_info()
        with ui._AxApp(pid) as holder:
            app = holder.ref
            if not ui._ensure_main_window(app, pid, app_path_actual, timeout):
                raise WechatautoError("微信主窗口未就绪，请先打开微信主界面")
            was_moments = _has_moments_feed(app)
            try:
                if not was_moments:
                    _ensure_moments_feed(app, pid, timeout)
                if _composer_present(app):
                    raise WechatautoError("微信已有朋友圈发表窗口/草稿，无法删除测试朋友圈")
                if ui._has_identifier(app, "open-panel") or ui._has_identifier(app, "GoToWindow"):
                    raise WechatautoError("微信已有打开的文件选择框，无法删除测试朋友圈")
                items = _own_moments(db)
                if not items:
                    return {"kind": "moment_delete", "deleted": False, "reason": "no_own_moment"}
                target = None
                if marker_text:
                    for item in items:
                        if (item.get("text") or "") == marker_text:
                            target = item
                            break
                    if not target:
                        return {
                            "kind": "moment_delete", "deleted": False,
                            "reason": "marker_not_found",
                        }
                else:
                    target = items[0]
                if items[0].get("id") != target.get("id"):
                    raise WechatautoError(
                        "目标朋友圈不是最新一条，无法安全自动删除")
                target_id = target.get("id")
                if not target_id:
                    raise WechatautoError("目标朋友圈缺少 id")

                # 等待自己的目标动态出现在列表中，并用卡片标题定位其几何位置。
                marker = marker_text or (target.get("text") or "")
                nickname = target.get("nickname") or ""
                card_rect = None
                refreshed = False
                deadline = time.monotonic() + max(timeout, 5.0)
                while time.monotonic() < deadline:
                    sns = _wait_identifier(app, "sns_list", 0.5)
                    if sns:
                        try:
                            rows = ui._get_array(sns, "AXChildren")
                            try:
                                for row in rows:
                                    title = ui._get_str(row, "AXTitle")
                                    if marker_text:
                                        matched = marker_text in title
                                    elif marker:
                                        matched = marker in title
                                    else:
                                        matched = bool(nickname) and title.startswith(nickname)
                                    if not matched:
                                        continue
                                    pos = ui._get_point(row, "AXPosition")
                                    size = ui._get_point(row, "AXSize")
                                    if pos and size:
                                        card_rect = (pos[0], pos[1], size[1])
                                        break
                            finally:
                                ui._release_all(rows)
                        finally:
                            ui._release(sns)
                    if card_rect:
                        break
                    if not refreshed and time.monotonic() > deadline - max(timeout, 5.0) + 1.5:
                        win = _main_app_window(app)
                        if win:
                            try:
                                _click_button_in(win, ("刷新", "Refresh"), pid)
                            finally:
                                ui._release(win)
                        refreshed = True
                    time.sleep(0.1)
                if not card_rect:
                    raise WechatautoError("朋友圈列表里没有找到目标朋友圈卡片")
                card_x, card_y, card_h = card_rect

                # 底部时间戳右侧的垃圾桶图标不对 Accessibility 暴露；
                # 按其相对位置扫描点击，确认弹窗出现后点「删除」并用 DB 确认。
                deleted = False
                offsets_y = [card_h - 17, card_h - 15, card_h - 19]
                for dy in offsets_y:
                    for off_x in range(100, 181, 4):
                        ui._click_point(card_x + off_x, card_y + dy, pid)
                        confirm = None
                        confirm_deadline = time.monotonic() + 0.5
                        while time.monotonic() < confirm_deadline:
                            confirm = _find_in_any_window(
                                app, lambda e: ui._get_str(e, "AXRole") == "AXButton"
                                and ui._get_str(e, "AXTitle") in ("删除", "Delete"))
                            if confirm:
                                break
                            time.sleep(0.1)
                        if not confirm:
                            continue
                        try:
                            cc = ui._element_center(confirm)
                            if cc:
                                ui._click_point(cc[0], cc[1], pid)
                        finally:
                            ui._release(confirm)
                        confirm_deadline = time.monotonic() + max(2.0, timeout)
                        while time.monotonic() < confirm_deadline:
                            try:
                                now_items = _own_moments(db)
                            except Exception:
                                now_items = []
                            if not any(m.get("id") == target_id for m in now_items):
                                deleted = True
                                break
                            time.sleep(0.2)
                        if deleted:
                            break
                    if deleted:
                        break
                if not deleted:
                    raise WechatautoError("未能删除测试朋友圈，请手动检查朋友圈页面")
                restored = True if was_moments else _restore_chat_view(app, pid, timeout)
                return {
                    "kind": "moment_delete", "deleted": True,
                    "moment_id": target_id,
                    "restored_previous": restored,
                }
            except Exception:
                try:
                    if not was_moments:
                        _restore_chat_view(app, pid, timeout)
                except Exception:
                    pass
                raise
            finally:
                ui._restore_front_if_wechat(previous_front, pid, timeout)
    finally:
        ui._SEND_LOCK.release()


__all__ = [
    "MAX_MOMENT_TEXT_UTF16",
    "MAX_MOMENT_IMAGES",
    "validate_moment_text",
    "validate_moment_images",
    "post_moment",
    "delete_latest_own_moment",
]
