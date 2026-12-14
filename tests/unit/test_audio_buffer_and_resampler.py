"""Unit tests for BoundedRingBuffer and StreamingResampler."""

from __future__ import annotations

import numpy as np
import pytest

from app.audio.audio_buffer import BoundedRingBuffer
from app.audio.capture import StreamingResampler


def test_ring_buffer_fixed_memory_overwrite_and_zero_on_clear() -> None:
    rb = BoundedRingBuffer(sample_rate=16000, capacity_seconds=1.0)
    assert rb.capacity_samples == 16000
    assert rb.memory_bytes == 16000 * 4
    initial_ptr = rb._buffer.ctypes.data

    # Write 1.5x capacity in chunks; buffer memory must stay fixed and keep newest samples
    part1 = np.arange(12000, dtype=np.float32)
    part2 = np.arange(12000, 24000, dtype=np.float32)
    rb.write(part1)
    rb.write(part2)

    assert rb._buffer.ctypes.data == initial_ptr
    assert rb.memory_bytes == 16000 * 4
    assert rb.available_samples == 16000
    assert rb.total_written == 24000

    recent_10 = rb.read_last(10)
    assert np.allclose(recent_10, np.arange(23990, 24000, dtype=np.float32))

    all_samples = rb.read_all()
    assert len(all_samples) == 16000
    assert np.allclose(all_samples, np.arange(8000, 24000, dtype=np.float32))

    # Clearing must immediately discard count and zero the backing numpy array
    rb.clear()
    assert rb.available_samples == 0
    assert len(rb.read_all()) == 0
    assert float(np.abs(rb._buffer).sum()) == 0.0


@pytest.mark.parametrize("source_rate,channels", [(16000, 1), (48000, 2), (44100, 2)])
def test_streaming_resampler_frequency_and_chunk_continuity(source_rate: int, channels: int) -> None:
    resampler = StreamingResampler(source_rate=source_rate, target_rate=16000)

    # Generate 0.5 s of 440 Hz tone at source_rate
    duration = 0.5
    n_src = int(round(source_rate * duration))
    t = np.arange(n_src, dtype=np.float64) / float(source_rate)
    mono = (0.4 * np.sin(2.0 * np.pi * 440.0 * t)).astype(np.float32)
    src = np.column_stack([mono] * channels) if channels > 1 else mono

    # Feed in small ~30 ms streaming chunks (plus empty check)
    assert len(resampler.process(np.zeros((0, channels), dtype=np.float32))) == 0
    chunk_len = max(64, int(round(source_rate * 0.03)))
    outputs = [resampler.process(src[i : i + chunk_len]) for i in range(0, len(src), chunk_len)]
    out = np.concatenate(outputs)

    # Expect ~8000 output samples at 16 kHz (within one framing hop)
    assert 7850 <= len(out) <= 8050
    assert out.dtype == np.float32

    # Estimate dominant frequency via FFT in steady-state middle segment
    seg = out[400:-400]
    fft_mag = np.abs(np.fft.rfft(seg))
    freqs = np.fft.rfftfreq(len(seg), d=1.0 / 16000.0)
    peak_freq = float(freqs[int(np.argmax(fft_mag))])
    assert abs(peak_freq - 440.0) <= 6.0, f"Expected ~440 Hz peak for {source_rate} Hz, got {peak_freq}"

    # Verify reset clears internal state cleanly
    resampler.reset()
    assert float(np.abs(resampler._tail).sum()) == 0.0
