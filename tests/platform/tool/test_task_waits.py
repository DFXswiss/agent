"""The command line client on a task that waits or whose device is silent (KONZEPT E-106, ADR-4759): `task wait` goes
on, the stop of a refused turn names its continuation, and `diagnose` never answers a wait as work."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any, cast

import pytest

from agent_platform import diagnose, tasks

from .conftest import Tool
from .hubfake import HubFake, User
from .test_task_wait import clocked, queue, working_task
from .test_task_wait_stop import RETRY_AT, STOPPED_AT, record

WAIT = {"cause": "test_vm", "since": STOPPED_AT, "until": None, "session_id": None, "operation_id": None}
SILENT = {**WAIT, "cause": "device_silent"}


@pytest.mark.parametrize(
    ("state", "reason", "word"), [("pending", "test_vm", "waits"), ("unknown", "device_silent", "unknown")]
)
def test_the_wait_goes_on_for_a_task_that_waits_or_is_unknown(
    tool: Tool, hub: HubFake, account: User, monkeypatch: pytest.MonkeyPatch, *, state: str, reason: str, word: str
) -> None:
    task, _write = working_task(tool, hub, account)
    hub.tasks[task]["task"] |= {"state": state, "state_reason": reason, "state_at": STOPPED_AT}
    record(hub, task, state, reason)
    queue(hub, task, [[]] * 8)
    clocked(monkeypatch, [])
    waited = tool.run("task", "wait", "--task", task, "--timeout", "4")[1]
    assert (waited["state"], waited["timed_out"], waited["stop"]) == (state, True, None)
    assert (waited["agent_state"], waited["agent_reason"]) == (word, reason)


def test_a_task_that_waits_for_its_continuation_names_its_stop_and_a_waiting_one_none(
    tool: Tool, hub: HubFake, account: User
) -> None:
    """A task that waits for nothing but its continuation is `pending` with that reason (ADR-4759), from an older hub
    `idle` with the class of its stop; one of which another part waits is `pending` for it and names no stop."""
    task, _write = working_task(tool, hub, account)
    hub.tasks[task]["task"] |= {"state": "idle", "state_reason": "model_overloaded", "state_at": STOPPED_AT}
    record(hub, task, "blocked", "model_retry", wait_until=RETRY_AT)
    assert tasks.provider_stop(hub.tasks[task]) == {
        "reason": "model_overloaded",
        "at": STOPPED_AT,
        "retry_at": RETRY_AT,
        "continues": True,
    }
    told = {"reason": "model_overloaded", "at": STOPPED_AT, "retry_at": RETRY_AT, "continues": True}
    main = hub.tasks[task]["task"]["main_session_id"]
    hub.tasks[task]["task"] |= {"state": "pending", "state_reason": "model_retry", "waits": [_retry(main)]}
    hub.tasks[task]["main_stop"] = "model_overloaded"
    assert tasks.provider_stop(hub.tasks[task]) == told
    hub.tasks[task]["main_stop"] = None  # a subagent's turn was refused: its own row names the class
    rows = [{"session_id": main, "state_reason": None}, {"session_id": "child", "state_reason": "model_rate_limit"}]
    hub.tasks[task]["sessions"] = [{"session": row} for row in rows]
    hub.tasks[task]["task"]["waits"] = [_retry("child")]
    assert tasks.provider_stop(hub.tasks[task]) == {**told, "reason": "model_rate_limit"}
    hub.tasks[task]["sessions"] = []
    assert tasks.provider_stop(hub.tasks[task]) == {**told, "reason": None}
    hub.tasks[task]["task"] |= {"state": "pending", "state_reason": "test_vm"}
    record(hub, task, "pending", "test_vm")
    assert tasks.provider_stop(hub.tasks[task]) is None


def _retry(session: str | None) -> dict[str, Any]:
    """The wait of a task for the continuation of the refused turn of `session`, as `task.waits` lists it."""
    return {**WAIT, "cause": "model_retry", "until": RETRY_AT, "session_id": session}


def test_the_stop_of_a_continuation_is_the_one_of_the_session_that_waits_for_it(
    tool: Tool, hub: HubFake, account: User
) -> None:
    """Review 2 of #5165: the main session was refused for want of credit earlier, and the task waits for the
    continuation of a subagent's turn a rate limit ended. The stop names the class of the subagent, whose wait names
    it, no class where the waits name sessions of different classes or a session that is not known, and without such
    a wait, as from an older hub, never the want of credit, which nothing continues."""
    task, _write = working_task(tool, hub, account)
    main = hub.tasks[task]["task"]["main_session_id"]
    rows = [
        {"session_id": main, "state_reason": "model_billing_error"},
        {"session_id": "child", "state_reason": "model_rate_limit"},
    ]
    hub.tasks[task]["sessions"] = [{"session": row} for row in rows]
    hub.tasks[task]["main_stop"] = "model_billing_error"
    hub.tasks[task]["task"] |= {"state": "pending", "state_reason": "model_retry", "state_at": STOPPED_AT}
    record(hub, task, "blocked", "model_retry", wait_until=RETRY_AT)
    told = {"at": STOPPED_AT, "retry_at": RETRY_AT, "continues": True}
    hub.tasks[task]["task"]["waits"] = [WAIT, _retry("child")]
    assert tasks.provider_stop(hub.tasks[task]) == {**told, "reason": "model_rate_limit"}
    hub.tasks[task]["task"]["waits"] = [_retry(main)]
    assert tasks.provider_stop(hub.tasks[task]) == {**told, "reason": "model_billing_error"}
    for unknown in ([_retry(main), _retry("child")], [_retry("another")], [_retry(None)]):  # two classes, or none
        hub.tasks[task]["task"]["waits"] = unknown
        assert tasks.provider_stop(hub.tasks[task]) == {**told, "reason": None}
    for unnamed in ([WAIT], []):  # no wait names the continuation: the one stop the platform continues
        hub.tasks[task]["task"]["waits"] = unnamed
        assert tasks.provider_stop(hub.tasks[task]) == {**told, "reason": "model_rate_limit"}
    del hub.tasks[task]["task"]["waits"]
    assert tasks.provider_stop(hub.tasks[task]) == {**told, "reason": "model_rate_limit"}


@pytest.mark.parametrize(
    ("state", "waits", "reason", "healthy"),
    [
        ("working", [], "task_running", True),
        ("working", [WAIT], "task_running", True),
        ("pending", [WAIT], "task_pending", False),
        ("unknown", [SILENT], "device_silent", False),
        ("starting", [], "task_starting", False),
        ("idle", [], "task_idle", True),
    ],
)
def test_diagnose_names_a_wait_as_a_wait(
    *, state: str, waits: list[dict[str, Any]], reason: str, healthy: bool
) -> None:
    answer = {"task": {"state": state, "waits": waits}, "sessions": [], "transitions": []}
    answers = {"/v1/tasks/t": answer, "/v1/tasks/t/queue": {"prompts": []}}
    account = SimpleNamespace(call=lambda _method, path: answers[path])
    (found,) = diagnose._task(cast(Any, account), "t", set())
    assert (found["reason"], found["reason"] in diagnose.HEALTHY) == (reason, healthy)
    assert found.get("waits", []) == waits


def test_diagnose_names_a_test_whose_runner_does_not_report_it() -> None:
    unreported = {**WAIT, "cause": "test_unreported"}
    row = {"state": "unknown", "state_reason": "test_unreported", "waits": [unreported]}
    answers = {
        "/v1/tasks/t": {"task": row, "sessions": [], "transitions": []},
        "/v1/tasks/t/queue": {"prompts": []},
    }
    account = SimpleNamespace(call=lambda _method, path: answers[path])
    (found,) = diagnose._task(cast(Any, account), "t", set())
    assert (found["reason"], found["waits"]) == ("test_unreported", [unreported])
    assert found["reason"] not in diagnose.HEALTHY


def test_diagnose_names_a_refused_turn_nothing_continues() -> None:
    answer = {
        "task": {"state": "idle", "state_reason": "model_billing_error", "waits": []},
        "sessions": [],
        "attention": {"category": "needs_decision", "reason": "model_refused"},
    }
    answers = {"/v1/tasks/t": answer, "/v1/tasks/t/queue": {"prompts": []}}
    account = SimpleNamespace(call=lambda _method, path: answers[path])
    (found,) = diagnose._task(cast(Any, account), "t", set())
    assert found["reason"] == "task_needs_person"
