"""QML-facing application controller bridging Core, Diagnostics, and UI."""

from __future__ import annotations

from dataclasses import asdict
from typing import Any, Dict, List

from PySide6.QtCore import Property, QObject, QTimer, Signal, Slot

from app.core.configuration import ConfigManager
from app.core.event_bus import EventBus
from app.core.state_machine import AssistantState, StateMachine, SubActivity
from app.core.task_manager import TaskManager
from app.diagnostics.health import collect_phase1_health
from app.diagnostics.logging import DiagnosticLogger
from app.diagnostics.metrics import MetricsCollector
from app.ui.holo_entity import HoloEntityItem


class NoryxController(QObject):
    """Exposes real application state, configuration, metrics, and controls to QML."""

    stateInfoChanged = Signal()
    metricsChanged = Signal()
    hudVisibilityChanged = Signal()
    applicationsChanged = Signal()
    logsChanged = Signal()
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
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self._config = config
        self._sm = state_machine
        self._bus = event_bus
        self._tasks = task_manager
        self._metrics = metrics
        self._logger = logger

        self._holo_item: HoloEntityItem | None = None
        self._hud_visible = True
        self._control_center_visible = True
        self._preview_signal_level = 0.65

        self._snapshot = self._metrics.snapshot()
        self._sm.stateChanged.connect(self._on_state_changed)

        self._metrics_timer = QTimer(self)
        self._metrics_timer.setInterval(1000)
        self._metrics_timer.timeout.connect(self._refresh_metrics)
        self._metrics_timer.start()

        self._log("INFO", "Shell", "Phase 1 desktop shell initialized (voice pipeline pending Phases 2-7)")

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

    def _log(self, level: str, component: str, message: str) -> None:
        rec = self._logger.log(level, component, message)
        self._bus.diagnosticLogAdded.emit(rec.level, rec.component, rec.message, rec.timestamp)
        self.logsChanged.emit()

    @Slot(str, str, str, str)
    def _on_state_changed(self, state: str, previous: str, sub: str, reason: str) -> None:
        if self._holo_item is not None:
            self._holo_item.applyState(state, sub)
            if state in {AssistantState.LISTENING.value, AssistantState.CAPTURING_COMMAND.value}:
                lvl = self._preview_signal_level if self._sm.is_preview_active else 0.0
                self._holo_item.setAudioEnergy(lvl)
            elif state == AssistantState.SPEAKING.value:
                lvl = self._preview_signal_level if self._sm.is_preview_active else 0.0
                self._holo_item.setTtsAmplitude(lvl)
            else:
                self._holo_item.setAudioEnergy(0.0)
                self._holo_item.setTtsAmplitude(0.0)

        self._bus.stateChanged.emit(state, previous, sub, reason)
        self.stateInfoChanged.emit()

    @Slot()
    def _refresh_metrics(self) -> None:
        self._snapshot = self._metrics.snapshot()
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

    @Property(str, notify=stateInfoChanged)
    def activeTaskText(self) -> str:
        task = self._tasks.current_task
        if task is None:
            return "None (Standby — task execution unlocks in Phase 8)"
        return f"[{task.status.value}] {task.action_name}: {task.summary}"

    @Property(str, constant=True)
    def phaseBanner(self) -> str:
        return "Phase 1 Active: Desktop Shell & Procedural Holographic HUD — Voice pipeline pending Phases 2-7"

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

    # --- Real Lifecycle Controls ---
    @Slot()
    def togglePause(self) -> None:
        cur = self._sm.current_state
        if cur == AssistantState.MICROPHONE_OFF:
            self._log("WARNING", "State", "Cannot pause while microphone state is MICROPHONE_OFF")
            return
        if cur == AssistantState.PAUSED:
            self._sm.transition(AssistantState.IDLE, "Resumed from pause")
            self._log("INFO", "State", "Resumed to IDLE standby")
        else:
            self._sm.transition(AssistantState.PAUSED, "Paused by user")
            self._log("INFO", "State", "Switched to PAUSED")

    @Slot()
    def toggleMute(self) -> None:
        cur = self._sm.current_state
        if cur == AssistantState.MICROPHONE_OFF:
            self._sm.transition(AssistantState.IDLE, "Microphone state unmuted (WASAPI capture unlocks in Phase 2)")
            self._log("INFO", "Mic", "Microphone state restored to IDLE (Phase 2 hardware capture pending)")
        else:
            self._sm.transition(AssistantState.MICROPHONE_OFF, "Microphone muted by user")
            self._log("INFO", "Mic", "Microphone state set to MICROPHONE_OFF")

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
        self._sm.clear_preview(AssistantState.IDLE)
        self._log("INFO", "Preview", "Exited visual preview; returned to IDLE")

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
        self._metrics.set_hud_rendering_active(False)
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
        return [asdict(item) for item in collect_phase1_health(self._hud_visible)]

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
            {"name": "Launch Whitelisted Local Applications", "phase": "Phase 8"},
            {"name": "Switch, Minimise, Maximise, Close Windows (UIA)", "phase": "Phase 8"},
            {"name": "Search Permitted Local Folders", "phase": "Phase 8"},
            {"name": "Open Validated Local Files & Folders", "phase": "Phase 8"},
            {"name": "Upload File to Loopback AI App (On-Screen Confirm)", "phase": "Phase 9"},
            {"name": "Local Email Draft Preparation (Clipboard Only)", "phase": "Phase 8"},
            {"name": "Hard Mute & Hotkey Microphone Control (Ctrl+Alt+M)", "phase": "Phase 2"},
        ]
