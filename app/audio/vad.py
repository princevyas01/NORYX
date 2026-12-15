"""Shared Silero VAD preprocessing & streaming command end-of-speech capture."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import threading
import time
from typing import Callable, Optional

import numpy as np
import sherpa_onnx


@dataclass
class CapturedUtterance:
    """Bounded in-memory utterance segment captured after wake detection."""

    full_audio_16k: np.ndarray
    post_wake_audio_16k: np.ndarray
    total_seconds: float
    voiced_seconds: float
    post_wake_has_speech: bool
    capture_ms: float
    timed_out: bool


class SileroVadEngine:
    """Runs Silero VAD ONNX for speech trimming and end-of-utterance detection."""

    def __init__(self, model_path: Path, *, threshold: float = 0.45, sample_rate: int = 16000) -> None:
        if not model_path.is_file():
            raise FileNotFoundError(f"Missing Silero VAD model: {model_path}")
        self._model_path = model_path
        self._threshold = float(threshold)
        self._sample_rate = int(sample_rate)
        self._lock = threading.Lock()
        self._trim_cfg = sherpa_onnx.VadModelConfig(
            silero_vad=sherpa_onnx.SileroVadModelConfig(
                model=str(model_path),
                threshold=self._threshold,
                min_silence_duration=0.25,
                min_speech_duration=0.15,
                window_size=512,
                max_speech_duration=15.0,
            ),
            sample_rate=self._sample_rate,
            num_threads=1,
            provider="cpu",
        )

    @property
    def sample_rate(self) -> int:
        return self._sample_rate

    def create_detector(self, *, min_silence_duration: float = 0.5) -> sherpa_onnx.VoiceActivityDetector:
        cfg = sherpa_onnx.VadModelConfig(
            silero_vad=sherpa_onnx.SileroVadModelConfig(
                model=str(self._model_path),
                threshold=self._threshold,
                min_silence_duration=float(min_silence_duration),
                min_speech_duration=0.18,
                window_size=512,
                max_speech_duration=12.0,
            ),
            sample_rate=self._sample_rate,
            num_threads=1,
            provider="cpu",
        )
        return sherpa_onnx.VoiceActivityDetector(cfg, buffer_size_in_seconds=20)

    def extract_voiced_audio(self, audio_16k: np.ndarray) -> np.ndarray:
        """Trim silence using the identical Silero VAD pass across enrollment & runtime."""
        arr = np.ascontiguousarray(audio_16k, dtype=np.float32).ravel()
        if len(arr) < 512:
            return arr
        with self._lock:
            vad = sherpa_onnx.VoiceActivityDetector(self._trim_cfg, buffer_size_in_seconds=30)
            chunks: list[np.ndarray] = []
            for i in range(0, len(arr), 512):
                win = arr[i : i + 512]
                if len(win) < 512:
                    win = np.pad(win, (0, 512 - len(win)))
                vad.accept_waveform(win)
                while not vad.empty():
                    chunks.append(np.asarray(vad.front.samples, dtype=np.float32))
                    vad.pop()
            vad.flush()
            while not vad.empty():
                chunks.append(np.asarray(vad.front.samples, dtype=np.float32))
                vad.pop()
            return np.concatenate(chunks).astype(np.float32, copy=False) if chunks else np.zeros(0, dtype=np.float32)


class CommandCaptureSession:
    """Collects post-wake command audio with pause tolerance and max duration cap."""

    def __init__(
        self,
        vad_engine: SileroVadEngine,
        pre_wake_audio: np.ndarray,
        on_complete: Callable[[CapturedUtterance], None],
        *,
        end_silence_seconds: float = 0.85,
        initial_wait_seconds: float = 2.6,
        max_utterance_seconds: float = 9.0,
    ) -> None:
        self._vad_engine = vad_engine
        self._pre_wake = np.ascontiguousarray(pre_wake_audio, dtype=np.float32).ravel()
        self._on_complete = on_complete
        self._end_silence_s = float(end_silence_seconds)
        self._initial_wait_s = float(initial_wait_seconds)
        self._max_utterance_s = float(max_utterance_seconds)
        self._sr = vad_engine.sample_rate

        self._vad = vad_engine.create_detector(min_silence_duration=0.35)
        self._post_chunks: list[np.ndarray] = []
        self._pending = np.zeros(0, dtype=np.float32)
        self._lock = threading.Lock()
        self._started_at = time.perf_counter()
        self._last_feed_at = self._started_at
        self._post_samples = 0
        self._speech_seen = False
        self._last_speech_at = self._started_at
        self._finished = False

    def cancel(self) -> None:
        with self._lock:
            self._finished = True
            self._post_chunks.clear()
            self._pre_wake = np.zeros(0, dtype=np.float32)
            self._pending = np.zeros(0, dtype=np.float32)

    def feed_audio(self, mono_16k: np.ndarray) -> None:
        """Consume streaming 16 kHz chunks and detect end-of-utterance without blocking."""
        result: Optional[CapturedUtterance] = None
        with self._lock:
            if self._finished:
                return
            self._last_feed_at = time.perf_counter()
            arr = np.ascontiguousarray(mono_16k, dtype=np.float32).ravel()
            if len(arr) > 0:
                self._post_chunks.append(arr)
                self._post_samples += len(arr)
                self._pending = np.concatenate((self._pending, arr))

            while len(self._pending) >= 512:
                win = self._pending[:512]
                self._pending = self._pending[512:]
                self._vad.accept_waveform(win)
                now = time.perf_counter()
                # Use both Silero speech detector and envelope backup to prevent cutoff on soft speech
                rms = float(np.sqrt(np.mean(win * win)))
                if self._vad.is_speech_detected() or rms >= 0.013:
                    self._speech_seen = True
                    self._last_speech_at = now

            now = time.perf_counter()
            elapsed = now - self._started_at
            silence_for = now - self._last_speech_at

            if elapsed >= self._max_utterance_s:
                result = self._finalize_locked(timed_out=True)
            elif self._speech_seen and silence_for >= self._end_silence_s:
                result = self._finalize_locked(timed_out=False)
            elif not self._speech_seen and elapsed >= self._initial_wait_s:
                result = self._finalize_locked(timed_out=False)

        if result is not None:
            self._on_complete(result)

    def poll_timeout(self) -> None:
        """Finalize cleanly even if audio stops arriving due to mute/disconnect."""
        result: Optional[CapturedUtterance] = None
        with self._lock:
            if self._finished:
                return
            now = time.perf_counter()
            if (
                (now - self._started_at) >= self._max_utterance_s
                or (not self._speech_seen and (now - self._started_at) >= self._initial_wait_s)
                or (self._speech_seen and (now - self._last_feed_at) >= max(0.8, self._end_silence_s + 0.35))
            ):
                result = self._finalize_locked(timed_out=True)
        if result is not None:
            self._on_complete(result)

    def _finalize_locked(self, *, timed_out: bool) -> CapturedUtterance:
        self._finished = True
        post = np.concatenate(self._post_chunks) if self._post_chunks else np.zeros(0, dtype=np.float32)
        full = np.concatenate((self._pre_wake, post)) if len(self._pre_wake) > 0 else post
        voiced = self._vad_engine.extract_voiced_audio(full)
        capture_ms = (time.perf_counter() - self._started_at) * 1000.0
        # Zero working slices immediately after forming contiguous return buffers
        self._post_chunks.clear()
        self._pending = np.zeros(0, dtype=np.float32)
        return CapturedUtterance(
            full_audio_16k=np.ascontiguousarray(full, dtype=np.float32),
            post_wake_audio_16k=np.ascontiguousarray(post, dtype=np.float32),
            total_seconds=round(len(full) / float(self._sr), 2),
            voiced_seconds=round(len(voiced) / float(self._sr), 2),
            post_wake_has_speech=self._speech_seen,
            capture_ms=round(capture_ms, 1),
            timed_out=timed_out,
        )
