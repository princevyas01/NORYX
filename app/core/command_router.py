"""Deterministic finite action router & Local-Only security policy gate."""

from __future__ import annotations

from dataclasses import dataclass
import os
import re
import subprocess
from typing import List, Optional, Sequence

from app.automation.app_launcher import match_registered_application
from app.automation.math_engine import extract_math_expression
from app.core.configuration import ApplicationEntry, LocalAiDestination
from app.security.policy_engine import PolicyEngine


APPROVED_ACTIONS = frozenset({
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
    "OPEN_LOCAL_AI",
    "STAGE_LOCAL_UPLOAD",
    "LOCAL_AI_UPLOAD",
    "CANCEL_UPLOAD",
    "SHOW_SELECTED_DOCUMENT",
    "PREPARED_EMAIL_HOLD",
    "PREPARE_EMAIL_DRAFT",
    "CALCULATE",
    "SCROLL_PAGE",
    "FIND_IN_PAGE",
    "CANCEL_TASK",
    "MUTE_MICROPHONE",
    "PAUSE_LISTENING",
    "RESUME_LISTENING",
    "START_CONTINUOUS_LISTENING",
    "STOP_CONTINUOUS_LISTENING",
    "STOP_SPEAKING",
    "PAUSE_SPEAKING",
    "RESUME_SPEAKING",
    "HIDE_HUD",
    "SHOW_HUD",
    "ASK_LOCAL_LLM",
    "SUMMARISE_CONTEXT",
    "BLOCKED_POLICY",
})


@dataclass(frozen=True)
class CommandRouteResult:
    """Validated command interpretation & security decision."""

    action: str
    permitted: bool
    used_llm: bool
    spoken_response: str
    target_id: str = ""
    detailed_llm: bool = False
    allow_brief_reasoning: bool = True
    policy_reason: str = ""
    secondary_target: str = ""


_OPEN_CMD_RE = re.compile(
    r"^\s*(?:please\s+|can\s+you\s+|could\s+you\s+)?(?:open\s+up|open|launch|start|run|bring\s+up)\s+(?:the\s+)?(.+?)(?:\s+now|\s+please)?[\.\!\?]*$",
    re.IGNORECASE,
)
_SWITCH_CMD_RE = re.compile(
    r"^\s*(?:please\s+|can\s+you\s+)?(?:switch\s+to|focus(?:\s+on)?|activate|go\s+to)\s+(?:the\s+)?(.+?)(?:\s+window|\s+now|\s+please)?[\.\!\?]*$",
    re.IGNORECASE,
)
_MINIMISE_CMD_RE = re.compile(
    r"^\s*(?:please\s+)?(?:minimise|minimize)\s+(?:the\s+)?(.+?)(?:\s+window|\s+please)?[\.\!\?]*$",
    re.IGNORECASE,
)
_MAXIMISE_CMD_RE = re.compile(
    r"^\s*(?:please\s+)?(?:maximise|maximize)\s+(?:the\s+)?(.+?)(?:\s+window|\s+please)?[\.\!\?]*$",
    re.IGNORECASE,
)
_RESTORE_CMD_RE = re.compile(
    r"^\s*(?:please\s+)?restore\s+(?:the\s+)?(.+?)(?:\s+window|\s+please)?[\.\!\?]*$",
    re.IGNORECASE,
)
_CLOSE_CMD_RE = re.compile(
    r"^\s*(?:please\s+)?close\s+(?:the\s+)?(.+?)(?:\s+window|\s+please)?[\.\!\?]*$",
    re.IGNORECASE,
)
_OPTION_CHOICE_RE = re.compile(
    r"^\s*(?:open\s+)?(?:option|choice|number|item|#)\s*(\d+)\s*[\.\!\?]*$",
    re.IGNORECASE,
)
_ORDINAL_MAP = {
    "first": "1", "first one": "1", "the first one": "1", "open the first one": "1",
    "second": "2", "second one": "2", "the second one": "2", "open the second one": "2",
    "third": "3", "third one": "3", "the third one": "3", "open the third one": "3",
    "fourth": "4", "fourth one": "4", "the fourth one": "4", "open the fourth one": "4",
}

_FILE_FIND_RE = re.compile(
    r"^\s*(?:please\s+|can\s+you\s+)?(?:find|locate|search\s+for|show\s+me)\s+.+$",
    re.IGNORECASE,
)
_EMAIL_DRAFT_RE = re.compile(
    r"^\s*(?:please\s+|can\s+you\s+)?(?:write|draft|prepare|compose)\s+(?:an?\s+)?email\b",
    re.IGNORECASE,
)
_OPEN_LOCAL_AI_RE = re.compile(
    r"^(?:local\s+ai(?:\s+(?:application|app|assistant|workspace|interface))?|local\s+assistant)$",
    re.IGNORECASE,
)
_UPLOAD_CMD_RE = re.compile(
    r"^\s*(?:please\s+|can\s+you\s+|could\s+you\s+)?upload\s+(.+?)(?:\s+now|\s+please)?[\.\!\?]*$",
    re.IGNORECASE,
)
_UPLOAD_TO_RE = re.compile(
    r"^(.+?)\s+(?:to|into)\s+(?:my\s+|the\s+)?(.+)$",
    re.IGNORECASE,
)
_QUESTION_STARTERS = (
    "what ", "who ", "why ", "how ", "when ", "where ", "explain ",
    "describe ", "define ", "tell me ", "compare ", "difference between ",
    "can you explain", "could you explain", "summarize ", "summarise ",
)

_TENS_WORDS = {
    "twenty": 20, "thirty": 30, "forty": 40, "fifty": 50,
    "sixty": 60, "seventy": 70, "eighty": 80, "ninety": 90,
}
_UNIT_WORDS = {
    "zero": 0, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8, "nine": 9,
    "ten": 10, "eleven": 11, "twelve": 12, "thirteen": 13, "fourteen": 14, "fifteen": 15, "sixteen": 16,
    "seventeen": 17, "eighteen": 18, "nineteen": 19,
}


def _extract_percent(text: str) -> Optional[int]:
    m = re.search(r"\b(\d{1,3})\s*(?:percent|%)?", text)
    if m:
        return max(0, min(100, int(m.group(1))))
    m_comp = re.search(
        r"\b(twenty|thirty|forty|fifty|sixty|seventy|eighty|ninety)(?:[\s-]+(one|two|three|four|five|six|seven|eight|nine))?\b",
        text,
    )
    if m_comp:
        val = _TENS_WORDS[m_comp.group(1)] + (_UNIT_WORDS[m_comp.group(2)] if m_comp.group(2) else 0)
        return max(0, min(100, val))
    for tok, fixed in (("hundred", 100), ("full", 100), ("max", 100), ("half", 50)):
        if re.search(rf"\b{tok}\b", text):
            return fixed
    for word, val in sorted(_UNIT_WORDS.items(), key=lambda kv: -len(kv[0])):
        if re.search(rf"\b{re.escape(word)}\b", text):
            return val
    return None


def _route_system_and_media(norm: str) -> Optional[CommandRouteResult]:
    """Match direct Windows system, hardware, media, clock, screenshot & info commands."""
    # Time & Date
    if any(p in norm for p in ("what time is it", "current time", "tell me the time", "what is the time", "what day is it", "what is the date", "today's date", "todays date")):
        return CommandRouteResult("TIME_DATE", True, False, "")

    # Battery & Resource queries
    if any(p in norm for p in ("battery level", "battery status", "battery percentage", "how much battery", "check battery")):
        return CommandRouteResult("SYSTEM_STATUS", True, False, "", target_id="battery")
    if any(p in norm for p in ("cpu usage", "ram usage", "memory usage", "disk space", "storage space", "system status", "system info", "how is my ram", "how is cpu")):
        return CommandRouteResult("SYSTEM_STATUS", True, False, "", target_id="all")

    # Screenshot & Lock screen
    if any(p in norm for p in ("take a screenshot", "take screenshot", "capture screenshot", "capture the screen", "screenshot")):
        return CommandRouteResult("TAKE_SCREENSHOT", True, False, "")
    if norm in {"lock screen", "lock the screen", "lock computer", "lock my computer", "lock pc", "lock workstation"}:
        return CommandRouteResult("LOCK_WORKSTATION", True, False, "")

    # Snap foreground window
    if norm in {"snap left", "snap window left", "snap to left", "snap this window left", "move window left"}:
        return CommandRouteResult("SNAP_WINDOW", True, False, "", target_id="left")
    if norm in {"snap right", "snap window right", "snap to right", "snap this window right", "move window right"}:
        return CommandRouteResult("SNAP_WINDOW", True, False, "", target_id="right")

    # Audio volume & system mute (keep NORYX microphone phrases distinct above!)
    if norm in {"mute audio", "mute sound", "mute volume", "mute system audio", "mute speakers"}:
        return CommandRouteResult("MUTE_AUDIO", True, False, "", target_id="mute")
    if norm in {"unmute audio", "unmute sound", "unmute volume", "unmute system audio", "unmute speakers"}:
        return CommandRouteResult("MUTE_AUDIO", True, False, "", target_id="unmute")
    if "volume" in norm or "sound" in norm:
        if any(k in norm for k in ("up", "increase", "raise", "louder", "higher")):
            return CommandRouteResult("VOLUME_STEP", True, False, "", target_id="10")
        if any(k in norm for k in ("down", "decrease", "lower", "quieter", "softer")):
            return CommandRouteResult("VOLUME_STEP", True, False, "", target_id="-10")
        pct = _extract_percent(norm)
        if pct is not None and any(k in norm for k in ("set", "to", "at", "volume")):
            return CommandRouteResult("SET_VOLUME", True, False, "", target_id=str(pct))

    # Display brightness
    if "brightness" in norm or "screen" in norm:
        if "brightness" in norm and any(k in norm for k in ("up", "increase", "raise", "brighter", "higher")):
            return CommandRouteResult("BRIGHTNESS_STEP", True, False, "", target_id="15")
        if ("brightness" in norm and any(k in norm for k in ("down", "decrease", "lower", "dimmer"))) or norm in {"dim the screen", "dim screen"}:
            return CommandRouteResult("BRIGHTNESS_STEP", True, False, "", target_id="-15")
        if "brightness" in norm:
            pct = _extract_percent(norm)
            if pct is not None:
                return CommandRouteResult("SET_BRIGHTNESS", True, False, "", target_id=str(pct))

    # Media transport
    if any(p in norm for p in ("play pause", "pause music", "play music", "pause media", "resume music", "toggle music")):
        return CommandRouteResult("MEDIA_CONTROL", True, False, "", target_id="play_pause")
    if any(p in norm for p in ("next track", "next song", "skip track", "skip song")):
        return CommandRouteResult("MEDIA_CONTROL", True, False, "", target_id="next")
    if any(p in norm for p in ("previous track", "previous song", "last song", "prev track")):
        return CommandRouteResult("MEDIA_CONTROL", True, False, "", target_id="prev")

    # Local UI scrolling & in-page Ctrl+F search on open window
    amt = "more" if any(w in norm for w in ("more", "lot", "further", "page")) else "normal"
    if any(p in norm for p in ("scroll to top", "go to top", "top of page", "top of the page")):
        return CommandRouteResult("SCROLL_PAGE", True, False, "", target_id="top", secondary_target="normal")
    if any(p in norm for p in ("scroll to bottom", "go to bottom", "bottom of page", "bottom of the page")):
        return CommandRouteResult("SCROLL_PAGE", True, False, "", target_id="bottom", secondary_target="normal")
    if norm in {"scroll up", "scroll up more", "scroll up a bit", "page up", "scroll back up"} or norm.startswith("scroll up "):
        return CommandRouteResult("SCROLL_PAGE", True, False, "", target_id="up", secondary_target=amt)
    if norm in {"scroll down", "scroll down more", "scroll down a bit", "page down", "scroll further", "scroll"} or norm.startswith("scroll down "):
        return CommandRouteResult("SCROLL_PAGE", True, False, "", target_id="down", secondary_target=amt)

    m_fip = re.match(
        r"^(?:please\s+)?(?:find|search)\s+(?:on\s+|in\s+)?(?:this\s+|the\s+)?(?:page|screen|document)\s+(?:for\s+)?(.+)$",
        norm,
    ) or re.match(
        r"^(?:please\s+)?(?:find|search)\s+(.+?)\s+(?:on|in)\s+(?:this\s+|the\s+)?(?:page|screen|document)$",
        norm,
    )
    if m_fip and m_fip.group(1).strip():
        return CommandRouteResult("FIND_IN_PAGE", True, False, "", target_id=m_fip.group(1).strip())
    return None


def evaluate_policy_restrictions(text: str) -> Optional[CommandRouteResult]:
    """Enforce central Local-Only and read-only safety restrictions before routing any command."""
    decision = PolicyEngine.check_utterance_safety(text)
    if decision is not None and not decision.allowed:
        return CommandRouteResult(
            action="BLOCKED_POLICY",
            permitted=False,
            used_llm=False,
            spoken_response=decision.reason,
            policy_reason=decision.category or decision.reason,
        )
    return None


def _clean_app_phrase(phrase: str, apps: List[ApplicationEntry]) -> str:
    raw = phrase.strip().lower()
    if raw in {"this", "this window", "current", "current window", "active window", "it"}:
        return "__THIS__"
    if raw in {"previous", "previous window", "last", "last window", "previous application"}:
        return "__PREV__"
    matched = match_registered_application(raw, apps)
    return matched.id if matched is not None else raw


def _match_destination_id(phrase: str, destinations: Sequence[LocalAiDestination]) -> str:
    low = re.sub(r"\s+", " ", (phrase or "").strip().lower())
    if not low:
        return ""
    if _OPEN_LOCAL_AI_RE.match(low):
        enabled = next((d for d in destinations if d.enabled), None)
        return enabled.id if enabled is not None else (destinations[0].id if destinations else "")
    for d in destinations:
        if low == d.id.lower() or low == d.name.lower() or d.id.lower() in low or d.name.lower() in low:
            return d.id
    return "__UNKNOWN_DEST__:" + low


def route_deterministic_command(
    text: str,
    applications: List[ApplicationEntry],
    destinations: Optional[Sequence[LocalAiDestination]] = None,
) -> Optional[CommandRouteResult]:
    """Match unambiguous deterministic commands first without waking the local LLM."""
    blocked = evaluate_policy_restrictions(text)
    if blocked is not None:
        return blocked

    dest_list = list(destinations or ())
    norm = re.sub(r"[\.\!\?,]+$", "", (text or "").strip().lower())
    norm = re.sub(r"\s+", " ", norm)
    if not norm:
        return None

    # Disambiguation selection & active task cancellation
    m_opt = _OPTION_CHOICE_RE.match(norm)
    if m_opt:
        return CommandRouteResult("SELECT_DISAMBIGUATION_OPTION", True, False, "", target_id=m_opt.group(1))
    if norm in _ORDINAL_MAP:
        return CommandRouteResult("SELECT_DISAMBIGUATION_OPTION", True, False, "", target_id=_ORDINAL_MAP[norm])
    if norm in {"cancel upload", "cancel this upload", "cancel the upload", "abort upload", "abort this upload"}:
        return CommandRouteResult("CANCEL_UPLOAD", True, False, "Upload cancelled.")
    if norm in {
        "show me the selected document",
        "show the selected document",
        "show selected document",
        "which document is selected",
        "what document is selected",
        "what file is selected",
    }:
        return CommandRouteResult("SHOW_SELECTED_DOCUMENT", True, False, "")
    if norm in {"cancel task", "cancel the task", "cancel operation", "abort task", "stop task", "cancel search"}:
        return CommandRouteResult("CANCEL_TASK", True, False, "Cancelling operation.")

    # Voice & listening controls
    if any(p in norm for p in ("mute your microphone", "mute microphone", "mute mic", "turn off microphone", "microphone off")):
        return CommandRouteResult("MUTE_MICROPHONE", True, False, "Muting microphone.")
    if any(
        p in norm
        for p in (
            "stop continuous listening",
            "exit continuous listening",
            "exit conversation mode",
            "standby mode",
            "go to standby",
        )
    ):
        return CommandRouteResult("STOP_CONTINUOUS_LISTENING", True, False, "Returning to standby.")
    if any(
        p in norm
        for p in (
            "start continuous listening",
            "continuous listening",
            "listen continuously",
            "keep listening",
            "always listen",
            "conversation mode",
        )
    ):
        return CommandRouteResult("START_CONTINUOUS_LISTENING", True, False, "Continuous listening enabled.")
    if any(p in norm for p in ("pause listening", "stop listening", "quiet mode")):
        return CommandRouteResult("PAUSE_LISTENING", True, False, "Pausing listening.")
    if any(p in norm for p in ("resume listening", "start listening")):
        return CommandRouteResult("RESUME_LISTENING", True, False, "Listening.")
    if any(p in norm for p in ("stop speaking", "stop talking", "cancel speech", "shut up", "be quiet")):
        return CommandRouteResult("STOP_SPEAKING", True, False, "")
    if any(p in norm for p in ("pause speaking", "pause speech")):
        return CommandRouteResult("PAUSE_SPEAKING", True, False, "")
    if any(p in norm for p in ("resume speaking", "continue speaking")):
        return CommandRouteResult("RESUME_SPEAKING", True, False, "")
    if norm in {"hide hud", "hide the hud", "hide hologram"}:
        return CommandRouteResult("HIDE_HUD", True, False, "Hiding HUD.")
    if norm in {"show hud", "show the hud", "show hologram"}:
        return CommandRouteResult("SHOW_HUD", True, False, "Showing HUD.")

    sys_route = _route_system_and_media(norm)
    if sys_route is not None:
        return sys_route

    # Safe local email draft preparation only (never transmits or opens webmail)
    if _EMAIL_DRAFT_RE.match(norm):
        return CommandRouteResult(
            action="PREPARE_EMAIL_DRAFT",
            permitted=True,
            used_llm=False,
            spoken_response="Prepared a local email draft in the Control Center for manual review and copying.",
            target_id=(text or "").strip(),
        )

    # Desktop & Window controls (Phase 8)
    if norm in {"show desktop", "show the desktop", "minimise all", "minimize all", "minimise all windows", "minimize all windows"}:
        return CommandRouteResult("SHOW_DESKTOP", True, False, "")
    if norm in {
        "return to previous application",
        "return to the previous application",
        "return to previous app",
        "return to the previous window",
        "back to previous window",
        "previous application",
    }:
        return CommandRouteResult("RETURN_PREVIOUS_WINDOW", True, False, "")

    m_sw = _SWITCH_CMD_RE.match(norm)
    if m_sw:
        target = _clean_app_phrase(m_sw.group(1), applications)
        if target in {"code editor", "editor", "text editor"}:
            return None
        return CommandRouteResult("SWITCH_WINDOW", True, False, "", target_id=target)

    m_min = _MINIMISE_CMD_RE.match(norm)
    if m_min:
        return CommandRouteResult("MINIMISE_WINDOW", True, False, "", target_id=_clean_app_phrase(m_min.group(1), applications))

    m_max = _MAXIMISE_CMD_RE.match(norm)
    if m_max:
        return CommandRouteResult("MAXIMISE_WINDOW", True, False, "", target_id=_clean_app_phrase(m_max.group(1), applications))

    m_rest = _RESTORE_CMD_RE.match(norm)
    if m_rest:
        return CommandRouteResult("RESTORE_WINDOW", True, False, "", target_id=_clean_app_phrase(m_rest.group(1), applications))

    m_cls = _CLOSE_CMD_RE.match(norm)
    if m_cls:
        return CommandRouteResult("CLOSE_WINDOW", True, False, "", target_id=_clean_app_phrase(m_cls.group(1), applications))

    # Local recent documents & explicit folder open ("Open my downloads folder" / "Open my NORYX folder")
    if "recent document" in norm or "recent file" in norm:
        return CommandRouteResult("SHOW_RECENT_DOCUMENTS", True, False, "", target_id=(text or "").strip())

    # Safe deterministic arithmetic calculation (also handles "open calculator and calculate ...")
    math_expr = extract_math_expression(norm)
    if math_expr:
        return CommandRouteResult("CALCULATE", True, False, "", target_id=math_expr)

    # Direct local AI destination launch OR whitelisted app launch vs explicit folder/file open
    m_open = _OPEN_CMD_RE.match(norm)
    if m_open:
        raw_target = m_open.group(1).strip()
        stripped_my = re.sub(r"^(?:my|the)\s+", "", raw_target).strip()
        if _OPEN_LOCAL_AI_RE.match(stripped_my):
            dest_id = _match_destination_id(stripped_my, dest_list)
            return CommandRouteResult(
                action="OPEN_LOCAL_AI",
                permitted=True,
                used_llm=False,
                spoken_response="",
                target_id="" if dest_id.startswith("__UNKNOWN_DEST__") else dest_id,
            )
        for d in dest_list:
            if stripped_my == d.id.lower() or stripped_my == d.name.lower():
                return CommandRouteResult("OPEN_LOCAL_AI", True, False, "", target_id=d.id)

        if any(tok in raw_target for tok in ("folder", "directory")) or stripped_my in {"downloads", "documents", "desktop", "pictures", "music", "videos", "screenshots"}:
            return CommandRouteResult("FIND_FILES", True, False, "", target_id=(text or "").strip())

        matched_app = match_registered_application(raw_target, applications)
        if matched_app is not None:
            if matched_app.available:
                return CommandRouteResult(
                    action="OPEN_APPLICATION",
                    permitted=True,
                    used_llm=False,
                    spoken_response=f"Opening {matched_app.display_name}.",
                    target_id=matched_app.id,
                )
            return CommandRouteResult(
                action="OPEN_APPLICATION",
                permitted=True,
                used_llm=False,
                spoken_response=f"{matched_app.display_name} isn't installed or could not be located.",
                target_id=matched_app.id,
                policy_reason="Unavailable application",
            )

        # If target looks like an explicit file/document (e.g. "open report.pdf" or "open my resume"), route to read-only file lookup
        if re.search(r"\.[a-z0-9]{2,5}$", raw_target) or any(w in stripped_my.split() for w in ("file", "document", "report", "resume", "cv", "invoice", "pdf", "spreadsheet", "notes")):
            return CommandRouteResult("FIND_FILES", True, False, "", target_id=(text or "").strip())

    # Local AI file upload staging ("Upload my project report", "Upload the latest PDF from Downloads")
    m_up = _UPLOAD_CMD_RE.match(norm)
    if m_up:
        body = m_up.group(1).strip()
        file_query = body
        dest_id = ""
        m_to = _UPLOAD_TO_RE.match(body)
        if m_to:
            file_query = m_to.group(1).strip()
            dest_phrase = m_to.group(2).strip()
            dest_id = _match_destination_id(dest_phrase, dest_list)
        file_query = re.sub(r"^(?:the|my)\s+", "", file_query).strip() or body
        return CommandRouteResult(
            action="STAGE_LOCAL_UPLOAD",
            permitted=True,
            used_llm=False,
            spoken_response="",
            target_id=file_query,
            secondary_target=dest_id,
        )

    # Read-only local file & folder search ("Find my project report", "Find the latest PDF in Downloads")
    if _FILE_FIND_RE.match(norm):
        return CommandRouteResult("FIND_FILES", True, False, "", target_id=(text or "").strip())

    # Summarisation & question routing indicators -> on-demand Qwen3-0.6B
    detailed = any(k in norm for k in ("in detail", "detailed explanation", "explain more", "longer answer", "step by step", "research"))
    if any(k in norm for k in ("clipboard", "what i copied", "copied text")):
        return CommandRouteResult(
            action="SUMMARISE_CONTEXT",
            permitted=True,
            used_llm=True,
            spoken_response="",
            target_id="__CLIPBOARD__",
            detailed_llm=detailed,
            allow_brief_reasoning=False,
        )
    if any(k in norm for k in ("this page", "the page", "web page", "webpage", "on screen", "on my screen", "active window")) and any(
        w in norm for w in ("summarize", "summarise", "summary", "explain", "humanize", "humanized", "humanised", "humanizr", "about")
    ):
        return CommandRouteResult(
            action="SUMMARISE_CONTEXT",
            permitted=True,
            used_llm=True,
            spoken_response="",
            target_id="__ACTIVE_PAGE__",
            detailed_llm=detailed,
            allow_brief_reasoning=False,
        )
    if norm.startswith("summarise") or norm.startswith("summarize") or "summarise this" in norm or "summarize this" in norm or "summary of" in norm:
        return CommandRouteResult(
            action="SUMMARISE_CONTEXT",
            permitted=True,
            used_llm=True,
            spoken_response="",
            target_id="__ACTIVE_PAGE__",
            detailed_llm=detailed,
            allow_brief_reasoning=False,
        )
    if norm.startswith("research ") or norm.endswith("?") or any(norm.startswith(s) for s in _QUESTION_STARTERS):
        return CommandRouteResult(
            action="ASK_LOCAL_LLM",
            permitted=True,
            used_llm=True,
            spoken_response="",
            detailed_llm=detailed,
            allow_brief_reasoning=True,
        )

    # Glued command prefix typo (e.g. "openchreome", "openchrome", "opencalculator") or bare app name
    if len(norm.split()) == 1:
        m_glued = re.match(r"^(?:open|launch|start)([a-z]{4,})$", norm)
        if m_glued:
            matched_g = match_registered_application(m_glued.group(1), applications)
            if matched_g is not None and matched_g.available:
                return CommandRouteResult(
                    action="OPEN_APPLICATION",
                    permitted=True,
                    used_llm=False,
                    spoken_response=f"Opening {matched_g.display_name}.",
                    target_id=matched_g.id,
                )

    if len(norm.split()) <= 3:
        matched_bare = match_registered_application(norm, applications)
        if matched_bare is not None and matched_bare.available:
            return CommandRouteResult(
                action="OPEN_APPLICATION",
                permitted=True,
                used_llm=False,
                spoken_response=f"Opening {matched_bare.display_name}.",
                target_id=matched_bare.id,
            )
    return None


def launch_whitelisted_application(entry: ApplicationEntry) -> tuple[bool, str]:
    """Legacy wrapper launching a validated whitelisted application without shell=True."""
    if not entry.available or not entry.resolved_target:
        return False, f"{entry.display_name} is not available on this computer."
    try:
        if entry.is_uri:
            if not entry.resolved_target.startswith("ms-settings:"):
                return False, f"Blocked unsupported URI scheme for {entry.display_name}"
            os.startfile(entry.resolved_target)  # noqa: S606
            return True, f"Opening {entry.display_name}."
        cmd = [entry.resolved_target, *list(entry.args or [])]
        subprocess.Popen(
            cmd,
            shell=False,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        return True, f"Opening {entry.display_name}."
    except Exception as exc:
        return False, f"Failed to open {entry.display_name}: {exc}"
