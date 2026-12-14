"""Integration test for the live PySide6 NORYX Control Center, HUD, and RHI rendering."""

from __future__ import annotations

import json
import subprocess
import sys

from app.bootstrap import create_runtime
from app.core.state_machine import AssistantState, SubActivity
from PySide6.QtCore import QtMsgType, QTimer, qInstallMessageHandler


def _run_shell_probe() -> dict[str, object]:
    qml_warnings: list[str] = []

    def msg_handler(mode: QtMsgType, _ctx: object, msg: str) -> None:
        if mode in {QtMsgType.QtWarningMsg, QtMsgType.QtCriticalMsg, QtMsgType.QtFatalMsg}:
            if "QML" in msg or "qml" in msg or "ReferenceError" in msg or "TypeError" in msg or "RHI" in msg:
                qml_warnings.append(msg)

    qInstallMessageHandler(msg_handler)
    runtime = create_runtime([], enable_tray=False)
    ctrl = runtime.controller
    results: dict[str, object] = {}

    try:
        assert runtime.control_window.isVisible() is True
        assert runtime.hud_window.isVisible() is True

        def check_idle() -> None:
            ctrl._refresh_metrics()
            results["idle_active"] = ctrl.hudRenderingActive
            results["idle_fps"] = ctrl.hudFps
            results["idle_mem"] = ctrl.procMemoryMb
            for st, sub in [
                (AssistantState.LISTENING, SubActivity.NONE),
                (AssistantState.VERIFYING_OWNER, SubActivity.NONE),
                (AssistantState.SPEAKING, SubActivity.NONE),
                (AssistantState.MICROPHONE_OFF, SubActivity.NONE),
            ]:
                ctrl.previewVisualState(st.value, sub.value)
                assert ctrl.currentState == st.value
            ctrl.resetPreviewState()
            results["reset_state"] = ctrl.currentState
            results["reset_preview"] = ctrl.previewMode
            ctrl.setHudVisible(False)

        def check_hidden() -> None:
            results["hidden_visible"] = runtime.hud_window.isVisible()
            results["hidden_active"] = ctrl.hudRenderingActive
            results["hidden_fps"] = ctrl.hudFps
            ctrl.setHudVisible(True)

        def check_restored() -> None:
            results["restored_visible"] = runtime.hud_window.isVisible()
            results["restored_active"] = ctrl.hudRenderingActive
            runtime.app.quit()

        QTimer.singleShot(2000, check_idle)
        QTimer.singleShot(2400, check_hidden)
        QTimer.singleShot(2800, check_restored)
        runtime.app.exec()
        results["qml_warnings"] = qml_warnings
        return results
    finally:
        ctrl.shutdown()
        runtime.tray.hide()
        runtime.control_window.close()
        runtime.hud_window.close()
        qInstallMessageHandler(None)


def test_phase1_live_shell_rendering_and_suspend() -> None:
    """Verify standalone PySide6 D3D11 shell FPS, state transitions, hide/suspend, and <350 MB idle RAM."""
    proc = subprocess.run(
        [
            sys.executable,
            "-c",
            "import json; from tests.integration.test_phase1_shell import _run_shell_probe; print(json.dumps(_run_shell_probe()))",
        ],
        capture_output=True,
        text=True,
        check=True,
    )
    # Last non-empty line is JSON from _run_shell_probe
    json_line = [ln for ln in proc.stdout.strip().splitlines() if ln.strip()][-1]
    results = json.loads(json_line)

    assert results["idle_active"] is True
    assert float(results["idle_fps"]) >= 24.0, f"Expected >= 24.0 FPS, got {results['idle_fps']}"
    assert float(results["idle_mem"]) < 350.0, f"Expected standalone idle working set < 350 MB, got {results['idle_mem']}"
    assert results["reset_state"] == AssistantState.IDLE.value
    assert results["reset_preview"] is False
    assert results["hidden_visible"] is False
    assert results["hidden_active"] is False
    assert float(results["hidden_fps"]) == 0.0
    assert results["restored_visible"] is True
    assert results["restored_active"] is True
    assert not results["qml_warnings"], f"QML/RHI warnings encountered: {results['qml_warnings']}"
