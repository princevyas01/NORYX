"""Phase 5 tests: Silero VAD pause tolerance, Whisper base.en INT8 ASR, and gated E2E pipeline."""

from __future__ import annotations

import gc
from pathlib import Path
import subprocess
import sys
import time
import wave

import numpy as np

from app.audio.speaker_verification import ENROLLMENT_PROMPTS, SpeakerConfig, SpeakerVerifier
from app.audio.speech_recognition import AsrConfig, SpeechRecognizer, strip_wake_prefix
from app.audio.vad import CapturedUtterance, CommandCaptureSession, SileroVadEngine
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


def _synth_wavs(out_dir: Path, items: list[tuple[str, str, int, int, str]]) -> dict[str, np.ndarray]:
    ps = out_dir / "synth_p5.ps1"
    lines = [
        "Add-Type -AssemblyName System.Speech",
        "$s = New-Object System.Speech.Synthesis.SpeechSynthesizer",
        "$f = New-Object System.Speech.AudioFormat.SpeechAudioFormatInfo(16000, [System.Speech.AudioFormat.AudioBitsPerSample]::Sixteen, [System.Speech.AudioFormat.AudioChannel]::Mono)",
    ]
    for stem, voice, rate, vol, text in items:
        p = str(out_dir / f"{stem}.wav").replace("'", "''")
        lines.extend([
            f"$s.SelectVoice('{voice.replace(chr(39), chr(39)*2)}')",
            f"$s.Rate = {rate}",
            f"$s.Volume = {vol}",
            f"$s.SetOutputToWaveFile('{p}', $f)",
            f"$s.Speak('{text.replace(chr(39), chr(39)*2)}')",
            "$s.SetOutputToNull()",
        ])
    ps.write_text("\n".join(lines), encoding="utf-8")
    subprocess.run(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(ps)], check=True)
    res: dict[str, np.ndarray] = {}
    for stem, *_ in items:
        with wave.open(str(out_dir / f"{stem}.wav"), "rb") as wf:
            res[stem] = np.frombuffer(wf.readframes(wf.getnframes()), dtype=np.int16).astype(np.float32) / 32768.0
    return res


def test_vad_pause_preservation_and_max_duration_cap(tmp_path: Path) -> None:
    root = Path(__file__).resolve().parents[2]
    cfg = ConfigManager(root)
    vad = SileroVadEngine(root / cfg.defaults["asr"]["vad_model_path"], threshold=0.45)

    wavs = _synth_wavs(
        tmp_path,
        [
            ("part1", "Microsoft David Desktop", 0, 90, "Open"),
            ("part2", "Microsoft David Desktop", 0, 90, "Visual Studio Code"),
        ],
    )
    # 300 ms mid-phrase silence gap must NOT end utterance premature to 850 ms trailing threshold
    combined = np.concatenate((wavs["part1"], np.zeros(4800, dtype=np.float32), wavs["part2"], np.zeros(18000, dtype=np.float32)))
    captured: list[CapturedUtterance] = []
    sess = CommandCaptureSession(
        vad,
        np.zeros(0, dtype=np.float32),
        captured.append,
        end_silence_seconds=0.85,
        initial_wait_seconds=2.0,
        max_utterance_seconds=8.0,
    )
    for i in range(0, len(combined), 480):
        sess.feed_audio(combined[i : i + 480])
        time.sleep(0.03)
        if captured:
            break
    if not captured:
        sess._vad_engine  # ensure completion on trailing silence
        for _ in range(35):
            sess.feed_audio(np.zeros(480, dtype=np.float32))
            time.sleep(0.03)
            if captured:
                break

    assert len(captured) == 1
    assert captured[0].post_wake_has_speech is True
    assert captured[0].total_seconds >= 1.5
    assert captured[0].timed_out is False

    # Verify max_utterance_seconds caps continuously noisy speech
    noisy_hits: list[CapturedUtterance] = []
    capped = CommandCaptureSession(
        vad,
        np.zeros(0, dtype=np.float32),
        noisy_hits.append,
        end_silence_seconds=0.85,
        initial_wait_seconds=2.0,
        max_utterance_seconds=0.6,
    )
    rng = np.random.default_rng(3)
    loud_noise = rng.normal(0.0, 0.08, size=480).astype(np.float32)
    t_start = time.perf_counter()
    while time.perf_counter() - t_start < 1.2 and not noisy_hits:
        capped.feed_audio(loud_noise)
        time.sleep(0.03)
    assert len(noisy_hits) == 1
    assert noisy_hits[0].timed_out is True


def test_whisper_base_en_command_accuracy_and_uncertainty(tmp_path: Path) -> None:
    root = Path(__file__).resolve().parents[2]
    cfg = ConfigManager(root)
    asr = SpeechRecognizer(AsrConfig(model_dir=root / cfg.defaults["asr"]["model_dir"], num_threads=2))
    assert asr.ensure_loaded() is True

    try:
        items = [
            ("c1", "Microsoft David Desktop", 0, 90, "Open Chrome.", ["chrome"]),
            ("c2", "Microsoft David Desktop", 0, 90, "Open my downloads folder.", ["downloads", "folder"]),
            ("c3", "Microsoft David Desktop", 0, 90, "Find the project report.", ["project", "report"]),
            ("c4", "Microsoft David Desktop", 0, 90, "Switch to VS Code.", ["vs", "code"]),
            ("c5", "Microsoft David Desktop", 0, 90, "Set the volume to thirty percent.", ["volume", "30%"]),
            ("c6", "Microsoft David Desktop", 0, 90, "Stop listening.", ["stop", "listening"]),
            ("c7", "Microsoft David Desktop", 0, 90, "Open my local AI application.", ["local", "ai", "application"]),
            ("c8_uk", "Microsoft Hazel Desktop", -1, 88, "Open localhost port eight zero eight zero and project 32.", ["local", "8080", "32"]),
            ("c9_full", "Microsoft David Desktop", 0, 90, "Hey Noryx, open my downloads folder.", ["downloads", "folder"]),
        ]
        wavs = _synth_wavs(tmp_path, [(k, v, r, vol, txt) for k, v, r, vol, txt, _ in items])

        for k, _, _, _, expected, must_contain in items:
            res = asr.transcribe(wavs[k])
            assert res.confident is True, f"Expected confident result for {k}, got {res}"
            assert res.latency_ms < 2000.0
            norm = res.command_text.lower()
            for kw in must_contain:
                assert kw in norm, f"{k} ({expected}) -> {res.command_text!r} missing {kw!r}"
            if k == "c9_full":
                assert "hey" not in norm and "nor" not in norm

        # Pure silence / short clip must reject uncertainty cleanly
        uncertain = asr.transcribe(np.zeros(4000, dtype=np.float32))
        assert uncertain.confident is False
        assert strip_wake_prefix("Hey Norix, switch to VS Code.") == "switch to VS Code."
    finally:
        asr.unload()


def test_e2e_wake_verify_asr_gating_on_runtime(tmp_path: Path) -> None:
    """Verify full IDLE -> WAKE_DETECTED -> CAPTURING_COMMAND -> VERIFYING_OWNER -> RECOGNISING_SPEECH flow."""
    root = Path(__file__).resolve().parents[2]
    enroll_items = [(f"enr_{i}", "Microsoft David Desktop", 0, 90, ENROLLMENT_PROMPTS[i]) for i in range(8)]
    utterance_items = [
        ("own_full", "Microsoft David Desktop", 0, 90, "Hey Noryx, open my downloads folder."),
        ("imp_full", "Microsoft Zira Desktop", 0, 90, "Hey Noryx, open Chrome."),
    ]
    wavs = _synth_wavs(tmp_path, enroll_items + utterance_items)

    runtime = create_runtime(
        [],
        enable_tray=False,
        enable_audio=True,
        enable_hotkey=True,
        enable_wake=True,
        enable_speaker=True,
        enable_asr=True,
    )
    ctrl = runtime.controller
    wake = runtime.wake_detector
    verifier = runtime.speaker_verifier
    asr = runtime.speech_recognizer

    # Isolate profile in pytest tmp_path so tests never touch user's %LOCALAPPDATA%\NORYX
    verifier.stop()
    verifier._cfg = SpeakerConfig(
        model_path=verifier._cfg.model_path,
        profile_path=tmp_path / "isolated_owner_profile.dpapi",
        num_threads=verifier._cfg.num_threads,
        required_samples=verifier._cfg.required_samples,
        max_samples=verifier._cfg.max_samples,
        similarity_threshold=verifier._cfg.similarity_threshold,
        min_voiced_seconds=verifier._cfg.min_voiced_seconds,
        min_enroll_voiced_seconds=verifier._cfg.min_enroll_voiced_seconds,
    )
    ctrl._on_profile_changed(False, "Isolated empty test profile")
    assert verifier.start() is True

    # Spy on asr.transcribe to prove non-owner NEVER triggers ASR
    asr_calls: list[int] = []
    orig_transcribe = asr.transcribe

    def spy_transcribe(audio: np.ndarray):
        asr_calls.append(len(audio))
        return orig_transcribe(audio)

    asr.transcribe = spy_transcribe  # type: ignore[method-assign]

    try:
        # 1. Fail-safe when not enrolled: wake must NOT invoke ASR
        ctrl._on_wake_detected("HEY_NORYX", 5.0, 5.0)
        _pump_events(120)
        assert len(asr_calls) == 0
        assert ctrl.currentState in {AssistantState.WAKE_DETECTED.value, AssistantState.IDLE.value}
        _pump_events(1350)
        assert ctrl.currentState == AssistantState.IDLE.value

        # 2. Enroll 8 owner samples in memory
        verifier.start_enrollment()
        for i in range(8):
            ok, _, msg = verifier.add_enrollment_sample(wavs[f"enr_{i}"])
            assert ok is True, msg
        saved, _, _ = verifier.finalize_enrollment()
        assert saved is True
        assert ctrl.ownerEnrolled is True

        # 3. Feed full non-owner ("Zira") speech after wake -> VERIFYING_OWNER must reject & ASR must stay 0 calls
        states_seen: list[str] = []
        ctrl.stateInfoChanged.connect(lambda: states_seen.append(ctrl.currentState))

        runtime.audio_capture.set_pcm_sink(None)
        wake.set_monitoring(False)
        assert ctrl._start_vad_capture(wavs["imp_full"][: 16000 * 1], ctrl._commandCapturedSignal.emit, initial_wait=1.5, max_sec=4.0)
        runtime.audio_capture.set_pcm_sink(None)  # Do not interleave live room mic during deterministic WAV injection
        ctrl._sm.transition(AssistantState.WAKE_DETECTED, "Test wake")
        ctrl._sm.transition(AssistantState.CAPTURING_COMMAND, "Test capture")

        imp_audio = np.concatenate((wavs["imp_full"][16000:], np.zeros(22000, dtype=np.float32)))
        for i in range(0, len(imp_audio), 480):
            if ctrl._active_capture_session is not None:
                ctrl._active_capture_session.feed_audio(imp_audio[i : i + 480])
            _pump_events(32)
            if ctrl.currentState == AssistantState.IDLE.value and AssistantState.VERIFYING_OWNER.value in states_seen:
                break
        _pump_events(450)
        assert AssistantState.VERIFYING_OWNER.value in states_seen
        assert len(asr_calls) == 0, "ASR was erroneously executed after impostor rejection!"
        assert "REJECTED" in ctrl.lastVerifyStatus
        assert ctrl.currentState == AssistantState.IDLE.value

        # 4. Feed verified owner speech ("David": "Hey Noryx, open my downloads folder.") -> full pipeline -> transcript
        states_seen.clear()
        own_audio = wavs["own_full"]
        pre_slice = own_audio[: min(len(own_audio), 24000)]
        post_slice = own_audio[len(pre_slice) :]
        post_padded = np.concatenate((post_slice, np.zeros(22000, dtype=np.float32)))

        assert ctrl._start_vad_capture(pre_slice, ctrl._commandCapturedSignal.emit, initial_wait=1.8, max_sec=5.0)
        runtime.audio_capture.set_pcm_sink(None)  # Isolate injected WAV stream cleanly from room ambient mic
        ctrl._sm.transition(AssistantState.WAKE_DETECTED, "Owner test wake")
        ctrl._sm.transition(AssistantState.CAPTURING_COMMAND, "Owner test capture")

        for i in range(0, len(post_padded), 480):
            if ctrl._active_capture_session is not None:
                ctrl._active_capture_session.feed_audio(post_padded[i : i + 480])
            _pump_events(32)
            if ctrl.currentState == AssistantState.RECOGNISING_SPEECH.value:
                break

        _pump_events(1200)
        assert AssistantState.VERIFYING_OWNER.value in states_seen
        assert AssistantState.RECOGNISING_SPEECH.value in states_seen
        assert len(asr_calls) == 1
        assert "VERIFIED" in ctrl.lastVerifyStatus
        assert ctrl.lastVerifyScore >= 0.55
        assert "downloads folder" in ctrl.lastTranscript.lower()

        dl_idle = time.monotonic() + 18.0
        while ctrl.currentState != AssistantState.IDLE.value and time.monotonic() < dl_idle:
            _pump_events(60)
        assert ctrl.currentState == AssistantState.IDLE.value
        for forbidden in ("llama_cpp", "kokoro_onnx"):
            assert forbidden not in sys.modules
    finally:
        ctrl.shutdown()
        runtime.tray.hide()
        runtime.control_window.close()
        runtime.hud_window.close()
        runtime.engine.clearComponentCache()
        runtime.engine.deleteLater()
        _pump_events(40)
        gc.collect()
