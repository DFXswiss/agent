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


@pytest.mark.parametrize("state", ["idle", "suspended"])
def test_a_stop_of_the_main_turn_settles_at_once_after_more_pauses_than_the_hub_serves_transitions(
    tool: Tool, hub: HubFake, account: User, monkeypatch: pytest.MonkeyPatch, *, state: str
) -> None:
    """The main session's turn was refused, then the session was suspended and resumed 35 times without a turn: the
    100 transitions the hub serves of it no longer hold the refusal. Its row keeps the stop while it rests and while
    it is suspended, so the wait still returns at once with the stop instead of waiting for a final message that never
    comes."""
    task, write = working_task(tool, hub, account)
    write("session.output", output("Earlier answer", 1))
    write("session.hook", ACCEPTED)
    stopped(hub, task)
    item = hub.tasks[task]["sessions"][0]
    item["session"] |= {"state": state, "state_reason": "model_rate_limit"}
    cycles = [("suspended", None), ("resuming", None), ("idle", None)] * 35
    served = cycles[-100:] if state == "idle" else [*cycles, ("suspended", None)][-100:]
    item["transitions"] = [
        {"seq": seq, "state": step, "reason": reason, "at": STOPPED_AT, "received_at": STOPPED_AT}
        for seq, (step, reason) in enumerate(served, start=8)
    ]
    assert len(item["transitions"]) == 100
    record(hub, task, "blocked", "model_refused")
    queue(hub, task, [[]])
    clock = clocked(monkeypatch, [])
    waited = tool.run("task", "wait", "--task", task)[1]
    assert (waited["state"], waited["timed_out"], clock.sleeps) == ("idle", False, 0)
    assert waited["stop"] == {"reason": "model_rate_limit", "at": STOPPED_AT, "retry_at": None, "continues": False}


def test_a_wait_in_front_of_the_continuation_holds_the_wait_as_well(
    tool: Tool, hub: HubFake, account: User, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The hub's record names a GitHub quota wait of an operation before the continuation of the refused turn: the
    task still goes on by itself, so the wait is not settled, and no time of the continuation is named."""
    task, _write = working_task(tool, hub, account)
    stopped(hub, task)
    record(hub, task, "blocked", "github_wait", wait_until=RETRY_AT)
    queue(hub, task, [[]] * 8)
    clocked(monkeypatch, [])
    waited = tool.run("task", "wait", "--task", task, "--timeout", "4")[1]
    assert (waited["state"], waited["timed_out"]) == ("idle", True)
    assert waited["stop"] == {"reason": "model_rate_limit", "at": STOPPED_AT, "retry_at": None, "continues": True}


@pytest.mark.parametrize(
    ("category", "reason", "fields"),
    [
        ("blocked", "quota_wait", {"wait_until": "2026-12-30T11:00:00.000Z"}),
        ("needs_decision", "approval", {}),
        ("blocked", "operation_refused", {}),
    ],
)
def test_a_continuation_behind_a_record_that_outranks_it_holds_the_wait(
    tool: Tool,
    hub: HubFake,
    account: User,
    monkeypatch: pytest.MonkeyPatch,
    *,
    category: str,
    reason: str,
    fields: dict[str, object],
) -> None:
    """The runner continues the refused turn at a time it scheduled, but the hub's record is one that outranks
    `model_retry` (a quota wait, an operation that waits for a person) and carries no time of it: the hub
    serves that time as the task's `retry_at`, so the stop still says that it continues, and the wait is held."""
    task, _write = working_task(tool, hub, account)
    stopped(hub, task)
    record(hub, task, category, reason, **fields)
    hub.tasks[task]["retry_at"] = RETRY_AT
    queue(hub, task, [[]] * 8)
    clocked(monkeypatch, [])
    waited = tool.run("task", "wait", "--task", task, "--timeout", "4")[1]
    assert (waited["state"], waited["timed_out"]) == ("idle", True)
    assert waited["stop"] == {"reason": "model_rate_limit", "at": STOPPED_AT, "retry_at": RETRY_AT, "continues": True}
    assert tool.run("task", "show", "--task", task)[1]["stop"] == waited["stop"]


def test_the_stop_reads_the_time_of_the_continuation(tool: Tool, hub: HubFake, account: User) -> None:
    """The record `model_retry` names the time itself and wins; without a record, with a null or with an answer of a
    hub before the field the task's `retry_at` alone decides; a task that is not refused names no stop at all."""
    task, _write = working_task(tool, hub, account)
    stopped(hub, task)
    answer = hub.tasks[task]
    later = "2026-12-30T09:25:02.000Z"
    record(hub, task, "blocked", "model_retry", wait_until=RETRY_AT)
    answer["retry_at"] = later

    def stop() -> tuple[object, object]:
        found = tasks.provider_stop(answer)
        assert found is not None
        assert (found["reason"], found["at"]) == (answer["task"]["state_reason"], STOPPED_AT)
        return found["retry_at"], found["continues"]

    assert stop() == (RETRY_AT, True)
    record(hub, task, "blocked", "model_retry")  # no time on the record: the task's time stands in
    assert stop() == (later, True)
    answer["attention"] = None
    assert stop() == (later, True)
    for absent in (None, 180):
        answer["retry_at"] = absent
        assert stop() == (None, False)
    del answer["retry_at"]  # a hub before the field
    assert stop() == (None, False)
    # beside something that still works the wait stands in `working`: it continues all the same
    for category in ("blocked", "working"):
        record(hub, task, category, "github_wait")
        assert stop() == (None, True)
    # a failed task without a model access never continues, whatever the answer carries
    answer["task"] |= {"state": "failed", "state_reason": "model_access_unavailable"}
    answer["retry_at"] = RETRY_AT
    assert stop() == (None, False)
    answer["task"] |= {"state": "working", "state_reason": None}
    assert tasks.provider_stop(answer) is None


def _moves(*steps: tuple[str, str | None]) -> list[dict[str, object]]:
    return [
        {"seq": seq, "state": state, "reason": reason, "at": STOPPED_AT, "received_at": STOPPED_AT}
        for seq, (state, reason) in enumerate(steps, start=1)
    ]


def test_main_refused_reads_the_row_of_the_main_session_first(tool: Tool, hub: HubFake, account: User) -> None:
    """The hub keeps the stop on the session's row through a pause and a resume without a turn, so the row decides and
    no transition is needed: a history whose refusal lies beyond the transitions the hub serves changes nothing."""
    task, _write = working_task(tool, hub, account)
    stopped(hub, task)
    answer = hub.tasks[task]
    item = answer["sessions"][0]
    item["transitions"] = _moves(("suspended", None), ("resuming", None), ("idle", None))  # the refusal is cut off
    assert tasks.main_refused(answer) is True
    item["transitions"] = []
    assert tasks.main_refused(answer) is True
    del item["transitions"]
    assert tasks.main_refused(answer) is True


def test_main_refused_without_a_main_session(tool: Tool, hub: HubFake, account: User) -> None:
    """No main session, one that is not among the served sessions, or sessions that are no list: nothing was refused."""
    task, _write = working_task(tool, hub, account)
    stopped(hub, task)
    answer = hub.tasks[task]
    main = answer["task"]["main_session_id"]
    assert tasks.main_refused(answer) is True
    answer["task"]["main_session_id"] = None
    assert tasks.main_refused(answer) is False
    answer["task"]["main_session_id"] = "01930099-0000-7000-8000-000000000099"
    assert tasks.main_refused(answer) is False
    answer["task"]["main_session_id"] = main
    assert tasks.main_refused({**answer, "sessions": None}) is False
    assert tasks.main_refused({**answer, "sessions": ["no row", {"session": None}]}) is False


def test_main_refused_over_the_transitions_of_a_row_an_older_hub_wrote(tool: Tool, hub: HubFake, account: User) -> None:
    """A row an older hub cleared at a resume without a turn: the newest served transition that is `working` or an
    `idle` with a stop decides. A malformed entry is skipped, transitions that are no list count as none, and a plain
    `idle`, a `suspended` and a `resuming` decide nothing."""
    task, _write = working_task(tool, hub, account)
    stopped(hub, task)
    answer = hub.tasks[task]
    item = answer["sessions"][0]
    item["session"] |= {"state": "idle", "state_reason": None}
    refusal = ("idle", "model_overloaded")
    item["transitions"] = _moves(("working", None), refusal, ("suspended", None), ("resuming", None), ("idle", None))
    assert tasks.main_refused(answer) is True
    # malformed entries between the refusal and the end are skipped, not read as a turn
    item["transitions"] = [*_moves(("working", None), refusal), None, "working", 7, {"state": 3}, {"reason": "x"}]
    assert tasks.main_refused(answer) is True
    # a newer turn ended the refusal, however it ended
    item["transitions"] = _moves(refusal, ("working", None), ("idle", None))
    assert tasks.main_refused(answer) is False
    item["transitions"] = _moves(refusal, ("working", None))
    assert tasks.main_refused(answer) is False
    # an `idle` whose reason is no stop of the model provider, and no refusal at all
    item["transitions"] = _moves(("working", None), ("idle", "turn_limit"), ("idle", None))
    assert tasks.main_refused(answer) is False
    item["transitions"] = _moves(("suspended", None), ("resuming", None), ("idle", None))
    assert tasks.main_refused(answer) is False
    nothings: list[object] = [[], None, "working", {"state": "idle", "reason": "model_overloaded"}]
    for nothing in nothings:
        item["transitions"] = nothing
        assert tasks.main_refused(answer) is False


def test_main_refused_over_the_transitions_of_a_main_session_paused_with_a_reason_of_its_own(
    tool: Tool, hub: HubFake, account: User
) -> None:
    """A pause for model quota, credit or the cost bound after the refused turn names its own reason on the row: only
    then, and for a row an older hub wrote, the served transitions decide."""
    task, _write = working_task(tool, hub, account)
    stopped(hub, task)
    answer = hub.tasks[task]
    item = answer["sessions"][0]
    refusal = ("idle", "model_rate_limit")
    for pause in ("model_quota_exhausted", "credit_exhausted", "budget_exceeded"):
        item["session"] |= {"state": "suspended", "state_reason": pause}
        item["transitions"] = _moves(("working", None), refusal, ("suspended", pause))
        assert tasks.main_refused(answer) is True
        item["transitions"] = _moves(refusal, ("working", None), ("suspended", pause))
        assert tasks.main_refused(answer) is False


def test_a_newer_turn_of_the_main_session_ends_its_refusal_while_a_subagent_holds_a_stop(
    tool: Tool, hub: HubFake, account: User, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The main session's turn was refused once, then it worked again and ended that turn normally; the task still
    names a stop, the one a subagent holds. The newer `working` cancels the older refusal of the main session, so the
    wait is held for the final message of its last turn instead of returning the earlier text as the last one."""
    task, write = working_task(tool, hub, account)
    write("session.output", output("Earlier answer", 1))
    write("session.hook", ACCEPTED)
    stopped(hub, task)  # the task names the subagent's stop
    answer = hub.tasks[task]
    answer["sessions"][0]["session"] |= {"state": "idle", "state_reason": None}
    answer["sessions"][0]["transitions"] = _moves(
        ("working", None), ("idle", "model_rate_limit"), ("working", None), ("idle", None)
    )
    assert tasks.main_refused(answer) is False
    record(hub, task, "blocked", "model_refused")
    queue(hub, task, [[]] * 8)
    clock = clocked(monkeypatch, [])
    waited = tool.run("task", "wait", "--task", task, "--timeout", "4")[1]
    assert (waited["state"], waited["answer"], waited["timed_out"]) == ("idle", "Earlier answer", True)
    assert clock.sleeps > 0
    assert waited["stop"]["continues"] is False


def test_a_continuation_that_is_due_holds_the_wait(
    tool: Tool, hub: HubFake, account: User, monkeypatch: pytest.MonkeyPatch
) -> None:
    """While the platform continues the refused turn by itself the task has not settled: the wait goes on, and names
    the stop with the time of the continuation when its time runs out first."""
    task, _write = working_task(tool, hub, account)
    stopped(hub, task)
    record(hub, task, "blocked", "model_retry", wait_until=RETRY_AT)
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
