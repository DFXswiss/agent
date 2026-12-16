"""U-RUN-operations: the session operations of milestones (ADR-1049 section 8) through the real pipeline with the
contract-checking hub: checked, registered with their clear fields (`milestone_query`, `milestone_link` with the tag of
the task's link row of the pull request, computed under the workgroup's current key - repository and number never
reach the hub in plaintext), and `succeeded` with the hub's answer, or `failed` with the answer's error."""

from __future__ import annotations

from typing import Any

import pytest

from agent_runner.crypto import context as crypto
from agent_runner.operations import register
from agent_runner.operations.executors import EXECUTORS, MILESTONE_MESSAGES

from ..reconcile.rig import Rig, scope_key
from .kit import run, setup

MILESTONE = "01930000-0000-7000-8000-0000000000bb"
LINK = "01930000-0000-7000-8000-0000000000cc"
LINKED = {"milestone_id": MILESTONE, "link_id": LINK, "created": True, "state": "open"}


def test_link_pr_registers_the_tag_of_the_tasks_link_and_returns_the_hubs_answer(rig: Rig) -> None:
    async def body(env: Any) -> None:
        kit_ = await setup(env, executors=EXECUTORS)
        sid = await kit_.session()
        kit_.hub.decisions.append({"state": "accepted", "milestone": dict(LINKED)})
        op = await kit_.run(
            sid, "milestone.link_pr", {"milestone_id": MILESTONE, "repo": "example-org/example-repo", "number": 42}
        )
        (registration,) = kit_.hub.requests
        header, _ = kit_.hub.params_event()
        key = scope_key("wg", header["scope_id"], header["epoch"])
        expected = crypto.pr_link_tag(crypto.pr_link_key(key), "example-org/example-repo", 42)
        assert registration["milestone_link"] == {"milestone_id": MILESTONE, "epoch": header["epoch"], "tag": expected}
        assert "milestone_query" not in registration
        assert "example-repo" not in str({k: v for k, v in registration.items() if k != "params_event"})
        assert (op.state, op.result) == ("succeeded", LINKED)

    run(rig, body)


@pytest.mark.parametrize(
    ("op_type", "params", "field", "expected"),
    [
        ("milestone.list", {}, "milestone_query", {}),
        ("milestone.list", {"state": "ended"}, "milestone_query", {"state": "ended"}),
        ("milestone.show", {"milestone_id": MILESTONE}, "milestone_query", {"milestone_id": MILESTONE}),
        ("milestone.link_task", {"milestone_id": MILESTONE}, "milestone_link", {"milestone_id": MILESTONE}),
    ],
)
def test_the_clear_field_of_each_type(
    rig: Rig, op_type: str, params: dict[str, Any], field: str, expected: Any
) -> None:
    async def body(env: Any) -> None:
        kit_ = await setup(env, executors=EXECUTORS)
        sid = await kit_.session()
        answer = {"milestones": []} if op_type == "milestone.list" else dict(LINKED)
        if op_type == "milestone.show":
            answer = {"error": "not_found"}
        kit_.hub.decisions.append({"state": "accepted", "milestone": answer})
        op = await kit_.run(sid, op_type, params)
        (registration,) = kit_.hub.requests
        assert registration[field] == expected
        if op_type == "milestone.show":
            assert (op.state, op.error_code) == ("failed", "not_found")
        else:
            assert (op.state, op.result) == ("succeeded", answer)

    run(rig, body)


@pytest.mark.parametrize("reason", ["pr_not_linked", "milestone_ended", "other_workgroup", "unknown_reason"])
def test_a_refused_work_fails_with_its_error_and_sentence(rig: Rig, reason: str) -> None:
    async def body(env: Any) -> None:
        kit_ = await setup(env, executors=EXECUTORS)
        sid = await kit_.session()
        kit_.hub.decisions.append({"state": "accepted", "milestone": {"error": "params_invalid", "reason": reason}})
        op = await kit_.run(sid, "milestone.link_task", {"milestone_id": MILESTONE})
        assert (op.state, op.error_code) == ("failed", "params_invalid")
        message = (op.answer or {}).get("error", {}).get("message")
        # a reason without its own sentence gets the sentence of its code, as every error without a message (#1293:
        # `failures.conforming_message`), never none
        assert message == MILESTONE_MESSAGES.get(reason, "The operation failed with the code params_invalid.")

    run(rig, body)


def test_an_accepted_answer_without_the_work_fails_upstream_error(rig: Rig) -> None:
    async def body(env: Any) -> None:
        kit_ = await setup(env, executors=EXECUTORS)
        sid = await kit_.session()
        op = await kit_.run(sid, "milestone.link_task", {"milestone_id": MILESTONE})
        assert (op.state, op.error_code) == ("failed", "upstream_error")

    run(rig, body)


@pytest.mark.parametrize(
    "params",
    [
        {"state": "done"},
        {"milestone_id": "x"},
        {"milestone_id": MILESTONE, "repo": "x", "number": 1},
        {"milestone_id": MILESTONE, "repo": "example-org/example-repo"},
    ],
)
def test_the_formal_checks(rig: Rig, params: dict[str, Any]) -> None:
    op_type = "milestone.list" if "state" in params else "milestone.link_pr"
    if params.get("milestone_id") == "x":
        op_type = "milestone.show"

    async def body(env: Any) -> None:
        kit_ = await setup(env, executors=EXECUTORS)
        sid = await kit_.session()
        kit_.hub.decisions.append({"state": "rejected", "error_code": "params_invalid"})
        op = await kit_.run(sid, op_type, params)
        assert (op.state, op.error_code) == ("rejected", "params_invalid")
        (registration,) = kit_.hub.requests
        assert registration["local_check"] == "rejected"
        assert "milestone_link" not in registration
        assert "milestone_query" not in registration

    run(rig, body)


def test_the_decision_takes_the_answer_only_as_an_object() -> None:
    found = register.parse_decision({"state": "accepted", "milestone": {"milestones": []}})
    assert found.milestone == {"milestones": []}
    assert register.parse_decision({"state": "accepted"}).milestone is None
    with pytest.raises(ValueError, match="decision"):
        register.parse_decision({"state": "accepted", "milestone": ["x"]})


def test_milestone_fields_of_another_type_are_empty() -> None:
    assert register.milestone_fields("github.comment", {}, workgroup_key=bytes(32), epoch=1) == {}
