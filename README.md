# NORYX — Local-Only Voice-Controlled Windows Operator

NORYX is a lightweight, offline-first Windows 11 x64 desktop assistant built with Python 3.11 and PySide6/Qt Quick.

## Current Status
- **Phase 0:** Environment, Architecture, Dependency & Licence Verification — **Completed & Approved**
- **Phase 1:** Desktop Shell, Control Center, Tray Integration & Procedural Golden Holographic Entity — **In Progress**
- Voice capture, wake-word detection, speaker verification, ASR, LLM routing, TTS, Windows automation, and local AI file upload are **not yet implemented** (Phases 2–9).

## Security & Local-Only Guarantee
- All speech, speaker verification, command interpretation, and speech synthesis run locally on the laptop.
- No telemetry, remote APIs, cloud fallback, outgoing calls, emails, messaging, or external uploads exist.
- Runtime network policy restricts local AI integrations strictly to loopback (`127.0.0.1`, `localhost`, `::1`).

## Quick Start (Phase 1 Shell)
```powershell
.\scripts\setup.ps1
.\scripts\run.ps1
```
