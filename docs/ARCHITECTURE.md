# NORYX Architecture Overview (Phase 2 Audio Foundation)

## Module Separation
NORYX is built as a single Windows desktop application with explicit module boundaries and zero microservices:

1. **Core (`app/core/`):**
   - `state_machine.py`: Explicit 13-state finite state machine (`IDLE`, `LISTENING`, `WAKE_DETECTED`, `CAPTURING_COMMAND`, `VERIFYING_OWNER`, `RECOGNISING_SPEECH`, `INTERPRETING_COMMAND`, `WAITING_FOR_CONFIRMATION`, `EXECUTING`, `SPEAKING`, `PAUSED`, `MICROPHONE_OFF`, `ERROR`) plus sub-activity indicators (`FILE_SEARCH`, `LOCAL_UPLOAD`, `TASK_COMPLETED`).
   - `event_bus.py`: Signal-driven bridge decoupling worker threads from the Qt UI thread.
   - `configuration.py`: Validated local JSON configuration loader (`config/defaults.json`, `config/applications.json`, `config/local_destinations.json`) with `%LOCALAPPDATA%\NORYX` override support.
   - `task_manager.py`: Single-active serial task queue with explicit cancellation tracking.

2. **Audio, Wake-Word & Global Hotkey (`app/audio/` — Phases 2–3):**
   - `device_manager.py`: Windows WASAPI microphone input discovery (`AudioDeviceManager`) and read-only Windows OS ConsentStore privacy status inspection (`read_windows_mic_privacy_status`).
   - `audio_buffer.py`: Pre-allocated fixed-capacity 16 kHz mono `float32` circular buffer (`BoundedRingBuffer`, `384,000` bytes / `375.0 KB` = `6.0 s`) that zeroes memory on `clear()` and never writes microphone audio to disk.
   - `capture.py`: Single shared WASAPI `sounddevice.InputStream` pipeline (`SharedAudioCapture`) opening native rate (`48000 Hz` on laptop mic) -> ultra-lightweight callback (`indata.copy()` into bounded `queue.Queue(maxsize=48)`) -> `NoryxAudioConsumer` thread -> single defined `StreamingResampler` (`16000 Hz` mono `float32`) -> `BoundedRingBuffer` -> ~25 Hz RMS/dBFS telemetry + non-blocking PCM sink (`enqueue_audio`).
   - `wake_word.py`: Phase 3 continuous CPU KWS (`WakeWordDetector`) backed by `sherpa-onnx` (`sherpa-onnx-kws-zipformer-gigaspeech-3.3M-2024-01-01` INT8, `1` thread, `THREAD_PRIORITY_BELOW_NORMAL`, `config/hey_noryx_keywords.txt`, `score=1.2`, `threshold=0.22`). Moves `IDLE -> WAKE_DETECTED` and does not execute commands or claim owner-only verification prior to Phase 4.
   - `hotkey.py`: Windows-native `RegisterHotKey` (`Ctrl+Alt+M`, ID `0x4E52`, `MOD_NOREPEAT`) with `QAbstractNativeEventFilter` (`GlobalHotkeyManager`). Muting closes NORYX's own capture stream, suspends KWS, and discards buffered audio without modifying Windows global OS microphone privacy settings.

3. **Interface & Holographic Visual Entity (`app/ui/`):**
   - `holo_entity.py`: Procedural 3D golden holographic sphere (`QQuickPaintedItem`, `RenderTarget.Image`) using internal `float32` HDR-style additive compositing tone-mapped to an 8-bit SDR surface, driven directly by `animation_controller.py`, real state transitions, and measured microphone energy (during `LISTENING`).
   - `animation_controller.py`: Smoothly interpolates visual parameters from actual application state and real audio/TTS levels.
   - `control_center.qml`, `floating_hud.qml`, `components/`: PySide6/Qt Quick dark console (with live Phase 2 WASAPI Voice controls, device list, and dBFS/RMS meter) and floating HUD.
   - `tray.py`: Windows `QSystemTrayIcon` integration.

4. **Diagnostics (`app/diagnostics/`):**
   - `metrics.py`: Real `psutil` measurement of NORYX Working Set, Private Bytes (private committed memory), CPU %, system available RAM, and HUD frame pacing.
   - `logging.py`: Bounded rotating local logs excluding private voice/document contents.
   - `health.py`: Honest per-subsystem readiness & phase gating status.

5. **Future Phases (`app/intelligence/`, `app/automation/`, `app/security/`):**
   - Built incrementally across Phases 3–10 after explicit approval (`sherpa-onnx` KWS/ASR, WeSpeaker DPAPI verification, Kokoro-82M TTS, on-demand Qwen3-0.6B via `llama.cpp`, Windows UIA + loopback uploads).
