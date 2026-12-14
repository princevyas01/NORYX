"""Fixed-capacity in-memory ring buffer for 16 kHz mono float32 audio."""

from __future__ import annotations

import threading

import numpy as np


class BoundedRingBuffer:
    """Thread-safe pre-allocated circular audio buffer that never writes to disk."""

    def __init__(self, sample_rate: int = 16000, capacity_seconds: float = 6.0) -> None:
        if sample_rate <= 0 or capacity_seconds <= 0:
            raise ValueError("sample_rate and capacity_seconds must be positive")
        self._sample_rate = int(sample_rate)
        self._capacity = max(1, int(round(self._sample_rate * capacity_seconds)))
        self._buffer = np.zeros(self._capacity, dtype=np.float32)
        self._write_pos = 0
        self._count = 0
        self._total_written = 0
        self._lock = threading.Lock()

    @property
    def sample_rate(self) -> int:
        return self._sample_rate

    @property
    def capacity_samples(self) -> int:
        return self._capacity

    @property
    def memory_bytes(self) -> int:
        return int(self._buffer.nbytes)

    @property
    def available_samples(self) -> int:
        with self._lock:
            return self._count

    @property
    def total_written(self) -> int:
        with self._lock:
            return self._total_written

    def write(self, samples: np.ndarray) -> int:
        """Write 1D float32 samples, overwriting oldest audio if full."""
        arr = np.asarray(samples, dtype=np.float32).ravel()
        n = len(arr)
        if n == 0:
            return 0

        with self._lock:
            if n >= self._capacity:
                # Keep only the most recent capacity samples
                self._buffer[:] = arr[-self._capacity :]
                self._write_pos = 0
                self._count = self._capacity
                self._total_written += n
                return self._capacity

            first = min(n, self._capacity - self._write_pos)
            self._buffer[self._write_pos : self._write_pos + first] = arr[:first]
            rem = n - first
            if rem > 0:
                self._buffer[:rem] = arr[first:]
            self._write_pos = (self._write_pos + n) % self._capacity
            self._count = min(self._capacity, self._count + n)
            self._total_written += n
            return n

    def read_last(self, num_samples: int) -> np.ndarray:
        """Return a contiguous copy of up to the most recent `num_samples`."""
        if num_samples <= 0:
            return np.zeros(0, dtype=np.float32)

        with self._lock:
            take = min(num_samples, self._count)
            if take == 0:
                return np.zeros(0, dtype=np.float32)
            start = (self._write_pos - take) % self._capacity
            if start + take <= self._capacity:
                return self._buffer[start : start + take].copy()
            part1 = self._buffer[start:]
            part2 = self._buffer[: take - len(part1)]
            return np.concatenate((part1, part2)).astype(np.float32, copy=False)

    def read_all(self) -> np.ndarray:
        """Return all currently buffered audio in chronological order."""
        with self._lock:
            take = self._count
        return self.read_last(take)

    def clear(self) -> None:
        """Zero out and discard all buffered temporary audio immediately."""
        with self._lock:
            self._buffer.fill(0.0)
            self._write_pos = 0
            self._count = 0
