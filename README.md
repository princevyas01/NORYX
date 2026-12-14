# NORYX

NORYX is a local-only voice assistant for Windows 11. It sits quietly on the desktop, listens for **"Hey Noryx"**, checks that it's actually my voice speaking, understands what I want, does the job directly on Windows, and answers back in a natural male voice.

The whole point of building this was to keep it small, fast, and private. No OpenAI or Gemini APIs, no cloud speech-to-text, no vector databases, no background telemetry, and no heavy agent framework slowing down a simple command like *"open VS Code."*

---

## What It Actually Does

- **Listens on standby with almost no overhead.** A tiny wake-word model runs continuously on one CPU thread while the mic is active. Full speech recognition, the language model, and text-to-speech stay asleep until needed.
- **Checks who is speaking.** Saying "Hey Noryx" only wakes it up—it doesn't run a command unless the voice matches the enrolled owner profile stored locally with Windows DPAPI. Raw enrollment clips are never kept on disk.
- **Handles simple commands instantly.** Phrases like *"open Chrome"*, *"switch to VS Code"*, *"minimise this window"*, or *"find my project report"* go straight through a deterministic router in well under a millisecond. The LLM isn't even woken up.
- **Answers questions and handles fuzzy phrasing locally.** If I say something conversational like *"can you bring up the code editor?"* or *"explain what an API is"*, an on-demand `Qwen3-0.6B` model handles it locally and speaks the final answer back.
- **Speaks with selectable male voices.** From the Control Center I can pick between locally installed `Kyutai Pocket TTS` voices (`george`, `paul`, `michael`, `marius`) and `Kokoro-82M` voices (`bm_george`, `bm_lewis`, `am_michael`, `am_adam`, `am_fenrir`), tweak speed/volume, pause, resume, or cut it off mid-sentence.
- **Controls Windows apps, hardware, windows, and local files.** Discovers Start Menu shortcuts, registry paths, Windows Store apps (`Get-StartApps`), and built-in tools (`Notepad`, `Paint`, `Task Manager`) automatically (no `shell=True`). Also handles system volume & mute (Core Audio COM), screen brightness (WMI), media transport keys, window snapping, desktop screenshots, workstation locking, battery/RAM/disk status, time & date queries, clipboard summaries, and read-only searches across configured folders.
- **Reliable voice activation & manual trigger.** Works hands-free with `"Hey Noryx"` or directly on demand with `Ctrl+Alt+N` (or right-clicking the floating HUD / clicking **Speak Command** in the Control Center).
- **Uploads files to verified local AI apps only.** Using an isolated Playwright Chromium context with external DNS and network requests blocked, it can upload a document to a loopback (`127.0.0.1` / `::1`) AI interface—only after live verification and an on-screen confirmation click.
- **Floats cleanly over the desktop.** The golden holographic particle sphere has a genuinely transparent, cardless window background (`WS_EX_LAYERED`). It reacts to real microphone energy, processing state, task execution, and TTS playback amplitude, and stops rendering completely (`0 FPS`) when hidden.
- **Gives you a real kill switch.** Pressing `Ctrl+Alt+M` (via Windows `RegisterHotKey`) actually stops the WASAPI capture stream, releases the mic, and zeroes the in-memory audio buffer.

---

## How the Pipeline Works

```text
Microphone (WASAPI, 16 kHz mono, RAM-only ring buffer)
   │
   ▼
Wake Word (sherpa-onnx KWS 3.3M INT8, 1 CPU thread)
   │  "Hey Noryx"
   ▼
Owner Verification (WeSpeaker ResNet34-LM + DPAPI voiceprint)
   │  verified owner only
   ▼
Voice Activity Detection + Speech Recognition (Silero VAD + Whisper base.en INT8)
   │
   ├── Deterministic command? ──► Central Policy Gate ──► Windows Action / Local File Search / Local AI Upload
   │
   └── Question or fuzzy intent? ──► Qwen3-0.6B (llama.cpp on 127.0.0.1, unloaded when idle)
                                          │
                                          ▼
                               Selected Male TTS (Pocket TTS / Kokoro-82M)
                                          │
                                          ▼
                         Audio Playback + Floating HUD Amplitude Sync
```

If an internet connection isn't there, nothing breaks—because nothing in the runtime uses the internet in the first place.

---

## Tech Stack (and Why I Picked Each Piece)

- **Python 3.11 (x64)** — Best compatibility for prebuilt Windows wheels across PySide6, sherpa-onnx, NumPy, and sounddevice without needing to compile anything from scratch.
- **PySide6 / Qt Quick (QML)** — Native desktop UI and hardware-accelerated window compositing with real per-pixel transparency for the floating holographic sphere. No Electron overhead.
- **sounddevice (Windows WASAPI)** — Single shared 16 kHz mono microphone stream feeding a fixed `375 KB` circular buffer in RAM. Audio never touches the disk by default.
- **sherpa-onnx + Silero VAD** — Lightweight CPU-friendly inference for wake-word spotting (`kws-zipformer-gigaspeech-3.3M-2024-01-01` INT8), voice activity detection, and offline speech recognition (`Whisper base.en INT8`).
- **WeSpeaker (`resnet34_LM.onnx`)** — Fast speaker embedding model for verifying the owner's voice against a DPAPI-encrypted centroid profile.
- **llama.cpp (`llama-server.exe`) + `Qwen3-0.6B-Q4_0.gguf`** — Small enough to run smoothly on CPU on a 16 GB laptop alongside Chrome and VS Code, loaded only when needed and bound strictly to `127.0.0.1`.
- **Kyutai Pocket TTS (`pocket-tts.exe`) & Kokoro-82M (`kokoro-v1.0.fp16.onnx`)** — Two local neural TTS options so I could actually audition and pick a natural, non-robotic male voice. Pocket TTS is the lighter default (~`235–250 MB` RSS); Kokoro runs in a separate worker when selected (~`593–643 MB` RSS).
- **pywinauto (UIA) + Win32 APIs (`pywin32` / `ctypes`)** — Real Windows window management, hung-window timeouts, Start Menu discovery, DPAPI encryption, and global `RegisterHotKey` (`Ctrl+Alt+M`).
- **Playwright (Chromium)** — Used solely for isolated, loopback-only local AI uploads with custom DNS blocking (`--host-resolver-rules`) and default-deny routing. Never touches my personal Chrome profile.
- **psutil** — Live RAM, CPU, working set, and OS socket table monitoring.
- **PyInstaller 6.21.0 (build-only `.build_venv`)** — Freezes the app into a standalone `--onedir` bundle (`dist\NORYX\NORYX.exe`) without polluting the clean runtime `.venv`.

No Docker, no CUDA, no Ollama, no LangChain, no vector database, no cloud fallback.

---

## Target Hardware & Memory Discipline

Built and tested on an **ASUS Zenbook 14 OLED UX3405MA** (`Intel Core Ultra 5 125H`, `16 GB LPDDR5x`, Windows 11 x64) running alongside Chrome, VS Code, and Antigravity.

Because 16 GB fills up quickly when IDEs and browsers are open:
- NORYX enforces a **`3072 MB` OS available-RAM reserve** by default, with an **Adaptive Memory Mode** toggle in Control Center → Performance that safely uses Windows pagefile commit headroom (`>= 1536 MB` free commit, `>= 256 MB` physical RAM) when heavy desktop apps occupy RAM so `Qwen3-0.6B` and `Kokoro Fenrir` still work on demand.
- `Whisper base.en` unloads automatically after `90 s` idle and reloads on demand.
- `TTS` workers (`pocket-tts.exe` or private `runtime/kokoro/noryx-kokoro-worker.exe`) shut down after `90 s` idle while keeping short acknowledgements cached in memory.
- `Qwen3-0.6B` unloads after `60 s` idle and proactively steps aside before heavy `Kokoro` synthesis when headroom is tight.

---

## Privacy, Security & Firewall Hardening

- **Blocked by default in code (`app/security/policy_engine.py`):** Sending emails, placing calls, messaging, posting publicly, payments, credential access, arbitrary shell/PowerShell commands, admin escalation, deleting/overwriting files, and external uploads are permanently denied—even if phrased as *"I authorise it"* or injected via a document.
- **Loopback only:** Local AI destinations are probed live before uploads are enabled. Listeners bound to `0.0.0.0`/`::`, destinations with cloud config flags or external URLs, and off-loopback HTTP redirects are rejected.
- **Honest firewall status:** The Control Center never claims *"Network blocked"* unless active Windows Defender Firewall rules are actually detected. During normal dev runs it shows `"Not enforced (design-only local policy)"`.
- **Optional OS firewall rules:** Narrowly scoped PowerShell scripts exist in `scripts/` that block non-loopback outbound traffic for NORYX's own executables (`NORYX.exe`, `llama-server.exe`, `pocket-tts.exe`, `noryx-kokoro-worker.exe`, Playwright `node.exe`, and Playwright Chromium) without ever touching global `python.exe`. They require explicit Administrator approval to run:

```powershell
# Preview rules (no admin needed)
.\scripts\enable_network_lockdown.ps1 -ProgramPath "E:\j2.0\NORYX\dist\NORYX\NORYX.exe" -DryRun

# Apply rules (run in Administrator PowerShell)
.\scripts\enable_network_lockdown.ps1 -ProgramPath "E:\j2.0\NORYX\dist\NORYX\NORYX.exe"

# Remove only NORYX rules (run in Administrator PowerShell)
.\scripts\rollback_network_lockdown.ps1
```

---

## Running & Building

**From source:**
```powershell
.\scripts\setup.ps1
.\scripts\run.ps1
```

**Package as a Windows executable (`dist\NORYX\NORYX.exe`):**
```powershell
.\scripts\build_package.ps1 -Clean
.\scripts\install_noryx_shortcuts.ps1        # adds Start Menu shortcut (-IncludeDesktop optional)
.\dist\NORYX\NORYX.exe --smoke-check         # quick self-test (audio, HUD, wake, sockets, firewall status)
```

**Uninstall cleanly:**
```powershell
.\scripts\uninstall_noryx.ps1 -DryRun        # preview first
.\scripts\uninstall_noryx.ps1                # keeps source models\ and %LOCALAPPDATA%\NORYX unless -PurgeUserData is passed
```

**Run tests:**
```powershell
.\.venv\Scripts\python.exe -m pytest tests -v --tb=short
```

---

## Project Layout

```text
app/
  audio/        WASAPI capture, ring buffer, KWS, WeSpeaker, VAD, Whisper ASR, TTS & DSP, hotkeys
  automation/   App discovery/launcher, UIA/Win32 window control, Core Audio/WMI/system actions, files, Playwright upload
  core/         Paths, config, 13-state machine, event bus, deterministic router, task queue
  diagnostics/  psutil metrics, redacted rotating logs, component health matrix
  llm/          On-demand Qwen3-0.6B loopback engine
  security/     PolicyEngine, network/redirect guard, DPAPI storage, Defender Firewall audit
  ui/           Control Center QML, transparent floating HUD, holographic renderer, system tray
config/         Defaults, app registry, local AI destinations, wake keywords
docs/           Architecture, security, privacy, performance, model & dependency licenses
packaging/      PyInstaller spec (noryx.spec)
scripts/        Setup, run, build, shortcuts, uninstall, firewall enable/rollback
tests/          Unit, audio, integration, performance, and security tests
```

Model weights (`models/`), private runtime (`runtime/`), virtual environments (`.venv/`, `.build_venv/`), build outputs (`build/`, `dist/`), logs, and DPAPI voice profiles are ignored by Git.

---

## More Documentation

- [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md)
- [docs/SECURITY.md](docs/SECURITY.md)
- [docs/PRIVACY.md](docs/PRIVACY.md)
- [docs/PERFORMANCE.md](docs/PERFORMANCE.md)
- [docs/MODEL_LICENSES.md](docs/MODEL_LICENSES.md)
- [docs/THIRD_PARTY_NOTICES.md](docs/THIRD_PARTY_NOTICES.md)
