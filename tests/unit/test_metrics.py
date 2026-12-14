"""Unit tests for real psutil process metrics and Phase 1 health status."""

from __future__ import annotations

from app.diagnostics.health import collect_phase1_health
from app.diagnostics.metrics import MetricsCollector


def test_metrics_collector_measures_real_process_memory() -> None:
    mc = MetricsCollector(safety_reserve_mb=3072)
    mc.set_hud_rendering_active(True)
    mc.record_hud_frame()
    snap = mc.snapshot()

    assert snap.process_working_set_mb > 5.0
    assert snap.system_total_gb > 8.0
    assert snap.system_available_gb > 0.1
    assert snap.hud_rendering_active is True

    mc.set_hud_rendering_active(False)
    snap2 = mc.snapshot()
    assert snap2.hud_rendering_active is False
    assert snap2.hud_fps == 0.0


def test_phase1_health_does_not_claim_unimplemented_phases() -> None:
    items = {i.name: i for i in collect_phase1_health(hud_visible=True)}
    assert items["Desktop Shell (PySide6)"].ready is True
    assert items["Microphone Capture (WASAPI)"].ready is False
    assert items["Wake-Word Detector (KWS)"].ready is False
    assert items["Owner Voice Verification"].ready is False
    assert items["Local ASR (Whisper base.en)"].ready is False
    assert items["Male TTS (Kokoro-82M)"].ready is False
