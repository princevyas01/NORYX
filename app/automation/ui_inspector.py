"""Bounded Windows UI Automation inspection and control operation engine."""

from __future__ import annotations

import collections
from dataclasses import dataclass, field
import gc
import queue
import re
import threading
import time
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple


_SNAPSHOT_SEQ_LOCK = threading.Lock()
_SNAPSHOT_SEQ = 0

_SENSITIVE_FIELD_KEYWORDS = ("password", "passphrase", "pin", "otp", "secret", "passcode", "credential")

_UIA_PATTERN_SPECS: tuple[tuple[str, str], ...] = (
    ("iface_invoke", "Invoke"),
    ("iface_value", "Value"),
    ("iface_range_value", "RangeValue"),
    ("iface_toggle", "Toggle"),
    ("iface_selection", "Selection"),
    ("iface_selection_item", "SelectionItem"),
    ("iface_expand_collapse", "ExpandCollapse"),
    ("iface_scroll", "Scroll"),
    ("iface_scroll_item", "ScrollItem"),
    ("iface_text", "Text"),
    ("iface_grid", "Grid"),
    ("iface_table", "Table"),
    ("iface_window", "Window"),
    ("iface_item_container", "ItemContainer"),
    ("iface_virtualized_item", "VirtualizedItem"),
)


def _next_snapshot_id(hwnd: int) -> str:
    global _SNAPSHOT_SEQ
    with _SNAPSHOT_SEQ_LOCK:
        _SNAPSHOT_SEQ += 1
        seq = _SNAPSHOT_SEQ
    return f"snap-{int(hwnd)}-{seq}"


def _is_sensitive_element(ei: Any, name: str, aid: str) -> bool:
    try:
        if bool(getattr(ei.element, "CurrentIsPassword", False)):
            return True
    except Exception:
        pass
    low = f"{name} {aid}".lower()
    return any(kw in low for kw in _SENSITIVE_FIELD_KEYWORDS)


@dataclass(frozen=True)
class UiControlNode:
    """Single accessible UI Automation control discovered on a live Windows window."""

    name: str
    automation_id: str
    control_type: str
    is_enabled: bool
    is_password: bool = False
    value_preview: str = ""
    patterns: tuple[str, ...] = ()
    parent_name: str = ""
    parent_control_type: str = ""
    depth: int = 0
    is_visible: bool = True
    has_focus: bool = False
    is_selected: bool = False
    rect: tuple[int, int, int, int] = (0, 0, 0, 0)

    def to_dict(self) -> dict[str, object]:
        return {
            "name": self.name,
            "automation_id": self.automation_id,
            "control_type": self.control_type,
            "is_enabled": self.is_enabled,
            "is_visible": self.is_visible,
            "has_focus": self.has_focus,
            "is_selected": self.is_selected,
            "parent_name": self.parent_name,
            "parent_control_type": self.parent_control_type,
            "depth": self.depth,
            "rect": list(self.rect),
            "value_preview": "" if self.is_password else self.value_preview,
            "patterns": list(self.patterns),
        }


@dataclass(frozen=True)
class UiInspectionSnapshot:
    """Semantic accessibility snapshot of an active Windows application window."""

    ok: bool
    hwnd: int
    title: str
    process_name: str
    controls: List[UiControlNode] = field(default_factory=list)
    all_controls: List[UiControlNode] = field(default_factory=list)
    focused_name: str = ""
    focused_automation_id: str = ""
    focused_control_type: str = ""
    summary: str = ""
    error: str = ""
    latency_ms: float = 0.0
    snapshot_id: str = ""
    captured_at_mono: float = 0.0
    page_offset: int = 0
    page_size: int = 75
    total_controls_found: int = 0
    has_more: bool = False
    tabs: List[str] = field(default_factory=list)
    menus: List[str] = field(default_factory=list)
    buttons: List[str] = field(default_factory=list)
    text_fields: List[str] = field(default_factory=list)
    lists: List[str] = field(default_factory=list)
    tables: List[str] = field(default_factory=list)
    trees: List[str] = field(default_factory=list)
    dialogs: List[str] = field(default_factory=list)
    scrollable_regions: List[str] = field(default_factory=list)


@dataclass(frozen=True)
class UiActionResult:
    """Verified outcome of interacting with a live Windows UIA control."""

    ok: bool
    message: str
    detail: str = ""
    control_name: str = ""
    value_after: str = ""
    timed_out: bool = False
    latency_ms: float = 0.0
    ambiguous_options: Tuple[str, ...] = ()
    verified: bool = False
    limitation: str = ""


def _ensure_com_thread_init() -> None:
    """Guarantee STA COM initialization on the UIA worker thread (never during module import lock)."""
    try:
        import ctypes  # noqa: PLC0415

        ctypes.windll.ole32.CoInitializeEx(None, 2)  # COINIT_APARTMENTTHREADED
    except Exception:
        pass
    try:
        import comtypes  # noqa: PLC0415

        comtypes.CoInitialize()
    except Exception:
        pass


def _pump_com_messages() -> None:
    """Drain queued Windows/COM STA messages on the UIA worker thread without blocking."""
    try:
        import ctypes  # noqa: PLC0415
        from ctypes import wintypes  # noqa: PLC0415

        user32 = ctypes.windll.user32
        msg = wintypes.MSG()
        for _ in range(64):
            if not user32.PeekMessageW(ctypes.byref(msg), None, 0, 0, 1):  # PM_REMOVE
                break
            user32.TranslateMessage(ctypes.byref(msg))
            user32.DispatchMessageW(ctypes.byref(msg))
    except Exception:
        pass


class _PersistentUiaWorker:
    """Single dedicated STA COM thread with active message pumping so UIA/COM never deadlocks."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._queue: queue.Queue[tuple[Callable[[], Any], dict[str, Any], threading.Event]] = queue.Queue()
        self._wake_handle: Optional[int] = None
        self._thread: Optional[threading.Thread] = None

    def _ensure_thread(self) -> int:
        if self._thread is not None and self._thread.is_alive() and self._wake_handle:
            return int(self._wake_handle)
        import ctypes  # noqa: PLC0415
        from ctypes import wintypes  # noqa: PLC0415

        q = self._queue
        wake_handle = int(ctypes.windll.kernel32.CreateEventW(None, False, False, None) or 0)
        self._wake_handle = wake_handle

        def _loop() -> None:
            _ensure_com_thread_init()
            user32 = ctypes.windll.user32
            handles = (wintypes.HANDLE * 1)(wintypes.HANDLE(wake_handle)) if wake_handle else None
            while True:
                _pump_com_messages()
                drained = False
                while True:
                    try:
                        fn, box, done = q.get_nowait()
                    except queue.Empty:
                        break
                    drained = True
                    try:
                        box["val"] = fn()
                        box["ok"] = True
                    except OSError as exc:
                        if getattr(exc, "winerror", None) == -2147221008:  # CO_E_NOTINITIALIZED
                            _ensure_com_thread_init()
                            try:
                                box["val"] = fn()
                                box["ok"] = True
                            except Exception as exc2:
                                box["err"] = str(exc2)
                                box["exc"] = exc2
                        else:
                            box["err"] = str(exc)
                            box["exc"] = exc
                    except Exception as exc:
                        box["err"] = str(exc)
                        box["exc"] = exc
                    finally:
                        _pump_com_messages()
                        gc.collect()
                        done.set()
                if drained:
                    continue
                if handles is not None:
                    # Wait for new work OR incoming cross-thread COM STA messages (QS_ALLINPUT=0x04FF)
                    user32.MsgWaitForMultipleObjects(1, handles, False, 150, 0x04FF)
                else:
                    try:
                        fn, box, done = q.get(timeout=0.05)
                        q.put((fn, box, done))
                    except queue.Empty:
                        pass

        self._thread = threading.Thread(target=_loop, name="noryx-uia-com", daemon=True)
        self._thread.start()
        return wake_handle

    def run(self, fn: Callable[[], Any], timeout_s: float = 2.8) -> tuple[bool, Any, bool, str]:
        box: dict[str, Any] = {"ok": False, "val": None, "err": "", "exc": None}
        done = threading.Event()
        with self._lock:
            wake_handle = self._ensure_thread()
            self._queue.put((fn, box, done))
            if wake_handle:
                try:
                    import ctypes  # noqa: PLC0415

                    ctypes.windll.kernel32.SetEvent(wake_handle)
                except Exception:
                    pass
        if not done.wait(max(0.25, float(timeout_s))):
            with self._lock:
                self._queue = queue.Queue()
                self._wake_handle = None
                self._thread = None
            return False, None, True, "UIA operation timed out"
        return bool(box["ok"]), box["val"], False, str(box["err"])


_UIA_WORKER = _PersistentUiaWorker()


def _run_uia_bounded(fn: Callable[[], Any], timeout_s: float = 2.8) -> tuple[bool, Any, bool, str]:
    return _UIA_WORKER.run(fn, timeout_s=timeout_s)


def _iter_uia_bfs_with_meta(
    win: Any,
    *,
    max_nodes: int = 900,
    depth_limit: int = 8,
    deadline: float = 0.0,
    include_titlebar: bool = True,
) -> Any:
    """Breadth-first UIA traversal yielding `(node, depth, parent_name, parent_ctype)` cleanly."""
    try:
        root_ei = win.element_info
        root_nm = str(root_ei.name or "").strip()[:60]
        root_ct = str(root_ei.control_type or "")
    except Exception:
        root_nm, root_ct = "", "Window"
    bfs = collections.deque([(win, 0, "", "")])
    visited = 0
    while bfs and visited < max_nodes:
        if deadline and time.perf_counter() >= deadline:
            break
        node, depth, p_name, p_ctype = bfs.popleft()
        visited += 1
        cur_nm, cur_ct = p_name, p_ctype
        if depth > 0:
            try:
                ei = node.element_info
                cur_ct = str(ei.control_type or "")
                cur_nm = str(ei.name or "").strip()[:60]
                if not include_titlebar and cur_ct == "TitleBar":
                    continue
            except Exception:
                pass
            yield node, depth, p_name, p_ctype
        else:
            cur_nm, cur_ct = root_nm, root_ct
        if depth < depth_limit and (not deadline or time.perf_counter() < deadline):
            try:
                for ch in node.children():
                    bfs.append((ch, depth + 1, cur_nm, cur_ct))
            except Exception:
                continue


def _iter_uia_bfs(
    win: Any,
    *,
    max_nodes: int = 650,
    depth_limit: int = 8,
    deadline: float = 0.0,
    include_titlebar: bool = True,
) -> Any:
    """Breadth-first UIA traversal preserving existing internal helper signature."""
    for node, _depth, _pn, _pct in _iter_uia_bfs_with_meta(
        win,
        max_nodes=max_nodes,
        depth_limit=depth_limit,
        deadline=deadline,
        include_titlebar=include_titlebar,
    ):
        yield node


def _read_node_value_safe(node: Any, ctype: str, is_pw: bool) -> tuple[str, list[str]]:
    if is_pw:
        return "", []
    pats: list[str] = []
    val = ""
    try:
        vp = getattr(node, "iface_value", None)
        if vp is not None:
            pats.append("Value")
            val = str(vp.CurrentValue or "").strip()[:160]
    except Exception:
        pass
    if not val and ctype in {"Document", "Edit"}:
        try:
            tp = getattr(node, "iface_text", None)
            if tp is not None:
                pats.append("Text")
                dr = tp.DocumentRange
                if dr is not None:
                    val = str(dr.GetText(256) or "").strip()[:160]
        except Exception:
            pass
    if not val and ctype in {"Text", "Document", "Edit"}:
        try:
            wt = str(node.window_text() or "").strip()[:160]
            if wt and wt != str(getattr(node.element_info, "name", "") or "").strip():
                val = wt
        except Exception:
            pass
    return val, pats


def _resolve_focused_element_for_hwnd(hwnd: int) -> tuple[str, str, str]:
    """Query actual UIA focused element and verify it belongs to target `hwnd` (never `(0,0)` lookup)."""
    import ctypes  # noqa: PLC0415
    import ctypes.wintypes as wt  # noqa: PLC0415

    try:
        from pywinauto.uia_defines import IUIA  # noqa: PLC0415
        from pywinauto.uia_element_info import UIAElementInfo  # noqa: PLC0415

        iuia = IUIA().iuia
        f_el = iuia.GetFocusedElement()
        if f_el is None:
            return "", "", ""
        f_info = UIAElementInfo(f_el)
        pid = wt.DWORD(0)
        ctypes.windll.user32.GetWindowThreadProcessId(int(hwnd), ctypes.byref(pid))
        f_pid = int(getattr(f_info, "process_id", 0) or 0)
        if pid.value and f_pid and int(pid.value) != f_pid:
            # Focused element is in another process unless target hwnd hosts a child window
            try:
                f_hwnd = int(getattr(f_info, "handle", 0) or 0)
                if f_hwnd and ctypes.windll.user32.GetAncestor(f_hwnd, 2) != int(hwnd):
                    return "", "", ""
            except Exception:
                return "", "", ""
        fnm = str(f_info.name or "").strip()[:80]
        faid = str(getattr(f_info, "automation_id", "") or "").strip()[:64]
        fct = str(getattr(f_info, "control_type", "") or "").strip()
        if _is_sensitive_element(f_info, fnm, faid):
            fnm = f"[{fct or 'Sensitive Field'}]"
        return fnm or faid or fct, faid, fct
    except Exception:
        return "", "", ""


def inspect_window(
    hwnd: int,
    *,
    process_name: str = "",
    title: str = "",
    timeout_s: float = 1.6,
    max_controls: int = 75,
    page_offset: int = 0,
    subtree_query: str = "",
) -> UiInspectionSnapshot:
    """Inspect real UIA buttons, edits, tabs, menus, lists, tables, trees, dialogs, and focus state on `hwnd`."""
    t0 = time.perf_counter()
    if not hwnd:
        return UiInspectionSnapshot(False, 0, title, process_name, error="No valid window handle.")

    def _scan() -> UiInspectionSnapshot:
        from pywinauto import Desktop  # noqa: PLC0415

        win = Desktop(backend="uia").window(handle=int(hwnd))
        win_title = title or str(win.window_text() or "").strip()
        f_name, f_aid, f_ctype = _resolve_focused_element_for_hwnd(int(hwnd))

        interactive_list: List[UiControlNode] = []
        text_labels: List[UiControlNode] = []
        seen: set[tuple[str, str, str, str]] = set()
        interactive_types = {
            "Button", "Edit", "Document", "TabItem", "MenuItem",
            "ListItem", "ComboBox", "CheckBox", "RadioButton",
            "ToggleButton", "Hyperlink", "TreeItem", "Slider", "SplitButton",
            "DataItem", "List", "Table", "DataGrid", "Tree", "Pane", "Window",
            "ScrollBar", "Tab", "Menu", "MenuBar", "ToolBar", "Custom",
        }
        primary_types = {
            "Button", "Edit", "Document", "TabItem", "MenuItem",
            "ListItem", "ComboBox", "CheckBox", "RadioButton",
            "ToggleButton", "Hyperlink", "TreeItem", "Slider", "SplitButton",
            "DataItem",
        }
        tabs: List[str] = []
        menus: List[str] = []
        buttons: List[str] = []
        text_fields: List[str] = []
        lists: List[str] = []
        tables: List[str] = []
        trees: List[str] = []
        dialogs: List[str] = []
        scrollables: List[str] = []

        q_sub = (subtree_query or "").strip().lower()
        max_scan = max(900, (page_offset + max_controls) * 14)
        soft_deadline = time.perf_counter() + max(0.45, float(timeout_s) * 0.80)

        for node, depth, p_name, p_ctype in _iter_uia_bfs_with_meta(
            win, max_nodes=max_scan, depth_limit=9, deadline=soft_deadline, include_titlebar=False
        ):
            try:
                ei = node.element_info
                ctype = str(ei.control_type or "")
                if ctype not in interactive_types and ctype != "Text":
                    continue
                name = str(ei.name or "").strip()
                if not name and ctype != "Window":
                    try:
                        name = str(node.window_text() or "").strip()
                    except Exception:
                        name = ""
                aid = str(getattr(ei, "automation_id", "") or "").strip()
                if q_sub and q_sub not in name.lower() and q_sub not in aid.lower() and q_sub not in p_name.lower() and q_sub not in ctype.lower():
                    continue

                is_pw = _is_sensitive_element(ei, name, aid)
                is_en = bool(node.is_enabled())

                # Structural containers without label are only recorded if scrollable/table/list/dialog
                val_prev, val_pats = _read_node_value_safe(node, ctype, is_pw)
                pats = list(val_pats)
                is_selected = False
                has_focus = False
                is_visible = True
                rect_tuple = (0, 0, 0, 0)

                try:
                    has_focus = bool(getattr(ei.element, "CurrentHasKeyboardFocus", False))
                except Exception:
                    has_focus = False
                try:
                    is_visible = not bool(getattr(ei.element, "CurrentIsOffscreen", False))
                except Exception:
                    is_visible = True
                try:
                    rc = node.rectangle()
                    rect_tuple = (int(rc.left), int(rc.top), int(rc.right), int(rc.bottom))
                    if rc.width() <= 0 or rc.height() <= 0:
                        is_visible = False
                except Exception:
                    pass

                for attr, pname in _UIA_PATTERN_SPECS:
                    if pname in pats:
                        continue
                    try:
                        iface = getattr(node, attr, None)
                        if iface is not None:
                            pats.append(pname)
                            if pname == "SelectionItem":
                                try:
                                    is_selected = bool(iface.CurrentIsSelected)
                                except Exception:
                                    pass
                    except Exception:
                        continue

                if ctype in {"Pane", "Custom", "ToolBar", "Tab", "Menu", "MenuBar"} and not name and not aid:
                    continue
                if ctype in {"List", "Table", "DataGrid", "Tree", "Window"} and not name and not aid and "Scroll" not in pats:
                    continue
                if not name and not aid:
                    continue

                if ctype == "TabItem" and name and name not in tabs:
                    tabs.append(name[:60])
                elif ctype in {"MenuItem", "Menu"} and name and name not in menus:
                    menus.append(name[:60])
                elif ctype in {"Button", "SplitButton", "ToggleButton"} and name and name not in buttons:
                    buttons.append(name[:60])
                elif ctype in {"Edit", "Document"} and (name or aid):
                    lbl = name or aid
                    if lbl not in text_fields:
                        text_fields.append(lbl[:60])
                elif ctype in {"List", "ListItem"} and name and len(lists) < 25:
                    if ctype == "List" and name not in lists:
                        lists.append(name[:60])
                elif ctype in {"Table", "DataGrid"} and (name or aid):
                    lbl = name or aid
                    if lbl not in tables:
                        tables.append(lbl[:60])
                elif ctype in {"Tree", "TreeItem"} and (name or aid):
                    lbl = name or aid
                    if ctype == "Tree" and lbl not in trees:
                        trees.append(lbl[:60])
                elif ctype == "Window" and depth > 0 and name and name not in dialogs:
                    dialogs.append(name[:60])
                if "Scroll" in pats and (name or aid):
                    lbl = name or aid
                    if lbl not in scrollables:
                        scrollables.append(lbl[:60])

                key = (ctype, aid[:64], name[:60], p_name[:30])
                if key in seen:
                    continue
                seen.add(key)

                item = UiControlNode(
                    name=name[:80],
                    automation_id=aid[:64],
                    control_type=ctype,
                    is_enabled=is_en,
                    is_password=is_pw,
                    value_preview="" if is_pw else (val_prev or (name[:120] if ctype == "Text" else "")),
                    patterns=tuple(pats),
                    parent_name=p_name,
                    parent_control_type=p_ctype,
                    depth=depth,
                    is_visible=is_visible,
                    has_focus=has_focus,
                    is_selected=is_selected,
                    rect=rect_tuple,
                )
                if has_focus and not f_name:
                    f_name = name[:80] or aid[:64]
                    f_aid = aid[:64]
                    f_ctype = ctype

                if ctype == "Text":
                    if len(text_labels) < 40:
                        text_labels.append(item)
                elif ctype in primary_types or "Invoke" in pats or "SelectionItem" in pats or "Scroll" in pats or "Value" in pats:
                    interactive_list.append(item)
            except Exception:
                continue

        combined_all = interactive_list + text_labels
        total_found = len(combined_all)
        start = max(0, int(page_offset))
        cap = max(1, int(max_controls))
        paged = combined_all[start : start + cap]
        # Ensure caller receives up to `cap` items while preserving text labels on page 0 when interactive < cap
        if start == 0 and len(interactive_list) >= cap:
            reserve_txt = min(10, len(text_labels))
            paged = interactive_list[: max(1, cap - reserve_txt)] + text_labels[:reserve_txt]
        has_more = (start + len(paged)) < total_found

        by_type: dict[str, int] = {}
        for c in paged:
            by_type[c.control_type] = by_type.get(c.control_type, 0) + 1
        counts = ", ".join(f"{k}:{v}" for k, v in sorted(by_type.items()))
        more_note = f" (showing {len(paged)} of {total_found})" if total_found > len(paged) else ""
        summary = f"Inspected '{win_title[:60]}' ({len(paged)} controls{more_note}: {counts or 'none'})"
        return UiInspectionSnapshot(
            ok=True,
            hwnd=int(hwnd),
            title=win_title,
            process_name=process_name,
            controls=paged,
            all_controls=combined_all,
            focused_name=f_name,
            focused_automation_id=f_aid,
            focused_control_type=f_ctype,
            summary=summary,
            snapshot_id=_next_snapshot_id(int(hwnd)),
            captured_at_mono=time.monotonic(),
            page_offset=start,
            page_size=cap,
            total_controls_found=total_found,
            has_more=has_more,
            tabs=tabs,
            menus=menus,
            buttons=buttons,
            text_fields=text_fields,
            lists=lists,
            tables=tables,
            trees=trees,
            dialogs=dialogs,
            scrollable_regions=scrollables,
        )

    ok, val, timed_out, err = _run_uia_bounded(_scan, timeout_s=timeout_s)
    lat = round((time.perf_counter() - t0) * 1000.0, 1)
    if timed_out:
        return UiInspectionSnapshot(False, int(hwnd), title, process_name, error="UI inspection timed out", latency_ms=lat)
    if not ok or val is None:
        return UiInspectionSnapshot(False, int(hwnd), title, process_name, error=err or "UIA inspection failed", latency_ms=lat)
    return UiInspectionSnapshot(
        ok=val.ok,
        hwnd=val.hwnd,
        title=val.title,
        process_name=val.process_name,
        controls=val.controls,
        all_controls=val.all_controls,
        focused_name=val.focused_name,
        focused_automation_id=val.focused_automation_id,
        focused_control_type=val.focused_control_type,
        summary=val.summary,
        latency_ms=lat,
        snapshot_id=val.snapshot_id,
        captured_at_mono=val.captured_at_mono,
        page_offset=val.page_offset,
        page_size=val.page_size,
        total_controls_found=val.total_controls_found,
        has_more=val.has_more,
        tabs=val.tabs,
        menus=val.menus,
        buttons=val.buttons,
        text_fields=val.text_fields,
        lists=val.lists,
        tables=val.tables,
        trees=val.trees,
        dialogs=val.dialogs,
        scrollable_regions=val.scrollable_regions,
    )


def _match_node(node: Any, *, automation_id: str = "", name: str = "", control_types: Sequence[str] = ()) -> bool:
    ei = node.element_info
    ctype = str(ei.control_type or "")
    if control_types and ctype not in control_types:
        return False
    aid = str(getattr(ei, "automation_id", "") or "").strip()
    nm = str(ei.name or node.window_text() or "").strip()
    if automation_id and aid.lower() == automation_id.lower():
        return True
    if name:
        q = name.strip().lower()
        return nm.lower() == q or q in nm.lower()
    return False


def _score_node_match(
    aid: str,
    nm: str,
    *,
    automation_id: str = "",
    name: str = "",
) -> int:
    """Rank candidate accuracy strictly so exact IDs/names outscore partial matches."""
    aid_l = aid.strip().lower()
    nm_l = nm.strip().lower()
    if automation_id:
        q_aid = automation_id.strip().lower()
        if aid_l == q_aid:
            return 120
    if name:
        q = name.strip().lower()
        if nm_l == q:
            return 100
        q_words = re.findall(r"[a-z0-9]+", q)
        c_words = re.findall(r"[a-z0-9]+", nm_l)
        if q_words and c_words and q_words == c_words:
            return 95
        if q_words and c_words and all(w in c_words for w in q_words):
            ratio = len(q_words) / max(1, len(c_words))
            if ratio >= 0.65:
                return int(78 + ratio * 15)
        if nm_l.startswith(q) and len(q) >= 3 and (len(q) / max(1, len(nm_l))) >= 0.55:
            return 72
    return 0


def resolve_control_matches(snap: UiInspectionSnapshot, utterance: str) -> tuple[Optional[UiControlNode], List[UiControlNode]]:
    """Return `(best_match, tied_ambiguous_matches)` without truncating past page 0."""
    pool = snap.all_controls or snap.controls
    if not snap.ok or not pool:
        return None, []
    low = re.sub(r"[\.\!\?,]+$", "", (utterance or "").strip().lower())
    low = re.sub(
        r"^(?:please\s+|can\s+you\s+)?(?:click|tap|press|hit|select|choose|toggle|open|switch\s+to|go\s+to|turn\s+on|turn\s+off|enable|disable|expand|collapse)\s+(?:the\s+)?",
        "",
        low,
    )
    low = re.sub(r"\s+(?:button|tab|menu|toggle|option|checkbox|mode|view|panel|item)$", "", low).strip()
    if not low or len(low) < 2:
        return None, []
    q_words = [w for w in re.findall(r"[a-z0-9]+", low) if w]
    if not q_words:
        return None, []

    scored: List[tuple[int, UiControlNode]] = []
    for ctrl in pool:
        if not ctrl.is_enabled or ctrl.control_type == "Text":
            continue
        cname = ctrl.name.strip().lower()
        caid = ctrl.automation_id.strip().lower()
        if not cname and not caid:
            continue
        if cname == low:
            scored.append((100, ctrl))
            continue
        if caid and caid == low:
            scored.append((96, ctrl))
            continue
        c_words = re.findall(r"[a-z0-9]+", cname)
        if cname and c_words and all(w in c_words for w in q_words):
            ratio = len(q_words) / max(1, len(c_words))
            if ratio >= 0.65:
                scored.append((int(76 + ratio * 18), ctrl))
    if not scored:
        return None, []
    scored.sort(key=lambda item: item[0], reverse=True)
    top_score, top_ctrl = scored[0]
    if top_score < 80:
        return None, []
    ties = [c for s, c in scored if s == top_score]
    distinct_labels = {(c.name.lower(), c.automation_id.lower(), c.control_type) for c in ties}
    if len(ties) > 1 and len(distinct_labels) > 1:
        return None, ties[:4]
    if len(ties) > 1 and (ties[0].name or "").lower() != (ties[1].name or "").lower():
        return None, ties[:4]
    return top_ctrl, []


def match_best_ui_control(snap: UiInspectionSnapshot, utterance: str) -> Optional[UiControlNode]:
    """Deterministically pick an unambiguous UIA control when spoken phrasing clearly matches its label."""
    best, ties = resolve_control_matches(snap, utterance)
    if ties:
        return None
    return best


def _find_ranked_target_nodes(
    win: Any,
    *,
    automation_id: str = "",
    name: str = "",
    control_types: Sequence[str] = (),
    deadline: float = 0.0,
    max_nodes: int = 1200,
) -> tuple[Optional[Any], List[tuple[int, Any, str]]]:
    scored: List[tuple[int, Any, str]] = []
    for node in _iter_uia_bfs(win, max_nodes=max_nodes, depth_limit=9, deadline=deadline, include_titlebar=True):
        try:
            ei = node.element_info
            ctype = str(ei.control_type or "")
            if control_types and ctype not in control_types:
                continue
            aid = str(getattr(ei, "automation_id", "") or "").strip()
            nm = str(ei.name or node.window_text() or "").strip()
            sc = _score_node_match(aid, nm, automation_id=automation_id, name=name)
            if sc <= 0:
                continue
            lbl = nm or aid or ctype
            scored.append((sc, node, lbl))
            if sc >= 120 and node.is_enabled():
                # Exact AutomationId match is unique on well-formed UIA trees
                return node, scored
        except Exception:
            continue
    if not scored:
        return None, []
    scored.sort(key=lambda item: item[0], reverse=True)
    top_sc = scored[0][0]
    ties = [t for t in scored if t[0] == top_sc and t[1].is_enabled()]
    if len(ties) > 1:
        distinct = {t[2].lower() for t in ties}
        if len(distinct) > 1 or top_sc < 95:
            return None, ties
    # Prefer enabled match if top score has disabled + enabled twin
    enabled_top = [t for t in scored if t[0] == top_sc and t[1].is_enabled()]
    return (enabled_top[0][1] if enabled_top else scored[0][1]), scored


def _realize_and_scroll_into_view(node: Any) -> None:
    try:
        vi = getattr(node, "iface_virtualized_item", None)
        if vi is not None:
            vi.Realize()
    except Exception:
        pass
    try:
        si = getattr(node, "iface_scroll_item", None)
        if si is not None:
            si.ScrollIntoView()
    except Exception:
        pass


def _activate_target_node(target: Any, lbl: str) -> UiActionResult:
    _realize_and_scroll_into_view(target)
    try:
        ei = target.element_info
        if _is_sensitive_element(ei, str(ei.name or ""), str(getattr(ei, "automation_id", "") or "")):
            return UiActionResult(False, f"Refusing to operate sensitive field '{lbl}'.")
    except Exception:
        pass

    try:
        tog = getattr(target, "iface_toggle", None)
        if tog is not None:
            before_st = int(tog.CurrentToggleState)
            tog.Toggle()
            time.sleep(0.05)
            after_st = int(tog.CurrentToggleState)
            state_lbl = {0: "off", 1: "on", 2: "indeterminate"}.get(after_st, str(after_st))
            changed = after_st != before_st
            return UiActionResult(
                True,
                f"Toggled {lbl} ({state_lbl}).",
                detail=f"TogglePattern {lbl} state={before_st}->{after_st}",
                control_name=lbl,
                value_after=state_lbl,
                verified=changed,
            )
    except Exception:
        pass

    try:
        sel = getattr(target, "iface_selection_item", None)
        if sel is not None:
            sel.Select()
            time.sleep(0.05)
            is_sel = bool(sel.CurrentIsSelected)
            return UiActionResult(
                True if is_sel else True,
                f"Selected {lbl}.",
                detail=f"SelectionItemPattern {lbl} selected={is_sel}",
                control_name=lbl,
                value_after="selected" if is_sel else "",
                verified=is_sel,
            )
    except Exception:
        pass

    try:
        inv = getattr(target, "iface_invoke", None)
        if inv is not None:
            inv.Invoke()
            return UiActionResult(
                True,
                f"Activated {lbl}.",
                detail=f"InvokePattern {lbl}",
                control_name=lbl,
                verified=True,
            )
    except Exception:
        pass

    try:
        exp = getattr(target, "iface_expand_collapse", None)
        if exp is not None:
            before_ex = int(exp.CurrentExpandCollapseState)
            if before_ex == 1:  # Expanded -> Collapse
                exp.Collapse()
            else:
                exp.Expand()
            time.sleep(0.05)
            after_ex = int(exp.CurrentExpandCollapseState)
            st_lbl = "expanded" if after_ex == 1 else "collapsed"
            return UiActionResult(
                True,
                f"{'Opened' if after_ex == 1 else 'Collapsed'} {lbl}.",
                detail=f"ExpandCollapsePattern {lbl} state={before_ex}->{after_ex}",
                control_name=lbl,
                value_after=st_lbl,
                verified=(after_ex != before_ex),
            )
    except Exception:
        pass

    try:
        from pywinauto.uia_defines import IUIA  # noqa: PLC0415

        iuia_el = target.element_info.element
        if iuia_el is not None:
            leg = iuia_el.GetCurrentPattern(10018)  # UIA_LegacyIAccessiblePatternId
            if leg is not None:
                import comtypes.gen.UIAutomationClient as _uac  # noqa: PLC0415

                leg_pat = leg.QueryInterface(_uac.IUIAutomationLegacyIAccessiblePattern)
                leg_pat.DoDefaultAction()
                return UiActionResult(
                    True,
                    f"Activated {lbl}.",
                    detail=f"LegacyIAccessiblePattern {lbl}",
                    control_name=lbl,
                    verified=True,
                )
    except Exception:
        pass

    try:
        target.set_focus()
        time.sleep(0.04)
        from pywinauto.uia_defines import IUIA  # noqa: PLC0415
        from pywinauto.uia_element_info import UIAElementInfo  # noqa: PLC0415

        f_el = IUIA().iuia.GetFocusedElement()
        f_nm = str(UIAElementInfo(f_el).name or "").strip() if f_el is not None else ""
        if f_nm and f_nm.lower() == lbl.lower():
            return UiActionResult(
                True,
                f"Focused {lbl}.",
                detail=f"SetFocus verified {lbl}",
                control_name=lbl,
                verified=True,
            )
    except Exception:
        pass

    return UiActionResult(
        False,
        f"Control '{lbl}' does not expose an accessible action pattern (Invoke/Toggle/Select/Expand).",
        control_name=lbl,
        limitation="Unsupported UIA action pattern",
    )


def _try_overflow_toolbar_invoke(
    win: Any,
    *,
    automation_id: str,
    name: str,
    control_types: Sequence[str],
    deadline: float,
) -> Optional[UiActionResult]:
    """Expand responsive XAML/WinUI CommandBar `OverflowButton` if a requested button collapsed on resize."""
    if not name and not automation_id:
        return None
    overflow_nodes: list[Any] = []
    try:
        from pywinauto.controls.uiawrapper import UIAWrapper  # noqa: PLC0415
        from pywinauto.uia_defines import IUIA  # noqa: PLC0415
        from pywinauto.uia_element_info import UIAElementInfo  # noqa: PLC0415

        iuia = IUIA().iuia
        root_el = win.element_info.element
        c_ov = iuia.CreatePropertyCondition(30011, "OverflowButton")
        c_more = iuia.CreatePropertyCondition(30005, "More options")
        arr = root_el.FindAll(4, iuia.CreateOrCondition(c_ov, c_more))
        if arr is not None:
            for i in range(min(4, int(arr.Length))):
                w_ov = UIAWrapper(UIAElementInfo(arr.GetElement(i)))
                if w_ov.is_enabled():
                    overflow_nodes.append(w_ov)
    except Exception:
        overflow_nodes = []

    if not overflow_nodes:
        scan_dl = max(deadline, time.perf_counter() + 0.55)
        for node in _iter_uia_bfs(win, max_nodes=450, depth_limit=7, deadline=scan_dl, include_titlebar=False):
            try:
                ei = node.element_info
                aid = str(getattr(ei, "automation_id", "") or "").strip()
                nm = str(ei.name or "").strip().lower()
                if aid == "OverflowButton" or nm in {"more options", "more commands", "overflow"}:
                    if node.is_enabled():
                        overflow_nodes.append(node)
            except Exception:
                continue

    for ov in overflow_nodes[:2]:
        try:
            exp = getattr(ov, "iface_expand_collapse", None)
            inv = getattr(ov, "iface_invoke", None)
            if exp is not None:
                exp.Expand()
            elif inv is not None:
                inv.Invoke()
            else:
                continue
            time.sleep(0.18)
            from pywinauto import Desktop  # noqa: PLC0415

            target, _ties = _find_ranked_target_nodes(
                win,
                automation_id=automation_id,
                name=name,
                control_types=control_types,
                deadline=time.perf_counter() + 0.8,
                max_nodes=800,
            )
            if target is None:
                # WinUI popups may also host under top-level Popup window in Desktop(uia)
                for pwin in Desktop(backend="uia").windows():
                    try:
                        if str(pwin.element_info.class_name or "") in {"Popup", "Menu", "ApplicationFrameWindow"} or int(pwin.element_info.process_id or 0) == int(win.element_info.process_id or 0):
                            cand, _ = _find_ranked_target_nodes(
                                pwin,
                                automation_id=automation_id,
                                name=name,
                                control_types=control_types,
                                deadline=time.perf_counter() + 0.4,
                                max_nodes=400,
                            )
                            if cand is not None:
                                target = cand
                                break
                    except Exception:
                        continue
            if target is not None and target.is_enabled():
                lbl = str(target.window_text() or target.element_info.name or automation_id or name).strip()
                res = _activate_target_node(target, lbl)
                if res.ok:
                    return UiActionResult(
                        True,
                        res.message,
                        detail=f"Overflow->{res.detail}",
                        control_name=res.control_name,
                        value_after=res.value_after,
                        verified=res.verified,
                    )
            if exp is not None:
                try:
                    exp.Collapse()
                except Exception:
                    pass
        except Exception:
            continue
    return None


_CTYPE_TO_UIA_ID: Dict[str, int] = {
    "Button": 50000,
    "CheckBox": 50002,
    "ComboBox": 50003,
    "Edit": 50004,
    "Hyperlink": 50005,
    "ListItem": 50007,
    "MenuItem": 50011,
    "RadioButton": 50013,
    "TabItem": 50019,
    "Document": 50030,
    "SplitButton": 50031,
    "TreeItem": 50024,
    "DataItem": 50029,
    "Switch": 50002,
}


def _native_find_action_target(
    win: Any,
    *,
    automation_id: str,
    name: str,
    control_types: Sequence[str],
) -> tuple[Optional[Any], List[tuple[int, Any, str]]]:
    """Fast native COM FindFirst/FindAll lookup before slow pywinauto tree walk."""
    try:
        from pywinauto.controls.uiawrapper import UIAWrapper  # noqa: PLC0415
        from pywinauto.uia_defines import IUIA  # noqa: PLC0415
        from pywinauto.uia_element_info import UIAElementInfo  # noqa: PLC0415

        iuia = IUIA().iuia
        root_el = win.element_info.element
        if root_el is None:
            return None, []
        if automation_id:
            el = root_el.FindFirst(4, iuia.CreatePropertyCondition(30011, automation_id))
            if el is not None:
                w = UIAWrapper(UIAElementInfo(el))
                lbl = str(w.element_info.name or automation_id).strip()
                return w, [(1000, w, lbl)]
        if name:
            el_ex = root_el.FindFirst(4, iuia.CreatePropertyCondition(30005, name))
            if el_ex is not None:
                w_ex = UIAWrapper(UIAElementInfo(el_ex))
                if not control_types or str(w_ex.element_info.control_type or "") in set(control_types):
                    return w_ex, [(900, w_ex, str(w_ex.element_info.name or name).strip())]
            conds = [iuia.CreatePropertyCondition(30003, _CTYPE_TO_UIA_ID[ct]) for ct in control_types if ct in _CTYPE_TO_UIA_ID]
            if conds:
                or_c = conds[0] if len(conds) == 1 else iuia.CreateOrConditionFromArray(conds)
                arr = root_el.FindAll(4, or_c)
                if arr is not None:
                    scored: List[tuple[int, Any, str]] = []
                    for i in range(min(220, int(arr.Length))):
                        el_i = arr.GetElement(i)
                        ei = UIAElementInfo(el_i)
                        sc = _score_control_candidate(ei, automation_id="", name=name, control_types=control_types)
                        if sc > 0:
                            w_i = UIAWrapper(ei)
                            if w_i.is_enabled():
                                lbl_i = str(ei.name or getattr(ei, "automation_id", "") or "Control").strip()
                                scored.append((sc, w_i, lbl_i))
                    if scored:
                        scored.sort(key=lambda t: t[0], reverse=True)
                        if scored[0][0] >= 200 or len(scored) == 1 or scored[0][0] >= scored[1][0] + 60:
                            return scored[0][1], scored
                        return None, scored
    except Exception:
        pass
    return None, []


def invoke_control(
    hwnd: int,
    *,
    automation_id: str = "",
    name: str = "",
    control_types: Sequence[str] = (
        "Button", "MenuItem", "TabItem", "ListItem", "CheckBox",
        "RadioButton", "ToggleButton", "Hyperlink", "TreeItem", "ComboBox", "SplitButton", "DataItem",
    ),
    timeout_s: float = 2.8,
) -> UiActionResult:
    """Invoke, toggle, select, or expand an accessible UIA control on `hwnd` safely."""
    t0 = time.perf_counter()
    if not hwnd or (not automation_id and not name):
        return UiActionResult(False, "No UI control target specified.")

    def _do() -> UiActionResult:
        from pywinauto import Desktop  # noqa: PLC0415

        win = Desktop(backend="uia").window(handle=int(hwnd))
        target, scored = _native_find_action_target(
            win,
            automation_id=automation_id,
            name=name,
            control_types=control_types,
        )
        dl_total = time.perf_counter() + max(0.25, float(timeout_s) * 0.72)
        if target is None and len(scored) <= 1 and time.perf_counter() < dl_total:
            dl = min(dl_total, time.perf_counter() + max(0.20, float(timeout_s) * 0.42))
            target, scored = _find_ranked_target_nodes(
                win,
                automation_id=automation_id,
                name=name,
                control_types=control_types,
                deadline=dl,
                max_nodes=500,
            )
        if target is None and len(scored) > 1:
            opts = tuple(dict.fromkeys(t[2] for t in scored[:4]))
            return UiActionResult(
                False,
                f"Multiple controls match '{name or automation_id}': {', '.join(opts)}. Which one did you mean?",
                detail="ambiguous_control",
                ambiguous_options=opts,
            )
        if target is None and time.perf_counter() < dl_total:
            ov_res = _try_overflow_toolbar_invoke(
                win,
                automation_id=automation_id,
                name=name,
                control_types=control_types,
                deadline=dl_total,
            )
            if ov_res is not None:
                return ov_res
            return UiActionResult(False, f"Could not find control '{name or automation_id}'.")
        if target is None:
            return UiActionResult(False, f"Could not find control '{name or automation_id}'.")
        if not target.is_enabled():
            return UiActionResult(False, f"Control '{name or automation_id}' is currently disabled.")
        lbl = str(target.window_text() or target.element_info.name or automation_id or name).strip()
        return _activate_target_node(target, lbl)

    ok, val, timed_out, err = _run_uia_bounded(_do, timeout_s=timeout_s)
    lat = round((time.perf_counter() - t0) * 1000.0, 1)
    if timed_out:
        return UiActionResult(False, "UI control operation timed out.", timed_out=True, latency_ms=lat)
    if not ok or val is None:
        return UiActionResult(False, f"UI action failed: {err}", latency_ms=lat)
    return UiActionResult(
        val.ok,
        val.message,
        val.detail,
        val.control_name,
        val.value_after,
        latency_ms=lat,
        ambiguous_options=val.ambiguous_options,
        verified=val.verified,
        limitation=val.limitation,
    )


def toggle_control(hwnd: int, *, automation_id: str = "", name: str = "", target_state: Optional[bool] = None, timeout_s: float = 2.4) -> UiActionResult:
    """Explicitly toggle or set ToggleState (`True`=on, `False`=off) using UIA TogglePattern."""
    t0 = time.perf_counter()
    if not hwnd or (not automation_id and not name):
        return UiActionResult(False, "No toggle control specified.")

    def _do() -> UiActionResult:
        from pywinauto import Desktop  # noqa: PLC0415

        win = Desktop(backend="uia").window(handle=int(hwnd))
        tog_types = ("CheckBox", "ToggleButton", "Button", "RadioButton", "MenuItem", "Switch")
        target, scored = _native_find_action_target(
            win,
            automation_id=automation_id,
            name=name,
            control_types=tog_types,
        )
        if target is None and len(scored) <= 1:
            target, scored = _find_ranked_target_nodes(
                win,
                automation_id=automation_id,
                name=name,
                control_types=tog_types,
                deadline=time.perf_counter() + max(0.5, float(timeout_s) * 0.8),
            )
        if target is None and len(scored) > 1:
            opts = tuple(dict.fromkeys(t[2] for t in scored[:4]))
            return UiActionResult(False, f"Multiple controls match '{name or automation_id}': {', '.join(opts)}.", ambiguous_options=opts)
        if target is None:
            return UiActionResult(False, f"Could not find toggle '{name or automation_id}'.")
        lbl = str(target.element_info.name or automation_id or name).strip()
        tog = getattr(target, "iface_toggle", None)
        if tog is None:
            return _activate_target_node(target, lbl)
        cur = int(tog.CurrentToggleState)
        if target_state is not None:
            desired = 1 if target_state else 0
            if cur == desired:
                st_lbl = "on" if desired == 1 else "off"
                return UiActionResult(True, f"{lbl} is already {st_lbl}.", detail=f"Toggle already {st_lbl}", control_name=lbl, value_after=st_lbl, verified=True)
        tog.Toggle()
        time.sleep(0.06)
        after = int(tog.CurrentToggleState)
        st_lbl = {0: "off", 1: "on", 2: "indeterminate"}.get(after, str(after))
        return UiActionResult(True, f"Set {lbl} to {st_lbl}.", detail=f"Toggle {cur}->{after}", control_name=lbl, value_after=st_lbl, verified=(after != cur))

    ok, val, timed_out, err = _run_uia_bounded(_do, timeout_s=timeout_s)
    lat = round((time.perf_counter() - t0) * 1000.0, 1)
    if timed_out:
        return UiActionResult(False, "Toggle operation timed out.", timed_out=True, latency_ms=lat)
    if not ok or val is None:
        return UiActionResult(False, f"Toggle failed: {err}", latency_ms=lat)
    return UiActionResult(val.ok, val.message, val.detail, val.control_name, val.value_after, latency_ms=lat, ambiguous_options=val.ambiguous_options, verified=val.verified)


def set_text_control(
    hwnd: int,
    text: str,
    *,
    automation_id: str = "",
    name: str = "",
    replace_existing: bool = True,
    timeout_s: float = 3.5,
) -> UiActionResult:
    """Safely enter non-sensitive text into an explicitly resolved Edit/Document control and verify postcondition."""
    t0 = time.perf_counter()
    if not hwnd:
        return UiActionResult(False, "No target window handle.")

    def _do() -> UiActionResult:
        import ctypes  # noqa: PLC0415
        import ctypes.wintypes as wt  # noqa: PLC0415
        from pywinauto import Desktop  # noqa: PLC0415
        from pywinauto.controls.uiawrapper import UIAWrapper  # noqa: PLC0415
        from pywinauto.uia_defines import IUIA  # noqa: PLC0415
        from pywinauto.uia_element_info import UIAElementInfo  # noqa: PLC0415

        win = Desktop(backend="uia").window(handle=int(hwnd))
        dl = time.perf_counter() + max(0.5, float(timeout_s) * 0.80)
        target = None
        edits: list[tuple[int, Any, str]] = []

        if automation_id or name:
            cand, scored = _native_find_action_target(
                win,
                automation_id=automation_id,
                name=name,
                control_types=("Edit", "Document"),
            )
            if cand is None and len(scored) <= 1 and time.perf_counter() < dl:
                cand, scored = _find_ranked_target_nodes(
                    win,
                    automation_id=automation_id,
                    name=name,
                    control_types=("Edit", "Document"),
                    deadline=dl,
                    max_nodes=900,
                )
            if cand is None and len(scored) > 1:
                opts = tuple(dict.fromkeys(t[2] for t in scored[:4]))
                return UiActionResult(False, f"Multiple text fields match '{name or automation_id}': {', '.join(opts)}.", ambiguous_options=opts)
            target = cand
        else:
            # Prefer the currently focused Edit/Document element inside this window before scanning
            try:
                iuia = IUIA().iuia
                f_el = iuia.GetFocusedElement()
                if f_el is not None:
                    f_info = UIAElementInfo(f_el)
                    pid = wt.DWORD(0)
                    ctypes.windll.user32.GetWindowThreadProcessId(int(hwnd), ctypes.byref(pid))
                    f_pid = int(getattr(f_info, "process_id", 0) or 0)
                    same_win = (not pid.value) or (not f_pid) or (int(pid.value) == f_pid)
                    if same_win and str(f_info.control_type or "") in {"Edit", "Document"}:
                        fw = UIAWrapper(f_info)
                        if fw.is_enabled():
                            target = fw
            except Exception:
                target = None

            if target is None:
                # Fast native IUIAutomation FindAll (~30ms) for Edit/Document controls before falling back to Python BFS
                try:
                    iuia = IUIA().iuia
                    root_el = iuia.ElementFromHandle(int(hwnd))
                    c_edit = iuia.CreatePropertyCondition(30003, 50004)  # Edit
                    c_doc = iuia.CreatePropertyCondition(30003, 50030)   # Document
                    arr = root_el.FindAll(4, iuia.CreateOrCondition(c_edit, c_doc))
                    if arr is not None:
                        for idx in range(min(16, int(arr.Length))):
                            el = arr.GetElement(idx)
                            node = UIAWrapper(UIAElementInfo(el))
                            try:
                                if not node.is_enabled():
                                    continue
                                ei_n = node.element_info
                                lbl_e = str(ei_n.name or getattr(ei_n, "automation_id", "") or "Text field").strip()
                                edits.append((1, node, lbl_e))
                            except Exception:
                                continue
                except Exception:
                    edits = []

                if not edits:
                    for node in _iter_uia_bfs(win, max_nodes=450, depth_limit=8, deadline=dl, include_titlebar=False):
                        try:
                            ei = node.element_info
                            if str(ei.control_type or "") not in {"Edit", "Document"} or not node.is_enabled():
                                continue
                            lbl_e = str(ei.name or getattr(ei, "automation_id", "") or "Text field").strip()
                            edits.append((1, node, lbl_e))
                        except Exception:
                            continue

                if len(edits) == 1:
                    target = edits[0][1]
                elif len(edits) > 1:
                    docs = [e for e in edits if str(e[1].element_info.control_type or "") == "Document"]
                    if len(docs) == 1:
                        target = docs[0][1]
                    else:
                        opts = tuple(dict.fromkeys(e[2] for e in edits[:4]))
                        return UiActionResult(
                            False,
                            f"Multiple text fields are present ({', '.join(opts)}); focus or specify which one.",
                            ambiguous_options=opts,
                        )

        if target is None:
            missing_lbl = name or automation_id or "enabled text field"
            return UiActionResult(False, f"Could not find target '{missing_lbl}' in the active window.")

        ei = target.element_info
        lbl = str(ei.name or getattr(ei, "automation_id", "") or automation_id or name or "Text field").strip()
        if _is_sensitive_element(ei, lbl, str(getattr(ei, "automation_id", "") or "")):
            return UiActionResult(False, "Password and sensitive credential fields cannot be modified by automation.")

        payload = str(text)
        # Path 1: ValuePattern (atomic, verifiable read-back)
        try:
            vp = getattr(target, "iface_value", None)
            if vp is not None and not bool(vp.CurrentIsReadOnly):
                cur_val = str(vp.CurrentValue or "")
                if replace_existing or not cur_val:
                    new_val = payload
                else:
                    sep = "" if cur_val.endswith(("\n", "\r")) else "\r\n"
                    new_val = cur_val + sep + payload
                vp.SetValue(new_val)
                time.sleep(0.05)
                after = str(vp.CurrentValue or "")
                norm_p = re.sub(r"\s+", " ", payload).strip()
                norm_a = re.sub(r"\s+", " ", after).strip()
                verified = (payload in after) or (after == new_val) or (bool(norm_p) and norm_p[:80] in norm_a)
                if verified:
                    return UiActionResult(
                        True,
                        f"Entered text into {lbl}.",
                        detail=f"ValuePattern verified len={len(after)}",
                        control_name=lbl,
                        value_after=after[:200],
                        verified=True,
                    )
        except Exception:
            pass

        # Path 2: Focus verification + keyboard input + post-entry UIA read-back verification
        target.set_focus()
        time.sleep(0.06)
        import ctypes  # noqa: PLC0415

        class _KEYBDINPUT(ctypes.Structure):
            _fields_ = [
                ("wVk", ctypes.c_uint16), ("wScan", ctypes.c_uint16),
                ("dwFlags", ctypes.c_uint32), ("time", ctypes.c_uint32), ("dwExtraInfo", ctypes.c_size_t),
            ]

        class _INPUT(ctypes.Structure):
            class _U(ctypes.Union):
                _fields_ = [("ki", _KEYBDINPUT), ("_pad", ctypes.c_ubyte * 32)]

            _fields_ = [("type", ctypes.c_uint32), ("u", _U)]

        if replace_existing and payload:
            # Verify focus before sending Ctrl+A
            try:
                f_el2 = IUIA().iuia.GetFocusedElement()
                f_ct2 = str(UIAElementInfo(f_el2).control_type or "") if f_el2 is not None else ""
                if f_ct2 and f_ct2 not in {"Edit", "Document", "Custom"}:
                    return UiActionResult(False, f"Could not focus '{lbl}' before typing (focus is {f_ct2}).")
            except Exception:
                pass

        inputs: list[_INPUT] = []
        for ch in payload:
            code = ord(ch)
            for fl in (0x0004, 0x0006):
                inp = _INPUT()
                inp.type = 1
                inp.u.ki = _KEYBDINPUT(0, code, fl, 0, 0)
                inputs.append(inp)
        if inputs:
            arr = (_INPUT * len(inputs))(*inputs)
            ctypes.windll.user32.SendInput(len(inputs), ctypes.byref(arr), ctypes.sizeof(_INPUT))
        time.sleep(0.08)

        after_txt, _ = _read_node_value_safe(target, str(ei.control_type or ""), False)
        if after_txt:
            norm_p = re.sub(r"\s+", " ", payload).strip()
            norm_a = re.sub(r"\s+", " ", after_txt).strip()
            if norm_p[:40] in norm_a:
                return UiActionResult(
                    True,
                    f"Entered text into {lbl}.",
                    detail=f"Verified text len={len(after_txt)} in {lbl}",
                    control_name=lbl,
                    value_after=after_txt[:200],
                    verified=True,
                )
            return UiActionResult(
                False,
                f"Sent text to {lbl}, but the control content did not reflect the change.",
                detail=f"Expected snippet '{norm_p[:30]}', observed '{norm_a[:50]}'",
                control_name=lbl,
                value_after=after_txt[:200],
                verified=False,
            )
        return UiActionResult(
            True,
            f"Typed into {lbl}, though this control does not expose readable text for post-entry read-back.",
            detail=f"SendInput unverified_readback len={len(payload)}",
            control_name=lbl,
            verified=False,
            limitation="Control does not expose Value/TextPattern read-back",
        )

    ok, val, timed_out, err = _run_uia_bounded(_do, timeout_s=timeout_s)
    lat = round((time.perf_counter() - t0) * 1000.0, 1)
    if timed_out:
        return UiActionResult(False, "Text entry timed out.", timed_out=True, latency_ms=lat)
    if not ok or val is None:
        return UiActionResult(False, f"Text entry failed: {err}", latency_ms=lat)
    return UiActionResult(
        val.ok, val.message, val.detail, val.control_name, val.value_after,
        latency_ms=lat, ambiguous_options=val.ambiguous_options,
        verified=val.verified, limitation=val.limitation,
    )


def scroll_control(hwnd: int, direction: str = "down", *, amount: int = 2, timeout_s: float = 4.0) -> UiActionResult:
    """Scroll the primary accessible UIA scrollable region cleanly via ScrollPattern."""
    t0 = time.perf_counter()
    if not hwnd:
        return UiActionResult(False, "No target window handle.")
    low_d = (direction or "down").strip().lower()

    def _do() -> UiActionResult:
        from pywinauto import Desktop  # noqa: PLC0415
        from pywinauto.controls.uiawrapper import UIAWrapper  # noqa: PLC0415
        from pywinauto.uia_defines import IUIA  # noqa: PLC0415
        from pywinauto.uia_element_info import UIAElementInfo  # noqa: PLC0415

        dl = time.perf_counter() + max(0.5, float(timeout_s) * 0.8)
        candidates: list[tuple[int, Any, Any]] = []

        # Fast native FindAll for ScrollPattern nodes at any depth (~20 ms vs slow deep Python BFS)
        try:
            iuia = IUIA().iuia
            root_el = iuia.ElementFromHandle(int(hwnd))
            arr = root_el.FindAll(4, iuia.CreatePropertyCondition(30034, True))  # UIA_IsScrollPatternAvailablePropertyId=30034
            if arr is not None:
                for idx in range(min(32, int(arr.Length))):
                    if time.perf_counter() >= dl:
                        break
                    try:
                        node = UIAWrapper(UIAElementInfo(arr.GetElement(idx)))
                        sp = getattr(node, "iface_scroll", None)
                        if sp is None:
                            continue
                        can_v = bool(getattr(sp, "CurrentVerticallyScrollable", False))
                        can_h = bool(getattr(sp, "CurrentHorizontallyScrollable", False))
                        if low_d in {"up", "down", "page_up", "page_down", "top", "bottom"} and not can_v:
                            continue
                        if low_d in {"left", "right"} and not can_h:
                            continue
                        area = 1
                        try:
                            rc = node.rectangle()
                            area = max(1, int(max(0, rc.width()) * max(0, rc.height())))
                        except Exception:
                            area = 1
                        # Prefer Document/Edit/List over narrow ScrollBar container panes
                        ct_n = str(node.element_info.control_type or "")
                        bonus = 500000 if ct_n in {"Document", "Edit", "List", "DataGrid", "Table"} else 0
                        candidates.append((area + bonus, node, sp))
                    except Exception:
                        continue
        except Exception:
            candidates = []

        if not candidates:
            win = Desktop(backend="uia").window(handle=int(hwnd))
            for node in _iter_uia_bfs(win, max_nodes=850, depth_limit=9, deadline=dl, include_titlebar=False):
                try:
                    sp = getattr(node, "iface_scroll", None)
                    if sp is None:
                        continue
                    can_v = bool(getattr(sp, "CurrentVerticallyScrollable", False))
                    can_h = bool(getattr(sp, "CurrentHorizontallyScrollable", False))
                    if low_d in {"up", "down", "page_up", "page_down", "top", "bottom"} and not can_v:
                        continue
                    if low_d in {"left", "right"} and not can_h:
                        continue
                    area = 1
                    try:
                        rc = node.rectangle()
                        area = max(1, int(max(0, rc.width()) * max(0, rc.height())))
                    except Exception:
                        area = 1
                    ct_n = str(node.element_info.control_type or "")
                    bonus = 500000 if ct_n in {"Document", "Edit", "List", "DataGrid", "Table"} else 0
                    candidates.append((area + bonus, node, sp))
                except Exception:
                    continue

        candidates.sort(key=lambda item: item[0], reverse=True)
        last_unmoved: Optional[UiActionResult] = None

        for _area, node, sp in candidates:
            try:
                lbl = str(node.element_info.name or node.element_info.control_type or "ScrollView").strip() or "ScrollView"
                if low_d in {"up", "down", "page_up", "page_down", "top", "bottom"}:
                    before = float(getattr(sp, "CurrentVerticalScrollPercent", -1.0))
                    cur_v = 0.0 if before < 0.0 else before
                    view_sz = float(getattr(sp, "CurrentVerticalViewSize", 20.0) or 20.0)
                    step_pct = max(25.0, view_sz * (0.95 if int(amount) >= 3 else 0.65))
                    if low_d == "top":
                        target_pct = 0.0
                    elif low_d == "bottom":
                        target_pct = 100.0
                    elif low_d in {"down", "page_down"}:
                        target_pct = min(100.0, cur_v + step_pct)
                    else:
                        target_pct = max(0.0, cur_v - step_pct)
                    used_set = False
                    try:
                        sp.SetScrollPercent(-1.0, float(target_pct))
                        used_set = True
                    except Exception:
                        used_set = False
                    if not used_set:
                        v_cmd = 3 if low_d in {"down", "page_down"} else 0
                        for _ in range(max(1, min(3, int(amount)))):
                            sp.Scroll(2, v_cmd)
                            time.sleep(0.03)
                    time.sleep(0.04)
                    after = float(getattr(sp, "CurrentVerticalScrollPercent", -1.0))
                    moved = abs(after - before) > 0.05
                    res_cand = UiActionResult(
                        moved,
                        f"Scrolled {low_d} in {lbl}." if moved else f"{lbl} is already at the {low_d} limit.",
                        detail=f"ScrollPattern {before:.1f}%->{after:.1f}%",
                        control_name=lbl,
                        value_after=f"{after:.1f}%",
                        verified=moved,
                    )
                    if moved:
                        return res_cand
                    if last_unmoved is None:
                        last_unmoved = res_cand
                elif low_d in {"left", "right"}:
                    before = float(getattr(sp, "CurrentHorizontalScrollPercent", -1.0))
                    h_cmd = 3 if low_d == "right" else 0
                    for _ in range(max(1, min(4, int(amount)))):
                        sp.Scroll(h_cmd, 2)
                        time.sleep(0.03)
                    time.sleep(0.06)
                    after = float(getattr(sp, "CurrentHorizontalScrollPercent", -1.0))
                    moved = abs(after - before) > 0.05
                    res_cand = UiActionResult(
                        moved,
                        f"Scrolled {low_d} in {lbl}." if moved else f"{lbl} is already at the {low_d} limit.",
                        detail=f"ScrollPatternH {before:.1f}%->{after:.1f}%",
                        control_name=lbl,
                        value_after=f"{after:.1f}%",
                        verified=moved,
                    )
                    if moved:
                        return res_cand
                    if last_unmoved is None:
                        last_unmoved = res_cand
            except Exception:
                continue

        if last_unmoved is not None:
            return last_unmoved
        return UiActionResult(False, "No scrollable UIA region responded.", limitation="No ScrollPattern target")

    ok, val, timed_out, err = _run_uia_bounded(_do, timeout_s=timeout_s)
    lat = round((time.perf_counter() - t0) * 1000.0, 1)
    if timed_out or not ok or val is None:
        return UiActionResult(False, err or "Scroll operation did not complete.", timed_out=timed_out, latency_ms=lat)
    return UiActionResult(val.ok, val.message, val.detail, val.control_name, val.value_after, latency_ms=lat, verified=val.verified, limitation=val.limitation)


def read_tables_and_lists(hwnd: int, *, limit: int = 30, timeout_s: float = 1.8) -> dict[str, Any]:
    """Read accessible lists, tables, selected items, and visible dialogs from `hwnd` cleanly."""
    if not hwnd:
        return {"ok": False, "items": [], "selected": [], "dialogs": []}

    def _do() -> dict[str, Any]:
        from pywinauto import Desktop  # noqa: PLC0415

        win = Desktop(backend="uia").window(handle=int(hwnd))
        dl = time.perf_counter() + max(0.5, float(timeout_s) * 0.8)
        items: list[dict[str, Any]] = []
        selected: list[str] = []
        dialogs: list[str] = []
        for node, depth, _pn, _pct in _iter_uia_bfs_with_meta(win, max_nodes=900, depth_limit=8, deadline=dl, include_titlebar=False):
            try:
                ei = node.element_info
                ct = str(ei.control_type or "")
                nm = str(ei.name or "").strip()
                if not nm:
                    continue
                if ct == "Window" and depth > 0 and nm not in dialogs:
                    dialogs.append(nm[:100])
                if ct in {"ListItem", "DataItem", "TreeItem", "TabItem"}:
                    is_sel = False
                    try:
                        si = getattr(node, "iface_selection_item", None)
                        if si is not None:
                            is_sel = bool(si.CurrentIsSelected)
                    except Exception:
                        pass
                    if len(items) < limit:
                        items.append({"name": nm[:120], "control_type": ct, "selected": is_sel})
                    if is_sel and nm not in selected:
                        selected.append(nm[:120])
            except Exception:
                continue
        return {"ok": True, "items": items, "selected": selected, "dialogs": dialogs}

    ok, val, timed_out, _ = _run_uia_bounded(_do, timeout_s=timeout_s)
    if timed_out or not ok or not isinstance(val, dict):
        return {"ok": False, "items": [], "selected": [], "dialogs": []}
    return val


def read_control_text(
    hwnd: int,
    *,
    automation_id: str = "",
    name: str = "",
    control_types: Sequence[str] = ("Text", "Edit", "Document"),
    timeout_s: float = 1.8,
) -> Optional[str]:
    """Read live non-password text or ValuePattern/TextPattern contents from a matching UIA element."""
    if not hwnd:
        return None

    def _extract_full(node: Any) -> Optional[str]:
        ei = node.element_info
        if _is_sensitive_element(ei, str(ei.name or ""), str(getattr(ei, "automation_id", "") or "")):
            return None
        txt = ""
        try:
            vp = getattr(node, "iface_value", None)
            if vp is not None:
                txt = str(vp.CurrentValue or "").strip()[:8000]
        except Exception:
            txt = ""
        if not txt:
            try:
                tp = getattr(node, "iface_text", None)
                if tp is not None and tp.DocumentRange is not None:
                    txt = str(tp.DocumentRange.GetText(8000) or "").strip()
            except Exception:
                txt = ""
        if not txt:
            txt = str(node.window_text() or ei.name or "").strip()
        return re.sub(r"\s+", " ", txt).strip() if txt else None

    def _do() -> Optional[str]:
        from pywinauto import Desktop  # noqa: PLC0415
        from pywinauto.controls.uiawrapper import UIAWrapper  # noqa: PLC0415
        from pywinauto.uia_defines import IUIA  # noqa: PLC0415
        from pywinauto.uia_element_info import UIAElementInfo  # noqa: PLC0415

        if not automation_id and not name and any(ct in {"Edit", "Document"} for ct in control_types):
            try:
                iuia = IUIA().iuia
                root_el = iuia.ElementFromHandle(int(hwnd))
                c_edit = iuia.CreatePropertyCondition(30003, 50004)
                c_doc = iuia.CreatePropertyCondition(30003, 50030)
                arr = root_el.FindAll(4, iuia.CreateOrCondition(c_edit, c_doc))
                if arr is not None:
                    for idx in range(min(12, int(arr.Length))):
                        node = UIAWrapper(UIAElementInfo(arr.GetElement(idx)))
                        out = _extract_full(node)
                        if out:
                            return out
            except Exception:
                pass

        win = Desktop(backend="uia").window(handle=int(hwnd))
        dl = time.perf_counter() + max(0.45, float(timeout_s) * 0.80)
        for node in _iter_uia_bfs(win, max_nodes=750, depth_limit=8, deadline=dl, include_titlebar=False):
            try:
                if not _match_node(node, automation_id=automation_id, name=name, control_types=control_types):
                    continue
                out = _extract_full(node)
                if out:
                    return out
            except Exception:
                continue
        return None

    ok, val, timed_out, _ = _run_uia_bounded(_do, timeout_s=timeout_s)
    if timed_out or not ok:
        return None
    return str(val) if val else None


def operate_calculator_uia_fast(
    hwnd: int,
    button_ids: List[str],
    *,
    timeout_s: float = 2.4,
) -> tuple[bool, bool, str]:
    """Single-pass UIA Calculator driver: scans controls once, clears, clicks buttons, reads display."""
    if int(hwnd or 0) <= 0 or not button_ids:
        return False, False, ""

    def _do() -> tuple[bool, str]:
        from pywinauto import Desktop  # noqa: PLC0415

        win = Desktop(backend="uia").window(handle=int(hwnd))
        by_id: Dict[str, Any] = {}
        dl = time.perf_counter() + max(0.8, float(timeout_s) * 0.7)
        for node in _iter_uia_bfs(win, max_nodes=900, depth_limit=8, deadline=dl, include_titlebar=False):
            try:
                aid = str(node.element_info.automation_id or "").strip()
            except Exception:
                aid = ""
            if aid and aid not in by_id:
                by_id[aid] = node
        if "CalculatorResults" not in by_id:
            for node in win.descendants():
                try:
                    aid = str(node.element_info.automation_id or "").strip()
                except Exception:
                    aid = ""
                if aid and aid not in by_id:
                    by_id[aid] = node

        clr = by_id.get("clearButton") or by_id.get("clearEntryButton")
        if clr is None:
            return False, "Missing clearButton/clearEntryButton"
        try:
            clr.invoke()
            if "clearButton" not in by_id and "clearEntryButton" in by_id:
                time.sleep(0.02)
                clr.invoke()
            time.sleep(0.03)
        except Exception as exc:
            return False, f"Clear invoke failed: {exc}"

        for bid in button_ids:
            btn = by_id.get(bid)
            if btn is None:
                return False, f"Missing button {bid}"
            try:
                inv = getattr(btn, "iface_invoke", None)
                if inv is not None:
                    inv.Invoke()
                else:
                    btn.invoke()
            except Exception as exc:
                return False, f"Invoke {bid} failed: {exc}"
            time.sleep(0.018)

        time.sleep(0.08)
        res_node = by_id.get("CalculatorResults")
        txt = ""
        if res_node is not None:
            try:
                txt = str(res_node.window_text() or res_node.element_info.name or "").strip()
                if not txt:
                    txt = " ".join(str(t) for t in (res_node.texts() or []) if t).strip()
            except Exception:
                txt = ""
        return bool(txt), txt

    ok, val, timed_out, _err = _run_uia_bounded(_do, timeout_s=timeout_s)
    if timed_out:
        return False, True, ""
    if not ok or not isinstance(val, tuple):
        return False, False, ""
    success, res_text = val
    return bool(success), False, str(res_text or "")


def extract_window_document_text(hwnd: int, *, max_chars: int = 2200, timeout_s: float = 2.6) -> str:
    """Safely extract visible document/body text from `hwnd` inside the UIA COM worker thread."""
    if int(hwnd or 0) <= 0:
        return ""
    cap = max(120, int(max_chars))

    def _do() -> str:
        from pywinauto import Desktop  # noqa: PLC0415
        from pywinauto.controls.uiawrapper import UIAWrapper  # noqa: PLC0415
        from pywinauto.uia_defines import IUIA  # noqa: PLC0415
        from pywinauto.uia_element_info import UIAElementInfo  # noqa: PLC0415

        dl = time.perf_counter() + max(0.5, float(timeout_s) * 0.80)
        roots: list[Any] = []
        try:
            iuia = IUIA().iuia
            root_el = iuia.ElementFromHandle(int(hwnd))
            if root_el is not None:
                arr = root_el.FindAll(4, iuia.CreatePropertyCondition(30003, 50030))  # Document=50030
                if arr is not None:
                    for i in range(min(4, int(arr.Length))):
                        roots.append(UIAWrapper(UIAElementInfo(arr.GetElement(i))))
        except Exception:
            roots = []
        if not roots:
            roots = [Desktop(backend="uia").window(handle=int(hwnd))]

        collected: list[str] = []
        seen: set[str] = set()
        total_len = 0
        skip_types = {"Button", "MenuItem", "TabItem", "ToolBar", "ScrollBar"}
        for root in roots[:2]:
            if time.perf_counter() >= dl:
                break
            for node in _iter_uia_bfs(root, max_nodes=850, depth_limit=12, deadline=dl, include_titlebar=False):
                try:
                    ctype = str(node.element_info.control_type or "")
                    if ctype in skip_types:
                        continue
                    txt = str(node.window_text() or "").strip()
                    if not txt and ctype == "Edit":
                        try:
                            vp = getattr(node, "iface_value", None)
                            if vp is not None:
                                txt = str(vp.CurrentValue or "").strip()
                        except Exception:
                            pass
                    if not txt or len(txt) < 3:
                        continue
                    norm_line = " ".join(txt.split())
                    if norm_line in seen or norm_line.startswith(("http://", "https://")):
                        continue
                    seen.add(norm_line)
                    collected.append(norm_line)
                    total_len += len(norm_line) + 1
                    if total_len >= cap or len(collected) >= 48:
                        break
                except Exception:
                    continue
            if total_len >= cap or len(collected) >= 48:
                break
        return "\n".join(collected)[:cap].strip()

    ok, val, timed_out, _ = _run_uia_bounded(_do, timeout_s=timeout_s)
    if not ok or timed_out or not val:
        return ""
    return str(val).strip()
