"""Local Application Adapter Registry, generic UIA control operations, and Result Verification (Stages 3-4)."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import datetime
import json
import os
from pathlib import Path
import re
import threading
import time
from typing import Any, Dict, List, Optional, Sequence
import uuid

from app.automation import ui_inspector
from app.automation.window_controller import WindowController, WindowInfo
from app.core.configuration import ConfigManager
from app.security.policy_engine import PermissionRequest, PolicyEngine


@dataclass
class ApplicationSession:
    """Real live desktop application session bound to an observed HWND & PID."""

    session_id: str
    app_id: str
    display_name: str
    executable_path: str = ""
    package_id: str = ""
    pid: int = 0
    hwnd: int = 0
    window_title: str = ""
    is_foreground: bool = False
    last_inspected_mono: float = 0.0
    snapshot_id: str = ""
    ui_snapshot: Optional[ui_inspector.UiInspectionSnapshot] = None
    active_tab_or_doc: str = ""
    capability_profile: Optional["AppCapabilityProfile"] = None


@dataclass(frozen=True)
class UiOperationRequest:
    """Validated structured UI operation schema (rejects missing fields or stale snapshots)."""

    command_id: str
    session_id: str
    hwnd: int
    snapshot_id: str
    operation: str
    target_control: str = ""
    required_pattern: str = ""
    parameters: Dict[str, Any] = field(default_factory=dict)
    permission_category: str = "OPERATE_UI_CONTROL"
    timeout_s: float = 2.6
    expected_state: str = ""
    verification_method: str = "uia_reinspection"
    cancel_event: Optional[threading.Event] = None


class SessionRegistry:
    """Tracks live GUI sessions cleanly so launch is never confused with in-app interaction."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._by_hwnd: Dict[int, ApplicationSession] = {}
        self._by_app: Dict[str, int] = {}

    @staticmethod
    def _is_window_alive(hwnd: int) -> bool:
        if int(hwnd or 0) <= 0:
            return False
        import ctypes  # noqa: PLC0415

        return bool(ctypes.windll.user32.IsWindow(int(hwnd)))

    @staticmethod
    def _is_process_alive(pid: int) -> bool:
        if int(pid or 0) <= 0:
            return False
        import psutil  # noqa: PLC0415

        return psutil.pid_exists(int(pid))

    def bind_window(
        self,
        app_id: str,
        *,
        hwnd: int,
        pid: int = 0,
        window_title: str = "",
        display_name: str = "",
        executable_path: str = "",
        package_id: str = "",
        is_foreground: bool = False,
        snap: Optional[ui_inspector.UiInspectionSnapshot] = None,
        profile: Optional["AppCapabilityProfile"] = None,
    ) -> ApplicationSession:
        aid_key = (app_id or "").strip().lower()
        with self._lock:
            existing = self._by_hwnd.get(int(hwnd))
            sess = existing or ApplicationSession(
                session_id=f"sess-{uuid.uuid4().hex[:8]}",
                app_id=aid_key,
                display_name=display_name or app_id,
            )
            sess.app_id = aid_key or sess.app_id
            sess.display_name = display_name or sess.display_name
            if executable_path:
                sess.executable_path = executable_path
            if package_id:
                sess.package_id = package_id
            if pid > 0:
                sess.pid = int(pid)
            sess.hwnd = int(hwnd)
            if window_title:
                sess.window_title = window_title
            sess.is_foreground = bool(is_foreground)
            if snap is not None and snap.ok:
                sess.ui_snapshot = snap
                sess.snapshot_id = snap.snapshot_id
                sess.last_inspected_mono = snap.captured_at_mono or time.monotonic()
                if snap.tabs:
                    sess.active_tab_or_doc = snap.tabs[0]
            if profile is not None:
                sess.capability_profile = profile
            if hwnd > 0:
                self._by_hwnd[int(hwnd)] = sess
                if aid_key:
                    self._by_app[aid_key] = int(hwnd)
            return sess

    def get_by_app(self, app_id: str) -> Optional[ApplicationSession]:
        aid_key = (app_id or "").strip().lower()
        with self._lock:
            hwnd = self._by_app.get(aid_key, 0)
            if hwnd and self._is_window_alive(hwnd):
                return self._by_hwnd.get(hwnd)
            return None

    def get_by_hwnd(self, hwnd: int) -> Optional[ApplicationSession]:
        with self._lock:
            if not self._is_window_alive(hwnd):
                self._by_hwnd.pop(int(hwnd), None)
                return None
            return self._by_hwnd.get(int(hwnd))

    def detect_window_loss(self, app_id: str) -> str:
        """Establish whether an app window closed cleanly, crashed, or changed HWND."""
        aid_key = (app_id or "").strip().lower()
        with self._lock:
            hwnd = self._by_app.get(aid_key, 0)
            sess = self._by_hwnd.get(hwnd) if hwnd else None
        if sess is None:
            return "not_bound"
        if self._is_window_alive(sess.hwnd):
            return "active"
        if sess.pid and self._is_process_alive(sess.pid):
            return "window_changed_or_minimized"
        return "closed_or_crashed"

    def refresh_foreground_session(
        self,
        win_ctrl: WindowController,
        registry: "ApplicationAdapterRegistry",
        *,
        max_controls: int = 75,
    ) -> Optional[ApplicationSession]:
        """Always query live foreground HWND; refresh UIA snapshot & bind real active session."""
        fg = win_ctrl.get_foreground_info(include_own=False)
        if fg is None:
            return None
        snap = ui_inspector.inspect_window(
            fg.hwnd,
            process_name=fg.process_name,
            title=fg.title,
            timeout_s=1.8,
            max_controls=max_controls,
        )
        app_key = fg.process_name.lower().replace(".exe", "") or "active"
        prof = registry.record_inspection(app_key, fg.title or fg.process_name, snap) if snap.ok else None
        with self._lock:
            for s in self._by_hwnd.values():
                s.is_foreground = (s.hwnd == fg.hwnd)
        return self.bind_window(
            app_key,
            hwnd=fg.hwnd,
            pid=fg.pid,
            window_title=fg.title,
            display_name=fg.title or fg.process_name,
            executable_path=fg.process_name,
            is_foreground=True,
            snap=snap,
            profile=prof,
        )


@dataclass
class AppCapabilityProfile:
    """Persisted non-executable capability record discovered via real Windows UIA inspection."""

    app_id: str
    display_name: str
    process_name: str
    window_title_sample: str
    verified: bool
    control_count: int
    sample_controls: List[Dict[str, object]] = field(default_factory=list)
    capabilities: List[str] = field(default_factory=list)
    limitations: str = ""
    verified_at: str = ""


class ApplicationAdapterRegistry:
    """Maintains locally verified capability profiles without storing or running arbitrary code."""

    def __init__(self, profile_path: Path) -> None:
        self._path = profile_path
        self._profiles: Dict[str, AppCapabilityProfile] = {}
        self._load()

    def _load(self) -> None:
        if not self._path.is_file():
            return
        try:
            raw = json.loads(self._path.read_text(encoding="utf-8"))
            for item in raw.get("profiles", []) if isinstance(raw, dict) else []:
                aid = str(item.get("app_id", "")).strip().lower()
                if not aid:
                    continue
                self._profiles[aid] = AppCapabilityProfile(
                    app_id=aid,
                    display_name=str(item.get("display_name", aid)),
                    process_name=str(item.get("process_name", "")),
                    window_title_sample=str(item.get("window_title_sample", "")),
                    verified=bool(item.get("verified", False)),
                    control_count=int(item.get("control_count", 0)),
                    sample_controls=list(item.get("sample_controls", []))[:25],
                    capabilities=list(item.get("capabilities", [])),
                    limitations=str(item.get("limitations", "")),
                    verified_at=str(item.get("verified_at", "")),
                )
        except Exception:
            pass

    def save(self) -> None:
        try:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self._path.with_suffix(".tmp")
            data = {"profiles": [asdict(p) for p in self._profiles.values()]}
            tmp.write_text(json.dumps(data, indent=2), encoding="utf-8")
            os.replace(tmp, self._path)
        except Exception:
            pass

    def get(self, app_id: str) -> Optional[AppCapabilityProfile]:
        return self._profiles.get((app_id or "").strip().lower())

    def record_inspection(self, app_id: str, display_name: str, snap: ui_inspector.UiInspectionSnapshot) -> AppCapabilityProfile:
        caps: List[str] = ["window_focus", "window_resize_move"]
        observed_patterns = {pat for c in (snap.all_controls or snap.controls) for pat in c.patterns}
        types = {c.control_type for c in (snap.all_controls or snap.controls)}
        if "Invoke" in observed_patterns:
            caps.append("uia_invoke_controls")
        if "Toggle" in observed_patterns:
            caps.append("uia_toggle")
        if "Value" in observed_patterns or "Text" in observed_patterns:
            caps.append("uia_read_text")
        if "ExpandCollapse" in observed_patterns:
            caps.append("uia_expand_collapse")
        if "Scroll" in observed_patterns:
            caps.append("uia_scroll")
        if "TabItem" in types or snap.tabs:
            caps.append("uia_tabs")
        if snap.tables:
            caps.append("uia_tables")
        if snap.trees:
            caps.append("uia_trees")
        lim = ""
        if not snap.ok or not (snap.all_controls or snap.controls):
            lim = snap.error or "Limited UIA exposure (custom-rendered interface); fallback Win32 controls only."
        prof = AppCapabilityProfile(
            app_id=app_id.strip().lower(),
            display_name=display_name or snap.title or app_id,
            process_name=snap.process_name,
            window_title_sample=snap.title[:100],
            verified=bool(snap.ok and len(snap.all_controls or snap.controls) > 0),
            control_count=int(snap.total_controls_found or len(snap.controls)),
            sample_controls=[c.to_dict() for c in snap.controls[:20]],
            capabilities=caps,
            limitations=lim,
            verified_at=datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        )
        self._profiles[prof.app_id] = prof
        self.save()
        return prof

    def list_profiles(self) -> List[AppCapabilityProfile]:
        return sorted(self._profiles.values(), key=lambda p: p.display_name.lower())


def _resolve_active_external_window(win_ctrl: WindowController, prefer_title: str = "") -> Optional[WindowInfo]:
    if prefer_title:
        hit = win_ctrl.resolve_target_window(title_query=prefer_title)
        if hit is not None:
            return hit
    fg = win_ctrl.get_foreground_info(include_own=False)
    if fg is not None:
        return fg
    return win_ctrl.resolve_target_window(prefer_previous=True)


def identify_active_window_context(win_ctrl: WindowController) -> tuple[bool, str, Optional[ui_inspector.UiInspectionSnapshot]]:
    """Inspect active non-NORYX window and report real window identity + accessible UI controls."""
    win = _resolve_active_external_window(win_ctrl)
    if win is None:
        return False, "No active external application window was detected.", None
    snap = ui_inspector.inspect_window(win.hwnd, process_name=win.process_name, title=win.title, timeout_s=1.4)
    if snap.ok and snap.controls:
        btn_names = [c.name for c in snap.controls if c.control_type in {"Button", "TabItem", "MenuItem"} and c.name][:5]
        extra = f" Visible controls include {', '.join(btn_names)}." if btn_names else ""
        msg = f"The active window is {win.title} ({win.process_name}).{extra}"
    else:
        msg = f"The active window is {win.title} ({win.process_name}), though detailed UI controls are limited."
    return True, msg, snap


def operate_active_ui_control(
    win_ctrl: WindowController,
    control_name: str,
    *,
    text_value: str = "",
    prefer_app: str = "",
    session: Optional[ApplicationSession] = None,
) -> tuple[bool, str, str]:
    """Interact safely with a real UIA control on the active external window (never invents controls)."""
    win = _resolve_active_external_window(win_ctrl, prefer_title=prefer_app)
    if win is None:
        return False, "No active external application window is open.", "No active HWND"
    blocked, reason = _is_blocked_input_window(win)
    if blocked and text_value:
        return False, reason, "Blocked sensitive process"
    win_ctrl.focus_window(win, backend="uia", timeout_s=1.0)
    raw_ctrl = str(control_name or "").strip()
    aid_arg = raw_ctrl[4:].strip() if raw_ctrl.lower().startswith("aid:") else ""
    name_arg = "" if aid_arg else raw_ctrl
    if text_value:
        res = ui_inspector.set_text_control(win.hwnd, text_value, automation_id=aid_arg, name=name_arg)
        if not res.ok and not aid_arg and raw_ctrl and not res.ambiguous_options:
            res = ui_inspector.set_text_control(win.hwnd, text_value, automation_id=raw_ctrl)
    else:
        res = ui_inspector.invoke_control(win.hwnd, automation_id=aid_arg, name=name_arg)
        if not res.ok and not aid_arg and raw_ctrl and not res.ambiguous_options:
            res = ui_inspector.invoke_control(win.hwnd, automation_id=raw_ctrl)
    if session is not None and res.ok:
        fresh = ui_inspector.inspect_window(win.hwnd, process_name=win.process_name, title=win.title, timeout_s=1.2)
        if fresh.ok:
            session.ui_snapshot = fresh
            session.snapshot_id = fresh.snapshot_id
            session.last_inspected_mono = fresh.captured_at_mono
    return res.ok, res.message, res.detail or res.message


def validate_and_execute_ui_operation(
    req: UiOperationRequest,
    win_ctrl: WindowController,
    sessions: SessionRegistry,
    policy: PolicyEngine,
    *,
    max_snapshot_age_s: float = 25.0,
) -> ui_inspector.UiActionResult:
    """Validate structured operation schema, reject stale snapshots, execute via PolicyEngine, and re-inspect."""
    if req.cancel_event is not None and req.cancel_event.is_set():
        return ui_inspector.UiActionResult(False, "UI operation cancelled.")
    if not req.command_id or not req.operation or int(req.hwnd or 0) <= 0:
        return ui_inspector.UiActionResult(False, "Invalid UI operation request (missing command_id, operation, or HWND).")
    sess = sessions.get_by_hwnd(req.hwnd)
    if sess is None or (req.session_id and sess.session_id != req.session_id):
        return ui_inspector.UiActionResult(False, "Target application session is no longer active or bound.", detail="stale_session")
    if req.snapshot_id:
        if sess.snapshot_id and req.snapshot_id != sess.snapshot_id:
            return ui_inspector.UiActionResult(False, "UI snapshot changed since planning; refreshing interface first.", detail="stale_snapshot_id")
        if sess.last_inspected_mono and (time.monotonic() - sess.last_inspected_mono) > max_snapshot_age_s:
            return ui_inspector.UiActionResult(False, "UI snapshot expired; re-inspecting active window.", detail="expired_snapshot")

    pol = policy.authorize(
        PermissionRequest(
            action=req.permission_category or "OPERATE_UI_CONTROL",
            target=req.target_control or req.operation,
            raw_utterance=str(req.parameters.get("raw_utterance", req.target_control or req.operation)),
            origin=str(req.parameters.get("origin", "authenticated_owner")),
        )
    )
    if not pol.allowed:
        return ui_inspector.UiActionResult(False, pol.reason, detail=f"policy_blocked:{pol.category}")

    op = req.operation.strip().lower()
    raw_tgt = str(req.target_control or "").strip()
    aid = raw_tgt[4:].strip() if raw_tgt.lower().startswith("aid:") else ""
    nm = "" if aid else raw_tgt

    if op in {"invoke", "click", "press", "select_tab", "open_menu", "select_item"}:
        res = ui_inspector.invoke_control(req.hwnd, automation_id=aid, name=nm, timeout_s=req.timeout_s)
    elif op == "toggle":
        desired = req.parameters.get("target_state")
        res = ui_inspector.toggle_control(req.hwnd, automation_id=aid, name=nm, target_state=desired, timeout_s=req.timeout_s)
    elif op in {"enter_text", "set_text"}:
        txt_val = str(req.parameters.get("text", "") or "")
        res = ui_inspector.set_text_control(
            req.hwnd, txt_val, automation_id=aid, name=nm,
            replace_existing=bool(req.parameters.get("replace_existing", True)), timeout_s=req.timeout_s,
        )
    elif op == "scroll":
        res = ui_inspector.scroll_control(req.hwnd, str(req.parameters.get("direction", "down")), amount=int(req.parameters.get("amount", 2)), timeout_s=req.timeout_s)
    elif op == "read_text":
        txt_out = ui_inspector.read_control_text(req.hwnd, automation_id=aid, name=nm, timeout_s=req.timeout_s)
        res = ui_inspector.UiActionResult(bool(txt_out), txt_out or "No readable text found in that control.", value_after=txt_out or "", verified=bool(txt_out))
    elif op == "shortcut":
        sc_ok, sc_msg, sc_det = send_active_app_shortcut(win_ctrl, str(req.parameters.get("shortcut_kind", raw_tgt)))
        res = ui_inspector.UiActionResult(sc_ok, sc_msg, detail=sc_det, verified=sc_ok)
    else:
        res = ui_inspector.UiActionResult(False, f"Unsupported structured operation '{req.operation}'.")

    # Refresh interface snapshot cleanly after every UI-changing action
    if res.ok and op not in {"read_text"}:
        win_info = win_ctrl.resolve_target_window(hwnd=req.hwnd)
        fresh = ui_inspector.inspect_window(
            req.hwnd,
            process_name=win_info.process_name if win_info else sess.executable_path,
            title=win_info.title if win_info else sess.window_title,
            timeout_s=1.2,
        )
        if fresh.ok:
            sessions.bind_window(
                sess.app_id,
                hwnd=req.hwnd,
                pid=win_info.pid if win_info else sess.pid,
                window_title=fresh.title,
                is_foreground=True,
                snap=fresh,
            )
    return res


def move_or_resize_active_window(
    win_ctrl: WindowController,
    *,
    width: Optional[int] = None,
    height: Optional[int] = None,
    x: Optional[int] = None,
    y: Optional[int] = None,
) -> tuple[bool, str, str]:
    """Safely move or resize active non-NORYX window and verify resulting Win32 RECT."""
    import ctypes  # noqa: PLC0415
    import ctypes.wintypes as wt  # noqa: PLC0415

    win = _resolve_active_external_window(win_ctrl)
    if win is None:
        return False, "No active window is available to resize or move.", "No target HWND"

    u32 = ctypes.windll.user32
    rc = wt.RECT()
    if not u32.GetWindowRect(win.hwnd, ctypes.byref(rc)):
        return False, f"Couldn't read bounds of {win.title}.", "GetWindowRect failed"
    cur_x, cur_y = int(rc.left), int(rc.top)
    cur_w, cur_h = max(320, int(rc.right - rc.left)), max(240, int(rc.bottom - rc.top))

    nx = cur_x if x is None else max(0, int(x))
    ny = cur_y if y is None else max(0, int(y))
    nw = cur_w if width is None else max(360, min(2800, int(width)))
    nh = cur_h if height is None else max(280, min(1800, int(height)))

    if u32.IsZoomed(win.hwnd) or u32.IsIconic(win.hwnd):
        u32.ShowWindow(win.hwnd, 9)  # SW_RESTORE
    ok = bool(u32.MoveWindow(win.hwnd, nx, ny, nw, nh, True))
    after = wt.RECT()
    u32.GetWindowRect(win.hwnd, ctypes.byref(after))
    aw, ah = int(after.right - after.left), int(after.bottom - after.top)
    if ok:
        return True, f"Adjusted {win.title[:40]} to {aw} by {ah} pixels.", f"HWND={win.hwnd} rect=({after.left},{after.top},{aw},{ah})"
    return False, f"Windows did not permit resizing {win.title[:40]}.", "MoveWindow returned 0"


# Virtual-key constants for safe foreground app controls (no arbitrary coordinates)
_VK_MAP = {
    "ctrl": 0x11,
    "shift": 0x10,
    "alt": 0x12,
    "enter": 0x0D,
    "tab": 0x09,
    "left": 0x25,
    "right": 0x27,
    "f5": 0x74,
    "a": 0x41,
    "c": 0x43,
    "f": 0x46,
    "r": 0x52,
    "t": 0x54,
    "v": 0x56,
    "w": 0x57,
    "z": 0x5A,
}

_SHORTCUT_SPECS = {
    "new_tab": (["ctrl", "t"], "Opened a new tab.", True),
    "close_tab": (["ctrl", "w"], "Closed the current tab.", True),
    "next_tab": (["ctrl", "tab"], "Switched to the next tab.", True),
    "prev_tab": (["ctrl", "shift", "tab"], "Switched to the previous tab.", True),
    "refresh": (["f5"], "Refreshed the current view.", False),
    "back": (["alt", "left"], "Navigated back.", False),
    "forward": (["alt", "right"], "Navigated forward.", False),
    "select_all": (["ctrl", "a"], "Selected all text in the active control.", False),
    "undo": (["ctrl", "z"], "Undid the last action.", False),
    "copy_selection": (["ctrl", "c"], "Copied the active selection.", False),
    "paste": (["ctrl", "v"], "Pasted from the clipboard.", False),
    "press_enter": (["enter"], "Pressed Enter.", False),
    "find_bar": (["ctrl", "f"], "Opened the search bar.", False),
}

_BLOCKED_TYPING_PROCESSES = {
    "cmd.exe",
    "powershell.exe",
    "pwsh.exe",
    "windowsterminal.exe",
    "wt.exe",
    "conhost.exe",
    "taskmgr.exe",
    "regedit.exe",
    "mmc.exe",
    "keepass.exe",
    "bitwarden.exe",
    "1password.exe",
    "credentialuibroker.exe",
}

_SETTINGS_URIS = {
    "wifi": ("ms-settings:network-wifi", "Wi-Fi Settings"),
    "bluetooth": ("ms-settings:bluetooth", "Bluetooth Settings"),
    "display": ("ms-settings:display", "Display Settings"),
    "sound": ("ms-settings:sound", "Sound Settings"),
    "battery": ("ms-settings:batterysaver", "Battery Settings"),
    "privacy": ("ms-settings:privacy-microphone", "Microphone Privacy Settings"),
    "apps": ("ms-settings:appsfeatures", "Installed Apps Settings"),
    "windows_update": ("ms-settings:windowsupdate", "Windows Update Settings"),
}


def _send_vk_chord(keys: List[str]) -> bool:
    import ctypes  # noqa: PLC0415
    import ctypes.wintypes as wt  # noqa: PLC0415

    class _KEYBDINPUT(ctypes.Structure):
        _fields_ = [
            ("wVk", wt.WORD),
            ("wScan", wt.WORD),
            ("dwFlags", wt.DWORD),
            ("time", wt.DWORD),
            ("dwExtraInfo", ctypes.POINTER(ctypes.c_ulong)),
        ]

    class _MOUSEINPUT(ctypes.Structure):
        _fields_ = [
            ("dx", wt.LONG),
            ("dy", wt.LONG),
            ("mouseData", wt.DWORD),
            ("dwFlags", wt.DWORD),
            ("time", wt.DWORD),
            ("dwExtraInfo", ctypes.POINTER(ctypes.c_ulong)),
        ]

    class _HARDWAREINPUT(ctypes.Structure):
        _fields_ = [("uMsg", wt.DWORD), ("wParamL", wt.WORD), ("wParamH", wt.WORD)]

    class _INPUT_UNION(ctypes.Union):
        _fields_ = [("ki", _KEYBDINPUT), ("mi", _MOUSEINPUT), ("hi", _HARDWAREINPUT)]

    class _INPUT(ctypes.Structure):
        _fields_ = [("type", wt.DWORD), ("union", _INPUT_UNION)]

    u32 = ctypes.windll.user32
    vks = [_VK_MAP[k] for k in keys if k in _VK_MAP]
    if len(vks) != len(keys) or not vks:
        return False

    events: List[_INPUT] = []
    for vk in vks:
        events.append(_INPUT(type=1, union=_INPUT_UNION(ki=_KEYBDINPUT(wVk=vk, wScan=0, dwFlags=0, time=0, dwExtraInfo=None))))
    for vk in reversed(vks):
        events.append(_INPUT(type=1, union=_INPUT_UNION(ki=_KEYBDINPUT(wVk=vk, wScan=0, dwFlags=2, time=0, dwExtraInfo=None))))

    arr = (_INPUT * len(events))(*events)
    sent = int(u32.SendInput(len(events), arr, ctypes.sizeof(_INPUT)))
    return sent == len(events)


def _send_unicode_text(text: str, *, press_enter: bool = False) -> bool:
    import ctypes  # noqa: PLC0415
    import ctypes.wintypes as wt  # noqa: PLC0415

    class _KEYBDINPUT(ctypes.Structure):
        _fields_ = [
            ("wVk", wt.WORD),
            ("wScan", wt.WORD),
            ("dwFlags", wt.DWORD),
            ("time", wt.DWORD),
            ("dwExtraInfo", ctypes.POINTER(ctypes.c_ulong)),
        ]

    class _MOUSEINPUT(ctypes.Structure):
        _fields_ = [
            ("dx", wt.LONG),
            ("dy", wt.LONG),
            ("mouseData", wt.DWORD),
            ("dwFlags", wt.DWORD),
            ("time", wt.DWORD),
            ("dwExtraInfo", ctypes.POINTER(ctypes.c_ulong)),
        ]

    class _HARDWAREINPUT(ctypes.Structure):
        _fields_ = [("uMsg", wt.DWORD), ("wParamL", wt.WORD), ("wParamH", wt.WORD)]

    class _INPUT_UNION(ctypes.Union):
        _fields_ = [("ki", _KEYBDINPUT), ("mi", _MOUSEINPUT), ("hi", _HARDWAREINPUT)]

    class _INPUT(ctypes.Structure):
        _fields_ = [("type", wt.DWORD), ("union", _INPUT_UNION)]

    u32 = ctypes.windll.user32
    KEYEVENTF_UNICODE = 0x0004
    KEYEVENTF_KEYUP = 0x0002

    clean = "".join(ch for ch in text[:1500] if ch in "\n\t" or ord(ch) >= 32)
    events: List[_INPUT] = []
    for ch in clean:
        if ch == "\n":
            events.append(_INPUT(type=1, union=_INPUT_UNION(ki=_KEYBDINPUT(wVk=0x0D, wScan=0, dwFlags=0, time=0, dwExtraInfo=None))))
            events.append(_INPUT(type=1, union=_INPUT_UNION(ki=_KEYBDINPUT(wVk=0x0D, wScan=0, dwFlags=KEYEVENTF_KEYUP, time=0, dwExtraInfo=None))))
            continue
        code = ord(ch)
        if code > 0xFFFF:
            continue
        events.append(_INPUT(type=1, union=_INPUT_UNION(ki=_KEYBDINPUT(wVk=0, wScan=code, dwFlags=KEYEVENTF_UNICODE, time=0, dwExtraInfo=None))))
        events.append(_INPUT(type=1, union=_INPUT_UNION(ki=_KEYBDINPUT(wVk=0, wScan=code, dwFlags=KEYEVENTF_UNICODE | KEYEVENTF_KEYUP, time=0, dwExtraInfo=None))))
    if press_enter:
        events.append(_INPUT(type=1, union=_INPUT_UNION(ki=_KEYBDINPUT(wVk=0x0D, wScan=0, dwFlags=0, time=0, dwExtraInfo=None))))
        events.append(_INPUT(type=1, union=_INPUT_UNION(ki=_KEYBDINPUT(wVk=0x0D, wScan=0, dwFlags=KEYEVENTF_KEYUP, time=0, dwExtraInfo=None))))

    if not events:
        return False
    arr = (_INPUT * len(events))(*events)
    sent = int(u32.SendInput(len(events), arr, ctypes.sizeof(_INPUT)))
    return sent == len(events)


def _is_blocked_input_window(win: WindowInfo) -> tuple[bool, str]:
    proc = (win.process_name or "").strip().lower()
    title = (win.title or "").strip().lower()
    if proc in _BLOCKED_TYPING_PROCESSES:
        return True, f"Refusing direct keystrokes inside blocked shell or credential process ({win.process_name})."
    for kw in ("password", "passphrase", "pin", "sign in", "credential", "administrator:", "command prompt", "powershell"):
        if kw in title:
            return True, f"Refusing direct keystrokes in sensitive window '{win.title[:48]}'."
    return False, ""


def send_active_app_shortcut(
    win_ctrl: WindowController,
    action_kind: str,
    *,
    prefer_app: str = "",
) -> tuple[bool, str, str]:
    """Execute an approved in-app shortcut (tabs, refresh, back/forward, undo, copy selection) on an external window."""
    spec = _SHORTCUT_SPECS.get((action_kind or "").strip().lower())
    if spec is None:
        return False, "That in-app shortcut isn't supported.", f"Unknown shortcut {action_kind}"
    keys, msg, tab_app_only = spec

    win = _resolve_active_external_window(win_ctrl, prefer_title=prefer_app)
    if win is None:
        return False, "No active application window was found for that command.", "No target HWND"

    blocked, reason = _is_blocked_input_window(win)
    if blocked:
        return False, reason, "Blocked sensitive process"

    if tab_app_only:
        low_p = (win.process_name or "").lower()
        low_t = (win.title or "").lower()
        if not any(b in low_p or b in low_t for b in ("chrome", "msedge", "edge", "firefox", "code", "explorer")):
            return False, f"{win.title[:36]} doesn't expose standard browser or editor tabs for that shortcut.", f"Non-tab app {win.process_name}"

    if not win_ctrl.focus_window(win, backend="uia", timeout_s=1.0):
        return False, f"Couldn't bring {win.title[:36]} to the foreground.", f"Focus failed HWND={win.hwnd}"
    import time as _time  # noqa: PLC0415

    _time.sleep(0.08)
    ok = _send_vk_chord(keys)
    if ok:
        return True, f"{msg} ({win.title[:36]})", f"shortcut={action_kind} hwnd={win.hwnd}"
    return False, f"Windows did not deliver that shortcut to {win.title[:36]}.", f"SendInput failed hwnd={win.hwnd}"


def type_into_active_window(
    win_ctrl: WindowController,
    text: str,
    *,
    prefer_app: str = "",
    press_enter: bool = False,
) -> tuple[bool, str, str]:
    """Safely type plain text into the active external app, rejecting shells and password fields."""
    payload = str(text or "").strip()
    if not payload:
        return False, "No text was provided to type.", "Empty text"

    win = _resolve_active_external_window(win_ctrl, prefer_title=prefer_app)
    if win is None:
        return False, "No active external application window is open to type into.", "No target HWND"

    blocked, reason = _is_blocked_input_window(win)
    if blocked:
        return False, reason, "Blocked sensitive process"

    if not win_ctrl.focus_window(win, backend="uia", timeout_s=1.0):
        return False, f"Couldn't focus {win.title[:36]} before typing.", f"Focus failed HWND={win.hwnd}"

    import time as _time  # noqa: PLC0415

    # Prefer UIA set_text_control (targeted field + post-entry UIA read-back verification) before raw SendInput fallback
    uia_res = ui_inspector.set_text_control(win.hwnd, payload, replace_existing=False, timeout_s=3.5)
    if uia_res.ok and uia_res.verified:
        return True, f"Typed and verified text in {win.title[:36]}.", f"uia_verified '{payload[:40]}' hwnd={win.hwnd}"
    if uia_res.ambiguous_options:
        return False, uia_res.message, f"ambiguous_fields hwnd={win.hwnd}"

    _time.sleep(0.08)
    ok = _send_unicode_text(payload, press_enter=press_enter)
    if ok:
        _time.sleep(0.08)
        snap_after = ui_inspector.inspect_window(win.hwnd, process_name=win.process_name, title=win.title, timeout_s=1.0)
        matched_readback = any(payload[:24].lower() in (c.value_preview or "").lower() for c in (snap_after.all_controls or snap_after.controls))
        preview = payload[:48] + ("..." if len(payload) > 48 else "")
        if matched_readback:
            return True, f"Typed and verified text in {win.title[:36]}.", f"text='{preview}' verified hwnd={win.hwnd}"
        return True, f"Sent text input to {win.title[:36]} (custom UI did not expose text read-back).", f"text='{preview}' unverified_readback hwnd={win.hwnd}"
    return False, f"Windows did not accept text input in {win.title[:36]}.", f"SendInput failed hwnd={win.hwnd}"


def open_settings_subpage(page_key: str, win_ctrl: WindowController) -> tuple[bool, str, str]:
    """Open an allowlisted Windows 11 Settings subpage via its static ms-settings URI."""
    import time as _time  # noqa: PLC0415

    spec = _SETTINGS_URIS.get((page_key or "").strip().lower())
    if spec is None:
        return False, "That Windows Settings page isn't in the approved list.", f"Unknown settings key {page_key}"
    uri, label = spec
    if not uri.startswith("ms-settings:"):
        return False, "Invalid settings URI.", "URI validation failed"

    os.startfile(uri)  # noqa: S606 - strictly allowlisted ms-settings: URI
    for _ in range(18):
        _time.sleep(0.12)
        win = win_ctrl.resolve_target_window(title_query="Settings")
        if win is None:
            win = win_ctrl.resolve_target_window(title_query="systemsettings.exe")
        if win is not None:
            return True, f"Opened Windows {label}.", f"uri={uri} hwnd={win.hwnd}"
    return True, f"Requested Windows {label}.", f"uri={uri} hwnd=pending"


def handle_chrome_profile_request(
    win_ctrl: WindowController,
    sessions: SessionRegistry,
    instruction: str,
    *,
    preferred_hwnd: int = 0,
) -> tuple[bool, str, bool, List[Dict[str, str]], str]:
    """Inspect Chrome Profile Picker or Profile toolbar button via UIA and select or prompt for a profile."""
    import time as _time  # noqa: PLC0415

    low_inst = re.sub(r"\s+", " ", (instruction or "").strip().lower())
    target_win = win_ctrl.resolve_target_window(hwnd=preferred_hwnd) if preferred_hwnd else None
    if target_win is None or "chrome.exe" not in target_win.process_name.lower():
        wins = [w for w in win_ctrl.enumerate_windows(exclude_own=True) if "chrome.exe" in w.process_name.lower()]
        target_win = next((w for w in wins if "profile" in w.title.lower() or "who's using" in w.title.lower()), wins[0] if wins else None)
    if target_win is None:
        return False, "No active Google Chrome window was found to select a profile.", False, [], "No Chrome HWND"

    win_ctrl.focus_window(target_win, backend="uia", timeout_s=1.0)
    snap = ui_inspector.inspect_window(target_win.hwnd, process_name="chrome.exe", title=target_win.title, timeout_s=2.0, max_controls=120)
    controls = snap.all_controls or snap.controls

    ignore_chrome_ui = {
        "minimize", "maximize", "restore", "close", "new tab", "back", "forward",
        "reload", "chrome", "tab search", "view site information", "bookmark this tab",
        "address and search bar", "search tabs", "side panel", "extensions",
    }

    def _collect_profile_candidates(ctrl_nodes: Sequence[ui_inspector.UiControlNode]) -> List[ui_inspector.UiControlNode]:
        cands: List[ui_inspector.UiControlNode] = []
        seen_names: set[str] = set()
        for c in ctrl_nodes:
            if not c.is_enabled or c.control_type not in {"Button", "MenuItem", "ListItem", "Link", "Hyperlink"}:
                continue
            nm = (c.name or "").strip()
            low_n = nm.lower()
            if not nm or low_n in ignore_chrome_ui:
                continue
            if len(nm) > 48:
                continue
            if low_n not in seen_names:
                seen_names.add(low_n)
                cands.append(c)
        return cands

    # Check if Chrome is in a browser session (toolbar present) rather than Profile Picker
    has_profile_picker_title = "who's using" in target_win.title.lower() or target_win.title.strip().lower() in {"chrome", "google chrome"}
    if not has_profile_picker_title:
        # Click Chrome's Profile/Avatar toolbar button (`view_1018`) or send Ctrl+Shift+M to expose profile choices
        inv_res = ui_inspector.invoke_control(target_win.hwnd, automation_id="view_1018", timeout_s=2.2)
        if not inv_res.ok:
            _send_vk_chord(["ctrl", "shift", "m"])
        _time.sleep(0.55)
        wins2 = [w for w in win_ctrl.enumerate_windows(exclude_own=True) if "chrome.exe" in w.process_name.lower()]
        picker_win = next((w for w in wins2 if "who's using" in w.title.lower() or "profile" in w.title.lower() or w.hwnd != target_win.hwnd), target_win)
        target_win = picker_win
        snap = ui_inspector.inspect_window(target_win.hwnd, process_name="chrome.exe", title=target_win.title, timeout_s=2.0, max_controls=120)
        controls = snap.all_controls or snap.controls

    candidates = _collect_profile_candidates(controls)
    # Extract explicit named profile if user requested one (e.g. "select Prince profile" / "use profile Work")
    m_named = re.search(
        r"\b(?:select|choose|pick|switch\s+to|use|open)\s+(?:the\s+)?(?:profile\s+)?([a-z0-9 _-]{2,28})(?:\s+profile)?$",
        low_inst,
    )
    req_prof = ""
    if m_named:
        cand_tok = re.sub(r"^(?:a|the|my|chrome|profile)\s+", "", m_named.group(1).strip()).strip()
        cand_tok = re.sub(r"\s+profile$", "", cand_tok).strip()
        if cand_tok and cand_tok not in {"a", "profile", "chrome", "one", "another"}:
            req_prof = cand_tok

    if req_prof:
        match_c = next(
            (c for c in candidates if req_prof in c.name.lower() or c.name.lower() in req_prof),
            None,
        )
        if match_c is not None:
            res = ui_inspector.invoke_control(
                target_win.hwnd,
                automation_id=match_c.automation_id,
                name=match_c.name,
                timeout_s=2.4,
            )
            if res.ok:
                chosen_win = target_win
                # Wait briefly for Chrome Profile Picker to open/activate the selected profile window
                dl_prof = _time.monotonic() + 1.8
                while _time.monotonic() < dl_prof:
                    _time.sleep(0.20)
                    wins_after = [w for w in win_ctrl.enumerate_windows(exclude_own=True) if "chrome.exe" in w.process_name.lower()]
                    non_picker = [
                        w
                        for w in wins_after
                        if "who's using" not in w.title.lower() and w.title.strip().lower() not in {"chrome", "google chrome"}
                    ]
                    diff_new = [w for w in non_picker if w.hwnd != target_win.hwnd]
                    if diff_new:
                        chosen_win = diff_new[0]
                        break
                    if non_picker and target_win.hwnd != non_picker[0].hwnd:
                        chosen_win = non_picker[0]
                        break
                    if "who's using" not in target_win.title.lower() and non_picker:
                        chosen_win = non_picker[0]
                        break
                win_ctrl.focus_window(chosen_win, backend="win32", timeout_s=0.9)
                fresh = ui_inspector.inspect_window(chosen_win.hwnd, process_name="chrome.exe", timeout_s=1.2)
                sessions.bind_window(
                    "chrome",
                    hwnd=chosen_win.hwnd,
                    pid=chosen_win.pid,
                    window_title=fresh.title if fresh.ok else chosen_win.title,
                    is_foreground=True,
                    snap=fresh if fresh.ok else None,
                )
                return True, f"Selected Chrome profile '{match_c.name}'.", False, [], f"profile='{match_c.name}' hwnd={chosen_win.hwnd}"
            return False, f"Found Chrome profile control '{match_c.name}', but clicking it failed: {res.message}", False, [], res.detail or res.message

    if candidates:
        opts = [{"name": c.name, "aid": c.automation_id, "hwnd": str(target_win.hwnd)} for c in candidates[:8]]
        names_list = ", ".join(c.name for c in candidates[:6])
        return (
            True,
            f"Chrome is open. Visible profile or toolbar options: {names_list}. Tell me which option to click (for example, 'click Guest' or say the profile name).",
            True,
            opts,
            f"profile_options hwnd={target_win.hwnd} count={len(opts)}",
        )

    return (
        False,
        "Chrome is open, but Chromium did not expose clickable profile cards to Windows UI Automation in this window.",
        False,
        [],
        f"no_profile_controls hwnd={target_win.hwnd} title={target_win.title}",
    )

