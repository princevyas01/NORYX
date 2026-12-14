# NORYX Architecture Overview (Phases 1–12 Complete)

## Module Separation
NORYX is built as a single Windows desktop application with explicit module boundaries and zero microservices:

1. **Core (`app/core/`):**
   - `paths.py`: Unified runtime/resource path resolution supporting both source `.venv` execution and frozen PyInstaller builds (`dist/NORYX/NORYX.exe`) with `%LOCALAPPDATA%\NORYX` persistence.
   - `state_machine.py`: Explicit 13-state finite state machine (`IDLE`, `LISTENING`, `WAKE_DETECTED`, `CAPTURING_COMMAND`, `VERIFYING_OWNER`, `RECOGNISING_SPEECH`, `INTERPRETING_COMMAND`, `WAITING_FOR_CONFIRMATION`, `EXECUTING`, `SPEAKING`, `PAUSED`, `MICROPHONE_OFF`, `ERROR`) plus sub-activity indicators (`FILE_SEARCH`, `LOCAL_UPLOAD`, `TASK_COMPLETED`).
   - `event_bus.py`: Signal-driven bridge decoupling worker threads from the Qt UI thread.
   - `configuration.py`: Validated local JSON configuration loader (`config/defaults.json`, `config/applications.json`, `config/local_destinations.json`) with `%LOCALAPPDATA%\NORYX` override support.
   - `command_router.py`: Deterministic command router resolving registered applications, windows, file queries, and policy denials without loading an LLM.
   - `task_manager.py`: Single-active serial task queue with explicit cancellation tracking.

2. **Audio, Wake-Word, Speaker Verification, ASR & Neural Male TTS (`app/audio/` — Phases 2–7 & 11):**
   - `device_manager.py`, `audio_buffer.py`, `capture.py`: Single shared 16 kHz WASAPI capture stream (`375.0 KB` pre-allocated ring buffer, zero disk audio retention).
   - `wake_word.py`: Continuous 1-thread `sherpa-onnx` KWS (`3.3M` GigaSpeech INT8) for `Hey Noryx`.
   - `speaker_verification.py`: `WeSpeaker ResNet34-LM` (`8–10` clip DPAPI-protected owner voice centroid).
   - `vad.py` & `speech_recognition.py`: `Silero VAD` + on-demand `Whisper base.en INT8` gated strictly behind owner verification, with automatic idle unload (`90 s` TTL, reclaiming `~183 MB`).
   - `speech_output.py` & `voice_dsp.py`: User-selectable local male TTS (`Kyutai Pocket TTS` standalone exe and `Kokoro-82M FP16` worker) with clarity DSP, live playback amplitude HUD sync, sentence-level interrupt/pause/resume, preserved `_ack_cache`, and automatic `90 s` idle backend teardown.
   - `hotkey.py`: Windows-native `Ctrl+Alt+M` (`RegisterHotKey` ID `0x4E52`).

3. **Interface & Holographic Visual Entity (`app/ui/`):**
   - `holo_entity.py` & `animation_controller.py`: Cardless transparent floating 3D golden holographic sphere (`QQuickPaintedItem`, `WS_EX_LAYERED`, alpha=0 surround) driven strictly by actual state, mic energy, task state, and TTS playback amplitude, suspended completely when hidden (`0.0 FPS`).
   - `control_center.qml`, `floating_hud.qml`, `tray.py`: PySide6/Qt Quick dark Control Center, voice audition/selection, Local AI management, Firewall Audit banner, and system tray.

4. **Windows Automation & Local AI (`app/automation/` & `app/llm/` — Phases 6, 8–9):**
   - `app_launcher.py` (`shell=False`, detached GUI app launching), `window_controller.py` (`pywinauto` UIA + `ctypes` Win32 with hung-window timeouts), `file_search.py` (scoped read-only metadata discovery + ambiguity disambiguation).
   - `local_ai_adapter.py`: Loopback-only Playwright isolated context with `--host-resolver-rules` DNS lockdown, strict live destination verification, mandatory on-screen confirmation, and upload receipt verification.
   - `qwen_engine.py`: Optional on-demand `Qwen3-0.6B Q4_0` via `llama-server.exe` bound strictly to `127.0.0.1`, enforcing the `3072 MB` OS reserve and `60 s` idle unload.

5. **Security, Diagnostics & Packaging (`app/security/`, `app/diagnostics/`, `packaging/`, `scripts/` — Phases 10–12):**
   - `policy_engine.py`, `network_guard.py`, `firewall_audit.py`, `local_storage.py`: Central authorization gate rejecting prohibited outbound comms/shells/destructive writes regardless of LLM output, proxy-bypass loopback requests, DPAPI encryption, and honest Defender Firewall auditing.
   - `packaging/noryx.spec`, `scripts/build_package.ps1`, `scripts/install_noryx_shortcuts.ps1`, `scripts/uninstall_noryx.ps1`, `scripts/enable_network_lockdown.ps1`, `scripts/rollback_network_lockdown.ps1`: Reproducible Windows `--onedir` packaging (`dist/NORYX/NORYX.exe`) with external `models/` junction, user shortcuts, clean uninstall, and opt-in app-specific Defender Firewall lockdown.
