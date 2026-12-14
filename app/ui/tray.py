"""Windows system tray integration for NORYX."""

from __future__ import annotations

from pathlib import Path
from typing import Callable

from PySide6.QtGui import QAction, QIcon
from PySide6.QtWidgets import QMenu, QSystemTrayIcon

from app.ui.app_controller import NoryxController


class TrayController:
    """Manages the Windows system tray icon and quick action menu."""

    def __init__(
        self,
        icon_path: Path,
        controller: NoryxController,
        on_toggle_control_center: Callable[[], None],
        on_exit: Callable[[], None],
    ) -> None:
        self._controller = controller
        self._on_toggle_cc = on_toggle_control_center
        self._on_exit = on_exit

        self._tray = QSystemTrayIcon(QIcon(str(icon_path)))
        self._tray.setToolTip("NORYX — Local Desktop Operator (Phases 4-5 Voice + ASR)")

        self._menu = QMenu()
        self._act_cc = QAction("Show / Hide Control Center", self._menu)
        self._act_hud = QAction("Show / Hide Floating HUD", self._menu)
        self._act_pause = QAction("Pause / Resume", self._menu)
        self._act_mute = QAction("Mute NORYX Mic (Ctrl+Alt+M)", self._menu)
        self._act_exit = QAction("Exit NORYX", self._menu)

        self._act_cc.triggered.connect(self._on_toggle_cc)
        self._act_hud.triggered.connect(self._controller.toggleHud)
        self._act_pause.triggered.connect(self._controller.togglePause)
        self._act_mute.triggered.connect(self._controller.toggleMute)
        self._act_exit.triggered.connect(self._on_exit)

        self._menu.addAction(self._act_cc)
        self._menu.addAction(self._act_hud)
        self._menu.addSeparator()
        self._menu.addAction(self._act_pause)
        self._menu.addAction(self._act_mute)
        self._menu.addSeparator()
        self._menu.addAction(self._act_exit)

        self._tray.setContextMenu(self._menu)
        self._tray.activated.connect(self._on_activated)
        self._controller.stateInfoChanged.connect(self._sync_labels)
        self._sync_labels()

    def show(self) -> None:
        if QSystemTrayIcon.isSystemTrayAvailable():
            self._tray.show()

    def hide(self) -> None:
        self._tray.hide()

    def _on_activated(self, reason: QSystemTrayIcon.ActivationReason) -> None:
        if reason in {QSystemTrayIcon.Trigger, QSystemTrayIcon.DoubleClick}:
            self._on_toggle_cc()

    def _sync_labels(self) -> None:
        st = self._controller.currentState
        self._tray.setToolTip(f"NORYX [{st}] — Local Only (Phase 5)")
        self._act_pause.setText("Resume from Pause" if self._controller.paused else "Pause Listening")
        self._act_mute.setText(
            "Resume NORYX Mic (Ctrl+Alt+M)" if self._controller.micMuted else "Mute NORYX Mic (Ctrl+Alt+M)"
        )
