"""Explicit finite state machine for NORYX."""

from __future__ import annotations

from enum import Enum
import threading
from typing import Dict, FrozenSet

from PySide6.QtCore import QObject, Signal


class AssistantState(str, Enum):
    """Canonical assistant lifecycle states required by Section 12."""

    IDLE = "IDLE"
    LISTENING = "LISTENING"
    WAKE_DETECTED = "WAKE_DETECTED"
    CAPTURING_COMMAND = "CAPTURING_COMMAND"
    VERIFYING_OWNER = "VERIFYING_OWNER"
    RECOGNISING_SPEECH = "RECOGNISING_SPEECH"
    INTERPRETING_COMMAND = "INTERPRETING_COMMAND"
    WAITING_FOR_CONFIRMATION = "WAITING_FOR_CONFIRMATION"
    EXECUTING = "EXECUTING"
    SPEAKING = "SPEAKING"
    PAUSED = "PAUSED"
    MICROPHONE_OFF = "MICROPHONE_OFF"
    ERROR = "ERROR"


class SubActivity(str, Enum):
    """Fine-grained operation markers used for Section 20 state animations."""

    NONE = "NONE"
    FILE_SEARCH = "FILE_SEARCH"
    LOCAL_UPLOAD = "LOCAL_UPLOAD"
    BROWSER_NAVIGATION = "BROWSER_NAVIGATION"
    READING = "READING"
    TASK_COMPLETED = "TASK_COMPLETED"


ALLOWED_TRANSITIONS: Dict[AssistantState, FrozenSet[AssistantState]] = {
    AssistantState.IDLE: frozenset({
        AssistantState.LISTENING,
        AssistantState.WAKE_DETECTED,
        AssistantState.INTERPRETING_COMMAND,
        AssistantState.SPEAKING,
        AssistantState.PAUSED,
        AssistantState.MICROPHONE_OFF,
        AssistantState.ERROR,
    }),
    AssistantState.LISTENING: frozenset({
        AssistantState.IDLE,
        AssistantState.WAKE_DETECTED,
        AssistantState.CAPTURING_COMMAND,
        AssistantState.PAUSED,
        AssistantState.MICROPHONE_OFF,
        AssistantState.ERROR,
    }),
    AssistantState.WAKE_DETECTED: frozenset({
        AssistantState.CAPTURING_COMMAND,
        AssistantState.VERIFYING_OWNER,
        AssistantState.IDLE,
        AssistantState.PAUSED,
        AssistantState.MICROPHONE_OFF,
        AssistantState.ERROR,
    }),
    AssistantState.CAPTURING_COMMAND: frozenset({
        AssistantState.VERIFYING_OWNER,
        AssistantState.IDLE,
        AssistantState.PAUSED,
        AssistantState.MICROPHONE_OFF,
        AssistantState.ERROR,
    }),
    AssistantState.VERIFYING_OWNER: frozenset({
        AssistantState.RECOGNISING_SPEECH,
        AssistantState.SPEAKING,
        AssistantState.IDLE,
        AssistantState.PAUSED,
        AssistantState.MICROPHONE_OFF,
        AssistantState.ERROR,
    }),
    AssistantState.RECOGNISING_SPEECH: frozenset({
        AssistantState.INTERPRETING_COMMAND,
        AssistantState.SPEAKING,
        AssistantState.IDLE,
        AssistantState.PAUSED,
        AssistantState.MICROPHONE_OFF,
        AssistantState.ERROR,
    }),
    AssistantState.INTERPRETING_COMMAND: frozenset({
        AssistantState.EXECUTING,
        AssistantState.WAITING_FOR_CONFIRMATION,
        AssistantState.SPEAKING,
        AssistantState.IDLE,
        AssistantState.PAUSED,
        AssistantState.MICROPHONE_OFF,
        AssistantState.ERROR,
    }),
    AssistantState.WAITING_FOR_CONFIRMATION: frozenset({
        AssistantState.EXECUTING,
        AssistantState.SPEAKING,
        AssistantState.IDLE,
        AssistantState.PAUSED,
        AssistantState.MICROPHONE_OFF,
        AssistantState.ERROR,
    }),
    AssistantState.EXECUTING: frozenset({
        AssistantState.WAITING_FOR_CONFIRMATION,
        AssistantState.SPEAKING,
        AssistantState.IDLE,
        AssistantState.PAUSED,
        AssistantState.MICROPHONE_OFF,
        AssistantState.ERROR,
    }),
    AssistantState.SPEAKING: frozenset({
        AssistantState.WAITING_FOR_CONFIRMATION,
        AssistantState.IDLE,
        AssistantState.LISTENING,
        AssistantState.PAUSED,
        AssistantState.MICROPHONE_OFF,
        AssistantState.ERROR,
    }),
    AssistantState.PAUSED: frozenset({
        AssistantState.IDLE,
        AssistantState.LISTENING,
        AssistantState.MICROPHONE_OFF,
        AssistantState.ERROR,
    }),
    AssistantState.MICROPHONE_OFF: frozenset({
        AssistantState.IDLE,
        AssistantState.LISTENING,
        AssistantState.INTERPRETING_COMMAND,
        AssistantState.SPEAKING,
        AssistantState.PAUSED,
        AssistantState.ERROR,
    }),
    AssistantState.ERROR: frozenset({
        AssistantState.SPEAKING,
        AssistantState.IDLE,
        AssistantState.MICROPHONE_OFF,
        AssistantState.PAUSED,
    }),
}


class InvalidStateTransitionError(ValueError):
    """Raised when a caller requests an illegal FSM transition."""


class StateMachine(QObject):
    """Thread-safe explicit state machine driving NORYX lifecycle & HUD state."""

    stateChanged = Signal(str, str, str, str)

    def __init__(
        self,
        initial_state: AssistantState = AssistantState.IDLE,
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self._lock = threading.RLock()
        self._state = initial_state
        self._previous_state = initial_state
        self._sub_activity = SubActivity.NONE
        self._reason = "Initialised"
        self._preview_active = False

    @property
    def current_state(self) -> AssistantState:
        with self._lock:
            return self._state

    @property
    def previous_state(self) -> AssistantState:
        with self._lock:
            return self._previous_state

    @property
    def sub_activity(self) -> SubActivity:
        with self._lock:
            return self._sub_activity

    @property
    def last_reason(self) -> str:
        with self._lock:
            return self._reason

    @property
    def is_preview_active(self) -> bool:
        with self._lock:
            return self._preview_active

    def can_transition(self, target: AssistantState) -> bool:
        with self._lock:
            return target == self._state or target in ALLOWED_TRANSITIONS[self._state]

    def transition(
        self,
        target: AssistantState,
        reason: str = "",
        sub_activity: SubActivity = SubActivity.NONE,
        *,
        preview: bool = False,
        raise_on_invalid: bool = False,
    ) -> bool:
        """Transition to `target` if legal, emitting `stateChanged` on change."""
        with self._lock:
            if target == self._state and sub_activity == self._sub_activity and preview == self._preview_active:
                return True

            if target != self._state and target not in ALLOWED_TRANSITIONS[self._state]:
                msg = f"Illegal transition {self._state.value} -> {target.value}"
                if raise_on_invalid:
                    raise InvalidStateTransitionError(msg)
                self._previous_state = self._state
                self._state = AssistantState.ERROR
                self._sub_activity = SubActivity.NONE
                self._reason = msg
                self._preview_active = False
                prev_val = self._previous_state.value
                self.stateChanged.emit(
                    self._state.value,
                    prev_val,
                    self._sub_activity.value,
                    self._reason,
                )
                return False

            self._previous_state = self._state
            self._state = target
            self._sub_activity = sub_activity
            self._reason = reason or f"Transitioned to {target.value}"
            self._preview_active = preview
            new_val = self._state.value
            prev_val = self._previous_state.value
            sub_val = self._sub_activity.value
            reason_val = self._reason

        self.stateChanged.emit(new_val, prev_val, sub_val, reason_val)
        return True

    def set_preview_state(
        self,
        target: AssistantState,
        sub_activity: SubActivity = SubActivity.NONE,
    ) -> None:
        """Set a labelled Phase 1 visual-inspection state without claiming real audio."""
        with self._lock:
            self._previous_state = self._state
            self._state = target
            self._sub_activity = sub_activity
            self._preview_active = True
            self._reason = f"Diagnostics visual preview: {target.value}"
            if sub_activity != SubActivity.NONE:
                self._reason += f" ({sub_activity.value})"
            new_val = self._state.value
            prev_val = self._previous_state.value
            sub_val = self._sub_activity.value
            reason_val = self._reason
        self.stateChanged.emit(new_val, prev_val, sub_val, reason_val)

    def clear_preview(self, return_state: AssistantState = AssistantState.IDLE) -> None:
        """Exit visual preview mode and restore real standby state."""
        with self._lock:
            self._previous_state = self._state
            self._state = return_state
            self._sub_activity = SubActivity.NONE
            self._preview_active = False
            self._reason = "Returned to Phase 1 real standby"
            new_val = self._state.value
            prev_val = self._previous_state.value
            sub_val = self._sub_activity.value
            reason_val = self._reason
        self.stateChanged.emit(new_val, prev_val, sub_val, reason_val)
