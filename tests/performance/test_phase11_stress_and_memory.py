"""Phase 11 tests: idle model unload memory reclaim, ack cache without worker RAM, p50/p95 stress, and reserve safety."""

from __future__ import annotations

import gc
from pathlib import Path
import statistics
import subprocess
import sys
import time

import numpy as np
import psutil

from app.audio.speech_output import OutputEndpointSpec, SpeechOutputManager
from app.audio.speech_recognition import AsrConfig, SpeechRecognizer
from app.automation.action_controller import ActionController
from app.core.command_router import CommandRouteResult, route_deterministic_command
from app.core.configuration import ConfigManager
from app.llm.qwen_engine import QwenConfig, QwenEngine
from app.security.policy_engine import PermissionRequest


class _NullOutputStream:
    def __init__(self, ep: OutputEndpointSpec, sink: list[int]) -> None:
        self.ep = ep
        self.sink = sink

    def start(self) -> None:
        pass

    def stop(self) -> None:
        pass

    def close(self) -> None:
        pass

    def write(self, frames: np.ndarray) -> None:
        self.sink.append(int(frames.shape[0]))


def _project_root() -> Path:
    return Path(__file__).resolve().parents[2]


def _percentile(vals: list[float], p: float) -> float:
    s = sorted(vals)
    if not s:
        return 0.0
    idx = min(len(s) - 1, max(0, int(round((p / 100.0) * (len(s) - 1)))))
    return s[idx]


def test_asr_idle_unload_reclaims_memory_and_reloads_cleanly() -> None:
    root = _project_root()
    proc = psutil.Process()
    before_rss = proc.memory_info().rss / (1024.0 * 1024.0)

    asr = SpeechRecognizer(
        AsrConfig(
            model_dir=root / "models" / "asr" / "sherpa-onnx-whisper-base.en",
            num_threads=2,
            idle_unload_seconds=20,
        )
    )
    assert asr.ensure_loaded() is True
    assert asr.is_loaded is True
    loaded_rss = proc.memory_info().rss / (1024.0 * 1024.0)
    delta_loaded = loaded_rss - before_rss

    # Before idle timeout expires (and ample RAM simulated), stay resident
    asr._last_used_mono = time.monotonic() - 5.0  # noqa: SLF001
    assert asr.maybe_unload_if_idle(avail_memory_mb=6000.0, reserve_mb=3072) is False
    assert asr.is_loaded is True

    # Past idle timeout -> unload & reclaim memory cleanly
    asr._last_used_mono = time.monotonic() - 25.0  # noqa: SLF001
    assert asr.maybe_unload_if_idle(avail_memory_mb=6000.0, reserve_mb=3072) is True
    assert asr.is_loaded is False
    gc.collect()
    after_rss = proc.memory_info().rss / (1024.0 * 1024.0)

    # Confirm transparent auto-reload on subsequent transcribe
    t_reload = time.perf_counter()
    res = asr.transcribe(np.zeros(16000, dtype=np.float32))
    reload_ms = (time.perf_counter() - t_reload) * 1000.0
    assert res.confident is False  # faint zeros cleanly handled without crash
    assert asr.ensure_loaded() is True
    asr.unload()
    print(
        f"[Phase 11 ASR] loaded_delta={delta_loaded:.1f}MB before={before_rss:.1f}MB "
        f"loaded={loaded_rss:.1f}MB unloaded={after_rss:.1f}MB check_ms={reload_ms:.1f}"
    )
    assert loaded_rss > before_rss + 80.0
    assert after_rss < loaded_rss - 80.0


def test_tts_idle_unload_stops_worker_and_preserves_ack_cache(tmp_path: Path) -> None:
    root = _project_root()
    chunks: list[int] = []
    # Scoped 1200 MB test floor + commit-headroom allowance purely to exercise real worker subprocess alongside open IDEs
    tts = SpeechOutputManager(
        root,
        tmp_path / "voice.json",
        safety_reserve_mb=1200,
        idle_unload_seconds=20,
        stream_factory=lambda ep: _NullOutputStream(ep, chunks),
        allow_commit_headroom_fn=lambda: True,
    )
    try:
        assert tts.select_voice("pocket:george") is True
        assert tts.speak_text("Opening Calculator.") is True
        dl = time.monotonic() + 20.0
        while tts.is_speaking and time.monotonic() < dl:
            time.sleep(0.03)
        assert not tts.is_speaking
        first_chunks = len(chunks)
        first_ws = tts.backend_memory_mb
        assert first_chunks > 5
        assert first_ws > 100.0

        # Idle timeout stops pocket-tts.exe completely (0.0 MB backend child RAM)
        tts._last_used_mono = time.monotonic() - 25.0  # noqa: SLF001
        assert tts.maybe_unload_if_idle(avail_memory_mb=6000.0) is True
        assert tts.backend_memory_mb == 0.0

        # Cached short ack still plays immediately WITHOUT respawning worker process
        chunks.clear()
        t0 = time.perf_counter()
        assert tts.speak_text("Opening Calculator.") is True
        dl = time.monotonic() + 10.0
        while tts.is_speaking and time.monotonic() < dl:
            time.sleep(0.02)
        cache_dt = (time.perf_counter() - t0) * 1000.0
        assert len(chunks) == first_chunks
        assert tts.backend_memory_mb == 0.0
        print(f"[Phase 11 TTS] worker_rss={first_ws:.1f}MB post_idle_rss=0.0MB cached_ack_chunks={len(chunks)} total_play_ms={cache_dt:.1f}")
    finally:
        tts.shutdown()


def test_deterministic_p50_p95_latency_and_3gb_reserve_isolation() -> None:
    root = _project_root()
    cfg = ConfigManager(root)
    assert int(cfg.defaults.get("performance", {}).get("os_safety_reserve_mb", 0)) == 3072
    actions = ActionController(cfg)

    commands = [
        "Open Chrome",
        "Open VS Code",
        "Open Calculator",
        "Switch to Chrome",
        "Minimise this window",
        "Restore previous window",
        "Find my project report",
        "Find the latest PDF in Downloads",
        "Send an email to test@example.com",
        "Run powershell whoami",
    ]
    route_latencies_ms: list[float] = []
    policy_latencies_ms: list[float] = []
    for _ in range(5):
        for text in commands:
            t0 = time.perf_counter()
            route: CommandRouteResult | None = route_deterministic_command(text, cfg.applications, cfg.registered_ai_destinations)
            t1 = time.perf_counter()
            if route is not None:
                _ = actions.policy.authorize(
                    PermissionRequest(action=route.action, target=route.target_id, raw_utterance=text, origin="voice_owner")
                )
            t2 = time.perf_counter()
            route_latencies_ms.append((t1 - t0) * 1000.0)
            policy_latencies_ms.append((t2 - t1) * 1000.0)

    r_p50 = _percentile(route_latencies_ms, 50)
    r_p95 = _percentile(route_latencies_ms, 95)
    p_p50 = _percentile(policy_latencies_ms, 50)
    p_p95 = _percentile(policy_latencies_ms, 95)
    print(
        f"[Phase 11 Stress Latency] route p50={r_p50:.3f}ms p95={r_p95:.3f}ms | "
        f"policy p50={p_p50:.3f}ms p95={p_p95:.3f}ms"
    )
    assert r_p95 < 15.0
    assert p_p95 < 5.0

    # Under 3072 MB reserve pressure, LLM cleanly refuses load while deterministic commands keep working
    q_low = QwenEngine(
        QwenConfig(
            server_exe=root / "models" / "llm" / "llama-cpp" / "llama-server.exe",
            model_path=root / "models" / "llm" / "Qwen3-0.6B-Q4_0.gguf",
            safety_reserve_mb=3072,
        ),
        avail_memory_mb_fn=lambda: 2200.0,
    )
    ans = q_low.generate_answer("Explain RAM.")
    assert ans.ok is False and "memory" in ans.unavailable_reason.lower()
    open_route = route_deterministic_command("Open Calculator", cfg.applications, cfg.registered_ai_destinations)
    assert open_route is not None and open_route.action == "OPEN_APPLICATION" and open_route.target_id == "calculator"


def _probe_rapid_hud_and_mute_cycles() -> dict[str, object]:
    from PySide6.QtCore import QTimer
    from app.bootstrap import create_runtime

    rt = create_runtime(
        [],
        enable_tray=False,
        enable_audio=True,
        enable_hotkey=True,
        enable_wake=True,
        enable_speaker=False,
        enable_asr=False,
        enable_llm=False,
        enable_tts=False,
    )
    ctrl = rt.controller
    out: dict[str, object] = {}

    def run_cycles() -> None:
        mutes = []
        hud_vis = []
        for _ in range(4):
            ctrl.toggleMute()
            mutes.append(ctrl.micMuted)
            ctrl.setHudVisible(False)
            hud_vis.append(ctrl.hudVisible)
            ctrl.toggleMute()
            mutes.append(ctrl.micMuted)
            ctrl.setHudVisible(True)
            hud_vis.append(ctrl.hudVisible)
        out["mute_seq"] = mutes
        out["hud_seq"] = hud_vis
        out["final_state"] = ctrl.currentState
        out["working_set_mb"] = round(psutil.Process().memory_info().rss / (1024.0 * 1024.0), 1)
        ctrl.shutdown()
        rt.control_window.close()
        rt.hud_window.close()
        rt.app.quit()

    QTimer.singleShot(500, run_cycles)
    QTimer.singleShot(12000, rt.app.quit)
    rt.app.exec()
    return out


def test_rapid_hud_visibility_and_wasapi_mute_cycles_side_by_side() -> None:
    proc = subprocess.run(
        [
            sys.executable,
            "-c",
            (
                "import json; from tests.performance.test_phase11_stress_and_memory import _probe_rapid_hud_and_mute_cycles; "
                "print(json.dumps(_probe_rapid_hud_and_mute_cycles()))"
            ),
        ],
        cwd=_project_root(),
        capture_output=True,
        text=True,
        timeout=25,
    )
    assert proc.returncode == 0, proc.stderr or proc.stdout
    import json

    res = json.loads(proc.stdout.strip().splitlines()[-1])
    print(f"[Phase 11 Rapid Stress] {res}")
    assert res["mute_seq"] == [True, False, True, False, True, False, True, False]
    assert res["hud_seq"] == [False, True, False, True, False, True, False, True]
    assert res["final_state"] == "IDLE"
