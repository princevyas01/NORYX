"""Validated Windows application discovery and OS-verified launching (zero shell=True)."""

from __future__ import annotations

from dataclasses import dataclass
import os
from pathlib import Path
import re
import struct
import subprocess
import threading
import time
from typing import Dict, Iterable, List, Optional, Set
import winreg

import psutil

from app.automation.window_controller import WindowController
from app.core.configuration import ApplicationEntry
from app.security.policy_engine import DISALLOWED_SHELL_BINARIES, PermissionRequest, PolicyEngine


_APP_EXPECTED_PROCS: Dict[str, tuple[str, ...]] = {
    "chrome": ("chrome.exe",),
    "edge": ("msedge.exe",),
    "vscode": ("code.exe",),
    "calculator": ("calculatorapp.exe", "calc.exe", "applicationframehost.exe"),
    "explorer": ("explorer.exe",),
    "settings": ("systemsettings.exe",),
}

_BUILTIN_ALIASES: Dict[str, tuple[str, ...]] = {
    "chrome": ("chrome", "google chrome", "browser", "web browser"),
    "edge": ("edge", "microsoft edge"),
    "vscode": ("vs code", "vscode", "visual studio code", "vs-code"),
    "calculator": ("calculator", "calc", "windows calculator"),
    "explorer": ("file explorer", "explorer", "windows explorer"),
    "settings": ("settings", "windows settings"),
}

_SKIP_SHORTCUT_TOKENS = ("uninstall", "remove", "readme", "release notes", "documentation", "manual", "help", "updater")


@dataclass(frozen=True)
class DiscoveredApp:
    """Windows application discovered from Start Menu shortcuts or App Paths registry."""

    id: str
    display_name: str
    executable_path: str
    source: str


@dataclass(frozen=True)
class AppLaunchResult:
    """Verified application launch outcome backed by real window or process evidence."""

    ok: bool
    action: str
    app_id: str
    display_name: str
    message: str
    evidence_kind: str = ""  # window | reused_window | process | none
    hwnd: int = 0
    pid: int = 0
    window_title: str = ""
    reused: bool = False
    cancelled: bool = False
    latency_ms: float = 0.0


def _slugify_id(name: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "_", (name or "").strip().lower()).strip("_")
    return slug or "app"


def _read_lnk_target_bytes(lnk_path: Path) -> str:
    """Safely extract target executable path from a Windows .lnk binary without COM/WScript extensions."""
    try:
        data = lnk_path.read_bytes()
    except OSError:
        return ""
    if len(data) < 0x4C or data[:4] != b"\x4c\x00\x00\x00":
        return ""
    flags = struct.unpack_from("<I", data, 0x14)[0]
    pos = 0x4C
    if flags & 0x01:  # HasLinkTargetIDList
        if pos + 2 > len(data):
            return ""
        id_len = struct.unpack_from("<H", data, pos)[0]
        pos += 2 + id_len
    if flags & 0x02:  # HasLinkInfo
        if pos + 20 > len(data):
            return ""
        _info_size, _hdr_size, info_flags, _, lbp_off = struct.unpack_from("<IIIII", data, pos)
        if (info_flags & 0x01) and lbp_off > 0 and pos + lbp_off < len(data):
            end = data.find(b"\x00", pos + lbp_off)
            if end != -1:
                return data[pos + lbp_off : end].decode("mbcs", errors="ignore")
    return ""


def discover_installed_windows_apps(limit: int = 80) -> List[DiscoveredApp]:
    """Discover installed local GUI executables via Windows Start Menu shortcuts and App Paths registry."""
    found: Dict[str, DiscoveredApp] = {}

    def _add(display: str, target_raw: str, source: str) -> None:
        if len(found) >= limit or not target_raw:
            return
        expanded = os.path.expandvars(target_raw.strip().strip('"'))
        p = Path(expanded)
        if not p.is_file():
            return
        name_low = p.name.lower()
        if p.suffix.lower() != ".exe" or name_low in DISALLOWED_SHELL_BINARIES:
            return
        disp_clean = re.sub(r"\s+", " ", display).strip()
        if not disp_clean or any(tok in disp_clean.lower() for tok in _SKIP_SHORTCUT_TOKENS):
            return
        key = str(p).lower()
        if key not in found:
            found[key] = DiscoveredApp(
                id=_slugify_id(disp_clean),
                display_name=disp_clean,
                executable_path=str(p),
                source=source,
            )

    # 1. Start Menu shortcuts parsed cleanly from binary MS-SHLLINK headers (zero COM crashes)
    sm_roots = [
        Path(os.environ.get("PROGRAMDATA", "")) / "Microsoft" / "Windows" / "Start Menu" / "Programs",
        Path(os.environ.get("APPDATA", "")) / "Microsoft" / "Windows" / "Start Menu" / "Programs",
    ]
    for root in sm_roots:
        if not root.is_dir():
            continue
        for lnk in root.rglob("*.lnk"):
            if len(found) >= limit:
                break
            target = _read_lnk_target_bytes(lnk)
            if target:
                _add(lnk.stem, target, "Start Menu")

    # 2. Windows App Paths registry keys
    subkey_base = r"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths"
    for hive, hive_name in ((winreg.HKEY_CURRENT_USER, "Registry (HKCU)"), (winreg.HKEY_LOCAL_MACHINE, "Registry (HKLM)")):
        try:
            with winreg.OpenKey(hive, subkey_base, 0, winreg.KEY_READ) as root_k:
                i = 0
                while len(found) < limit:
                    try:
                        subname = winreg.EnumKey(root_k, i)
                        i += 1
                    except OSError:
                        break
                    try:
                        with winreg.OpenKey(root_k, subname, 0, winreg.KEY_READ) as sk:
                            val, _ = winreg.QueryValueEx(sk, "")
                            _add(Path(subname).stem.title(), str(val), hive_name)
                    except OSError:
                        continue
        except OSError:
            continue

    return sorted(found.values(), key=lambda x: x.display_name.lower())


def match_registered_application(phrase: str, applications: Iterable[ApplicationEntry]) -> Optional[ApplicationEntry]:
    """Match a spoken or typed application phrase strictly against registered local applications."""
    clean = re.sub(r"[\.\!\?,]+$", "", (phrase or "").strip().lower())
    clean = re.sub(r"^(?:the|my)\s+", "", clean).strip()
    if not clean:
        return None
    apps = list(applications)
    by_id = {a.id.lower(): a for a in apps}

    # Direct built-in alias match
    for app_id, aliases in _BUILTIN_ALIASES.items():
        if clean in aliases and app_id in by_id:
            return by_id[app_id]

    # Exact ID / display_name / exe stem match across user-added & built-in apps
    for a in apps:
        candidates = {a.id.lower(), a.display_name.lower()}
        if not a.is_uri and a.resolved_target:
            candidates.add(Path(a.resolved_target).stem.lower())
        if clean in candidates:
            return a

    # Token containment (e.g. "wordpad" -> "Windows WordPad") without guessing vague terms like "code editor"
    if clean in {"code editor", "editor", "text editor", "browser app"}:
        return None
    for a in apps:
        disp = a.display_name.lower()
        if len(clean) >= 3 and (disp == clean or disp.startswith(clean + " ") or (" " + clean) in disp):
            return a
    return None


def _expected_process_names(entry: ApplicationEntry) -> Set[str]:
    names = {n.lower() for n in _APP_EXPECTED_PROCS.get(entry.id.lower(), ())}
    for h in entry.process_hints:
        names.add(h.lower())
    if not entry.is_uri and entry.resolved_target:
        names.add(Path(entry.resolved_target).name.lower())
    return names


def _snapshot_matching_pids(proc_names: Set[str]) -> Dict[int, str]:
    out: Dict[int, str] = {}
    for p in psutil.process_iter(["pid", "name"]):
        try:
            nm = (p.info.get("name") or "").lower()
            if nm in proc_names:
                out[int(p.info["pid"])] = p.info.get("name") or nm
        except Exception:
            continue
    return out


def launch_verified_application(
    entry: ApplicationEntry,
    policy: PolicyEngine,
    win_ctrl: WindowController,
    *,
    origin: str = "authenticated_owner",
    raw_utterance: str = "",
    reuse_existing: bool = True,
    timeout_seconds: float = 6.0,
    cancel_event: Optional[threading.Event] = None,
) -> AppLaunchResult:
    """Authorize, reuse or launch cleanly without shell=True, and verify OS window or process."""
    t0 = time.perf_counter()
    decision = policy.authorize(
        PermissionRequest(
            action="OPEN_APPLICATION",
            target=entry.id,
            raw_utterance=raw_utterance,
            origin=origin,
        )
    )
    if not decision.allowed:
        return AppLaunchResult(
            ok=False,
            action="OPEN_APPLICATION",
            app_id=entry.id,
            display_name=entry.display_name,
            message=decision.reason,
            evidence_kind="none",
            latency_ms=round((time.perf_counter() - t0) * 1000.0, 1),
        )

    # Reuse existing window when already open and appropriate
    if reuse_existing:
        existing_wins = win_ctrl.find_windows_for_app(entry)
        if existing_wins:
            res = win_ctrl.focus_window(existing_wins[0], backend=entry.window_backend, cancel_event=cancel_event)
            if res.ok:
                return AppLaunchResult(
                    ok=True,
                    action="OPEN_APPLICATION",
                    app_id=entry.id,
                    display_name=entry.display_name,
                    message=f"Opening {entry.display_name}.",
                    evidence_kind="reused_window",
                    hwnd=existing_wins[0].hwnd,
                    pid=existing_wins[0].pid,
                    window_title=existing_wins[0].title,
                    reused=True,
                    latency_ms=round((time.perf_counter() - t0) * 1000.0, 1),
                )

    expected_procs = _expected_process_names(entry)
    before_pids = _snapshot_matching_pids(expected_procs)
    before_hwnds = {w.hwnd for w in win_ctrl.find_windows_for_app(entry)}
    spawned_proc: Optional[subprocess.Popen[bytes]] = None

    try:
        if entry.is_uri:
            if not entry.resolved_target.lower().startswith("ms-settings:"):
                return AppLaunchResult(False, "OPEN_APPLICATION", entry.id, entry.display_name, "Blocked unsupported URI scheme.")
            os.startfile(entry.resolved_target)  # noqa: S606
        else:
            cmd = [os.path.expandvars(entry.resolved_target), *list(entry.args or [])]
            cflags = int(getattr(subprocess, "DETACHED_PROCESS", 0)) | int(getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0))
            spawned_proc = subprocess.Popen(
                cmd,
                shell=False,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                stdin=subprocess.DEVNULL,
                close_fds=True,
                creationflags=cflags,
            )
    except Exception as exc:
        return AppLaunchResult(
            ok=False,
            action="OPEN_APPLICATION",
            app_id=entry.id,
            display_name=entry.display_name,
            message=f"Failed to launch {entry.display_name}: {exc}",
            latency_ms=round((time.perf_counter() - t0) * 1000.0, 1),
        )

    # Poll until OS window OR live matching process confirms genuine launch
    deadline = time.monotonic() + max(1.0, float(timeout_seconds))
    while time.monotonic() < deadline:
        if cancel_event is not None and cancel_event.is_set():
            return AppLaunchResult(
                ok=False,
                action="OPEN_APPLICATION",
                app_id=entry.id,
                display_name=entry.display_name,
                message=f"Opening {entry.display_name} cancelled.",
                cancelled=True,
                latency_ms=round((time.perf_counter() - t0) * 1000.0, 1),
            )

        cur_wins = win_ctrl.find_windows_for_app(entry)
        new_wins = [w for w in cur_wins if w.hwnd not in before_hwnds]
        if new_wins:
            w = new_wins[0]
            return AppLaunchResult(
                ok=True,
                action="OPEN_APPLICATION",
                app_id=entry.id,
                display_name=entry.display_name,
                message=f"Opening {entry.display_name}.",
                evidence_kind="window",
                hwnd=w.hwnd,
                pid=w.pid,
                window_title=w.title,
                latency_ms=round((time.perf_counter() - t0) * 1000.0, 1),
            )

        now_pids = _snapshot_matching_pids(expected_procs)
        new_pids = [pid for pid in now_pids if pid not in before_pids]
        if new_pids:
            # Give UWP / Electron a brief 250ms beat to also materialize its HWND if available
            time.sleep(0.25)
            cur_wins = win_ctrl.find_windows_for_app(entry)
            new_wins = [w for w in cur_wins if w.hwnd not in before_hwnds]
            if new_wins:
                w = new_wins[0]
                return AppLaunchResult(
                    ok=True,
                    action="OPEN_APPLICATION",
                    app_id=entry.id,
                    display_name=entry.display_name,
                    message=f"Opening {entry.display_name}.",
                    evidence_kind="window",
                    hwnd=w.hwnd,
                    pid=w.pid,
                    window_title=w.title,
                    latency_ms=round((time.perf_counter() - t0) * 1000.0, 1),
                )
            pid0 = new_pids[0]
            return AppLaunchResult(
                ok=True,
                action="OPEN_APPLICATION",
                app_id=entry.id,
                display_name=entry.display_name,
                message=f"Opening {entry.display_name}.",
                evidence_kind="process",
                pid=pid0,
                latency_ms=round((time.perf_counter() - t0) * 1000.0, 1),
            )

        # Single-instance apps (e.g. Chrome/VS Code already running in host desktop) may forward & exit quickly
        if spawned_proc is not None and spawned_proc.poll() is not None and now_pids:
            pid0 = next(iter(now_pids))
            return AppLaunchResult(
                ok=True,
                action="OPEN_APPLICATION",
                app_id=entry.id,
                display_name=entry.display_name,
                message=f"Opening {entry.display_name}.",
                evidence_kind="process",
                pid=pid0,
                reused=True,
                latency_ms=round((time.perf_counter() - t0) * 1000.0, 1),
            )

        time.sleep(0.08)

    if spawned_proc is not None and spawned_proc.poll() is None:
        return AppLaunchResult(
            ok=True,
            action="OPEN_APPLICATION",
            app_id=entry.id,
            display_name=entry.display_name,
            message=f"Opening {entry.display_name}.",
            evidence_kind="process",
            pid=spawned_proc.pid,
            latency_ms=round((time.perf_counter() - t0) * 1000.0, 1),
        )

    return AppLaunchResult(
        ok=False,
        action="OPEN_APPLICATION",
        app_id=entry.id,
        display_name=entry.display_name,
        message=f"Could not verify that {entry.display_name} started cleanly.",
        evidence_kind="none",
        latency_ms=round((time.perf_counter() - t0) * 1000.0, 1),
    )
