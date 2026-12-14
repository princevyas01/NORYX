"""Path resolution helpers supporting both development venv and frozen PyInstaller distributions."""

from __future__ import annotations

import os
from pathlib import Path
import sys
from typing import Optional


def is_frozen() -> bool:
    return bool(getattr(sys, "frozen", False))


def get_project_root() -> Path:
    """Return the root folder containing external models/ and config/ directories."""
    if is_frozen():
        exe_dir = Path(sys.executable).resolve().parent
        if (exe_dir / "config").is_dir() and (exe_dir / "models").is_dir():
            return exe_dir
        repo_parent = exe_dir.parent.parent
        if (repo_parent / "config").is_dir() and (repo_parent / "models").is_dir():
            return repo_parent
        return exe_dir
    return Path(__file__).resolve().parents[2]


def get_resource_root() -> Path:
    """Return the root folder holding bundled read-only UI/QML, icons, and helper scripts."""
    if is_frozen() and hasattr(sys, "_MEIPASS"):
        return Path(str(getattr(sys, "_MEIPASS"))).resolve()
    return get_project_root()


def get_local_data_dir(project_root: Optional[Path] = None) -> Path:
    """Return persistent per-user %LOCALAPPDATA%\\NORYX directory."""
    fallback = str(project_root or get_project_root())
    return Path(os.environ.get("LOCALAPPDATA", fallback)) / "NORYX"
