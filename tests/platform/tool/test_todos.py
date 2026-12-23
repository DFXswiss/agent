"""`agent_platform.todos` on scripted answers of the hub (pull-request-records.md, "The to-do list of a task"): the
switch read as off for every answer but `true` and asked before any other request, the paths and bodies of `done`,
`drop` and `pull`, the hub's refusals named (`todo_state`, `open_todos_limit`) or passed on, and the arguments checked
before a request."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

from agent_platform import todos
from agent_platform.errors import PlatformError
from agent_runner.crypto.ids import uuid7

ORG = uuid7()
TASK = uuid7()
TODO = uuid7()
HEAD = "a" * 40


class Hub:
    """The account as the module uses it: scripted answers (an exception is raised) and the requests it was asked."""

    def __init__(self, *answers: Any) -> None:
        self.answers = list(answers)
        self.asked: list[tuple[str, str, Any]] = []

    def call(self, method: str, path: str, body: Any = None) -> dict[str, Any]:
        self.asked.append((method, path, body))
        answer = self.answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return dict(answer)


def refused(code: str, **detail: Any) -> PlatformError:
    error = PlatformError("hub_refused", hub_error=code, status=400)
    error.detail = detail
    return error


ON = {"features": {todos.FEATURE: True}}


@pytest.mark.parametrize("features", [{}, {"features": {}}, {"features": {todos.FEATURE: "true"}}, {"features": []}])
def test_the_switch_is_off_for_every_answer_but_true(features: dict[str, Any]) -> None:
    hub = Hub(features)
    work = todos.command(lambda account, args, context: {"ran": True})
    with pytest.raises(PlatformError) as caught:
        work(hub, SimpleNamespace(), None)  # type: ignore[arg-type]
    assert caught.value.fields.get("reason") == todos.SWITCHED_OFF
    assert hub.asked == [("GET", todos.CONFIG, None)]


def test_the_switch_on_runs_the_command_after_one_question() -> None:
    hub = Hub(ON)
    work = todos.command(lambda account, args, context: {"ran": True})
    assert work(hub, SimpleNamespace(), None) == {"ran": True}  # type: ignore[arg-type]
    assert len(hub.asked) == 1


def test_done_names_the_pull_request_and_its_head() -> None:
    hub = Hub({"todo": {"id": TODO, "state": "done"}, "open_todos": 0})
    found = todos.todo_done(hub, TASK, TODO, "example-org/example-repo#42", HEAD)  # type: ignore[arg-type]
    assert hub.asked == [
        (
            "POST",
            f"/v1/tasks/{TASK}/todos/{TODO}/done",
            {"repo": "example-org/example-repo", "number": 42, "head_sha": HEAD},
        )
    ]
    assert found == {"task_id": TASK, "todo": {"id": TODO, "state": "done"}, "open_todos": 0}


def test_drop_and_pull_ask_their_routes() -> None:
    hub = Hub({"todo": {"id": TODO, "state": "dropped"}, "open_todos": 0}, {"todos": [], "next_before": None})
    todos.todo_drop(hub, TASK, TODO)  # type: ignore[arg-type]
    pulled = todos.todo_pull(hub, ORG, "example-org/example-repo#42", before=TODO)  # type: ignore[arg-type]
    assert hub.asked == [
        ("POST", f"/v1/tasks/{TASK}/todos/{TODO}/drop", {}),
        ("GET", f"/v1/orgs/{ORG}/pulls/example-org/example-repo/42/todos?before={TODO}", None),
    ]
    assert pulled == {"org_id": ORG, "pull": "example-org/example-repo#42", "todos": [], "next_before": None}


@pytest.mark.parametrize(
    ("code", "reason"),
    [("conflict", "todo_state"), ("quota_exceeded", "open_todos_limit"), ("not_found", None), ("forbidden", None)],
)
def test_the_refusals_of_the_hub(code: str, reason: str | None) -> None:
    hub = Hub(refused(code))
    with pytest.raises(PlatformError) as caught:
        todos.todo_drop(hub, TASK, TODO)  # type: ignore[arg-type]
    assert caught.value.fields.get("hub_error") == code
    assert caught.value.fields.get("reason") == reason


@pytest.mark.parametrize(
    ("work", "reason"),
    [
        (lambda hub: todos.todo_add(hub, TASK, ""), "text"),
        (lambda hub: todos.todo_add(hub, TASK, "x" * (todos.TEXT_MAX + 1)), "text"),
        (lambda hub: todos.todo_done(hub, TASK, TODO, "example-org/example-repo#42", "abc"), "head_sha"),
    ],
)
def test_the_arguments_are_checked_before_a_request(work: Any, reason: str) -> None:
    hub = Hub()
    with pytest.raises(PlatformError) as caught:
        work(hub)
    assert (caught.value.code, caught.value.fields.get("reason")) == ("invalid_argument", reason)
    assert hub.asked == []
