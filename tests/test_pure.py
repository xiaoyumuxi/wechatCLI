"""wechatauto 纯逻辑层最小单测（不触微信、不开窗口、不动鼠标键盘）。

运行方式（任意装有依赖的 Python，在本目录）::

    python -m unittest discover -s tests -v

覆盖对象都是「输入→输出确定」的纯函数：密钥校验、内容格式化、密钥缓存封装。
UI 驱动、DB 解密等需要真机/真库的部分不在本文件范围。
"""

import hashlib
import hmac as hmac_mod
import os
import struct
import sys
import unittest

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from wechatauto.db import (  # noqa: E402
    PAGE_SZ,
    RESERVE_SZ,
    WeChatDB,
    _protect_key_cache,
    _unprotect_key_cache,
    _verify_enc_key,
)


def _make_page1(key: bytes, salt: bytes, body_seed: int = 7) -> bytes:
    """按 _verify_enc_key 的算法合成一页「合法」的 page1。

    布局：salt(16) + 密文区(至 PAGE_SZ-RESERVE_SZ+16) + ... + 尾部 HMAC(64)。
    """
    page = bytearray(PAGE_SZ)
    page[0:16] = salt
    for i in range(16, PAGE_SZ - RESERVE_SZ + 16):
        page[i] = (i * body_seed + 3) % 256
    mac_salt = bytes(b ^ 0x3A for b in salt)
    mac_key = hashlib.pbkdf2_hmac("sha512", key, mac_salt, 2, dklen=32)
    hm = hmac_mod.new(mac_key, bytes(page[16: PAGE_SZ - RESERVE_SZ + 16]),
                      hashlib.sha512)
    hm.update(struct.pack("<I", 1))
    page[PAGE_SZ - 64: PAGE_SZ] = hm.digest()
    return bytes(page)


class TestVerifyEncKey(unittest.TestCase):
    KEY = bytes(range(32))
    SALT = bytes(range(16, 32))

    def setUp(self):
        self.page = _make_page1(self.KEY, self.SALT)

    def test_correct_key_and_header_salt(self):
        self.assertTrue(_verify_enc_key(self.KEY, self.page))

    def test_wrong_key_rejected(self):
        bad = bytes(range(1, 33))
        self.assertFalse(_verify_enc_key(bad, self.page))

    def test_48byte_raw_key_with_explicit_salt(self):
        self.assertTrue(_verify_enc_key(self.KEY + self.SALT, self.page))

    def test_explicit_salt_overrides_header(self):
        bad_header = bytearray(self.page)
        bad_header[0:16] = b"\x00" * 16
        self.assertTrue(_verify_enc_key(self.KEY, bytes(bad_header),
                                        salt=self.SALT))
        self.assertFalse(_verify_enc_key(self.KEY, self.page, salt=b"\x00" * 8))

    def test_short_page_rejected(self):
        self.assertFalse(_verify_enc_key(self.KEY, self.page[:PAGE_SZ - 1]))


class TestProbableKey(unittest.TestCase):
    def test_good_key(self):
        self.assertTrue(WeChatDB._probable_key(bytes(range(32))))

    def test_wrong_length(self):
        self.assertFalse(WeChatDB._probable_key(bytes(range(31))))

    def test_low_entropy(self):
        self.assertFalse(WeChatDB._probable_key(b"\x01" * 32))


class TestFriendlyContent(unittest.TestCase):
    def test_plain_utf8(self):
        self.assertEqual(WeChatDB._friendly_content("你好".encode(), "文本"), "你好")

    def test_image_md5_extracted(self):
        blob = b"\xff\xfe<msg><img md5=\"aabbccdd00112233445566778899eeff\"/>\x00"
        self.assertEqual(
            WeChatDB._friendly_content(blob, "图片"),
            "[图片 md5=aabbccdd00112233445566778899eeff]")

    def test_undecodable_falls_back_to_type(self):
        self.assertEqual(WeChatDB._friendly_content(b"\xff\xfe\x00\x01", "语音"),
                         "[语音]")


class TestKeyCacheCrypto(unittest.TestCase):
    """密钥缓存封装：明文往返、旧缓存前缀拒绝。"""

    def test_round_trip(self):
        payload = b'{"chat_a.db": "aabb", "chat_b.db": "ccdd"}'
        blob = _protect_key_cache(payload)
        self.assertEqual(blob, payload)
        self.assertEqual(_unprotect_key_cache(blob), payload)

    def test_plaintext_passthrough(self):
        old = b'{"chat.db": "eeff"}'
        self.assertEqual(_unprotect_key_cache(old), old)

    def test_corrupt_prefixed_rejected(self):
        self.assertEqual(_unprotect_key_cache(b"dpapi1:not-base64!!"), b"")
        self.assertEqual(_unprotect_key_cache(b"dpapi1:AAAA"), b"")


if __name__ == "__main__":
    unittest.main(verbosity=2)
