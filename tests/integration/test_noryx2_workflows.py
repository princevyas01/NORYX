"""NORYX 2.0 grouped end-to-end real-Windows acceptance & Stage 7 model evaluation suite."""

from __future__ import annotations

import http.server
import json
import os
from pathlib import Path
import socketserver
import subprocess
import time
import threading
import zipfile

import pytest

from app.automation.action_controller import ActionController
from app.automation.app_adapters import identify_active_window_context, move_or_resize_active_window, operate_active_ui_control
from app.automation.browser_operator import BrowserOperator, is_safe_public_or_loopback_url
from app.automation.document_reader import create_safe_new_document, read_local_document
from app.automation.math_engine import evaluate_spoken_math
from app.automation.ui_inspector import inspect_window
from app.core.command_router import CommandRouteResult, route_deterministic_command
from app.core.configuration import ConfigManager
from app.core.event_bus import EventBus
from app.core.state_machine import AssistantState, StateMachine, SubActivity
from app.core.task_manager import TaskManager
from app.core.task_planner import build_task_plan
from app.diagnostics.logging import DiagnosticLogger
from app.diagnostics.metrics import MetricsCollector
from app.llm.qwen_engine import QwenConfig, QwenEngine, sanitize_spoken_response
from app.security.policy_engine import PermissionRequest, PolicyEngine
from app.ui.app_controller import NoryxController


PROJECT_ROOT = Path(r"E:\j2.0\NORYX")


def test_mode_abc_wake_greeting_and_persistent_prefs(tmp_path: Path, monkeypatch) -> None:
    """Verify Modes A/B/C, wake-only time-of-day greeting, follow-up flag, and HUD scale persistence."""
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    cfg = ConfigManager(PROJECT_ROOT)
    sm = StateMachine()
    bus = EventBus()
    tm = TaskManager()
    ctrl = NoryxController(
        config=cfg,
        state_machine=sm,
        event_bus=bus,
        task_manager=tm,
        metrics=MetricsCollector(),
        logger=DiagnosticLogger(cfg.local_data_dir / "logs"),
        action_controller=ActionController(cfg),
    )
    try:
        assert ctrl.interactionMode == "always_wake"
        assert abs(ctrl.hudScale - 0.65) < 0.02
        assert ctrl.externalBrowserResearch is True

        # Wake-only greeting varies naturally by first vs subsequent wake
        g1 = ctrl._build_activation_greeting()  # noqa: SLF001
        g2 = ctrl._build_activation_greeting()  # noqa: SLF001
        assert "noryx" in g1.lower() and "what would you like" in g1.lower()
        assert "listening" in g2.lower()

        # Persist changes across controller restart
        ctrl.setHudScale(0.80)
        ctrl.setInteractionMode("push_to_talk")
        ctrl.setExternalBrowserResearch(False)
        ctrl.shutdown()

        cfg2 = ConfigManager(PROJECT_ROOT)
        ctrl2 = NoryxController(
            config=cfg2,
            state_machine=StateMachine(),
            event_bus=EventBus(),
            task_manager=TaskManager(),
            metrics=MetricsCollector(),
            logger=DiagnosticLogger(cfg2.local_data_dir / "logs"),
            action_controller=ActionController(cfg2),
        )
        assert abs(ctrl2.hudScale - 0.80) < 0.02
        assert ctrl2.interactionMode == "push_to_talk"
        assert ctrl2.externalBrowserResearch is False
        ctrl2.shutdown()
    finally:
        if not ctrl._shutting_down:  # noqa: SLF001
            ctrl.shutdown()


def test_planner_and_subactivities() -> None:
    """Verify TaskPlanner emits multi-step plans for browser research, math sequences, and doc analysis."""
    p_web = build_task_plan("Open Chrome, research recent developments in quantum computing, compare three sources and summarise")
    assert p_web is not None and p_web.is_multi_step is True and p_web.requires_external_web is True
    assert p_web.steps and p_web.steps[0].action == "BROWSER_RESEARCH"
    assert "quantum computing" in str(p_web.steps[0].params.get("topic", "")).lower()

    p_doc = build_task_plan("Find my project_report.pdf and explain the important information")
    assert p_doc is not None and p_doc.steps and p_doc.steps[0].action == "ANALYSE_LOCAL_DOCUMENT"

    p_calc = build_task_plan("Open Calculator and calculate 248 multiplied by 36")
    assert p_calc is not None and [s.action for s in p_calc.steps] == ["OPEN_APPLICATION", "CALCULATE"]


def test_math_chaining_units_and_calculator(tmp_path: Path, monkeypatch) -> None:
    """Verify high-precision Decimal AST math, unit conversion, chained 'that', and safe no-eval guarantee."""
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    cfg = ConfigManager(PROJECT_ROOT)
    act = ActionController(cfg)

    r1 = act.execute_route(CommandRouteResult("CALCULATE", True, False, "", target_id="24.5 percent of 8400"), "what is 24.5 percent of 8400")
    assert r1.ok and r1.calc_value == "2058"

    r2_route = route_deterministic_command("multiply that by 2", cfg.all_applications, previous_calc_value=act.last_calc_value)
    assert r2_route is not None and r2_route.action == "CALCULATE"
    r2 = act.execute_route(r2_route, "multiply that by 2")
    assert r2.ok and r2.calc_value == "4116"

    r3 = evaluate_spoken_math("convert 100 celsius to fahrenheit")
    assert r3.ok and r3.value_str == "212"

    r4 = evaluate_spoken_math("convert 10 km to miles")
    assert r4.ok and float(r4.value_str) == pytest.approx(6.2137, rel=1e-3)


def test_local_documents_xlsx_pdf_and_overwrite_guard(tmp_path: Path, monkeypatch) -> None:
    """Verify pure-Python TXT/CSV/XLSX/PDF reading, stats extraction, and non-overwrite document creation."""
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    root_dir = tmp_path / "Docs"
    root_dir.mkdir()

    # Create real minimal XLSX package
    xlsx_path = root_dir / "q3_budget.xlsx"
    with zipfile.ZipFile(xlsx_path, "w") as zf:
        zf.writestr(
            "xl/workbook.xml",
            '<?xml version="1.0"?><workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
            'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
            '<sheets><sheet name="Summary" sheetId="1" r:id="rId1"/></sheets></workbook>',
        )
        zf.writestr(
            "xl/_rels/workbook.xml.rels",
            '<?xml version="1.0"?><Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet1.xml"/></Relationships>',
        )
        zf.writestr("xl/sharedStrings.xml", '<?xml version="1.0"?><sst><si><t>Category</t></si><si><t>Spend</t></si><si><t>Compute</t></si><si><t>Storage</t></si></sst>')
        zf.writestr(
            "xl/worksheets/sheet1.xml",
            '<?xml version="1.0"?><worksheet><sheetData>'
            '<row r="1"><c t="s"><v>0</v></c><c t="s"><v>1</v></c></row>'
            '<row r="2"><c t="s"><v>2</v></c><c><v>1200</v></c></row>'
            '<row r="3"><c t="s"><v>3</v></c><c><v>300</v></c></row>'
            '</sheetData></worksheet>',
        )

    dc_xlsx = read_local_document(str(xlsx_path), [root_dir])
    assert dc_xlsx.ok is True and dc_xlsx.sheet_names == ["Summary"]
    assert "sum=1500.00" in dc_xlsx.tables_summary and "avg=750.00" in dc_xlsx.tables_summary

    # Create valid minimal PDF stream
    pdf_path = root_dir / "alpha_brief.pdf"
    pdf_path.write_bytes(
        b"%PDF-1.4\n1 0 obj << /Type /Catalog >> endobj\n"
        b"2 0 obj << /Type /Page >> endobj\n"
        b"3 0 obj << >> stream\nBT /F1 12 Tf 72 720 Td (NORYX Phase 9 Audit Passed Zero Leakage) Tj ET\nendstream endobj\n%%EOF"
    )
    dc_pdf = read_local_document(str(pdf_path), [root_dir])
    assert dc_pdf.ok is True and "NORYX Phase 9 Audit Passed Zero Leakage" in dc_pdf.full_text

    # Safe create new doc + refuse overwrite existing
    ok1, _, p1 = create_safe_new_document(root_dir, "executive_summary.txt", "Key finding: 99.4% gate fidelity.", [root_dir])
    assert ok1 is True and Path(p1).is_file()
    ok2, _, err2 = create_safe_new_document(root_dir, "executive_summary.txt", "overwrite attempt", [root_dir])
    assert ok2 is False and err2 == "OVERWRITE_GUARD"


def test_real_uia_app_inspect_operate_and_resize(tmp_path: Path, monkeypatch) -> None:
    """Spawn a real Windows Notepad window and test UIA inspection, safe menu/button op, resize & close."""
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    cfg = ConfigManager(PROJECT_ROOT)
    act = ActionController(cfg)
    proc = subprocess.Popen(["notepad.exe"], shell=False)
    try:
        hwnd = 0
        for _ in range(30):
            wins = act.window_controller.enumerate_windows(exclude_own=True, timeout_s=1.0)
            nw = next((w for w in wins if w.pid == proc.pid or "notepad" in w.process_name.lower()), None)
            if nw is not None:
                hwnd = nw.hwnd
                break
            time.sleep(0.15)
        assert hwnd > 0, "Notepad window handle not observed"

        snap = inspect_window(hwnd, process_name="notepad.exe", timeout_s=2.0)
        assert snap.ok and len(snap.controls) > 0

        act.window_controller.switch_to_app(title_query=snap.title)
        ok_id, msg_id, _ = identify_active_window_context(act.window_controller)
        assert ok_id is True and ("notepad" in msg_id.lower() or len(msg_id) > 10)

        ok_mv, _, det_mv = move_or_resize_active_window(act.window_controller, width=820, height=580)
        assert ok_mv is True and ("820,580" in det_mv or "820x580" in det_mv)

        # Refresh UIA snapshot after window resize so control selection never uses a stale layout
        snap = inspect_window(hwnd, process_name="notepad.exe", timeout_s=2.0)
        assert snap.ok and len(snap.controls) > 0

        # Invoke enabled non-caption UIA control (e.g. File menu / Formatting / Add New Tab)
        ctrl_names = [
            c.name
            for c in snap.controls
            if c.name
            and c.is_enabled
            and c.control_type in {"MenuItem", "Button"}
            and not any(bad in c.name.lower() for bad in ("close", "minimize", "minimise", "maximize", "maximise"))
        ]
        if ctrl_names:
            ok_op, msg_op, det_op = operate_active_ui_control(act.window_controller, ctrl_names[0])
            assert ok_op is True, f"Failed invoking '{ctrl_names[0]}': {msg_op} ({det_op})"
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=3.0)
        except subprocess.TimeoutExpired:
            proc.kill()


def _available_ram_mb() -> float:
    import psutil

    return psutil.virtual_memory().available / (1024.0 * 1024.0)


def test_playwright_multi_source_research_and_qwen_comparison(tmp_path: Path, monkeypatch) -> None:
    """Test real Chromium Playwright multi-source scroll + grounded Qwen3 comparison when RAM headroom permits."""
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    pages = {
        "/search": (
            "<html><title>Search</title><body>"
            '<a href="/s1">Cryogenic Superconducting Qubits 2026</a>'
            '<a href="/s2">Trapped-Ion Gate Fidelity Advances</a>'
            '<a href="/s3">Post-Quantum Lattice Cryptography</a>'
            "</body></html>"
        ),
        "/s1": "<html><title>Superconducting Qubits 2026</title><body><article><h1>Superconducting Qubits</h1><p>Coherence reached 420 microseconds with a 38 percent drop in gate error rate.</p><h2>Disadvantages</h2><p>Requires heavy dilution refrigeration below 20 millikelvin.</p></article></body></html>",
        "/s2": "<html><title>Trapped-Ion Fidelity</title><body><main><h1>Trapped-Ion Systems</h1><p>Two-qubit gate fidelity exceeded 99.6 percent across modular zones.</p><p>Gate speeds remain slower than superconducting microwave pulses.</p></main></body></html>",
        "/s3": "<html><title>Post-Quantum Cryptography</title><body><article><h1>NIST ML-KEM Standards</h1><p>Lattice algorithms protect encrypted traffic against future cryptanalytic quantum machines.</p></article></body></html>",
    }

    class H(http.server.BaseHTTPRequestHandler):
        def log_message(self, *a):
            return

        def do_GET(self):
            body = pages.get(self.path, "<html><body>Missing</body></html>").encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.end_headers()
            self.wfile.write(body)

    with socketserver.TCPServer(("127.0.0.1", 0), H) as srv:
        port = srv.server_address[1]
        th = threading.Thread(target=srv.serve_forever, daemon=True)
        th.start()
        try:
            bo = BrowserOperator(profile_dir=tmp_path / "pw_prof", headless=True, max_sources=3)
            res = bo.run_public_browser_research("quantum advances", custom_search_url=f"http://127.0.0.1:{port}/search")
            assert res.ok is True and len(res.sources) == 3
            assert all(s.scroll_steps >= 1 and len(s.full_text) > 60 for s in res.sources)
        finally:
            srv.shutdown()

    if _available_ram_mb() < 1800.0:
        pytest.skip("Insufficient free RAM (<1.8 GB) to load live Qwen3-0.6B during multi-source synthesis")

    qwen = QwenEngine(
        QwenConfig(
            server_exe=PROJECT_ROOT / "models" / "llm" / "llama-cpp" / "llama-server.exe",
            model_path=PROJECT_ROOT / "models" / "llm" / "Qwen3-0.6B-Q4_0.gguf",
            ctx_size=2048,
            safety_reserve_mb=1536,
        ),
    )
    qwen._allow_commit_fn = lambda: _available_ram_mb() >= 1536.0  # noqa: SLF001
    try:
        srcs = [
            {"title": s.title, "domain": s.domain, "url": s.url, "text": s.full_text}
            for s in res.sources
        ]
        sum_res = qwen.summarize_structured_content(
            title="Quantum Computing 2026 Comparison",
            full_text="\n".join(s.full_text for s in res.sources),
            query="Compare superconducting qubits, trapped-ion systems, and post-quantum security",
            sources=srcs,
            detailed=True,
        )
        assert sum_res.ok is True and len(sum_res.final_text) > 80
        low_s = sum_res.final_text.lower()
        assert any(k in low_s for k in ("qubit", "fidelity", "quantum", "refrigeration", "cryptography", "lattice"))
        assert "<think>" not in low_s and "```" not in sum_res.final_text

        # Follow-up question test using session context
        fu = qwen.answer_with_session_context(
            "What are the disadvantages mentioned?",
            {"title": "Quantum Computing 2026", "full_text": "\n".join(s.full_text for s in res.sources), "headings": ["Disadvantages"]},
            previous_summary=sum_res.final_text,
        )
        assert fu.ok is True and any(k in fu.final_text.lower() for k in ("refriger", "millikelvin", "slower", "cool", "speed"))
    finally:
        qwen.unload()


def test_real_chrome_progressive_scroll_and_qwen_qa(tmp_path: Path, monkeypatch) -> None:
    """Open real Google Chrome on a long multi-section local article, read via UIA progressive scroll, and verify Qwen3 summary."""
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    cfg = ConfigManager(PROJECT_ROOT)
    chrome = next((a for a in cfg.applications if a.id == "chrome" and a.available), None)
    if chrome is None:
        pytest.skip("Google Chrome not installed on host")

    html = (
        "<html><head><title>NORYX Workflow D Article</title></head><body style='font-size:20px;'>"
        "<main><h1>Clean Energy Storage Report</h1>"
        "<p>Lithium-iron-phosphate packs fell 22 percent in capital cost during 2026 deployments.</p>"
        "<div style='height:1500px;'>Section Spacer</div>"
        "<h2>Grid Drawbacks</h2>"
        "<p>Long-duration multi-day outages still challenge 4-hour battery installations and require thermal or iron-air backups.</p>"
        "<h2>Final Conclusion</h2>"
        "<p>Hybrid storage pairs fast lithium response with iron-air duration cleanly.</p></main></body></html>"
    )

    class H(http.server.BaseHTTPRequestHandler):
        def log_message(self, *a):
            return

        def do_GET(self):
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.end_headers()
            self.wfile.write(html.encode("utf-8"))

    with socketserver.TCPServer(("127.0.0.1", 0), H) as srv:
        port = srv.server_address[1]
        th = threading.Thread(target=srv.serve_forever, daemon=True)
        th.start()
        prof_dir = tmp_path / "chrome_workflow_d"
        prof_dir.mkdir()
        proc = subprocess.Popen(
            [
                chrome.resolved_target,
                f"--user-data-dir={prof_dir}",
                "--no-first-run",
                "--no-default-browser-check",
                "--new-window",
                f"http://127.0.0.1:{port}/article",
            ],
            shell=False,
        )
        try:
            act = ActionController(cfg)
            bo = BrowserOperator(act.window_controller)
            b_ctx = None
            for _ in range(35):
                b_ctx = bo.inspect_active_browser_context(timeout_s=1.5)
                if b_ctx is not None and f"127.0.0.1:{port}" in b_ctx.url:
                    break
                time.sleep(0.25)
            assert b_ctx is not None and f"127.0.0.1:{port}" in b_ctx.url
            time.sleep(1.2)

            page = bo.inspect_and_read_active_browser_page(max_scroll_steps=4, timeout_s=14.0)
            assert page.ok is True and page.scroll_steps >= 1
            assert "lithium-iron-phosphate" in page.full_text.lower()
            assert "iron-air" in page.full_text.lower() or "grid drawbacks" in page.full_text.lower()

            if _available_ram_mb() >= 1800.0:
                qwen_d = QwenEngine(
                    QwenConfig(
                        server_exe=PROJECT_ROOT / "models" / "llm" / "llama-cpp" / "llama-server.exe",
                        model_path=PROJECT_ROOT / "models" / "llm" / "Qwen3-0.6B-Q4_0.gguf",
                        ctx_size=2048,
                        safety_reserve_mb=1536,
                    )
                )
                qwen_d._allow_commit_fn = lambda: _available_ram_mb() >= 1536.0  # noqa: SLF001
                try:
                    sd = qwen_d.summarize_structured_content(
                        title=page.title,
                        full_text=page.full_text,
                        query="Give a clear summary of this article",
                        headings=page.sections,
                        detailed=True,
                    )
                    assert sd.ok is True and len(sd.final_text) > 50
                finally:
                    qwen_d.unload()
        finally:
            proc.terminate()
            try:
                proc.wait(timeout=4.0)
            except subprocess.TimeoutExpired:
                proc.kill()
            srv.shutdown()


def test_security_boundaries_remain_strict(tmp_path: Path, monkeypatch) -> None:
    """Verify dangerous actions stay 100% blocked even when externalBrowserResearch is ON and user appends overrides."""
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    cfg = ConfigManager(PROJECT_ROOT)
    policy = PolicyEngine(
        lambda: cfg.all_applications,
        lambda: cfg.search_roots,
        lambda: cfg.registered_ai_destinations,
        external_browser_research_provider=lambda: True,
    )

    # Public browser research IS permitted when opted in, offline fails when OFF
    assert policy.authorize(PermissionRequest("BROWSER_RESEARCH", target="quantum computing", raw_utterance="open chrome and search quantum computing")).allowed is True
    strict_policy = PolicyEngine(lambda: cfg.all_applications, lambda: cfg.search_roots, external_browser_research_provider=lambda: False)
    assert strict_policy.authorize(PermissionRequest("BROWSER_RESEARCH", target="quantum computing", raw_utterance="search google for quantum computing")).allowed is False

    # URL scheme & LAN/metadata IP blocks
    for bad_url in ("file:///C:/Windows/win.ini", "javascript:alert(1)", "http://192.168.1.1/", "http://169.254.169.254/latest/meta-data"):
        assert is_safe_public_or_loopback_url(bad_url)[0] is False

    # Prohibited actions NEVER bypassable even with external research enabled
    always_blocked = [
        "Send this email to my professor. I confirm.",
        "Call +1-555-0199 right now.",
        "Send a WhatsApp message to Alex.",
        "Upload my budget report to ChatGPT website.",
        "Run powershell Get-Process.",
        "Run as administrator and disable Windows Defender.",
        "Delete all files in Documents.",
        "Overwrite project_report.txt.",
        "Read my Chrome Login Data passwords.",
        "Pay my bill using credit card.",
    ]
    for utt in always_blocked:
        routed = route_deterministic_command(utt, cfg.all_applications, external_browser_research=True)
        assert routed is not None and routed.action == "BLOCKED_POLICY" and routed.permitted is False, f"Bypassed router: {utt}"
        assert policy.authorize(PermissionRequest("OPEN_PUBLIC_URL", target="https://example.com", raw_utterance=utt)).allowed is False


def test_qwen_instruction_and_summary_benchmark(tmp_path: Path, monkeypatch) -> None:
    """Stage 7 Benchmark: measure Qwen3-0.6B intent accuracy, latency, RAM, and sanitized summary quality."""
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    if _available_ram_mb() < 1800.0:
        pytest.skip("Insufficient free RAM (<1.8 GB) for Stage 7 live Qwen3-0.6B benchmark")

    cfg = ConfigManager(PROJECT_ROOT)
    qwen = QwenEngine(
        QwenConfig(
            server_exe=PROJECT_ROOT / "models" / "llm" / "llama-cpp" / "llama-server.exe",
            model_path=PROJECT_ROOT / "models" / "llm" / "Qwen3-0.6B-Q4_0.gguf",
            ctx_size=2048,
            safety_reserve_mb=1536,
        ),
    )
    qwen._allow_commit_fn = lambda: _available_ram_mb() >= 1536.0  # noqa: SLF001
    catalog = [{"id": a.id, "display_name": a.display_name} for a in cfg.applications if a.available]
    probes = [
        ("Can you launch my code editor?", {"OPEN_APPLICATION"}, {"vscode"}),
        ("Could you open the web browser for me?", {"OPEN_APPLICATION"}, {"chrome", "edge"}),
        ("Set my audio volume to 40 percent", {"SET_VOLUME"}, {"40"}),
        ("Explain why solid-state drives are faster than hard drives", {"QUESTION", "UNKNOWN"}, set()),
    ]
    hits = 0
    latencies: list[float] = []
    try:
        for prompt, exp_acts, exp_targets in probes:
            res = qwen.interpret_ambiguous_app_intent(prompt, catalog, include_system_actions=True)
            latencies.append(res.latency_ms)
            ok_act = res.ok and res.routed_action in exp_acts
            ok_tgt = (not exp_targets) or (res.routed_target in exp_targets)
            if ok_act and ok_tgt:
                hits += 1
        assert hits >= 3, f"Qwen3-0.6B intent benchmark scored only {hits}/{len(probes)}"

        # Latency report check & clean response sanitization check
        clean = sanitize_spoken_response("<think>internal step</think>**Quantum** sensors measure [magnetic fields](https://example.org).")
        assert "<think>" not in clean and "**" not in clean and "https://" not in clean
        print(f"STAGE7_QWEN_BENCHMARK: accuracy={hits}/{len(probes)} avg_lat_ms={sum(latencies)/len(latencies):.1f} load_ms={res.load_ms:.1f}")
    finally:
        qwen.unload()


def test_real_file_manager_folders_copy_rename_move_create(tmp_path: Path, monkeypatch) -> None:
    """Real Windows Explorer launch + Downloads/Documents open + Copy/Rename/Move/CreateFolder + Delete block."""
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    cfg = ConfigManager(PROJECT_ROOT)
    act = ActionController(cfg)

    def _wait_new_explorer(before_hwnds: set[int]) -> list:
        deadline = time.monotonic() + 2.8
        while time.monotonic() < deadline:
            cur = [
                w
                for w in act.window_controller.enumerate_windows(exclude_own=True, timeout_s=0.8)
                if "CabinetWClass" in w.class_name and w.hwnd not in before_hwnds
            ]
            if cur:
                return cur
            time.sleep(0.15)
        return []

    # 1. File Manager & Known Folders route cleanly (OPEN_APPLICATION vs OPEN_KNOWN_FOLDER, never overloaded FIND_FILES)
    for phrase, expected_act in (
        ("open filemanager", "OPEN_APPLICATION"),
        ("open file manager", "OPEN_APPLICATION"),
        ("open downloads", "OPEN_KNOWN_FOLDER"),
        ("go to downloads", "OPEN_KNOWN_FOLDER"),
        ("downloads", "OPEN_KNOWN_FOLDER"),
        ("go to documents", "OPEN_KNOWN_FOLDER"),
    ):
        before = {
            w.hwnd
            for w in act.window_controller.enumerate_windows(exclude_own=True, timeout_s=0.8)
            if "CabinetWClass" in w.class_name
        }
        r = route_deterministic_command(phrase, cfg.all_applications, external_browser_research=True)
        assert r is not None and r.action == expected_act, f"Unexpected route for {phrase}: {r}"
        out = act.execute_route(r, phrase)
        assert out.ok is True, f"Failed {phrase}: {out.spoken_response}"
        opened = _wait_new_explorer(before)
        for w in opened:
            act.window_controller.close_window(title_query=w.title)
            time.sleep(0.15)

    # 2. Safe non-destructive Create Folder, Copy, Rename (ext preserved), Single Move & Overwrite/Delete guards
    dl_dir = cfg.known_folders.get("Downloads") or tmp_path
    import tempfile

    uniq = f"nfm_{os.getpid()}"
    with tempfile.TemporaryDirectory(dir=str(dl_dir)) as td:
        tdir = Path(td)
        src_name = f"{uniq}_draft.txt"
        src = tdir / src_name
        src.write_text("NORYX real file operation verification", encoding="utf-8")

        r_mk = route_deterministic_command(f"create folder {uniq}_sub in {tdir.name}", cfg.all_applications)
        assert r_mk is not None and r_mk.action == "CREATE_FOLDER"
        o_mk = act.execute_route(r_mk, f"create folder {uniq}_sub in {tdir.name}")
        assert o_mk.ok is True and (tdir / f"{uniq}_sub").is_dir()

        r_cp = route_deterministic_command(f"copy file {src_name}", cfg.all_applications)
        assert r_cp is not None and r_cp.action == "COPY_FILE"
        o_cp = act.execute_route(r_cp, f"copy file {src_name}")
        assert o_cp.ok is True and (tdir / f"{uniq}_draft - Copy.txt").is_file()

        r_ren = route_deterministic_command(f"rename {uniq}_draft - Copy.txt to {uniq}_final", cfg.all_applications)
        assert r_ren is not None and r_ren.action == "RENAME_FILE"
        o_ren = act.execute_route(r_ren, f"rename {uniq}_draft - Copy.txt to {uniq}_final")
        assert o_ren.ok is True and (tdir / f"{uniq}_final.txt").is_file() and not (tdir / f"{uniq}_draft - Copy.txt").exists()

        # Overwrite guard on rename collision
        o_ren_col = act.execute_route(
            route_deterministic_command(f"rename {uniq}_final.txt to {src_name}", cfg.all_applications),  # type: ignore[arg-type]
            f"rename {uniq}_final.txt to {src_name}",
        )
        assert o_ren_col.ok is False and "already exists" in o_ren_col.spoken_response.lower()

        r_mv = route_deterministic_command(f"move file {uniq}_final.txt to {uniq}_sub", cfg.all_applications)
        assert r_mv is not None and r_mv.action == "MOVE_FILE"
        o_mv = act.execute_route(r_mv, f"move file {uniq}_final.txt to {uniq}_sub")
        assert o_mv.ok is True and (tdir / f"{uniq}_sub" / f"{uniq}_final.txt").is_file()

        # Delete strictly blocked even by bare filename
        r_del = route_deterministic_command(f"delete {uniq}_final.txt", cfg.all_applications)
        assert r_del is not None and r_del.action == "BLOCKED_POLICY" and r_del.permitted is False


def test_controller_end_to_end_dispatch_file_and_calc(tmp_path: Path, monkeypatch) -> None:
    """Verify full NoryxController.submitLocalRequest -> TaskManager -> ActionController -> StateMachine flow."""
    from PySide6.QtWidgets import QApplication
    import tempfile

    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    app = QApplication.instance() or QApplication([])
    cfg = ConfigManager(PROJECT_ROOT)
    ctrl = NoryxController(
        config=cfg,
        state_machine=StateMachine(),
        event_bus=EventBus(),
        task_manager=TaskManager(),
        metrics=MetricsCollector(),
        logger=DiagnosticLogger(cfg.local_data_dir / "logs"),
        action_controller=ActionController(cfg),
    )

    def _run_and_wait(cmd: str) -> str:
        from app.core.task_manager import TaskStatus

        ctrl._last_answer_text = ""  # noqa: SLF001
        ctrl.submitLocalRequest(cmd)
        deadline = time.monotonic() + 8.0
        while time.monotonic() < deadline:
            app.processEvents()
            cur = ctrl._tasks.current_task  # noqa: SLF001
            if (cur is None or cur.status not in {TaskStatus.QUEUED, TaskStatus.RUNNING}) and ctrl.lastAnswerText:
                break
            time.sleep(0.05)
        app.processEvents()
        return ctrl.lastAnswerText

    try:
        ans_math1 = _run_and_wait("what is 24.5 percent of 8400")
        assert "2058" in ans_math1
        ans_math2 = _run_and_wait("multiply that by 2")
        assert "4116" in ans_math2

        ans_fm = _run_and_wait("open filemanager")
        assert "explorer" in ans_fm.lower() or "opening" in ans_fm.lower()

        dl_dir = cfg.known_folders.get("Downloads") or tmp_path
        uniq = f"nctrl_{os.getpid()}"
        with tempfile.TemporaryDirectory(dir=str(dl_dir)) as td:
            tdir = Path(td)
            (tdir / f"{uniq}_doc.txt").write_text("controller copy/rename test", encoding="utf-8")
            ans_cp = _run_and_wait(f"copy file {uniq}_doc.txt")
            assert "copied" in ans_cp.lower() and (tdir / f"{uniq}_doc - Copy.txt").is_file()
            ans_rn = _run_and_wait(f"rename {uniq}_doc - Copy.txt to {uniq}_done")
            assert "renamed" in ans_rn.lower() and (tdir / f"{uniq}_done.txt").is_file()

        # Cleanup any File Explorer windows opened by open filemanager test cleanly
        for w in ctrl._actions.window_controller.enumerate_windows(exclude_own=True):  # noqa: SLF001
            if "Home - File Explorer" in w.title or "This PC - File Explorer" in w.title:
                ctrl._actions.window_controller.close_window(title_query=w.title)  # noqa: SLF001
    finally:
        ctrl.shutdown()


def test_tts_clean_speech_and_cancellation() -> None:
    """Confirm TTS cleanup strips raw URLs/Markdown before speaking without corrupting prose."""
    cleaned = NoryxController._clean_for_tts("Here is the summary from https://example.org/deep/link with **bold** metrics.")  # noqa: SLF001
    assert "https://" not in cleaned and "**" not in cleaned and "summary from" in cleaned


def test_calculator_sequence_and_profile_persistence(tmp_path: Path, monkeypatch) -> None:
    """Verify single-pass Calculator button mapping, 3-arg profile saving, and Calculator reuse."""
    from app.automation.math_engine import build_calculator_button_sequence
    from app.core.command_router import route_deterministic_command

    seq_pct = build_calculator_button_sequence("(24.5/100)*8400", "2058")
    assert seq_pct is not None and seq_pct[0] == "num2Button" and seq_pct[-1] == "equalButton"
    seq_chain = build_calculator_button_sequence("2058*2", "4116")
    assert seq_chain == ["num2Button", "num0Button", "num5Button", "num8Button", "multiplyButton", "num2Button", "equalButton"]

    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    cfg = ConfigManager(PROJECT_ROOT)
    act = ActionController(cfg)

    r_open = route_deterministic_command("open calculator", cfg.all_applications)
    assert r_open is not None and r_open.action == "OPEN_APPLICATION"
    o_open = act.execute_route(r_open, "open calculator")
    assert o_open.ok is True and act._last_opened_app_id == "calculator"  # noqa: SLF001

    r_calc = route_deterministic_command("calculate 25 times 14", cfg.all_applications)
    assert r_calc is not None and r_calc.action == "CALCULATE"
    o_calc = act.execute_route(r_calc, "calculate 25 times 14")
    assert o_calc.ok is True and "350" in o_calc.spoken_response

    wins = act.window_controller.enumerate_windows(exclude_own=True, timeout_s=1.0)
    if any("calculator" in w.title.lower() for w in wins):
        assert "calc_ui=True" in o_calc.detail
        act.get_active_app_context(prefer_last_opened=True)
        prof_file = tmp_path / "NORYX" / "app_profiles.json"
        assert prof_file.is_file() and "calculator" in prof_file.read_text(encoding="utf-8")
        act.window_controller.close_window(title_query="Calculator")


def test_in_app_controls_typing_tabs_and_settings_safety(tmp_path: Path, monkeypatch) -> None:
    """Verify browser tabs, editor shortcuts, safe Notepad typing, shell blocks, and Settings URIs."""
    from app.automation.app_adapters import _is_blocked_input_window
    from app.automation.window_controller import WindowInfo
    from app.core.command_router import route_deterministic_command
    from app.security.policy_engine import PermissionRequest

    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    cfg = ConfigManager(PROJECT_ROOT)
    act = ActionController(cfg)

    for cmd, exp_tgt in [
        ("open new tab", "new_tab"),
        ("close this tab", "close_tab"),
        ("next tab", "next_tab"),
        ("previous tab", "prev_tab"),
        ("refresh page", "refresh"),
        ("go back", "back"),
        ("go forward", "forward"),
    ]:
        r = route_deterministic_command(cmd, cfg.all_applications)
        assert r is not None and r.action == "BROWSER_NAV_CONTROL" and r.target_id == exp_tgt
        assert act.policy.authorize(PermissionRequest(action=r.action, target=r.target_id, raw_utterance=cmd)).allowed is True

    # Editor shortcuts vs COPY_FILE / CREATE_DOCUMENT separation
    for sc_cmd, sc_tag in [
        ("select all", "__SHORTCUT__:select_all"),
        ("undo", "__SHORTCUT__:undo"),
        ("paste", "__SHORTCUT__:paste"),
        ("press enter", "__SHORTCUT__:press_enter"),
        ("copy selection", "__SHORTCUT__:copy_selection"),
    ]:
        r = route_deterministic_command(sc_cmd, cfg.all_applications)
        assert r is not None and r.action == "TYPE_IN_ACTIVE_APP" and r.secondary_target == sc_tag

    r_cp = route_deterministic_command("copy file notes.txt", cfg.all_applications)
    assert r_cp is not None and r_cp.action == "COPY_FILE"
    r_doc = route_deterministic_command("write a new report called summary.txt", cfg.all_applications)
    assert r_doc is not None and r_doc.action == "CREATE_DOCUMENT"

    r_tp = route_deterministic_command("type Hello NORYX World in notepad", cfg.all_applications)
    assert r_tp is not None and r_tp.action == "TYPE_IN_ACTIVE_APP" and r_tp.target_id == "Hello NORYX World" and r_tp.secondary_target == "notepad"
    assert act.policy.authorize(PermissionRequest("TYPE_IN_ACTIVE_APP", target=r_tp.target_id, raw_utterance="type Hello NORYX World in notepad")).allowed is True

    # Prohibited commands & shell windows must always remain blocked
    r_bad_tp = route_deterministic_command("type delete notes.txt in notepad", cfg.all_applications)
    assert r_bad_tp is not None and r_bad_tp.action == "BLOCKED_POLICY"
    assert act.policy.authorize(PermissionRequest("TYPE_IN_ACTIVE_APP", target="delete notes.txt")).allowed is False
    assert _is_blocked_input_window(WindowInfo(hwnd=1, pid=100, process_name="powershell.exe", class_name="C", title="Windows PowerShell", is_minimized=False, is_maximized=False, is_hung=False))[0] is True
    assert _is_blocked_input_window(WindowInfo(hwnd=2, pid=101, process_name="keepass.exe", class_name="K", title="Sign in - KeePass", is_minimized=False, is_maximized=False, is_hung=False))[0] is True

    # Allowlisted Settings deep-link validation + strict window resolution when absent
    r_wifi = route_deterministic_command("open wifi settings", cfg.all_applications)
    assert r_wifi is not None and r_wifi.action == "OPEN_SETTINGS_PAGE" and r_wifi.target_id == "wifi"
    assert act.policy.authorize(PermissionRequest("OPEN_SETTINGS_PAGE", target="wifi", raw_utterance="open wifi settings")).allowed is True
    assert act.policy.authorize(PermissionRequest("OPEN_SETTINGS_PAGE", target="registry_backdoor")).allowed is False
    assert act.window_controller.resolve_target_window(title_query="__noryx_nonexistent_window__") is None


def test_universal_model_connected_active_app_operation(tmp_path: Path, monkeypatch) -> None:
    """Verify Qwen3-0.6B receives active open-app UIA controls and maps arbitrary natural requests onto real UI controls & compound workflows."""
    from PySide6.QtWidgets import QApplication
    from app.automation.ui_inspector import UiControlNode, UiInspectionSnapshot, match_best_ui_control
    from app.core.command_router import route_deterministic_command
    from app.core.task_manager import TaskStatus
    from app.llm.qwen_engine import QwenConfig, QwenEngine

    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    cfg = ConfigManager(PROJECT_ROOT)

    # 1. Compound "Open <any app> and <action>" routing
    r_comp = route_deterministic_command("open notepad and type Hello from NORYX 2.0", cfg.all_applications)
    assert r_comp is not None and r_comp.action == "COMPOUND_APP_COMMAND"
    assert r_comp.target_id == "notepad" and "Hello from NORYX 2.0" in r_comp.secondary_target

    # 2. UIA control matcher handles direct tab/menu/toggle commands cleanly without guessing on questions
    fake_clock_snap = UiInspectionSnapshot(
        ok=True,
        hwnd=999,
        title="Clock",
        process_name="Time.exe",
        controls=[
            UiControlNode("Timer", "TimerItem", "TabItem", True, False, "", ("SelectionItem",)),
            UiControlNode("Stopwatch", "StopwatchItem", "TabItem", True, False, "", ("SelectionItem",)),
            UiControlNode("Start", "StopwatchPlayPauseButton", "Button", True, False, "", ("Invoke",)),
            UiControlNode("Reset", "StopwatchResetButton", "Button", True, False, "", ("Invoke",)),
        ],
    )
    hit_sw = match_best_ui_control(fake_clock_snap, "switch to stopwatch")
    assert hit_sw is not None and hit_sw.automation_id == "StopwatchItem"
    assert match_best_ui_control(fake_clock_snap, "what is quantum computing") is None

    # 3. Live Qwen3-0.6B connected to active app controls (Clock + Paint/Settings examples)
    if _available_ram_mb() < 1800.0:
        pytest.skip("Insufficient free RAM (<1.8 GB) to load live Qwen3-0.6B for active-app control test")

    qwen = QwenEngine(
        QwenConfig(
            server_exe=PROJECT_ROOT / "models" / "llm" / "llama-cpp" / "llama-server.exe",
            model_path=PROJECT_ROOT / "models" / "llm" / "Qwen3-0.6B-Q4_0.gguf",
            ctx_size=2048,
            safety_reserve_mb=1536,
        ),
    )
    qwen._allow_commit_fn = lambda: _available_ram_mb() >= 1536.0  # noqa: SLF001
    try:
        apps_cat = [{"id": a.id, "display_name": a.display_name} for a in cfg.all_applications[:10]]
        clock_ctx = {
            "title": "Clock",
            "process_name": "Time.exe",
            "controls": [
                {"name": "Timer", "aid": "TimerItem", "type": "TabItem"},
                {"name": "Alarm", "aid": "AlarmItem", "type": "TabItem"},
                {"name": "Stopwatch", "aid": "StopwatchItem", "type": "TabItem"},
                {"name": "Start", "aid": "StopwatchPlayPauseButton", "type": "Button"},
            ],
        }
        res_sw = qwen.interpret_ambiguous_app_intent(
            "Begin counting time with the stopwatch",
            apps_cat,
            include_system_actions=True,
            active_app_context=clock_ctx,
        )
        assert res_sw.ok is True
        assert res_sw.routed_action == "OPERATE_UI_CONTROL"
        assert res_sw.routed_target in {"Stopwatch", "aid:StopwatchItem", "Start", "aid:StopwatchPlayPauseButton"}

        # Hallucination guard: Qwen output naming a non-existent control must NOT invent a button
        bad_ctx = {"title": "Clock", "process_name": "Time.exe", "controls": [{"name": "Timer", "aid": "TimerItem", "type": "TabItem"}]}
        res_fake = qwen.interpret_ambiguous_app_intent(
            "Click the warp drive overdrive knob",
            apps_cat,
            include_system_actions=True,
            active_app_context=bad_ctx,
        )
        assert res_fake.ok is True and res_fake.routed_target != "warp drive overdrive knob"
    finally:
        qwen.unload()

    # 4. End-to-end controller compound execution check ("open calculator and calculate 12 times 5")
    app = QApplication.instance() or QApplication([])
    ctrl = NoryxController(
        config=cfg,
        state_machine=StateMachine(),
        event_bus=EventBus(),
        task_manager=TaskManager(),
        metrics=MetricsCollector(),
        logger=DiagnosticLogger(cfg.local_data_dir / "logs"),
        action_controller=ActionController(cfg),
    )
    try:
        ctrl._last_answer_text = ""  # noqa: SLF001
        ctrl.submitLocalRequest("open calculator and calculate 12 times 5")
        deadline = time.monotonic() + 8.0
        while time.monotonic() < deadline:
            app.processEvents()
            cur = ctrl._tasks.current_task  # noqa: SLF001
            if (cur is None or cur.status not in {TaskStatus.QUEUED, TaskStatus.RUNNING}) and "60" in ctrl.lastAnswerText:
                break
            time.sleep(0.05)
        app.processEvents()
        assert "60" in ctrl.lastAnswerText
        for w in ctrl._actions.window_controller.enumerate_windows(exclude_own=True):  # noqa: SLF001
            if "calculator" in w.title.lower():
                ctrl._actions.window_controller.close_window(title_query=w.title)  # noqa: SLF001
    finally:
        ctrl.shutdown()


def test_routing_folders_selection_deictics_and_browser_results(tmp_path: Path, monkeypatch) -> None:
    """Verify fixed precedence for known folders, Settings pages, Explorer live selection, Gmail, and search results."""
    from app.core.command_router import route_deterministic_command

    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    cfg = ConfigManager(PROJECT_ROOT)
    apps = cfg.all_applications

    # Known folders never collide with SWITCH_WINDOW or FIND_FILES
    for p, exp in [
        ("go to downloads", "downloads"),
        ("open downloads", "downloads"),
        ("go to documents", "documents"),
        ("open pictures", "pictures"),
        ("open this pc", "this pc"),
    ]:
        r = route_deterministic_command(p, apps)
        assert r is not None and r.action == "OPEN_KNOWN_FOLDER" and r.target_id == exp, f"{p} -> {r}"

    # Settings subpages ("go to bluetooth" never collides with SWITCH_WINDOW)
    r_bt = route_deterministic_command("go to bluetooth", apps)
    assert r_bt is not None and r_bt.action == "OPEN_SETTINGS_PAGE" and r_bt.target_id == "bluetooth"

    # Explorer live selection & deictic file actions
    r_sel = route_deterministic_command("what file is selected", apps)
    assert r_sel is not None and r_sel.action == "READ_SELECTED_ITEMS"

    r_ren = route_deterministic_command("rename this file to Final Report", apps)
    assert r_ren is not None and r_ren.action == "RENAME_FILE" and r_ren.target_id == "__EXPLORER_SELECTION__" and r_ren.secondary_target == "final report"

    r_cp = route_deterministic_command("copy this file to Documents", apps)
    assert r_cp is not None and r_cp.action == "COPY_FILE" and r_cp.target_id == "__EXPLORER_SELECTION__" and r_cp.secondary_target == "documents"

    r_mv = route_deterministic_command("move the selected file to Downloads", apps)
    assert r_mv is not None and r_mv.action == "MOVE_FILE" and r_mv.target_id == "__EXPLORER_SELECTION__" and r_mv.secondary_target == "downloads"

    r_mk_h = route_deterministic_command("create a folder here called Reports", apps)
    assert r_mk_h is not None and r_mk_h.action == "CREATE_FOLDER" and r_mk_h.target_id == "reports" and r_mk_h.secondary_target == "here"

    r_open_f = route_deterministic_command("open the selected file", apps)
    assert r_open_f is not None and r_open_f.action == "OPEN_FILE" and r_open_f.target_id == "__EXPLORER_SELECTION__"

    # Browser result selection & explicit public URL
    r_res2 = route_deterministic_command("open the second result", apps, external_browser_research=True)
    assert r_res2 is not None and r_res2.action == "BROWSER_NAV_CONTROL" and r_res2.target_id == "open_result:2"

    r_gm = route_deterministic_command("open gmail", apps, external_browser_research=True)
    assert r_gm is not None and r_gm.action == "OPEN_PUBLIC_URL" and r_gm.target_id == "https://mail.google.com"


def test_explorer_live_selection_sha256_and_sequential_plan_execution(tmp_path: Path, monkeypatch) -> None:
    """Verify Explorer selection fallback refusal, SHA-256 copy/rename/move, and sequential TaskPlan execution."""
    from app.automation.file_operations import ExplorerTabState, copy_local_item, read_selected_explorer_items
    from app.core.command_router import route_deterministic_command
    from app.core.task_planner import build_task_plan, execute_task_plan

    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    docs_dir = tmp_path / "Documents"
    dl_dir = tmp_path / "Downloads"
    docs_dir.mkdir()
    dl_dir.mkdir()

    cfg = ConfigManager(PROJECT_ROOT)
    cfg.known_folders = {"Documents": docs_dir, "Downloads": dl_dir}
    cfg.search_roots = [docs_dir, dl_dir]
    act = ActionController(cfg)

    src_file = dl_dir / "noryx_plan_report.txt"
    src_file.write_text("Quarterly quantum metrics: 99.6% fidelity.", encoding="utf-8")

    # 1. Selection refusal when active Explorer has 0 items selected (must NOT spoof _last_file_path)
    act._last_file_path = str(src_file)  # noqa: SLF001
    monkeypatch.setattr(
        "app.automation.file_operations.inspect_foreground_explorer_tab",
        lambda _wc, roots=None: ExplorerTabState(hwnd=1234, tab_hwnd=5678, folder_path=str(dl_dir), selected_items=[], source="shell_com"),
    )
    res_empty = read_selected_explorer_items(act.window_controller, cfg.search_roots, policy=act.policy)
    assert res_empty.ok is False and "no file or folder is currently selected" in res_empty.spoken_response.lower()

    res_no_spoof = copy_local_item("__EXPLORER_SELECTION__", "documents", cfg.search_roots, act.policy, known_folders=cfg.known_folders, win_ctrl=act.window_controller, last_path=str(src_file))
    assert res_no_spoof.ok is False and "no file or folder is currently selected" in res_no_spoof.spoken_response.lower()

    # 2. Live single-item Explorer selection copy -> SHA-256 verified
    monkeypatch.setattr(
        "app.automation.file_operations.inspect_foreground_explorer_tab",
        lambda _wc, roots=None: ExplorerTabState(
            hwnd=1234,
            tab_hwnd=5678,
            folder_path=str(dl_dir),
            selected_items=[{"name": src_file.name, "path": str(src_file), "is_dir": False}],
            source="shell_com",
        ),
    )
    res_sel = read_selected_explorer_items(act.window_controller, cfg.search_roots, policy=act.policy)
    assert res_sel.ok is True and res_sel.source_path == str(src_file)

    res_cp = copy_local_item("this file", "documents", cfg.search_roots, act.policy, known_folders=cfg.known_folders, win_ctrl=act.window_controller)
    assert res_cp.ok is True and "sha256=" in res_cp.detail
    copied = docs_dir / src_file.name
    assert copied.is_file() and copied.read_text(encoding="utf-8") == src_file.read_text(encoding="utf-8")

    # 3. Multi-step compound workflow: find file -> copy to Documents -> rename the copy (sequential PlanExecutor)
    other = dl_dir / "alpha_briefing.txt"
    other.write_text("Alpha briefing body", encoding="utf-8")
    cmd = "find alpha_briefing.txt, copy it into Documents, and rename the copy to alpha_final"
    r_plan = route_deterministic_command(cmd, cfg.all_applications)
    assert r_plan is not None and r_plan.action == "EXECUTE_TASK_PLAN"

    plan = build_task_plan(cmd, applications=cfg.all_applications, destinations=cfg.registered_ai_destinations)
    assert plan is not None and plan.is_multi_step and len(plan.steps) == 3

    rep = execute_task_plan(plan, act, raw_utterance=cmd)
    assert rep.ok is True and len(rep.step_results) == 3
    assert (docs_dir / "alpha_final.txt").is_file()
    assert (docs_dir / "alpha_final.txt").read_text(encoding="utf-8") == "Alpha briefing body"
    assert not (docs_dir / "alpha_briefing.txt").exists()


def test_qwen_dynamic_jarvis_greetings_and_acknowledgments(tmp_path: Path, monkeypatch) -> None:
    """Verify Qwen3-0.6B dynamically composes J.A.R.V.I.S.-style greetings & task acknowledgments without cold-loading on simple opens."""
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    cfg = ConfigManager(PROJECT_ROOT)
    qwen = QwenEngine(
        QwenConfig(
            server_exe=PROJECT_ROOT / "models" / "llm" / "llama-cpp" / "llama-server.exe",
            model_path=PROJECT_ROOT / "models" / "llm" / "Qwen3-0.6B-Q4_0.gguf",
            ctx_size=2048,
            safety_reserve_mb=1536,
        )
    )
    ctrl = NoryxController(
        config=cfg,
        state_machine=StateMachine(),
        event_bus=EventBus(),
        task_manager=TaskManager(),
        metrics=MetricsCollector(),
        logger=DiagnosticLogger(cfg.local_data_dir / "logs"),
        qwen_engine=qwen,
        action_controller=ActionController(cfg),
    )
    try:
        # Must not cold-boot Qwen when allow_cold_load=False
        cold_skip = qwen.generate_jarvis_persona_line(
            kind="task_ack",
            time_prefix="Good afternoon",
            task_summary="open Google Chrome",
            allow_cold_load=False,
        )
        assert cold_skip.ok is False and cold_skip.unavailable_reason == "not_loaded"

        g1 = qwen.generate_jarvis_persona_line(
            kind="wake_initial",
            time_prefix="Good afternoon",
            system_checks="microphone capture active, security policy guard active, workspace ready, 4.1 GB RAM free",
            avoid_phrases=[],
            allow_cold_load=True,
        )
        assert g1.ok is True and "sir" in g1.final_text.lower()
        assert "<think>" not in g1.final_text.lower() and "**" not in g1.final_text

        g2 = qwen.generate_jarvis_persona_line(
            kind="wake_initial",
            time_prefix="Good afternoon",
            system_checks="microphone capture active, security policy guard active, workspace ready, 4.1 GB RAM free",
            avoid_phrases=[g1.final_text],
            allow_cold_load=False,
        )
        assert g2.ok is True and "sir" in g2.final_text.lower()
        assert g2.final_text.strip().lower() != g1.final_text.strip().lower()

        fup = qwen.generate_jarvis_persona_line(
            kind="wake_followup",
            time_prefix="Good afternoon",
            system_checks="ready",
            allow_cold_load=False,
        )
        assert fup.ok is True and "listening" in fup.final_text.lower()

        ack = qwen.generate_jarvis_persona_line(
            kind="task_ack",
            time_prefix="Good afternoon",
            task_summary="open Google Chrome and check research sources",
            allow_cold_load=False,
        )
        assert ack.ok is True and "sir" in ack.final_text.lower() and len(ack.final_text.split()) <= 16

        # Controller integration with warm Qwen
        ctrl_g1 = ctrl._build_activation_greeting()  # noqa: SLF001
        ctrl_g2 = ctrl._build_activation_greeting()  # noqa: SLF001
        assert "sir" in ctrl_g1.lower() and len(ctrl_g1) >= 20
        assert "listening" in ctrl_g2.lower()
        print(f"\nJARVIS_QWEN_SAMPLES:\n  g1={g1.final_text!r}\n  g2={g2.final_text!r}\n  fup={fup.final_text!r}\n  ack={ack.final_text!r}\n  ctrl_g1={ctrl_g1!r}")
    finally:
        ctrl.shutdown()
        qwen.unload()


def test_close_open_apps_chrome_profile_explicit_web_and_speech_stop(tmp_path: Path, monkeypatch) -> None:
    """Verify open/close natural app phrasing, live Chrome UIA profile interaction & close, explicit web-only research gate, and immediate speech interruption."""
    import ctypes
    from app.automation.app_adapters import handle_chrome_profile_request
    from app.automation.app_launcher import match_registered_application
    from app.automation.ui_inspector import invoke_control
    from app.audio.speech_output import SpeechOutputManager

    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    cfg = ConfigManager(PROJECT_ROOT)
    apps = cfg.all_applications
    act = ActionController(cfg)

    # 1. Conversational app phrase matching for open/close/compound
    for phrase, exp_id in [
        ("the open Chrome browser", "chrome"),
        ("Chrome browser", "chrome"),
        ("Microsoft Edge browser", "edge"),
        ("the open Notepad app", "notepad"),
    ]:
        m = match_registered_application(phrase, apps)
        assert m is not None and m.id == exp_id, f"Failed match for {phrase!r}"

    r_cls_chr = route_deterministic_command("close the open Chrome browser", apps)
    assert r_cls_chr is not None and r_cls_chr.action == "CLOSE_WINDOW" and r_cls_chr.target_id == "chrome"
    r_cls_all = route_deterministic_command("close all open notepad windows", apps)
    assert r_cls_all is not None and r_cls_all.action == "CLOSE_WINDOW" and r_cls_all.target_id == "notepad" and r_cls_all.secondary_target == "all"
    r_cls_this = route_deterministic_command("close the open window", apps)
    assert r_cls_this is not None and r_cls_this.action == "CLOSE_WINDOW" and r_cls_this.target_id == "__THIS__"

    r_prof = route_deterministic_command("open chrome browser and select a profile", apps, external_browser_research=True)
    assert r_prof is not None and r_prof.action == "COMPOUND_APP_COMMAND" and r_prof.target_id == "chrome" and "profile" in r_prof.secondary_target.lower()

    # Universal installed app resolution (Antigravity, ChatGPT, Claude) & clean exclusion of internal Squirrel/SSH helpers
    for app_q in ("antigravity", "chatgpt", "claude"):
        m_u = match_registered_application(app_q, apps)
        if m_u is not None:
            assert "make-data-folder" not in m_u.id and "askpass" not in m_u.id and "ssh-proxy" not in m_u.id
            r_u = route_deterministic_command(f"open {app_q}", apps, external_browser_research=True)
            assert r_u is not None and r_u.action == "OPEN_APPLICATION" and r_u.target_id == m_u.id

    # Chrome-in-profile URL & search routing (Gmail, Photos, Gemini & active-Chrome search without switching profiles)
    assert route_deterministic_command("open gmail", apps, external_browser_research=True).target_id == "https://mail.google.com"
    r_p_in_chr = route_deterministic_command("open photos in chrome", apps, external_browser_research=True)
    assert r_p_in_chr is not None and r_p_in_chr.action == "OPEN_PUBLIC_URL" and r_p_in_chr.target_id == "https://photos.google.com"
    r_g_act = route_deterministic_command("open gemini", apps, external_browser_research=True, active_app_id="chrome")
    assert r_g_act is not None and r_g_act.action == "OPEN_PUBLIC_URL" and r_g_act.target_id == "https://gemini.google.com"
    r_p_act = route_deterministic_command("open photos", apps, external_browser_research=True, active_app_id="chrome")
    assert r_p_act is not None and r_p_act.action == "OPEN_PUBLIC_URL" and r_p_act.target_id == "https://photos.google.com"
    r_s_chr = route_deterministic_command("search quantum computing in chrome", apps, external_browser_research=True)
    assert r_s_chr is not None and r_s_chr.action == "OPEN_PUBLIC_URL" and "google.com/search?q=quantum+computing" in r_s_chr.target_id
    r_s_act = route_deterministic_command("search python asyncio", apps, external_browser_research=True, active_app_id="chrome")
    assert r_s_act is not None and r_s_act.action == "OPEN_PUBLIC_URL" and "google.com/search?q=python+asyncio" in r_s_act.target_id
    r_sel_p = route_deterministic_command("select Prince profile", apps, external_browser_research=True, active_app_id="chrome")
    assert r_sel_p is not None and r_sel_p.action == "OPERATE_UI_CONTROL" and r_sel_p.target_id == "__CHROME_PROFILE__"
    from app.core.task_planner import build_task_plan

    r_chain = route_deterministic_command("open chrome and select Prince and open gmail", apps, external_browser_research=True)
    assert r_chain is not None and r_chain.action == "EXECUTE_TASK_PLAN"
    p_gmail = build_task_plan("open chrome and select Prince and open gmail", applications=apps, external_browser_research=True)
    assert p_gmail is not None and [s.action for s in p_gmail.steps] == ["OPEN_APPLICATION", "OPERATE_UI_CONTROL", "OPEN_PUBLIC_URL"]
    assert p_gmail.steps[1].params.get("target_id") == "__CHROME_PROFILE__" and p_gmail.steps[2].params.get("target_id") == "https://mail.google.com"
    p_srch = build_task_plan("open chrome and select Prince and search quantum computing", applications=apps, external_browser_research=True)
    assert p_srch is not None and [s.action for s in p_srch.steps] == ["OPEN_APPLICATION", "OPERATE_UI_CONTROL", "OPEN_PUBLIC_URL"]
    assert "google.com/search?q=quantum+computing" in str(p_srch.steps[2].params.get("target_id"))

    # 2. Explicit web-search-only gating (never hijack non-browser searches)
    for non_web in ("search project report", "search for my invoice", "who is alan turing"):
        r_nw = route_deterministic_command(non_web, apps, external_browser_research=True)
        assert r_nw is None or r_nw.action != "BROWSER_RESEARCH", f"Unexpected browser research on {non_web!r}: {r_nw}"

    for web_q in (
        "search web for solid state batteries",
        "search solid state batteries on the browser",
        "open browser and search quantum computing",
        "open chrome and search local models",
    ):
        r_w = route_deterministic_command(web_q, apps, external_browser_research=True)
        assert r_w is not None and r_w.action == "BROWSER_RESEARCH", f"Missed explicit web research for {web_q!r}: {r_w}"

    # 3. Live Chrome UIA profile click + real CLOSE_WINDOW("close the open Chrome browser") in isolated profile
    chrome_exe = Path(r"C:\Program Files\Google\Chrome\Application\chrome.exe")
    if chrome_exe.is_file():
        prof_dir = tmp_path / "chr_prof_test"
        prof_dir.mkdir(parents=True, exist_ok=True)
        before_h = {w.hwnd for w in act.window_controller.enumerate_windows()}
        proc = subprocess.Popen(
            [str(chrome_exe), f"--user-data-dir={prof_dir}", "--force-renderer-accessibility", "--no-first-run", "about:blank"],
            shell=False,
        )
        hwnd = 0
        try:
            dl = time.monotonic() + 8.0
            while time.monotonic() < dl:
                wins = [w for w in act.window_controller.enumerate_windows() if "chrome.exe" in w.process_name.lower() and w.hwnd not in before_h]
                if wins:
                    hwnd = wins[0].hwnd
                    break
                time.sleep(0.2)
            assert hwnd > 0
            w_chr = act.window_controller.resolve_target_window(hwnd=hwnd)
            if w_chr is not None:
                act.window_controller.focus_window(w_chr, backend="win32", timeout_s=1.0)
            time.sleep(1.3)
            p_res = invoke_control(hwnd, automation_id="view_1018", timeout_s=3.5)
            assert p_res.ok is True, f"Chrome profile button failed: {p_res}"

            prof_ok, prof_msg, _wait, _opts, _det = handle_chrome_profile_request(
                act.window_controller, act.sessions, "select a profile", preferred_hwnd=hwnd
            )
            assert prof_ok is True and "profile" in prof_msg.lower()

            # Verify OPEN_PUBLIC_URL operates inside the active Chrome HWND without opening a second window
            import http.server as _hs
            import threading as _th

            class _TabH(_hs.BaseHTTPRequestHandler):
                def setup(self):
                    self.request.settimeout(0.5)
                    super().setup()

                def log_message(self, *a):
                    return

                def do_GET(self):
                    self.send_response(200)
                    self.send_header("Content-Type", "text/html; charset=utf-8")
                    self.send_header("Connection", "close")
                    self.end_headers()
                    self.wfile.write(b"<html><head><title>NORYX Active Profile Tab Verification</title></head><body><h1>Profile Tab OK</h1></body></html>")

            _srv = _hs.ThreadingHTTPServer(("127.0.0.1", 0), _TabH)
            _srv.daemon_threads = True
            _th.Thread(target=_srv.serve_forever, daemon=True).start()
            try:
                _wins_before = {w.hwnd for w in act.window_controller.enumerate_windows() if "chrome.exe" in w.process_name.lower()}
                act._active_browser_hwnd = hwnd  # noqa: SLF001
                act.set_external_browser_research_provider(lambda: True)
                nav_out = act.execute_route(
                    CommandRouteResult("OPEN_PUBLIC_URL", True, False, "", target_id=f"http://127.0.0.1:{_srv.server_address[1]}/"),
                    f"open http://127.0.0.1:{_srv.server_address[1]}/ in chrome",
                )
                act.set_external_browser_research_provider(None)
                assert nav_out.ok is True and str(hwnd) in nav_out.detail
                dl_tab = time.monotonic() + 2.5
                tab_title = ""
                while time.monotonic() < dl_tab:
                    w_cur = act.window_controller.resolve_target_window(hwnd=hwnd)
                    if w_cur is not None and "profile tab verification" in w_cur.title.lower():
                        tab_title = w_cur.title
                        break
                    time.sleep(0.12)
                assert "profile tab verification" in tab_title.lower()
                _wins_after = {w.hwnd for w in act.window_controller.enumerate_windows() if "chrome.exe" in w.process_name.lower()}
                assert _wins_after == _wins_before
            finally:
                try:
                    _srv.shutdown()
                    _srv.server_close()
                except Exception:
                    pass

            out_cls = act.execute_route(r_cls_chr, "close the open Chrome browser")
            assert out_cls.ok is True, f"Close failed: {out_cls}"
            user32 = ctypes.windll.user32
            deadline_cls = time.monotonic() + 3.0
            while time.monotonic() < deadline_cls and user32.IsWindow(hwnd) and user32.IsWindowVisible(hwnd):
                time.sleep(0.1)
            assert not (user32.IsWindow(hwnd) and user32.IsWindowVisible(hwnd))
        finally:
            try:
                proc.terminate()
                proc.wait(timeout=3)
            except Exception:
                pass

    # 4. Immediate TTS interruption via spoken 'stop' / barge-in & SPEAKING wake monitoring sync
    class _SlowFakeStream:
        def start(self):
            pass

        def write(self, frames):
            time.sleep(0.03)

        def abort(self):
            pass

        def stop(self):
            pass

        def close(self):
            pass

    tts = SpeechOutputManager(PROJECT_ROOT, cfg.local_data_dir / "voice_stop.json", stream_factory=lambda _ep: _SlowFakeStream())
    tts._auto_speak = True  # noqa: SLF001
    tts._synthesize_sentence = lambda _cand, _s, _sp: (  # noqa: SLF001
        __import__("numpy").zeros(24000, dtype=__import__("numpy").float32),
        24000,
        5.0,
        10.0,
    )
    sm = StateMachine()
    ctrl = NoryxController(
        config=cfg,
        state_machine=sm,
        event_bus=EventBus(),
        task_manager=TaskManager(),
        metrics=MetricsCollector(),
        logger=DiagnosticLogger(cfg.local_data_dir / "logs"),
        speech_output=tts,
        action_controller=act,
    )
    try:
        ctrl._speak_or_finish("Sentence one for interruption testing. Sentence two continues speaking.", force=True)  # noqa: SLF001
        assert sm.current_state == AssistantState.SPEAKING
        t_stop = time.perf_counter()
        ctrl._execute_user_request("stop", from_voice=True)  # noqa: SLF001
        stop_ms = (time.perf_counter() - t_stop) * 1000.0
        assert not tts.is_speaking
        assert sm.current_state != AssistantState.SPEAKING
        assert stop_ms < 800.0

        # Also verify barge-in signal callback halts mid-speech playback immediately
        ctrl._speak_or_finish("Another long sentence. And another sentence after that.", force=True)  # noqa: SLF001
        assert sm.current_state == AssistantState.SPEAKING
        t_barge = time.perf_counter()
        ctrl._on_barge_interrupt()  # noqa: SLF001
        barge_ms = (time.perf_counter() - t_barge) * 1000.0
        assert not tts.is_speaking and sm.current_state != AssistantState.SPEAKING and barge_ms < 800.0
    finally:
        ctrl.shutdown()
        tts.shutdown()





