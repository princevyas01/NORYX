# NORYX Local Privacy & Data-Handling Policy

## 1. Zero Cloud Transmission
NORYX performs wake-word detection, speaker verification, speech recognition, command interpretation, local LLM reasoning, and speech synthesis strictly offline on the owner's laptop. No microphone audio, speaker embeddings, speech transcripts, desktop screenshots, local files, or diagnostic logs are uploaded to any external service.

## 2. Audio Buffer & Ephemeral PCM Lifecycle
- **Single Shared Capture Stream (`app/audio/capture.py`):** One 16 kHz mono capture pipeline writes frames into a fixed-capacity in-memory `BoundedRingBuffer`. Old audio overwrites cleanly; zero `.wav` or `.pcm` recordings are written to disk during capture or wake monitoring.
- **Hard Mute (`Ctrl+Alt+M` / Tray / Control Center):** Stops the PortAudio WASAPI stream immediately, releases the input device, and clears buffered audio to zero.
- **Toggling Microphone Privacy:** NORYX mute stops NORYX's own capture stream only; Windows global microphone privacy settings are inspected read-only and never altered.

## 3. Owner Voiceprint Storage (Windows DPAPI)
- Enrollment audio clips (8–10 spoken prompts) are kept purely in RAM until WeSpeaker ResNet34-LM computes the L2-normalized centroid vector, then discarded immediately.
- Only the centroid metadata is persisted at `%LOCALAPPDATA%\NORYX\owner_voice_profile.dpapi`, encrypted per Windows user via `CryptProtectData` (`CRYPTPROTECT_UI_FORBIDDEN`) in `app/security/local_storage.py`.
- Deleting the profile removes `owner_voice_profile.dpapi` and disables voice-verified command execution until re-enrolled.

## 4. Diagnostic Log Redaction (`app/diagnostics/logging.py`)
- Logs written to `logs/noryx.log` (bounded 1 MB × 3 rotating backups) record operational timings (e.g., ASR word count & latency, policy category blocks, component state transitions) without storing raw voice transcripts, private utterance payloads, file contents, or DPAPI secrets.
- `sanitize_log_message()` automatically redacts credential patterns (`bearer`, `token`, `api_key`, `password`, `secret`, `sk-*`) and newlines prior to writing.

## 5. Isolated Local AI File Handling
- Local AI web integrations (`app/automation/local_ai_adapter.py`) never access the user's personal Chrome/Edge profile, saved cookies, or OS credential stores.
- File searches (`app/automation/file_search.py`) inspect file metadata only within user-permitted search roots (Desktop, Documents, Downloads, and explicitly added project folders), excluding `.ssh`, `.gnupg`, browser login/cookie SQLite databases, certificates, `.env`, and password stores.
- File contents are treated strictly as untrusted data and can never alter security policy rules.
