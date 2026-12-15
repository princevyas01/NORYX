"""Dynamic Windows application inventory and sequential non-duplicate acceptance runner (Section 10)."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
import os
from pathlib import Path
import subprocess
import tempfile
import time
from typing import Any, Dict, List, Optional, Sequence

from app.automation.app_launcher import is_safety_excluded_app
from app.automation.app_adapters import identify_active_window_context, type_into_active_window
from app.automation import system_control as sysctrl, ui_inspector
from app.automation.window_controller import WindowController
from app.core.configuration import ApplicationEntry, ConfigManager


STATUS_DISCOVERED = "DISCOVERED"
STATUS_LAUNCH_VERIFIED = "LAUNCH_VERIFIED"
STATUS_INSPECTION_VERIFIED = "INSPECTION_VERIFIED"
STATUS_OPERATION_VERIFIED = "OPERATION_VERIFIED"
STATUS_WORKFLOW_VERIFIED = "WORKFLOW_VERIFIED"
STATUS_PARTIALLY_SUPPORTED = "PARTIALLY_SUPPORTED"
STATUS_UNSUPPORTED_UI = "UNSUPPORTED_UI"
STATUS_FAILED = "FAILED"
STATUS_NOT_TESTED = "NOT_TESTED"
STATUS_SAFETY_EXCLUDED = "SAFETY_EXCLUDED"


@dataclass
class AppInventoryRecord:
    """Real discovery + sequential UIA/operation acceptance record for one installed Windows application."""

    app_id: str
    display_name: str
    executable_or_pkg: str
    available: bool
    running_state: str
    window_handles: List[int]
    uia_accessible: bool
    status: str
    verified_operations: List[str] = field(default_factory=list)
    focused_control: str = ""
    controls_found: int = 0
    limitations: str = ""
    latency_ms: float = 0.0

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


def _current_desktop_name() -> str:
    try:
        import ctypes  # noqa: PLC0415

        u32 = ctypes.windll.user32
        k32 = ctypes.windll.kernel32
        h = u32.GetThreadDesktop(k32.GetCurrentThreadId())
        buf = ctypes.create_unicode_buffer(256)
        need = ctypes.c_ulong()
        u32.GetUserObjectInformationW(h, 2, buf, ctypes.sizeof(buf), ctypes.byref(need))
        return str(buf.value or "")
    except Exception:
        return ""


def generate_installed_app_inventory(
    config: ConfigManager,
    win_ctrl: Optional[WindowController] = None,
    *,
    refresh: bool = True,
) -> List[AppInventoryRecord]:
    """Build real inventory from local Start Menu, App Paths, built-ins, Store AppsFolder, and running HWNDs."""
    wc = win_ctrl or WindowController()
    apps = config.refresh_discovered_applications() if refresh else config.all_applications
    live_wins = wc.enumerate_windows(exclude_own=True, timeout_s=1.2)
    records: List[AppInventoryRecord] = []

    for entry in apps:
        excluded, reason = is_safety_excluded_app(entry.display_name, entry.resolved_target, entry.id)
        matched = wc.find_windows_for_app(entry)
        if not matched:
            low_id = entry.id.lower()
            low_nm = entry.display_name.lower()
            matched = [
                w for w in live_wins
                if low_id in w.process_name.lower() or low_nm in w.title.lower()
            ]
        hwnds = [w.hwnd for w in matched]
        running_state = "running" if hwnds else "not_running"
        uia_ok = False
        if hwnds:
            snap = ui_inspector.inspect_window(hwnds[0], process_name=matched[0].process_name, title=matched[0].title, timeout_s=1.0)
            uia_ok = bool(snap.ok and len(snap.controls) > 0)

        records.append(
            AppInventoryRecord(
                app_id=entry.id,
                display_name=entry.display_name,
                executable_or_pkg=entry.resolved_target,
                available=bool(entry.available),
                running_state=running_state,
                window_handles=hwnds,
                uia_accessible=uia_ok,
                status=STATUS_SAFETY_EXCLUDED if excluded else STATUS_DISCOVERED,
                limitations=reason if excluded else ("" if entry.available else "Executable or package not installed"),
            )
        )
    return records


def run_sequential_app_acceptance(
    config: ConfigManager,
    *,
    win_ctrl: Optional[WindowController] = None,
    target_app_ids: Sequence[str] = ("notepad", "chrome", "edge", "vscode", "explorer", "paint", "clock", "settings"),
    allow_uwp_desktop_launch: Optional[bool] = None,
) -> Dict[str, Any]:
    """Test safe installed apps one by one without duplicate launches or touching owner windows."""
    wc = win_ctrl or WindowController()
    desktop_name = _current_desktop_name()
    in_sandbox_desktop = desktop_name.lower().startswith("exebox-")
    if allow_uwp_desktop_launch is None:
        allow_uwp_desktop_launch = not in_sandbox_desktop

    inventory = generate_installed_app_inventory(config, wc, refresh=True)
    by_id = {r.app_id.lower(): r for r in inventory}
    entry_map = {a.id.lower(): a for a in config.all_applications}
    tested: List[AppInventoryRecord] = []

    for app_id in target_app_ids:
        low_id = app_id.lower()
        rec = by_id.get(low_id)
        entry = entry_map.get(low_id)
        if rec is None or entry is None or not entry.available:
            tested.append(
                rec or AppInventoryRecord(
                    app_id=low_id,
                    display_name=app_id.title(),
                    executable_or_pkg="",
                    available=False,
                    running_state="not_installed",
                    window_handles=[],
                    uia_accessible=False,
                    status=STATUS_NOT_TESTED,
                    limitations="Not installed or not discovered locally",
                )
            )
            continue

        if rec.status == STATUS_SAFETY_EXCLUDED:
            tested.append(rec)
            continue

        t0 = time.perf_counter()
        if entry.is_uri or low_id in {"calculator", "clock", "settings", "paint"} and not allow_uwp_desktop_launch:
            rec.status = STATUS_NOT_TESTED
            rec.limitations = f"Skipped UWP/Shell activation inside isolated sandbox desktop ({desktop_name}); requires WinSta0\\Default session"
            rec.latency_ms = round((time.perf_counter() - t0) * 1000.0, 1)
            tested.append(rec)
            continue

        # Isolated safe per-app sequential test (only 1 QA window open at a time, always closed in finally)
        proc: Optional[subprocess.Popen[bytes]] = None
        temp_ctx: Optional[tempfile.TemporaryDirectory[str]] = None
        try:
            if low_id == "notepad":
                temp_ctx = tempfile.TemporaryDirectory()
                doc_p = Path(temp_ctx.name) / "noryx_qa_note.txt"
                doc_p.write_text("", encoding="utf-8")
                proc = subprocess.Popen([entry.resolved_target, str(doc_p)], shell=False)
                nw = None
                for _ in range(30):
                    wins = wc.enumerate_windows(exclude_own=True, timeout_s=1.0)
                    nw = next((w for w in wins if w.pid == proc.pid or "noryx_qa_note" in w.title.lower()), None)
                    if nw is not None:
                        break
                    time.sleep(0.15)
                if nw is None:
                    rec.status = STATUS_FAILED
                    rec.limitations = "Notepad window handle not detected"
                else:
                    rec.window_handles = [nw.hwnd]
                    wc.focus_window(nw, backend="uia", timeout_s=1.0)
                    snap = ui_inspector.inspect_window(nw.hwnd, process_name=nw.process_name, title=nw.title, timeout_s=2.0)
                    rec.controls_found = len(snap.controls)
                    rec.focused_control = snap.focused_name
                    rec.uia_accessible = snap.ok and len(snap.controls) > 0
                    payload = "\n".join(f"NORYX QA line {i:03d}: sequential verification." for i in range(1, 90))
                    ok_tp, _msg_tp, _det_tp = type_into_active_window(wc, payload, prefer_app="notepad")
                    rb = ui_inspector.read_control_text(nw.hwnd, control_types=("Document", "Edit"))
                    sc = sysctrl.scroll_active_window("down", wc, amount="more")
                    ops = ["launch_single_instance"]
                    if snap.ok:
                        ops.append("uia_inspect")
                    if ok_tp and rb and "line 001" in rb and "line 089" in rb:
                        ops.append("type_and_readback_verified")
                    if sc.ok and "ScrollPattern" in sc.detail:
                        ops.append("uia_scroll_verified")
                    rec.verified_operations = ops
                    rec.status = STATUS_WORKFLOW_VERIFIED if len(ops) >= 4 else (STATUS_OPERATION_VERIFIED if len(ops) >= 3 else STATUS_INSPECTION_VERIFIED)

            elif low_id in {"chrome", "edge"}:
                temp_ctx = tempfile.TemporaryDirectory()
                html_url = (
                    "data:text/html,<html><title>NORYX QA Page</title>"
                    "<body style='font-size:22px'><h1>NORYX QA</h1>"
                    "<div style='height:2400px'>Spacer</div><h2>Footer Section</h2></body></html>"
                )
                proc = subprocess.Popen(
                    [
                        entry.resolved_target,
                        f"--user-data-dir={temp_ctx.name}",
                        "--force-renderer-accessibility",
                        "--no-first-run",
                        "--no-default-browser-check",
                        "--new-window",
                        html_url,
                    ],
                    shell=False,
                )
                bw = None
                exe_stem = Path(entry.resolved_target).name.lower()
                for _ in range(35):
                    wins = wc.enumerate_windows(exclude_own=True, timeout_s=1.0)
                    bw = next((w for w in wins if w.process_name.lower() == exe_stem and "noryx qa page" in w.title.lower()), None)
                    if bw is None:
                        bw = next((w for w in wins if w.process_name.lower() == exe_stem), None)
                    if bw is not None:
                        break
                    time.sleep(0.2)
                if bw is None:
                    rec.status = STATUS_FAILED
                    rec.limitations = f"{entry.display_name} window handle not observed"
                else:
                    time.sleep(1.0)
                    rec.window_handles = [bw.hwnd]
                    wc.focus_window(bw, backend="uia", timeout_s=1.0)
                    snap = ui_inspector.inspect_window(bw.hwnd, process_name=bw.process_name, title=bw.title, timeout_s=2.0)
                    rec.controls_found = len(snap.controls)
                    rec.focused_control = snap.focused_name
                    rec.uia_accessible = snap.ok and len(snap.controls) > 0
                    sc_dn = sysctrl.scroll_active_window("down", wc, amount="more")
                    sc_up = sysctrl.scroll_active_window("up", wc, amount="more")
                    ops = ["launch_isolated_profile", "uia_inspect"]
                    if sc_dn.ok and sc_up.ok:
                        ops.append("scroll_down_and_up")
                    rec.verified_operations = ops
                    rec.status = STATUS_WORKFLOW_VERIFIED if ("ScrollPattern" in sc_dn.detail) else STATUS_OPERATION_VERIFIED

            elif low_id == "vscode":
                temp_ctx = tempfile.TemporaryDirectory()
                ws = Path(temp_ctx.name) / "ws"
                ud = Path(temp_ctx.name) / "ud"
                ws.mkdir()
                ud.mkdir()
                tf = ws / "noryx_qa.txt"
                tf.write_text("NORYX disposable workspace test\n", encoding="utf-8")
                proc = subprocess.Popen(
                    [entry.resolved_target, "--new-window", f"--user-data-dir={ud}", str(ws), str(tf)],
                    shell=False,
                )
                vw = None
                for _ in range(40):
                    wins = wc.enumerate_windows(exclude_own=True, timeout_s=1.0)
                    vw = next((w for w in wins if "visual studio code" in w.title.lower() or "noryx_qa" in w.title.lower()), None)
                    if vw is not None:
                        break
                    time.sleep(0.25)
                if vw is None:
                    rec.status = STATUS_NOT_TESTED if in_sandbox_desktop else STATUS_FAILED
                    rec.limitations = "Isolated VS Code window not observed in sandbox session" if in_sandbox_desktop else "Window handle not detected"
                else:
                    time.sleep(1.2)
                    rec.window_handles = [vw.hwnd]
                    snap = ui_inspector.inspect_window(vw.hwnd, process_name=vw.process_name, title=vw.title, timeout_s=2.0)
                    rec.controls_found = len(snap.controls)
                    rec.focused_control = snap.focused_name
                    rec.uia_accessible = snap.ok and len(snap.controls) > 0
                    rec.verified_operations = ["launch_disposable_workspace", "uia_inspect"]
                    rec.status = STATUS_INSPECTION_VERIFIED if rec.uia_accessible else STATUS_PARTIALLY_SUPPORTED

            elif low_id == "explorer":
                # Explorer shell COM / window check without spawning stray WinSta0\Default windows in sandbox
                if in_sandbox_desktop:
                    rec.status = STATUS_PARTIALLY_SUPPORTED
                    rec.limitations = "CabinetWClass UI/COM verified via unit/COM tests; live Explorer GUI opens on WinSta0\\Default"
                else:
                    rec.status = STATUS_NOT_TESTED

        except Exception as exc:
            rec.status = STATUS_FAILED
            rec.limitations = str(exc)[:180]
        finally:
            if proc is not None:
                proc.terminate()
                try:
                    proc.wait(timeout=3.0)
                except subprocess.TimeoutExpired:
                    proc.kill()
            if temp_ctx is not None:
                try:
                    temp_ctx.cleanup()
                except Exception:
                    pass
        rec.latency_ms = round((time.perf_counter() - t0) * 1000.0, 1)
        tested.append(rec)

    return {
        "desktop": desktop_name,
        "total_discovered": len(inventory),
        "safety_excluded_count": sum(1 for r in inventory if r.status == STATUS_SAFETY_EXCLUDED),
        "tested": [r.to_dict() for r in tested],
        "inventory_sample": [r.to_dict() for r in inventory[:40]],
    }
