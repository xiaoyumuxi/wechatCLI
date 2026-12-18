# -*- coding: utf-8 -*-
"""Windows 微信 4.x 进程内存只读扫描（数据库密钥 / 图片密钥种子）。

本模块只在 ``sys.platform == "win32"`` 下延迟导入，所有读取均通过
``ReadProcessMemory`` / ``VirtualQueryEx`` 完成，不注入、不写目标进程。

来源：旧 Windows 实现（``windows-legacy`` 分支），保留 4.2.1.11 的
单例链、4.2.1.52 的 cfgDword 扫描与 4.1.x 的地标链回退。
"""
from __future__ import annotations

import array
import ctypes
import re
import struct
import subprocess
import sys
import time
from ctypes import wintypes
from typing import Callable, Dict, Iterable, List, Optional, Set, Tuple

CONFIG_CIPHER_NAME = b"com.Tencent.WCDB.Config.Cipher"
CONFIG_XOR_MASK = bytes.fromhex(
    "d2c7442458020000004889442450488b"
    "450048844c2448488944254048584c24"
)
HEX_LITERAL_RE = re.compile(rb"[xX]'([0-9a-fA-F]{64,192})'")

MASTER_DLL_PATTERN = bytes.fromhex(
    "83ec404889d64889cb0f57c00f1142100f11024c8bb1c8020000"
    "4883b9d0020000107209488b9bb8020000eb074881c3b8020000"
    "4d85f60f880a0200004983fe10736d4c89761048c746180f0000"
    "000f10030f110648b8"
)
MASTER_DLL_VERIFY = (b"488944242048b8", b"488944242848b8", b"488944243048b8")
MASTER_XOR_CORE = bytes.fromhex("0fb64c0c2030")
CFG_LANDMARK = b"global_config"
CFG_PTR_BACKS = (0x130, 0x138)
MODULE_READ_CHUNK = 8 * 1024 * 1024
MGR_SINGLETON_RVA = 0xBB6B788
CFG_OFFSET = 0x68
CFG_DWORD_OFF = 0x40
CFG_WXID_OFF = 0x48
CFG_CIPHER_OFF = 0x2B8
CFG_SINGLETON_RVA = 0xbcfbce8
CFG_SING_OFF = 0x068

_PAGE_NOACCESS = 0x01
_PAGE_GUARD = 0x100
_MEM_COMMIT = 0x1000


class _MBI(ctypes.Structure):
    _fields_ = [
        ("BaseAddress", ctypes.c_void_p),
        ("AllocationBase", ctypes.c_void_p),
        ("AllocationProtect", wintypes.DWORD),
        ("__alignment1", wintypes.DWORD),
        ("RegionSize", ctypes.c_size_t),
        ("State", wintypes.DWORD),
        ("Protect", wintypes.DWORD),
        ("Type", wintypes.DWORD),
        ("__alignment2", wintypes.DWORD),
    ]


class _MODULEENTRY32W(ctypes.Structure):
    _fields_ = [
        ("dwSize", wintypes.DWORD),
        ("th32ModuleID", wintypes.DWORD),
        ("th32ProcessID", wintypes.DWORD),
        ("GlblcntUsage", wintypes.DWORD),
        ("ProccntUsage", wintypes.DWORD),
        ("modBaseAddr", ctypes.c_void_p),
        ("modBaseSize", wintypes.DWORD),
        ("hModule", wintypes.HMODULE),
        ("szModule", ctypes.c_wchar * 256),
        ("szExePath", ctypes.c_wchar * 260),
    ]


if sys.platform == "win32":
    _k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    _k32.OpenProcess.restype = wintypes.HANDLE
    _k32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    _k32.VirtualQueryEx.argtypes = [
        wintypes.HANDLE, ctypes.c_void_p, ctypes.POINTER(_MBI),
        ctypes.c_size_t,
    ]
    _k32.VirtualQueryEx.restype = ctypes.c_size_t
    _k32.ReadProcessMemory.argtypes = [
        wintypes.HANDLE, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_size_t,
        ctypes.POINTER(ctypes.c_size_t),
    ]
else:  # pragma: no cover - 只有 Windows 会导入本模块
    _k32 = None


def _require_windows() -> None:
    if _k32 is None:
        raise RuntimeError("win32_keys 仅支持 Windows")


def find_weixin_pids() -> List[int]:
    """列出 Weixin.exe 的进程号（按 tasklist 原始顺序）。"""
    _require_windows()
    try:
        r = subprocess.run(
            ["tasklist", "/FI", "IMAGENAME eq Weixin.exe", "/FO", "CSV", "/NH"],
            capture_output=True, text=True, encoding="gbk", errors="replace",
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except OSError:
        return []
    pids = []
    for line in (r.stdout or "").strip().splitlines():
        parts = line.strip('"').split('","')
        if len(parts) >= 2 and parts[1].isdigit():
            pids.append(int(parts[1]))
    return pids


def _find_weixin_module(pid: int) -> Optional[Tuple[int, int, str]]:
    """返回 (模块基址, 模块大小, 路径); weixin.dll 为微信 4.x 主模块。"""
    _require_windows()
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.CreateToolhelp32Snapshot.restype = ctypes.c_void_p
    k32.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
    k32.CloseHandle.argtypes = [ctypes.c_void_p]
    k32.Module32FirstW.argtypes = [ctypes.c_void_p, ctypes.POINTER(_MODULEENTRY32W)]
    k32.Module32NextW.argtypes = [ctypes.c_void_p, ctypes.POINTER(_MODULEENTRY32W)]
    snap = k32.CreateToolhelp32Snapshot(0x08 | 0x10, pid)
    if not snap or snap == -1 or snap == (1 << 64) - 1:
        return None
    try:
        me = _MODULEENTRY32W()
        me.dwSize = ctypes.sizeof(me)
        ok = k32.Module32FirstW(snap, ctypes.byref(me))
        while ok:
            if me.szModule and me.szModule.lower() == "weixin.dll":
                return (me.modBaseAddr or 0), me.modBaseSize, me.szExePath
            me.dwSize = ctypes.sizeof(me)
            ok = k32.Module32NextW(snap, ctypes.byref(me))
    finally:
        k32.CloseHandle(snap)
    return None


def _extract_movabs_xor_key_from_data(data: bytes) -> Optional[bytes]:
    hit = data.find(MASTER_DLL_PATTERN)
    if hit < 0:
        return None
    take = min(200, len(data) - hit)
    hex_txt = data[hit:hit + take].hex()
    hex_txt = hex_txt[len(MASTER_DLL_PATTERN) * 2:]
    key = ""
    for vf in MASTER_DLL_VERIFY:
        if len(hex_txt) < 30 or hex_txt[16:30] != vf.decode():
            return None
        key += hex_txt[0:16]
        hex_txt = hex_txt[30:]
    if len(hex_txt) < 16:
        return None
    key += hex_txt[0:16]
    try:
        return bytes.fromhex(key)
    except ValueError:
        return None


def _extract_movabs_xor_key(dll_path: str) -> Optional[bytes]:
    try:
        with open(dll_path, "rb") as f:
            data = f.read()
    except OSError:
        return None
    return _extract_movabs_xor_key_from_data(data)


def _extract_modern_cfg_candidates_from_data(data: bytes) -> List[Tuple[bytes, int]]:
    hit = data.find(MASTER_DLL_PATTERN)
    if hit < 0:
        return []
    out: List[Tuple[bytes, int]] = []
    seen = set()
    i = hit
    end = min(len(data), hit + 0x800)
    while i + 60 <= end:
        if data[i:i + 2] != b"\x48\xb8":
            i += 1
            continue
        cursor = i
        key = bytearray()
        valid = True
        for slot in (0x20, 0x28, 0x30, 0x38):
            tail = bytes((0x48, 0x89, 0x44, 0x24, slot))
            if (cursor + 15 > len(data)
                    or data[cursor:cursor + 2] != b"\x48\xb8"
                    or data[cursor + 10:cursor + 15] != tail):
                valid = False
                break
            key += data[cursor + 2:cursor + 10]
            cursor += 15
        if not valid or len(key) != 32:
            i += 1
            continue
        cipher_off = -1
        begin = max(0, i - 0x300)
        for j in range(begin, i - 11):
            if data[j:j + 3] != b"\x4c\x8b\xb1":
                continue
            sz_off = struct.unpack_from("<I", data, j + 3)[0]
            for k in range(j + 7, min(i - 6, j + 21)):
                if data[k:k + 3] != b"\x48\x83\xb9":
                    continue
                cap_off = struct.unpack_from("<I", data, k + 3)[0]
                if cap_off == sz_off + 8:
                    cipher_off = sz_off - 0x10
            if cipher_off >= 0:
                break
        if cipher_off >= 0:
            core_hit = data.find(MASTER_XOR_CORE, cursor)
            if core_hit >= 0 and core_hit - cursor <= 0x500:
                item = (bytes(key), cipher_off)
                if item not in seen:
                    seen.add(item)
                    out.append(item)
        i = cursor
    return out


def _looks_like_hex_text(blob: bytes) -> bool:
    if len(blob) != 32:
        return False
    return all(v in b"0123456789abcdefABCDEF" for v in blob)


def _read_remote_string(h, read, addr: int) -> str:
    sz_buf = read(addr + 16, 8)
    if not sz_buf:
        return ""
    size = struct.unpack_from("<Q", sz_buf)[0]
    if size <= 0 or size > 0x7FFFFFFF:
        return ""
    if size <= 15:
        data = read(addr, size)
    else:
        p_buf = read(addr, 8)
        if not p_buf:
            return ""
        data = read(struct.unpack_from("<Q", p_buf)[0], size)
    if not data:
        return ""
    return data[:size].decode("utf-8", "replace")


def _read_remote_bytes(h, read, addr: int) -> Optional[bytes]:
    sz_buf = read(addr + 16, 8)
    if not sz_buf:
        return None
    size = struct.unpack_from("<Q", sz_buf)[0]
    if size <= 0 or size > 0x400:
        return None
    cap_buf = read(addr + 24, 4)
    cap = struct.unpack_from("<I", cap_buf)[0] if cap_buf else 0
    if (cap | 0xF) == 0xF:
        data = read(addr, size)
    else:
        p_buf = read(addr, 8)
        if not p_buf:
            return None
        data = read(struct.unpack_from("<Q", p_buf)[0], size)
    if not data or len(data) != size:
        return None
    return data[:size]


def _read_mem(h, addr: int, n: int) -> Optional[bytes]:
    buf = ctypes.create_string_buffer(n)
    br = ctypes.c_size_t(0)
    if _k32.ReadProcessMemory(h, ctypes.c_void_p(addr), buf, n,
                              ctypes.byref(br)) and br.value:
        return buf.raw[: br.value]
    return None


def _open_pid(pid: int):
    return _k32.OpenProcess(0x0010 | 0x0400, False, pid)


def extract_master_key_from_cfg(
    pid: int,
    validate: Optional[Callable[[str], bool]] = None,
) -> Optional[Tuple[str, int, str]]:
    """从 Weixin.exe 进程提取 (主密钥hex, cfgDword, wxId)。"""
    _require_windows()
    base, mod_size, dll_path = _find_weixin_module(pid) or (0, 0, "")
    if not base or not dll_path or mod_size <= 0 or mod_size >= 0x40000000:
        return None
    h = _open_pid(pid)
    if not h:
        return None
    try:
        def read(addr: int, n: int):
            return _read_mem(h, addr, n)

        chunks: List[bytes] = []
        for off in range(0, mod_size, MODULE_READ_CHUNK):
            want = min(MODULE_READ_CHUNK, mod_size - off)
            part = read(base + off, want)
            if not part:
                break
            chunks.append(part)
        image = b"".join(chunks)
        if not image:
            return None
        # 4.2.1.11 单例链
        cfg = 0
        sg_buf = read(base + CFG_SINGLETON_RVA, 8)
        if sg_buf:
            singleton = struct.unpack_from("<Q", sg_buf)[0]
            if 0x10000 <= singleton < 0x800000000000:
                cfg_ptr_buf = read(singleton + CFG_SING_OFF, 8)
                if cfg_ptr_buf:
                    cand = struct.unpack_from("<Q", cfg_ptr_buf)[0]
                    if 0x10000 <= cand < 0x800000000000:
                        cfg = cand
        # 地标链（4.1.x / 4.2.0.x）
        if not cfg:
            pos = -1
            phase = (len(image) - 8) % 8
            search_end = len(image)
            while True:
                idx = image.rfind(CFG_LANDMARK, 0, search_end)
                if idx < 0:
                    break
                size_off = idx + 16
                if (size_off % 8 == phase and size_off + 12 <= len(image)
                        and struct.unpack_from("<I", image, size_off)[0]
                        == len(CFG_LANDMARK)):
                    cap = struct.unpack_from("<I", image, size_off + 8)[0]
                    if cap and (cap | 0xF) == 0xF:
                        pos = size_off
                        break
                search_end = idx
            if pos < 0:
                return None
            for back in CFG_PTR_BACKS:
                v18_buf = read(base + pos - back, 8)
                if not v18_buf:
                    continue
                v18 = struct.unpack_from("<Q", v18_buf)[0]
                if not v18:
                    continue
                cfg_buf = read(v18 + CFG_OFFSET, 8)
                if not cfg_buf:
                    continue
                cand = struct.unpack_from("<Q", cfg_buf)[0]
                if 0x10000 <= cand < 0x800000000000:
                    cfg = cand
                    break
        if not cfg:
            return None
        dw_buf = read(cfg + CFG_DWORD_OFF, 4)
        cfg_dword = struct.unpack_from("<I", dw_buf)[0] if dw_buf else 0
        wxid = _read_remote_string(h, read, cfg + CFG_WXID_OFF)

        candidates: List[Tuple[bytes, int]] = []
        seen = set()
        try:
            with open(dll_path, "rb") as f:
                dll_data = f.read()
        except OSError:
            dll_data = b""
        if dll_data:
            legacy = _extract_movabs_xor_key_from_data(dll_data)
            if legacy:
                candidates.append((legacy, CFG_CIPHER_OFF))
                seen.add((legacy, CFG_CIPHER_OFF))
            for material, off in _extract_modern_cfg_candidates_from_data(dll_data):
                if (material, off) not in seen:
                    seen.add((material, off))
                    candidates.append((material, off))
        else:
            legacy = _extract_movabs_xor_key(dll_path)
            if legacy:
                candidates.append((legacy, CFG_CIPHER_OFF))

        fallback: Optional[str] = None
        for material, off in candidates:
            cipher = _read_remote_bytes(h, read, cfg + off)
            if not cipher or len(cipher) != 32 or len(material) != 32:
                continue
            master = bytes(a ^ b for a, b in zip(cipher, material))
            if _looks_like_hex_text(master):
                continue
            hex_key = master.hex()
            if validate is not None:
                try:
                    if validate(hex_key):
                        return hex_key, cfg_dword, wxid
                except Exception:
                    pass
            if fallback is None:
                fallback = hex_key
        if fallback is not None:
            return fallback, cfg_dword, wxid
        return None
    finally:
        _k32.CloseHandle(h)


def scan_cfg_dword_by_wxid(pid: int, wxid: str,
                           validate: Optional[Callable[[int], bool]] = None
                           ) -> Optional[int]:
    """按 wxid 结构定位 cfgDword；只读。"""
    _require_windows()
    if not wxid:
        return None
    h = _open_pid(pid)
    if not h:
        return None
    try:
        wbytes = wxid.encode("ascii", "replace")
        wlen = len(wbytes)

        def read(addr: int, n: int):
            return _read_mem(h, addr, n)

        cands = set()
        addr = 0
        while True:
            mbi = _MBI()
            if not _k32.VirtualQueryEx(h, ctypes.c_void_p(addr),
                                       ctypes.byref(mbi), ctypes.sizeof(mbi)):
                break
            if (mbi.State == _MEM_COMMIT
                    and (mbi.Protect & 0xFF) & 0xE6
                    and not (mbi.Protect & _PAGE_GUARD)
                    and not (mbi.Protect & _PAGE_NOACCESS)
                    and 0 < mbi.RegionSize < 0x2000000):
                buf = read(mbi.BaseAddress or 0, mbi.RegionSize)
                if buf:
                    for off in range(0, len(buf) - 16, 8):
                        d = struct.unpack_from("<I", buf, off)[0]
                        if not (100_000_000 <= d < 0x100000000):
                            continue
                        ptr = struct.unpack_from("<Q", buf, off + 8)[0]
                        if not (0x10000 <= ptr < 0x800000000000):
                            continue
                        if read(ptr, wlen) == wbytes:
                            cands.add(d)
            addr = (mbi.BaseAddress or 0) + mbi.RegionSize
        if not cands or validate is None:
            return None
        for d in cands:
            try:
                if validate(d):
                    return d
            except Exception:
                continue
        return None
    finally:
        _k32.CloseHandle(h)


def scan_cfg_dword_by_xor(pid: int, xor_key: int,
                          validate: Callable[[int], bool]) -> Optional[int]:
    """全内存 uint32 兜底：cfgDword & 0xFF == 缩略图 XOR 密钥。"""
    _require_windows()
    if not (0 <= xor_key <= 0xFF):
        return None
    h = _open_pid(pid)
    if not h:
        return None
    try:
        cands = set()
        addr = 0
        while True:
            mbi = _MBI()
            if not _k32.VirtualQueryEx(h, ctypes.c_void_p(addr),
                                       ctypes.byref(mbi), ctypes.sizeof(mbi)):
                break
            if (mbi.State == _MEM_COMMIT
                    and (mbi.Protect & 0xFF) & 0xE6
                    and not (mbi.Protect & _PAGE_GUARD)
                    and not (mbi.Protect & _PAGE_NOACCESS)
                    and 0 < mbi.RegionSize < 0x2000000):
                buf = _read_mem(h, mbi.BaseAddress or 0, mbi.RegionSize)
                if buf:
                    n = len(buf) // 4
                    arr = array.array("I")
                    arr.frombytes(buf[:n * 4])
                    for v in arr:
                        if v >= 1_000_000 and (v & 0xFF) == xor_key:
                            cands.add(v)
            addr = (mbi.BaseAddress or 0) + mbi.RegionSize
        for d in cands:
            try:
                if validate(d):
                    return d
            except Exception:
                continue
        return None
    finally:
        _k32.CloseHandle(h)


def extract_image_key_seed(pid: int, wxid: Optional[str] = None,
                           validate: Optional[Callable[[int], bool]] = None
                           ) -> Optional[Tuple[int, Optional[str]]]:
    """被动只读提取图片密钥派生种子 (cfgDword, imageDigestHex32|None)。"""
    _require_windows()
    h = _open_pid(pid)
    if not h:
        return None
    try:
        mod = _find_weixin_module(pid)
        if not mod:
            return None
        dll_base, _dll_size, dll_path = mod

        def read(addr: int, n: int):
            return _read_mem(h, addr, n)

        def read_q(addr: int) -> Optional[int]:
            raw = read(addr, 8)
            return struct.unpack("<Q", raw)[0] if raw else None

        cfg_dword = None
        digest_hex = None

        # 4.2.0.53 链
        mgr = read_q(dll_base + MGR_SINGLETON_RVA)
        if mgr and 0x10000 < mgr < 0x7FFFFFFFFFFF:
            account = read_q(mgr + 0x68)
            if account and 0x10000 < account < 0x7FFFFFFFFFFF:
                n_val = read_q(account + 0x40)
                if n_val is not None and 0 < n_val < 0xFFFFFFFF:
                    cfg_dword = n_val
                sb = read(account + 0x2B8, 48)
                if sb:
                    sptr = struct.unpack_from("<Q", sb, 0)[0]
                    slen = struct.unpack_from("<Q", sb, 16)[0]
                    if sptr and 0 < slen <= 256:
                        masked = read(sptr, min(slen, 64))
                        xor_mat = _extract_movabs_xor_key(dll_path)
                        if masked and xor_mat:
                            digest_hex = bytes(
                                b ^ xor_mat[i % 32]
                                for i, b in enumerate(masked)
                            ).decode("ascii", errors="replace")
                            if not re.fullmatch(r"[0-9a-f]{32}", digest_hex):
                                digest_hex = None

        # 4.2.1.11 单例链
        if cfg_dword is None:
            sg_buf = read(dll_base + CFG_SINGLETON_RVA, 8)
            if sg_buf:
                singleton = struct.unpack_from("<Q", sg_buf)[0]
                if 0x10000 < singleton < 0x7FFFFFFFFFFF:
                    cfg_ptr_buf = read(singleton + CFG_SING_OFF, 8)
                    if cfg_ptr_buf:
                        cfg = struct.unpack_from("<Q", cfg_ptr_buf)[0]
                        if 0x10000 < cfg < 0x7FFFFFFFFFFF:
                            n_val = read_q(cfg + 0x40)
                            if n_val is not None and 0 < n_val < 0xFFFFFFFF:
                                cfg_dword = n_val
                            sb = read(cfg + 0x2B8, 48)
                            if sb:
                                sptr = struct.unpack_from("<Q", sb, 0)[0]
                                slen = struct.unpack_from("<Q", sb, 16)[0]
                                if sptr and 0 < slen <= 256:
                                    masked = read(sptr, min(slen, 64))
                                    xor_mat = _extract_movabs_xor_key(dll_path)
                                    if masked and xor_mat:
                                        digest_hex = bytes(
                                            b ^ xor_mat[i % 32]
                                            for i, b in enumerate(masked)
                                        ).decode("ascii", errors="replace")
                                        if not re.fullmatch(r"[0-9a-f]{32}", digest_hex):
                                            digest_hex = None

        if cfg_dword is None:
            auto = extract_master_key_from_cfg(pid)
            if auto:
                cfg_dword = auto[1]

        if cfg_dword is None and wxid and validate is not None:
            cfg_dword = scan_cfg_dword_by_wxid(pid, wxid, validate)

        if cfg_dword is None:
            return None
        return cfg_dword, (digest_hex or None)
    finally:
        _k32.CloseHandle(h)


def _find_bytes(h, read, needle: bytes) -> List[int]:
    hits = []
    addr = 0
    while True:
        mbi = _MBI()
        r = _k32.VirtualQueryEx(h, ctypes.c_void_p(addr),
                                ctypes.byref(mbi), ctypes.sizeof(mbi))
        if r == 0:
            break
        if (mbi.State == _MEM_COMMIT
                and (mbi.Protect & 0xFF) & 0xE6
                and not (mbi.Protect & _PAGE_GUARD)
                and not (mbi.Protect & _PAGE_NOACCESS)
                and 0 < mbi.RegionSize < 0x10000000):
            buf = read(mbi.BaseAddress or 0, mbi.RegionSize)
            if buf:
                base = mbi.BaseAddress or 0
                pos = 0
                while True:
                    pos = buf.find(needle, pos)
                    if pos < 0:
                        break
                    hits.append(base + pos)
                    pos += 1
        addr = (mbi.BaseAddress or 0) + mbi.RegionSize
    return hits


def _probable_key(b: bytes) -> bool:
    return (
        len(b) == 32
        and len(set(b)) >= 15
        and b not in {b"\x00" * 32, b"\xff" * 32}
    )


def collect_config_cipher_candidates(pid: int, seen: Set[bytes]) -> Set[Tuple[bytes, Optional[bytes]]]:
    """只读扫描 Config.Cipher 对象，返回 {(candidate, explicit_salt_or_None)}。"""
    _require_windows()
    h = _open_pid(pid)
    if not h:
        return set()
    out: Set[Tuple[bytes, Optional[bytes]]] = set()
    try:
        def read(addr: int, n: int):
            return _read_mem(h, addr, n)

        needles = _find_bytes(h, read, CONFIG_CIPHER_NAME)
        pairs = [
            struct.pack("<Q", addr) + struct.pack("<Q", len(CONFIG_CIPHER_NAME))
            for addr in needles
        ]
        for pair in pairs:
            for qaddr in _find_bytes(h, read, pair):
                node = read(qaddr - 0x10, 0x50)
                if not node or len(node) < 0x40:
                    continue
                if struct.unpack_from("<Q", node, 0x10)[0] not in needles:
                    continue
                if struct.unpack_from("<Q", node, 0x18)[0] != len(CONFIG_CIPHER_NAME):
                    continue
                config_ptr = struct.unpack_from("<Q", node, 0x28)[0]
                if not (0x10000 <= config_ptr < 0x800000000000):
                    continue
                obj = read(config_ptr + 0x88, 0x28)
                if not obj or len(obj) < 0x18:
                    continue
                data_ptr = struct.unpack_from("<Q", obj, 0x8)[0]
                data_len = struct.unpack_from("<Q", obj, 0x10)[0]
                if not (0 < data_len <= 1024 and 0x10000 <= data_ptr < 0x800000000000):
                    continue
                blob = read(data_ptr, int(data_len))
                if not blob or len(blob) != data_len:
                    continue
                decoded = bytes(
                    v ^ CONFIG_XOR_MASK[i % len(CONFIG_XOR_MASK)]
                    for i, v in enumerate(blob)
                )
                for m in HEX_LITERAL_RE.finditer(decoded):
                    run = m.group(1).decode().lower()
                    starts = [0]
                    if len(run) > 96:
                        starts += list(range(0, len(run) - 63, 32))
                        starts.append(len(run) - 64)
                    for s in dict.fromkeys(starts):
                        if s + 64 > len(run):
                            continue
                        cand = bytes.fromhex(run[s:s + 64])
                        if cand in seen or not _probable_key(cand):
                            continue
                        seen.add(cand)
                        out.add((cand, None))
                        if s + 96 <= len(run):
                            out.add((cand, bytes.fromhex(run[s + 64: s + 96])))
    finally:
        _k32.CloseHandle(h)
    return out


def all_key_candidates(pids: Optional[Iterable[int]] = None) -> Set[Tuple[bytes, Optional[bytes]]]:
    """一次内存扫描收集所有候选密钥材料（与账号无关）。"""
    _require_windows()
    pids = list(pids) if pids is not None else find_weixin_pids()
    seen: Set[bytes] = set()
    out: Set[Tuple[bytes, Optional[bytes]]] = set()
    for pid in pids:
        try:
            out |= collect_config_cipher_candidates(pid, seen)
        except Exception:
            continue
    return out


def scan_image_aes_key(pids: Iterable[int], probe: bytes,
                       is_valid: Callable[[bytes], bool],
                       deadline: float) -> Optional[str]:
    """扫描 Weixin.exe 内存寻找能解开 probe 的图片 AES 密钥。

    返回 16 字节 key 的 latin-1 字符串（供既有 MediaDownloader 接口使用）。
    只在 Windows 下调用。
    """
    _require_windows()
    ascii32 = re.compile(rb"[^a-zA-Z0-9]([a-zA-Z0-9]{32})[^a-zA-Z0-9]")
    u16 = re.compile(rb"(?:[a-zA-Z0-9]\x00){32}")

    def candidates(buf: bytes):
        for m in ascii32.finditer(buf):
            yield m.group(1)[:16]
        for m in u16.finditer(buf):
            yield bytes(b for i, b in enumerate(m.group()) if i % 2 == 0)[:16]

    def raw_candidates(buf: bytes):
        for i in range(len(buf) - 15):
            yield buf[i:i + 16]

    pids = list(pids)
    for pid in pids:
        if time.monotonic() >= deadline:
            return None
        h = _open_pid(pid)
        if not h:
            continue
        try:
            addr = 0
            while time.monotonic() < deadline:
                mbi = _MBI()
                r = _k32.VirtualQueryEx(h, ctypes.c_void_p(addr),
                                        ctypes.byref(mbi), ctypes.sizeof(mbi))
                if r == 0:
                    break
                if (mbi.State == _MEM_COMMIT
                        and (mbi.Protect & 0xFF) & 0xE6
                        and not (mbi.Protect & _PAGE_GUARD)
                        and not (mbi.Protect & _PAGE_NOACCESS)
                        and 0 < mbi.RegionSize < 0x2000000):
                    buf = _read_mem(h, mbi.BaseAddress or 0, mbi.RegionSize)
                    if buf:
                        for key in candidates(buf):
                            if time.monotonic() >= deadline:
                                return None
                            if is_valid(key):
                                return key.decode("ascii", "replace")
                        for key in raw_candidates(buf):
                            if time.monotonic() >= deadline:
                                return None
                            if is_valid(key):
                                return key.decode("latin-1")
                addr = (mbi.BaseAddress or 0) + mbi.RegionSize
        finally:
            _k32.CloseHandle(h)
    return None
