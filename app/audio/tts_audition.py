"""Local-only WAV voice audition player with WASAPI 48 kHz output and clarity A/B chain."""

from __future__ import annotations

from dataclasses import dataclass
import json
from pathlib import Path
import threading
import time
from typing import Any, Callable, Dict, List, Optional, Tuple
import wave

import numpy as np
from PySide6.QtCore import QObject, Signal
import sounddevice as sd

from app.audio.voice_dsp import apply_clarity_chain, resample_for_wasapi


DEFAULT_SENTENCES: List[Dict[str, str]] = [
    {"id": "s01", "text": "Good morning. What would you like me to do?"},
    {"id": "s02", "text": "Opening Chrome now."},
    {"id": "s03", "text": "I found three files matching your search."},
    {"id": "s04", "text": "The requested operation has been completed."},
    {"id": "s05", "text": "I couldn't locate that folder. Would you like me to search somewhere else?"},
    {"id": "s06", "text": "Your microphone is currently muted."},
    {"id": "s07", "text": "There isn't enough available memory to run that model safely."},
    {"id": "s08", "text": "Understood. I'm opening your project now."},
]


@dataclass(frozen=True)
class LoadedWav:
    """Native PCM audio read cleanly into memory for WASAPI audition playback."""

    samples: np.ndarray
    sample_rate: int
    duration_s: float


@dataclass(frozen=True)
class OutputEndpointSpec:
    """Resolved Windows WASAPI output configuration."""

    device_index: Optional[int]
    device_name: str
    hostapi_name: str
    sample_rate: int
    channels: int


def resolve_wasapi_output(preferred_rate: int = 24000) -> OutputEndpointSpec:
    """Resolve current Windows WASAPI default render device and its native stereo format."""
    hostapis = sd.query_hostapis()
    devices = sd.query_devices()
    wasapi_idx: Optional[int] = None
    for idx, ha in enumerate(hostapis):
        if "wasapi" in str(ha.get("name", "")).lower():
            wasapi_idx = idx
            break

    dev_idx: Optional[int] = None
    if wasapi_idx is not None:
        raw_def = hostapis[wasapi_idx].get("default_output_device", -1)
        if isinstance(raw_def, int) and raw_def >= 0:
            dev_idx = raw_def
    if dev_idx is None:
        try:
            def_out = sd.default.device[1]
            if isinstance(def_out, int) and def_out >= 0:
                dev_idx = def_out
        except Exception:
            dev_idx = None

    if dev_idx is not None and 0 <= dev_idx < len(devices):
        dev = devices[dev_idx]
        ha_idx = int(dev.get("hostapi", -1))
        ha_name = str(hostapis[ha_idx].get("name", "Unknown")) if 0 <= ha_idx < len(hostapis) else "Unknown"
        dev_name = str(dev.get("name", f"Output Device {dev_idx}"))
        native_sr = int(round(float(dev.get("default_samplerate", 48000))))
        max_ch = int(dev.get("max_output_channels", 2))
        target_ch = 2 if max_ch >= 2 else 1

        # Prefer exact WASAPI native rate (48000 Hz) if native 24 kHz is rejected
        for sr in (preferred_rate, native_sr, 48000, 44100):
            try:
                sd.check_output_settings(device=dev_idx, channels=target_ch, dtype="float32", samplerate=sr)
                return OutputEndpointSpec(
                    device_index=dev_idx,
                    device_name=dev_name,
                    hostapi_name=ha_name,
                    sample_rate=sr,
                    channels=target_ch,
                )
            except Exception:
                continue
        return OutputEndpointSpec(
            device_index=dev_idx,
            device_name=dev_name,
            hostapi_name=ha_name,
            sample_rate=native_sr,
            channels=target_ch,
        )

    return OutputEndpointSpec(
        device_index=None,
        device_name="System Default Output",
        hostapi_name="Default",
        sample_rate=48000,
        channels=2,
    )


def load_pcm_wav(wav_path: Path) -> LoadedWav:
    """Read an uncompressed PCM WAV file as mono float32 in [-1.0, 1.0] at native rate."""
    with wave.open(str(wav_path), "rb") as wf:
        channels = wf.getnchannels()
        sampwidth = wf.getsampwidth()
        sample_rate = wf.getframerate()
        frames = wf.getnframes()
        raw = wf.readframes(frames)

    if sampwidth == 2:
        data = np.frombuffer(raw, dtype="<i2").astype(np.float32) / 32768.0
    elif sampwidth == 4:
        data = np.frombuffer(raw, dtype="<i4").astype(np.float32) / 2147483648.0
    else:
        raise ValueError(f"Unsupported WAV sample width: {sampwidth * 8}-bit")

    if channels > 1 and data.size > 0:
        data = data.reshape(-1, channels).mean(axis=1)
    duration_s = float(data.size) / float(sample_rate) if sample_rate > 0 else 0.0
    return LoadedWav(samples=data, sample_rate=sample_rate, duration_s=duration_s)


class AuditionPlayer(QObject):
    """Non-blocking, cancellable WASAPI player supporting Raw vs Clarity-Tuned A/B comparison."""

    catalogChanged = Signal()
    playbackChanged = Signal(bool, str)
    amplitudeChanged = Signal(float)
    playbackError = Signal(str)
    auditionFinished = Signal()

    def __init__(
        self,
        audition_dir: Path,
        parent: Optional[QObject] = None,
        *,
        stream_factory: Optional[Callable[[OutputEndpointSpec], Any]] = None,
    ) -> None:
        super().__init__(parent)
        self._dir = audition_dir
        self._stream_factory = stream_factory
        self._catalog: Dict[str, Any] = {"engines": [], "voices": [], "sentences": DEFAULT_SENTENCES, "samples": {}}
        self._lock = threading.Lock()
        self._stop_event = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._playing = False
        self._active_label = ""
        self._volume = 1.0
        self._clarity_enabled = True
        self._endpoint_summary = self._probe_endpoint_summary()
        self.reload_catalog()

    @staticmethod
    def _probe_endpoint_summary() -> str:
        try:
            ep = resolve_wasapi_output(24000)
            return f"{ep.hostapi_name}: {ep.device_name} · {ep.sample_rate} Hz · {ep.channels} ch"
        except Exception as exc:
            return f"Default output ({exc})"

    @property
    def is_playing(self) -> bool:
        with self._lock:
            return self._playing

    @property
    def active_label(self) -> str:
        with self._lock:
            return self._active_label

    @property
    def volume(self) -> float:
        return self._volume

    def set_volume(self, value: float) -> None:
        self._volume = float(min(1.0, max(0.05, value)))

    @property
    def clarity_enabled(self) -> bool:
        return self._clarity_enabled

    def set_clarity_enabled(self, enabled: bool) -> None:
        self._clarity_enabled = bool(enabled)

    @property
    def endpoint_summary(self) -> str:
        return self._endpoint_summary

    @property
    def catalog(self) -> Dict[str, Any]:
        return self._catalog

    def reload_catalog(self) -> None:
        """Load data/voice_audition/catalog.json if present without auto-playing."""
        self._endpoint_summary = self._probe_endpoint_summary()
        cat_path = self._dir / "catalog.json"
        if cat_path.exists():
            try:
                data = json.loads(cat_path.read_text(encoding="utf-8"))
                if isinstance(data, dict) and isinstance(data.get("voices"), list):
                    self._catalog = data
                    self.catalogChanged.emit()
                    return
            except Exception as exc:
                self.playbackError.emit(f"Failed to read audition catalog: {exc}")
        self._catalog = {"engines": [], "voices": [], "sentences": DEFAULT_SENTENCES, "samples": {}}
        self.catalogChanged.emit()

    def resolve_sample_path(self, engine_id: str, voice_id: str, sentence_id: str) -> Optional[Path]:
        """Resolve a safe local WAV inside audition_dir without path traversal."""
        rel = Path(engine_id) / voice_id / f"{sentence_id}.wav"
        candidate = (self._dir / rel).resolve()
        try:
            candidate.relative_to(self._dir.resolve())
        except ValueError:
            return None
        return candidate if candidate.is_file() else None

    def play_sample(self, engine_id: str, voice_id: str, sentence_id: str) -> bool:
        """Play one local benchmark WAV cleanly through WASAPI."""
        path = self.resolve_sample_path(engine_id, voice_id, sentence_id)
        if path is None:
            self.playbackError.emit(f"Sample not found: {engine_id}/{voice_id}/{sentence_id}.wav")
            return False
        mode = "Clarity" if self._clarity_enabled else "Raw"
        return self._start_playlist([(path, f"{voice_id} ({engine_id}) [{mode}] — {sentence_id}")])

    def play_all_sentences(self, engine_id: str, voice_id: str) -> bool:
        """Play all 8 Section 5 test sentences sequentially for one candidate voice."""
        items: List[tuple[Path, str]] = []
        mode = "Clarity" if self._clarity_enabled else "Raw"
        for sent in self._catalog.get("sentences", DEFAULT_SENTENCES):
            sid = str(sent["id"])
            path = self.resolve_sample_path(engine_id, voice_id, sid)
            if path is not None:
                items.append((path, f"{voice_id} ({engine_id}) [{mode}] — {sid}"))
        if not items:
            self.playbackError.emit(f"No audition WAVs found for {voice_id} ({engine_id})")
            return False
        return self._start_playlist(items)

    def stop(self) -> None:
        """Cancel any active playback immediately and wait briefly for stream release."""
        self._stop_event.set()
        t: Optional[threading.Thread]
        with self._lock:
            t = self._thread
        if t is not None and t.is_alive() and t is not threading.current_thread():
            t.join(timeout=1.5)
        with self._lock:
            self._playing = False
            self._active_label = ""
        self.amplitudeChanged.emit(0.0)
        self.playbackChanged.emit(False, "")

    def _start_playlist(self, items: List[tuple[Path, str]]) -> bool:
        self.stop()
        self._stop_event.clear()
        self._endpoint_summary = self._probe_endpoint_summary()
        first_label = items[0][1]
        with self._lock:
            self._playing = True
            self._active_label = first_label
        self.playbackChanged.emit(True, first_label)
        t = threading.Thread(
            target=self._run_playlist,
            args=(items, self._clarity_enabled),
            name="noryx-tts-audition",
            daemon=True,
        )
        with self._lock:
            self._thread = t
        t.start()
        return True

    def _open_stream(self, ep: OutputEndpointSpec) -> Any:
        if self._stream_factory is not None:
            return self._stream_factory(ep)
        return sd.OutputStream(
            device=ep.device_index,
            samplerate=ep.sample_rate,
            channels=ep.channels,
            dtype="float32",
            blocksize=1024,
        )

    def _prepare_playback_frames(
        self,
        loaded: LoadedWav,
        ep: OutputEndpointSpec,
        clarity: bool,
    ) -> np.ndarray:
        """Apply optional Clarity EQ + -1 dBTP normalization, exact 2x WASAPI resample, and stereo formatting."""
        mono = loaded.samples
        if clarity:
            mono = apply_clarity_chain(mono, loaded.sample_rate)
        mono_ep = resample_for_wasapi(mono, loaded.sample_rate, ep.sample_rate)
        scaled = np.clip(mono_ep * self._volume, -1.0, 1.0).astype(np.float32, copy=False)
        if ep.channels == 2:
            return np.column_stack((scaled, scaled)).astype(np.float32, copy=False)
        return scaled.reshape(-1, 1)

    def _run_playlist(self, items: List[tuple[Path, str]], clarity: bool) -> None:
        try:
            ep = resolve_wasapi_output(24000) if self._stream_factory is None else OutputEndpointSpec(
                device_index=None,
                device_name="Test Output",
                hostapi_name="WASAPI",
                sample_rate=48000,
                channels=2,
            )
            self._endpoint_summary = f"{ep.hostapi_name}: {ep.device_name} · {ep.sample_rate} Hz · {ep.channels} ch"
            for idx, (wav_path, label) in enumerate(items):
                if self._stop_event.is_set():
                    break
                with self._lock:
                    self._active_label = label
                self.playbackChanged.emit(True, label)

                loaded = load_pcm_wav(wav_path)
                frames = self._prepare_playback_frames(loaded, ep, clarity)
                block = 2048 if ep.sample_rate >= 44100 else 1024
                stream = self._open_stream(ep)
                try:
                    stream.start()
                    pos = 0
                    total = frames.shape[0]
                    while pos < total and not self._stop_event.is_set():
                        chunk = frames[pos : pos + block]
                        pos += chunk.shape[0]
                        rms = float(np.sqrt(np.mean(np.square(chunk)))) if chunk.size else 0.0
                        level = float(min(1.0, max(0.0, rms * 3.4)))
                        self.amplitudeChanged.emit(level)
                        stream.write(chunk)
                finally:
                    try:
                        stream.stop()
                    except Exception:
                        pass
                    try:
                        stream.close()
                    except Exception:
                        pass

                if self._stop_event.is_set():
                    break
                if idx + 1 < len(items):
                    self.amplitudeChanged.emit(0.0)
                    for _ in range(7):
                        if self._stop_event.is_set():
                            break
                        time.sleep(0.05)
        except Exception as exc:
            self.playbackError.emit(f"Audition playback failed: {exc}")
        finally:
            with self._lock:
                self._playing = False
                self._active_label = ""
            self.amplitudeChanged.emit(0.0)
            self.playbackChanged.emit(False, "")
            self.auditionFinished.emit()
