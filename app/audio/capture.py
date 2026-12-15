"""Single shared WASAPI microphone capture pipeline, resampler, and level meter."""

from __future__ import annotations

import math
import queue
import threading
import time
from typing import Callable, Optional

import numpy as np
from PySide6.QtCore import QObject, Signal
import sounddevice as sd

from app.audio.audio_buffer import BoundedRingBuffer
from app.audio.device_manager import AudioDeviceInfo, AudioDeviceManager


class StreamingResampler:
    """Single defined location for converting device PCM to 16 kHz mono float32."""

    def __init__(self, source_rate: int, target_rate: int = 16000) -> None:
        if source_rate <= 0 or target_rate <= 0:
            raise ValueError("Sample rates must be positive")
        self.source_rate = int(source_rate)
        self.target_rate = int(target_rate)
        self._tail = np.zeros(0, dtype=np.float32)

        if self.source_rate == self.target_rate:
            self._mode = "passthrough"
            self._decim_factor = 1
            self._fir = np.zeros(0, dtype=np.float32)
        elif self.source_rate > self.target_rate and self.source_rate % self.target_rate == 0:
            self._mode = "integer_decimate"
            self._decim_factor = self.source_rate // self.target_rate
            # Windowed-sinc anti-aliasing low-pass FIR before integer decimation
            num_taps = 25
            half = (num_taps - 1) // 2
            n = np.arange(num_taps, dtype=np.float32) - half
            cutoff = 0.44 / float(self._decim_factor)
            denom = math.pi * n
            sinc = np.divide(
                np.sin(2.0 * math.pi * cutoff * n),
                denom,
                out=np.full_like(n, 2.0 * cutoff),
                where=(n != 0.0),
            )
            win = np.hanning(num_taps).astype(np.float32)
            fir = (sinc * win).astype(np.float32)
            self._fir = (fir / np.sum(fir)).astype(np.float32)
            self._tail = np.zeros(num_taps - 1, dtype=np.float32)
        else:
            self._mode = "linear_interp"
            self._decim_factor = 1
            self._fir = np.array([0.25, 0.5, 0.25], dtype=np.float32)
            self._phase = 0.0

    def reset(self) -> None:
        if self._mode == "integer_decimate":
            self._tail.fill(0.0)
        elif self._mode == "linear_interp":
            self._tail = np.zeros(0, dtype=np.float32)
            self._phase = 0.0

    def process(self, chunk: np.ndarray) -> np.ndarray:
        """Convert 1D or 2D (frames, channels) float32 input to 16 kHz mono."""
        arr = np.asarray(chunk, dtype=np.float32)
        if arr.ndim == 2:
            mono = arr[:, 0] if arr.shape[1] == 1 else np.mean(arr, axis=1, dtype=np.float32)
        else:
            mono = arr.ravel()

        if len(mono) == 0:
            return np.zeros(0, dtype=np.float32)

        if self._mode == "passthrough":
            return np.ascontiguousarray(mono, dtype=np.float32)

        if self._mode == "integer_decimate":
            tap_len = len(self._fir)
            combined = np.concatenate((self._tail, mono))
            # Only convolve samples aligned cleanly on stride boundaries
            usable = len(combined) - (tap_len - 1)
            if usable <= 0:
                self._tail = combined[-(tap_len - 1) :]
                return np.zeros(0, dtype=np.float32)

            aligned_count = (usable // self._decim_factor) * self._decim_factor
            if aligned_count == 0:
                self._tail = combined[-(tap_len - 1) :]
                return np.zeros(0, dtype=np.float32)

            window_end = aligned_count + tap_len - 1
            windows = np.lib.stride_tricks.sliding_window_view(combined[:window_end], tap_len)[:: self._decim_factor]
            out = (windows @ self._fir).astype(np.float32)
            # Keep exact overlap tail from where the next stride begins
            self._tail = combined[aligned_count:].copy()
            return np.ascontiguousarray(out, dtype=np.float32)

        # General arbitrary-rate fallback (e.g., 44100 -> 16000)
        if len(self._tail) > 0:
            combined = np.concatenate((self._tail[-2:], mono))
            start_offset = 2.0
        else:
            combined = mono
            start_offset = 0.0
        smoothed = np.convolve(combined, self._fir, mode="same").astype(np.float32)
        step = self.source_rate / float(self.target_rate)
        pos = start_offset + self._phase
        chunk_end = start_offset + len(mono)
        max_pos = len(smoothed) - 1.0001
        if pos > max_pos:
            self._tail = combined[-2:].copy()
            self._phase = pos - chunk_end
            return np.zeros(0, dtype=np.float32)
        sample_positions = np.arange(pos, max_pos, step, dtype=np.float64)
        out = np.interp(sample_positions, np.arange(len(smoothed), dtype=np.float64), smoothed).astype(np.float32)
        if len(sample_positions) > 0:
            self._phase = float(sample_positions[-1] + step - chunk_end)
        else:
            self._phase = float(pos - chunk_end)
        self._tail = combined[-2:].copy()
        return np.ascontiguousarray(out, dtype=np.float32)


class SharedAudioCapture(QObject):
    """Manages one shared Windows WASAPI microphone capture stream and consumer worker."""

    energyUpdated = Signal(float, float, float)          # (ui_energy 0..1, raw_rms, dbfs)
    captureStateChanged = Signal(bool, str, int, int)    # (active, device_name, native_sr, device_idx)
    deviceError = Signal(str)

    def __init__(
        self,
        device_manager: AudioDeviceManager,
        ring_buffer: BoundedRingBuffer,
        *,
        target_samplerate: int = 16000,
        block_duration_ms: int = 30,
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self._device_manager = device_manager
        self._ring_buffer = ring_buffer
        self._target_rate = int(target_samplerate)
        self._block_ms = int(block_duration_ms)

        self._lifecycle_lock = threading.RLock()
        self._stream: Optional[sd.InputStream] = None
        self._consumer_thread: Optional[threading.Thread] = None
        self._frame_queue: queue.Queue[np.ndarray] = queue.Queue(maxsize=48)
        self._running = False
        self._selected_device_index: Optional[int] = None
        self._active_device: Optional[AudioDeviceInfo] = None
        self._resampler: Optional[StreamingResampler] = None
        self._xrun_count = 0
        self._dropped_frames = 0
        self._last_energy_emit = 0.0
        self._pcm_sink: Optional[Callable[[np.ndarray], None]] = None

    @property
    def is_capturing(self) -> bool:
        with self._lifecycle_lock:
            return self._running and self._stream is not None

    @property
    def active_device(self) -> Optional[AudioDeviceInfo]:
        with self._lifecycle_lock:
            return self._active_device

    @property
    def selected_device_index(self) -> Optional[int]:
        with self._lifecycle_lock:
            return self._selected_device_index

    @property
    def xrun_count(self) -> int:
        return self._xrun_count

    @property
    def dropped_frames(self) -> int:
        return self._dropped_frames

    @property
    def ring_buffer(self) -> BoundedRingBuffer:
        return self._ring_buffer

    def set_selected_device_index(self, device_index: Optional[int]) -> None:
        with self._lifecycle_lock:
            self._selected_device_index = device_index

    def set_pcm_sink(self, callback: Optional[Callable[[np.ndarray], None]]) -> None:
        """Attach a single non-blocking 16 kHz mono float32 frame consumer (e.g. KWS)."""
        self._pcm_sink = callback

    def clear_buffer(self) -> None:
        """Discard temporary queued and ring-buffer audio without tearing down WASAPI."""
        self._drain_queue()
        if self._resampler is not None:
            self._resampler.reset()
        self._ring_buffer.clear()

    def _open_stream_for_device(self, dev: AudioDeviceInfo) -> tuple[sd.InputStream, int, int]:
        """Try opening native WASAPI rate & channels without fragile conversions."""
        candidates = [
            (dev.default_samplerate, 1),
            (dev.default_samplerate, min(2, dev.max_input_channels)),
            (16000, 1),
        ]
        last_err: Exception | None = None
        for sr, ch in candidates:
            if ch <= 0:
                continue
            blocksize = max(160, int(round(sr * (self._block_ms / 1000.0))))
            try:
                stream = sd.InputStream(
                    device=dev.index,
                    samplerate=sr,
                    channels=ch,
                    dtype="float32",
                    blocksize=blocksize,
                    callback=self._audio_callback,
                )
                return stream, sr, ch
            except Exception as exc:
                last_err = exc
        raise RuntimeError(f"Unable to open WASAPI input '{dev.name}': {last_err}")

    def start(self, device_index: Optional[int] = None, *, refresh_devices: bool = False) -> bool:
        """Start the single shared WASAPI microphone capture stream."""
        with self._lifecycle_lock:
            self.stop(clear_buffer=False)

            if device_index is not None:
                self._selected_device_index = device_index

            try:
                dev = self._device_manager.find_device(
                    self._selected_device_index,
                    refresh_portaudio=refresh_devices,
                )
            except Exception as exc:
                msg = f"Failed to enumerate WASAPI devices: {exc}"
                self.deviceError.emit(msg)
                self.captureStateChanged.emit(False, "No Microphone", 0, -1)
                return False

            if dev is None:
                msg = "No Windows WASAPI input microphone detected"
                self.deviceError.emit(msg)
                self.captureStateChanged.emit(False, "No Microphone", 0, -1)
                return False

            try:
                stream, native_sr, _ch = self._open_stream_for_device(dev)
                self._drain_queue()
                self._resampler = StreamingResampler(native_sr, self._target_rate)
                self._xrun_count = 0
                self._dropped_frames = 0
                self._running = True
                self._stream = stream
                self._active_device = dev
                self._selected_device_index = dev.index

                self._consumer_thread = threading.Thread(
                    target=self._consumer_loop,
                    name="NoryxAudioConsumer",
                    daemon=True,
                )
                self._consumer_thread.start()
                stream.start()
            except Exception as exc:
                self._running = False
                if self._stream is not None:
                    try:
                        self._stream.close()
                    except Exception:
                        pass
                self._stream = None
                self._active_device = None
                msg = f"Microphone start failed ({dev.name}): {exc}"
                self.deviceError.emit(msg)
                self.captureStateChanged.emit(False, dev.name, 0, dev.index)
                return False

        self.captureStateChanged.emit(True, dev.name, native_sr, dev.index)
        return True

    def stop(self, *, clear_buffer: bool = True) -> None:
        """Stop capture stream, release OS handle, and discard temporary audio."""
        with self._lifecycle_lock:
            was_active = self._running or self._stream is not None
            self._running = False

            stream = self._stream
            self._stream = None
            if stream is not None:
                try:
                    stream.stop()
                except Exception:
                    pass
                try:
                    stream.close()
                except Exception:
                    pass

            thread = self._consumer_thread
            self._consumer_thread = None

        if thread is not None and thread.is_alive() and thread is not threading.current_thread():
            thread.join(timeout=1.5)

        with self._lifecycle_lock:
            self._drain_queue()
            if self._resampler is not None:
                self._resampler.reset()
            if clear_buffer:
                self._ring_buffer.clear()
            dev_name = self._active_device.name if self._active_device else "Stopped"
            dev_idx = self._active_device.index if self._active_device else -1
            self._active_device = None

        if was_active or clear_buffer:
            self.energyUpdated.emit(0.0, 0.0, -60.0)
            self.captureStateChanged.emit(False, dev_name, 0, dev_idx)

    def switch_device(self, device_index: int) -> bool:
        """Switch active microphone safely without leaving two streams open."""
        with self._lifecycle_lock:
            was_running = self.is_capturing
            self._selected_device_index = device_index
            if not was_running:
                return True
            self.stop(clear_buffer=True)
            return self.start(device_index=device_index)

    def _drain_queue(self) -> None:
        while True:
            try:
                self._frame_queue.get_nowait()
            except queue.Empty:
                break

    def _audio_callback(
        self,
        indata: np.ndarray,
        _frames: int,
        _time_info: object,
        status: sd.CallbackFlags,
    ) -> None:
        """Real-time PortAudio callback: queue copy only, zero allocation bloat, zero I/O."""
        if not self._running:
            return
        if status:
            self._xrun_count += 1
        chunk = indata.copy()
        try:
            self._frame_queue.put_nowait(chunk)
        except queue.Full:
            try:
                self._frame_queue.get_nowait()
            except queue.Empty:
                pass
            try:
                self._frame_queue.put_nowait(chunk)
            except queue.Full:
                pass
            self._dropped_frames += 1

    def _consumer_loop(self) -> None:
        """Dedicated worker thread: resample -> ring buffer -> RMS level & health monitor."""
        inactive_ticks = 0
        while self._running:
            try:
                chunk = self._frame_queue.get(timeout=0.08)
                inactive_ticks = 0
            except queue.Empty:
                # Monitor unexpected stream drop / USB mic disconnect
                stream = self._stream
                if self._running and stream is not None:
                    try:
                        if not stream.active:
                            inactive_ticks += 1
                            if inactive_ticks >= 5:
                                self._handle_unexpected_disconnect("Audio input stream stopped unexpectedly")
                                return
                    except Exception as exc:
                        self._handle_unexpected_disconnect(f"Audio stream health check failed: {exc}")
                        return
                continue

            if not self._running:
                break

            resampler = self._resampler
            if resampler is None:
                continue

            mono_16k = resampler.process(chunk)
            if len(mono_16k) == 0:
                continue

            self._ring_buffer.write(mono_16k)
            sink = self._pcm_sink
            if sink is not None:
                sink(mono_16k)

            # Measured energy metrics (throttled ~25 Hz for UI/HUD responsiveness)
            now = time.perf_counter()
            if (now - self._last_energy_emit) >= 0.038:
                self._last_energy_emit = now
                rms = float(np.sqrt(np.mean(mono_16k * mono_16k)))
                dbfs = 20.0 * math.log10(max(rms, 1e-6))
                # Map -55 dBFS..0 dBFS onto smooth perceptual 0..1 level
                ui_level = max(0.0, min(1.0, (dbfs + 55.0) / 48.0))
                self.energyUpdated.emit(ui_level, rms, dbfs)

    def _handle_unexpected_disconnect(self, reason: str) -> None:
        self.stop(clear_buffer=True)
        self.deviceError.emit(reason)
