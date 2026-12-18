# -*- coding: utf-8 -*-
"""界面发送的离线纯逻辑单测：只测目标解析/文本校验/搜索匹配，不驱动微信。"""

import os
import sys
import tempfile
import unittest
from unittest import mock

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from wechatauto import moments_ui, sender, voice_route  # noqa: E402
from wechatauto.exceptions import WechatautoError  # noqa: E402


class _FakeDB:
    def __init__(self, contacts=None):
        self.contacts = contacts if contacts is not None else [
            {"username": "filehelper", "nick_name": "文件传输助手", "remark": ""},
            {"username": "wxid_a", "nick_name": "Alice", "remark": "A"},
            {"username": "room@chatroom", "nick_name": "Test Group", "remark": ""},
        ]

    def search_contact(self, keyword):
        return [dict(c) for c in self.contacts
                if keyword in (c.get("username", "") + c.get("nick_name", "")
                               + c.get("remark", ""))]

    def get_nickname(self, user):
        for c in self.contacts:
            if c["username"] == user:
                return c.get("remark") or c.get("nick_name") or user
        return user

    def group_name_to_id(self, name):
        return "room@chatroom" if name == "Test Group" else None

    def group_id_to_name(self, gid):
        return "Test Group" if gid == "room@chatroom" else None


class TestResolveTarget(unittest.TestCase):
    def test_filehelper_and_wxid(self):
        db = _FakeDB()
        self.assertEqual(sender.resolve_target(db, "filehelper"),
                         ("filehelper", "文件传输助手"))
        self.assertEqual(sender.resolve_target(db, "wxid_a"), ("wxid_a", "A"))

    def test_exact_contact_remark_name(self):
        db = _FakeDB()
        self.assertEqual(sender.resolve_target(db, "A"), ("wxid_a", "A"))

    def test_group_name_and_ambiguous_contact_rejected(self):
        db = _FakeDB()
        self.assertEqual(sender.resolve_target(db, "Test Group"),
                         ("room@chatroom", "Test Group"))
        db2 = _FakeDB([
            {"username": "wxid_1", "nick_name": "Same", "remark": ""},
            {"username": "wxid_2", "nick_name": "Same", "remark": ""},
        ])
        with self.assertRaises(WechatautoError):
            sender.resolve_target(db2, "Same")

    def test_duplicate_display_name_rejected_even_with_username(self):
        db = _FakeDB([
            {"username": "wxid_1", "nick_name": "Same", "remark": ""},
            {"username": "wxid_2", "nick_name": "Same", "remark": ""},
        ])
        with self.assertRaises(WechatautoError):
            sender.resolve_target(db, "wxid_1")

    def test_unknown_target_rejected(self):
        with self.assertRaises(WechatautoError):
            sender.resolve_target(_FakeDB(), "no-such-chat")


class TestValidateText(unittest.TestCase):
    def test_empty_and_nul_and_long(self):
        for bad in ["", "   \n\t", "a\x00b", "x" * 4097]:
            with self.subTest(bad=bad[:8]):
                with self.assertRaises(WechatautoError):
                    sender.validate_text(bad)
        self.assertEqual(sender.validate_text("你好\nworld"), "你好\nworld")


class TestSearchMatchingAndChunks(unittest.TestCase):
    def test_exact_search_identifiers_only(self):
        self.assertTrue(sender.search_item_identifier_matches(
            "search_item_Alice", "Alice"))
        self.assertTrue(sender.search_item_identifier_matches(
            "search_item_function_文件传输助手", "文件传输助手"))
        self.assertFalse(sender.search_item_identifier_matches(
            "session_item_Alice", "Alice"))
        self.assertFalse(sender.search_item_identifier_matches(
            "search_item_Alice2", "Alice"))
        self.assertFalse(sender.search_item_identifier_matches(
            "search_item_Alice", "Ali"))

    def test_utf16_chunks_preserve_emoji_and_limit_units(self):
        text = "a😀b" * 20 + "尾"
        chunks = sender._utf16_chunks(text)
        self.assertEqual("".join(chunks), text)
        for chunk in chunks:
            self.assertLessEqual(len(chunk.encode("utf-16-le")) // 2, 20)


class TestVoiceFileFallback(unittest.TestCase):
    def _sender(self):
        class _FallbackSender(sender.WeChatSender):
            def __init__(self):
                super().__init__(db=_FakeDB())
                self.calls = []

            def send_file(self, chat, path, dry_run=False):
                self.calls.append((chat, path, dry_run))
                return {
                    "kind": "file", "sent": not dry_run, "dry_run": dry_run,
                    "username": "filehelper", "display_name": "文件传输助手",
                    "file_name": os.path.basename(path),
                }

        return _FallbackSender()

    def test_missing_route_falls_back_to_attachment(self):
        s = self._sender()
        with mock.patch(
            "wechatauto.voice_route.find_loopback_device",
            side_effect=voice_route.VoiceRouteUnavailable("未安装虚拟声卡"),
        ):
            result = s.send_voice_file(
                "filehelper", "/tmp/voice.wav", dry_run=True)
        self.assertEqual(result["fallback"], "attachment")
        self.assertEqual(result["requested_kind"], "voice")
        self.assertEqual(result["fallback_reason"], "未安装虚拟声卡")
        self.assertTrue(result["dry_run"])
        self.assertEqual(s.calls, [("filehelper", "/tmp/voice.wav", True)])

    def test_missing_route_with_fallback_disabled_raises(self):
        s = self._sender()
        with mock.patch(
            "wechatauto.voice_route.find_loopback_device",
            side_effect=voice_route.VoiceRouteUnavailable("未安装虚拟声卡"),
        ):
            with self.assertRaises(voice_route.VoiceRouteUnavailable):
                s.send_voice_file(
                    "filehelper", "/tmp/voice.wav", fallback=False)


class TestAttachmentAndVoiceValidation(unittest.TestCase):
    def test_attachment_file_and_image_rules(self):
        with tempfile.TemporaryDirectory() as tmp:
            txt = os.path.join(tmp, "note.txt")
            png = os.path.join(tmp, "pic.PNG")
            with open(txt, "wb") as f:
                f.write(b"hello")
            with open(png, "wb") as f:
                f.write(b"png")
            full, name, size = sender.validate_attachment(txt)
            self.assertEqual((full, name, size), (txt, "note.txt", 5))
            full, name, size = sender.validate_attachment(png, image_only=True)
            self.assertEqual((full, name, size), (png, "pic.PNG", 3))
            with self.assertRaises(WechatautoError):
                sender.validate_attachment(txt, image_only=True)
            with self.assertRaises(WechatautoError):
                sender.validate_attachment(os.path.join(tmp, "missing.txt"))
            with self.assertRaises(WechatautoError):
                sender.validate_attachment(tmp)
            with self.assertRaises(WechatautoError):
                sender.validate_attachment("  ")

    def test_voice_duration_bounds(self):
        self.assertEqual(sender.validate_voice_seconds(1), 1.0)
        self.assertEqual(sender.validate_voice_seconds(60), 60.0)
        for bad in (0.5, 60.1, True, "3", None):
            with self.subTest(bad=bad):
                with self.assertRaises(WechatautoError):
                    sender.validate_voice_seconds(bad)


class TestMomentValidation(unittest.TestCase):
    def test_moment_text_and_images_rules(self):
        self.assertEqual(moments_ui.validate_moment_text(None), "")
        self.assertEqual(moments_ui.validate_moment_text("你好\n世界"), "你好\n世界")
        with self.assertRaises(WechatautoError):
            moments_ui.validate_moment_text("bad\x00text")
        with self.assertRaises(WechatautoError):
            moments_ui.validate_moment_text("a" * 8193)
        self.assertEqual(len(moments_ui.validate_moment_text("😀" * 4096)), 4096)
        self.assertEqual(moments_ui.validate_moment_images(None), [])
        with self.assertRaises(WechatautoError):
            moments_ui.validate_moment_images("not-a-list")

        with tempfile.TemporaryDirectory() as tmp:
            pngs = []
            for index in range(10):
                path = os.path.join(tmp, "p%d.png" % index)
                with open(path, "wb") as f:
                    f.write(b"png")
                pngs.append(path)
            txt = os.path.join(tmp, "note.txt")
            with open(txt, "wb") as f:
                f.write(b"x")
            self.assertEqual(len(moments_ui.validate_moment_images(pngs[:9])), 9)
            with self.assertRaises(WechatautoError):
                moments_ui.validate_moment_images(pngs)
            with self.assertRaises(WechatautoError):
                moments_ui.validate_moment_images([txt])
            with self.assertRaises(WechatautoError):
                moments_ui._normalize_input("  ", [])
            text, images = moments_ui._normalize_input("", [pngs[0]])
            self.assertEqual((text, len(images)), ("", 1))
            text, images = moments_ui._normalize_input("图文", [pngs[0]])
            self.assertEqual((text, len(images)), ("图文", 1))


if __name__ == "__main__":
    unittest.main(verbosity=2)
