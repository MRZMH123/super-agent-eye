"""PCM validation, recognizer lifecycle and a local synthetic Mandarin smoke test."""

import base64
import io
import os
from pathlib import Path
import struct
import subprocess
import tempfile
import unittest
from unittest.mock import MagicMock, patch
import wave

from backend import speech


def wav(pcm, rate=16_000, channels=1, width=2):
    out = io.BytesIO()
    with wave.open(out, "wb") as dest:
        dest.setparams((channels, width, rate, 0, "NONE", "not compressed"))
        dest.writeframes(pcm)
    return out.getvalue()


TONE = struct.pack("<hh", 1500, -1500) * 1200


class SpeechInputTests(unittest.TestCase):
    def test_reject_invalid_wav_before_model_load(self):
        with patch.object(speech, "_Engine", side_effect=AssertionError("model should not be loaded")):
            invalid = [
                b"", b"garbage", b"x" * (speech.MAX_WAV_BYTES + 1), wav(TONE)[:-2],
                wav(TONE, rate=48_000), wav(TONE, channels=2), wav(TONE, width=1),
                wav(b"\0\0" * 1599), wav(b"\0\0" * 960_001), wav(b"\0\0" * 8000),
                wav(TONE + b"\0"),
            ]
            for data in invalid:
                with self.subTest(size=len(data)), self.assertRaises(speech.SpeechError) as err:
                    speech.transcribe(data)
                self.assertEqual(422, err.exception.status)

    def test_busy_cache_and_empty_result(self):
        with patch.object(speech, "_engine", None), patch.object(speech, "_Engine") as factory:
            factory.return_value.recognize.side_effect = ["你好", "", "再见"]
            self.assertTrue(speech._slot.acquire(False))
            try:
                with self.assertRaises(speech.SpeechError) as busy:
                    speech.transcribe(wav(TONE))
                self.assertEqual(429, busy.exception.status)
            finally:
                speech._slot.release()
            self.assertEqual("你好", speech.transcribe(wav(TONE)))
            with self.assertRaises(speech.SpeechError) as empty:
                speech.transcribe(wav(TONE))
            self.assertEqual(422, empty.exception.status)
            self.assertEqual("再见", speech.transcribe(wav(TONE)))
            factory.assert_called_once()

    def test_midstream_result_is_kept(self):
        engine = speech._Engine.__new__(speech._Engine)
        engine.library = lib = MagicMock()
        engine.model = object()
        lib.vosk_recognizer_accept_waveform.side_effect = [1, 0]
        lib.vosk_recognizer_result.return_value = '{"text":"你 好"}'.encode()
        lib.vosk_recognizer_final_result.return_value = '{"text":"请 问"}'.encode()
        self.assertEqual("你好请问", engine.recognize(b"\0" * 16000))
        lib.vosk_recognizer_free.assert_called_once()

    def test_retry_after_missing_model(self):
        with patch.object(speech, "_engine", None), patch.object(speech, "_Engine") as factory:
            factory.side_effect = [OSError(), MagicMock()]
            with self.assertRaises(speech.SpeechError) as missing:
                speech.transcribe(wav(TONE))
            self.assertEqual(503, missing.exception.status)
            speech.transcribe(wav(TONE))
            self.assertEqual(2, factory.call_count)


@unittest.skipUnless(os.name == "nt", "Windows x64 speech runtime")
class NativeMandarinTests(unittest.TestCase):
    def test_offline_synthetic_chinese(self):
        # This fixture is synthesized locally. No sound device or network is used.
        script = r"""
$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName System.Speech
$s = New-Object System.Speech.Synthesis.SpeechSynthesizer
try {
    $voice = $s.GetInstalledVoices() | Where-Object {
        $_.Enabled -and $_.VoiceInfo.Culture.Name -eq 'zh-CN'
    } | Select-Object -First 1
    if (!$voice) { exit 33 }
    $s.SelectVoice($voice.VoiceInfo.Name)
    $format = [System.Speech.AudioFormat.SpeechAudioFormatInfo]::new(16000, 16, 1)
    $s.SetOutputToWaveFile($env:SAE_TEST_SPEECH_WAV, $format)
    $s.Rate = -1
    $s.Speak('你好，请问这是什么？')
} finally { $s.Dispose() }
"""
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "synthetic.wav"
            command = ["powershell.exe", "-NoProfile", "-NonInteractive", "-EncodedCommand",
                       base64.b64encode(script.encode("utf-16le")).decode("ascii")]
            result = subprocess.run(command, env=dict(os.environ, SAE_TEST_SPEECH_WAV=str(path)),
                                    capture_output=True, timeout=30)
            if result.returncode == 33:
                self.skipTest("Synthetic fixture requires a local zh-CN voice")
            self.assertEqual(0, result.returncode)
            self.assertIn("这是什么", speech.transcribe(path.read_bytes()))
