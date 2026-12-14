"""Central state-driven animation parameter controller for NORYX."""

from __future__ import annotations

from dataclasses import dataclass, replace
import math

from app.core.state_machine import AssistantState, SubActivity


@dataclass
class HoloVisualParams:
    """Interpolated visual parameters consumed each frame by HoloEntityItem."""

    core_glow: float = 0.85
    shell_brightness: float = 0.82
    rotation_speed: float = 0.09
    orbital_speed_mult: float = 1.0
    filament_energy: float = 0.65
    radial_wave: float = 0.0
    inward_flow: float = 0.0
    outward_pulse: float = 0.0
    scan_intensity: float = 0.0
    ring_sequence: float = 0.0
    transfer_stream: float = 0.0
    warning_mix: float = 0.0
    muted_dim: float = 0.0
    ring_alignment: float = 0.0
    breath_phase: float = 0.0
    scan_phase: float = 0.0
    pulse_phase: float = 0.0
    audio_energy: float = 0.0
    tts_amplitude: float = 0.0


class AnimationController:
    """Smoothly maps real FSM states and measured audio signals to HoloVisualParams."""

    def __init__(self) -> None:
        self._state = AssistantState.IDLE
        self._sub_activity = SubActivity.NONE
        self._audio_energy = 0.0
        self._tts_amplitude = 0.0
        self._current = HoloVisualParams()
        self._time = 0.0

    def set_state(self, state: AssistantState, sub_activity: SubActivity = SubActivity.NONE) -> None:
        self._state = state
        self._sub_activity = sub_activity

    def set_audio_energy(self, level: float) -> None:
        self._audio_energy = max(0.0, min(1.0, float(level)))

    def set_tts_amplitude(self, level: float) -> None:
        self._tts_amplitude = max(0.0, min(1.0, float(level)))

    def snapshot_params(self) -> HoloVisualParams:
        return replace(self._current)

    def step(self, dt: float) -> HoloVisualParams:
        """Advance animation state smoothly by `dt` seconds."""
        dt = max(0.001, min(0.1, float(dt)))
        self._time += dt

        # Smooth measured signals
        self._current.audio_energy += (self._audio_energy - self._current.audio_energy) * min(1.0, dt * 14.0)
        self._current.tts_amplitude += (self._tts_amplitude - self._current.tts_amplitude) * min(1.0, dt * 18.0)

        target = self._target_for_state(
            self._state,
            self._sub_activity,
            self._current.audio_energy,
            self._current.tts_amplitude,
        )

        # Smooth exponential transition so states morph fluidly without lag
        blend = min(1.0, dt * 10.0)
        c = self._current
        c.core_glow += (target.core_glow - c.core_glow) * blend
        c.shell_brightness += (target.shell_brightness - c.shell_brightness) * blend
        c.rotation_speed += (target.rotation_speed - c.rotation_speed) * blend
        c.orbital_speed_mult += (target.orbital_speed_mult - c.orbital_speed_mult) * blend
        c.filament_energy += (target.filament_energy - c.filament_energy) * blend
        c.radial_wave += (target.radial_wave - c.radial_wave) * blend
        c.inward_flow += (target.inward_flow - c.inward_flow) * blend
        c.outward_pulse += (target.outward_pulse - c.outward_pulse) * blend
        c.scan_intensity += (target.scan_intensity - c.scan_intensity) * blend
        c.ring_sequence += (target.ring_sequence - c.ring_sequence) * blend
        c.transfer_stream += (target.transfer_stream - c.transfer_stream) * blend
        c.warning_mix += (target.warning_mix - c.warning_mix) * blend
        c.muted_dim += (target.muted_dim - c.muted_dim) * blend
        c.ring_alignment += (target.ring_alignment - c.ring_alignment) * blend

        c.breath_phase = (self._time * 1.45) % (2.0 * math.pi)
        c.scan_phase = (self._time * 1.95) % 2.0
        c.pulse_phase = (self._time * 2.35) % 1.0
        return replace(c)

    @staticmethod
    def _target_for_state(
        state: AssistantState,
        sub: SubActivity,
        audio_energy: float,
        tts_amp: float,
    ) -> HoloVisualParams:
        if state == AssistantState.IDLE:
            return HoloVisualParams(
                core_glow=0.88,
                shell_brightness=0.86,
                rotation_speed=0.095,
                orbital_speed_mult=1.18,
                filament_energy=0.68,
            )
        if state in {AssistantState.LISTENING, AssistantState.CAPTURING_COMMAND}:
            return HoloVisualParams(
                core_glow=0.98 + 0.48 * audio_energy,
                shell_brightness=0.92 + 0.22 * audio_energy,
                rotation_speed=0.14 + 0.12 * audio_energy,
                orbital_speed_mult=1.45 + 0.95 * audio_energy,
                filament_energy=0.84 + 0.44 * audio_energy,
                radial_wave=0.28 + 0.85 * audio_energy,
            )
        if state == AssistantState.WAKE_DETECTED:
            return HoloVisualParams(
                core_glow=1.42,
                shell_brightness=1.16,
                rotation_speed=0.24,
                orbital_speed_mult=2.55,
                filament_energy=1.22,
                scan_intensity=0.95,
                ring_alignment=0.92,
            )
        if state == AssistantState.VERIFYING_OWNER:
            return HoloVisualParams(
                core_glow=1.12,
                shell_brightness=0.92,
                rotation_speed=0.12,
                orbital_speed_mult=1.4,
                filament_energy=0.88,
                scan_intensity=1.0,
                ring_alignment=0.45,
            )
        if state == AssistantState.RECOGNISING_SPEECH:
            return HoloVisualParams(
                core_glow=1.18,
                shell_brightness=0.88,
                rotation_speed=0.14,
                orbital_speed_mult=1.6,
                filament_energy=1.02,
                inward_flow=1.0,
            )
        if state == AssistantState.INTERPRETING_COMMAND:
            return HoloVisualParams(
                core_glow=1.22,
                shell_brightness=0.94,
                rotation_speed=0.16,
                orbital_speed_mult=1.85,
                filament_energy=1.12,
                inward_flow=0.45,
                ring_sequence=0.55,
            )
        if state == AssistantState.WAITING_FOR_CONFIRMATION:
            return HoloVisualParams(
                core_glow=1.05,
                shell_brightness=0.92,
                rotation_speed=0.09,
                orbital_speed_mult=1.15,
                filament_energy=0.82,
                ring_sequence=0.35,
            )
        if state == AssistantState.EXECUTING:
            if sub == SubActivity.FILE_SEARCH:
                return HoloVisualParams(
                    core_glow=1.15,
                    shell_brightness=0.96,
                    rotation_speed=0.17,
                    orbital_speed_mult=1.9,
                    filament_energy=1.0,
                    ring_sequence=1.0,
                )
            if sub == SubActivity.LOCAL_UPLOAD:
                return HoloVisualParams(
                    core_glow=1.20,
                    shell_brightness=0.95,
                    rotation_speed=0.15,
                    orbital_speed_mult=1.7,
                    filament_energy=1.05,
                    transfer_stream=1.0,
                )
            if sub == SubActivity.TASK_COMPLETED:
                return HoloVisualParams(
                    core_glow=1.26,
                    shell_brightness=1.08,
                    rotation_speed=0.10,
                    orbital_speed_mult=1.15,
                    filament_energy=0.95,
                    outward_pulse=0.65,
                )
            return HoloVisualParams(
                core_glow=1.25,
                shell_brightness=1.02,
                rotation_speed=0.16,
                orbital_speed_mult=1.8,
                filament_energy=1.08,
                outward_pulse=1.0,
            )
        if state == AssistantState.SPEAKING:
            return HoloVisualParams(
                core_glow=0.96 + 0.62 * tts_amp,
                shell_brightness=0.90 + 0.30 * tts_amp,
                rotation_speed=0.12 + 0.09 * tts_amp,
                orbital_speed_mult=1.35 + 0.80 * tts_amp,
                filament_energy=0.76 + 0.62 * tts_amp,
                outward_pulse=0.25 + 0.78 * tts_amp,
            )
        if state == AssistantState.PAUSED:
            return HoloVisualParams(
                core_glow=0.52,
                shell_brightness=0.48,
                rotation_speed=0.03,
                orbital_speed_mult=0.38,
                filament_energy=0.35,
                muted_dim=0.45,
            )
        if state == AssistantState.MICROPHONE_OFF:
            return HoloVisualParams(
                core_glow=0.38,
                shell_brightness=0.32,
                rotation_speed=0.018,
                orbital_speed_mult=0.20,
                filament_energy=0.24,
                muted_dim=0.85,
            )
        # ERROR
        return HoloVisualParams(
            core_glow=0.58,
            shell_brightness=0.55,
            rotation_speed=0.025,
            orbital_speed_mult=0.25,
            filament_energy=0.42,
            warning_mix=0.85,
        )
