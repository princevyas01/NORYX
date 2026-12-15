"""Tests for general Windows operator expansion, adaptive commit headroom, and Fenrir voice readiness."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import numpy as np

from app.audio.speech_output import SpeechOutputManager
from app.automation.action_controller import ActionController
from app.automation.app_launcher import discover_installed_windows_apps
from app.bootstrap import create_runtime
from app.core.command_router import CommandRouteResult, route_deterministic_command
from app.core.configuration import ConfigManager, resolve_known_windows_folders
from app.core.state_machine import AssistantState
from app.llm.qwen_engine import QwenConfig, QwenEngine
from app.security.policy_engine import PermissionRequest, PolicyEngine, _is_safe_uri_target


class _CaptureFramesStream:
    def __init__(self, ep, sink: list[np.ndarray]) -> None:
        self.ep = ep
        self._sink = sink

    def start(self) -> None:
        pass

    def write(self, frames: np.ndarray) -> None:
        self._sink.append(frames.copy())

    def stop(self) -> None:
        pass

    def close(self) -> None:
        pass


def test_universal_windows_app_discovery_and_routing(tmp_path: Path) -> None:
    root = Path(r"E:\j2.0\NORYX")
    cfg = ConfigManager(root)
    cfg._local_data_dir = tmp_path

    # Universal app catalog expands beyond the 6 curated starter apps
    all_apps = cfg.all_applications
    curated_ids = {a.id for a in cfg.applications}
    assert len(curated_ids) == 6
    assert len(all_apps) > 10, f"Expected broad Windows app discovery beyond curated 6, got {len(all_apps)}"

    # Core built-in Windows apps & folders must route deterministically
    r_np = route_deterministic_command("open notepad", all_apps)
    assert r_np is not None and r_np.action == "OPEN_APPLICATION" and r_np.target_id == "notepad"

    r_tm = route_deterministic_command("launch task manager", all_apps)
    assert r_tm is not None and r_tm.action == "OPEN_APPLICATION" and r_tm.target_id == "task_manager"

    r_pic = route_deterministic_command("open pictures folder", all_apps)
    assert r_pic is not None and r_pic.action == "OPEN_KNOWN_FOLDER" and r_pic.target_id == "pictures"
    folders = resolve_known_windows_folders()
    assert {"pictures", "music", "videos", "downloads", "documents", "desktop"}.issubset({k.lower() for k in folders.keys()})

    # Ambiguous request ("code editor") must still fall through to Qwen rather than hardcoding
    assert route_deterministic_command("open my code editor", all_apps) is None


def test_deterministic_system_hardware_media_and_clipboard_routes() -> None:
    root = Path(r"E:\j2.0\NORYX")
    cfg = ConfigManager(root)
    apps = cfg.applications

    r_vol = route_deterministic_command("set volume to forty five percent", apps)
    assert r_vol is not None and r_vol.action == "SET_VOLUME" and r_vol.target_id == "45"

    r_vup = route_deterministic_command("turn volume up", apps)
    assert r_vup is not None and r_vup.action == "VOLUME_STEP" and r_vup.target_id == "10"

    r_mute = route_deterministic_command("mute sound", apps)
    assert r_mute is not None and r_mute.action == "MUTE_AUDIO" and r_mute.target_id == "mute"

    r_br = route_deterministic_command("set brightness to 70 percent", apps)
    assert r_br is not None and r_br.action == "SET_BRIGHTNESS" and r_br.target_id == "70"

    r_med = route_deterministic_command("next track", apps)
    assert r_med is not None and r_med.action == "MEDIA_CONTROL" and r_med.target_id == "next"

    r_snap = route_deterministic_command("snap window left", apps)
    assert r_snap is not None and r_snap.action == "SNAP_WINDOW" and r_snap.target_id == "left"

    r_shot = route_deterministic_command("take a screenshot", apps)
    assert r_shot is not None and r_shot.action == "TAKE_SCREENSHOT"

    r_time = route_deterministic_command("what time is it", apps)
    assert r_time is not None and r_time.action == "TIME_DATE"

    r_bat = route_deterministic_command("check battery status", apps)
    assert r_bat is not None and r_bat.action == "SYSTEM_STATUS"

    r_clip = route_deterministic_command("summarise my clipboard", apps)
    assert r_clip is not None and r_clip.action == "SUMMARISE_CONTEXT" and r_clip.target_id == "__CLIPBOARD__"


def test_policy_engine_permits_safe_system_ops_and_blocks_dangerous_targets(tmp_path: Path) -> None:
    root = Path(r"E:\j2.0\NORYX")
    cfg = ConfigManager(root)
    cfg._local_data_dir = tmp_path
    policy = PolicyEngine(cfg.all_applications, cfg.search_roots, cfg.registered_ai_destinations)

    for act in ("SET_VOLUME", "VOLUME_STEP", "MUTE_AUDIO", "SET_BRIGHTNESS", "BRIGHTNESS_STEP", "MEDIA_CONTROL", "SNAP_WINDOW", "TAKE_SCREENSHOT", "LOCK_WORKSTATION", "SYSTEM_STATUS", "TIME_DATE"):
        dec = policy.authorize(PermissionRequest(act, target="", raw_utterance="safe command", origin="authenticated_owner"))
        assert dec.allowed, f"Safe system action {act} unexpectedly blocked: {dec.reason}"

    assert _is_safe_uri_target(r"shell:AppsFolder\Microsoft.WindowsStore_8wekyb3d8bbwe!App") is True
    assert _is_safe_uri_target(r"shell:AppsFolder\bad;cmd") is False
    assert policy.authorize(PermissionRequest("OPEN_APPLICATION", target="powershell.exe", raw_utterance="open powershell", origin="authenticated_owner")).allowed is False
    assert policy.authorize(PermissionRequest("UNKNOWN", target="", raw_utterance="delete all files", origin="authenticated_owner")).allowed is False


def test_safe_live_system_status_and_time_actions(tmp_path: Path) -> None:
    root = Path(r"E:\j2.0\NORYX")
    cfg = ConfigManager(root)
    cfg._local_data_dir = tmp_path
    actions = ActionController(cfg)

    res_time = actions.execute_route(CommandRouteResult("TIME_DATE", True, True, ""), "what time is it")
    assert res_time.ok and len(res_time.spoken_response) > 5

    res_stat = actions.execute_route(CommandRouteResult("SYSTEM_STATUS", True, True, "", target_id="all"), "system status")
    assert res_stat.ok and "RAM is" in res_stat.spoken_response


def test_qwen_system_intent_and_adaptive_headroom_and_kokoro_fenrir(tmp_path: Path) -> None:
    root = Path(r"E:\j2.0\NORYX")
    # 1. Verify Qwen system action JSON parsing works even cleanly offline with mocked completion
    qwen = QwenEngine(QwenConfig(model_path=root / "models" / "llm" / "qwen3-0.6b-q4_0.gguf", server_exe=root / "bin" / "llama-cpp" / "llama-server.exe"))
    qwen._chat_completion = lambda msgs, max_tokens=96, temperature=0.05: (  # type: ignore[method-assign]
        True,
        {"choices": [{"message": {"content": '{"action": "SET_VOLUME", "target": "25%"}'}}]},
        12.0,
        0.0,
        "",
    )
    res = qwen.interpret_ambiguous_app_intent(
        "could you make the sound twenty five percent",
        [{"id": "chrome", "display_name": "Google Chrome"}],
        include_system_actions=True,
    )
    assert res.ok and res.routed_action == "SET_VOLUME" and res.routed_target == "25%"

    # 2. Verify Adaptive Commit Headroom hook allows SpeechOutputManager(kokoro:am_fenrir) even when reserve exceeds free physical RAM
    settings_path = tmp_path / "voice_settings.json"
    settings_path.write_text(json.dumps({"selected_voice_key": "kokoro:am_fenrir", "speed": 1.0, "volume": 1.0, "auto_speak": True, "clarity_enabled": True}), encoding="utf-8")
    captured: list[np.ndarray] = []
    errs: list[str] = []
    tts = SpeechOutputManager(
        root,
        settings_path,
        safety_reserve_mb=999999,
        stream_factory=lambda ep: _CaptureFramesStream(ep, captured),
        allow_commit_headroom_fn=lambda: True,
    )
    tts.speechError.connect(errs.append)
    try:
        assert tts.selected_voice_key == "kokoro:am_fenrir"
        ok = tts.speak_text("System check ready.", force=True)
        assert ok is True
        import time

        deadline = time.perf_counter() + 25.0
        while time.perf_counter() < deadline:
            if not tts.is_speaking and (len(captured) > 0 or len(errs) > 0):
                break
            time.sleep(0.05)
        assert not errs, f"Fenrir TTS failed under adaptive headroom: {errs}"
        assert len(captured) > 0, "Expected synthesized Fenrir PCM frames"
    finally:
        tts.shutdown()


def test_app_controller_catalog_prioritisation_and_ptt_trigger(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    rt = create_runtime(
        enable_tray=False,
        enable_audio=False,
        enable_hotkey=False,
        enable_wake=False,
        enable_speaker=False,
        enable_asr=False,
        enable_llm=True,
        enable_tts=True,
    )
    try:
        rt.controller._prefs_path = tmp_path / "runtime_prefs.json"
        catalog = rt.controller._select_qwen_app_catalog("please launch notepad", limit=12)
        ids = [item["id"] for item in catalog]
        assert "notepad" in ids
        # Adaptive RAM helper works consistently
        assert isinstance(rt.controller.adaptiveRamMode, bool)
        rt.controller.setAdaptiveRamMode(False)
        assert rt.controller.adaptiveRamMode is False
        rt.controller.setAdaptiveRamMode(True)
        assert rt.controller.adaptiveRamMode is True
    finally:
        rt.control_window.close()
        rt.hud_window.close()
        rt.controller.shutdown()
        rt.app.processEvents()
