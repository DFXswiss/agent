"""U-RUN-operations: `github.release_rules` (ADR-4767; 03-api.md section 9) through the real pipeline with the
contract-checking hub: the checked parameters are registered in clear, the hub's release is the result, and its refusal
fails the operation with the reason's sentence."""

from __future__ import annotations

from typing import Any

import pytest

from agent_runner.operations import rules_release
from agent_runner.operations.executors import EXECUTORS

from ..reconcile.rig import Rig
from .kit import run, setup

HEAD = "a" * 40
ASKED = {"repo": "example-org/example-repo", "number": 42, "head_sha": HEAD}
RELEASE = {"number": 42, "head_sha": HEAD, "released_at": "2026-12-31T12:00:00.000Z"}


def test_the_release_of_the_hub_is_the_result(rig: Rig) -> None:
    async def body(env: Any) -> None:
        kit_ = await setup(env, executors=EXECUTORS)
        kit_.hub.decisions.append({"state": "accepted", rules_release.ANSWER: RELEASE})
        op = await kit_.run(await kit_.session(), rules_release.TYPE, ASKED)
        assert kit_.hub.requests[0][rules_release.FIELD] == ASKED
        assert (op.state, op.result) == ("succeeded", RELEASE)

    run(rig, body)


@pytest.mark.parametrize("reason", sorted(rules_release.MESSAGES))
def test_a_refused_release_fails_with_the_sentence_of_its_reason(rig: Rig, reason: str) -> None:
    async def body(env: Any) -> None:
        kit_ = await setup(env, executors=EXECUTORS)
        answer = {"error": "params_invalid", "reason": reason}
        kit_.hub.decisions.append({"state": "accepted", rules_release.ANSWER: answer})
        op = await kit_.run(await kit_.session(), rules_release.TYPE, ASKED)
        assert (op.state, op.error_code) == ("failed", "params_invalid")
        assert rules_release.MESSAGES[reason] in str(op.answer)

    run(rig, body)


def test_a_session_that_may_not_release_is_denied(rig: Rig) -> None:
    async def body(env: Any) -> None:
        kit_ = await setup(env, executors=EXECUTORS)
        kit_.hub.decisions.append({"state": "denied", "error_code": "rights_denied"})
        op = await kit_.run(await kit_.session(), rules_release.TYPE, ASKED)
        assert (op.state, op.error_code) == ("denied", "rights_denied")

    run(rig, body)


def test_a_hub_without_an_answer_fails_the_operation(rig: Rig) -> None:
    async def body(env: Any) -> None:
        kit_ = await setup(env, executors=EXECUTORS)
        op = await kit_.run(await kit_.session(), rules_release.TYPE, ASKED)
        assert (op.state, op.error_code) == ("failed", "upstream_error")

    run(rig, body)


@pytest.mark.parametrize(
    "change", [{"head_sha": "abc"}, {"number": 0}, {"repo": "no-slash"}, {"person": "somebody"}, {"head_sha": None}]
)
def test_malformed_parameters_never_reach_the_hub_as_facts(rig: Rig, change: dict[str, Any]) -> None:
    async def body(env: Any) -> None:
        kit_ = await setup(env, executors=EXECUTORS)
        kit_.hub.decisions.append({"state": "rejected", "error_code": "params_invalid"})
        op = await kit_.run(await kit_.session(), rules_release.TYPE, ASKED | change)
        assert (op.state, op.error_code) == ("rejected", "params_invalid")
        assert rules_release.FIELD not in kit_.hub.requests[0]

    run(rig, body)
