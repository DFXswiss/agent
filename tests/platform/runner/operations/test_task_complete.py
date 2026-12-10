"""U-RUN-operations: `task.complete` (HOT-53) through the real pipeline with the contract-checking hub: the result
sentence is checked and sealed in the `operation.params` event, the operation `succeeded` with `{}` at once; a sentence
out of its form is rejected `params_invalid`, and a subagent's request that a hub accepts anyway is never answered
`succeeded`."""

from __future__ import annotations

from typing import Any

from agent_runner.operations import executors
from agent_runner.operations.executors import EXECUTORS

from ..reconcile.rig import Rig
from .kit import run, setup

RESULT = "Review delivered: pull request 42 has two defects, listed in the review."


def test_the_main_session_books_its_task_with_an_empty_result(rig: Rig) -> None:
    async def body(env: Any) -> None:
        kit_ = await setup(env, executors=EXECUTORS)
        sid = await kit_.session()
        op = await kit_.run(sid, "task.complete", {"result": RESULT})
        assert (op.state, op.error_code, op.result) == ("succeeded", None, {})
        (registration,) = kit_.hub.requests
        assert (registration["type"], registration["local_check"]) == ("task.complete", "passed")
        _header, params = kit_.hub.params_event()
        assert params == {"operation_id": op.id, "type": "task.complete", "params": {"result": RESULT}}
        assert "two defects" not in str(kit_.hub.requests)  # the sentence travels sealed only

    run(rig, body)


def test_a_result_out_of_its_form_is_rejected(rig: Rig) -> None:
    async def body(env: Any) -> None:
        kit_ = await setup(env, executors=EXECUTORS)
        sid = await kit_.session()
        kit_.hub.decisions.append({"state": "rejected", "error_code": "params_invalid"})
        op = await kit_.run(sid, "task.complete", {"result": "two\nlines"})
        assert (op.state, op.error_code) == ("rejected", "params_invalid")
        assert op.answer is not None
        assert op.answer["error"]["pointers"] == ["/params/result"]

    run(rig, body)


def test_a_subagent_booking_a_hub_accepts_fails_rights_denied(rig: Rig) -> None:
    async def body(env: Any) -> None:
        kit_ = await setup(env, executors=EXECUTORS)
        sid = await kit_.session(depth=1)
        op = await kit_.run(sid, "task.complete", {"result": RESULT})
        assert (op.state, op.error_code, op.retryable) == ("failed", "rights_denied", False)

    run(rig, body)


def test_the_type_is_wired() -> None:
    assert EXECUTORS["task.complete"] is executors.book_done
