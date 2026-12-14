"""QML-facing application controller bridging Core, Audio, Diagnostics, and UI."""

from __future__ import annotations

from dataclasses import asdict
from datetime import datetime
from pathlib import Path
import threading
from typing import Any, Dict, List, Optional

import numpy as np
from PySide6.QtCore import Property, QObject, QTimer, Signal, Slot

from app.audio.capture import SharedAudioCapture
from app.audio.device_manager import AudioDeviceInfo, AudioDeviceManager, read_windows_mic_privacy_status
from app.audio.hotkey import GlobalHotkeyManager
from app.audio.speaker_verification import ENROLLMENT_PROMPTS, SpeakerVerifier, VerificationResult
from app.audio.speech_recognition import SpeechRecognizer, TranscriptResult
from app.audio.vad import CapturedUtterance, CommandCaptureSession, SileroVadEngine
from app.audio.wake_word import WakeWordDetector, _set_below_normal_priority
from app.core.configuration import ConfigManager
from app.core.event_bus import EventBus
from app.core.state_machine import AssistantState, StateMachine, SubActivity
from app.core.task_manager import TaskManager
from app.diagnostics.health import collect_runtime_health
from app.diagnostics.logging import DiagnosticLogger
from app.diagnostics.metrics import MetricsCollector
from app.ui.holo_entity import HoloEntityItem


class NoryxController(QObject):
    """Exposes real application state, audio pipeline, metrics, and controls to QML."""

    stateInfoChanged = Signal()
    metricsChanged = Signal()
    hudVisibilityChanged = Signal()
    applicationsChanged = Signal()
    logsChanged = Signal()
    audioInfoChanged = Signal()
    audioLevelChanged = Signal()
    wakeInfoChanged = Signal()
    speakerInfoChanged = Signal()
    asrInfoChanged = Signal()
    _commandCapturedSignal = Signal(object)
    _enrollmentSampleSignal = Signal(object)
    _verifyOnlyDoneSignal = Signal(object)
    _pipelineStageSignal = Signal(object, object)
    controlCenterRequested = Signal()
    shutdownRequested = Signal()

    def __init__(
        self,
        config: ConfigManager,
        state_machine: StateMachine,
        event_bus: EventBus,
        task_manager: TaskManager,
        metrics: MetricsCollector,
        logger: DiagnosticLogger,
        device_manager: Optional[AudioDeviceManager] = None,
        audio_capture: Optional[SharedAudioCapture] = None,
        wake_detector: Optional[WakeWordDetector] = None,
        vad_engine: Optional[SileroVadEngine] = None,
        speaker_verifier: Optional[SpeakerVerifier] = None,
        speech_recognizer: Optional[SpeechRecognizer] = None,
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self._config = config
        self._sm = state_machine
        self._bus = event_bus
        self._tasks = task_manager
        self._metrics = metrics
        self._logger = logger
        self._device_manager = device_manager
        self._capture = audio_capture
        self._wake = wake_detector
        self._vad = vad_engine
        self._verifier = speaker_verifier
        self._asr = speech_recognizer
        self._hotkey: Optional[GlobalHotkeyManager] = None

        self._holo_item: HoloEntityItem | None = None
        self._hud_visible = True
        self._preview_signal_level = 0.65

        # Live measured audio state
        self._audio_devices: List[AudioDeviceInfo] = []
        self._mic_capturing = False
        self._active_device_name = "Not started"
        self._active_device_index = -1
        self._active_native_rate = 0
        self._mic_energy = 0.0
        self._mic_rms = 0.0
        self._mic_dbfs = -60.0
        self._last_audio_error = ""
        self._windows_mic_privacy = read_windows_mic_privacy_status()
        self._hotkey_registered = False
        self._hotkey_status = "Pending registration"

        # Live Phase 3 wake-word state
        self._wake_count = 0
        self._last_wake_keyword = ""
        self._last_wake_time = "None yet"
        self._wake_decode_ms = 0.0
        self._wake_event_latency_ms = 0.0
        self._wake_status_text = "Unloaded"
        self._wake_model_error = ""
        self._wake_hold_timer = QTimer(self)
        self._wake_hold_timer.setSingleShot(True)
        self._wake_hold_timer.timeout.connect(self._complete_wake_hold)

        # Live Phase 4 speaker verification & enrollment state
        self._owner_enrolled = False
        self._owner_profile_detail = "Not enrolled"
        self._enrollment_active = False
        self._enroll_capturing = False
        self._enroll_step = 0
        self._enroll_required = int(self._config.defaults.get("speaker", {}).get("required_samples", 8))
        self._enroll_status_msg = "Not started"
        self._last_verify_score = 0.0
        self._last_verify_status = "Not tested yet"
        self._last_verify_ms = 0.0
        self._verify_test_capturing = False

        # Live Phase 5 VAD & Whisper base.en ASR state
        self._active_capture_session: Optional[CommandCaptureSession] = None
        self._capture_watchdog = QTimer(self)
        self._capture_watchdog.setInterval(200)
        self._capture_watchdog.timeout.connect(self._poll_capture_watchdog)
        self._asr_hold_timer = QTimer(self)
        self._asr_hold_timer.setSingleShot(True)
        self._asr_hold_timer.timeout.connect(self._complete_asr_hold)
        self._speech_worker_thread: Optional[threading.Thread] = None
        self._last_transcript = ""
        self._last_raw_transcript = ""
        self._asr_status_text = "Unloaded (on-demand after owner verify)"
        self._asr_latency_ms = 0.0
        self._vad_capture_ms = 0.0

        self._snapshot = self._metrics.snapshot()
        self._sm.stateChanged.connect(self._on_state_changed)
        self._commandCapturedSignal.connect(self._on_command_captured)
        self._enrollmentSampleSignal.connect(self._on_enrollment_captured)
        self._verifyOnlyDoneSignal.connect(self._on_verify_test_captured)
        self._pipelineStageSignal.connect(self._on_pipeline_finished)

        if self._capture is not None:
            self._capture.energyUpdated.connect(self._on_audio_energy)
            self._capture.captureStateChanged.connect(self._on_capture_state_changed)
            self._capture.deviceError.connect(self._on_audio_error)

        if self._wake is not None:
            self._wake.wakeDetected.connect(self._on_wake_detected)
            self._wake.wakeStatusChanged.connect(self._on_wake_status_changed)
            self._wake.wakeError.connect(self._on_wake_error)

        if self._verifier is not None:
            self._verifier.profileChanged.connect(self._on_profile_changed)
            self._verifier.enrollmentUpdated.connect(self._on_enrollment_updated)
            self._verifier.verificationError.connect(self._on_verifier_error)
            if self._verifier._cfg.profile_path.is_file():
                self._verifier.start()

        if self._asr is not None:
            self._asr.asrStatusChanged.connect(self._on_asr_status_changed)
            self._asr.asrError.connect(self._on_asr_error)

        self._metrics_timer = QTimer(self)
        self._metrics_timer.setInterval(1000)
        self._metrics_timer.timeout.connect(self._refresh_metrics)
        self._metrics_timer.start()

        self._log("INFO", "Shell", "NORYX initialized (Phases 3-5 wake, speaker verification, and ASR ready)")

    def attach_holo_item(self, item: HoloEntityItem | None) -> None:
        self._holo_item = item
        if self._holo_item is not None:
            self._holo_item.bind_frame_callback(self._metrics.record_hud_frame)
            self._holo_item.applyState(
                self._sm.current_state.value,
                self._sm.sub_activity.value,
            )
            self._holo_item.renderingActive = self._hud_visible
            self._metrics.set_hud_rendering_active(self._hud_visible)

    def attach_hotkey(self, hotkey: GlobalHotkeyManager) -> None:
        self._hotkey = hotkey
        self._hotkey.triggered.connect(self.toggleMute)
        self._hotkey.registrationChanged.connect(self._on_hotkey_status)
        self._hotkey.register()

    def initialize_audio(self) -> None:
        """Enumerate WASAPI devices, open the shared capture stream, and start KWS."""
        self.refreshAudioDevices(refresh_portaudio=False)
        if self._capture is None:
            return
        if self._capture.start():
            self._sm.transition(AssistantState.IDLE, "WASAPI microphone capture active (standby)")
            self._log(
                "INFO",
                "Audio",
                f"Started 16 kHz mono pipeline from '{self._active_device_name}' ({self._active_native_rate} Hz native)",
            )
            if self._wake is not None:
                if self._wake.start(monitoring=True):
                    self._capture.set_pcm_sink(self._wake.enqueue_audio)
                    spk_note = (
                        "Owner voice profile enrolled (DPAPI)"
                        if self._owner_enrolled
                        else "Owner voice profile not enrolled — enroll in Voice tab"
                    )
                    self._log(
                        "INFO",
                        "Wake",
                        f"Loaded KWS INT8 model (1 CPU thread) for '{self.wakePhrase}' [{spk_note}]",
                    )
                else:
                    self._log("WARNING", "Wake", self._wake_model_error or "Wake-word detector failed to load")
        else:
            self._sm.transition(AssistantState.MICROPHONE_OFF, "Microphone unavailable on startup")

    def _log(self, level: str, component: str, message: str) -> None:
        rec = self._logger.log(level, component, message)
        self._bus.diagnosticLogAdded.emit(rec.level, rec.component, rec.message, rec.timestamp)
        self.logsChanged.emit()

    @Slot(bool, str)
    def _on_hotkey_status(self, ok: bool, detail: str) -> None:
        self._hotkey_registered = ok
        self._hotkey_status = detail
        self._log("INFO" if ok else "WARNING", "Hotkey", detail)
        self.audioInfoChanged.emit()

    @Slot(float, float, float)
    def _on_audio_energy(self, ui_level: float, raw_rms: float, dbfs: float) -> None:
        self._mic_energy = ui_level
        self._mic_rms = raw_rms
        self._mic_dbfs = dbfs
        self._bus.audioEnergyChanged.emit(ui_level)

        if self._holo_item is not None and not self._sm.is_preview_active:
            if self._sm.current_state in {AssistantState.LISTENING, AssistantState.CAPTURING_COMMAND}:
                self._holo_item.setAudioEnergy(ui_level)
        self.audioLevelChanged.emit()

    @Slot(bool, str, int, int)
    def _on_capture_state_changed(self, active: bool, device_name: str, native_sr: int, dev_idx: int) -> None:
        self._mic_capturing = active
        self._active_device_name = device_name
        self._active_native_rate = native_sr
        if dev_idx >= 0:
            self._active_device_index = dev_idx
        self._sync_wake_monitoring()
        self.audioInfoChanged.emit()

    @Slot(str)
    def _on_audio_error(self, reason: str) -> None:
        self._last_audio_error = reason
        self._log("ERROR", "Audio", reason)
        if self._sm.current_state != AssistantState.MICROPHONE_OFF:
            self._sm.transition(AssistantState.MICROPHONE_OFF, reason)
        self.audioInfoChanged.emit()

    def _sync_wake_monitoring(self) -> None:
        if self._wake is None or not self._wake.is_loaded:
            return
        should_monitor = (
            self._mic_capturing
            and not self._sm.is_preview_active
            and self._active_capture_session is None
            and not self._enroll_capturing
            and not self._verify_test_capturing
            and self._sm.current_state in {AssistantState.IDLE, AssistantState.LISTENING}
        )
        reason = ""
        if not should_monitor:
            if not self._mic_capturing or self._sm.current_state == AssistantState.MICROPHONE_OFF:
                reason = "Suspended (Microphone stopped)"
            elif self._sm.current_state == AssistantState.PAUSED:
                reason = "Suspended (Paused)"
            elif self._enroll_capturing or self._verify_test_capturing:
                reason = "Suspended (Voice recording)"
            elif self._sm.current_state == AssistantState.WAKE_DETECTED:
                reason = "Wake triggered"
            else:
                reason = f"Suspended ({self._sm.current_state.value})"
        self._wake.set_monitoring(should_monitor, reason=reason)
        if self._capture is not None and self._active_capture_session is None:
            self._capture.set_pcm_sink(self._wake.enqueue_audio if should_monitor else None)
        self.wakeInfoChanged.emit()

    @Slot(bool, str)
    def _on_wake_status_changed(self, _monitoring: bool, detail: str) -> None:
        self._wake_status_text = detail
        self.wakeInfoChanged.emit()

    @Slot(str)
    def _on_wake_error(self, reason: str) -> None:
        self._wake_model_error = reason
        self._wake_status_text = reason
        self._log("ERROR", "Wake", reason)
        self.wakeInfoChanged.emit()

    @Slot(bool, str)
    def _on_profile_changed(self, enrolled: bool, detail: str) -> None:
        self._owner_enrolled = enrolled
        self._owner_profile_detail = detail
        self.speakerInfoChanged.emit()
        self.hudVisibilityChanged.emit()

    @Slot(int, int, str)
    def _on_enrollment_updated(self, count: int, required: int, msg: str) -> None:
        self._enroll_step = count
        self._enroll_required = required
        self._enroll_status_msg = msg
        self.speakerInfoChanged.emit()

    @Slot(str)
    def _on_verifier_error(self, reason: str) -> None:
        self._log("ERROR", "Speaker", reason)
        self.speakerInfoChanged.emit()

    @Slot(bool, str)
    def _on_asr_status_changed(self, _loaded: bool, detail: str) -> None:
        self._asr_status_text = detail
        self.asrInfoChanged.emit()
        self.hudVisibilityChanged.emit()

    @Slot(str)
    def _on_asr_error(self, reason: str) -> None:
        self._log("ERROR", "ASR", reason)
        self._asr_status_text = reason
        self.asrInfoChanged.emit()

    def _poll_capture_watchdog(self) -> None:
        sess = self._active_capture_session
        if sess is not None:
            sess.poll_timeout()

    def _cancel_active_capture(self) -> None:
        self._capture_watchdog.stop()
        sess = self._active_capture_session
        self._active_capture_session = None
        self._enroll_capturing = False
        self._verify_test_capturing = False
        if sess is not None:
            sess.cancel()
        if self._capture is not None:
            self._capture.set_pcm_sink(None)

    def _start_vad_capture(self, pre_wake: np.ndarray, on_done: Any, *, initial_wait: float = 2.6, max_sec: float = 9.0) -> bool:
        if self._vad is None or self._capture is None or not self._mic_capturing:
            return False
        self._cancel_active_capture()
        sess = CommandCaptureSession(
            self._vad,
            pre_wake,
            on_complete=on_done,
            end_silence_seconds=float(self._config.defaults.get("asr", {}).get("end_silence_seconds", 0.85)),
            initial_wait_seconds=initial_wait,
            max_utterance_seconds=max_sec,
        )
        self._active_capture_session = sess
        self._capture.set_pcm_sink(sess.feed_audio)
        self._capture_watchdog.start()
        return True

    @Slot(str, float, float)
    def _on_wake_detected(self, keyword: str, decode_ms: float, event_latency_ms: float) -> None:
        if self._sm.is_preview_active or not self._mic_capturing:
            return
        if self._enroll_capturing or self._verify_test_capturing:
            return
        if self._sm.current_state not in {AssistantState.IDLE, AssistantState.LISTENING}:
            return

        self._wake_count += 1
        self._last_wake_keyword = keyword
        self._last_wake_time = datetime.now().strftime("%H:%M:%S")
        self._wake_decode_ms = decode_ms
        self._wake_event_latency_ms = event_latency_ms
        self.wakeInfoChanged.emit()
        self.metricsChanged.emit()

        # Fail safely if owner voice profile is not enrolled (or speaker verifier disabled)
        if self._verifier is None or not self._verifier.is_enrolled:
            self._log(
                "WARNING",
                "Wake",
                f"Detected '{self.wakePhrase}' (decode={decode_ms:.1f} ms), blocked: no enrolled owner profile",
            )
            self._sm.transition(
                AssistantState.WAKE_DETECTED,
                "Wake phrase detected — Owner enrollment required before command recognition",
            )
            hold_ms = int(self._config.defaults.get("wake", {}).get("hold_state_ms", 1200))
            self._wake_hold_timer.start(max(300, hold_ms))
            return

        self._log(
            "INFO",
            "Wake",
            f"Detected '{self.wakePhrase}' ({keyword}) · decode={decode_ms:.2f} ms, dispatch={event_latency_ms:.2f} ms",
        )
        self._sm.transition(AssistantState.WAKE_DETECTED, f"Wake detected ({keyword}); capturing utterance")

        # Retain pre-wake audio from bounded ring buffer for full-utterance speaker verification
        pre_sec = float(self._config.defaults.get("asr", {}).get("pre_wake_seconds", 1.6))
        pre_wake = (
            self._capture.ring_buffer.read_last(int(round(pre_sec * 16000)))
            if self._capture is not None
            else np.zeros(0, dtype=np.float32)
        )
        asr_cfg = self._config.defaults.get("asr", {})
        if self._vad is not None and self._start_vad_capture(
            pre_wake,
            self._commandCapturedSignal.emit,
            initial_wait=float(asr_cfg.get("initial_wait_seconds", 2.6)),
            max_sec=float(asr_cfg.get("max_utterance_seconds", 9.0)),
        ):
            self._sm.transition(AssistantState.CAPTURING_COMMAND, "Capturing voice command (Silero VAD)")
        else:
            # Phase 3-only fallback when VAD/speaker/ASR are disabled in a test
            hold_ms = int(self._config.defaults.get("wake", {}).get("hold_state_ms", 1200))
            self._wake_hold_timer.start(max(300, hold_ms))

    @Slot(object)
    def _on_command_captured(self, utterance: CapturedUtterance) -> None:
        self._capture_watchdog.stop()
        self._active_capture_session = None
        if self._capture is not None:
            self._capture.set_pcm_sink(None)
        self._vad_capture_ms = utterance.capture_ms

        if self._sm.current_state != AssistantState.CAPTURING_COMMAND:
            return
        self._sm.transition(AssistantState.VERIFYING_OWNER, "Verifying enrolled owner voice")

        # Run Stage 1 (Owner Verification) and conditionally Stage 2 (ASR) off the UI thread
        def worker() -> None:
            _set_below_normal_priority()
            assert self._verifier is not None
            vres = self._verifier.verify(utterance.full_audio_16k)
            ares: Optional[TranscriptResult] = None
            if vres.accepted and self._asr is not None:
                ares = self._asr.transcribe(utterance.full_audio_16k)
            # Zero temporary PCM slices immediately after verification/ASR completes
            utterance.full_audio_16k.fill(0.0)
            utterance.post_wake_audio_16k.fill(0.0)
            self._pipelineStageSignal.emit(vres, ares)

        t = threading.Thread(target=worker, name="NoryxSpeechWorker", daemon=True)
        self._speech_worker_thread = t
        t.start()

    @Slot(object, object)
    def _on_pipeline_finished(self, vres: VerificationResult, ares: Optional[TranscriptResult]) -> None:
        self._last_verify_score = vres.score
        self._last_verify_ms = vres.latency_ms
        self._last_verify_status = "VERIFIED" if vres.accepted else f"REJECTED ({vres.reason})"
        self.speakerInfoChanged.emit()

        if not vres.accepted:
            self._log("WARNING", "Speaker", f"Rejected non-owner/uncertain voice: {vres.reason} ({vres.latency_ms:.1f} ms)")
            if self._sm.current_state == AssistantState.VERIFYING_OWNER:
                self._sm.transition(AssistantState.IDLE, vres.reason)
            return

        self._log("INFO", "Speaker", f"Verified owner: {vres.reason} ({vres.latency_ms:.1f} ms)")
        if ares is None:
            if self._sm.current_state == AssistantState.VERIFYING_OWNER:
                self._sm.transition(AssistantState.IDLE, "Owner verified (ASR disabled)")
            return

        if self._sm.current_state == AssistantState.VERIFYING_OWNER:
            self._sm.transition(AssistantState.RECOGNISING_SPEECH, "Recognised speech transcript")

        self._asr_latency_ms = ares.latency_ms
        self._last_raw_transcript = ares.raw_text
        if not ares.confident:
            self._last_transcript = f"[Unclear] {ares.reason}"
            self._log("WARNING", "ASR", f"Low confidence / empty audio: {ares.reason}")
            self.asrInfoChanged.emit()
            self._asr_hold_timer.start(800)
            return

        display_cmd = ares.command_text or "(Wake phrase only — repeat with command)"
        self._last_transcript = display_cmd
        self._log("INFO", "ASR", f"Transcript ({ares.latency_ms:.1f} ms): '{display_cmd}'")
        self.asrInfoChanged.emit()
        self.metricsChanged.emit()
        self._asr_hold_timer.start(950)

    @Slot()
    def _complete_asr_hold(self) -> None:
        if self._sm.is_preview_active:
            return
        if self._sm.current_state == AssistantState.RECOGNISING_SPEECH:
            self._sm.transition(AssistantState.IDLE, f"Ready — Last transcript: {self._last_transcript}")

    @Slot()
    def _complete_wake_hold(self) -> None:
        if self._sm.is_preview_active:
            return
        if self._sm.current_state == AssistantState.WAKE_DETECTED:
            reason = (
                "Owner voice enrollment required"
                if (self._verifier is not None and not self._verifier.is_enrolled)
                else "Wake standby active"
            )
            self._sm.transition(AssistantState.IDLE, reason)

    @Slot(str, str, str, str)
    def _on_state_changed(self, state: str, previous: str, sub: str, reason: str) -> None:
        if self._holo_item is not None:
            self._holo_item.applyState(state, sub)
            if state in {AssistantState.LISTENING.value, AssistantState.CAPTURING_COMMAND.value}:
                lvl = self._preview_signal_level if self._sm.is_preview_active else self._mic_energy
                self._holo_item.setAudioEnergy(lvl)
            elif state == AssistantState.SPEAKING.value:
                lvl = self._preview_signal_level if self._sm.is_preview_active else 0.0
                self._holo_item.setTtsAmplitude(lvl)
            else:
                self._holo_item.setAudioEnergy(0.0)
                self._holo_item.setTtsAmplitude(0.0)

        if state in {AssistantState.MICROPHONE_OFF.value, AssistantState.PAUSED.value, AssistantState.ERROR.value}:
            self._wake_hold_timer.stop()
            self._asr_hold_timer.stop()
            self._cancel_active_capture()
        self._sync_wake_monitoring()
        self._bus.stateChanged.emit(state, previous, sub, reason)
        self.stateInfoChanged.emit()

    @Slot()
    def _refresh_metrics(self) -> None:
        self._snapshot = self._metrics.snapshot()
        self._windows_mic_privacy = read_windows_mic_privacy_status()
        self._bus.metricsUpdated.emit()
        self.metricsChanged.emit()

    # --- State & Status Properties ---
    @Property(str, notify=stateInfoChanged)
    def currentState(self) -> str:
        return self._sm.current_state.value

    @Property(str, notify=stateInfoChanged)
    def previousState(self) -> str:
        return self._sm.previous_state.value

    @Property(str, notify=stateInfoChanged)
    def subActivity(self) -> str:
        return self._sm.sub_activity.value

    @Property(str, notify=stateInfoChanged)
    def stateReason(self) -> str:
        return self._sm.last_reason

    @Property(bool, notify=stateInfoChanged)
    def previewMode(self) -> bool:
        return self._sm.is_preview_active

    @Property(bool, notify=stateInfoChanged)
    def micMuted(self) -> bool:
        return self._sm.current_state == AssistantState.MICROPHONE_OFF

    @Property(bool, notify=stateInfoChanged)
    def paused(self) -> bool:
        return self._sm.current_state == AssistantState.PAUSED

    @Property(bool, notify=stateInfoChanged)
    def activeListeningMode(self) -> bool:
        return self._sm.current_state == AssistantState.LISTENING and not self._sm.is_preview_active

    @Property(str, notify=stateInfoChanged)
    def activeTaskText(self) -> str:
        task = self._tasks.current_task
        if task is None:
            return "None (Standby — task execution unlocks in Phase 8)"
        return f"[{task.status.value}] {task.action_name}: {task.summary}"

    @Property(str, constant=True)
    def phaseBanner(self) -> str:
        return "Phases 4-5 Active: WeSpeaker DPAPI Owner Verification + Silero VAD + Whisper base.en INT8 ASR (Local-Only)"

    # --- Speaker Verification & Enrollment Properties (Phase 4) ---
    @Property(bool, notify=speakerInfoChanged)
    def speakerLoaded(self) -> bool:
        return self._verifier is not None and self._verifier.is_loaded

    @Property(bool, notify=speakerInfoChanged)
    def ownerEnrolled(self) -> bool:
        return self._owner_enrolled

    @Property(str, notify=speakerInfoChanged)
    def ownerProfileDetail(self) -> str:
        return self._owner_profile_detail

    @Property(bool, notify=speakerInfoChanged)
    def enrollmentActive(self) -> bool:
        return self._enrollment_active

    @Property(bool, notify=speakerInfoChanged)
    def enrollCapturing(self) -> bool:
        return self._enroll_capturing

    @Property(int, notify=speakerInfoChanged)
    def enrollStep(self) -> int:
        return self._enroll_step

    @Property(int, notify=speakerInfoChanged)
    def enrollRequired(self) -> int:
        return self._enroll_required

    @Property(str, notify=speakerInfoChanged)
    def enrollStatusMsg(self) -> str:
        return self._enroll_status_msg

    @Property(str, notify=speakerInfoChanged)
    def currentEnrollPrompt(self) -> str:
        idx = min(self._enroll_step, len(ENROLLMENT_PROMPTS) - 1)
        return ENROLLMENT_PROMPTS[idx]

    @Property(float, notify=speakerInfoChanged)
    def speakerThreshold(self) -> float:
        return self._verifier.threshold if self._verifier is not None else 0.55

    @Property(float, notify=speakerInfoChanged)
    def lastVerifyScore(self) -> float:
        return self._last_verify_score

    @Property(str, notify=speakerInfoChanged)
    def lastVerifyStatus(self) -> str:
        return self._last_verify_status

    @Property(float, notify=speakerInfoChanged)
    def lastVerifyMs(self) -> float:
        return self._last_verify_ms

    @Property(bool, notify=speakerInfoChanged)
    def verifyTestCapturing(self) -> bool:
        return self._verify_test_capturing

    # --- ASR & VAD Properties (Phase 5) ---
    @Property(bool, notify=asrInfoChanged)
    def asrLoaded(self) -> bool:
        return self._asr is not None and self._asr.is_loaded

    @Property(str, notify=asrInfoChanged)
    def asrStatusText(self) -> str:
        return self._asr_status_text

    @Property(str, notify=asrInfoChanged)
    def lastTranscript(self) -> str:
        return self._last_transcript

    @Property(str, notify=asrInfoChanged)
    def lastRawTranscript(self) -> str:
        return self._last_raw_transcript

    @Property(float, notify=asrInfoChanged)
    def asrLatencyMs(self) -> float:
        return self._asr_latency_ms

    @Property(float, notify=asrInfoChanged)
    def vadCaptureMs(self) -> float:
        return self._vad_capture_ms

    # --- Wake-Word Properties ---
    @Property(bool, notify=wakeInfoChanged)
    def wakeLoaded(self) -> bool:
        return self._wake is not None and self._wake.is_loaded

    @Property(bool, notify=wakeInfoChanged)
    def wakeMonitoring(self) -> bool:
        return self._wake is not None and self._wake.is_monitoring

    @Property(int, notify=wakeInfoChanged)
    def wakeCount(self) -> int:
        return self._wake_count

    @Property(str, notify=wakeInfoChanged)
    def lastWakeKeyword(self) -> str:
        return self._last_wake_keyword

    @Property(str, notify=wakeInfoChanged)
    def lastWakeTime(self) -> str:
        return self._last_wake_time

    @Property(float, notify=wakeInfoChanged)
    def wakeDecodeMs(self) -> float:
        return self._wake_decode_ms

    @Property(float, notify=metricsChanged)
    def wakeAvgDecodeMs(self) -> float:
        return self._wake.avg_decode_ms if self._wake is not None else 0.0

    @Property(float, notify=wakeInfoChanged)
    def wakeEventLatencyMs(self) -> float:
        return self._wake_event_latency_ms

    @Property(str, notify=wakeInfoChanged)
    def wakeStatusText(self) -> str:
        return self._wake_status_text

    @Property(str, notify=wakeInfoChanged)
    def wakeModelError(self) -> str:
        return self._wake_model_error

    @Property(float, notify=stateInfoChanged)
    def previewSignalLevel(self) -> float:
        return self._preview_signal_level

    @previewSignalLevel.setter
    def previewSignalLevel(self, value: float) -> None:
        val = max(0.0, min(1.0, float(value)))
        self._preview_signal_level = val
        if self._holo_item is not None and self._sm.is_preview_active:
            st = self._sm.current_state
            if st in {AssistantState.LISTENING, AssistantState.CAPTURING_COMMAND}:
                self._holo_item.setAudioEnergy(val)
            elif st == AssistantState.SPEAKING:
                self._holo_item.setTtsAmplitude(val)
        self.stateInfoChanged.emit()

    # --- Audio & Hotkey Properties ---
    @Property(bool, notify=audioInfoChanged)
    def micCapturing(self) -> bool:
        return self._mic_capturing

    @Property(str, notify=audioInfoChanged)
    def activeDeviceName(self) -> str:
        return self._active_device_name

    @Property(int, notify=audioInfoChanged)
    def activeDeviceIndex(self) -> int:
        return self._active_device_index

    @Property(int, notify=audioInfoChanged)
    def activeNativeSampleRate(self) -> int:
        return self._active_native_rate

    @Property(str, notify=metricsChanged)
    def windowsMicPrivacy(self) -> str:
        return self._windows_mic_privacy

    @Property(bool, notify=audioInfoChanged)
    def hotkeyRegistered(self) -> bool:
        return self._hotkey_registered

    @Property(str, notify=audioInfoChanged)
    def hotkeyStatus(self) -> str:
        return self._hotkey_status

    @Property(str, notify=audioInfoChanged)
    def lastAudioError(self) -> str:
        return self._last_audio_error

    @Property(float, notify=audioLevelChanged)
    def micEnergyLevel(self) -> float:
        return self._mic_energy

    @Property(float, notify=audioLevelChanged)
    def micRms(self) -> float:
        return self._mic_rms

    @Property(float, notify=audioLevelChanged)
    def micDbfs(self) -> float:
        return self._mic_dbfs

    @Property(float, notify=metricsChanged)
    def audioBufferKb(self) -> float:
        if self._capture is None:
            return 0.0
        return round(self._capture.ring_buffer.memory_bytes / 1024.0, 1)

    @Property(float, notify=metricsChanged)
    def audioBufferedSeconds(self) -> float:
        if self._capture is None:
            return 0.0
        rb = self._capture.ring_buffer
        return round(rb.available_samples / float(rb.sample_rate), 2)

    @Property(list, notify=audioInfoChanged)
    def audioDeviceItems(self) -> List[Dict[str, Any]]:
        return [asdict(d) for d in self._audio_devices]

    # --- HUD Visibility ---
    @Property(bool, notify=hudVisibilityChanged)
    def hudVisible(self) -> bool:
        return self._hud_visible

    @Slot(bool)
    def setHudVisible(self, visible: bool) -> None:
        vis = bool(visible)
        if self._hud_visible == vis:
            return
        self._hud_visible = vis
        self._metrics.set_hud_rendering_active(vis)
        if self._holo_item is not None:
            self._holo_item.renderingActive = vis
        self._log("INFO", "HUD", "Floating HUD shown (28 FPS active)" if vis else "Floating HUD hidden (rendering suspended)")
        self.hudVisibilityChanged.emit()
        self._refresh_metrics()

    @Slot()
    def toggleHud(self) -> None:
        self.setHudVisible(not self._hud_visible)

    @Slot()
    def showControlCenter(self) -> None:
        self.controlCenterRequested.emit()

    # --- Real Lifecycle & Audio Controls ---
    @Slot()
    def togglePause(self) -> None:
        cur = self._sm.current_state
        if cur == AssistantState.MICROPHONE_OFF:
            self._log("WARNING", "State", "Cannot pause while NORYX microphone is muted")
            return
        if cur == AssistantState.PAUSED:
            self._sm.transition(AssistantState.IDLE, "Resumed to standby")
            self._log("INFO", "State", "Resumed to IDLE standby")
        else:
            self._sm.transition(AssistantState.PAUSED, "Paused by user")
            self._log("INFO", "State", "Switched to PAUSED")

    @Slot()
    def toggleListeningMode(self) -> None:
        """Toggle between calm IDLE standby and live mic-reactive LISTENING mode."""
        cur = self._sm.current_state
        if cur == AssistantState.MICROPHONE_OFF or not self._mic_capturing:
            self._log("WARNING", "Audio", "Resume NORYX microphone before entering active listening")
            return
        if cur == AssistantState.LISTENING and not self._sm.is_preview_active:
            self._sm.transition(AssistantState.IDLE, "Returned to calm standby (capture active)")
            self._log("INFO", "State", "Exited active listening test -> IDLE")
        else:
            self._sm.transition(AssistantState.LISTENING, "Live microphone input active (Phase 2 mic reactivity)")
            self._log("INFO", "State", "Entered live LISTENING mode (real microphone energy -> HUD)")

    @Slot()
    def toggleMute(self) -> None:
        """Hard-stop NORYX WASAPI capture and discard ring buffer, or safely reopen it."""
        if self._sm.current_state == AssistantState.MICROPHONE_OFF:
            self._last_audio_error = ""
            if self._capture is not None:
                ok = self._capture.start(refresh_devices=True)
                if not ok:
                    self._sm.transition(AssistantState.MICROPHONE_OFF, self._last_audio_error or "Microphone unavailable")
                    return
                if self._wake is not None:
                    if not self._wake.is_loaded:
                        self._wake.start(monitoring=False)
                    if self._wake.is_loaded:
                        self._capture.set_pcm_sink(self._wake.enqueue_audio)
            self._sm.transition(AssistantState.IDLE, "NORYX microphone capture resumed")
            self._log("INFO", "Mic", f"Resumed NORYX WASAPI capture on '{self._active_device_name}'")
        else:
            self._wake_hold_timer.stop()
            if self._wake is not None:
                self._wake.set_monitoring(False, reason="Suspended (Microphone muted)")
            if self._capture is not None:
                self._capture.stop(clear_buffer=True)
            self._sm.transition(
                AssistantState.MICROPHONE_OFF,
                "NORYX capture stopped & temporary buffer discarded (OS global mic unaffected)",
            )
            self._log("INFO", "Mic", "Stopped NORYX capture stream and cleared in-memory audio buffer")
        self.metricsChanged.emit()

    @Slot()
    def resetWakeStats(self) -> None:
        """Reset displayed wake-word test counters without reloading the model."""
        self._wake_count = 0
        self._last_wake_keyword = ""
        self._last_wake_time = "None yet"
        self._wake_decode_ms = 0.0
        self._wake_event_latency_ms = 0.0
        self.wakeInfoChanged.emit()
        self.metricsChanged.emit()

    # --- Owner Enrollment & Verification Slots (Phase 4) ---
    @Slot()
    def startVoiceEnrollment(self) -> None:
        if self._verifier is None:
            return
        if not self._verifier.start():
            return
        self._verifier.start_enrollment()
        self._enrollment_active = True
        self._enroll_capturing = False
        self._log("INFO", "Speaker", "Started guided owner voice enrollment (8 recordings in memory)")
        self.speakerInfoChanged.emit()

    @Slot()
    def captureEnrollmentSample(self) -> None:
        if self._verifier is None or not self._mic_capturing or self._enroll_capturing:
            return
        self._enroll_capturing = True
        self._enroll_status_msg = "Listening for prompt sentence... speak now"
        self._sync_wake_monitoring()
        self.speakerInfoChanged.emit()
        if not self._start_vad_capture(
            np.zeros(0, dtype=np.float32),
            self._enrollmentSampleSignal.emit,
            initial_wait=4.5,
            max_sec=6.5,
        ):
            self._enroll_capturing = False
            self._enroll_status_msg = "Microphone capture unavailable"
            self._sync_wake_monitoring()
            self.speakerInfoChanged.emit()

    @Slot(object)
    def _on_enrollment_captured(self, utterance: CapturedUtterance) -> None:
        self._capture_watchdog.stop()
        self._active_capture_session = None
        self._enroll_capturing = False
        if self._capture is not None:
            self._capture.set_pcm_sink(None)
        if self._verifier is not None:
            ok, voiced_s, msg = self._verifier.add_enrollment_sample(utterance.full_audio_16k)
            utterance.full_audio_16k.fill(0.0)
            utterance.post_wake_audio_16k.fill(0.0)
            self._log("INFO" if ok else "WARNING", "Speaker", f"Enrollment take ({voiced_s:.2f}s voiced): {msg}")
        self._sync_wake_monitoring()
        self.speakerInfoChanged.emit()

    @Slot()
    def completeVoiceEnrollment(self) -> None:
        if self._verifier is None:
            return
        ok, _prof, msg = self._verifier.finalize_enrollment()
        if ok:
            self._enrollment_active = False
            self._enroll_capturing = False
        self._enroll_status_msg = msg
        self._log("INFO" if ok else "WARNING", "Speaker", msg)
        self._sync_wake_monitoring()
        self.speakerInfoChanged.emit()

    @Slot()
    def cancelVoiceEnrollment(self) -> None:
        self._cancel_active_capture()
        self._enrollment_active = False
        if self._verifier is not None:
            self._verifier.cancel_enrollment()
        self._sync_wake_monitoring()
        self.speakerInfoChanged.emit()

    @Slot()
    def removeVoiceProfile(self) -> None:
        self._cancel_active_capture()
        self._enrollment_active = False
        if self._verifier is not None:
            self._verifier.remove_profile()
        self._last_verify_score = 0.0
        self._last_verify_status = "Not enrolled"
        self._log("INFO", "Speaker", "Removed local DPAPI owner voice profile")
        self._sync_wake_monitoring()
        self.speakerInfoChanged.emit()

    @Slot()
    def testVoiceVerification(self) -> None:
        if self._verifier is None or not self._verifier.is_enrolled or not self._mic_capturing or self._verify_test_capturing:
            return
        self._verify_test_capturing = True
        self._last_verify_status = "Listening for test phrase..."
        self._sync_wake_monitoring()
        self.speakerInfoChanged.emit()
        if not self._start_vad_capture(
            np.zeros(0, dtype=np.float32),
            self._verifyOnlyDoneSignal.emit,
            initial_wait=3.5,
            max_sec=5.5,
        ):
            self._verify_test_capturing = False
            self._sync_wake_monitoring()
            self.speakerInfoChanged.emit()

    @Slot(object)
    def _on_verify_test_captured(self, utterance: CapturedUtterance) -> None:
        self._capture_watchdog.stop()
        self._active_capture_session = None
        self._verify_test_capturing = False
        if self._capture is not None:
            self._capture.set_pcm_sink(None)
        if self._verifier is not None:
            res = self._verifier.verify(utterance.full_audio_16k)
            utterance.full_audio_16k.fill(0.0)
            utterance.post_wake_audio_16k.fill(0.0)
            self._last_verify_score = res.score
            self._last_verify_ms = res.latency_ms
            self._last_verify_status = "PASSED: " + res.reason if res.accepted else "REJECTED: " + res.reason
            self._log("INFO" if res.accepted else "WARNING", "Speaker", f"Live verification test: {res.reason}")
        self._sync_wake_monitoring()
        self.speakerInfoChanged.emit()

    @Slot(int)
    def selectAudioDevice(self, device_index: int) -> None:
        if self._capture is None:
            return
        self._last_audio_error = ""
        ok = self._capture.switch_device(int(device_index))
        self.refreshAudioDevices(refresh_portaudio=False)
        if ok:
            self._log("INFO", "Audio", f"Selected input device index={device_index} ('{self._active_device_name}')")
        else:
            self._sm.transition(AssistantState.MICROPHONE_OFF, self._last_audio_error or "Device switch failed")

    @Slot()
    def refreshAudioDevices(self, *, refresh_portaudio: bool = True) -> None:
        if self._device_manager is None:
            return
        can_reinit = refresh_portaudio and (self._capture is None or not self._capture.is_capturing)
        try:
            self._audio_devices = self._device_manager.list_input_devices(refresh_portaudio=can_reinit)
            self.audioInfoChanged.emit()
            self._log("INFO", "Audio", f"Discovered {len(self._audio_devices)} Windows WASAPI input device(s)")
        except Exception as exc:
            self._log("ERROR", "Audio", f"Audio device scan failed: {exc}")

    @Slot(str, str)
    def previewVisualState(self, state_name: str, sub_name: str = "NONE") -> None:
        try:
            st = AssistantState(state_name)
        except ValueError:
            self._log("ERROR", "Preview", f"Unknown state requested: {state_name}")
            return
        try:
            sub = SubActivity(sub_name)
        except ValueError:
            sub = SubActivity.NONE
        self._sm.set_preview_state(st, sub)
        self._log("INFO", "Preview", f"Visual state preview -> {st.value} ({sub.value})")

    @Slot()
    def resetPreviewState(self) -> None:
        target = AssistantState.MICROPHONE_OFF if (self._capture is not None and not self._capture.is_capturing) else AssistantState.IDLE
        self._sm.clear_preview(target)
        self._log("INFO", "Preview", f"Exited visual preview; returned to {target.value}")

    @Slot()
    def refreshApplications(self) -> None:
        self._config.reload()
        self.applicationsChanged.emit()
        found = sum(1 for app in self._config.applications if app.available)
        self._log("INFO", "Apps", f"Scanned local registry: {found}/{len(self._config.applications)} applications found")

    @Slot()
    def requestShutdown(self) -> None:
        self._log("INFO", "Shell", "Graceful shutdown requested")
        self.shutdown()
        self.shutdownRequested.emit()

    def shutdown(self) -> None:
        self._metrics_timer.stop()
        self._wake_hold_timer.stop()
        self._asr_hold_timer.stop()
        self._cancel_active_capture()
        self._metrics.set_hud_rendering_active(False)
        if self._capture is not None:
            self._capture.set_pcm_sink(None)
        if self._wake is not None:
            self._wake.stop()
        if self._verifier is not None:
            self._verifier.stop()
        if self._asr is not None:
            self._asr.unload()
        if self._hotkey is not None:
            self._hotkey.unregister()
        if self._capture is not None:
            self._capture.stop(clear_buffer=True)
        if self._holo_item is not None:
            self._holo_item.renderingActive = False

    # --- Real Metrics Properties ---
    @Property(float, notify=metricsChanged)
    def procMemoryMb(self) -> float:
        return self._snapshot.process_working_set_mb

    @Property(float, notify=metricsChanged)
    def procPrivateMb(self) -> float:
        return self._snapshot.process_private_mb

    @Property(float, notify=metricsChanged)
    def procCpuPct(self) -> float:
        return self._snapshot.process_cpu_percent

    @Property(float, notify=metricsChanged)
    def sysTotalGb(self) -> float:
        return self._snapshot.system_total_gb

    @Property(float, notify=metricsChanged)
    def sysAvailGb(self) -> float:
        return self._snapshot.system_available_gb

    @Property(float, notify=metricsChanged)
    def sysUsedPct(self) -> float:
        return self._snapshot.system_used_percent

    @Property(bool, notify=metricsChanged)
    def safetyReserveOk(self) -> bool:
        return self._snapshot.safety_reserve_ok

    @Property(int, notify=metricsChanged)
    def safetyReserveMb(self) -> int:
        return self._snapshot.safety_reserve_mb

    @Property(float, notify=metricsChanged)
    def hudFps(self) -> float:
        return self._snapshot.hud_fps

    @Property(bool, notify=metricsChanged)
    def hudRenderingActive(self) -> bool:
        return self._snapshot.hud_rendering_active

    # --- Structured List Models for QML ---
    @Property(list, notify=hudVisibilityChanged)
    def healthItems(self) -> List[Dict[str, Any]]:
        wake_active = self._wake is not None and self._wake.is_loaded
        wake_detail = (
            self._wake_status_text
            if wake_active
            else (self._wake_model_error or "Not started")
        )
        spk_ready = self._owner_enrolled and (self._verifier is not None)
        spk_detail = self._owner_profile_detail
        asr_loaded = self._asr is not None and self._asr.is_loaded
        return [
            asdict(item)
            for item in collect_runtime_health(
                hud_visible=self._hud_visible,
                mic_active=self._mic_capturing,
                mic_detail=f"Active ({self._active_device_name})" if self._mic_capturing else "Stopped",
                hotkey_registered=self._hotkey_registered,
                hotkey_detail=self._hotkey_status,
                wake_active=wake_active,
                wake_detail=wake_detail,
                speaker_active=spk_ready,
                speaker_detail=spk_detail,
                asr_active=asr_loaded,
                asr_detail=self._asr_status_text,
            )
        ]

    @Property(list, notify=applicationsChanged)
    def applicationItems(self) -> List[Dict[str, Any]]:
        return [asdict(app) for app in self._config.applications]

    @Property(list, notify=logsChanged)
    def logItems(self) -> List[Dict[str, Any]]:
        return [asdict(rec) for rec in reversed(self._logger.recent())]

    @Property(list, constant=True)
    def maleVoiceOptions(self) -> List[str]:
        return list(self._config.defaults.get("voice", {}).get("available_male_voices", ["am_michael"]))

    @Property(str, constant=True)
    def wakePhrase(self) -> str:
        return str(self._config.defaults.get("wake", {}).get("phrase", "Hey Noryx"))

    @Property(list, constant=True)
    def prohibitedOperations(self) -> List[Dict[str, str]]:
        return [
            {"name": "Outgoing Email Sending", "policy": "BLOCKED (Local-Only Policy — draft copy only)"},
            {"name": "Phone Calls & Dialing", "policy": "BLOCKED (Offline Communication Boundary)"},
            {"name": "SMS / WhatsApp / Telegram / Discord", "policy": "BLOCKED (No External Messaging)"},
            {"name": "Social Publishing & External Sharing", "policy": "BLOCKED (No Outbound Publication)"},
            {"name": "External Cloud AI / Web Uploads", "policy": "BLOCKED (Loopback 127.0.0.1 Only)"},
            {"name": "Passwords / PINs / OTP / Payments", "policy": "BLOCKED (Never Accessed or Entered)"},
            {"name": "Arbitrary Shell / PowerShell / Code", "policy": "BLOCKED (Finite Action Registry Only)"},
            {"name": "Destructive File Delete / Overwrite", "policy": "BLOCKED (Blocked in Initial Release)"},
        ]

    @Property(list, constant=True)
    def permittedOperations(self) -> List[Dict[str, str]]:
        return [
            {"name": "Hard Mute & Hotkey Microphone Control (Ctrl+Alt+M)", "phase": "Active (Phase 2)"},
            {"name": "Local Wake-Word Monitor ('Hey Noryx')", "phase": "Active (Phase 3)"},
            {"name": "Owner Voice Enrollment & DPAPI Verification", "phase": "Active (Phase 4)"},
            {"name": "Local Speech Recognition (Silero VAD + Whisper base.en INT8)", "phase": "Active (Phase 5)"},
            {"name": "Launch Whitelisted Local Applications", "phase": "Phase 8"},
            {"name": "Switch, Minimise, Maximise, Close Windows (UIA)", "phase": "Phase 8"},
            {"name": "Search Permitted Local Folders", "phase": "Phase 8"},
            {"name": "Open Validated Local Files & Folders", "phase": "Phase 8"},
            {"name": "Upload File to Loopback AI App (On-Screen Confirm)", "phase": "Phase 9"},
            {"name": "Local Email Draft Preparation (Clipboard Only)", "phase": "Phase 8"},
        ]
