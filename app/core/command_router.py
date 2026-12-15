"""Deterministic finite action router & Local-Only security policy gate."""

from __future__ import annotations

from dataclasses import dataclass
import os
import re
import subprocess
from typing import List, Optional, Sequence
from urllib.parse import quote_plus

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
    "SEARCH_FILES",
    "OPEN_FILE",
    "OPEN_FOLDER",
    "OPEN_KNOWN_FOLDER",
    "READ_SELECTED_ITEMS",
    "EXECUTE_TASK_PLAN",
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
    "BROWSER_RESEARCH",
    "OPEN_PUBLIC_URL",
    "INSPECT_ACTIVE_APP",
    "OPERATE_UI_CONTROL",
    "RESIZE_MOVE_WINDOW",
    "ANALYSE_LOCAL_DOCUMENT",
    "CREATE_DOCUMENT",
    "BROWSER_NAV_CONTROL",
    "COPY_FILE",
    "RENAME_FILE",
    "MOVE_FILE",
    "CREATE_FOLDER",
    "TYPE_IN_ACTIVE_APP",
    "OPEN_SETTINGS_PAGE",
    "COMPOUND_APP_COMMAND",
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
    r"^\s*(?:please\s+|can\s+you\s+|could\s+you\s+)?(?:open\s+up|open|launch|start|run|bring\s+up|pull\s+up)\s+(?:the\s+)?(.+?)(?:\s+now|\s+please)?[\.\!\?]*$",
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
    r"^\s*(?:please\s+|can\s+you\s+|could\s+you\s+)?(?:close|shut(?:\s+down)?|exit|quit)\s+(?:all\s+|any\s+)?(?:the\s+|my\s+)?(.+?)(?:\s+window|\s+windows|\s+now|\s+please)?[\.\!\?]*$",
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
    r"^\s*(?:please\s+|can\s+you\s+|could\s+you\s+|i\s+)?"
    r"(?:find|locate|search\s+for|show\s+me|can'?t\s+find|cannot\s+find|help\s+me\s+find)\s+.+$|"
    r"^\s*(?:where\s+is|where's)\s+(?:my\s+.+|.+\.(?:pdf|docx?|xlsx?|csv|txt|md|pptx?|png|jpg)|.*\b(?:file|folder|directory|document|report|resume|cv|invoice|notes)\b.*)$",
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


def evaluate_policy_restrictions(
    text: str,
    *,
    allow_external_browser_research: bool = False,
) -> Optional[CommandRouteResult]:
    """Enforce central Local-Only and read-only safety restrictions before routing any command."""
    decision = PolicyEngine.check_utterance_safety(
        text,
        allow_external_browser_research=allow_external_browser_research,
    )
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
    raw = re.sub(r"[\.\!\?,]+$", "", phrase.strip().lower())
    raw = re.sub(r"^(?:all|any|the|my|open|opened|active|current|currently\s+open|running)\s+", "", raw).strip()
    if raw in {
        "", "this", "this window", "current", "current window", "active", "active window",
        "open", "open window", "opened", "running", "window", "it", "this app", "current app", "active app",
    }:
        return "__THIS__"
    if raw in {"previous", "previous window", "last", "last window", "previous application"}:
        return "__PREV__"
    matched = match_registered_application(phrase.strip().lower(), apps) or match_registered_application(raw, apps)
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
    *,
    external_browser_research: bool = False,
    previous_calc_value: Optional[str] = None,
    allow_planner: bool = True,
    active_app_id: str = "",
) -> Optional[CommandRouteResult]:
    """Match unambiguous deterministic commands first without waking the local LLM."""
    blocked = evaluate_policy_restrictions(
        text,
        allow_external_browser_research=external_browser_research,
    )
    if blocked is not None:
        return blocked

    dest_list = list(destinations or ())
    active_app_low = (active_app_id or "").strip().lower()
    norm = re.sub(r"[\.\!\?,]+$", "", (text or "").strip().lower())
    norm = re.sub(r"\s+", " ", norm)
    if not norm:
        return None

    # Chrome profile switch/selection when Chrome is already open (keeps "open chrome ... and select a profile" compound)
    if not re.match(r"^(?:open|launch|start)\s+(?:google\s+)?chrome\b", norm):
        m_cprof = re.match(
            r"^(?:please\s+|can\s+you\s+)?(?:select|choose|pick|switch\s+to|use)\s+(?:the\s+|a\s+|my\s+)?(?:(.+?)\s+profile|profile\s+([a-z0-9 _-]{1,28})|(?:chrome|browser)\s+profile(?:\s+([a-z0-9 _-]{1,28}))?|a\s+profile)$",
            norm,
        )
        if m_cprof:
            return CommandRouteResult("OPERATE_UI_CONTROL", True, False, "", target_id="__CHROME_PROFILE__", secondary_target=(text or "").strip())
        if active_app_low in {"chrome", "edge"}:
            m_cprof_bare = re.match(r"^(?:please\s+|can\s+you\s+)?(?:select|choose|pick|switch\s+to|use)\s+([a-z0-9 _-]{2,26})$", norm)
            if m_cprof_bare:
                cand_nm = m_cprof_bare.group(1).strip()
                non_prof_words = {"all", "everything", "that", "it", "this", "result", "link", "option", "choice", "item", "number", "file", "folder", "text", "paragraph", "line", "tab", "window"}
                if cand_nm not in non_prof_words and not any(tok in cand_nm.split() for tok in ("result", "link", "option", "choice", "item", "file", "folder", "tab", "paragraph")):
                    return CommandRouteResult("OPERATE_UI_CONTROL", True, False, "", target_id="__CHROME_PROFILE__", secondary_target=(text or "").strip())

    # Disambiguation selection & active task cancellation
    m_res_ord = re.match(
        r"^(?:please\s+)?(?:open|click|select)\s+(?:the\s+)?(first|second|third|fourth|1st|2nd|3rd|4th|\d+(?:st|nd|rd|th)?)\s+(?:search\s+)?(?:result|link)$",
        norm,
    )
    if m_res_ord:
        ord_tok = m_res_ord.group(1)
        ord_lookup = {"first": "1", "1st": "1", "second": "2", "2nd": "2", "third": "3", "3rd": "3", "fourth": "4", "4th": "4"}
        idx_s = ord_lookup.get(ord_tok, re.sub(r"[^0-9]", "", ord_tok) or "1")
        return CommandRouteResult("BROWSER_NAV_CONTROL", True, False, "", target_id=f"open_result:{idx_s}")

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
    }:
        return CommandRouteResult("SHOW_SELECTED_DOCUMENT", True, False, "")
    if norm in {
        "what file is selected",
        "which file is selected",
        "what folder is selected",
        "which folder is selected",
        "what is selected",
        "what is selected in explorer",
        "what is selected in file explorer",
        "identify the selected file",
        "identify selected file",
        "read selected file",
        "read selected items",
        "show selected item",
    }:
        return CommandRouteResult("READ_SELECTED_ITEMS", True, False, "")
    if norm in {
        "open this file",
        "open the selected file",
        "open selected file",
        "open this document",
        "open the selected document",
        "open selected document",
        "open this folder",
        "open the selected folder",
    }:
        return CommandRouteResult("OPEN_FILE", True, False, "", target_id="__EXPLORER_SELECTION__")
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

    # NORYX 2.0: Browser tab / navigation & editor shortcuts before window regexes ("close this tab" / "switch tab")
    _NAV_ALIASES = {
        "new tab": "new_tab",
        "open new tab": "new_tab",
        "open a new tab": "new_tab",
        "close tab": "close_tab",
        "close this tab": "close_tab",
        "close the tab": "close_tab",
        "close current tab": "close_tab",
        "next tab": "next_tab",
        "switch tab": "next_tab",
        "switch to next tab": "next_tab",
        "switch to the next tab": "next_tab",
        "previous tab": "prev_tab",
        "prev tab": "prev_tab",
        "switch to previous tab": "prev_tab",
        "switch to the previous tab": "prev_tab",
        "go to previous tab": "prev_tab",
        "refresh": "refresh",
        "refresh page": "refresh",
        "refresh this page": "refresh",
        "reload": "refresh",
        "reload page": "refresh",
        "reload this page": "refresh",
        "go back": "back",
        "navigate back": "back",
        "browser back": "back",
        "previous page": "back",
        "go forward": "forward",
        "navigate forward": "forward",
        "browser forward": "forward",
        "next page": "forward",
    }
    if norm in _NAV_ALIASES:
        return CommandRouteResult("BROWSER_NAV_CONTROL", True, False, "", target_id=_NAV_ALIASES[norm])

    _EDITOR_SHORTCUTS = {
        "select all": "select_all",
        "select everything": "select_all",
        "undo": "undo",
        "undo that": "undo",
        "undo last action": "undo",
        "paste": "paste",
        "paste that": "paste",
        "paste it": "paste",
        "press enter": "press_enter",
        "hit enter": "press_enter",
        "press return": "press_enter",
        "copy selection": "copy_selection",
        "copy selected text": "copy_selection",
        "copy that": "copy_selection",
    }
    if norm in _EDITOR_SHORTCUTS:
        return CommandRouteResult(
            "TYPE_IN_ACTIVE_APP",
            True,
            False,
            "",
            target_id=_EDITOR_SHORTCUTS[norm],
            secondary_target=f"__SHORTCUT__:{_EDITOR_SHORTCUTS[norm]}",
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

    # Explicit known-folder navigation & Settings subpages BEFORE _SWITCH_CMD_RE ("go to downloads", "go to bluetooth")
    _KNOWN_FOLDER_NAMES = {"downloads", "documents", "desktop", "pictures", "music", "videos", "screenshots", "this pc"}
    m_kf_go = re.match(
        r"^(?:please\s+|can\s+you\s+)?(?:open|go\s+to|navigate\s+to|show)\s+(?:the\s+|my\s+)?(downloads|documents|desktop|pictures|music|videos|screenshots|this\s+pc)(?:\s+folder|\s+directory)?$",
        norm,
    )
    if m_kf_go:
        return CommandRouteResult("OPEN_KNOWN_FOLDER", True, False, "", target_id=m_kf_go.group(1).strip())

    _SETTINGS_SUBPAGE_MAP = {
        "wifi": "wifi", "wi-fi": "wifi", "wifi settings": "wifi", "wi-fi settings": "wifi", "network settings": "wifi",
        "bluetooth": "bluetooth", "bluetooth settings": "bluetooth",
        "display": "display", "display settings": "display", "screen settings": "display",
        "sound": "sound", "sound settings": "sound", "audio settings": "sound",
        "battery": "battery", "battery settings": "battery", "power settings": "battery",
        "privacy": "privacy", "microphone privacy": "privacy", "microphone privacy settings": "privacy", "privacy settings": "privacy",
        "apps": "apps", "installed apps": "apps", "apps settings": "apps",
        "windows update": "windows_update", "windows update settings": "windows_update",
    }
    m_go_set = re.match(
        r"^(?:please\s+|can\s+you\s+)?(?:go\s+to|open|show)\s+(?:the\s+|my\s+)?(.+?)(?:\s+(?:in|inside|under)\s+(?:windows\s+)?settings)?$",
        norm,
    )
    if m_go_set and m_go_set.group(1).strip() in _SETTINGS_SUBPAGE_MAP:
        return CommandRouteResult("OPEN_SETTINGS_PAGE", True, False, "", target_id=_SETTINGS_SUBPAGE_MAP[m_go_set.group(1).strip()])

    m_sw = _SWITCH_CMD_RE.match(norm)
    if m_sw:
        raw_sw = m_sw.group(1).strip()
        if raw_sw in _KNOWN_FOLDER_NAMES:
            return CommandRouteResult("OPEN_KNOWN_FOLDER", True, False, "", target_id=raw_sw)
        if raw_sw in _SETTINGS_SUBPAGE_MAP:
            return CommandRouteResult("OPEN_SETTINGS_PAGE", True, False, "", target_id=_SETTINGS_SUBPAGE_MAP[raw_sw])
        target = _clean_app_phrase(raw_sw, applications)
        if target in {"code editor", "editor", "text editor"}:
            return None
        is_app_or_win = (
            target in {"__THIS__", "__PREV__"}
            or bool(re.search(r"\b(?:window|app|application)\b", norm))
            or match_registered_application(raw_sw, applications) is not None
        )
        if is_app_or_win:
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
        close_all_flag = bool(re.match(r"^(?:please\s+|can\s+you\s+|could\s+you\s+)?(?:close|shut|exit|quit)\s+all\b", norm))
        return CommandRouteResult(
            "CLOSE_WINDOW",
            True,
            False,
            "",
            target_id=_clean_app_phrase(m_cls.group(1), applications),
            secondary_target="all" if close_all_flag else "",
        )

    # Local recent documents & explicit folder open ("Open my downloads folder" / "Open my NORYX folder")
    if "recent document" in norm or "recent file" in norm:
        return CommandRouteResult("SHOW_RECENT_DOCUMENTS", True, False, "", target_id=(text or "").strip())

    # Safe deterministic arithmetic calculation (also handles "open calculator and calculate ..." + chained "that")
    math_expr = extract_math_expression(norm, previous_value=previous_calc_value)
    if math_expr:
        return CommandRouteResult("CALCULATE", True, False, "", target_id=math_expr)

    # NORYX 2.0: Universal Active Window UI inspection & safe UI automation control
    if norm in {
        "what window is open", "what is this window", "identify this window",
        "identify the active window", "inspect this window", "inspect this app",
        "what controls are here", "read window controls", "what is on screen",
    } or re.match(r"^(?:identify|inspect)\s+(?:this|the\s+active|current)\s+(?:app|application|window)$", norm):
        return CommandRouteResult("INSPECT_ACTIVE_APP", True, False, "")

    m_resize = re.match(
        r"^(?:please\s+)?(?:resize|move)\s+(?:this\s+|the\s+)?window\s+(?:to\s+)?(.+)$",
        norm,
    )
    if m_resize:
        return CommandRouteResult("RESIZE_MOVE_WINDOW", True, False, "", target_id=m_resize.group(1).strip())
    if norm in {"make window smaller", "make this window smaller", "half screen", "half width window"}:
        return CommandRouteResult("RESIZE_MOVE_WINDOW", True, False, "", target_id=norm)

    m_type_ctrl = re.match(
        r"^(?:please\s+)?(?:type|enter)\s+[\"']?(.+?)[\"']?\s+(?:in|into)\s+(?:the\s+)?(.+?)(?:\s+field|\s+box)?$",
        norm,
    )
    if m_type_ctrl:
        raw_t = (text or "").strip()
        m_case = re.match(
            r"^(?:please\s+)?(?:type|enter)\s+[\"']?(.+?)[\"']?\s+(?:in|into)\s+(?:the\s+)?(.+?)(?:\s+field|\s+box)?[.!?]*$",
            raw_t,
            flags=re.IGNORECASE,
        )
        typed_val = (m_case.group(1) if m_case else m_type_ctrl.group(1)).strip()
        ctrl_or_app = m_type_ctrl.group(2).strip()
        app_targets = {"notepad", "chrome", "edge", "vs code", "vscode", "code", "this window", "active window", "current window", "editor"}
        if ctrl_or_app in app_targets:
            pref = "" if "window" in ctrl_or_app or ctrl_or_app == "editor" else ctrl_or_app
            return CommandRouteResult("TYPE_IN_ACTIVE_APP", True, False, "", target_id=typed_val, secondary_target=pref)
        return CommandRouteResult(
            "OPERATE_UI_CONTROL",
            True,
            False,
            "",
            target_id=ctrl_or_app,
            secondary_target=typed_val,
        )

    m_type_bare = re.match(
        r"^(?:please\s+|can\s+you\s+)?(?:type(?:\s+(?:the\s+text|text|this))?|write\s+(?:this|that|text))[:\s]+[\"']?(.+?)[\"']?[.!?]*$",
        (text or "").strip(),
        flags=re.IGNORECASE,
    )
    if m_type_bare and m_type_bare.group(1).strip():
        return CommandRouteResult("TYPE_IN_ACTIVE_APP", True, False, "", target_id=m_type_bare.group(1).strip())

    m_click_ctrl = re.match(
        r"^(?:please\s+)?(?:click|press|tap|hit)\s+(?:the\s+|button\s+)?(.+?)(?:\s+button)?$",
        norm,
    )
    if m_click_ctrl:
        ctrl_tgt = m_click_ctrl.group(1).strip()
        if ctrl_tgt not in {"record", "speak", "mute"}:
            return CommandRouteResult("OPERATE_UI_CONTROL", True, False, "", target_id=ctrl_tgt)

    # NORYX 2.0: Web destinations & in-Chrome profile navigation/search vs multi-source Playwright research
    _ALWAYS_WEB_URLS = {
        "gmail": "https://mail.google.com",
        "google mail": "https://mail.google.com",
        "google photos": "https://photos.google.com",
        "google gemini": "https://gemini.google.com",
        "google drive": "https://drive.google.com",
        "google docs": "https://docs.google.com",
        "google sheets": "https://sheets.google.com",
        "google slides": "https://slides.google.com",
        "google calendar": "https://calendar.google.com",
        "google maps": "https://maps.google.com",
        "google meet": "https://meet.google.com",
        "youtube": "https://www.youtube.com",
        "github": "https://github.com",
        "wikipedia": "https://en.wikipedia.org",
        "perplexity": "https://www.perplexity.ai",
        "stackoverflow": "https://stackoverflow.com",
    }
    _BROWSER_WEB_URLS = {
        **_ALWAYS_WEB_URLS,
        "mail": "https://mail.google.com",
        "photos": "https://photos.google.com",
        "photo": "https://photos.google.com",
        "gemini": "https://gemini.google.com",
        "drive": "https://drive.google.com",
        "docs": "https://docs.google.com",
        "sheets": "https://sheets.google.com",
        "calendar": "https://calendar.google.com",
        "maps": "https://maps.google.com",
        "chatgpt": "https://chatgpt.com",
        "claude": "https://claude.ai",
    }
    if external_browser_research and not re.search(r"\b(?:first|second|third|fourth|1st|2nd|3rd|4th)\s+(?:search\s+)?(?:result|link)\b", norm):
        m_web_in_br = re.match(
            r"^(?:please\s+|can\s+you\s+)?(?:open|go\s+to|launch|visit)\s+(?:the\s+|my\s+)?(.+?)\s+(?:in|on)\s+(?:the\s+)?(?:chrome|google\s+chrome|edge|browser|that\s+profile|this\s+profile)$",
            norm,
        )
        if m_web_in_br:
            site_k = re.sub(r"\s+(?:site|website|page|web\s+app)$", "", m_web_in_br.group(1).strip()).strip()
            if site_k in _BROWSER_WEB_URLS:
                return CommandRouteResult("OPEN_PUBLIC_URL", True, False, "", target_id=_BROWSER_WEB_URLS[site_k])
            if re.fullmatch(r"(?:https?://\S+|[a-z0-9-]+\.(?:com|org|edu|gov|io|net|ai)(?:/\S*)?)", site_k):
                return CommandRouteResult("OPEN_PUBLIC_URL", True, False, "", target_id=site_k)
            if site_k:
                return CommandRouteResult("OPEN_PUBLIC_URL", True, False, "", target_id=f"https://www.google.com/search?q={quote_plus(site_k)}")

        m_svc = re.match(
            r"^(?:please\s+|can\s+you\s+)?(?:open|go\s+to|launch|visit)\s+(?:the\s+|my\s+)?(.+?)$",
            norm,
        )
        if m_svc:
            svc_key = m_svc.group(1).strip()
            if svc_key in _ALWAYS_WEB_URLS:
                return CommandRouteResult("OPEN_PUBLIC_URL", True, False, "", target_id=_ALWAYS_WEB_URLS[svc_key])
            if active_app_low in {"chrome", "edge"} and svc_key in {"mail", "photos", "photo", "gemini", "drive", "docs", "sheets", "calendar", "maps"}:
                return CommandRouteResult("OPEN_PUBLIC_URL", True, False, "", target_id=_BROWSER_WEB_URLS[svc_key])

        # Search directly inside active Chrome profile tab ("search ... in chrome", or "search ..." when Chrome is active)
        has_deep_research_cue = any(c in norm for c in ("research", "compare ", " sources", "internet", "search web", "search the web", "web search", "on the browser", "on browser", "open browser and search", "open chrome and search"))
        has_local_file_cue = any(c in norm for c in ("downloads", "documents", "desktop", "pictures", "folder", "directory", "my file", "project report", "invoice", ".pdf", ".docx", ".xlsx"))
        if not has_deep_research_cue and not has_local_file_cue:
            m_chr_tab_q = re.match(
                r"^(?:please\s+|can\s+you\s+)?(?:(?:search|look\s+up)(?:\s+for)?\s+(.+?)\s+(?:in|inside)\s+(?:the\s+)?(?:chrome|google\s+chrome|that\s+profile|this\s+profile|active\s+tab)|(?:in|inside)\s+(?:the\s+)?(?:chrome|that\s+profile)\s+(?:search|look\s+up)(?:\s+for)?\s+(.+))$",
                norm,
            )
            if m_chr_tab_q:
                q_tok = (m_chr_tab_q.group(1) or m_chr_tab_q.group(2) or "").strip()
                if q_tok:
                    return CommandRouteResult("OPEN_PUBLIC_URL", True, False, "", target_id=f"https://www.google.com/search?q={quote_plus(q_tok)}", secondary_target="chrome_tab_search")
            if active_app_low in {"chrome", "edge"}:
                m_act_q = re.match(r"^(?:please\s+|can\s+you\s+)?(?:search|look\s+up|google)(?:\s+(?:for|about))?\s+(.+)$", norm)
                if m_act_q and m_act_q.group(1).strip() not in {"this", "this thing", "that", "it", "page", "this page"}:
                    q_tok = m_act_q.group(1).strip()
                    return CommandRouteResult("OPEN_PUBLIC_URL", True, False, "", target_id=f"https://www.google.com/search?q={quote_plus(q_tok)}", secondary_target="chrome_tab_search")

    # NORYX 2.0: Explicit Public Browser Research ONLY when user explicitly invokes web/browser/online/search engine
    if external_browser_research and not re.search(r"\b(?:first|second|third|fourth|1st|2nd|3rd|4th)\s+(?:search\s+)?(?:result|link)\b", norm):
        explicit_web_cues = (
            "open chrome",
            "open google chrome",
            "open edge",
            "open browser",
            "open a browser",
            "search web",
            "search the web",
            "internet",
            " online",
            "on browser",
            "on the browser",
            "in browser",
            "in the browser",
            "using browser",
            "on chrome",
            "in chrome",
            "on edge",
            "in edge",
            "on google",
            "search google",
            "search on google",
            "on bing",
            "search bing",
            "on duckduckgo",
            "web search",
            "internet research",
            "compare ",
            " sources",
        )
        has_explicit_web_cue = norm.startswith("google ") or any(cue in norm for cue in explicit_web_cues)
        m_res_multi = (
            re.match(
                r"^(?:please\s+|can\s+you\s+)?(?:open\s+(?:a\s+)?(?:chrome|google\s+chrome|edge|browser)\s*(?:,|and|then)\s*)?"
                r"(?:(?:search|look\s+up)(?:\s+(?:on\s+|in\s+|using\s+)?(?:the\s+)?(?:google|bing|duckduckgo|chrome|edge|web|the\s+web|browser|internet|online))?(?:\s+for)?|"
                r"research(?:\s+(?:on\s+|in\s+)?(?:the\s+)?(?:chrome|edge|web|the\s+web|browser|online|internet))?(?:\s+on|\s+for|\s+about)?|google)\s+(.+)$",
                norm,
            )
            if has_explicit_web_cue
            else None
        )
        if has_explicit_web_cue and m_res_multi:
            raw_topic = m_res_multi.group(1).strip()
            raw_topic = re.sub(
                r"\s+(?:on|in|using)\s+(?:the\s+)?(?:browser|chrome|edge|web|internet|google|bing|duckduckgo|online)\b.*$",
                "",
                raw_topic,
                flags=re.IGNORECASE,
            ).strip()
            raw_topic = re.sub(
                r"\s*,?\s*(?:and\s+)?(?:compare\s+(?:three|two|four|\d+)?\s*sources|scroll\s+through.*|read\s+it|and\s+(?:give|provide|write|make)\s+a?\s*summari[sz]e.*|and\s+summari[sz]e.*)$",
                "",
                raw_topic,
                flags=re.IGNORECASE,
            ).strip()
            if raw_topic and raw_topic not in {"this", "this thing", "that", "it"}:
                return CommandRouteResult(
                    action="BROWSER_RESEARCH",
                    permitted=True,
                    used_llm=False,
                    spoken_response="",
                    target_id=raw_topic,
                    detailed_llm=True,
                )

        if external_browser_research and norm in {"open gmail", "go to gmail", "open google mail", "launch gmail"}:
            return CommandRouteResult("OPEN_PUBLIC_URL", True, False, "", target_id="https://mail.google.com")

        m_url_open = re.match(
            r"^(?:please\s+)?(?:open|go\s+to|visit|browse\s+to)\s+(https?://\S+|[a-z0-9-]+\.(?:com|org|edu|gov|io|net|ai)(?:/\S*)?)$",
            norm,
        )
        if m_url_open:
            return CommandRouteResult("OPEN_PUBLIC_URL", True, False, "", target_id=m_url_open.group(1).strip())

    # NORYX 2.0: Safe local file manager ops (Create folder, Copy, Rename, Single-file Move)
    m_mk_here = re.match(
        r"^(?:please\s+|can\s+you\s+)?(?:create|make)\s+(?:a\s+)?(?:new\s+)?(?:folder|directory)\s+(?:here|in\s+this\s+folder|in\s+current\s+folder)\s+(?:called|named)\s+[\"']?(.+?)[\"']?$",
        norm,
    )
    if m_mk_here and m_mk_here.group(1).strip():
        return CommandRouteResult("CREATE_FOLDER", True, False, "", target_id=m_mk_here.group(1).strip(), secondary_target="here")

    m_mk = re.match(
        r"^(?:please\s+|can\s+you\s+)?(?:create|make)\s+(?:a\s+)?(?:new\s+)?(?:folder|directory)\s+(?:called\s+|named\s+)?[\"']?(.+?)[\"']?"
        r"(?:\s+(?:in|inside|on|under)\s+(?:my\s+|the\s+)?(.+?)|\s+(here))?(?:\s+folder)?$",
        norm,
    )
    if m_mk and m_mk.group(1).strip():
        parent_val = (m_mk.group(2) or m_mk.group(3) or "").strip()
        return CommandRouteResult(
            "CREATE_FOLDER",
            True,
            False,
            "",
            target_id=m_mk.group(1).strip(),
            secondary_target=parent_val,
        )

    has_compound_chain = bool(allow_planner and re.search(r"(?:,\s*(?:and|then)\s+|\s+and\s+(?:then\s+)?(?:copy|rename|move|open|create|summarise|summarize))", norm))

    m_ren = None if has_compound_chain else re.match(
        r"^(?:please\s+|can\s+you\s+)?rename\s+(?:(?:the|my)\s+(?!selected\b|copied\b|copy\b))?(?:(?:file|folder)\s+(?!to\b|as\b|into\b))?(.+?)\s+(?:to|as|into)\s+[\"']?(.+?)[\"']?$",
        norm,
    )
    if m_ren and m_ren.group(1).strip() and m_ren.group(2).strip():
        src_r = m_ren.group(1).strip()
        if src_r in {"this file", "that file", "the selected file", "selected file", "this folder", "the selected folder", "selected folder", "selected item", "this"}:
            src_r = "__EXPLORER_SELECTION__"
        return CommandRouteResult(
            "RENAME_FILE",
            True,
            False,
            "",
            target_id=src_r,
            secondary_target=m_ren.group(2).strip(),
        )

    m_cp_to = None if has_compound_chain else re.match(
        r"^(?:please\s+|can\s+you\s+)?(?:make\s+a\s+copy\s+of|copy|duplicate)\s+(?:(?:the|my)\s+(?!selected\b))?(?:(?:file|folder)\s+(?!to\b|into\b|in\b))?(.+?)\s+(?:to|into|in)\s+(?:the\s+|my\s+)?(.+?)(?:\s+folder)?$",
        norm,
    )
    if m_cp_to and m_cp_to.group(1).strip() and m_cp_to.group(2).strip():
        src_c = m_cp_to.group(1).strip()
        if src_c in {"this file", "that file", "the selected file", "selected file", "this folder", "the selected folder", "selected folder", "selected item", "this"}:
            src_c = "__EXPLORER_SELECTION__"
        return CommandRouteResult(
            "COPY_FILE",
            True,
            False,
            "",
            target_id=src_c,
            secondary_target=m_cp_to.group(2).strip(),
        )
    m_cp_same = None if has_compound_chain else re.match(
        r"^(?:please\s+|can\s+you\s+)?(?:make\s+a\s+copy\s+of|copy|duplicate)\s+(?:(?:the|my)\s+(?!selected\b))?(?:(?:file|folder)\s+)?(.+?)$",
        norm,
    )
    if m_cp_same and m_cp_same.group(1).strip() and m_cp_same.group(1).strip() not in {"that", "text", "link", "selection", "selected text"}:
        src_s = m_cp_same.group(1).strip()
        if src_s in {"this file", "that file", "the selected file", "selected file", "this folder", "the selected folder", "selected folder", "selected item", "this"}:
            src_s = "__EXPLORER_SELECTION__"
        return CommandRouteResult("COPY_FILE", True, False, "", target_id=src_s, secondary_target="")

    m_mv = None if has_compound_chain else re.match(
        r"^(?:please\s+|can\s+you\s+)?move\s+(?:(?:the|my)\s+(?!selected\b))?(?:(?:file|folder)\s+(?!to\b|into\b|in\b))?(.+?)\s+(?:to|into|in)\s+(?:the\s+|my\s+)?(.+?)(?:\s+folder)?$",
        norm,
    )
    if m_mv and m_mv.group(1).strip() and m_mv.group(2).strip():
        mv_src = m_mv.group(1).strip()
        if "window" not in mv_src:
            if mv_src in {"this file", "that file", "the selected file", "selected file", "this folder", "the selected folder", "selected folder", "selected item", "this"}:
                mv_src = "__EXPLORER_SELECTION__"
            return CommandRouteResult(
                "MOVE_FILE",
                True,
                False,
                "",
                target_id=mv_src,
                secondary_target=m_mv.group(2).strip(),
            )

    # NORYX 2.0: Safe create-new document & local PDF/DOCX/XLSX document analysis (Stage 6)
    m_create_doc = re.match(
        r"^(?:please\s+)?(?:create|save|write)\s+(?:a\s+)?(?:new\s+)?(?:summary\s+)?(?:document|note|report|file)(?:\s+(?:called|named|as)\s+(.+))?$",
        norm,
    )
    if m_create_doc:
        return CommandRouteResult("CREATE_DOCUMENT", True, False, "", target_id=(m_create_doc.group(1) or "noryx_summary").strip())

    m_doc_read = re.match(
        r"^(?:please\s+|can\s+you\s+)?(?:read|analyse|analyze|inspect|explain|summarize|summarise|get\s+sheet\s+names\s+(?:in|from)|show\s+(?:key\s+)?numbers\s+(?:in|from))\s+(?:the\s+|my\s+)?(.+?)$",
        norm,
    )
    if m_doc_read:
        doc_q = m_doc_read.group(1).strip()
        looks_like_file = bool(
            re.search(r"\.(?:pdf|docx|xlsx|csv|txt|md|json)\b", doc_q)
            or any(k in doc_q.split() for k in ("pdf", "spreadsheet", "excel", "xlsx", "docx", "csv", "document", "report", "resume", "budget", "invoice", "notes"))
        )
        not_active_page = not any(p in norm for p in ("this page", "the page", "web page", "webpage", "on screen", "clipboard"))
        if looks_like_file and not_active_page:
            return CommandRouteResult("ANALYSE_LOCAL_DOCUMENT", True, False, "", target_id=doc_q, detailed_llm=True)

    # Multi-step sequential workflow planning (3+ steps or File Explorer / Browser compound chains)
    if allow_planner:
        from app.core.task_planner import build_task_plan  # noqa: PLC0415

        plan = build_task_plan(
            text,
            applications=applications,
            destinations=dest_list,
            external_browser_research=external_browser_research,
        )
        if plan is not None and plan.is_multi_step and (
            len(plan.steps) >= 3
            or (
                len(plan.steps) == 2
                and plan.steps[0].action in {"OPEN_KNOWN_FOLDER", "COPY_FILE", "RENAME_FILE", "MOVE_FILE", "FIND_FILES", "BROWSER_RESEARCH"}
            )
            or (
                len(plan.steps) == 2
                and plan.steps[0].action == "OPEN_APPLICATION"
                and plan.steps[0].params.get("target_id") == "explorer"
                and plan.steps[1].action in {"OPEN_KNOWN_FOLDER", "FIND_FILES", "COPY_FILE", "RENAME_FILE", "MOVE_FILE", "CREATE_FOLDER", "READ_SELECTED_ITEMS"}
            )
        ):
            return CommandRouteResult(
                "EXECUTE_TASK_PLAN",
                True,
                False,
                plan.announcement,
                target_id=(text or "").strip(),
                detailed_llm=plan.requires_external_web,
            )

    # NORYX 2.0: Universal compound "Open <any app> and <operate inside it>"
    m_open_and_do = re.match(
        r"^(?:please\s+|can\s+you\s+)?(?:open|launch|start)\s+(?:the\s+|my\s+)?([a-z0-9 .+_-]{2,32}?)\s*(?:,\s*|\s+and\s+|\s+then\s+)(.+)$",
        (text or "").strip(),
        flags=re.IGNORECASE,
    )
    if m_open_and_do:
        app_part = m_open_and_do.group(1).strip().lower()
        rest_part = m_open_and_do.group(2).strip()
        if rest_part and app_part not in {"local ai", "my local ai"}:
            matched_comp = match_registered_application(app_part, applications)
            if matched_comp is not None and matched_comp.available:
                if rest_part.strip(" .,!?").lower() in {"all", "everything", "stuff", "things", "it", "that"}:
                    return CommandRouteResult(
                        action="OPEN_APPLICATION",
                        permitted=True,
                        used_llm=False,
                        spoken_response=f"Opening {matched_comp.display_name}.",
                        target_id=matched_comp.id,
                    )
                return CommandRouteResult(
                    "COMPOUND_APP_COMMAND",
                    True,
                    False,
                    "",
                    target_id=matched_comp.id,
                    secondary_target=rest_part,
                )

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

        if stripped_my in {"file manager", "filemanager", "file explorer", "explorer", "windows explorer", "my files", "this pc"}:
            exp_app = match_registered_application(stripped_my, applications)
            if exp_app is not None:
                return CommandRouteResult(
                    action="OPEN_APPLICATION",
                    permitted=True,
                    used_llm=False,
                    spoken_response=f"Opening {exp_app.display_name}.",
                    target_id=exp_app.id,
                )

        _SETTINGS_SUBPAGE_MAP = {
            "wifi settings": "wifi",
            "wi-fi settings": "wifi",
            "network settings": "wifi",
            "bluetooth settings": "bluetooth",
            "display settings": "display",
            "screen settings": "display",
            "sound settings": "sound",
            "audio settings": "sound",
            "battery settings": "battery",
            "power settings": "battery",
            "microphone privacy settings": "privacy",
            "privacy settings": "privacy",
            "installed apps": "apps",
            "apps settings": "apps",
            "windows update": "windows_update",
            "windows update settings": "windows_update",
        }
        if stripped_my in _SETTINGS_SUBPAGE_MAP:
            return CommandRouteResult("OPEN_SETTINGS_PAGE", True, False, "", target_id=_SETTINGS_SUBPAGE_MAP[stripped_my])

        if stripped_my in {"downloads", "documents", "desktop", "pictures", "music", "videos", "screenshots", "this pc"} or stripped_my.removesuffix(" folder").removesuffix(" directory").strip() in {"downloads", "documents", "desktop", "pictures", "music", "videos", "screenshots"}:
            kf_clean = stripped_my.removesuffix(" folder").removesuffix(" directory").strip()
            return CommandRouteResult("OPEN_KNOWN_FOLDER", True, False, "", target_id=kf_clean)

        if any(tok in raw_target for tok in ("folder", "directory")):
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
        bare_clean = re.sub(r"^(?:my|the)\s+", "", norm).strip()
        if bare_clean in {"downloads", "documents", "desktop", "pictures", "music", "videos", "screenshots", "this pc"}:
            return CommandRouteResult("OPEN_KNOWN_FOLDER", True, False, "", target_id=bare_clean)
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
