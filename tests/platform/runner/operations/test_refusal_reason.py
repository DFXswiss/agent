"""The refusal reason of an operation reaches the session: the message and the JSON pointers a pre-check raises
(`CheckFailed`) are in the session's answer, in the answer of the guest's pending call and in the `operation.result`
event that `agent-platform task operations` and the web read - whether the hub rejects the registration as the
runner did or contradicts it (00 §3 B2). The incident of 2026-12-15: seven `github.comment` operations of task
01a27394 reached the session as a bare `params_invalid`, and the session could not tell why."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from agent_runner.operations.extensions import CheckFailed, PrecheckRequest, PrecheckResult
from agent_runner.operations.failures import POINTER_MAX, POINTERS_MAX, contract_pointers
from agent_runner.operations.pipeline import clean_error

from ..reconcile.rig import Rig
from .kit import ok, run, setup

CONTRACTS = Path(__file__).resolve().parents[4] / "contracts"
MESSAGE = "comment_rules=summary_missing: The comment has no visible summary sentence; put one first."
POINTERS = ["/params/body"]
ENABLED = {"task.set_title": ok}
"""The executor that enables the type on this device (`Pipeline.enabled`): without one the pipeline refuses the type
`unknown_type` before its pre-check runs, and the pre-check's reason never reaches the session."""


def refusing(message: str | None, pointers: list[str] | None) -> Any:
    async def refuse(_request: PrecheckRequest) -> PrecheckResult:
        raise CheckFailed("params_invalid", pointers=pointers, message=message)

    return refuse


async def result_events(kit_: Any) -> list[dict[str, Any]]:
    return [b["body"] for k, b in await kit_.outbox() if k == "event" and b["header"]["kind"] == "operation.result"]


@pytest.mark.parametrize("decision", [{"state": "rejected", "error_code": "params_invalid"}, {"state": "accepted"}])
def test_the_pre_check_reason_reaches_the_session_and_the_result_event(rig: Rig, decision: dict[str, Any]) -> None:
    """The hub's decision `rejected` (as registered) or `accepted` (a contradiction, never executed): either way the
    session's answer and the result event carry the message and the pointers exactly as the pre-check raised them."""

    async def body(env: Any) -> None:
        kit_ = await setup(env, executors=ENABLED, prechecks={"task.set_title": refusing(MESSAGE, POINTERS)})
        sid = await kit_.session()
        kit_.hub.decisions.append(decision)
        op = await kit_.run(sid, "task.set_title", {"title": "x"})
        reason = {"code": "params_invalid", "message": MESSAGE, "pointers": POINTERS}
        assert op.answer == {"operation_id": op.id, "status": "rejected", "error": reason}
        assert kit_.answers() == [op.answer]
        (event,) = await result_events(kit_)
        expected = reason if decision["state"] == "rejected" else {**reason, "retryable": False}
        assert event["error"] == expected
        await kit_.kit.pushed_events()  # the event passes the hub's contract checks

    run(rig, body)


def test_a_pointer_outside_the_contract_leaves_the_reason_whole(rig: Rig) -> None:
    """A pointer the contract does not allow (no leading `/`, longer than 256 characters) is left out; the message and
    the other pointers still reach the session, and the event stays valid."""

    async def body(env: Any) -> None:
        pointers = ["/params/title", "params/title", "/" + "x" * POINTER_MAX]
        kit_ = await setup(env, executors=ENABLED, prechecks={"task.set_title": refusing(MESSAGE, pointers)})
        sid = await kit_.session()
        kit_.hub.decisions.append({"state": "rejected", "error_code": "params_invalid"})
        op = await kit_.run(sid, "task.set_title", {"title": "x"})
        reason = {"code": "params_invalid", "message": MESSAGE, "pointers": ["/params/title"]}
        assert op.answer is not None
        assert op.answer["error"] == reason
        (event,) = await result_events(kit_)
        assert event["error"] == reason
        await kit_.kit.pushed_events()

    run(rig, body)


def test_the_guest_reason_reaches_the_result_event(rig: Rig) -> None:
    """The guest answered the session itself (`local_check: "rejected"`); the result event that `task operations`
    reads names the same message and pointers (Review 2 of #1301)."""

    async def body(env: Any) -> None:
        kit_ = await setup(env)
        sid = await kit_.session()
        kit_.hub.decisions.append({"state": "rejected", "error_code": "params_invalid"})
        guest = {"code": "params_invalid", "message": "The parameters do not match the operation type."}
        rejected = {**guest, "pointers": ["/params/title", "no-slash"]}
        op = await kit_.run(sid, "task.set_title", {"title": "x"}, rejected=rejected)
        assert (op.state, op.error_code) == ("rejected", "params_invalid")
        assert kit_.answers() == []  # the guest answered already
        (event,) = await result_events(kit_)
        assert event["error"] == {**guest, "pointers": ["/params/title"]}
        await kit_.kit.pushed_events()

    run(rig, body)


def test_the_pointers_of_the_contract() -> None:
    rule = json.loads((CONTRACTS / "ops" / "objects.json").read_text(encoding="utf-8"))["$defs"]["error"]
    pointer = rule["properties"]["pointers"]
    assert (pointer["items"]["maxLength"], pointer["maxItems"]) == (POINTER_MAX, POINTERS_MAX)
    assert contract_pointers(None) == {}
    assert contract_pointers("/params/body") == {}
    assert contract_pointers([]) == {}
    assert contract_pointers(["params", 7, "/" + "y" * POINTER_MAX]) == {}
    assert contract_pointers(["", "/a/b"]) == {"pointers": ["", "/a/b"]}
    assert contract_pointers(["/" + "z" * (POINTER_MAX - 1)]) == {"pointers": ["/" + "z" * (POINTER_MAX - 1)]}
    many = [f"/p/{n}" for n in range(40)]
    assert contract_pointers(many) == {"pointers": many[:POINTERS_MAX]}


def test_clean_error_keeps_the_contract_pointers() -> None:
    error = {"code": "params_invalid", "message": "M.", "pointers": ["/ok", "bad", "/" + "q" * POINTER_MAX]}
    assert clean_error(error) == {"code": "params_invalid", "message": "M.", "pointers": ["/ok"]}
    # a pointer that is no text is left out alone, never the valid ones next to it
    assert clean_error({"code": "params_invalid", "message": "M.", "pointers": [7, "/ok"]}) == {
        "code": "params_invalid",
        "message": "M.",
        "pointers": ["/ok"],
    }
    assert clean_error({"code": "params_invalid", "message": "M.", "pointers": "/ok"}) == {
        "code": "params_invalid",
        "message": "M.",
    }
    assert clean_error({"code": "params_invalid", "message": "M.", "pointers": ["bad"]}) == {
        "code": "params_invalid",
        "message": "M.",
    }
