"""`task wait` and `task show` name a turn the model provider refused (ADR-4581): its reason, the time of the stop and
whether the platform continues it by itself; a continuation that is due holds the wait, a stop nothing continues
settles it at once. Whether the main session's own last turn was refused is the hub's `main_stop` of the task answer;
the session row and the served transitions decide only in the answer of a hub before that field."""

from __future__ import annotations

from typing import Any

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
    record(hub, task, "needs_decision", "model_refused")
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
    assert (waited["agent_state"], waited["agent_reason"]) == ("question", "model_refused")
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
    record(hub, task, "needs_decision", "model_refused")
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
    record(hub, task, "needs_decision", "model_refused")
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
    record(hub, task, "needs_decision", "model_refused")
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
    record(hub, task, "pending", "github_wait", wait_until=RETRY_AT)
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
    `blocked/model_retry` (a quota wait, an operation that waits for a person) and carries no time of it: the hub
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


CONTINUED = ("blocked", "model_retry", {"wait_until": RETRY_AT})
QUOTA = ("blocked", "quota_wait", {"wait_until": RETRY_AT})
CHOICE = ("needs_decision", "quota_choice", {"wait_until": RETRY_AT})
ENDLESS = ("blocked", "quota_wait", {"wait_until": None})
REFUSED: tuple[str, str, dict[str, object]] = ("needs_decision", "model_refused", {})
SILENT = {"hub_next": "unknown"}


@pytest.mark.parametrize("older", [True, False])
@pytest.mark.parametrize(
    ("reason", "child", "named", "retry_at"),
    [
        ("model_rate_limit", False, CONTINUED, RETRY_AT),
        ("model_rate_limit", False, QUOTA, RETRY_AT),
        ("model_authentication_failed", False, QUOTA, RETRY_AT),
        ("model_authentication_failed", False, ENDLESS, None),
        ("model_billing_error", False, QUOTA, None),
        ("model_rate_limit", False, CHOICE, RETRY_AT),
        ("model_billing_error", False, CHOICE, None),
        ("model_overloaded", False, REFUSED, None),
        ("model_overloaded", True, CONTINUED, RETRY_AT),
        ("model_overloaded", True, REFUSED, None),
    ],
)
def test_diagnose_show_and_wait_give_one_answer_about_a_refused_turn(
    tool: Tool,
    hub: HubFake,
    account: User,
    monkeypatch: pytest.MonkeyPatch,
    *,
    older: bool,
    reason: str,
    child: bool,
    named: tuple[str, str, dict[str, object]],
    retry_at: str | None,
) -> None:
    """Whether a refused turn goes on by itself is decided once (`provider_stop`), with the reply of a hub before the
    fields `retry_at`, `main_stop` and `hub_next` (`older`) as well: `diagnose` never says that the task continues while
    `task show` denies it and `task wait` settles. `child`: a subagent's turn was refused and the task's own row names
    no stop."""
    task, _write = working_task(tool, hub, account)
    stopped(hub, task, reason)
    answer: dict[str, Any] = hub.tasks[task]
    if child:
        answer["task"]["state_reason"] = None
        answer["sessions"][0]["session"]["state_reason"] = None
        answer["sessions"].append({"session": {"state": "idle", "state_reason": reason}, "transitions": []})
    category, cause, fields = named
    continues = retry_at is not None
    step = {} if older else {"hub_next": "continues" if continues else "person"}
    record(hub, task, category, cause, since=STOPPED_AT, **fields, **step)
    if not older:
        due = RETRY_AT if cause == "model_retry" else None
        answer |= {"retry_at": due, "main_stop": None if child else reason}
    queue(hub, task, [[]])
    clock = clocked(monkeypatch, [])
    told = {"reason": reason, "at": STOPPED_AT, "retry_at": retry_at, "continues": continues}
    assert tool.run("task", "show", "--task", task)[1]["stop"] == told
    waited = tool.run("task", "wait", "--task", task, "--timeout", "4")[1]
    assert (waited["stop"], waited["timed_out"], clock.sleeps > 0) == (told, continues, continues)
    found = tool.run("diagnose", "--task", task)[1]["findings"][-1]
    assert (found["reason"], found["cause"], found.get("retry_at")) == (
        "task_continues" if continues else "task_needs_person",
        reason,
        retry_at,
    )


@pytest.mark.parametrize(
    ("child", "category", "cause", "fields", "finding"),
    [
        (False, "blocked", "model_retry", {"wait_until": RETRY_AT, **SILENT}, "task_unknown"),
        (True, "blocked", "model_retry", {"wait_until": RETRY_AT, **SILENT}, "task_unknown"),
        (False, "blocked", "quota_wait", {"wait_until": RETRY_AT, **SILENT}, "task_unknown"),
        (False, "needs_decision", "quota_choice", {"wait_until": RETRY_AT, **SILENT}, "task_unknown"),
        (False, "pending", "github_wait", SILENT, "task_unknown"),
        (False, "blocked", "pulls_unheard", SILENT, "pulls_unheard"),
        (False, "blocked", "pulls_unheard", {}, "pulls_unheard"),  # a hub before `hub_next`
    ],
)
def test_a_refused_turn_behind_a_silent_computer_is_unknown_to_all_three_commands(
    tool: Tool,
    hub: HubFake,
    account: User,
    monkeypatch: pytest.MonkeyPatch,
    *,
    child: bool,
    category: str,
    cause: str,
    fields: dict[str, object],
    finding: str,
) -> None:
    """KONZEPT E-106 point 4: nobody knows whether the turn goes on, so `task show` neither says so nor denies it,
    `task wait` does not settle for it, and `diagnose` names what is unknown."""
    task, _write = working_task(tool, hub, account)
    stopped(hub, task)
    answer: dict[str, Any] = hub.tasks[task]
    if child:
        answer["task"]["state_reason"] = None
        answer["sessions"][0]["session"]["state_reason"] = None
        answer["sessions"].append({"session": {"state": "idle", "state_reason": "model_rate_limit"}, "transitions": []})
    answer |= {"retry_at": RETRY_AT, "main_stop": None if child else "model_rate_limit"}
    record(hub, task, category, cause, since=STOPPED_AT, **fields)
    queue(hub, task, [[]])
    clock = clocked(monkeypatch, [])
    told = {"reason": "model_rate_limit", "at": STOPPED_AT, "retry_at": None, "continues": None}
    assert tool.run("task", "show", "--task", task)[1]["stop"] == told
    waited = tool.run("task", "wait", "--task", task, "--timeout", "4")[1]
    assert (waited["stop"], waited["timed_out"], clock.sleeps > 0) == (told, True, True)
    assert tool.run("diagnose", "--task", task)[1]["findings"][-1]["reason"] == finding


@pytest.mark.parametrize(
    ("reason", "cause"), [("model_billing_error", "quota_wait"), ("model_rate_limit", "model_access_missing")]
)
def test_a_stop_only_a_person_ends_stays_one_while_a_computer_is_silent(
    tool: Tool, hub: HubFake, account: User, monkeypatch: pytest.MonkeyPatch, *, reason: str, cause: str
) -> None:
    """Missing credit and a missing access do not depend on the silent computer: the wait settles for a person."""
    task, _write = working_task(tool, hub, account)
    stopped(hub, task, reason)
    hub.tasks[task] |= {"retry_at": None, "main_stop": reason}
    record(hub, task, "blocked", cause, wait_until=RETRY_AT, **SILENT)
    queue(hub, task, [[]])
    clocked(monkeypatch, [])
    waited = tool.run("task", "wait", "--task", task, "--timeout", "4")[1]
    told = {"reason": reason, "at": STOPPED_AT, "retry_at": None, "continues": False}
    assert (waited["stop"], waited["timed_out"]) == (told, False)
    assert tool.run("diagnose", "--task", task)[1]["findings"][-1]["reason"] == "task_needs_person"


def test_the_stop_of_a_subagent_the_row_of_the_task_does_not_name(tool: Tool, hub: HubFake, account: User) -> None:
    """Its time is the record's, else the one the hub serves for the task, and a class no session names stays null. An
    ended task and a record of another task name no stop."""
    task, _write = working_task(tool, hub, account)
    answer: dict[str, Any] = hub.tasks[task]
    answer["task"] |= {"state": "idle", "state_reason": None, "state_at": STOPPED_AT}
    answer["sessions"] = ["no row", {"session": None}]
    told = {"reason": None, "at": STOPPED_AT, "retry_at": RETRY_AT, "continues": True}
    record(hub, task, "blocked", "model_retry", wait_until=RETRY_AT)  # without `since`: the task's own time
    assert tasks.provider_stop(answer) == told
    record(hub, task, "blocked", "model_retry")
    assert tasks.provider_stop(answer) == {**told, "retry_at": None, "continues": False}
    answer["retry_at"] = RETRY_AT
    assert tasks.provider_stop(answer) == told
    answer["attention"]["task_id"] = "other"
    assert tasks.provider_stop(answer) is None
    record(hub, task, "blocked", "model_retry", wait_until=RETRY_AT)
    for state in ("closed", "failed"):
        answer["task"]["state"] = state
        assert tasks.provider_stop(answer) is None


EARLIER, LATER = "01930099-0000-7000-8000-00000000000a", "01930099-0000-7000-8000-00000000000b"


def _siblings(hub: HubFake, task: str, *classes: str | None) -> dict[str, Any]:
    """The answer of an open task whose own row names no stop, with two subagents whose rows name `classes`."""
    answer: dict[str, Any] = hub.tasks[task]
    answer["task"] |= {"state": "idle", "state_reason": None, "state_at": STOPPED_AT}
    answer["sessions"][0]["session"]["state_reason"] = None
    for session, reason in zip((EARLIER, LATER), classes, strict=True):
        answer["sessions"].append({"session": {"session_id": session, "state": "idle", "state_reason": reason}})
    answer["main_stop"] = None
    return answer


def _waits(*sessions: str | None) -> list[dict[str, str | None]]:
    """The waits of a task: a test of the earlier subagent, and the continuation of each of `sessions`."""
    retried = [{"cause": "model_retry", "session_id": session} for session in sessions]
    return [{"cause": "test_vm", "session_id": EARLIER}, *retried]


@pytest.mark.parametrize(
    ("classes", "waiting", "reason"),
    [
        (("model_billing_error", "model_rate_limit"), [LATER], "model_rate_limit"),
        (("model_overloaded", "model_rate_limit"), [LATER], "model_rate_limit"),
        (("model_rate_limit", "model_rate_limit"), [EARLIER, LATER], "model_rate_limit"),
        (("model_overloaded", "model_rate_limit"), [EARLIER, LATER], None),
        (("model_overloaded", None), [LATER], None),  # its row names no class: a sibling's is not its own
        (("model_overloaded", "model_rate_limit"), [None], None),
        # no wait names the continuation, as from an older hub: want of credit is never continued
        (("model_billing_error", "model_rate_limit"), [], "model_rate_limit"),
        (("model_overloaded", "model_rate_limit"), [], None),
        (("model_billing_error", None), [], None),
    ],
)
def test_the_class_of_a_stop_is_the_one_of_the_session_that_is_continued(
    tool: Tool,
    hub: HubFake,
    account: User,
    *,
    classes: tuple[str | None, str | None],
    waiting: list[str | None],
    reason: str | None,
) -> None:
    """The time of a continuation is never paired with the class of a sibling, whichever comes first in the tree, and
    also not on a task that is `pending` for the continuation alone."""
    task, _write = working_task(tool, hub, account)
    answer = _siblings(hub, task, *classes)
    answer["task"]["waits"] = _waits(*waiting)
    record(hub, task, "blocked", "model_retry", since=STOPPED_AT, wait_until=RETRY_AT)
    told = {"reason": reason, "at": STOPPED_AT, "retry_at": RETRY_AT, "continues": True}
    assert tasks.provider_stop(answer) == told
    answer["task"] |= {"state": "pending", "state_reason": "model_retry"}
    assert tasks.provider_stop(answer) == told


def test_the_class_of_a_stop_beside_a_refused_main_session(tool: Tool, hub: HubFake, account: User) -> None:
    """The hub names the class of the main session in `main_stop`, whatever its row says: it counts when that session
    is the one continued. Of a stop nothing continues every class counts, and two of them leave it open."""
    task, _write = working_task(tool, hub, account)
    answer = _siblings(hub, task, "model_rate_limit", None)
    answer["main_stop"] = "model_overloaded"
    record(hub, task, "blocked", "model_retry", since=STOPPED_AT, wait_until=RETRY_AT)

    def named() -> object:
        found = tasks.provider_stop(answer)
        assert found is not None
        return found["reason"]

    for session, reason in ((EARLIER, "model_rate_limit"), (answer["task"]["main_session_id"], "model_overloaded")):
        answer["task"]["waits"] = _waits(session)
        assert named() == reason
    record(hub, task, "needs_decision", "model_refused", since=STOPPED_AT)
    assert named() is None
    answer["main_stop"] = None
    assert named() == "model_rate_limit"
    answer["sessions"][1]["session"]["state_reason"] = "model_billing_error"
    assert named() == "model_billing_error"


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
    # a hub before ADR-4759 stored the wait in `working`: it continues all the same
    for category in ("pending", "working"):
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
    """A pause for model quota, credit or the cost bound after the refused turn names its own reason on the row: in an
    answer of a hub before `main_stop` the served transitions then decide."""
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


CYCLES = [("suspended", None), ("resuming", None), ("idle", None)] * 35
"""35 pauses and resumes without a turn after the refused one: more entries than the 100 the hub serves of a session."""
PAUSED = [
    ("suspended", "model_quota_exhausted"),
    ("suspended", "credit_exhausted"),
    ("suspended", "budget_exceeded"),
]
"""A main session paused with a reason of its own after the refused turn: its row names the reason of the pause."""
HIDDEN = [*PAUSED, ("resuming", "platform_wake"), ("idle", None)]
"""The states of a main session whose row does not name the refusal of its last turn while that refusal still holds: a
pause or a wake with a reason of its own, and a resting row that a hub process before the kept reason wrote."""


def _hidden(hub: HubFake, task: str, state: str, reason: str | None) -> dict[str, Any]:
    """The answer of a task whose main session's turn was refused, that was then suspended and resumed 35 times
    without a turn and is now in `state` with `reason`: the row names that reason, and the served transitions, the
    newest 100, no longer hold the refusal. The answer, without a `main_stop`."""
    stopped(hub, task)
    answer: dict[str, Any] = hub.tasks[task]
    item = answer["sessions"][0]
    item["session"] |= {"state": state, "state_reason": reason}
    served = [*CYCLES, (state, reason)][-100:]
    item["transitions"] = [
        {"seq": seq, "state": step, "reason": why, "at": STOPPED_AT, "received_at": STOPPED_AT}
        for seq, (step, why) in enumerate(served, start=8)
    ]
    assert len(item["transitions"]) == 100
    assert not any(move["reason"] in tasks.MODEL_STOPS for move in item["transitions"])
    return answer


@pytest.mark.parametrize(("state", "reason"), [*PAUSED, ("idle", None)])
def test_a_stop_the_row_and_the_served_transitions_no_longer_name_settles_at_once_by_the_hubs_main_stop(
    tool: Tool, hub: HubFake, account: User, monkeypatch: pytest.MonkeyPatch, *, state: str, reason: str | None
) -> None:
    """The main session's turn was refused, then the session was suspended and resumed 35 times without a turn and
    is now paused for a reason of its own (model quota, credit, the cost bound), or rests with a row that names no
    reason: the row does not name the refusal, and the 100 transitions the hub serves no longer hold it. The hub says
    in `main_stop` that the last turn of the main session was refused, and the wait returns at once with the stop."""
    task, write = working_task(tool, hub, account)
    write("session.output", output("Earlier answer", 1))
    write("session.hook", ACCEPTED)
    answer = _hidden(hub, task, state, reason)
    assert tasks.main_refused(answer) is False  # the row and the served transitions alone do not say it
    answer["main_stop"] = "model_rate_limit"
    assert tasks.main_refused(answer) is True
    record(hub, task, "needs_decision", "model_refused")
    queue(hub, task, [[]])
    clock = clocked(monkeypatch, [])
    waited = tool.run("task", "wait", "--task", task)[1]
    assert (waited["state"], waited["timed_out"], clock.sleeps) == ("idle", False, 0)
    assert waited["stop"] == {"reason": "model_rate_limit", "at": STOPPED_AT, "retry_at": None, "continues": False}


def test_the_same_stop_of_a_resting_main_session_holds_the_wait_in_the_answer_of_a_hub_before_main_stop(
    tool: Tool, hub: HubFake, account: User, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Against a hub before the field the row and the served transitions are all there is. A resting main session
    whose row names no reason (written before the hub kept the stop on it) and whose refusal is older than the served
    transitions is taken for one whose turn ended normally: the wait is held for the final message and answers
    `timed_out` true. A suspended main session never holds the wait, with or without the field: no final message
    comes from it (`NO_FINAL_STATES`)."""
    task, write = working_task(tool, hub, account)
    write("session.output", output("Earlier answer", 1))
    write("session.hook", ACCEPTED)
    answer = _hidden(hub, task, "idle", None)
    assert "main_stop" not in answer
    assert tasks.main_refused(answer) is False
    record(hub, task, "needs_decision", "model_refused")
    queue(hub, task, [[]] * 8)
    clock = clocked(monkeypatch, [])
    waited = tool.run("task", "wait", "--task", task, "--timeout", "4")[1]
    assert (waited["state"], waited["answer"], waited["timed_out"]) == ("idle", "Earlier answer", True)
    assert clock.sleeps > 0


def test_main_refused_takes_the_hubs_main_stop_alone_when_the_answer_carries_it(
    tool: Tool, hub: HubFake, account: User
) -> None:
    """An answer with `main_stop` is decided by it: a class of the refusal is yes, also without a row or a served
    transition that names it and without the main session among the served sessions; null is no, also when the row or
    the transitions name a stop (the hub read the whole history, and a later turn worked); a value that is no class of
    a refusal is no."""
    task, _write = working_task(tool, hub, account)
    answer: dict[str, Any] = hub.tasks[task]
    for state, pause in HIDDEN:
        assert _hidden(hub, task, state, pause) is answer
        answer.pop("main_stop", None)
        assert tasks.main_refused(answer) is False
        for reason in tasks.MODEL_STOPS:
            answer["main_stop"] = reason
            assert tasks.main_refused(answer) is True
            assert tasks.main_refused({**answer, "sessions": []}) is True
            assert tasks.main_refused({**answer, "sessions": None}) is True
    # null wins over a row and over transitions that name a stop
    stopped(hub, task)
    item = hub.tasks[task]["sessions"][0]
    item["transitions"] = _moves(("working", None), ("idle", "model_rate_limit"))
    del answer["main_stop"]
    assert tasks.main_refused(answer) is True  # the older hub: the row decides
    answer["main_stop"] = None
    assert tasks.main_refused(answer) is False
    item["session"] |= {"state": "idle", "state_reason": None}
    assert tasks.main_refused(answer) is False
    del answer["main_stop"]
    assert tasks.main_refused(answer) is True  # the older hub: the served transitions decide
    nothings: list[object] = ["model_quota_exhausted", "", 7, True, [], {}]
    for nothing in nothings:
        answer["main_stop"] = nothing
        assert tasks.main_refused(answer) is False


def test_a_null_main_stop_holds_the_wait_for_the_final_message_of_the_main_turn(
    tool: Tool, hub: HubFake, account: User, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The task names the stop of a subagent, and the hub says that the main session's last turn was not refused: the
    final message of that turn is waited for as for every turn."""
    task, write = working_task(tool, hub, account)
    write("session.output", output("Earlier answer", 1))
    write("session.hook", ACCEPTED)
    stopped(hub, task)  # the task names the subagent's stop
    answer = hub.tasks[task]
    answer["sessions"][0]["session"] |= {"state": "idle", "state_reason": None}
    answer["main_stop"] = None
    record(hub, task, "needs_decision", "model_refused")
    queue(hub, task, [[]] * 8)
    clock = clocked(monkeypatch, [])
    waited = tool.run("task", "wait", "--task", task, "--timeout", "4")[1]
    assert (waited["state"], waited["answer"], waited["timed_out"]) == ("idle", "Earlier answer", True)
    assert clock.sleeps > 0
    assert waited["stop"]["continues"] is False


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
    record(hub, task, "needs_decision", "model_refused")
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


def test_a_repair_that_waits_for_its_place_has_not_settled(
    tool: Tool, hub: HubFake, account: User, monkeypatch: pytest.MonkeyPatch
) -> None:
    """ADR-5456: the hub starts the task once a place is free; a wait for it goes on and names the reason."""
    task, _write = working_task(tool, hub, account)
    hub.tasks[task]["task"] |= {"state": "idle", "state_reason": None}
    record(hub, task, "pending", "repair_place")
    queue(hub, task, [[]] * 8)
    clocked(monkeypatch, [])
    waited = tool.run("task", "wait", "--task", task, "--timeout", "4")[1]
    assert (waited["state"], waited["timed_out"]) == ("idle", True)
    assert (waited["agent_state"], waited["agent_reason"]) == ("waits", "repair_place")


def _refused_and_unanswered(tool: Tool, hub: HubFake, account: User, reason: str = "model_rate_limit") -> str:
    """A task whose main session's last turn was refused (`state_reason` of the task and `main_stop` of the answer),
    with an earlier text and an accepted prompt whose final message never came: a wait that read the turn as ended
    normally would be held for that message."""
    task, write = working_task(tool, hub, account)
    write("session.output", output("Earlier answer", 1))
    write("session.hook", ACCEPTED)
    stopped(hub, task, reason)
    hub.tasks[task]["main_stop"] = reason
    return task


@pytest.mark.parametrize("reason", ["wake_pending", "wake_unknown"])
def test_a_refused_main_turn_whose_agent_is_being_woken_keeps_the_wait_going(
    tool: Tool, hub: HubFake, account: User, monkeypatch: pytest.MonkeyPatch, reason: str
) -> None:
    """The main session's turn was refused, nothing continues it, and a step of the task ended meanwhile: the hub wakes
    the agent for it (ADR-4685). `main_refused` alone would settle the wait at once; `being_woken` wins, since the next
    turn follows by itself. The wait goes on and names both the stop and the wait for the wake."""
    task = _refused_and_unanswered(tool, hub, account)
    record(hub, task, "blocked", reason)
    answer = hub.tasks[task]
    assert (tasks.main_refused(answer), tasks.being_woken(answer)) == (True, True)
    queue(hub, task, [[]] * 8)
    clock = clocked(monkeypatch, [])
    waited = tool.run("task", "wait", "--task", task, "--timeout", "4")[1]
    assert (waited["state"], waited["reason"], waited["timed_out"]) == ("idle", "model_rate_limit", True)
    assert clock.sleeps > 0
    assert waited["stop"] == {"reason": "model_rate_limit", "at": STOPPED_AT, "retry_at": None, "continues": False}
    assert (waited["agent_state"], waited["agent_reason"]) == ("paused", reason)


def test_a_refused_main_turn_whose_wake_the_hub_gave_up_settles_the_wait_at_once(
    tool: Tool, hub: HubFake, account: User, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The same task once the hub gave the wake up (`wake_undelivered`): nothing follows by itself any more, and the
    refused turn has no final message, so the wait returns at once instead of waiting the grace for one."""
    task = _refused_and_unanswered(tool, hub, account)
    record(hub, task, "blocked", "wake_undelivered")
    answer = hub.tasks[task]
    assert (tasks.main_refused(answer), tasks.being_woken(answer)) == (True, False)
    queue(hub, task, [[]])
    clock = clocked(monkeypatch, [])
    waited = tool.run("task", "wait", "--task", task)[1]
    assert (waited["state"], waited["timed_out"], clock.sleeps) == ("idle", False, 0)
    assert waited["stop"] == {"reason": "model_rate_limit", "at": STOPPED_AT, "retry_at": None, "continues": False}
    assert (waited["agent_state"], waited["agent_reason"]) == ("failed", "wake_undelivered")


@pytest.mark.parametrize("reason", ["wake_pending", "wake_unknown"])
def test_a_woken_turn_that_is_refused_again_settles_the_wait_at_once(
    tool: Tool, hub: HubFake, account: User, monkeypatch: pytest.MonkeyPatch, reason: str
) -> None:
    """The wake is delivered: the woken turn works, and the model provider refuses it as well. The wake record is
    gone with the turn, so the wait settles with the poll that reads the new stop, without a grace for a final message
    of the refused turn."""
    task = _refused_and_unanswered(tool, hub, account)
    record(hub, task, "blocked", reason)

    def woken() -> None:
        hub.tasks[task]["task"] |= {"state": "working", "state_reason": None}
        hub.tasks[task]["sessions"][0]["session"] |= {"state": "working", "state_reason": None}
        hub.tasks[task]["main_stop"] = None
        record(hub, task, "working", "working")

    def refused_again() -> None:
        stopped(hub, task, "model_overloaded")
        hub.tasks[task]["main_stop"] = "model_overloaded"
        record(hub, task, "needs_decision", "model_refused")

    queue(hub, task, [[]] * 8)
    clock = clocked(monkeypatch, [woken, refused_again])
    waited = tool.run("task", "wait", "--task", task, "--timeout", "60")[1]
    assert (waited["state"], waited["reason"], waited["timed_out"]) == ("idle", "model_overloaded", False)
    assert clock.sleeps == 2  # one poll per step, and none after the refusal of the woken turn
    assert waited["stop"] == {"reason": "model_overloaded", "at": STOPPED_AT, "retry_at": None, "continues": False}
    assert (waited["agent_state"], waited["agent_reason"]) == ("question", "model_refused")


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
