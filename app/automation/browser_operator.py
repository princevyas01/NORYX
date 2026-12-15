"""Unified local browser operator for active Chrome/Edge UIA reading & isolated Playwright research (Stage 5)."""

from __future__ import annotations

from dataclasses import dataclass, field
import ipaddress
import os
from pathlib import Path
import re
import socket
import subprocess
import threading
import time
from typing import Any, Callable, Dict, List, Optional, Sequence
from urllib.parse import quote_plus, unquote, urlparse

from app.automation.window_controller import WindowController, WindowInfo, _run_bounded


_BROWSER_PROCESSES = ("chrome.exe", "msedge.exe", "brave.exe", "firefox.exe", "opera.exe")
_TITLE_SUFFIX_RE = re.compile(r"\s*[-–—]\s*(Google Chrome|Microsoft.? Edge|Brave|Mozilla Firefox|Opera)\s*$", re.IGNORECASE)
_CAPTCHA_RE = re.compile(
    r"\b(verify you are human|are you a robot|complete the captcha|security check|unusual traffic|"
    r"cloudflare|enable javascript and cookies to continue|access denied|just a moment|"
    r"attention required|checking your browser|performing security verification|"
    r"review the security of your connection|security service to protect against)\b",
    re.IGNORECASE,
)
_BING_REDIRECT_U_RE = re.compile(r"[?&]u=a1([A-Za-z0-9_-]+)")


@dataclass(frozen=True)
class ActiveBrowserContext:
    """Snapshot of the active desktop browser window/tab."""

    hwnd: int
    process_name: str
    browser_name: str
    title: str
    url: str


@dataclass(frozen=True)
class BrowserPageContent:
    """Structured content extracted progressively from an open browser page."""

    ok: bool
    title: str
    url: str
    browser_name: str
    full_text: str
    sections: List[str] = field(default_factory=list)
    scroll_steps: int = 0
    percent_scrolled: float = 0.0
    limitation: str = ""
    error: str = ""
    latency_ms: float = 0.0


@dataclass(frozen=True)
class ResearchSource:
    """Extracted article/page content from one public web research source."""

    index: int
    title: str
    url: str
    domain: str
    headings: List[str] = field(default_factory=list)
    full_text: str = ""
    excerpt: str = ""
    scroll_steps: int = 0
    skipped_reason: str = ""


@dataclass(frozen=True)
class ResearchResult:
    """Combined multi-source public web research payload for Qwen grounding."""

    ok: bool
    query: str
    search_engine: str
    sources: List[ResearchSource] = field(default_factory=list)
    skipped_sources: List[Dict[str, str]] = field(default_factory=list)
    message: str = ""
    error: str = ""
    cancelled: bool = False
    latency_ms: float = 0.0


def _resolve_chromium_executable() -> Optional[Path]:
    """Locate Playwright chromium-1129 or an installed Chromium/Edge binary without cloud downloads."""
    local_app = Path(os.environ.get("LOCALAPPDATA", ""))
    candidates = [
        local_app / "ms-playwright" / "chromium-1129" / "chrome-win" / "chrome.exe",
        Path(os.environ.get("PROGRAMFILES", r"C:\Program Files")) / "Google" / "Chrome" / "Application" / "chrome.exe",
        Path(os.environ.get("PROGRAMFILES(X86)", r"C:\Program Files (x86)")) / "Google" / "Chrome" / "Application" / "chrome.exe",
        local_app / "Google" / "Chrome" / "Application" / "chrome.exe",
        Path(os.environ.get("PROGRAMFILES(X86)", r"C:\Program Files (x86)")) / "Microsoft" / "Edge" / "Application" / "msedge.exe",
        Path(os.environ.get("PROGRAMFILES", r"C:\Program Files")) / "Microsoft" / "Edge" / "Application" / "msedge.exe",
    ]
    for p in candidates:
        try:
            if p.is_file():
                return p
        except Exception:
            continue
    return None


def is_safe_public_or_loopback_url(url: str) -> tuple[bool, str]:
    """Allow only clean http/https public or loopback URLs; block internal LAN/metadata/file schemes."""
    raw = (url or "").strip()
    if not raw:
        return False, "Empty URL."
    if any(raw.lower().startswith(s) for s in ("file:", "chrome:", "edge:", "about:", "javascript:", "data:", "vbscript:")):
        return False, "Unsupported or unsafe browser URL scheme."
    candidate = raw if "://" in raw else f"https://{raw}"
    parsed = urlparse(candidate)
    if parsed.scheme.lower() not in {"http", "https"}:
        return False, f"Scheme '{parsed.scheme}' is not allowed."
    host = (parsed.hostname or "").strip().lower()
    if not host:
        return False, "URL has no valid hostname."
    if host in {"localhost", "127.0.0.1", "::1"}:
        return True, candidate
    try:
        ip_obj = ipaddress.ip_address(host.strip("[]"))
        if ip_obj.is_private or ip_obj.is_link_local or ip_obj.is_multicast or ip_obj.is_unspecified:
            return False, "Private LAN or metadata IP addresses are blocked."
    except ValueError:
        if "." not in host:
            return False, "Single-label internal hostnames are not permitted."
    return True, candidate


def _decode_bing_tracking_url(href: str) -> str:
    """Extract clean destination URL from Bing /ck/a tracking redirects when present."""
    if not href:
        return href
    parsed = urlparse(href)
    if (parsed.hostname or "").endswith("bing.com") and parsed.path.startswith("/ck/"):
        m = _BING_REDIRECT_U_RE.search(href)
        if m:
            import base64

            b64 = m.group(1)
            pad = "=" * ((4 - len(b64) % 4) % 4)
            try:
                decoded = base64.urlsafe_b64decode(b64 + pad).decode("utf-8", errors="ignore")
                if decoded.startswith(("http://", "https://")):
                    return decoded
            except Exception:
                pass
    return href


def _clean_browser_title(title: str) -> str:
    return _TITLE_SUFFIX_RE.sub("", (title or "").strip()).strip() or "Active Page"


def _normalize_address_bar_url(raw_val: str) -> str:
    val = (raw_val or "").strip()
    if not val:
        return ""
    if "://" in val:
        return val
    if val.startswith(("127.0.0.1", "localhost", "[::1]")):
        return f"http://{val}"
    if "." in val and " " not in val:
        return f"https://{val}"
    return val


def _extract_uia_text(ctrl: Any, *, max_nodes: int = 320, max_chunks: int = 85, deadline: Optional[float] = None) -> List[str]:
    """Walk visible UIA headings, paragraphs, list items, tables, and captions beneath a Document pane without stalling."""
    chunks: List[str] = []
    seen: set[str] = set()
    try:
        all_nodes = ctrl.descendants()
    except Exception:
        all_nodes = [ctrl]

    count = 0
    for el in all_nodes:
        count += 1
        if count > max_nodes or len(chunks) >= max_chunks:
            break
        if deadline is not None and time.monotonic() > deadline:
            break
        try:
            ctype = str(el.element_info.control_type or "")
            if ctype in {"ScrollBar", "Thumb", "Button", "TabItem", "ToolBar"}:
                continue
            nm = str(el.window_text() or el.element_info.name or "").strip()
            if not nm and ctype in {"Edit", "DataItem", "Table", "Custom"}:
                try:
                    vp = el.iface_value
                    if vp is not None:
                        nm = str(vp.CurrentValue or "").strip()
                except Exception:
                    pass
            if not nm and ctype == "Document":
                try:
                    tp = el.iface_text
                    if tp is not None and tp.DocumentRange is not None:
                        nm = str(tp.DocumentRange.GetText(4000) or "").strip()
                except Exception:
                    pass
            if nm and nm not in {"Address and search bar", "Search or enter web address"}:
                norm = re.sub(r"\s+", " ", nm).strip()
                if len(norm) >= 3 and norm not in seen and not norm.startswith(("http://", "https://")):
                    seen.add(norm)
                    chunks.append(norm)
        except Exception:
            continue
    return chunks


class BrowserOperator:
    """Controls visible open browsers (UIA progressive reading) and isolated Playwright web research."""

    def __init__(
        self,
        window_controller: Optional[WindowController] = None,
        *,
        profile_dir: Optional[Path] = None,
        headless: bool = False,
        max_sources: int = 3,
    ) -> None:
        self._win_ctrl = window_controller or WindowController()
        local_app = Path(os.environ.get("LOCALAPPDATA", os.path.expanduser("~")))
        self._profile_dir = Path(profile_dir) if profile_dir else (local_app / "NORYX" / "browser_profile")
        self._headless = bool(headless)
        self._max_sources = max(1, min(5, int(max_sources)))
        self._last_research_urls: List[str] = []

    def detect_active_browser_window(self) -> Optional[WindowInfo]:
        """Return the foreground or most recently active external desktop browser window."""
        fg = self._win_ctrl.get_foreground_info(include_own=False)
        if fg is not None and fg.process_name.lower() in _BROWSER_PROCESSES:
            return fg
        wins = self._win_ctrl.enumerate_windows(exclude_own=True, timeout_s=1.2)
        non_min = [w for w in wins if w.process_name.lower() in _BROWSER_PROCESSES and not w.is_minimized]
        if non_min:
            # Prefer Chrome/Edge over background helpers
            non_min.sort(key=lambda w: 0 if w.process_name.lower() == "chrome.exe" else 1)
            return non_min[0]
        any_b = [w for w in wins if w.process_name.lower() in _BROWSER_PROCESSES]
        return any_b[0] if any_b else None

    def inspect_active_browser_context(self, *, timeout_s: float = 2.0) -> Optional[ActiveBrowserContext]:
        """Read the active Chrome/Edge tab title and address bar URL safely via UIA."""
        win = self.detect_active_browser_window()
        if win is None:
            return None

        def _probe() -> ActiveBrowserContext:
            from pywinauto import Desktop  # noqa: PLC0415
            from app.automation.ui_inspector import _iter_uia_bfs  # noqa: PLC0415

            w = Desktop(backend="uia").window(handle=win.hwnd)
            raw_title = str(w.window_text() or win.title or "").strip()
            url = ""
            dl = time.perf_counter() + max(0.5, timeout_s * 0.78)
            for ed in _iter_uia_bfs(w, max_nodes=420, depth_limit=8, deadline=dl, include_titlebar=False):
                try:
                    if str(ed.element_info.control_type or "") != "Edit":
                        continue
                    nm = str(ed.element_info.name or "").lower()
                    val = str(ed.get_value() or "").strip()
                    if "address" in nm or "search bar" in nm or "url" in nm:
                        url = _normalize_address_bar_url(val)
                        break
                    if not url and re.match(r"^(?:https?://|localhost|127\.0\.0\.1|[a-z0-9.-]+\.[a-z]{2,})", val, re.I):
                        url = _normalize_address_bar_url(val)
                except Exception:
                    continue
            bname = (
                "Google Chrome"
                if "chrome" in win.process_name.lower()
                else ("Microsoft Edge" if "edge" in win.process_name.lower() else win.process_name.replace(".exe", ""))
            )
            return ActiveBrowserContext(
                hwnd=win.hwnd,
                process_name=win.process_name,
                browser_name=bname,
                title=_clean_browser_title(raw_title),
                url=url,
            )

        ok, val, _to, _can = _run_bounded(_probe, timeout_s=timeout_s)
        return val if ok and isinstance(val, ActiveBrowserContext) else ActiveBrowserContext(
            hwnd=win.hwnd,
            process_name=win.process_name,
            browser_name=win.process_name.replace(".exe", ""),
            title=_clean_browser_title(win.title),
            url="",
        )

    def inspect_and_read_active_browser_page(
        self,
        *,
        cancel_event: Optional[threading.Event] = None,
        max_scroll_steps: int = 5,
        timeout_s: float = 12.0,
    ) -> BrowserPageContent:
        """Scroll through the active open browser tab via UIA and collect full-page structured content."""
        t0 = time.perf_counter()
        ctx = self.inspect_active_browser_context(timeout_s=2.0)
        if ctx is None:
            return BrowserPageContent(
                ok=False,
                title="",
                url="",
                browser_name="",
                full_text="",
                error="No active Chrome or Edge browser window is currently open.",
                latency_ms=round((time.perf_counter() - t0) * 1000.0, 1),
            )

        win = self.detect_active_browser_window()
        if win is not None:
            if win.is_minimized:
                self._win_ctrl.restore_window(title_query=win.title, cancel_event=cancel_event)
                time.sleep(0.25)
            else:
                self._win_ctrl.focus_window(win, backend="win32", cancel_event=cancel_event)

        def _scroll_and_read() -> BrowserPageContent:
            from pywinauto import Desktop  # noqa: PLC0415

            deadline = time.monotonic() + max(3.0, timeout_s - 0.5)
            w = Desktop(backend="uia").window(handle=ctx.hwnd)
            docs = w.descendants(control_type="Document")
            if not docs:
                time.sleep(0.30)
                docs = w.descendants(control_type="Document")
            target_doc = None
            for d in docs[:10]:
                try:
                    rect = d.rectangle()
                    if rect.width() >= 250 and rect.height() >= 150:
                        target_doc = d
                        break
                except Exception:
                    continue
            if target_doc is None and docs:
                target_doc = docs[0]
            if target_doc is None:
                return BrowserPageContent(
                    ok=False,
                    title=ctx.title,
                    url=ctx.url,
                    browser_name=ctx.browser_name,
                    full_text="",
                    limitation="The browser page did not expose an accessible document tree to Windows UI Automation.",
                    error="No UIA Document element found.",
                    latency_ms=round((time.perf_counter() - t0) * 1000.0, 1),
                )

            all_chunks: List[str] = []
            seen_chunks: set[str] = set()

            def _harvest() -> None:
                for item in _extract_uia_text(target_doc, max_nodes=220, max_chunks=55, deadline=deadline):
                    if item not in seen_chunks:
                        seen_chunks.add(item)
                        all_chunks.append(item)

            scroll_iface = None
            vertically_scrollable = False
            try:
                scroll_iface = target_doc.iface_scroll
                vertically_scrollable = bool(scroll_iface and scroll_iface.CurrentVerticallyScrollable)
            except Exception:
                scroll_iface = None

            pcts = [0.0, 35.0, 70.0, 100.0][: max(1, min(4, int(max_scroll_steps)))]
            steps_done = 0
            last_pct = 0.0

            if vertically_scrollable and scroll_iface is not None:
                for pct in pcts:
                    if cancel_event is not None and cancel_event.is_set():
                        break
                    if time.monotonic() > deadline:
                        break
                    try:
                        scroll_iface.SetScrollPercent(-1.0, float(pct))
                        last_pct = float(pct)
                        steps_done += 1
                    except Exception:
                        break
                    time.sleep(0.18)
                    _harvest()
            else:
                _harvest()
                steps_done = 1

            # Extract top headings & full normalized text
            joined = "\n".join(all_chunks)[:28000]
            headings = [
                c for c in all_chunks
                if 8 <= len(c) <= 95 and not c.endswith((".", ",")) and len(c.split()) <= 14
            ][:14]

            limitation = ""
            if ctx.url.lower().endswith(".pdf") or ".pdf" in ctx.url.lower():
                if len(joined) < 180:
                    limitation = (
                        "Chrome's built-in PDF viewer exposes minimal text to Windows UI Automation. "
                        "If this is a local PDF, ask me to open or analyse the file directly by name."
                    )
            elif len(joined) < 120:
                limitation = "Very little readable text was exposed on the active browser page."
            elif _CAPTCHA_RE.search(joined[:1500]):
                limitation = "The active page appears to show a bot/CAPTCHA or sign-in gate, so article content may be incomplete."

            return BrowserPageContent(
                ok=bool(joined.strip()),
                title=ctx.title,
                url=ctx.url,
                browser_name=ctx.browser_name,
                full_text=joined,
                sections=headings,
                scroll_steps=steps_done,
                percent_scrolled=last_pct,
                limitation=limitation,
                error="" if joined.strip() else "No readable text found on the active browser page.",
                latency_ms=round((time.perf_counter() - t0) * 1000.0, 1),
            )

        ok, val, timed_out, cancelled = _run_bounded(
            _scroll_and_read,
            timeout_s=timeout_s,
            cancel_event=cancel_event,
        )
        if cancelled:
            return BrowserPageContent(False, ctx.title, ctx.url, ctx.browser_name, "", error="Cancelled page read.", latency_ms=round((time.perf_counter() - t0) * 1000.0, 1))
        if timed_out or not ok or not isinstance(val, BrowserPageContent):
            return BrowserPageContent(
                ok=False,
                title=ctx.title,
                url=ctx.url,
                browser_name=ctx.browser_name,
                full_text="",
                error=str(val) if not timed_out else "Timed out reading the active browser page.",
                latency_ms=round((time.perf_counter() - t0) * 1000.0, 1),
            )
        return val

    def _send_url_to_active_browser_tab(self, win: WindowInfo, clean_url: str, *, open_new_tab: bool = True) -> bool:
        """Open a URL inside an already-open Chrome/Edge profile window via UIA Address Bar or Win32 SendInput."""
        import ctypes  # noqa: PLC0415
        from app.automation import ui_inspector  # noqa: PLC0415

        foc = self._win_ctrl.focus_window(win, backend="win32", timeout_s=1.0)
        if not foc.ok:
            return False
        user32 = ctypes.windll.user32

        class _KEYBDINPUT(ctypes.Structure):
            _fields_ = [
                ("wVk", ctypes.c_uint16),
                ("wScan", ctypes.c_uint16),
                ("dwFlags", ctypes.c_uint32),
                ("time", ctypes.c_uint32),
                ("dwExtraInfo", ctypes.c_size_t),
            ]

        class _INPUT(ctypes.Structure):
            class _U(ctypes.Union):
                _fields_ = [("ki", _KEYBDINPUT), ("_pad", ctypes.c_ubyte * 32)]

            _fields_ = [("type", ctypes.c_uint32), ("u", _U)]

        def _send_chord_sendinput(vks: list[int]) -> int:
            seq: list[_INPUT] = []
            for vk in vks:
                i1 = _INPUT()
                i1.type = 1
                i1.u.ki = _KEYBDINPUT(vk, 0, 0, 0, 0)
                seq.append(i1)
            for vk in reversed(vks):
                i2 = _INPUT()
                i2.type = 1
                i2.u.ki = _KEYBDINPUT(vk, 0, 0x0002, 0, 0)
                seq.append(i2)
            arr = (_INPUT * len(seq))(*seq)
            return int(user32.SendInput(len(seq), ctypes.byref(arr), ctypes.sizeof(_INPUT)))

        time.sleep(0.08)
        # Dismiss any leftover Chrome toolbar dropdown/profile popover before typing into Omnibox
        if _send_chord_sendinput([0x1B]) <= 0:
            user32.PostMessageW(win.hwnd, 0x0100, 0x1B, 0)
            user32.PostMessageW(win.hwnd, 0x0101, 0x1B, 0)
        time.sleep(0.10)
        if open_new_tab:
            # Prefer Ctrl+T on interactive desktop so existing tabs in this Chrome profile stay untouched
            if _send_chord_sendinput([0x11, 0x54]) > 0:
                time.sleep(0.22)

        # Primary: UIA Address Bar ValuePattern (works reliably inside the exact active Chrome profile window)
        st = ui_inspector.set_text_control(win.hwnd, clean_url, name="Address and search bar", timeout_s=3.5)
        if not st.ok and "edge" in win.process_name.lower():
            st = ui_inspector.set_text_control(win.hwnd, clean_url, name="Search or enter web address", timeout_s=2.0)
        if st.ok:
            sent_ret = _send_chord_sendinput([0x0D])
            if sent_ret <= 0:
                user32.PostMessageW(win.hwnd, 0x0100, 0x0D, 0)
                user32.PostMessageW(win.hwnd, 0x0101, 0x0D, 0)
            time.sleep(0.35)
            return True

        # Fallback: Ctrl+L + Unicode SendInput + Enter (requires interactive SendInput grant)
        if _send_chord_sendinput([0x11, 0x4C]) <= 0:
            return False
        time.sleep(0.10)
        inputs: list[_INPUT] = []
        for ch in clean_url:
            code = ord(ch)
            for fl in (0x0004, 0x0006):  # KEYEVENTF_UNICODE | (KEYUP)
                inp = _INPUT()
                inp.type = 1
                inp.u.ki = _KEYBDINPUT(0, code, fl, 0, 0)
                inputs.append(inp)
        if inputs:
            arr = (_INPUT * len(inputs))(*inputs)
            if int(user32.SendInput(len(inputs), ctypes.byref(arr), ctypes.sizeof(_INPUT))) <= 0:
                return False
        time.sleep(0.04)
        _send_chord_sendinput([0x0D])
        time.sleep(0.35)
        return True

    def open_url_in_chrome(
        self,
        url: str,
        *,
        preferred_hwnd: int = 0,
        open_new_tab: bool = True,
    ) -> tuple[bool, str, str]:
        """Validate URL and open it inside the active Chrome/Edge profile window (or launch browser cleanly)."""
        ok_u, clean_url = is_safe_public_or_loopback_url(url)
        if not ok_u:
            return False, clean_url, "BLOCKED_URL"

        existing: Optional[WindowInfo] = None
        if preferred_hwnd > 0:
            cand = self._win_ctrl.resolve_target_window(hwnd=preferred_hwnd)
            if cand is not None and cand.process_name.lower() in _BROWSER_PROCESSES and "who's using" not in cand.title.lower():
                existing = cand
        if existing is None:
            wins = [
                w
                for w in self._win_ctrl.enumerate_windows(exclude_own=True, timeout_s=1.0)
                if w.process_name.lower() in _BROWSER_PROCESSES
                and "who's using" not in w.title.lower()
                and w.title.strip().lower() not in {"chrome", "google chrome"}
            ]
            fg = self._win_ctrl.get_foreground_info(include_own=False)
            if fg is not None and fg.process_name.lower() in _BROWSER_PROCESSES and "who's using" not in fg.title.lower():
                existing = fg
            elif wins:
                wins.sort(key=lambda w: (w.is_minimized, 0 if w.process_name.lower() == "chrome.exe" else 1))
                existing = wins[0]

        if existing is not None:
            if self._send_url_to_active_browser_tab(existing, clean_url, open_new_tab=open_new_tab):
                bname = "Chrome" if "chrome" in existing.process_name.lower() else "Browser"
                host = urlparse(clean_url).hostname or clean_url
                return True, f"Opened {host} in your active {bname} window.", f"{clean_url} (hwnd={existing.hwnd})"

        exe = _resolve_chromium_executable()
        chrome_paths = [
            Path(os.environ.get("PROGRAMFILES", r"C:\Program Files")) / "Google" / "Chrome" / "Application" / "chrome.exe",
            Path(os.environ.get("PROGRAMFILES(X86)", r"C:\Program Files (x86)")) / "Google" / "Chrome" / "Application" / "chrome.exe",
            Path(os.environ.get("LOCALAPPDATA", "")) / "Google" / "Chrome" / "Application" / "chrome.exe",
            Path(os.environ.get("PROGRAMFILES(X86)", r"C:\Program Files (x86)")) / "Microsoft" / "Edge" / "Application" / "msedge.exe",
        ]
        target_exe = next((p for p in chrome_paths if p.is_file()), exe)
        if target_exe is None:
            return False, "No Chromium, Chrome, or Edge binary was found on this system.", "MISSING_BROWSER"
        subprocess.Popen(
            [str(target_exe), clean_url],
            shell=False,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        return True, f"Opened {urlparse(clean_url).hostname or clean_url} in {target_exe.stem.title()}.", clean_url

    def search_in_active_chrome(self, query: str, *, preferred_hwnd: int = 0) -> tuple[bool, str, str]:
        """Search a query inside a new tab of the currently active/selected Chrome profile window."""
        clean_q = re.sub(r"\s+", " ", (query or "").strip())[:240]
        if not clean_q:
            return False, "What would you like me to search for in Chrome?", "Empty query"
        search_url = f"https://www.google.com/search?q={quote_plus(clean_q)}"
        ok, _msg, det = self.open_url_in_chrome(search_url, preferred_hwnd=preferred_hwnd, open_new_tab=True)
        if ok:
            return True, f"Searching for '{clean_q}' in Chrome.", det
        return False, _msg, det

    def open_search_result(self, one_based_index: int, *, timeout_s: float = 4.0) -> tuple[bool, str, str]:
        """Open the N-th search result on the active Chrome/Edge page via UIA Hyperlinks or recent research URLs."""
        idx = max(1, int(one_based_index))
        ctx_before = self.inspect_active_browser_context(timeout_s=1.6)
        if ctx_before is not None:
            self._win_ctrl.focus_window(
                WindowInfo(ctx_before.hwnd, 0, ctx_before.process_name, "", ctx_before.title, False, False, False),
                backend="win32",
                timeout_s=0.9,
            )

            def _click_nth_link() -> tuple[bool, str, str]:
                from pywinauto.controls.uiawrapper import UIAWrapper  # noqa: PLC0415
                from pywinauto.uia_defines import IUIA  # noqa: PLC0415
                from pywinauto.uia_element_info import UIAElementInfo  # noqa: PLC0415

                iuia = IUIA().iuia
                root = iuia.ElementFromHandle(int(ctx_before.hwnd))
                c_link = iuia.CreatePropertyCondition(30003, 50005)  # UIA_HyperlinkControlTypeId=50005
                arr = root.FindAll(4, c_link)
                skip_names = {
                    "google", "bing", "duckduckgo", "sign in", "images", "videos", "news",
                    "maps", "shopping", "more", "settings", "tools", "feedback",
                    "skip to main content", "accessibility help", "privacy", "terms", "all",
                }
                candidates: list[tuple[Any, str, str]] = []
                if arr is not None:
                    for i in range(min(120, int(arr.Length))):
                        try:
                            el = arr.GetElement(i)
                            w = UIAWrapper(UIAElementInfo(el))
                            if not w.is_enabled():
                                continue
                            nm = str(w.element_info.name or w.window_text() or "").strip()
                            low_nm = nm.lower()
                            if len(nm) < 6 or low_nm in skip_names or any(low_nm.startswith(s + " ") for s in ("skip to", "sign in", "feedback")):
                                continue
                            href = ""
                            try:
                                vp = getattr(w, "iface_value", None)
                                if vp is not None:
                                    href = str(vp.CurrentValue or "").strip()
                            except Exception:
                                href = ""
                            if href and any(bad in href.lower() for bad in ("accounts.google.", "/preferences", "support.google.")):
                                continue
                            candidates.append((w, nm, href))
                        except Exception:
                            continue

                if len(candidates) >= idx:
                    target_w, t_name, t_href = candidates[idx - 1]
                    try:
                        inv = getattr(target_w, "iface_invoke", None)
                        if inv is not None:
                            inv.Invoke()
                        else:
                            target_w.click_input()
                        return True, t_name, t_href
                    except Exception:
                        if t_href:
                            ok_u, clean_h = is_safe_public_or_loopback_url(t_href)
                            if ok_u:
                                ok_o, msg_o, det_o = self.open_url_in_chrome(clean_h)
                                return ok_o, t_name, det_o
                return False, "", f"exposed_links={len(candidates)}"

            ok_l, res_l, _to, _can = _run_bounded(_click_nth_link, timeout_s=timeout_s)
            if ok_l and isinstance(res_l, tuple) and res_l[0]:
                _ok, link_title, link_href = res_l
                time.sleep(0.6)
                ctx_after = self.inspect_active_browser_context(timeout_s=1.4)
                after_url = ctx_after.url if ctx_after else link_href
                return True, f"Opened result {idx}: {link_title[:60]}.", f"url={after_url or link_href}"

        if 1 <= idx <= len(self._last_research_urls):
            target_url = self._last_research_urls[idx - 1]
            ok_o, msg_o, det_o = self.open_url_in_chrome(target_url)
            return ok_o, f"Opened research result {idx}: {msg_o}", det_o

        if ctx_before is not None:
            return (
                False,
                "The active browser tab did not expose accessible result links to Windows UI Automation.",
                "Chrome/Edge renderer accessibility not active on this tab",
            )
        return False, "No active browser search results are open right now.", "No browser window"

    def run_public_browser_research(
        self,
        query: str,
        *,
        max_sources: Optional[int] = None,
        cancel_event: Optional[threading.Event] = None,
        on_progress: Optional[Callable[[str], None]] = None,
        custom_search_url: Optional[str] = None,
    ) -> ResearchResult:
        """Open isolated NORYX Chromium profile, search public web, open & scroll multiple sources, and return grounded text."""
        t0 = time.perf_counter()
        clean_q = (query or "").strip()
        if not clean_q:
            return ResearchResult(False, "", "duckduckgo", error="No research topic specified.")

        limit = max(1, min(5, int(max_sources or self._max_sources)))
        exe = _resolve_chromium_executable()
        if exe is None:
            return ResearchResult(False, clean_q, "duckduckgo", error="Playwright Chromium/Chrome executable not found locally.")

        try:
            from playwright.sync_api import sync_playwright  # noqa: PLC0415
        except Exception as exc:
            return ResearchResult(False, clean_q, "duckduckgo", error=f"Playwright unavailable: {exc}")

        self._profile_dir.mkdir(parents=True, exist_ok=True)
        sources: List[ResearchSource] = []
        skipped: List[Dict[str, str]] = []
        engine_used = "duckduckgo"

        def _is_cancelled() -> bool:
            return bool(cancel_event is not None and cancel_event.is_set())

        try:
            with sync_playwright() as p:
                launch_args = ["--disable-blink-features=AutomationControlled"]
                if not self._headless:
                    launch_args.append("--window-size=1180,840")
                context = p.chromium.launch_persistent_context(
                    user_data_dir=str(self._profile_dir),
                    executable_path=str(exe),
                    headless=self._headless,
                    accept_downloads=False,
                    user_agent=(
                        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/128.0.0.0 Safari/537.36"
                    ),
                    args=launch_args,
                )
                try:
                    # Block unsafe schemes and LAN/metadata IPs cleanly
                    def _route_filter(route: Any) -> None:
                        req_url = route.request.url
                        if route.request.is_navigation_request():
                            ok_u, _ = is_safe_public_or_loopback_url(req_url)
                            if not ok_u:
                                route.abort("blockedbyclient")
                                return
                        route.continue_()

                    context.route("**/*", _route_filter)
                    page = context.pages[0] if context.pages else context.new_page()

                    # Step 1: Gather organic result candidates
                    candidates: List[Dict[str, str]] = []
                    if custom_search_url:
                        engine_used = "local_search"
                        ok_u, safe_search = is_safe_public_or_loopback_url(custom_search_url)
                        if not ok_u:
                            return ResearchResult(False, clean_q, engine_used, error=safe_search)
                        if on_progress:
                            on_progress(f"Searching {clean_q}.")
                        page.goto(safe_search, wait_until="domcontentloaded", timeout=15000)
                        page.wait_for_timeout(600)
                        candidates = page.evaluate(
                            """() => Array.from(document.querySelectorAll('a[href]')).slice(0, 12)
                                .map(a => ({t: (a.innerText || '').trim(), h: a.href}))
                                .filter(x => x.h.startsWith('http') && x.t.length >= 4)"""
                        )
                    else:
                        if on_progress:
                            on_progress(f"Opening browser and searching for {clean_q}.")
                        ddg_url = f"https://duckduckgo.com/?q={quote_plus(clean_q)}&ia=web"
                        try:
                            page.goto(ddg_url, wait_until="domcontentloaded", timeout=15000)
                            page.wait_for_timeout(1800)
                            body_txt = (page.inner_text("body") or "")[:1200]
                            if not _CAPTCHA_RE.search(body_txt):
                                candidates = page.evaluate(
                                    """() => Array.from(document.querySelectorAll('article h2 a, a[data-testid="result-title-a"]'))
                                        .filter(a => {
                                            const r = a.getBoundingClientRect();
                                            return r.width > 0 && r.height > 0 && (a.innerText || '').trim().length >= 6;
                                        })
                                        .slice(0, 10)
                                        .map(a => ({t: (a.innerText || '').trim(), h: a.href}))
                                        .filter(x => x.h.startsWith('http'))"""
                                )
                        except Exception:
                            candidates = []

                        if len(candidates) < limit + 2 and not _is_cancelled():
                            if not candidates:
                                engine_used = "bing"
                            bing_url = f"https://www.bing.com/search?q={quote_plus(clean_q)}"
                            try:
                                page.goto(bing_url, wait_until="domcontentloaded", timeout=15000)
                                page.wait_for_timeout(1200)
                                raw_c = page.evaluate(
                                    """() => Array.from(document.querySelectorAll('li.b_algo h2 a, #b_results .b_algo h2 a'))
                                        .filter(a => {
                                            const r = a.getBoundingClientRect();
                                            return r.width > 0 && r.height > 0 && (a.innerText || '').trim().length >= 6;
                                        })
                                        .slice(0, 10)
                                        .map(a => ({t: (a.innerText || '').trim(), h: a.href}))
                                        .filter(x => x.h.startsWith('http'))"""
                                )
                                for c in raw_c:
                                    c["h"] = _decode_bing_tracking_url(c.get("h", ""))
                                bing_c = [c for c in raw_c if c.get("h", "").startswith("http") and "/aclk" not in c.get("h", "")]
                                candidates.extend(bing_c)
                            except Exception:
                                pass

                        if len(candidates) < limit and not _is_cancelled():
                            if not candidates:
                                engine_used = "wikipedia"
                            wiki_url = f"https://en.wikipedia.org/w/index.php?search={quote_plus(clean_q)}"
                            try:
                                page.goto(wiki_url, wait_until="domcontentloaded", timeout=15000)
                                page.wait_for_timeout(800)
                                if "Special:Search" not in page.url:
                                    candidates.append({"t": page.title() or clean_q, "h": page.url})
                            except Exception:
                                pass

                    # Deduplicate by domain/url so comparative research spans distinct sources
                    deduped: List[Dict[str, str]] = []
                    seen_urls: set[str] = set()
                    seen_domains: set[str] = set()
                    for item in candidates:
                        raw_href = item.get("h", "")
                        ok_u, clean_href = is_safe_public_or_loopback_url(raw_href)
                        if not ok_u:
                            continue
                        dom = (urlparse(clean_href).hostname or "").lower().removeprefix("www.")
                        if clean_href in seen_urls:
                            continue
                        seen_urls.add(clean_href)
                        if dom and dom not in seen_domains:
                            seen_domains.add(dom)
                            deduped.append({"t": item.get("t", ""), "h": clean_href, "d": dom})
                    # Top up if needed from same-domain links
                    if len(deduped) < limit:
                        for item in candidates:
                            ok_u, clean_href = is_safe_public_or_loopback_url(item.get("h", ""))
                            if ok_u and clean_href not in {x["h"] for x in deduped}:
                                deduped.append({"t": item.get("t", ""), "h": clean_href, "d": (urlparse(clean_href).hostname or "").lower()})

                    # Step 2: Open, scroll progressively, and extract each source
                    visited_count = 0
                    for cand in deduped[: limit + 5]:
                        if _is_cancelled():
                            return ResearchResult(
                                ok=False,
                                query=clean_q,
                                search_engine=engine_used,
                                sources=sources,
                                skipped_sources=skipped,
                                message="Web research cancelled.",
                                cancelled=True,
                                latency_ms=round((time.perf_counter() - t0) * 1000.0, 1),
                            )
                        if len(sources) >= limit:
                            break
                        url = cand["h"]
                        dom = cand["d"]
                        visited_count += 1
                        if on_progress and visited_count == 1:
                            on_progress(f"Reading source one from {dom or 'the web'}.")
                        try:
                            page.goto(url, wait_until="domcontentloaded", timeout=14000)
                            page.wait_for_timeout(650)

                            # Progressive visible scrolling through page
                            scroll_steps = 0
                            for frac in (0.25, 0.55, 0.85, 1.0):
                                if _is_cancelled():
                                    break
                                page.evaluate("(f) => window.scrollTo(0, Math.floor((document.body.scrollHeight || 1200) * f))", frac)
                                scroll_steps += 1
                                page.wait_for_timeout(240)

                            extracted = page.evaluate(
                                """() => {
                                    const root = document.querySelector('article, main, [role="main"]') || document.body;
                                    if (!root) return {title: document.title || '', headings: [], text: ''};
                                    const headings = Array.from(root.querySelectorAll('h1, h2, h3'))
                                        .map(e => (e.innerText || '').trim())
                                        .filter(t => t.length > 3 && t.length < 140)
                                        .slice(0, 12);
                                    const blocks = Array.from(root.querySelectorAll('h1, h2, h3, p, li, tr'))
                                        .map(e => (e.innerText || '').replace(/\\s+/g, ' ').trim())
                                        .filter(t => t.length >= 25);
                                    const uniq = [];
                                    const seen = new Set();
                                    for (const b of blocks) {
                                        if (!seen.has(b)) { seen.add(b); uniq.push(b); }
                                    }
                                    let text = uniq.join('\\n');
                                    if (text.length < 120) {
                                        text = (root.innerText || '').trim();
                                    }
                                    return {title: document.title || '', headings, text: text.slice(0, 12000)};
                                }"""
                            )
                            page_title = str(extracted.get("title") or cand.get("t") or dom).strip()
                            raw_txt = str(extracted.get("text") or "").strip()
                            gate_probe = f"{page_title}\n{raw_txt[:1200]}"
                            is_blocked = bool(_CAPTCHA_RE.search(gate_probe))
                            if is_blocked or len(raw_txt) < 70:
                                reason = "CAPTCHA/bot protection or login wall" if is_blocked else "Insufficient readable article text"
                                skipped.append({"title": page_title, "url": page.url, "reason": reason})
                                continue

                            excerpt = " ".join(raw_txt.splitlines()[:4])[:520]
                            sources.append(
                                ResearchSource(
                                    index=len(sources) + 1,
                                    title=page_title,
                                    url=page.url,
                                    domain=dom or (urlparse(page.url).hostname or ""),
                                    headings=list(extracted.get("headings") or []),
                                    full_text=raw_txt,
                                    excerpt=excerpt,
                                    scroll_steps=scroll_steps,
                                )
                            )
                        except Exception as exc:
                            skipped.append({"title": cand.get("t") or dom, "url": url, "reason": str(exc)[:100]})

                    self._last_research_urls = [s.url for s in sources]
                finally:
                    try:
                        context.close()
                    except Exception:
                        pass
        except Exception as exc:
            return ResearchResult(
                ok=False,
                query=clean_q,
                search_engine=engine_used,
                sources=sources,
                skipped_sources=skipped,
                error=f"Browser research error: {exc}",
                latency_ms=round((time.perf_counter() - t0) * 1000.0, 1),
            )

        if not sources:
            return ResearchResult(
                ok=False,
                query=clean_q,
                search_engine=engine_used,
                sources=[],
                skipped_sources=skipped,
                message=f"I searched for {clean_q}, but no readable public sources could be extracted cleanly.",
                error="No readable sources extracted.",
                latency_ms=round((time.perf_counter() - t0) * 1000.0, 1),
            )

        return ResearchResult(
            ok=True,
            query=clean_q,
            search_engine=engine_used,
            sources=sources,
            skipped_sources=skipped,
            message=f"Reviewed {len(sources)} source{'s' if len(sources) != 1 else ''} for {clean_q}.",
            latency_ms=round((time.perf_counter() - t0) * 1000.0, 1),
        )
