"""Application bootstrap wiring Core, Audio, Diagnostics, Qt Quick UI, and Tray."""

from __future__ import annotations

from dataclasses import dataclass
import os
from pathlib import Path
import sys

from PySide6.QtCore import QUrl
from PySide6.QtGui import QColor, QFont, QIcon, QSurfaceFormat
from PySide6.QtQml import QQmlApplicationEngine, qmlRegisterType
from PySide6.QtQuick import QQuickWindow
from PySide6.QtQuickControls2 import QQuickStyle
from PySide6.QtWidgets import QApplication

from app.audio.audio_buffer import BoundedRingBuffer
from app.audio.capture import SharedAudioCapture
from app.audio.device_manager import AudioDeviceManager
from app.audio.hotkey import GlobalHotkeyManager
from app.audio.speaker_verification import SpeakerConfig, SpeakerVerifier
from app.audio.speech_output import SpeechOutputManager
from app.audio.speech_recognition import AsrConfig, SpeechRecognizer
from app.audio.vad import SileroVadEngine
from app.audio.wake_word import WakeWordConfig, WakeWordDetector
from app.automation.action_controller import ActionController
from app.core.configuration import ConfigManager
from app.core.paths import get_local_data_dir, get_project_root, get_resource_root
from app.core.event_bus import EventBus
from app.core.state_machine import AssistantState, StateMachine
from app.core.task_manager import TaskManager
from app.diagnostics.logging import DiagnosticLogger
from app.diagnostics.metrics import MetricsCollector
from app.llm.qwen_engine import QwenConfig, QwenEngine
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
    vad_engine: SileroVadEngine
    speaker_verifier: SpeakerVerifier
    speech_recognizer: SpeechRecognizer
    qwen_engine: QwenEngine
    speech_output: SpeechOutputManager
    action_controller: ActionController


def create_runtime(
    argv: list[str] | None = None,
    *,
    enable_tray: bool = True,
    enable_audio: bool = True,
    enable_hotkey: bool = True,
    enable_wake: bool = True,
    enable_speaker: bool = True,
    enable_asr: bool = True,
    enable_llm: bool = True,
    enable_tts: bool = True,
) -> NoryxRuntime:
    """Create and wire the full NORYX PySide6 runtime."""
    os.environ.setdefault("DO_NOT_TRACK", "1")
    os.environ.setdefault("HF_HUB_OFFLINE", "1")
    os.environ.setdefault("HF_HUB_DISABLE_TELEMETRY", "1")
    os.environ.setdefault("PIP_DISABLE_PIP_VERSION_CHECK", "1")
    os.environ.setdefault("QSG_RHI_BACKEND", os.environ.get("NORYX_RHI_BACKEND", "d3d11"))
    os.environ.setdefault("QSG_RENDER_LOOP", "basic")

    QQuickWindow.setDefaultAlphaBuffer(True)
    surface_fmt = QSurfaceFormat()
    surface_fmt.setAlphaBufferSize(8)
    QSurfaceFormat.setDefaultFormat(surface_fmt)

    project_root = get_project_root()
    resource_root = get_resource_root()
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

    icon_ico = resource_root / "assets" / "icons" / "noryx.ico"
    icon_png = resource_root / "assets" / "icons" / "noryx_tray.png"
    if icon_ico.is_file() and hasattr(app, "setWindowIcon"):
        app.setWindowIcon(QIcon(str(icon_ico)))

    qmlRegisterType(HoloEntityItem, "Noryx.Visual", 1, 0, "HoloEntity")

    state_machine = StateMachine(AssistantState.IDLE)
    event_bus = EventBus()
    task_manager = TaskManager()
    metrics = MetricsCollector(safety_reserve_mb=reserve_mb)
    log_dir = (get_local_data_dir(project_root) / "logs") if getattr(sys, "frozen", False) else (project_root / "logs")
    logger = DiagnosticLogger(log_dir=log_dir)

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

    spk_cfg = config.defaults.get("speaker", {})
    asr_cfg = config.defaults.get("asr", {})
    vad_model = project_root / str(asr_cfg.get("vad_model_path", "models/asr/silero_vad.onnx"))
    vad_engine = SileroVadEngine(
        model_path=vad_model,
        threshold=float(asr_cfg.get("vad_threshold", 0.45)),
        sample_rate=int(audio_cfg.get("sample_rate_hz", 16000)),
    )
    speaker_verifier = SpeakerVerifier(
        SpeakerConfig(
            model_path=project_root / str(spk_cfg.get("model_path", "models/speaker/wespeaker_en_voxceleb_resnet34_LM.onnx")),
            profile_path=config.local_data_dir / str(spk_cfg.get("profile_filename", "owner_voice_profile.dpapi")),
            num_threads=int(spk_cfg.get("num_threads", 2)),
            required_samples=int(spk_cfg.get("required_samples", 8)),
            max_samples=int(spk_cfg.get("max_samples", 10)),
            similarity_threshold=float(spk_cfg.get("similarity_threshold", 0.55)),
            min_voiced_seconds=float(spk_cfg.get("min_voiced_seconds", 0.55)),
            min_enroll_voiced_seconds=float(spk_cfg.get("min_enroll_voiced_seconds", 0.85)),
        ),
        vad_engine=vad_engine,
    )
    speech_recognizer = SpeechRecognizer(
        AsrConfig(
            model_dir=project_root / str(asr_cfg.get("model_dir", "models/asr/sherpa-onnx-whisper-base.en")),
            num_threads=int(asr_cfg.get("num_threads", 2)),
            sample_rate=int(audio_cfg.get("sample_rate_hz", 16000)),
            idle_unload_seconds=int(perf_cfg.get("asr_idle_unload_seconds", asr_cfg.get("idle_unload_seconds", 90))),
        )
    )
    qwen_engine = QwenEngine(
        QwenConfig(
            server_exe=project_root / "models" / "llm" / "llama-cpp" / "llama-server.exe",
            model_path=project_root / "models" / "llm" / "Qwen3-0.6B-Q4_0.gguf",
            ctx_size=2048,
            threads=4,
            reasoning_budget=96,
            idle_unload_seconds=int(perf_cfg.get("llm_idle_unload_seconds", 60)),
            safety_reserve_mb=reserve_mb,
        )
    )
    speech_output = SpeechOutputManager(
        project_root=project_root,
        settings_path=config.local_data_dir / "voice_settings.json",
        safety_reserve_mb=reserve_mb,
        idle_unload_seconds=int(perf_cfg.get("tts_idle_unload_seconds", 90)),
    )
    action_controller = ActionController(config=config)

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
        vad_engine=vad_engine,
        speaker_verifier=speaker_verifier if enable_speaker else None,
        speech_recognizer=speech_recognizer if enable_asr else None,
        qwen_engine=qwen_engine if enable_llm else None,
        speech_output=speech_output if enable_tts else None,
        action_controller=action_controller,
    )

    engine = QQmlApplicationEngine()
    engine.rootContext().setContextProperty("noryx", controller)
    engine.addImportPath(str(resource_root / "app" / "ui"))

    main_qml = resource_root / "app" / "ui" / "main.qml"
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

    if isinstance(hud_win, QQuickWindow):
        hud_win.setColor(QColor(0, 0, 0, 0))
    control_win.show()
    hud_win.setVisible(controller.hudVisible)
    action_controller.window_controller.set_own_hwnds([int(control_win.winId()), int(hud_win.winId())])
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
        control_win.close()
        hud_win.close()
        app.processEvents()
        engine.deleteLater()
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
        vad_engine=vad_engine,
        speaker_verifier=speaker_verifier,
        speech_recognizer=speech_recognizer,
        qwen_engine=qwen_engine,
        speech_output=speech_output,
        action_controller=action_controller,
    )
