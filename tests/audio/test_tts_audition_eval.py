"""Offline unit & catalog integrity tests for Phase 7 TTS voice audition and clarity audio chain."""

from __future__ import annotations

import json
import math
from pathlib import Path
import time
import wave

import numpy as np
from PySide6.QtCore import Qt

from app.audio.tts_audition import AuditionPlayer, DEFAULT_SENTENCES, load_pcm_wav, resolve_wasapi_output
from app.audio.voice_dsp import (
    apply_clarity_chain,
    measure_active_speech_rms_dbfs,
    measure_true_peak_4x,
    resample_for_wasapi,
)
from app.core.configuration import ConfigManager
from app.core.event_bus import EventBus
from app.core.state_machine import AssistantState, StateMachine
from app.core.task_manager import TaskManager
from app.diagnostics.logging import DiagnosticLogger
from app.diagnostics.metrics import MetricsCollector
from app.ui.app_controller import NoryxController


class _SilentMockStream:
    """In-memory stereo/WASAPI stream stub so pytest never emits audio to speakers."""

    def __init__(self, ep, sink: list[tuple[int, int, np.ndarray]]) -> None:
        self.ep = ep
        self._sink = sink
        self.started = False
        self.stopped = False
        self.closed = False

    def start(self) -> None:
        self.started = True

    def write(self, frames: np.ndarray) -> None:
        self._sink.append((self.ep.sample_rate, self.ep.channels, frames.copy()))
        time.sleep(0.01)

    def stop(self) -> None:
        self.stopped = True

    def close(self) -> None:
        self.closed = True


def _write_test_wav(path: Path, freq: float = 220.0, duration_s: float = 0.25, sr: int = 24000, amp: float = 0.35) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    t = np.arange(int(sr * duration_s), dtype=np.float32) / float(sr)
    pcm = np.round(amp * np.sin(2.0 * math.pi * freq * t) * 32767.0).astype("<i2")
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sr)
        wf.writeframes(pcm.tobytes())


def test_audition_player_outputs_wasapi_stereo_48khz_and_tracks_amplitude(tmp_path: Path) -> None:
    wav_path = tmp_path / "engine_a" / "voice_1" / "s01.wav"
    _write_test_wav(wav_path, sr=24000)
    captured: list[tuple[int, int, np.ndarray]] = []
    amps: list[float] = []
    done = []

    player = AuditionPlayer(
        tmp_path,
        stream_factory=lambda ep: _SilentMockStream(ep, captured),
    )
    player.amplitudeChanged.connect(amps.append, Qt.ConnectionType.DirectConnection)
    player.auditionFinished.connect(lambda: done.append(True), Qt.ConnectionType.DirectConnection)

    assert player.volume == 1.0
    assert player.clarity_enabled is True
    assert player.play_sample("engine_a", "voice_1", "s01") is True
    deadline = time.monotonic() + 3.0
    while (player.is_playing or not done) and time.monotonic() < deadline:
        time.sleep(0.02)
    assert player.is_playing is False
    assert done == [True]
    assert captured
    assert all(sr == 48000 and ch == 2 and frames.ndim == 2 and frames.shape[1] == 2 for sr, ch, frames in captured)
    assert any(a > 0.1 for a in amps)
    assert amps[-1] == 0.0


def test_wasapi_endpoint_discovery_on_windows() -> None:
    ep = resolve_wasapi_output(24000)
    assert "WASAPI" in ep.hostapi_name or ep.device_index is None
    assert ep.sample_rate in {24000, 44100, 48000}
    assert ep.channels in {1, 2}


def test_clarity_chain_reduces_sub150hz_boosts_presence_and_enforces_true_peak() -> None:
    sr = 24000
    t = np.arange(int(sr * 1.2), dtype=np.float32) / float(sr)
    # Mix muddy 90 Hz fundamental + 300 Hz vowel + quiet 2.9 kHz consonant cue + DC bias
    raw = (0.03 + 0.14 * np.sin(2 * math.pi * 90 * t) + 0.08 * np.sin(2 * math.pi * 300 * t) + 0.02 * np.sin(2 * math.pi * 2900 * t)).astype(np.float32)
    clr = apply_clarity_chain(raw, sr)

    assert abs(float(np.mean(clr))) < 0.002
    tp = measure_true_peak_4x(clr)
    assert 20.0 * math.log10(tp) <= -0.95
    act_db = measure_active_speech_rms_dbfs(clr, sr)
    assert -17.0 <= act_db <= -14.5

    # Compare normalized spectral fraction <150 Hz vs 2-4 kHz
    def frac(arr, lo, hi):
        sp = np.abs(np.fft.rfft(arr)) ** 2
        fr = np.fft.rfftfreq(len(arr), 1.0 / sr)
        return float(np.sum(sp[(fr >= lo) & (fr < hi)])) / (float(np.sum(sp)) + 1e-12)

    assert frac(clr, 0, 150) < frac(raw, 0, 150) * 0.65
    assert frac(clr, 2000, 4000) > frac(raw, 2000, 4000) * 1.8

    # Verify exact 2x windowed-sinc upsampling to 48 kHz doubles length cleanly without NaNs
    up = resample_for_wasapi(clr, 24000, 48000)
    assert up.size == clr.size * 2
    assert np.all(np.isfinite(up))


def test_audition_player_blocks_path_traversal(tmp_path: Path) -> None:
    outside = tmp_path.parent / "secret.wav"
    _write_test_wav(outside)
    player = AuditionPlayer(tmp_path, stream_factory=lambda ep: _SilentMockStream(ep, []))
    assert player.resolve_sample_path("..", "secret", "s01") is None
    assert player.play_sample("..", "secret", "s01") is False


def test_audition_player_cancels_cleanly_on_stop(tmp_path: Path) -> None:
    for s in DEFAULT_SENTENCES[:3]:
        _write_test_wav(tmp_path / "eng" / "v" / f"{s['id']}.wav", duration_s=0.4, sr=24000)
    written: list[tuple[int, int, np.ndarray]] = []
    player = AuditionPlayer(tmp_path, stream_factory=lambda ep: _SilentMockStream(ep, written))
    assert player.play_all_sentences("eng", "v") is True
    time.sleep(0.05)
    player.stop()
    assert player.is_playing is False


def test_controller_preserves_microphone_off_and_toggles_clarity(tmp_path: Path) -> None:
    root = Path(r"E:\j2.0\NORYX")
    cfg = ConfigManager(project_root=root)
    sm = StateMachine()
    sm.transition(AssistantState.MICROPHONE_OFF, "Mic muted")
    bus = EventBus()
    logger = DiagnosticLogger(tmp_path / "diag.jsonl")
    tm = TaskManager()
    metrics = MetricsCollector()

    wav_path = tmp_path / "pocket_rust_int8" / "george" / "s01.wav"
    _write_test_wav(wav_path, sr=24000, duration_s=0.08)
    player = AuditionPlayer(tmp_path, stream_factory=lambda ep: _SilentMockStream(ep, []))
    ctrl = NoryxController(cfg, sm, bus, tm, metrics, logger, audition_player=player)
    try:
        assert ctrl.auditionClarityEnabled is True
        ctrl.setAuditionClarityEnabled(False)
        assert ctrl.auditionClarityEnabled is False
        ctrl.playAuditionSample("pocket_rust_int8", "george", "s01")
        assert sm.current_state == AssistantState.MICROPHONE_OFF
        ctrl.stopAudition()
        assert sm.current_state == AssistantState.MICROPHONE_OFF
    finally:
        ctrl.shutdown()


def test_generated_voice_audition_catalog_integrity() -> None:
    cat_path = Path(r"E:\j2.0\NORYX\data\voice_audition\catalog.json")
    if not cat_path.exists():
        return
    data = json.loads(cat_path.read_text(encoding="utf-8"))
    voices = data.get("voices", [])
    sentences = data.get("sentences", [])
    assert len(sentences) == 8
    assert len(voices) == 14
    # Verify prioritized candidates appear first cleanly
    top_ids = [(v["engine_id"], v["voice_id"]) for v in voices[:7]]
    assert ("pocket_rust_int8", "george") in top_ids
    assert ("pocket_rust_int8", "paul") in top_ids
    assert ("pocket_rust_int8", "michael") in top_ids
    assert ("kokoro_fp16", "bm_george") in top_ids

    for v in voices:
        eng = v["engine_id"]
        vid = v["voice_id"]
        assert v["clear_true_peak_dbtp"] <= -0.95
        for s in sentences:
            wav_path = cat_path.parent / eng / vid / f"{s['id']}.wav"
            assert wav_path.is_file(), f"Missing audition WAV: {wav_path}"
            loaded = load_pcm_wav(wav_path)
            assert loaded.sample_rate == 24000
            assert loaded.duration_s > 0.35
            assert float(np.max(np.abs(loaded.samples))) < 1.0
