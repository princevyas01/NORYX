"""QML-facing application controller bridging Core, Audio, Diagnostics, and UI."""

from __future__ import annotations

from dataclasses import asdict
from datetime import datetime
from typing import Any, Dict, List, Optional

from PySide6.QtCore import Property, QObject, QTimer, Signal, Slot

from app.audio.capture import SharedAudioCapture
from app.audio.device_manager import AudioDeviceInfo, AudioDeviceManager, read_windows_mic_privacy_status
from app.audio.hotkey import GlobalHotkeyManager
from app.audio.wake_word import WakeWordDetector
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

        self._snapshot = self._metrics.snapshot()
        self._sm.stateChanged.connect(self._on_state_changed)

        if self._capture is not None:
            self._capture.energyUpdated.connect(self._on_audio_energy)
            self._capture.captureStateChanged.connect(self._on_capture_state_changed)
            self._capture.deviceError.connect(self._on_audio_error)

        if self._wake is not None:
            self._wake.wakeDetected.connect(self._on_wake_detected)
            self._wake.wakeStatusChanged.connect(self._on_wake_status_changed)
            self._wake.wakeError.connect(self._on_wake_error)

        self._metrics_timer = QTimer(self)
        self._metrics_timer.setInterval(1000)
        self._metrics_timer.timeout.connect(self._refresh_metrics)
        self._metrics_timer.start()

        self._log("INFO", "Shell", "NORYX initialized (Phase 3 wake-word pipeline ready)")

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
                    self._log(
                        "INFO",
                        "Wake",
                        f"Loaded KWS INT8 model (1 CPU thread) for '{self.wakePhrase}' [Any speaker — Phase 4 verification pending]",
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
            and self._sm.current_state in {AssistantState.IDLE, AssistantState.LISTENING}
        )
        reason = ""
        if not should_monitor:
            if not self._mic_capturing or self._sm.current_state == AssistantState.MICROPHONE_OFF:
                reason = "Suspended (Microphone stopped)"
            elif self._sm.current_state == AssistantState.PAUSED:
                reason = "Suspended (Paused)"
            elif self._sm.current_state == AssistantState.WAKE_DETECTED:
                reason = "Wake triggered (holding state)"
            else:
                reason = f"Suspended ({self._sm.current_state.value})"
        self._wake.set_monitoring(should_monitor, reason=reason)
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

    @Slot(str, float, float)
    def _on_wake_detected(self, keyword: str, decode_ms: float, event_latency_ms: float) -> None:
        if self._sm.is_preview_active or not self._mic_capturing:
            return
        if self._sm.current_state not in {AssistantState.IDLE, AssistantState.LISTENING}:
            return

        self._wake_count += 1
        self._last_wake_keyword = keyword
        self._last_wake_time = datetime.now().strftime("%H:%M:%S")
        self._wake_decode_ms = decode_ms
        self._wake_event_latency_ms = event_latency_ms
        self._log(
            "INFO",
            "Wake",
            f"Detected '{self.wakePhrase}' ({keyword}) · decode={decode_ms:.2f} ms, dispatch={event_latency_ms:.2f} ms [Any speaker — Phase 4 pending]",
        )
        self._sm.transition(
            AssistantState.WAKE_DETECTED,
            f"Wake phrase detected ({keyword}) — Phase 4 speaker verification pending",
        )
        hold_ms = int(self._config.defaults.get("wake", {}).get("hold_state_ms", 1400))
        self._wake_hold_timer.start(max(300, hold_ms))
        self.wakeInfoChanged.emit()
        self.metricsChanged.emit()

    @Slot()
    def _complete_wake_hold(self) -> None:
        if self._sm.is_preview_active:
            return
        if self._sm.current_state == AssistantState.WAKE_DETECTED:
            self._sm.transition(
                AssistantState.IDLE,
                "Wake standby active (Any speaker — Phase 4 verification pending)",
            )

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

        if state in {AssistantState.MICROPHONE_OFF.value, AssistantState.PAUSED.value}:
            self._wake_hold_timer.stop()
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
        return "Phase 3 Active: Local 16 kHz WASAPI + 'Hey Noryx' Wake Detector (Any speaker — Owner verification unlocks in Phase 4)"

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
        self._metrics.set_hud_rendering_active(False)
        if self._capture is not None:
            self._capture.set_pcm_sink(None)
        if self._wake is not None:
            self._wake.stop()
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
            {"name": "Local Wake-Word Monitor ('Hey Noryx' — Any Speaker)", "phase": "Active (Phase 3)"},
            {"name": "Launch Whitelisted Local Applications", "phase": "Phase 8"},
            {"name": "Switch, Minimise, Maximise, Close Windows (UIA)", "phase": "Phase 8"},
            {"name": "Search Permitted Local Folders", "phase": "Phase 8"},
            {"name": "Open Validated Local Files & Folders", "phase": "Phase 8"},
            {"name": "Upload File to Loopback AI App (On-Screen Confirm)", "phase": "Phase 9"},
            {"name": "Local Email Draft Preparation (Clipboard Only)", "phase": "Phase 8"},
        ]
