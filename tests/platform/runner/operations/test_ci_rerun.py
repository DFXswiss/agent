"""U-RUN-operations: `ci.rerun` (ADR-889, addendum of 2026-12-29; 03-api.md section 9) through the real pipeline with
the contract-checking hub: the checked parameters are registered in clear, the hub's start is the result, and its
refusal fails the operation with the reason's sentence."""

from __future__ import annotations

from typing import Any

import pytest

from agent_runner.operations import ci_rerun
from agent_runner.operations.executors import EXECUTORS

from ..reconcile.rig import Rig
from .kit import run, setup

HEAD = "a" * 40
ASKED = {"repo": "example-org/example-repo", "number": 42, "head_sha": HEAD, "checks": ["coverage", "flow"]}
START = ASKED | {
    "id": "01930000-0000-7000-8000-0000000000c1",
    "state": "open",
    "created_at": "2026-12-29T12:00:00.000Z",
}


def test_the_start_of_the_hub_is_the_result(rig: Rig) -> None:
    async def body(env: Any) -> None:
        kit_ = await setup(env, executors=EXECUTORS)
        kit_.hub.decisions.append({"state": "accepted", ci_rerun.ANSWER: START})
        op = await kit_.run(await kit_.session(), ci_rerun.TYPE, ASKED)
        assert kit_.hub.requests[0][ci_rerun.FIELD] == ASKED
        assert (op.state, op.result) == ("succeeded", START)

    run(rig, body)


@pytest.mark.parametrize(
    "answer",
    [{"error": "not_found"}, {"error": "rights_denied"}]
    + [{"error": "params_invalid", "reason": reason} for reason in sorted(ci_rerun.MESSAGES)],
)
def test_a_refused_rerun_fails_with_the_sentence_of_its_reason(rig: Rig, answer: dict[str, str]) -> None:
    async def body(env: Any) -> None:
        kit_ = await setup(env, executors=EXECUTORS)
        kit_.hub.decisions.append({"state": "accepted", ci_rerun.ANSWER: answer})
        op = await kit_.run(await kit_.session(), ci_rerun.TYPE, ASKED)
        assert (op.state, op.error_code) == ("failed", answer["error"])
        assert ci_rerun.MESSAGES.get(answer.get("reason", ""), "") in str(op.answer)

    run(rig, body)


def test_a_hub_without_an_answer_fails_the_operation(rig: Rig) -> None:
    async def body(env: Any) -> None:
        kit_ = await setup(env, executors=EXECUTORS)
        op = await kit_.run(await kit_.session(), ci_rerun.TYPE, ASKED)
        assert (op.state, op.error_code) == ("failed", "upstream_error")

    run(rig, body)


@pytest.mark.parametrize(
    "change",
    [
        {"checks": []},
        {"checks": ["flow", "flow"]},
        {"checks": ["Agent CI"]},
        {"checks": [f"check-{index}" for index in range(21)]},
        {"checks": "flow"},
        {"head_sha": "abc"},
        {"number": 0},
        {"repo": "no-slash"},
        {"all": True},
    ],
)
def test_malformed_parameters_never_reach_the_hub_as_facts(rig: Rig, change: dict[str, Any]) -> None:
    async def body(env: Any) -> None:
        kit_ = await setup(env, executors=EXECUTORS)
        kit_.hub.decisions.append({"state": "rejected", "error_code": "params_invalid"})
        op = await kit_.run(await kit_.session(), ci_rerun.TYPE, ASKED | change)
        assert (op.state, op.error_code) == ("rejected", "params_invalid")
        assert ci_rerun.FIELD not in kit_.hub.requests[0]

    run(rig, body)
