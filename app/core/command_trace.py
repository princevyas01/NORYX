"""Structured per-command traceability across the 17-stage voice-to-action pipeline."""

from __future__ import annotations

from collections import OrderedDict
from dataclasses import asdict, dataclass, field
import re
import threading
import time
import uuid
from typing import Any, Dict, List, Optional


_REDACT_PATTERNS = (
    re.compile(r"(?i)(password|passphrase|pin|otp|token|secret|api[_-]?key)\s*[:=]\s*\S+"),
)


def sanitize_trace_text(value: str, *, max_len: int = 160) -> str:
    """Keep diagnostics concise and free of secret/credential values or bulky document dumps."""
    text = re.sub(r"\s+", " ", str(value or "")).strip()
    for pat in _REDACT_PATTERNS:
        text = pat.sub(r"\1=[REDACTED]", text)
    if len(text) > max_len:
        return text[: max_len - 3].rstrip() + "..."
    return text


def new_command_id(prefix: str = "cmd") -> str:
    return f"{prefix}-{uuid.uuid4().hex[:10]}"


@dataclass
class CommandTraceRecord:
    """Privacy-safe telemetry record for one NORYX user command lifecycle."""

    command_id: str
    origin: str = "control_center"
    captured_audio_status: str = ""
    final_transcript: str = ""
    intent: str = ""
    selected_application: str = ""
    selected_window: str = ""
    selected_control: str = ""
    structured_plan: List[Dict[str, Any]] = field(default_factory=list)
    policy_decision: str = ""
    actual_action: str = ""
    expected_postcondition: str = ""
    observed_postcondition: str = ""
    final_answer: str = ""
    stage_latencies_ms: Dict[str, float] = field(default_factory=dict)
    status: str = "CREATED"
    created_mono: float = field(default_factory=time.perf_counter, repr=False)
    _stage_marks: Dict[str, float] = field(default_factory=dict, repr=False)

    def mark_stage(self, stage_name: str, latency_ms: Optional[float] = None) -> None:
        now = time.perf_counter()
        if latency_ms is not None:
            self.stage_latencies_ms[stage_name] = round(max(0.0, float(latency_ms)), 1)
        elif stage_name not in self.stage_latencies_ms:
            prev = self._stage_marks.get("_last", self.created_mono)
            self.stage_latencies_ms[stage_name] = round(max(0.0, (now - prev) * 1000.0), 1)
        self._stage_marks["_last"] = now
        self._stage_marks[stage_name] = now

    def total_latency_ms(self) -> float:
        return round(max(0.0, (time.perf_counter() - self.created_mono) * 1000.0), 1)

    def to_dict(self) -> Dict[str, Any]:
        raw = asdict(self)
        raw.pop("created_mono", None)
        raw.pop("_stage_marks", None)
        raw["total_latency_ms"] = self.total_latency_ms()
        return raw


class CommandTraceStore:
    """Thread-safe bounded trace store + idempotent dispatch/cancellation registry."""

    def __init__(self, max_records: int = 100) -> None:
        self._lock = threading.Lock()
        self._max_records = max(20, int(max_records))
        self._records: OrderedDict[str, CommandTraceRecord] = OrderedDict()
        self._dispatched_ids: OrderedDict[str, float] = OrderedDict()
        self._cancelled_ids: OrderedDict[str, float] = OrderedDict()
        self._recent_utterances: OrderedDict[str, tuple[float, str]] = OrderedDict()

    def create(
        self,
        *,
        origin: str,
        command_id: Optional[str] = None,
        captured_audio_status: str = "",
        transcript: str = "",
    ) -> CommandTraceRecord:
        cid = (command_id or "").strip() or new_command_id()
        rec = CommandTraceRecord(
            command_id=cid,
            origin=origin,
            captured_audio_status=captured_audio_status,
            final_transcript=sanitize_trace_text(transcript),
        )
        with self._lock:
            self._records[cid] = rec
            self._records.move_to_end(cid)
            while len(self._records) > self._max_records:
                self._records.popitem(last=False)
        return rec

    def get(self, command_id: str) -> Optional[CommandTraceRecord]:
        if not command_id:
            return None
        with self._lock:
            return self._records.get(command_id)

    def try_claim_dispatch(
        self,
        command_id: str,
        *,
        origin: str = "",
        utterance: str = "",
        asr_dedup_window_s: float = 0.9,
    ) -> tuple[bool, str]:
        """Atomically ensure a command_id (or duplicate ASR echo callback) dispatches at most once."""
        now = time.monotonic()
        with self._lock:
            if command_id in self._cancelled_ids:
                return False, "cancelled"
            if command_id in self._dispatched_ids:
                return False, "duplicate_command_id"
            # Guard against duplicate ASR/VAD callback re-emitting identical voice text immediately
            if origin == "authenticated_owner" and utterance.strip():
                normalized_utt = re.sub(r"\s+", " ", utterance.strip().lower())
                fp = f"{origin}:{normalized_utt}"
                prev = self._recent_utterances.get(fp)
                if prev is not None and (now - prev[0]) < asr_dedup_window_s and prev[1] != command_id:
                    return False, "duplicate_voice_event"
                self._recent_utterances[fp] = (now, command_id)
                self._recent_utterances.move_to_end(fp)
                while len(self._recent_utterances) > 64:
                    self._recent_utterances.popitem(last=False)
            self._dispatched_ids[command_id] = now
            self._dispatched_ids.move_to_end(command_id)
            while len(self._dispatched_ids) > 256:
                self._dispatched_ids.popitem(last=False)
        return True, ""

    def mark_cancelled(self, command_id: str) -> None:
        if not command_id:
            return
        now = time.monotonic()
        with self._lock:
            self._cancelled_ids[command_id] = now
            self._cancelled_ids.move_to_end(command_id)
            while len(self._cancelled_ids) > 256:
                self._cancelled_ids.popitem(last=False)
            rec = self._records.get(command_id)
            if rec is not None:
                rec.status = "CANCELLED"
                rec.observed_postcondition = rec.observed_postcondition or "Cancelled by user"

    def is_cancelled(self, command_id: str) -> bool:
        if not command_id:
            return False
        with self._lock:
            return command_id in self._cancelled_ids

    def recent_dicts(self, limit: int = 20) -> List[Dict[str, Any]]:
        with self._lock:
            vals = list(self._records.values())[-max(1, int(limit)) :]
            return [r.to_dict() for r in vals]
