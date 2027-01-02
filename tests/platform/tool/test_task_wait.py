"""`task wait` against the hub double: it follows the task's chat until the task no longer works or the time is up and
answers once with the state, the last answer, the pull requests and the position for `task follow`."""

from __future__ import annotations

from collections.abc import Callable
from types import SimpleNamespace

import pytest

from agent_platform import tasks
from agent_runner.crypto.ids import uuid7

from .conftest import Tool
from .fakes import sessions as fake_sessions
from .fakes.sessions import add_session, device_event, state_of
from .hubfake import HubFake, User
from .seeding import assign_device, new_task

PR_7 = "https://github.com/acme/app/pull/7"
PR_9 = "https://github.com/acme/lib.js/pull/9"


class Clock:
    """A clock for `tasks.time`: each sleep moves it on and runs the next scripted step, if any."""

    def __init__(self, steps: list[Callable[[], None]]) -> None:
        self.now = 0.0
        self.steps = steps
        self.sleeps = 0

    def monotonic(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.sleeps += 1
        self.now += seconds
        if self.steps:
            self.steps.pop(0)()


def clocked(monkeypatch: pytest.MonkeyPatch, steps: list[Callable[[], None]]) -> Clock:
    clock = Clock(steps)
    monkeypatch.setattr(tasks, "time", SimpleNamespace(monotonic=clock.monotonic, sleep=clock.sleep, time=lambda: 0.0))
    return clock


def working_task(
    tool: Tool, hub: HubFake, account: User, text: str = "Fix the login bug"
) -> tuple[str, Callable[..., int]]:
    """A working task with its main session (among the sessions of `GET /v1/tasks/{task}`) and a writer of the
    session's events (`session=` writes another session's)."""
    _org, wg, device = assign_device(tool, hub, account)
    task = new_task(tool, wg, text)
    session = add_session(hub, task, device=device)
    hub.tasks[task]["task"] |= {"state": "working", "main_session_id": session}
    hub.tasks[task]["sessions"].append({"session": state_of(hub).rows[session], "transitions": []})

    def write(kind: str, body: object, **extra: str) -> int:
        place = {"wg": wg, "task": task, "session": session, **extra}
        stored = device_event(hub, account, device, kind, body, **place)
        return int(stored["scope_seq"])

    return task, write


def test_wait_returns_once_the_task_is_done(
    tool: Tool, hub: HubFake, account: User, monkeypatch: pytest.MonkeyPatch
) -> None:
    task, write = working_task(tool, hub, account, f"Review {PR_9} please")
    last: list[int] = []

    def progress() -> None:
        write("session.output", {"message_id": "m1", "role": "assistant", "text": "Working on it", "turn": 1})

    def done() -> None:
        result = {"operation_id": uuid7(), "status": "succeeded", "result": {"url": PR_7}}
        write("operation.result", result, ref=uuid7())
        write("session.tool", {"tool_use_id": "t1", "name": "x", "input": f"see {PR_7}/files and {PR_9}"})
        text = f"Done: {PR_7}\n" + "x" * 5000
        last.append(write("session.output", {"message_id": "m2", "role": "assistant", "text": text, "turn": 2}))
        hub.tasks[task]["task"]["state"] = "idle"

    queue(hub, task, [[]])
    clock = clocked(monkeypatch, [progress, lambda: None, done])
    code, waited = tool.run("task", "wait", "--task", task)
    assert code == 0, waited
    assert (waited["ok"], waited["state"], waited["timed_out"], clock.sleeps) == (True, "idle", False, 3)
    assert waited["answer"] == (f"Done: {PR_7}\n" + "x" * 5000)[: tasks.ANSWER_MAX]
    assert len(waited["answer"]) == tasks.ANSWER_MAX
    # the prompt's address does not count; each address once, in the order the task named them
    assert waited["pull_requests"] == [PR_7, PR_9]
    assert waited["next_after"] == last[0]
    assert "reason" not in waited
    # `task follow` goes on from there
    assert tool.run("task", "follow", "--task", task, "--after", str(last[0]), "--wait", "0")[1]["events"] == []


@pytest.mark.parametrize("before", [None, "2026-11-07T12:00:00.000Z"])
def test_wait_says_up_to_when_the_tool_records_are_gone(
    tool: Tool, hub: HubFake, account: User, monkeypatch: pytest.MonkeyPatch, before: str | None
) -> None:
    """ADR-3022: an address only a removed tool record named is missing in `pull_requests`, and the answer says so."""
    task, write = working_task(tool, hub, account)
    write("session.output", {"message_id": "m1", "role": "assistant", "text": f"Done: {PR_7}", "turn": 1})
    hub.tasks[task]["task"]["state"] = "failed"
    hub.tasks[task]["contents_expired_before"] = before
    clocked(monkeypatch, [])
    code, waited = tool.run("task", "wait", "--task", task)
    assert code == 0, waited
    assert (waited["pull_requests"], waited["contents_expired_before"]) == ([PR_7], before)


@pytest.mark.parametrize("used_up", [False, True])
def test_wait_says_beside_a_failure_that_the_wakes_are_used_up(
    tool: Tool, hub: HubFake, account: User, monkeypatch: pytest.MonkeyPatch, used_up: bool
) -> None:
    """ADR-1517 section 10, as `task show` and `task list` say it. Red before: `task wait` named the failure alone."""
    task, _write = working_task(tool, hub, account)
    answer = hub.tasks[task]
    answer["task"]["state"] = "failed"
    record = {"task_id": task, "category": "blocked", "reason": "session_failed", "ref_id": None}
    served = hub.served(answer["task"], record)
    answer["attention"] = {**served, **({"pulls_unfinished": True} if used_up else {})}
    clocked(monkeypatch, [])
    code, waited = tool.run("task", "wait", "--task", task)
    assert code == 0, waited
    assert (waited["state"], waited["agent_reason"]) == ("failed", "session_failed")
    assert waited.get("pulls_unfinished") is (True if used_up else None)


def test_wait_ends_when_the_time_is_up(
    tool: Tool, hub: HubFake, account: User, monkeypatch: pytest.MonkeyPatch
) -> None:
    task, _write = working_task(tool, hub, account)
    clock = clocked(monkeypatch, [])
    code, waited = tool.run("task", "wait", "--task", task, "--timeout", "7")
    assert code == 0, waited
    assert (waited["state"], waited["timed_out"], waited["answer"], waited["pull_requests"]) == (
        "working",
        True,
        None,
        [],
    )
    assert clock.now == 7
    assert clock.sleeps == 4  # 2 + 2 + 2 + 1 seconds
    assert waited["next_after"] == 2
    # 0 looks once
    assert tool.run("task", "wait", "--task", task, "--timeout", "0")[1]["timed_out"] is True
    assert clock.sleeps == 4
    for value in ("-1", str(tasks.WAIT_MAX_S + 1)):
        assert tool.run("task", "wait", "--task", task, "--timeout", value)[1]["error"] == "invalid_argument"
    assert tool.run("task", "wait", "--task", "x")[1]["error"] == "invalid_argument"


def test_wait_reports_a_failed_task_with_its_reason(
    tool: Tool, hub: HubFake, account: User, monkeypatch: pytest.MonkeyPatch
) -> None:
    task, write = working_task(tool, hub, account)

    def failed() -> None:
        write("session.error", {"code": "gateway_route"})
        hub.tasks[task]["task"] |= {"state": "failed", "state_reason": "model_access"}

    clocked(monkeypatch, [failed])
    code, waited = tool.run("task", "wait", "--task", task, "--timeout", "60")
    assert code == 0, waited
    assert (waited["state"], waited["reason"], waited["timed_out"], waited["answer"]) == (
        "failed",
        "model_access",
        False,
        None,
    )


@pytest.mark.parametrize("state", ["closed", "waiting"])
def test_wait_returns_at_once_for_a_task_that_no_longer_works(
    tool: Tool, hub: HubFake, account: User, monkeypatch: pytest.MonkeyPatch, state: str
) -> None:
    task, _write = working_task(tool, hub, account)
    hub.tasks[task]["task"]["state"] = state
    reads = queue(hub, task, [[]])
    clock = clocked(monkeypatch, [])
    waited = tool.run("task", "wait", "--task", task)[1]
    assert (waited["state"], waited["timed_out"], waited["prompt_pending"], clock.sleeps) == (state, False, False, 0)
    assert len(reads) == (1 if state == "waiting" else 0)  # a closed task has no live session: its queue is not read


def queued(event: str, state: str = "waiting") -> dict[str, object]:
    """One row of `GET /v1/tasks/{task}/queue`."""
    return {
        "event_id": event,
        "author_id": "01930001-0000-7000-8000-000000000001",
        "via_agent": False,
        "state": state,
        "scope_seq": 9,
        "received_at": "2026-12-03T10:14:59.000Z",
        "session_id": "01930002-0000-7000-8000-000000000001",
        "device_id": "01930003-0000-7000-8000-000000000001",
    }


def queue(hub: HubFake, task: str, answers: list[list[dict[str, object]]]) -> list[int]:
    """The task's queue answered by the hub double, one list of prompts per read (the last one stays); the reads."""
    reads: list[int] = []

    def answer(_body: object, _request: object) -> tuple[int, dict[str, object]]:
        reads.append(1)
        prompts = answers.pop(0) if len(answers) > 1 else answers[0]
        return 200, {"prompts": prompts, "withdrawals": []}

    hub.hooks[("GET", f"/v1/tasks/{task}/queue")] = answer
    return reads


def test_wait_does_not_take_an_earlier_answer_for_the_answer_to_a_waiting_prompt(
    tool: Tool, hub: HubFake, account: User, monkeypatch: pytest.MonkeyPatch
) -> None:
    """2026-12-03: a prompt to an idle task waited 25 minutes for its session while `task wait` returned at once with
    the answer to the prompt before, which the orchestrator read as the new answer."""
    task, write = working_task(tool, hub, account)
    write("session.output", {"message_id": "m1", "role": "assistant", "text": "First answer", "turn": 1})
    hub.tasks[task]["task"]["state"] = "idle"
    reads = queue(hub, task, [[queued("01930004-0000-7000-8000-000000000001")], []])

    def answered() -> None:
        write("session.output", {"message_id": "m2", "role": "assistant", "text": "Second answer", "turn": 2})

    clock = clocked(monkeypatch, [answered])
    waited = tool.run("task", "wait", "--task", task, "--timeout", "60")[1]
    assert (waited["answer"], waited["timed_out"], waited["prompt_pending"], clock.sleeps) == (
        "Second answer",
        False,
        False,
        1,
    )
    assert len(reads) == 2  # waiting while the prompt was in the queue, settled once it had left it


def test_a_prompt_delivered_between_the_reads_is_waited_for(
    tool: Tool, hub: HubFake, account: User, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The task row read `idle` while the prompt still waited; the device delivered it before the queue was read (the
    queue is empty, the task `working`): the row read again after the queue shows it, so the wait goes on."""
    task, write = working_task(tool, hub, account)
    write("session.output", {"message_id": "m1", "role": "assistant", "text": "First answer", "turn": 1})
    hub.tasks[task]["task"]["state"] = "idle"
    delivered: list[int] = []

    def answer(_body: object, _request: object) -> tuple[int, dict[str, object]]:
        if not delivered:
            delivered.append(1)
            hub.tasks[task]["task"]["state"] = "working"  # delivered just now, in the same hub transaction
        return 200, {"prompts": [], "withdrawals": []}

    hub.hooks[("GET", f"/v1/tasks/{task}/queue")] = answer

    def answered() -> None:
        write("session.output", {"message_id": "m2", "role": "assistant", "text": "Second answer", "turn": 2})
        hub.tasks[task]["task"]["state"] = "idle"

    clock = clocked(monkeypatch, [answered])
    waited = tool.run("task", "wait", "--task", task, "--timeout", "60")[1]
    assert (waited["answer"], waited["timed_out"], waited["prompt_pending"], clock.sleeps) == (
        "Second answer",
        False,
        False,
        1,
    )


@pytest.mark.parametrize("state", ["waiting", "waiting_for_device", "withdrawing"])
def test_wait_marks_an_earlier_answer_when_the_time_runs_out(
    tool: Tool, hub: HubFake, account: User, monkeypatch: pytest.MonkeyPatch, state: str
) -> None:
    """Any prompt in the queue holds the wait - also one whose withdrawal may still end too late."""
    task, write = working_task(tool, hub, account)
    write("session.output", {"message_id": "m1", "role": "assistant", "text": "First answer", "turn": 1})
    hub.tasks[task]["task"]["state"] = "idle"
    queue(hub, task, [[queued("01930004-0000-7000-8000-000000000001", state)]])
    clocked(monkeypatch, [])
    waited = tool.run("task", "wait", "--task", task, "--timeout", "4")[1]
    assert (waited["answer"], waited["timed_out"], waited["prompt_pending"]) == ("First answer", True, True)


def test_a_failed_task_is_not_held_by_its_prompts(
    tool: Tool, hub: HubFake, account: User, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A failed task keeps its undelivered prompts for "Retry", outside the queue; its state says so."""
    task, _write = working_task(tool, hub, account)
    hub.tasks[task]["task"] |= {"state": "failed", "state_reason": "stalled"}
    reads = queue(hub, task, [[queued("01930004-0000-7000-8000-000000000001")]])
    clock = clocked(monkeypatch, [])
    waited = tool.run("task", "wait", "--task", task)[1]
    assert (waited["state"], waited["prompt_pending"], clock.sleeps, reads) == ("failed", False, 0, [])


QUESTION = "Shall I merge pull request 7?"
REVIEW = "Review of pull request 7: no defect."


def stamped(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """The time of the next device event (`fakes.sessions.now_ms_text`), set by the test."""
    stamp = ["2026-12-14T15:00:00.000Z"]
    monkeypatch.setattr(fake_sessions, "now_ms_text", lambda: stamp[0])
    return stamp


def subagent(hub: HubFake, task: str) -> str:
    """A subagent of the task's main session, among the sessions of `GET /v1/tasks/{task}`."""
    child = add_session(hub, task)
    state_of(hub).rows[child] |= {"parent_session_id": hub.tasks[task]["task"]["main_session_id"], "depth": 1}
    hub.tasks[task]["sessions"].append({"session": state_of(hub).rows[child], "transitions": []})
    return child


ACCEPTED = {"event": "UserPromptSubmit", "decision": "allow"}
"""The hook the guest journals with every accepted prompt, in the transaction of its `prompt_accepted`."""


def last_turn(hub: HubFake, task: str, started: str, ended: str) -> None:
    """The main session's transitions, at the device's clock: its last turn from `started` (`working`) to `ended`
    (`idle`). The wait no longer reads them; they stay so that a turn boundary taken from a clock would show."""
    steps = [("ready", "2026-12-14T14:59:00.000Z"), ("working", started), ("idle", ended)]
    hub.tasks[task]["sessions"][0]["transitions"] = [
        {"seq": seq, "state": state, "reason": None, "at": at, "received_at": at}
        for seq, (state, at) in enumerate(steps, start=1)
    ]


def output(text: str, turn: int, stop: str | None = None) -> dict[str, object]:
    """A `session.output` body as the guest writes it (`stop`: the model's `stop_reason`, left out when None)."""
    message = "".join(character for character in text if character.isalnum())[:16]
    body: dict[str, object] = {"message_id": f"m{turn}-{message}", "role": "assistant", "text": text, "turn": turn}
    return body if stop is None else {**body, "stop_reason": stop}


def test_the_answer_is_the_main_sessions_output_never_a_subagents(
    tool: Tool, hub: HubFake, account: User, monkeypatch: pytest.MonkeyPatch
) -> None:
    """2026-12-14 (task 01a27503): the main session's question to its owner was the task's latest output, but `task
    wait` answered with the text of a review subagent stored after it."""
    stamp = stamped(monkeypatch)
    task, write = working_task(tool, hub, account)
    child = subagent(hub, task)
    last_turn(hub, task, "2026-12-14T15:10:00.000Z", "2026-12-14T15:16:02.000Z")
    stamp[0] = "2026-12-14T15:10:00.000Z"
    write("session.hook", ACCEPTED)
    stamp[0] = "2026-12-14T15:16:00.000Z"
    write("session.output", output(QUESTION, 2))
    stamp[0] = "2026-12-14T15:16:01.000Z"
    write("session.output", output(REVIEW, 1), session=child)
    hub.tasks[task]["task"]["state"] = "idle"
    clock = clocked(monkeypatch, [])
    waited = tool.run("task", "wait", "--task", task)[1]
    assert (waited["answer"], waited["timed_out"], waited["prompt_pending"], clock.sleeps) == (
        QUESTION,
        False,
        False,
        0,
    )


def test_an_ended_turn_is_waited_for_until_its_main_output_reached_the_hub(
    tool: Tool, hub: HubFake, account: User, monkeypatch: pytest.MonkeyPatch
) -> None:
    """2026-12-14: the main session went idle at 15:16:02 and its text of 15:16:00 reached the hub at 15:18:39; until
    then the newest outputs were a subagent's and the main session's answer to the turn before."""
    stamp = stamped(monkeypatch)
    task, write = working_task(tool, hub, account)
    child = subagent(hub, task)
    write("session.output", output("Earlier answer", 1))
    last_turn(hub, task, "2026-12-14T15:10:00.000Z", "2026-12-14T15:16:02.000Z")
    stamp[0] = "2026-12-14T15:10:00.000Z"
    write("session.hook", ACCEPTED)
    stamp[0] = "2026-12-14T15:15:00.000Z"
    write("session.output", output(REVIEW, 1), session=child)
    hub.tasks[task]["task"]["state"] = "idle"

    def arrives() -> None:
        stamp[0] = "2026-12-14T15:16:00.000Z"
        write("session.output", output(QUESTION, 2))

    clock = clocked(monkeypatch, [lambda: None, arrives])
    waited = tool.run("task", "wait", "--task", task)[1]
    assert (waited["answer"], waited["timed_out"], waited["prompt_pending"], clock.sleeps) == (
        QUESTION,
        False,
        False,
        2,
    )


def test_the_wait_for_the_output_of_an_ended_turn_is_bounded(
    tool: Tool, hub: HubFake, account: User, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Without the main session's output of its last turn the wait ends after `ANSWER_GRACE_S` (never past its time)
    with `timed_out`; a subagent's output is no answer meanwhile."""
    stamp = stamped(monkeypatch)
    task, write = working_task(tool, hub, account)
    child = subagent(hub, task)
    last_turn(hub, task, "2026-12-14T15:10:00.000Z", "2026-12-14T15:16:02.000Z")
    write("session.hook", ACCEPTED)
    stamp[0] = "2026-12-14T15:15:00.000Z"
    write("session.output", output(REVIEW, 1), session=child)
    hub.tasks[task]["task"]["state"] = "idle"
    clock = clocked(monkeypatch, [])
    waited = tool.run("task", "wait", "--task", task)[1]
    assert (waited["state"], waited["answer"], waited["timed_out"], waited["prompt_pending"]) == (
        "idle",
        None,
        True,
        False,
    )
    assert clock.now == tasks.ANSWER_GRACE_S
    clock = clocked(monkeypatch, [])
    assert tool.run("task", "wait", "--task", task, "--timeout", "7")[1]["timed_out"] is True
    assert clock.now == 7


def test_a_new_turn_starts_the_grace_anew(
    tool: Tool, hub: HubFake, account: User, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A task held for the output of its ended turn that starts working again is waited for as long as it works; the
    grace of the earlier hold does not end the wait."""
    monkeypatch.setattr(tasks, "ANSWER_GRACE_S", 4)
    stamp = stamped(monkeypatch)
    task, write = working_task(tool, hub, account)
    write("session.output", output("Earlier answer", 1))
    last_turn(hub, task, "2026-12-14T15:10:00.000Z", "2026-12-14T15:16:02.000Z")
    write("session.hook", ACCEPTED)
    hub.tasks[task]["task"]["state"] = "idle"

    def works() -> None:
        last_turn(hub, task, "2026-12-14T15:20:00.000Z", "2026-12-14T15:21:01.000Z")
        write("session.hook", ACCEPTED)
        hub.tasks[task]["task"]["state"] = "working"

    def answered() -> None:
        stamp[0] = "2026-12-14T15:21:00.000Z"
        write("session.output", output(QUESTION, 2))
        hub.tasks[task]["task"]["state"] = "idle"

    clock = clocked(monkeypatch, [works, lambda: None, answered])
    waited = tool.run("task", "wait", "--task", task)[1]
    assert (waited["answer"], waited["timed_out"], clock.sleeps) == (QUESTION, False, 3)


@pytest.mark.parametrize("state", ["closed", "failed"])
def test_a_task_that_ended_is_not_waited_for_the_output_of_its_turn(
    tool: Tool, hub: HubFake, account: User, monkeypatch: pytest.MonkeyPatch, state: str
) -> None:
    """Only a task that waits after a turn is held for its output; one that ended answers at once with what there is.
    A session entry without a session object holds nothing either, and a final message after the turn's start ends
    the wait at once."""
    stamped(monkeypatch)
    task, write = working_task(tool, hub, account)
    write("session.hook", ACCEPTED)
    write("session.output", output("Earlier answer", 1))
    last_turn(hub, task, "2026-12-14T15:10:00.000Z", "2026-12-14T15:16:02.000Z")
    hub.tasks[task]["task"]["state"] = state
    clock = clocked(monkeypatch, [])
    waited = tool.run("task", "wait", "--task", task)[1]
    assert (waited["answer"], waited["timed_out"], clock.sleeps) == ("Earlier answer", False, 0)
    hub.tasks[task]["task"]["state"] = "idle"
    hub.tasks[task]["sessions"].append({"session": None})
    waited = tool.run("task", "wait", "--task", task)[1]
    assert (waited["answer"], waited["timed_out"], clock.sleeps) == ("Earlier answer", False, 0)


def test_an_earlier_text_of_the_turn_does_not_end_the_wait(
    tool: Tool, hub: HubFake, account: User, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 1 of #1195: the guest writes one output per assistant message, the last one last; a text of the same
    turn that hands the turn on to a tool (`stop_reason` `tool_use`) arrives first and is neither the end of the turn
    nor its answer, and an output without text is neither, nor a hook other than an accepted prompt's (read one event
    a page here, so the walk back crosses pages)."""
    monkeypatch.setattr(tasks, "TURN_PAGE", 1)
    stamp = stamped(monkeypatch)
    task, write = working_task(tool, hub, account)
    child = subagent(hub, task)
    last_turn(hub, task, "2026-12-14T15:10:00.000Z", "2026-12-14T15:16:02.000Z")
    write("session.output", output("Earlier answer", 1, "end_turn"))
    stamp[0] = "2026-12-14T15:10:00.000Z"
    write("session.hook", ACCEPTED)
    stamp[0] = "2026-12-14T15:11:00.000Z"
    write("session.output", output("I ask a reviewer first.", 2, "tool_use"))
    write("session.hook", {"event": "summary", "decision": "allow", "counts": {"PreToolUse": 1}})
    write("session.output", {"message_id": "m2-empty", "role": "assistant", "turn": 2})
    stamp[0] = "2026-12-14T15:15:00.000Z"
    write("session.output", output(REVIEW, 1, "end_turn"), session=child)
    hub.tasks[task]["task"]["state"] = "idle"

    def arrives() -> None:
        stamp[0] = "2026-12-14T15:16:00.000Z"
        write("session.output", output(QUESTION, 2, "end_turn"))

    clock = clocked(monkeypatch, [arrives])
    waited = tool.run("task", "wait", "--task", task)[1]
    assert (waited["answer"], waited["timed_out"], clock.sleeps) == (QUESTION, False, 1)


def test_a_held_poll_reads_only_the_main_sessions_newest_outputs(
    tool: Tool, hub: HubFake, account: User, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 1 of #1195: while the wait is held, each poll reads the task row twice (no third read) and the main
    session's own outputs and hooks only back to its newest accepted prompt - one request here, however many outputs
    subagents wrote after it (HOT-29); the answer at the end costs one request more."""
    monkeypatch.setattr(tasks, "OUTPUT_PAGE", 1)
    stamp = stamped(monkeypatch)
    task, write = working_task(tool, hub, account)
    child = subagent(hub, task)
    for number in range(3):
        write("session.output", output(f"Earlier answer {number}", 1, "tool_use" if number < 2 else "end_turn"))
    last_turn(hub, task, "2026-12-14T15:10:00.000Z", "2026-12-14T15:16:02.000Z")
    write("session.hook", ACCEPTED)
    stamp[0] = "2026-12-14T15:15:00.000Z"
    for number in range(30):
        write("session.output", output(f"Review note {number}", 1), session=child)
    hub.tasks[task]["task"]["state"] = "idle"
    wg = str(hub.tasks[task]["task"]["wg_id"])
    main = hub.tasks[task]["task"]["main_session_id"]
    before = len(hub.requests)
    clock = clocked(monkeypatch, [])
    waited = tool.run("task", "wait", "--task", task, "--timeout", "6")[1]
    assert (waited["answer"], waited["timed_out"], clock.sleeps) == ("Earlier answer 2", True, 3)
    made = [r for r in hub.requests[before:] if r.path == f"/v1/scopes/{wg}/events"]
    turns = [r for r in made if r.query.get("kinds") == "session.output,session.hook"]
    answers = [r for r in made if r.query.get("kinds") == "session.output"]
    polls = clock.sleeps + 1
    assert (len(turns), len(answers)) == (polls, 1)
    assert all(r.query.get("session") == main for r in turns + answers)
    assert len([r for r in hub.requests[before:] if r.path == f"/v1/tasks/{task}"]) == 1 + 2 * polls


def test_the_answer_of_a_continued_main_session(
    tool: Tool, hub: HubFake, account: User, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A main session that continues an earlier one (a device failure) has no text yet: the answer is the earlier
    main session's, never a subagent's."""
    stamped(monkeypatch)
    task, write = working_task(tool, hub, account)
    write("session.output", output("Earlier answer", 1))
    child = subagent(hub, task)
    write("session.output", output(REVIEW, 1), session=child)
    continued = add_session(hub, task)
    hub.tasks[task]["sessions"].append({"session": state_of(hub).rows[continued], "transitions": []})
    hub.tasks[task]["task"] |= {"main_session_id": continued, "state": "closed"}
    clock = clocked(monkeypatch, [])
    assert tool.run("task", "wait", "--task", task)[1]["answer"] == "Earlier answer"
    # a main session the answer does not list holds nothing; the answer still comes from the main sessions it lists
    hub.tasks[task]["task"] |= {"main_session_id": uuid7(), "state": "idle"}
    waited = tool.run("task", "wait", "--task", task)[1]
    assert (waited["answer"], waited["timed_out"], clock.sleeps) == ("Earlier answer", False, 0)


def test_a_guest_clock_behind_the_device_does_not_hold_an_answered_turn(
    tool: Tool, hub: HubFake, account: User, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 2 of #1195: an output's `ts` is the guest's clock, a transition's `at` the device's; with the guest five
    minutes behind, the turn's final message carries a time before the `working` transition, and the wait still ends
    at once with it - the turn's start is the order of the session's events."""
    stamp = stamped(monkeypatch)
    task, write = working_task(tool, hub, account)
    write("session.output", output("Earlier answer", 1, "end_turn"))
    last_turn(hub, task, "2026-12-14T15:10:00.000Z", "2026-12-14T15:16:02.000Z")
    stamp[0] = "2026-12-14T15:05:00.000Z"
    write("session.hook", ACCEPTED)
    stamp[0] = "2026-12-14T15:06:00.000Z"
    write("session.output", output(QUESTION, 2, "end_turn"))
    hub.tasks[task]["task"]["state"] = "idle"
    clock = clocked(monkeypatch, [])
    waited = tool.run("task", "wait", "--task", task)[1]
    assert (waited["answer"], waited["timed_out"], clock.sleeps) == (QUESTION, False, 0)


def test_a_guest_clock_ahead_of_the_device_does_not_end_the_hold_early(
    tool: Tool, hub: HubFake, account: User, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 2 of #1195: with the guest clock ahead (or the turn before's final message journaled late), the earlier
    turn's final message carries a time after the new `working` transition; it was stored before the new turn's
    accepted prompt, so the wait goes on until the new turn's final message is there."""
    stamp = stamped(monkeypatch)
    task, write = working_task(tool, hub, account)
    stamp[0] = "2026-12-14T15:12:00.000Z"
    write("session.output", output("Earlier answer", 1, "end_turn"))
    last_turn(hub, task, "2026-12-14T15:10:00.000Z", "2026-12-14T15:16:02.000Z")
    stamp[0] = "2026-12-14T15:12:30.000Z"
    write("session.hook", ACCEPTED)
    hub.tasks[task]["task"]["state"] = "idle"

    def arrives() -> None:
        stamp[0] = "2026-12-14T15:18:00.000Z"
        write("session.output", output(QUESTION, 2, "end_turn"))

    clock = clocked(monkeypatch, [arrives])
    waited = tool.run("task", "wait", "--task", task)[1]
    assert (waited["answer"], waited["timed_out"], clock.sleeps) == (QUESTION, False, 1)


@pytest.mark.parametrize("state", ["stopped", "suspended", "failed"])
def test_a_main_session_that_cannot_answer_any_more_does_not_hold(
    tool: Tool, hub: HubFake, account: User, monkeypatch: pytest.MonkeyPatch, state: str
) -> None:
    """Review 2 of #1195: a main session that stopped, was suspended or failed writes no final message any more; the
    wait answers at once with what there is instead of holding `ANSWER_GRACE_S`."""
    stamped(monkeypatch)
    task, write = working_task(tool, hub, account)
    write("session.output", output("Earlier answer", 1, "end_turn"))
    last_turn(hub, task, "2026-12-14T15:10:00.000Z", "2026-12-14T15:16:02.000Z")
    write("session.hook", ACCEPTED)
    state_of(hub).rows[hub.tasks[task]["task"]["main_session_id"]]["state"] = state
    hub.tasks[task]["task"]["state"] = "idle"
    clock = clocked(monkeypatch, [])
    waited = tool.run("task", "wait", "--task", task)[1]
    assert (waited["answer"], waited["timed_out"], clock.sleeps) == ("Earlier answer", False, 0)


def test_no_accepted_prompt_within_reach_does_not_hold(
    tool: Tool, hub: HubFake, account: User, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Without the accepted prompt's hook within `TURN_PAGES` pages (an agent program that writes none, or a turn
    longer than that) the turn's start is unknown: the wait does not hold."""
    monkeypatch.setattr(tasks, "TURN_PAGE", 1)
    monkeypatch.setattr(tasks, "TURN_PAGES", 1)
    stamped(monkeypatch)
    task, write = working_task(tool, hub, account)
    write("session.hook", ACCEPTED)
    write("session.output", output("I ask a reviewer first.", 2, "tool_use"))
    hub.tasks[task]["task"]["state"] = "idle"
    clock = clocked(monkeypatch, [])
    waited = tool.run("task", "wait", "--task", task)[1]
    assert (waited["answer"], waited["timed_out"], clock.sleeps) == ("I ask a reviewer first.", False, 0)


def asking(hub: HubFake, task: str, reason: str = "question") -> None:
    """The task's attention record as the hub serves it: an open question or approval (`needs_decision`)."""
    row = hub.tasks[task]["task"]
    hub.tasks[task]["attention"] = hub.served(
        row, {"task_id": task, "category": "needs_decision", "reason": reason, "ref_id": uuid7()}
    )


@pytest.mark.parametrize(("reason", "action"), [("question", "answer"), ("approval", "approve")])
def test_a_task_that_waits_for_a_persons_answer_settles_at_once(
    tool: Tool, hub: HubFake, account: User, monkeypatch: pytest.MonkeyPatch, *, reason: str, action: str
) -> None:
    """2026-12-14 (task 01a27503, ADR-076 addendum 2026-12-14): an orchestrator watching with `task wait` must see that
    the task waits for a person - the answer names `agent_state` and `next_action` as `task show` does, and the open
    question is not held for the final message of the turn (`ANSWER_GRACE_S`). The queue is read once, as for every
    waiting task, and is empty."""
    stamp = stamped(monkeypatch)
    task, write = working_task(tool, hub, account)
    child = subagent(hub, task)
    last_turn(hub, task, "2026-12-14T15:10:00.000Z", "2026-12-14T15:16:02.000Z")
    write("session.hook", ACCEPTED)
    stamp[0] = "2026-12-14T15:15:00.000Z"
    write("session.output", output(REVIEW, 1), session=child)
    hub.tasks[task]["task"]["state"] = "idle"
    asking(hub, task, reason)
    reads = queue(hub, task, [[]])
    clock = clocked(monkeypatch, [])
    waited = tool.run("task", "wait", "--task", task)[1]
    assert (waited["state"], waited["timed_out"], waited["prompt_pending"], clock.now, reads) == (
        "idle",
        False,
        False,
        0,
        [1],
    )
    assert (waited["agent_state"], waited["next_action"]) == ("question", action)
    assert waited["agent_reason"] == reason


def test_a_prompt_in_the_queue_holds_the_wait_of_a_task_with_an_open_question(
    tool: Tool, hub: HubFake, account: User, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 1 of #1229: a person sent a prompt while the main session worked; in that turn the session asked a
    question and the turn ended with the prompt undelivered. The open question does not settle the wait: the earlier
    text is not the answer to the queued prompt, so the wait goes on and `prompt_pending` says so when the time is
    up."""
    task, write = working_task(tool, hub, account)
    write("session.output", {"message_id": "m1", "role": "assistant", "text": QUESTION, "turn": 1})
    hub.tasks[task]["task"]["state"] = "idle"
    asking(hub, task)
    reads = queue(hub, task, [[queued("01930004-0000-7000-8000-000000000001")]])
    clock = clocked(monkeypatch, [])
    waited = tool.run("task", "wait", "--task", task, "--timeout", "4")[1]
    assert (waited["state"], waited["answer"], waited["timed_out"], waited["prompt_pending"], clock.sleeps) == (
        "idle",
        QUESTION,
        True,
        True,
        2,
    )
    assert (waited["agent_state"], waited["next_action"]) == ("question", "answer")
    assert len(reads) == 3  # one read per poll: at 0, 2 and 4 seconds


def test_an_open_question_does_not_settle_the_wait_while_the_session_works_on(
    tool: Tool, hub: HubFake, account: User, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 1 of #1229: the platform woke the main session after it asked (a subagent's finish), so the task works
    again with the approval still open. The wait goes on as for every working task (a caller's loop on `state` or
    `timed_out` never spins), and once the task settles it returns at once with the two fields."""
    task, _write = working_task(tool, hub, account)
    asking(hub, task, "approval")
    clock = clocked(monkeypatch, [])
    waited = tool.run("task", "wait", "--task", task, "--timeout", "4")[1]
    assert (waited["state"], waited["timed_out"], clock.sleeps) == ("working", True, 2)
    assert (waited["agent_state"], waited["next_action"]) == ("question", "approve")

    def settles() -> None:
        hub.tasks[task]["task"]["state"] = "idle"

    clock = clocked(monkeypatch, [settles])
    waited = tool.run("task", "wait", "--task", task, "--timeout", "600")[1]
    assert (waited["state"], waited["timed_out"], clock.sleeps) == ("idle", False, 1)
    assert (waited["agent_state"], waited["next_action"]) == ("question", "approve")
    # a task without a record names neither field
    hub.tasks[task]["task"]["state"] = "working"
    del hub.tasks[task]["attention"]
    waited = tool.run("task", "wait", "--task", task, "--timeout", "0")[1]
    assert (waited["timed_out"], waited["agent_state"], waited["next_action"]) == (True, None, None)


def test_pull_request_addresses() -> None:
    text = f"{PR_7}, {PR_7}#discussion and https://github.com/acme/app/issues/3 or http://github.com/a/b/pull/1"
    assert tasks.PULL_URL.findall(text) == [PR_7, PR_7]
    assert tasks._strings({"a": [1, "x", {"b": "y"}], "c": None}) == ["x", "y"]
