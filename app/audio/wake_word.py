"""Local Sherpa-ONNX Wake-Word Detector ('Hey Noryx') running on CPU (1 thread standby)."""

from __future__ import annotations

import ctypes
from dataclasses import dataclass
from pathlib import Path
import queue
import threading
import time
from typing import Optional

import numpy as np
from PySide6.QtCore import QObject, Signal
import sherpa_onnx

THREAD_PRIORITY_BELOW_NORMAL = -1


def _set_below_normal_priority() -> None:
    """Lower worker thread scheduling priority on Windows so interactive apps stay responsive."""
    try:
        kernel32 = ctypes.windll.kernel32
        handle = kernel32.GetCurrentThread()
        kernel32.SetThreadPriority(handle, THREAD_PRIORITY_BELOW_NORMAL)
    except Exception:
        pass


@dataclass(frozen=True)
class WakeWordConfig:
    """Validated local configuration for the Phase 3 KWS detector."""

    phrase: str
    model_dir: Path
    keywords_file: Path
    use_int8: bool = True
    num_threads: int = 1
    keywords_score: float = 1.2
    keywords_threshold: float = 0.22
    cooldown_seconds: float = 1.8
    sample_rate: int = 16000


class WakeWordDetector(QObject):
    """Lightweight continuous wake-word monitor backed by sherpa-onnx KeywordSpotter."""

    wakeDetected = Signal(str, float, float)       # (keyword_tag, decode_ms, event_latency_ms)
    wakeStatusChanged = Signal(bool, str)          # (monitoring_active, status_detail)
    wakeError = Signal(str)

    def __init__(self, config: WakeWordConfig, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._cfg = config
        self._lifecycle_lock = threading.RLock()
        self._kws_lock = threading.Lock()
        self._kws: Optional[sherpa_onnx.KeywordSpotter] = None
        self._stream = None

        self._worker_running = False
        self._monitoring = False
        self._cooldown_until = 0.0
        self._chunk_queue: queue.Queue[tuple[np.ndarray, float]] = queue.Queue(maxsize=32)
        self._worker_thread: Optional[threading.Thread] = None

        self._detection_count = 0
        self._last_decode_ms = 0.0
        self._avg_decode_ms = 0.0
        self._last_event_latency_ms = 0.0
        self._total_decode_ms = 0.0
        self._frames_decoded = 0
        self._dropped_chunks = 0
        self._last_error = ""

    @property
    def config(self) -> WakeWordConfig:
        return self._cfg

    @property
    def is_loaded(self) -> bool:
        with self._lifecycle_lock:
            return self._kws is not None

    @property
    def is_monitoring(self) -> bool:
        with self._lifecycle_lock:
            return self._kws is not None and self._worker_running and self._monitoring

    @property
    def detection_count(self) -> int:
        return self._detection_count

    @property
    def last_decode_ms(self) -> float:
        return self._last_decode_ms

    @property
    def avg_decode_ms(self) -> float:
        return round(self._total_decode_ms / max(1, self._frames_decoded), 2) if self._frames_decoded else 0.0

    @property
    def last_event_latency_ms(self) -> float:
        return self._last_event_latency_ms

    @property
    def dropped_chunks(self) -> int:
        return self._dropped_chunks

    @property
    def last_error(self) -> str:
        return self._last_error

    def _resolve_model_paths(self) -> tuple[Path, Path, Path, Path, Path]:
        suffix = ".int8.onnx" if self._cfg.use_int8 else ".onnx"
        mdir = self._cfg.model_dir
        tokens = mdir / "tokens.txt"
        encoder = mdir / f"encoder-epoch-12-avg-2-chunk-16-left-64{suffix}"
        decoder = mdir / f"decoder-epoch-12-avg-2-chunk-16-left-64{suffix}"
        joiner = mdir / f"joiner-epoch-12-avg-2-chunk-16-left-64{suffix}"
        kw_file = self._cfg.keywords_file

        missing = [p for p in (tokens, encoder, decoder, joiner, kw_file) if not p.is_file()]
        if missing:
            names = ", ".join(str(p.name) for p in missing)
            raise FileNotFoundError(f"Missing KWS artifact(s): {names}")
        return tokens, encoder, decoder, joiner, kw_file

    def start(self, *, monitoring: bool = True) -> bool:
        """Load the KWS ONNX session on 1 CPU thread and start the Below-Normal worker."""
        with self._lifecycle_lock:
            if self._kws is not None and self._worker_running:
                self.set_monitoring(monitoring)
                return True

            self._last_error = ""
            try:
                tokens, encoder, decoder, joiner, kw_file = self._resolve_model_paths()
                kws = sherpa_onnx.KeywordSpotter(
                    tokens=str(tokens),
                    encoder=str(encoder),
                    decoder=str(decoder),
                    joiner=str(joiner),
                    keywords_file=str(kw_file),
                    num_threads=max(1, int(self._cfg.num_threads)),
                    sample_rate=self._cfg.sample_rate,
                    feature_dim=80,
                    max_active_paths=4,
                    keywords_score=float(self._cfg.keywords_score),
                    keywords_threshold=float(self._cfg.keywords_threshold),
                    num_trailing_blanks=1,
                    provider="cpu",
                )
                stream = kws.create_stream()
            except Exception as exc:
                self._last_error = f"Wake-word model load failed: {exc}"
                self._kws = None
                self._stream = None
                self._worker_running = False
                self._monitoring = False
                self.wakeError.emit(self._last_error)
                self.wakeStatusChanged.emit(False, self._last_error)
                return False

            self._drain_queue()
            self._kws = kws
            self._stream = stream
            self._worker_running = True
            self._monitoring = bool(monitoring)
            self._cooldown_until = 0.0

            self._worker_thread = threading.Thread(
                target=self._worker_loop,
                name="NoryxWakeWordWorker",
                daemon=True,
            )
            self._worker_thread.start()

        status = (
            f"Monitoring '{self._cfg.phrase}' (CPU, {self._cfg.num_threads} thread, INT8)"
            if monitoring
            else "Model loaded (monitoring suspended)"
        )
        self.wakeStatusChanged.emit(monitoring, status)
        return True

    def stop(self) -> None:
        """Stop worker cleanly and release KWS session."""
        with self._lifecycle_lock:
            was_loaded = self._kws is not None or self._worker_running
            self._monitoring = False
            self._worker_running = False
            thread = self._worker_thread
            self._worker_thread = None

        if thread is not None and thread.is_alive() and thread is not threading.current_thread():
            thread.join(timeout=1.5)

        with self._lifecycle_lock:
            self._drain_queue()
            with self._kws_lock:
                self._stream = None
                self._kws = None

        if was_loaded:
            self.wakeStatusChanged.emit(False, "Wake-word detector stopped")

    def set_monitoring(self, active: bool, *, reason: str = "") -> None:
        """Enable or suspend standby monitoring cleanly, discarding buffered decoder state."""
        target = bool(active)
        with self._lifecycle_lock:
            if self._kws is None or not self._worker_running:
                self._monitoring = False
                return
            if self._monitoring == target and not reason:
                return
            self._monitoring = target
            self._drain_queue()
            with self._kws_lock:
                if self._kws is not None and self._stream is not None:
                    self._kws.reset_stream(self._stream)

        if target:
            detail = reason or f"Monitoring '{self._cfg.phrase}' (CPU, {self._cfg.num_threads} thread)"
        else:
            detail = reason or "Wake-word monitoring suspended"
        self.wakeStatusChanged.emit(target, detail)

    def reset_stream(self) -> None:
        """Clear partial feature/beam state inside the KWS stream."""
        with self._lifecycle_lock:
            self._drain_queue()
            with self._kws_lock:
                if self._kws is not None and self._stream is not None:
                    self._kws.reset_stream(self._stream)

    def enqueue_audio(self, mono_16k: np.ndarray) -> None:
        """Accept 16 kHz float32 audio chunks from the consumer thread without blocking."""
        if not self._worker_running or not self._monitoring or self._kws is None:
            return
        now = time.perf_counter()
        if now < self._cooldown_until:
            return
        chunk = np.ascontiguousarray(mono_16k, dtype=np.float32)
        if len(chunk) == 0:
            return
        try:
            self._chunk_queue.put_nowait((chunk, now))
        except queue.Full:
            try:
                self._chunk_queue.get_nowait()
            except queue.Empty:
                pass
            try:
                self._chunk_queue.put_nowait((chunk, now))
            except queue.Full:
                pass
            self._dropped_chunks += 1

    def evaluate_waveform(self, mono_16k: np.ndarray, *, tail_silence_sec: float = 0.5) -> tuple[list[str], float]:
        """Run synchronous KWS inference on an isolated stream for offline/unit verification."""
        if self._kws is None:
            raise RuntimeError("WakeWordDetector must be started before evaluate_waveform()")

        audio = np.ascontiguousarray(mono_16k, dtype=np.float32).ravel()
        if tail_silence_sec > 0.0:
            pad = np.zeros(int(round(tail_silence_sec * self._cfg.sample_rate)), dtype=np.float32)
            audio = np.concatenate((audio, pad))

        hits: list[str] = []
        t0 = time.perf_counter()
        with self._kws_lock:
            assert self._kws is not None
            stream = self._kws.create_stream()
            hop = int(round(self._cfg.sample_rate * 0.03))
            for i in range(0, len(audio), hop):
                stream.accept_waveform(self._cfg.sample_rate, audio[i : i + hop])
                while self._kws.is_ready(stream):
                    self._kws.decode_stream(stream)
                    res = self._kws.get_result(stream)
                    if res:
                        hits.append(res)
                        self._kws.reset_stream(stream)
            stream.input_finished()
            while self._kws.is_ready(stream):
                self._kws.decode_stream(stream)
                res = self._kws.get_result(stream)
                if res:
                    hits.append(res)
                    self._kws.reset_stream(stream)
        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        return hits, elapsed_ms

    def _drain_queue(self) -> None:
        while True:
            try:
                self._chunk_queue.get_nowait()
            except queue.Empty:
                break

    def _worker_loop(self) -> None:
        _set_below_normal_priority()
        while self._worker_running:
            try:
                chunk, enqueued_at = self._chunk_queue.get(timeout=0.08)
            except queue.Empty:
                continue

            if not self._worker_running or not self._monitoring:
                continue

            now = time.perf_counter()
            if now < self._cooldown_until:
                continue

            detected: str = ""
            dec_t0 = time.perf_counter()
            with self._kws_lock:
                if self._kws is None or self._stream is None or not self._monitoring:
                    continue
                self._stream.accept_waveform(self._cfg.sample_rate, chunk)
                while self._kws.is_ready(self._stream):
                    self._kws.decode_stream(self._stream)
                    res = self._kws.get_result(self._stream)
                    if res:
                        detected = res
                        self._kws.reset_stream(self._stream)
                        break
            decode_ms = (time.perf_counter() - dec_t0) * 1000.0

            self._frames_decoded += 1
            self._total_decode_ms += decode_ms
            if detected:
                event_latency_ms = (time.perf_counter() - enqueued_at) * 1000.0
                self._cooldown_until = time.perf_counter() + float(self._cfg.cooldown_seconds)
                self._detection_count += 1
                self._last_decode_ms = round(decode_ms, 2)
                self._avg_decode_ms = round(self._total_decode_ms / max(1, self._frames_decoded), 2)
                self._last_event_latency_ms = round(event_latency_ms, 2)
                self._drain_queue()
                self.wakeDetected.emit(detected, self._last_decode_ms, self._last_event_latency_ms)
