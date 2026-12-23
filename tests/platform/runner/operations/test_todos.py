"""U-RUN-operations: the to-do operations of a session (pull-request-records.md, "The to-do list of a task"; the
hub's switch `task_todos`) through the real pipeline with the contract-checking hub: checked, registered with their
clear field `task_todo` (the text of `task.todo_add` stays in the sealed params), and `succeeded` with the hub's
answer or `failed` with its error; a session never drops a to-do; `task.complete` carries the empty field only to a hub
that takes it and fails while the hub answers open to-dos."""

from __future__ import annotations

from typing import Any

import pytest

from agent_runner.operations import register
from agent_runner.operations.executors import EXECUTORS, TODO_MESSAGES

from ..reconcile.rig import Rig
from .kit import run, setup

TODO = "01930000-0000-7000-8000-0000000000dd"
HEAD = "a" * 40
SHOWN = {
    "id": TODO,
    "task_id": "01930000-0000-7000-8000-0000000000ee",
    "position": 1,
    "origin": "session",
    "record_id": None,
    "finding_position": None,
    "pull": None,
    "session_id": "01930000-0000-7000-8000-0000000000ff",
    "created_by": None,
    "created_at": "2026-12-23T10:00:00.000Z",
    "state": "open",
    "state_at": "2026-12-23T10:00:00.000Z",
    "done": None,
    "dropped_by": None,
}
DONE_PARAMS = {"todo_id": TODO, "repo": "example-org/example-repo", "number": 42, "head_sha": HEAD}


@pytest.mark.parametrize(
    ("op_type", "params", "expected", "answer"),
    [
        ("task.todo_list", {}, {}, {"todos": [], "next_after": None, "open_todos": 0}),
        ("task.todo_list", {"after": 50}, {"after": 50}, {"todos": [], "next_after": None, "open_todos": 0}),
        ("task.todo_add", {"text": "Add the missing test"}, {}, {"todo": SHOWN, "open_todos": 1}),
        ("task.todo_done", DONE_PARAMS, DONE_PARAMS, {"todo": SHOWN, "open_todos": 0}),
    ],
)
def test_the_clear_field_of_each_type_and_the_hubs_answer(
    rig: Rig, op_type: str, params: dict[str, Any], expected: dict[str, Any], answer: dict[str, Any]
) -> None:
    async def body(env: Any) -> None:
        kit_ = await setup(env, executors=EXECUTORS)
        sid = await kit_.session()
        kit_.hub.decisions.append({"state": "accepted", "todo": answer})
        op = await kit_.run(sid, op_type, params)
        (registration,) = kit_.hub.requests
        assert registration["task_todo"] == expected
        # the text never reaches the hub in plaintext
        assert "missing test" not in str({k: v for k, v in registration.items() if k != "params_event"})
        assert (op.state, op.result) == ("succeeded", answer)

    run(rig, body)


@pytest.mark.parametrize(
    "reason", ["todo_state", "repo", "pull", "head", "first_refused", "open_todos_limit", "unknown_reason"]
)
def test_a_refused_work_fails_with_its_error_and_sentence(rig: Rig, reason: str) -> None:
    async def body(env: Any) -> None:
        kit_ = await setup(env, executors=EXECUTORS)
        sid = await kit_.session()
        kit_.hub.decisions.append({"state": "accepted", "todo": {"error": "params_invalid", "reason": reason}})
        op = await kit_.run(sid, "task.todo_done", DONE_PARAMS)
        assert (op.state, op.error_code) == ("failed", "params_invalid")
        message = (op.answer or {}).get("error", {}).get("message")
        assert message == TODO_MESSAGES.get(reason, "The operation failed with the code params_invalid.")

    run(rig, body)


def test_a_refused_add_names_no_open_todo_to_its_caller(rig: Rig) -> None:
    """A repeated `task.todo_add` whose first work was refused answers `first_refused` once the limit holds no more: no
    to-do was added, so the caller's sentence never calls one open and asks for the work again, a new add."""

    async def body(env: Any) -> None:
        kit_ = await setup(env, executors=EXECUTORS)
        sid = await kit_.session()
        refused = {"error": "params_invalid", "reason": "first_refused"}
        kit_.hub.decisions.append({"state": "accepted", "todo": refused})
        op = await kit_.run(sid, "task.todo_add", {"text": "Add the missing test"})
        assert (op.state, op.error_code) == ("failed", "params_invalid")
        message = str((op.answer or {}).get("error", {}).get("message"))
        assert message == TODO_MESSAGES["first_refused"]
        assert "still open" not in message
        assert "mark it done" not in message
        assert message.endswith("none of that work was done; repeat it with a new operation.")

    run(rig, body)


def test_an_accepted_answer_without_the_work_fails_upstream_error(rig: Rig) -> None:
    async def body(env: Any) -> None:
        kit_ = await setup(env, executors=EXECUTORS)
        sid = await kit_.session()
        op = await kit_.run(sid, "task.todo_add", {"text": "Something"})
        assert (op.state, op.error_code) == ("failed", "upstream_error")

    run(rig, body)


def test_a_session_never_drops_a_todo(rig: Rig) -> None:
    async def body(env: Any) -> None:
        kit_ = await setup(env, executors=EXECUTORS)
        sid = await kit_.session()
        kit_.hub.decisions.append({"state": "accepted"})  # a hub that accepted it anyway is not trusted
        op = await kit_.run(sid, "task.todo_drop", {"todo_id": TODO})
        assert (op.state, op.error_code) == ("failed", "rights_denied")

    run(rig, body)


@pytest.mark.parametrize(
    ("op_type", "params"),
    [
        ("task.todo_add", {}),
        ("task.todo_add", {"text": ""}),
        ("task.todo_add", {"text": "x" * 301}),
        ("task.todo_list", {"after": -1}),
        ("task.todo_done", {"todo_id": TODO, "repo": "example-org/example-repo", "number": 42}),
        ("task.todo_done", {**DONE_PARAMS, "head_sha": "abc"}),
        ("task.todo_done", {**DONE_PARAMS, "repo": "no-slash"}),
        ("task.todo_drop", {"todo_id": "x"}),
    ],
)
def test_the_formal_checks(rig: Rig, op_type: str, params: dict[str, Any]) -> None:
    async def body(env: Any) -> None:
        kit_ = await setup(env, executors=EXECUTORS)
        sid = await kit_.session()
        kit_.hub.decisions.append({"state": "rejected", "error_code": "params_invalid"})
        op = await kit_.run(sid, op_type, params)
        assert (op.state, op.error_code) == ("rejected", "params_invalid")
        (registration,) = kit_.hub.requests
        assert registration["local_check"] == "rejected"
        assert "task_todo" not in registration

    run(rig, body)


def test_task_complete_fails_while_the_hub_answers_open_todos(rig: Rig) -> None:
    async def body(env: Any) -> None:
        kit_ = await setup(env, executors=EXECUTORS)
        sid = await kit_.session()
        held = {"error": "params_invalid", "reason": "open_todos", "open_todos": 3}
        kit_.hub.decisions.append({"state": "accepted", "todo": held})
        op = await kit_.run(sid, "task.complete", {"result": "Done."})
        assert (op.state, op.error_code) == ("failed", "params_invalid")
        assert "3 open to-dos" in str((op.answer or {}).get("error", {}).get("message"))

    run(rig, body)


def test_task_complete_carries_the_field_only_to_a_hub_that_takes_it() -> None:
    assert register.todo_fields("task.complete", {"result": "x"}, complete=True) == {"task_todo": {}}
    assert register.todo_fields("task.complete", {"result": "x"}, complete=False) == {}
    assert register.todo_fields("github.comment", {"body": "x"}, complete=True) == {}
    assert register.todo_fields("task.todo_add", {"text": "x"}, complete=False) == {"task_todo": {}}
    assert register.hub_takes_todos({"limits": {"api": register.TODO_HUB_API}})
    assert not register.hub_takes_todos({"limits": {"api": register.TODO_HUB_API - 1}})
    assert not register.hub_takes_todos({"limits": {"api": True}})
    assert not register.hub_takes_todos(None)


def test_the_decision_takes_the_answer_only_as_an_object() -> None:
    assert register.parse_decision({"state": "accepted", "todo": {"todos": []}}).todo == {"todos": []}
    assert register.parse_decision({"state": "accepted"}).todo is None
    with pytest.raises(ValueError, match="decision"):
        register.parse_decision({"state": "accepted", "todo": ["x"]})
