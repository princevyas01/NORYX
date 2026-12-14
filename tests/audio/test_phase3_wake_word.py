"""Phase 3 tests: local Hey Noryx KWS accuracy, negatives, standby budget, pause/mute & safe failure."""

from __future__ import annotations

import gc
import json
from pathlib import Path
import subprocess
import sys
import time
import wave

import numpy as np

from app.audio.wake_word import WakeWordConfig, WakeWordDetector
from app.bootstrap import create_runtime
from app.core.configuration import ConfigManager
from app.core.state_machine import AssistantState


def _pump_events(ms: int) -> None:
    from PySide6.QtWidgets import QApplication

    app = QApplication.instance() or QApplication([])
    deadline = time.perf_counter() + (ms / 1000.0)
    while time.perf_counter() < deadline:
        app.processEvents()
        time.sleep(0.015)


def _synth_windows_wavs(tmp_dir: Path, specs: list[tuple[str, str, int, int, str]]) -> dict[str, np.ndarray]:
    """Synthesize clean 16 kHz mono float32 waveforms locally via Windows System.Speech."""
    ps_script = tmp_dir / "gen_test_wavs.ps1"
    lines = [
        "Add-Type -AssemblyName System.Speech",
        "$synth = New-Object System.Speech.Synthesis.SpeechSynthesizer",
        "$fmt = New-Object System.Speech.AudioFormat.SpeechAudioFormatInfo(16000, [System.Speech.AudioFormat.AudioBitsPerSample]::Sixteen, [System.Speech.AudioFormat.AudioChannel]::Mono)",
    ]
    for stem, voice, rate, vol, text in specs:
        wav_path = str(tmp_dir / f"{stem}.wav").replace("'", "''")
        safe_voice = voice.replace("'", "''")
        safe_text = text.replace("'", "''")
        lines.extend([
            f"$synth.SelectVoice('{safe_voice}')",
            f"$synth.Rate = {rate}",
            f"$synth.Volume = {vol}",
            f"$synth.SetOutputToWaveFile('{wav_path}', $fmt)",
            f"$synth.Speak('{safe_text}')",
            "$synth.SetOutputToNull()",
        ])
    ps_script.write_text("\n".join(lines), encoding="utf-8")
    proc = subprocess.run(
        ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(ps_script)],
        capture_output=True,
        text=True,
        check=True,
    )
    assert proc.returncode == 0

    out: dict[str, np.ndarray] = {}
    for stem, *_ in specs:
        with wave.open(str(tmp_dir / f"{stem}.wav"), "rb") as wf:
            pcm = wf.readframes(wf.getnframes())
        out[stem] = np.frombuffer(pcm, dtype=np.int16).astype(np.float32) / 32768.0
    return out


def test_wake_config_and_zero_extra_models_loaded() -> None:
    root = Path(__file__).resolve().parents[2]
    cfg = ConfigManager(root)
    wake_cfg = cfg.defaults["wake"]
    assert wake_cfg["phrase"] == "Hey Noryx"
    assert wake_cfg["threads"] == 1
    assert wake_cfg["use_int8"] is True
    assert (root / wake_cfg["keywords_file"]).is_file()
    model_dir = root / wake_cfg["model_dir"]
    assert (model_dir / "encoder-epoch-12-avg-2-chunk-16-left-64.int8.onnx").is_file()
    assert (model_dir / "decoder-epoch-12-avg-2-chunk-16-left-64.int8.onnx").is_file()
    assert (model_dir / "joiner-epoch-12-avg-2-chunk-16-left-64.int8.onnx").is_file()
    assert (model_dir / "tokens.txt").is_file()

    # Phase 4-7 runtime dependencies must not be present during Phase 3
    for blocked_mod in ("llama_cpp", "kokoro_onnx", "onnxruntime"):
        assert blocked_mod not in sys.modules


def test_wake_word_positive_negative_and_noise_evaluation(tmp_path: Path) -> None:
    root = Path(__file__).resolve().parents[2]
    cfg = ConfigManager(root)
    wc = cfg.defaults["wake"]

    detector = WakeWordDetector(
        WakeWordConfig(
            phrase=str(wc["phrase"]),
            model_dir=root / str(wc["model_dir"]),
            keywords_file=root / str(wc["keywords_file"]),
            use_int8=bool(wc["use_int8"]),
            num_threads=int(wc["threads"]),
            keywords_score=float(wc["keywords_score"]),
            keywords_threshold=float(wc["threshold"]),
            cooldown_seconds=float(wc["cooldown_seconds"]),
        )
    )
    assert detector.start(monitoring=False) is True

    try:
        specs = [
            ("pos_david_normal", "Microsoft David Desktop", 0, 90, "Hey Noryx"),
            ("pos_david_slow", "Microsoft David Desktop", -2, 90, "Hey Noryx"),
            ("pos_david_fast", "Microsoft David Desktop", 2, 90, "Hey Noryx"),
            ("pos_david_soft", "Microsoft David Desktop", 0, 40, "Hey Noryx"),
            ("pos_david_cmd", "Microsoft David Desktop", 0, 90, "Hey Noryx, open VS Code"),
            ("pos_zira_normal", "Microsoft Zira Desktop", 0, 90, "Hey Noryx"),
            ("pos_hazel_phonetic", "Microsoft Hazel Desktop", 0, 90, "Hey Norix"),
            ("neg_norah", "Microsoft David Desktop", 0, 90, "Hey Norah"),
            ("neg_noah", "Microsoft David Desktop", 0, 90, "Hey Noah"),
            ("neg_knicks", "Microsoft David Desktop", 0, 90, "Hey Knicks"),
            ("neg_bricks", "Microsoft David Desktop", 0, 90, "Hey bricks"),
            ("neg_noris", "Microsoft David Desktop", 0, 90, "Hey Noris"),
            ("neg_know_tricks", "Microsoft David Desktop", 0, 90, "They know tricks about that"),
            ("neg_new_risk", "Microsoft David Desktop", 0, 90, "There is a new risk today"),
            ("neg_chrome_cmd", "Microsoft David Desktop", 0, 90, "Open Chrome and check my downloads folder"),
        ]
        wavs = _synth_windows_wavs(tmp_path, specs)

        for stem, audio in wavs.items():
            hits, proc_ms = detector.evaluate_waveform(audio)
            assert proc_ms < 250.0, f"Unexpectedly slow decode for {stem}: {proc_ms:.1f} ms"
            if stem.startswith("pos_"):
                assert hits, f"Missed positive wake phrase '{stem}'"
                assert "HEY_NORYX" in hits[0]
            else:
                assert not hits, f"False wake activation on negative '{stem}': {hits}"

        # Background Gaussian noise alone must not falsely activate
        rng = np.random.default_rng(7)
        noise = rng.normal(0.0, 0.02, size=16000 * 3).astype(np.float32)
        noise_hits, _ = detector.evaluate_waveform(noise)
        assert not noise_hits, f"False wake activation on background noise: {noise_hits}"
    finally:
        detector.stop()


def test_live_runtime_wake_transition_pause_mute_and_missing_model(tmp_path: Path) -> None:
    """Verify IDLE -> WAKE_DETECTED -> IDLE, pause/mute suspending KWS, and safe model-error handling."""
    pos_wav = _synth_windows_wavs(
        tmp_path,
        [("hey_noryx", "Microsoft David Desktop", 0, 95, "Hey Noryx")],
    )["hey_noryx"]
    pos_padded = np.concatenate((pos_wav, np.zeros(8000, dtype=np.float32)))

    runtime = create_runtime([], enable_tray=False, enable_audio=True, enable_hotkey=True, enable_wake=True)
    ctrl = runtime.controller
    wake = runtime.wake_detector

    try:
        assert ctrl.currentState == AssistantState.IDLE.value
        assert ctrl.micCapturing is True
        assert ctrl.wakeLoaded is True
        assert ctrl.wakeMonitoring is True
        assert wake.config.num_threads == 1

        # Verify pause suspends wake-word monitoring and drops queued audio
        ctrl.togglePause()
        assert ctrl.currentState == AssistantState.PAUSED.value
        assert ctrl.wakeMonitoring is False
        wake.enqueue_audio(pos_wav[:480])
        assert wake._chunk_queue.empty() is True
        ctrl.togglePause()
        assert ctrl.currentState == AssistantState.IDLE.value
        assert ctrl.wakeMonitoring is True

        # Verify hard mute suspends wake-word monitoring and clears decoder state
        ctrl.toggleMute()
        assert ctrl.currentState == AssistantState.MICROPHONE_OFF.value
        assert ctrl.wakeMonitoring is False
        ctrl.toggleMute()
        assert ctrl.currentState == AssistantState.IDLE.value
        assert ctrl.wakeMonitoring is True

        # Detach live ambient mic stream briefly so synthetic spoken utterance isn't interleaved
        runtime.audio_capture.set_pcm_sink(None)
        wake.reset_stream()

        # Feed real spoken 16 kHz audio chunks through wake worker and verify IDLE -> WAKE_DETECTED -> IDLE
        saw_wake_state: list[str] = []
        ctrl.stateInfoChanged.connect(lambda: saw_wake_state.append(ctrl.currentState))

        for i in range(0, len(pos_padded), 480):
            wake.enqueue_audio(pos_padded[i : i + 480])
            _pump_events(12)
            if ctrl.currentState == AssistantState.WAKE_DETECTED.value:
                break

        _pump_events(200)
        assert AssistantState.WAKE_DETECTED.value in saw_wake_state
        assert ctrl.wakeCount >= 1
        assert ctrl.lastWakeKeyword == "HEY_NORYX"
        assert ctrl.wakeDecodeMs > 0.0
        assert ctrl.wakeEventLatencyMs > 0.0

        # Must return automatically to IDLE standby without invoking any command execution
        runtime.audio_capture.set_pcm_sink(wake.enqueue_audio)
        dl_idle = time.monotonic() + 4.5
        while ctrl.currentState != AssistantState.IDLE.value and time.monotonic() < dl_idle:
            _pump_events(50)
        assert ctrl.currentState == AssistantState.IDLE.value
        assert AssistantState.EXECUTING.value not in saw_wake_state
        assert ctrl.wakeMonitoring is True

        worker = wake._worker_thread
        ctrl.shutdown()
        assert wake.is_loaded is False
        if worker is not None:
            assert not worker.is_alive()
    finally:
        ctrl.shutdown()
        runtime.tray.hide()
        runtime.control_window.close()
        runtime.hud_window.close()
        runtime.engine.clearComponentCache()
        runtime.engine.deleteLater()
        _pump_events(40)
        gc.collect()

    # Missing model artifact must fail gracefully without crashing
    bad_detector = WakeWordDetector(
        WakeWordConfig(
            phrase="Hey Noryx",
            model_dir=tmp_path / "does_not_exist",
            keywords_file=tmp_path / "missing.txt",
        )
    )
    errs: list[str] = []
    bad_detector.wakeError.connect(errs.append)
    assert bad_detector.start() is False
    _pump_events(30)
    assert bad_detector.is_loaded is False
    assert errs and "Missing KWS artifact" in errs[-1]
