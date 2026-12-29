"""`agent_hub.outbox.bodies.SessionTransitionBody._optional_fields`, every branch: optional fields are left out, never
null, except the model and the program version a session has none of any more (`resets`); a failed session does not
wait; only a failed start names its restored checkpoint; a cut names its prompt and a prompt only a cut; only the
stopping and the end of a session with `device_short` name a cut, without wait, choice or resync; `jobs` goes with a
state that has not failed and not with a cut."""

from __future__ import annotations

from typing import Any

import pytest
from pydantic import ValidationError

from agent_hub.outbox.bodies import SessionTransitionBody

SESSION = "01930029-0000-7000-8000-000000000029"
PROMPT = "01930031-0000-7000-8000-000000000031"
OBJECT = "01930032-0000-7000-8000-000000000032"
AT = "2026-12-04T20:00:00.000Z"
CUT = {"state": "stopped", "reason": "device_short", "cut": True, "prompt_event_id": PROMPT}


def _body(**fields: Any) -> dict[str, Any]:
    return {"session_id": SESSION, "state": "working", "reason": None, "at": AT, **fields}


TAKEN = [
    pytest.param(_body(), id="plain"),
    pytest.param(_body(agent_version="2.1.0", model_id="claude-opus-5-5", vm_id="vm-0123abcd"), id="optional fields"),
    pytest.param(_body(agent_version=None, model_id=None), id="no version and no model any more"),
    pytest.param(_body(state="suspended", reason="model_quota_exhausted", wait_until=AT, dfx_choice=True), id="wait"),
    pytest.param(_body(state="failed", reason="vm_start_failed", restored_object=OBJECT), id="restored"),
    pytest.param(_body(**CUT), id="cut stopped"),
    pytest.param(_body(**{**CUT, "state": "stopping"}), id="cut stopping"),
    pytest.param(_body(state="idle", jobs=True), id="jobs"),
    pytest.param(_body(state="idle", jobs=False, resync=True), id="jobs ended with resync"),
]
REFUSED = [
    *(
        pytest.param(_body(**{name: None}), id=f"{name} null")
        for name in (
            "model_access",
            "claude_session_id_present",
            "vm_id",
            "dfx_choice",
            "resync",
            "restored_object",
            "jobs",
            "cut",
            "prompt_event_id",
        )
    ),
    pytest.param(_body(state="failed", reason="vm_start_failed", wait_until=AT), id="failed waits"),
    pytest.param(_body(state="failed", reason="vm_start_failed", dfx_choice=False), id="failed chooses"),
    pytest.param(_body(restored_object=OBJECT), id="restored without failed"),
    pytest.param(_body(state="stopped", reason="device_short", cut=True), id="cut without prompt"),
    pytest.param(_body(state="stopped", reason="device_short", prompt_event_id=PROMPT), id="prompt without cut"),
    pytest.param(_body(**{**CUT, "state": "working"}), id="cut on working"),
    pytest.param(_body(**{**CUT, "reason": "unassigned"}), id="cut with another reason"),
    pytest.param(_body(**CUT, wait_until=AT), id="cut waits"),
    pytest.param(_body(**CUT, dfx_choice=True), id="cut chooses"),
    pytest.param(_body(**CUT, resync=True), id="cut resyncs"),
    pytest.param(_body(state="failed", reason="vm_start_failed", jobs=True), id="jobs on failed"),
    pytest.param(_body(**CUT, jobs=False), id="jobs with a cut"),
]


@pytest.mark.parametrize("body", TAKEN)
def test_the_copy_takes(body: dict[str, Any]) -> None:
    SessionTransitionBody.model_validate(body)


@pytest.mark.parametrize("body", REFUSED)
def test_the_copy_refuses(body: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        SessionTransitionBody.model_validate(body)


@pytest.mark.parametrize(
    ("fields", "resets"),
    [
        ({}, set()),
        ({"agent_version": "2.1.0", "model_id": "claude-opus-5-5"}, set()),
        ({"model_id": None}, {"model_id"}),
        ({"agent_version": None, "model_id": "claude-opus-5-5"}, {"agent_version"}),
        ({"agent_version": None, "model_id": None}, {"agent_version", "model_id"}),
    ],
)
def test_a_null_resets_and_a_field_left_out_does_not(fields: dict[str, Any], resets: set[str]) -> None:
    assert SessionTransitionBody.model_validate(_body(**fields)).resets() == resets
