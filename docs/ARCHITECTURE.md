# NORYX Architecture Overview (Phase 1 Baseline)

## Module Separation
NORYX is built as a single Windows desktop application with explicit module boundaries and zero microservices:

1. **Core (`app/core/`):**
   - `state_machine.py`: Explicit 13-state finite state machine (`IDLE`, `LISTENING`, `WAKE_DETECTED`, `CAPTURING_COMMAND`, `VERIFYING_OWNER`, `RECOGNISING_SPEECH`, `INTERPRETING_COMMAND`, `WAITING_FOR_CONFIRMATION`, `EXECUTING`, `SPEAKING`, `PAUSED`, `MICROPHONE_OFF`, `ERROR`) plus sub-activity indicators (`FILE_SEARCH`, `LOCAL_UPLOAD`, `TASK_COMPLETED`).
   - `event_bus.py`: Signal-driven bridge decoupling worker threads from the Qt UI thread.
   - `configuration.py`: Validated local JSON configuration loader (`config/defaults.json`, `config/applications.json`, `config/local_destinations.json`) with `%LOCALAPPDATA%\NORYX` override support.
   - `task_manager.py`: Single-active serial task queue with explicit cancellation tracking.

2. **Interface & Holographic Visual Entity (`app/ui/`):**
   - `holo_entity.py`: Procedural 3D golden holographic sphere (`QQuickItem` + `QSGGeometryNode`) driven directly by `animation_controller.py` and state events.
   - `animation_controller.py`: Smoothly interpolates visual parameters from actual application state and real audio/TTS levels.
   - `control_center.qml`, `floating_hud.qml`, `components/`: PySide6/Qt Quick dark console and floating HUD.
   - `tray.py`: Windows `QSystemTrayIcon` integration.

3. **Diagnostics (`app/diagnostics/`):**
   - `metrics.py`: Real `psutil` measurement of NORYX working set, CPU %, system available RAM, and HUD frame pacing.
   - `logging.py`: Bounded rotating local logs excluding private voice/document contents.
   - `health.py`: Honest per-subsystem readiness & phase gating status.

4. **Future Phases (`app/audio/`, `app/intelligence/`, `app/automation/`, `app/security/`):**
   - Built incrementally in Phases 2–10 after Phase 1 approval.
