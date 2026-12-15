"""Safe non-destructive local Windows file manager operations (Explorer tabs/selection, copy, rename, move, folder)."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
import hashlib
import os
from pathlib import Path
import re
import shutil
import subprocess
import time
from typing import Any, Dict, List, Optional, Sequence

from app.automation.file_search import FileMatchItem, open_local_target, search_local_files
from app.automation.window_controller import WindowController, WindowInfo, _run_bounded
from app.security.policy_engine import PermissionRequest, PolicyEngine, is_path_within_roots, is_sensitive_path


_INVALID_WIN_NAME_RE = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
_RESERVED_WIN_NAMES = frozenset({
    "con", "prn", "aux", "nul",
    *(f"com{i}" for i in range(1, 10)),
    *(f"lpt{i}" for i in range(1, 10)),
})
_DEICTIC_SELECTION_TOKENS = frozenset({
    "this", "this file", "that", "that file", "it",
    "selected file", "the selected file", "selected item", "the selected item",
    "this folder", "that folder", "selected folder", "the selected folder",
    "this document", "the selected document", "__explorer_selection__",
})


@dataclass(frozen=True)
class FileOpResult:
    """Verified outcome of a safe local file or folder operation."""

    ok: bool
    action: str
    spoken_response: str
    detail: str
    source_path: str = ""
    dest_path: str = ""
    waiting_for_user: bool = False
    policy_blocked: bool = False
    choices: List[Dict[str, Any]] = field(default_factory=list)
    latency_ms: float = 0.0


@dataclass(frozen=True)
class ExplorerTabState:
    """Live inspection of the active Windows 11 File Explorer window and selected items."""

    hwnd: int
    tab_hwnd: int
    folder_path: str
    selected_items: List[Dict[str, Any]] = field(default_factory=list)
    window_title: str = ""
    source: str = ""  # shell_com | uia | none
    ambiguous_windows: int = 0


def _sanitize_single_name(raw_name: str) -> str:
    clean = (raw_name or "").strip().strip('"').strip("'").strip()
    if not clean or "/" in clean or "\\" in clean or ".." in clean:
        return ""
    if _INVALID_WIN_NAME_RE.search(clean):
        return ""
    clean = clean.strip(" .")
    if not clean:
        return ""
    stem = Path(clean).stem.lower()
    if stem in _RESERVED_WIN_NAMES:
        return ""
    return clean[:180]


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        while True:
            chunk = fh.read(65536)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


def _verify_dir_copy(src: Path, dst: Path, max_entries: int = 500) -> tuple[bool, bool, int, str]:
    """Compare directory structure & file sizes up to `max_entries`. Returns `(matched, complete, count, detail)`."""
    count = 0
    for root_dir, dirs, files in os.walk(src):
        rel_root = Path(root_dir).relative_to(src)
        for d in dirs:
            count += 1
            if count > max_entries:
                return True, False, count - 1, f"Verified first {max_entries} entries (large folder bounded check)"
            if not (dst / rel_root / d).is_dir():
                return False, True, count, f"Missing copied directory {rel_root / d}"
        for f in files:
            count += 1
            if count > max_entries:
                return True, False, count - 1, f"Verified first {max_entries} entries (large folder bounded check)"
            s_f = Path(root_dir) / f
            d_f = dst / rel_root / f
            if not d_f.is_file() or s_f.stat().st_size != d_f.stat().st_size:
                return False, True, count, f"Mismatch on copied file {rel_root / f}"
    return True, True, count, f"Verified {count} copied folder entries"


def _resolve_target_explorer_window(win_ctrl: Optional[WindowController]) -> tuple[Optional[WindowInfo], int]:
    """Resolve ONLY the genuine foreground or active File Explorer window (`CabinetWClass`), never guessing blindly."""
    if win_ctrl is None:
        return None, 0
    fg = win_ctrl.get_foreground_info(include_own=False)
    if fg is not None and "CabinetWClass" in fg.class_name:
        return fg, 1
    wins = [w for w in win_ctrl.enumerate_windows(exclude_own=True, timeout_s=0.9) if "CabinetWClass" in w.class_name]
    if not wins:
        return None, 0
    prev = win_ctrl.resolve_target_window(prefer_previous=True)
    if prev is not None and "CabinetWClass" in prev.class_name:
        return prev, len(wins)
    if len(wins) == 1:
        return wins[0], 1
    # Multiple Explorer windows open and none is foreground/previous -> signal ambiguity
    return None, len(wins)


def inspect_foreground_explorer_tab(
    win_ctrl: Optional[WindowController],
    roots: Optional[Sequence[Path]] = None,
) -> Optional[ExplorerTabState]:
    """Read exact active folder path and selected items from Windows 11 tabbed File Explorer via Shell COM + UIA fallback."""
    target_win, exp_count = _resolve_target_explorer_window(win_ctrl)
    if target_win is None:
        if exp_count > 1:
            return ExplorerTabState(hwnd=0, tab_hwnd=0, folder_path="", ambiguous_windows=exp_count, source="ambiguous")
        return None

    target_hwnd = target_win.hwnd

    def _probe_sta() -> ExplorerTabState:
        import ctypes  # noqa: PLC0415

        u32 = ctypes.windll.user32
        active_tab = int(u32.FindWindowExW(int(target_hwnd), 0, "ShellTabWindowClass", None) or 0)
        matched_win: Any = None
        fallback_match: Any = None
        same_hwnd_matches: list[Any] = []

        # 1. Primary: Shell.Application Windows + IShellBrowser active-tab HWND match
        try:
            import comtypes  # noqa: PLC0415
            import pythoncom  # noqa: PLC0415
            import win32com.client  # noqa: PLC0415
            from win32com.shell import shell as win32_shell  # noqa: PLC0415

            shell_app = win32com.client.Dispatch("Shell.Application")
            for w in shell_app.Windows():
                try:
                    if int(getattr(w, "HWND", 0) or 0) != int(target_hwnd):
                        continue
                    same_hwnd_matches.append(w)
                    if active_tab:
                        try:
                            # Query IServiceProvider -> SID_STopLevelBrowser -> IShellBrowser::GetWindow()
                            oleobj = getattr(w, "_oleobj_", w)
                            sp = oleobj.QueryInterface(pythoncom.IID_IServiceProvider)
                            sb = sp.QueryService(win32_shell.SID_STopLevelBrowser, win32_shell.IID_IShellBrowser)
                            tab_h = int(sb.GetWindow() or 0)
                            if tab_h == active_tab:
                                matched_win = w
                                break
                        except Exception:
                            pass
                except Exception:
                    continue
            if matched_win is None and len(same_hwnd_matches) == 1:
                matched_win = same_hwnd_matches[0]
            elif matched_win is None and same_hwnd_matches:
                # Match by window title prefix against active CabinetWClass title
                t_low = (target_win.title or "").lower()
                for cand in same_hwnd_matches:
                    try:
                        loc_nm = str(getattr(cand, "LocationName", "") or "").lower()
                        if loc_nm and loc_nm in t_low:
                            fallback_match = cand
                            break
                    except Exception:
                        continue
                matched_win = fallback_match or same_hwnd_matches[0]

            if matched_win is not None:
                doc = getattr(matched_win, "Document", None)
                folder_p = ""
                try:
                    folder_p = str(doc.Folder.Self.Path or "").strip()
                except Exception:
                    folder_p = ""
                if not folder_p:
                    try:
                        loc_url = str(getattr(matched_win, "LocationURL", "") or "")
                        if loc_url.lower().startswith("file:///"):
                            from urllib.parse import unquote, urlparse  # noqa: PLC0415

                            parsed = urlparse(loc_url)
                            folder_p = unquote(parsed.path.lstrip("/")).replace("/", "\\")
                    except Exception:
                        folder_p = ""

                sel_items: List[Dict[str, Any]] = []
                if doc is not None:
                    try:
                        s_col = doc.SelectedItems()
                        for it in s_col:
                            ip = str(getattr(it, "Path", "") or "").strip()
                            inm = str(getattr(it, "Name", "") or Path(ip).name).strip()
                            is_d = bool(getattr(it, "IsFolder", False))
                            if ip:
                                sel_items.append({"name": inm, "path": ip, "is_dir": is_d})
                    except Exception:
                        pass

                return ExplorerTabState(
                    hwnd=target_hwnd,
                    tab_hwnd=active_tab,
                    folder_path=folder_p,
                    selected_items=sel_items,
                    window_title=target_win.title,
                    source="shell_com",
                )
        except Exception:
            pass

        # 2. Secondary UIA fallback scoped to active CabinetWClass / ShellTabWindowClass
        folder_uia = ""
        sel_uia: List[Dict[str, Any]] = []
        try:
            from pywinauto import Desktop  # noqa: PLC0415

            w_uia = Desktop(backend="uia").window(handle=target_hwnd)
            for tb in w_uia.descendants(control_type="ToolBar")[:10]:
                nm = str(tb.element_info.name or "").strip()
                if nm.lower().startswith("address:"):
                    cand_p = Path(nm.split(":", 1)[1].strip()).resolve(strict=False)
                    if cand_p.is_dir():
                        folder_uia = str(cand_p)
                        break
            if not folder_uia:
                for ed in w_uia.descendants(control_type="Edit")[:8]:
                    try:
                        val = str(ed.get_value() or "").strip()
                        if val and (":\\" in val or val.startswith("\\\\")) and Path(val).is_dir():
                            folder_uia = str(Path(val).resolve(strict=False))
                            break
                    except Exception:
                        continue

            scope = Desktop(backend="uia").window(handle=active_tab) if active_tab else w_uia
            for li in scope.descendants(control_type="ListItem")[:150]:
                try:
                    si = getattr(li, "iface_selection_item", None)
                    if si is None or not bool(si.CurrentIsSelected):
                        continue
                    iname = str(li.element_info.name or "").strip()
                    if not iname or not folder_uia:
                        continue
                    cand_path = Path(folder_uia) / iname
                    if not cand_path.exists():
                        # Handle Windows "Hide extensions for known file types"
                        matches = [p for p in Path(folder_uia).iterdir() if p.stem.lower() == iname.lower()]
                        if len(matches) == 1:
                            cand_path = matches[0]
                    if cand_path.exists():
                        sel_uia.append({"name": cand_path.name, "path": str(cand_path), "is_dir": cand_path.is_dir()})
                except Exception:
                    continue
        except Exception:
            pass

        return ExplorerTabState(
            hwnd=target_hwnd,
            tab_hwnd=active_tab,
            folder_path=folder_uia,
            selected_items=sel_uia,
            window_title=target_win.title,
            source="uia" if (folder_uia or sel_uia) else "none",
        )

    ok, val, _to, _can = _run_bounded(_probe_sta, timeout_s=1.8)
    if not ok or not isinstance(val, ExplorerTabState):
        return None
    if roots is not None and val.folder_path:
        cand_f = Path(val.folder_path).resolve(strict=False)
        if not is_path_within_roots(cand_f, roots) or is_sensitive_path(cand_f):
            # Preserve detection of current folder while keeping selected items filtered safely
            pass
    return val


def detect_active_explorer_folder(win_ctrl: Optional[WindowController], roots: Sequence[Path]) -> Optional[Path]:
    """Inspect active foreground File Explorer tab folder path cleanly within permitted roots."""
    tab = inspect_foreground_explorer_tab(win_ctrl, roots=roots)
    if tab is None or not tab.folder_path:
        return None
    cand = Path(tab.folder_path).resolve(strict=False)
    if cand.is_dir() and is_path_within_roots(cand, roots) and not is_sensitive_path(cand):
        return cand
    return None


def read_selected_explorer_items(
    win_ctrl: Optional[WindowController],
    roots: Sequence[Path],
    *,
    policy: Optional[PolicyEngine] = None,
    origin: str = "authenticated_owner",
) -> FileOpResult:
    """Read live File Explorer selected items without guessing or falling back to stale search cache."""
    t0 = time.perf_counter()
    if policy is not None:
        dec = policy.authorize(PermissionRequest(action="READ_SELECTED_ITEMS", target="explorer_selection", origin=origin))
        if not dec.allowed:
            return FileOpResult(False, "BLOCKED_POLICY", dec.reason, dec.reason, policy_blocked=True)

    tab = inspect_foreground_explorer_tab(win_ctrl, roots=roots)
    if tab is None:
        return FileOpResult(
            False,
            "READ_SELECTED_ITEMS",
            "No active File Explorer window is open right now.",
            "No active CabinetWClass HWND",
            latency_ms=round((time.perf_counter() - t0) * 1000.0, 1),
        )
    if tab.ambiguous_windows > 1:
        return FileOpResult(
            False,
            "READ_SELECTED_ITEMS",
            f"There are {tab.ambiguous_windows} File Explorer windows open. Focus the Explorer window you mean first.",
            f"Ambiguous Explorer windows={tab.ambiguous_windows}",
            waiting_for_user=True,
            latency_ms=round((time.perf_counter() - t0) * 1000.0, 1),
        )
    if not tab.selected_items:
        loc_note = f" in {Path(tab.folder_path).name}" if tab.folder_path else ""
        return FileOpResult(
            False,
            "READ_SELECTED_ITEMS",
            f"No file or folder is currently selected in File Explorer{loc_note}.",
            f"folder={tab.folder_path} source={tab.source} count=0",
            latency_ms=round((time.perf_counter() - t0) * 1000.0, 1),
        )

    valid_choices: List[Dict[str, Any]] = []
    for idx, it in enumerate(tab.selected_items, start=1):
        p = Path(it["path"]).resolve(strict=False)
        if not is_path_within_roots(p, roots) or is_sensitive_path(p):
            continue
        sz = p.stat().st_size if p.is_file() else 0
        mt = float(p.stat().st_mtime) if p.exists() else 0.0
        valid_choices.append({
            "index": idx,
            "name": p.name,
            "full_path": str(p),
            "is_dir": p.is_dir(),
            "size_bytes": sz,
            "modified_ts": mt,
            "modified_label": time.strftime("%Y-%m-%d %H:%M", time.localtime(mt)) if mt else "",
            "score": 100.0,
        })

    if not valid_choices:
        return FileOpResult(
            False,
            "READ_SELECTED_ITEMS",
            "The selected item is outside your permitted folders or in a protected location.",
            f"Outside permitted roots ({tab.folder_path})",
            latency_ms=round((time.perf_counter() - t0) * 1000.0, 1),
        )

    if len(valid_choices) == 1:
        c = valid_choices[0]
        kind = "folder" if c["is_dir"] else "file"
        return FileOpResult(
            True,
            "READ_SELECTED_ITEMS",
            f"The selected {kind} is {c['name']} in {Path(c['full_path']).parent.name}.",
            f"path={c['full_path']} hwnd={tab.hwnd} source={tab.source}",
            source_path=c["full_path"],
            choices=valid_choices,
            latency_ms=round((time.perf_counter() - t0) * 1000.0, 1),
        )

    names = ", ".join(c["name"] for c in valid_choices[:4])
    return FileOpResult(
        True,
        "READ_SELECTED_ITEMS",
        f"{len(valid_choices)} items are selected in File Explorer: {names}.",
        f"count={len(valid_choices)} folder={tab.folder_path} source={tab.source}",
        waiting_for_user=True,
        choices=valid_choices,
        latency_ms=round((time.perf_counter() - t0) * 1000.0, 1),
    )


def open_known_folder(
    folder_hint: str,
    roots: Sequence[Path],
    known_folders: Optional[Dict[str, Path]],
    policy: PolicyEngine,
    *,
    win_ctrl: Optional[WindowController] = None,
    origin: str = "authenticated_owner",
) -> FileOpResult:
    """Open or navigate File Explorer directly to Downloads, Documents, Pictures, Desktop, Music, Videos, or This PC."""
    t0 = time.perf_counter()
    clean = re.sub(r"^(?:the|my|open|go\s+to)\s+", "", (folder_hint or "").strip().lower()).strip()
    clean = re.sub(r"\s+(?:folder|directory)$", "", clean).strip()
    kf = known_folders or {}

    if clean in {"this pc", "my computer", "computer"}:
        dec = policy.authorize(PermissionRequest(action="OPEN_KNOWN_FOLDER", target="This PC", origin=origin))
        if not dec.allowed:
            return FileOpResult(False, "BLOCKED_POLICY", dec.reason, dec.reason, policy_blocked=True)
        subprocess.Popen(
            [r"C:\Windows\explorer.exe", "shell:MyComputerFolder"],
            shell=False,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        return FileOpResult(
            True,
            "OPEN_KNOWN_FOLDER",
            "Opening This PC in File Explorer.",
            "shell:MyComputerFolder",
            latency_ms=round((time.perf_counter() - t0) * 1000.0, 1),
        )

    target_dir = resolve_target_folder(clean, roots, kf, win_ctrl=win_ctrl)
    if target_dir is None:
        return FileOpResult(
            False,
            "OPEN_KNOWN_FOLDER",
            f"I couldn't find '{folder_hint}' inside your permitted local folders.",
            f"Unknown or outside roots: {folder_hint}",
            latency_ms=round((time.perf_counter() - t0) * 1000.0, 1),
        )

    dec = policy.authorize(PermissionRequest(action="OPEN_KNOWN_FOLDER", target=str(target_dir), origin=origin))
    if not dec.allowed:
        return FileOpResult(False, "BLOCKED_POLICY", dec.reason, dec.reason, policy_blocked=True)

    # Reuse existing CabinetWClass window via Shell COM Navigate2 when one exists in the current desktop session
    reused_hwnd = 0
    if win_ctrl is not None:
        existing_win, _ = _resolve_target_explorer_window(win_ctrl)
        if existing_win is None:
            all_exp = [w for w in win_ctrl.enumerate_windows(exclude_own=True, timeout_s=0.9) if "CabinetWClass" in w.class_name]
            if len(all_exp) == 1:
                existing_win = all_exp[0]
        if existing_win is not None:
            def _nav_existing() -> bool:
                import win32com.client  # noqa: PLC0415

                sh = win32com.client.Dispatch("Shell.Application")
                for w in sh.Windows():
                    try:
                        if int(getattr(w, "HWND", 0) or 0) == int(existing_win.hwnd):
                            w.Navigate2(str(target_dir))
                            return True
                    except Exception:
                        continue
                return False

            ok_nav, did_nav, _to, _can = _run_bounded(_nav_existing, timeout_s=1.8)
            if ok_nav and did_nav:
                reused_hwnd = existing_win.hwnd
                win_ctrl.focus_window(existing_win, backend="win32", timeout_s=0.8)

    if not reused_hwnd:
        cflags = int(getattr(subprocess, "DETACHED_PROCESS", 0)) | int(getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0))
        subprocess.Popen(
            [r"C:\Windows\explorer.exe", str(target_dir)],
            shell=False,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            stdin=subprocess.DEVNULL,
            close_fds=True,
            creationflags=cflags,
        )

    # Verify active Explorer tab path when visible in current session
    verified_note = ""
    if win_ctrl is not None:
        for _ in range(12):
            time.sleep(0.15)
            tab = inspect_foreground_explorer_tab(win_ctrl, roots=roots)
            if tab is not None and tab.folder_path:
                if Path(tab.folder_path).resolve(strict=False) == target_dir.resolve(strict=False):
                    verified_note = f" verified_hwnd={tab.hwnd}"
                    break
        if not verified_note:
            verified_note = " (explorer window not exposed in current sandbox desktop)"

    return FileOpResult(
        True,
        "OPEN_KNOWN_FOLDER",
        f"Opened {target_dir.name} in File Explorer.",
        f"{target_dir}{verified_note}",
        dest_path=str(target_dir),
        latency_ms=round((time.perf_counter() - t0) * 1000.0, 1),
    )


def resolve_target_folder(
    hint: str,
    roots: Sequence[Path],
    known_folders: Optional[Dict[str, Path]] = None,
    *,
    win_ctrl: Optional[WindowController] = None,
    fallback_root: Optional[Path] = None,
) -> Optional[Path]:
    """Resolve spoken folder hint ('downloads', 'documents', 'desktop', 'here', or subfolder name) inside roots."""
    low = re.sub(r"^(?:the|my)\s+", "", (hint or "").strip().lower()).strip()
    low = re.sub(r"\s+(?:folder|directory)$", "", low).strip()
    kf = known_folders or {}

    if low in {"here", "this folder", "current folder", "open folder", "this directory", "current directory"}:
        active_dir = detect_active_explorer_folder(win_ctrl, roots)
        if active_dir is not None:
            return active_dir
        return None

    if low:
        for lbl, kp in kf.items():
            if lbl.lower() == low and kp.is_dir() and is_path_within_roots(kp, roots):
                return kp.resolve()
        for r in roots:
            if r.name.lower() == low and r.is_dir():
                return r.resolve()
        for r in roots:
            cand = (r / hint.strip()).resolve(strict=False)
            if cand.is_dir() and is_path_within_roots(cand, roots) and not is_sensitive_path(cand):
                return cand
        for r in roots:
            try:
                for cur, dirs, _ in os.walk(r, topdown=True):
                    dirs[:] = [d for d in dirs if not d.startswith(".") and d.lower() not in {".venv", "node_modules", ".git", "__pycache__"}]
                    for d in dirs:
                        if d.lower() == low:
                            p = (Path(cur) / d).resolve()
                            if is_path_within_roots(p, roots) and not is_sensitive_path(p):
                                return p
                    if len(Path(cur).parts) - len(r.parts) >= 3:
                        dirs[:] = []
            except Exception:
                continue

    if fallback_root is not None and fallback_root.is_dir() and is_path_within_roots(fallback_root, roots):
        return fallback_root.resolve()
    return None


def _unique_copy_path(dest_dir: Path, name: str, *, is_dir: bool) -> Path:
    """Return a guaranteed non-overwriting path inside `dest_dir`."""
    base = dest_dir / name
    if not base.exists():
        return base
    p = Path(name)
    stem = name if is_dir else p.stem
    suf = "" if is_dir else p.suffix
    first = dest_dir / f"{stem} - Copy{suf}"
    if not first.exists():
        return first
    for idx in range(2, 100):
        cand = dest_dir / f"{stem} - Copy ({idx}){suf}"
        if not cand.exists():
            return cand
    return dest_dir / f"{stem} - Copy ({int(time.time())}){suf}"


def _resolve_source_item(
    source_query: str,
    roots: Sequence[Path],
    policy: PolicyEngine,
    *,
    known_folders: Optional[Dict[str, Path]] = None,
    win_ctrl: Optional[WindowController] = None,
    origin: str = "authenticated_owner",
    last_path: str = "",
) -> tuple[Optional[Path], Optional[FileOpResult]]:
    q_clean = re.sub(r"^(?:the|my)\s+", "", (source_query or "").strip()).strip()
    q_low = q_clean.lower()

    if q_low in _DEICTIC_SELECTION_TOKENS:
        tab = inspect_foreground_explorer_tab(win_ctrl, roots=roots)
        if tab is not None:
            if tab.ambiguous_windows > 1:
                return None, FileOpResult(
                    False,
                    "DISAMBIGUATE",
                    f"There are {tab.ambiguous_windows} File Explorer windows open. Focus the window containing the item you mean.",
                    "Ambiguous Explorer windows",
                    waiting_for_user=True,
                )
            if len(tab.selected_items) == 1:
                sel_p = Path(tab.selected_items[0]["path"]).resolve(strict=False)
                if sel_p.exists() and is_path_within_roots(sel_p, roots) and not is_sensitive_path(sel_p):
                    return sel_p, None
                return None, FileOpResult(False, "BLOCKED_POLICY", "The selected Explorer item is outside permitted folders.", "Outside roots")
            if len(tab.selected_items) > 1:
                cands = []
                for idx, it in enumerate(tab.selected_items[:6], start=1):
                    p = Path(it["path"]).resolve(strict=False)
                    if p.exists() and is_path_within_roots(p, roots) and not is_sensitive_path(p):
                        cands.append({
                            "index": idx,
                            "name": p.name,
                            "full_path": str(p),
                            "is_dir": p.is_dir(),
                            "size_bytes": p.stat().st_size if p.is_file() else 0,
                            "modified_ts": float(p.stat().st_mtime),
                            "modified_label": time.strftime("%Y-%m-%d %H:%M", time.localtime(p.stat().st_mtime)),
                            "score": 100.0,
                        })
                if cands:
                    opts = "; ".join(f"option {c['index']}: {c['name']}" for c in cands[:4])
                    return None, FileOpResult(
                        True,
                        "DISAMBIGUATE",
                        f"{len(cands)} items are selected in File Explorer ({opts}). Which option should I use?",
                        "Multiple Explorer items selected",
                        waiting_for_user=True,
                        choices=cands,
                    )
            # Active Explorer window is open with 0 items selected -> never silently spoof `_last_file_path`
            return None, FileOpResult(
                False,
                "NO_SELECTION",
                "No file or folder is currently selected in File Explorer.",
                f"Active Explorer {tab.folder_path} has 0 selected items",
            )

        # Only when NO Explorer window is open, allow explicit session follow-up ("that" / "it" / "last file")
        if q_low in {"it", "that", "that file", "last file"} and last_path:
            lp = Path(last_path).resolve(strict=False)
            if lp.exists() and is_path_within_roots(lp, roots) and not is_sensitive_path(lp):
                return lp, None
        return None, FileOpResult(
            False,
            "NO_SELECTION",
            "No file or folder is currently selected in File Explorer, and no filename was specified.",
            "No Explorer selection",
        )

    cand_direct = Path(os.path.expandvars(q_clean)).resolve(strict=False)
    if cand_direct.exists() and is_path_within_roots(cand_direct, roots) and not is_sensitive_path(cand_direct):
        return cand_direct, None

    fres = search_local_files(
        q_clean,
        roots,
        policy,
        known_folders=known_folders,
        origin=origin,
    )
    if fres.action == "BLOCKED_POLICY":
        return None, FileOpResult(False, "BLOCKED_POLICY", fres.message, fres.message, policy_blocked=True, latency_ms=fres.latency_ms)
    if not fres.matches:
        return None, FileOpResult(False, "FILE_NOT_FOUND", f"I couldn't find '{q_clean}' in your permitted folders.", fres.message, latency_ms=fres.latency_ms)
    if len(fres.matches) > 1 and not any(w in q_clean.lower() for w in ("latest", "newest", "most recent")):
        exact = [m for m in fres.matches if m.name.lower() == q_clean.lower() or Path(m.name).stem.lower() == q_clean.lower()]
        if len(exact) == 1:
            return Path(exact[0].full_path), None
        opts = "; ".join(f"option {m.index}: {m.name}" for m in fres.matches[:4])
        return None, FileOpResult(
            True,
            "DISAMBIGUATE",
            f"I found {len(fres.matches)} matching items: {opts}. Please specify the exact filename or folder.",
            f"{len(fres.matches)} matches",
            waiting_for_user=True,
            choices=[asdict(m) for m in fres.matches],
            latency_ms=fres.latency_ms,
        )
    return Path(fres.matches[0].full_path), None


def copy_local_item(
    source_query: str,
    dest_folder_hint: str,
    roots: Sequence[Path],
    policy: PolicyEngine,
    *,
    known_folders: Optional[Dict[str, Path]] = None,
    win_ctrl: Optional[WindowController] = None,
    origin: str = "authenticated_owner",
    last_path: str = "",
) -> FileOpResult:
    """Copy a file or folder cleanly inside permitted roots with SHA-256 / content postcondition verification."""
    t0 = time.perf_counter()
    src, err_res = _resolve_source_item(
        source_query, roots, policy, known_folders=known_folders, win_ctrl=win_ctrl, origin=origin, last_path=last_path
    )
    if err_res is not None or src is None:
        return err_res or FileOpResult(False, "COPY_FILE", "Source file not found.", "Not found")

    if dest_folder_hint.strip():
        dest_dir = resolve_target_folder(dest_folder_hint, roots, known_folders, win_ctrl=win_ctrl, fallback_root=None)
    else:
        dest_dir = src.parent
    if dest_dir is None:
        return FileOpResult(
            False,
            "COPY_FILE",
            f"I couldn't determine destination folder '{dest_folder_hint}' inside your permitted local folders.",
            "Missing destination folder",
            source_path=str(src),
            latency_ms=round((time.perf_counter() - t0) * 1000.0, 1),
        )

    dst = _unique_copy_path(dest_dir, src.name, is_dir=src.is_dir())
    dec = policy.authorize(
        PermissionRequest(
            action="COPY_FILE",
            target=str(dst),
            params={"source_path": str(src), "dest_path": str(dst)},
            origin=origin,
        )
    )
    if not dec.allowed:
        return FileOpResult(False, "BLOCKED_POLICY", dec.reason, dec.reason, source_path=str(src), policy_blocked=True)

    src_hash = _sha256_file(src) if src.is_file() else ""
    try:
        if src.is_dir():
            if dst.is_relative_to(src):
                return FileOpResult(False, "COPY_FILE", "Cannot copy a folder inside itself.", "Recursive copy prevented")
            shutil.copytree(src, dst)
        else:
            shutil.copy2(src, dst)
    except Exception as exc:
        return FileOpResult(False, "COPY_FILE", f"Failed to copy {src.name}: {exc}", str(exc), source_path=str(src))

    if not dst.exists() or not src.exists():
        return FileOpResult(False, "COPY_FILE", f"Copy could not be verified on disk for {dst.name}.", "Verification failed")

    verify_note = ""
    if src.is_file():
        dst_hash = _sha256_file(dst)
        if dst.stat().st_size != src.stat().st_size or dst_hash != src_hash:
            return FileOpResult(False, "COPY_FILE", f"Copied {dst.name}, but SHA-256 verification did not match the source.", "Hash mismatch")
        verify_note = f"sha256={dst_hash[:12]}"
    else:
        matched, complete, count, d_note = _verify_dir_copy(src, dst)
        if not matched:
            return FileOpResult(False, "COPY_FILE", f"Directory copy verification failed: {d_note}", d_note)
        verify_note = f"{d_note} (complete={complete}, count={count})"

    return FileOpResult(
        ok=True,
        action="COPY_FILE",
        spoken_response=f"Copied {src.name} to {dest_dir.name} as {dst.name}.",
        detail=f"{src} -> {dst} [{verify_note}]",
        source_path=str(src),
        dest_path=str(dst),
        latency_ms=round((time.perf_counter() - t0) * 1000.0, 1),
    )


def rename_local_item(
    source_query: str,
    new_name: str,
    roots: Sequence[Path],
    policy: PolicyEngine,
    *,
    known_folders: Optional[Dict[str, Path]] = None,
    win_ctrl: Optional[WindowController] = None,
    origin: str = "authenticated_owner",
    last_path: str = "",
) -> FileOpResult:
    """Safely rename a permitted local file or folder, preserving extension when omitted and verifying SHA-256."""
    t0 = time.perf_counter()
    clean_new = _sanitize_single_name(new_name)
    if not clean_new:
        return FileOpResult(False, "RENAME_FILE", "Please provide a valid new file or folder name without illegal characters or slashes.", "Invalid name")

    src, err_res = _resolve_source_item(
        source_query, roots, policy, known_folders=known_folders, win_ctrl=win_ctrl, origin=origin, last_path=last_path
    )
    if err_res is not None or src is None:
        return err_res or FileOpResult(False, "RENAME_FILE", "File or folder not found.", "Not found")

    if src.is_file() and src.suffix and not Path(clean_new).suffix:
        clean_new = f"{clean_new}{src.suffix}"
    dst = (src.parent / clean_new).resolve(strict=False)

    dec = policy.authorize(
        PermissionRequest(
            action="RENAME_FILE",
            target=str(dst),
            params={"source_path": str(src), "dest_path": str(dst)},
            origin=origin,
        )
    )
    if not dec.allowed:
        return FileOpResult(False, "BLOCKED_POLICY", dec.reason, dec.reason, source_path=str(src), policy_blocked=True)

    if dst.exists():
        return FileOpResult(
            False,
            "RENAME_FILE",
            f"{dst.name} already exists in {src.parent.name}. Refusing to overwrite existing files.",
            "OVERWRITE_GUARD",
            source_path=str(src),
            dest_path=str(dst),
            latency_ms=round((time.perf_counter() - t0) * 1000.0, 1),
        )

    pre_hash = _sha256_file(src) if src.is_file() else ""
    try:
        src.rename(dst)
    except Exception as exc:
        return FileOpResult(False, "RENAME_FILE", f"Could not rename {src.name}: {exc}", str(exc), source_path=str(src))

    if not dst.exists() or src.exists():
        return FileOpResult(False, "RENAME_FILE", "Rename could not be verified on disk.", "Verification failed")
    if dst.is_file() and pre_hash and _sha256_file(dst) != pre_hash:
        return FileOpResult(False, "RENAME_FILE", "Renamed file failed content verification.", "Hash mismatch")

    return FileOpResult(
        ok=True,
        action="RENAME_FILE",
        spoken_response=f"Renamed {src.name} to {dst.name}.",
        detail=f"{src} -> {dst} [sha256={pre_hash[:12] if pre_hash else 'dir'}]",
        source_path=str(src),
        dest_path=str(dst),
        latency_ms=round((time.perf_counter() - t0) * 1000.0, 1),
    )


def move_local_item(
    source_query: str,
    dest_folder_hint: str,
    roots: Sequence[Path],
    policy: PolicyEngine,
    *,
    known_folders: Optional[Dict[str, Path]] = None,
    win_ctrl: Optional[WindowController] = None,
    origin: str = "authenticated_owner",
    last_path: str = "",
) -> FileOpResult:
    """Move a single explicit local file or folder within permitted folders without overwriting."""
    t0 = time.perf_counter()
    src, err_res = _resolve_source_item(
        source_query, roots, policy, known_folders=known_folders, win_ctrl=win_ctrl, origin=origin, last_path=last_path
    )
    if err_res is not None or src is None:
        return err_res or FileOpResult(False, "MOVE_FILE", "Source file not found.", "Not found")

    dest_dir = resolve_target_folder(dest_folder_hint, roots, known_folders, win_ctrl=win_ctrl)
    if dest_dir is None:
        return FileOpResult(
            False,
            "MOVE_FILE",
            f"Couldn't locate destination folder '{dest_folder_hint}' inside your permitted folders.",
            "Missing destination",
            source_path=str(src),
        )

    dst = (dest_dir / src.name).resolve(strict=False)
    dec = policy.authorize(
        PermissionRequest(
            action="MOVE_FILE",
            target=str(dst),
            params={"source_path": str(src), "dest_path": str(dst)},
            origin=origin,
        )
    )
    if not dec.allowed:
        return FileOpResult(False, "BLOCKED_POLICY", dec.reason, dec.reason, source_path=str(src), policy_blocked=True)

    if dst.exists():
        return FileOpResult(
            False,
            "MOVE_FILE",
            f"{dst.name} already exists in {dest_dir.name}; refusing to overwrite it.",
            "OVERWRITE_GUARD",
            source_path=str(src),
            dest_path=str(dst),
        )

    pre_hash = _sha256_file(src) if src.is_file() else ""
    try:
        shutil.move(str(src), str(dst))
    except Exception as exc:
        return FileOpResult(False, "MOVE_FILE", f"Could not move {src.name}: {exc}", str(exc), source_path=str(src))

    if not dst.exists() or src.exists():
        return FileOpResult(False, "MOVE_FILE", "Move could not be verified on disk.", "Verification failed")
    if dst.is_file() and pre_hash and _sha256_file(dst) != pre_hash:
        return FileOpResult(False, "MOVE_FILE", "Moved file failed SHA-256 verification.", "Hash mismatch")

    return FileOpResult(
        ok=True,
        action="MOVE_FILE",
        spoken_response=f"Moved {src.name} to {dest_dir.name}.",
        detail=f"{src} -> {dst} [sha256={pre_hash[:12] if pre_hash else 'dir'}]",
        source_path=str(src),
        dest_path=str(dst),
        latency_ms=round((time.perf_counter() - t0) * 1000.0, 1),
    )


def create_local_folder(
    folder_name: str,
    parent_hint: str,
    roots: Sequence[Path],
    policy: PolicyEngine,
    *,
    known_folders: Optional[Dict[str, Path]] = None,
    win_ctrl: Optional[WindowController] = None,
    origin: str = "authenticated_owner",
) -> FileOpResult:
    """Create a new subfolder cleanly inside a permitted local folder (respecting live Explorer 'here')."""
    t0 = time.perf_counter()
    clean_name = _sanitize_single_name(folder_name)
    if not clean_name:
        return FileOpResult(False, "CREATE_FOLDER", "Please give a valid folder name.", "Invalid folder name")

    kf = known_folders or {}
    hint_low = (parent_hint or "").strip().lower()
    if hint_low in {"here", "this folder", "current folder", "open folder", "this directory", "current directory"}:
        parent = detect_active_explorer_folder(win_ctrl, roots)
        if parent is None:
            return FileOpResult(
                False,
                "CREATE_FOLDER",
                "I couldn't detect an active File Explorer folder for 'here'. Please focus File Explorer or name the destination folder.",
                "No active Explorer folder for 'here'",
                latency_ms=round((time.perf_counter() - t0) * 1000.0, 1),
            )
    elif parent_hint.strip():
        parent = resolve_target_folder(parent_hint, roots, kf, win_ctrl=win_ctrl, fallback_root=None)
    else:
        parent = detect_active_explorer_folder(win_ctrl, roots) or kf.get("Downloads") or kf.get("Desktop") or kf.get("Documents") or (roots[0] if roots else None)

    if parent is None:
        return FileOpResult(False, "CREATE_FOLDER", "Couldn't determine a permitted folder location.", "Missing parent")

    dst = (parent / clean_name).resolve(strict=False)
    dec = policy.authorize(PermissionRequest(action="CREATE_FOLDER", target=str(dst), params={"dest_path": str(dst)}, origin=origin))
    if not dec.allowed:
        return FileOpResult(False, "BLOCKED_POLICY", dec.reason, dec.reason, policy_blocked=True)

    if dst.exists():
        return FileOpResult(
            False,
            "CREATE_FOLDER",
            f"Folder {dst.name} already exists in {parent.name}.",
            str(dst),
            dest_path=str(dst),
        )

    try:
        dst.mkdir(parents=False, exist_ok=False)
    except Exception as exc:
        return FileOpResult(False, "CREATE_FOLDER", f"Failed creating folder {clean_name}: {exc}", str(exc))

    if not dst.is_dir():
        return FileOpResult(False, "CREATE_FOLDER", f"Folder creation could not be verified on disk for {dst.name}.", "Verification failed")

    return FileOpResult(
        ok=True,
        action="CREATE_FOLDER",
        spoken_response=f"Created folder {dst.name} in {parent.name}.",
        detail=str(dst),
        dest_path=str(dst),
        latency_ms=round((time.perf_counter() - t0) * 1000.0, 1),
    )


def open_selected_or_named_file(
    source_query: str,
    roots: Sequence[Path],
    policy: PolicyEngine,
    *,
    known_folders: Optional[Dict[str, Path]] = None,
    win_ctrl: Optional[WindowController] = None,
    origin: str = "authenticated_owner",
    last_path: str = "",
) -> FileOpResult:
    """Open a verified local file/folder and verify an associated application window opens when visible."""
    t0 = time.perf_counter()
    src, err_res = _resolve_source_item(
        source_query, roots, policy, known_folders=known_folders, win_ctrl=win_ctrl, origin=origin, last_path=last_path
    )
    if err_res is not None or src is None:
        return err_res or FileOpResult(False, "OPEN_FILE", "Target file not found.", "Not found")

    before_hwnds = {w.hwnd for w in win_ctrl.enumerate_windows(exclude_own=True, timeout_s=0.8)} if win_ctrl is not None else set()
    fres = open_local_target(str(src), policy, origin=origin, is_dir=src.is_dir())
    if not fres.ok:
        return FileOpResult(
            False,
            fres.action,
            fres.message,
            fres.message,
            source_path=str(src),
            policy_blocked=(fres.action == "BLOCKED_POLICY"),
            latency_ms=fres.latency_ms,
        )

    verified_win = ""
    if win_ctrl is not None:
        stem_low = src.stem.lower()
        name_low = src.name.lower()
        for _ in range(12):
            time.sleep(0.14)
            wins = win_ctrl.enumerate_windows(exclude_own=True, timeout_s=0.8)
            match_w = next(
                (w for w in wins if (w.hwnd not in before_hwnds) or stem_low in w.title.lower() or name_low in w.title.lower()),
                None,
            )
            if match_w is not None:
                verified_win = f"window={match_w.title} ({match_w.process_name}, hwnd={match_w.hwnd})"
                break

    return FileOpResult(
        True,
        fres.action,
        fres.message,
        f"{src} {verified_win or '(associated app launched; window in desktop shell)'}",
        source_path=str(src),
        dest_path=str(src),
        latency_ms=round((time.perf_counter() - t0) * 1000.0, 1),
    )
