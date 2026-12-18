# -*- coding: utf-8 -*-
"""微信 4.x 媒体文件读取与下载（图片解密、语音、视频、文件）。

与 :mod:`wechatauto.db` 配合使用：``db`` 提供解密后的消息行（含 local_type、
server_id、packed_info），本模块负责把媒体内容从本地取回/解密/落地。

支持的媒体（local_type 见 :data:`wechatauto.db.MSG_TYPE_NAMES`）::

    local_type 3   图片     → 会话目录 msg/attach/<会话md5>/<YYYY-MM>/Img/<md5>.dat
    local_type 34  语音     → message/media_0.db VoiceInfo.voice_data（SILK 二进制）
    local_type 43  视频     → msg/video/<YYYY-MM>/<id>.mp4（未落地时返回 None）
    local_type 49 / (6<<32)|49 文件 → msg/file/<YYYY-MM>/<原文件名>，原名优先取
                            文件消息 XML，兼容资源库中的旧版纯文件名

图片加密（v2 格式，本库已在本机验证）::

    结构: [6B sig 07 08 56 32 08 07][4B aes_size LE][4B xor_size LE][1B pad]
          [aes 密文(ECB, PKCS7, 对齐 16B)][raw 明文][xor 密文]

    - AES 密钥: 16 字节 ASCII，可由 kvcomm 文件名离线派生并持久化缓存。
      通过 AES-ECB 解首块密文、校验 JPEG/PNG 魔数反推出。
    - XOR 密钥: 单字节，等于 cfgDword 低字节（本机 2026-09-19 实测
      295/295 个 Sns 缓存容器与聊天 .dat 一致）；拿不到 cfg 时才退回
      缩略图尾部统计反推（``key = tail[0] ^ 0xFF``）。
    - 尾部页脚: Sns 缓存有 189/295 个容器在 ``FF D9`` 之后还追加 24 字节
      页脚，所以「明文末尾 == FF D9」不能当硬判据，解密后按结束标记裁剪。

用法::

    from wechatauto import WeChatDB, MediaDownloader
    db = WeChatDB()
    md = MediaDownloader(db)
    md.download_media(chat_user, msg_row["local_id"])   # 按类型自动分发
"""

from __future__ import annotations

import glob
import hashlib
import html
import json
import os
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import time
import wave
import xml.etree.ElementTree as ET
from typing import List, Optional, Tuple
from wechatauto.logger import wxlog

V1_MAGIC = b"\x07\x08\x05\x56\x02\x05"
V2_MAGIC = b"\x07\x08\x56\x32\x08\x07"
V1_HEADER_SZ = 22  # 6B sig + 16B xor key
AES16_RE = re.compile(rb"[0-9a-zA-Z]{16,32}")
DEFAULT_SAVE_PATH = os.path.join(os.path.expanduser("~"), "Documents", "wechatauto_media")
# 49 是旧版文件码；复合应用消息只接受 subtype=6，不能把链接/引用也当文件。
_FILE_TYPES = (49, (6 << 32) | 49)
# 合并转发（聊天记录卡片）：appmsg subtype 19。内嵌 recordinfo 里 datatype=8 的
# 文件项带原文件名（datatitle）与 fullmd5/datasize，微信打开过即落在
# msg/file/<YYYY-MM>/<原文件名>（与普通文件同构），可按名导出。
FORWARD_TYPE = (19 << 32) | 49


def _jpeg_like(pt: bytes) -> bool:
    # JPEG: SOI 之后必须是合法段标记。只查前 3 字节会让原始字节滑窗
    # 命中大量假阳性（ff d8 ff + 随机字节）。真 key 解出的是 JFIF/Exif。
    if pt[:3] == b"\xff\xd8\xff":
        if pt[3] == 0xE0 and pt[5:10] == b"JFIF\x00":
            return True
        if pt[3] == 0xE1 and pt[5:10] == b"Exif\x00\x00":
            return True
        # 其余合法段标记，配合后续 00 长度高字节再收一层
        if pt[3] in (0xE0, 0xE1, 0xE2, 0xDB, 0xC0, 0xC2, 0xDA, 0xEE) and pt[4] == 0:
            return True
        return False
    return (
        pt[:4] in (b"\x89PNG", b"GIF8", b"RIFF")
        or pt[:4] == b"wxgf"  # 微信动画表情容器
    )


def aligned_aes_block_size(aes_size: int) -> int:
    return aes_size + (16 - aes_size % 16) if aes_size % 16 else aes_size + 16


def _aes_key_bytes(key: str) -> bytes:
    """密钥字符串还原成 16 字节。raw key 用 latin-1 存，不能走 UTF-8。"""
    data = key.encode("latin-1")
    return data[:16] if len(data) >= 16 else data.ljust(16, b"\x00")


def _clean_account_id(name: str) -> str:
    """账号目录名去掉 ``_xxxx`` 后缀（如 wxid_abc_236a → wxid_abc）。"""
    if "_" in name:
        base, suffix = name.rsplit("_", 1)
        if (len(base) >= 8 and len(suffix) >= 4
                and all(c in "0123456789abcdefABCDEF" for c in suffix)):
            return base
    return name


def _kvcomm_codes(db) -> List[int]:
    """从 kvcomm 的 ``key_<code>_*.statistic`` 文件名读取候选 cfgDword（纯文件）。

    macOS 在 ``~/Library/Containers/com.tencent.xinWeChat/Data/Documents/app_data``，
    Windows 在 ``%APPDATA%\\Tencent\\xwechat`` 下的 net/ilink/kvcomm 或账号目录附近
    写入这些统计文件；文件名里第一段数字即 cfgDword（4.2.1.52 实测与图片密钥
    派生一致）。按修改时间倒序返回去重后的整数候选，供上层逐个派生并用真实图片
    密文验证。
    """
    dirs = []
    bases = []
    if sys.platform == "win32":
        appdata = os.environ.get("APPDATA")
        if appdata:
            bases.append(os.path.join(appdata, "Tencent", "xwechat"))
    else:
        bases.append(os.path.join(
            os.path.expanduser("~"), "Library", "Containers",
            "com.tencent.xinWeChat", "Data", "Documents", "app_data"))
    for base in bases:
        if not os.path.isdir(base):
            continue
        try:
            for entry in os.scandir(base):
                if not entry.is_dir():
                    continue
                for rel in ("kvcomm", os.path.join("net", "kvcomm"),
                            os.path.join("ilink", "kvcomm")):
                    p = os.path.join(entry.path, rel)
                    if os.path.isdir(p):
                        dirs.append(p)
        except OSError:
            pass
        direct = os.path.join(base, "kvcomm")
        if os.path.isdir(direct):
            dirs.append(direct)
    for anchor in (getattr(db, "db_dir", None), getattr(db, "account_dir", None)):
        if not anchor:
            continue
        parent = os.path.dirname(os.path.abspath(anchor))
        for rel in ("kvcomm", os.path.join("net", "kvcomm"),
                    os.path.join("ilink", "kvcomm")):
            p = os.path.join(parent, rel)
            if os.path.isdir(p):
                dirs.append(p)
    entries = []
    seen = set()
    for d in dict.fromkeys(dirs):
        try:
            names = os.listdir(d)
        except OSError:
            continue
        for fn in names:
            if not (fn.startswith("key_") and fn.endswith(".statistic")):
                continue
            rest = fn[len("key_"):]
            code_txt = rest.split("_", 1)[0]
            if not code_txt.isdigit():
                continue
            code = int(code_txt)
            if code in seen:
                continue
            seen.add(code)
            try:
                mtime = os.path.getmtime(os.path.join(d, fn))
            except OSError:
                mtime = 0
            entries.append((mtime, code))
    entries.sort(reverse=True)
    return [code for _, code in entries]


# Sns 缓存容器会在图片结束标记之后再追加一段页脚（实测 24 字节）。只按
# 「明文末尾 == FF D9」判定密钥，会让这类容器退回错误密钥并留下坏尾。
_FOOTER_MAX = 32

_IMG_END_MARK = (
    (b"\xff\xd8", b"\xff\xd9"),
    (b"\x89PNG\r\n\x1a\n", b"\x49\x45\x4e\x44\xae\x42\x60\x82"),
)


def strip_container_footer(plain: bytes) -> Tuple[bytes, int]:
    """按图片结束标记裁掉尾部页脚，返回 (明文, 被裁掉的字节数)。"""
    for soi, end in _IMG_END_MARK:
        if not plain.startswith(soi) or len(plain) <= len(end):
            continue
        if plain.endswith(end):
            return plain, 0
        i = plain.rfind(end)
        if i > 0 and len(plain) - i - len(end) <= _FOOTER_MAX:
            return plain[:i + len(end)], len(plain) - i - len(end)
    return plain, 0


class ImageKeyUnavailable(RuntimeError):
    """本次没有找到可验证的图片密钥。"""


def _find_silkdec() -> Optional[str]:
    """定位 SILK 解码器 silkdec（微信语音转 PCM 用）。

    查找顺序：环境变量 WECHATAUTO_SILKDEC → Windows 包内
    ``wechatauto/bin/silkdec.exe`` → PATH。找不到返回 None
    （调用方退回 .silk 原文件）。
    """
    env = os.environ.get("WECHATAUTO_SILKDEC")
    if env and os.path.isfile(env):
        return env
    if sys.platform == "win32":
        bundled = os.path.join(
            os.path.dirname(os.path.abspath(__file__)), "bin", "silkdec.exe")
        if os.path.isfile(bundled):
            return bundled
        return shutil.which("silkdec.exe") or shutil.which("silkdec")
    return shutil.which("silkdec")


class MediaDownloader:
    """微信 4.x 媒体下载器"""

    def __init__(self, db, save_dir: Optional[str] = None,
                 image_key: Optional[str] = None,
                 cfg_dword: Optional[int] = None, *,
                  image_key_scan_timeout: Optional[float] = None):
        self.db = db
        self.save_dir = save_dir or DEFAULT_SAVE_PATH
        self._image_key = image_key  # 显式注入的图片 AES 密钥
        self._cfg_dword = cfg_dword  # cfg+0x40, 派生图片密钥(最佳方案)
        self._xor_key: Optional[int] = None
        self._img_key: Optional[Tuple[str, int]] = None
        self._key_probe: Optional[bytes] = None
        self._image_key_scan_timeout = image_key_scan_timeout
        self._image_key_scan_deadline: Optional[float] = None

    @staticmethod
    def derive_image_keys(cfg_dword: int, wxid: str) -> Tuple[str, int]:
        """cfgDword 派生图片密钥(微信 4.x 最佳方案, 实测 3000/3000 验证)。

        imageXorKey = cfgDword & 0xFF
        imageAesKey = MD5(str(cfgDword) + wxid)[:16]   # 前 16 位即真 AES-128 密钥
        """
        xor_key = cfg_dword & 0xFF
        aes_key = hashlib.md5(
            ("%d" % cfg_dword + wxid).encode("utf-8")).hexdigest()[:16]
        return aes_key, xor_key

    def _derive_cfg_key(self, probe: Optional[bytes] = None) -> Optional[Tuple[str, int]]:
        """cfgDword 派生并验证; 优先显式注入, 否则用 db.cfg_dword(自动提取)。"""
        cfg_dword = self._cfg_dword
        if cfg_dword is None:
            cfg_dword = getattr(self.db, "cfg_dword", None)
        # 4.2.0.53：db.extract_image_key_seed 已解出 MD5hex32（image_digest）——
        # 存储摘要前 16 字符就是 ASCII AES key，优先于复算（复算依赖 cfgDword 精确值）。
        digest = getattr(self.db, "image_digest", None)
        if digest and re.fullmatch(r"[0-9a-f]{32}", digest):
            aes_key = digest[:16]
            xor_key = cfg_dword & 0xFF if cfg_dword else None
            if self._validate_key(aes_key, probe):
                return aes_key, (xor_key or 0)
        if not cfg_dword:
            cfg_dword = self._scan_cfg_dword(probe)
            if cfg_dword:
                # 命中后缓存，避免同一 MediaDownloader 内每张图重复扫描内存
                self._cfg_dword = cfg_dword
                try:
                    if getattr(self.db, "cfg_dword", None) is None:
                        self.db.cfg_dword = cfg_dword
                except Exception:
                    pass
        if not cfg_dword:
            return None
        aes_key, xor_key = self.derive_image_keys(cfg_dword, self.db.wxid)
        if self._validate_key(aes_key, probe):
            return aes_key, xor_key
        return None

    def _scan_cfg_dword(self, probe: Optional[bytes] = None) -> Optional[int]:
        """4.2.1.52 单例/地标链失效时，按 wxid 结构定位 cfgDword 并派生验证。

        候选须能派生出解密 probe 的 key 才算命中；只读不写。
        """
        if probe is None:
            probe = self._probe_ct()
        if not probe:
            return None
        wxid = getattr(self.db, "wxid", None)
        if not wxid:
            return None

        def validate(n: int) -> bool:
            aes_key, _ = self.derive_image_keys(n, wxid)
            return self._validate_key(aes_key, probe)

        # 0) kvcomm 离线候选：key_<code>_*.statistic 文件名即 cfgDword，纯文件毫秒级。
        #    不需要微信进程在运行，也不需要扫内存。
        for code in _kvcomm_codes(self.db):
            try:
                if validate(code):
                    return code
            except Exception:
                continue

        if sys.platform != "win32":
            return None
        find_pids = getattr(self.db, "_find_weixin_pids", None)
        if not callable(find_pids):
            return None
        pids = find_pids()
        if not pids:
            return None
        from wechatauto import win32_keys
        for pid in pids:
            found = win32_keys.scan_cfg_dword_by_wxid(pid, wxid, validate)
            if found:
                return found
        # 结构布局不成立时的兜底：缩略图统计出 XOR 密钥，全内存 uint32 筛选再验证。
        xor_key = self._get_xor_key(self._collect_templates())
        if xor_key is not None:
            for pid in pids:
                found = win32_keys.scan_cfg_dword_by_xor(pid, xor_key, validate)
                if found:
                    return found
        return None

    # ------------------------------------------------------------------
    # 图片密钥（kvcomm 派生 / 缩略图反推）
    # ------------------------------------------------------------------
    def _probe_ct(self, dat_path: Optional[str] = None) -> bytes:
        """取一张 V2 图片的密文首块，作为密钥反测试样"""
        if dat_path is None and self._key_probe is not None:
            return self._key_probe
        if dat_path is None:
            base = os.path.join(self.db.account_dir, "msg", "attach")
            hits = glob.glob(os.path.join(base, "*", "*", "Img", "*.dat"))
        else:
            hits = [dat_path]
        for path in hits:
            try:
                with open(path, "rb") as f:
                    head = f.read(32)
            except OSError:
                continue
            # 旧格式或未下载完整的文件不能用来否定图片 AES 密钥。
            if head[:6] == V2_MAGIC and len(head) >= 31:
                self._key_probe = head[15:31]
                return self._key_probe
        return b""

    def _validate_key(self, aes_key: str, probe: Optional[bytes] = None) -> bool:
        """用真实密文首块反测密钥是否有效"""
        if probe is None:
            probe = self._probe_ct()
        if not probe:
            return False
        try:
            from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
            dec = Cipher(algorithms.AES(_aes_key_bytes(aes_key)), modes.ECB()).decryptor()
            return _jpeg_like(dec.update(probe) + dec.finalize())
        except Exception:
            return False

    def _key_store(self) -> str:
        return os.path.join(self.db.workdir, "image_keys.json")

    def _load_persisted_key(self, probe: Optional[bytes] = None) -> Optional[str]:
        try:
            with open(self._key_store(), "r", encoding="utf-8") as f:
                saved = json.load(f)
            entry = saved.get(self.db.account)
        except (OSError, ValueError, json.JSONDecodeError):
            return None
        key = entry
        if isinstance(entry, dict):
            key = entry.get("key")
            xor = entry.get("xor")
            if isinstance(xor, int) and self._xor_key is None:
                self._xor_key = xor
        if key and self._validate_key(key, probe):
            return key
        return None

    def _persist_key(self, aes_key: str,
                     xor_key: Optional[int] = None) -> None:
        try:
            with open(self._key_store(), "r", encoding="utf-8") as f:
                saved = json.load(f)
        except (OSError, ValueError, json.JSONDecodeError):
            saved = {}
        old = saved.get(self.db.account)
        if xor_key is None and isinstance(old, dict) and old.get("key") == aes_key:
            return
        if xor_key is None:
            # 旧格式（纯字符串）：保留，回读时再按需推 XOR
            saved[self.db.account] = aes_key
        else:
            saved[self.db.account] = {"key": aes_key, "xor": int(xor_key)}
        try:
            os.makedirs(os.path.dirname(self._key_store()), exist_ok=True)
            with open(self._key_store(), "w", encoding="utf-8") as f:
                json.dump(saved, f, indent=2)
        except OSError:
            pass

    def _collect_templates(self, limit: int = 32, keep: int = 16) -> List[str]:
        """递归收集 *_t.dat 缩略图模板: 按修改时间降序取前 keep 个"""
        base = os.path.join(self.db.account_dir, "msg", "attach")
        hits = glob.glob(os.path.join(base, "*", "*", "Img", "*_t.dat"))
        hits.sort(key=os.path.getmtime, reverse=True)
        return hits[:keep]

    def _get_xor_key(self, templates: List[str]) -> Optional[int]:
        """文件尾统计推 XOR 密钥: 缩略图明文为 JPEG, 尾部固定 FF D9。

        读每个模板最后 2 字节 (x, y), 统计出现最多的组合;
        xorKey = x ^ 0xFF 且校验 y ^ 0xD9 == xorKey 才返回。
        """
        tails: Dict[Tuple[int, int], int] = {}
        for p in templates:
            try:
                with open(p, "rb") as f:
                    f.seek(-2, 2)
                    tail = f.read(2)
            except OSError:
                continue
            if len(tail) == 2:
                tails[(tail[0], tail[1])] = tails.get((tail[0], tail[1]), 0) + 1
        for (x, y), _ in sorted(tails.items(), key=lambda kv: -kv[1]):
            key = x ^ 0xFF
            if y ^ 0xD9 == key:
                return key
        return None

    def _derive_xor_key(self, dat_path: str) -> int:
        """从同图缩略图 <md5>_t.dat 尾部 FF D9 反推单字节 XOR 密钥。

        结束标记允许出现在文件末尾之前（最多回看 ``_FOOTER_MAX`` 字节）——
        Sns 缓存在 FF D9 之后还挂着页脚，只比对末两字节会退化成错误密钥。
        """
        for cand in (
            dat_path[:-4] + "_t.dat",
            dat_path[:-4] + "_h.dat",
            dat_path,
        ):
            if not os.path.exists(cand):
                continue
            try:
                with open(cand, "rb") as f:
                    f.seek(0, 2)
                    back = min(f.tell(), 2 + _FOOTER_MAX)
                    f.seek(-back, 2)
                    tail = f.read()
            except OSError:
                continue
            for off in range(len(tail) - 1):
                key = tail[-2 - off] ^ 0xFF
                if tail[-1 - off] ^ key == 0xD9:
                    return key

        return 0x88

    def _install_xor_key(self, probe: Optional[bytes] = None) -> int:
        """账号级单字节 XOR 密钥：cfgDword 低字节(权威) → 缩略图统计 → 0x88。

        缓存到 ``self._xor_key``。逐文件猜尾部只作兜底，因为带页脚的容器
        会让尾部判据失效。
        """
        if self._xor_key is not None:
            return self._xor_key
        cfg_dword = self._cfg_dword or getattr(self.db, "cfg_dword", None)
        if cfg_dword:
            self._xor_key = cfg_dword & 0xFF
            return self._xor_key
        # 缩略图尾部统计：纯文件读取，不必为拿 xor 触发内存扫描
        stat = self._get_xor_key(self._collect_templates())
        if stat is not None:
            self._xor_key = stat
            return self._xor_key
        derived = self._derive_cfg_key(probe)
        self._xor_key = derived[1] if derived else 0x88
        return self._xor_key

    def _scan_aes_key(self, monitor: bool = False,
                      monitor_timeout: float = 120.0,
                      probe: Optional[bytes] = None) -> Optional[str]:
        """Windows 扫描 Weixin.exe 内存寻找图片 AES 密钥；其他平台不扫描。"""
        if sys.platform != "win32":
            return None
        if probe is None:
            probe = self._probe_ct()
        if not probe:
            return None
        find_pids = getattr(self.db, "_find_weixin_pids", None)
        if not callable(find_pids):
            return None
        pids = find_pids()
        if not pids:
            return None
        from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
        from wechatauto import win32_keys
        limit = self._image_key_scan_timeout
        if limit is None:
            limit = 8.0
        deadline = time.monotonic() + max(0.0, float(limit))

        def is_valid(key16: bytes) -> bool:
            try:
                dec = Cipher(algorithms.AES(key16), modes.ECB()).decryptor()
                out = dec.update(probe) + dec.finalize()
            except Exception:
                return False
            return _jpeg_like(out)

        return win32_keys.scan_image_aes_key(pids, probe, is_valid, deadline)

    def detect_image_key(self, refresh: bool = False) -> Optional[Tuple[str, int]]:
        """返回 (AES 密钥, XOR 密钥)；失败返回 None。结果缓存，refresh=True 强制重扫。

        总流程:
          定位缓存目录 → 收集 *_t.dat 模板 → 文件尾推 XOR 密钥(众数统计)
          → 文件头取 AES 密文 → kvcomm cfgDword 派生 → AES-ECB 解密验证(JPEG SOI)。

        密钥来源优先级：显式注入 image_key → 本地缓存 → kvcomm cfgDword 派生。
        命中后持久化，下次免扫。
        """
        if self._img_key and not refresh:
            return self._img_key
        probe = self._probe_ct()
        if not probe:
            return None
        templates = self._collect_templates()
        # 1) XOR: 模板文件尾众数统计
        xor_key = self._get_xor_key(templates)
        if xor_key is None:
            xor_key = 0x88
        # 2) AES: 显式注入 → 本地缓存 → kvcomm/cfgDword 派生 → 内存扫描
        #    本地缓存排在最前：命中后无需任何内存扫描/派生（毫秒级）。
        aes_key = None
        if self._image_key and self._validate_key(self._image_key):
            aes_key = self._image_key
        if not aes_key:
            aes_key = self._load_persisted_key()
        if not aes_key:
            derived = self._derive_cfg_key(probe)
            if derived:
                self._xor_key = xor_key = derived[1]
                self._img_key = (derived[0], derived[1])
                self._persist_key(derived[0], derived[1])
                return self._img_key
        if not aes_key:
            aes_key = self._scan_aes_key(monitor=True)
            if aes_key:
                self._persist_key(aes_key, xor_key)
        if not aes_key:
            return None
        if self._xor_key is not None:
            xor_key = self._xor_key
        self._img_key = (aes_key, xor_key)
        return self._img_key

    # ------------------------------------------------------------------
    # 图片解密
    # ------------------------------------------------------------------
    def decrypt_image(self, dat_path: str, aes_key: Optional[str] = None,
                      xor_key: Optional[int] = None) -> bytes:
        """解密单个 .dat 为图片字节（自动识别 v1/v2 格式）"""
        with open(dat_path, "rb") as f:
            data = f.read()
        if not data:
            raise ValueError("空文件: %s" % dat_path)
        magic = data[:6]
        if magic == V2_MAGIC:
            return self._decrypt_v2(data, dat_path, aes_key, xor_key)
        if magic == V1_MAGIC:
            if xor_key is None:
                xor_key = self._derive_xor_key(dat_path)
            key = data[6:22]
            body = data[22:]
            return bytes(b ^ (xor_key & 0xFF) for b in body)
        # 早期纯异或格式：逐字节 ^ 0xFF（无签名），按 JPEG/PNG 魔数回退判断
        for cand in (0x88, 0x30, 0xFF, 0xE9):
            out = bytes(b ^ cand for b in data)
            if out[:3] == b"\xff\xd8\xff" or out[:4] == b"\x89PNG":
                return out
        raise ValueError("无法识别的图片加密格式: %s" % dat_path)

    def _resolve_aes_key(self, probe: Optional[bytes] = None) -> Optional[str]:
        """统一密钥解析：显式注入 → 本地缓存 → kvcomm cfgDword 派生"""
        if self._image_key and self._validate_key(self._image_key, probe):
            return self._image_key
        # 本地缓存优先：命中即返回，避免每次调用都触发 kvcomm/内存派生
        cached = self._load_persisted_key(probe)
        if cached:
            return cached
        derived = self._derive_cfg_key(probe)
        if derived:
            self._persist_key(derived[0], derived[1])
            return derived[0]
        key = self._scan_aes_key(monitor=True, probe=probe)
        if key:
            self._persist_key(key)
        return key

    def _decrypt_v2(self, data: bytes, dat_path: str,
                    aes_key: Optional[str], xor_key: Optional[int]) -> bytes:
        from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

        if len(data) < 31:
            raise ValueError("V2 图片密文首块不完整")
        # 始终验证本次目标；不覆盖共享探针，避免连续或并发解图相互误导。
        probe = data[15:31]
        aes_size, xor_size = struct.unpack_from("<LL", data, 6)
        # 先解析 AES 密钥：缓存命中时会顺手带出 XOR 密钥，避免再触发扫描/派生
        if aes_key is None:
            aes_key = self._resolve_aes_key(probe)
            if not aes_key:
                raise ImageKeyUnavailable(
                    "无法获取图片 AES 密钥：请保持微信登录，并先在微信聊天中"
                    "打开（点击查看大图）任意一张图片，再重试 detect_image_key()；"
                    "或通过 MediaDownloader(image_key='...') 手动传入密钥。"
                )
        if xor_key is None:
            xor_key = self._install_xor_key(probe)
        aes_blk = aligned_aes_block_size(aes_size)
        off = 15
        aes_data = data[off: off + aes_blk]
        off += aes_blk
        raw_data = data[off: len(data) - xor_size]
        xor_data = data[len(data) - xor_size:]
        dec = Cipher(algorithms.AES(_aes_key_bytes(aes_key)), modes.ECB()).decryptor()
        pt = dec.update(aes_data) + dec.finalize()
        pad = pt[-1] if pt else 0
        if 1 <= pad <= 16 and all(b == pad for b in pt[-pad:]):
            pt = pt[:-pad]
        out = pt + raw_data + bytes(b ^ (xor_key & 0xFF) for b in xor_data)
        out, footer = strip_container_footer(out)
        if footer:
            wxlog.debug("V2 尾部 %d 字节页脚已按结束标记裁剪: %s"
                        % (footer, dat_path))
        return out

    # ------------------------------------------------------------------
    # 定位本地文件
    # ------------------------------------------------------------------
    def _chat_md5(self, user: str) -> str:
        import hashlib
        return hashlib.md5(user.encode()).hexdigest()

    def _month_of(self, create_time: int) -> str:
        return time.strftime("%Y-%m", time.localtime(create_time))

    def _find_dat(self, user: str, md5: str, create_time: int,
                  thumbnail: bool = False) -> Optional[str]:
        base = os.path.join(self.db.account_dir, "msg", "attach", self._chat_md5(user))
        target = md5 + ("_t.dat" if thumbnail else ".dat")
        for root, _, files in os.walk(base):
            for f in files:
                if f == target:
                    return os.path.join(root, f)
        return None

    # ------------------------------------------------------------------
    # 三档副本：_h.dat(原件) / .dat(微信下发的那一份，可能是完整图也可能是预览版) / _t.dat(预览图)
    # ------------------------------------------------------------------
    IMAGE_TIERS = ("original", "mid", "thumb")

    # 预览窗里那颗缩放切换键的两个状态名（同一颗按钮，Name 随显示状态变）：
    #   「图片原始大小」  = 当前是缩放显示，点它会去要/显示原件（可能触发下载）
    #   「图片适应窗口大小」= 原件已经在显示中，点它只会缩回去，不该点
    ZOOM_REQUEST = "图片原始大小"
    ZOOM_SHOWN = "图片适应窗口大小"

    def _image_files(self, user: str, md5: str) -> dict:
        """这条图片在本机有哪几档副本：``{tier: (path, bytes)}``，缺的档不出现。

        一次目录扫描出全部三档。原来每查一档就 ``os.walk`` 一整棵会话附件树，
        批量状态接口如果也这么写，300 张图就是 900 次全树遍历。
        """
        want = {md5 + "_h.dat": "original", md5 + ".dat": "mid",
                md5 + "_t.dat": "thumb"}
        base = os.path.join(self.db.account_dir, "msg", "attach", self._chat_md5(user))
        out = {}
        for root, _, files in os.walk(base):
            for f in files:
                tier = want.get(f)
                if tier and tier not in out:
                    p = os.path.join(root, f)
                    try:
                        out[tier] = (p, os.path.getsize(p))
                    except OSError:
                        continue
        return out

    @staticmethod
    def original_ready(h_size: Optional[int], mid_size: Optional[int] = None,
                       min_bytes: int = 1024) -> bool:
        """``_h.dat`` 存不存在、是不是空壳。**不比大小**——尺寸不能当「下完没下完」的判据。

        两代错判都在这儿：
        - 1.2.4.2 之前是硬编码 ``> 102400``：本机 705 个 ``_h.dat`` 中位数只有 91.5KB，
          51.3% 的真原图被当成「还没下载」。
        - 1.2.4.2 换成「不比压缩版 ``.dat`` 小 10% 以上」，用户实机证明**这条也是错的**：
          同一张图的 ``.dat`` 有时就是比 ``_h.dat`` 大（实测 h/mid 有 0.55、0.82 的，
          两种编码各存一份），于是真原图又被判成没下完，代码去点「图片原始大小」——
          而原图本来就在盘上，那个按钮只是切显示缩放，点了自然没有任何反应。

        判「完整」改看**解密后的结构**（:meth:`_image_complete`：JPEG 有没有 ``FF D9``、
        PNG 有没有 ``IEND``）；正在下载中的截断由 :meth:`_wait_h_dat` 的「大小不再变化」
        轮询负责，不靠尺寸猜。``mid_size`` 参数保留不动签名（1.2.4.2 已发布），
        但不再参与判断。
        """
        return bool(h_size) and int(h_size) >= int(min_bytes)

    @staticmethod
    def _image_complete(data) -> bool:
        """解密出来的字节看起来是不是**一张完整的图**，而不是下到一半的截断文件。

        认不出格式（wxgf 动画、别的容器）时返回 ``True``——不拿「看不懂」当「不完整」，
        否则会重演误杀。
        """
        if not data or len(data) < 16:
            return False
        head = data[:8]
        if head[:3] == b"\xff\xd8\xff":          # JPEG
            return b"\xff\xd9" in data[-64:]
        if head[:4] == b"\x89PNG":               # PNG
            return b"IEND" in data[-16:]
        if head[:6] in (b"GIF87a", b"GIF89a"):   # GIF 结束符 0x3B，可能补零
            return b"\x3b" in data[-16:]
        return True

    def _write_decrypted(self, data: bytes, stem: str, save_dir: Optional[str]) -> str:
        """按文件头判格式落盘（wxgf 先试转码），返回路径。"""
        if data[:3] == b"\xff\xd8\xff":
            ext = "jpg"
        elif data[:4] == b"\x89PNG":
            ext = "png"
        elif data[:3] == b"GIF":
            ext = "gif"
        elif data[:4] == b"wxgf":
            # WXAM 格式：微信 4.x 普通图片也用 HEVC 编码存储（含动画表情）。
            # 优先用 ffmpeg 转码为 jpg；不可用时把原始解密数据落盘为 .wxgf 兜底。
            jpg = self._wxgf_to_jpg(data)
            if jpg is not None:
                out = self._out(save_dir, stem + ".jpg")
                with open(out, "wb") as f:
                    f.write(jpg)
                return out
            ext = "wxgf"
        else:
            ext = "img"
        out = self._out(save_dir, stem + "." + ext)
        with open(out, "wb") as f:
            f.write(data)
        return out

    def image_status(self, user: str, local_id: int, verify: bool = False,
                     shard: Optional[str] = None) -> dict:
        """一条图片消息在本机的副本情况——让「只要原图」的调用方不必靠猜。

        Args:
            verify: True 时会把 ``_h.dat`` **解密看一眼**再判完整（JPEG 有没有
                ``FF D9``、PNG 有没有 ``IEND``）。批量调用不要开：那等于把每张原图
                都解一遍。拿不到图片密钥时不否决，按尺寸结论返回。

        Returns:
            dict：``local_id`` / ``md5`` / ``tiers``（``{'original': 字节, 'mid':…,
            'thumb':…}``，没有的档不出现）/ ``best``（本机最高一档）/
            ``available`` / ``has_mid`` / ``reason``。

            - ``available``：有没有**原件** ``_h.dat``（且不是空壳）。**只有这一档是
              确定的原图**。
            - ``has_mid``：有没有 ``.dat`` 这一份。注意它**不保证是"完整图"**——
              ``.dat`` 是"微信下发的那一份"，可能是完整图，也可能本身就是预览版
              （实测例：某条 ``.dat`` 44,002 字节、预览图 2,961 字节，那张 ``.dat``
              仍是预览图）。本机分不出来，只有预览窗里有没有「图片原始大小」那颗键
              能回答。
            ``shard``：把消息行里的 ``shard``（分片库文件名）原样传回，用于跨分片
                同号时锁定那一条；不传则按 ``sort_seq`` 取最新并告警。
            ``reason`` 取值：``ok``、``no_message_row``、``not_image``、``no_md5``、
            ``no_local_copy``、``only_thumbnail``、``mid_only``、``original_partial``
            （有 ``_h.dat`` 但结构不完整，即原图下载中断）。
        """
        row = self.db.get_message_row(user, local_id, local_type=3, shard=shard)
        if not row or row.get("local_type") != 3:
            return {"local_id": local_id, "md5": None, "tiers": {},
                    "best": None, "available": False, "reason": "no_message_row"}
        md5 = self._img_md5(row)
        if not md5:
            return {"local_id": local_id, "md5": None, "tiers": {},
                    "best": None, "available": False, "reason": "no_md5"}
        return self._image_status_for(user, local_id, md5, verify=verify)

    def _image_status_for(self, user: str, local_id: int, md5: str,
                          verify: bool = False) -> dict:
        files = self._image_files(user, md5)
        tiers = {t: sz for t, (_p, sz) in files.items()}
        best = next((t for t in self.IMAGE_TIERS if t in tiers), None)
        reason = "no_local_copy"
        if "original" in tiers:
            ok = self.original_ready(tiers["original"])
            if ok and verify:
                complete = self._decrypted_complete(user, md5)
                if complete is False:
                    ok = False
            reason = "ok" if ok else "original_partial"
            if not ok:
                best = next((t for t in ("mid", "thumb") if t in tiers), None)
        elif "mid" in tiers:
            reason = "mid_only"
        elif "thumb" in tiers:
            reason = "only_thumbnail"
        return {"local_id": local_id, "md5": md5, "tiers": tiers,
                "best": best, "available": reason == "ok", "reason": reason,
                # 有没有 .dat 这一份。注意这不等于「有完整图」——.dat 有时本身就是预览版。
                "has_mid": ("mid" in tiers) or ("original" in tiers)}

    def _decrypted_complete(self, user: str, md5: str):
        """解密看一眼 ``_h.dat`` 完不完整；``True``/``False``/``None``（判不了，不否决）。"""
        path = (self._image_files(user, md5).get("original") or (None, 0))[0]
        if not path:
            return None
        try:
            data = self.decrypt_image(path)
        except Exception:
            return None
        if not data:
            return None
        return self._image_complete(data)

    def list_image_status(self, user: str, limit: int = 300) -> List[dict]:
        """会话里所有图片消息的档位一览（按时间降序）。

        和 :meth:`list_voice_status` 同一个形状：调用方一次拿到「哪几条真有原图」，
        而不是逐条 ``download_image`` 之后凭文件名猜。消息表只查一次、附件目录只扫一次。
        """
        rows = self.db.get_image_rows(user, limit=max(1, int(limit)))
        out = []
        cache = {}
        for r in rows:
            md5 = self._img_md5(r)
            if not md5:
                out.append({"local_id": r.get("local_id"), "md5": None, "tiers": {},
                            "best": None, "available": False, "reason": "no_md5",
                            "shard": r.get("shard")})
                continue
            st = cache.get(md5)
            if st is None:
                st = self._image_status_for(user, r.get("local_id"), md5)
                cache[md5] = st
            out.append(dict(st, local_id=r.get("local_id"),
                            create_time=r.get("create_time"),
                            shard=r.get("shard")))
        return out

    # ------------------------------------------------------------------
    # 各类媒体下载
    # ------------------------------------------------------------------
    def _out(self, save_dir: Optional[str], name: str) -> str:
        d = save_dir or self.save_dir
        os.makedirs(d, exist_ok=True)
        return os.path.join(d, name)

    # ------------------------------------------------------------------
    # WXAM (wxgf) 解码：微信 4.x 普通图片的新存储格式，内部为 HEVC 裸流
    # ------------------------------------------------------------------
    def _extract_hevc(self, data: bytes) -> Optional[bytes]:
        """从 wxgf 容器提取 HEVC Annex-B 裸流（自首个 NALU 起始码起）。"""
        start = data.find(b"\x00\x00\x00\x01")
        return data[start:] if start >= 0 else None

    @staticmethod
    def _ffmpeg_exe() -> Optional[str]:
        import shutil
        exe = shutil.which("ffmpeg")
        if exe:
            return exe
        try:
            import imageio_ffmpeg
            return imageio_ffmpeg.get_ffmpeg_exe()
        except Exception:
            return None

    def _wxgf_to_jpg(self, data: bytes) -> Optional[bytes]:
        """用 ffmpeg 把 wxgf 内的 HEVC 裸流转码为 jpg。失败返回 None。"""
        exe = self._ffmpeg_exe()
        if exe is None:
            return None
        hevc = self._extract_hevc(data)
        if not hevc:
            return None
        import subprocess
        import tempfile
        with tempfile.TemporaryDirectory() as td:
            src = os.path.join(td, "in.hevc")
            dst = os.path.join(td, "out.jpg")
            with open(src, "wb") as f:
                f.write(hevc)
            try:
                r = subprocess.run(
                    [exe, "-y", "-v", "error", "-i", src, "-frames:v", "1", dst],
                    capture_output=True, timeout=30,
                )
            except Exception:
                return None
            if r.returncode == 0:
                try:
                    with open(dst, "rb") as f:
                        out = f.read()
                    return out if out[:3] == b"\xff\xd8\xff" else None
                except OSError:
                    return None
        return None

    def _img_md5(self, row: dict) -> Optional[str]:
        pi = row.get("packed_info")
        content = row.get("content")
        for blob in (pi, content):
            if isinstance(blob, bytes):
                m = re.search(rb"([0-9a-fA-F]{32})", blob)
                if m:
                    return m.group(1).decode().lower()
        return None

    @staticmethod
    def _pick_full(files, mid_sz):
        """本机「不是 ``_t.dat`」的那一份：``_h.dat`` > ``.dat``；只有预览图时 ``None``。

        别把这里的 ``.dat`` 理解成"完整图"：它是微信下发的那一份，可能是完整图也可能
        是预览版，**本机分不出来**。这个方法只保证一件事——**不会拿预览图档交差**。
        要确定的原件需本机已有 ``_h.dat``（在微信里点过「查看原图」）。
        """
        hit = files.get('original')
        if hit and MediaDownloader.original_ready(hit[1], mid_sz):
            return hit, '_h'
        if 'mid' in files:
            return files['mid'], ''
        return None

    def download_image(self, user: str, local_id: int, save_dir: Optional[str] = None,
                       aes_key: Optional[str] = None, xor_key: Optional[int] = None,
                       tier: Optional[str] = None,
                       shard: Optional[str] = None) -> Optional[str]:
        """下载图片消息并解密为 jpg/png/gif，返回落盘路径。

        一条图片在本地最多有三档：``_h.dat`` 原图（点过「查看原图」才有）、
        ``.dat`` 微信默认下发的压缩版、``_t.dat`` 缩略图。

        Args:
            tier: ``None``（默认，**行为与旧版逐字一致**）先取压缩版、没有再退缩略图；
                ``'original'`` 只要原图，本机没有就返回 ``None`` 不悄悄降级；
                ``'mid'`` 只要压缩版；``'thumb'`` 只要缩略图；
                ``'best'`` 原图 > 压缩版 > 缩略图，并把档位标在文件名上
                （``_h`` / 无 / ``_thumb``）；
                ``'full'`` **只要「不是 ``_t.dat`」的那一份**：``_h.dat`` > ``.dat``，
                绝不用预览图档交差；本机两档都没有时返回 ``None``（这个方法只读本机）。
                **别把这里的 ``.dat`` 当成"完整图"**：它是微信下发的那一份，
                可能是完整图，也可能本身就是预览版，在本机看不出来——要**确定的原件**
                需本机已有 ``_h.dat``。
                想要「本机有什么就给什么」的调用方应该用这个或 ``'best'``，而不是
                ``'original'``——``'original'`` 要的是"发的时候勾了原图"那一档，本机多数图
                根本没有（实测自发图 554 条里 19 条有、别人发的 3401 条里 611 条有）。
                以前 ``tier=None`` 拿到压缩版时文件名不带任何标记，调用方分不清
                自己拿到的是原图还是压缩版，只能靠大小猜——「只要原图」的调用方
                因此要么误收、要么反复重试。
            ``shard``：把消息行里的 ``shard``（分片库文件名）原样传回，用于跨分片
                同号时锁定那一条；不传则按 ``sort_seq`` 取最新并告警。
        """
        row = self.db.get_message_row(user, local_id, local_type=3, shard=shard)
        if not row or row["local_type"] != 3:
            return None
        md5 = self._img_md5(row)
        if not md5:
            return None
        files = self._image_files(user, md5)
        if not files:
            return None
        mid_sz = (files.get('mid') or (0, 0))[1]
        if tier is None:                       # 老行为：压缩版 → 缩略图
            if 'mid' in files:
                pick, suffix = files['mid'], ''
            elif 'thumb' in files:
                pick, suffix = files['thumb'], '_thumb'
            else:
                wxlog.debug("图片 %s/%s 本机三档副本都没有（.dat/_h.dat/_t.dat）",
                            user, local_id)
                return None
        elif tier == 'original':
            hit = files.get('original')
            if not hit or not self.original_ready(hit[1], mid_sz):
                # 最高频的误会（issue #30）：把 .dat 当完整图、或以为解密能变出原件。
                # _h.dat 只有点过「查看原图」（或发送方勾了原图）才会落盘；
                # 本机没有这一档时解密无能为力，必须驱动界面去要。
                wxlog.debug(
                    "图片 %s/%s 本机没有可用的 _h.dat（原图档）：tier='original' 只认"
                    "已有原件、不悄悄降级。可先用 image_status() 看本机实际有哪几档。",
                    user, local_id)
                return None
            pick, suffix = hit, '_h'
        elif tier == 'best':
            hit = files.get('original')
            if hit and self.original_ready(hit[1], mid_sz):
                pick, suffix = hit, '_h'
            elif 'mid' in files:
                pick, suffix = files['mid'], ''
            elif 'thumb' in files:
                pick, suffix = files['thumb'], '_thumb'
            else:
                return None
        elif tier == 'full':
            # 「不是 _t.dat 的那一份」，**只读本机**：download_image 的口径就是本机有什么
            # 就交什么。
            got = self._pick_full(files, mid_sz)
            if got is None:
                wxlog.debug("图片 %s/%s 本机只有预览图（或压根没下过）", user, local_id)
                return None
            pick, suffix = got
        elif tier in ('mid', 'thumb'):
            hit = files.get(tier)
            if not hit:
                return None
            pick, suffix = hit, ('' if tier == 'mid' else '_thumb')
        else:
            return None
        data = self.decrypt_image(pick[0], aes_key, xor_key)
        return self._write_decrypted(data, "%s_%s%s" % (user, local_id, suffix), save_dir)

    def _voice_index(self, user: str):
        """该会话在各 media 分片里的 ``(chat_name_id, svr_id) -> 音频字节数``。

        一次性按会话取，别每条语音都全表扫一遍。返回 ``(已知会话数, 索引)``：
        已知会话数为 0 说明这个会话在 media 库里连 Name2Id 都没有。
        """
        known = 0
        idx = {}
        for rel, path, _ in self.db._db_files:
            if not os.path.basename(path).startswith("media_"):
                continue
            conn = self.db._open(rel)
            try:
                cids = [r[0] for r in conn.execute(
                    "SELECT rowid FROM Name2Id WHERE user_name=?", (user,))]
                if not cids:
                    continue
                known += 1
                marks = ",".join("?" * len(cids))
                for cid, svr, ln in conn.execute(
                        "SELECT chat_name_id, svr_id, length(voice_data) "
                        "FROM VoiceInfo WHERE chat_name_id IN (%s)" % marks,
                        tuple(cids)):
                    idx[str(svr)] = max(idx.get(str(svr), 0), ln or 0)
            except Exception:
                continue
            finally:
                conn.close()
        return known, idx

    @staticmethod
    def _voice_reason(svr: str, size: int, ds, known: int) -> str:
        """把「取到什么」归成一个可回答的原因（单条与批量共用一份判据）。"""
        if not svr or svr == "0":
            return "no_server_id"
        if size > 0:
            return "ok"
        if not known:
            return "session_not_in_media_index"
        if ds == 0:
            return "audio_not_downloaded"      # 微信没把音频落盘，读库无能为力
        if ds is None:
            # 这张消息表没有 download_status 列（版本差异），只能保守判断
            return "audio_not_downloaded"
        return "audio_missing_from_media_db"   # 状态说该有，VoiceInfo 里却没有

    def list_voice_status(self, user: str,
                          limit: int = 500) -> List[dict]:
        """列出会话里的语音消息，并逐条说明**音频到底在不在本地**。

        ``download_voice()`` 取不到时只返回 ``None``，调用方分不清「微信本地根本没
        存这段音频」和「库读挂了」——issue #20「26 条语音只识别到 19 条」就是被这个
        歧义卡住的。本机 975 条语音实测：``download_status != 0`` 与「音频在本地」
        完全一一对应（914 条在 / 59 条 ds=0 且确实不在），所以这个字段就是判据。

        Returns:
            按时间降序的 dict 列表，字段：

            - ``local_id`` / ``server_id`` / ``create_time`` / ``self_sent`` /
              ``shard``（分片库文件名：``local_id`` 跨分片会重复，要下载同一条时把它
              传给 :meth:`download_voice`）
            - ``download_status``：消息表原值；老版本表没这列时为 ``None``
            - ``available``：能否取到非空音频
            - ``bytes``：音频字节数（不可用时为 0）
            - ``reason``：``ok`` / ``audio_not_downloaded``（微信没把这段音频
              落盘，读取路径无能为力，只能在界面上播放一次）/
              ``audio_missing_from_media_db``（``download_status`` 说该有，但
              ``VoiceInfo`` 里查不到——这才可能是库的问题）/
              ``session_not_in_media_index`` / ``no_server_id`` / ``empty_blob``
        """
        rows = self.db.get_voice_rows(user, limit=limit)
        if not rows:
            return []
        known, idx = self._voice_index(user)
        own = ((getattr(self.db, 'get_self_info', lambda: {})() or {})
               .get('username', ''))
        out = []
        for r in rows:
            svr = str(r.get("server_id") or "")
            ds = r.get("download_status")
            size = idx.get(svr, 0)
            reason = self._voice_reason(svr, size, ds, known)
            if isinstance(r.get("self_sent"), bool):
                is_self = r["self_sent"]       # 调用方已给出判据，别再拿 username 比
            else:
                sender = r.get("sender_username")
                if sender is None and getattr(self.db, 'sender_username', None):
                    sender = self.db.sender_username(
                        r.get("shard", ''), r.get("real_sender_id"))
                is_self = sender == own
            out.append({
                "local_id": r.get("local_id"),
                "server_id": r.get("server_id"),
                "create_time": r.get("create_time"),
                "self_sent": bool(is_self),
                "download_status": ds,
                "available": reason == "ok",
                "bytes": size,
                "reason": reason,
                "shard": r.get("shard"),
            })
        return out

    def voice_status(self, user: str, local_id: int) -> dict:
        """单条语音的可用性说明（字段同 :meth:`list_voice_status`）。

        取不到这条语音时返回 ``{'available': False, 'reason': 'no_voice_row'}``。
        """
        rows = self.db.get_voice_rows(user, limit=1, local_id=local_id)
        if not rows:
            return {"local_id": local_id, "available": False,
                    "reason": "no_voice_row", "bytes": 0,
                    "download_status": None, "server_id": None,
                    "self_sent": False, "create_time": None}
        known, idx = self._voice_index(user)
        own = ((getattr(self.db, 'get_self_info', lambda: {})() or {})
               .get('username', ''))
        r = rows[0]
        svr = str(r.get("server_id") or "")
        size = idx.get(svr, 0)
        ds = r.get("download_status")
        reason = self._voice_reason(svr, size, ds, known)
        if isinstance(r.get("self_sent"), bool):
            is_self = r["self_sent"]
        else:
            sender = r.get("sender_username")
            if sender is None and getattr(self.db, 'sender_username', None):
                sender = self.db.sender_username(
                    r.get("shard", ''), r.get("real_sender_id"))
            is_self = sender == own
        return {"local_id": r.get("local_id"), "server_id": r.get("server_id"),
                "create_time": r.get("create_time"),
                "self_sent": bool(is_self),
                "download_status": ds, "available": reason == "ok",
                "bytes": size, "reason": reason}

    def silk_to_wav(self, silk_path: str, wav_path: Optional[str] = None,
                    rate: int = 24000) -> Optional[str]:
        """SILK → WAV（默认 24kHz 单声道 16bit），需外部 silkdec（见 :func:`_find_silkdec`）。

        解码器查找顺序见 :func:`_find_silkdec`；不可用时返回 None（调用方退回 .silk）。
        WAV 封装用标准库 wave（PCM 由 silkdec 解出，16bit 小端）。
        """
        exe = _find_silkdec()
        if not exe:
            return None
        wav_path = wav_path or (os.path.splitext(silk_path)[0] + ".wav")
        fd, pcm_path = tempfile.mkstemp(suffix=".pcm")
        os.close(fd)
        try:
            proc = subprocess.run([exe, silk_path, pcm_path, str(rate)],
                                  capture_output=True, timeout=60)
            if proc.returncode != 0 or not os.path.exists(pcm_path) \
                    or os.path.getsize(pcm_path) == 0:
                wxlog.debug("silk→wav 失败：%s"
                            % (proc.stderr or b"").decode("utf-8", "ignore")[:160])
                return None
            with open(pcm_path, "rb") as f:
                pcm = f.read()
            with wave.open(wav_path, "wb") as wf:
                wf.setnchannels(1)
                wf.setsampwidth(2)
                wf.setframerate(rate)
                wf.writeframes(pcm)
            return wav_path
        except Exception as e:
            wxlog.debug("silk→wav 异常：%s: %s" % (type(e).__name__, str(e)[:120]))
            return None
        finally:
            try:
                os.remove(pcm_path)
            except OSError:
                pass

    def download_voice(self, user: str, local_id: int, save_dir: Optional[str] = None,
                       shard: Optional[str] = None, to_wav: bool = False) -> Optional[str]:
        """语音：media_*.db VoiceInfo.voice_data（SILK 二进制），落盘 .silk

        ``shard``：把消息行里的 ``shard``（分片库文件名）原样传回，用于跨分片
            同号时锁定那一条；不传则按 ``sort_seq`` 取最新并告警。

        ``to_wav``：True 时用外部 silkdec（``WECHATAUTO_SILKDEC`` 或 PATH）
            把 .silk 解码成 24kHz 单声道 WAV 并返回 .wav 路径（.silk 仍保留）；
            解码器不可用时退回 .silk。SILK 为明文流，与图片密钥体系无关。

        微信按账号/时间把语音分片存到多个 media_*.db，逐个搜索直到找到。

        返回 ``None`` 不等于库读坏了：微信只把**在界面上播放/接收过**的语音写进
        ``VoiceInfo``，没落盘的那条再怎么试都没有。想知道具体是哪一种，用
        :meth:`voice_status`（单条）或 :meth:`list_voice_status`（整个会话），
        失败时这里也会把原因写进 debug 日志。
        """
        row = self.db.get_message_row(user, local_id, local_type=34, shard=shard)
        if not row or row["local_type"] != 34 or not row["server_id"]:
            wxlog.debug("语音 %s/%s 取不到：消息行缺失或没有 server_id" % (user, local_id))
            return None
        out_path = None
        for rel, path, _ in self.db._db_files:
            if not os.path.basename(path).startswith("media_"):
                continue
            conn = self.db._open(rel)
            try:
                cid = conn.execute(
                    "SELECT rowid FROM Name2Id WHERE user_name=?", (user,)
                ).fetchone()
                chat_id = cid[0] if cid else None
                if chat_id is None:
                    continue
                v = conn.execute(
                    "SELECT voice_data FROM VoiceInfo WHERE chat_name_id=? AND svr_id=? "
                    "ORDER BY create_time DESC LIMIT 1",
                    (chat_id, row["server_id"]),
                ).fetchone()
            finally:
                conn.close()
            if v and v["voice_data"]:
                out_path = self._out(save_dir, "%s_%s.silk" % (user, local_id))
                with open(out_path, "wb") as f:
                    f.write(v["voice_data"])
                if to_wav:
                    wav = self.silk_to_wav(out_path)
                    if wav:
                        return wav
                    wxlog.debug("语音 %s/%s silk→wav 不可用（找不到 silkdec），返回 .silk"
                                % (user, local_id))
                return out_path
        st = self.voice_status(user, local_id)
        wxlog.debug("语音 %s/%s 取不到音频，原因=%s（download_status=%s）"
                    % (user, local_id, st.get("reason"), st.get("download_status")))
        return None

    def download_video(self, user: str, local_id: int, save_dir: Optional[str] = None,
                       shard: Optional[str] = None) -> Optional[str]:
        """视频：按 packed_info 中的 id 在 msg/video 下查找 <id>.mp4

        ``shard``：把消息行里的 ``shard``（分片库文件名）原样传回，用于跨分片
            同号时锁定那一条；不传则按 ``sort_seq`` 取最新并告警。
        """
        row = self.db.get_message_row(user, local_id, local_type=43, shard=shard)
        if not row or row["local_type"] != 43:
            return None
        pi = row.get("packed_info")
        if not isinstance(pi, bytes):
            return None
        m = re.search(rb"([0-9a-fA-F]{32})", pi)
        vid = m.group(1).decode().lower() if m else None
        base = os.path.join(self.db.account_dir, "msg", "video")
        for root, _, files in os.walk(base):
            for f in files:
                if vid and f == vid + ".mp4":
                    out = self._out(save_dir, "%s_%s.mp4" % (user, local_id))
                    with open(out, "wb") as w:
                        with open(os.path.join(root, f), "rb") as r:
                            w.write(r.read())
                    return out
        return None

    def _file_info(self, row: dict) -> Optional[Tuple[str, Optional[int], Optional[str]]]:
        """同一文件消息的原名、长度和摘要；非法元数据不能降级为按名猜测。"""
        def text(parent, tag, required=False):
            nodes = parent.findall(tag)
            if len(nodes) > 1 or (required and not nodes):
                raise ValueError(tag)
            if not nodes:
                return None
            value = nodes[0].text or ""
            if not value.strip() or len(nodes[0]):
                raise ValueError(tag)
            return value if tag == "title" else value.strip()

        for field in ("content", "compress_content"):
            content = row.get(field)
            if isinstance(content, bytes):
                content = self.db._friendly_content(content, "文件")
            if not isinstance(content, str) or not content:
                continue
            # 只剥离群发送者前缀，不从引用卡片内部寻找另一个 msg。
            match = re.fullmatch(r"(?:[^<\r\n]+:\s*)?(<.*)", content.strip(), re.S)
            if not match:
                continue
            content = match.group(1)
            if len(content) > 2 * 1024 * 1024 or re.search(r"<!\s*(?:DOCTYPE|ENTITY)", content, re.I):
                return None
            try:
                root = ET.fromstring(content)
            except ET.ParseError:
                continue
            apps = [root] if root.tag == "appmsg" else root.findall("appmsg") if root.tag == "msg" else []
            try:
                if len(apps) != 1 or text(apps[0], "type", True) != "6":
                    return None
                appmsg = apps[0]
                name = text(appmsg, "title", True).split("/")[-1].split("\\")[-1]
                if name in ("", ".", "..") or any(ord(char) < 32 for char in name):
                    return None
                attachments = appmsg.findall("appattach")
                if len(attachments) > 1:
                    return None
                size = text(attachments[0], "totallen") if attachments else None
                md5 = text(appmsg, "md5")
                if size is not None and not re.fullmatch(r"[0-9]+", size):
                    return None
                if md5 is not None and not re.fullmatch(r"[0-9a-fA-F]{32}", md5):
                    return None
                return name, int(size) if size is not None else None, md5.lower() if md5 else None
            except ValueError:
                return None
        # 旧库可直接保存纯文件名；protobuf 的字段标签不能当文件名。
        if not row["server_id"]:
            return None
        for rel, path, _ in self.db._db_files:
            if os.path.basename(path) != "message_resource.db":
                continue
            conn = self.db._open(rel)
            try:
                r = conn.execute(
                    "SELECT d.packed_info FROM MessageResourceDetail d "
                    "LEFT JOIN MessageResourceInfo i ON d.message_id=i.message_id "
                    "WHERE i.message_svr_id=? LIMIT 1",
                    (row["server_id"],),
                ).fetchone()
            finally:
                conn.close()
            if r and r["packed_info"]:
                try:
                    name = r["packed_info"].decode("utf-8").strip()
                except UnicodeDecodeError:
                    return None
                name = re.sub(r"[\r\n\x00]+", "", name)
                if any(ord(char) < 32 for char in name):
                    return None
                if "/" in name or "\\" in name:
                    name = name.split("/")[-1].split("\\")[-1]
                return (name, None, None) if name and name not in (".", "..") else None
            break
        return None

    def _file_name(self, row: dict) -> Optional[str]:
        info = self._file_info(row)
        return info[0] if info else None

    @staticmethod
    def _file_matches(path, size, md5):
        try:
            if size is not None and os.path.getsize(path) != size:
                return False
            if md5:
                digest = hashlib.md5()
                with open(path, "rb") as source:
                    for block in iter(lambda: source.read(1024 * 1024), b""):
                        digest.update(block)
                return digest.hexdigest() == md5
            return True
        except OSError:
            return False

    def download_file(self, user: str, local_id: int, save_dir: Optional[str] = None,
                      shard: Optional[str] = None) -> Optional[str]:
        """文件：msg/file/<YYYY-MM>/<原文件名>，原名取自文件 XML 或旧版资源库。

        ``shard``：把消息行里的 ``shard``（分片库文件名）原样传回，用于跨分片
            同号时锁定那一条；不传则按 ``sort_seq`` 取最新并告警。
        """
        rows = [r for r in self.db.get_message_rows_for_media(user, local_id)
                if r["local_type"] in _FILE_TYPES and (not shard or r.get("shard") == shard)]
        if not rows:
            return None
        row = rows[0]  # 公开候选接口已按 sort_seq 降序排列。
        if not shard and len({r["local_type"] for r in rows}) > 1:
            # 精确类型查询看不到跨类型冲突；候选已齐全，直接用最新行且只告警一次。
            wxlog.warning("文件 local_id=%s（会话 %s）在 %d 个分片命中不同文件类型，"
                          "取 sort_seq 最新的一条；要精确请带 shard=", local_id, user, len(rows))
        else:
            # 同类型冲突仍由 DB 负责排序与歧义告警。
            row = self.db.get_message_row(user, local_id, local_type=row["local_type"], shard=shard)
        if not row:
            return None
        info = self._file_info(row)
        if not info:
            wxlog.warning("文件 local_id=%s 元数据缺失或非法，未导出", local_id)
            return None
        name, size, md5 = info
        base = os.path.join(self.db.account_dir, "msg", "file")
        stem, extension = os.path.splitext(name)
        family = re.compile(r"%s(?:\([1-9][0-9]*\))?%s" % (re.escape(stem), re.escape(extension)))
        candidates = []
        for root, _, files in os.walk(base):
            for f in files:
                if family.fullmatch(f):
                    candidates.append(os.path.join(root, f))
        # 无摘要的旧消息仅保留唯一精确原名兼容，不能凭大小/时间猜数字后缀。
        if not md5 and (len(candidates) != 1 or os.path.basename(candidates[0]) != name):
            wxlog.warning("文件 local_id=%s 无摘要且缓存缺失或有歧义，未导出", local_id)
            return None
        source = next((p for p in candidates if self._file_matches(p, size, md5)), None)
        if not source:
            wxlog.warning("文件 local_id=%s 缓存与消息长度/摘要不符或不存在，未导出", local_id)
            return None
        import shutil
        # 内容目录隔离跨分片同号；basename 仍保留消息原名。
        directory = os.path.join(save_dir or self.save_dir, md5) if md5 else save_dir
        out = self._out(directory, "%s_%s_%s" % (user, local_id, name))
        temporary = None
        try:
            with tempfile.NamedTemporaryFile(dir=os.path.dirname(out), delete=False) as destination:
                temporary = destination.name
                with open(source, "rb") as original:
                    shutil.copyfileobj(original, destination)
            # 缓存可能在读取期间变化；只发布实际复制后仍通过校验的完整文件。
            if not self._file_matches(temporary, size, md5):
                wxlog.warning("文件 local_id=%s 复制后校验失败，未导出", local_id)
                return None
            os.replace(temporary, out)
            return out
        finally:
            if temporary and os.path.exists(temporary):
                os.remove(temporary)

    def download_forward_files(self, user: str, local_id: int,
                               save_dir: Optional[str] = None,
                               shard: Optional[str] = None,
                               max_depth: int = 3) -> Optional[dict]:
        """导出合并转发（聊天记录卡片，local_type=(19<<32)|49）内嵌的文件。

        解析消息 XML 的 recordinfo（CDATA 转义，需 html.unescape），收集 datatype=8
        的文件项（datatitle=完整原文件名、fullmd5/datasize 可核验）；微信打开过/
        下载过的文件落在 ``msg/file/<YYYY-MM>/<原文件名>``（与普通文件同构），
        按名查找并复制到 ``<save_dir>``，复制后重新校验大小/摘要。datatype=17
        的嵌套聊天记录递归展开（depth 限 max_depth）。

        CDN 侧只有无 URL 的 filekey blob（离线直下不可行），未落盘的文件只能列清单
        报原因（与 voice_status 同口径）。

        Returns:
            manifest dict：``files``（已导出，含 title/path/size/md5_ok）、
            ``missing``（微信未落盘，含 reason）、``nested_records``（嵌套记录数）、
            ``total``（记录内文件总数）；该 local_id 不是合并转发时返回 ``None``。
            文件名冲突用序号消歧：``<user>_<local_id>_<序号>_<原文件名>``。
        """
        rows = [r for r in self.db.get_message_rows_for_media(user, local_id)
                if r["local_type"] == FORWARD_TYPE and (not shard or r.get("shard") == shard)]
        if not rows:
            return None
        row = self.db.get_message_row(user, local_id, local_type=FORWARD_TYPE, shard=shard) or rows[0]
        text = self.db._friendly_content(row["content"], "文件")
        if not text or "<recorditem>" not in text:
            wxlog.warning("合并转发 %s/%s 解不出 recorditem（content %d 字符）"
                          % (user, local_id, len(row.get("content") or "")))
            return None
        files, nested = [], []
        self._collect_forward_files(text, files, nested, 0, max_depth)
        if not files and not nested:
            wxlog.info("合并转发 %s/%s 内没有文件项（纯文本/图片等），无需导出"
                       % (user, local_id))

        base = os.path.join(self.db.account_dir, "msg", "file")
        index = {}
        if os.path.isdir(base):
            for root, _, fs in os.walk(base):
                for f in fs:
                    index.setdefault(f, []).append(os.path.join(root, f))

        saved, missing, seq = [], [], 0
        for info in files:
            seq += 1
            candidates = index.get(info["title"], [])
            candidates.sort(key=lambda p: os.path.getmtime(p), reverse=True)
            source = next((p for p in candidates
                           if self._file_matches(p, info["datasize"], info["fullmd5"])), None)
            if source is None:
                missing.append(dict(info, reason="not_downloaded" if not candidates
                                    else "size_md5_mismatch"))
                wxlog.debug("合并转发内文件未导出：%s（%s）"
                            % (info["title"], missing[-1]["reason"]))
                continue
            out = self._out(save_dir or self.save_dir,
                            "%s_%s_%d_%s" % (user, local_id, seq, info["title"]))
            shutil.copyfile(source, out)
            md5_ok = self._file_matches(out, info["datasize"], info["fullmd5"])
            saved.append({"title": info["title"], "path": out,
                          "size": os.path.getsize(out), "md5_ok": md5_ok})
            wxlog.info("合并转发文件已导出：%s%s", out,
                       "" if md5_ok else "（摘要与 fullmd5 不符）")
        return {"files": saved, "missing": missing,
                "nested_records": len(nested), "total": len(files)}

    def _collect_forward_files(self, content: str, files: List[dict], nested: List[str],
                               depth: int, max_depth: int) -> None:
        """从消息 XML 里取 recorditem → 解转义/剥 CDATA → 递归收集文件项。"""
        ri = re.search(r"<recorditem>(.*?)</recorditem>", content, re.S)
        if not ri:
            return
        inner = html.unescape(ri.group(1))
        inner = inner.replace("<![CDATA[", "").replace("]]>", "")
        self._collect_forward_dataitems(inner, files, nested, depth, max_depth)

    def _collect_forward_dataitems(self, inner: str, files: List[dict], nested: List[str],
                                   depth: int, max_depth: int) -> None:
        """遍历 recordinfo 下的 dataitem：datatype 8 收集文件、17 递归嵌套记录。"""
        for it in re.findall(r"<dataitem[^>]*>.*?</dataitem>", inner, re.S):
            dt = re.search(r'<dataitem[^>]*\bdatatype="(\d+)"', it)
            k = dt.group(1) if dt else ""
            if k == "8":
                title = re.search(r"<datatitle>(.*?)</datatitle>", it, re.S)
                name = (title.group(1).strip() if title else "").replace("\\", "/").split("/")[-1]
                if not name:
                    continue
                fmt = re.search(r"<datafmt>(.*?)</datafmt>", it, re.S)
                if fmt and "." not in name:
                    name = name + "." + fmt.group(1).strip().lstrip(".")
                md5m = re.search(r"<fullmd5>(.*?)</fullmd5>", it, re.S)
                szm = re.search(r"<datasize>(\d+)</datasize>", it, re.S)
                files.append({
                    "title": name,
                    "fullmd5": md5m.group(1).lower() if md5m else None,
                    "datasize": int(szm.group(1)) if szm else None,
                })
            elif k == "17" and depth < max_depth:
                nested.append(it[:120])
                if "<recorditem>" in it:
                    self._collect_forward_files(it, files, nested, depth + 1, max_depth)
                elif "<recordinfo>" in it:
                    sub = re.search(r"<recordinfo>.*?</recordinfo>", it, re.S)
                    if sub:
                        self._collect_forward_dataitems(sub.group(0), files, nested,
                                                        depth + 1, max_depth)

    def download_media(self, user: str, local_id: int, save_dir: Optional[str] = None) -> Optional[str]:
        """按消息类型自动分发：3 图片 / 34 语音 / 43 视频 / 49 或复合 subtype=6 文件。

        跨分片下 local_id 可能对应多类型，逐个尝试下载直到成功。
        分发时会带上候选行的 ``shard``，所以拿到的是候选行本身而不是别的分片的同号行。
        """
        rows = self.db.get_message_rows_for_media(user, local_id)
        for row in rows:
            t = row["local_type"]
            # 带上候选行的 shard：同号跨分片时不指定分片就会取到别的那一条
            sd = row.get("shard") or None
            if t == 3:
                return self.download_image(user, local_id, save_dir, shard=sd)
            if t == 34:
                return self.download_voice(user, local_id, save_dir, shard=sd)
            if t == 43:
                return self.download_video(user, local_id, save_dir, shard=sd)
            if t in _FILE_TYPES:
                return self.download_file(user, local_id, save_dir, shard=sd)
        return None
