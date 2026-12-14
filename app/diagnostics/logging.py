"""Privacy-safe local diagnostic logger for NORYX."""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass
from datetime import datetime
import logging
from logging.handlers import RotatingFileHandler
from pathlib import Path
import re
import threading
from typing import Deque, List


_REDACT_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"(?i)\b(bearer|token|api[_-]?key|password|secret|authorization)\s*[:=]\s*[^\s,;]+"), r"\1=[REDACTED]"),
    (re.compile(r"(?i)\bsk-[a-z0-9]{16,}\b"), "[REDACTED_KEY]"),
)


def sanitize_log_message(message: str) -> str:
    """Strip credentials, tokens, and newlines before persisting local diagnostic entries."""
    clean = str(message or "").replace("\r", " ").replace("\n", " ").strip()
    for pat, repl in _REDACT_PATTERNS:
        clean = pat.sub(repl, clean)
    if len(clean) > 320:
        clean = clean[:317] + "..."
    return clean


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
        safe_msg = sanitize_log_message(message)
        rec = DiagnosticRecord(
            timestamp=now,
            level=level.upper(),
            component=component,
            message=safe_msg,
        )
        with self._lock:
            self._entries.append(rec)
        log_msg = f"[{component}] {safe_msg}"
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
