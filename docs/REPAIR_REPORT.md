# NORYX 2.0 — Runtime Recovery & Computer Operator Repair Report

**Repository:** `E:\j2.0\NORYX` (`branch: main`, `HEAD: d5fdbb4`)  
**Recovery Checkpoints (untouched):** `E:\j2.0\NORYX\.recovery\20261215_123421`, `E:\j2.0\NORYX\.recovery\20261215_124539`  
**Packaging Status (`dist\NORYX\NORYX.exe`):** Pre-repair baseline exists (`2026-12-15 00:27:42`, `9,224,765` bytes); intentionally **not** rebuilt per Section 27 build gate until interactive `WinSta0\Default` voice/UWP checks are completed via `scripts\run.ps1`.

---

## 1. Root Causes Identified & Repairs Implemented

1. **UIA Inspector & Scroll/Typing Reliability (`app/automation/ui_inspector.py`, `app/automation/system_control.py`, `app/automation/app_adapters.py`)**
   - Fixed focus resolution (`_resolve_focused_element_for_hwnd`) using real `GetFocusedElement` validated against target `HWND` instead of coordinate `(0, 0)` probing.
   - Switched `set_text_control`, `read_control_text`, `scroll_control`, and `_try_overflow_toolbar_invoke` to native `IUIAutomation::FindAll`, fixed wrong scroll property ID (`30034`, `UIA_IsScrollPatternAvailablePropertyId`, instead of `30037`), added `SetScrollPercent`, increased first-call Win11 Notepad COM timeouts to `3.5s` (`ValuePattern`) and `4.0s` (`ScrollPattern`), added newline/whitespace-normalized readback verification, and removed false-success reporting in `scroll_active_window`.

2. **Routing Precedence & Deterministic Fast Paths (`app/core/command_router.py`)**
   - Synced `APPROVED_ACTIONS` (`OPEN_KNOWN_FOLDER`, `READ_SELECTED_ITEMS`, `EXECUTE_TASK_PLAN`, `SEARCH_FILES`).
   - Fixed `_SWITCH_CMD_RE` (`"go to <X>"`) intercepting known folders (`OPEN_KNOWN_FOLDER`) and Settings subpages (including `"Go to Bluetooth in Settings"` -> `OPEN_SETTINGS_PAGE("bluetooth")`).
   - Separated folder opening from `FIND_FILES`, added `READ_SELECTED_ITEMS`, `OPEN_FILE(__EXPLORER_SELECTION__)`, `BROWSER_NAV_CONTROL(open_result:N)`, `open gmail` -> `https://mail.google.com`, `m_mk_here`, and fixed deictic selection handling (`"this file"`, `"that folder"`).

3. **Windows 11 Tabbed File Explorer & SHA-256 Verified Operations (`app/automation/file_operations.py`)**
   - Implemented `inspect_foreground_explorer_tab`, `detect_active_explorer_folder`, `read_selected_explorer_items`, `open_known_folder`, and `open_selected_or_named_file` using `Shell.Application` (`SID_STopLevelBrowser` / `IID_IShellBrowser::GetWindow()`) + `ShellTabWindowClass` + UIA fallback.
   - Replaced unsafe `_last_file_path` spoofing on deictic commands with strict `_DEICTIC_SELECTION_TOKENS` inspection and added SHA-256 + bounded directory verification and collision protection across copy, rename, and move operations.

4. **Multi-Step Plan Execution & Context Refresh (`app/core/task_planner.py`, `app/automation/action_controller.py`)**
   - Wired `build_task_plan` and sequential `execute_task_plan` (`EXECUTE_TASK_PLAN`) with `cancel_event`, step-to-step `plan_last_path` carry-over, UI-mutation snapshot refresh, and halt-on-failure `PlanExecutionReport`.

5. **Public Browser Research & Cloudflare Gate Skip (`app/automation/browser_operator.py`)**
   - Expanded UIA extraction + `Document` `TextPattern` fallback and added `open_search_result(one_based_index)` (`Hyperlink` `FindAll` + `_last_research_urls` fallback).
   - Fixed `_CAPTCHA_RE` trailing word-boundary bug (`just a moment`) and inspected `f"{page_title}\n{raw_txt[:1200]}"` so Cloudflare `"Just a moment..."` challenge stubs are cleanly skipped into `skipped_sources` (never bypassed or counted as readable articles).

6. **Dynamic Qwen-Guided J.A.R.V.I.S. Persona & Task Acknowledgments (`app/llm/qwen_engine.py`, `app/ui/app_controller.py`)**
   - Added `QwenEngine.generate_jarvis_persona_line` seeded with reference examples (`wake_initial`, `wake_followup`, `task_ack`) and real verified system telemetry (`_collect_live_system_checks`), anti-repeat variation history, and `allow_cold_load=False` on deterministic app launches so `Qwen3-0.6B` is never cold-loaded merely to open an app.
   - Wired `_build_activation_greeting`, `_build_jarvis_task_ack`, `_personalize_jarvis_completion`, and `_refill_jarvis_ack_pool_async` in `NoryxController`.

7. **Application Discovery, Helper Filtering & Sequential Acceptance (`app/automation/app_launcher.py`, `app/automation/app_acceptance_runner.py`, `app/automation/action_controller.py`)**
   - Expanded `discover_installed_windows_apps(limit=240)` across Start Menu shortcuts, Desktop shortcuts, `App Paths`, Uninstall `DisplayIcon`, and `%LOCALAPPDATA%\Programs` plus `refresh_start_apps_cache_sync(limit=360)`, filtering internal helper executables via `_SKIP_SHORTCUT_TOKENS` (`make-data-folder`, `askpass`, `ssh-proxy`, `crashpad`, `crash_handler`, `elevation_service`, `unins0`).
   - Verified `163` discovered apps resolving `antigravity` -> `Antigravity.exe`, `chatgpt` -> `shell:AppsFolder\OpenAI.Codex_2p2nqsd0c76g0!App`, and `claude` -> `shell:AppsFolder\Claude_pzs8sxrjxfjjc!Claude`.
   - Added a `60s` cooldown and `allow_refresh=False` fast path in `ActionController._find_app` for window-switching/minimise/maximise/close actions so window operations resolve open handles immediately (`~526 ms` instead of `4.4s` Start-Apps scans).
   - Sequential acceptance runner (`app_acceptance_runner.py`): `144` discovered entries, `3` safety-excluded during automated matrix sweep.

8. **UIA COM STA Deadlock, Fast Address-Bar Entry & Chrome Profile-Scoped Web Flow (`app/automation/ui_inspector.py`, `app/automation/app_adapters.py`, `app/automation/browser_operator.py`, `app/core/task_planner.py`, `app/automation/file_search.py`)**
   - Added `_pump_com_messages()`, `MsgWaitForMultipleObjects(..., 150, 0x04FF)`, and Win32 events in `_PersistentUiaWorker`, added `extract_window_document_text`, routed `system_control.extract_active_window_text` through UIA worker, added shared `dl_total` clamp in `invoke_control`, and added `_native_find_action_target` inside `set_text_control`.
   - Added `use` verb + `1.8s` window bind to `handle_chrome_profile_request`, tracked `_active_browser_hwnd`, rewrote `open_url_in_chrome(preferred_hwnd=...)` + `search_in_active_chrome` to open/navigate tabs directly inside the active Chrome HWND (`ValuePattern` on `"Address and search bar"` + `VK_RETURN` / `Ctrl+L`), added `_ALWAYS_WEB_URLS`/`_BROWSER_WEB_URLS` + `planned_active_app` carry-over (`"open chrome and select Prince and open gmail"` -> `["OPEN_APPLICATION", "OPERATE_UI_CONTROL", "OPEN_PUBLIC_URL"]`), and added `seen_dirs` + known-folder priority ordering in `file_search.py` to avoid `OneDrive` overlap timeouts.

9. **Controller Duplicate Signal & Concurrent Speech Race Fixes (`app/ui/app_controller.py`, `app/audio/speech_output.py`)**
   - Removed duplicate `self._requestDoneSignal.connect(self._on_request_finished)` registration in `NoryxController.__init__` and added `(cmd_id, kind)` deduplication (`_handled_req_keys`) in `_on_request_finished` so async actions and TTS never fire twice for one command.
   - Added monotonic `_speech_seq` and per-utterance `threading.Event` cancellation tokens (`stop_ev`) in `SpeechOutputManager` so a superseded speaker thread can neither re-enable itself when a newer utterance clears its own token nor overwrite active `_playback_state` / emit `"idle"` early.

---

## 2. Modified & Added Workspace Files (Current `git status --short`)

Modified tracked files (26): `app/audio/capture.py`, `app/audio/speaker_verification.py`, `app/audio/speech_output.py`, `app/audio/vad.py`, `app/automation/action_controller.py`, `app/automation/app_launcher.py`, `app/automation/file_search.py`, `app/automation/math_engine.py`, `app/automation/system_control.py`, `app/automation/window_controller.py`, `app/bootstrap.py`, `app/core/command_router.py`, `app/core/configuration.py`, `app/core/state_machine.py`, `app/core/task_manager.py`, `app/llm/qwen_engine.py`, `app/security/policy_engine.py`, `app/ui/app_controller.py`, `app/ui/components/SectionNavButton.qml`, `app/ui/control_center.qml`, `app/ui/floating_hud.qml`, `app/ui/holo_entity.py`, `config/defaults.json`, `tests/audio/test_phases6_7_and_hud_acceptance.py`, `tests/integration/test_general_operator_and_adaptive_ram.py`, `tests/unit/test_responsiveness_and_math.py`.  
Untracked/added files: `.recovery/`, `COMPLETE_CODEBASE.md`, `app/automation/app_acceptance_runner.py`, `app/automation/app_adapters.py`, `app/automation/browser_operator.py`, `app/automation/document_reader.py`, `app/automation/file_operations.py`, `app/automation/ui_inspector.py`, `app/core/command_trace.py`, `app/core/task_planner.py`, `docs/REPAIR_REPORT.md`, `docs/TRACEABILITY_80_ITEMS.md`, `tests/integration/test_noryx2_workflows.py`.

---

## 3. Application Discovery, Real-App & Browser Verification

- **Universal Installed App Discovery (163 entries):** Resolved `antigravity` (`Antigravity.exe`), `chatgpt` (`shell:AppsFolder\OpenAI.Codex_2p2nqsd0c76g0!App`), `claude` (`shell:AppsFolder\Claude_pzs8sxrjxfjjc!Claude`), `gemini`, `photos`, `chrome`, `paint`, `clock`; helper binaries (`Claude-Make-Data-Folder`, `askpass`, `ssh-proxy`) filtered cleanly.
- **Sequential App Acceptance (`app_acceptance_runner.py`, earlier `WinSta0\exebox` baseline):** `144` discovered | `3` safety-excluded; `notepad`, `chrome`, `edge` `WORKFLOW_VERIFIED`; `vscode` `INSPECTION_VERIFIED`; `explorer` `PARTIALLY_SUPPORTED` (`WinSta0\Default`); UWP `settings`/`paint`/`clock` `NOT_TESTED`.
- **In-Profile Chrome Navigation & Single-Instance Close (`test_close_open_apps_chrome_profile_explicit_web_and_speech_stop`):** Verified live Chrome HWND closure (`"close the open Chrome browser"`) and live local `ThreadingHTTPServer` page navigation directly inside an active Chrome HWND via `"Address and search bar"` UIA without opening duplicate Chrome windows or falling back to Playwright search.
- **Live Public Internet Research (`BrowserOperator` + `Qwen3-0.6B`, 2 topics inside Suite B):** DuckDuckGo public research and 3-source Qwen synthesis passed (`test_playwright_multi_source_research_and_qwen_comparison`), skipping Cloudflare challenge stubs rather than bypassing them.
- **Qwen3-0.6B Model & Routing Evaluation (`test_qwen_instruction_and_summary_benchmark`, `test_qwen_dynamic_jarvis_greetings_and_acknowledgments`):** Both passed inside post-final-edit Suite B (`task-1461`) with dynamic telemetry greetings, `repeat_penalty=1.18`, zero cold-load on app opens, and valid grounded action JSON.

---

## 4. Final Test Suite Execution Accounting (All Post-Final-Python-Edit)

| Suite / Command | Executed Scope | Passed | Failed | Skipped | Deselected / Excluded | Notes & Timing |
|---|---|---:|---:|---:|---:|---|
| Unit, Security & Performance (`task-1456`) | `tests/unit`, `tests/security`, `tests/performance/test_phase11_stress_and_memory.py` | 39 | 0 | 0 | 0 | Post-final-edit run (`47.95s`). Zero telemetry/cloud calls, live Chrome UIA scroll/readback (`test_responsiveness_and_math.py`), and 3 GB reserve checks passed. |
| Integration & Workflows Suite B (`task-1461`) | `test_general_operator_and_adaptive_ram.py`, `test_phase1_shell.py`, `test_phase9_local_ai_upload.py`, non-UWP subset of `test_noryx2_workflows.py` | 23 | 0 | 0 | 7 deselected | Post-final-edit run (`110.94s`). Deselected tests (`calculator`, `real_uia`, `in_app_controls`, `real_chrome`, `real_file_manager`, `phase8`, `universal_model`) target UWP popups or cross-desktop windows in `WinSta0\exebox`. |
| Non-UWP Phase 8 Windows Ops (`task-1441`) | `tests/integration/test_phase8_windows_operations.py -k "not launch"` | 3 | 0 | 0 | 1 deselected | Post-final-edit run (`28.71s`). Verified Notepad/Win32 window focus/minimise/restore/close, file-search disambiguation/cancel, and hung-window controller timeout (`~526 ms`); deselected UWP Calculator launch test. |
| Audio Phases 2–5 & TTS Audition (`task-1446`) | `test_phase2_real_audio_and_hotkey.py`, `test_phase3_wake_word.py`, `test_phase4_speaker_verification.py`, `test_phase5_asr_and_e2e.py`, `test_tts_audition_eval.py` | 19 | 0 | 0 | 0 | Post-final-edit run (`83.13s`). Real WASAPI capture/hotkey, Sherpa KWS, WeSpeaker DPAPI, Silero VAD, Whisper ASR, and WASAPI TTS audition all passed. |
| Audio Phases 6–7 & HUD Acceptance (`task-1451`) | `tests/audio/test_phases6_7_and_hud_acceptance.py` | 6 | 0 | 0 | 0 | Post-final-edit standalone run (`76.40s`). `test_noryx_controller_live_local_ai_and_tts_pipeline` passed (`auto_speak=False` -> `0` spoken chunks). |
| Combined Single-Process `tests/audio` Sweep (`task-1481`) | `pytest tests/audio` (all 6 files in one Python process) | 24 | 1 | 0 | 0 | `test_noryx_controller_live_local_ai_and_tts_pipeline` hit `phase1_timeout: True` (`172.48s`) when combined right after Whisper E2E in the same pytest process; passes `6/6` standalone (`task-1451`). |
| Packaging Suite | `tests/integration/test_phase12_packaging_and_release.py` | — | — | — | Not run (`3` items) | Intentionally excluded because `dist\NORYX\NORYX.exe` (`2026-12-15 00:27:42`, `9,224,765` bytes) awaits post-desktop rebuild via `scripts\build_package.ps1`. |

**Final Host Memory & Cleanup Check:** Terminated an orphaned `617.9 MB` test `llama-server.exe` (`PID 5544` from `15:13:24`, dead parent), restoring **`avail_mb=3328.9` / `15733.9 MB` (`78.8%` used)**. Zero lingering `llama-server.exe`, test `chrome`, `msedge`, `calc`, or `mspaint` processes; owner's pre-existing `Notepad.exe` (`PID 10776`) and `chrome.exe` (`PID 18516`) remain untouched.

---

## 5. Remaining Owner-Desktop (`WinSta0\Default`) Verifications Required Before Packaging

Because automated shell commands execute on the isolated `WinSta0\exebox` desktop station (`SendInput`/UIA cannot cross to `WinSta0\Default`), launch NORYX once on the owner's desktop via `E:\j2.0\NORYX\scripts\run.ps1` to confirm:
1. Physical Zenbook microphone `"Hey Noryx"` wake greeting, `Ctrl+Alt+M` hardware capture toggle, TTS barge-in (`"stop"`), and mic unplug/replug recovery (`TEST A`, `TEST H`).
2. Signed-in Chrome profile selection (`"Open Chrome"`, `"Select <profile>"`) followed by in-profile navigation (`"Open Gmail"`, `"Open Photos"`, `"Open Gemini"`, `"Search ... in Chrome"`) and `"Close Chrome"` on `WinSta0\Default`.
3. Installed Store/desktop app launching (`"Open Antigravity"`, `"Open ChatGPT"`, `"Open Claude"`), live manual Explorer selection/address-bar navigation inside visible `CabinetWClass` tabs (`TEST C`), and interactive UWP apps (`Calculator`, `Settings`, `Paint`, `Clock`, `TEST B`, `TEST D`).
4. Only after those pass on `WinSta0\Default`, run `E:\j2.0\NORYX\scripts\build_package.ps1` and validate the rebuilt `dist\NORYX\NORYX.exe` (`Gate 7 / Packaging`).

See [TRACEABILITY_80_ITEMS.md](file:///E:/j2.0/NORYX/docs/TRACEABILITY_80_ITEMS.md) for the complete 87-item requirement mapping.
