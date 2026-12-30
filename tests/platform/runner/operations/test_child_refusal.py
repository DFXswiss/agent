"""U-RUN-operations (ADR-4487, contracts/changes/CHILD-REFUSED.md): the runner's side of a refused `subagent.request` -
the hub's reason `child_refused` read from a rejection, and the sentence that names the refused parameter, why it is
refused and what is allowed. The hub's side is tested in `tests/platform/hub/models/test_review1_program.py`."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any, cast

import pytest

from agent_runner.operations import child_refusal, pipeline, register
from agent_runner.operations.failures import MESSAGE_MAX
from agent_runner.sync.ws import FEATURES

OUTSIDE = {
    "reason": "outside_combination",
    "agent_program": "codex-app-server",
    "access_kind": "subscription",
    "models": ["gpt-6.2-sol", "gpt-6.3-astra"],
}
NOT_OFFERED = {"reason": "not_offered", "agent_program": None, "access_kind": None, "models": ["claude-opus-5-6"]}
IMPLEMENTER = {**OUTSIDE, "reason": "implementer_program", "models": []}


def answer(refused: object, code: str = "params_invalid", state: str = "rejected") -> dict[str, Any]:
    return {"state": state, "error_code": code, "child_refused": refused}


def error(decision: register.Decision, op_type: str = "subagent.request") -> dict[str, Any]:
    op = SimpleNamespace(type=op_type, params={"model_id": "claude-opus-5-6"}, checked=None)
    return pipeline.Pipeline._refusal(cast(Any, None), cast(Any, op), decision)


def test_the_runner_announces_that_it_reads_the_reason() -> None:
    assert "child.refusal" in FEATURES


def test_a_model_of_the_other_program_names_the_parameter_the_reason_and_what_is_allowed() -> None:
    found = error(register.parse_decision(answer(OUTSIDE)))
    assert (found["code"], found["pointers"]) == ("params_invalid", ["/params/model_id"])
    for part in ("parameter model_id", "agent program codex-app-server", "access subscription", "review2_model"):
        assert part in found["message"]
    assert found["message"].endswith("Leave model_id out or name one of: gpt-6.2-sol, gpt-6.3-astra")


def test_a_model_the_catalog_does_not_offer_names_those_it_offers() -> None:
    found = error(register.parse_decision(answer(NOT_OFFERED, "model_not_allowed")))
    assert (found["code"], found["pointers"]) == ("model_not_allowed", ["/params/model_id"])
    assert "the platform's catalog does not offer that model" in found["message"]
    assert found["message"].endswith("name one of: claude-opus-5-6")


def test_a_review_1_without_an_access_of_its_program_names_the_program_and_no_parameter() -> None:
    found = error(register.parse_decision(answer(IMPLEMENTER, "combination_unavailable")))
    assert (found["code"], "pointers" in found) == ("combination_unavailable", False)
    assert "it runs the implementer's agent program codex-app-server" in found["message"]


def test_a_refusal_without_the_field_still_names_the_parameter() -> None:
    """An older hub, or a repeated registration: the code alone. Another code and another type keep their reason."""
    plain = register.parse_decision({"state": "rejected", "error_code": "params_invalid"})
    assert plain.child_refused is None
    found = error(plain)
    assert found == {"code": "params_invalid", "message": child_refusal.NEUTRAL, "pointers": ["/params/model_id"]}
    assert "parameter model_id" in found["message"]
    other = register.parse_decision({"state": "rejected", "error_code": "combination_unavailable"})
    assert "pointers" not in error(other)
    assert "model_id" not in error(plain, "mail.find")["message"]


@pytest.mark.parametrize("models", [[], ["m" * 128] * 64])
def test_the_sentence_fits_a_message(models: list[str]) -> None:
    """A long list is cut at its end: the parameter and the reason stay."""
    message = error(register.parse_decision(answer({**OUTSIDE, "models": models})))["message"]
    assert len(message) <= MESSAGE_MAX
    assert "parameter model_id" in message
    assert message.endswith("..." if models else "one of: none")


@pytest.mark.parametrize(
    "bad",
    [
        answer(None),
        answer(["outside_combination"]),
        answer({"reason": "outside_combination"}),
        answer({**OUTSIDE, "more": 1}),
        answer({**OUTSIDE, "reason": "other"}),
        answer({**OUTSIDE, "reason": ["outside_combination"]}),
        answer({**OUTSIDE, "agent_program": 1}),
        answer({**OUTSIDE, "access_kind": "A b"}),
        answer({**OUTSIDE, "models": "gpt-6.2-sol"}),
        answer({**OUTSIDE, "models": ["not a model"]}),
        answer({**OUTSIDE, "models": [1]}),
        answer({**OUTSIDE, "models": ["m"] * 65}),
        answer(OUTSIDE, "model_not_allowed"),
        answer(OUTSIDE, state="denied"),
        {"state": "accepted", "child_refused": OUTSIDE},
    ],
)
def test_a_reason_out_of_form_is_no_decision(bad: dict[str, Any]) -> None:
    with pytest.raises(ValueError, match="decision"):
        register.parse_decision(bad)
