"""Honest component readiness & phase-status matrix for NORYX."""

from __future__ import annotations

from dataclasses import dataclass
from typing import List


@dataclass(frozen=True)
class ComponentStatus:
    name: str
    ready: bool
    phase: str
    detail: str


def collect_phase1_health(hud_visible: bool) -> List[ComponentStatus]:
    """Return Phase 1 readiness (retained for unit test compatibility)."""
    return collect_runtime_health(
        hud_visible=hud_visible,
        mic_active=False,
        mic_detail="Not implemented yet",
        hotkey_registered=False,
        hotkey_detail="Not implemented yet",
    )


def collect_runtime_health(
    *,
    hud_visible: bool,
    mic_active: bool = False,
    mic_detail: str = "Stopped",
    hotkey_registered: bool = False,
    hotkey_detail: str = "Not registered",
    wake_active: bool = False,
    wake_detail: str = "Not implemented yet",
    speaker_active: bool = False,
    speaker_detail: str = "Not enrolled / Phase 4",
    asr_active: bool = False,
    asr_detail: str = "Not loaded / Phase 5",
    llm_active: bool = False,
    llm_detail: str = "Unloaded / Phase 6",
    tts_active: bool = False,
    tts_detail: str = "Not loaded / Phase 7",
    tts_label: str = "Male TTS (Kokoro-82M)",
    app_control_active: bool = False,
    app_control_detail: str = "App launch & UIA Phase 8",
    local_ai_active: bool = False,
    local_ai_detail: str = "Not implemented yet",
    firewall_enforced: bool = False,
    firewall_detail: str = "Not enforced (design-only local policy)",
) -> List[ComponentStatus]:
    """Return real module readiness without fabricating unimplemented phases."""
    return [
        ComponentStatus("Desktop Shell (PySide6)", True, "Phase 1", "Active"),
        ComponentStatus(
            "Holographic HUD Renderer",
            True,
            "Phase 1",
            "Active (28 FPS target)" if hud_visible else "Suspended (HUD hidden)",
        ),
        ComponentStatus("State Machine & Event Bus", True, "Phase 1", "Active"),
        ComponentStatus("Resource Metrics (psutil)", True, "Phase 1", "Active"),
        ComponentStatus("Microphone Capture (WASAPI)", mic_active, "Phase 2", mic_detail),
        ComponentStatus("Global Hotkey (Ctrl+Alt+M)", hotkey_registered, "Phase 2", hotkey_detail),
        ComponentStatus("Wake-Word Detector (KWS)", wake_active, "Phase 3", wake_detail),
        ComponentStatus("Owner Voice Verification", speaker_active, "Phase 4", speaker_detail),
        ComponentStatus("Local ASR (Whisper base.en)", asr_active, "Phase 5", asr_detail),
        ComponentStatus("Optional LLM (Qwen3-0.6B)", llm_active, "Phase 6", llm_detail),
        ComponentStatus(tts_label, tts_active, "Phase 7", tts_detail),
        ComponentStatus("Windows Action Execution", app_control_active, "Phase 8", app_control_detail),
        ComponentStatus("Local AI Loopback Upload", local_ai_active, "Phase 9", local_ai_detail),
        ComponentStatus("Firewall Isolation Rule", firewall_enforced, "Phase 10", firewall_detail),
    ]
