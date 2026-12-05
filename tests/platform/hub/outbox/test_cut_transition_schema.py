"""The hub's copy `SessionTransitionBody` takes a body that names `cut` or `prompt_event_id` exactly when
`contracts/outbox/objects.json#/$defs/body_session_transition` does (ADR-631 section 3 step 4): every state, a
reason of the cut or another one, and each optional field present, absent or null."""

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
EXTRAS: dict[str, Any] = {"wait_until": AT, "dfx_choice": True, "resync": True}


def _bodies() -> list[dict[str, Any]]:
    bodies = []
    for state, reason, cut, prompt in itertools.product(
        STATES, REASONS, (True, None, "absent"), (PROMPT, None, "absent")
    ):
        if cut == "absent" and prompt == "absent":
            continue
        base: dict[str, Any] = {"session_id": SESSION, "state": state, "reason": reason, "at": AT}
        if cut != "absent":
            base["cut"] = cut
        if prompt != "absent":
            base["prompt_event_id"] = prompt
        bodies.append(base)
        bodies.extend({**base, name: value} for name, value in EXTRAS.items())
    return bodies


def _hub_takes(body: dict[str, Any]) -> bool:
    try:
        SessionTransitionBody.model_validate(body)
    except ValidationError:
        return False
    return True


@pytest.mark.parametrize("body", _bodies(), ids=lambda body: json.dumps(body, sort_keys=True))
def test_the_copy_takes_a_cut_exactly_as_the_contract(body: dict[str, Any]) -> None:
    assert _hub_takes(body) == VALIDATOR.is_valid(body)
