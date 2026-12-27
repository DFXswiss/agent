"""The hub's copy `SessionTransitionBody` takes a body that names `cut`, `prompt_event_id` or `jobs` exactly when
`contracts/outbox/objects.json#/$defs/body_session_transition` does (ADR-631 section 3 step 4 and section 5): every
state, a reason of the cut or another one, and each optional field present, absent or null. `jobs` is taken and left
unused in this step. The same for a `platform_prompt_id`, also in the full state after a refusal (`resync`)."""

from __future__ import annotations

import itertools
import json
from typing import Any

import pytest
from pydantic import ValidationError

from agent_hub.outbox.bodies import SessionTransitionBody
from tests.platform.contracts.harness import Contracts

VALIDATOR = Contracts.load().validator("outbox/session_transition.json")
SESSION = "01930029-0000-7000-8000-000000000029"
PROMPT = "01930031-0000-7000-8000-000000000031"
AT = "2026-12-04T20:00:00.000Z"
STATES = ("working", "idle", "stopping", "stopped", "failed")
REASONS = ("device_short", "unassigned", None)
ABSENT = "absent"
EXTRAS: dict[str, Any] = {"wait_until": AT, "dfx_choice": True, "resync": True, "jobs": True}


@pytest.fixture(autouse=True)
def fresh_chains() -> None:
    """Replaces the fixture of this directory's conftest.py for this file: it discovers the handler chains anew
    before and after every test, and these tests read no chain - they compare a body model with a contract schema."""


def _body(state: str, reason: str | None, **fields: Any) -> dict[str, Any]:
    body: dict[str, Any] = {"session_id": SESSION, "state": state, "reason": reason, "at": AT}
    body.update({name: value for name, value in fields.items() if value != ABSENT})
    return body


def _cut_bodies() -> list[dict[str, Any]]:
    bodies = []
    for state, reason, cut, prompt in itertools.product(STATES, REASONS, (True, None, ABSENT), (PROMPT, None, ABSENT)):
        if cut == ABSENT and prompt == ABSENT:
            continue
        base = _body(state, reason, cut=cut, prompt_event_id=prompt)
        bodies.append(base)
        bodies.extend({**base, name: value} for name, value in EXTRAS.items())
    return bodies


def _jobs_bodies() -> list[dict[str, Any]]:
    return [
        _body(state, reason, jobs=jobs, resync=resync)
        for state, reason, jobs, resync in itertools.product(STATES, REASONS, (True, False, None), (True, ABSENT))
    ]


def _prompt_bodies() -> list[dict[str, Any]]:
    """A platform prompt with every set of the optional fields a transition of a refused one may keep, and each of them
    null."""
    fields: dict[str, Any] = {**EXTRAS, "vm_id": "vm-0123abcd", "restored_object": PROMPT}
    kept = [chosen for size in range(len(fields) + 1) for chosen in itertools.combinations(fields, size)]
    turn = _body("working", "platform_prompt", platform_prompt_id=PROMPT)
    bodies = [{**turn, **{name: fields[name] for name in chosen}} for chosen in kept]
    bodies.extend({**turn, name: None} for name in fields)
    return [*bodies, {**turn, "resync": False}, {**turn, "reason": None, "resync": True}]


def _hub_takes(body: dict[str, Any]) -> bool:
    try:
        SessionTransitionBody.model_validate(body)
    except ValidationError:
        return False
    return True


@pytest.mark.parametrize("body", _cut_bodies() + _jobs_bodies(), ids=lambda body: json.dumps(body, sort_keys=True))
def test_the_copy_takes_a_cut_and_jobs_exactly_as_the_contract(body: dict[str, Any]) -> None:
    assert _hub_takes(body) == VALIDATOR.is_valid(body)


@pytest.mark.parametrize("body", _prompt_bodies(), ids=lambda body: json.dumps(body, sort_keys=True))
def test_the_copy_takes_a_platform_prompt_exactly_as_the_contract(body: dict[str, Any]) -> None:
    assert _hub_takes(body) == VALIDATOR.is_valid(body)
