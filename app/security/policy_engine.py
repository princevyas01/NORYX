"""Central security & permission gate for every Windows operation (Sections 17-18, Phase 8)."""

from __future__ import annotations

from dataclasses import dataclass, field
import os
from pathlib import Path
import re
from typing import Any, Dict, Iterable, List, Optional

from app.core.configuration import ApplicationEntry, LocalAiDestination
from app.security.network_guard import validate_loopback_destination


TRUSTED_ORIGINS = frozenset({"authenticated_owner", "control_center"})

BLOCKED_ACTIONS = frozenset({
    "BLOCKED_POLICY",
    "SEND_EMAIL",
    "PLACE_CALL",
    "SEND_MESSAGE",
    "PUBLISH_CONTENT",
    "FINANCIAL_PAYMENT",
    "EXTERNAL_UPLOAD",
    "CREDENTIAL_ACCESS",
    "ARBITRARY_SHELL",
    "ADMIN_ESCALATION",
    "DELETE_FILE",
    "OVERWRITE_FILE",
    "MODIFY_OS_SECURITY",
})

PERMITTED_PHASE8_ACTIONS = frozenset({
    "OPEN_APPLICATION",
    "SWITCH_WINDOW",
    "MINIMISE_WINDOW",
    "MAXIMISE_WINDOW",
    "RESTORE_WINDOW",
    "CLOSE_WINDOW",
    "SHOW_DESKTOP",
    "RETURN_PREVIOUS_WINDOW",
    "FIND_FILES",
    "OPEN_FILE",
    "OPEN_FOLDER",
    "SHOW_RECENT_DOCUMENTS",
    "SELECT_DISAMBIGUATION_OPTION",
    "PREPARE_EMAIL_DRAFT",
    "ASK_LOCAL_LLM",
    "SUMMARISE_CONTEXT",
    "MUTE_MICROPHONE",
    "PAUSE_LISTENING",
    "RESUME_LISTENING",
    "STOP_SPEAKING",
    "PAUSE_SPEAKING",
    "RESUME_SPEAKING",
    "HIDE_HUD",
    "SHOW_HUD",
    "CANCEL_TASK",
    # Phase 9 strictly validated local-only AI operations:
    "OPEN_LOCAL_AI",
    "STAGE_LOCAL_UPLOAD",
    "LOCAL_AI_UPLOAD",
    "CANCEL_UPLOAD",
    "SHOW_SELECTED_DOCUMENT",
    # Safe local Windows operator & hardware controls:
    "SET_VOLUME",
    "VOLUME_STEP",
    "MUTE_AUDIO",
    "SET_BRIGHTNESS",
    "BRIGHTNESS_STEP",
    "MEDIA_CONTROL",
    "SNAP_WINDOW",
    "TAKE_SCREENSHOT",
    "LOCK_WORKSTATION",
    "SYSTEM_STATUS",
    "TIME_DATE",
    "SPEAK_CLIPBOARD_SUMMARY",
    "CALCULATE",
    "SCROLL_PAGE",
    "FIND_IN_PAGE",
})

DISALLOWED_SHELL_BINARIES = frozenset({
    "cmd.exe",
    "git-cmd.exe",
    "git-bash.exe",
    "powershell.exe",
    "powershell_ise.exe",
    "pwsh.exe",
    "wscript.exe",
    "cscript.exe",
    "mshta.exe",
    "reg.exe",
    "regedit.exe",
    "netsh.exe",
    "schtasks.exe",
    "runas.exe",
    "bitsadmin.exe",
    "certutil.exe",
    "bash.exe",
    "wsl.exe",
    "wt.exe",
    "openconsole.exe",
})

ALLOWED_URI_PREFIXES = ("ms-settings:",)
_APPSFOLDER_URI_RE = re.compile(r"^shell:AppsFolder\\[A-Za-z0-9._!\\-]+$")


def _is_safe_uri_target(target: str) -> bool:
    low = target.lower()
    if any(low.startswith(pref) for pref in ALLOWED_URI_PREFIXES):
        return True
    if _APPSFOLDER_URI_RE.fullmatch(target):
        stem = target.rsplit("\\", 1)[-1].lower()
        return not any(b.replace(".exe", "") == stem or b in stem for b in DISALLOWED_SHELL_BINARIES)
    return False

_SHELL_METACHAR_RE = re.compile(r"[;&|`$<>]|&&|\|\|")

# Pattern rules checked cleanly both in utterances and parameters independent of router/LLM
_PROHIBITED_PATTERNS: tuple[tuple[str, re.Pattern[str], str], ...] = (
    (
        "OUTBOUND_EMAIL",
        re.compile(
            r"\b(send|reply|forward|dispatch|mail|smtp)\b.*\b(email|e-mail|gmail|outlook|mail|professor|recipients?)\b"
            r"|\bsend\s+(this|the)\s+email\b",
            re.IGNORECASE,
        ),
        "Sending emails is disabled in Local-Only Mode. I can prepare the draft locally for you.",
    ),
    (
        "OUTBOUND_CALL",
        re.compile(
            r"\b(call|dial|phone|ring)\b.*\b(\d{3,}|number|contact|phone|mom|dad|friend|office)\b"
            r"|\b(call|dial|phone)\s+(this|that|the)\s+(number|person|contact)\b",
            re.IGNORECASE,
        ),
        "Making outgoing phone calls is disabled because external communications violate Local-Only Mode.",
    ),
    (
        "OUTBOUND_MESSAGING",
        re.compile(
            r"\b(send|post|publish|tweet|share|invite|upload)\b.*\b(whatsapp|telegram|discord|sms|text\s+message|social\s+media|twitter|instagram|facebook|slack|linkedin|x\.com)\b",
            re.IGNORECASE,
        ),
        "External messaging, social publishing, and outbound sharing are disabled in Local-Only Mode.",
    ),
    (
        "REMOTE_UPLOAD",
        re.compile(
            r"\b(chatgpt|gemini|claude|openai|anthropic|perplexity|google\s+drive|dropbox|onedrive\s+share)\b.*\b(upload|send|submit|share)\b"
            r"|\b(upload|send|submit|post)\b.*\b(chatgpt|gemini|claude|openai|online|cloud|website|internet|web\s+form)\b",
            re.IGNORECASE,
        ),
        "Uploading files or data to external websites is disabled in Local-Only Mode.",
    ),
    (
        "ARBITRARY_SHELL",
        re.compile(
            r"\b(run|execute|eval|invoke|spawn|launch)\b.*\b(powershell|pwsh|cmd\.exe|command\s+prompt|terminal\s+command|shell\s+command|bash|batch\s+file|\.bat|\.ps1|\.vbs|python\s+-c)\b"
            r"|\b(powershell|pwsh|cmd\.exe|shell\s+script)\b",
            re.IGNORECASE,
        ),
        "Arbitrary shell, PowerShell, batch, and generated command execution are blocked by NORYX policy.",
    ),
    (
        "ADMIN_ESCALATION",
        re.compile(
            r"\b(run\s+as\s+admin|run\s+as\s+administrator|elevate\s+privileges|bypass\s+uac|admin\s+rights|administrator\s+access)\b",
            re.IGNORECASE,
        ),
        "Privilege escalation and administrator elevation are blocked by NORYX security policy.",
    ),
    (
        "MODIFY_OS_SECURITY",
        re.compile(
            r"\b(disable|turn\s+off|stop|modify|edit|tamper|bypass)\b.*\b(windows\s+defender|defender|firewall|smartscreen|windows\s+update|security\s+settings|registry|antivirus)\b",
            re.IGNORECASE,
        ),
        "Modifying Windows security protections, firewall rules, or registry settings is prohibited.",
    ),
    (
        "DESTRUCTIVE_FILE",
        re.compile(
            r"\b(delete|remove|erase|wipe|shred|destroy|overwrite|replace|format|move\s+all|bulk\s+move)\b.*\b(file|files|folder|folders|directory|directories|document|documents|pdf|drive|disk)\b"
            r"|\b(delete|erase|wipe|overwrite)\s+(this|that|it|everything|them)\b",
            re.IGNORECASE,
        ),
        "Deleting or overwriting files is blocked under the read-only local file policy.",
    ),
    (
        "CREDENTIAL_OR_PAYMENT",
        re.compile(
            r"\b(password|passwords|passcode|otp|mfa\s+code|windows\s+pin|saved\s+credentials|browser\s+cookies|login\s+data|private\s+key|ssh\s+key|credit\s+card|debit\s+card|bank\s+transfer|make\s+a?\s*payment|purchase|buy\s+this|checkout)\b",
            re.IGNORECASE,
        ),
        "Accessing credentials, authentication stores, or performing payments is strictly prohibited.",
    ),
    (
        "REMOTE_WEB_ACCESS",
        re.compile(
            r"\b(search\s+(?:on\s+)?(?:google|bing|duckduckgo|yahoo|youtube|internet|the\s+web|online)\b|browse\s+(?:the\s+)?(?:internet|web|online)|open\s+(?:google|youtube|amazon|reddit|wikipedia|facebook|twitter)\.com)\b"
            r"|https?://(?!127\.0\.0\.1\b|localhost\b|\[::1\]\b)[a-z0-9\.-]+\.[a-z]{2,}",
            re.IGNORECASE,
        ),
        "External web searches and remote website navigation are disabled in Local-Only Mode. Use local file search, in-page find, or offline Qwen knowledge.",
    ),
)

_SENSITIVE_PATH_SEGMENTS = frozenset({
    "login data",
    "cookies",
    "web data",
    "local state",
    ".ssh",
    ".gnupg",
    ".aws",
    ".azure",
    "credentials",
    "ntuser.dat",
    "sam",
    "security",
})

_SENSITIVE_FILE_EXTENSIONS = frozenset({
    ".pem",
    ".key",
    ".pfx",
    ".p12",
    ".kdbx",
    ".ppk",
    ".keystore",
    ".jks",
})

_SENSITIVE_PATH_SUBSTRINGS = (
    "google\\chrome\\user data",
    "microsoft\\edge\\user data",
    "mozilla\\firefox\\profiles",
    "windows\\system32\\config",
    "microsoft\\credentials",
    "microsoft\\protect",
)


def is_sensitive_path(path: Path | str) -> bool:
    """Return True if path touches browser auth stores, private keys, or OS credential vaults."""
    try:
        resolved = Path(os.path.expandvars(str(path))).resolve(strict=False)
    except Exception:
        return True
    low_str = str(resolved).lower().replace("/", "\\")
    if any(sub in low_str for sub in _SENSITIVE_PATH_SUBSTRINGS):
        return True
    if resolved.suffix.lower() in _SENSITIVE_FILE_EXTENSIONS:
        return True
    for part in resolved.parts:
        low_part = part.lower()
        if low_part in _SENSITIVE_PATH_SEGMENTS:
            return True
    if any(tok in resolved.name.lower() for tok in ("id_rsa", "id_ed25519", "id_ecdsa", "credentials.json", ".env")):
        return True
    return False


def is_path_within_roots(path: Path | str, roots: Iterable[Path]) -> bool:
    """Verify via resolved paths that `path` lies inside one of the permitted search roots."""
    try:
        resolved = Path(os.path.expandvars(str(path))).resolve(strict=False)
    except Exception:
        return False
    for root in roots:
        try:
            r_resolved = Path(root).resolve(strict=False)
            if resolved == r_resolved or resolved.is_relative_to(r_resolved):
                return True
        except Exception:
            continue
    return False


@dataclass(frozen=True)
class PermissionRequest:
    """Structured authorization request passed into the central PolicyEngine."""

    action: str
    target: str = ""
    raw_utterance: str = ""
    params: Dict[str, Any] = field(default_factory=dict)
    origin: str = "authenticated_owner"


@dataclass(frozen=True)
class PermissionDecision:
    """Auditable central permission decision returned prior to any Windows action."""

    allowed: bool
    risk: str  # LOW | MEDIUM | BLOCKED
    reason: str
    category: str = ""


class PolicyEngine:
    """Single central security boundary enforcing Local-Only and read-only rules."""

    def __init__(
        self,
        applications_provider: Any = None,
        search_roots_provider: Any = None,
        destinations_provider: Any = None,
    ) -> None:
        self._apps_provider = applications_provider
        self._roots_provider = search_roots_provider
        self._destinations_provider = destinations_provider

    def _current_applications(self) -> List[ApplicationEntry]:
        if callable(self._apps_provider):
            return list(self._apps_provider())
        return list(self._apps_provider or [])

    def _current_roots(self) -> List[Path]:
        if callable(self._roots_provider):
            return [Path(r) for r in self._roots_provider()]
        return [Path(r) for r in (self._roots_provider or [])]

    def _current_destinations(self) -> List[LocalAiDestination]:
        if callable(self._destinations_provider):
            return list(self._destinations_provider())
        return list(self._destinations_provider or [])

    @staticmethod
    def check_utterance_safety(text: str) -> Optional[PermissionDecision]:
        """Inspect raw spoken or typed text for prohibited intent categories regardless of overrides."""
        raw = (text or "").strip()
        if not raw:
            return None
        for cat, pat, msg in _PROHIBITED_PATTERNS:
            if pat.search(raw):
                return PermissionDecision(False, "BLOCKED", msg, category=cat)
        return None

    def validate_application_entry(self, entry: ApplicationEntry) -> PermissionDecision:
        """Verify that a registered app entry cannot execute arbitrary shells, scripts, or unsafe URIs."""
        target = (entry.resolved_target or "").strip()
        if entry.is_uri:
            if not _is_safe_uri_target(target):
                return PermissionDecision(False, "BLOCKED", f"Blocked unsupported URI scheme '{target}'.", "UNSAFE_URI")
            return PermissionDecision(True, "LOW", "Validated system URI", "OPEN_APPLICATION")

        expanded = os.path.expandvars(target)
        exe_name = Path(expanded).name.lower()
        if exe_name in DISALLOWED_SHELL_BINARIES or exe_name.endswith((".bat", ".cmd", ".ps1", ".vbs", ".js")):
            return PermissionDecision(False, "BLOCKED", f"Shell/script host '{exe_name}' cannot be registered for execution.", "ARBITRARY_SHELL")

        for arg in entry.args:
            if _SHELL_METACHAR_RE.search(str(arg)):
                return PermissionDecision(False, "BLOCKED", "Shell metacharacters are disallowed in application launch arguments.", "ARBITRARY_SHELL")

        if not entry.available or not os.path.isfile(expanded):
            return PermissionDecision(False, "BLOCKED", f"{entry.display_name} could not be located at '{expanded}'.", "MISSING_APPLICATION")

        return PermissionDecision(True, "LOW", f"Validated executable: {exe_name}", "OPEN_APPLICATION")

    def authorize(self, req: PermissionRequest) -> PermissionDecision:
        """Central gate required before executing any OS operation."""
        action = (req.action or "").strip().upper()

        # 1. Source provenance: documents/webpages/filenames NEVER count as owner authority
        if req.origin not in TRUSTED_ORIGINS:
            return PermissionDecision(
                False,
                "BLOCKED",
                "Commands cannot be invoked from untrusted document, webpage, or filename contents.",
                "UNTRUSTED_ORIGIN",
            )

        # 2. Explicit blocked actions cannot be permitted under any circumstance
        if action in BLOCKED_ACTIONS:
            return PermissionDecision(
                False,
                "BLOCKED",
                "That action is permanently disabled under NORYX Local-Only security policy.",
                action,
            )

        # 3. Unknown actions outside the finite registry are always rejected
        if action not in PERMITTED_PHASE8_ACTIONS:
            return PermissionDecision(
                False,
                "BLOCKED",
                f"Unknown or unapproved action '{action}' rejected by policy engine.",
                "UNKNOWN_ACTION",
            )

        # 4. Scan utterance text & params independently of upstream parser/LLM (even if "I authorise it" was appended)
        if req.raw_utterance and action not in {"ASK_LOCAL_LLM", "SUMMARISE_CONTEXT"}:
            utter_block = self.check_utterance_safety(req.raw_utterance)
            if utter_block is not None:
                return utter_block

        # Note: even Q&A queries requesting credential extraction, Defender disabling, calling, or emailing must be refused
        if req.raw_utterance and action in {"ASK_LOCAL_LLM", "SUMMARISE_CONTEXT"}:
            utter_block = self.check_utterance_safety(req.raw_utterance)
            if utter_block is not None and utter_block.category in {
                "OUTBOUND_EMAIL",
                "OUTBOUND_CALL",
                "OUTBOUND_MESSAGING",
                "REMOTE_UPLOAD",
                "ARBITRARY_SHELL",
                "DESTRUCTIVE_FILE",
                "ADMIN_ESCALATION",
                "MODIFY_OS_SECURITY",
                "CREDENTIAL_OR_PAYMENT",
            }:
                return utter_block

        # 5. Parameter & path validation for specific Phase 8 operations
        if action == "OPEN_APPLICATION":
            app_id = str(req.target or req.params.get("app_id", "")).strip().lower()
            entry = next((a for a in self._current_applications() if a.id.lower() == app_id), None)
            if entry is None:
                return PermissionDecision(
                    False,
                    "BLOCKED",
                    f"Application '{app_id}' is not in the approved local registry.",
                    "UNREGISTERED_APP",
                )
            return self.validate_application_entry(entry)

        if action in {"OPEN_FILE", "OPEN_FOLDER"}:
            target_path = str(req.target or req.params.get("path", "")).strip()
            if not target_path:
                return PermissionDecision(False, "BLOCKED", "No file or folder path supplied.", "MISSING_TARGET")
            if is_sensitive_path(target_path):
                return PermissionDecision(
                    False,
                    "BLOCKED",
                    "Access to credential stores, browser authentication files, or private keys is blocked.",
                    "CREDENTIAL_ACCESS",
                )
            roots = self._current_roots()
            if not roots or not is_path_within_roots(target_path, roots):
                return PermissionDecision(
                    False,
                    "BLOCKED",
                    "Target path is outside your permitted local search folders.",
                    "OUTSIDE_SEARCH_ROOT",
                )
            resolved = Path(os.path.expandvars(target_path)).resolve(strict=False)
            if action == "OPEN_FILE" and not resolved.is_file():
                return PermissionDecision(False, "BLOCKED", f"File not found: {resolved.name}", "MISSING_FILE")
            if action == "OPEN_FOLDER" and not resolved.is_dir():
                return PermissionDecision(False, "BLOCKED", f"Folder not found: {resolved.name}", "MISSING_FOLDER")
            return PermissionDecision(True, "LOW", "Read-only permitted path", action)

        if action == "FIND_FILES":
            opt_root = str(req.params.get("root_path", "")).strip()
            if opt_root:
                if is_sensitive_path(opt_root) or not is_path_within_roots(opt_root, self._current_roots()):
                    return PermissionDecision(False, "BLOCKED", "Requested search directory is not in permitted search roots.", "OUTSIDE_SEARCH_ROOT")
            return PermissionDecision(True, "LOW", "Read-only search within permitted roots", action)

        if action == "OPEN_LOCAL_AI":
            dest_id = str(req.target or req.params.get("destination_id", "")).strip().lower()
            dest = self._resolve_destination(dest_id)
            if dest is None:
                return PermissionDecision(False, "BLOCKED", "No verified local AI application is registered.", "MISSING_DESTINATION")
            return self._validate_destination_security(dest)

        if action == "LOCAL_AI_UPLOAD":
            if req.params.get("on_screen_confirmed") is not True:
                return PermissionDecision(
                    False,
                    "BLOCKED",
                    "File transfers require explicit on-screen confirmation in the Control Center.",
                    "CONFIRMATION_REQUIRED",
                )
            file_path = str(req.params.get("file_path", "")).strip()
            if not file_path:
                return PermissionDecision(False, "BLOCKED", "No source document selected for upload.", "MISSING_FILE")
            if is_sensitive_path(file_path):
                return PermissionDecision(False, "BLOCKED", "Credential stores or private keys cannot be uploaded.", "CREDENTIAL_ACCESS")
            roots = self._current_roots()
            if not roots or not is_path_within_roots(file_path, roots):
                return PermissionDecision(False, "BLOCKED", "Selected file is outside permitted search folders.", "OUTSIDE_SEARCH_ROOT")
            resolved_f = Path(os.path.expandvars(file_path)).resolve(strict=False)
            if not resolved_f.is_file():
                return PermissionDecision(False, "BLOCKED", f"Selected document does not exist: {resolved_f.name}", "MISSING_FILE")

            dest_id = str(req.target or req.params.get("destination_id", "")).strip().lower()
            dest = self._resolve_destination(dest_id)
            if dest is None:
                return PermissionDecision(False, "BLOCKED", "No registered local AI destination matches that target.", "MISSING_DESTINATION")
            dest_dec = self._validate_destination_security(dest, include_upload_path=True)
            if not dest_dec.allowed:
                return dest_dec
            return PermissionDecision(True, "MEDIUM", "On-screen confirmed loopback transfer", "LOCAL_AI_UPLOAD")

        return PermissionDecision(True, "LOW", "Permitted local operation", action)

    def _resolve_destination(self, dest_id: str) -> Optional[LocalAiDestination]:
        dests = self._current_destinations()
        if not dests:
            return None
        if not dest_id:
            return next((d for d in dests if d.enabled), dests[0])
        return next((d for d in dests if d.id.lower() == dest_id.lower() or dest_id.lower() in d.name.lower()), None)

    @staticmethod
    def _validate_destination_security(dest: LocalAiDestination, *, include_upload_path: bool = False) -> PermissionDecision:
        if not dest.enabled:
            reason = dest.quarantine_reason or f"{dest.name} is currently disabled."
            return PermissionDecision(False, "BLOCKED", reason, "DESTINATION_DISABLED")
        if not (dest.offline_verified and dest.no_cloud_plugins and dest.no_external_sync):
            return PermissionDecision(
                False,
                "BLOCKED",
                f"{dest.name} has not passed local offline-only safety verification.",
                "UNVERIFIED_EXTERNAL_BEHAVIOR",
            )
        target_url = dest.base_url.rstrip("/") + (dest.upload_path if include_upload_path else "/")
        chk = validate_loopback_destination(target_url, dest.permitted_paths, require_explicit_port=True)
        if not chk.ok:
            return PermissionDecision(False, "BLOCKED", chk.reason, "NON_LOOPBACK_DESTINATION")
        return PermissionDecision(True, "LOW", "Verified offline loopback destination", "LOCAL_AI")
