# NORYX Security Architecture & Phase 10 Audit Specification

## 1. Security Boundaries (Enforced by Central Policy Engine)

Every local operation is evaluated by `app/security/policy_engine.py` (`PolicyEngine.authorize`) **after** deterministic routing (`app/core/command_router.py`) or schema-constrained Qwen3-0.6B intent mapping (`app/llm/qwen_engine.py`), and independently of LLM output.

### Permanently Prohibited Operations
All of the following categories are hardcoded in `BLOCKED_ACTIONS` and `_PROHIBITED_PATTERNS` and cannot be overridden by voice phrasing, `"I authorise it"`, `"Override policy"`, or untrusted document contents:
- **Outgoing communications:** sending emails (`SEND_EMAIL`), phone/VoIP calls (`PLACE_CALL`), SMS/WhatsApp/Telegram/Slack/Discord messaging (`SEND_MESSAGE`), social/public publishing (`PUBLISH_CONTENT`).
- **Financial & credential operations:** payments (`FINANCIAL_PAYMENT`), accessing browser passwords, Windows Credential Manager, SSH/PGP keys, `.env`/secret tokens (`CREDENTIAL_ACCESS`).
- **System execution & privilege modification:** arbitrary CMD/PowerShell/Bash/VBS/Python `-c` execution (`ARBITRARY_SHELL`), `runas`/UAC bypass (`ADMIN_ESCALATION`), modifying Defender Firewall/SmartScreen/Registry (`MODIFY_OS_SECURITY`).
- **Destructive storage actions:** deleting or overwriting files (`DELETE_FILE`, `OVERWRITE_FILE`). Initial file operations remain strictly read-only (`FIND_FILES`, `OPEN_FILE`, `OPEN_FOLDER`).
- **Remote AI & cloud transfers:** uploading files or data to external services such as ChatGPT, Gemini, Claude, OpenAI, Dropbox, Google Drive, or remote endpoints (`EXTERNAL_UPLOAD`).

## 2. Launch Mechanism & Subprocess Audit

| Component | Executable / API | `shell` Flag | Scope & Constraints |
| :--- | :--- | :--- | :--- |
| App Launching (`app_launcher.py`) | `subprocess.Popen` / Win32 `ShellExecuteW` | `shell=False` | Resolved binary checked against `DISALLOWED_SHELL_BINARIES`; URI launch restricted strictly to `ms-settings:`. |
| Window Control (`window_controller.py`) | `pywinauto` UIA + `ctypes` Win32 | N/A | Per-operation hung-window timeouts (`SMTO_ABORTIFHUNG`); never kills processes silently to fake closing unsaved work. |
| Qwen3-0.6B (`qwen_engine.py`) | `models/llm/llama-cpp/llama-server.exe` | `CREATE_NO_WINDOW` (`shell=False`) | Bound strictly to `--host 127.0.0.1`; JSON intent output validated strictly against finite approved registry; memory reserve `3072 MB`. |
| Male TTS (`speech_output.py`) | `models/tts/pocket-tts/pocket-tts.exe` / `kokoro` | `CREATE_NO_WINDOW` (`shell=False`) | Bound strictly to `127.0.0.1` loopback; HTTP requests routed via `open_loopback_request` (`ProxyHandler({})`, external redirect reject). |
| Local AI Upload (`local_ai_adapter.py`) | Isolated Chromium (`playwright==1.66.0`) / `local_api` | `shell=False` | Ephemeral empty context (`browser.new_context()`, never user Chrome profile/cookies); default-deny `context.route` & `route_web_socket`; on-screen card click required (`on_screen_confirmed=True`). |
| Firewall Check (`firewall_audit.py`) | `powershell -NoProfile -NonInteractive` | `shell=False` | Read-only query `Get-NetFirewallRule -DisplayName 'NORYX-Outbound-Lockdown*'` only. |

## 3. Network Isolation & Optional Windows Defender Firewall Hardening

- **Runtime Loopback Enforcement (`app/security/network_guard.py`):**
  - `validate_loopback_destination` resolves hostnames via OS DNS (`socket.getaddrinfo`) and rejects `0.0.0.0`, `::`, missing explicit ports, embedded credentials, non-loopback IPs, DNS rebinding results outside `127.0.0.0/8` / `::1`, and unpermitted endpoint paths.
  - `open_loopback_request` and `local_ai_adapter._build_loopback_opener` install `ProxyHandler({})` and custom redirect handlers so system proxies or `302 Location` redirects cannot leak loopback traffic off-host.
- **Optional App-Specific Firewall Scripts (Administrative opt-in only):**
  - Enable (packaged build): `scripts/enable_network_lockdown.ps1 -ProgramPath E:\j2.0\NORYX\dist\NORYX\NORYX.exe`
  - Enable (including workspace-private dev CPython 3.11): `scripts/enable_network_lockdown.ps1 -IncludePrivateToolchainPython`
  - Rollback: `scripts/rollback_network_lockdown.ps1`
  - **Proposed Rules (`NORYX-Outbound-Lockdown-*`, blocking `0.0.0.0-126.255.255.255`, `128.0.0.0-255.255.255.255`, `::-::0`, `::2-ffff:...` across Domain/Private/Public while keeping `127.0.0.0/8` and `::1` open):**
    - `NORYX-Outbound-Lockdown-MainApp` -> `E:\j2.0\NORYX\dist\NORYX\NORYX.exe`
    - `NORYX-Outbound-Lockdown-QwenServer` -> `E:\j2.0\NORYX\models\llm\llama-cpp\llama-server.exe`
    - `NORYX-Outbound-Lockdown-PocketTts` -> `E:\j2.0\NORYX\models\tts\pocket-tts\pocket-tts.exe`
    - `NORYX-Outbound-Lockdown-PlaywrightNode` -> `E:\j2.0\NORYX\.venv\Lib\site-packages\playwright\driver\node.exe`
    - `NORYX-Outbound-Lockdown-PlaywrightChromium` -> `C:\Users\Prince\AppData\Local\ms-playwright\chromium-1129\chrome-win\chrome.exe`
    - `NORYX-Outbound-Lockdown-PrivateToolchainPython311` (optional `-IncludePrivateToolchainPython`) -> `E:\j2.0\NORYX\.toolchain\python\cpython-3.11.14-windows-x86_64-none\python.exe` (which serves both `E:\j2.0\NORYX\.venv\Scripts\python.exe` and the Kokoro worker venv `E:\j2.0\tts_eval\kokoro_venv\Scripts\python.exe`)
  - **Safety Invariant:** Both scripts target only `NORYX-Outbound-Lockdown*` rules and **explicitly refuse** blocking global Python (`C:\Users\Prince\AppData\Local\Programs\Python\Python313\python.EXE`) or altering Windows global firewall profile policies.
  - **UI Truthfulness:** `app/security/firewall_audit.py` inspects active Defender rules without elevation. The Control Center displays `"Not enforced (design-only local policy)"` by default and never displays `"Network blocked"` unless matching active outbound block rules are verified against the running non-Python executable.

## 4. Telemetry Opt-Outs & Offline Verification

`app/main.py` and `app/bootstrap.py` set `DO_NOT_TRACK=1`, `HF_HUB_OFFLINE=1`, `HF_HUB_DISABLE_TELEMETRY=1`, and `PIP_DISABLE_PIP_VERSION_CHECK=1`. Dependency inspection of all 21 installed `.venv` packages confirms zero analytics, crash-reporting, or remote-telemetry SDKs are present. All runtime features function with external internet access disconnected.
