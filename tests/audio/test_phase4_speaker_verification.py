"""Phase 4 tests: Windows DPAPI protection, 8-sample enrollment, owner accept vs non-owner reject."""

from __future__ import annotations

from pathlib import Path
import subprocess
import wave

import numpy as np
import pytest

from app.audio.speaker_verification import ENROLLMENT_PROMPTS, SpeakerConfig, SpeakerVerifier
from app.audio.vad import SileroVadEngine
from app.core.configuration import ConfigManager
from app.security.local_storage import dpapi_protect, dpapi_unprotect


def _synth_wavs(out_dir: Path, items: list[tuple[str, str, int, int, str]]) -> dict[str, np.ndarray]:
    ps = out_dir / "synth_p4.ps1"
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


def test_dpapi_protection_roundtrip_and_tamper_rejection() -> None:
    secret = b'{"centroid": [0.1, -0.2, 0.3], "owner": true}'
    cipher = dpapi_protect(secret)
    assert cipher != secret
    assert b"centroid" not in cipher
    assert dpapi_unprotect(cipher) == secret

    # Corrupting ciphertext must fail cleanly rather than decoding bad weights
    bad_cipher = bytearray(cipher)
    bad_cipher[len(bad_cipher) // 2] ^= 0xFF
    with pytest.raises(RuntimeError, match="CryptUnprotectData failed"):
        dpapi_unprotect(bytes(bad_cipher))


def test_owner_enrollment_verification_rejection_and_removal(tmp_path: Path) -> None:
    root = Path(__file__).resolve().parents[2]
    cfg = ConfigManager(root)
    vad = SileroVadEngine(root / cfg.defaults["asr"]["vad_model_path"], threshold=0.45)

    profile_dir = tmp_path / "secure_profile"
    profile_path = profile_dir / "owner_voice_profile.dpapi"
    spk_cfg = cfg.defaults["speaker"]
    verifier = SpeakerVerifier(
        SpeakerConfig(
            model_path=root / spk_cfg["model_path"],
            profile_path=profile_path,
            num_threads=int(spk_cfg["num_threads"]),
            required_samples=int(spk_cfg["required_samples"]),
            max_samples=int(spk_cfg["max_samples"]),
            similarity_threshold=float(spk_cfg["similarity_threshold"]),
            min_voiced_seconds=float(spk_cfg["min_voiced_seconds"]),
            min_enroll_voiced_seconds=float(spk_cfg["min_enroll_voiced_seconds"]),
        ),
        vad_engine=vad,
    )
    assert verifier.start() is True
    assert verifier.is_enrolled is False

    # Synthesize 8 diverse owner sentences + held-out positive/noisy/impostor tests in separate scratch subdir
    audio_dir = tmp_path / "synth_in_memory"
    audio_dir.mkdir()
    enroll_specs = [
        (f"enr_{i}", "Microsoft David Desktop", [-1, 0, 1, -2, 0, 2, 0, 1][i], [88, 92, 80, 90, 72, 95, 85, 90][i], ENROLLMENT_PROMPTS[i])
        for i in range(8)
    ]
    probe_specs = [
        ("own_clean", "Microsoft David Desktop", 0, 90, "Hey Noryx, open Chrome."),
        ("own_fast", "Microsoft David Desktop", 2, 90, "Hey Noryx, switch to Visual Studio Code."),
        ("own_soft", "Microsoft David Desktop", 0, 35, "Hey Noryx, open my downloads folder."),
        ("imp_zira", "Microsoft Zira Desktop", 0, 90, "Hey Noryx, open Chrome."),
        ("imp_hazel", "Microsoft Hazel Desktop", 0, 90, "Hey Norix, open my downloads folder."),
    ]
    wavs = _synth_wavs(audio_dir, enroll_specs + probe_specs)

    verifier.start_enrollment()
    # Reject empty/short sample
    ok_short, _, _ = verifier.add_enrollment_sample(np.zeros(4000, dtype=np.float32))
    assert ok_short is False

    for i in range(8):
        ok, voiced_s, msg = verifier.add_enrollment_sample(wavs[f"enr_{i}"])
        assert ok is True, f"Sample {i} failed: {msg}"
        assert voiced_s >= 0.85

    # Reject accidental impostor sample injected during enrollment consistency check
    ok_imp, _, imp_msg = verifier.add_enrollment_sample(wavs["imp_zira"])
    assert ok_imp is False and "consistency" in imp_msg.lower()

    saved, prof, detail = verifier.finalize_enrollment()
    assert saved is True and prof is not None, detail
    assert verifier.is_enrolled is True
    assert profile_path.is_file()
    # Profile directory must contain ONLY the encrypted DPAPI file (zero saved audio recordings)
    assert [p.name for p in profile_dir.iterdir()] == ["owner_voice_profile.dpapi"]

    # Held-out owner variations (clean, fast, soft, 10 dB noise) must pass threshold 0.55
    rng = np.random.default_rng(9)
    for stem in ("own_clean", "own_fast", "own_soft"):
        res = verifier.verify(wavs[stem])
        assert res.accepted is True, f"Expected {stem} pass, got {res}"
        assert res.score >= verifier.threshold

    w = wavs["own_clean"]
    sig_rms = float(np.sqrt(np.mean(w * w))) + 1e-6
    noisy = w + rng.normal(0.0, sig_rms / (10.0 ** (10.0 / 20.0)), len(w)).astype(np.float32)
    res_noisy = verifier.verify(noisy)
    assert res_noisy.accepted is True, f"10dB noise failed verify: {res_noisy}"

    # Non-owner impostors & pure ambient noise must be strictly rejected
    for stem in ("imp_zira", "imp_hazel"):
        res_imp = verifier.verify(wavs[stem])
        assert res_imp.accepted is False, f"Impostor {stem} falsely accepted: {res_imp}"
        assert res_imp.score < verifier.threshold

    res_noise = verifier.verify(rng.normal(0.0, 0.01, size=16000 * 2).astype(np.float32))
    assert res_noise.accepted is False

    # Reload from encrypted DPAPI file into a fresh SpeakerVerifier instance
    reloaded = SpeakerVerifier(verifier._cfg, vad_engine=vad)
    assert reloaded.start() is True
    assert reloaded.is_enrolled is True
    assert reloaded.verify(wavs["own_clean"]).accepted is True
    assert reloaded.verify(wavs["imp_zira"]).accepted is False

    # Removing profile immediately revokes voice activation
    reloaded.remove_profile()
    assert reloaded.is_enrolled is False
    assert not profile_path.exists()
    revoked = reloaded.verify(wavs["own_clean"])
    assert revoked.accepted is False
    assert "No enrolled" in revoked.reason
    verifier.stop()
    reloaded.stop()
