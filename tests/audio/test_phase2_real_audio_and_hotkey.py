"""Real-hardware Phase 2 integration tests: WASAPI capture, mute, Ctrl+Alt+M, disconnect & shutdown."""

from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
import gc
from pathlib import Path
import time
from typing import Any

import numpy as np
from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QWidget

from app.audio.audio_buffer import BoundedRingBuffer
from app.audio.capture import SharedAudioCapture
from app.audio.device_manager import AudioDeviceManager, read_windows_mic_privacy_status
from app.audio.hotkey import DEFAULT_HOTKEY_ID, MOD_ALT, MOD_CONTROL, MOD_NOREPEAT, VK_M, WM_HOTKEY
from app.bootstrap import create_runtime
from app.core.state_machine import AssistantState


def _pump_events(ms: int) -> None:
    """Run Qt event loop briefly without blocking worker threads."""
    from PySide6.QtWidgets import QApplication

    app = QApplication.instance() or QApplication([])
    deadline = time.perf_counter() + (ms / 1000.0)
    while time.perf_counter() < deadline:
        app.processEvents()
        time.sleep(0.015)


def test_wasapi_discovery_and_windows_privacy_read_only() -> None:
    dm = AudioDeviceManager()
    devices = dm.list_input_devices(refresh_portaudio=False)
    assert len(devices) >= 1, "Expected at least one Windows WASAPI microphone input on this laptop"
    for dev in devices:
        assert "wasapi" in dev.hostapi_name.lower()
        assert dev.max_input_channels >= 1
        assert dev.default_samplerate > 0

    privacy = read_windows_mic_privacy_status()
    assert privacy.startswith("Allow (") or privacy.startswith("Deny (")


def test_real_capture_mute_discard_and_repeated_cycles() -> None:
    """Verify real 16 kHz WASAPI microphone capture, zero disk writes, mute stop, and 5x cycles."""
    project_root = Path(__file__).resolve().parents[2]
    audio_file_exts = {".wav", ".pcm", ".raw", ".flac", ".mp3", ".ogg"}
    before_files = {p for p in project_root.rglob("*") if p.suffix.lower() in audio_file_exts}

    runtime = create_runtime([], enable_tray=False, enable_audio=True, enable_hotkey=True)
    ctrl = runtime.controller
    cap = runtime.audio_capture
    try:
        assert ctrl.currentState == AssistantState.IDLE.value
        assert ctrl.micCapturing is True
        assert ctrl.hotkeyRegistered is True
        assert ctrl.activeNativeSampleRate > 0

        energy_events: list[tuple[float, float, float]] = []
        cap.energyUpdated.connect(lambda ui, rms, db: energy_events.append((ui, rms, db)))

        # Capture real microphone frames for ~650 ms
        _pump_events(650)
        assert cap.is_capturing is True
        samples_written = cap.ring_buffer.available_samples
        assert samples_written >= 4000, f"Expected >= 4000 captured 16 kHz samples, got {samples_written}"
        assert len(energy_events) >= 3
        max_rms = max(ev[1] for ev in energy_events)
        assert max_rms >= 0.0 and np.isfinite(max_rms)

        # Device selection through controller preserves active 16 kHz capture
        assert len(ctrl.audioDeviceItems) >= 1
        ctrl.selectAudioDevice(ctrl.activeDeviceIndex)
        _pump_events(120)
        assert ctrl.micCapturing is True
        assert cap.is_capturing is True

        # In IDLE standby, HoloEntity stays calm (audio energy = 0.0) even if mic energy pulses
        assert runtime.controller._holo_item is not None
        ctrl._on_audio_energy(0.45, 0.08, -22.0)
        assert runtime.controller._holo_item._controller._audio_energy == 0.0

        # LISTENING state engages live mic -> HoloEntity synchronisation
        ctrl.toggleListeningMode()
        assert ctrl.currentState == AssistantState.LISTENING.value
        _pump_events(250)
        assert runtime.controller._holo_item._controller._audio_energy == ctrl.micEnergyLevel
        ctrl._on_audio_energy(0.55, 0.11, -19.2)
        assert runtime.controller._holo_item._controller._audio_energy == 0.55
        ctrl.toggleListeningMode()
        assert ctrl.currentState == AssistantState.IDLE.value
        assert runtime.controller._holo_item._controller._audio_energy == 0.0

        # Hard mute must stop capture stream, release OS device handle, and zero ring buffer
        ctrl.toggleMute()
        assert ctrl.micMuted is True
        assert ctrl.micCapturing is False
        assert cap.is_capturing is False
        assert cap._stream is None
        assert cap.ring_buffer.available_samples == 0
        assert float(np.abs(cap.ring_buffer._buffer).sum()) == 0.0

        # Wait 300 ms while muted and confirm zero new samples arrive
        total_at_mute = cap.ring_buffer.total_written
        _pump_events(300)
        assert cap.ring_buffer.available_samples == 0
        assert cap.ring_buffer.total_written == total_at_mute

        # 5 consecutive mute / unmute cycles must cleanly recover stream and capture fresh samples
        for cycle in range(5):
            ctrl.toggleMute()  # Resume
            assert ctrl.micMuted is False, f"Cycle {cycle}: resume failed"
            assert ctrl.micCapturing is True
            assert cap.is_capturing is True
            _pump_events(250)
            assert cap.ring_buffer.available_samples > 0, f"Cycle {cycle}: no samples captured after resume"

            ctrl.toggleMute()  # Mute
            assert ctrl.micMuted is True
            assert cap.is_capturing is False
            assert cap.ring_buffer.available_samples == 0
            assert float(np.abs(cap.ring_buffer._buffer).sum()) == 0.0

        # Active-capture shutdown test: resume then shut down while streaming
        ctrl.toggleMute()
        assert cap.is_capturing is True
        _pump_events(150)
        worker_thread = cap._consumer_thread
        ctrl.shutdown()
        assert cap.is_capturing is False
        assert cap._stream is None
        assert cap.ring_buffer.available_samples == 0
        assert runtime.hotkey_manager.is_registered is False
        if worker_thread is not None:
            assert not worker_thread.is_alive()

        # Verify zero microphone audio recordings written to project disk
        after_files = {p for p in project_root.rglob("*") if p.suffix.lower() in audio_file_exts}
        assert after_files == before_files, f"Unexpected audio files written to disk: {after_files - before_files}"
    finally:
        ctrl.shutdown()
        runtime.tray.hide()
        runtime.control_window.close()
        runtime.hud_window.close()
        runtime.engine.clearComponentCache()
        runtime.engine.deleteLater()
        _pump_events(40)
        gc.collect()


def test_global_hotkey_when_control_center_unfocused() -> None:
    """Verify Ctrl+Alt+M Win32 RegisterHotKey toggles mute/resume when another window has focus."""
    runtime = create_runtime([], enable_tray=False, enable_audio=True, enable_hotkey=True)
    ctrl = runtime.controller
    other_win = QWidget()
    other_win.setWindowTitle("Unrelated Foreground Window")
    other_win.resize(260, 120)
    other_win.show()

    try:
        # Activate unrelated window so Control Center does not have foreground focus
        other_win.activateWindow()
        other_win.raise_()
        ctypes.windll.user32.SetForegroundWindow(int(other_win.winId()))
        _pump_events(150)

        fg_hwnd = int(ctypes.windll.user32.GetForegroundWindow())
        cc_hwnd = int(runtime.control_window.winId())
        assert fg_hwnd != cc_hwnd

        # Confirm OS-wide RegisterHotKey table actually owns Ctrl+Alt+M (duplicate registration returns WinError 1409)
        assert runtime.hotkey_manager.is_registered is True
        assert ctrl.currentState == AssistantState.IDLE.value
        user32 = ctypes.windll.user32
        dup_ok = bool(user32.RegisterHotKey(int(other_win.winId()), 0x9999, MOD_CONTROL | MOD_ALT | MOD_NOREPEAT, VK_M))
        dup_err = ctypes.GetLastError()
        if dup_ok:
            user32.UnregisterHotKey(int(other_win.winId()), 0x9999)
        assert dup_ok is False and dup_err == 1409, f"Expected WinError 1409 proving global Ctrl+Alt+M lock, got ok={dup_ok}, err={dup_err}"

        # Dispatch real WM_HOTKEY message targeting NORYX hotkey ID while unfocused
        ok_post_1 = bool(user32.PostMessageW(cc_hwnd, WM_HOTKEY, DEFAULT_HOTKEY_ID, 0))
        assert ok_post_1 is True
        _pump_events(180)
        assert ctrl.currentState == AssistantState.MICROPHONE_OFF.value
        assert ctrl.micCapturing is False

        # Wait past 150 ms debounce and press/dispatch Ctrl+Alt+M again while unfocused
        _pump_events(200)
        ok_post_2 = bool(user32.PostMessageW(cc_hwnd, WM_HOTKEY, DEFAULT_HOTKEY_ID, 0))
        assert ok_post_2 is True
        _pump_events(250)
        assert ctrl.currentState == AssistantState.IDLE.value
        assert ctrl.micCapturing is True
    finally:
        other_win.close()
        ctrl.shutdown()
        runtime.tray.hide()
        runtime.control_window.close()
        runtime.hud_window.close()
        runtime.engine.clearComponentCache()
        runtime.engine.deleteLater()
        _pump_events(40)
        gc.collect()


def test_device_disconnect_and_invalid_device_recovery() -> None:
    """Verify unexpected stream stop & unavailable device degrade safely without crashing."""
    dm = AudioDeviceManager()
    rb = BoundedRingBuffer(sample_rate=16000, capacity_seconds=2.0)
    cap = SharedAudioCapture(dm, rb)
    errors: list[str] = []
    cap.deviceError.connect(errors.append)

    try:
        assert cap.start() is True
        _pump_events(150)

        # Simulate unexpected USB/driver stream drop detected by consumer loop
        cap._handle_unexpected_disconnect("Simulated USB microphone disconnect")
        _pump_events(80)
        assert cap.is_capturing is False
        assert rb.available_samples == 0
        assert errors and "Simulated USB microphone disconnect" in errors[-1]

        # Recovery and explicit device switch must succeed cleanly on next start()
        assert cap.start(refresh_devices=True) is True
        _pump_events(150)
        assert cap.is_capturing is True
        active_dev = cap.active_device
        assert active_dev is not None
        assert cap.switch_device(active_dev.index) is True
        _pump_events(150)
        assert cap.is_capturing is True
        assert rb.available_samples > 0
    finally:
        cap.stop(clear_buffer=True)

    # Also test controller when no input device is available at all
    class _EmptyDeviceManager(AudioDeviceManager):
        def list_input_devices(self, *, refresh_portaudio: bool = False) -> list[Any]:
            return []

        def find_device(self, device_index: int | None = None, *, refresh_portaudio: bool = False) -> None:
            return None

    empty_cap = SharedAudioCapture(_EmptyDeviceManager(), BoundedRingBuffer(16000, 1.0))
    no_dev_errors: list[str] = []
    empty_cap.deviceError.connect(no_dev_errors.append)
    assert empty_cap.start() is False
    _pump_events(50)
    assert empty_cap.is_capturing is False
    assert no_dev_errors and "No Windows WASAPI input microphone" in no_dev_errors[-1]
