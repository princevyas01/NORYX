"""Single-active serial task status manager (Phase 1 baseline)."""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
import threading
import uuid


class TaskStatus(str, Enum):
    """Explicit task lifecycle states required by Section 22."""

    QUEUED = "QUEUED"
    RUNNING = "RUNNING"
    WAITING_FOR_USER = "WAITING_FOR_USER"
    COMPLETED = "COMPLETED"
    FAILED = "FAILED"
    CANCELLED = "CANCELLED"


@dataclass
class TaskRecord:
    task_id: str
    action_name: str
    status: TaskStatus
    summary: str = ""


class TaskManager:
    """Tracks the single active command task and cancellation flag."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._current_task: TaskRecord | None = None
        self._cancel_requested = False

    @property
    def current_task(self) -> TaskRecord | None:
        with self._lock:
            return self._current_task

    def submit_placeholder(self, action_name: str, summary: str) -> TaskRecord:
        with self._lock:
            self._cancel_requested = False
            record = TaskRecord(
                task_id=uuid.uuid4().hex[:8],
                action_name=action_name,
                status=TaskStatus.QUEUED,
                summary=summary,
            )
            self._current_task = record
            return record

    def cancel_current(self) -> bool:
        with self._lock:
            if self._current_task is None:
                return False
            self._cancel_requested = True
            if self._current_task.status in {
                TaskStatus.QUEUED,
                TaskStatus.RUNNING,
                TaskStatus.WAITING_FOR_USER,
            }:
                self._current_task.status = TaskStatus.CANCELLED
                return True
            return False
