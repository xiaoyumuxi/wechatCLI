# -*- coding: utf-8 -*-
"""本地音频 → 临时虚拟麦克风 → 微信语音条的路由辅助。

用于把 1–60 秒的音频文件送进微信录音输入：

1. 用 ffmpeg 把输入音频解码为 48kHz/双声道 PCM WAV，并校验时长；
2. 用 CoreAudio 临时把系统默认输入设备切到本机可用的回环虚拟声卡；
3. 用 ffmpeg 的 ``audiotoolbox`` 输出把音频实时播放到同一虚拟声卡；
4. 调用方在结束后恢复原来的默认输入设备。

优先自动识别 BlackHole，同时支持 Soundflower / Loopback Audio / VB-Cable
等常见回环驱动；也可用环境变量 ``WECHATAUTO_VOICE_DEVICE`` 指定声卡名
（精确名或子串）。找不到可用声卡时抛 :class:`VoiceRouteUnavailable`，由
上层决定回退为普通附件还是报错。

不安装驱动、不修改系统配置。ffmpeg 优先使用项目依赖自带的 imageio-ffmpeg，
其次使用 PATH 中的 ffmpeg。
"""
from __future__ import annotations

import contextlib
import ctypes
import os
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import wave
from typing import Dict, Iterator, List, Optional, Tuple

from .exceptions import WechatautoError

MIN_VOICE_SECONDS = 1.0
MAX_VOICE_SECONDS = 60.0
_UTF8 = 0x08000100
_FFMPEG_DECODE_LIMIT = "61.0"

_CA = None
_CF = None
_CORE_READY = False
_LOOPBACK_HINTS = (
    "blackhole",
    "soundflower",
    "loopback audio",
    "vb-cable",
    "cable input",
    "virtual audio cable",
    "virtualaudio",
)
VOICE_DEVICE_INSTALL_HINT = (
    "可安装 BlackHole 2ch：`brew install --cask blackhole-2ch`，"
    "然后重启 CoreAudio（`sudo killall coreaudiod`）或重新登录；"
    "也可设置环境变量 WECHATAUTO_VOICE_DEVICE=<已有回环声卡名>。"
)


class VoiceRouteUnavailable(WechatautoError):
    """缺少可用的回环虚拟声卡或 ffmpeg，无法搭建虚拟麦克风链路。"""


_COREAUDIO_PATH = "/System/Library/Frameworks/CoreAudio.framework/CoreAudio"
_COREFOUNDATION_PATH = "/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation"
_K_AUDIO_OBJECT_SYSTEM_OBJECT = 1


class _AudioObjectPropertyAddress(ctypes.Structure):
    _fields_ = [
        ("mSelector", ctypes.c_uint32),
        ("mScope", ctypes.c_uint32),
        ("mElement", ctypes.c_uint32),
    ]


def _fourcc(text: str) -> int:
    if len(text) != 4:
        raise ValueError("fourcc must be 4 chars: %r" % text)
    return struct.unpack(">I", text.encode("ascii"))[0]


def _ensure_coreaudio() -> None:
    global _CA, _CF, _CORE_READY
    if _CORE_READY:
        return
    if sys.platform != "darwin":
        raise WechatautoError("虚拟麦克风路由仅支持 macOS")
    try:
        _CA = ctypes.CDLL(_COREAUDIO_PATH)
        _CF = ctypes.CDLL(_COREFOUNDATION_PATH)
    except OSError as exc:
        raise WechatautoError("加载 CoreAudio/CoreFoundation 失败: %s" % exc)
    p = ctypes.c_void_p
    u32 = ctypes.c_uint32
    addr_p = ctypes.POINTER(_AudioObjectPropertyAddress)
    _CA.AudioObjectGetPropertyDataSize.argtypes = [
        u32, addr_p, u32, p, ctypes.POINTER(u32)]
    _CA.AudioObjectGetPropertyDataSize.restype = ctypes.c_int32
    _CA.AudioObjectGetPropertyData.argtypes = [
        u32, addr_p, u32, p, ctypes.POINTER(u32), p]
    _CA.AudioObjectGetPropertyData.restype = ctypes.c_int32
    _CA.AudioObjectSetPropertyData.argtypes = [
        u32, addr_p, u32, p, u32, p]
    _CA.AudioObjectSetPropertyData.restype = ctypes.c_int32
    _CF.CFStringGetLength.argtypes = [p]
    _CF.CFStringGetLength.restype = ctypes.c_long
    _CF.CFStringGetMaximumSizeForEncoding.argtypes = [ctypes.c_long, u32]
    _CF.CFStringGetMaximumSizeForEncoding.restype = ctypes.c_long
    _CF.CFStringGetCString.argtypes = [p, ctypes.c_char_p, ctypes.c_long, u32]
    _CF.CFStringGetCString.restype = ctypes.c_bool
    _CF.CFRelease.argtypes = [p]
    _CF.CFRelease.restype = None
    _CORE_READY = True


def _cf_to_str(ref) -> str:
    length = _CF.CFStringGetLength(ref)
    max_size = _CF.CFStringGetMaximumSizeForEncoding(length, _UTF8) + 1
    if max_size <= 0:
        return ""
    buf = ctypes.create_string_buffer(max_size)
    if not _CF.CFStringGetCString(ref, buf, max_size, _UTF8):
        return ""
    return buf.value.decode("utf-8", "replace")


def _property_address(selector: str, scope: str = "glob", element: int = 0):
    return _AudioObjectPropertyAddress(_fourcc(selector), _fourcc(scope), element)


def list_output_devices() -> List[Tuple[int, str]]:
    """返回 CoreAudio 设备 (device_id, name)。"""
    _ensure_coreaudio()
    addr = _property_address("dev#")
    size = ctypes.c_uint32()
    err = _CA.AudioObjectGetPropertyDataSize(
        _K_AUDIO_OBJECT_SYSTEM_OBJECT, ctypes.byref(addr), 0, None, ctypes.byref(size))
    if err != 0:
        raise WechatautoError("CoreAudio 枚举音频设备失败（OSStatus %d）" % err)
    count = size.value // ctypes.sizeof(ctypes.c_uint32)
    ids = (ctypes.c_uint32 * count)()
    size = ctypes.c_uint32(ctypes.sizeof(ids))
    err = _CA.AudioObjectGetPropertyData(
        _K_AUDIO_OBJECT_SYSTEM_OBJECT, ctypes.byref(addr), 0, None,
        ctypes.byref(size), ids)
    if err != 0:
        raise WechatautoError("CoreAudio 读取音频设备列表失败（OSStatus %d）" % err)
    result: List[Tuple[int, str]] = []
    for dev_id in ids:
        name_addr = _property_address("lnam")
        cf_ref = ctypes.c_void_p()
        cf_size = ctypes.c_uint32(ctypes.sizeof(ctypes.c_void_p))
        err = _CA.AudioObjectGetPropertyData(
            dev_id, ctypes.byref(name_addr), 0, None,
            ctypes.byref(cf_size), ctypes.byref(cf_ref))
        name = ""
        if err == 0 and cf_ref.value:
            try:
                name = _cf_to_str(cf_ref.value)
            finally:
                _CF.CFRelease(cf_ref.value)
        result.append((int(dev_id), name))
    return result


def choose_loopback_device(devices: List[Tuple[int, str]],
                           preferred: Optional[str] = None) -> Optional[Dict[str, object]]:
    """从 CoreAudio 设备列表中选出回环虚拟声卡；纯函数便于离线测试。"""
    if not devices:
        return None
    if preferred:
        wanted = preferred.strip().lower()
        for dev_id, name in devices:
            if name.lower() == wanted:
                return {"id": dev_id, "name": name}
        for dev_id, name in devices:
            if wanted in name.lower():
                return {"id": dev_id, "name": name}
        return None
    for hint in _LOOPBACK_HINTS:
        for dev_id, name in devices:
            if hint in name.lower():
                return {"id": dev_id, "name": name}
    return None


def find_loopback_device(preferred: Optional[str] = None) -> Dict[str, object]:
    """查找可用回环虚拟声卡；优先 BlackHole，也支持其它常见驱动。"""
    if preferred is None:
        preferred = os.environ.get("WECHATAUTO_VOICE_DEVICE", "").strip() or None
    devices = list_output_devices()
    chosen = choose_loopback_device(devices, preferred)
    if chosen:
        return chosen
    if preferred:
        raise VoiceRouteUnavailable(
            "未找到指定回环声卡「%s」（已安装：%s）；%s"
            % (preferred, ", ".join(n for _, n in devices if n) or "无",
               VOICE_DEVICE_INSTALL_HINT))
    raise VoiceRouteUnavailable(
        "未找到可用回环虚拟声卡（BlackHole / Soundflower / Loopback Audio / VB-Cable）；%s"
        % VOICE_DEVICE_INSTALL_HINT)


def find_blackhole_device() -> Dict[str, object]:
    """兼容旧名：查找 BlackHole 或其它已安装的回环虚拟声卡。"""
    return find_loopback_device()


def get_default_input_device_id() -> int:
    _ensure_coreaudio()
    addr = _property_address("dIn ")
    dev_id = ctypes.c_uint32()
    size = ctypes.c_uint32(ctypes.sizeof(dev_id))
    err = _CA.AudioObjectGetPropertyData(
        _K_AUDIO_OBJECT_SYSTEM_OBJECT, ctypes.byref(addr), 0, None,
        ctypes.byref(size), ctypes.byref(dev_id))
    if err != 0:
        raise WechatautoError("读取系统默认输入设备失败（OSStatus %d）" % err)
    return int(dev_id.value)


def set_default_input_device_id(device_id: int) -> None:
    _ensure_coreaudio()
    addr = _property_address("dIn ")
    value = ctypes.c_uint32(int(device_id))
    err = _CA.AudioObjectSetPropertyData(
        _K_AUDIO_OBJECT_SYSTEM_OBJECT, ctypes.byref(addr), 0, None,
        ctypes.sizeof(value), ctypes.byref(value))
    if err != 0:
        raise WechatautoError("切换系统默认输入设备失败（OSStatus %d）" % err)


def _find_ffmpeg() -> str:
    try:
        import imageio_ffmpeg  # type: ignore
        exe = imageio_ffmpeg.get_ffmpeg_exe()
        if exe and os.path.exists(exe):
            return exe
    except Exception:
        pass
    exe = shutil.which("ffmpeg")
    if exe:
        return exe
    raise VoiceRouteUnavailable(
        "未找到 ffmpeg：请重新安装项目依赖（imageio-ffmpeg）或在 PATH 中提供 ffmpeg")


def find_ffmpeg() -> str:
    """项目内可用的 ffmpeg 可执行文件路径。"""
    return _find_ffmpeg()


def validate_audio_duration(seconds: float) -> float:
    try:
        value = float(seconds)
    except (TypeError, ValueError):
        raise WechatautoError("音频时长无效")
    if not (MIN_VOICE_SECONDS <= value <= MAX_VOICE_SECONDS):
        raise WechatautoError(
            "语音文件时长需在 1–60 秒之间（当前 %.2f 秒）" % value)
    return value


def parse_ffmpeg_audio_devices(output: str) -> List[Tuple[int, str]]:
    """解析 ``ffmpeg -f audiotoolbox -list_devices true`` 的设备列表。"""
    devices: List[Tuple[int, str]] = []
    for line in (output or "").splitlines():
        match = re.search(r"\[(\d+)\]\s+(.+?),\s+\S+\s*$", line)
        if not match:
            continue
        name = match.group(2).strip()
        if not name or name == "(null)":
            continue
        devices.append((int(match.group(1)), name))
    return devices


def ffmpeg_output_device_index(ffmpeg: str, device_name: str) -> int:
    cmd = [
        ffmpeg, "-nostdin", "-hide_banner",
        "-f", "lavfi", "-i", "anullsrc=r=48000:cl=stereo", "-t", "0.01",
        "-f", "audiotoolbox", "-list_devices", "true", "-",
    ]
    try:
        result = subprocess.run(
            cmd, capture_output=True, text=True, timeout=15, check=False)
    except (OSError, subprocess.SubprocessError) as exc:
        raise VoiceRouteUnavailable("调用 ffmpeg 枚举输出设备失败: %s" % exc)
    devices = parse_ffmpeg_audio_devices((result.stderr or "") + (result.stdout or ""))
    for index, name in devices:
        if name == device_name:
            return index
    raise VoiceRouteUnavailable(
        "ffmpeg 未找到 CoreAudio 输出设备：%s（可用：%s）"
        % (device_name, ", ".join(str(i) + ":" + n for i, n in devices) or "无"))


def _find_silkdec() -> Optional[str]:
    configured = os.environ.get("WECHATAUTO_SILKDEC", "").strip()
    if configured:
        return configured if os.path.isfile(configured) and os.access(configured, os.X_OK) else None
    return shutil.which("silkdec")


def _decode_to_wav(source: str, ffmpeg: str, output_wav: str) -> None:
    ext = os.path.splitext(source)[1].lower()
    pcm_tmp = None
    try:
        if ext == ".silk":
            silkdec = _find_silkdec()
            if not silkdec:
                raise WechatautoError(
                    "SILK 音频解码需要 silkdec：设置 WECHATAUTO_SILKDEC 或放入 PATH")
            fd, pcm_tmp = tempfile.mkstemp(prefix="wechatauto_voice_", suffix=".pcm")
            os.close(fd)
            silk = subprocess.run(
                [silkdec, source, pcm_tmp, "24000"],
                capture_output=True, text=True, timeout=60, check=False)
            if silk.returncode != 0:
                raise WechatautoError(
                    "silkdec 解码失败: %s" % (silk.stderr or silk.stdout or "").strip()[:160])
            cmd = [
                ffmpeg, "-nostdin", "-hide_banner", "-loglevel", "error", "-y",
                "-f", "s16le", "-ar", "24000", "-ac", "1", "-i", pcm_tmp,
                "-t", _FFMPEG_DECODE_LIMIT, "-vn", "-ac", "2", "-ar", "48000",
                output_wav,
            ]
        else:
            cmd = [
                ffmpeg, "-nostdin", "-hide_banner", "-loglevel", "error", "-y",
                "-i", source, "-t", _FFMPEG_DECODE_LIMIT,
                "-vn", "-ac", "2", "-ar", "48000",
                output_wav,
            ]
        try:
            result = subprocess.run(
                cmd, capture_output=True, text=True, timeout=45, check=False)
        except (OSError, subprocess.SubprocessError) as exc:
            raise WechatautoError("调用 ffmpeg 解码音频失败: %s" % exc)
        if result.returncode != 0:
            detail = (result.stderr or "").strip().splitlines()
            raise WechatautoError(
                "无法解码音频文件：%s" % (detail[-1] if detail else "ffmpeg 失败"))
    finally:
        if pcm_tmp:
            try:
                os.unlink(pcm_tmp)
            except OSError:
                pass


@contextlib.contextmanager
def prepared_voice_audio(path: str) -> Iterator[Dict[str, object]]:
    """解码并校验 1–60 秒音频；退出时删除临时 WAV。"""
    if not isinstance(path, str) or not path.strip():
        raise WechatautoError("缺少音频文件路径")
    source = os.path.abspath(os.path.expanduser(path.strip()))
    if not os.path.isfile(source):
        raise WechatautoError("音频文件不存在或不是文件：%s" % path)
    if not os.access(source, os.R_OK):
        raise WechatautoError("没有读取音频文件的权限：%s" % path)
    name = os.path.basename(source)
    size = os.path.getsize(source)
    ffmpeg = _find_ffmpeg()
    fd, output_wav = tempfile.mkstemp(prefix="wechatauto_voice_", suffix=".wav")
    os.close(fd)
    try:
        _decode_to_wav(source, ffmpeg, output_wav)
        try:
            with wave.open(output_wav, "rb") as wav:
                frames = wav.getnframes()
                rate = wav.getframerate()
                duration = frames / float(rate) if rate else 0.0
        except (OSError, wave.Error, EOFError) as exc:
            raise WechatautoError("解析音频时长失败: %s" % exc)
        duration = validate_audio_duration(duration)
        os.chmod(output_wav, 0o600)
        yield {
            "source_path": source,
            "file_name": name,
            "source_size": int(size),
            "wav_path": output_wav,
            "duration": duration,
            "ffmpeg": ffmpeg,
        }
    finally:
        try:
            os.unlink(output_wav)
        except OSError:
            pass


def play_audio_to_device(ffmpeg: str, wav_path: str, device_index: int,
                         duration: float, timeout: Optional[float] = None) -> None:
    """把 WAV 实时播放到指定 CoreAudio 输出设备（BlackHole 回环到输入）。"""
    cmd = [
        ffmpeg, "-nostdin", "-hide_banner", "-loglevel", "error",
        "-re", "-i", wav_path,
        "-f", "audiotoolbox", "-audio_device_index", str(int(device_index)), "-",
    ]
    limit = timeout if timeout is not None else max(15.0, float(duration) + 20.0)
    try:
        result = subprocess.run(
            cmd, capture_output=True, text=True, timeout=limit, check=False)
    except subprocess.TimeoutExpired:
        raise WechatautoError("播放音频到虚拟声卡超时")
    except (OSError, subprocess.SubprocessError) as exc:
        raise WechatautoError("播放音频到虚拟声卡失败: %s" % exc)
    if result.returncode != 0:
        detail = (result.stderr or "").strip().splitlines()
        raise WechatautoError(
            "播放音频到虚拟声卡失败: %s" % (detail[-1] if detail else "ffmpeg 失败"))


__all__ = [
    "MIN_VOICE_SECONDS",
    "MAX_VOICE_SECONDS",
    "VOICE_DEVICE_INSTALL_HINT",
    "VoiceRouteUnavailable",
    "choose_loopback_device",
    "find_loopback_device",
    "find_blackhole_device",
    "find_ffmpeg",
    "get_default_input_device_id",
    "set_default_input_device_id",
    "list_output_devices",
    "validate_audio_duration",
    "parse_ffmpeg_audio_devices",
    "ffmpeg_output_device_index",
    "prepared_voice_audio",
    "play_audio_to_device",
]
