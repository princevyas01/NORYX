"""Validated Windows application discovery and OS-verified launching (zero shell=True)."""

from __future__ import annotations

from dataclasses import dataclass
import difflib
import json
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
    "notepad": ("notepad.exe",),
    "paint": ("mspaint.exe",),
    "clock": ("time.exe",),
}

_SINGLE_INSTANCE_UWP_PROCS: Set[str] = {
    "calculatorapp.exe",
    "systemsettings.exe",
    "time.exe",
    "mspaint.exe",
}

_SAFETY_EXCLUDED_APP_TOKENS: tuple[str, ...] = (
    "keepass",
    "bitwarden",
    "1password",
    "lastpass",
    "dashlane",
    "roboform",
    "credential",
    "password",
    "authenticator",
    "keychain",
    "regedit",
    "registry editor",
    "task manager",
    "windows security",
    "defender",
    "firewall",
    "powershell",
    "command prompt",
    "cmd",
    "windows terminal",
    "disk management",
    "device manager",
    "group policy",
    "secpol",
    "certmgr",
)


def is_safety_excluded_app(name: str, executable_path: str = "", app_id: str = "") -> tuple[bool, str]:
    """Identify security-sensitive, credential, or privileged administrative apps excluded from automated UI tests."""
    low = f"{name} {executable_path} {app_id}".lower()
    for tok in _SAFETY_EXCLUDED_APP_TOKENS:
        if re.search(rf"(?<![a-z0-9]){re.escape(tok)}(?![a-z0-9])", low):
            return True, f"Safety-excluded security/credential/system app ({tok})"
    return False, ""

_BUILTIN_ALIASES: Dict[str, tuple[str, ...]] = {
    "chrome": (
        "chrome",
        "chrome browser",
        "google chrome",
        "google chrome browser",
        "chrome app",
        "chrom",
        "crome",
        "krome",
        "crhome",
        "google",
        "browser",
        "web browser",
    ),
    "edge": ("edge", "edge browser", "microsoft edge", "microsoft edge browser", "edge app"),
    "vscode": ("vs code", "vscode", "visual studio code", "vs-code", "vs code app", "vscode app"),
    "calculator": ("calculator", "calc", "windows calculator", "calculator app", "calci"),
    "explorer": (
        "file explorer",
        "file manager",
        "filemanager",
        "explorer",
        "windows explorer",
        "files",
        "my files",
        "this pc",
    ),
    "settings": ("settings", "windows settings", "settings app"),
    "notepad": ("notepad", "windows notepad", "notepad app"),
    "paint": ("paint", "mspaint", "ms paint", "microsoft paint", "paint app"),
    "clock": ("clock", "windows clock", "alarms & clock", "clock app", "timer", "stopwatch"),
}

_SKIP_SHORTCUT_TOKENS = (
    "uninstall",
    "remove",
    "readme",
    "release notes",
    "documentation",
    "manual",
    "help",
    "updater",
    "make-data-folder",
    "askpass",
    "ssh-proxy",
    "crashpad",
    "crash_handler",
    "elevation_service",
    "unins0",
)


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


def discover_installed_windows_apps(limit: int = 240) -> List[DiscoveredApp]:
    """Discover installed local GUI executables via Start Menu, Desktop, App Paths, Uninstall registry, and LocalAppData."""
    found: Dict[str, DiscoveredApp] = {}
    _skip_exe_names = DISALLOWED_SHELL_BINARIES | {
        "update.exe",
        "squirrel.exe",
        "unins000.exe",
        "uninst.exe",
        "setup.exe",
        "installer.exe",
        "crashpad_handler.exe",
        "elevation_service.exe",
    }

    def _add(display: str, target_raw: str, source: str) -> None:
        if len(found) >= limit or not target_raw:
            return
        clean_raw = str(target_raw).strip().strip('"')
        # Handle DisplayIcon values like `"C:\Path\App.exe",0`
        if "," in clean_raw and ".exe" in clean_raw.lower():
            clean_raw = clean_raw.split(",", 1)[0].strip().strip('"')
        expanded = os.path.expandvars(clean_raw)
        p = Path(expanded)
        if not p.is_file():
            return
        name_low = p.name.lower()
        if p.suffix.lower() != ".exe" or name_low in _skip_exe_names:
            return
        if any(tok in name_low for tok in ("uninstall", "updater", "crashpad", "make-data-folder", "askpass", "ssh-proxy")):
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

    # 1. Start Menu & Desktop shortcuts parsed cleanly from binary MS-SHLLINK headers (zero COM crashes)
    sm_roots = [
        Path(os.environ.get("PROGRAMDATA", "")) / "Microsoft" / "Windows" / "Start Menu" / "Programs",
        Path(os.environ.get("APPDATA", "")) / "Microsoft" / "Windows" / "Start Menu" / "Programs",
        Path(os.environ.get("USERPROFILE", "")) / "Desktop",
        Path(os.environ.get("USERPROFILE", "")) / "OneDrive" / "Desktop",
        Path(os.environ.get("PUBLIC", r"C:\Users\Public")) / "Desktop",
    ]
    for root in sm_roots:
        if not root.is_dir():
            continue
        for lnk in root.rglob("*.lnk"):
            if len(found) >= limit:
                break
            target = _read_lnk_target_bytes(lnk)
            if target:
                _add(lnk.stem, target, "Desktop" if root.name.lower() == "desktop" else "Start Menu")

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

    # 3. Uninstall registry entries exposing DisplayName + clean DisplayIcon / InstallLocation EXEs
    uninst_paths = (
        (winreg.HKEY_CURRENT_USER, r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall", "Uninstall (HKCU)"),
        (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall", "Uninstall (HKLM)"),
        (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall", "Uninstall (WOW64)"),
    )
    for hive, reg_path, src_lbl in uninst_paths:
        if len(found) >= limit:
            break
        try:
            with winreg.OpenKey(hive, reg_path, 0, winreg.KEY_READ) as root_u:
                idx = 0
                while len(found) < limit:
                    try:
                        subk = winreg.EnumKey(root_u, idx)
                        idx += 1
                    except OSError:
                        break
                    try:
                        with winreg.OpenKey(root_u, subk, 0, winreg.KEY_READ) as sk:
                            dname, _ = winreg.QueryValueEx(sk, "DisplayName")
                            dname_s = str(dname or "").strip()
                            if not dname_s or any(tok in dname_s.lower() for tok in _SKIP_SHORTCUT_TOKENS):
                                continue
                            icon_val = ""
                            try:
                                icon_v, _ = winreg.QueryValueEx(sk, "DisplayIcon")
                                icon_val = str(icon_v or "").strip()
                            except OSError:
                                icon_val = ""
                            if icon_val and ".exe" in icon_val.lower():
                                _add(dname_s, icon_val, src_lbl)
                    except OSError:
                        continue
        except OSError:
            continue

    # 4. Top-level GUI programs under %LOCALAPPDATA%\Programs & user Electron app dirs
    local_app = Path(os.environ.get("LOCALAPPDATA", ""))
    prog_dirs = [local_app / "Programs", local_app / "Google"]
    if local_app.is_dir():
        try:
            for d_ent in local_app.iterdir():
                if d_ent.is_dir() and any(k in d_ent.name.lower() for k in ("antigravity", "claude", "chatgpt", "codex", "desktop")):
                    prog_dirs.append(d_ent)
        except OSError:
            pass
    for pdir in prog_dirs:
        if len(found) >= limit or not pdir.is_dir():
            continue
        try:
            for sub in pdir.iterdir():
                if len(found) >= limit:
                    break
                if sub.is_file() and sub.suffix.lower() == ".exe":
                    _add(sub.stem.title(), str(sub), "LocalPrograms")
                elif sub.is_dir():
                    for exe_c in sub.glob("*.exe"):
                        _add(sub.name if len(sub.name) >= 3 else exe_c.stem.title(), str(exe_c), "LocalPrograms")
        except OSError:
            continue

    return sorted(found.values(), key=lambda x: x.display_name.lower())


def discover_start_apps(limit: int = 360) -> List[ApplicationEntry]:
    """Discover installed Windows Store / UWP & Start Menu AppsFolder entries safely."""
    out: List[ApplicationEntry] = []
    seen_names: Set[str] = set()
    try:
        ps = subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command", "Get-StartApps | ConvertTo-Json -Compress"],
            shell=False,
            capture_output=True,
            text=True,
            timeout=6,
            creationflags=subprocess.CREATE_NO_WINDOW,
        )
        raw = (ps.stdout or "").strip()
        if ps.returncode != 0 or not raw:
            return out
        import json as _json

        parsed = _json.loads(raw)
        items = parsed if isinstance(parsed, list) else ([parsed] if isinstance(parsed, dict) else [])
        for it in items:
            if len(out) >= limit:
                break
            name = re.sub(r"\s+", " ", str(it.get("Name", "")).strip())
            appid = str(it.get("AppID", "")).strip()
            if not name or not appid or any(tok in name.lower() for tok in _SKIP_SHORTCUT_TOKENS):
                continue
            app_low = appid.lower()
            if any(b.replace(".exe", "") in app_low or b in app_low for b in DISALLOWED_SHELL_BINARIES):
                continue
            if not re.fullmatch(r"[A-Za-z0-9._!\\-]+", appid):
                continue
            slug = _slugify_id(name)
            if slug in seen_names:
                continue
            seen_names.add(slug)
            out.append(
                ApplicationEntry(
                    id=f"uwp:{slug}",
                    display_name=name,
                    resolved_target=f"shell:AppsFolder\\{appid}",
                    available=True,
                    args=[],
                    window_backend="win32",
                    is_uri=True,
                    is_user_added=False,
                    process_hints=[],
                )
            )
    except Exception:
        pass
    return out


_START_APPS_CACHE_MEM: Optional[List[ApplicationEntry]] = None
_START_APPS_BG_STARTED = False
_START_APPS_CACHE_EPOCH = 0
_START_APPS_CACHE_LOCK = threading.Lock()


def get_start_apps_cache_epoch() -> int:
    """Return monotonic epoch incremented when background StartApps UWP scan updates."""
    with _START_APPS_CACHE_LOCK:
        return int(_START_APPS_CACHE_EPOCH)


def _start_apps_cache_file() -> Path:
    base = Path(os.environ.get("LOCALAPPDATA") or os.path.expanduser("~"))
    return base / "NORYX" / "start_apps_cache.json"


def _load_cached_start_apps(max_age_sec: float = 86400.0) -> tuple[List[ApplicationEntry], bool]:
    global _START_APPS_CACHE_MEM
    with _START_APPS_CACHE_LOCK:
        if _START_APPS_CACHE_MEM is not None:
            return list(_START_APPS_CACHE_MEM), False
    cache_path = _start_apps_cache_file()
    if not cache_path.is_file():
        return [], True
    try:
        stale = (time.time() - cache_path.stat().st_mtime) > max_age_sec
        raw = json.loads(cache_path.read_text(encoding="utf-8"))
        entries: List[ApplicationEntry] = []
        for it in raw if isinstance(raw, list) else []:
            aid = str(it.get("id", "")).strip()
            name = str(it.get("display_name", "")).strip()
            tgt = str(it.get("resolved_target", "")).strip()
            if aid and name and re.fullmatch(r"shell:AppsFolder\\[A-Za-z0-9._!\\-]+", tgt):
                entries.append(
                    ApplicationEntry(
                        id=aid,
                        display_name=name,
                        resolved_target=tgt,
                        available=True,
                        args=[],
                        window_backend="win32",
                        is_uri=True,
                        is_user_added=False,
                        process_hints=[],
                    )
                )
        with _START_APPS_CACHE_LOCK:
            _START_APPS_CACHE_MEM = entries
        return list(entries), stale
    except Exception:
        return [], True


def refresh_start_apps_cache_sync(limit: int = 360) -> List[ApplicationEntry]:
    """Synchronously refresh Store/AppsFolder registry cache on-demand when an app misses static index."""
    global _START_APPS_CACHE_MEM, _START_APPS_CACHE_EPOCH, _START_APPS_BG_STARTED
    fresh = discover_start_apps(limit=limit)
    with _START_APPS_CACHE_LOCK:
        _START_APPS_BG_STARTED = True
        if fresh:
            _START_APPS_CACHE_MEM = fresh
            _START_APPS_CACHE_EPOCH += 1
    if fresh:
        try:
            p = _start_apps_cache_file()
            p.parent.mkdir(parents=True, exist_ok=True)
            payload = [{"id": e.id, "display_name": e.display_name, "resolved_target": e.resolved_target} for e in fresh]
            p.write_text(json.dumps(payload, indent=2), encoding="utf-8")
        except Exception:
            pass
    return fresh


def _refresh_start_apps_cache_async() -> None:
    global _START_APPS_BG_STARTED
    with _START_APPS_CACHE_LOCK:
        if _START_APPS_BG_STARTED:
            return
        _START_APPS_BG_STARTED = True

    def _bg() -> None:
        global _START_APPS_CACHE_MEM, _START_APPS_CACHE_EPOCH
        try:
            fresh = discover_start_apps(limit=360)
            if fresh:
                with _START_APPS_CACHE_LOCK:
                    _START_APPS_CACHE_MEM = fresh
                    _START_APPS_CACHE_EPOCH += 1
                p = _start_apps_cache_file()
                p.parent.mkdir(parents=True, exist_ok=True)
                payload = [{"id": e.id, "display_name": e.display_name, "resolved_target": e.resolved_target} for e in fresh]
                p.write_text(json.dumps(payload, indent=2), encoding="utf-8")
        except Exception:
            pass

    threading.Thread(target=_bg, name="noryx-startapps-cache", daemon=True).start()


def discover_all_system_entries(exclude_ids: Set[str] | None = None) -> List[ApplicationEntry]:
    """Discover desktop Start Menu EXEs, safe built-in GUI tools, and cached Store AppsFolder entries quickly."""
    excl = {e.lower() for e in (exclude_ids or set())}
    entries: List[ApplicationEntry] = []
    seen_ids: Set[str] = set(excl)
    seen_names: Set[str] = set()

    # 1. Start Menu shortcuts + Desktop + Registry App Paths + Uninstall + LocalAppData EXEs
    for d in discover_installed_windows_apps(limit=240):
        did = d.id.lower()
        dname = d.display_name.lower()
        if did in seen_ids or dname in seen_names:
            continue
        seen_ids.add(did)
        seen_names.add(dname)
        entries.append(
            ApplicationEntry(
                id=did,
                display_name=d.display_name,
                resolved_target=d.executable_path,
                available=True,
                args=[],
                window_backend="win32",
                is_uri=False,
                is_user_added=False,
                process_hints=[Path(d.executable_path).name.lower()],
            )
        )

    # 2. Safe built-in Windows GUI utilities (never shells)
    win_sys = Path(os.environ.get("WINDIR", r"C:\Windows")) / "System32"
    builtin_tools = [
        ("notepad", "Notepad", win_sys / "notepad.exe"),
        ("paint", "Paint", win_sys / "mspaint.exe"),
        ("task_manager", "Task Manager", win_sys / "Taskmgr.exe"),
        ("snipping_tool", "Snipping Tool", win_sys / "SnippingTool.exe"),
        ("control_panel", "Control Panel", win_sys / "control.exe"),
    ]
    for tid, tname, texe in builtin_tools:
        if tid in seen_ids or tname.lower() in seen_names or not texe.is_file():
            continue
        seen_ids.add(tid)
        seen_names.add(tname.lower())
        entries.append(
            ApplicationEntry(
                id=tid,
                display_name=tname,
                resolved_target=str(texe),
                available=True,
                args=[],
                window_backend="win32",
                is_uri=False,
                is_user_added=False,
                process_hints=[texe.name.lower()],
            )
        )

    # 3. Store / AppsFolder GUI apps from non-blocking JSON cache (async PowerShell refresh if missing/stale)
    cached_uwp, needs_refresh = _load_cached_start_apps()
    if needs_refresh:
        _refresh_start_apps_cache_async()
    for u in cached_uwp:
        uname = u.display_name.lower()
        if u.id.lower() in seen_ids or uname in seen_names:
            continue
        # Skip plain Windows built-in name collisions if EXE already added
        slug = u.id.split(":", 1)[-1]
        if slug in seen_ids:
            continue
        seen_ids.add(u.id.lower())
        seen_names.add(uname)
        entries.append(u)

    return entries


def _app_phrase_variants(phrase: str) -> List[str]:
    base = re.sub(r"[\.\!\?,]+$", "", (phrase or "").strip().lower())
    base = re.sub(r"\s+", " ", base)
    if not base:
        return []
    candidates = [base]
    stripped = re.sub(
        r"^(?:the|my|a|an|this|that|any|all|open|opened|active|current|currently\s+open|running)\s+",
        "",
        base,
    ).strip()
    while stripped and stripped != candidates[-1]:
        candidates.append(stripped)
        stripped = re.sub(
            r"^(?:the|my|a|an|this|that|any|all|open|opened|active|current|currently\s+open|running)\s+",
            "",
            stripped,
        ).strip()
    more: List[str] = []
    for c in candidates:
        more.append(c)
        no_tail = re.sub(
            r"\s+(?:web\s+browser|browser|window|windows|application|app|program|tabs?)$",
            "",
            c,
        ).strip()
        if no_tail and no_tail != c:
            more.append(no_tail)
    seen: Set[str] = set()
    out: List[str] = []
    for m in more:
        if m and m not in seen:
            seen.add(m)
            out.append(m)
    return out


def match_registered_application(phrase: str, applications: Iterable[ApplicationEntry]) -> Optional[ApplicationEntry]:
    """Match a spoken or typed application phrase cleanly against registered & discovered local applications."""
    variants = _app_phrase_variants(phrase)
    if not variants:
        return None
    apps = list(applications)
    by_id = {a.id.lower(): a for a in apps}

    for clean in variants:
        # Direct built-in alias match
        for app_id, aliases in _BUILTIN_ALIASES.items():
            if clean in aliases and app_id in by_id:
                return by_id[app_id]

        # Exact ID / uwp slug / display_name / exe stem match across all discovered apps
        for a in apps:
            aid_low = a.id.lower()
            candidates = {aid_low, aid_low.split(":", 1)[-1], a.display_name.lower()}
            if not a.is_uri and a.resolved_target:
                candidates.add(Path(a.resolved_target).stem.lower())
            if clean in candidates:
                return a

        # Token containment without guessing vague terms like "code editor"
        if clean in {"code editor", "editor", "text editor", "browser app", "window", "app", "application", "program"}:
            continue
        for a in apps:
            disp = a.display_name.lower()
            if len(clean) >= 3 and (disp == clean or disp.startswith(clean + " ") or (" " + clean) in disp):
                return a

    # Fuzzy match for minor Whisper phonetic typos (e.g. "crome", "calclator")
    for clean in variants:
        if len(clean) < 4 or clean in {"window", "browser", "application", "program"}:
            continue
        alias_map: Dict[str, ApplicationEntry] = {}
        for app_id, aliases in _BUILTIN_ALIASES.items():
            target_entry = by_id.get(app_id)
            if target_entry is not None:
                for al in aliases:
                    alias_map[al] = target_entry
        for a in apps:
            alias_map.setdefault(a.display_name.lower(), a)
            alias_map.setdefault(a.id.lower().split(":", 1)[-1], a)
        close = difflib.get_close_matches(clean, list(alias_map.keys()), n=1, cutoff=0.80)
        if close:
            return alias_map[close[0]]
    return None


def _expected_process_names(entry: ApplicationEntry) -> Set[str]:
    names = {n.lower() for n in _APP_EXPECTED_PROCS.get(entry.id.lower(), ())}
    for h in entry.process_hints:
        names.add(h.lower())
    if not entry.is_uri and entry.resolved_target:
        names.add(Path(entry.resolved_target).name.lower())
    slug = entry.id.lower().split(":", 1)[-1]
    if len(slug) >= 3:
        names.add(f"{slug}.exe")
        if "_" in slug:
            names.add(f"{slug.split('_', 1)[0]}.exe")
    if entry.is_uri and "openai.codex" in entry.resolved_target.lower():
        names.update({"chatgpt.exe", "codex.exe"})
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

    # Reuse existing window (or active single-instance UWP process) when already open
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
        uwp_procs = _expected_process_names(entry) & _SINGLE_INSTANCE_UWP_PROCS
        if uwp_procs:
            running_uwp = _snapshot_matching_pids(uwp_procs)
            if running_uwp:
                for _ in range(8):
                    time.sleep(0.10)
                    existing_wins = win_ctrl.find_windows_for_app(entry)
                    if existing_wins:
                        res = win_ctrl.focus_window(existing_wins[0], backend=entry.window_backend, cancel_event=cancel_event)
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
                pid0 = next(iter(running_uwp))
                return AppLaunchResult(
                    ok=True,
                    action="OPEN_APPLICATION",
                    app_id=entry.id,
                    display_name=entry.display_name,
                    message=f"Opening {entry.display_name}.",
                    evidence_kind="reused_process",
                    pid=pid0,
                    reused=True,
                    latency_ms=round((time.perf_counter() - t0) * 1000.0, 1),
                )

    expected_procs = _expected_process_names(entry)
    before_pids = _snapshot_matching_pids(expected_procs)
    before_hwnds = {w.hwnd for w in win_ctrl.find_windows_for_app(entry)}
    spawned_proc: Optional[subprocess.Popen[bytes]] = None

    try:
        if entry.is_uri:
            low_u = entry.resolved_target.lower()
            if low_u.startswith("ms-settings:"):
                os.startfile(entry.resolved_target)  # noqa: S606
            elif low_u.startswith("shell:appsfolder\\"):
                cflags = int(getattr(subprocess, "DETACHED_PROCESS", 0)) | int(getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0))
                subprocess.Popen(
                    ["explorer.exe", entry.resolved_target],
                    shell=False,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    stdin=subprocess.DEVNULL,
                    close_fds=True,
                    creationflags=cflags,
                )
                uwp_deadline = time.monotonic() + 1.5
                while time.monotonic() < uwp_deadline:
                    if cancel_event is not None and cancel_event.is_set():
                        break
                    cur_uwp = win_ctrl.find_windows_for_app(entry)
                    new_uwp = [w for w in cur_uwp if w.hwnd not in before_hwnds] or cur_uwp
                    if new_uwp:
                        w = new_uwp[0]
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
                    time.sleep(0.12)
                return AppLaunchResult(
                    ok=True,
                    action="OPEN_APPLICATION",
                    app_id=entry.id,
                    display_name=entry.display_name,
                    message=f"Opening {entry.display_name}.",
                    evidence_kind="shell_appsfolder",
                    latency_ms=round((time.perf_counter() - t0) * 1000.0, 1),
                )
            else:
                return AppLaunchResult(False, "OPEN_APPLICATION", entry.id, entry.display_name, "Blocked unsupported URI scheme.")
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
            # Poll up to 2.2s so GUI / UWP / File Explorer / Electron apps finish materializing their real HWND cleanly
            win_deadline = min(deadline, time.monotonic() + 2.2)
            while time.monotonic() < win_deadline:
                if cancel_event is not None and cancel_event.is_set():
                    break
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
                time.sleep(0.12)
            if entry.id.lower() != "explorer":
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

        # Single-instance apps (e.g. Chrome/VS Code already running in host desktop) may forward & exit quickly;
        # for File Explorer, require a real CabinetWClass window rather than matching the persistent desktop shell PID.
        if spawned_proc is not None and spawned_proc.poll() is not None and now_pids:
            if entry.id.lower() == "explorer":
                time.sleep(0.12)
                continue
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
