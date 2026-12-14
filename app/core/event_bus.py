"""Central event bus decoupling background workers from the Qt UI."""

from __future__ import annotations

from PySide6.QtCore import QObject, Signal


class EventBus(QObject):
    """Application-wide Qt signals for state, diagnostics, metrics, and audio."""

    stateChanged = Signal(str, str, str, str)
    diagnosticLogAdded = Signal(str, str, str, str)
    metricsUpdated = Signal()
    audioEnergyChanged = Signal(float)
    ttsAmplitudeChanged = Signal(float)
    taskUpdated = Signal(str, str, str)

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
