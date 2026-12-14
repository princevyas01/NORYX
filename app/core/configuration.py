"""Local configuration management for NORYX."""

from __future__ import annotations

from dataclasses import dataclass
import ipaddress
import json
import os
from pathlib import Path
import shutil
from typing import Any, Dict, List
from urllib.parse import urlparse


LOOPBACK_HOSTNAMES = frozenset({"localhost", "127.0.0.1", "::1"})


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


class ConfigManager:
    """Loads defaults, application registry, and loopback-only AI destinations."""

    def __init__(self, project_root: Path | None = None) -> None:
        self.project_root = project_root or Path(__file__).resolve().parents[2]
        self.config_dir = self.project_root / "config"
        self.local_data_dir = Path(os.environ.get("LOCALAPPDATA", str(self.project_root))) / "NORYX"
        self.defaults: Dict[str, Any] = {}
        self.applications: List[ApplicationEntry] = []
        self.local_destinations: Dict[str, Any] = {}
        self.reload()

    def reload(self) -> None:
        self.defaults = self._read_json(self.config_dir / "defaults.json")
        apps_raw = self._read_json(self.config_dir / "applications.json")
        self.applications = [
            self._resolve_application(item)
            for item in apps_raw.get("applications", [])
        ]
        dest_raw = self._read_json(self.config_dir / "local_destinations.json")
        self.local_destinations = self._validate_destinations(dest_raw)

    @staticmethod
    def _read_json(path: Path) -> Dict[str, Any]:
        if not path.is_file():
            return {}
        with path.open("r", encoding="utf-8") as handle:
            data = json.load(handle)
        return data if isinstance(data, dict) else {}

    @staticmethod
    def _resolve_application(item: Dict[str, Any]) -> ApplicationEntry:
        app_id = str(item.get("id", "")).strip()
        display_name = str(item.get("display_name", app_id))
        args = [str(a) for a in item.get("args", [])]
        backend = str(item.get("window_backend", "uia"))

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
                )

        for cmd in item.get("which_names", []):
            found = shutil.which(str(cmd))
            if found:
                return ApplicationEntry(
                    id=app_id,
                    display_name=display_name,
                    resolved_target=found,
                    available=True,
                    args=args,
                    window_backend=backend,
                )

        return ApplicationEntry(
            id=app_id,
            display_name=display_name,
            resolved_target="Not found on system",
            available=False,
            args=args,
            window_backend=backend,
        )

    @staticmethod
    def _validate_destinations(raw: Dict[str, Any]) -> Dict[str, Any]:
        valid_dests = []
        for dest in raw.get("destinations", []):
            url = str(dest.get("url", ""))
            if is_loopback_url(url):
                valid_dests.append(dest)
        result = dict(raw)
        result["destinations"] = valid_dests
        return result
