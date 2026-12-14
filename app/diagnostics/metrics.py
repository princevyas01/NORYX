"""Real-time process and operating-system resource metrics via psutil."""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass
import os
import threading
import time
from typing import Deque

import psutil


@dataclass(frozen=True)
class ResourceSnapshot:
    process_working_set_mb: float
    process_private_mb: float
    process_cpu_percent: float
    system_total_gb: float
    system_available_gb: float
    system_used_percent: float
    safety_reserve_ok: bool
    safety_reserve_mb: int
    hud_fps: float
    hud_rendering_active: bool


class MetricsCollector:
    """Samples NORYX process resources separately from Windows OS totals."""

    def __init__(self, safety_reserve_mb: int = 3072) -> None:
        self._process = psutil.Process(os.getpid())
        self._logical_cpus = max(1, psutil.cpu_count(logical=True) or 1)
        self._safety_reserve_mb = safety_reserve_mb
        self._process.cpu_percent(interval=None)
        self._frame_times: Deque[float] = deque(maxlen=60)
        self._lock = threading.RLock()
        self._hud_active = False

    def set_hud_rendering_active(self, active: bool) -> None:
        with self._lock:
            self._hud_active = active
            if not active:
                self._frame_times.clear()

    def record_hud_frame(self) -> None:
        now = time.perf_counter()
        with self._lock:
            self._frame_times.append(now)

    def current_hud_fps(self) -> float:
        with self._lock:
            if not self._hud_active or len(self._frame_times) < 2:
                return 0.0
            span = self._frame_times[-1] - self._frame_times[0]
            if span <= 0.0:
                return 0.0
            return round((len(self._frame_times) - 1) / span, 1)

    def snapshot(self) -> ResourceSnapshot:
        mem = self._process.memory_info()
        wset_bytes = getattr(mem, "wset", mem.rss)
        private_bytes = getattr(mem, "private", mem.rss)
        raw_cpu = self._process.cpu_percent(interval=None)
        sys_cpu_pct = round(raw_cpu / self._logical_cpus, 1)

        vm = psutil.virtual_memory()
        avail_mb = vm.available / (1024 * 1024)

        return ResourceSnapshot(
            process_working_set_mb=round(wset_bytes / (1024 * 1024), 1),
            process_private_mb=round(private_bytes / (1024 * 1024), 1),
            process_cpu_percent=sys_cpu_pct,
            system_total_gb=round(vm.total / (1024 ** 3), 2),
            system_available_gb=round(vm.available / (1024 ** 3), 2),
            system_used_percent=round(vm.percent, 1),
            safety_reserve_ok=avail_mb >= self._safety_reserve_mb,
            safety_reserve_mb=self._safety_reserve_mb,
            hud_fps=self.current_hud_fps(),
            hud_rendering_active=self._hud_active,
        )
