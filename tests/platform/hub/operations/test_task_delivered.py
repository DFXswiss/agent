"""U-HUB-tasks (ADR-4681): the hub closes a task whose result is delivered (`agent_hub.tasks.delivered`), in the job
`contexts.pulls_done`.

Red on the old state: the job booked only tasks with a linked pull request whose last outcome came after the last
reopen, so a task without a pull request, and one reopened after its pull requests ended, stayed `done/idle` until a
person closed it. Three of the five tasks of 2026-12-31 closed by hand although they were finished are rebuilt here
(01a2c928, 01a2c9aa, 01a2c761); the other two waited for the review facts of a merge the hub had read itself
(`tests/platform/hub/contexts/test_hub_clean_facts.py`)."""

from __future__ import annotations

from collections.abc import Callable, Iterator
from datetime import datetime, timedelta
from time import perf_counter
from typing import Any
from uuid import UUID

import jsonschema
import psycopg
import pytest
from pydantic import ValidationError

from agent_hub import signals
from agent_hub.attention import jobs as attention_jobs
from agent_hub.attention import signals as records
from agent_hub.attention import store as attention
from agent_hub.audit.chain import wait_audit_lock
from agent_hub.contexts import jobs
from agent_hub.crypto.encoding import format_time
from agent_hub.crypto.ids import uuid7
from agent_hub.earlystop import jobs as early_jobs
from agent_hub.earlystop import rule
from agent_hub.earlystop import store as early_store
from agent_hub.errors import HubError
from agent_hub.notifications import signals as worker
from agent_hub.outbox import bodies
from agent_hub.sessions import taskstate
from agent_hub.sessions.effects import Effects
from agent_hub.stream import publish
from agent_hub.tasks import completion, delivered, looks, pending
from agent_hub.tasks import signals as task_signals
from agent_hub.terminal import routes
from agent_runner.contexts import rest
from agent_runner.pings import note, wake
from tests.platform.hub.attention.support import attention_frames
from tests.platform.hub.contexts.test_pr_links import OTHER, TAG
from tests.platform.hub.failover.test_retired_device import operator, retire
from tests.platform.hub.measuring.support import prompted
from tests.platform.hub.operations.support import Ops
from tests.platform.hub.operations.test_task_todos import HEAD, NUMBER, _added, _repo
from tests.platform.hub.orgs.support import World
from tests.platform.hub.resting_sessions import unreported
from tests.platform.hub.tasks.support import audit_rows

QUIET = delivered.QUIET.total_seconds()


@pytest.fixture(autouse=True)
def first_pass() -> Iterator[None]:
    """A hub that just started: the job begins at the first task (`jobs._after`), and no event named one."""
    _restart()
    yield
    _restart()


def _restart() -> None:
    jobs._after[0] = delivered.FIRST
    jobs._HOURLY.began = None
    jobs._ENDED.clear()
    jobs._DELIVERED.clear()
    looks.CLOSES.clear()
    looks.TODOS.clear()


def checked(ops: Ops, session: str, version: int = rule.VERSION, scope: str | None = "work") -> str:
    """The runner's report that the guest checked the end of the session's turn (ADR-4681 section 7), sent after the
    turn's `idle` transition; the hub's answer to it. `scope`: what the person's last instruction asked for, None from
    an older guest or runner."""
    detail = {"rule": version} if scope is None else {"rule": version, "scope": scope}
    item = ops.outbox.audit(ops.outbox.position() + 1, "session.turn_checked", detail, session_id=session)
    [(_seq, status, _error)] = ops.outbox.statuses(item)
    return str(status)


def ends(ops: Ops, session: str) -> None:
    """The turn ends normally, and its end was checked."""
    ops.desk.transition(session, "idle")
    assert checked(ops, session) == "ok"


def _pass(ops: Ops) -> int:
    return jobs.pulls_done(ops.hub.app.state.hub)


def _wait(ops: Ops, seconds: float = QUIET) -> None:
    ops.hub.clock.advance(seconds)


def _state(ops: Ops, task: str) -> tuple[Any, ...]:
    return tuple(ops.desk.rows("SELECT state, status, completed_by FROM hub.task WHERE id = %s", task)[0])


def _why(ops: Ops, task: str) -> str | None:
    with ops.hub.pool.connection() as connection:
        return delivered.held(connection, UUID(task), ops.hub.clock()).why


def _prompt(ops: Ops, task: str) -> None:
    ops.hub.clock.advance(1)
    response = ops.desk.prompt(ops.scene.writer, task)
    assert response.status_code == 200, response.text
    ops.hub.clock.advance(1)


def _says(ops: Ops, session: str) -> None:
    [(_seq, status, error)] = ops.outbox.statuses(ops.outbox.output(ops.outbox.position() + 1, session))
    assert status == "ok", error


def _turn(
    ops: Ops,
    session: str,
    *,
    answer: bool = True,
    reason: str | None = None,
    proven: bool = True,
    scope: str | None = "work",
    report: bool = False,
) -> datetime:
    """A turn of the session, with an answer and a checked end (`proven`, with `scope`) unless said otherwise; when it
    ended. `report`: in it the agent reports its task done."""
    ops.desk.transition(session, "working")
    ops.hub.clock.advance(20)
    if answer:
        _says(ops, session)
    if report:
        ops.finish(ops.decide(session, completion.COMPLETE_TYPE)[0])
    ops.hub.clock.advance(1)
    ops.desk.transition(session, "idle", reason)
    ended: datetime = ops.hub.clock()
    if proven and reason is None:
        assert checked(ops, session, scope=scope) == "ok"
    return ended


def _successor(ops: Ops, task: str) -> str:
    """The main session a person's prompt gave the task after its last one had ended, started on the device."""
    [(newest,)] = ops.desk.rows(
        "SELECT id::text FROM hub.session WHERE task_id = %s AND depth = 0 ORDER BY created_at DESC, id DESC LIMIT 1",
        task,
    )
    ops.desk.execute(
        "UPDATE hub.session SET device_id = %s, state = 'agent_starting' WHERE id = %s", ops.device.id, newest
    )
    ops.scene.sessions[newest] = (task, ops.desk.wg)
    return str(newest)


def _asked(ops: Ops) -> tuple[str, str]:
    """A task whose first turn ended and that a person prompted since."""
    task, session = ops.session()
    ops.desk.transition(session, "idle")
    _prompt(ops, task)
    return task, session


def _involved(ops: Ops, repo: str, task: str, role: str) -> None:
    ops.desk.execute(
        "INSERT INTO hub.core_pull_task (id, org_id, repo_id, number, task_id, operation_id, role, source, at)"
        " VALUES (%s, %s, %s, %s, %s, %s, %s, 'operation', %s)",
        str(uuid7()),
        ops.desk.org,
        repo,
        NUMBER,
        task,
        str(uuid7()),
        role,
        ops.hub.clock(),
    )


def _closed(ops: Ops, task: str) -> bool:
    return _state(ops, task) == ("closed", "completed", "system")


# ------------------------------------------------------------------------------------------ the named tasks


def test_a_review_task_without_a_pull_request_closes_after_the_quiet_time(ops: Ops) -> None:
    """01a2c928 (a review ordered as a task of its own): its session answered and rested, the early-stop check found
    the end legitimate, and nothing could ever close it (`completion._waiting`: no pull request is `pulls_open`)."""
    task, session = _asked(ops)
    ended = _turn(ops, session)
    _early_stop(ops, task, session, "legitimate")
    _wait(ops, QUIET - 1)
    assert (_pass(ops), _state(ops, task)[0]) == (0, "idle")  # a person can still answer
    _wait(ops, 1)
    assert _pass(ops) == 1
    assert _closed(ops, task)
    [close] = audit_rows(ops.desk, "task.close")  # checked against its detail contract
    assert (close[0], close[2]) == ("hub", task)
    assert close[3] == {"by": "system", "reason": "result_delivered", "at": format_time(ended)}
    assert _pass(ops) == 0  # closed once
    assert len(audit_rows(ops.desk, "task.close")) == 1


def test_a_task_that_only_read_and_reviewed_an_open_pull_request_closes(ops: Ops) -> None:
    """01a2c9aa: the review task named the pull request of another task, which stayed open. A person's prompt had just
    begun the next turn when it was closed by hand, so the hub leaves it alone until that turn ended too."""
    task, session = _asked(ops)
    repo = _repo(ops)
    for role in ("read", "reviewed", "commented"):
        _involved(ops, repo, task, role)
    _turn(ops, session)
    _wait(ops, 50)
    _prompt(ops, task)
    ops.desk.transition(session, "working")
    _wait(ops)
    assert (_pass(ops), _state(ops, task)[0]) == (0, "working")
    _says(ops, session)
    ends(ops, session)
    _wait(ops)
    assert _pass(ops) == 1
    assert _closed(ops, task)


def test_a_task_reopened_after_its_last_merge_closes_after_its_next_turn(ops: Ops) -> None:
    """01a2c761: all pull requests ended, a person closed the task, reopened it by its status and had it work again. No
    outcome came after the reopen, so `pulls_done` never booked it (`completion.REOPENED`)."""
    task, session = _asked(ops)
    client = ops.fleet.client(ops.device)
    link = client.post("/v1/device/pr-links", json={"session_id": session, "epoch": 1, "tag": TAG})
    assert link.status_code == 200, link.text
    _turn(ops, session)
    outcome = {"session_id": session, "epoch": 1, "tag": TAG, "outcome": "merged", "at": format_time(ops.hub.clock())}
    assert client.post("/v1/device/pr-outcomes", json={"items": [outcome]}).status_code == 200
    assert _closed(ops, task)  # the rule of the ended pull requests, with the report itself
    ops.desk.transition(session, "stopped")
    browser = ops.scene.writer.browser
    ops.hub.clock.advance(1)
    assert browser.put(f"/v1/tasks/{task}/fields", json={"status": "inProgress"}).status_code == 200
    _wait(ops)
    assert _pass(ops) == 0  # reopened and nothing done since: the person's word counts
    _prompt(ops, task)
    ended = _turn(ops, _successor(ops, task))
    assert _pass(ops) == 0
    _wait(ops)
    assert _pass(ops) == 1
    assert _closed(ops, task)
    last = audit_rows(ops.desk, "task.close")[-1]
    assert last[3] == {"by": "system", "reason": "result_delivered", "at": format_time(ended), "pulls": 1}


# ------------------------------------------------------------------------------------------ what keeps a task open


def _early_stop(ops: Ops, task: str, session: str, *decisions: str, turn_at: datetime | None = None) -> None:
    """The early-stop check found the session's last turn end, and its final decision when named; `turn_at`: when that
    turn ended, for a case the hub receives later."""
    [(seq,)] = ops.desk.rows(
        "SELECT max(seq) FROM hub.session_transition WHERE session_id = %s AND state = 'idle'", session
    )
    case, now = str(uuid7()), ops.hub.clock()
    who = (ops.desk.org, ops.desk.wg, task, session)
    ops.desk.execute(
        "INSERT INTO hub.early_stop_event (id, case_id, org_id, wg_id, task_id, session_id, event, rule, cause,"
        " turn_at, turn_seq, device_id, at) VALUES (%s, %s, %s, %s, %s, %s, 'found', 1, 'question', %s, %s, %s, %s)",
        *(case, case, *who, turn_at or now, seq, ops.device.id, now),
    )
    for decision in decisions:
        ops.desk.execute(
            "INSERT INTO hub.early_stop_event (id, case_id, org_id, wg_id, task_id, session_id, event, reason, at)"
            " VALUES (%s, %s, %s, %s, %s, %s, 'final', %s, %s)",
            *(str(uuid7()), case, *who, decision, now),
        )


def _undecided(ops: Ops, task: str, session: str) -> None:
    _turn(ops, session)
    _early_stop(ops, task, session)


def _broken_off(ops: Ops, task: str, session: str) -> None:
    _turn(ops, session)
    _early_stop(ops, task, session, "limit")


def _silent(ops: Ops, _task: str, session: str) -> None:
    _turn(ops, session, answer=False)


def _credit(ops: Ops, _task: str, session: str) -> None:
    _turn(ops, session, reason="credit_exhausted")


def _prompted(ops: Ops, task: str, session: str) -> None:
    _turn(ops, session)
    _prompt(ops, task)


def _monitor(ops: Ops, task: str, session: str) -> None:
    assert ops.scene.writer.browser.put(f"/v1/tasks/{task}/modes/monitor", json={}).status_code == 200
    _turn(ops, session)


def _mode(ops: Ops, task: str, mode: str) -> None:
    """A person put the task into the mode."""
    ops.desk.execute(
        "INSERT INTO hub.task_mode (task_id, mode, version, state, chosen_by, way, changed_at)"
        " VALUES (%s, %s, 1, 'on', %s, 'web', %s)",
        *(task, mode, ops.scene.writer.id, ops.hub.clock()),
    )


def _child(ops: Ops, task: str, session: str, state: str = "working") -> None:
    """A subagent of the session is in `state`, while the task's row still says `idle`."""
    ops.desk.execute(
        "INSERT INTO hub.session (id, task_id, org_id, wg_id, owner_id, parent_session_id, depth, state, created_at)"
        " VALUES (%s, %s, %s, %s, %s, %s, 1, %s, %s)",
        *(str(uuid7()), task, ops.desk.org, ops.desk.wg, ops.scene.writer.id, session, state, ops.hub.clock()),
    )


def _coordinator(ops: Ops, task: str, session: str) -> None:
    _mode(ops, task, "coordinator")
    _turn(ops, session)


def _subagent(ops: Ops, task: str, session: str) -> None:
    _turn(ops, session)
    _child(ops, task, session)


def _question(ops: Ops, _task: str, session: str) -> None:
    ops.desk.transition(session, "working")
    _says(ops, session)
    ops.finish(ops.asked(session))
    ops.desk.transition(session, "idle")


def _operation(ops: Ops, _task: str, session: str) -> None:
    ops.desk.transition(session, "working")
    _says(ops, session)
    ops.decide(session, "github.get_checks")  # accepted, its end not reported
    ops.desk.transition(session, "idle")


def _todo(ops: Ops, _task: str, session: str) -> None:
    ops.desk.transition(session, "working")
    _says(ops, session)
    ops.finish(_added(ops, session)["id"])
    ends(ops, session)


def _pushed(ops: Ops, task: str, session: str) -> None:
    _involved(ops, _repo(ops), task, "pushed")
    _turn(ops, session)


def _stopped(ops: Ops, _task: str, session: str) -> None:
    _turn(ops, session)
    assert ops.scene.writer.browser.post(f"/v1/sessions/{session}/control", json={"action": "stop"}).status_code == 200


def _unlinked(ops: Ops, _task: str, session: str) -> None:
    ops.desk.transition(session, "working")
    _says(ops, session)
    ops.finish(ops.decide(session, "github.create_pull_request")[0])
    ends(ops, session)


KEPT: dict[str, Callable[[Ops, str, str], None]] = {
    "early_stop_undecided": _undecided,
    "early_stop_final": _broken_off,
    "no_answer": _silent,
    "turn_cut": _credit,
    "prompt_waits": _prompted,
    "monitor": _monitor,
    "coordinator": _coordinator,
    "subagent_works": _subagent,
    "question": _question,
    "operation_runs": _operation,
    "open_todo": _todo,
    "own_open_pull": _pushed,
    "stopped": _stopped,
    "link_awaited": _unlinked,
}


@pytest.mark.parametrize("case", sorted(KEPT))
def test_a_task_stays_open_while_anything_of_it_is(ops: Ops, case: str) -> None:
    task, session = _asked(ops)
    KEPT[case](ops, task, session)
    _wait(ops)  # the moment every finished task of this file closes
    assert _pass(ops) == 0
    assert _state(ops, task)[0] != "closed"
    assert audit_rows(ops.desk, "task.close") == []


def test_closing_needs_and_sets_neither_the_hub_leads_setting_nor_a_working_mode(ops: Ops) -> None:
    task, session = _asked(ops)
    _turn(ops, session)
    _wait(ops)
    off = "SELECT (SELECT count(*) FROM hub.wg_hub_leads), (SELECT count(*) FROM hub.task_mode)"
    assert ops.desk.rows(off) == [(0, 0)]
    assert _pass(ops) == 1
    assert _closed(ops, task)
    assert ops.desk.rows(off) == [(0, 0)]


def test_the_mode_auto_merge_keeps_no_task_open(ops: Ops) -> None:
    """It only decides about pull requests: a finished task without one would stay open for ever."""
    task, session = _asked(ops)
    _mode(ops, task, "auto_merge")
    _turn(ops, session)
    _wait(ops)
    assert _pass(ops) == 1
    assert _closed(ops, task)


def _looks(ops: Ops, task: str) -> int:
    """How many passes of one hour, one a minute, look at the task."""
    seen = 0
    for _ in range(60):
        _wait(ops, 60)
        with ops.hub.pool.connection() as connection:
            seen += UUID(task) in delivered.candidates(connection, ops.hub.clock())
    return seen


def test_an_unchanged_task_is_looked_at_once_an_hour(ops: Ops) -> None:
    task, session = _asked(ops)
    _silent(ops, task, session)
    _wait(ops)
    with ops.hub.pool.connection() as connection:
        assert delivered.candidates(connection, ops.hub.clock()) == {UUID(task): True}
    _wait(ops, delivered.RECENT.total_seconds())
    assert _looks(ops, task) == 1


def test_a_task_that_rested_while_the_hub_was_down_closes_within_the_hour(ops: Ops) -> None:
    task, session = _asked(ops)
    _turn(ops, session)
    _wait(ops, 86400)
    closed = 0
    for _ in range(60):
        _wait(ops, 60)
        closed += _pass(ops)
    assert closed == 1
    assert _closed(ops, task)
    assert len(audit_rows(ops.desk, "task.close")) == 1


def test_the_reasons_of_the_rule_are_told_apart(ops: Ops) -> None:
    """`held` names its first reason: the table above would also pass when one early point kept every task open."""
    found = {}
    for case in (
        *("early_stop_undecided", "no_answer", "turn_cut", "monitor", "coordinator", "subagent_works"),
        *("operation_runs", "link_awaited", "prompt_waits"),
    ):
        task, session = _asked(ops)
        KEPT[case](ops, task, session)
        _wait(ops)
        found[case] = _why(ops, task)
    assert found == {
        "early_stop_undecided": "early_stop",
        "no_answer": "no_answer",
        "turn_cut": "turn_cut",
        "monitor": "led",
        "coordinator": "led",
        "subagent_works": "not_quiet",
        "operation_runs": pending.OPERATION,
        "link_awaited": completion.PULLS_OPEN,
        "prompt_waits": completion.PROMPT,
    }


# ------------------------------------------------------------------------------------------ a wait is no end (E-106)


def _ordered(op_type: str, *steps: str) -> Callable[[Ops, str, str], None]:
    """The turn ordered an operation of the type whose end was never reported; `steps` it took since."""

    def order(ops: Ops, _task: str, session: str) -> None:
        ops.desk.transition(session, "working")
        _says(ops, session)
        operation, _answer = ops.decide(session, "github.get_checks")
        ops.desk.execute("UPDATE hub.operation SET type = %s WHERE id = %s", op_type, operation)
        for state in steps:
            ops.step(operation, state)
        ops.desk.transition(session, "idle")

    return order


def _subagent_starts(ops: Ops, task: str, session: str) -> None:
    _turn(ops, session)
    _child(ops, task, session, "requested")


def _retry_due(ops: Ops, _task: str, session: str) -> None:
    _turn(ops, session, reason="model_rate_limit")


def _quota(ops: Ops, _task: str, session: str) -> None:
    _turn(ops, session)
    later = ops.hub.clock() + timedelta(hours=2)
    ops.desk.execute("UPDATE hub.session SET wait_until = %s WHERE id = %s", later, session)


def _offline(ops: Ops, _task: str, session: str) -> None:
    _turn(ops, session)
    ops.desk.execute("UPDATE hub.device SET offline_since = %s WHERE id = %s", ops.hub.clock(), ops.device.id)


def _retired(ops: Ops, _task: str, session: str) -> None:
    """An operator retired the device (ADR-1006): who, when and why, and its state `removed`, go together."""
    _turn(ops, session)
    ops.desk.execute(
        "UPDATE hub.device SET state = 'removed', retired_at = %s, retired_by = %s, retire_reason = 'gone'"
        " WHERE id = %s",
        *(ops.hub.clock(), ops.scene.admin.id, ops.device.id),
    )


WAITS: dict[str, tuple[Callable[[Ops, str, str], None], str]] = {
    "test_run_waits_for_its_vm": (_ordered("test.run"), pending.OPERATION),
    "test_run_under_way": (_ordered("test.run", "executing"), pending.OPERATION),
    "checks": (_ordered("github.get_checks", "executing"), pending.OPERATION),
    "subagent_ordered": (_ordered("subagent.request"), pending.OPERATION),
    "subagent_starts": (_subagent_starts, "not_quiet"),
    "provider_retry": (_retry_due, pending.MODEL_PROVIDER),
    "quota": (_quota, pending.QUOTA),
    "person": (_question, "attention"),
    "device_offline": (_offline, pending.SILENT),
    "device_retired": (_retired, pending.SILENT),
}


def _stored_at_rest(ops: Ops, task: str) -> None:
    """The stored state and record call the task finished, whatever is pending."""
    ops.desk.execute("UPDATE hub.task SET state = 'idle', state_reason = NULL WHERE id = %s", task)
    ops.desk.execute(
        "UPDATE hub.task_attention SET category = 'done', reason = 'idle', ref_kind = NULL, ref_id = NULL,"
        " wait_until = NULL WHERE task_id = %s",
        task,
    )


def _merged(ops: Ops, task: str, session: str, tag: str = TAG) -> None:
    """The one pull request the task opened is merged: the older rule (`completion.complete_all`) decides it."""
    now = ops.hub.clock()
    ops.desk.execute(
        "INSERT INTO hub.pr_link (wg_id, epoch, tag, task_id, session_id, created_at, outcome, outcome_at,"
        " outcome_seen_at) VALUES (%s, 1, %s, %s, %s, %s, 'merged', %s, %s)",
        *(ops.desk.wg, tag, task, session, now, now, now),
    )


ENDED_WAITS: dict[str, Callable[[Ops, str, str], None]] = {
    **{case: wait for case, (wait, _why_open) in WAITS.items() if case != "person"},
    "person": _credit,  # nobody waits for the answer of a question any more (ADR-2911), but a person tops up a balance
    "prompt_waits": _prompted,
    "early_stop_undecided": _undecided,
    "early_stop_final": _broken_off,
}


@pytest.mark.parametrize("case", sorted(ENDED_WAITS))
def test_a_waiting_task_whose_pull_requests_all_ended_is_not_closed(ops: Ops, case: str) -> None:
    """The rule of the ended pull requests shares the check of the new one (`completion.waits_sent`). Red before: it
    read the stored state and record alone, so it closed a task with an undelivered prompt, and one of a silent
    device."""
    task, session = _asked(ops)
    ENDED_WAITS[case](ops, task, session)
    _merged(ops, task, session)
    _stored_at_rest(ops, task)
    _wait(ops)
    assert _pass(ops) == 0
    with ops.hub.pool.connection() as connection, connection.transaction():
        verdict = completion.complete_if_done(connection, UUID(task), ops.hub.clock(), Effects())
    assert verdict == completion.Verdict(completion.OPEN, completion.AGENT)
    assert _state(ops, task)[0] != "closed"
    assert audit_rows(ops.desk, "task.close") == []


def test_a_task_whose_pull_requests_ended_closes_once_its_prompt_is_answered(ops: Ops) -> None:
    task, session = _asked(ops)
    _prompted(ops, task, session)
    _merged(ops, task, session)
    assert _pass(ops) == 0
    _turn(ops, session)
    assert _pass(ops) == 1
    assert _closed(ops, task)
    [close] = audit_rows(ops.desk, "task.close")
    assert close[3]["reason"] == completion.REASON


@pytest.mark.parametrize("case", sorted(WAITS))
def test_a_waiting_task_is_not_closed_although_it_is_stored_at_rest(ops: Ops, case: str) -> None:
    """The rule reads what is pending: the stored state and record alone would call each of these tasks finished."""
    wait, why = WAITS[case]
    task, session = _asked(ops)
    wait(ops, task, session)
    _stored_at_rest(ops, task)
    _wait(ops)
    with ops.hub.pool.connection() as connection:
        assert delivered.candidates(connection, ops.hub.clock()) == {UUID(task): True}
    assert _why(ops, task) == why
    assert _pass(ops) == 0
    assert _state(ops, task)[0] == "idle"
    assert audit_rows(ops.desk, "task.close") == []


def test_a_waiting_task_stored_in_a_state_of_its_own_is_not_closed(ops: Ops) -> None:
    """The rule holds as well once a waiting task is no longer stored as `idle`."""
    task, session = _asked(ops)
    _turn(ops, session)
    ops.desk.execute("UPDATE hub.task SET state = 'starting' WHERE id = %s", task)
    _wait(ops)
    assert (_why(ops, task), _pass(ops)) == ("not_quiet", 0)


def test_a_finished_task_closes_once_its_device_is_back(ops: Ops) -> None:
    task, session = _asked(ops)
    _offline(ops, task, session)
    _wait(ops)
    assert _pass(ops) == 0
    ops.desk.execute("UPDATE hub.device SET offline_since = NULL WHERE id = %s", ops.device.id)
    assert _pass(ops) == 1
    assert _closed(ops, task)


def test_a_pushed_pull_request_that_ended_keeps_nothing_open(ops: Ops) -> None:
    task, session = _asked(ops)
    _pushed(ops, task, session)
    _wait(ops)
    assert (_why(ops, task), _pass(ops)) == (completion.PULLS_OPEN, 0)
    ops.desk.execute("UPDATE hub.core_pull SET state = 'merged' WHERE head_sha = %s", HEAD)
    assert _pass(ops) == 1
    assert _closed(ops, task)


# ------------------------------------------------------------------------------------------ a turn that stopped early


def _record(ops: Ops, task: str) -> tuple[Any, ...]:
    """The stored attention record, which page, CLI and Agent API read: category, reason, ref and beginning."""
    query = "SELECT category, reason, ref_id::text, since FROM hub.task_attention WHERE task_id = %s"
    return tuple(ops.desk.rows(query, task)[0])


@pytest.mark.parametrize("decisions", [(), ("limit",)])
def test_a_task_whose_turn_stopped_early_stays_open_and_says_so(ops: Ops, decisions: tuple[str, ...]) -> None:
    """Red before: the task stayed `done/idle`, "Result ready", and nothing said why the hub left it open."""
    task, session = _asked(ops)
    ended = _turn(ops, session)
    _early_stop(ops, task, session, *decisions)
    _wait(ops, QUIET - 1)
    assert _pass(ops) == 0
    # a continuation the hub ordered may still be on its way; the rows are written here without the job of the check,
    # which shows a case the hub gave up at once (`test_a_case_the_hub_gave_up_is_shown_at_once`)
    assert _record(ops, task)[:2] == ("done", "idle")
    _wait(ops, 1)
    assert _pass(ops) == 0
    shown = ("blocked", "ended_early", session, ended)
    assert _record(ops, task) == shown
    _wait(ops, 60)
    assert _pass(ops) == 0
    assert _record(ops, task) == shown
    assert _state(ops, task)[0] == "idle"
    assert audit_rows(ops.desk, "task.close") == []


def test_the_next_turn_ends_the_record_of_an_early_stop_and_the_task_closes(ops: Ops) -> None:
    task, session = _asked(ops)
    _undecided(ops, task, session)
    _wait(ops)
    assert (_pass(ops), _record(ops, task)[1]) == (0, "ended_early")
    _prompt(ops, task)
    _turn(ops, session)
    assert _record(ops, task)[:2] == ("done", "idle")
    _wait(ops)
    assert _pass(ops) == 1
    assert _closed(ops, task)


@pytest.mark.parametrize("merged", [False, True])
@pytest.mark.parametrize("scope", ["only", None])
def test_the_answer_to_a_mere_question_settles_no_early_stop(ops: Ops, scope: str | None, merged: bool) -> None:
    """Red before: a turn stopped early, a person asked for the state, and the checked answer was the newest turn, so
    both rules of the job closed the task with its work open. `None`: an older guest or runner names no scope."""
    task, session = _asked(ops)
    _undecided(ops, task, session)
    _prompt(ops, task)
    ended = _turn(ops, session, scope=scope)
    if merged:
        _merged(ops, task, session)
        assert _pass(ops) == 0  # that rule waits for no quiet time
    _wait(ops)
    assert _pass(ops) == 0
    assert _why(ops, task) == "early_stop"
    assert _record(ops, task) == ("blocked", "ended_early", session, ended)
    assert audit_rows(ops.desk, "task.close") == []
    _prompt(ops, task)
    _turn(ops, session)  # the person ordered the work to go on, and it ended
    _wait(ops)
    assert _pass(ops) == 1
    assert _closed(ops, task)


@pytest.mark.parametrize("merged", [False, True])
def test_a_later_turn_nobody_checked_settles_no_early_stop(ops: Ops, merged: bool) -> None:
    """Whether that turn finished the work is unknown, and the record says so; a merge does not prove it here."""
    task, session = _asked(ops)
    _undecided(ops, task, session)
    _prompt(ops, task)
    ended = _turn(ops, session, proven=False)
    if merged:
        _merged(ops, task, session)
    _wait(ops)
    assert _pass(ops) == 0
    assert _record(ops, task) == ("blocked", "end_unchecked", session, ended)
    assert audit_rows(ops.desk, "task.close") == []


def _opened(ops: Ops, task: str, session: str) -> None:
    """The task opened a pull request."""
    ops.desk.execute(
        "INSERT INTO hub.pr_link (wg_id, epoch, tag, task_id, session_id, created_at) VALUES (%s, 1, %s, %s, %s, %s)",
        *(ops.desk.wg, TAG, task, session, ops.hub.clock()),
    )


def _merge_told(ops: Ops, task: str) -> completion.Verdict:
    """That pull request is merged, and the rule of the ended pull requests decides as for a device's report; then the
    minute job checks the agent's own report again."""
    now = ops.hub.clock()
    ops.desk.execute(
        "UPDATE hub.pr_link SET outcome = 'merged', outcome_at = %s, outcome_seen_at = %s WHERE task_id = %s",
        *(now, now, task),
    )
    with ops.hub.pool.connection() as connection, connection.transaction():
        verdict = completion.complete_if_done(connection, UUID(task), now, Effects())
    assert _record(ops, task)[:2] == ("blocked", "ended_early")
    attention_jobs.recheck(ops.hub.app.state.hub)
    return verdict


@pytest.mark.parametrize("scope", ["only", None])
def test_a_report_after_an_early_stop_closes_the_task_once_its_pull_request_ended(ops: Ops, scope: str | None) -> None:
    """Red before: the merge came after the quiet time, so the record was `blocked/ended_early` for the stop of the
    earlier turn, and the report was never booked: the task stayed open for good."""
    task, session = _asked(ops)
    _undecided(ops, task, session)
    _prompt(ops, task)
    _opened(ops, task, session)
    _turn(ops, session, scope=scope, report=True)
    assert _state(ops, task)[0] == "idle"
    _wait(ops, QUIET + 60)
    assert _merge_told(ops, task) == completion.Verdict(completion.OPEN, completion.AGENT)
    assert _state(ops, task) == ("closed", "completed", "agent")
    [close] = audit_rows(ops.desk, "task.close")
    assert close[3]["reason"] == completion.AGENT_REASON


@pytest.mark.parametrize("later", [False, True])
def test_a_report_no_later_than_the_early_stop_does_not_close_the_task(ops: Ops, later: bool) -> None:
    """The report was made in the turn that stopped early, or in the one before it (`later`)."""
    task, session = _asked(ops)
    _opened(ops, task, session)
    _turn(ops, session, report=True)
    if later:
        ops.hub.clock.advance(1)
        _turn(ops, session)
    _early_stop(ops, task, session)
    _wait(ops, QUIET + 60)
    assert _merge_told(ops, task) == completion.Verdict(completion.OPEN, completion.AGENT)
    assert _pass(ops) == 0
    assert _state(ops, task)[0] == "idle"
    assert audit_rows(ops.desk, "task.close") == []


def _close(ops: Ops, task: str) -> None:
    with ops.hub.pool.connection() as connection, connection.transaction():
        row = taskstate.lock_task(connection, UUID(task))
        assert row is not None
        taskstate.close_task(connection, row, ops.hub.clock(), taskstate.HUB, Effects())


def test_a_case_the_hub_receives_after_the_close_holds_no_reopened_task(ops: Ops) -> None:
    """Red before: the close was compared with the time the hub received the case, not with the end of its turn."""
    task, session = _asked(ops)
    ended = _turn(ops, session)
    ops.hub.clock.advance(1)
    ops.desk.transition(session, "stopped")
    _close(ops, task)
    ops.hub.clock.advance(60)
    _early_stop(ops, task, session, turn_at=ended)
    _prompt(ops, task)
    _turn(ops, _successor(ops, task), scope="only")
    _wait(ops)
    assert _pass(ops) == 1
    assert _closed(ops, task)


@pytest.mark.parametrize("closed", [False, True])
def test_an_early_stop_holds_the_task_in_its_next_session_until_a_close(ops: Ops, closed: bool) -> None:
    """The case of an ended main session counts on in the next one. A close of the task settles it: who opens the task
    again asks for something new, here a mere question."""
    task, session = _asked(ops)
    _undecided(ops, task, session)
    ops.hub.clock.advance(1)
    ops.desk.transition(session, "stopped")
    if closed:
        _close(ops, task)
    _prompt(ops, task)
    newest = _successor(ops, task)
    assert newest != session
    _turn(ops, newest, scope="only")
    _wait(ops)
    assert _pass(ops) == int(closed)
    assert _closed(ops, task) is closed
    if not closed:
        assert _record(ops, task)[:3] == ("blocked", "ended_early", newest)


def test_a_late_decision_that_the_end_was_legitimate_closes_the_task(ops: Ops) -> None:
    task, session = _asked(ops)
    _undecided(ops, task, session)
    _wait(ops)
    assert (_pass(ops), _record(ops, task)[1]) == (0, "ended_early")
    ops.desk.execute(
        "INSERT INTO hub.early_stop_event (id, case_id, org_id, wg_id, task_id, session_id, event, reason, at)"
        " SELECT %s, case_id, org_id, wg_id, task_id, session_id, 'final', 'legitimate', %s"
        " FROM hub.early_stop_event WHERE task_id = %s AND event = 'found'",
        *(str(uuid7()), ops.hub.clock(), task),
    )
    assert _pass(ops) == 1  # the rule derives the record now and never reads the stored one
    assert _closed(ops, task)


@pytest.mark.parametrize("decision", pending.SETTLED)
def test_a_settled_early_stop_keeps_no_task_of_ended_pull_requests_open(ops: Ops, decision: str) -> None:
    task, session = _asked(ops)
    _turn(ops, session)
    _early_stop(ops, task, session, decision)
    _merged(ops, task, session)
    _stored_at_rest(ops, task)
    _wait(ops)
    assert _pass(ops) == 1
    assert _closed(ops, task)
    [close] = audit_rows(ops.desk, "task.close")
    assert close[3]["reason"] == completion.REASON


@pytest.mark.parametrize("version", [None, 2**31 - 1])
def test_a_task_whose_turn_end_nobody_checked_stays_open_as_unknown(ops: Ops, version: int | None) -> None:
    """Red before: a runner new enough counted as the proof, although the rule may be off, the session may have
    started without it, or the guest's process started again. An earlier checked turn proves nothing about this one."""
    task, session = _asked(ops)
    _turn(ops, session)
    ops.desk.execute("UPDATE hub.device SET runner_version = %s WHERE id = %s", version, ops.device.id)
    _prompt(ops, task)
    ended = _turn(ops, session, proven=False)
    _wait(ops)
    assert _why(ops, task) == "end_unchecked"
    assert _pass(ops) == 0
    assert _record(ops, task) == ("blocked", "end_unchecked", session, ended)
    _prompt(ops, task)
    _turn(ops, session)
    _wait(ops)
    assert _pass(ops) == 1
    assert _closed(ops, task)


def _as_subagent(ops: Ops, session: str) -> None:
    """The session counts as a subagent's: the hub keeps its depth, its parent and its agent path together."""
    ops.desk.execute(
        "UPDATE hub.session SET depth = 1, parent_session_id = id, agent_path = '1' WHERE id = %s", session
    )


def test_the_proof_of_a_checked_turn_binds_to_its_own_end_alone(ops: Ops) -> None:
    """The report proves the session's newest transition, and only when that one is the end of a turn; a version of the
    rule the hub never wrote and a subagent's session are refused."""
    _task, session = _asked(ops)
    kept = "SELECT checked_turn_seq FROM hub.session WHERE id = %s"
    ops.desk.transition(session, "working")
    assert checked(ops, session) == "ok"
    assert ops.desk.rows(kept, session) == [(None,)]  # no turn ended: nothing is proven
    ops.desk.transition(session, "idle")
    assert checked(ops, session, 2**31 - 1) == "rejected"
    assert ops.desk.rows(kept, session) == [(None,)]
    assert checked(ops, session) == "ok"
    newest = "SELECT max(seq) FROM hub.session_transition WHERE session_id = %s"
    assert ops.desk.rows(kept, session) == ops.desk.rows(newest, session)
    _as_subagent(ops, session)
    ops.desk.execute("UPDATE hub.session SET checked_turn_seq = NULL WHERE id = %s", session)
    assert checked(ops, session) == "rejected"
    assert ops.desk.rows(kept, session) == [(None,)]


def test_only_a_turn_checked_as_work_is_kept_as_the_end_of_work(ops: Ops) -> None:
    _task, session = _asked(ops)
    kept = "SELECT checked_turn_seq, worked_turn_seq FROM hub.session WHERE id = %s"
    newest = "SELECT max(seq) FROM hub.session_transition WHERE session_id = %s"
    ops.desk.transition(session, "working")
    ops.desk.transition(session, "idle")
    # an unknown scope never reaches the hub: the outbox contract refuses it, and the hub's own model names the same
    with pytest.raises(jsonschema.ValidationError):
        checked(ops, session, scope="plan")
    with pytest.raises(ValidationError):
        bodies.TurnChecked.model_validate({"rule": rule.VERSION, "scope": "plan"})
    assert ops.desk.rows(kept, session) == [(None, None)]
    assert checked(ops, session, scope="work") == "ok"
    [(worked,)] = ops.desk.rows(newest, session)
    assert ops.desk.rows(kept, session) == [(worked, worked)]
    for scope in ("only", None):  # each proves its own end and leaves the end of the work where it was
        ops.desk.transition(session, "working")
        ops.desk.transition(session, "idle")
        assert checked(ops, session, scope=scope) == "ok"
        [(answered,)] = ops.desk.rows(newest, session)
        assert answered > worked
        assert ops.desk.rows(kept, session) == [(answered, worked)]


def test_an_unchecked_turn_keeps_no_task_of_ended_pull_requests_open(ops: Ops) -> None:
    """The merge is the proof of the end there, not the turn (`completion`)."""
    task, session = _asked(ops)
    _turn(ops, session, proven=False)
    _merged(ops, task, session)
    _stored_at_rest(ops, task)
    _wait(ops)
    assert _pass(ops) == 1
    assert _closed(ops, task)


# ------------------------------------------------------------------------------------------ a close loses nothing


def reported(
    ops: Ops,
    session: str,
    workspace: str = "git",
    *,
    terminal: bool = False,
    attaches: int | None = 0,
    checks: int | None = rest.CHECKS,
) -> str:
    """The runner's report of the session at rest (ADR-4681 section 8); the hub's answer to it. `attaches`: how many
    terminals it covers, None for a runner that does not count them; `checks`: what it compared, None for a runner
    that sees no changed file mode and no unpushed commit."""
    detail: dict[str, Any] = {"workspace": workspace, "terminal": terminal}
    if attaches is not None:
        detail["attaches"] = attaches
    if checks is not None:
        detail["checks"] = checks
    item = ops.outbox.audit(ops.outbox.position() + 1, "session.rest", detail, session_id=session)
    [(_seq, status, _error)] = ops.outbox.statuses(item)
    return str(status)


def _unpublished(ops: Ops, session: str) -> None:
    """The session changed a repository and knows no pull request (`session.pr_missing`)."""
    assert reported(ops, session) == "ok"
    ops.desk.execute("UPDATE hub.session SET draft_missing_since = %s WHERE id = %s", ops.hub.clock(), session)


def _helper(ops: Ops, task: str, session: str) -> None:
    """A subagent finished its turn before the main session's rest began and was not ended."""
    assert reported(ops, session) == "ok"
    _child(ops, task, session, "idle")
    [(child,)] = ops.desk.rows("SELECT id::text FROM hub.session WHERE task_id = %s AND depth = 1", task)
    before = ops.hub.clock() - timedelta(minutes=5)
    for seq, state in ((1, "working"), (2, "idle")):
        ops.desk.execute(
            "INSERT INTO hub.session_transition (session_id, seq, state, at, received_at) VALUES (%s, %s, %s, %s, %s)",
            *(child, seq, state, before, before),
        )


UNSAVED: dict[str, tuple[Callable[[Ops, str, str], object], str]] = {
    "no_report": (lambda _ops, _task, _session: None, "files_unknown"),
    "device_cannot_say": (lambda ops, _task, session: reported(ops, session, "unknown"), "files_unknown"),
    # nothing binds its report to this rest, and it names no terminal to the hub before a person types
    "older_runner": (lambda ops, _task, session: reported(ops, session, attaches=None, checks=None), "files_unknown"),
    # it calls a workspace saved after a `chmod` and on a commit nobody pushed
    "compares_less": (lambda ops, _task, session: reported(ops, session, checks=None), "files_unknown"),
    "files": (lambda ops, _task, session: reported(ops, session, "git_unsaved"), "files_unsaved"),
    "terminal": (lambda ops, _task, session: reported(ops, session, terminal=True), "terminal_open"),
    "no_pull": (lambda ops, _task, session: _unpublished(ops, session), "pull_missing"),
    "helper": (_helper, "files_unknown"),
}


@pytest.mark.parametrize(
    ("case", "merged"),
    # a merged pull request of the task holds the change that had none
    [(case, merged) for case in sorted(UNSAVED) for merged in (False, True) if (case, merged) != ("no_pull", True)],
)
def test_a_task_whose_close_may_lose_something_stays_open_and_says_so(
    ops: Ops, owner: psycopg.Connection[Any], case: str, merged: bool
) -> None:
    """Red before: both rules of the job closed it, the device wiped the files git did not hold, and a person's terminal
    ended with the text in it. A merged pull request proves that its own changes are saved, not that nothing else is."""
    unreported(owner)
    task, session = _asked(ops)
    ended = _turn(ops, session)
    leave, reason = UNSAVED[case]
    leave(ops, task, session)
    if merged:
        _merged(ops, task, session)
    _wait(ops)
    assert _pass(ops) == 0
    assert _record(ops, task) == ("blocked", reason, session, ended)
    assert _why(ops, task) == reason
    assert audit_rows(ops.desk, "task.close") == []
    worker.wait()  # nobody is told a second time that the turn ended
    told = "SELECT ref FROM hub.notification WHERE task_id = %s AND kind = 'task.attention'"
    assert ops.desk.rows(told, task) == []
    # what ends it: the files are saved, the terminal is gone, the helper is ended, a pull request holds the change
    ops.desk.execute("UPDATE hub.session SET state = 'stopped' WHERE task_id = %s AND depth = 1", task)
    ops.desk.execute("UPDATE hub.session SET draft_missing_since = NULL WHERE id = %s", session)
    assert reported(ops, session) == "ok"
    assert _pass(ops) == 1
    assert _closed(ops, task)


def test_a_report_counts_for_its_own_rest_alone(ops: Ops, owner: psycopg.Connection[Any]) -> None:
    unreported(owner)
    task, session = _asked(ops)
    _turn(ops, session)
    assert reported(ops, session) == "ok"
    _prompt(ops, task)
    ops.desk.transition(session, "working")
    assert reported(ops, session, "git_unsaved") == "ok"  # it works again: the report is about no rest
    assert ops.desk.rows("SELECT rest_workspace FROM hub.session WHERE id = %s", session) == [("git",)]
    _says(ops, session)
    ends(ops, session)
    _wait(ops)
    assert (_why(ops, task), _pass(ops)) == ("files_unknown", 0)
    ops.desk.transition(session, "suspended")
    assert reported(ops, session) == "ok"
    assert _why(ops, task) != "files_unknown"
    _as_subagent(ops, session)
    assert reported(ops, session) == "rejected"


def _elsewhere(ops: Ops, session: str) -> None:
    """The session ran on another device, which has not said anything about it."""
    other = UUID(str(uuid7()))
    ops.hub.device(other)
    ops.desk.execute("UPDATE hub.session SET device_id = %s WHERE id = %s", other, session)


EARLIER: dict[str, tuple[Callable[[Ops, str], object], str]] = {
    "files": (lambda ops, session: reported(ops, session, "git_unsaved"), "files_unsaved"),
    "no_report": (lambda _ops, _session: None, "files_unknown"),
    "another_device": (_elsewhere, "files_unknown"),
    "compares_less": (lambda ops, session: reported(ops, session, checks=None), "files_unknown"),
    "terminal": (lambda ops, session: reported(ops, session, terminal=True), "terminal_open"),
}
"""What the devices said of an earlier main session of the task, which worked and ended, and the reason it is."""


def _followed(ops: Ops, leave: Callable[[Ops, str], object], *, closed: bool = False) -> tuple[str, str, str]:
    """A task whose main session worked and ended (`leave`: what is known of its files) and, after a close of the task
    when `closed`, got a successor; the task and both sessions."""
    task, first = _asked(ops)
    _turn(ops, first)
    ops.hub.clock.advance(1)
    ops.desk.transition(first, "stopped")
    leave(ops, first)
    if closed:
        _close(ops, task)
    _prompt(ops, task)
    newest = _successor(ops, task)
    assert newest != first
    return task, first, newest


def _vm_deleted(ops: Ops, session: str) -> None:
    """The hub recorded that the VM of the session is deleted, and its files with it."""
    now = ops.hub.clock()
    ops.desk.execute(
        "INSERT INTO hub.vm (id, device_id, wg_id, state, golden_version, cpus, memory_mib, disk_gib, created_at,"
        " state_at) SELECT 'vm-0000000a', device_id, wg_id, 'deleted', 'golden-1', 1, 2048, 15, %s, %s"
        " FROM hub.session WHERE id = %s",
        *(now, now, session),
    )
    ops.desk.execute("UPDATE hub.session SET vm_id = 'vm-0000000a' WHERE id = %s", session)


@pytest.mark.parametrize("merged", [False, True])
@pytest.mark.parametrize("case", sorted(EARLIER))
def test_an_earlier_main_session_that_may_lose_something_keeps_its_task_open(
    ops: Ops, owner: psycopg.Connection[Any], case: str, merged: bool
) -> None:
    """Red before: only the newest main session was asked, so the close removed what an earlier one had left. Once the
    hub recorded that its VM is deleted there is nothing left to lose, and the task does not stay open for ever."""
    unreported(owner)
    leave, reason = EARLIER[case]
    task, first, newest = _followed(ops, leave)
    _turn(ops, newest)
    assert reported(ops, newest) == "ok"
    if merged:
        _merged(ops, task, newest)
    _wait(ops)
    assert (_pass(ops), _why(ops, task)) == (0, reason)
    assert _record(ops, task)[:2] == ("blocked", reason)
    assert audit_rows(ops.desk, "task.close") == []
    _vm_deleted(ops, first)
    _restart()  # nobody told this deletion: a hub that just started looks at the task
    assert _pass(ops) == 1
    assert _closed(ops, task)


def _ran_elsewhere(ops: Ops, session: str) -> str:
    """The session ran on the scene's other device, which still has its VM and has not said anything about it."""
    vm = str(ops.desk.vm(ops.scene.other_device, "running"))
    ops.desk.execute(
        "UPDATE hub.session SET device_id = %s, vm_id = %s WHERE id = %s", ops.scene.other_device.id, vm, session
    )
    return vm


def _deletion_reported(ops: Ops, vm: str) -> None:
    device = ops.scene.other_device
    item = ops.outbox.vm(ops.outbox.position(device) + 1, vm, "deleted")
    [(_seq, status, error)] = ops.outbox.statuses(item, device=device)
    assert status == "ok", error


@pytest.mark.parametrize("retired", [False, True])
def test_the_deletion_of_an_earlier_sessions_vm_closes_the_task_in_the_next_pass(
    ops: Ops, owner: psycopg.Connection[Any], world: World, caplog: pytest.LogCaptureFixture, *, retired: bool
) -> None:
    """Red before: the report of the device and the retirement name no task, so the task stayed blocked for up to an
    hour, and the hourly look called it a lost event."""
    unreported(owner)
    task, first, newest = _followed(ops, lambda _ops, _session: None)
    vm = _ran_elsewhere(ops, first)
    _turn(ops, newest)
    assert reported(ops, newest) == "ok"
    _wait(ops)
    _unwatched(ops, task)
    assert (_pass(ops), _record(ops, task)[:2]) == (0, ("blocked", "files_unknown"))
    user = operator(world, ops.outbox.fleet, ops.desk) if retired else None
    ops.desk.offline(ops.scene.other_device)
    with prompted(ops.hub.app.state.hub):
        if user is None:
            _deletion_reported(ops, vm)
        else:
            assert retire(user, ops.scene.other_device)["changed"] is True
    assert _record(ops, task)[0] != "blocked"
    assert _pass(ops) == 1
    assert _closed(ops, task)
    assert not [line for line in caplog.messages if "its event was lost" in line]


def test_the_newest_session_needs_its_proof_although_its_vm_is_deleted(
    ops: Ops, owner: psycopg.Connection[Any]
) -> None:
    """The next prompt goes on with it, so the record must say what its device could not."""
    unreported(owner)
    task, session = _asked(ops)
    _turn(ops, session)
    _vm_deleted(ops, session)
    _wait(ops)
    assert (_pass(ops), _why(ops, task)) == (0, "files_unknown")


def test_a_close_gave_up_the_files_of_the_sessions_before_it(ops: Ops, owner: psycopg.Connection[Any]) -> None:
    """The device removes them whether the task is opened again or not, so they hold the opened task no more."""
    unreported(owner)
    task, _first, newest = _followed(ops, lambda ops, session: reported(ops, session, "git_unsaved"), closed=True)
    _turn(ops, newest)
    assert reported(ops, newest) == "ok"
    _wait(ops)
    assert _pass(ops) == 1
    assert _closed(ops, task)


def test_the_agents_own_report_does_not_speak_for_an_earlier_session(ops: Ops, owner: psycopg.Connection[Any]) -> None:
    """Red before: the end of the reporting turn booked the task without a question, and the files of the session
    before it went with the close."""
    unreported(owner)
    task, first, newest = _followed(ops, lambda ops, session: reported(ops, session, "git_unsaved"))
    _turn(ops, newest, report=True)
    assert _state(ops, task)[0] == "idle"
    assert audit_rows(ops.desk, "task.close") == []
    assert reported(ops, newest) == "ok"
    attention_jobs.recheck(ops.hub.app.state.hub)
    assert _state(ops, task)[0] == "idle"
    assert reported(ops, first) == "ok"  # its files are saved
    attention_jobs.recheck(ops.hub.app.state.hub)
    assert _state(ops, task) == ("closed", "completed", "agent")


def test_the_agents_own_report_is_booked_once_the_earlier_sessions_vm_is_deleted(
    ops: Ops, owner: psycopg.Connection[Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Red before: the booking waited for the next pass that looks at every report."""
    unreported(owner)
    task, first, newest = _followed(ops, lambda _ops, _session: None)
    vm = _ran_elsewhere(ops, first)
    _turn(ops, newest, report=True)
    assert reported(ops, newest) == "ok"
    attention_jobs.recheck(ops.hub.app.state.hub)
    assert _state(ops, task)[0] == "idle"
    woken: list[str] = []
    monkeypatch.setattr(task_signals, "wake", woken.append)
    with prompted(ops.hub.app.state.hub):
        _deletion_reported(ops, vm)
    assert woken == [records.RECHECK]
    attention_jobs.recheck(ops.hub.app.state.hub)
    assert _state(ops, task) == ("closed", "completed", "agent")


def test_the_agents_own_report_closes_when_the_earlier_session_is_saved(
    ops: Ops, owner: psycopg.Connection[Any]
) -> None:
    """The end of the reporting turn still needs no proof of that session itself."""
    unreported(owner)
    task, _first, newest = _followed(ops, reported)
    _turn(ops, newest, report=True, proven=False)
    assert _state(ops, task) == ("closed", "completed", "agent")


def test_the_hub_asks_for_no_more_than_the_runner_proves() -> None:
    """`pending.CHECKS` is a copy of `rest.CHECKS`: a greater one would leave every task open."""
    assert pending.CHECKS == rest.CHECKS


def _joined(ops: Ops, session: str, number: int) -> None:
    """The session's device joins the tunnel of its terminal `number` (`GET /v1/device/terminal/{request}`)."""
    [(device,)] = ops.desk.rows("SELECT device_id FROM hub.session WHERE id = %s", session)
    with ops.hub.pool.connection() as connection, connection.transaction():
        routes.hold(connection, device, f"{session}:{number}")


@pytest.mark.parametrize("merged", [False, True])
def test_a_report_on_its_way_closes_no_task_a_terminal_was_granted_on(
    ops: Ops, owner: psycopg.Connection[Any], *, merged: bool
) -> None:
    """Red before: the hub heard of a terminal only through the same outbox, so the clean reports queued before it
    closed the task while the person typed. Only a report that covers the terminal ends the hold."""
    unreported(owner)
    task, session = _asked(ops)
    _turn(ops, session)
    if merged:
        _merged(ops, task, session)
    assert reported(ops, session) == "ok"
    _joined(ops, session, 1)
    _wait(ops)
    assert (_pass(ops), _why(ops, task)) == (0, "terminal_open")
    for _ in range(2):  # the backlog of the device from before the terminal
        assert reported(ops, session) == "ok"
        assert (_pass(ops), _why(ops, task)) == (0, "terminal_open")
    assert reported(ops, session, "unknown", terminal=True, attaches=1) == "ok"
    assert (_pass(ops), _why(ops, task)) == (0, "terminal_open")
    _joined(ops, session, 3)
    _joined(ops, session, 2)  # two windows, the earlier one joined later
    assert reported(ops, session, attaches=2) == "ok"
    assert (_pass(ops), _why(ops, task)) == (0, "terminal_open")
    assert reported(ops, session, attaches=3) == "ok"
    assert _pass(ops) == 1
    assert _closed(ops, task)
    with pytest.raises(HubError):  # the close came first: nobody gets a terminal on it
        _joined(ops, session, 4)


def _unsaved(ops: Ops, task: str) -> str | None:
    """What a close of the task may lose (`pending.unsaved_sql`), whatever else keeps it open."""
    [(word,)] = ops.desk.rows(f"SELECT {pending.unsaved_sql('t.id')} FROM hub.task t WHERE t.id = %s", task)
    return None if word is None else str(word)


def _never_worked(ops: Ops, task: str, session: str) -> str:
    """The main session that followed `session` and rests without ever having worked."""
    ops.desk.transition(session, "stopped")
    _prompt(ops, task)
    newest = _successor(ops, task)
    ops.desk.transition(newest, "idle")
    return newest


def test_a_terminal_on_a_session_that_never_worked_holds_the_task_until_its_files_are_safe(
    ops: Ops, owner: psycopg.Connection[Any]
) -> None:
    """Red before: a report that covered the terminal dropped the session, also while the terminal was attached and
    when the person had left files git does not hold."""
    unreported(owner)
    task, session = _asked(ops)
    _turn(ops, session)
    assert reported(ops, session) == "ok"
    newest = _never_worked(ops, task, session)
    assert _unsaved(ops, task) is None  # nobody was there
    _joined(ops, newest, 1)
    assert _unsaved(ops, task) == "files_unknown"  # no report covers the terminal
    for workspace, terminal, attaches, word in (
        ("git", False, 0, "terminal_open"),  # on its way when the terminal came
        ("unknown", True, 1, "terminal_open"),
        ("git", True, 1, "terminal_open"),
        ("unknown", False, 1, "files_unknown"),
        ("git_unsaved", False, 1, "files_unsaved"),
        ("git", False, 1, None),
    ):
        assert reported(ops, newest, workspace, terminal=terminal, attaches=attaches) == "ok"
        assert _unsaved(ops, task) == word, (workspace, terminal, attaches)


def test_the_hub_before_the_held_header_forgets_a_terminal_it_stored(ops: Ops, owner: psycopg.Connection[Any]) -> None:
    """Why the device grants no terminal at a hub that stores the number without saying that it holds the task
    (`agent_runner.terminal.requests.HELD_HEADER`): its rule dropped a session that never worked as soon as a report
    covered the terminal, while the person still typed. The rule of today keeps it."""
    unreported(owner)
    task, session = _asked(ops)
    _turn(ops, session)
    assert reported(ops, session) == "ok"
    newest = _never_worked(ops, task, session)
    _joined(ops, newest, 1)
    assert reported(ops, newest, "unknown", terminal=True, attaches=1) == "ok"
    today = pending.unsaved_sql("t.id")
    head, cut, tail = today.partition(" OR (pt.terminal_attaches IS NOT NULL")
    _, end, order = tail.partition(" IS NOT TRUE)")
    assert "" not in (cut, end)
    before = f"{head} OR pt.terminal_attaches > COALESCE(pt.rest_attaches, 0){order}"
    words = [ops.desk.rows(f"SELECT {rule} FROM hub.task t WHERE t.id = %s", task) for rule in (before, today)]
    assert words == [[(None,)], [("terminal_open",)]]


def test_a_clean_session_that_never_worked_hides_no_files_of_an_earlier_one(
    ops: Ops, owner: psycopg.Connection[Any]
) -> None:
    unreported(owner)
    task, session = _asked(ops)
    _turn(ops, session)
    assert reported(ops, session, "git_unsaved") == "ok"
    newest = _never_worked(ops, task, session)
    _joined(ops, newest, 1)
    assert reported(ops, newest, attaches=1) == "ok"
    assert _unsaved(ops, task) == "files_unsaved"


@pytest.fixture
def published(ops: Ops) -> Iterator[publish.MemoryPublisher]:
    """What the hub publishes, with the worker that follows its signals."""
    recorder = publish.MemoryPublisher()
    previous = publish.set_publisher(recorder)
    worker.bind(ops.hub.app.state.hub)
    yield recorder
    worker.wait()
    worker.bind(None)
    publish.set_publisher(previous)


def test_a_joined_terminal_is_shown_before_its_device_reports_anything(
    ops: Ops, owner: psycopg.Connection[Any], published: publish.MemoryPublisher, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Red before: the outbox of the device was behind, and the rested task looked finished while the hub held its close
    for the terminal, until a report or the next pass (KONZEPT E-105)."""
    unreported(owner)
    task, session = _asked(ops)
    ended = _turn(ops, session)
    assert reported(ops, session) == "ok"
    _wait(ops)
    _derived(ops, task)
    assert _record(ops, task)[:2] == ("done", "idle")
    worker.wait()
    [(device,)] = ops.desk.rows("SELECT device_id FROM hub.session WHERE id = %s", session)
    monkeypatch.setattr(routes, "device_side", lambda *_arguments: None)  # the request is not the subject here

    def join(number: int) -> int:
        """The frames the join of the terminal led to."""
        before = len(attention_frames(published))
        routes.device_join(ops.hub.app.state.hub, device, None, f"{session}:{number}")
        worker.wait()
        return len(attention_frames(published)) - before

    assert join(1) == 1
    assert _record(ops, task) == ("blocked", "terminal_open", session, ended)
    assert join(1) == 0  # nothing new is kept
    before = len(attention_frames(published))
    assert reported(ops, session, attaches=1) == "ok"  # its end is published with the report
    worker.wait()
    assert _record(ops, task)[:2] == ("done", "idle")
    assert len(attention_frames(published)) == before + 1
    assert _pass(ops) == 1
    assert _closed(ops, task)


# ------------------------------------------------------------------------------------------ a result nobody read


def _derived(ops: Ops, task: str) -> None:
    """The attention record of the task as the hub writes it with a change of a wake."""
    with ops.hub.pool.connection() as connection, connection.transaction():
        attention.refresh(connection, UUID(task), ops.hub.clock(), Effects())


def _taken(ops: Ops, task: str) -> None:
    """The device took the hub's wake (ADR-4685), and no turn followed yet: only the device can wake the session now."""
    ops.desk.execute(
        "UPDATE hub.session_ping SET delivered_at = %s, next_at = NULL"
        " WHERE session_id IN (SELECT id FROM hub.session WHERE task_id = %s)",
        *(ops.hub.clock(), task),
    )
    _derived(ops, task)


def _operation_ended_late(ops: Ops, session: str) -> str:
    """The turn ended to wait for an operation, which finished a minute later; its ID."""
    ops.desk.transition(session, "working")
    _says(ops, session)
    operation, _answer = ops.decide(session, "github.get_checks")
    ends(ops, session)
    ops.hub.clock.advance(60)
    ops.finish(operation)
    return operation


def _late_operation(ops: Ops, task: str, session: str) -> None:
    """The turn ended to wait for an operation; it finished later, and its wake began no turn."""
    _operation_ended_late(ops, session)
    _taken(ops, task)


def _late_subagent(ops: Ops, task: str, session: str) -> None:
    """The turn ended to wait for a subagent, which finished and ended later."""
    _turn(ops, session)
    _child(ops, task, session, "stopped")
    later = ops.hub.clock() + timedelta(seconds=60)
    ops.desk.execute("UPDATE hub.session SET ended_at = %s WHERE task_id = %s AND depth = 1", later, task)


@pytest.mark.parametrize("merged", [False, True])
@pytest.mark.parametrize("leave", [_late_operation, _late_subagent])
def test_a_task_stays_open_until_its_agent_read_what_its_turn_waited_for(
    ops: Ops, leave: Callable[[Ops, str, str], None], merged: bool
) -> None:
    """Red before: nothing of it ran any more, so the hub closed it 15 minutes after the turn, before the late wake, and
    one whose pull requests are merged (`merged`) at once."""
    task, session = _asked(ops)
    leave(ops, task, session)
    if merged:
        _merged(ops, task, session)
        assert _pass(ops) == 0  # that rule waits for no quiet time
        with ops.hub.pool.connection() as connection, connection.transaction():
            assert completion.pulls_ended(connection, ops.hub.clock()) == []
            verdict = completion.complete_if_done(connection, UUID(task), ops.hub.clock(), Effects())
        assert verdict == completion.Verdict(completion.OPEN, completion.AGENT)  # as a device's report is answered
    _wait(ops)
    assert _pass(ops) == 0
    assert _why(ops, task) == "result_unread"
    assert _record(ops, task)[:2] == ("blocked", "result_unread")
    _wait(ops, pending.WAKE_WINDOW.total_seconds() - QUIET)
    assert _pass(ops) == 0
    assert _why(ops, task) == "result_unread"  # the device tries for an hour
    _prompt(ops, task)
    _turn(ops, session)
    _wait(ops)
    assert _pass(ops) == 1
    assert _closed(ops, task)


@pytest.mark.parametrize("merged", [False, True])
@pytest.mark.parametrize("leave", [_late_operation, _late_subagent])
def test_a_lost_wake_ends_its_wait_and_the_task_closes(
    ops: Ops, caplog: pytest.LogCaptureFixture, leave: Callable[[Ops, str, str], None], merged: bool
) -> None:
    """Red before: a wake its device could not hand over within its hour never came, and the finished task stayed
    `blocked/result_unread` for ever, one of merged pull requests as well."""
    task, session = _asked(ops)
    leave(ops, task, session)
    if merged:
        _merged(ops, task, session)
    _wait(ops)
    assert (_pass(ops), _record(ops, task)[1]) == (0, "result_unread")
    jobs._HOURLY.began = ops.hub.clock() - looks.MAKE_UP - timedelta(minutes=1)
    # both ended at most a minute after the turn: the bound counts from there
    _wait(ops, pending.WAKE_BOUND.total_seconds() - QUIET - 60)
    assert (_pass(ops), _why(ops, task)) == (0, "result_unread")
    _wait(ops, 121)
    assert _pass(ops) == 1
    assert _closed(ops, task)
    assert not [line for line in caplog.messages if "its event was lost" in line]  # time ended it, no event


def test_a_lost_wake_leaves_the_next_reason_to_be_shown(ops: Ops, owner: psycopg.Connection[Any]) -> None:
    """What a close may lose still holds the task: the record names it once the wake is lost, in the next pass."""
    unreported(owner)
    task, session = _asked(ops)
    _late_operation(ops, task, session)
    assert reported(ops, session, "git_unsaved") == "ok"
    _wait(ops)
    assert (_pass(ops), _record(ops, task)[1]) == (0, "result_unread")
    _wait(ops, pending.WAKE_BOUND.total_seconds())
    assert _pass(ops) == 0
    assert _record(ops, task)[:2] == ("blocked", "files_unsaved")


@pytest.mark.parametrize("merged", [False, True])
def test_the_hubs_own_wake_holds_the_task_and_a_given_up_one_is_shown(ops: Ops, merged: bool) -> None:
    """ADR-4685: while the hub wakes the agent for the end of a step, no rule closes the task. Once it gave up, a
    person sees that; a task whose pull requests are merged closes when the device's own hour has passed as well."""
    task, session = _asked(ops)
    _operation_ended_late(ops, session)
    if merged:
        _merged(ops, task, session)
    _wait(ops)
    assert (_pass(ops), _record(ops, task)[:2]) == (0, ("blocked", "wake_pending"))
    ops.desk.execute(
        "UPDATE hub.session_ping SET next_at = 'infinity', gave_up_at = %s, gave_up_reason = 'undelivered'"
        " WHERE session_id = %s",
        *(ops.hub.clock(), session),
    )
    _derived(ops, task)
    assert (_pass(ops), _record(ops, task)[:2]) == (0, ("blocked", "wake_undelivered"))
    _wait(ops, pending.WAKE_BOUND.total_seconds())
    assert _pass(ops) == int(merged)
    assert _closed(ops, task) is merged


def _late(op_type: str, by: Callable[[Ops, str, str], str] | None = None) -> Callable[[Ops, str, str], None]:
    """An operation of the type ends a minute after the turn; `by` names the session that requested it."""

    def leave(ops: Ops, task: str, session: str) -> None:
        operation = _operation_ended_late(ops, session)
        ops.desk.execute("UPDATE hub.operation SET type = %s WHERE id = %s", op_type, operation)
        if by is not None:
            child = by(ops, task, session)
            ops.desk.execute("UPDATE hub.operation SET session_id = %s WHERE id = %s", child, operation)
        _taken(ops, task)  # the hub itself wakes nobody for these (`agent_hub.notifications.steps`)

    return leave


def _ended_child(ops: Ops, task: str, session: str) -> str:
    """A subagent that ended before the main session's turn."""
    _child(ops, task, session, "stopped")
    [(child,)] = ops.desk.rows("SELECT id::text FROM hub.session WHERE task_id = %s AND depth = 1", task)
    ended = ops.hub.clock() - timedelta(minutes=10)
    ops.desk.execute("UPDATE hub.session SET ended_at = %s WHERE id = %s", ended, child)
    return str(child)


def _grandchild(ops: Ops, task: str, session: str) -> None:
    """A subagent of a subagent ended after the main session's turn; only its own parent is woken for it."""
    _turn(ops, session)
    child = _ended_child(ops, task, session)
    _child(ops, task, child, "stopped")
    later = ops.hub.clock() + timedelta(seconds=60)
    ops.desk.execute("UPDATE hub.session SET depth = 2, ended_at = %s WHERE parent_session_id = %s", later, child)


def _stopped_child(ops: Ops, task: str, session: str) -> None:
    """The session stopped its subagent, which ended a minute after the turn."""
    ops.desk.transition(session, "working")
    _says(ops, session)
    operation, _answer = ops.decide(session, "github.get_checks")
    ops.finish(operation)
    ops.desk.execute("UPDATE hub.operation SET type = 'subagent.stop' WHERE id = %s", operation)
    ends(ops, session)
    _child(ops, task, session, "stopped")
    later = ops.hub.clock() + timedelta(seconds=60)
    ops.desk.execute("UPDATE hub.session SET ended_at = %s WHERE task_id = %s AND depth = 1", later, task)


NOBODY_WOKEN: dict[str, Callable[[Ops, str, str], None]] = {
    "note": _late("pull.note"),
    "own_report": _late(pending.REPORT),
    "operation_of_a_subagent": _late("test.run", _ended_child),
    "subagent_of_a_subagent": _grandchild,
}


@pytest.mark.parametrize("merged", [False, True])
@pytest.mark.parametrize("case", sorted(NOBODY_WOKEN))
def test_what_wakes_nobody_holds_no_task(ops: Ops, case: str, merged: bool) -> None:
    """Red before: each of these counted as a result its agent had not read, and no wake ever ended that."""
    task, session = _asked(ops)
    NOBODY_WOKEN[case](ops, task, session)
    if merged:
        _merged(ops, task, session)
    _wait(ops)
    assert _pass(ops) == 1
    assert _closed(ops, task)


IN_THE_MODE = {
    **{name: _late(name) for name in ("browser.close", "mac.release", "subagent.stop", "workvm.release")},
    "stopped_child": _stopped_child,
}


@pytest.mark.parametrize("case", sorted(IN_THE_MODE))
def test_what_the_coordinator_mode_leaves_quiet_holds_no_task_of_ended_pull_requests(ops: Ops, case: str) -> None:
    """In that mode these wake nobody (`agent_hub.coordinator.turns`); without it each of them wakes the session."""
    for led in (False, True):
        task, session = _asked(ops)
        if led:
            _mode(ops, task, "coordinator")
        IN_THE_MODE[case](ops, task, session)
        _merged(ops, task, session, TAG if led else OTHER)
        _wait(ops)
        assert _pass(ops) == int(led)
        assert _closed(ops, task) is led


def test_the_hub_and_the_device_agree_on_what_wakes_a_session() -> None:
    assert pending.WAKE_WINDOW.total_seconds() == wake.WINDOW_S
    assert ", ".join(f"'{name}'" for name in sorted(note.ASK)) == pending._NO_WAKE
    assert ", ".join(f"'{state}'" for state in wake.REFUSED) == pending._REFUSED


# ------------------------------------------------------------------------------------------ an event acts at once


def _slot(ops: Ops, task: str) -> bool:
    """Whether this minute is the one of the task's hourly look."""
    return bool(delivered.due(ops.hub.clock())["slot"] == UUID(task).bytes[15] % 60)


def _unwatched(ops: Ops, task: str) -> None:
    """Nothing of the resting task changed lately, and the minute is not its own: no pass looks at it by itself."""
    _pass(ops)  # its record names what holds it open
    _wait(ops, delivered.RECENT.total_seconds() + 60)
    while _slot(ops, task):
        _wait(ops, 60)
    with ops.hub.pool.connection() as connection:
        assert delivered.candidates(connection, ops.hub.clock()) == {}


def _pull_ended(ops: Ops, _task: str, _session: str) -> None:
    [(repo,)] = ops.desk.rows("SELECT repo_id::text FROM hub.core_pull WHERE number = %s", NUMBER)
    ops.desk.execute("UPDATE hub.core_pull SET state = 'closed' WHERE number = %s", NUMBER)
    signals.emit("pulls.changed", repo_id=UUID(repo), number=NUMBER)


def _took_part(ops: Ops, task: str, session: str) -> None:
    """The task pushed to a pull request of a repository the hub keeps no state of."""
    now = ops.hub.clock()
    ops.desk.execute(
        "INSERT INTO hub.pr_involvement (id, wg_id, epoch, tag, task_id, session_id, role, sealed, at, created_at)"
        " VALUES (%s, %s, 1, %s, %s, %s, 'pushed', %s, %s, %s)",
        *(str(uuid7()), ops.desk.wg, OTHER, task, session, "A" * 379, now, now),
    )
    _turn(ops, session)


def _link_ended(ops: Ops, _task: str, _session: str) -> None:
    """The task that opened it reported its end."""
    other, session = ops.session()
    now = ops.hub.clock()
    ops.desk.execute(
        "INSERT INTO hub.pr_link (wg_id, epoch, tag, task_id, session_id, created_at, outcome, outcome_at,"
        " outcome_seen_at) VALUES (%s, 1, %s, %s, %s, %s, 'merged', %s, %s)",
        *(ops.desk.wg, OTHER, other, session, now, now, now),
    )
    completion.link_ended(UUID(ops.desk.wg), 1, OTHER)


def _device_back(ops: Ops, _task: str, _session: str) -> None:
    ops.desk.execute("UPDATE hub.device SET offline_since = NULL WHERE id = %s", ops.device.id)
    signals.emit("device.presence", device_id=UUID(ops.device.id), online=1)


def _mode_on(ops: Ops, task: str, session: str) -> None:
    _mode(ops, task, "monitor")
    _turn(ops, session)


def _mode_off(ops: Ops, task: str, _session: str) -> None:
    ops.desk.execute("UPDATE hub.task_mode SET state = 'off' WHERE task_id = %s", task)
    signals.emit("task.mode", task_id=UUID(task))


EVENTS: dict[str, tuple[Callable[[Ops, str, str], None], Callable[[Ops, str, str], None]]] = {
    "pull_ended": (_pushed, _pull_ended),
    "link_ended": (_took_part, _link_ended),
    "device_back": (_offline, _device_back),
    "mode_off": (_mode_on, _mode_off),
}


@pytest.mark.parametrize("case", sorted(EVENTS))
def test_an_event_that_finishes_a_task_closes_it_in_the_next_pass(
    ops: Ops, caplog: pytest.LogCaptureFixture, case: str
) -> None:
    """Red before: only the hourly look found it, so the task stayed open for up to an hour. The event names its tasks
    on the notification worker, which only a hub that runs its jobs binds (`agent_hub.app._live_started`)."""
    hold, end = EVENTS[case]
    task, session = _asked(ops)
    hold(ops, task, session)
    _wait(ops)
    _unwatched(ops, task)
    assert (_pass(ops), _state(ops, task)[0]) == (0, "idle")
    with prompted(ops.hub.app.state.hub):
        end(ops, task, session)
    assert _pass(ops) == 1
    assert _closed(ops, task)
    assert not [line for line in caplog.messages if "its event was lost" in line]


def test_the_report_of_the_files_closes_the_task_in_the_next_pass(ops: Ops, owner: psycopg.Connection[Any]) -> None:
    unreported(owner)
    task, session = _asked(ops)
    _turn(ops, session)
    _wait(ops)
    _unwatched(ops, task)
    assert _pass(ops) == 0
    assert _record(ops, task)[:2] == ("blocked", "files_unknown")
    assert reported(ops, session) == "ok"
    assert _pass(ops) == 1
    assert _closed(ops, task)


def _decided(ops: Ops, monkeypatch: pytest.MonkeyPatch, reason: str) -> None:
    """The job of the early-stop check decides the one open case with `reason`."""

    def decide(connection: Any, case: early_store.Case, now: datetime) -> early_store.Decided:
        return early_store._final(connection, case, now, reason)

    monkeypatch.setattr(early_store, "decide", decide)
    counted: dict[str, int] = {}
    now = ops.hub.clock()
    with ops.hub.pool.connection() as connection:
        [case] = early_store.undecided(connection, now, 10)[0]
    early_jobs._decide(ops.hub.app.state.hub, case, now, counted)
    assert counted == {reason: 1}


@pytest.mark.parametrize("reason", pending.BROKEN_OFF)
def test_a_case_the_hub_gave_up_is_shown_at_once(ops: Ops, monkeypatch: pytest.MonkeyPatch, reason: str) -> None:
    """Red before: the task read `done/idle`, "Result ready", for 15 minutes although no continuation could come."""
    task, session = _asked(ops)
    ended = _turn(ops, session)
    _early_stop(ops, task, session)
    _wait(ops, 5)
    _decided(ops, monkeypatch, reason)
    assert _record(ops, task) == ("blocked", "ended_early", session, ended)


def test_a_late_decision_of_the_early_stop_check_closes_the_task_in_the_next_pass(
    ops: Ops, monkeypatch: pytest.MonkeyPatch
) -> None:
    task, session = _asked(ops)
    _undecided(ops, task, session)
    _wait(ops)
    _unwatched(ops, task)
    assert _record(ops, task)[1] == "ended_early"
    _decided(ops, monkeypatch, "legitimate")
    assert _pass(ops) == 1
    assert _closed(ops, task)


def test_what_only_the_hourly_look_finds_is_logged_as_a_lost_event(ops: Ops, caplog: pytest.LogCaptureFixture) -> None:
    task, session = _asked(ops)
    _pushed(ops, task, session)
    _wait(ops)
    _unwatched(ops, task)
    jobs._HOURLY.began = ops.hub.clock() - looks.MAKE_UP - timedelta(minutes=1)
    ops.desk.execute("UPDATE hub.core_pull SET state = 'closed' WHERE number = %s", NUMBER)  # nobody tells it
    while not _slot(ops, task):
        assert _pass(ops) == 0
        _wait(ops, 60)
    assert _pass(ops) == 1
    assert _closed(ops, task)
    lost = f"contexts.pulls_done task={task} closed by the hourly look alone: its event was lost"
    assert [record.levelname for record in caplog.records if record.getMessage() == lost] == ["ERROR"]


# ------------------------------------------------------------------------------------------ passes, races, restarts


def test_a_prompt_reopens_the_closed_task(ops: Ops) -> None:
    task, session = _asked(ops)
    _turn(ops, session)
    _wait(ops)
    assert _pass(ops) == 1
    _prompt(ops, task)
    assert _state(ops, task)[0] != "closed"
    assert _pass(ops) == 0


def test_a_prompt_between_the_read_and_the_lock_keeps_the_task_open(ops: Ops, monkeypatch: pytest.MonkeyPatch) -> None:
    """The rule is read again under the task's lock (`close_if_delivered`)."""
    task, session = _asked(ops)
    _turn(ops, session)
    _wait(ops)
    lock = taskstate.lock_task

    def prompted_first(connection: Any, task_id: UUID) -> Any:
        _prompt(ops, task)
        return lock(connection, task_id)

    monkeypatch.setattr(delivered, "lock_task", prompted_first)
    assert _pass(ops) == 0
    assert _state(ops, task)[0] != "closed"
    assert audit_rows(ops.desk, "task.close") == []


def test_two_hubs_close_a_task_once(ops: Ops) -> None:
    """A second pass that decided before the first one committed finds the task closed under its lock."""
    task, session = _asked(ops)
    _turn(ops, session)
    _wait(ops)
    now = ops.hub.clock()
    with ops.hub.pool.connection() as connection:
        assert delivered.held(connection, UUID(task), now).why is None
    assert _pass(ops) == 1
    with ops.hub.pool.connection() as connection, connection.transaction():
        assert delivered.close_if_delivered(connection, UUID(task), now, Effects()) is None
    assert len(audit_rows(ops.desk, "task.close")) == 1


def test_a_pass_looks_at_its_limit_and_goes_on_and_a_restart_begins_again(
    ops: Ops, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Tasks the rule holds open never keep a later one from its turn; the position is no fact, so a hub that
    restarted finds every task again."""
    monkeypatch.setattr(delivered, "LIMIT", 1)
    monkeypatch.setattr(delivered.candidates, "__defaults__", (delivered.FIRST, 1))
    held, finished = sorted([_asked(ops), _asked(ops)])
    _silent(ops, *held)
    _turn(ops, finished[1])
    _wait(ops)
    assert _pass(ops) == 0  # the first task, held open
    _restart()  # the hub restarts
    assert _pass(ops) == 0
    assert _pass(ops) == 1  # the next pass goes on after it
    assert _closed(ops, finished[0])
    assert _state(ops, held[0])[0] == "idle"


@pytest.mark.parametrize("merged", [False, True])
def test_a_pass_waits_for_a_held_lock_only_a_moment_and_takes_the_task_again(
    ops: Ops, owner: psycopg.Connection[Any], caplog: pytest.LogCaptureFixture, merged: bool
) -> None:
    """Red before: the step waited for the global audit lock as long as another transaction held it, with a thread of
    the job runner and a connection of the pool."""
    task, session = _asked(ops)
    _turn(ops, session)
    if merged:
        _merged(ops, task, session)
    _wait(ops)
    with owner.transaction():
        wait_audit_lock(owner)
        began = perf_counter()
        assert _pass(ops) == 0
        assert perf_counter() - began < 5  # it would never end otherwise
    assert UUID(task) in {**jobs._ENDED.left(), **jobs._DELIVERED.left()}
    assert not [line for line in caplog.messages if "failed" in line]  # a refused step is no failure
    assert _state(ops, task)[0] == "idle"
    _wait(ops, delivered.RECENT.total_seconds() + 60)  # nothing but the place it kept names it any more
    assert _pass(ops) == 1
    assert _closed(ops, task)
    assert {**jobs._ENDED.left(), **jobs._DELIVERED.left()} == {}


def test_a_failing_task_does_not_stop_the_pass(
    ops: Ops, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    failing, other = sorted([_asked(ops), _asked(ops)])
    for _task, session in (failing, other):
        _turn(ops, session)
    _wait(ops)
    close = delivered.close_if_delivered

    def broken(connection: Any, task_id: UUID, now: datetime, effects: Effects) -> str | None:
        if str(task_id) == failing[0]:
            raise RuntimeError("a defect of one task")
        return close(connection, task_id, now, effects)

    monkeypatch.setattr(delivered, "close_if_delivered", broken)
    assert _pass(ops) == 1
    assert _closed(ops, other[0])
    assert _state(ops, failing[0])[0] == "idle"
    assert f"contexts.pulls_done task={failing[0]} failed" in caplog.messages


def test_a_failing_close_of_ended_pull_requests_stops_neither_rule(
    ops: Ops, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """Red before: the first task whose close raised ended the whole pass, in every pass, so no task without a pull
    request closed any more."""
    failing, other = sorted([_asked(ops), _asked(ops)])
    review = _asked(ops)
    for _task, session in (failing, other, review):
        _turn(ops, session)
    _merged(ops, *failing)
    _merged(ops, *other, OTHER)
    _wait(ops)
    book, close = completion.complete_if_done, delivered.close_if_delivered

    def refuse(task_id: UUID) -> None:
        if str(task_id) == failing[0]:
            raise RuntimeError("a defect of one task")

    def booked(connection: Any, task_id: UUID, now: datetime, effects: Effects) -> completion.Verdict:
        refuse(task_id)
        return book(connection, task_id, now, effects)

    def closed(connection: Any, task_id: UUID, now: datetime, effects: Effects) -> str | None:
        refuse(task_id)
        return close(connection, task_id, now, effects)

    monkeypatch.setattr(completion, "complete_if_done", booked)
    monkeypatch.setattr(delivered, "close_if_delivered", closed)
    assert _pass(ops) == 2
    assert _closed(ops, other[0])
    assert _closed(ops, review[0])
    assert _state(ops, failing[0])[0] == "idle"
    reasons = {row[3]["reason"] for row in audit_rows(ops.desk, "task.close")}
    assert reasons == {completion.REASON, delivered.REASON}
    assert caplog.messages.count(f"contexts.pulls_done task={failing[0]} failed") == 2  # once per rule


# ------------------------------------------------------------------------------------------ the statements


@pytest.mark.parametrize("statement", ["_TURN", "_OPEN_PULL", "_WAITS", "_AFTER_STOP"])
def test_the_rule_reads_the_events_and_links_of_its_task_alone(
    ops: Ops, owner: psycopg.Connection[Any], statement: str
) -> None:
    """Every table that grows with the platform's use is read by an index (ADR-1191). `enable_seqscan` off makes the
    plan independent of the few rows of a test: a table without a usable index is scanned all the same."""
    parameters: Any = {
        "task": str(uuid7()),
        "quiet": ops.hub.clock(),
        "roles": list(delivered.OWN_ROLES),
        "running": list(completion.RUNNING),
    }
    if statement == "_WAITS":
        text, parameters = completion._WAITS, ([UUID(uuid7())], ops.hub.clock(), completion.ALL)
    elif statement == "_AFTER_STOP":
        text, parameters = completion._AFTER_STOP, (str(uuid7()),)
    else:
        text = getattr(delivered, statement)
    with owner.transaction():
        owner.execute("SET LOCAL enable_seqscan = off")
        [(plan,)] = owner.execute("EXPLAIN (FORMAT JSON) " + text, parameters).fetchall()
    nodes, scanned = [plan[0]["Plan"]], []
    while nodes:
        node = nodes.pop()
        nodes += node.get("Plans", [])
        if node["Node Type"] == "Seq Scan":
            scanned.append(node["Relation Name"])
    assert not set(scanned) & {
        "event",
        "session",
        "session_transition",
        "task",
        "core_pull",
        "core_pull_task",
        "pr_involvement",
        "pr_link",
        "early_stop_event",
        "operation",
        "device",
    }, scanned
