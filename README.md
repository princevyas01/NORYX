# NORYX 2.0

NORYX 2.0 is a local-first voice-controlled Windows 11 computer operator. It stays quietly on standby on the desktop, listens for **"Hey Noryx"**, verifies the enrolled owner's voice locally, transcribes and interprets commands on-device, operates Windows applications through native UI Automation and Win32/Shell APIs, and replies in a natural selectable male voice.

The core goal is keeping automation fast, practical, inspectable, and private: no remote LLM APIs, no cloud ASR/TTS, no vector database, no telemetry, and no heavy multi-agent wrapper overhead.

> Looking for everything changed in NORYX 2.0? See [CHANGELOG.md](CHANGELOG.md), [docs/REPAIR_REPORT.md](docs/REPAIR_REPORT.md), and the 87-item matrix in [docs/TRACEABILITY_80_ITEMS.md](docs/TRACEABILITY_80_ITEMS.md).

---

## What NORYX 2.0 Does

- **Continuous Voice Interaction (Modes A, B, C):**
  - **Mode A (Always-Listening Wake):** Runs low-overhead Sherpa-ONNX wake-word spotting (`"Hey Noryx"`) after startup, speaks dynamic context-aware J.A.R.V.I.S.-style greetings using verified system telemetry (`QwenEngine.generate_jarvis_persona_line`), and returns automatically to listening after each command or spoken reply.
  - **Mode B (Persistent Listening):** Single-click **Speak** toggle stays active across follow-up commands until clicked again.
  - **Mode C (Push-to-Talk) & Hardware Kill Switch:** Optional `Ctrl+Alt+N` trigger plus global `Ctrl+Alt+M` (`RegisterHotKey`) capture stop that halts the WASAPI stream and clears the RAM audio buffer.
- **Owner Verification & On-Device Speech:** WeSpeaker ResNet34-LM voiceprint encrypted via Windows DPAPI gates command execution before Silero VAD (`0.40` / `0.013` backup, `0.90s` end silence) and local Whisper `base.en` INT8 transcription. Saying `"stop"` / `"cancel"` interrupts TTS playback immediately (`stream.abort()`) and cancels active tasks.
- **Universal Installed App Discovery & Reuse:** Dynamically indexes Start Menu shortcuts, Desktop shortcuts, `App Paths`, Uninstall `DisplayIcon`, `%LOCALAPPDATA%\Programs`, and Store `StartApps` (`163` apps verified, including **Antigravity**, **ChatGPT/Codex**, **Claude**, Chrome, Edge, VS Code, Notepad, Paint, Clock, Explorer, Settings) while filtering internal helper executables (`make-data-folder`, `askpass`, `ssh-proxy`, `crashpad`). Existing windows are focused and reused without launching duplicates.
- **Live UI Automation Computer Operator:** Inspects the real foreground `HWND` via a COM STA message-pumping UIA worker (`_PersistentUiaWorker`), supports native `Invoke`, `Value`, `Scroll`, `Toggle`, `SelectionItem`, `ExpandCollapse`, and `Window` patterns with readback verification, and feeds live UI snapshots cleanly into `Qwen3-0.6B` only when deterministic routing needs grounded multi-step UI planning.
- **Chrome Profile-Scoped Browsing & Explicit Public Web Research:**
  - Selecting a Chrome profile (`"Open Chrome"`, `"Select Prince"`) binds that Chrome `HWND`, so follow-up commands (`"Open Gmail"`, `"Open Photos"`, `"Open Gemini"`, `"Search <query> in Chrome"`) navigate tabs directly inside that profile window via Chrome's UIA Address Bar.
  - Current-page reading scrolls and extracts active browser articles/sections without navigating away.
  - Explicit public web searches (`"Search the internet for ..."` / `"Compare three sources ..."`) run inside an isolated NORYX Playwright Chromium profile (`%LOCALAPPDATA%\NORYX\browser_profile`), skip Cloudflare/CAPTCHA challenge walls honestly, and synthesize grounded answers locally with `Qwen3-0.6B`.
- **Windows 11 Tabbed File Explorer & Local Document Reader:** Separates opening folders (`Downloads`, `Documents`, `Desktop`, `Pictures`) from file searches, inspects active `CabinetWClass` tabs and `SelectedItems()` via `Shell.Application` + UIA, verifies single-item copy/rename/move operations with overwrite refusal and SHA-256 checks, and reads `.txt`, `.md`, `.csv`, `.json`, `.docx`, `.xlsx`, and `.pdf` files locally.
- **Floating Holographic Entity & Control Center:** Transparent, cardless `WS_EX_LAYERED` golden particle sphere (`0.65` default scale, `0 FPS` when hidden) synced with real mic/TTS amplitude alongside a separate PySide6/QML Control Center.

---

## Architecture & Pipeline

```text
Microphone (WASAPI, 16 kHz mono, RAM-only ring buffer)
   │
   ▼
Wake Word (sherpa-onnx KWS 3.3M INT8, 1 CPU thread)
   │  "Hey Noryx"
   ▼
Owner Verification (WeSpeaker ResNet34-LM + DPAPI voiceprint)
   │  verified owner only (barge-in "stop" halts active speech/tasks)
   ▼
Silero VAD + Whisper base.en INT8 ASR
   │
   ├── Level 1–2 Deterministic / Active-App Router ──► Central PolicyEngine
   │        (apps, Chrome profile tabs/URLs, Explorer/files, math AST, UIA controls, system controls)
   │
   └── Ambiguous / Multi-Step / Page Synthesis ──────► TaskPlanner + Qwen3-0.6B (127.0.0.1 llama-server)
                                                              │
                                                              ▼
                                                  Selected Male TTS (Pocket TTS / Kokoro-82M)
                                                              │
                                                              ▼
                                              WASAPI Playback + Floating HUD Amplitude Sync
```

---

## Tech Stack

- **Python 3.11 (x64)** & **PySide6 / Qt Quick (QML)** — Native desktop UI and transparent layered HUD compositing (`0.65` default scale).
- **`sounddevice` (WASAPI)** — Single shared 16 kHz mono mic pipeline + fixed RAM ring buffer (no raw audio written to disk) and WASAPI TTS output.
- **`sherpa-onnx` + Silero VAD + Whisper `base.en` INT8 + WeSpeaker `resnet34_LM`** — Offline wake word, VAD, ASR, and DPAPI-protected speaker verification.
- **`llama.cpp` (`llama-server.exe`) + `Qwen3-0.6B-Q4_0.gguf`** — Loopback-only (`127.0.0.1`, `ctx_size=2048`) local intent, grounded UIA planning, summarization, and J.A.R.V.I.S. persona generation; unloaded on idle or memory pressure.
- **Kyutai Pocket TTS & Kokoro-82M ONNX** — Selectable local male neural voices (`pocket:george`, `kokoro:am_fenrir`, etc.) with per-utterance cancellation tokens and speed/volume/clarity controls.
- **`pywinauto` + Native UIA COM STA Worker + `Shell.Application` + Win32 (`pywin32` / `ctypes`)** — Window management, COM STA message-pumped UIA inspection/control, hung-window timeouts, Start Menu / Store app discovery, Core Audio/WMI hardware control, DPAPI, and `RegisterHotKey`.
- **Playwright (Chromium)** — Isolated profile for explicit public web search & local loopback AI uploads with custom DNS/redirect blocking; never accesses the user's personal Chrome passwords or cookies.
- **Pure-Python Document & Math Engines** — `Decimal` AST math solver (zero `eval`/`exec`) plus offline readers for `.docx`, `.xlsx`, `.pdf`, `.csv`, `.json`, `.md`, `.txt`.

---

## Hardware & Memory Management

Built and tuned on an **ASUS Zenbook 14 OLED UX3405MA** (`Intel Core Ultra 5 125H`, `16 GB LPDDR5x`, Windows 11 x64) alongside Chrome, VS Code, and Antigravity:
- Enforces a **`3072 MB` OS safety reserve** by default with an **Adaptive Memory Mode** (`1536–3072 MB` tier) so deterministic app/file/UIA controls remain responsive even under heavy desktop multitasking.
- On-demand lazy model lifecycle: Whisper (`90s` idle unload), Qwen (`60–120s` idle unload and automatic release before heavy TTS when headroom is tight), and Pocket/Kokoro TTS (`90–240s` idle unload with prewarmed acknowledgement cache).

---

## Privacy, Security & Firewall Hardening

- **Permanent Prohibitions (`app/security/policy_engine.py`):** Sending emails, placing calls, messaging, posting online, financial actions, reading passwords/credential stores, arbitrary shell/`shell=True`, admin elevation, Defender changes, file deletions/silent overwrites, external uploads, and `origin != owner` prompt injections are blocked regardless of phrasing.
- **Local-Only Inference & Loopback Enforcement:** Zero cloud LLM/ASR/TTS keys, zero telemetry, zero LAN `0.0.0.0` listeners. External traffic occurs only during explicitly requested public web searches or public webpage reads.
- **Optional Windows Defender Firewall Scripts:** Scope-locked rules for NORYX executables only (never global `python.exe`), previewable via `-DryRun`:

```powershell
# Preview firewall rules (no admin required)
.\scripts\enable_network_lockdown.ps1 -ProgramPath ".\dist\NORYX\NORYX.exe" -DryRun

# Apply / rollback rules (Administrator PowerShell)
.\scripts\enable_network_lockdown.ps1 -ProgramPath ".\dist\NORYX\NORYX.exe"
.\scripts\rollback_network_lockdown.ps1
```

---

## Running, Testing & Building

**Run from source:**
```powershell
.\scripts\setup.ps1
.\scripts\run.ps1
```

**Run verification suites (`.venv`):**
```powershell
# Unit, security & performance checks
.\.venv\Scripts\python.exe -m pytest tests/unit tests/security tests/performance/test_phase11_stress_and_memory.py -v --tb=short

# Non-UWP integration & workflow suites
.\.venv\Scripts\python.exe -m pytest tests/integration/test_general_operator_and_adaptive_ram.py tests/integration/test_phase1_shell.py tests/integration/test_phase9_local_ai_upload.py tests/integration/test_noryx2_workflows.py -k "not calculator and not real_uia and not in_app_controls and not real_chrome and not real_file_manager and not phase8 and not universal_model" -v --tb=short

# Audio, wake, speaker, ASR & TTS/HUD suites
.\.venv\Scripts\python.exe -m pytest tests/audio/test_phase2_real_audio_and_hotkey.py tests/audio/test_phase3_wake_word.py tests/audio/test_phase4_speaker_verification.py tests/audio/test_phase5_asr_and_e2e.py tests/audio/test_tts_audition_eval.py -v --tb=short
.\.venv\Scripts\python.exe -m pytest tests/audio/test_phases6_7_and_hud_acceptance.py -v --tb=short
```

**Package standalone executable (`dist\NORYX\NORYX.exe`):**
```powershell
.\scripts\build_package.ps1 -Clean
.\scripts\install_noryx_shortcuts.ps1
.\dist\NORYX\NORYX.exe --smoke-check
```

---

## Project Layout

```text
app/
  audio/        WASAPI capture, ring buffer, KWS, WeSpeaker, VAD, Whisper ASR, Pocket/Kokoro TTS, hotkeys
  automation/   Universal app discovery/launcher, UIA COM STA inspector, app adapters, Explorer file ops,
                local search, browser operator, document reader, AST math engine, acceptance runner
  core/         Paths, config, 13-state machine, event bus, deterministic router, TaskPlanner, CommandTrace
  diagnostics/  psutil metrics, redacted rotating logs, component health matrix
  llm/          On-demand Qwen3-0.6B loopback engine & dynamic persona/planning helpers
  security/     PolicyEngine, network/redirect guard, DPAPI storage, Defender Firewall audit
  ui/           Control Center QML, transparent floating HUD, holographic renderer, tray controller
config/         Defaults, curated app registry, local AI destinations, wake keywords
docs/           Architecture, security, privacy, performance, licenses, REPAIR_REPORT.md, TRACEABILITY_80_ITEMS.md
packaging/      PyInstaller spec (noryx.spec)
scripts/        Setup, run, build, shortcuts, uninstall, firewall enable/rollback
tests/          Unit, audio, integration, performance, security, and end-to-end NORYX 2.0 workflows
```

Model weights (`models/`), private runtime (`runtime/`), virtual environments (`.venv/`, `.build_venv/`), build outputs (`build/`, `dist/`), local recovery backups (`.recovery/`), logs, and DPAPI voice profiles are ignored by Git.

---

## Documentation

- [CHANGELOG.md](CHANGELOG.md) — Summary of all NORYX 2.0 runtime recovery & operator changes
- [docs/REPAIR_REPORT.md](docs/REPAIR_REPORT.md) — Detailed root-cause repairs, test accounting, and desktop checklist
- [docs/TRACEABILITY_80_ITEMS.md](docs/TRACEABILITY_80_ITEMS.md) — Full 87-requirement implementation & verification matrix
- [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) · [docs/SECURITY.md](docs/SECURITY.md) · [docs/PRIVACY.md](docs/PRIVACY.md) · [docs/PERFORMANCE.md](docs/PERFORMANCE.md)
- [docs/MODEL_LICENSES.md](docs/MODEL_LICENSES.md) · [docs/THIRD_PARTY_NOTICES.md](docs/THIRD_PARTY_NOTICES.md)
