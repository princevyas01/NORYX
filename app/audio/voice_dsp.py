"""Pure-NumPy transparent speech clarity EQ, true-peak normalization, and WASAPI resampling."""

from __future__ import annotations

from dataclasses import dataclass
import math
from typing import Tuple

import numpy as np


@dataclass(frozen=True)
class VoiceClarityPreset:
    """Restrained operator EQ & loudness normalization parameters (no harsh treble or compression)."""

    hpf_hz: float = 105.0
    low_shelf_hz: float = 175.0
    low_shelf_db: float = -3.0
    presence_hz: float = 2900.0
    presence_q: float = 0.90
    presence_db: float = 3.5
    target_active_dbfs: float = -15.5
    max_gain_db: float = 9.0
    soft_knee_dbfs: float = -3.5
    true_peak_ceiling_dbtp: float = -1.0


DEFAULT_CLARITY_PRESET = VoiceClarityPreset()


def _biquad_hpf(fc: float, q: float, sr: int) -> Tuple[np.ndarray, np.ndarray]:
    w0 = 2.0 * math.pi * fc / float(sr)
    cos_w = math.cos(w0)
    alpha = math.sin(w0) / (2.0 * q)
    b0 = (1.0 + cos_w) * 0.5
    b1 = -(1.0 + cos_w)
    b2 = (1.0 + cos_w) * 0.5
    a0 = 1.0 + alpha
    a1 = -2.0 * cos_w
    a2 = 1.0 - alpha
    return np.array([b0 / a0, b1 / a0, b2 / a0], dtype=np.float64), np.array([1.0, a1 / a0, a2 / a0], dtype=np.float64)


def _biquad_low_shelf(fc: float, gain_db: float, sr: int, slope: float = 0.7071) -> Tuple[np.ndarray, np.ndarray]:
    A = 10.0 ** (gain_db / 40.0)
    w0 = 2.0 * math.pi * fc / float(sr)
    cos_w = math.cos(w0)
    sin_w = math.sin(w0)
    alpha = (sin_w * 0.5) * math.sqrt((A + 1.0 / A) * (1.0 / slope - 1.0) + 2.0)
    two_sq_a_alpha = 2.0 * math.sqrt(A) * alpha
    b0 = A * ((A + 1.0) - (A - 1.0) * cos_w + two_sq_a_alpha)
    b1 = 2.0 * A * ((A - 1.0) - (A + 1.0) * cos_w)
    b2 = A * ((A + 1.0) - (A - 1.0) * cos_w - two_sq_a_alpha)
    a0 = (A + 1.0) + (A - 1.0) * cos_w + two_sq_a_alpha
    a1 = -2.0 * ((A - 1.0) + (A + 1.0) * cos_w)
    a2 = (A + 1.0) + (A - 1.0) * cos_w - two_sq_a_alpha
    return np.array([b0 / a0, b1 / a0, b2 / a0], dtype=np.float64), np.array([1.0, a1 / a0, a2 / a0], dtype=np.float64)


def _biquad_peaking(fc: float, q: float, gain_db: float, sr: int) -> Tuple[np.ndarray, np.ndarray]:
    A = 10.0 ** (gain_db / 40.0)
    w0 = 2.0 * math.pi * fc / float(sr)
    cos_w = math.cos(w0)
    alpha = math.sin(w0) / (2.0 * q)
    b0 = 1.0 + alpha * A
    b1 = -2.0 * cos_w
    b2 = 1.0 - alpha * A
    a0 = 1.0 + alpha / A
    a1 = -2.0 * cos_w
    a2 = 1.0 - alpha / A
    return np.array([b0 / a0, b1 / a0, b2 / a0], dtype=np.float64), np.array([1.0, a1 / a0, a2 / a0], dtype=np.float64)


def apply_biquad_cascade_fft(samples: np.ndarray, sample_rate: int, sections: list[Tuple[np.ndarray, np.ndarray]]) -> np.ndarray:
    """Apply causal IIR biquad sections via zero-padded exact H(z) evaluation (<1.5 ms in pure NumPy)."""
    x = np.asarray(samples, dtype=np.float64).ravel()
    if x.size == 0:
        return np.zeros(0, dtype=np.float32)

    pad = min(4096, max(2048, int(0.1 * sample_rate)))
    n_fft = 1 << (x.size + pad - 1).bit_length()
    omega = 2.0 * math.pi * np.fft.rfftfreq(n_fft, d=1.0 / float(sample_rate)) / float(sample_rate)
    z1 = np.exp(-1j * omega)
    z2 = z1 * z1

    H = np.ones_like(z1, dtype=np.complex128)
    for b, a in sections:
        num = b[0] + b[1] * z1 + b[2] * z2
        den = a[0] + a[1] * z1 + a[2] * z2
        H *= num / den

    y = np.fft.irfft(np.fft.rfft(x, n=n_fft) * H, n=n_fft)[: x.size]
    return y.astype(np.float32)


def measure_active_speech_rms_dbfs(samples: np.ndarray, sample_rate: int) -> float:
    """Compute average speech energy in dBFS excluding silent pauses (< -38 dBFS frames)."""
    arr = np.asarray(samples, dtype=np.float32).ravel()
    if arr.size == 0:
        return -120.0
    hop = max(1, int(0.020 * sample_rate))
    energies: list[float] = []
    for i in range(0, max(1, arr.size - hop + 1), hop):
        seg = arr[i : i + hop]
        e = float(np.mean(seg * seg))
        if e > 1.58e-4:  # > -38 dBFS
            energies.append(e)
    mean_e = float(np.mean(energies)) if energies else float(np.mean(arr * arr))
    return 10.0 * math.log10(mean_e) if mean_e > 1e-12 else -120.0


def measure_true_peak_4x(samples: np.ndarray) -> float:
    """Estimate 4x oversampled inter-sample true peak amplitude (linear) via FFT zero-padding."""
    arr = np.asarray(samples, dtype=np.float32).ravel()
    if arr.size == 0:
        return 0.0
    if arr.size < 16:
        return float(np.max(np.abs(arr)))
    spec = np.fft.rfft(arr)
    n4 = arr.size * 4
    up = np.fft.irfft(spec, n=n4) * 4.0
    return float(max(float(np.max(np.abs(arr))), float(np.max(np.abs(up)))))


def apply_clarity_chain(
    samples: np.ndarray,
    sample_rate: int,
    preset: VoiceClarityPreset = DEFAULT_CLARITY_PRESET,
) -> np.ndarray:
    """Apply restrained HPF + low-shelf de-mud + 2.9 kHz presence + active normalization + -1 dBTP soft ceiling."""
    arr = np.asarray(samples, dtype=np.float32).ravel()
    if arr.size == 0:
        return arr

    # Remove residual DC offset before IIR cascade
    arr = arr - float(np.mean(arr))

    sections = [
        _biquad_hpf(preset.hpf_hz, 0.7071, sample_rate),
        _biquad_low_shelf(preset.low_shelf_hz, preset.low_shelf_db, sample_rate, slope=0.7071),
        _biquad_peaking(preset.presence_hz, preset.presence_q, preset.presence_db, sample_rate),
    ]
    eq_audio = apply_biquad_cascade_fft(arr, sample_rate, sections)

    # Active-speech loudness normalization (linear gain first, capped at max_gain_db)
    active_db = measure_active_speech_rms_dbfs(eq_audio, sample_rate)
    gain_db = min(preset.max_gain_db, preset.target_active_dbfs - active_db)
    gain_lin = 10.0 ** (gain_db / 20.0)
    leveled = (eq_audio * gain_lin).astype(np.float32)

    # Transparent soft-knee true-peak protection above -3.5 dBFS converging asymptotically to -1.0 dBTP
    ceiling = 10.0 ** (preset.true_peak_ceiling_dbtp / 20.0)
    knee = 10.0 ** (preset.soft_knee_dbfs / 20.0)
    headroom = ceiling - knee
    mag = np.abs(leveled)
    if float(np.max(mag)) > ceiling * 0.96:
        over = mag > knee
        out = leveled.copy()
        excess = mag[over] - knee
        shaped = knee + headroom * np.tanh(excess / headroom)
        out[over] = np.sign(leveled[over]) * shaped
        leveled = out

    # Final exact inter-sample 4x true-peak safety trim only if needed
    tp = measure_true_peak_4x(leveled)
    if tp > ceiling:
        leveled = (leveled * (ceiling / tp)).astype(np.float32)
    return leveled


def _sinc_2x_kernel(num_taps: int = 63, cutoff_norm: float = 0.235) -> np.ndarray:
    """Design unity-gain Blackman-windowed sinc half-band-safe kernel for exact 2x upsampling."""
    n = np.arange(num_taps, dtype=np.float64) - (num_taps - 1) / 2.0
    h = np.full_like(n, 2.0 * cutoff_norm)
    nz = n != 0.0
    h[nz] = np.sin(2.0 * math.pi * cutoff_norm * n[nz]) / (math.pi * n[nz])
    win = np.blackman(num_taps)
    h = h * win
    # Normalize so DC gain matches 2.0 (since 2:1 zero-insertion halves average energy)
    h = h * (2.0 / float(np.sum(h)))
    return h


_KERNEL_2X_24_TO_48 = _sinc_2x_kernel(63, 0.235)


def resample_for_wasapi(samples: np.ndarray, src_rate: int, dst_rate: int) -> np.ndarray:
    """Convert native TTS audio cleanly to Windows WASAPI endpoint rate (exact 2x windowed-sinc for 24->48 kHz)."""
    arr = np.asarray(samples, dtype=np.float32).ravel()
    if src_rate == dst_rate or arr.size == 0:
        return arr
    if dst_rate == src_rate * 2:
        up = np.zeros(arr.size * 2, dtype=np.float64)
        up[0::2] = arr.astype(np.float64)
        conv = np.convolve(up, _KERNEL_2X_24_TO_48, mode="same")
        return np.clip(conv, -1.0, 1.0).astype(np.float32)
    # Exact bandlimited FFT rational resample fallback (e.g. 24 kHz -> 44.1 kHz)
    n_dst = max(1, int(round(arr.size * float(dst_rate) / float(src_rate))))
    spec = np.fft.rfft(arr.astype(np.float64))
    new_spec = np.zeros(n_dst // 2 + 1, dtype=np.complex128)
    k = min(spec.size, new_spec.size)
    new_spec[:k] = spec[:k]
    out = np.fft.irfft(new_spec, n=n_dst) * (float(n_dst) / float(arr.size))
    return np.clip(out, -1.0, 1.0).astype(np.float32)


def time_stretch_preserve_pitch(samples: np.ndarray, sample_rate: int, speed: float) -> np.ndarray:
    """Overlap-add SOLA time-scale modification to adjust speech speed cleanly without changing vocal pitch."""
    arr = np.asarray(samples, dtype=np.float32).ravel()
    spd = float(min(1.4, max(0.7, speed)))
    if abs(spd - 1.0) <= 0.025 or arr.size < int(sample_rate * 0.12):
        return arr

    win_len = max(256, int(0.036 * sample_rate))
    ov_len = win_len // 3
    syn_hop = win_len - ov_len
    ana_hop = max(16, int(round(syn_hop * spd)))
    max_search = max(8, int(0.008 * sample_rate))

    fade_in = np.linspace(0.0, 1.0, ov_len, dtype=np.float32)
    fade_out = 1.0 - fade_in

    out_len = max(win_len, int(round(arr.size / spd)) + win_len)
    out = np.zeros(out_len, dtype=np.float32)
    out[: min(win_len, arr.size)] = arr[: min(win_len, arr.size)]

    in_pos = ana_hop
    out_pos = syn_hop
    while in_pos + win_len + max_search <= arr.size and out_pos + win_len <= out_len:
        # Cross-correlate overlap region locally to align pitch periods seamlessly
        ref = out[out_pos : out_pos + ov_len]
        best_off = 0
        best_corr = -1e18
        for off in range(-max_search, max_search + 1):
            cand_start = in_pos + off
            if cand_start < 0 or cand_start + win_len > arr.size:
                continue
            cand = arr[cand_start : cand_start + ov_len]
            corr = float(np.dot(ref, cand))
            if corr > best_corr:
                best_corr = corr
                best_off = off
        src = arr[in_pos + best_off : in_pos + best_off + win_len]
        out[out_pos : out_pos + ov_len] = out[out_pos : out_pos + ov_len] * fade_out + src[:ov_len] * fade_in
        out[out_pos + ov_len : out_pos + win_len] = src[ov_len:]
        in_pos += ana_hop
        out_pos += syn_hop

    # Trim trailing unused zero tail
    used_end = min(out_len, out_pos + ov_len)
    return out[:used_end].astype(np.float32)
