"""Privacy-safe local diagnostic logger for NORYX."""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass
from datetime import datetime
import logging
from logging.handlers import RotatingFileHandler
from pathlib import Path
import threading
from typing import Deque, List


@dataclass(frozen=True)
class DiagnosticRecord:
    timestamp: str
    level: str
    component: str
    message: str


class DiagnosticLogger:
    """Thread-safe local logger keeping recent UI events and bounded log files."""

    def __init__(self, log_dir: Path | None = None, max_memory_entries: int = 200) -> None:
        self._lock = threading.RLock()
        self._entries: Deque[DiagnosticRecord] = deque(maxlen=max_memory_entries)
        self._logger = logging.getLogger("noryx")
        self._logger.setLevel(logging.INFO)
        self._logger.propagate = False

        if log_dir is not None and not self._logger.handlers:
            log_dir.mkdir(parents=True, exist_ok=True)
            handler = RotatingFileHandler(
                log_dir / "noryx.log",
                maxBytes=1_048_576,
                backupCount=3,
                encoding="utf-8",
            )
            formatter = logging.Formatter("%(asctime)s [%(levelname)s] %(message)s")
            handler.setFormatter(formatter)
            self._logger.addHandler(handler)

    def log(self, level: str, component: str, message: str) -> DiagnosticRecord:
        now = datetime.now().strftime("%H:%M:%S")
        rec = DiagnosticRecord(
            timestamp=now,
            level=level.upper(),
            component=component,
            message=message,
        )
        with self._lock:
            self._entries.append(rec)
        log_msg = f"[{component}] {message}"
        lvl = rec.level
        if lvl == "ERROR":
            self._logger.error(log_msg)
        elif lvl == "WARNING":
            self._logger.warning(log_msg)
        else:
            self._logger.info(log_msg)
        return rec

    def recent(self) -> List[DiagnosticRecord]:
        with self._lock:
            return list(self._entries)
