"""Read-only Windows Defender Firewall rule inspection & per-process isolation verification."""

from __future__ import annotations

from dataclasses import dataclass, field
import json
from pathlib import Path
import subprocess
import sys
from typing import Any, Callable, Dict, List, Optional


RULE_PREFIX = "NORYX-Outbound-Lockdown"
REQUIRED_IPV4_RANGES = {"0.0.0.0-126.255.255.255", "128.0.0.0-255.255.255.255"}


@dataclass(frozen=True)
class FirewallAuditStatus:
    """Honest runtime firewall isolation status separating design policy from OS enforcement."""

    design_local_only: bool
    enforced_and_verified: bool
    rule_count: int
    matching_rules: List[str] = field(default_factory=list)
    blocked_programs: List[str] = field(default_factory=list)
    unprotected_components: List[str] = field(default_factory=list)
    running_executable: str = ""
    status_label: str = "Not enforced (design-only local policy)"
    detail: str = ""
    is_python_runtime: bool = False


def discover_noryx_owned_executables(project_root: Optional[Path] = None) -> Dict[str, str]:
    """Return exact on-disk paths of NORYX-owned processes (main, LLM, TTS, Playwright)."""
    from app.core.paths import get_project_root, get_resource_root

    root = (project_root or get_project_root()).resolve()
    res_root = get_resource_root()
    bundled_node = res_root / "playwright" / "driver" / "node.exe"
    internal_node = root / "_internal" / "playwright" / "driver" / "node.exe"
    venv_node = root / ".venv" / "Lib" / "site-packages" / "playwright" / "driver" / "node.exe"
    node_path = bundled_node if bundled_node.is_file() else (internal_node if internal_node.is_file() else venv_node)
    local_packaged = root / "NORYX.exe"
    packaged_exe = (
        Path(sys.executable).resolve(strict=False)
        if getattr(sys, "frozen", False)
        else (local_packaged if local_packaged.is_file() else (root / "dist" / "NORYX" / "NORYX.exe")).resolve(strict=False)
    )
    out: Dict[str, str] = {
        "main_runtime": str(Path(sys.executable).resolve(strict=False)),
        "main_packaged": str(packaged_exe),
        "qwen_server": str((root / "models" / "llm" / "llama-cpp" / "llama-server.exe").resolve(strict=False)),
        "pocket_tts": str((root / "models" / "tts" / "pocket-tts" / "pocket-tts.exe").resolve(strict=False)),
        "kokoro_worker": str((root / "runtime" / "kokoro" / "noryx-kokoro-worker.exe").resolve(strict=False)),
        "playwright_node": str(node_path.resolve(strict=False)),
    }
    pw_root = Path.home() / "AppData" / "Local" / "ms-playwright"
    if pw_root.is_dir():
        chromes = sorted(pw_root.glob("chromium-*/chrome-win/chrome.exe"), reverse=True)
        if chromes:
            out["playwright_chromium"] = str(chromes[0].resolve(strict=False))
    return out


def _query_noryx_firewall_rules_ps(rule_prefix: str = RULE_PREFIX) -> List[Dict[str, Any]]:
    """Query active Windows Defender Firewall rules matching NORYX prefix without elevation."""
    ps_script = (
        f"$rules = @(Get-NetFirewallRule -DisplayName '{rule_prefix}*' -ErrorAction SilentlyContinue); "
        "$out = @(); "
        "foreach ($r in $rules) { "
        "  $app = $r | Get-NetFirewallApplicationFilter -ErrorAction SilentlyContinue; "
        "  $addr = $r | Get-NetFirewallAddressFilter -ErrorAction SilentlyContinue; "
        "  $out += [pscustomobject]@{ "
        "    DisplayName = [string]$r.DisplayName; "
        "    Enabled = [string]$r.Enabled; "
        "    Direction = [string]$r.Direction; "
        "    Action = [string]$r.Action; "
        "    Program = [string]$app.Program; "
        "    RemoteAddress = @($addr.RemoteAddress); "
        "  } "
        "}; "
        "$out | ConvertTo-Json -Compress -Depth 3"
    )
    proc = subprocess.run(
        ["powershell", "-NoProfile", "-NonInteractive", "-Command", ps_script],
        shell=False,
        capture_output=True,
        text=True,
        timeout=5,
        creationflags=subprocess.CREATE_NO_WINDOW,
    )
    if proc.returncode != 0:
        raise RuntimeError(proc.stderr.strip() or f"Firewall query returned exit code {proc.returncode}")
    raw = (proc.stdout or "").strip()
    if not raw or raw == "null":
        return []
    parsed = json.loads(raw)
    if isinstance(parsed, dict):
        return [parsed]
    if isinstance(parsed, list):
        return [dict(item) for item in parsed if isinstance(item, dict)]
    return []


def audit_windows_firewall_isolation(
    *,
    executable_path: Optional[str] = None,
    query_fn: Optional[Callable[[], List[Dict[str, Any]]]] = None,
    required_subprocesses: Optional[List[str]] = None,
) -> FirewallAuditStatus:
    """Verify whether Windows Defender Firewall actively enforces non-loopback isolation for NORYX & helpers."""
    running_exe = str(Path(executable_path or sys.executable).resolve(strict=False))
    exe_leaf = Path(running_exe).name.lower()
    is_python = exe_leaf.startswith(("python", "py.exe", "pytest"))

    owned = discover_noryx_owned_executables()
    expected_helpers: List[str] = (
        list(required_subprocesses)
        if required_subprocesses is not None
        else [
            p for k, p in owned.items()
            if k in {"qwen_server", "pocket_tts", "kokoro_worker", "playwright_node", "playwright_chromium"} and Path(p).is_file()
        ]
    )

    try:
        rules = query_fn() if query_fn is not None else _query_noryx_firewall_rules_ps()
    except Exception as exc:
        return FirewallAuditStatus(
            design_local_only=True,
            enforced_and_verified=False,
            rule_count=0,
            unprotected_components=[Path(running_exe).name, *(Path(p).name for p in expected_helpers)],
            running_executable=running_exe,
            status_label="Not enforced (design-only local policy)",
            detail=f"Firewall verification query unavailable: {exc}",
            is_python_runtime=is_python,
        )

    active_names: List[str] = []
    blocked_progs: List[str] = []
    blocked_lower: set[str] = set()

    for rule in rules:
        name = str(rule.get("DisplayName", ""))
        enabled = str(rule.get("Enabled", "")).lower() in {"true", "1"}
        direction = str(rule.get("Direction", "")).lower()
        action = str(rule.get("Action", "")).lower()
        prog = str(rule.get("Program", "")).strip()
        remotes = {str(x).lower() for x in (rule.get("RemoteAddress") or ())}

        if not (enabled and direction == "outbound" and action == "block"):
            continue
        if not prog or Path(prog).name.lower().startswith("python"):
            # Never recognize a global python.exe block rule as safe
            continue
        covers_non_loopback = ("any" in remotes) or REQUIRED_IPV4_RANGES.issubset(remotes)
        if not covers_non_loopback:
            continue

        active_names.append(name)
        blocked_progs.append(prog)
        blocked_lower.add(prog.lower())

    main_covered = running_exe.lower() in blocked_lower
    missing_helpers = [Path(h).name for h in expected_helpers if h.lower() not in blocked_lower]
    unprotected: List[str] = ([] if main_covered else [Path(running_exe).name]) + missing_helpers

    if main_covered and not missing_helpers:
        return FirewallAuditStatus(
            design_local_only=True,
            enforced_and_verified=True,
            rule_count=len(active_names),
            matching_rules=active_names,
            blocked_programs=blocked_progs,
            unprotected_components=[],
            running_executable=running_exe,
            status_label="Network blocked (Verified OS Firewall)",
            detail=f"Verified {len(active_names)} active outbound block rule(s) covering main exe + subprocesses.",
            is_python_runtime=is_python,
        )

    if active_names:
        return FirewallAuditStatus(
            design_local_only=True,
            enforced_and_verified=False,
            rule_count=len(active_names),
            matching_rules=active_names,
            blocked_programs=blocked_progs,
            unprotected_components=unprotected,
            running_executable=running_exe,
            status_label="Partial / Not enforced for current runtime",
            detail=f"Found {len(active_names)} rule(s); unblocked under firewall: {', '.join(unprotected) or 'none'}.",
            is_python_runtime=is_python,
        )

    return FirewallAuditStatus(
        design_local_only=True,
        enforced_and_verified=False,
        rule_count=0,
        unprotected_components=unprotected,
        running_executable=running_exe,
        status_label="Not enforced (design-only local policy)",
        detail=(
            "App-layer loopback policy active; OS firewall lockdown is not yet applied "
            f"(unblocked: {', '.join(unprotected[:5])})."
        ),
        is_python_runtime=is_python,
    )
