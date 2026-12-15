"""Bounded-timeout Windows UI Automation (pywinauto UIA) and Win32 window controller."""

from __future__ import annotations

from dataclasses import dataclass
import ctypes
import ctypes.wintypes as wt
import os
from pathlib import Path
import threading
import time
from typing import Any, Callable, Dict, Iterable, List, Optional, Set, Tuple

import psutil
import pythoncom

from app.core.configuration import ApplicationEntry


user32 = ctypes.WinDLL("user32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

SW_HIDE = 0
SW_SHOWNORMAL = 1
SW_SHOWMINIMIZED = 2
SW_SHOWMAXIMIZED = 3
SW_SHOW = 5
SW_MINIMIZE = 6
SW_RESTORE = 9
WM_NULL = 0x0000
WM_CLOSE = 0x0010
SMTO_BLOCK = 0x0001
SMTO_ABORTIFHUNG = 0x0002

_IGNORED_CLASSES = frozenset({
    "Shell_TrayWnd",
    "Shell_SecondaryTrayWnd",
    "Progman",
    "WorkerW",
    "Windows.UI.Core.CoreWindow",
    "NotifyIconOverflowWindow",
})

_APP_WINDOW_MATCHERS: Dict[str, Tuple[Tuple[str, ...], Tuple[str, ...], Tuple[str, ...]]] = {
    # app_id -> (process_names, required_classes_or_empty, title_hints)
    "chrome": (("chrome.exe",), ("Chrome_WidgetWin_1",), ("chrome",)),
    "edge": (("msedge.exe",), ("Chrome_WidgetWin_1",), ("edge",)),
    "vscode": (("code.exe",), ("Chrome_WidgetWin_1",), ("visual studio code",)),
    "calculator": (("calculatorapp.exe", "applicationframehost.exe"), (), ("calculator",)),
    "explorer": (("explorer.exe",), ("CabinetWClass", "ExploreWClass"), ()),
    "settings": (("systemsettings.exe", "applicationframehost.exe"), (), ("settings",)),
    "notepad": (("notepad.exe",), (), ("notepad",)),
    "paint": (("mspaint.exe",), (), ("paint",)),
    "clock": (("time.exe", "applicationframehost.exe"), (), ("clock",)),
}


@dataclass(frozen=True)
class WindowInfo:
    """Snapshot of a real visible top-level Windows window."""

    hwnd: int
    pid: int
    process_name: str
    class_name: str
    title: str
    is_minimized: bool
    is_maximized: bool
    is_hung: bool


@dataclass(frozen=True)
class WindowActionResult:
    """Verified outcome of a bounded UIA/Win32 window operation."""

    ok: bool
    action: str
    message: str
    hwnd: int = 0
    pid: int = 0
    title: str = ""
    backend_used: str = ""
    timed_out: bool = False
    cancelled: bool = False
    has_confirmation_dialog: bool = False
    latency_ms: float = 0.0


def _check_hwnd_responsive(hwnd: int, timeout_ms: int = 450) -> bool:
    """Detect frozen/unresponsive windows cleanly without blocking UIA or COM."""
    if not hwnd or not user32.IsWindow(hwnd) or bool(user32.IsHungAppWindow(hwnd)):
        return False
    dummy = wt.DWORD()
    res = user32.SendMessageTimeoutW(
        hwnd,
        WM_NULL,
        0,
        0,
        SMTO_ABORTIFHUNG | SMTO_BLOCK,
        int(max(100, timeout_ms)),
        ctypes.byref(dummy),
    )
    return bool(res)


def _probe_uia_accessible(hwnd: int) -> bool:
    """Verify UI Automation accessibility tree node cleanly without stalling on COM RPC idle waits."""
    try:
        from pywinauto.uia_element_info import UIAElementInfo  # noqa: PLC0415

        info = UIAElementInfo(handle_or_elem=hwnd)
        return bool(info.control_type or info.name or info.class_name)
    except Exception:
        return False


def _run_bounded(
    fn: Callable[[], Any],
    *,
    timeout_s: float = 2.5,
    cancel_event: Optional[threading.Event] = None,
) -> Tuple[bool, Any, bool, bool]:
    """Run COM/UIA work on the persistent UIA STA thread without tearing down COM apartments during GC."""
    if cancel_event is not None and cancel_event.is_set():
        return False, None, False, True
    from app.automation.ui_inspector import _UIA_WORKER  # noqa: PLC0415

    ok, val, timed_out, err = _UIA_WORKER.run(fn, timeout_s=max(0.25, float(timeout_s)))
    if cancel_event is not None and cancel_event.is_set():
        return False, None, False, True
    if timed_out:
        return False, TimeoutError("Window operation timed out"), True, False
    if ok:
        return True, val, False, False
    return False, RuntimeError(err or "Window operation failed"), False, False


def _read_window_info(hwnd: int, proc_cache: Dict[int, str], *, exclude_pid: int = 0) -> Optional[WindowInfo]:
    if not hwnd or not user32.IsWindow(hwnd) or not user32.IsWindowVisible(hwnd):
        return None
    pid_val = wt.DWORD()
    user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid_val))
    pid = int(pid_val.value)
    if exclude_pid and pid == exclude_pid:
        return None

    cls_buf = ctypes.create_unicode_buffer(256)
    user32.GetClassNameW(hwnd, cls_buf, 256)
    cls_name = cls_buf.value or ""
    if cls_name in _IGNORED_CLASSES:
        return None

    rect = wt.RECT()
    if not user32.GetWindowRect(hwnd, ctypes.byref(rect)):
        return None
    w = rect.right - rect.left
    h = rect.bottom - rect.top
    # Allow minimized windows (Windows places iconic rects at -32000,-32000 but preserves size)
    is_min = bool(user32.IsIconic(hwnd))
    if not is_min and (w < 64 or h < 32):
        return None

    is_hung = bool(user32.IsHungAppWindow(hwnd))
    title = ""
    if is_hung:
        txt_buf = ctypes.create_unicode_buffer(256)
        res_len = ctypes.c_size_t(0)
        ok_txt = user32.SendMessageTimeoutW(
            wt.HWND(hwnd),
            0x000D,  # WM_GETTEXT
            wt.WPARAM(len(txt_buf)),
            ctypes.byref(txt_buf),
            SMTO_ABORTIFHUNG | SMTO_BLOCK,
            80,
            ctypes.byref(res_len),
        )
        title = txt_buf.value if ok_txt else ""
    else:
        tlen = user32.GetWindowTextLengthW(hwnd)
        if tlen <= 0 and cls_name not in {"CabinetWClass", "ExploreWClass"}:
            return None
        txt_buf = ctypes.create_unicode_buffer(max(2, tlen + 2))
        user32.GetWindowTextW(hwnd, txt_buf, len(txt_buf))
        title = txt_buf.value or ""
    if not title.strip() and not is_hung:
        return None

    pname = proc_cache.get(pid)
    if pname is None:
        try:
            pname = psutil.Process(pid).name()
        except Exception:
            pname = ""
        proc_cache[pid] = pname
    if not title.strip() and is_hung:
        title = pname or f"Hung Window ({hwnd})"

    if exclude_pid:
        low_p = (pname or "").lower()
        clean_t = title.strip()
        if (
            low_p in {"noryx.exe", "noryx-kokoro-worker.exe", "noryx-llama-server.exe"}
            or clean_t == "NORYX Holographic Entity"
            or clean_t.startswith("NORYX \u2014")
            or clean_t == "NORYX Control Center"
        ):
            return None

    return WindowInfo(
        hwnd=int(hwnd),
        pid=pid,
        process_name=pname,
        class_name=cls_name,
        title=title,
        is_minimized=is_min,
        is_maximized=bool(user32.IsZoomed(hwnd)),
        is_hung=is_hung,
    )


class WindowController:
    """Manages active Windows windows via pywinauto UIA with Win32 APIs and strict timeouts."""

    _EnumProc = ctypes.WINFUNCTYPE(wt.BOOL, wt.HWND, wt.LPARAM)

    def __init__(self, operation_timeout_s: float = 2.5) -> None:
        self._timeout_s = float(operation_timeout_s)
        self._lock = threading.RLock()
        self._own_hwnds: Set[int] = set()
        self._history: List[int] = []
        self._desktop_toggled = False

    def set_own_hwnds(self, hwnds: Iterable[int]) -> None:
        with self._lock:
            self._own_hwnds = {int(h) for h in hwnds if int(h) > 0}

    def enumerate_windows(
        self,
        *,
        exclude_own: bool = True,
        timeout_s: Optional[float] = None,
    ) -> List[WindowInfo]:
        with self._lock:
            own = set(self._own_hwnds) if exclude_own else set()

        def _scan() -> List[WindowInfo]:
            raw_hwnds: List[int] = []
            cb = self._EnumProc(lambda h, _lp: (raw_hwnds.append(int(h)) is None))
            user32.EnumWindows(cb, 0)
            proc_cache: Dict[int, str] = {}
            excl_pid = os.getpid() if exclude_own else 0
            out: List[WindowInfo] = []
            for h in raw_hwnds:
                if h in own:
                    continue
                info = _read_window_info(h, proc_cache, exclude_pid=excl_pid)
                if info is not None:
                    out.append(info)
            return out

        ok, val, _to, _can = _run_bounded(_scan, timeout_s=timeout_s or self._timeout_s)
        return list(val) if ok and isinstance(val, list) else []

    def get_foreground_info(self, *, include_own: bool = False) -> Optional[WindowInfo]:
        fg = int(user32.GetForegroundWindow() or 0)
        if not fg:
            return None
        with self._lock:
            if not include_own and fg in self._own_hwnds:
                return None
        return _read_window_info(fg, {})

    def record_foreground_window(self) -> Optional[int]:
        """Track the latest external active HWND for 'this window' / 'previous window' commands."""
        fg = int(user32.GetForegroundWindow() or 0)
        if not fg or not user32.IsWindow(fg):
            return None
        with self._lock:
            if fg in self._own_hwnds:
                return self._history[-1] if self._history else None
            info = _read_window_info(fg, {})
            if info is None:
                return self._history[-1] if self._history else None
            if not self._history or self._history[-1] != fg:
                self._history = [h for h in self._history if h != fg]
                self._history.append(fg)
                if len(self._history) > 12:
                    self._history = self._history[-12:]
            return fg

    def find_windows_for_app(self, entry: ApplicationEntry) -> List[WindowInfo]:
        wins = self.enumerate_windows(exclude_own=True)
        return self._match_windows_for_app(wins, entry)

    @staticmethod
    def _match_windows_for_app(wins: List[WindowInfo], entry: ApplicationEntry) -> List[WindowInfo]:
        app_id = entry.id.lower()
        spec = _APP_WINDOW_MATCHERS.get(app_id)
        if spec is not None:
            proc_names, req_classes, title_hints = spec
            matched: List[WindowInfo] = []
            for w in wins:
                p_low = w.process_name.lower()
                c_low = w.class_name.lower()
                t_low = w.title.lower()
                if proc_names and p_low not in proc_names:
                    continue
                if req_classes and w.class_name not in req_classes:
                    continue
                # For ApplicationFrameHost host windows, disambiguate strictly by UWP title
                if p_low == "applicationframehost.exe" and title_hints:
                    if not any(h in t_low for h in title_hints):
                        continue
                if p_low == "explorer.exe" and w.class_name not in {"CabinetWClass", "ExploreWClass"}:
                    continue
                matched.append(w)
            return matched

        # Generic registered app matching by exe filename, process_hints, id slug, or display_name
        exe_names = {h.lower() for h in entry.process_hints}
        if not entry.is_uri and entry.resolved_target:
            exe_names.add(Path(entry.resolved_target).name.lower())
        disp_low = entry.display_name.lower()
        slug_low = entry.id.lower().split(":", 1)[-1]
        matched = []
        for w in wins:
            p_low = w.process_name.lower()
            p_stem = p_low.removesuffix(".exe")
            t_low = w.title.lower()
            if (
                p_low in exe_names
                or disp_low in t_low
                or (len(slug_low) >= 3 and (slug_low == p_stem or slug_low in t_low))
            ):
                matched.append(w)
        matched.sort(key=lambda w: (w.is_minimized, len(w.title) == 0))
        return matched

    def resolve_target_window(
        self,
        *,
        app_entry: Optional[ApplicationEntry] = None,
        hwnd: Optional[int] = None,
        title_query: str = "",
        prefer_previous: bool = False,
    ) -> Optional[WindowInfo]:
        wins = self.enumerate_windows(exclude_own=True)
        if hwnd:
            for w in wins:
                if w.hwnd == hwnd:
                    return w
            return None
        if app_entry is not None:
            hits = self._match_windows_for_app(wins, app_entry)
            if hits:
                fg_h = int(user32.GetForegroundWindow() or 0)
                for h in hits:
                    if h.hwnd == fg_h:
                        return h
                return hits[0]
            return None
        if title_query:
            import re as _re  # noqa: PLC0415

            q = title_query.strip().lower()
            for w in wins:
                if q in w.title.lower() or q in w.process_name.lower():
                    return w
            q_clean = _re.sub(
                r"^(?:the|my|a|an|any|all|open|opened|active|current|running)\s+",
                "",
                q,
            ).strip()
            q_clean = _re.sub(r"\s+(?:web\s+browser|browser|window|windows|application|app|program)$", "", q_clean).strip()
            if q_clean and q_clean != q:
                for w in wins:
                    p_stem = w.process_name.lower().removesuffix(".exe")
                    if q_clean in w.title.lower() or q_clean == p_stem or q_clean in w.process_name.lower():
                        return w
            return None
        if prefer_previous:
            with self._lock:
                for prev in reversed(self._history):
                    for w in wins:
                        if w.hwnd == prev:
                            return w
        else:
            fg = self.record_foreground_window()
            if fg:
                for w in wins:
                    if w.hwnd == fg:
                        return w
            with self._lock:
                for prev in reversed(self._history):
                    for w in wins:
                        if w.hwnd == prev:
                            return w
        return wins[0] if wins else None

    def _activate_hwnd(self, target: WindowInfo, *, use_uia: bool = True, timeout_s: Optional[float] = None, cancel_event: Optional[threading.Event] = None) -> Tuple[bool, str, bool, bool]:
        if target.is_hung or not _check_hwnd_responsive(target.hwnd, timeout_ms=min(550, int((timeout_s or 1.0) * 500))):
            return False, "win32_hung_check", True, False

        def _do() -> str:
            hwnd = target.hwnd
            uia_ok = _probe_uia_accessible(hwnd) if use_uia else False
            used = "uia+win32" if uia_ok else "win32"
            if user32.IsIconic(hwnd):
                user32.ShowWindow(hwnd, SW_RESTORE)
            else:
                user32.ShowWindow(hwnd, SW_SHOW)

            fg = int(user32.GetForegroundWindow() or 0)
            if fg != hwnd:
                cur_tid = kernel32.GetCurrentThreadId()
                fg_tid = user32.GetWindowThreadProcessId(fg, None) if fg else 0
                tgt_tid = user32.GetWindowThreadProcessId(hwnd, None)
                attached_fg = bool(fg_tid and fg_tid != cur_tid and user32.AttachThreadInput(cur_tid, fg_tid, True))
                attached_tgt = bool(tgt_tid and tgt_tid != cur_tid and tgt_tid != fg_tid and user32.AttachThreadInput(cur_tid, tgt_tid, True))
                try:
                    try:
                        user32.AllowSetForegroundWindow(-1)
                    except Exception:
                        pass
                    user32.BringWindowToTop(hwnd)
                    user32.SetForegroundWindow(hwnd)
                    if int(user32.GetForegroundWindow() or 0) != hwnd:
                        try:
                            user32.SwitchToThisWindow(wt.HWND(hwnd), True)
                        except Exception:
                            pass
                        user32.BringWindowToTop(hwnd)
                        user32.SetForegroundWindow(hwnd)
                finally:
                    if attached_tgt:
                        user32.AttachThreadInput(cur_tid, tgt_tid, False)
                    if attached_fg:
                        user32.AttachThreadInput(cur_tid, fg_tid, False)
            return used

        ok, val, to, can = _run_bounded(_do, timeout_s=timeout_s or self._timeout_s, cancel_event=cancel_event)
        if can:
            return False, "cancelled", False, True
        if to:
            return False, "timeout", True, False
        if not ok:
            return False, "error", False, False
        return True, str(val), False, False

    def focus_window(
        self,
        target: WindowInfo,
        *,
        backend: str = "uia",
        timeout_s: Optional[float] = None,
        cancel_event: Optional[threading.Event] = None,
    ) -> WindowActionResult:
        t0 = time.perf_counter()
        self.record_foreground_window()
        ok, used, timed_out, cancelled = self._activate_hwnd(
            target,
            use_uia=(backend != "win32"),
            timeout_s=timeout_s,
            cancel_event=cancel_event,
        )
        lat = round((time.perf_counter() - t0) * 1000.0, 1)
        if cancelled:
            return WindowActionResult(False, "SWITCH_WINDOW", "Window switch cancelled.", hwnd=target.hwnd, pid=target.pid, title=target.title, cancelled=True, latency_ms=lat)
        if timed_out:
            return WindowActionResult(False, "SWITCH_WINDOW", f"{target.title} did not respond within timeout.", hwnd=target.hwnd, pid=target.pid, title=target.title, backend_used=used, timed_out=True, latency_ms=lat)
        if not ok:
            return WindowActionResult(False, "SWITCH_WINDOW", f"Could not bring {target.title} to focus cleanly.", hwnd=target.hwnd, pid=target.pid, title=target.title, backend_used=used, latency_ms=lat)

        with self._lock:
            self._desktop_toggled = False
            self._history = [h for h in self._history if h != target.hwnd]
            self._history.append(target.hwnd)
        return WindowActionResult(
            True,
            "SWITCH_WINDOW",
            f"Switched to {target.title}.",
            hwnd=target.hwnd,
            pid=target.pid,
            title=target.title,
            backend_used=used,
            latency_ms=lat,
        )

    def switch_to_app(
        self,
        entry: Optional[ApplicationEntry] = None,
        *,
        title_query: str = "",
        hwnd: Optional[int] = None,
        timeout_s: Optional[float] = None,
        cancel_event: Optional[threading.Event] = None,
    ) -> WindowActionResult:
        t0 = time.perf_counter()
        win = self.resolve_target_window(app_entry=entry, hwnd=hwnd, title_query=title_query)
        if win is None:
            name = entry.display_name if entry is not None else (title_query or "that application")
            return WindowActionResult(
                False,
                "SWITCH_WINDOW",
                f"No active {name} window was found.",
                latency_ms=round((time.perf_counter() - t0) * 1000.0, 1),
            )
        backend = entry.window_backend if entry is not None else "uia"
        return self.focus_window(win, backend=backend, timeout_s=timeout_s, cancel_event=cancel_event)

    def minimise_window(
        self,
        *,
        app_entry: Optional[ApplicationEntry] = None,
        hwnd: Optional[int] = None,
        title_query: str = "",
        timeout_s: Optional[float] = None,
        cancel_event: Optional[threading.Event] = None,
    ) -> WindowActionResult:
        t0 = time.perf_counter()
        self.record_foreground_window()
        win = self.resolve_target_window(app_entry=app_entry, hwnd=hwnd, title_query=title_query)
        if win is None:
            return WindowActionResult(False, "MINIMISE_WINDOW", "No active window is available to minimise.")
        if win.is_hung or not _check_hwnd_responsive(win.hwnd, timeout_ms=450):
            return WindowActionResult(False, "MINIMISE_WINDOW", f"{win.title} is not responding.", hwnd=win.hwnd, pid=win.pid, title=win.title, timed_out=True)

        def _do() -> str:
            uia_ok = _probe_uia_accessible(win.hwnd) if (app_entry is None or app_entry.window_backend != "win32") else False
            user32.ShowWindow(win.hwnd, SW_MINIMIZE)
            return "uia+win32" if uia_ok else "win32"

        ok, val, to, can = _run_bounded(_do, timeout_s=timeout_s or self._timeout_s, cancel_event=cancel_event)
        lat = round((time.perf_counter() - t0) * 1000.0, 1)
        if can:
            return WindowActionResult(False, "MINIMISE_WINDOW", "Minimise cancelled.", hwnd=win.hwnd, title=win.title, cancelled=True, latency_ms=lat)
        if to:
            return WindowActionResult(False, "MINIMISE_WINDOW", f"Timed out minimising {win.title}.", hwnd=win.hwnd, title=win.title, timed_out=True, latency_ms=lat)
        time.sleep(0.08)
        verified = bool(user32.IsIconic(win.hwnd))
        if ok and verified:
            with self._lock:
                self._history = [h for h in self._history if h != win.hwnd]
                self._history.append(win.hwnd)
            return WindowActionResult(True, "MINIMISE_WINDOW", f"Minimised {win.title}.", hwnd=win.hwnd, pid=win.pid, title=win.title, backend_used=str(val), latency_ms=lat)
        return WindowActionResult(False, "MINIMISE_WINDOW", f"Could not verify that {win.title} minimised.", hwnd=win.hwnd, pid=win.pid, title=win.title, backend_used=str(val), latency_ms=lat)

    def maximise_window(
        self,
        *,
        app_entry: Optional[ApplicationEntry] = None,
        hwnd: Optional[int] = None,
        title_query: str = "",
        timeout_s: Optional[float] = None,
        cancel_event: Optional[threading.Event] = None,
    ) -> WindowActionResult:
        t0 = time.perf_counter()
        self.record_foreground_window()
        win = self.resolve_target_window(app_entry=app_entry, hwnd=hwnd, title_query=title_query)
        if win is None:
            return WindowActionResult(False, "MAXIMISE_WINDOW", "No active window is available to maximise.")
        if win.is_hung or not _check_hwnd_responsive(win.hwnd, timeout_ms=450):
            return WindowActionResult(False, "MAXIMISE_WINDOW", f"{win.title} is not responding.", hwnd=win.hwnd, pid=win.pid, title=win.title, timed_out=True)

        def _do() -> str:
            uia_ok = _probe_uia_accessible(win.hwnd) if (app_entry is None or app_entry.window_backend != "win32") else False
            user32.ShowWindow(win.hwnd, SW_SHOWMAXIMIZED)
            return "uia+win32" if uia_ok else "win32"

        ok, val, to, can = _run_bounded(_do, timeout_s=timeout_s or self._timeout_s, cancel_event=cancel_event)
        lat = round((time.perf_counter() - t0) * 1000.0, 1)
        if can:
            return WindowActionResult(False, "MAXIMISE_WINDOW", "Maximise cancelled.", hwnd=win.hwnd, title=win.title, cancelled=True, latency_ms=lat)
        if to:
            return WindowActionResult(False, "MAXIMISE_WINDOW", f"Timed out maximising {win.title}.", hwnd=win.hwnd, title=win.title, timed_out=True, latency_ms=lat)
        time.sleep(0.08)
        verified = bool(user32.IsZoomed(win.hwnd))
        if ok and verified:
            return WindowActionResult(True, "MAXIMISE_WINDOW", f"Maximised {win.title}.", hwnd=win.hwnd, pid=win.pid, title=win.title, backend_used=str(val), latency_ms=lat)
        return WindowActionResult(False, "MAXIMISE_WINDOW", f"Could not verify that {win.title} maximised.", hwnd=win.hwnd, pid=win.pid, title=win.title, backend_used=str(val), latency_ms=lat)

    def restore_window(
        self,
        *,
        app_entry: Optional[ApplicationEntry] = None,
        hwnd: Optional[int] = None,
        title_query: str = "",
        prefer_previous: bool = False,
        timeout_s: Optional[float] = None,
        cancel_event: Optional[threading.Event] = None,
    ) -> WindowActionResult:
        t0 = time.perf_counter()
        if self._desktop_toggled and app_entry is None and not hwnd and not title_query:
            dt_res = self._toggle_desktop(timeout_s=timeout_s, cancel_event=cancel_event)
            if dt_res.ok:
                return WindowActionResult(True, "RESTORE_WINDOW", "Returned to the previous application.", backend_used=dt_res.backend_used, latency_ms=dt_res.latency_ms)

        win = self.resolve_target_window(
            app_entry=app_entry,
            hwnd=hwnd,
            title_query=title_query,
            prefer_previous=prefer_previous,
        )
        if win is None:
            return WindowActionResult(False, "RESTORE_WINDOW", "There is no previous window available to restore.")
        if win.is_hung or not _check_hwnd_responsive(win.hwnd, timeout_ms=450):
            return WindowActionResult(False, "RESTORE_WINDOW", f"{win.title} is not responding.", hwnd=win.hwnd, title=win.title, timed_out=True)

        def _do() -> str:
            uia_ok = _probe_uia_accessible(win.hwnd) if (app_entry is None or app_entry.window_backend != "win32") else False
            user32.ShowWindow(win.hwnd, SW_RESTORE)
            user32.BringWindowToTop(win.hwnd)
            user32.SetForegroundWindow(win.hwnd)
            return "uia+win32" if uia_ok else "win32"

        ok, val, to, can = _run_bounded(_do, timeout_s=timeout_s or self._timeout_s, cancel_event=cancel_event)
        lat = round((time.perf_counter() - t0) * 1000.0, 1)
        if can:
            return WindowActionResult(False, "RESTORE_WINDOW", "Restore cancelled.", hwnd=win.hwnd, title=win.title, cancelled=True, latency_ms=lat)
        if to:
            return WindowActionResult(False, "RESTORE_WINDOW", f"Timed out restoring {win.title}.", hwnd=win.hwnd, title=win.title, timed_out=True, latency_ms=lat)
        time.sleep(0.08)
        if ok and not user32.IsIconic(win.hwnd):
            return WindowActionResult(True, "RESTORE_WINDOW", f"Restored {win.title}.", hwnd=win.hwnd, pid=win.pid, title=win.title, backend_used=str(val), latency_ms=lat)
        return WindowActionResult(False, "RESTORE_WINDOW", f"Could not restore {win.title}.", hwnd=win.hwnd, title=win.title, backend_used=str(val), latency_ms=lat)

    def close_window(
        self,
        *,
        app_entry: Optional[ApplicationEntry] = None,
        hwnd: Optional[int] = None,
        title_query: str = "",
        close_all: bool = False,
        timeout_s: Optional[float] = None,
        cancel_event: Optional[threading.Event] = None,
    ) -> WindowActionResult:
        """Politely request window close via UIA/WM_CLOSE without terminating processes or bypassing save prompts."""
        t0 = time.perf_counter()
        if close_all and app_entry is not None:
            targets = [w for w in self.find_windows_for_app(app_entry) if not w.is_hung]
            if not targets:
                return WindowActionResult(False, "CLOSE_WINDOW", f"No active {app_entry.display_name} window was found to close.")
            closed_cnt = 0
            pending_dlg = False
            last_w = targets[0]
            for tw in targets:
                last_w = tw
                one = self.close_window(hwnd=tw.hwnd, timeout_s=timeout_s, cancel_event=cancel_event)
                if one.ok and not one.has_confirmation_dialog:
                    closed_cnt += 1
                elif one.has_confirmation_dialog:
                    pending_dlg = True
            lat = round((time.perf_counter() - t0) * 1000.0, 1)
            msg = f"Closed {closed_cnt} {app_entry.display_name} window(s)."
            if pending_dlg:
                msg += " If another window asks to save changes, please respond directly in that dialog."
            return WindowActionResult(True, "CLOSE_WINDOW", msg, hwnd=last_w.hwnd, pid=last_w.pid, title=last_w.title, has_confirmation_dialog=pending_dlg, latency_ms=lat)

        win = self.resolve_target_window(app_entry=app_entry, hwnd=hwnd, title_query=title_query)
        if win is None:
            label = app_entry.display_name if app_entry is not None else (title_query or "")
            msg = f"No open {label} window was found to close." if label else "No active window was found to close."
            return WindowActionResult(False, "CLOSE_WINDOW", msg)
        if win.is_hung or not _check_hwnd_responsive(win.hwnd, timeout_ms=450):
            return WindowActionResult(False, "CLOSE_WINDOW", f"{win.title} is not responding.", hwnd=win.hwnd, pid=win.pid, title=win.title, timed_out=True)

        def _do() -> str:
            uia_ok = _probe_uia_accessible(win.hwnd)
            user32.PostMessageW(win.hwnd, WM_CLOSE, 0, 0)
            return "uia+win32_wm_close" if uia_ok else "win32_wm_close"

        ok, val, to, can = _run_bounded(_do, timeout_s=timeout_s or self._timeout_s, cancel_event=cancel_event)
        lat = round((time.perf_counter() - t0) * 1000.0, 1)
        if can:
            return WindowActionResult(False, "CLOSE_WINDOW", "Close operation cancelled.", hwnd=win.hwnd, title=win.title, cancelled=True, latency_ms=lat)
        if to:
            return WindowActionResult(False, "CLOSE_WINDOW", f"Timed out sending close request to {win.title}.", hwnd=win.hwnd, title=win.title, timed_out=True, latency_ms=lat)

        # Wait briefly to see whether the window closed cleanly
        deadline1 = time.monotonic() + 0.45
        while time.monotonic() < deadline1:
            if not user32.IsWindow(win.hwnd) or not user32.IsWindowVisible(win.hwnd):
                return WindowActionResult(True, "CLOSE_WINDOW", f"Closed {win.title}.", hwnd=win.hwnd, pid=win.pid, title=win.title, backend_used=str(val), latency_ms=round((time.perf_counter() - t0) * 1000.0, 1))
            time.sleep(0.05)

        # UIA WindowPattern.Close fallback when WM_CLOSE wasn't handled by custom frames (without bypassing modal prompts)
        def _uia_close() -> bool:
            try:
                import comtypes.client  # noqa: PLC0415

                pythoncom.CoInitializeEx(0)
                try:
                    uia = comtypes.client.CreateObject(
                        "{ff48dba4-60ef-4201-aa87-54103eef594e}",
                        interface=comtypes.gen.UIAutomationClient.IUIAutomation,
                    ) if hasattr(getattr(comtypes, "gen", None), "UIAutomationClient") else None
                except Exception:
                    uia = None
                if uia is None:
                    from pywinauto import Desktop  # noqa: PLC0415

                    wobj = Desktop(backend="uia").window(handle=win.hwnd)
                    wobj.close()
                    return True
                el = uia.ElementFromHandle(win.hwnd)
                if el is not None:
                    wp = el.GetCurrentPattern(10009)  # UIA_WindowPatternId
                    if wp is not None:
                        wp.QueryInterface(comtypes.gen.UIAutomationClient.IUIAutomationWindowPattern).Close()
                        return True
            except Exception:
                return False
            finally:
                try:
                    pythoncom.CoUninitialize()
                except Exception:
                    pass
            return False

        _run_bounded(_uia_close, timeout_s=1.2, cancel_event=cancel_event)
        deadline2 = time.monotonic() + 0.55
        while time.monotonic() < deadline2:
            if not user32.IsWindow(win.hwnd) or not user32.IsWindowVisible(win.hwnd):
                return WindowActionResult(True, "CLOSE_WINDOW", f"Closed {win.title}.", hwnd=win.hwnd, pid=win.pid, title=win.title, backend_used="uia_window_close", latency_ms=round((time.perf_counter() - t0) * 1000.0, 1))
            time.sleep(0.05)

        return WindowActionResult(
            True,
            "CLOSE_WINDOW",
            f"Sent close request to {win.title}. If it asks to save changes, please respond directly in that dialog.",
            hwnd=win.hwnd,
            pid=win.pid,
            title=win.title,
            backend_used=str(val),
            has_confirmation_dialog=True,
            latency_ms=round((time.perf_counter() - t0) * 1000.0, 1),
        )

    def _toggle_desktop(self, *, timeout_s: Optional[float] = None, cancel_event: Optional[threading.Event] = None) -> WindowActionResult:
        t0 = time.perf_counter()

        def _do() -> bool:
            import win32com.client  # noqa: PLC0415

            shell = win32com.client.Dispatch("Shell.Application")
            shell.ToggleDesktop()
            return True

        ok, _val, to, can = _run_bounded(_do, timeout_s=timeout_s or self._timeout_s, cancel_event=cancel_event)
        lat = round((time.perf_counter() - t0) * 1000.0, 1)
        if can:
            return WindowActionResult(False, "SHOW_DESKTOP", "Show desktop cancelled.", cancelled=True, latency_ms=lat)
        if to or not ok:
            return WindowActionResult(False, "SHOW_DESKTOP", "Could not toggle Windows desktop cleanly in this desktop session.", backend_used="shell_com", timed_out=to, latency_ms=lat)
        with self._lock:
            self._desktop_toggled = not self._desktop_toggled
        return WindowActionResult(True, "SHOW_DESKTOP", "Showing the desktop.", backend_used="shell_com", latency_ms=lat)

    def show_desktop(self, *, timeout_s: Optional[float] = None, cancel_event: Optional[threading.Event] = None) -> WindowActionResult:
        self.record_foreground_window()
        return self._toggle_desktop(timeout_s=timeout_s, cancel_event=cancel_event)
