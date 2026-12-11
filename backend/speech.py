"""Offline Mandarin transcription for a single in-memory PCM recording."""

import atexit
import ctypes
import io
import json
import os
from pathlib import Path
import re
import struct
import threading
import wave


MAX_WAV_BYTES = 2_000_000
SAMPLE_RATE = 16_000
MAX_SECONDS = 60
ASSETS = Path(__file__).resolve().parents[1] / "speech-assets"
_slot = threading.BoundedSemaphore(1)
_engine = None


class SpeechError(Exception):
    def __init__(self, status, message):
        super().__init__(message)
        self.status = status


def _read_pcm(data):
    if not isinstance(data, bytes) or not data or len(data) > MAX_WAV_BYTES:
        raise SpeechError(422, "请录制一段不超过 60 秒的语音。")
    if data[:4] != b"RIFF" or len(data) < 12 or int.from_bytes(data[4:8], "little") + 8 != len(data):
        raise SpeechError(422, "录音文件不完整，请重新录音。")
    try:
        with wave.open(io.BytesIO(data), "rb") as source:
            if (source.getnchannels(), source.getsampwidth(), source.getframerate(), source.getcomptype()) != (
                1, 2, SAMPLE_RATE, "NONE"
            ):
                raise SpeechError(422, "请使用 16 kHz、单声道、16 位 PCM 格式的 WAV 录音。")
            frames = source.getnframes()
            if not 1600 <= frames <= MAX_SECONDS * SAMPLE_RATE:
                raise SpeechError(422, "录音需要在 0.1 至 60 秒之间。")
            pcm = source.readframes(frames + 1)
    except (wave.Error, EOFError, OSError, ValueError, RuntimeError, struct.error):
        raise SpeechError(422, "无法读取 WAV 录音，请重新录音。") from None
    if len(pcm) != frames * 2:
        raise SpeechError(422, "录音文件不完整，请重新录音。")
    samples = memoryview(pcm).cast("h")
    if max(samples) - min(samples) < 32:
        raise SpeechError(422, "没有听到声音，请检查麦克风后重试。")
    return pcm


def _model_path(path):
    # The MinGW build opens files with narrow CRT paths. A relative ASCII path
    # also works when a Chinese release-directory name is outside the Windows ACP.
    try:
        relative = os.path.relpath(path)
        return relative.encode("ascii")
    except (ValueError, UnicodeError):
        pass
    return str(path).encode("mbcs")


class _Engine:
    def __init__(self):
        library = ctypes.CDLL(str(ASSETS / "win-x64" / "libvosk.dll"))
        pointer = ctypes.c_void_p
        string = ctypes.c_char_p
        integer = ctypes.c_int
        signatures = {
            "vosk_set_log_level": (None, [integer]),
            "vosk_model_new": (pointer, [string]),
            "vosk_model_free": (None, [pointer]),
            "vosk_recognizer_new": (pointer, [pointer, ctypes.c_float]),
            "vosk_recognizer_free": (None, [pointer]),
            "vosk_recognizer_accept_waveform": (integer, [pointer, string, integer]),
            "vosk_recognizer_result": (string, [pointer]),
            "vosk_recognizer_final_result": (string, [pointer]),
        }
        for name, (result, arguments) in signatures.items():
            fn = getattr(library, name)
            fn.restype = result
            fn.argtypes = arguments
        library.vosk_set_log_level(-1)
        self.library = library
        self.model = library.vosk_model_new(_model_path(ASSETS / "vosk-model-small-cn-0.22"))
        if not self.model:
            raise SpeechError(503, "离线语音模型加载失败，请重新完整解压应用包。")
        atexit.register(library.vosk_model_free, self.model)

    def recognize(self, pcm):
        lib = self.library
        recognizer = lib.vosk_recognizer_new(self.model, SAMPLE_RATE)
        if not recognizer:
            raise SpeechError(503, "无法创建本地识别器，请重启应用后再试。")
        segments = []
        try:
            for offset in range(0, len(pcm), 8000):
                chunk = pcm[offset:offset + 8000]
                endpoint = lib.vosk_recognizer_accept_waveform(recognizer, chunk, len(chunk))
                if endpoint < 0:
                    raise SpeechError(503, "本地识别器处理失败，请重新录音。")
                if endpoint:
                    segments.append(json.loads(lib.vosk_recognizer_result(recognizer))["text"])
            segments.append(json.loads(lib.vosk_recognizer_final_result(recognizer))["text"])
        finally:
            lib.vosk_recognizer_free(recognizer)
        return re.sub(r"(?<=[\u3400-\u9fff])\s+(?=[\u3400-\u9fff])", "", " ".join(segments).strip())


def transcribe(wav_bytes: bytes) -> str:
    """Return recognized words without storing audio or making network requests."""
    global _engine
    if not _slot.acquire(blocking=False):
        raise SpeechError(429, "正在识别上一段录音，请稍后再试。")
    try:
        pcm = _read_pcm(wav_bytes)
        if _engine is None:
            try:
                _engine = _Engine()
            except (OSError, UnicodeError, AttributeError):
                raise SpeechError(503, "无法加载本地语音组件，请完整解压 Windows x64 应用包。") from None
        try:
            text = _engine.recognize(pcm)
        except (OSError, ValueError, TypeError, KeyError):
            raise SpeechError(503, "本地语音识别暂时不可用，请重启应用后重试。") from None
        if not text:
            raise SpeechError(422, "没有识别到普通话，请靠近麦克风再说一次。")
        return text
    finally:
        _slot.release()
