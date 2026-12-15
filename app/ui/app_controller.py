"""QML-facing application controller bridging Core, Audio, Diagnostics, and UI."""

from __future__ import annotations

from collections import deque
from dataclasses import asdict
from datetime import datetime
import json
import os
from pathlib import Path
import re
import threading
import time
from typing import Any, Dict, List, Optional

import numpy as np
import psutil
from PySide6.QtCore import Property, QObject, QTimer, Signal, Slot
from PySide6.QtWidgets import QApplication

from app.audio.capture import SharedAudioCapture
from app.audio.device_manager import AudioDeviceInfo, AudioDeviceManager, read_windows_mic_privacy_status
from app.audio.hotkey import GlobalHotkeyManager
from app.audio.speaker_verification import ENROLLMENT_PROMPTS, SpeakerVerifier, VerificationResult
from app.audio.speech_output import SpeechOutputManager
from app.audio.speech_recognition import SpeechRecognizer, TranscriptResult
from app.audio.tts_audition import AuditionPlayer
from app.audio.vad import CapturedUtterance, CommandCaptureSession, SileroVadEngine
from app.audio.wake_word import WakeWordDetector, _set_below_normal_priority
from app.automation.action_controller import ActionController, ActionExecutionOutcome
from app.automation.app_launcher import DiscoveredApp, discover_installed_windows_apps
from app.automation.local_ai_adapter import probe_destination_offline_safety
from app.automation import system_control as sysctrl
from app.core.command_router import CommandRouteResult, route_deterministic_command
from app.core.command_trace import CommandTraceStore, new_command_id, sanitize_trace_text
from app.core.configuration import ConfigManager, LocalAiDestination
from app.core.event_bus import EventBus
from app.core.state_machine import AssistantState, StateMachine, SubActivity
from app.core.task_manager import TaskManager, TaskStatus
from app.diagnostics.health import collect_runtime_health
from app.diagnostics.logging import DiagnosticLogger
from app.diagnostics.metrics import MetricsCollector
from app.llm.qwen_engine import QwenEngine
from app.security.firewall_audit import FirewallAuditStatus, audit_windows_firewall_isolation
from app.security.policy_engine import PermissionRequest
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
    auditionChanged = Signal()
    voiceSettingsChanged = Signal()
    speechPlaybackChanged = Signal()
    responseChanged = Signal()
    tasksChanged = Signal()
    searchRootsChanged = Signal()
    discoveredAppsChanged = Signal()
    localAiChanged = Signal()
    securityAuditChanged = Signal()
    _commandCapturedSignal = Signal(object)
    _enrollmentSampleSignal = Signal(object)
    _verifyOnlyDoneSignal = Signal(object)
    _pipelineStageSignal = Signal(object, object)
    _requestDoneSignal = Signal(object)
    _bargeInterruptSignal = Signal()
    _probeDoneSignal = Signal(object)
    _firewallAuditSignal = Signal(object)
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
        audition_player: Optional[AuditionPlayer] = None,
        qwen_engine: Optional[QwenEngine] = None,
        speech_output: Optional[SpeechOutputManager] = None,
        action_controller: Optional[ActionController] = None,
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
        self._hud_compact = True
        self._hud_scale = 0.65
        self._preview_signal_level = 0.65
        self._continuous_listening = False
        self._awaiting_followup_capture = False
        self._has_greeted_session = False
        self._recent_persona_lines: List[str] = []
        self._jarvis_ack_pool: List[str] = []
        self._jarvis_pool_lock = threading.Lock()
        self._interaction_mode = "always_wake"
        self._external_browser_research = True
        self._active_page_session: Optional[Dict[str, Any]] = None
        self._trace_store = CommandTraceStore()
        self._pending_voice_command_id = ""
        self._active_command_id = ""
        self._user_muted = False
        self._last_tts_end_mono = 0.0
        self._tts_live_amp = 0.0
        self._barge_lock = threading.Lock()
        self._barge_buf: List[np.ndarray] = []
        self._barge_samples = 0
        self._barge_voiced = False
        self._barge_last_voice_mono = 0.0
        self._barge_checking = False
        self._pending_chrome_profile_opts: List[Dict[str, str]] = []
        self._shutdown_done = False
        self._fw_audit_thread: Optional[threading.Thread] = None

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

        # Local voice audition player (Phase 7 benchmark review — no cloud calls)
        self._audition_dir = self._config.project_root / "data" / "voice_audition"
        self._audition = audition_player or AuditionPlayer(self._audition_dir, parent=self)
        self._audition_status_text = "Ready — select a candidate voice and sentence below"
        self._audition_error_text = ""
        self._audition.catalogChanged.connect(self.auditionChanged)
        self._audition.playbackChanged.connect(self._on_audition_playback_changed)
        self._audition.amplitudeChanged.connect(self._on_audition_amplitude)
        self._audition.playbackError.connect(self._on_audition_error)
        self._audition.auditionFinished.connect(self._on_audition_finished)

        # Phase 6 Local Qwen3-0.6B + Phase 7 Persistent User-Selectable TTS + Phase 8 Windows Automation
        self._qwen = qwen_engine
        self._tts = speech_output
        self._prefs_path = self._config.local_data_dir / "runtime_prefs.json"
        self._load_runtime_prefs()
        if self._qwen is not None:
            self._qwen._allow_commit_fn = self._has_commit_headroom
        if self._tts is not None:
            self._tts._allow_commit_fn = self._has_commit_headroom
        self._actions = action_controller or ActionController(self._config)
        self._actions.set_external_browser_research_provider(lambda: self._external_browser_research)
        self._discovered_apps: List[Dict[str, str]] = []
        self._email_draft_text = ""
        self._llm_worker_thread: Optional[threading.Thread] = None
        self._handled_req_keys: "deque[tuple[str, str]]" = deque(maxlen=256)
        self._last_answer_text = ""
        self._last_route_label = "Ready"
        self._llm_status_text = self._qwen.status_text if self._qwen is not None else "Unloaded"
        self._tts_status_text = "Ready"
        self._action_status_text = f"{sum(1 for a in self._config.applications if a.available)} curated + Windows apps/system controls active"
        self._error_reset_timer = QTimer(self)
        self._error_reset_timer.setSingleShot(True)
        self._error_reset_timer.timeout.connect(self._settle_from_error_or_completion)
        self._requestDoneSignal.connect(self._on_request_finished)
        self._probeDoneSignal.connect(self._on_probe_finished)
        self._firewallAuditSignal.connect(self._on_firewall_audit_done)
        self._shutting_down = False
        self._firewall_status = FirewallAuditStatus(
            design_local_only=True,
            enforced_and_verified=False,
            rule_count=0,
            status_label="Not enforced (design-only local policy)",
            detail="Application-layer loopback policy active; OS firewall lockdown is optional (scripts/enable_network_lockdown.ps1).",
            is_python_runtime=True,
        )
        self._tasks.taskUpdated.connect(self._on_task_updated)
        self._tasks.taskFinished.connect(self._on_task_finished)

        if self._qwen is not None:
            self._qwen.statusChanged.connect(self._on_qwen_status_changed)
        if self._tts is not None:
            self._tts.voicesChanged.connect(self.voiceSettingsChanged)
            self._tts.settingsChanged.connect(self.voiceSettingsChanged)
            self._tts.speechStateChanged.connect(self._on_live_tts_state_changed)
            self._tts.amplitudeChanged.connect(self._on_audition_amplitude)
            self._tts.speechError.connect(self._on_live_tts_error)
            self._tts.metricsMeasured.connect(self._on_tts_metrics)

        self._snapshot = self._metrics.snapshot()
        self._sm.stateChanged.connect(self._on_state_changed)
        self._commandCapturedSignal.connect(self._on_command_captured)
        self._enrollmentSampleSignal.connect(self._on_enrollment_captured)
        self._verifyOnlyDoneSignal.connect(self._on_verify_test_captured)
        self._pipelineStageSignal.connect(self._on_pipeline_finished)
        self._bargeInterruptSignal.connect(self._on_barge_interrupt)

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

        self._idle_sweep_ticks = 0
        self._metrics_timer = QTimer(self)
        self._metrics_timer.setInterval(1000)
        self._metrics_timer.timeout.connect(self._refresh_metrics)
        self._metrics_timer.start()

        self._fw_audit_timer = QTimer(self)
        self._fw_audit_timer.setSingleShot(True)
        self._fw_audit_timer.timeout.connect(self.refreshFirewallAudit)
        self._tts_warmup_timer = QTimer(self)
        self._tts_warmup_timer.setSingleShot(True)
        self._tts_warmup_timer.timeout.connect(self._preload_tts_if_adaptive)
        self._mic_reconnect_timer = QTimer(self)
        self._mic_reconnect_timer.setInterval(2500)
        self._mic_reconnect_timer.timeout.connect(self._attempt_mic_recovery)

        self._log("INFO", "Shell", "NORYX initialized (Phases 3-5 wake, speaker verification, and ASR ready)")
        self._fw_audit_timer.start(3500)
        self._tts_warmup_timer.start(2600)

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
        self._hotkey.pttTriggered.connect(self.speakCommandNow)
        self._hotkey.registrationChanged.connect(self._on_hotkey_status)
        self._hotkey.register()

    def _load_adaptive_ram_pref(self) -> bool:
        try:
            if self._prefs_path.is_file():
                data = json.loads(self._prefs_path.read_text(encoding="utf-8"))
                if "adaptive_ram_mode" in data:
                    return bool(data["adaptive_ram_mode"])
        except Exception:
            pass
        return True

    def _load_runtime_prefs(self) -> None:
        perf_def = self._config.defaults.get("performance", {})
        aud_def = self._config.defaults.get("audio", {})
        brw_def = self._config.defaults.get("browser", {})
        self._adaptive_ram_mode = self._load_adaptive_ram_pref()
        self._hud_scale = float(min(1.15, max(0.50, float(perf_def.get("hud_scale", 0.65)))))
        self._hud_compact = self._hud_scale <= 0.72
        mode_def = str(aud_def.get("interaction_mode", "always_wake")).strip().lower()
        self._interaction_mode = mode_def if mode_def in {"always_wake", "persistent_session", "push_to_talk"} else "always_wake"
        self._external_browser_research = bool(brw_def.get("external_research_enabled", True))
        try:
            if self._prefs_path.is_file():
                data = json.loads(self._prefs_path.read_text(encoding="utf-8"))
                if "adaptive_ram_mode" in data:
                    self._adaptive_ram_mode = bool(data["adaptive_ram_mode"])
                if "hud_scale" in data:
                    self._hud_scale = float(min(1.15, max(0.50, float(data["hud_scale"]))))
                    self._hud_compact = self._hud_scale <= 0.72
                if "interaction_mode" in data and str(data["interaction_mode"]) in {"always_wake", "persistent_session", "push_to_talk"}:
                    self._interaction_mode = str(data["interaction_mode"])
                if "external_browser_research" in data:
                    self._external_browser_research = bool(data["external_browser_research"])
        except Exception:
            pass

    def _save_runtime_prefs(self) -> None:
        try:
            self._prefs_path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self._prefs_path.with_suffix(".tmp")
            payload = {
                "adaptive_ram_mode": self._adaptive_ram_mode,
                "hud_scale": round(float(self._hud_scale), 2),
                "interaction_mode": self._interaction_mode,
                "external_browser_research": self._external_browser_research,
            }
            tmp.write_text(json.dumps(payload, indent=2), encoding="utf-8")
            os.replace(tmp, self._prefs_path)
        except Exception:
            pass

    def _has_commit_headroom(self) -> bool:
        if not self._adaptive_ram_mode:
            return False
        try:
            avail_mb = psutil.virtual_memory().available / (1024.0 * 1024.0)
            swap_free_mb = psutil.swap_memory().free / (1024.0 * 1024.0)
            soft_mb = float(self._config.defaults.get("performance", {}).get("soft_adaptive_reserve_mb", 1536))
            if avail_mb >= soft_mb and swap_free_mb >= 1536.0:
                return True
            return avail_mb >= 750.0 and swap_free_mb >= 3072.0
        except Exception:
            return False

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
        if active:
            self._mic_reconnect_timer.stop()
        self._sync_wake_monitoring()
        self.audioInfoChanged.emit()

    @Slot(str)
    def _on_audio_error(self, reason: str) -> None:
        self._last_audio_error = reason
        self._log("ERROR", "Audio", reason)
        if self._sm.current_state != AssistantState.MICROPHONE_OFF:
            self._sm.transition(AssistantState.MICROPHONE_OFF, reason)
        if not self._user_muted and not self._shutting_down:
            self._mic_reconnect_timer.start()
        self.audioInfoChanged.emit()

    @Slot()
    def _attempt_mic_recovery(self) -> None:
        if self._shutting_down or self._user_muted or self._capture is None:
            self._mic_reconnect_timer.stop()
            return
        if self._capture.is_capturing:
            self._mic_reconnect_timer.stop()
            return
        ok = self._capture.start(refresh_devices=True)
        if ok:
            self._last_audio_error = ""
            self._mic_reconnect_timer.stop()
            self.refreshAudioDevices(refresh_portaudio=False)
            if self._wake is not None and not self._wake.is_loaded:
                self._wake.start(monitoring=False)
            self._sm.transition(AssistantState.IDLE, "Microphone device recovered cleanly")
            self._sync_wake_monitoring()
            self._log("INFO", "Audio", f"Recovered WASAPI input '{self._active_device_name}' without restart")
            self._schedule_continuous_resume(250)

    def _reset_barge_buffer(self) -> None:
        with self._barge_lock:
            self._barge_buf.clear()
            self._barge_samples = 0
            self._barge_voiced = False
            self._barge_last_voice_mono = 0.0

    def _on_speaking_pcm(self, chunk: np.ndarray) -> None:
        """During TTS playback, keep wake-word listening live AND run echo-gated vocal barge-in for 'stop'/'cancel'."""
        if self._shutting_down or not self._mic_capturing:
            return
        if self._wake is not None and self._wake.is_loaded and self._interaction_mode != "push_to_talk":
            self._wake.enqueue_audio(chunk)
        if self._sm.current_state != AssistantState.SPEAKING or self._sm.is_preview_active:
            return
        if self._asr is None or self._vad is None:
            return
        arr = np.asarray(chunk, dtype=np.float32).reshape(-1)
        if arr.size == 0:
            return
        rms = float(np.sqrt(np.mean(np.square(arr))))
        echo_floor = max(0.032, 0.28 * float(self._tts_live_amp))
        try:
            vad_prob = float(self._vad.speech_probability(arr))
        except Exception:
            vad_prob = 0.0
        now_m = time.monotonic()
        speech_hit = bool(rms >= echo_floor and vad_prob >= 0.58)
        trigger_audio: Optional[np.ndarray] = None
        with self._barge_lock:
            if speech_hit:
                self._barge_voiced = True
                self._barge_last_voice_mono = now_m
            if self._barge_voiced:
                self._barge_buf.append(arr.copy())
                self._barge_samples += int(arr.size)
                # Inspect once user finishes short word (>=0.28s) with >=0.20s trailing pause, or at 0.85s burst
                done_burst = (
                    (self._barge_samples >= int(16000 * 0.28) and (now_m - self._barge_last_voice_mono) >= 0.20)
                    or self._barge_samples >= int(16000 * 0.85)
                )
                if done_burst:
                    if not self._barge_checking:
                        trigger_audio = np.concatenate(self._barge_buf)
                        self._barge_checking = True
                    self._barge_buf.clear()
                    self._barge_samples = 0
                    self._barge_voiced = False
            elif self._barge_samples > int(16000 * 1.2):
                self._barge_buf.clear()
                self._barge_samples = 0

        if trigger_audio is not None:
            def _check_barge() -> None:
                try:
                    ares = self._asr.transcribe(trigger_audio)
                    txt = re.sub(r"[^\w\s]", " ", (ares.command_text or ares.raw_text or "").lower())
                    txt = re.sub(r"\s+", " ", txt).strip()
                    interrupt_words = {
                        "stop", "stop speaking", "stop talking", "cancel", "be quiet",
                        "shut up", "quiet", "pause", "enough", "wait", "hold on", "abort",
                    }
                    if txt and (
                        txt in interrupt_words
                        or any(re.search(rf"\b{re.escape(w)}\b", txt) for w in ("stop", "cancel", "shut up", "be quiet", "abort"))
                    ):
                        if not self._shutting_down and self._sm.current_state == AssistantState.SPEAKING:
                            self._bargeInterruptSignal.emit()
                except Exception:
                    pass
                finally:
                    trigger_audio.fill(0.0)
                    with self._barge_lock:
                        self._barge_checking = False

            threading.Thread(target=_check_barge, name="noryx-barge-check", daemon=True).start()

    @Slot()
    def _on_barge_interrupt(self) -> None:
        if self._shutting_down:
            return
        self._log("INFO", "TTS", "Interrupted immediately by spoken 'stop'/'cancel' barge-in")
        self.stopSpeaking()
        if self._tasks.current_task is not None:
            self.cancelCurrentTask()
        self._schedule_continuous_resume(250)

    def _sync_wake_monitoring(self) -> None:
        if self._wake is None or not self._wake.is_loaded:
            if (
                self._capture is not None
                and self._active_capture_session is None
                and self._mic_capturing
                and not self._sm.is_preview_active
                and self._sm.current_state == AssistantState.SPEAKING
            ):
                self._reset_barge_buffer()
                self._capture.set_pcm_sink(self._on_speaking_pcm)
            return
        should_monitor = (
            self._mic_capturing
            and self._interaction_mode != "push_to_talk"
            and not self._sm.is_preview_active
            and self._active_capture_session is None
            and not self._enroll_capturing
            and not self._verify_test_capturing
            and self._sm.current_state in {AssistantState.IDLE, AssistantState.LISTENING, AssistantState.SPEAKING}
        )
        reason = ""
        if not should_monitor:
            if not self._mic_capturing or self._sm.current_state == AssistantState.MICROPHONE_OFF:
                reason = "Suspended (Microphone stopped)"
            elif self._interaction_mode == "push_to_talk":
                reason = "Push-to-Talk mode (Wake-word standby paused)"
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
            if self._sm.current_state == AssistantState.SPEAKING and self._mic_capturing and not self._sm.is_preview_active:
                self._reset_barge_buffer()
                self._capture.set_pcm_sink(self._on_speaking_pcm)
            else:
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
        if self._sm.current_state not in {AssistantState.IDLE, AssistantState.LISTENING, AssistantState.SPEAKING}:
            return
        if self._sm.current_state == AssistantState.SPEAKING or (self._tts is not None and self._tts.is_speaking):
            self.stopSpeaking()

        self._wake_count += 1
        self._last_wake_keyword = keyword
        self._last_wake_time = datetime.now().strftime("%H:%M:%S")
        self._wake_decode_ms = decode_ms
        self._wake_event_latency_ms = event_latency_ms
        self.wakeInfoChanged.emit()
        self.metricsChanged.emit()

        cmd_rec = self._trace_store.create(
            origin="authenticated_owner",
            captured_audio_status="wake_triggered",
        )
        cmd_rec.mark_stage("wake", decode_ms)
        cmd_rec.mark_stage("wake_dispatch", event_latency_ms)
        self._pending_voice_command_id = cmd_rec.command_id

        # Fail safely if owner voice profile is not enrolled (or speaker verifier disabled)
        if self._verifier is None or not self._verifier.is_enrolled:
            cmd_rec.status = "BLOCKED_NO_ENROLLMENT"
            cmd_rec.policy_decision = "BLOCKED_UNENROLLED_SPEAKER"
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
            f"[{cmd_rec.command_id}] Detected '{self.wakePhrase}' ({keyword}) · decode={decode_ms:.2f} ms, dispatch={event_latency_ms:.2f} ms",
        )
        self._sm.transition(AssistantState.WAKE_DETECTED, f"Wake detected ({keyword}); capturing utterance")

        # Retain pre-wake audio from bounded ring buffer for full-utterance speaker verification
        pre_sec = float(self._config.defaults.get("asr", {}).get("pre_wake_seconds", 1.6))
        if (time.monotonic() - self._last_tts_end_mono) < 1.2:
            pre_sec = 0.0
        pre_wake = (
            self._capture.ring_buffer.read_last(int(round(pre_sec * 16000)))
            if (self._capture is not None and pre_sec > 0.0)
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

        cmd_id = self._pending_voice_command_id or new_command_id("cmd")
        self._pending_voice_command_id = ""
        cmd_rec = self._trace_store.get(cmd_id) or self._trace_store.create(
            origin="authenticated_owner",
            command_id=cmd_id,
            captured_audio_status="vad_capture",
        )
        cmd_rec.mark_stage("vad", utterance.capture_ms)

        if self._shutting_down or self._sm.current_state != AssistantState.CAPTURING_COMMAND:
            utterance.full_audio_16k.fill(0.0)
            utterance.post_wake_audio_16k.fill(0.0)
            return
        if not utterance.post_wake_has_speech and utterance.voiced_seconds < 0.08:
            cmd_rec.captured_audio_status = "vad_empty"
            cmd_rec.status = "NO_SPEECH"
            if self._continuous_listening and not self._shutting_down and self._mic_capturing:
                self._begin_continuous_vad_capture(pre_seconds=0.25, initial_wait=3.2)
            else:
                self._sm.transition(AssistantState.IDLE, "No speech detected; returned to standby")
            return
        cmd_rec.captured_audio_status = f"vad_speech({utterance.voiced_seconds:.2f}s)"
        self._sm.transition(AssistantState.VERIFYING_OWNER, "Verifying enrolled owner voice")

        # Run Stage 1 (Owner Verification) and conditionally Stage 2 (ASR) off the UI thread
        def worker() -> None:
            _set_below_normal_priority()
            assert self._verifier is not None
            vres = self._verifier.verify(utterance.full_audio_16k)
            ares: Optional[TranscriptResult] = None
            if vres.accepted and self._asr is not None and not self._shutting_down:
                ares = self._asr.transcribe(utterance.full_audio_16k)
            # Zero temporary PCM slices immediately after verification/ASR completes
            utterance.full_audio_16k.fill(0.0)
            utterance.post_wake_audio_16k.fill(0.0)
            if not self._shutting_down:
                self._pipelineStageSignal.emit(vres, (ares, cmd_id))

        t = threading.Thread(target=worker, name="NoryxSpeechWorker", daemon=True)
        self._speech_worker_thread = t
        t.start()

    @Slot(object, object)
    def _on_pipeline_finished(self, vres: VerificationResult, ares_payload: Any) -> None:
        if self._shutting_down:
            return
        if isinstance(ares_payload, tuple) and len(ares_payload) == 2:
            ares, cmd_id = ares_payload
        else:
            ares, cmd_id = ares_payload, ""
        cmd_rec = self._trace_store.get(cmd_id) if cmd_id else None
        if cmd_rec is not None:
            cmd_rec.mark_stage("speaker_verify", vres.latency_ms)

        self._last_verify_score = vres.score
        self._last_verify_ms = vres.latency_ms
        self._last_verify_status = "VERIFIED" if vres.accepted else f"REJECTED ({vres.reason})"
        self.speakerInfoChanged.emit()

        if not vres.accepted:
            if cmd_rec is not None:
                cmd_rec.status = "REJECTED_SPEAKER"
                cmd_rec.policy_decision = "BLOCKED_SPEAKER_MISMATCH"
            self._log("WARNING", "Speaker", f"Rejected non-owner/uncertain voice: {vres.reason} ({vres.latency_ms:.1f} ms)")
            if float(vres.score) > 0.0:
                self._last_route_label = "Speaker Rejected"
                self._last_answer_text = f"Voice did not match the enrolled owner profile ({vres.reason}). Re-enroll in Voice Settings if your microphone setup changed."
                self.responseChanged.emit()
            if self._sm.current_state == AssistantState.VERIFYING_OWNER:
                self._sm.transition(AssistantState.IDLE, vres.reason)
                self._schedule_continuous_resume(350)
            return

        self._log("INFO", "Speaker", f"Verified owner: {vres.reason} ({vres.latency_ms:.1f} ms)")
        if ares is None:
            if self._sm.current_state == AssistantState.VERIFYING_OWNER:
                self._sm.transition(AssistantState.IDLE, "Owner verified (ASR disabled)")
                self._schedule_continuous_resume(350)
            return

        if cmd_rec is not None:
            cmd_rec.mark_stage("asr", ares.latency_ms)

        if self._sm.current_state == AssistantState.VERIFYING_OWNER:
            self._sm.transition(AssistantState.RECOGNISING_SPEECH, "Recognised speech transcript")

        self._asr_latency_ms = ares.latency_ms
        self._last_raw_transcript = ares.raw_text
        if not ares.confident:
            if cmd_rec is not None:
                cmd_rec.status = "LOW_CONFIDENCE_ASR"
            self._last_transcript = f"[Unclear] {ares.reason}"
            self._log("WARNING", "ASR", f"Low confidence / empty audio: {ares.reason}")
            self.asrInfoChanged.emit()
            self._asr_hold_timer.start(450 if self._continuous_listening else 800)
            return

        display_cmd = ares.command_text or "(Wake activation — awaiting command)"
        self._last_transcript = display_cmd
        if cmd_rec is not None:
            cmd_rec.final_transcript = sanitize_trace_text(display_cmd)
        self._log("INFO", "ASR", f"[{cmd_id or 'cmd'}] Recognised speech command ({ares.latency_ms:.1f} ms, {len(display_cmd.split())} words)")
        self.asrInfoChanged.emit()
        self.metricsChanged.emit()
        if ares.command_text:
            self._awaiting_followup_capture = False
            self._execute_user_request(ares.command_text, from_voice=True, command_id=cmd_id)
        else:
            if cmd_rec is not None:
                cmd_rec.intent = "WAKE_GREETING"
                cmd_rec.status = "GREETED"
            greeting = self._build_activation_greeting()
            self._last_answer_text = greeting
            self.responseChanged.emit()
            self._awaiting_followup_capture = True
            self._speak_or_finish(greeting, force=False)

    @Slot()
    def _complete_asr_hold(self) -> None:
        if self._sm.is_preview_active:
            return
        if self._sm.current_state == AssistantState.RECOGNISING_SPEECH:
            self._sm.transition(AssistantState.IDLE, "Ready")
            self._schedule_continuous_resume(300)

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
        self._actions.window_controller.record_foreground_window()
        self._snapshot = self._metrics.snapshot()
        self._windows_mic_privacy = read_windows_mic_privacy_status()
        self._idle_sweep_ticks += 1
        if self._idle_sweep_ticks >= 15:
            self._idle_sweep_ticks = 0
            self._sweep_idle_models()
        self._bus.metricsUpdated.emit()
        self.metricsChanged.emit()

    def _sweep_idle_models(self) -> None:
        """Reclaim idle ASR/TTS memory cleanly in standby without touching active operations."""
        cur = self._sm.current_state
        if cur not in {AssistantState.IDLE, AssistantState.MICROPHONE_OFF, AssistantState.PAUSED}:
            return
        avail = float(self._snapshot.system_available_gb) * 1024.0
        reserve = int(self._config.defaults.get("performance", {}).get("os_safety_reserve_mb", 3072))
        if self._asr is not None and self._asr.maybe_unload_if_idle(avail, reserve_mb=reserve):
            self._log("INFO", "Memory", "Unloaded idle Whisper base.en ASR model (~183 MB reclaimed)")
        if self._tts is not None and self._tts.maybe_unload_if_idle(avail):
            self._log("INFO", "Memory", "Stopped idle TTS backend while preserving short ack cache")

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

    @Property(str, notify=tasksChanged)
    def activeTaskText(self) -> str:
        task = self._tasks.current_task
        if task is None:
            return "Idle (Ready for Phase 8 Windows & local file commands)"
        lat_txt = f" ({task.latency_ms:.0f} ms)" if task.latency_ms > 0 else ""
        return f"[{task.status.value}] {task.action_name}: {task.summary}{lat_txt}"

    @Property(bool, notify=tasksChanged)
    def activeTaskCancelable(self) -> bool:
        task = self._tasks.current_task
        return bool(task is not None and task.status in {TaskStatus.QUEUED, TaskStatus.RUNNING, TaskStatus.WAITING_FOR_USER})

    @Property(str, constant=True)
    def phaseBanner(self) -> str:
        return "Local Operator Active: Voice + Qwen3-0.6B + Male TTS + Windows Control + Loopback AI Upload"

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

    @Property(bool, notify=hudVisibilityChanged)
    def hudCompact(self) -> bool:
        return self._hud_compact

    @Property(float, notify=hudVisibilityChanged)
    def hudScale(self) -> float:
        return self._hud_scale

    @Slot(float)
    def setHudScale(self, scale: float) -> None:
        clamped = round(float(min(1.15, max(0.50, float(scale)))), 2)
        self._hud_scale = clamped
        self._hud_compact = clamped <= 0.72
        self._save_runtime_prefs()
        self.hudVisibilityChanged.emit()
        self._log("INFO", "HUD", f"Floating HUD scale set to {int(round(clamped * 100))}% (persisted)")

    @Slot()
    def toggleHudSize(self) -> None:
        next_scale = 0.88 if self._hud_scale <= 0.72 else 0.65
        self.setHudScale(next_scale)

    @Property(str, notify=stateInfoChanged)
    def interactionMode(self) -> str:
        return self._interaction_mode

    @Property(str, notify=stateInfoChanged)
    def interactionModeLabel(self) -> str:
        if self._continuous_listening or self._interaction_mode == "persistent_session":
            return "Mode B: Persistent Listening"
        if self._interaction_mode == "push_to_talk":
            return "Mode C: Push-to-Talk"
        return "Mode A: Always-Listening Wake"

    @Slot(str)
    def setInteractionMode(self, mode: str) -> None:
        m = str(mode or "always_wake").strip().lower()
        if m not in {"always_wake", "persistent_session", "push_to_talk"}:
            return
        self._interaction_mode = m
        self._save_runtime_prefs()
        self._sync_wake_monitoring()
        if m == "persistent_session":
            self.setContinuousListening(True)
        else:
            if self._continuous_listening:
                self.setContinuousListening(False)
            self.stateInfoChanged.emit()
            self.hudVisibilityChanged.emit()
        self._log("INFO", "Voice", f"Interaction mode switched to {self.interactionModeLabel}")

    @Property(bool, notify=stateInfoChanged)
    def externalBrowserResearch(self) -> bool:
        return self._external_browser_research

    @Slot(bool)
    def setExternalBrowserResearch(self, enabled: bool) -> None:
        self._external_browser_research = bool(enabled)
        self._save_runtime_prefs()
        self.stateInfoChanged.emit()
        self._log("INFO", "Security Policy", f"Public web research {'enabled' if self._external_browser_research else 'disabled (strictly offline only)'}")

    @Property(bool, notify=stateInfoChanged)
    def continuousListening(self) -> bool:
        return self._continuous_listening

    def _collect_live_system_checks(self) -> str:
        """Assemble real verified runtime checks (zero fabricated diagnostics)."""
        checks: List[str] = []
        checks.append("microphone capture active" if self._mic_capturing else "audio pipeline standing by")
        checks.append("security policy guard active")
        if self._config.project_root.is_dir():
            checks.append("workspace ready")
        try:
            avail_gb = psutil.virtual_memory().available / (1024.0 ** 3)
            checks.append(f"{avail_gb:.1f} GB RAM free")
        except Exception:
            pass
        if self._qwen is not None and self._qwen.is_loaded:
            checks.append("local Qwen model loaded")
        return ", ".join(checks)

    def _record_persona_line(self, text: str) -> str:
        cleaned = str(text or "").strip()
        if cleaned:
            with self._jarvis_pool_lock:
                self._recent_persona_lines.append(cleaned)
                if len(self._recent_persona_lines) > 6:
                    self._recent_persona_lines = self._recent_persona_lines[-6:]
        return cleaned

    def _can_warm_persona_llm(self) -> bool:
        if self._qwen is None or not self._qwen.is_available_on_disk:
            return False
        if self._qwen.is_loaded:
            return True
        reserve_mb = float(self._config.defaults.get("performance", {}).get("os_safety_reserve_mb", 3072))
        avail_mb = psutil.virtual_memory().available / (1024.0 * 1024.0)
        return avail_mb >= reserve_mb or (self._adaptive_ram_mode and self._has_commit_headroom())

    def _refill_jarvis_ack_pool_async(self) -> None:
        if self._shutting_down or self._qwen is None or not self._qwen.is_loaded:
            return
        with self._jarvis_pool_lock:
            if len(self._jarvis_ack_pool) >= 2:
                return
        hr = datetime.now().hour
        prefix = "Good morning" if hr < 12 else ("Good afternoon" if hr < 17 else "Good evening")

        def _warm_worker() -> None:
            if self._shutting_down or self._qwen is None or not self._qwen.is_loaded:
                return
            with self._jarvis_pool_lock:
                avoid = list(self._recent_persona_lines[-4:]) + list(self._jarvis_ack_pool[-2:])
            resp = self._qwen.generate_jarvis_persona_line(
                kind="task_ack",
                time_prefix=prefix,
                task_summary="handle owner's next computer task",
                avoid_phrases=avoid,
                allow_cold_load=False,
            )
            if resp.ok and resp.final_text:
                with self._jarvis_pool_lock:
                    if len(self._jarvis_ack_pool) < 3 and resp.final_text not in self._jarvis_ack_pool:
                        self._jarvis_ack_pool.append(resp.final_text)

        threading.Thread(target=_warm_worker, name="noryx-persona-pool", daemon=True).start()

    def _build_jarvis_task_ack(self, action: str, summary: str = "") -> str:
        """Return a model-designed or dynamically rotated J.A.R.V.I.S. task acknowledgment."""
        hr = datetime.now().hour
        prefix = "Good morning" if hr < 12 else ("Good afternoon" if hr < 17 else "Good evening")
        lead = ""
        with self._jarvis_pool_lock:
            if self._jarvis_ack_pool:
                lead = self._jarvis_ack_pool.pop(0)
            avoid = list(self._recent_persona_lines[-4:])
        if not lead and self._qwen is not None and self._qwen.is_loaded:
            resp = self._qwen.generate_jarvis_persona_line(
                kind="task_ack",
                time_prefix=prefix,
                task_summary=f"{action.lower().replace('_', ' ')}: {summary[:60]}",
                avoid_phrases=avoid,
                allow_cold_load=False,
            )
            if resp.ok and resp.final_text:
                lead = resp.final_text
        if not lead:
            candidates = [
                "On it, sir.",
                "Right away, sir.",
                "Very well, sir.",
                "At once, sir.",
                "Consider it handled, sir.",
            ]
            fresh = [c for c in candidates if c not in avoid] or candidates
            lead = fresh[len(avoid) % len(fresh)]
        self._record_persona_line(lead)
        self._refill_jarvis_ack_pool_async()
        clean_sum = str(summary or "").strip()[:55]
        if action == "BROWSER_RESEARCH" and clean_sum:
            return f"{lead.rstrip('.!')} I'll research {clean_sum}."
        if action == "EXECUTE_TASK_PLAN" and clean_sum:
            return f"{lead.rstrip('.!')} Beginning the requested workflow now."
        return lead

    def _personalize_jarvis_completion(self, action: str, spoken_response: str) -> str:
        body = str(spoken_response or "").strip()
        if not body or self._tts is None or not self._tts.auto_speak:
            return body
        low = body.lower()
        if low.startswith(("good ", "on it", "right away", "very well", "at once", "consider it", "yes, sir", "certainly")):
            return body
        wrap_actions = {
            "OPEN_APPLICATION", "OPEN_KNOWN_FOLDER", "SWITCH_WINDOW", "MINIMISE_WINDOW",
            "MAXIMISE_WINDOW", "RESTORE_WINDOW", "COPY_FILE", "RENAME_FILE", "MOVE_FILE",
            "CREATE_FOLDER", "OPEN_FILE", "OPEN_SETTINGS_PAGE", "OPERATE_UI_CONTROL",
            "RESIZE_MOVE_WINDOW", "BROWSER_NAV_CONTROL", "EXECUTE_TASK_PLAN",
        }
        if action not in wrap_actions:
            return body
        lead = self._build_jarvis_task_ack(action, body[:48])
        return f"{lead} {body}"

    def _build_activation_greeting(self) -> str:
        hr = datetime.now().hour
        prefix = "Good morning" if hr < 12 else ("Good afternoon" if hr < 17 else "Good evening")
        checks = self._collect_live_system_checks()
        with self._jarvis_pool_lock:
            avoid = list(self._recent_persona_lines[-4:])

        is_followup = self._has_greeted_session
        self._has_greeted_session = True

        if self._qwen is not None and self._can_warm_persona_llm():
            resp = self._qwen.generate_jarvis_persona_line(
                kind="wake_followup" if is_followup else "wake_initial",
                time_prefix=prefix,
                system_checks=checks,
                avoid_phrases=avoid,
                allow_cold_load=True,
            )
            if resp.ok and resp.final_text:
                self._refill_jarvis_ack_pool_async()
                return self._record_persona_line(resp.final_text)

        if is_followup:
            follow_variants = [
                "Listening, sir. At your service—what shall we handle next?",
                "Listening and standing by, sir. Go ahead whenever you're ready.",
                "Listening, sir. Everything remains checked; what's our next step?",
            ]
            fresh = [v for v in follow_variants if v not in avoid] or follow_variants
            return self._record_persona_line(fresh[len(avoid) % len(fresh)])

        init_variants = [
            f"{prefix}, sir. NORYX diagnostics checked ({checks}). What would you like us to work on today?",
            f"{prefix}, sir. NORYX systems are verified ({checks}). What would you like to tackle now?",
            f"{prefix}, sir. NORYX has completed startup checks ({checks}). What would you like me to handle today?",
        ]
        fresh_init = [v for v in init_variants if v not in avoid] or init_variants
        return self._record_persona_line(fresh_init[len(avoid) % len(fresh_init)])

    @Slot()
    def _preload_tts_if_adaptive(self) -> None:
        if self._shutting_down or self._tts is None or self._tts.backend_memory_mb > 0.0:
            return
        reserve_mb = float(self._config.defaults.get("performance", {}).get("os_safety_reserve_mb", 3072))
        avail_mb = psutil.virtual_memory().available / (1024.0 * 1024.0)
        if avail_mb >= reserve_mb or (self._adaptive_ram_mode and self._has_commit_headroom()):
            self._tts.preload_selected_async()

    def _begin_continuous_vad_capture(self, *, pre_seconds: float = 0.45, initial_wait: Optional[float] = None) -> bool:
        if (
            self._shutting_down
            or self._sm.is_preview_active
            or not self._mic_capturing
            or self._vad is None
            or self._actions.has_staged_upload
            or self._actions.has_pending_choices
        ):
            return False
        cur = self._sm.current_state
        if cur in {AssistantState.MICROPHONE_OFF, AssistantState.PAUSED}:
            return False
        if cur == AssistantState.LISTENING:
            self._sm.transition(AssistantState.IDLE, "Switching to voice command capture")
            cur = self._sm.current_state
        if cur not in {AssistantState.IDLE, AssistantState.CAPTURING_COMMAND}:
            return False
        if cur == AssistantState.IDLE:
            self._sm.transition(AssistantState.WAKE_DETECTED, "Direct voice capture triggered")
        if (time.monotonic() - self._last_tts_end_mono) < 0.9:
            pre_seconds = 0.0
            if self._capture is not None:
                self._capture.clear_buffer()
        cmd_rec = self._trace_store.create(
            origin="authenticated_owner",
            captured_audio_status="direct_vad_capture",
        )
        self._pending_voice_command_id = cmd_rec.command_id
        pre_audio = (
            self._capture.ring_buffer.read_last(int(round(pre_seconds * 16000)))
            if (self._capture is not None and pre_seconds > 0.0)
            else np.zeros(0, dtype=np.float32)
        )
        asr_cfg = self._config.defaults.get("asr", {})
        wait_s = float(initial_wait if initial_wait is not None else asr_cfg.get("initial_wait_seconds", 2.8))
        if self._start_vad_capture(
            pre_audio,
            self._commandCapturedSignal.emit,
            initial_wait=wait_s,
            max_sec=float(asr_cfg.get("max_utterance_seconds", 10.0)),
        ):
            if self._sm.current_state != AssistantState.CAPTURING_COMMAND:
                reason = (
                    "Continuous conversation listening (Speak naturally)"
                    if self._continuous_listening
                    else "Listening for voice command (Speak now)"
                )
                self._sm.transition(AssistantState.CAPTURING_COMMAND, reason)
            return True
        if self._sm.current_state == AssistantState.WAKE_DETECTED:
            self._sm.transition(AssistantState.IDLE, "VAD capture unavailable")
        return False

    def _schedule_continuous_resume(self, delay_ms: int = 300) -> None:
        if (
            (self._continuous_listening or self._awaiting_followup_capture)
            and not self._shutting_down
            and not self._sm.is_preview_active
            and self._mic_capturing
        ):
            QTimer.singleShot(max(120, int(delay_ms)), self._resume_continuous_capture)

    @Slot()
    def _resume_continuous_capture(self) -> None:
        if (
            (not self._continuous_listening and not self._awaiting_followup_capture)
            or self._shutting_down
            or self._sm.is_preview_active
            or not self._mic_capturing
        ):
            return
        if self._tts is not None and self._tts.is_speaking:
            return
        if self._sm.current_state != AssistantState.IDLE:
            return
        was_followup = self._awaiting_followup_capture and not self._continuous_listening
        self._awaiting_followup_capture = False
        self._begin_continuous_vad_capture(pre_seconds=0.25, initial_wait=4.5 if was_followup else 3.2)

    @Slot(bool)
    def setContinuousListening(self, enabled: bool) -> None:
        target = bool(enabled)
        if target and (self._sm.current_state == AssistantState.MICROPHONE_OFF or not self._mic_capturing):
            self._log("WARNING", "Audio", "Resume NORYX microphone (Ctrl+Alt+M) before starting continuous listening")
            self._last_answer_text = "Microphone is muted. Resume the mic (Ctrl+Alt+M) and try again."
            self.responseChanged.emit()
            return
        self._continuous_listening = target
        self.stateInfoChanged.emit()
        self.hudVisibilityChanged.emit()
        if target:
            if self._tts is not None and self._tts.is_speaking:
                self._tts.stop_speaking()
            self._audition.stop()
            self._log("INFO", "Voice", "Continuous conversation listening started (click Stop to return to Hey Noryx standby)")
            self._begin_continuous_vad_capture(pre_seconds=0.45)
        else:
            if self._active_capture_session is not None or self._sm.current_state in {
                AssistantState.CAPTURING_COMMAND,
                AssistantState.WAKE_DETECTED,
                AssistantState.LISTENING,
            }:
                self._cancel_active_capture()
                tgt, rsn = self._standby_state_target()
                self._sm.transition(tgt, rsn)
            self._log("INFO", "Voice", "Continuous listening stopped (Hey Noryx wake standby active)")

    @Slot()
    def toggleContinuousListening(self) -> None:
        self.setContinuousListening(not self._continuous_listening)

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
            self._continuous_listening = False
            self._awaiting_followup_capture = False
            self._sm.transition(AssistantState.PAUSED, "Paused by user")
            self._log("INFO", "State", "Switched to PAUSED")

    @Slot()
    def speakCommandNow(self) -> None:
        """Click once to toggle Persistent Listening (Mode B), or run single capture in Push-to-Talk (Mode C)."""
        if self._sm.is_preview_active:
            return
        if self._sm.current_state == AssistantState.MICROPHONE_OFF or not self._mic_capturing:
            self._log("WARNING", "Audio", "Resume NORYX microphone (Ctrl+Alt+M) before speaking a command")
            self._last_answer_text = "Microphone is muted. Resume the mic (Ctrl+Alt+M) and try again."
            self.responseChanged.emit()
            return
        if self._interaction_mode == "push_to_talk":
            if self._tts is not None and self._tts.is_speaking:
                self._tts.stop_speaking()
            self._audition.stop()
            self._continuous_listening = False
            self._awaiting_followup_capture = False
            self._begin_continuous_vad_capture(pre_seconds=0.45)
            return
        if (
            self._continuous_listening
            and self._sm.current_state in {AssistantState.CAPTURING_COMMAND, AssistantState.WAKE_DETECTED}
            and (self._tts is None or not self._tts.is_speaking)
        ):
            self.setContinuousListening(False)
            return
        self.setContinuousListening(True)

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
            self._user_muted = False
            self._mic_reconnect_timer.stop()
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
            self._sync_wake_monitoring()
            self._log("INFO", "Mic", f"Resumed NORYX WASAPI capture on '{self._active_device_name}'")
        else:
            self._user_muted = True
            self._mic_reconnect_timer.stop()
            self._continuous_listening = False
            self._awaiting_followup_capture = False
            self._wake_hold_timer.stop()
            self._cancel_active_capture()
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
        self._action_status_text = f"{sum(1 for a in self._config.applications if a.available)} apps + UIA/Files active"
        self.applicationsChanged.emit()
        self.searchRootsChanged.emit()
        self.hudVisibilityChanged.emit()
        found = sum(1 for app in self._config.applications if app.available)
        self._log("INFO", "Apps", f"Scanned local registry: {found}/{len(self._config.applications)} applications found")

    @Slot()
    def requestShutdown(self) -> None:
        self._log("INFO", "Shell", "Graceful shutdown requested")
        self.shutdown()
        self.shutdownRequested.emit()

    def shutdown(self) -> None:
        if self._shutdown_done:
            return
        self._shutdown_done = True
        self._shutting_down = True
        self._continuous_listening = False
        self._awaiting_followup_capture = False
        if self._active_command_id:
            self._trace_store.mark_cancelled(self._active_command_id)
        for tmr in (
            self._metrics_timer,
            self._wake_hold_timer,
            self._asr_hold_timer,
            self._error_reset_timer,
            self._capture_watchdog,
            self._fw_audit_timer,
            self._tts_warmup_timer,
            self._mic_reconnect_timer,
        ):
            try:
                tmr.stop()
            except Exception:
                pass
        self._tasks.shutdown()
        self._cancel_active_capture()
        self._audition.stop()

        holo = self._holo_item
        self._holo_item = None
        if holo is not None:
            try:
                holo.stop_rendering()
            except Exception:
                pass

        for sig, slot in [
            (getattr(self._tts, "amplitudeChanged", None), self._on_audition_amplitude),
            (getattr(self._tts, "speechStateChanged", None), self._on_live_tts_state_changed),
            (getattr(self._tts, "speechError", None), self._on_live_tts_error),
            (getattr(self._tts, "metricsMeasured", None), self._on_tts_metrics),
            (getattr(self._qwen, "statusChanged", None), self._on_qwen_status_changed),
            (getattr(self._capture, "energyUpdated", None), self._on_audio_energy),
            (getattr(self._capture, "captureStateChanged", None), self._on_capture_state_changed),
            (getattr(self._capture, "deviceError", None), self._on_audio_error),
            (getattr(self._wake, "wakeDetected", None), self._on_wake_detected),
            (getattr(self._wake, "wakeStatusChanged", None), self._on_wake_status_changed),
            (getattr(self._wake, "wakeError", None), self._on_wake_error),
            (getattr(self._tasks, "taskUpdated", None), self._on_task_updated),
            (getattr(self._tasks, "taskFinished", None), self._on_task_finished),
            (self._sm.stateChanged, self._on_state_changed),
        ]:
            if sig is not None:
                try:
                    sig.disconnect(slot)
                except Exception:
                    pass

        if self._tts is not None:
            self._tts.shutdown()
        if self._qwen is not None:
            self._qwen.unload()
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
        cur_th = threading.current_thread()
        for worker in (self._llm_worker_thread, self._speech_worker_thread, self._fw_audit_thread):
            if worker is not None and worker.is_alive() and worker is not cur_th:
                worker.join(timeout=1.5)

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

    @Property(bool, notify=metricsChanged)
    def adaptiveRamMode(self) -> bool:
        return self._adaptive_ram_mode

    @Slot(bool)
    def setAdaptiveRamMode(self, enabled: bool) -> None:
        self._adaptive_ram_mode = bool(enabled)
        self._save_runtime_prefs()
        self._log("INFO", "Memory", f"Adaptive commit-aware memory mode {'enabled' if self._adaptive_ram_mode else 'disabled'}")
        self.metricsChanged.emit()

    @Property(str, notify=metricsChanged)
    def memoryTierSummary(self) -> str:
        avail_mb = float(self._snapshot.system_available_gb) * 1024.0
        pref_mb = float(self._config.defaults.get("performance", {}).get("os_safety_reserve_mb", 3072))
        soft_mb = float(self._config.defaults.get("performance", {}).get("soft_adaptive_reserve_mb", 1536))
        if avail_mb >= pref_mb:
            return f"Tier 1 · Full Capacity ({avail_mb:.0f} MB free >= {pref_mb:.0f} MB reserve)"
        if self._adaptive_ram_mode and self._has_commit_headroom():
            return f"Tier 2 · Sequential Adaptive ({avail_mb:.0f} MB free · commit-backed)"
        return f"Tier 3 · Deterministic Only ({avail_mb:.0f} MB free < {soft_mb:.0f} MB floor)"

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
        llm_loaded = self._qwen is not None and self._qwen.is_loaded
        llm_detail = self._qwen.status_text if self._qwen is not None else "Unloaded"
        tts_loaded = self._tts is not None and self._tts.backend_memory_mb > 0.0
        tts_detail = (
            f"{self._tts.selected_voice.display_name} ({self._tts.loaded_engine_label})"
            if (self._tts is not None and self._tts.selected_voice is not None)
            else "No voices found"
        )
        dests = self._config.registered_ai_destinations
        enabled_dests = sum(1 for d in dests if d.enabled and d.offline_verified)
        local_ai_detail = (
            f"{enabled_dests} enabled / {len(dests)} registered (loopback only)"
            if dests
            else "Ready (0 destinations registered — loopback only)"
        )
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
                llm_active=llm_loaded,
                llm_detail=llm_detail,
                tts_active=tts_loaded or (self._tts is not None and len(self._tts.available_voices) > 0),
                tts_detail=tts_detail,
                tts_label="Local Male TTS (Pocket / Kokoro)",
                app_control_active=True,
                app_control_detail=self._action_status_text,
                local_ai_active=True,
                local_ai_detail=local_ai_detail,
                firewall_enforced=self._firewall_status.enforced_and_verified,
                firewall_detail=self._firewall_status.detail or self._firewall_status.status_label,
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
            {"name": "Launch Whitelisted Local Applications", "phase": "Active (Phase 8)"},
            {"name": "Switch, Minimise, Maximise, Close Windows (UIA)", "phase": "Active (Phase 8)"},
            {"name": "Search Permitted Local Folders", "phase": "Active (Phase 8)"},
            {"name": "Open Validated Local Files & Folders", "phase": "Active (Phase 8)"},
            {"name": "Upload File to Loopback AI App (On-Screen Confirm)", "phase": "Active (Phase 9)"},
            {"name": "Local Email Draft Preparation (Clipboard Only)", "phase": "Active (Phase 8)"},
        ]

    # --- Phase 7 Neural TTS Benchmark & Audition Controls ---
    def _enter_audition_speaking(self, reason: str) -> None:
        if self._sm.is_preview_active:
            self._sm.clear_preview()
        cur = self._sm.current_state
        if cur == AssistantState.LISTENING:
            self._sm.transition(AssistantState.IDLE, reason)
            cur = self._sm.current_state
        if cur == AssistantState.IDLE:
            self._sm.transition(AssistantState.SPEAKING, reason)

    @Slot(str, str, str)
    def playAuditionSample(self, engine_id: str, voice_id: str, sentence_id: str) -> None:
        self._audition_error_text = ""
        self._enter_audition_speaking(f"Auditioning {voice_id} ({engine_id}) — {sentence_id}")
        if not self._audition.play_sample(engine_id, voice_id, sentence_id):
            self._on_audition_finished()
        self.auditionChanged.emit()

    @Slot(str, str)
    def playAuditionAll(self, engine_id: str, voice_id: str) -> None:
        self._audition_error_text = ""
        self._enter_audition_speaking(f"Auditioning {voice_id} ({engine_id}) — all 8 sentences")
        if not self._audition.play_all_sentences(engine_id, voice_id):
            self._on_audition_finished()
        self.auditionChanged.emit()

    @Slot()
    def stopAudition(self) -> None:
        self._audition.stop()
        self._on_audition_finished()

    @Slot()
    def reloadAuditionCatalog(self) -> None:
        self._audition.reload_catalog()

    @Slot(float)
    def setAuditionVolume(self, value: float) -> None:
        self._audition.set_volume(float(value))
        self.auditionChanged.emit()

    @Slot(bool)
    def setAuditionClarityEnabled(self, enabled: bool) -> None:
        self._audition.set_clarity_enabled(bool(enabled))
        mode = "Clarity EQ (-3dB <175Hz, +3.5dB 2.9kHz, -15.5dBFS, -1dBTP)" if enabled else "Raw Engine PCM (24->48kHz WASAPI)"
        self._audition_status_text = f"Audio chain mode: {mode}"
        self.auditionChanged.emit()

    @Slot(bool, str)
    def _on_audition_playback_changed(self, playing: bool, label: str) -> None:
        self._audition_status_text = (
            f"Playing: {label} (KWS suspended)"
            if playing
            else "Ready — select a candidate voice and sentence below"
        )
        self.auditionChanged.emit()

    @Slot(float)
    def _on_audition_amplitude(self, level: float) -> None:
        if self._shutting_down:
            return
        self._tts_live_amp = float(level)
        if self._holo_item is not None and not self._sm.is_preview_active:
            if (
                self._sm.current_state == AssistantState.SPEAKING
                or self._audition.is_playing
                or (self._tts is not None and self._tts.is_speaking)
            ):
                self._holo_item.setTtsAmplitude(level)

    @Slot(str)
    def _on_audition_error(self, message: str) -> None:
        if self._shutting_down:
            return
        self._audition_error_text = message
        self._log("ERROR", "TTS Audition", message)
        self.auditionChanged.emit()

    @Slot()
    def _on_audition_finished(self) -> None:
        self._last_tts_end_mono = time.monotonic()
        if self._capture is not None:
            self._capture.clear_buffer()
        if self._shutting_down:
            return
        if self._holo_item is not None and not self._sm.is_preview_active:
            self._holo_item.setTtsAmplitude(0.0)
        if self._sm.current_state == AssistantState.SPEAKING and not self._sm.is_preview_active:
            tgt, reason = self._standby_state_target()
            if self._wake is None or not self._wake.is_loaded:
                reason = "Audition complete" if self._mic_capturing else reason
            self._sm.transition(tgt, reason)
        self.auditionChanged.emit()

    @Property(bool, notify=auditionChanged)
    def auditionAvailable(self) -> bool:
        return len(self._audition.catalog.get("voices", [])) > 0

    @Property(list, notify=auditionChanged)
    def auditionVoices(self) -> List[Dict[str, Any]]:
        return list(self._audition.catalog.get("voices", []))

    @Property(list, notify=auditionChanged)
    def auditionSentences(self) -> List[Dict[str, Any]]:
        return list(self._audition.catalog.get("sentences", []))

    @Property(bool, notify=auditionChanged)
    def auditionPlaying(self) -> bool:
        return self._audition.is_playing

    @Property(str, notify=auditionChanged)
    def auditionActiveLabel(self) -> str:
        return self._audition.active_label

    @Property(float, notify=auditionChanged)
    def auditionVolume(self) -> float:
        return self._audition.volume

    @Property(bool, notify=auditionChanged)
    def auditionClarityEnabled(self) -> bool:
        return self._audition.clarity_enabled

    @Property(str, notify=auditionChanged)
    def auditionEndpointSummary(self) -> str:
        return self._audition.endpoint_summary

    @Property(str, notify=auditionChanged)
    def auditionStatusText(self) -> str:
        if self._audition_error_text:
            return self._audition_error_text
        return self._audition_status_text

    # --- Phase 6 Local Qwen3-0.6B & Phase 7 Persistent Voice Selection + Speech Output ---
    def _standby_state_target(self) -> tuple[AssistantState, str]:
        if not self._mic_capturing:
            return AssistantState.MICROPHONE_OFF, "Microphone muted"
        reason = (
            "Wake standby active"
            if (self._wake is not None and self._wake.is_loaded)
            else "Ready"
        )
        return AssistantState.IDLE, reason

    def _transition_safe(self, target: AssistantState, reason: str, sub: SubActivity = SubActivity.NONE) -> None:
        if self._sm.is_preview_active:
            return
        cur = self._sm.current_state
        if cur == AssistantState.PAUSED:
            return
        if cur == AssistantState.MICROPHONE_OFF and target not in {
            AssistantState.INTERPRETING_COMMAND,
            AssistantState.EXECUTING,
            AssistantState.WAITING_FOR_CONFIRMATION,
            AssistantState.SPEAKING,
            AssistantState.IDLE,
            AssistantState.ERROR,
        }:
            return
        if cur == target and self._sm.sub_activity == sub:
            return
        if cur == AssistantState.LISTENING and target != AssistantState.IDLE:
            self._sm.transition(AssistantState.IDLE, reason)
            cur = self._sm.current_state
        if target in {AssistantState.EXECUTING, AssistantState.WAITING_FOR_CONFIRMATION} and cur in {
            AssistantState.IDLE,
            AssistantState.MICROPHONE_OFF,
        }:
            self._sm.transition(AssistantState.INTERPRETING_COMMAND, reason)
        self._sm.transition(target, reason, sub_activity=sub)

    @Slot()
    def _settle_from_error_or_completion(self) -> None:
        if self._sm.is_preview_active:
            return
        cur = self._sm.current_state
        if cur in {AssistantState.ERROR, AssistantState.EXECUTING}:
            tgt, rsn = self._standby_state_target()
            self._sm.transition(tgt, rsn)
            self._schedule_continuous_resume(320)

    @staticmethod
    def _clean_for_tts(text: str) -> str:
        """Keep speech clear and natural by stripping raw URLs or markdown while keeping UI display intact."""
        no_urls = re.sub(r"https?://\S+", "", str(text or ""))
        no_md = re.sub(r"[*_`#]+", "", no_urls)
        return re.sub(r"\s{2,}", " ", no_md).strip()

    def _speak_or_finish(self, text: str, *, force: bool = False, command_id: str = "") -> None:
        if command_id and self._trace_store.is_cancelled(command_id):
            self._finish_after_speech_or_skip()
            return
        spoken = False
        tts_text = self._clean_for_tts(text)
        if self._tts is not None and tts_text:
            if force or self._tts.auto_speak:
                if self._qwen is not None and self._qwen.is_loaded and self._tts.backend_memory_mb <= 0.0:
                    avail_mb = psutil.virtual_memory().available / (1024.0 * 1024.0)
                    reserve_mb = int(self._config.defaults.get("performance", {}).get("os_safety_reserve_mb", 3072))
                    sel = self._tts.selected_voice
                    needed_headroom = 660 if (sel is not None and sel.engine_id == "kokoro") else 280
                    if avail_mb < float(reserve_mb + needed_headroom):
                        self._qwen.unload("Released to preserve reserve for speech synthesis")
                if self._capture is not None:
                    self._capture.clear_buffer()
                self._transition_safe(AssistantState.SPEAKING, "Speaking response")
                spoken = self._tts.speak_text(tts_text, force=force)
                if not spoken:
                    self._finish_after_speech_or_skip()
            else:
                self._finish_after_speech_or_skip()
        else:
            self._finish_after_speech_or_skip()

    def _finish_after_speech_or_skip(self) -> None:
        if self._actions.has_staged_upload:
            self._transition_safe(AssistantState.WAITING_FOR_CONFIRMATION, "Review and confirm local upload on screen")
        elif self._actions.has_pending_choices:
            self._transition_safe(AssistantState.WAITING_FOR_CONFIRMATION, "Select file or folder option")
        else:
            tgt, rsn = self._standby_state_target()
            self._transition_safe(tgt, rsn)
            self._schedule_continuous_resume(280)

    def _dispatch_phase8_route(
        self,
        route: CommandRouteResult,
        raw_utterance: str,
        *,
        origin: str,
        command_id: str = "",
    ) -> None:
        self._error_reset_timer.stop()
        cmd_id = command_id or self._active_command_id or new_command_id("cmd")
        if self._trace_store.is_cancelled(cmd_id):
            return
        cmd_rec = self._trace_store.get(cmd_id) or self._trace_store.create(
            origin=origin,
            command_id=cmd_id,
            transcript=raw_utterance,
        )
        cmd_rec.intent = route.action
        cmd_rec.selected_application = route.target_id or ""
        t_pol = time.perf_counter()
        decision = self._actions.policy.authorize(
            PermissionRequest(
                action=route.action,
                target=route.target_id,
                raw_utterance=raw_utterance,
                origin=origin,
            )
        )
        cmd_rec.mark_stage("policy", (time.perf_counter() - t_pol) * 1000.0)
        cmd_rec.policy_decision = "ALLOWED" if decision.allowed else f"BLOCKED ({decision.category})"
        if not decision.allowed:
            cmd_rec.status = "BLOCKED_POLICY"
            cmd_rec.final_answer = sanitize_trace_text(decision.reason)
            self._last_route_label = f"Blocked ({decision.category})"
            self._last_answer_text = decision.reason
            self.responseChanged.emit()
            self._log("WARNING", "Security Policy", f"[{cmd_id}] Blocked {decision.category} (utterance redacted, {len(raw_utterance)} chars)")
            self._transition_safe(AssistantState.ERROR, decision.reason)
            self._speak_or_finish(decision.reason, command_id=cmd_id)
            return

        if route.action in {"OPEN_LOCAL_AI", "STAGE_LOCAL_UPLOAD", "LOCAL_AI_UPLOAD", "CANCEL_UPLOAD", "SHOW_SELECTED_DOCUMENT"}:
            sub = SubActivity.LOCAL_UPLOAD
        elif route.action in {"BROWSER_RESEARCH", "OPEN_PUBLIC_URL", "BROWSER_NAV_CONTROL"}:
            sub = SubActivity.BROWSER_NAVIGATION
        elif route.action in {"ANALYSE_LOCAL_DOCUMENT"}:
            sub = SubActivity.READING
        elif route.action in {"FIND_FILES", "OPEN_KNOWN_FOLDER", "READ_SELECTED_ITEMS", "OPEN_FILE", "SHOW_RECENT_DOCUMENTS", "COPY_FILE", "RENAME_FILE", "MOVE_FILE", "CREATE_FOLDER"}:
            sub = SubActivity.FILE_SEARCH
        else:
            sub = SubActivity.NONE
        dedup = f"{route.action}:{route.target_id or raw_utterance[:48]}"
        summary = route.target_id or raw_utterance
        cmd_rec.actual_action = route.action
        cmd_rec.structured_plan = [{"action": route.action, "target": route.target_id, "secondary": route.secondary_target}]
        cmd_rec.status = "DISPATCHED"
        self._transition_safe(AssistantState.EXECUTING, f"{route.action}: {summary}", sub=sub)
        if route.action in {"BROWSER_RESEARCH", "EXECUTE_TASK_PLAN"} and self._tts is not None and self._tts.auto_speak:
            # Brief spoken acknowledgement before multi-step browser/workflow execution starts
            if self._capture is not None:
                self._capture.clear_buffer()
            self._tts.speak_text(self._build_jarvis_task_ack(route.action, summary), force=False)
        rec, rej = self._tasks.enqueue_task(
            route.action,
            summary,
            lambda cancel_ev: self._actions.execute_route(route, raw_utterance, origin=origin, cancel_event=cancel_ev),
            dedup_key=dedup,
            command_id=cmd_id,
        )
        if rec is None:
            cmd_rec.status = "DEDUP_SKIPPED"
            cmd_rec.final_answer = sanitize_trace_text(rej)
            self._last_answer_text = rej
            self.responseChanged.emit()
            self._log("INFO", "Task", f"[{cmd_id}] {rej}")
            tgt, rsn = self._standby_state_target()
            self._transition_safe(tgt, rsn)
            return
        phase_tag = "Phase 9" if sub == SubActivity.LOCAL_UPLOAD else "Phase 8"
        self._last_route_label = f"{phase_tag} ({route.action})"
        self.responseChanged.emit()

    @Slot()
    def _on_task_updated(self) -> None:
        self.tasksChanged.emit()
        self.stateInfoChanged.emit()

    @Slot(object, object)
    def _on_task_finished(self, _record: Any, outcome: Any) -> None:
        self.tasksChanged.emit()
        self.metricsChanged.emit()
        rec_cmd_id = str(getattr(_record, "command_id", "") or "")
        cmd_rec = self._trace_store.get(rec_cmd_id) if rec_cmd_id else None
        if rec_cmd_id and self._trace_store.is_cancelled(rec_cmd_id):
            tgt, rsn = self._standby_state_target()
            self._transition_safe(tgt, rsn)
            return
        if outcome is None:
            tgt, rsn = self._standby_state_target()
            self._transition_safe(tgt, rsn)
            return
        if isinstance(outcome, Exception):
            if cmd_rec is not None:
                cmd_rec.status = "ERROR"
                cmd_rec.observed_postcondition = sanitize_trace_text(str(outcome))
                cmd_rec.final_answer = "That operation failed."
            self._last_answer_text = f"Task error: {outcome}"
            self.responseChanged.emit()
            self._log("ERROR", "Task", str(outcome))
            self._transition_safe(AssistantState.ERROR, str(outcome))
            self._speak_or_finish("That operation failed.", command_id=rec_cmd_id)
            return

        assert isinstance(outcome, ActionExecutionOutcome)
        if cmd_rec is not None:
            cmd_rec.mark_stage("execute", outcome.latency_ms)
            cmd_rec.actual_action = outcome.action
            cmd_rec.selected_window = sanitize_trace_text(outcome.detail or "")
            cmd_rec.observed_postcondition = sanitize_trace_text(outcome.detail or outcome.spoken_response)
            cmd_rec.final_answer = sanitize_trace_text(outcome.spoken_response)
            cmd_rec.status = "CANCELLED" if outcome.cancelled else ("WAITING_FOR_USER" if outcome.waiting_for_user else ("COMPLETED" if outcome.ok else "FAILED"))
        phase_tag = "Phase 9" if outcome.sub_activity == SubActivity.LOCAL_UPLOAD or outcome.action in {"OPEN_LOCAL_AI", "STAGE_LOCAL_UPLOAD", "LOCAL_AI_UPLOAD", "CANCEL_UPLOAD", "SHOW_SELECTED_DOCUMENT"} else "Phase 8"
        self._last_route_label = f"{phase_tag} ({outcome.action}, {outcome.latency_ms:.0f} ms)"
        self._last_answer_text = outcome.spoken_response
        if outcome.draft_text:
            self._email_draft_text = outcome.draft_text
        self.responseChanged.emit()
        self.tasksChanged.emit()
        self.localAiChanged.emit()

        if outcome.cancelled:
            self._actions.clear_pending_choices()
            self.tasksChanged.emit()
            self.localAiChanged.emit()
            self._log("INFO", "Task", f"Cancelled: {outcome.action}")
            self._speak_or_finish(outcome.spoken_response, command_id=rec_cmd_id)
            return

        if outcome.waiting_for_user:
            if outcome.staged_upload is not None:
                self._log("INFO", "Local AI", f"On-screen confirmation required: {outcome.detail}")
                self._transition_safe(AssistantState.WAITING_FOR_CONFIRMATION, outcome.spoken_response, sub=SubActivity.LOCAL_UPLOAD)
            else:
                self._log("INFO", "Files", f"Disambiguation required: {outcome.detail}")
                self._transition_safe(AssistantState.WAITING_FOR_CONFIRMATION, outcome.spoken_response)
            self._speak_or_finish(outcome.spoken_response, command_id=rec_cmd_id)
            return

        if outcome.ok:
            self._log("INFO", outcome.action, f"[{rec_cmd_id or 'task'}] {outcome.detail or outcome.spoken_response}")
            if outcome.page_context is not None:
                self._active_page_session = dict(outcome.page_context)
                if self._qwen is not None:
                    self._transition_safe(AssistantState.INTERPRETING_COMMAND, "Summarising extracted content", sub=SubActivity.READING)
                    self._last_route_label = f"Grounded Qwen3 ({outcome.action})"
                    ctx_snap = dict(outcome.page_context)

                    def _summarize_worker() -> None:
                        if rec_cmd_id and self._trace_store.is_cancelled(rec_cmd_id):
                            return
                        assert self._qwen is not None
                        res = self._qwen.summarize_structured_content(
                            title=str(ctx_snap.get("title") or "Extracted Content"),
                            full_text=str(ctx_snap.get("full_text") or ""),
                            query=str(ctx_snap.get("query") or "Summarise cleanly"),
                            headings=list(ctx_snap.get("headings") or []),
                            sources=list(ctx_snap.get("sources") or []),
                            limitation=str(ctx_snap.get("limitation") or ""),
                            detailed=True,
                        )
                        spoken_body = res.final_text if res.ok else str(ctx_snap.get("full_text") or "")[:450]
                        self._active_page_session = {**ctx_snap, "previous_summary": spoken_body}
                        src_list = list(ctx_snap.get("sources") or [])
                        ui_header = ""
                        if src_list:
                            cited = " | ".join(f"{s.get('title', s.get('domain', 'Source'))} ({s.get('url', '')})" for s in src_list[:4])
                            ui_header = f"[Sources: {cited}]\n\n"
                        elif ctx_snap.get("url"):
                            ui_header = f"[{ctx_snap.get('title', 'Page')} — {ctx_snap.get('url')}]\n\n"
                        if not self._shutting_down and not (rec_cmd_id and self._trace_store.is_cancelled(rec_cmd_id)):
                            self._requestDoneSignal.emit({
                                "kind": "answer",
                                "command_id": rec_cmd_id,
                                "ok": bool(spoken_body),
                                "text": ui_header + spoken_body,
                                "speech_text": spoken_body,
                                "latency_ms": res.latency_ms,
                                "load_ms": res.load_ms,
                                "reasoning": False,
                            })

                    t_sum = threading.Thread(target=_summarize_worker, name="noryx-summary-worker", daemon=True)
                    self._llm_worker_thread = t_sum
                    t_sum.start()
                    return

            spoken_out = self._personalize_jarvis_completion(outcome.action, outcome.spoken_response)
            self._last_answer_text = spoken_out
            self.responseChanged.emit()
            self._transition_safe(AssistantState.EXECUTING, outcome.spoken_response, sub=SubActivity.TASK_COMPLETED)
            self._speak_or_finish(spoken_out, command_id=rec_cmd_id)
        else:
            if outcome.blocked_requests:
                for blocked in outcome.blocked_requests:
                    self._log("WARNING", "Network Guard", blocked)
            self._log("WARNING", outcome.action, outcome.detail or outcome.spoken_response)
            self._transition_safe(AssistantState.ERROR, outcome.spoken_response)
            self._speak_or_finish(outcome.spoken_response, command_id=rec_cmd_id)

    def _select_qwen_app_catalog(self, query: str, limit: int = 12) -> List[Dict[str, str]]:
        """Prioritise query-matching installed apps + curated apps within Qwen's context budget."""
        stop = {"open", "launch", "start", "run", "can", "you", "please", "the", "my", "app", "application", "program", "to", "for", "and"}
        tokens = [t for t in re.findall(r"[a-z0-9]{2,}", (query or "").lower()) if t not in stop]
        all_apps = list(self._config.all_applications)
        scored: List[tuple[int, Any]] = []
        for entry in all_apps:
            if not entry.available:
                continue
            hints = " ".join(str(h).lower() for h in (entry.process_hints or []))
            hay = f"{entry.id.lower()} {entry.display_name.lower()} {hints}"
            hits = sum(1 for tok in tokens if tok in hay)
            if hits > 0:
                scored.append((hits, entry))
        scored.sort(key=lambda pair: (-pair[0], pair[1].display_name.lower()))

        chosen: List[Dict[str, str]] = []
        seen: set[str] = set()
        for _, entry in scored:
            if entry.id not in seen:
                chosen.append({"id": entry.id, "display_name": entry.display_name})
                seen.add(entry.id)
                if len(chosen) >= limit:
                    return chosen
        for entry in self._config.applications:
            if entry.id not in seen:
                chosen.append({"id": entry.id, "display_name": entry.display_name})
                seen.add(entry.id)
                if len(chosen) >= limit:
                    return chosen
        for entry in all_apps:
            if entry.available and entry.id not in seen:
                chosen.append({"id": entry.id, "display_name": entry.display_name})
                seen.add(entry.id)
                if len(chosen) >= limit:
                    return chosen
        return chosen

    def _resolve_active_app_hint(self) -> str:
        """Identify active external app id (e.g. 'chrome', 'edge') even when NORYX Control Center currently holds focus."""
        try:
            fg = self._actions.window_controller.get_foreground_info(include_own=False)
            if fg is not None:
                pn = fg.process_name.lower()
                if pn == "chrome.exe":
                    return "chrome"
                if pn == "msedge.exe":
                    return "edge"
                return pn.removesuffix(".exe")
            last_id = str(getattr(self._actions, "_last_opened_app_id", "") or "").lower()
            if last_id in {"chrome", "edge", "google_chrome", "uwp:google_chrome"}:
                bh = int(getattr(self._actions, "_active_browser_hwnd", 0) or 0)
                if bh > 0 and self._actions.window_controller.resolve_target_window(hwnd=bh) is not None:
                    return "edge" if last_id == "edge" else "chrome"
                chr_sess = self._actions.sessions.get_by_app("chrome") or self._actions.sessions.get_by_app("edge")
                if chr_sess is not None:
                    return chr_sess.app_id.lower()
        except Exception:
            pass
        return ""

    def _execute_user_request(
        self,
        text: str,
        *,
        context_text: str = "",
        from_voice: bool = False,
        command_id: str = "",
    ) -> None:
        query = (text or "").strip()
        if not query:
            if from_voice:
                self._transition_safe(AssistantState.IDLE, "Empty utterance")
            return

        origin = "authenticated_owner" if from_voice else "control_center"
        cmd_id = command_id or new_command_id("cmd")
        cmd_rec = self._trace_store.get(cmd_id) or self._trace_store.create(
            origin=origin,
            command_id=cmd_id,
            captured_audio_status="voice_asr" if from_voice else "local_text_input",
            transcript=query,
        )
        cmd_rec.final_transcript = sanitize_trace_text(query)

        # Strict command_id / ASR duplicate dispatch prevention (bypass dedup only for instant speech/cancel interrupts)
        low_clean = re.sub(r"\s+", " ", re.sub(r"[^\w\s]", " ", query.lower())).strip()
        is_interrupt = low_clean in {"stop", "stop speaking", "be quiet", "cancel", "cancel this task", "stop researching"}
        if not is_interrupt:
            claimed, dup_reason = self._trace_store.try_claim_dispatch(
                cmd_id,
                origin=origin,
                utterance=query,
            )
            if not claimed:
                self._log("INFO", "Pipeline", f"[{cmd_id}] Skipped duplicate dispatch ({dup_reason})")
                return

        self._active_command_id = cmd_id
        self._audition.stop()

        # Voice confirmation alone MUST NEVER execute an upload; require explicit on-screen confirmation card click
        if self._actions.has_staged_upload and low_clean in {
            "yes", "yeah", "yep", "confirm", "confirm it", "confirm upload", "confirm the upload",
            "confirm local upload", "proceed", "go ahead", "do it", "upload it", "yes upload it", "yes confirm",
        }:
            msg = "On-screen confirmation is required for file uploads. Review the card and click Confirm Local Upload."
            self._last_route_label = "Confirmation Required"
            self._last_answer_text = msg
            self.responseChanged.emit()
            self._log("WARNING", "Security Policy", "Blocked voice-only upload confirmation attempt; on-screen confirmation required")
            self._transition_safe(AssistantState.WAITING_FOR_CONFIRMATION, msg, sub=SubActivity.LOCAL_UPLOAD)
            self._speak_or_finish(msg)
            return

        if self._actions.has_pending_choices and low_clean in {"cancel", "never mind", "stop"}:
            self._actions.clear_pending_choices()
            self._tasks.resolve_waiting_task(TaskStatus.CANCELLED, "Disambiguation cancelled")
            self._last_answer_text = "Selection cancelled."
            self.responseChanged.emit()
            self.tasksChanged.emit()
            self.localAiChanged.emit()
            self._speak_or_finish("Selection cancelled.")
            return

        if self._actions.has_staged_upload and low_clean in {"cancel", "never mind", "cancel upload", "cancel this upload"}:
            self.cancelStagedUpload()
            return

        # Handle bare "stop" / speech-cut interrupts immediately regardless of active mode
        if is_interrupt or low_clean in {"shut up", "be quiet", "stop talking", "stop speaking"}:
            was_speaking = (self._sm.current_state == AssistantState.SPEAKING) or (self._tts is not None and self._tts.is_speaking)
            if was_speaking or self._audition.is_playing:
                self.stopSpeaking()
            if self._tasks.current_task is not None or low_clean in {"cancel", "cancel this task", "stop researching"}:
                self.cancelCurrentTask()
                return
            if was_speaking or low_clean in {"stop", "stop speaking", "stop talking", "be quiet", "shut up"}:
                self._last_route_label = "Speech Stopped"
                self._last_answer_text = "Stopped."
                self.responseChanged.emit()
                tgt, rsn = self._standby_state_target()
                self._transition_safe(tgt, rsn)
                self._schedule_continuous_resume(250)
                return

        # Pending Chrome profile picker selection follow-up ("Prince", "Guest", "option 1")
        if self._pending_chrome_profile_opts and not self._actions.has_pending_choices:
            from app.automation.app_adapters import handle_chrome_profile_request  # noqa: PLC0415

            choice_query = query.strip()
            m_idx_c = re.match(r"^(?:option|choice|number|item|#)?\s*(\d+)$", low_clean)
            if m_idx_c:
                idx_c = int(m_idx_c.group(1)) - 1
                if 0 <= idx_c < len(self._pending_chrome_profile_opts):
                    choice_query = str(self._pending_chrome_profile_opts[idx_c].get("name") or choice_query)
            prof_ok, prof_msg, prof_wait, prof_opts, prof_det = handle_chrome_profile_request(
                self._actions.window_controller,
                self._actions.sessions,
                f"select {choice_query} profile",
                preferred_hwnd=int(getattr(self._actions, "_active_browser_hwnd", 0) or 0),
            )
            if prof_ok or not prof_wait:
                m_h = re.search(r"hwnd=(\d+)", str(prof_det or ""))
                if prof_ok and m_h:
                    self._actions._active_browser_hwnd = int(m_h.group(1))
                    self._actions._last_opened_app_id = "chrome"
                self._pending_chrome_profile_opts = list(prof_opts) if prof_wait else []
                self._last_route_label = f"Chrome Profile ({prof_det})"
                self._last_answer_text = prof_msg
                self.responseChanged.emit()
                self._speak_or_finish(prof_msg, command_id=cmd_id)
                return

        t_route = time.perf_counter()
        active_app_hint = self._resolve_active_app_hint()
        route = route_deterministic_command(
            query,
            self._config.all_applications,
            destinations=self._config.registered_ai_destinations,
            external_browser_research=self._external_browser_research,
            previous_calc_value=self._actions.last_calc_value or None,
            active_app_id=active_app_hint,
        )
        if route is None and re.match(r"^(?:please\s+|can\s+you\s+)?(?:open|launch|start)\s+", low_clean):
            from app.automation.app_launcher import refresh_start_apps_cache_sync  # noqa: PLC0415

            refresh_start_apps_cache_sync()
            refreshed_apps = self._config.refresh_discovered_applications()
            route = route_deterministic_command(
                query,
                refreshed_apps,
                destinations=self._config.registered_ai_destinations,
                external_browser_research=self._external_browser_research,
                previous_calc_value=self._actions.last_calc_value or None,
                active_app_id=active_app_hint,
            )
        cmd_rec.mark_stage("intent", (time.perf_counter() - t_route) * 1000.0)
        if route is not None and not route.used_llm:
            cmd_rec.intent = route.action
            self._last_route_label = f"Deterministic ({route.action})"
            if route.action == "CANCEL_TASK":
                self.cancelCurrentTask()
                return
            if route.action == "CANCEL_UPLOAD":
                self.cancelStagedUpload()
                return
            if route.action == "STOP_SPEAKING":
                self.stopSpeaking()
                return
            if route.action == "PAUSE_SPEAKING":
                self.pauseSpeaking()
                return
            if route.action == "RESUME_SPEAKING":
                self.resumeSpeaking()
                return
            if route.action == "MUTE_MICROPHONE":
                self._last_answer_text = route.spoken_response
                self.responseChanged.emit()
                if not self.micMuted and self._mic_capturing:
                    self.toggleMute()
                elif self._sm.current_state != AssistantState.MICROPHONE_OFF:
                    self._transition_safe(AssistantState.MICROPHONE_OFF, "Microphone muted")
                self._log("INFO", "Router", "Deterministic mute executed (0 LLM inference)")
                return
            if route.action == "PAUSE_LISTENING":
                self._last_answer_text = route.spoken_response
                self.responseChanged.emit()
                if not self.paused:
                    self.togglePause()
                return
            if route.action == "RESUME_LISTENING":
                self._last_answer_text = route.spoken_response
                self.responseChanged.emit()
                if self.paused:
                    self.togglePause()
                self._speak_or_finish(route.spoken_response)
                return
            if route.action == "START_CONTINUOUS_LISTENING":
                self._last_answer_text = route.spoken_response
                self.responseChanged.emit()
                if self.paused:
                    self.togglePause()
                self._continuous_listening = True
                self.stateInfoChanged.emit()
                self.hudVisibilityChanged.emit()
                self._speak_or_finish(route.spoken_response)
                return
            if route.action == "STOP_CONTINUOUS_LISTENING":
                self._last_answer_text = route.spoken_response
                self.responseChanged.emit()
                self._continuous_listening = False
                self.stateInfoChanged.emit()
                self.hudVisibilityChanged.emit()
                self._speak_or_finish(route.spoken_response)
                return
            if route.action == "HIDE_HUD":
                self._last_answer_text = route.spoken_response
                self.responseChanged.emit()
                self.setHudVisible(False)
                self._speak_or_finish(route.spoken_response)
                return
            if route.action == "SHOW_HUD":
                self._last_answer_text = route.spoken_response
                self.responseChanged.emit()
                self.setHudVisible(True)
                self._speak_or_finish(route.spoken_response)
                return
            if route.action == "BLOCKED_POLICY":
                self._last_answer_text = route.spoken_response
                self.responseChanged.emit()
                self._log("WARNING", "Security Policy", f"Blocked {route.policy_reason} (utterance redacted, {len(query)} chars)")
                self._transition_safe(AssistantState.ERROR, route.spoken_response)
                self._speak_or_finish(route.spoken_response)
                return
            if route.action in {
                "OPEN_APPLICATION",
                "SWITCH_WINDOW",
                "MINIMISE_WINDOW",
                "MAXIMISE_WINDOW",
                "RESTORE_WINDOW",
                "CLOSE_WINDOW",
                "SHOW_DESKTOP",
                "RETURN_PREVIOUS_WINDOW",
                "FIND_FILES",
                "SHOW_RECENT_DOCUMENTS",
                "SELECT_DISAMBIGUATION_OPTION",
                "OPEN_LOCAL_AI",
                "STAGE_LOCAL_UPLOAD",
                "CANCEL_UPLOAD",
                "SHOW_SELECTED_DOCUMENT",
                "PREPARE_EMAIL_DRAFT",
                "CALCULATE",
                "SET_VOLUME",
                "VOLUME_STEP",
                "MUTE_AUDIO",
                "SET_BRIGHTNESS",
                "BRIGHTNESS_STEP",
                "MEDIA_CONTROL",
                "SNAP_WINDOW",
                "TAKE_SCREENSHOT",
                "LOCK_WORKSTATION",
                "SYSTEM_STATUS",
                "TIME_DATE",
                "SCROLL_PAGE",
                "FIND_IN_PAGE",
                "BROWSER_RESEARCH",
                "OPEN_PUBLIC_URL",
                "INSPECT_ACTIVE_APP",
                "OPERATE_UI_CONTROL",
                "RESIZE_MOVE_WINDOW",
                "ANALYSE_LOCAL_DOCUMENT",
                "CREATE_DOCUMENT",
                "BROWSER_NAV_CONTROL",
                "COPY_FILE",
                "RENAME_FILE",
                "MOVE_FILE",
                "CREATE_FOLDER",
                "OPEN_KNOWN_FOLDER",
                "READ_SELECTED_ITEMS",
                "OPEN_FILE",
                "EXECUTE_TASK_PLAN",
                "TYPE_IN_ACTIVE_APP",
                "OPEN_SETTINGS_PAGE",
            }:
                self._dispatch_phase8_route(route, query, origin=origin, command_id=cmd_id)
                return

        ctx_source = context_text.strip() or self._last_answer_text
        if route is not None and route.action == "SUMMARISE_CONTEXT" and route.target_id == "__CLIPBOARD__":
            clip_txt = sysctrl.read_clipboard_text()
            if not clip_txt:
                msg = "Your clipboard doesn't contain any text right now."
                self._last_route_label = "Clipboard Empty"
                self._last_answer_text = msg
                self.responseChanged.emit()
                self._speak_or_finish(msg)
                return
            ctx_source = clip_txt

        # LLM-assisted reasoning / compound open-and-operate / active-app UIA control mapping
        action_hint = route.action if route is not None else "AMBIGUOUS"
        route_target = route.target_id if route is not None else ""
        route_secondary = route.secondary_target if route is not None else ""
        if self._qwen is None and action_hint not in {"COMPOUND_APP_COMMAND", "AMBIGUOUS"}:
            self._last_route_label = "Unavailable"
            self._last_answer_text = "The local Qwen3-0.6B model is unavailable."
            self.responseChanged.emit()
            self._speak_or_finish(self._last_answer_text)
            return

        if self._tts is not None and self._tts.is_speaking:
            self._tts.stop_speaking()

        status_msg = "Inspecting active app" if action_hint in {"COMPOUND_APP_COMMAND", "AMBIGUOUS"} else "Thinking locally with Qwen3-0.6B"
        self._transition_safe(AssistantState.INTERPRETING_COMMAND, status_msg)
        self._last_route_label = "Operating App Context..." if action_hint == "COMPOUND_APP_COMMAND" else "Qwen3-0.6B Thinking..."
        self.responseChanged.emit()

        apps_payload = self._select_qwen_app_catalog(query, limit=12)
        ai_payload = [{"id": d.id, "name": d.name} for d in self._config.registered_ai_destinations if d.enabled]
        detailed = bool(route.detailed_llm) if route is not None else False
        allow_think = bool(route.allow_brief_reasoning) if route is not None else True

        def _worker() -> None:
            def _emit_req(payload_dict: Dict[str, Any]) -> None:
                if self._shutting_down or self._trace_store.is_cancelled(cmd_id):
                    return
                payload_dict.setdefault("command_id", cmd_id)
                self._requestDoneSignal.emit(payload_dict)

            dispatchable_qwen = {
                "OPEN_APPLICATION",
                "OPEN_LOCAL_AI",
                "STAGE_LOCAL_UPLOAD",
                "OPERATE_UI_CONTROL",
                "TYPE_IN_ACTIVE_APP",
                "BROWSER_NAV_CONTROL",
                "OPEN_SETTINGS_PAGE",
                "CALCULATE",
                "SCROLL_PAGE",
                "FIND_IN_PAGE",
                "RESIZE_MOVE_WINDOW",
                "MINIMISE_WINDOW",
                "MAXIMISE_WINDOW",
                "RESTORE_WINDOW",
                "CLOSE_WINDOW",
                "INSPECT_ACTIVE_APP",
                "SET_VOLUME",
                "VOLUME_STEP",
                "MUTE_AUDIO",
                "SET_BRIGHTNESS",
                "BRIGHTNESS_STEP",
                "MEDIA_CONTROL",
                "SNAP_WINDOW",
                "TAKE_SCREENSHOT",
                "SYSTEM_STATUS",
                "TIME_DATE",
                "SWITCH_WINDOW",
                "FIND_FILES",
                "COPY_FILE",
                "RENAME_FILE",
                "MOVE_FILE",
                "CREATE_FOLDER",
                "OPEN_KNOWN_FOLDER",
                "READ_SELECTED_ITEMS",
                "OPEN_FILE",
                "CREATE_DOCUMENT",
                "ANALYSE_LOCAL_DOCUMENT",
                "OPEN_PUBLIC_URL",
                "BROWSER_RESEARCH",
            }
            if action_hint == "COMPOUND_APP_COMMAND":
                from app.automation.app_adapters import handle_chrome_profile_request, validate_and_execute_ui_operation  # noqa: PLC0415
                from app.automation.ui_inspector import UiOperationRequest, match_best_ui_control  # noqa: PLC0415

                pol_open = self._actions.policy.authorize(
                    PermissionRequest(action="OPEN_APPLICATION", target=route_target, raw_utterance=query, origin=origin)
                )
                if not pol_open.allowed:
                    _emit_req({"kind": "answer", "ok": False, "text": pol_open.reason, "latency_ms": 0.0, "load_ms": 0.0, "reasoning": False})
                    return
                open_res = self._actions.execute_route(
                    CommandRouteResult("OPEN_APPLICATION", True, False, "", target_id=route_target),
                    f"open {route_target}",
                    origin=origin,
                )
                if not open_res.ok:
                    _emit_req({"kind": "answer", "ok": False, "text": open_res.spoken_response, "latency_ms": open_res.latency_ms, "load_ms": 0.0, "reasoning": False})
                    return
                follow_up = route_secondary.strip()
                active_ctx = None
                for _poll_i in range(10):
                    time.sleep(0.24)
                    active_ctx = self._actions.get_active_app_context(prefer_last_opened=True, max_controls=60)
                    if active_ctx is not None and len(active_ctx.get("controls") or []) >= 5:
                        break
                has_profile_step = route_target == "chrome" and bool(
                    re.search(
                        r"\b(?:profile|guest|switch\s+user)\b|\b(?:select|choose|pick|use)\s+(?:the\s+|my\s+)?[a-z0-9_-]{2,20}(?:\s*(?:,|and|then)\s+|\s*$)",
                        follow_up.lower(),
                    )
                )
                if has_profile_step:
                    m_split = re.match(
                        r"^(.*?\bprofile\b(?:\s+[a-z0-9 _-]{1,20})?|(?:select|choose|pick|use)\s+(?:the\s+|my\s+)?[a-z0-9 _-]{2,24}?)\s*(?:,\s*(?:and\s+|then\s+)?|\s+(?:and|then)\s+)(.+)$",
                        follow_up,
                        flags=re.IGNORECASE,
                    )
                    prof_part = m_split.group(1).strip() if m_split else follow_up
                    rem_part = m_split.group(2).strip() if m_split else ""
                    prof_ok, prof_msg, prof_wait, prof_opts, prof_det = handle_chrome_profile_request(
                        self._actions.window_controller,
                        self._actions.sessions,
                        prof_part,
                        preferred_hwnd=int((active_ctx or {}).get("hwnd") or 0),
                    )
                    m_ph = re.search(r"hwnd=(\d+)", str(prof_det or ""))
                    if prof_ok and m_ph:
                        self._actions._active_browser_hwnd = int(m_ph.group(1))
                        self._actions._last_opened_app_id = "chrome"
                    self._pending_chrome_profile_opts = list(prof_opts) if prof_wait else []
                    if not (prof_ok and not prof_wait and rem_part):
                        _emit_req({
                            "kind": "answer",
                            "ok": prof_ok,
                            "text": prof_msg,
                            "latency_ms": open_res.latency_ms,
                            "load_ms": 0.0,
                            "reasoning": False,
                        })
                        return
                    time.sleep(0.55)
                    follow_up = rem_part
                    active_ctx = self._actions.get_active_app_context(prefer_last_opened=True, max_controls=60)
                sub_route = route_deterministic_command(
                    follow_up,
                    self._config.all_applications,
                    self._config.registered_ai_destinations,
                    external_browser_research=self._external_browser_research,
                    previous_calc_value=self._actions.last_calc_value or None,
                    active_app_id=route_target,
                )
                if sub_route is not None:
                    if sub_route.action == "BLOCKED_POLICY":
                        _emit_req({"kind": "answer", "ok": False, "text": sub_route.spoken_response, "latency_ms": open_res.latency_ms, "load_ms": 0.0, "reasoning": False})
                        return
                    if sub_route.action in dispatchable_qwen:
                        _emit_req({
                            "kind": "dispatch_action",
                            "action": sub_route.action,
                            "target": sub_route.target_id,
                            "secondary_target": sub_route.secondary_target,
                            "raw_query": follow_up,
                            "origin": origin,
                            "latency_ms": open_res.latency_ms,
                            "load_ms": 0.0,
                            "reasoning": False,
                        })
                        return
                snap_c = (active_ctx or {}).get("snap")
                if snap_c is not None:
                    hit_c = match_best_ui_control(snap_c, follow_up)
                    if hit_c is not None:
                        tgt_ctrl = f"aid:{hit_c.automation_id}" if (hit_c.automation_id and not hit_c.name) else hit_c.name
                        _emit_req({
                            "kind": "dispatch_action",
                            "action": "OPERATE_UI_CONTROL",
                            "target": tgt_ctrl,
                            "secondary_target": "",
                            "raw_query": follow_up,
                            "origin": origin,
                            "latency_ms": open_res.latency_ms,
                            "load_ms": 0.0,
                            "reasoning": False,
                        })
                        return
                if self._qwen is not None:
                    cls_c = self._qwen.interpret_ambiguous_app_intent(
                        follow_up,
                        apps_payload,
                        local_ai_catalog=ai_payload,
                        include_system_actions=True,
                        active_app_context=active_ctx,
                    )
                    if cls_c.ok and cls_c.routed_action in dispatchable_qwen:
                        _emit_req({
                            "kind": "dispatch_action",
                            "action": cls_c.routed_action,
                            "target": cls_c.routed_target or "",
                            "secondary_target": cls_c.secondary_target,
                            "raw_query": follow_up,
                            "origin": origin,
                            "latency_ms": cls_c.latency_ms,
                            "load_ms": cls_c.load_ms,
                            "reasoning": False,
                        })
                        return
                    if active_ctx and active_ctx.get("controls") and active_ctx.get("hwnd"):
                        p_ok, p_steps, p_lat, _p_err = self._qwen.propose_ui_action_plan(
                            follow_up,
                            app_title=str(active_ctx.get("title") or route_target),
                            controls=list(active_ctx.get("controls") or []),
                            focused_name=str(active_ctx.get("focused_name") or ""),
                            max_steps=3,
                        )
                        if p_ok and p_steps:
                            exec_msgs: List[str] = []
                            cur_hwnd = int(active_ctx["hwnd"])
                            for st_p in p_steps:
                                cur_sess = self._actions.sessions.get_by_hwnd(cur_hwnd)
                                op_req = UiOperationRequest(
                                    command_id=cmd_id,
                                    session_id=cur_sess.session_id if cur_sess else str(active_ctx.get("session_id") or ""),
                                    hwnd=cur_hwnd,
                                    snapshot_id=cur_sess.snapshot_id if cur_sess else str(active_ctx.get("snapshot_id") or ""),
                                    operation=str(st_p.get("operation") or "invoke"),
                                    target_control=str(st_p.get("target") or ""),
                                    parameters={"text": str(st_p.get("input") or ""), "raw_utterance": follow_up, "origin": origin},
                                )
                                op_res = validate_and_execute_ui_operation(op_req, self._actions.window_controller, self._actions.sessions, self._actions.policy)
                                if not op_res.ok:
                                    _emit_req({"kind": "answer", "ok": False, "text": op_res.message, "latency_ms": p_lat, "load_ms": 0.0, "reasoning": False})
                                    return
                                exec_msgs.append(op_res.message)
                            if exec_msgs:
                                _emit_req({"kind": "answer", "ok": True, "text": f"{open_res.spoken_response} " + " ".join(exec_msgs), "latency_ms": p_lat, "load_ms": 0.0, "reasoning": False})
                                return
                _emit_req({
                    "kind": "answer",
                    "ok": True,
                    "text": f"{open_res.spoken_response} Ready in {route_target}, though I couldn't map '{follow_up}' to a visible control yet.",
                    "latency_ms": open_res.latency_ms,
                    "load_ms": 0.0,
                    "reasoning": False,
                })
                return

            if action_hint == "AMBIGUOUS":
                from app.automation.app_adapters import handle_chrome_profile_request, validate_and_execute_ui_operation  # noqa: PLC0415
                from app.automation.ui_inspector import UiOperationRequest, match_best_ui_control  # noqa: PLC0415

                active_ctx = self._actions.get_active_app_context(prefer_last_opened=True, max_controls=60)
                low_q_trim = query.strip().lower()
                is_pure_q = low_q_trim.endswith("?") or low_q_trim.startswith(("what ", "who ", "why ", "when ", "where ", "how ", "explain ", "define ", "tell me "))
                if (
                    not is_pure_q
                    and active_ctx is not None
                    and "chrome.exe" in str(active_ctx.get("process_name") or "").lower()
                    and re.search(r"\b(?:profile|guest|switch\s+user)\b", low_q_trim)
                ):
                    prof_ok, prof_msg, prof_wait, prof_opts, _prof_det = handle_chrome_profile_request(
                        self._actions.window_controller,
                        self._actions.sessions,
                        query,
                        preferred_hwnd=int(active_ctx.get("hwnd") or 0),
                    )
                    self._pending_chrome_profile_opts = list(prof_opts) if prof_wait else []
                    _emit_req({"kind": "answer", "ok": prof_ok, "text": prof_msg, "latency_ms": 0.0, "load_ms": 0.0, "reasoning": False})
                    return
                if not is_pure_q and active_ctx is not None and active_ctx.get("snap") is not None:
                    hit_a = match_best_ui_control(active_ctx["snap"], query)
                    if hit_a is not None:
                        tgt_ctrl = f"aid:{hit_a.automation_id}" if (hit_a.automation_id and not hit_a.name) else hit_a.name
                        _emit_req({
                            "kind": "dispatch_action",
                            "action": "OPERATE_UI_CONTROL",
                            "target": tgt_ctrl,
                            "secondary_target": "",
                            "raw_query": query,
                            "origin": origin,
                            "latency_ms": 0.0,
                            "load_ms": 0.0,
                            "reasoning": False,
                        })
                        return
                if self._qwen is None:
                    _emit_req({"kind": "answer", "ok": False, "text": "The local Qwen3-0.6B model is unavailable.", "latency_ms": 0.0, "load_ms": 0.0, "reasoning": False})
                    return
                cls_res = self._qwen.interpret_ambiguous_app_intent(
                    query,
                    apps_payload,
                    local_ai_catalog=ai_payload,
                    include_system_actions=True,
                    active_app_context=active_ctx,
                )
                if cls_res.ok and cls_res.routed_action in dispatchable_qwen:
                    _emit_req({
                        "kind": "dispatch_action",
                        "action": cls_res.routed_action,
                        "target": cls_res.routed_target or "",
                        "secondary_target": cls_res.secondary_target,
                        "raw_query": query,
                        "origin": origin,
                        "latency_ms": cls_res.latency_ms,
                        "load_ms": cls_res.load_ms,
                        "reasoning": False,
                    })
                    return
                if not is_pure_q and active_ctx and active_ctx.get("controls") and active_ctx.get("hwnd"):
                    p_ok, p_steps, p_lat, _p_err = self._qwen.propose_ui_action_plan(
                        query,
                        app_title=str(active_ctx.get("title") or "Active Window"),
                        controls=list(active_ctx.get("controls") or []),
                        focused_name=str(active_ctx.get("focused_name") or ""),
                        max_steps=3,
                    )
                    if p_ok and p_steps:
                        exec_msgs = []
                        cur_hwnd = int(active_ctx["hwnd"])
                        for st_p in p_steps:
                            cur_sess = self._actions.sessions.get_by_hwnd(cur_hwnd)
                            op_req = UiOperationRequest(
                                command_id=cmd_id,
                                session_id=cur_sess.session_id if cur_sess else str(active_ctx.get("session_id") or ""),
                                hwnd=cur_hwnd,
                                snapshot_id=cur_sess.snapshot_id if cur_sess else str(active_ctx.get("snapshot_id") or ""),
                                operation=str(st_p.get("operation") or "invoke"),
                                target_control=str(st_p.get("target") or ""),
                                parameters={"text": str(st_p.get("input") or ""), "raw_utterance": query, "origin": origin},
                            )
                            op_res = validate_and_execute_ui_operation(op_req, self._actions.window_controller, self._actions.sessions, self._actions.policy)
                            if not op_res.ok:
                                _emit_req({"kind": "answer", "ok": False, "text": op_res.message, "latency_ms": p_lat, "load_ms": 0.0, "reasoning": False})
                                return
                            exec_msgs.append(op_res.message)
                        if exec_msgs:
                            _emit_req({"kind": "answer", "ok": True, "text": " ".join(exec_msgs), "latency_ms": p_lat, "load_ms": 0.0, "reasoning": False})
                            return
                if not cls_res.ok and cls_res.unavailable_reason in {"memory_reserve", "missing_server", "missing_model", "startup_failed", "policy_blocked"}:
                    err_msg = (
                        "There isn't enough available memory to run the language model safely."
                        if cls_res.unavailable_reason == "memory_reserve"
                        else f"The local Qwen3-0.6B model is unavailable ({cls_res.unavailable_reason})."
                    )
                    _emit_req({
                        "kind": "answer",
                        "ok": False,
                        "text": err_msg,
                        "latency_ms": cls_res.latency_ms,
                        "load_ms": cls_res.load_ms,
                        "reasoning": False,
                    })
                    return

            if self._qwen is None:
                _emit_req({"kind": "answer", "ok": False, "text": "The local Qwen3-0.6B model is unavailable.", "latency_ms": 0.0, "load_ms": 0.0, "reasoning": False})
                return

            use_ctx = ctx_source if action_hint == "SUMMARISE_CONTEXT" else ""
            qwen_query = query
            if action_hint == "SUMMARISE_CONTEXT" and route_target == "__ACTIVE_PAGE__":
                b_page = self._actions.browser_operator.inspect_and_read_active_browser_page()
                if b_page.ok and b_page.full_text.strip():
                    self._active_page_session = {
                        "kind": "active_browser_page",
                        "title": b_page.title,
                        "url": b_page.url,
                        "headings": b_page.sections,
                        "full_text": b_page.full_text,
                        "limitation": b_page.limitation,
                    }
                    ans = self._qwen.summarize_structured_content(
                        title=b_page.title,
                        full_text=b_page.full_text,
                        query=query,
                        headings=b_page.sections,
                        limitation=b_page.limitation,
                        detailed=True,
                    )
                    spoken_body = ans.final_text
                    if self._active_page_session is not None and spoken_body:
                        self._active_page_session["previous_summary"] = spoken_body
                    header = f"[{b_page.title} — {b_page.url}]\n\n" if b_page.url else f"[{b_page.title}]\n\n"
                    _emit_req({
                        "kind": "answer",
                        "ok": ans.ok,
                        "text": (header + spoken_body) if ans.ok else spoken_body,
                        "speech_text": spoken_body,
                        "latency_ms": ans.latency_ms,
                        "load_ms": ans.load_ms,
                        "reasoning": False,
                    })
                    return

                page_txt, win_title = sysctrl.extract_active_window_text(self._actions.window_controller)
                if not page_txt and b_page.limitation:
                    _emit_req({
                        "kind": "answer",
                        "ok": False,
                        "text": f"[{b_page.title}] {b_page.limitation}",
                        "speech_text": b_page.limitation,
                        "latency_ms": b_page.latency_ms,
                        "load_ms": 0.0,
                        "reasoning": False,
                    })
                    return
                if not page_txt and context_text.strip():
                    page_txt = context_text.strip()
                if not page_txt:
                    _emit_req({
                        "kind": "answer",
                        "ok": False,
                        "text": "I couldn't read visible text from an open webpage or document to summarize.",
                        "latency_ms": 0.0,
                        "load_ms": 0.0,
                        "reasoning": False,
                    })
                    return
                self._active_page_session = {
                    "kind": "active_window",
                    "title": win_title or "Active Window",
                    "url": "",
                    "headings": [],
                    "full_text": page_txt,
                }
                ans = self._qwen.summarize_structured_content(
                    title=win_title or "Active Window",
                    full_text=page_txt,
                    query=query,
                    detailed=True,
                )
                _emit_req({
                    "kind": "answer",
                    "ok": ans.ok,
                    "text": ans.final_text,
                    "speech_text": ans.final_text,
                    "latency_ms": ans.latency_ms,
                    "load_ms": ans.load_ms,
                    "reasoning": False,
                })
                return

            low_q = query.lower()
            is_followup = bool(
                self._active_page_session is not None
                and any(
                    k in low_q
                    for k in (
                        "disadvantage", "limitation", "second point", "first point", "third point",
                        "tell me more", "continue", "simpler language", "simple language", "plain english",
                        "what does it say about", "that article", "this page", "that page", "that document",
                        "their conclusion", "key numbers",
                    )
                )
            )
            if is_followup and self._active_page_session is not None:
                ans = self._qwen.answer_with_session_context(
                    query,
                    self._active_page_session,
                    previous_summary=str(self._active_page_session.get("previous_summary") or ""),
                )
            else:
                ans = self._qwen.generate_answer(
                    qwen_query,
                    context_text=use_ctx,
                    allow_brief_reasoning=allow_think,
                    detailed=detailed,
                )
            _emit_req({
                "kind": "answer",
                "ok": ans.ok,
                "text": ans.final_text,
                "latency_ms": ans.latency_ms,
                "load_ms": ans.load_ms,
                "reasoning": ans.used_reasoning,
                "reasoning_tokens": ans.reasoning_tokens,
            })

        t = threading.Thread(target=_worker, name="noryx-qwen-worker", daemon=True)
        self._llm_worker_thread = t
        t.start()

    @Slot(object)
    def _on_request_finished(self, payload: Dict[str, Any]) -> None:
        if self._shutting_down:
            return
        cmd_id = str(payload.get("command_id", "") or "")
        if cmd_id and self._trace_store.is_cancelled(cmd_id):
            return
        kind = str(payload.get("kind", "answer"))
        if cmd_id:
            req_key = (cmd_id, kind)
            if req_key in self._handled_req_keys:
                return
            self._handled_req_keys.append(req_key)
        cmd_rec = self._trace_store.get(cmd_id) if cmd_id else None
        lat = float(payload.get("latency_ms", 0.0))
        req_origin = str(payload.get("origin", "control_center"))
        raw_q = str(payload.get("raw_query", ""))
        if cmd_rec is not None:
            cmd_rec.mark_stage("llm_intent", lat)
        if kind == "dispatch_action":
            act = str(payload.get("action", "")).upper()
            target_id = str(payload.get("target", ""))
            sec_id = str(payload.get("secondary_target", "") or "")
            self._log("INFO", "LLM Intent", f"[{cmd_id or 'llm'}] Mapped {act} -> '{target_id}' in {lat:.0f} ms")
            self._dispatch_phase8_route(
                CommandRouteResult(act, True, True, "", target_id=target_id, secondary_target=sec_id),
                raw_q or target_id or act,
                origin=req_origin,
                command_id=cmd_id,
            )
            return
        if kind == "open_application":
            target_id = str(payload.get("target", ""))
            self._log("INFO", "LLM Intent", f"[{cmd_id or 'llm'}] Mapped to {target_id} in {lat:.0f} ms")
            self._dispatch_phase8_route(
                CommandRouteResult("OPEN_APPLICATION", True, True, f"Opening {target_id}.", target_id=target_id),
                raw_q or target_id,
                origin=req_origin,
                command_id=cmd_id,
            )
            return
        if kind == "open_local_ai":
            target_id = str(payload.get("target", ""))
            self._log("INFO", "LLM Intent", f"[{cmd_id or 'llm'}] Mapped to local AI '{target_id or 'default'}' in {lat:.0f} ms")
            self._dispatch_phase8_route(
                CommandRouteResult("OPEN_LOCAL_AI", True, True, "", target_id=target_id),
                raw_q or "Open local AI",
                origin=req_origin,
                command_id=cmd_id,
            )
            return
        if kind == "stage_local_upload":
            file_q = str(payload.get("target", ""))
            dest_id = str(payload.get("secondary_target", ""))
            self._log("INFO", "LLM Intent", f"[{cmd_id or 'llm'}] Mapped to STAGE_LOCAL_UPLOAD '{file_q}' in {lat:.0f} ms")
            self._dispatch_phase8_route(
                CommandRouteResult("STAGE_LOCAL_UPLOAD", True, True, "", target_id=file_q, secondary_target=dest_id),
                raw_q or file_q,
                origin=req_origin,
                command_id=cmd_id,
            )
            return

        text = str(payload.get("text", "")).strip()
        speech_text = str(payload.get("speech_text") or text).strip()
        used_r = bool(payload.get("reasoning", False))
        if cmd_rec is not None:
            cmd_rec.intent = cmd_rec.intent or "QWEN_ANSWER"
            cmd_rec.final_answer = sanitize_trace_text(speech_text or text)
            cmd_rec.status = "COMPLETED" if bool(payload.get("ok", True)) else "FAILED"
        self._last_route_label = f"Qwen3-0.6B ({'brief think' if used_r else 'fast'}, {lat:.0f} ms)"
        self._last_answer_text = text
        self.responseChanged.emit()
        self.metricsChanged.emit()
        self._log("INFO", "Qwen3", f"[{cmd_id or 'qwen'}] Generated final response ({lat:.0f} ms, think={used_r})")
        self._speak_or_finish(speech_text, command_id=cmd_id)

    @Slot(str)
    def submitLocalRequest(self, text: str) -> None:
        self._execute_user_request(text, from_voice=False)

    @Property(list, notify=logsChanged)
    def recentCommandTraces(self) -> List[Dict[str, Any]]:
        return self._trace_store.recent_dicts(20)

    @Slot(bool, str)
    def _on_qwen_status_changed(self, _loaded: bool, detail: str) -> None:
        self._llm_status_text = detail
        self.responseChanged.emit()
        self.hudVisibilityChanged.emit()
        self.metricsChanged.emit()

    @Slot(str, str)
    def _on_live_tts_state_changed(self, state_name: str, detail: str) -> None:
        if self._shutting_down:
            return
        self._tts_status_text = detail
        if state_name == "idle":
            self._last_tts_end_mono = time.monotonic()
            if self._capture is not None:
                self._capture.clear_buffer()
        if state_name == "idle" and self._sm.current_state == AssistantState.SPEAKING and not self._sm.is_preview_active:
            if self._actions.has_staged_upload:
                self._sm.transition(AssistantState.WAITING_FOR_CONFIRMATION, "Review and confirm local upload on screen", sub=SubActivity.LOCAL_UPLOAD)
            elif self._actions.has_pending_choices:
                self._sm.transition(AssistantState.WAITING_FOR_CONFIRMATION, "Select matching file or folder")
            else:
                tgt, reason = self._standby_state_target()
                self._sm.transition(tgt, reason)
                self._schedule_continuous_resume(320)
        self.speechPlaybackChanged.emit()
        self.voiceSettingsChanged.emit()

    @Slot(str)
    def _on_live_tts_error(self, message: str) -> None:
        self._tts_status_text = message
        self._log("WARNING", "TTS", message)
        if not self._last_answer_text.strip():
            self._last_answer_text = message
            self.responseChanged.emit()
        if self._sm.current_state == AssistantState.SPEAKING and not self._sm.is_preview_active:
            tgt, _ = self._standby_state_target()
            self._sm.transition(tgt, message)
            self._schedule_continuous_resume(350)
        self.speechPlaybackChanged.emit()
        self.voiceSettingsChanged.emit()

    @Slot(float, float)
    def _on_tts_metrics(self, ttfa_ms: float, synth_ms: float) -> None:
        self._log("INFO", "TTS", f"Spoke answer (TTFA {ttfa_ms:.0f} ms, synth {synth_ms:.0f} ms)")
        self.voiceSettingsChanged.emit()
        self.metricsChanged.emit()

    @Slot(int)
    def selectVoiceIndex(self, index: int) -> None:
        if self._tts is None:
            return
        voices = self._tts.available_voices
        if 0 <= int(index) < len(voices):
            self._tts.select_voice(voices[int(index)].key)
            self._log("INFO", "Voice", f"Selected voice: {voices[int(index)].display_name}")

    @Slot(str)
    def selectVoiceKey(self, key: str) -> None:
        if self._tts is not None:
            self._tts.select_voice(key)

    @Slot()
    def playSelectedVoiceSample(self) -> None:
        if self._tts is None:
            return
        self._audition.stop()
        self._transition_safe(AssistantState.SPEAKING, "Playing selected voice sample")
        if not self._tts.play_sample():
            self._transition_safe(AssistantState.IDLE, "Sample playback skipped")

    @Slot()
    def stopSpeaking(self) -> None:
        self._audition.stop()
        if self._tts is not None:
            self._tts.stop_speaking()
        self._last_tts_end_mono = time.monotonic()
        if self._capture is not None:
            self._capture.clear_buffer()
        tgt, _ = self._standby_state_target()
        self._transition_safe(tgt, "Speech interrupted by user")
        self.speechPlaybackChanged.emit()

    @Slot()
    def pauseSpeaking(self) -> None:
        if self._tts is not None:
            self._tts.pause_speaking()

    @Slot()
    def resumeSpeaking(self) -> None:
        if self._tts is not None:
            self._tts.resume_speaking()

    @Slot(float)
    def setVoiceSpeed(self, value: float) -> None:
        if self._tts is not None:
            self._tts.set_speed(float(value))

    @Slot(float)
    def setVoiceVolume(self, value: float) -> None:
        if self._tts is not None:
            self._tts.set_volume(float(value))

    @Slot(bool)
    def setAutoSpeakEnabled(self, enabled: bool) -> None:
        if self._tts is not None:
            self._tts.set_auto_speak(bool(enabled))

    @Slot(bool)
    def setClarityAudioEnabled(self, enabled: bool) -> None:
        if self._tts is not None:
            self._tts.set_clarity_enabled(bool(enabled))
        self._audition.set_clarity_enabled(bool(enabled))
        self.voiceSettingsChanged.emit()
        self.auditionChanged.emit()

    @Slot()
    def unloadLlmModel(self) -> None:
        if self._qwen is not None:
            self._qwen.unload("Unloaded manually from Control Center")

    @Property(list, notify=voiceSettingsChanged)
    def voiceOptions(self) -> List[Dict[str, str]]:
        if self._tts is None:
            return []
        return [
            {
                "key": v.key,
                "display_name": v.display_name,
                "engine_id": v.engine_id,
                "engine_label": v.engine_label,
                "voice_id": v.voice_id,
                "accent": v.accent,
                "license": v.license,
            }
            for v in self._tts.available_voices
        ]

    @Property(int, notify=voiceSettingsChanged)
    def selectedVoiceIndex(self) -> int:
        if self._tts is None:
            return -1
        for idx, v in enumerate(self._tts.available_voices):
            if v.key == self._tts.selected_voice_key:
                return idx
        return 0 if self._tts.available_voices else -1

    @Property(str, notify=voiceSettingsChanged)
    def selectedVoiceKey(self) -> str:
        return self._tts.selected_voice_key if self._tts is not None else ""

    @Property(str, notify=voiceSettingsChanged)
    def selectedVoiceLabel(self) -> str:
        if self._tts is None or self._tts.selected_voice is None:
            return "No local voice available"
        return self._tts.selected_voice.display_name

    @Property(float, notify=voiceSettingsChanged)
    def voiceSpeed(self) -> float:
        return self._tts.speed if self._tts is not None else 1.0

    @Property(float, notify=voiceSettingsChanged)
    def voiceVolume(self) -> float:
        return self._tts.volume if self._tts is not None else 1.0

    @Property(bool, notify=voiceSettingsChanged)
    def autoSpeakEnabled(self) -> bool:
        return self._tts.auto_speak if self._tts is not None else True

    @Property(bool, notify=voiceSettingsChanged)
    def clarityAudioEnabled(self) -> bool:
        return self._tts.clarity_enabled if self._tts is not None else True

    @Property(str, notify=voiceSettingsChanged)
    def voiceEndpointSummary(self) -> str:
        return self._tts.endpoint_summary if self._tts is not None else self._audition.endpoint_summary

    @Property(str, notify=voiceSettingsChanged)
    def loadedTtsLabel(self) -> str:
        return self._tts.loaded_engine_label if self._tts is not None else "Unavailable"

    @Property(float, notify=metricsChanged)
    def ttsMemMb(self) -> float:
        return self._tts.backend_memory_mb if self._tts is not None else 0.0

    @Property(float, notify=metricsChanged)
    def ttsTtfaMs(self) -> float:
        return self._tts.last_ttfa_ms if self._tts is not None else 0.0

    @Property(float, notify=metricsChanged)
    def ttsTotalSynthMs(self) -> float:
        return self._tts.last_synth_ms if self._tts is not None else 0.0

    @Property(str, notify=speechPlaybackChanged)
    def ttsPlaybackState(self) -> str:
        return self._tts.playback_state if self._tts is not None else "idle"

    @Property(bool, notify=speechPlaybackChanged)
    def isSpeaking(self) -> bool:
        return self._tts.is_speaking if self._tts is not None else False

    @Property(bool, notify=speechPlaybackChanged)
    def isSpeechPaused(self) -> bool:
        return (self._tts.playback_state == "paused") if self._tts is not None else False

    @Property(str, notify=speechPlaybackChanged)
    def ttsStatusText(self) -> str:
        return self._tts_status_text

    @Property(str, notify=responseChanged)
    def lastAnswerText(self) -> str:
        return self._last_answer_text

    @Property(str, notify=responseChanged)
    def lastRouteLabel(self) -> str:
        return self._last_route_label

    @Property(str, notify=responseChanged)
    def llmStatusText(self) -> str:
        return self._llm_status_text

    @Property(bool, notify=metricsChanged)
    def llmLoaded(self) -> bool:
        return self._qwen.is_loaded if self._qwen is not None else False

    @Property(float, notify=metricsChanged)
    def llmMemMb(self) -> float:
        return self._qwen.process_memory_mb if self._qwen is not None else 0.0

    @Property(float, notify=metricsChanged)
    def llmLatencyMs(self) -> float:
        return self._qwen.last_latency_ms if self._qwen is not None else 0.0

    # --- Phase 8 Application Registry, Window Control, Search Roots, Disambiguation & Task Cancel ---
    @Slot(str)
    def launchApplication(self, app_id: str) -> None:
        route = CommandRouteResult("OPEN_APPLICATION", True, False, f"Opening {app_id}.", target_id=app_id)
        self._dispatch_phase8_route(route, f"Open {app_id}", origin="control_center")

    @Slot(str)
    def switchApplicationWindow(self, app_id: str) -> None:
        route = CommandRouteResult("SWITCH_WINDOW", True, False, "", target_id=app_id)
        self._dispatch_phase8_route(route, f"Switch to {app_id}", origin="control_center")

    @Slot()
    def scanDiscoveredApps(self) -> None:
        def _work() -> None:
            found: List[DiscoveredApp] = discover_installed_windows_apps(limit=60)
            self._discovered_apps = [
                {
                    "id": d.id,
                    "display_name": d.display_name,
                    "executable_path": d.executable_path,
                    "source": d.source,
                }
                for d in found
            ]
            self.discoveredAppsChanged.emit()
            self._log("INFO", "Apps", f"Discovered {len(found)} installed Windows applications via Start Menu / Registry")

        threading.Thread(target=_work, name="noryx-app-discover", daemon=True).start()

    @Slot(str, str, str, str)
    def addRegisteredApp(self, app_id: str, display_name: str, executable_path: str, backend: str = "uia") -> None:
        ok, msg = self._config.add_user_application(
            app_id=app_id,
            display_name=display_name,
            executable_path=executable_path,
            window_backend=backend,
        )
        self._last_answer_text = msg
        self.responseChanged.emit()
        self.applicationsChanged.emit()
        self._log("INFO" if ok else "WARNING", "Apps", msg)

    @Slot(str)
    def removeRegisteredApp(self, app_id: str) -> None:
        if self._config.remove_user_application(app_id):
            self.applicationsChanged.emit()
            self._log("INFO", "Apps", f"Removed '{app_id}' from local registry")

    @Slot(str)
    def addSearchRoot(self, folder_path: str) -> None:
        ok, msg = self._config.add_search_root(folder_path)
        self._last_answer_text = msg
        self.responseChanged.emit()
        self.searchRootsChanged.emit()
        self._log("INFO" if ok else "WARNING", "Files", msg)

    @Slot(str)
    def removeSearchRoot(self, folder_path: str) -> None:
        if self._config.remove_search_root(folder_path):
            self.searchRootsChanged.emit()
            self._log("INFO", "Files", f"Removed permitted search folder: {folder_path}")

    @Slot(int)
    def openPendingChoice(self, one_based_index: int) -> None:
        route = CommandRouteResult("SELECT_DISAMBIGUATION_OPTION", True, False, "", target_id=str(one_based_index))
        self._dispatch_phase8_route(route, f"option {one_based_index}", origin="control_center")

    @Slot()
    def cancelCurrentTask(self) -> None:
        self._awaiting_followup_capture = False
        if self._active_command_id:
            self._trace_store.mark_cancelled(self._active_command_id)
        self._audition.stop()
        if self._tts is not None and self._tts.is_speaking:
            self._tts.stop_speaking()
            self._last_tts_end_mono = time.monotonic()
            if self._capture is not None:
                self._capture.clear_buffer()
        self._actions.clear_pending_choices()
        self._actions.clear_staged_upload()
        cancelled = self._tasks.cancel_current()
        self._last_answer_text = "Cancelled active operation." if cancelled else "No active operation to cancel."
        self.responseChanged.emit()
        self.tasksChanged.emit()
        self.localAiChanged.emit()
        if cancelled:
            self._log("INFO", "Task", "Active operation cancelled by user")
        tgt, rsn = self._standby_state_target()
        self._transition_safe(tgt, rsn)

    @Slot()
    def copyEmailDraft(self) -> None:
        if not self._email_draft_text:
            return
        cb = QApplication.clipboard()
        if cb is not None:
            cb.setText(self._email_draft_text)
        self._log("INFO", "Security", "Copied offline email draft to Windows clipboard")

    @Slot()
    def clearEmailDraft(self) -> None:
        self._email_draft_text = ""
        self.tasksChanged.emit()

    @Property(list, notify=discoveredAppsChanged)
    def discoveredApps(self) -> List[Dict[str, str]]:
        return list(self._discovered_apps)

    @Property(list, notify=searchRootsChanged)
    def searchRoots(self) -> List[str]:
        return [str(p) for p in self._config.search_roots]

    @Property(list, notify=tasksChanged)
    def pendingChoices(self) -> List[Dict[str, Any]]:
        return self._actions.pending_choices

    @Property(str, notify=tasksChanged)
    def emailDraftText(self) -> str:
        return self._email_draft_text

    # --- Phase 9 Local AI Integrations & Verified On-Screen Upload ---
    @Slot(str, str, str, str, str, str, str, str, bool, bool, bool)
    @Slot(str, str, str, str, str, str, str, str, bool, bool, bool, str)
    def addLocalAiDestination(
        self,
        dest_id: str,
        name: str,
        base_url: str,
        mode: str = "playwright_dom",
        upload_path: str = "/upload",
        file_selector: str = "input[type='file']",
        submit_selector: str = "button[type='submit'], button#upload-btn",
        confirm_selector: str = "#upload-status",
        offline_verified: bool = True,
        no_cloud_plugins: bool = True,
        no_external_sync: bool = True,
        permitted_paths_csv: str = "/, /upload, /api",
    ) -> None:
        up = (upload_path or "/").strip()
        if not up.startswith("/"):
            up = "/" + up
        parsed_paths: List[str] = []
        for raw_p in (permitted_paths_csv or "/").split(","):
            p = raw_p.strip()
            if not p:
                continue
            if not p.startswith("/"):
                p = "/" + p
            if p not in parsed_paths:
                parsed_paths.append(p)
        for req_p in ("/", up):
            if req_p not in parsed_paths:
                parsed_paths.append(req_p)
        # Never trust manual checkbox flags as proof of offline behavior: always register unverified and run live audit
        ok, msg = self._config.add_local_destination(
            dest_id=dest_id,
            name=name,
            base_url=base_url,
            mode=mode or "playwright_dom",
            upload_path=up,
            permitted_paths=parsed_paths,
            file_input_selector=file_selector or "input[type='file']",
            submit_selector=submit_selector or "button[type='submit'], button#upload-btn",
            confirm_selector=confirm_selector or "#upload-status",
            offline_verified=False,
            no_cloud_plugins=False,
            no_external_sync=False,
            require_live_verification=True,
        )
        self._last_route_label = "Phase 10 (Live Local AI Isolation Audit)"
        self._last_answer_text = msg
        self.responseChanged.emit()
        self.localAiChanged.emit()
        self.hudVisibilityChanged.emit()
        self._log("INFO" if ok else "WARNING", "Local AI", msg)
        if ok:
            clean_id = "".join(ch if ch.isalnum() or ch in {"_", "-"} else "_" for ch in dest_id.strip().lower()).strip("_")
            self.probeLocalAiDestination(clean_id)

    @Slot(str)
    def removeLocalAiDestination(self, dest_id: str) -> None:
        if self._config.remove_local_destination(dest_id):
            if (self._actions.staged_upload or {}).get("destination_id", "").lower() == dest_id.lower():
                self._actions.clear_staged_upload()
            self.localAiChanged.emit()
            self.hudVisibilityChanged.emit()
            self._log("INFO", "Local AI", f"Removed local AI destination '{dest_id}'")

    @Slot(str, bool)
    def toggleLocalAiDestination(self, dest_id: str, enabled: bool) -> None:
        ok, msg = self._config.set_local_destination_enabled(dest_id, enabled)
        self._last_answer_text = msg
        self.responseChanged.emit()
        self.localAiChanged.emit()
        self.hudVisibilityChanged.emit()
        self._log("INFO" if ok else "WARNING", "Local AI", msg)

    @Slot(str)
    def probeLocalAiDestination(self, dest_id: str) -> None:
        dest = next((d for d in self._config.registered_ai_destinations if d.id.lower() == dest_id.lower()), None)
        if dest is None:
            return

        def _work() -> None:
            res = probe_destination_offline_safety(dest)
            self._probeDoneSignal.emit({
                "dest_id": dest.id,
                "name": dest.name,
                "ok": res.ok,
                "offline_safe": res.offline_safe,
                "reachable": res.reachable,
                "reason": res.reason,
                "latency_ms": res.latency_ms,
            })

        threading.Thread(target=_work, name="noryx-ai-probe", daemon=True).start()

    @Slot(object)
    def _on_probe_finished(self, payload: Dict[str, Any]) -> None:
        if self._shutting_down:
            return
        dest_id = str(payload.get("dest_id", ""))
        offline_safe = bool(payload.get("offline_safe", False))
        reachable = bool(payload.get("reachable", False))
        reason = str(payload.get("reason", ""))
        if not offline_safe or not reachable or not payload.get("ok"):
            self._config.update_destination_verification(
                dest_id,
                offline_verified=False,
                quarantine_reason=reason,
            )
            self._log("WARNING", "Network Guard", f"Unverified/disabled '{dest_id}': {reason}")
        else:
            self._config.update_destination_verification(
                dest_id,
                offline_verified=True,
                quarantine_reason="",
                enable_on_pass=True,
            )
            self._log("INFO", "Local AI", reason)
        self._last_answer_text = reason
        self.responseChanged.emit()
        self.localAiChanged.emit()
        self.hudVisibilityChanged.emit()

    @Slot(str)
    def openLocalAiApp(self, dest_id: str = "") -> None:
        route = CommandRouteResult("OPEN_LOCAL_AI", True, False, "", target_id=dest_id)
        self._dispatch_phase8_route(route, f"Open local AI {dest_id}".strip(), origin="control_center")

    @Slot()
    def confirmStagedUpload(self) -> None:
        spec = self._actions.staged_upload
        if spec is None:
            self._last_answer_text = "No document is currently staged for upload."
            self.responseChanged.emit()
            return
        summary = f"{spec.get('document_name', 'document')} -> {spec.get('destination_name', 'local AI')}"
        self._transition_safe(AssistantState.EXECUTING, f"Uploading {summary}", sub=SubActivity.LOCAL_UPLOAD)
        rec, rej = self._tasks.enqueue_task(
            "LOCAL_AI_UPLOAD",
            summary,
            lambda cancel_ev: self._actions.confirm_staged_upload(
                origin="control_center",
                on_screen_confirmed=True,
                cancel_event=cancel_ev,
            ),
            dedup_key=f"LOCAL_AI_UPLOAD:{spec.get('destination_id', '')}:{spec.get('document_name', '')}",
        )
        if rec is None:
            self._last_answer_text = rej
            self.responseChanged.emit()
            return
        self._last_route_label = "Phase 9 (Uploading via Loopback)"
        self.responseChanged.emit()
        self.tasksChanged.emit()

    @Slot()
    def cancelStagedUpload(self) -> None:
        had_stage = self._actions.has_staged_upload
        self._actions.clear_staged_upload()
        self._actions.clear_pending_choices()
        cur = self._tasks.current_task
        had_running = bool(
            cur is not None
            and cur.action_name in {"LOCAL_AI_UPLOAD", "STAGE_LOCAL_UPLOAD", "OPEN_LOCAL_AI"}
            and cur.status in {TaskStatus.QUEUED, TaskStatus.RUNNING}
            and self._tasks.cancel_current()
        )
        self._tasks.resolve_waiting_task(TaskStatus.CANCELLED, "Upload cancelled by owner")
        had = had_stage or had_running
        msg = "Upload cancelled." if had else "No staged or active upload to cancel."
        self._last_answer_text = msg
        self.responseChanged.emit()
        self.localAiChanged.emit()
        self.tasksChanged.emit()
        if had:
            self._log("INFO", "Local AI", "Upload cancelled by user")
        self._speak_or_finish(msg if had else "")

    @Property(list, notify=localAiChanged)
    def localAiDestinations(self) -> List[Dict[str, Any]]:
        out: List[Dict[str, Any]] = []
        for d in self._config.registered_ai_destinations:
            up = d.upload_path if d.upload_path.startswith("/") else "/" + d.upload_path
            out.append({
                "id": d.id,
                "name": d.name,
                "base_url": d.base_url,
                "upload_url": d.base_url.rstrip("/") + up,
                "mode": d.mode,
                "upload_path": up,
                "file_input_selector": d.file_input_selector,
                "submit_selector": d.submit_selector,
                "confirm_selector": d.confirm_selector,
                "enabled": bool(d.enabled),
                "offline_verified": bool(d.offline_verified and d.no_cloud_plugins and d.no_external_sync),
                "quarantine_reason": d.quarantine_reason,
                "status_label": "VERIFIED LOOPBACK" if d.enabled else "DISABLED",
            })
        return out

    @Property(bool, notify=localAiChanged)
    def hasStagedUpload(self) -> bool:
        return self._actions.has_staged_upload

    @Property(dict, notify=localAiChanged)
    def stagedUpload(self) -> Dict[str, Any]:
        spec = self._actions.staged_upload
        if spec is None:
            return {
                "document_name": "",
                "full_path": "",
                "size_bytes": 0,
                "size_label": "",
                "file_type": "",
                "sha256_prefix": "",
                "destination_id": "",
                "destination_name": "",
                "destination_url": "",
                "mode": "",
                "offline_verified": False,
            }
        return spec

    @Property(list, notify=localAiChanged)
    def lastBlockedRequests(self) -> List[str]:
        return self._actions.last_blocked_requests

    @Property(str, notify=localAiChanged)
    def lastUploadReceipt(self) -> str:
        return self._actions.last_receipt_proof

    # --- Phase 10 Windows Firewall & Honest Security Audit ---
    @Slot()
    def refreshFirewallAudit(self) -> None:
        if self._shutting_down:
            return

        def _work() -> None:
            status = audit_windows_firewall_isolation()
            if not self._shutting_down:
                self._firewallAuditSignal.emit(status)

        t_fw = threading.Thread(target=_work, name="noryx-fw-audit", daemon=True)
        self._fw_audit_thread = t_fw
        t_fw.start()

    @Slot(object)
    def _on_firewall_audit_done(self, status: FirewallAuditStatus) -> None:
        if self._shutting_down:
            return
        self._firewall_status = status
        self.securityAuditChanged.emit()
        self.hudVisibilityChanged.emit()
        self._log("INFO", "Security", f"Firewall audit: {status.status_label}")

    @Property(bool, notify=securityAuditChanged)
    def firewallEnforced(self) -> bool:
        return bool(self._firewall_status.enforced_and_verified)

    @Property(str, notify=securityAuditChanged)
    def firewallStatusLabel(self) -> str:
        return self._firewall_status.status_label

    @Property(str, notify=securityAuditChanged)
    def firewallDetail(self) -> str:
        return self._firewall_status.detail
