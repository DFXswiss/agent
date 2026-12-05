"""The hub's copies of the bodies a device sends about a cut (ADR-631 sections 3 and 6): `session_release` names
`prompt_event_id` with `cutting` and only there, and the `stopping` and the `stopped`/`device_short` end of a cut
session name `cut` and `prompt_event_id` together and nowhere else - exactly as `contracts/outbox/objects.json`,
checked against its fixtures."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from pydantic import BaseModel, ValidationError

from agent_hub.outbox.bodies import SessionReleaseBody, SessionTransitionBody

FIXTURES = Path(__file__).resolve().parents[4] / "contracts" / "fixtures" / "outbox"
CASES: list[tuple[type[BaseModel], str, str]] = [
    (SessionReleaseBody, "session_release", "valid/releasing.json"),
    (SessionReleaseBody, "session_release", "valid/busy.json"),
    (SessionReleaseBody, "session_release", "valid/cutting.json"),
    (SessionReleaseBody, "session_release", "invalid/cutting-without-prompt-event.json"),
    (SessionReleaseBody, "session_release", "invalid/busy-with-prompt-event.json"),
    (SessionTransitionBody, "session_transition", "valid/stopped-device-short.json"),
    (SessionTransitionBody, "session_transition", "valid/stopped-device-short-cut.json"),
    (SessionTransitionBody, "session_transition", "invalid/cut-without-prompt-event.json"),
    (SessionTransitionBody, "session_transition", "valid/stopping-device-short-cut.json"),
    (SessionTransitionBody, "session_transition", "invalid/cut-on-working.json"),
    (SessionTransitionBody, "session_transition", "invalid/cut-other-reason.json"),
    # the other rules of `SessionTransitionBody._optional_fields`, which this change extended
    (SessionTransitionBody, "session_transition", "valid/failed-restored-object.json"),
    (SessionTransitionBody, "session_transition", "invalid/failed-with-wait-until.json"),
    (SessionTransitionBody, "session_transition", "invalid/restored-object-not-failed.json"),
]


@pytest.mark.parametrize(("model", "kind", "name"), CASES)
def test_the_hub_reads_the_cut_fields_as_the_contract_does(model: type[BaseModel], kind: str, name: str) -> None:
    body = json.loads((FIXTURES / kind / name).read_text(encoding="utf-8"))
    if name.startswith("valid/"):
        model.model_validate(body)
    else:
        with pytest.raises(ValidationError):
            model.model_validate(body)


def test_the_end_of_a_cut_session_carries_no_wait_choice_or_resync() -> None:
    body = json.loads((FIXTURES / "session_transition" / "valid/stopped-device-short-cut.json").read_text("utf-8"))
    for extra in ({"resync": True}, {"dfx_choice": False}, {"cut": None, "prompt_event_id": None}):
        with pytest.raises(ValidationError):
            SessionTransitionBody.model_validate({**body, **extra})
