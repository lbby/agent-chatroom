"""离线语音识别（语音输入）：基于 Vosk 小模型，识别 16kHz 单声道 16 位 PCM WAV。"""
from __future__ import annotations

import io
import json
import os
import re
import threading
import wave
from pathlib import Path

DEFAULT_MODEL_NAME = "vosk-model-small-cn-0.22"
DEFAULT_SAMPLE_RATE = 16000


class SttUnavailable(RuntimeError):
    """语音识别模型或依赖不可用。"""


def default_model_path() -> Path:
    env = os.environ.get("CHAT_STT_MODEL", "").strip()
    if env:
        return Path(env)
    project_root = Path(__file__).resolve().parent.parent
    candidates = [
        project_root / "models" / DEFAULT_MODEL_NAME,
        Path("/app/models") / DEFAULT_MODEL_NAME,
    ]
    for candidate in candidates:
        if candidate.is_dir():
            return candidate
    return candidates[0]


def normalize_text(text: str) -> str:
    """去掉中文之间多余的空格（Vosk 中文模型会按字/词加空格）。"""
    text = re.sub(r"\s+", " ", str(text or "")).strip()
    text = re.sub(r"(?<=[\u4e00-\u9fff])\s+(?=[\u4e00-\u9fff])", "", text)
    text = re.sub(r"(?<=[\u4e00-\u9fff])\s+(?=[，。！？、；：])", "", text)
    return text


def parse_wav(data: bytes) -> tuple[int, bytes]:
    try:
        with wave.open(io.BytesIO(data), "rb") as wav:
            channels = wav.getnchannels()
            sampwidth = wav.getsampwidth()
            rate = wav.getframerate()
            frames = wav.readframes(wav.getnframes())
    except (wave.Error, EOFError) as exc:
        raise ValueError("无效的 WAV 音频") from exc
    if channels != 1:
        raise ValueError("仅支持单声道音频")
    if sampwidth != 2:
        raise ValueError("仅支持 16 位 PCM 音频")
    if rate != DEFAULT_SAMPLE_RATE:
        raise ValueError("采样率需为 16000Hz")
    return rate, frames


class SpeechRecognizer:
    """线程安全的惰性加载 Vosk 识别器；模型只在首次使用时加载一次。"""

    def __init__(self, model_path: str | Path | None = None) -> None:
        self.model_path = Path(model_path) if model_path else default_model_path()
        self._model = None
        self._lock = threading.Lock()

    @property
    def available(self) -> bool:
        return self.model_path.is_dir() and any(self.model_path.iterdir())

    def _ensure_model(self):
        if self._model is not None:
            return self._model
        try:
            import vosk  # type: ignore[import-not-found]
        except Exception as exc:  # noqa: BLE001
            raise SttUnavailable("服务端未安装语音识别组件（vosk）") from exc
        if not self.available:
            raise SttUnavailable("未找到语音识别模型")
        self._model = vosk.Model(str(self.model_path))
        return self._model

    def recognize_wav(self, data: bytes) -> str:
        rate, frames = parse_wav(data)
        if not frames:
            return ""
        with self._lock:
            model = self._ensure_model()
            import vosk  # type: ignore[import-not-found]

            recognizer = vosk.KaldiRecognizer(model, rate)
            chunk_size = 4000
            for offset in range(0, len(frames), chunk_size):
                recognizer.AcceptWaveform(frames[offset : offset + chunk_size])
            result = json.loads(recognizer.FinalResult())
        return normalize_text(result.get("text", ""))
