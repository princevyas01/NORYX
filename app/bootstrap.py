"""Application bootstrap wiring Core, Audio, Diagnostics, Qt Quick UI, and Tray."""

from __future__ import annotations

from dataclasses import dataclass
import os
from pathlib import Path

from PySide6.QtCore import QUrl
from PySide6.QtGui import QFont, QIcon
from PySide6.QtQml import QQmlApplicationEngine, qmlRegisterType
from PySide6.QtQuick import QQuickWindow
from PySide6.QtQuickControls2 import QQuickStyle
from PySide6.QtWidgets import QApplication

from app.audio.audio_buffer import BoundedRingBuffer
from app.audio.capture import SharedAudioCapture
from app.audio.device_manager import AudioDeviceManager
from app.audio.hotkey import GlobalHotkeyManager
from app.audio.wake_word import WakeWordConfig, WakeWordDetector
from app.core.configuration import ConfigManager
from app.core.event_bus import EventBus
from app.core.state_machine import AssistantState, StateMachine
from app.core.task_manager import TaskManager
from app.diagnostics.logging import DiagnosticLogger
from app.diagnostics.metrics import MetricsCollector
from app.ui.app_controller import NoryxController
from app.ui.holo_entity import HoloEntityItem
from app.ui.tray import TrayController


@dataclass
class NoryxRuntime:
    app: QApplication
    engine: QQmlApplicationEngine
    controller: NoryxController
    tray: TrayController
    control_window: QQuickWindow
    hud_window: QQuickWindow
    hotkey_manager: GlobalHotkeyManager
    audio_capture: SharedAudioCapture
    wake_detector: WakeWordDetector


def create_runtime(
    argv: list[str] | None = None,
    *,
    enable_tray: bool = True,
    enable_audio: bool = True,
    enable_hotkey: bool = True,
    enable_wake: bool = True,
) -> NoryxRuntime:
    """Create and wire the full NORYX PySide6 runtime."""
    os.environ.setdefault("QSG_RHI_BACKEND", os.environ.get("NORYX_RHI_BACKEND", "d3d11"))
    os.environ.setdefault("QSG_RENDER_LOOP", "basic")

    project_root = Path(__file__).resolve().parents[1]
    config = ConfigManager(project_root)
    perf_cfg = config.defaults.get("performance", {})
    audio_cfg = config.defaults.get("audio", {})
    reserve_mb = int(perf_cfg.get("os_safety_reserve_mb", 3072))

    existing_app = QApplication.instance()
    if existing_app is None:
        QQuickStyle.setStyle("Basic")
        app = QApplication(argv or [])
        app.setApplicationName("NORYX")
        app.setOrganizationName("NORYX Local")
        app.setQuitOnLastWindowClosed(False)
        app.setFont(QFont("Segoe UI", 10))
    else:
        app = existing_app

    icon_ico = project_root / "assets" / "icons" / "noryx.ico"
    icon_png = project_root / "assets" / "icons" / "noryx_tray.png"
    if icon_ico.is_file():
        app.setWindowIcon(QIcon(str(icon_ico)))

    qmlRegisterType(HoloEntityItem, "Noryx.Visual", 1, 0, "HoloEntity")

    state_machine = StateMachine(AssistantState.IDLE)
    event_bus = EventBus()
    task_manager = TaskManager()
    metrics = MetricsCollector(safety_reserve_mb=reserve_mb)
    logger = DiagnosticLogger(log_dir=project_root / "logs")

    device_manager = AudioDeviceManager()
    ring_buffer = BoundedRingBuffer(
        sample_rate=int(audio_cfg.get("sample_rate_hz", 16000)),
        capacity_seconds=float(audio_cfg.get("ring_buffer_seconds", 6.0)),
    )
    audio_capture = SharedAudioCapture(
        device_manager=device_manager,
        ring_buffer=ring_buffer,
        target_samplerate=int(audio_cfg.get("sample_rate_hz", 16000)),
    )
    wake_cfg = config.defaults.get("wake", {})
    wake_config = WakeWordConfig(
        phrase=str(wake_cfg.get("phrase", "Hey Noryx")),
        model_dir=project_root / str(wake_cfg.get("model_dir", "models/wake/sherpa-onnx-kws-zipformer-gigaspeech-3.3M-2024-01-01")),
        keywords_file=project_root / str(wake_cfg.get("keywords_file", "config/hey_noryx_keywords.txt")),
        use_int8=bool(wake_cfg.get("use_int8", True)),
        num_threads=int(wake_cfg.get("threads", 1)),
        keywords_score=float(wake_cfg.get("keywords_score", 1.2)),
        keywords_threshold=float(wake_cfg.get("threshold", 0.22)),
        cooldown_seconds=float(wake_cfg.get("cooldown_seconds", 1.8)),
        sample_rate=int(audio_cfg.get("sample_rate_hz", 16000)),
    )
    wake_detector = WakeWordDetector(wake_config)

    controller = NoryxController(
        config=config,
        state_machine=state_machine,
        event_bus=event_bus,
        task_manager=task_manager,
        metrics=metrics,
        logger=logger,
        device_manager=device_manager,
        audio_capture=audio_capture,
        wake_detector=wake_detector if enable_wake else None,
    )

    engine = QQmlApplicationEngine()
    engine.rootContext().setContextProperty("noryx", controller)
    engine.addImportPath(str(project_root / "app" / "ui"))

    main_qml = project_root / "app" / "ui" / "main.qml"
    engine.load(QUrl.fromLocalFile(str(main_qml)))
    if not engine.rootObjects():
        raise RuntimeError(f"Failed to load QML root from {main_qml}")

    root_obj = engine.rootObjects()[0]
    control_win = root_obj.property("controlWindow")
    hud_win = root_obj.property("hudWindow")
    holo_item = hud_win.findChild(HoloEntityItem, "holoSphereItem") if hud_win is not None else None

    if control_win is None or hud_win is None or holo_item is None:
        raise RuntimeError("Required QML objects (controlCenterWindow, floatingHudWindow, holoSphereItem) not found")

    controller.attach_holo_item(holo_item)

    control_win.show()
    hud_win.setVisible(controller.hudVisible)
    controller.hudVisibilityChanged.connect(
        lambda: hud_win.setVisible(controller.hudVisible)
    )

    hotkey_mgr = GlobalHotkeyManager(app=app, hwnd=int(control_win.winId()))
    if enable_hotkey:
        controller.attach_hotkey(hotkey_mgr)
    if enable_audio:
        controller.initialize_audio()

    def toggle_control_center() -> None:
        if control_win.isVisible():
            control_win.hide()
        else:
            control_win.show()
            control_win.raise_()
            control_win.requestActivate()

    def handle_exit() -> None:
        controller.shutdown()
        tray.hide()
        app.quit()

    tray = TrayController(
        icon_path=icon_png if icon_png.is_file() else icon_ico,
        controller=controller,
        on_toggle_control_center=toggle_control_center,
        on_exit=handle_exit,
    )
    if enable_tray:
        tray.show()

    controller.controlCenterRequested.connect(lambda: (
        control_win.show(),
        control_win.raise_(),
        control_win.requestActivate(),
    ))
    controller.shutdownRequested.connect(handle_exit)
    app.aboutToQuit.connect(controller.shutdown)

    return NoryxRuntime(
        app=app,
        engine=engine,
        controller=controller,
        tray=tray,
        control_window=control_win,
        hud_window=hud_win,
        hotkey_manager=hotkey_mgr,
        audio_capture=audio_capture,
        wake_detector=wake_detector,
    )
