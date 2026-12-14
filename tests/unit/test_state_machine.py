"""Unit tests for the explicit NORYX state machine."""

from __future__ import annotations

import pytest

from app.core.state_machine import (
    AssistantState,
    InvalidStateTransitionError,
    StateMachine,
    SubActivity,
)


def test_all_13_required_states_exist() -> None:
    expected = {
        "IDLE",
        "LISTENING",
        "WAKE_DETECTED",
        "CAPTURING_COMMAND",
        "VERIFYING_OWNER",
        "RECOGNISING_SPEECH",
        "INTERPRETING_COMMAND",
        "WAITING_FOR_CONFIRMATION",
        "EXECUTING",
        "SPEAKING",
        "PAUSED",
        "MICROPHONE_OFF",
        "ERROR",
    }
    assert {s.value for s in AssistantState} == expected


def test_legal_voice_pipeline_flow() -> None:
    sm = StateMachine()
    assert sm.current_state == AssistantState.IDLE

    sequence = [
        (AssistantState.WAKE_DETECTED, SubActivity.NONE),
        (AssistantState.CAPTURING_COMMAND, SubActivity.NONE),
        (AssistantState.VERIFYING_OWNER, SubActivity.NONE),
        (AssistantState.RECOGNISING_SPEECH, SubActivity.NONE),
        (AssistantState.INTERPRETING_COMMAND, SubActivity.NONE),
        (AssistantState.EXECUTING, SubActivity.FILE_SEARCH),
        (AssistantState.SPEAKING, SubActivity.NONE),
        (AssistantState.IDLE, SubActivity.NONE),
    ]
    for target, sub in sequence:
        assert sm.transition(target, sub_activity=sub) is True
        assert sm.current_state == target
        assert sm.sub_activity == sub


def test_illegal_transition_raises_or_enters_error() -> None:
    sm = StateMachine()
    with pytest.raises(InvalidStateTransitionError):
        sm.transition(AssistantState.EXECUTING, raise_on_invalid=True)
    assert sm.current_state == AssistantState.IDLE

    assert sm.transition(AssistantState.EXECUTING) is False
    assert sm.current_state == AssistantState.ERROR


def test_preview_mode_resets_cleanly() -> None:
    sm = StateMachine()
    sm.set_preview_state(AssistantState.SPEAKING)
    assert sm.is_preview_active is True
    assert sm.current_state == AssistantState.SPEAKING

    sm.clear_preview()
    assert sm.is_preview_active is False
    assert sm.current_state == AssistantState.IDLE
