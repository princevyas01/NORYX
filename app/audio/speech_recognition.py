"""Local Whisper base.en INT8 Speech Recogniser (runs ONLY after owner verification)."""

from __future__ import annotations

from dataclasses import dataclass
import gc
from pathlib import Path
import re
import threading
import time
from typing import Optional

import numpy as np
from PySide6.QtCore import QObject, Signal
import sherpa_onnx

_WAKE_PREFIX_RE = re.compile(
    r"^\s*(?:hey|hay|hi|ok|okay|a|they)?\s*(?:noryx|norix|noricks|norics|norrics|norax|norex|norris|norick)[,\.\!\?\:\s\-]*",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class AsrConfig:
    model_dir: Path
    num_threads: int = 2
    sample_rate: int = 16000
    idle_unload_seconds: int = 90


@dataclass(frozen=True)
class TranscriptResult:
    raw_text: str
    command_text: str
    latency_ms: float
    audio_seconds: float
    confident: bool
    reason: str


def strip_wake_prefix(text: str) -> str:
    """Remove leading 'Hey Noryx' phonetic variations from transcribed full utterance."""
    cleaned = _WAKE_PREFIX_RE.sub("", text.strip(), count=1).strip()
    return cleaned


class SpeechRecognizer(QObject):
    """Local offline Whisper base.en INT8 speech recogniser gated behind owner verification."""

    asrStatusChanged = Signal(bool, str)
    asrError = Signal(str)

    def __init__(self, config: AsrConfig, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._cfg = config
        self._lock = threading.RLock()
        self._rec: Optional[sherpa_onnx.OfflineRecognizer] = None
        self._last_used_mono: float = 0.0
        self._last_error = ""

    @property
    def is_loaded(self) -> bool:
        with self._lock:
            return self._rec is not None

    @property
    def last_error(self) -> str:
        return self._last_error

    def _resolve_files(self) -> tuple[Path, Path, Path]:
        mdir = self._cfg.model_dir
        enc = mdir / "base.en-encoder.int8.onnx"
        dec = mdir / "base.en-decoder.int8.onnx"
        tok = mdir / "base.en-tokens.txt"
        missing = [p.name for p in (enc, dec, tok) if not p.is_file()]
        if missing:
            raise FileNotFoundError(f"Missing Whisper base.en INT8 artifact(s): {', '.join(missing)}")
        return enc, dec, tok

    def ensure_loaded(self) -> bool:
        with self._lock:
            self._last_used_mono = time.monotonic()
            if self._rec is not None:
                return True
            self._last_error = ""
            try:
                enc, dec, tok = self._resolve_files()
                rec = sherpa_onnx.OfflineRecognizer.from_whisper(
                    encoder=str(enc),
                    decoder=str(dec),
                    tokens=str(tok),
                    language="en",
                    task="transcribe",
                    num_threads=max(1, int(self._cfg.num_threads)),
                    tail_paddings=0,
                    provider="cpu",
                )
                self._rec = rec
                self.asrStatusChanged.emit(True, "Whisper base.en INT8 loaded (CPU)")
                return True
            except Exception as exc:
                self._last_error = f"ASR load failed: {exc}"
                self._rec = None
                self.asrError.emit(self._last_error)
                self.asrStatusChanged.emit(False, self._last_error)
                return False

    def unload(self) -> None:
        with self._lock:
            was_loaded = self._rec is not None
            self._rec = None
        if was_loaded:
            gc.collect()
            self.asrStatusChanged.emit(False, "ASR unloaded (standby / memory save)")

    def maybe_unload_if_idle(self, avail_memory_mb: Optional[float] = None, *, reserve_mb: int = 3072) -> bool:
        """Unload Whisper base.en after idle timeout or memory pressure to reclaim ~183 MB."""
        with self._lock:
            if self._rec is None:
                return False
            idle_s = time.monotonic() - self._last_used_mono
        limit_s = max(15, int(self._cfg.idle_unload_seconds))
        if idle_s >= float(limit_s) or (avail_memory_mb is not None and float(avail_memory_mb) < float(reserve_mb) * 0.85):
            self.unload()
            return True
        return False

    def transcribe(self, audio_16k: np.ndarray) -> TranscriptResult:
        """Transcribe verified 16 kHz mono float32 utterance and validate certainty."""
        t0 = time.perf_counter()
        arr = np.ascontiguousarray(audio_16k, dtype=np.float32).ravel()
        dur_s = round(len(arr) / float(self._cfg.sample_rate), 2)

        peak = float(np.max(np.abs(arr))) if len(arr) > 0 else 0.0
        rms = float(np.sqrt(np.mean(arr * arr))) if len(arr) > 0 else 0.0
        if dur_s < 0.28 or (rms < 0.0018 and peak < 0.012):
            return TranscriptResult(
                raw_text="",
                command_text="",
                latency_ms=round((time.perf_counter() - t0) * 1000.0, 2),
                audio_seconds=dur_s,
                confident=False,
                reason="Audio too faint or short to transcribe",
            )

        with self._lock:
            if self._rec is None and not self.ensure_loaded():
                return TranscriptResult(
                    raw_text="",
                    command_text="",
                    latency_ms=round((time.perf_counter() - t0) * 1000.0, 2),
                    audio_seconds=dur_s,
                    confident=False,
                    reason=self._last_error or "ASR model unavailable",
                )

            assert self._rec is not None
            st = self._rec.create_stream()
            st.accept_waveform(self._cfg.sample_rate, arr)
            self._rec.decode_stream(st)
            raw_text = str(st.result.text).strip()
            self._last_used_mono = time.monotonic()

        latency_ms = round((time.perf_counter() - t0) * 1000.0, 2)
        cmd_text = strip_wake_prefix(raw_text)

        lowered = raw_text.lower()
        if not raw_text or lowered in {"[blank_audio]", "(silence)", "you"} or "[" in raw_text and "]" in raw_text:
            return TranscriptResult(
                raw_text=raw_text,
                command_text="",
                latency_ms=latency_ms,
                audio_seconds=dur_s,
                confident=False,
                reason="Uncertain speech transcription; please repeat",
            )

        return TranscriptResult(
            raw_text=raw_text,
            command_text=cmd_text,
            latency_ms=latency_ms,
            audio_seconds=dur_s,
            confident=True,
            reason="ok" if cmd_text else "Wake phrase detected with no follow-up command",
        )
