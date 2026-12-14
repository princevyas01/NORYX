"""NORYX application entrypoint."""

from __future__ import annotations

import json
import os
import signal
import sys

os.environ.setdefault("DO_NOT_TRACK", "1")
os.environ.setdefault("HF_HUB_OFFLINE", "1")
os.environ.setdefault("HF_HUB_DISABLE_TELEMETRY", "1")
os.environ.setdefault("PIP_DISABLE_PIP_VERSION_CHECK", "1")

from PySide6.QtCore import QTimer

from app.bootstrap import create_runtime
from app.core.paths import get_project_root, get_resource_root, is_frozen
from app.security.firewall_audit import audit_windows_firewall_isolation


def main() -> int:
    args = sys.argv[1:]
    if "--version" in args:
        print("NORYX 1.0.0 (Phase 12 packaged build)" if is_frozen() else "NORYX 1.0.0 (source runtime)")
        return 0

    smoke_check = "--smoke-check" in args
    qt_args = [sys.argv[0]] + [a for a in args if a != "--smoke-check"]
    runtime = create_runtime(qt_args, enable_tray=not smoke_check)

    if smoke_check:
        def _finish_smoke() -> None:
            try:
                ctrl = runtime.controller
                fw = audit_windows_firewall_isolation(executable_path=sys.executable)
                report = {
                    "frozen": is_frozen(),
                    "executable": str(sys.executable),
                    "project_root": str(get_project_root()),
                    "resource_root": str(get_resource_root()),
                    "state": ctrl.currentState,
                    "mic_device": ctrl.activeDeviceName,
                    "wake_loaded": ctrl.wakeLoaded,
                    "hotkey_registered": ctrl.hotkeyRegistered,
                    "hud_visible": bool(runtime.hud_window.isVisible()),
                    "control_visible": bool(runtime.control_window.isVisible()),
                    "safety_reserve_mb": int(ctrl._config.defaults.get("performance", {}).get("os_safety_reserve_mb", 0)),
                    "firewall_status": fw.status_label,
                    "firewall_enforced": fw.enforced_and_verified,
                }
                if sys.stdout is not None:
                    print(json.dumps(report, indent=2), flush=True)
            finally:
                runtime.controller.shutdown()
                runtime.control_window.close()
                runtime.hud_window.close()
                runtime.app.quit()

        QTimer.singleShot(1400, _finish_smoke)
        return runtime.app.exec()

    def _sigint_handler(_signum: int, _frame: object) -> None:
        runtime.controller.requestShutdown()

    signal.signal(signal.SIGINT, _sigint_handler)
    return runtime.app.exec()


if __name__ == "__main__":
    sys.exit(main())
