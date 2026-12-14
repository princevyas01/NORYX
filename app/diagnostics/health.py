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
    """Return real Phase 1 module readiness without fabricating future phases."""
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
        ComponentStatus("Microphone Capture (WASAPI)", False, "Phase 2", "Not implemented yet"),
        ComponentStatus("Wake-Word Detector (KWS)", False, "Phase 3", "Not implemented yet"),
        ComponentStatus("Owner Voice Verification", False, "Phase 4", "Not enrolled / Phase 4"),
        ComponentStatus("Streaming ASR (Zipformer)", False, "Phase 5", "Not loaded / Phase 5"),
        ComponentStatus("Optional LLM (Qwen3-0.6B)", False, "Phase 6", "Unloaded / Phase 6"),
        ComponentStatus("Male TTS (Kokoro-82M)", False, "Phase 7", "Not loaded / Phase 7"),
        ComponentStatus("Windows Action Execution", False, "Phase 8", "Read-only registry scan"),
        ComponentStatus("Local AI Loopback Upload", False, "Phase 9", "Not implemented yet"),
        ComponentStatus("Firewall Isolation Rule", False, "Phase 10", "Not enforced (design-only local policy)"),
    ]
