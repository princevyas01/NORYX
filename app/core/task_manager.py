"""Single-active serial task execution queue with real cancellation (Section 22, Phase 8)."""

from __future__ import annotations

from collections import OrderedDict
from dataclasses import dataclass, field
from enum import Enum
import queue
import threading
import time
from typing import Any, Callable, Optional
import uuid

from PySide6.QtCore import QObject, Signal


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
    dedup_key: str = ""
    command_id: str = ""
    detail: str = ""
    latency_ms: float = 0.0
    cancel_event: threading.Event = field(default_factory=threading.Event, repr=False)


class TaskManager(QObject):
    """Serializes active local commands, deduplicates queued tasks, and delivers real cancellation."""

    taskUpdated = Signal()
    taskFinished = Signal(object, object)  # (TaskRecordSnapshot, outcome)

    def __init__(self, parent: Optional[QObject] = None, max_queue_size: int = 8) -> None:
        super().__init__(parent)
        self._lock = threading.RLock()
        self._current_task: Optional[TaskRecord] = None
        self._cancel_requested = False
        self._seen_command_ids: "OrderedDict[str, str]" = OrderedDict()
        self._queued_records: list[TaskRecord] = []
        self._queue: "queue.Queue[Optional[tuple[TaskRecord, Callable[[threading.Event], Any]]]]" = queue.Queue(
            maxsize=max(2, int(max_queue_size))
        )
        self._stopping = False
        self._worker = threading.Thread(target=self._worker_loop, name="noryx-task-worker", daemon=True)
        self._worker.start()

    @property
    def current_task(self) -> Optional[TaskRecord]:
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
            self.taskUpdated.emit()
            return record

    def enqueue_task(
        self,
        action_name: str,
        summary: str,
        fn: Callable[[threading.Event], Any],
        *,
        dedup_key: str = "",
        command_id: str = "",
    ) -> tuple[Optional[TaskRecord], str]:
        """Queue one command for serial worker execution, preventing duplicate or repeated dispatches."""
        clean_key = (dedup_key or "").strip().lower()
        clean_cmd = (command_id or "").strip()
        with self._lock:
            if self._stopping:
                return None, "Task engine is shutting down."
            if clean_cmd and clean_cmd in self._seen_command_ids:
                return None, f"Command {clean_cmd} was already dispatched."
            cur = self._current_task
            if (
                clean_key
                and cur is not None
                and cur.dedup_key == clean_key
                and cur.status in {TaskStatus.QUEUED, TaskStatus.RUNNING}
            ):
                return None, f"{action_name} is already queued or running."
            if clean_key and any(q.dedup_key == clean_key and q.status == TaskStatus.QUEUED for q in self._queued_records):
                return None, f"{action_name} is already queued."

            record = TaskRecord(
                task_id=uuid.uuid4().hex[:8],
                action_name=action_name,
                status=TaskStatus.QUEUED,
                summary=summary,
                dedup_key=clean_key,
                command_id=clean_cmd,
            )
            try:
                self._queue.put_nowait((record, fn))
            except queue.Full:
                return None, "Task queue is currently busy. Please wait a moment."
            if clean_cmd:
                self._seen_command_ids[clean_cmd] = record.task_id
                self._seen_command_ids.move_to_end(clean_cmd)
                while len(self._seen_command_ids) > 256:
                    self._seen_command_ids.popitem(last=False)
            self._queued_records.append(record)
            if cur is None or cur.status in {
                TaskStatus.COMPLETED,
                TaskStatus.FAILED,
                TaskStatus.CANCELLED,
                TaskStatus.WAITING_FOR_USER,
            }:
                self._current_task = record
        self.taskUpdated.emit()
        return record, ""

    def resolve_waiting_task(self, status: TaskStatus, detail: str) -> None:
        with self._lock:
            cur = self._current_task
            if cur is not None and cur.status == TaskStatus.WAITING_FOR_USER:
                cur.status = status
                cur.detail = detail
        self.taskUpdated.emit()

    def cancel_current(self) -> bool:
        """Signal cooperative cancellation to active and pending queued operations."""
        changed = False
        with self._lock:
            self._cancel_requested = True
            for qrec in list(self._queued_records):
                qrec.cancel_event.set()
                if qrec.status in {TaskStatus.QUEUED, TaskStatus.RUNNING, TaskStatus.WAITING_FOR_USER}:
                    qrec.status = TaskStatus.CANCELLED
                    qrec.detail = "Cancelled by user"
                    changed = True
            cur = self._current_task
            if cur is not None:
                cur.cancel_event.set()
                if cur.status in {
                    TaskStatus.QUEUED,
                    TaskStatus.RUNNING,
                    TaskStatus.WAITING_FOR_USER,
                }:
                    cur.status = TaskStatus.CANCELLED
                    cur.detail = "Cancelled by user"
                    changed = True
        if changed:
            self.taskUpdated.emit()
        return changed

    def _worker_loop(self) -> None:
        while not self._stopping:
            item = self._queue.get()
            if item is None:
                self._queue.task_done()
                break
            record, fn = item
            try:
                with self._lock:
                    self._current_task = record
                    if record.cancel_event.is_set() or record.status == TaskStatus.CANCELLED:
                        record.status = TaskStatus.CANCELLED
                        record.detail = "Cancelled before dispatch"
                        cancelled_early = True
                    else:
                        record.status = TaskStatus.RUNNING
                        cancelled_early = False
                self.taskUpdated.emit()

                if cancelled_early:
                    self.taskFinished.emit(record, None)
                    continue

                t0 = time.perf_counter()
                try:
                    outcome = fn(record.cancel_event)
                except Exception as exc:
                    lat = round((time.perf_counter() - t0) * 1000.0, 1)
                    with self._lock:
                        record.status = TaskStatus.FAILED
                        record.detail = str(exc)
                        record.latency_ms = lat
                    self.taskUpdated.emit()
                    self.taskFinished.emit(record, exc)
                    continue

                lat = round((time.perf_counter() - t0) * 1000.0, 1)
                with self._lock:
                    record.latency_ms = lat
                    if record.cancel_event.is_set() or getattr(outcome, "cancelled", False):
                        record.status = TaskStatus.CANCELLED
                    elif getattr(outcome, "waiting_for_user", False):
                        record.status = TaskStatus.WAITING_FOR_USER
                    elif getattr(outcome, "ok", False):
                        record.status = TaskStatus.COMPLETED
                    else:
                        record.status = TaskStatus.FAILED
                    record.detail = str(getattr(outcome, "detail", "") or getattr(outcome, "spoken_response", ""))
                self.taskUpdated.emit()
                self.taskFinished.emit(record, outcome)
            finally:
                with self._lock:
                    if record in self._queued_records:
                        self._queued_records.remove(record)
                self._queue.task_done()

    def shutdown(self) -> None:
        with self._lock:
            self._stopping = True
            if self._current_task is not None:
                self._current_task.cancel_event.set()
        try:
            self._queue.put_nowait(None)
        except Exception:
            pass
        if self._worker.is_alive():
            self._worker.join(timeout=2.0)
