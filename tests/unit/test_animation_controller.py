"""Unit tests for state-driven holographic animation controller and geometry."""

from __future__ import annotations

from app.core.state_machine import AssistantState, SubActivity
from app.ui.animation_controller import AnimationController
from app.ui.holo_entity import build_reference_hologram


def test_reference_hologram_is_deterministic_and_dense() -> None:
    d1 = build_reference_hologram()
    d2 = build_reference_hologram()
    assert len(d1.positions) >= 5500
    assert len(d1.line_starts) >= 800
    assert (d1.positions == d2.positions).all()


def test_animation_controller_distinguishes_real_states() -> None:
    ctrl = AnimationController()
    ctrl.set_state(AssistantState.IDLE)
    for _ in range(30):
        idle_p = ctrl.step(0.035)

    ctrl.set_state(AssistantState.MICROPHONE_OFF)
    for _ in range(30):
        muted_p = ctrl.step(0.035)
    assert muted_p.muted_dim > 0.7
    assert muted_p.core_glow < idle_p.core_glow

    ctrl.set_state(AssistantState.VERIFYING_OWNER)
    for _ in range(30):
        ver_p = ctrl.step(0.035)
    assert ver_p.scan_intensity > 0.8

    ctrl.set_state(AssistantState.RECOGNISING_SPEECH)
    for _ in range(30):
        asr_p = ctrl.step(0.035)
    assert asr_p.inward_flow > 0.8

    ctrl.set_state(AssistantState.EXECUTING, SubActivity.FILE_SEARCH)
    for _ in range(30):
        fs_p = ctrl.step(0.035)
    assert fs_p.ring_sequence > 0.8

    ctrl.set_state(AssistantState.SPEAKING)
    ctrl.set_tts_amplitude(0.0)
    for _ in range(30):
        quiet_spk = ctrl.step(0.035)
    ctrl.set_tts_amplitude(0.95)
    for _ in range(30):
        loud_spk = ctrl.step(0.035)
    assert loud_spk.core_glow > quiet_spk.core_glow + 0.35
