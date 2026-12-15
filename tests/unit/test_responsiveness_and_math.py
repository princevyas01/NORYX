"""Unit and controller tests for AST math engine, fuzzy Chrome routing, continuous listening, and HUD compact size."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any

import numpy as np
from PySide6.QtWidgets import QApplication

from app.audio.speech_output import split_speech_sentences
from app.audio.vad import CapturedUtterance
from app.automation.app_launcher import match_registered_application
from app.automation.math_engine import evaluate_spoken_math, extract_math_expression
from app.automation.window_controller import WindowController
from app.core.command_router import route_deterministic_command
from app.core.configuration import ConfigManager
from app.core.event_bus import EventBus
from app.core.state_machine import AssistantState, StateMachine
from app.core.task_manager import TaskManager
from app.diagnostics.logging import DiagnosticLogger
from app.diagnostics.metrics import MetricsCollector
from app.ui.app_controller import NoryxController


def test_math_engine_ast_evaluation_and_injection_rejection() -> None:
    assert extract_math_expression("open calculator") is None
    assert extract_math_expression("calculate 25 times 14") is not None

    r1 = evaluate_spoken_math("do this calculation 25 times 14")
    assert r1.ok is True and r1.value_str == "350"

    r2 = evaluate_spoken_math("open calculator and calculate 12 plus 8")
    assert r2.ok is True and r2.value_str == "20"

    r3 = evaluate_spoken_math("what is twenty five times four")
    assert r3.ok is True and r3.value_str == "100"

    r4 = evaluate_spoken_math("what is square root of 144")
    assert r4.ok is True and r4.value_str == "12"

    r_div0 = evaluate_spoken_math("calculate 10 divided by 0")
    assert r_div0.ok is False and "zero" in r_div0.spoken_response.lower()

    r_inj = evaluate_spoken_math("calculate __import__('os').system('calc')")
    assert r_inj.ok is False


def test_chrome_fuzzy_bare_math_and_continuous_routing(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    cfg = ConfigManager(Path(r"E:\j2.0\NORYX"))
    apps = cfg.all_applications

    # Chrome should resolve deterministically even on common Whisper phonetic slips or bare name
    for phrase in ("open chrome", "open google chrome", "open crome", "open chrom", "chrome"):
        route = route_deterministic_command(phrase, apps)
        assert route is not None, f"Failed to route {phrase!r}"
        assert route.action == "OPEN_APPLICATION"
        assert route.target_id == "chrome"
        assert route.used_llm is False

    # Vague phrase must still leave room for local Qwen interpretation
    assert route_deterministic_command("open my code editor", apps) is None
    assert match_registered_application("code editor", apps) is None

    # Open calculator stays app launch; calculation in calculator routes to CALCULATE
    r_calc_open = route_deterministic_command("open calculator", apps)
    assert r_calc_open is not None and r_calc_open.action == "OPEN_APPLICATION" and r_calc_open.target_id == "calculator"

    r_calc_math = route_deterministic_command("open calculator and calculate 45 plus 55", apps)
    assert r_calc_math is not None and r_calc_math.action == "CALCULATE"

    r_cont_on = route_deterministic_command("start continuous listening", apps)
    assert r_cont_on is not None and r_cont_on.action == "START_CONTINUOUS_LISTENING"

    r_cont_off = route_deterministic_command("stop continuous listening", apps)
    assert r_cont_off is not None and r_cont_off.action == "STOP_CONTINUOUS_LISTENING"


def test_speech_sentence_clause_chunking_speeds_first_audio() -> None:
    short = split_speech_sentences("Opening Google Chrome.")
    assert short == ["Opening Google Chrome."]

    long_sentence = (
        "When you ask a local assistant to answer quickly, "
        "splitting long multi-clause responses at natural commas helps audio start sooner."
    )
    parts = split_speech_sentences(long_sentence)
    assert len(parts) >= 2


def test_window_controller_excludes_noryx_windows() -> None:
    wc = WindowController()
    wins = wc.enumerate_windows(exclude_own=True, timeout_s=1.5)
    for w in wins:
        assert w.title.strip() != "NORYX Holographic Entity"
        assert w.process_name.lower() != "noryx.exe"


def test_continuous_listening_and_compact_hud_controller(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    _app = QApplication.instance() or QApplication([])

    cfg = ConfigManager(Path(r"E:\j2.0\NORYX"))
    sm = StateMachine()
    bus = EventBus()
    tasks = TaskManager()
    metrics = MetricsCollector(safety_reserve_mb=3072)
    logger = DiagnosticLogger(tmp_path)

    ring = SimpleNamespace(read_last=lambda n: np.zeros(min(int(n), 320), dtype=np.float32))
    capture = SimpleNamespace(
        ring_buffer=ring,
        energyUpdated=SimpleNamespace(connect=lambda *_a: None),
        captureStateChanged=SimpleNamespace(connect=lambda *_a: None),
        deviceError=SimpleNamespace(connect=lambda *_a: None),
        set_pcm_sink=lambda _fn: None,
        start=lambda **_kw: True,
        stop=lambda **_kw: None,
    )
    vad = SimpleNamespace(
        sample_rate=16000,
        window_samples=512,
        speech_probability=lambda _c: 0.0,
        create_detector=lambda **_kw: SimpleNamespace(
            accept_waveform=lambda _c: None,
            is_speech_detected=lambda: False,
            pop=lambda: None,
            empty=lambda: True,
            reset=lambda: None,
            clear=lambda: None,
        ),
        reset=lambda: None,
    )
    verify_calls: list[int] = []
    verifier = SimpleNamespace(
        profileChanged=SimpleNamespace(connect=lambda *_a: None),
        enrollmentUpdated=SimpleNamespace(connect=lambda *_a: None),
        verificationError=SimpleNamespace(connect=lambda *_a: None),
        is_enrolled=True,
        verify=lambda _pcm: verify_calls.append(1),
        stop=lambda: None,
        start=lambda: None,
        _cfg=SimpleNamespace(profile_path=tmp_path / "missing.bin"),
    )

    ctrl = NoryxController(
        cfg,
        sm,
        bus,
        tasks,
        metrics,
        logger,
        audio_capture=capture,  # type: ignore[arg-type]
        vad_engine=vad,  # type: ignore[arg-type]
        speaker_verifier=verifier,  # type: ignore[arg-type]
    )
    try:
        ctrl._mic_capturing = True
        assert ctrl.hudCompact is True
        ctrl.toggleHudSize()
        assert ctrl.hudCompact is False
        ctrl.toggleHudSize()
        assert ctrl.hudCompact is True

        # Clicking Speak once enables continuous listening and begins capture
        assert ctrl.continuousListening is False
        ctrl.speakCommandNow()
        assert ctrl.continuousListening is True
        assert ctrl.currentState == AssistantState.CAPTURING_COMMAND.value

        # Silent timeout in continuous listening must silently re-arm without running WeSpeaker
        silent = CapturedUtterance(
            full_audio_16k=np.zeros(1600, dtype=np.float32),
            post_wake_audio_16k=np.zeros(1600, dtype=np.float32),
            total_seconds=0.1,
            voiced_seconds=0.0,
            capture_ms=250.0,
            timed_out=True,
            post_wake_has_speech=False,
        )
        ctrl._on_command_captured(silent)
        assert verify_calls == []
        assert ctrl.continuousListening is True
        assert ctrl.currentState == AssistantState.CAPTURING_COMMAND.value

        # Clicking Speak again while capturing exits continuous listening back to IDLE
        ctrl.speakCommandNow()
        assert ctrl.continuousListening is False
        assert ctrl.currentState == AssistantState.IDLE.value

        # Muting the mic disables continuous listening and stops cleanly
        ctrl.setContinuousListening(True)
        assert ctrl.continuousListening is True
        ctrl.toggleMute()
        assert ctrl.continuousListening is False
        assert ctrl.currentState == AssistantState.MICROPHONE_OFF.value
    finally:
        ctrl.shutdown()


def test_browser_scroll_find_research_and_humanized_page_routing_and_policy(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    cfg = ConfigManager(Path(r"E:\j2.0\NORYX"))
    apps = cfg.all_applications

    # Glued typo open commands must resolve cleanly
    for phrase in ("openchreome", "openchrome"):
        r = route_deterministic_command(phrase, apps)
        assert r is not None and r.action == "OPEN_APPLICATION" and r.target_id == "chrome"

    for phrase, expected_dir in (
        ("scroll down", "down"),
        ("scroll up", "up"),
        ("scroll to top", "top"),
        ("scroll to bottom", "bottom"),
    ):
        r = route_deterministic_command(phrase, apps)
        assert r is not None and r.action == "SCROLL_PAGE" and r.target_id == expected_dir

    r_fip = route_deterministic_command("find edge computing on this page", apps)
    assert r_fip is not None and r_fip.action == "FIND_IN_PAGE" and r_fip.target_id == "edge computing"

    r_res = route_deterministic_command("research local voice assistants", apps)
    assert r_res is not None and r_res.action == "ASK_LOCAL_LLM" and r_res.detailed_llm is True

    r_sum = route_deterministic_command("give a summarize of the web page in humanizr language", apps)
    assert r_sum is not None and r_sum.action == "SUMMARISE_CONTEXT" and r_sum.target_id == "__ACTIVE_PAGE__"

    for ext in ("search google for quantum computing", "open youtube.com"):
        r_blk = route_deterministic_command(ext, apps)
        assert r_blk is not None and r_blk.action == "BLOCKED_POLICY" and r_blk.permitted is False


def test_live_chrome_local_scroll_uia_extract_and_math_action(tmp_path: Path, monkeypatch) -> None:
    import http.server
    import subprocess
    import tempfile
    import threading
    import time

    from app.automation.action_controller import ActionController
    from app.automation import system_control as sysctrl
    from app.core.command_router import CommandRouteResult

    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    cfg = ConfigManager(Path(r"E:\j2.0\NORYX"))
    chrome = next((a for a in cfg.applications if a.id == "chrome" and a.available), None)
    assert chrome is not None, "Chrome must be installed for live Chrome validation"

    act = ActionController(cfg)
    calc_out = act.execute_route(
        CommandRouteResult("CALCULATE", True, False, "", target_id="25*14"),
        "calculate 25 times 14",
    )
    assert calc_out.ok is True and "350" in calc_out.spoken_response

    html = (
        "<html><head><title>NORYX Local Test Article</title>"
        "<style>html,body{min-height:4000px;font-size:20px}</style></head>"
        "<body><h1>Edge Privacy Architecture</h1>"
        "<p>Local speech processing keeps transcripts and files on the laptop hardware without cloud relays.</p>"
        "<div id='pos' style='position:fixed;top:8px;left:8px'>SCROLL_0</div>"
        "<script>window.addEventListener('scroll',()=>{"
        "document.getElementById('pos').textContent='SCROLL_'+Math.round(window.scrollY)});</script>"
        "</body></html>"
    )

    class _Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.end_headers()
            self.wfile.write(html.encode("utf-8"))

        def log_message(self, *_a):
            pass

    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    port = srv.server_address[1]
    threading.Thread(target=srv.serve_forever, daemon=True).start()

    with tempfile.TemporaryDirectory() as td:
        proc = subprocess.Popen(
            [
                chrome.resolved_target,
                f"--user-data-dir={td}",
                "--no-first-run",
                "--no-default-browser-check",
                f"http://127.0.0.1:{port}/",
            ],
            shell=False,
        )
        try:
            cwin = None
            for _ in range(35):
                time.sleep(0.2)
                wins = [
                    w
                    for w in act.window_controller.enumerate_windows(exclude_own=True)
                    if w.process_name.lower() == "chrome.exe" and "sign in" not in w.title.lower()
                ]
                if wins:
                    cwin = wins[0]
                    break
            assert cwin is not None, "Isolated Chrome test window failed to appear"
            time.sleep(1.5)
            act.window_controller.focus_window(cwin, backend="win32")

            sc_res = act.execute_route(
                CommandRouteResult("SCROLL_PAGE", True, False, "", target_id="down", secondary_target="normal"),
                "scroll down",
            )
            assert sc_res.ok is True

            time.sleep(0.35)
            page_txt, win_title = sysctrl.extract_active_window_text(act.window_controller)
            assert "Local Test Article" in win_title or "Chrome" in win_title
            assert "Edge Privacy Architecture" in page_txt or "Local speech processing" in page_txt
            m_scr = [ln for ln in page_txt.splitlines() if ln.strip().startswith("SCROLL_")]
            assert m_scr and m_scr[0] != "SCROLL_0", f"Expected Chrome scroll to advance Y>0, saw {m_scr!r} in:\n{page_txt}"
        finally:
            proc.terminate()
            try:
                proc.wait(timeout=3.0)
            except Exception:
                proc.kill()
            srv.shutdown()
