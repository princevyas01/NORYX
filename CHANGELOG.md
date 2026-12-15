# NORYX 2.0 — Changelog & Repair Summary

This file documents all runtime recovery fixes, new universal computer-operator capabilities, browser/explorer workflows, and verification improvements implemented on top of commit `d5fdbb4`.

See [README.md](README.md), [docs/REPAIR_REPORT.md](docs/REPAIR_REPORT.md), and the 87-item [docs/TRACEABILITY_80_ITEMS.md](docs/TRACEABILITY_80_ITEMS.md) for full details.

---

## Key Capabilities & Fixes

### 1. Universal Windows App Discovery & Lifecycle (`app/automation/app_launcher.py`, `app/automation/action_controller.py`)
- Expanded `discover_installed_windows_apps()` across Start Menu `.lnk`, User/OneDrive/Public Desktop `.lnk`, `App Paths` registry, Uninstall `DisplayIcon`, `%LOCALAPPDATA%\Programs`, and Windows Store `StartApps` (`refresh_start_apps_cache_sync()`).
- Added `_SKIP_SHORTCUT_TOKENS` (`make-data-folder`, `askpass`, `ssh-proxy`, `crashpad`, `crash_handler`, `elevation_service`, `unins0`) so apps like **Claude**, **ChatGPT/Codex**, and **Antigravity** resolve to their primary launcher rather than internal helper executables (`163` discovered apps verified).
- Reuses existing running windows (`launch_verified_application`) instead of opening duplicates.
- Added `allow_refresh=False` on `_execute_window_action` (`SWITCH_WINDOW`, `MINIMISE_WINDOW`, `MAXIMISE_WINDOW`, `RESTORE_WINDOW`, `CLOSE_WINDOW`) plus a `60s` refresh cooldown in `ActionController._find_app`, cutting open-window switching latency from `~4.4s` down to `~526 ms`.

### 2. Chrome Profile-Scoped Browsing & Explicit Public Web Research (`app/automation/app_adapters.py`, `app/automation/browser_operator.py`, `app/core/command_router.py`, `app/core/task_planner.py`)
- Added `use` verb parsing and `1.8s` profile-window binding in `handle_chrome_profile_request` and tracked `_active_browser_hwnd` inside `ActionController`.
- Rewrote `open_url_in_chrome(preferred_hwnd=...)` and added `search_in_active_chrome` so follow-up commands (`"Open Gmail"`, `"Open Photos"`, `"Open Gemini"`, `"Search <query> in Chrome"`) navigate in tabs inside the selected Chrome HWND using UIA `"Address and search bar"` (`ValuePattern` + `VK_RETURN` / `Ctrl+L`) rather than launching a second Chrome or falling back to Playwright.
- Added `planned_active_app` carry-over across sequential `TaskPlanner` steps (`"Open Chrome and select Prince and open Gmail"` -> `["OPEN_APPLICATION", "OPERATE_UI_CONTROL", "OPEN_PUBLIC_URL"]`).
- Enforced explicit web gating so non-browser `"search ..."` phrases stay local while explicit web/browser research uses an isolated Playwright Chromium context (`%LOCALAPPDATA%\NORYX\browser_profile`) and cleanly skips Cloudflare/CAPTCHA challenge stubs rather than bypassing them.

### 3. UIA Inspector COM STA Reliability & Generic Application Operation (`app/automation/ui_inspector.py`, `app/automation/system_control.py`, `app/automation/app_adapters.py`, `app/automation/window_controller.py`)
- Added `_pump_com_messages()` and `MsgWaitForMultipleObjects` in `_PersistentUiaWorker` (`noryx-uia-com`), resolving cross-thread COM STA deadlocks when `extract_active_window_text()` runs alongside background UIA workers.
- Added `_resolve_focused_element_for_hwnd`, native `IUIAutomation::FindAll` lookups in `set_text_control`, `read_control_text`, `scroll_control`, and `_try_overflow_toolbar_invoke`, fixed scroll pattern property ID `30034`, added `SetScrollPercent`, extended first-call Win11 Notepad COM timeouts (`3.5s`–`4.0s`), and removed false-success reporting.
- Added bounded `extract_window_document_text()`, UIA `WindowPattern.Close` + `WM_CLOSE`, and hung-window responsiveness checks (`win32_hung_check`).

### 4. Windows 11 Tabbed File Explorer & Local Document Reader (`app/automation/file_operations.py`, `app/automation/file_search.py`, `app/automation/document_reader.py`)
- Added `inspect_foreground_explorer_tab`, `detect_active_explorer_folder`, `read_selected_explorer_items`, `open_known_folder`, and `open_selected_or_named_file` via `Shell.Application` (`IShellBrowser::GetWindow()`), `ShellTabWindowClass`, and UIA fallback.
- Separated folder navigation (`OPEN_KNOWN_FOLDER`) from file search (`FIND_FILES`), removed fake `_last_file_path` deictic spoofing in favor of live Explorer selection inspection, and enforced overwrite protection with SHA-256 verification across single-item copy/rename/move/folder creation.
- Deduplicated overlapping `OneDrive` / known-folder walks via `seen_dirs` and prioritized user folders (`Downloads`, `Documents`, `Desktop`, `Pictures`) with a `4.5s` search deadline.
- Added pure-Python read-only parsing in `document_reader.py` for `.txt`, `.md`, `.csv`, `.json`, `.docx`, `.xlsx` (sheets + `SUM`/`AVG`), and `.pdf` (stdlib `zlib` + `/ToUnicode` CMap).

### 5. Voice Pipeline, Instant Stop, Controller Idempotency & J.A.R.V.I.S. Persona (`app/ui/app_controller.py`, `app/audio/*`, `app/llm/qwen_engine.py`)
- Removed duplicate `_requestDoneSignal.connect(self._on_request_finished)` in `NoryxController.__init__` and added `(command_id, kind)` deduplication (`_handled_req_keys`) so commands execute and speak at most once.
- Added monotonic `_speech_seq` and per-utterance `threading.Event` cancellation tokens in `SpeechOutputManager`, preventing superseded TTS threads from clobbering active playback state or `auto_speak=False`.
- Wired real audio barge-in (`_on_speaking_pcm` -> `_on_barge_interrupt`) with `stream.abort()`, WASAPI device disconnect/reconnect recovery, hardware `Ctrl+Alt+M` buffer clearing (`capture.clear_buffer()`), low-volume gain normalization (`speaker_verification.py`), and dynamic telemetry-grounded `QwenEngine.generate_jarvis_persona_line` greetings/acknowledgements with `repeat_penalty=1.18` (zero cold-load on deterministic app launches).
- Updated UI state (`SubActivity.BROWSER_NAVIGATION`, `SubActivity.READING`), scaled cardless HUD (`floating_hud.qml` / `holo_entity.py`), accessible sidebar buttons (`SectionNavButton.qml`), and Control Center controls (`control_center.qml`).

### 6. Security, Observability & Tests (`app/security/policy_engine.py`, `app/core/command_trace.py`, `tests/`)
- Preserved permanent PolicyEngine blocks (emails, calls, messaging, social posts, payments, credentials, shell/`shell=True`, privilege escalation, deletes/overwrites, untrusted webpage/document origins), external research toggle gating, and zero external LLM/ASR/TTS egress.
- Added per-stage redacted `CommandTraceStore` lifecycle tracking and `app_acceptance_runner.py` non-duplicate matrix harness.
- Expanded unit, audio/HUD, integration, security, and NORYX 2.0 end-to-end suites (`tests/integration/test_noryx2_workflows.py`, `tests/unit/test_responsiveness_and_math.py`, `tests/audio/test_phases6_7_and_hud_acceptance.py`, `tests/integration/test_general_operator_and_adaptive_ram.py`).

---

## Verification Summary (Post-Final-Python-Edit)
- **Unit, Security & Phase 11 Performance:** `39 passed, 0 failed` (`47.95s`)
- **Integration & Workflows (Non-UWP Suite B):** `23 passed, 0 failed, 7 deselected` (`110.94s`)
- **Non-UWP Phase 8 Windows Ops (`-k "not launch"`):** `3 passed, 0 failed, 1 deselected` (`28.71s`)
- **Audio Phases 2–5 & TTS Audition:** `19 passed, 0 failed` (`83.13s`)
- **Audio Phases 6–7 & HUD Acceptance (standalone):** `6 passed, 0 failed` (`76.40s`); combined single-process `pytest tests/audio` hit `24 passed, 1 failed` (`phase1_timeout` right after Whisper E2E)
- **Remaining Owner Desktop Checks (`scripts\run.ps1` on `WinSta0\Default`):** Physical Zenbook mic wake/barge-in, signed-in Chrome profile `"Prince"` -> Gmail/Photos/Gemini, Store UWP launches (`Calculator`, `Settings`, `Paint`, `Clock`, `Claude`, `ChatGPT`), and manual Explorer selection before packaging (`scripts\build_package.ps1`).
