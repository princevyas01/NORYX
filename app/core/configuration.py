"""Local configuration management for NORYX."""

from __future__ import annotations

from dataclasses import dataclass
import ctypes
import ctypes.wintypes as wt
import ipaddress
import json
import os
from pathlib import Path
import shutil
from typing import Any, Dict, List
from urllib.parse import urlparse

from app.core.paths import get_local_data_dir, get_project_root
from app.security.network_guard import validate_loopback_destination


LOOPBACK_HOSTNAMES = frozenset({"localhost", "127.0.0.1", "::1"})

_KNOWN_FOLDER_GUIDS = (
    ("Desktop", "{B4BFCC3A-DB2C-424C-B029-7FE99A87C641}"),
    ("Documents", "{FDD39AD0-238F-46AF-ADB4-6C85480369C7}"),
    ("Downloads", "{374DE290-123F-4565-9164-39C4925E467B}"),
    ("Pictures", "{33E28130-4E1E-4676-835A-98395C3BC3BB}"),
    ("Music", "{4BD8D571-6D19-48D3-BE97-422220080E43}"),
    ("Videos", "{18989B1D-99B5-455B-841C-AB7C74E4DDFC}"),
)


def resolve_known_windows_folders() -> Dict[str, Path]:
    """Resolve Desktop, Documents, and Downloads cleanly via Windows SHGetKnownFolderPath."""
    out: Dict[str, Path] = {}
    try:
        shell32 = ctypes.WinDLL("shell32", use_last_error=True)
        ole32 = ctypes.WinDLL("ole32", use_last_error=True)

        class _GUID(ctypes.Structure):
            _fields_ = [
                ("Data1", wt.DWORD),
                ("Data2", wt.WORD),
                ("Data3", wt.WORD),
                ("Data4", ctypes.c_ubyte * 8),
            ]

        for label, guid_str in _KNOWN_FOLDER_GUIDS:
            guid = _GUID()
            if ole32.IIDFromString(guid_str, ctypes.byref(guid)) != 0:
                continue
            p_path = ctypes.c_wchar_p()
            hr = shell32.SHGetKnownFolderPath(ctypes.byref(guid), 0, None, ctypes.byref(p_path))
            if hr == 0 and p_path.value:
                p = Path(p_path.value)
                if p.is_dir():
                    out[label] = p
                ole32.CoTaskMemFree(p_path)
    except Exception:
        pass

    home = Path.home()
    fallbacks = {
        "Desktop": [home / "Desktop", home / "OneDrive" / "Desktop"],
        "Documents": [home / "Documents", home / "OneDrive" / "Documents"],
        "Downloads": [home / "Downloads"],
        "Pictures": [home / "Pictures", home / "OneDrive" / "Pictures"],
        "Music": [home / "Music"],
        "Videos": [home / "Videos"],
    }
    for label, cands in fallbacks.items():
        if label not in out:
            for c in cands:
                if c.is_dir():
                    out[label] = c
                    break
    return out


def is_loopback_url(url: str) -> bool:
    """Validate that a URL uses http/https and resolves strictly to loopback."""
    parsed = urlparse(url.strip())
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        return False
    host = parsed.hostname.lower().strip("[]")
    if host in LOOPBACK_HOSTNAMES:
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


@dataclass(frozen=True)
class ApplicationEntry:
    """Validated entry from the local Windows application registry."""

    id: str
    display_name: str
    resolved_target: str
    available: bool
    args: List[str]
    window_backend: str
    is_uri: bool = False
    is_user_added: bool = False
    process_hints: List[str] = None  # type: ignore[assignment]

    def __post_init__(self) -> None:
        if self.process_hints is None:
            object.__setattr__(self, "process_hints", [])


@dataclass(frozen=True)
class LocalAiDestination:
    """Validated local-only AI application endpoint strictly restricted to loopback."""

    id: str
    name: str
    base_url: str
    mode: str = "playwright_dom"  # playwright_dom | local_api
    upload_path: str = "/upload"
    permitted_paths: List[str] = None  # type: ignore[assignment]
    file_input_selector: str = "input[type='file']"
    submit_selector: str = "button[type='submit']"
    confirm_selector: str = "#upload-status"
    offline_verified: bool = False
    no_cloud_plugins: bool = False
    no_external_sync: bool = False
    enabled: bool = False
    notes: str = ""
    quarantine_reason: str = ""
    is_user_added: bool = True

    def __post_init__(self) -> None:
        if self.permitted_paths is None:
            object.__setattr__(self, "permitted_paths", ["/", self.upload_path or "/upload"])


class ConfigManager:
    """Loads defaults, application registry, permitted search roots, and loopback destinations."""

    def __init__(self, project_root: Path | None = None) -> None:
        self.project_root = project_root or get_project_root()
        self.config_dir = self.project_root / "config"
        self.local_data_dir = get_local_data_dir(self.project_root)
        self.user_apps_path = self.local_data_dir / "applications_user.json"
        self.user_roots_path = self.local_data_dir / "file_search_roots.json"
        self.user_destinations_path = self.local_data_dir / "local_destinations_user.json"
        self.defaults: Dict[str, Any] = {}
        self.applications: List[ApplicationEntry] = []
        self._discovered_apps: Optional[List[ApplicationEntry]] = None
        self._discovered_epoch: int = -1
        self.search_roots: List[Path] = []
        self.known_folders: Dict[str, Path] = {}
        self.local_destinations: Dict[str, Any] = {}
        self.registered_ai_destinations: List[LocalAiDestination] = []
        self.reload()

    def reload(self) -> None:
        self.defaults = self._read_json(self.config_dir / "defaults.json")
        apps_raw = self._read_json(self.config_dir / "applications.json")
        user_apps = self._read_json(self.user_apps_path)
        removed_ids = {str(x).lower() for x in user_apps.get("removed_ids", [])}

        merged_items: List[tuple[Dict[str, Any], bool]] = [
            (item, False)
            for item in apps_raw.get("applications", [])
            if str(item.get("id", "")).lower() not in removed_ids
        ]
        seen_ids = {str(item.get("id", "")).lower() for item, _ in merged_items}
        for uitem in user_apps.get("added", []):
            uid = str(uitem.get("id", "")).lower()
            if uid and uid not in removed_ids and uid not in seen_ids:
                merged_items.append((uitem, True))
                seen_ids.add(uid)

        self.applications = [
            self._resolve_application(item, user_added=is_u)
            for item, is_u in merged_items
        ]
        self._discovered_apps = None
        self.known_folders = resolve_known_windows_folders()
        self.search_roots = self._load_search_roots()
        dest_raw = self._read_json(self.config_dir / "local_destinations.json")
        self.local_destinations = self._validate_destinations(dest_raw)
        user_dest_raw = self._read_json(self.user_destinations_path)
        combined = list(self.local_destinations.get("destinations", [])) + list(user_dest_raw.get("destinations", []))
        self.registered_ai_destinations = [self._build_destination(item) for item in combined]

    @property
    def all_applications(self) -> List[ApplicationEntry]:
        """Return curated/user applications merged dynamically with discovered Windows apps."""
        from app.automation.app_launcher import discover_all_system_entries, get_start_apps_cache_epoch

        cur_epoch = get_start_apps_cache_epoch()
        if self._discovered_apps is None or self._discovered_epoch != cur_epoch:
            curated_ids = {a.id.lower() for a in self.applications}
            self._discovered_apps = discover_all_system_entries(exclude_ids=curated_ids)
            self._discovered_epoch = cur_epoch
        return list(self.applications) + list(self._discovered_apps)

    def refresh_discovered_applications(self) -> List[ApplicationEntry]:
        """Rescan Start Menu / Windows app registry so newly installed apps launch without restarting NORYX."""
        self._discovered_apps = None
        return self.all_applications

    def _default_search_roots(self) -> List[Path]:
        roots: List[Path] = []
        for label in ("Desktop", "Documents", "Downloads", "Pictures", "Music", "Videos"):
            p = self.known_folders.get(label)
            if p is not None and p.is_dir():
                roots.append(p.resolve())
        one_drive = Path.home() / "OneDrive"
        if one_drive.is_dir():
            roots.append(one_drive.resolve())
        for sub_name in ("Projects", "Work", "Workspace", "Study", "Notes", "Books"):
            sub_p = Path.home() / sub_name
            if sub_p.is_dir():
                roots.append(sub_p.resolve())
        for raw in self.defaults.get("files", {}).get("permitted_search_roots", []):
            p = Path(os.path.expandvars(str(raw)))
            if p.is_dir():
                roots.append(p.resolve())
        if self.project_root.is_dir():
            roots.append(self.project_root.resolve())
        dedup: List[Path] = []
        seen: set[str] = set()
        for r in roots:
            key = str(r).lower()
            if key not in seen:
                seen.add(key)
                dedup.append(r)
        return dedup

    def _load_search_roots(self) -> List[Path]:
        if self.user_roots_path.is_file():
            raw = self._read_json(self.user_roots_path)
            saved = raw.get("roots")
            if isinstance(saved, list):
                out: List[Path] = []
                for item in saved:
                    p = Path(os.path.expandvars(str(item)))
                    if p.is_dir():
                        out.append(p.resolve())
                if out:
                    return out
        return self._default_search_roots()

    def _save_search_roots(self) -> None:
        self.local_data_dir.mkdir(parents=True, exist_ok=True)
        tmp = self.user_roots_path.with_suffix(".tmp")
        tmp.write_text(json.dumps({"roots": [str(r) for r in self.search_roots]}, indent=2), encoding="utf-8")
        os.replace(tmp, self.user_roots_path)

    def add_search_root(self, folder_path: str) -> tuple[bool, str]:
        p = Path(os.path.expandvars((folder_path or "").strip())).resolve(strict=False)
        if not p.is_dir():
            return False, f"Folder does not exist: {folder_path}"
        if any(str(existing).lower() == str(p).lower() for existing in self.search_roots):
            return True, f"Folder already permitted: {p}"
        self.search_roots.append(p)
        self._save_search_roots()
        return True, f"Added permitted folder: {p}"

    def remove_search_root(self, folder_path: str) -> bool:
        target = str(Path(os.path.expandvars(folder_path)).resolve(strict=False)).lower()
        before = len(self.search_roots)
        self.search_roots = [r for r in self.search_roots if str(r).lower() != target]
        if len(self.search_roots) != before:
            self._save_search_roots()
            return True
        return False

    def add_user_application(
        self,
        *,
        app_id: str,
        display_name: str,
        executable_path: str,
        window_backend: str = "uia",
        args: List[str] | None = None,
    ) -> tuple[bool, str]:
        clean_id = "".join(ch if ch.isalnum() or ch in {"_", "-"} else "_" for ch in app_id.strip().lower()).strip("_")
        exe = os.path.expandvars((executable_path or "").strip())
        if not clean_id or not display_name.strip():
            return False, "Application ID and display name are required."
        if not os.path.isfile(exe):
            return False, f"Executable not found: {exe}"
        exe_name = Path(exe).name.lower()
        if exe_name in {"cmd.exe", "powershell.exe", "pwsh.exe", "wscript.exe", "cscript.exe", "mshta.exe"} or exe_name.endswith((".bat", ".cmd", ".ps1", ".vbs")):
            return False, f"Shell or script host '{exe_name}' cannot be registered."

        raw = self._read_json(self.user_apps_path)
        added = [x for x in raw.get("added", []) if str(x.get("id", "")).lower() != clean_id]
        removed = [x for x in raw.get("removed_ids", []) if str(x).lower() != clean_id]
        added.append({
            "id": clean_id,
            "display_name": display_name.strip(),
            "candidate_paths": [exe],
            "which_names": [],
            "args": list(args or []),
            "window_backend": window_backend if window_backend in {"uia", "win32"} else "uia",
            "process_hints": [exe_name],
        })
        self.local_data_dir.mkdir(parents=True, exist_ok=True)
        tmp = self.user_apps_path.with_suffix(".tmp")
        tmp.write_text(json.dumps({"added": added, "removed_ids": removed}, indent=2), encoding="utf-8")
        os.replace(tmp, self.user_apps_path)
        self.reload()
        return True, f"Registered {display_name.strip()} ({clean_id})."

    def remove_user_application(self, app_id: str) -> bool:
        target_id = (app_id or "").strip().lower()
        if not target_id:
            return False
        raw = self._read_json(self.user_apps_path)
        added = list(raw.get("added", []))
        removed = set(str(x).lower() for x in raw.get("removed_ids", []))
        new_added = [x for x in added if str(x.get("id", "")).lower() != target_id]
        changed = len(new_added) != len(added)
        if any(a.id.lower() == target_id and not a.is_user_added for a in self.applications):
            removed.add(target_id)
            changed = True
        if changed:
            self.local_data_dir.mkdir(parents=True, exist_ok=True)
            tmp = self.user_apps_path.with_suffix(".tmp")
            tmp.write_text(json.dumps({"added": new_added, "removed_ids": sorted(removed)}, indent=2), encoding="utf-8")
            os.replace(tmp, self.user_apps_path)
            self.reload()
        return changed

    @staticmethod
    def _read_json(path: Path) -> Dict[str, Any]:
        if not path.is_file():
            return {}
        with path.open("r", encoding="utf-8") as handle:
            data = json.load(handle)
        return data if isinstance(data, dict) else {}

    @staticmethod
    def _resolve_application(item: Dict[str, Any], *, user_added: bool = False) -> ApplicationEntry:
        app_id = str(item.get("id", "")).strip()
        display_name = str(item.get("display_name", app_id))
        args = [str(a) for a in item.get("args", [])]
        backend = str(item.get("window_backend", "uia"))
        hints = [str(h) for h in item.get("process_hints", [])]

        uri_target = item.get("uri_target")
        if uri_target:
            return ApplicationEntry(
                id=app_id,
                display_name=display_name,
                resolved_target=str(uri_target),
                available=True,
                args=args,
                window_backend=backend,
                is_uri=True,
                is_user_added=user_added,
                process_hints=hints,
            )

        for candidate in item.get("candidate_paths", []):
            expanded = os.path.expandvars(str(candidate))
            if os.path.isfile(expanded):
                return ApplicationEntry(
                    id=app_id,
                    display_name=display_name,
                    resolved_target=expanded,
                    available=True,
                    args=args,
                    window_backend=backend,
                    is_user_added=user_added,
                    process_hints=hints or [Path(expanded).name],
                )

        for cmd in item.get("which_names", []):
            found = shutil.which(str(cmd))
            if found and Path(found).suffix.lower() not in {".cmd", ".bat", ".vbs", ".ps1"}:
                return ApplicationEntry(
                    id=app_id,
                    display_name=display_name,
                    resolved_target=found,
                    available=True,
                    args=args,
                    window_backend=backend,
                    is_user_added=user_added,
                    process_hints=hints or [Path(found).name],
                )

        return ApplicationEntry(
            id=app_id,
            display_name=display_name,
            resolved_target="Not found on system",
            available=False,
            args=args,
            window_backend=backend,
            is_user_added=user_added,
            process_hints=hints,
        )

    @staticmethod
    def _validate_destinations(raw: Dict[str, Any]) -> Dict[str, Any]:
        valid_dests = []
        for dest in raw.get("destinations", []):
            url = str(dest.get("url", dest.get("base_url", "")))
            if is_loopback_url(url) and validate_loopback_destination(url, permitted_paths=None).ok:
                valid_dests.append(dest)
        result = dict(raw)
        result["destinations"] = valid_dests
        return result

    @staticmethod
    def _build_destination(item: Dict[str, Any]) -> LocalAiDestination:
        base_url = str(item.get("base_url", item.get("url", ""))).strip()
        upload_path = str(item.get("upload_path", "/upload")).strip() or "/upload"
        if not upload_path.startswith("/"):
            upload_path = "/" + upload_path
        perm_paths = [str(p) for p in item.get("permitted_paths", ["/", upload_path])]
        off_ok = bool(item.get("offline_verified", False))
        no_plug = bool(item.get("no_cloud_plugins", False))
        no_sync = bool(item.get("no_external_sync", False))
        want_enabled = bool(item.get("enabled", True))
        chk = validate_loopback_destination(base_url, perm_paths, require_explicit_port=True)

        q_reason = str(item.get("quarantine_reason", "")).strip()
        if not chk.ok:
            q_reason = chk.reason
        elif not (off_ok and no_plug and no_sync) and not q_reason:
            q_reason = "Disabled until offline operation, zero cloud plugins, and zero auto-sync are verified"

        return LocalAiDestination(
            id=str(item.get("id", "")).strip().lower(),
            name=str(item.get("name", item.get("id", ""))).strip(),
            base_url=chk.normalized_url if chk.ok else base_url,
            mode=str(item.get("mode", "playwright_dom")) if item.get("mode") in {"playwright_dom", "local_api"} else "playwright_dom",
            upload_path=upload_path,
            permitted_paths=perm_paths,
            file_input_selector=str(item.get("file_input_selector", "input[type='file']")),
            submit_selector=str(item.get("submit_selector", "button[type='submit']")),
            confirm_selector=str(item.get("confirm_selector", "#upload-status")),
            offline_verified=off_ok,
            no_cloud_plugins=no_plug,
            no_external_sync=no_sync,
            enabled=bool(want_enabled and chk.ok and off_ok and no_plug and no_sync),
            notes=str(item.get("notes", "")),
            quarantine_reason=q_reason,
            is_user_added=bool(item.get("is_user_added", True)),
        )

    def _save_user_destinations(self, raw_items: List[Dict[str, Any]]) -> None:
        self.local_data_dir.mkdir(parents=True, exist_ok=True)
        tmp = self.user_destinations_path.with_suffix(".tmp")
        tmp.write_text(json.dumps({"destinations": raw_items}, indent=2), encoding="utf-8")
        os.replace(tmp, self.user_destinations_path)

    def add_local_destination(
        self,
        *,
        dest_id: str,
        name: str,
        base_url: str,
        mode: str = "playwright_dom",
        upload_path: str = "/upload",
        permitted_paths: List[str] | None = None,
        file_input_selector: str = "input[type='file']",
        submit_selector: str = "button[type='submit']",
        confirm_selector: str = "#upload-status",
        offline_verified: bool = False,
        no_cloud_plugins: bool = False,
        no_external_sync: bool = False,
        notes: str = "",
        require_live_verification: bool = False,
    ) -> tuple[bool, str]:
        clean_id = "".join(ch if ch.isalnum() or ch in {"_", "-"} else "_" for ch in dest_id.strip().lower()).strip("_")
        if not clean_id or not name.strip():
            return False, "Destination ID and application name are required."

        up_p = (upload_path or "/upload").strip()
        if not up_p.startswith("/"):
            up_p = "/" + up_p
        paths = list(permitted_paths or ["/", up_p])
        if up_p not in paths:
            paths.append(up_p)

        chk = validate_loopback_destination(base_url, paths, require_explicit_port=True)
        if not chk.ok:
            return False, chk.reason

        if not require_live_verification and not (offline_verified and no_cloud_plugins and no_external_sync):
            return False, "Integration rejected: destination must be verified offline-capable with zero cloud plugins or external sync."

        verified_now = False if require_live_verification else bool(offline_verified and no_cloud_plugins and no_external_sync)
        quar_msg = "Unverified — awaiting live offline isolation audit before uploads are permitted" if not verified_now else ""

        raw = self._read_json(self.user_destinations_path)
        items = [x for x in raw.get("destinations", []) if str(x.get("id", "")).lower() != clean_id]
        items.append({
            "id": clean_id,
            "name": name.strip(),
            "base_url": chk.normalized_url,
            "mode": mode if mode in {"playwright_dom", "local_api"} else "playwright_dom",
            "upload_path": up_p,
            "permitted_paths": paths,
            "file_input_selector": file_input_selector.strip() or "input[type='file']",
            "submit_selector": submit_selector.strip() or "button[type='submit']",
            "confirm_selector": confirm_selector.strip() or "#upload-status",
            "offline_verified": verified_now,
            "no_cloud_plugins": verified_now,
            "no_external_sync": verified_now,
            "enabled": verified_now,
            "quarantine_reason": quar_msg,
            "notes": notes.strip(),
            "is_user_added": True,
        })
        self._save_user_destinations(items)
        self.reload()
        if verified_now:
            return True, f"Registered loopback AI destination '{name.strip()}' at {chk.normalized_url}."
        return True, f"Registered '{name.strip()}' as UNVERIFIED (uploads disabled pending live offline audit)."

    def remove_local_destination(self, dest_id: str) -> bool:
        target = (dest_id or "").strip().lower()
        raw = self._read_json(self.user_destinations_path)
        items = list(raw.get("destinations", []))
        kept = [x for x in items if str(x.get("id", "")).lower() != target]
        if len(kept) != len(items):
            self._save_user_destinations(kept)
            self.reload()
            return True
        return False

    def set_local_destination_enabled(self, dest_id: str, enabled: bool) -> tuple[bool, str]:
        target = (dest_id or "").strip().lower()
        raw = self._read_json(self.user_destinations_path)
        items = list(raw.get("destinations", []))
        for item in items:
            if str(item.get("id", "")).lower() == target:
                if enabled and not (item.get("offline_verified") and item.get("no_cloud_plugins") and item.get("no_external_sync")):
                    return False, "Cannot enable a destination without verified offline behavior."
                item["enabled"] = bool(enabled)
                self._save_user_destinations(items)
                self.reload()
                return True, f"{item.get('name', target)} {'enabled' if enabled else 'disabled'}."
        return False, f"Destination '{dest_id}' not found."

    def update_destination_verification(
        self,
        dest_id: str,
        *,
        offline_verified: bool,
        quarantine_reason: str = "",
        enable_on_pass: bool = False,
    ) -> None:
        target = (dest_id or "").strip().lower()
        raw = self._read_json(self.user_destinations_path)
        items = list(raw.get("destinations", []))
        changed = False
        for item in items:
            if str(item.get("id", "")).lower() == target:
                item["offline_verified"] = bool(offline_verified)
                if offline_verified:
                    item["no_cloud_plugins"] = True
                    item["no_external_sync"] = True
                    if enable_on_pass:
                        item["enabled"] = True
                else:
                    item["enabled"] = False
                item["quarantine_reason"] = str(quarantine_reason or "")
                changed = True
                break
        if changed:
            self._save_user_destinations(items)
            self.reload()
