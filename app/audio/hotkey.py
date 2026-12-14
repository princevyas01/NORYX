"""Windows-native RegisterHotKey handler for global Ctrl+Alt+M mic control."""

from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
import time

from PySide6.QtCore import QAbstractNativeEventFilter, QObject, Signal
from PySide6.QtWidgets import QApplication


WM_HOTKEY = 0x0312
MOD_ALT = 0x0001
MOD_CONTROL = 0x0002
MOD_NOREPEAT = 0x4000
VK_M = 0x4D
DEFAULT_HOTKEY_ID = 0x4E52  # 'NR'


class _HotkeyNativeFilter(QAbstractNativeEventFilter):
    def __init__(self, hotkey_id: int, on_trigger: callable) -> None:
        super().__init__()
        self._hotkey_id = hotkey_id
        self._on_trigger = on_trigger
        self._last_fire = 0.0

    def nativeEventFilter(self, event_type: bytes | bytearray, message: object) -> tuple[bool, int]:
        if event_type == b"windows_generic_MSG":
            msg = wt.MSG.from_address(int(message))
            if msg.message == WM_HOTKEY and msg.wParam == self._hotkey_id:
                now = time.perf_counter()
                if (now - self._last_fire) >= 0.15:
                    self._last_fire = now
                    self._on_trigger()
                return True, 0
        return False, 0


class GlobalHotkeyManager(QObject):
    """Registers Ctrl+Alt+M globally using Win32 RegisterHotKey without admin rights."""

    triggered = Signal()
    registrationChanged = Signal(bool, str)

    def __init__(self, app: QApplication, hwnd: int, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._app = app
        self._hwnd = int(hwnd)
        self._hotkey_id = DEFAULT_HOTKEY_ID
        self._registered = False
        self._filter = _HotkeyNativeFilter(self._hotkey_id, self.triggered.emit)

    @property
    def is_registered(self) -> bool:
        return self._registered

    def register(self) -> bool:
        if self._registered:
            return True
        user32 = ctypes.windll.user32
        ok = bool(user32.RegisterHotKey(self._hwnd, self._hotkey_id, MOD_CONTROL | MOD_ALT | MOD_NOREPEAT, VK_M))
        if ok:
            self._app.installNativeEventFilter(self._filter)
            self._registered = True
            self.registrationChanged.emit(True, "Ctrl+Alt+M registered (Win32 RegisterHotKey)")
            return True

        err = ctypes.GetLastError()
        self._registered = False
        self.registrationChanged.emit(False, f"RegisterHotKey failed (WinError {err})")
        return False

    def unregister(self) -> None:
        if not self._registered:
            return
        try:
            self._app.removeNativeEventFilter(self._filter)
        except Exception:
            pass
        try:
            ctypes.windll.user32.UnregisterHotKey(self._hwnd, self._hotkey_id)
        except Exception:
            pass
        self._registered = False
        self.registrationChanged.emit(False, "Global hotkey unregistered")
