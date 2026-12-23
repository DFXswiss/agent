"""U-RUN-operations (DFXswiss/intern#787 item 2): the hub refuses the reviewer of the second program
`combination_unavailable` and names its reason (`review2_refused: {reason}`, only to a runner that announced
`refusal.review2`); the session reads the reason's sentence with its next step instead of the code's generic one."""

from __future__ import annotations

from typing import Any

import pytest

from agent_runner.operations import failures, register
from agent_runner.sync import ws

from ..reconcile.rig import Env, Rig
from .kit import run, setup

SUBAGENT = {"purpose": "Review 2", "prompt": "Review pull request 7."}
REFUSED = {"state": "rejected", "error_code": "combination_unavailable"}


@pytest.mark.parametrize("reason", ["logs_read", "credential_missing", "no_device"])
def test_the_reason_is_parsed_with_its_code(reason: str) -> None:
    found = register.parse_decision({**REFUSED, "review2_refused": {"reason": reason}})
    assert (found.state, found.error_code, found.review2_refused) == ("rejected", "combination_unavailable", reason)
    replayed = register.parse_decision({**REFUSED, "review2_refused": {"reason": reason}, "replayed": True})
    assert replayed.review2_refused == reason
    assert register.parse_decision(REFUSED).review2_refused is None


@pytest.mark.parametrize(
    "data",
    [
        {**REFUSED, "review2_refused": {"reason": "fallback"}},
        {**REFUSED, "review2_refused": {"reason": 1}},
        {**REFUSED, "review2_refused": {"reason": "logs_read", "more": 1}},
        {**REFUSED, "review2_refused": "logs_read"},
        # the contract: the field only on `rejected` with `combination_unavailable`, and only as an object
        {"state": "rejected", "error_code": "params_invalid", "review2_refused": {"reason": "logs_read"}},
        {"state": "denied", "error_code": "model_not_allowed", "review2_refused": {"reason": "no_device"}},
        {"state": "denied", "error_code": "combination_unavailable", "review2_refused": {"reason": "no_device"}},
        {**REFUSED, "review2_refused": None},
        # never with an accepted decision
        {"state": "accepted", "review2_refused": {"reason": "logs_read"}},
    ],
)
def test_a_reason_outside_the_contract_is_refused(data: dict[str, Any]) -> None:
    with pytest.raises(ValueError, match="decision"):
        register.parse_decision(data)


def test_every_reason_names_its_next_step_and_fits_an_error_message() -> None:
    assert set(failures.REVIEW2_REASONS) == {"logs_read", "credential_missing", "no_device"}
    for reason, sentence in failures.REVIEW2_REASONS.items():
        assert failures.review2_reason(reason) == sentence
        assert f"combination_unavailable, {reason}" in sentence
        assert "Next step:" in sentence
        assert "no other model stands in" in sentence
        assert failures.conforming_message(sentence, "combination_unavailable") == sentence
    assert "agent-platform program login --org <org_id>" in failures.REVIEW2_REASONS["credential_missing"]
    assert "ADR-775 section 3" in failures.REVIEW2_REASONS["logs_read"]
    assert "an operator provides such a device" in failures.REVIEW2_REASONS["no_device"]
    assert "refusal.review2" in ws.FEATURES


def test_through_the_pipeline_the_session_reads_the_reason(rig: Rig) -> None:
    """The pipeline's refusal (`pipeline._refusal`): with the hub's reason the session reads its sentence; without it
    (a hub before the field) the code's sentence as before."""

    async def body(env: Env) -> None:
        async def start(_ctx: Any) -> dict[str, Any]:
            raise AssertionError("a refused reviewer never starts")

        kit_ = await setup(env, executors={"subagent.request": start})
        sid = await kit_.session()
        for reason in failures.REVIEW2_REASONS:
            kit_.hub.decisions.append({**REFUSED, "review2_refused": {"reason": reason}})
            op = await kit_.run(sid, "subagent.request", {**SUBAGENT, "prompt": f"Review pull request 7 ({reason})."})
            assert (op.state, op.error_code) == ("rejected", "combination_unavailable")
            assert op.answer is not None
            assert op.answer["error"] == {"code": "combination_unavailable", "message": failures.review2_reason(reason)}
        kit_.hub.decisions.append(dict(REFUSED))
        op = await kit_.run(sid, "subagent.request", {**SUBAGENT, "prompt": "Review pull request 8."})
        assert op.answer is not None
        assert op.answer["error"]["message"] == failures.HUB_REASONS["combination_unavailable"]

    run(rig, body)
