"""Phase 12 tests: frozen NORYX.exe packaging layout, live GUI/audio/HUD smoke run, zero external sockets, and install/uninstall dry-runs."""

from __future__ import annotations

import json
from pathlib import Path
import subprocess
import time

import psutil


def _project_root() -> Path:
    return Path(__file__).resolve().parents[2]


def test_packaged_binary_layout_and_version() -> None:
    root = _project_root()
    dist_dir = root / "dist" / "NORYX"
    exe = dist_dir / "NORYX.exe"
    assert exe.is_file(), f"Expected packaged executable at {exe}"
    assert (dist_dir / "config" / "defaults.json").is_file()
    assert (dist_dir / "scripts" / "enable_network_lockdown.ps1").is_file()
    assert (dist_dir / "scripts" / "rollback_network_lockdown.ps1").is_file()
    assert (dist_dir / "models" / "llm" / "Qwen3-0.6B-Q4_0.gguf").is_file()
    assert (dist_dir / "_internal" / "app" / "ui" / "control_center.qml").is_file()
    assert (dist_dir / "_internal" / "app" / "ui" / "floating_hud.qml").is_file()

    proc = subprocess.run([str(exe), "--version"], shell=False, capture_output=True, text=True, timeout=15)
    assert proc.returncode == 0, proc.stderr
    assert "NORYX 1.0.0" in proc.stdout and "packaged build" in proc.stdout


def test_packaged_exe_live_smoke_windows_audio_hud_and_zero_egress() -> None:
    root = _project_root()
    exe = root / "dist" / "NORYX" / "NORYX.exe"

    # Launch the genuine packaged NORYX.exe and observe live OS process & sockets while running
    p = subprocess.Popen(
        [str(exe), "--smoke-check"],
        cwd=str(exe.parent),
        shell=False,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    observed_exe_path = ""
    observed_ext_sockets: list[tuple[int, str]] = []
    deadline = time.monotonic() + 20.0
    while p.poll() is None and time.monotonic() < deadline:
        try:
            proc = psutil.Process(p.pid)
            observed_exe_path = proc.exe()
            tree = {p.pid} | {c.pid for c in proc.children(recursive=True)}
            for c in psutil.net_connections(kind="inet"):
                if c.pid in tree and getattr(c, "raddr", None):
                    rip = str(c.raddr.ip).split("%", 1)[0]
                    if rip not in {"127.0.0.1", "::1"}:
                        observed_ext_sockets.append((c.pid, f"{rip}:{c.raddr.port}"))
        except Exception:
            pass
        time.sleep(0.1)

    stdout, stderr = p.communicate(timeout=15)
    assert p.returncode == 0, f"Packaged NORYX.exe smoke exited {p.returncode}\nSTDERR:\n{stderr}\nSTDOUT:\n{stdout}"
    assert Path(observed_exe_path).resolve() == exe.resolve()
    assert observed_ext_sockets == [], f"Unexpected external sockets from packaged NORYX.exe: {observed_ext_sockets}"

    report = json.loads(stdout.strip())
    print(f"[Phase 12 Packaged EXE] {report}")
    assert report["frozen"] is True
    assert Path(report["executable"]).resolve() == exe.resolve()
    assert report["wake_loaded"] is True
    assert report["hotkey_registered"] is True
    assert report["control_visible"] is True
    assert report["safety_reserve_mb"] == 3072
    assert report["firewall_enforced"] is False
    assert "Not enforced" in report["firewall_status"]


def test_packaged_firewall_dry_run_shortcuts_and_clean_uninstall_preview() -> None:
    root = _project_root()
    exe = root / "dist" / "NORYX" / "NORYX.exe"

    # Firewall enable dry-run against packaged NORYX.exe
    fw = subprocess.run(
        [
            "powershell",
            "-NoProfile",
            "-ExecutionPolicy",
            "Bypass",
            "-File",
            str(root / "scripts" / "enable_network_lockdown.ps1"),
            "-ProgramPath",
            str(exe),
            "-DryRun",
        ],
        shell=False,
        capture_output=True,
        text=True,
        timeout=15,
    )
    assert fw.returncode == 0, fw.stderr
    assert "NORYX-Outbound-Lockdown-MainApp" in fw.stdout
    assert str(exe) in fw.stdout
    assert "NORYX-Outbound-Lockdown-QwenServer" in fw.stdout
    assert "NORYX-Outbound-Lockdown-PocketTts" in fw.stdout

    # Shortcuts install dry-run
    sc = subprocess.run(
        [
            "powershell",
            "-NoProfile",
            "-ExecutionPolicy",
            "Bypass",
            "-File",
            str(root / "scripts" / "install_noryx_shortcuts.ps1"),
            "-ExecutablePath",
            str(exe),
            "-IncludeDesktop",
            "-DryRun",
        ],
        shell=False,
        capture_output=True,
        text=True,
        timeout=15,
    )
    assert sc.returncode == 0, sc.stderr
    assert "NORYX.lnk" in sc.stdout

    # Clean uninstall dry-run (must never propose deleting source E:\j2.0\NORYX\models)
    un = subprocess.run(
        [
            "powershell",
            "-NoProfile",
            "-ExecutionPolicy",
            "Bypass",
            "-File",
            str(root / "scripts" / "uninstall_noryx.ps1"),
            "-DryRun",
        ],
        shell=False,
        capture_output=True,
        text=True,
        timeout=15,
    )
    assert un.returncode == 0, un.stderr
    assert "Unlink models junction" in un.stdout
    assert "keeping source models intact" in un.stdout
    assert "Remove packaged dist bundle" in un.stdout

    # Ensure isolated packaging never polluted runtime .venv
    venv_py = root / ".venv" / "Scripts" / "python.exe"
    chk = subprocess.run(
        [str(venv_py), "-c", "import importlib.util; print(importlib.util.find_spec('PyInstaller'))"],
        shell=False,
        capture_output=True,
        text=True,
        timeout=10,
    )
    assert chk.returncode == 0
    assert chk.stdout.strip() == "None", "PyInstaller must stay isolated in .build_venv, not runtime .venv"
