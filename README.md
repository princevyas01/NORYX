# NORYX — Local-Only Voice-Controlled Windows Operator

NORYX is a fast, lightweight, completely local Windows 11 x64 desktop voice operator built with **Python 3.11** and **PySide6 / Qt Quick**. It detects the wake phrase **"Hey Noryx"**, verifies the owner's enrolled voice, transcribes commands offline, routes simple operations deterministically without waking an LLM, executes approved Windows actions, optionally answers questions using a local `Qwen3-0.6B` model, and speaks responses naturally using user-selectable local male voices.

No microphone audio, voiceprints, transcripts, files, screenshots, or telemetry are sent to external services.

---

## Core Capabilities (Phases 0–12)

| Phase | Component | Implementation |
| :---: | :--- | :--- |
| **0–1** | **Desktop Shell & Floating HUD** | PySide6/Qt Quick Control Center, system tray icon, 13-state finite state machine, and a genuinely transparent, cardless floating 3D golden holographic particle entity (`WS_EX_LAYERED`, `0.0 FPS` when hidden). |
| **2** | **Audio Pipeline & Global Hotkey** | Single shared Windows WASAPI 16 kHz mono capture stream, fixed `375.0 KB` in-memory ring buffer (zero disk recordings), real-time RMS/dBFS level meter, device selector, and Win32 `RegisterHotKey` (`Ctrl+Alt+M`). |
| **3** | **Wake-Word Detection** | Continuous 1-thread CPU keyword spotting (`sherpa-onnx-kws-zipformer-gigaspeech-3.3M-2024-01-01` INT8) configured for `Hey Noryx`. |
| **4** | **Owner Voice Verification** | `WeSpeaker ResNet34-LM` embedding verification using 8–10 enrollment samples aggregated into a centroid vector encrypted per Windows user via Win32 DPAPI (`%LOCALAPPDATA%\NORYX\owner_voice_profile.dpapi`). |
| **5** | **Voice Activity Detection & ASR** | `Silero VAD` + on-demand `Whisper base.en INT8` speech recognition gated strictly behind wake detection and owner verification. |
| **6** | **Deterministic Router & Local LLM** | Zero-LLM routing for common commands (`Open Chrome`, `Switch to VS Code`, etc.) plus optional on-demand `Qwen3-0.6B Q4_0` via `llama-server.exe` bound strictly to `127.0.0.1`. |
| **7** | **Selectable Local Male TTS** | Control Center dropdown for locally available male voices (`Kyutai Pocket TTS` `george`, `paul`, `michael`, `marius`; optional isolated `Kokoro-82M FP16` `bm_george`, `bm_lewis`, `am_michael`, `am_adam`, `am_fenrir`) with clarity DSP, pause/resume/interrupt, persisted settings, and real playback-amplitude HUD sync. |
| **8** | **Windows Control & File Search** | Validated Start Menu/app registry (`shell=False`, detached GUI launches), `pywinauto` UIA + Win32 window control with hung-window timeouts, and read-only scoped local file discovery with ambiguity disambiguation. |
| **9** | **Loopback-Only Local AI Upload** | Isolated Playwright Chromium context (no user Chrome profile/cookies), DNS blocking (`--host-resolver-rules`), default-deny HTTP/HTTPS/WS routing, live destination safety probing, mandatory on-screen confirmation card, and destination receipt verification. |
| **10** | **Privacy & Security Hardening** | Central `PolicyEngine` blocking outbound comms, payments, credential access, arbitrary shells, privilege escalation, and destructive writes regardless of LLM output; log redaction; DPAPI storage; proxy-bypass loopback client; opt-in per-process Defender Firewall scripts. |
| **11** | **Memory Optimization & Stress** | Automatic idle unload for `Whisper base.en` (`90 s` TTL, reclaiming `~178 MB` RSS), `TTS` workers (`90 s` TTL while keeping `_ack_cache` active at `0.0 MB` worker RAM), and `Qwen3-0.6B` (`60 s` TTL + pre-Kokoro unload headroom), preserving the `3072 MB` OS RAM safety reserve. |
| **12** | **Windows Packaging & Lifecycle** | Isolated PyInstaller `--onedir` build (`dist\NORYX\NORYX.exe`, `350.58 MB` bundle + external `models/` NTFS junction), Start Menu shortcut installer, and non-destructive clean uninstaller. |

---

## Architecture Overview

```text
app/
├── audio/        # Shared WASAPI capture, ring buffer, KWS, WeSpeaker, VAD, Whisper ASR, Pocket/Kokoro TTS, DSP, Ctrl+Alt+M hotkey
├── automation/   # App registry/launcher, UIA/Win32 window controller, read-only file search, isolated Playwright local AI adapter
├── core/         # Paths (dev + frozen), configuration, 13-state machine, event bus, deterministic command router, serial task queue
├── diagnostics/  # psutil metrics, redacted rotating logger, honest subsystem health matrix
├── llm/          # On-demand loopback Qwen3-0.6B engine (llama-server.exe)
├── security/     # Central PolicyEngine, loopback/DNS/redirect network guard, DPAPI storage, Defender Firewall audit
└── ui/           # PySide6/Qt Quick Control Center, cardless transparent floating HUD, holographic renderer, system tray
config/           # defaults.json, applications.json, local_destinations.json, hey_noryx_keywords.txt
docs/             # ARCHITECTURE.md, SECURITY.md, PRIVACY.md, PERFORMANCE.md, MODEL_LICENSES.md, THIRD_PARTY_NOTICES.md
packaging/        # noryx.spec (PyInstaller --onedir)
scripts/          # setup, run, build_package, install_noryx_shortcuts, uninstall_noryx, enable/rollback_network_lockdown
tests/            # unit, audio, integration, performance, and security suites (69 tests)
```

---

## Hardware & Runtime Requirements

- **OS:** Windows 11 x64
- **Primary Target Hardware:** ASUS Zenbook 14 OLED UX3405MA (`Intel Core Ultra 5 125H`, `16 GB LPDDR5x RAM`, CPU-first inference)
- **Python:** CPython `3.11` x64 (`.venv`, 21 pinned runtime packages; zero telemetry SDKs)
- **Memory Reserve:** Production config enforces `os_safety_reserve_mb: 3072` (`3 GB`) before loading optional local LLM or TTS workers. Basic Windows commands and deterministic routing continue working even when available RAM is below the reserve.

> **Note:** Downloaded model weights (`models/`), virtual environments (`.venv/`, `.build_venv/`), build outputs (`build/`, `dist/`), logs, and DPAPI voice profiles are excluded from Git via `.gitignore`.

---

## Local Security & Network Policy

- **Zero external runtime dependency:** Speech capture, wake spotting, speaker verification, ASR, command routing, LLM inference, and TTS run offline on-device.
- **No cloud fallback:** When a local model is unavailable or RAM is below `3072 MB`, NORYX reports the limitation or uses deterministic commands—it never switches to a remote API.
- **Honest Firewall Reporting:** The Control Center distinguishes between application-layer loopback design (`"Not enforced (design-only local policy)"`) and verified OS firewall enforcement (`"Network blocked (Verified OS Firewall)"`).
- **Opt-In Windows Defender Firewall Lockdown:** Administrative firewall rules are **never** applied automatically and never block global `python.exe`. To enforce or roll back narrowly scoped rules for the packaged app and helpers, run in an **Administrator PowerShell**:

```powershell
# Preview rules without elevation
.\scripts\enable_network_lockdown.ps1 -ProgramPath "E:\j2.0\NORYX\dist\NORYX\NORYX.exe" -DryRun

# Enable (Administrator PowerShell required)
.\scripts\enable_network_lockdown.ps1 -ProgramPath "E:\j2.0\NORYX\dist\NORYX\NORYX.exe"

# Roll back only NORYX rules (Administrator PowerShell required)
.\scripts\rollback_network_lockdown.ps1
```

---

## Quick Start (Development)

```powershell
# Set up Python 3.11 environment
.\scripts\setup.ps1

# Run from source
.\scripts\run.ps1
```

## Packaging, Shortcuts & Clean Uninstall

```powershell
# Build portable Windows bundle at dist\NORYX\NORYX.exe (uses isolated .build_venv)
.\scripts\build_package.ps1 -Clean

# Create Start Menu shortcut (add -IncludeDesktop if desired)
.\scripts\install_noryx_shortcuts.ps1

# Preview or execute clean uninstall (preserves source models\ and %LOCALAPPDATA%\NORYX by default)
.\scripts\uninstall_noryx.ps1 -DryRun
.\scripts\uninstall_noryx.ps1
```

Packaged verification flags:
```powershell
.\dist\NORYX\NORYX.exe --version
.\dist\NORYX\NORYX.exe --smoke-check
```

---

## Testing & Verified Benchmarks

Run the full test suite:
```powershell
.\.venv\Scripts\python.exe -m pytest tests -v --tb=short
```

Latest verified run on target hardware (Windows 11 x64, alongside active IDE & browser workloads):
- **Suite Result:** `69 passed, 1 warning` (`pywinauto` STA COM warning)
  - `tests/unit/*`: 14 passed
  - `tests/audio/*`: 25 passed
  - `tests/integration/*`: 12 passed (`test_phase1`, `test_phase8`, `test_phase9`, `test_phase12`)
  - `tests/performance/*`: 4 passed (`test_phase11`)
  - `tests/security/*`: 14 passed (`test_phase8`, `test_phase10`)
- **Deterministic Latency:** Routing `p50 = 0.016 ms` / `p95 = 0.032 ms`; Policy gate `p50 = 0.002 ms` / `p95 = 0.006 ms`.
- **Idle Memory Reclaim:** Whisper `base.en` unloads (`271.0 → 93.0 MB` standalone test); Pocket TTS unloads (`250.2 → 0.0 MB` child RSS while cached short acknowledgements replay in `40.5 ms`).
- **Real OS Socket Audit:** Verified zero `0.0.0.0`/`::` listeners and zero non-loopback remote sockets across `NORYX.exe`, `llama-server.exe`, `pocket-tts.exe`, and Playwright Chromium.

---

## Documentation

- [ARCHITECTURE.md](docs/ARCHITECTURE.md) — Module layout and runtime data flow
- [SECURITY.md](docs/SECURITY.md) — Central policy boundaries, subprocess audit, and Defender Firewall plan
- [PRIVACY.md](docs/PRIVACY.md) — Ephemeral audio buffers, DPAPI voiceprint storage, and log redaction
- [PERFORMANCE.md](docs/PERFORMANCE.md) — Hardware benchmarks, memory profiling, and stress test metrics
- [MODEL_LICENSES.md](docs/MODEL_LICENSES.md) — Model sources, versions, and declared licenses
- [THIRD_PARTY_NOTICES.md](docs/THIRD_PARTY_NOTICES.md) — Runtime and build-time dependency license notices
