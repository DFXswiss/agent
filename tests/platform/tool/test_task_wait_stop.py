"""`task wait` and `task show` name a turn the model provider refused (ADR-4581): its reason, the time of the stop and
whether the platform continues it by itself; a continuation that is due holds the wait, a stop nothing continues
settles it at once."""

from __future__ import annotations

import pytest

from agent_hub.sessions.derive import MODEL_STOP_REASONS
from agent_platform import tasks

from .conftest import Tool
from .hubfake import HubFake, User
from .test_task_wait import ACCEPTED, clocked, output, queue, working_task

STOPPED_AT = "2026-12-30T09:15:02.000Z"
RETRY_AT = "2026-12-30T09:18:02.000Z"


def stopped(hub: HubFake, task: str, reason: str = "model_rate_limit") -> None:
    """The task as the hub shows it after its main session's turn was refused: `idle` with the reason of the stop."""
    hub.tasks[task]["task"] |= {"state": "idle", "state_reason": reason, "state_at": STOPPED_AT}
    hub.tasks[task]["sessions"][0]["session"] |= {"state": "idle", "state_reason": reason}


def record(hub: HubFake, task: str, category: str, reason: str, **fields: object) -> None:
    row = hub.tasks[task]["task"]
    hub.tasks[task]["attention"] = hub.served(row, {"task_id": task, "category": category, "reason": reason, **fields})


def test_the_stops_are_the_hubs() -> None:
    assert set(tasks.MODEL_STOPS) == MODEL_STOP_REASONS


def test_a_stop_nothing_continues_settles_the_wait_at_once_with_its_reason(
    tool: Tool, hub: HubFake, account: User, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The observed standstill: the last main output was the provider's refusal, the task rested and looked like a
    finished turn. The wait ends at once - a refused turn has no final message to wait for - and names the stop."""
    task, _write = working_task(tool, hub, account)
    stopped(hub, task)
    record(hub, task, "blocked", "model_refused")
    queue(hub, task, [[]])
    clock = clocked(monkeypatch, [])
    code, waited = tool.run("task", "wait", "--task", task)
    assert code == 0, waited
    assert (waited["state"], waited["reason"], waited["timed_out"], clock.sleeps) == (
        "idle",
        "model_rate_limit",
        False,
        0,
    )
    assert waited["stop"] == {"reason": "model_rate_limit", "at": STOPPED_AT, "retry_at": None, "continues": False}
    assert (waited["agent_state"], waited["agent_reason"]) == ("failed", "model_refused")
    shown = tool.run("task", "show", "--task", task)[1]
    assert shown["stop"] == waited["stop"]


def test_a_stop_of_a_subagent_still_waits_for_the_final_message_of_the_main_turn(
    tool: Tool, hub: HubFake, account: User, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The task names the stop of a subagent, but its main session ended its own turn normally: the final message of
    that turn may still be on its way, so the wait is held for it and never returns an earlier text as the last one."""
    task, write = working_task(tool, hub, account)
    write("session.output", output("Earlier answer", 1))
    write("session.hook", ACCEPTED)  # the main session's last turn began, and its final message has not arrived
    stopped(hub, task)
    hub.tasks[task]["sessions"][0]["session"] |= {"state": "idle", "state_reason": None}
    record(hub, task, "blocked", "model_refused")
    queue(hub, task, [[]] * 8)
    clock = clocked(monkeypatch, [])
    waited = tool.run("task", "wait", "--task", task, "--timeout", "4")[1]
    # the earlier text is the newest one there is, and `timed_out` says that it is not the last of the turn
    assert (waited["state"], waited["answer"], waited["timed_out"]) == ("idle", "Earlier answer", True)
    assert clock.sleeps > 0
    assert waited["stop"] == {"reason": "model_rate_limit", "at": STOPPED_AT, "retry_at": None, "continues": False}


def test_a_stop_of_the_main_turn_settles_at_once_also_after_a_resume_without_a_turn(
    tool: Tool, hub: HubFake, account: User, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A pause and a resume without a turn clear the reason of the main session's row while the task keeps the stop:
    the session's transitions still say that its last turn was refused, so the wait is not held for a final message."""
    task, write = working_task(tool, hub, account)
    write("session.output", output("Earlier answer", 1))
    write("session.hook", ACCEPTED)
    stopped(hub, task)
    hub.tasks[task]["sessions"][0]["session"] |= {"state": "idle", "state_reason": None}
    steps = [("working", None), ("idle", "model_rate_limit"), ("suspended", None), ("resuming", None), ("idle", None)]
    hub.tasks[task]["sessions"][0]["transitions"] = [
        {"seq": seq, "state": state, "reason": reason, "at": STOPPED_AT, "received_at": STOPPED_AT}
        for seq, (state, reason) in enumerate(steps, start=1)
    ]
    record(hub, task, "blocked", "model_refused")
    queue(hub, task, [[]])
    clock = clocked(monkeypatch, [])
    waited = tool.run("task", "wait", "--task", task)[1]
    assert (waited["state"], waited["timed_out"], clock.sleeps) == ("idle", False, 0)
    assert waited["stop"]["continues"] is False


def test_a_wait_in_front_of_the_continuation_holds_the_wait_as_well(
    tool: Tool, hub: HubFake, account: User, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The hub's record names a GitHub quota wait of an operation before the continuation of the refused turn: the
    task still goes on by itself, so the wait is not settled, and no time of the continuation is named."""
    task, _write = working_task(tool, hub, account)
    stopped(hub, task)
    record(hub, task, "working", "github_wait", wait_until=RETRY_AT)
    queue(hub, task, [[]] * 8)
    clocked(monkeypatch, [])
    waited = tool.run("task", "wait", "--task", task, "--timeout", "4")[1]
    assert (waited["state"], waited["timed_out"]) == ("idle", True)
    assert waited["stop"] == {"reason": "model_rate_limit", "at": STOPPED_AT, "retry_at": None, "continues": True}


def test_a_continuation_that_is_due_holds_the_wait(
    tool: Tool, hub: HubFake, account: User, monkeypatch: pytest.MonkeyPatch
) -> None:
    """While the platform continues the refused turn by itself the task has not settled: the wait goes on, and names
    the stop with the time of the continuation when its time runs out first."""
    task, _write = working_task(tool, hub, account)
    stopped(hub, task)
    record(hub, task, "working", "model_retry", wait_until=RETRY_AT)
    queue(hub, task, [[]] * 8)
    clocked(monkeypatch, [])
    waited = tool.run("task", "wait", "--task", task, "--timeout", "4")[1]
    assert (waited["state"], waited["timed_out"]) == ("idle", True)
    assert waited["stop"] == {"reason": "model_rate_limit", "at": STOPPED_AT, "retry_at": RETRY_AT, "continues": True}
    assert waited["agent_state"] == "paused"

    def continued() -> None:
        hub.tasks[task]["task"] |= {"state": "working", "state_reason": None}
        record(hub, task, "working", "working")

    def done() -> None:
        hub.tasks[task]["task"] |= {"state": "idle", "state_reason": None}
        record(hub, task, "done", "idle")

    queue(hub, task, [[]] * 8)
    clocked(monkeypatch, [continued, done])
    waited = tool.run("task", "wait", "--task", task, "--timeout", "60")[1]
    assert (waited["state"], waited["timed_out"], waited["stop"]) == ("idle", False, None)
    assert "reason" not in waited


@pytest.mark.parametrize("reason", ["wake_pending", "wake_unknown"])
def test_a_task_whose_agent_is_being_woken_has_not_settled(
    tool: Tool, hub: HubFake, account: User, monkeypatch: pytest.MonkeyPatch, reason: str
) -> None:
    """KONZEPT E-106: a step of the resting task ended and the hub wakes its agent for it (ADR-4685). A wait is no
    end: `task wait` goes on, and settles once the platform gave up."""
    task, _write = working_task(tool, hub, account)
    hub.tasks[task]["task"] |= {"state": "idle", "state_reason": None}
    record(hub, task, "blocked", reason)
    queue(hub, task, [[]] * 8)
    clocked(monkeypatch, [])
    waited = tool.run("task", "wait", "--task", task, "--timeout", "4")[1]
    assert (waited["state"], waited["timed_out"], waited["stop"]) == ("idle", True, None)
    assert (waited["agent_state"], waited["agent_reason"]) == ("paused", reason)
    record(hub, task, "blocked", "wake_undelivered")
    queue(hub, task, [[]] * 8)
    clocked(monkeypatch, [])
    waited = tool.run("task", "wait", "--task", task, "--timeout", "60")[1]
    assert (waited["timed_out"], waited["agent_state"]) == (False, "failed")


def test_a_working_task_and_a_plain_idle_one_name_no_stop(
    tool: Tool, hub: HubFake, account: User, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A task whose main session ended its turn while a subagent works is `working` at the hub (one derivation): the
    wait goes on for it and names no stop."""
    task, _write = working_task(tool, hub, account)
    record(hub, task, "working", "subagents")
    clocked(monkeypatch, [])
    waited = tool.run("task", "wait", "--task", task, "--timeout", "2")[1]
    assert (waited["state"], waited["timed_out"], waited["stop"]) == ("working", True, None)
    assert waited["agent_reason"] == "subagents"


def test_a_session_without_a_model_access_is_a_stop_of_the_failed_task(tool: Tool, hub: HubFake, account: User) -> None:
    task, _write = working_task(tool, hub, account)
    hub.tasks[task]["task"] |= {"state": "failed", "state_reason": "model_access_unavailable", "state_at": STOPPED_AT}
    shown = tool.run("task", "show", "--task", task)[1]
    assert shown["stop"] == {
        "reason": "model_access_unavailable",
        "at": STOPPED_AT,
        "retry_at": None,
        "continues": False,
    }
    hub.tasks[task]["task"] |= {"state": "failed", "state_reason": "model_access"}
    assert tool.run("task", "show", "--task", task)[1]["stop"] is None
