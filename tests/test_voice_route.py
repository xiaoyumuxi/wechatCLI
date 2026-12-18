# -*- coding: utf-8 -*-
"""BlackHole 虚拟麦克风音频路由的离线单测（不切系统输入、不发送消息）。"""

import os
import sys
import tempfile
import unittest
import wave

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from wechatauto import voice_route  # noqa: E402
from wechatauto.exceptions import WechatautoError  # noqa: E402


def _write_silence(path, seconds, channels=2, rate=48000):
    with wave.open(path, "wb") as out:
        out.setnchannels(channels)
        out.setsampwidth(2)
        out.setframerate(rate)
        out.writeframes(b"\x00\x00" * channels * int(rate * seconds))


class TestVoiceRoute(unittest.TestCase):
    def test_parse_ffmpeg_audio_devices(self):
        text = (
            "[AudioToolbox @ 0x1] CoreAudio devices:\n"
            "[AudioToolbox @ 0x1] [0]                  BlackHole 2ch, BlackHole2ch_UID\n"
            "[AudioToolbox @ 0x1] [1]                         (null), BuiltInMicrophoneDevice\n"
            "[AudioToolbox @ 0x1] [2]                         (null), BuiltInSpeakerDevice\n"
        )
        self.assertEqual(
            voice_route.parse_ffmpeg_audio_devices(text),
            [(0, "BlackHole 2ch")])

    def test_choose_loopback_device_prefers_known_and_honors_override(self):
        devices = [
            (1, "MacBook Air麦克风"),
            (2, "Soundflower (2ch)"),
            (3, "BlackHole 2ch"),
            (4, "Custom Loop 1"),
        ]
        self.assertEqual(
            voice_route.choose_loopback_device(devices),
            {"id": 3, "name": "BlackHole 2ch"})
        self.assertEqual(
            voice_route.choose_loopback_device(devices, "Soundflower"),
            {"id": 2, "name": "Soundflower (2ch)"})
        self.assertEqual(
            voice_route.choose_loopback_device(devices, "custom loop"),
            {"id": 4, "name": "Custom Loop 1"})
        self.assertIsNone(voice_route.choose_loopback_device(devices, "Nope"))
        self.assertIsNone(
            voice_route.choose_loopback_device([(1, "MacBook Air麦克风")]))

    def test_duration_bounds(self):
        self.assertEqual(voice_route.validate_audio_duration(1), 1.0)
        self.assertEqual(voice_route.validate_audio_duration(60), 60.0)
        for bad in (0.99, 60.01, float("nan")):
            with self.subTest(bad=bad):
                with self.assertRaises(WechatautoError):
                    voice_route.validate_audio_duration(bad)

    def test_prepared_audio_decodes_checks_duration_and_cleans_up(self):
        with tempfile.TemporaryDirectory() as tmp:
            good = os.path.join(tmp, "voice.wav")
            _write_silence(good, 1.0)
            with voice_route.prepared_voice_audio(good) as info:
                temp_wav = info["wav_path"]
                self.assertTrue(os.path.exists(temp_wav))
                self.assertAlmostEqual(info["duration"], 1.0, places=2)
                self.assertEqual(info["file_name"], "voice.wav")
                self.assertEqual(info["source_size"], os.path.getsize(good))
            self.assertFalse(os.path.exists(temp_wav))

            short = os.path.join(tmp, "short.wav")
            _write_silence(short, 0.5)
            with self.assertRaises(WechatautoError):
                with voice_route.prepared_voice_audio(short):
                    pass
            with self.assertRaises(WechatautoError):
                with voice_route.prepared_voice_audio(os.path.join(tmp, "missing.wav")):
                    pass


if __name__ == "__main__":
    unittest.main(verbosity=2)
