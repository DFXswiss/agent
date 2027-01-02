"""The count of the standstills with open work (ADR-4783, `agent_hub.attention.standstill`): once per cause after ten
minutes, with whether the record names a reason, by the beginning of the whole standstill; what counts as open work; and
the next step of the hub, stored and derived again where a record lacks it or contradicts it."""

from __future__ import annotations

import logging
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

import psycopg
import pytest

from agent_hub import signals
from agent_hub.attention import jobs, standstill, store
from agent_hub.attention import signals as attention_signals
from agent_hub.attention.derive import CATEGORIES, HUB_NEXT, NEXT_STEPS, UNNAMED_REASONS
from agent_hub.audit import chain
from agent_hub.audit.chain import AuditRow, append_audit
from agent_hub.crypto.encoding import format_time
from agent_hub.notifications import signals as notification_signals
from agent_hub.operations import jobs as operation_jobs
from agent_hub.registry import JOBS, concat_sequences
from agent_hub.sessions.work import RETRY_STARTS
from agent_hub.stream import presence
from agent_hub.stream.publish import MemoryPublisher
from tests.platform.hub.attention.support import Situation, attention_frames
from tests.platform.hub.attention.test_pulls import Pulls
from tests.platform.hub.held_lock import brief, held
from tests.platform.hub.orgs.support import new_id
from tests.platform.hub.tasks.support import audit_rows
from tests.platform.hub.tasks.test_queue import announce, withdraw


def _run(situation: Situation) -> int:
    return standstill.count(situation.hub.app.state.hub)


def _details(situation: Situation) -> list[dict[str, Any]]:
    return [row[3] for row in audit_rows(situation.desk, standstill.AUDIT)]


def _open_todo(situation: Situation, task: str) -> None:
    """An open to-do of the task, as an order leaves it."""
    now = situation.hub.clock()
    situation.desk.execute(
        "INSERT INTO hub.task_todo_item (id, org_id, wg_id, task_id, position, origin, created_at, state, state_at)"
        " VALUES (%s, %s, %s, %s, 1, 'order', %s, 'open', %s)",
        new_id(),
        situation.desk.org,
        situation.desk.wg,
        task,
        now,
        now,
    )
    situation.desk.execute("UPDATE hub.task SET open_todos = 1 WHERE id = %s", task)


def _resting(situation: Situation, *, todo: bool = False) -> str:
    """An idle task, with an open to-do where `todo`, and its derived record."""
    task = situation.insert_task(situation.desk.wg, situation.scene.writer.id, state="idle")
    if todo:
        _open_todo(situation, task)
    situation.refresh(task)
    return task


def _stored(situation: Situation, task: str) -> str | None:
    [(found,)] = situation.desk.rows("SELECT hub_next FROM hub.task_attention WHERE task_id = %s", task)
    return found if found is None else str(found)


def _refused(situation: Situation, session: str) -> None:
    """The guest refused a prompt: consumed without a turn."""
    row = AuditRow(
        at=situation.hub.clock(),
        actor_kind="device",
        actor_id=UUID(situation.scene.device.id),
        action="session.prompt_refused",
        result="ok",
        session_id=UUID(session),
        detail={"reason": "unregistered"},
    )
    with situation.hub.pool.connection() as connection, connection.transaction():
        append_audit(connection, row)


def _test_run(situation: Situation, session: str, vm: str | None = "waiting") -> str:
    """An executing `test.run` of the session, whose runner says what of its VM (None: nothing)."""
    operation, now = new_id(), situation.hub.clock()
    situation.desk.execute(
        "INSERT INTO hub.operation (id, task_id, session_id, org_id, wg_id, device_id, actor_id, type, state,"
        " created_at, decided_at, test_vm) SELECT %s, task_id, id, org_id, wg_id, device_id, owner_id, 'test.run',"
        " 'executing', %s, %s, %s FROM hub.session WHERE id = %s",
        operation,
        now,
        now,
        vm,
        session,
    )
    return operation


def _place(situation: Situation, operation: str) -> None:
    """The test runs on the device of the scene; nothing is written to its task."""
    now = situation.hub.clock()
    situation.desk.execute(
        "INSERT INTO hub.work_start (session_id, caller, ticket, cpus, memory_mib, kind, created_at, expires_at,"
        " retry_at, operation_id) SELECT session_id, device_id, %s, 1, 2048, 'run', %s, %s, %s, id FROM hub.operation"
        " WHERE id = %s",
        operation.replace("-", "")[-16:],
        now,
        now + timedelta(hours=1),
        now,
        operation,
    )
    situation.desk.execute(
        "INSERT INTO hub.run_placement (id, work_start, operation_id, session_id, task_id, source, target, cpus,"
        " memory_mib, disk_mib, state, created_at, expires_at, accepted_at, started_at)"
        " SELECT %s, w.seq, w.operation_id, w.session_id, w.task_id, w.caller, %s, 1, 2048, 15360, 'running', %s, %s,"
        " %s, %s FROM hub.work_start w WHERE w.operation_id = %s",
        new_id(),
        situation.scene.device.id,
        now,
        now + timedelta(hours=1),
        now,
        now,
        operation,
    )


def _stands(situation: Situation, task: str) -> Any:
    [(found,)] = situation.desk.rows("SELECT stands_since FROM hub.task_attention WHERE task_id = %s", task)
    return found


def _helper(situation: Situation, session: str) -> str:
    """A subagent of the session, not started yet."""
    situation.hub.clock.advance(1)
    operation, answer = situation.ops.decide(session, "subagent.request", dedupe="helper")
    child = str(answer["child_session_id"])
    situation.scene.sessions[child] = situation.scene.sessions[session]
    situation.ops.finish(operation)
    return child


def test_the_job_is_discovered() -> None:
    [found] = [job for job in concat_sequences(JOBS) if job.name == "attention.standstill"]
    assert found.run is standstill.count
    assert found.interval_seconds == jobs.INTERVAL_SECONDS
    assert found.wakeable  # a pass that met a held lock runs again soon


def test_a_test_beside_a_refused_operation_begins_and_ends_the_standstill(situation: Situation) -> None:
    """The record names what a person must decide all the time; the state of the task says whether the test runs."""
    context = situation.hub.app.state.hub
    task, session = situation.working()
    _open_todo(situation, task)
    operation = _test_run(situation, session)
    situation.refused(session, "github.push", "secret_detected")
    situation.step(session, "idle")
    assert (situation.kind(task), _stored(situation, task)) == (("blocked", "operation_refused"), "person")
    assert _stands(situation, task) == situation.hub.clock()
    situation.hub.clock.advance(300)
    _place(situation, operation)
    assert operation_jobs.settle_lagging(context) == 1
    assert (_stored(situation, task), _stands(situation, task)) == ("person", None)
    situation.hub.clock.advance(3600)
    assert _run(situation) == 0
    situation.desk.execute(
        "UPDATE hub.run_placement SET state = 'lost', ended_at = %s WHERE operation_id = %s",
        situation.hub.clock(),
        operation,
    )
    assert operation_jobs.settle_lagging(context) == 1
    assert _stands(situation, task) == situation.hub.clock()


def test_the_record_follows_the_begin_and_the_end_of_its_test_by_their_signal(
    situation: Situation, bound: None, caplog: pytest.LogCaptureFixture
) -> None:
    """KONZEPT E-105: no pass of a job is needed, and the recheck finds nothing left to correct."""
    task, session = situation.working()
    operation = _test_run(situation, session)
    situation.step(session, "idle")
    assert (_stored(situation, task), _stands(situation, task)) == ("continues", situation.hub.clock())
    situation.hub.clock.advance(5)

    def moved() -> None:
        signals.emit("run.placement", task_id=UUID(task))
        notification_signals.wait()

    _place(situation, operation)
    moved()
    assert (_stored(situation, task), _stands(situation, task)) == ("works", None)
    situation.hub.clock.advance(5)
    situation.desk.execute("UPDATE hub.run_placement SET state = 'lost', ended_at = %s", situation.hub.clock())
    moved()
    assert (_stored(situation, task), _stands(situation, task)) == ("continues", situation.hub.clock())
    with caplog.at_level(logging.INFO, logger="agent_hub.attention"):
        jobs.recheck(situation.hub.app.state.hub)
    assert "corrected" not in caplog.text


def test_a_held_lock_leaves_the_record_of_a_device_to_the_recheck(
    situation: Situation, caplog: pytest.LogCaptureFixture
) -> None:
    """The work of a signal waits for no held lock: the job finds the record and logs the correction."""
    context = situation.hub.app.state.hub
    task, session = situation.working()
    situation.step(session, "idle")
    situation.prompt(task)
    device = situation.scene.device.id
    situation.desk.execute("UPDATE hub.device SET offline_since = %s WHERE id = %s", situation.hub.clock(), device)
    with held(context.pool):
        assert brief(lambda: attention_signals.follow_device(context, UUID(device))) == 0
    assert _stored(situation, task) == "continues"
    with caplog.at_level(logging.INFO, logger="agent_hub.attention"):
        jobs.recheck(context)
    assert _stored(situation, task) == "unknown"
    assert f"attention.recheck corrected=1 tasks={task}" in caplog.text


def test_a_reason_time_alone_ends_is_no_correction(situation: Situation, caplog: pytest.LogCaptureFixture) -> None:
    """No signal announces that the bound of an unread result passed, so nothing was lost when the job finds it."""
    context = situation.hub.app.state.hub
    task = _resting(situation)
    unread = (
        "UPDATE hub.task_attention SET category = 'blocked', reason = 'result_unread', hub_next = 'continues'"
        " WHERE task_id = %s"
    )
    situation.desk.execute(unread, task)
    with caplog.at_level(logging.INFO, logger="agent_hub.attention"):
        jobs.recheck(context)
    assert situation.kind(task) == ("done", "idle")
    assert "corrected" not in caplog.text


@pytest.mark.parametrize("signal", ["log.appended", "device.retired"])
def test_a_task_that_waits_for_a_place_follows_the_devices_by_their_signal(
    situation: Situation, bound: None, signal: str
) -> None:
    """The assignment of a device ends, or the device is retired: the waiting task needs a person from then on."""
    wg, owner = situation.desk.wg, situation.scene.writer.id
    task = situation.insert_task(wg, owner, state="scheduling")
    situation.refresh(task)
    assert situation.kind(task) == ("pending", "queued")
    if signal == "log.appended":
        situation.desk.execute("UPDATE hub.wg_device SET unassigned_seq = 1 WHERE wg_id = %s", wg)
        signals.emit(signal, org_id=UUID(situation.desk.org), seq=1)
    else:
        situation.desk.execute(
            "UPDATE hub.device SET state = 'removed', retired_at = %s, retired_by = %s, retire_reason = 'gone'",
            situation.hub.clock(),
            owner,
        )
        signals.emit(signal, device_id=UUID(situation.scene.device.id))
    notification_signals.wait()
    assert situation.kind(task) == ("needs_decision", "device_missing")


def test_a_wait_ends_with_its_time_and_not_with_a_pass_of_the_recheck(
    situation: Situation, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The record that begins to wait wakes the job of the times, which derives it when the time has passed and wakes
    itself for the next one. A continued turn counts as due for `RETRY_STARTS` past its time: another time to wait
    for."""
    context = situation.hub.app.state.hub
    woken: list[tuple[str, float]] = []

    def wake(name: str, after: float = 0.0) -> None:
        if name == attention_signals.WAITS:  # a moved record wakes the count of the organizations as well
            woken.append((name, after))

    monkeypatch.setattr(attention_signals, "wake", wake)
    waits = []
    for seconds in (20, 45, 600):
        task, session = situation.working()
        situation.step(session, "idle")
        until = situation.hub.clock() + timedelta(seconds=seconds)
        situation.desk.execute("UPDATE hub.session SET retry_wait_until = %s WHERE id = %s", until, session)
        situation.refresh(task)
        assert situation.kind(task) == ("blocked", "model_retry")
        waits.append((task, until))
    assert woken == [("attention.waits", 0.0)] * 3
    woken.clear()
    first, second, last = waits

    def left(until: datetime) -> list[tuple[str, float]]:
        return [("attention.waits", (until - situation.hub.clock()).total_seconds())]

    def follow(at: datetime) -> int:
        situation.hub.clock.advance((at - situation.hub.clock()).total_seconds())
        woken.clear()
        return attention_signals.follow_times(context)

    assert attention_signals.follow_times(context) == 0
    assert woken == left(first[1])
    assert follow(first[1]) == 1  # its turn starts now: the record names the end of that bound
    assert situation.kind(first[0]) == ("blocked", "model_retry")
    assert woken == [("attention.waits", 0.0), *left(second[1])]
    assert follow(first[1] + RETRY_STARTS) == 2  # meanwhile the turn of the second one starts as well
    assert (situation.kind(first[0]), situation.kind(second[0])) == (("done", "idle"), ("blocked", "model_retry"))
    assert woken == [("attention.waits", 0.0), *left(second[1] + RETRY_STARTS)]
    assert follow(second[1] + RETRY_STARTS) == 1
    assert situation.kind(second[0]) == ("done", "idle")
    assert woken == []  # the last one lies behind the next pass of the job, which finds it in time
    assert situation.kind(last[0]) == ("blocked", "model_retry")


def test_the_job_of_the_times_is_discovered() -> None:
    [found] = [job for job in concat_sequences(JOBS) if job.name == attention_signals.WAITS]
    assert found.run is attention_signals.follow_times
    assert found.wakeable


@pytest.mark.parametrize("what", ["turn", "helper starts", "prompt", "test elsewhere"])
def test_the_record_follows_a_device_that_goes_silent_and_returns_by_its_signal(
    situation: Situation, bound: None, what: str
) -> None:
    """A turn and a test that runs there for a session elsewhere move the state of the task; a start and a waiting
    prompt leave it as it is, and the record follows all the same."""
    task, session = situation.working()
    device, before = situation.scene.device.id, "works"
    if what == "helper starts":
        child = _helper(situation, session)
        situation.desk.execute(
            "UPDATE hub.session SET state = 'agent_starting', device_id = %s WHERE id = %s", device, child
        )
        situation.step(session, "idle")
        before = "continues"
    elif what == "prompt":
        situation.step(session, "idle")
        situation.hub.clock.advance(1)
        situation.prompt(task)
        before = "continues"
    elif what == "test elsewhere":
        operation = _test_run(situation, session)
        _place(situation, operation)
        situation.step(session, "idle")
        situation.desk.execute(
            "UPDATE hub.session SET device_id = %s WHERE id = %s", situation.scene.other_device.id, session
        )
    assert _stored(situation, task) == before
    situation.hub.clock.advance(5)
    silent = situation.hub.clock()
    situation.desk.execute("UPDATE hub.device SET offline_since = %s WHERE id = %s", silent, device)
    presence.announce_presence(device, False)
    notification_signals.wait()
    assert _stored(situation, task) == "unknown"
    assert _stands(situation, task) is not None
    situation.desk.execute("UPDATE hub.device SET offline_since = NULL WHERE id = %s", device)
    presence.announce_presence(device, True)
    notification_signals.wait()
    assert _stored(situation, task) == before


@pytest.mark.parametrize("step", ["moved", "refresh"])
def test_a_task_whose_recheck_fails_holds_back_no_other(
    situation: Situation, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, step: str
) -> None:
    context = situation.hub.app.state.hub
    tasks = []
    for _ in range(3):
        task, session = situation.working()
        situation.step(session, "idle")
        situation.prompt(task)
        tasks.append(task)
    # the device of the waiting prompts goes silent without a word
    situation.desk.execute("UPDATE hub.device SET offline_since = %s", situation.hub.clock())
    broken = tasks[0]
    works = getattr(store, step)

    def failing(connection: Any, given: Any, *rest: Any, **named: Any) -> Any:
        if broken in ([str(task) for task in given] if step == "moved" else [str(given)]):
            raise ValueError("no record")
        return works(connection, given, *rest, **named)

    with monkeypatch.context() as patched:
        patched.setattr(store, step, failing)
        jobs.recheck(context)
    assert [_stored(situation, task) for task in tasks] == ["continues", "unknown", "unknown"]
    assert (f"look task={broken} failed" if step == "moved" else f"refresh of task {broken} failed") in caplog.text
    jobs.recheck(context)
    assert _stored(situation, broken) == "unknown"


def test_a_task_whose_look_fails_holds_back_no_other_that_follows_its_device(
    situation: Situation, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    context, device = situation.hub.app.state.hub, UUID(situation.scene.device.id)
    tasks = []
    for _ in range(3):
        task, session = situation.working()
        situation.step(session, "idle")
        situation.prompt(task)
        tasks.append(task)
    situation.desk.execute("UPDATE hub.device SET offline_since = %s", situation.hub.clock())
    broken, moved = tasks[1], store.moved

    def failing(connection: Any, given: Any, *rest: Any, **named: Any) -> Any:
        if broken in [str(task) for task in given]:
            raise ValueError("no record")
        return moved(connection, given, *rest, **named)

    with monkeypatch.context() as patched:
        patched.setattr(store, "moved", failing)
        assert attention_signals.follow_device(context, device) == 2
    assert [_stored(situation, task) for task in tasks] == ["unknown", "continues", "unknown"]
    assert f"attention.follow look task={broken} failed" in caplog.text
    assert attention_signals.follow_device(context, device) == 1


def test_a_silent_part_beside_an_older_wait_names_the_beginning_of_the_silence(situation: Situation) -> None:
    """The subagent's computer goes silent while a test of the task has waited for longer on another one."""
    task, session = situation.working()
    child = _helper(situation, session)
    situation.step(child, "working")
    situation.step(session, "idle")
    situation.desk.execute(
        "UPDATE hub.session SET device_id = %s WHERE id = %s", situation.scene.other_device.id, session
    )
    _test_run(situation, session)
    situation.hub.clock.advance(60)
    silent = situation.hub.clock()
    situation.desk.execute(
        "UPDATE hub.device SET offline_since = %s WHERE id = (SELECT device_id FROM hub.session WHERE id = %s)",
        silent,
        child,
    )
    assert operation_jobs.settle_lagging(situation.hub.app.state.hub) == 1
    record = situation.record(task)
    assert record is not None
    assert (record.kind, record.since) == (("unknown", "device_silent"), silent)
    assert _stands(situation, task) == silent


def test_a_device_that_goes_silent_beside_a_question_begins_a_standstill_and_its_return_ends_it(
    situation: Situation,
) -> None:
    context = situation.hub.app.state.hub
    task, session = situation.working()
    child = _helper(situation, session)
    situation.step(child, "working")
    situation.refused(session, "github.push", "secret_detected")
    situation.step(session, "idle")
    assert (_stored(situation, task), _stands(situation, task)) == ("person", None)
    situation.hub.clock.advance(60)
    silent = situation.hub.clock()
    situation.desk.execute(
        "UPDATE hub.device SET offline_since = %s WHERE id = (SELECT device_id FROM hub.session WHERE id = %s)",
        silent,
        child,
    )
    situation.hub.clock.advance(30)
    assert operation_jobs.settle_lagging(context) == 1
    assert (_stored(situation, task), _stands(situation, task)) == ("person", silent)
    situation.desk.execute("UPDATE hub.device SET offline_since = NULL")
    assert operation_jobs.settle_lagging(context) == 1
    assert (_stored(situation, task), _stands(situation, task)) == ("person", None)


def test_a_test_whose_runner_says_nothing_is_unknown_and_not_counted(situation: Situation) -> None:
    task, session = situation.working()
    _open_todo(situation, task)
    operation = _test_run(situation, session, None)
    situation.step(session, "idle")
    assert (situation.kind(task), _stored(situation, task)) == (("unknown", "test_unreported"), "unknown")
    assert _stands(situation, task) is None
    situation.hub.clock.advance(3600)
    assert _run(situation) == 0
    # from now on the hub knows that it waits
    situation.desk.execute("UPDATE hub.operation SET test_vm = 'waiting' WHERE id = %s", operation)
    assert operation_jobs.settle_lagging(situation.hub.app.state.hub) == 1
    assert (_stored(situation, task), _stands(situation, task)) == ("continues", situation.hub.clock())


def test_a_helper_that_waits_for_its_start_names_the_standstill(situation: Situation) -> None:
    task, session = situation.working()
    _open_todo(situation, task)
    _helper(situation, session)
    situation.step(session, "idle")
    assert (situation.kind(task), _stored(situation, task)) == (("pending", "starting"), "continues")
    situation.hub.clock.advance(601)
    assert _run(situation) == 1
    assert [(row["reason"], row["named"]) for row in _details(situation)] == [("starting", True)]


@pytest.mark.parametrize("step", ["derive", "count"])
def test_a_task_whose_step_fails_holds_back_no_other(
    situation: Situation, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, step: str
) -> None:
    """The oldest standstill fails in every pass; the others are derived and counted all the same."""
    broken = _resting(situation, todo=True)
    situation.hub.clock.advance(1)
    others = [_resting(situation, todo=True) for _ in range(2)]
    situation.hub.clock.advance(601)
    if step == "derive":
        situation.desk.execute("UPDATE hub.task_attention SET hub_next = NULL")
    module, name = (store, "refresh") if step == "derive" else (standstill, "_count_one")
    works = getattr(module, name)

    def failing(connection: Any, task_id: UUID, *rest: Any) -> Any:
        if str(task_id) == broken:
            raise ValueError("no record")
        return works(connection, task_id, *rest)

    with monkeypatch.context() as patched:
        patched.setattr(module, name, failing)
        expected = 3 if step == "derive" else 2  # a record that is not derived keeps its beginning and is counted
        assert _run(situation) == expected
        assert _run(situation) == 0
    assert f"attention.standstill {step} task={broken} failed" in caplog.text
    assert [_stored(situation, task) for task in others] == ["nothing", "nothing"]
    assert _run(situation) == 3 - expected
    assert _stored(situation, broken) == "nothing"


def test_a_held_lock_leaves_the_standstills_to_a_pass_that_follows_soon(situation: Situation) -> None:
    """ADR-4716 section 7: the pass ends within a moment, and what is left over comes first in the next one."""
    task = _resting(situation, todo=True)
    situation.hub.clock.advance(601)
    context = situation.hub.app.state.hub
    with held(context.pool):
        assert brief(lambda: _run(situation)) == 0
        assert [str(left) for left in standstill.STANDING.left()] == [task]
    assert _run(situation) == 1
    assert standstill.STANDING.left() == {}


def test_a_task_with_open_work_is_counted_once_after_ten_minutes(situation: Situation) -> None:
    _resting(situation, todo=True)
    _resting(situation)  # nothing is open: no standstill
    situation.hub.clock.advance(9 * 60)
    assert _run(situation) == 0
    situation.hub.clock.advance(60)
    assert _run(situation) == 1
    assert _details(situation) == [{"reason": "idle", "named": False, "open": "todo", "stood_s": 600}]
    situation.hub.clock.advance(3600)
    assert _run(situation) == 0  # the same standstill


def test_open_work_younger_than_ten_minutes_is_no_standstill_of_an_old_rest(situation: Situation) -> None:
    task = _resting(situation)
    situation.hub.clock.advance(3600)
    _open_todo(situation, task)
    situation.hub.clock.advance(599)
    assert _run(situation) == 0
    situation.hub.clock.advance(1)
    assert _run(situation) == 1
    assert _details(situation)[0]["stood_s"] == 3600 + 600  # the age of the whole standstill


def test_a_standstill_is_counted_as_named_and_again_when_its_reason_goes(situation: Situation) -> None:
    """A task that first stood for a known reason and then without one is found, with the age of the whole standstill;
    another named reason after the first one is the same standstill."""
    task = _resting(situation, todo=True)
    name = (
        "UPDATE hub.task_attention SET category = 'blocked', reason = %s, hub_next = 'person', since = %s"
        " WHERE task_id = %s"
    )
    situation.desk.execute(name, "model_refused", situation.hub.clock(), task)
    situation.hub.clock.advance(601)
    assert _run(situation) == 1
    situation.desk.execute(name, "session_failed", situation.hub.clock(), task)
    situation.hub.clock.advance(601)
    assert _run(situation) == 0
    situation.refresh(task)  # `done/idle`: from now on nothing says why it stands
    assert _run(situation) == 0
    situation.hub.clock.advance(601)
    assert _run(situation) == 1
    assert [(row["reason"], row["named"], row["stood_s"]) for row in _details(situation)] == [
        ("model_refused", True, 601),
        ("idle", False, 1803),
    ]


def test_a_working_and_a_closed_task_are_never_counted(situation: Situation) -> None:
    for state in ("working", "closed"):
        task = situation.insert_task(situation.desk.wg, situation.scene.writer.id, state=state)
        _open_todo(situation, task)
        situation.refresh(task)
    situation.hub.clock.advance(3600)
    assert _run(situation) == 0


def test_a_stuck_record_beside_a_working_subagent_is_not_counted(situation: Situation) -> None:
    """The record names what a person must decide while something of the task still works: it does not stand still."""
    task, session = situation.working()
    _open_todo(situation, task)
    situation.hub.clock.advance(1)
    operation, answer = situation.ops.decide(session, "subagent.request", dedupe="helper")
    child = answer["child_session_id"]
    situation.scene.sessions[child] = (task, situation.desk.wg)
    situation.ops.finish(operation)
    situation.step(child, "working")
    situation.refused(session, "github.push", "secret_detected")
    situation.step(session, "idle")
    assert situation.kind(task) == ("blocked", "operation_refused")
    situation.hub.clock.advance(3600)
    assert _run(situation) == 0
    situation.step(child, "idle")
    situation.hub.clock.advance(601)
    assert _run(situation) == 1
    assert _details(situation) == [{"reason": "operation_refused", "named": True, "open": "todo", "stood_s": 601}]


def test_a_prompt_nobody_took_is_open_work(situation: Situation) -> None:
    task, session = situation.working()
    situation.step(session, "idle")
    assert _stored(situation, task) == "nothing"
    situation.hub.clock.advance(300)
    situation.prompt(task)
    assert _stored(situation, task) == "continues"  # the hub hands it on
    situation.hub.clock.advance(9 * 60)
    assert _run(situation) == 0  # the task rests long enough, the prompt does not wait long enough
    situation.hub.clock.advance(61)
    assert _run(situation) == 1
    [detail] = _details(situation)
    assert (detail["reason"], detail["named"], detail["open"]) == ("device", True, "prompt")


def _prompted(situation: Situation, task: str) -> tuple[str, datetime]:
    """A further prompt of the task's owner: its ID and when the hub received it."""
    situation.prompt(task)
    [(event, at)] = situation.desk.rows(
        "SELECT id::text, received_at FROM hub.event WHERE task_id = %s AND kind = 'prompt'"
        " ORDER BY received_at DESC LIMIT 1",
        task,
    )
    return event, at


def _gone(situation: Situation, task: str, session: str, event: str, by: str) -> None:
    """The device reports in its outbox that the prompt is gone: the withdrawal its author asked for, or the refusal of
    the guest. No job runs."""
    outbox = situation.ops.outbox
    action = "session.prompt_refused"
    detail: dict[str, Any] = {"reason": "unregistered"}
    target: dict[str, Any] = {}
    if by == "withdrawal":
        answer = withdraw(situation.scene.writer.browser, task, event)
        assert (answer.status_code, answer.json()) == (200, {"state": "withdrawing"})
        assert _stored(situation, task) == "continues"  # the device may still hand it on
        action, detail = "session.prompt_withdrawn", {}
        target = {"task_id": task, "target_kind": "event", "target_id": event}
    situation.hub.clock.advance(1)
    seq = outbox.position() + 1
    assert outbox.statuses(outbox.audit(seq, action, detail, session_id=session, **target)) == [(seq, "ok", None)]


def _served(situation: Situation, task: str) -> dict[str, Any]:
    response = situation.scene.writer.browser.get(f"/v1/tasks/{task}")
    assert response.status_code == 200, response.text
    return dict(response.json()["attention"])


@pytest.mark.parametrize("by", ["withdrawal", "refusal"])
def test_a_waiting_prompt_is_a_wait_until_the_device_reports_it_gone(
    situation: Situation, published: MemoryPublisher, by: str
) -> None:
    """KONZEPT E-105 and E-106. Red before: while the prompt waited the task read "Result ready", and after its
    withdrawal or refusal the record said `continues` until the minute job looked."""
    announce(situation.desk, situation.scene.device)
    task, session = situation.working()
    situation.step(session, "idle")
    assert (situation.kind(task), _stored(situation, task)) == (("done", "idle"), "nothing")
    situation.hub.clock.advance(60)
    event, came = _prompted(situation, task)
    waits = _served(situation, task)
    assert (waits["category"], waits["reason"], waits["hub_next"]) == ("pending", "device", "continues")
    assert (waits["agent_state"], waits["situation"], waits["since"]) == ("waits", "pending", format_time(came))
    published.clear()
    _gone(situation, task, session, event, by)
    assert (situation.kind(task), _stored(situation, task)) == (("done", "idle"), "nothing")
    rests = _served(situation, task)
    assert (rests["hub_next"], rests["agent_state"]) == ("nothing", "result")
    assert [data for _wg, data in attention_frames(published)] == [rests]


@pytest.mark.parametrize("by", ["withdrawal", "refusal"])
def test_of_two_waiting_prompts_the_other_one_still_waits(
    situation: Situation, published: MemoryPublisher, by: str
) -> None:
    announce(situation.desk, situation.scene.device)
    task, session = situation.working()
    situation.step(session, "idle")
    first, came = _prompted(situation, task)
    situation.hub.clock.advance(30)
    second, _at = _prompted(situation, task)
    before = situation.record(task)
    assert before is not None
    assert (before.kind, before.since) == (("pending", "device"), came)  # another prompt begins no other wait
    published.clear()
    _gone(situation, task, session, first, by)
    assert (situation.record(task), _stored(situation, task)) == (before, "continues")
    assert attention_frames(published) == []
    _gone(situation, task, session, second, by)
    assert (situation.kind(task), _stored(situation, task)) == (("done", "idle"), "nothing")
    assert [data["hub_next"] for _wg, data in attention_frames(published)] == ["nothing"]


def test_a_refusal_that_names_no_session_takes_no_prompt(situation: Situation) -> None:
    task, session = situation.working()
    situation.step(session, "idle")
    _prompted(situation, task)
    outbox = situation.ops.outbox
    seq = outbox.position() + 1
    refusal = outbox.audit(seq, "session.prompt_refused", {"reason": "unregistered"}, task_id=task)
    assert outbox.statuses(refusal) == [(seq, "ok", None)]
    assert (situation.kind(task), _stored(situation, task)) == (("pending", "device"), "continues")


def test_a_prompt_sent_during_a_turn_waits_since_the_end_of_that_turn(situation: Situation) -> None:
    task, session = situation.working()
    _event, came = _prompted(situation, task)
    situation.hub.clock.advance(40)
    situation.step(session, "idle")
    found = situation.record(task)
    assert found is not None
    assert (found.kind, found.since) == (("pending", "device"), situation.hub.clock())
    assert found.since > came
    situation.hub.clock.advance(5)
    situation.step(session, "working")
    situation.step(session, "idle")  # that turn took it
    assert (situation.kind(task), _stored(situation, task)) == (("done", "idle"), "nothing")


def test_a_prompt_sent_during_a_turn_and_never_taken_is_open_work_and_a_withdrawn_one_is_not(
    situation: Situation,
) -> None:
    task, session = situation.working()
    situation.hub.clock.advance(5)
    situation.prompt(task)
    situation.step(session, "idle")
    assert _stored(situation, task) == "continues"
    [(event,)] = situation.desk.rows(
        "SELECT id FROM hub.event WHERE task_id = %s AND kind = 'prompt' ORDER BY received_at DESC LIMIT 1", task
    )
    now = situation.hub.clock()
    withdraw = (
        "INSERT INTO hub.prompt_withdrawal (event_id, task_id, requested_by, requested_at, withdrawn_at)"
        " VALUES (%s, %s, %s, %s, %s)"
    )
    situation.desk.execute(withdraw, event, task, situation.scene.writer.id, now, now)
    situation.hub.clock.advance(601)
    assert _run(situation) == 0
    situation.desk.execute("DELETE FROM hub.prompt_withdrawal WHERE event_id = %s", event)
    assert _run(situation) == 1
    assert _details(situation)[0]["open"] == "prompt"


@pytest.mark.parametrize("taken_by", ["turn", "refusal"])
def test_of_two_prompts_sent_during_a_turn_the_second_waits_until_it_is_taken_too(
    situation: Situation, taken_by: str
) -> None:
    """Every later turn, and every refusal of the guest, takes one prompt: the newer one still waits after the first."""
    task, session = situation.working()
    situation.hub.clock.advance(5)
    situation.prompt(task)
    situation.prompt(task)
    situation.step(session, "idle")
    situation.hub.clock.advance(5)

    def take() -> None:
        if taken_by == "turn":
            situation.step(session, "working")
            situation.step(session, "idle")
        else:
            situation.hub.clock.advance(1)
            _refused(situation, session)
        situation.refresh(task)

    take()
    assert _stored(situation, task) == "continues"
    situation.hub.clock.advance(601)
    assert _run(situation) == 1
    assert _details(situation)[0]["open"] == "prompt"
    take()
    assert _stored(situation, task) == "nothing"
    situation.hub.clock.advance(601)
    assert _run(situation) == 0


def test_an_open_pull_request_is_open_work_and_an_ended_one_is_not(situation: Situation) -> None:
    pulls = Pulls(situation)
    pulls.link(1, state="open")
    situation.refresh(pulls.task)
    ended = Pulls(situation)
    ended.links = 10
    ended.link(2, state="closed")
    situation.refresh(ended.task)
    assert situation.kind(ended.task) == ("done", "idle")
    situation.hub.clock.advance(601)
    assert _run(situation) == 1
    [detail] = _details(situation)
    assert detail["open"] == "pull"
    assert detail["reason"].startswith("pull_")
    assert detail["named"] is (detail["reason"] not in UNNAMED_REASONS)


def test_an_open_obligation_of_a_merge_is_open_work(situation: Situation) -> None:
    task = _resting(situation)
    situation.desk.execute(
        "INSERT INTO hub.merge_obligation (id, org_id, wg_id, task_id, epoch, tag, opened_at)"
        " VALUES (%s, %s, %s, %s, 1, %s, %s)",
        new_id(),
        situation.desk.org,
        situation.desk.wg,
        task,
        "t" * 42 + "A",
        situation.hub.clock(),
    )
    situation.hub.clock.advance(601)
    assert _run(situation) == 1
    assert _details(situation) == [{"reason": "idle", "named": False, "open": "merge", "stood_s": 601}]


def test_every_wait_is_counted_with_its_cause(situation: Situation) -> None:
    """A wait for GitHub's quota, one for a test machine and an operation nobody carries out yet: all stand still, and
    the record names the cause of each."""
    task, session = situation.working()
    _open_todo(situation, task)
    until = situation.hub.clock() + timedelta(hours=1)
    situation.desk.execute("UPDATE hub.session SET github_wait_until = %s WHERE id = %s", until, session)
    situation.step(session, "idle")
    assert _stored(situation, task) == "continues"
    queued, other = situation.working()
    _open_todo(situation, queued)
    _test_run(situation, other)
    situation.refresh(queued)
    # its turn still runs, and the record names that
    assert (situation.kind(queued), _stored(situation, queued)) == (("working", "working"), "works")
    situation.step(other, "idle")
    assert (situation.kind(queued), _stored(situation, queued)) == (("pending", "test_vm"), "continues")
    accepted, third = situation.working()
    _open_todo(situation, accepted)
    situation.hub.clock.advance(1)
    situation.ops.decide(third, "github.comment")
    situation.step(third, "idle")
    assert (situation.kind(accepted), _stored(situation, accepted)) == (("pending", "operation"), "continues")
    situation.hub.clock.advance(601)
    assert _run(situation) == 3
    assert sorted((row["reason"], row["named"], row["open"]) for row in _details(situation)) == [
        ("github_wait", True, "todo"),
        ("operation", True, "todo"),
        ("test_vm", True, "todo"),
    ]


def test_a_task_whose_test_or_helper_runs_is_not_counted(situation: Situation) -> None:
    """The reasons of the category `working` name what runs as long as something does."""
    task, session = situation.working()
    _open_todo(situation, task)
    _place(situation, _test_run(situation, session))
    situation.step(session, "idle")
    assert (situation.kind(task), _stored(situation, task)) == (("working", "operation"), "works")
    helped, other = situation.working()
    _open_todo(situation, helped)
    child = _helper(situation, other)
    situation.step(child, "working")
    _test_run(situation, child)
    situation.step(other, "idle")
    assert (situation.kind(helped), _stored(situation, helped)) == (("working", "subagents"), "works")
    situation.hub.clock.advance(3600)
    assert _run(situation) == 0


def test_a_pass_takes_a_share_and_the_rest_follows(situation: Situation, monkeypatch: pytest.MonkeyPatch) -> None:
    """The first pass after a deployment finds every task that rests: none is lost, and one that always fails does not
    use up the share of the others."""
    woken: list[tuple[str, float]] = []
    monkeypatch.setattr(standstill, "PER_PASS", 2)
    monkeypatch.setattr(standstill, "wake", lambda name, after: woken.append((name, after)))
    tasks = [_resting(situation, todo=True) for _ in range(5)]
    situation.desk.execute("UPDATE hub.task_attention SET hub_next = NULL")
    situation.hub.clock.advance(601)
    again = ("attention.standstill", 1.0)
    assert [_run(situation), _run(situation)] == [0, 0]  # four of five records derived
    assert woken == [again, again]
    works = standstill._count_one

    def failing(connection: Any, task_id: UUID, now: Any) -> bool | None:
        if str(task_id) == tasks[0]:
            raise ValueError("no record")
        return works(connection, task_id, now)

    with monkeypatch.context() as patched:
        patched.setattr(standstill, "_count_one", failing)
        assert [_run(situation), _run(situation), _run(situation)] == [2, 2, 0]
    assert woken == [again] * 4
    assert _run(situation) == 1
    assert len(_details(situation)) == 5


@pytest.mark.parametrize("step", ["derive", "count"])
def test_one_statement_of_a_search_reads_a_page_and_the_pass_goes_on_behind_it(
    situation: Situation, monkeypatch: pytest.MonkeyPatch, step: str
) -> None:
    """No statement answers or looks at more than `PAGE` records; a page without work, or of tasks that fail, hides
    nothing behind it."""
    monkeypatch.setattr(standstill, "PAGE", 2)
    first = [_resting(situation, todo=step == "derive") for _ in range(3)]
    situation.hub.clock.advance(1)
    last = [_resting(situation, todo=True) for _ in range(2)]
    situation.hub.clock.advance(601)
    if step == "derive":
        situation.desk.execute("UPDATE hub.task_attention SET hub_next = NULL")
    query = standstill._UNDERIVED if step == "derive" else standstill._FOUND
    with situation.hub.pool.connection() as connection:
        before = situation.hub.clock() - standstill.STANDSTILL_AFTER
        params = {**standstill.FIRST, "before": before, "page": 2}
        assert len(connection.execute(query, params).fetchall()) == 2
        pages = list(standstill._Pages(connection, query, before=before))
    due = [*first, *last] if step == "derive" else last
    assert sorted(str(task) for page in pages for task in page) == sorted(due)
    assert all(len(page) <= 2 for page in pages)
    refreshes = store.refresh

    def failing(connection: Any, task_id: UUID, *rest: Any) -> bool:
        if str(task_id) in first:
            raise ValueError("no record")
        return refreshes(connection, task_id, *rest)

    monkeypatch.setattr(store, "refresh", failing)
    assert _run(situation) == len(due)  # a record that is not derived is counted all the same
    assert [_stored(situation, task) for task in last] == ["nothing", "nothing"]


@pytest.mark.parametrize("contradiction", ["works", "person", "merges", "NULL"])
def test_a_next_step_that_is_missing_or_contradicts_its_category_is_derived_again(
    situation: Situation, contradiction: str
) -> None:
    """A hub of the release before changes the category of a record and leaves its `hub_next` (rolling start)."""
    task = _resting(situation)
    value = None if contradiction == "NULL" else contradiction
    situation.desk.execute("UPDATE hub.task_attention SET hub_next = %s WHERE task_id = %s", value, task)
    assert _run(situation) == 0
    assert _stored(situation, task) == "nothing"


def test_every_contradiction_of_a_record_is_found_and_nothing_else(situation: Situation) -> None:
    """Each reason with each next step: the search names the record exactly when the derivation never gives the two
    together, and a pass leaves none behind."""
    task = _resting(situation)
    write = "UPDATE hub.task_attention SET category = %s, reason = %s, hub_next = %s WHERE task_id = %s"
    for category, (_order, reasons) in CATEGORIES.items():
        for reason in reasons:
            for step in HUB_NEXT:
                situation.desk.execute(write, category, reason, step, task)
                steps = NEXT_STEPS[category]
                wrong = reason != "closed" and step not in steps.get(reason, steps[""])
                with situation.hub.pool.connection() as connection:
                    [found] = standstill._Pages(connection, standstill._UNDERIVED)
                assert (found != []) is wrong, (category, reason, step)
    for category, reason, step in (
        ("blocked", "session_failed", "watches_pull"),
        ("blocked", "model_retry", "person"),
        ("done", "pull_person", "watches_pull"),
        ("done", "pull_checks_red", "person"),
        ("done", "idle", "watches_pull"),
        ("pending", "test_vm", "works"),
    ):
        situation.desk.execute(write, category, reason, step, task)
        assert _run(situation) == 0
        assert (situation.kind(task), _stored(situation, task)) == (("done", "idle"), "nothing")


def test_two_passes_side_by_side_count_a_standstill_once(situation: Situation) -> None:
    _resting(situation, todo=True)
    situation.hub.clock.advance(601)
    with ThreadPoolExecutor(2) as pool:
        counted = list(pool.map(lambda _pass: _run(situation), range(2)))
    assert sum(counted) + _run(situation) == 1  # a pass that met the lock leaves the count to the next one
    assert len(_details(situation)) == 1


def test_a_record_of_an_older_release_says_unknown_until_the_job_derives_it(
    situation: Situation, published: MemoryPublisher
) -> None:
    task = _resting(situation)
    assert _stored(situation, task) == "nothing"
    began = situation.record(task)
    assert began is not None
    situation.desk.execute(
        "UPDATE hub.task_attention SET hub_next = NULL, stands_since = NULL, cause_since = NULL WHERE task_id = %s",
        task,
    )
    situation.hub.clock.advance(60)
    path = f"/v1/tasks/{task}"
    older = situation.scene.writer.browser.get(path).json()["attention"]
    assert (older["hub_next"], older["stands_since"]) == ("unknown", None)
    published.clear()
    assert _run(situation) == 0
    derived = situation.scene.writer.browser.get(path).json()["attention"]
    # the beginning of the record is the best known beginning of its standstill
    assert (derived["hub_next"], derived["stands_since"]) == ("nothing", derived["since"])
    assert [(data["task_id"], data["hub_next"]) for _wg, data in attention_frames(published)] == [(task, "nothing")]
    published.clear()
    assert _run(situation) == 0
    assert attention_frames(published) == []


def test_the_time_a_task_was_closed_by_an_older_hub_is_no_standstill(situation: Situation) -> None:
    """A hub of the release before closes a task and leaves the beginnings on its record (rolling start): a task opened
    again after that stands still since it was opened, not since before the close."""
    task = _resting(situation, todo=True)
    began = _stands(situation, task)
    assert began is not None
    situation.desk.execute("UPDATE hub.task_attention SET reason = 'closed' WHERE task_id = %s", task)
    situation.hub.clock.advance(3600)
    situation.refresh(task)
    assert (situation.kind(task), _stands(situation, task)) == (("done", "idle"), began + timedelta(seconds=3600))
    assert _run(situation) == 0
    situation.hub.clock.advance(601)
    assert _run(situation) == 1
    assert [row["stood_s"] for row in _details(situation)] == [601]


def test_a_busy_audit_lock_ends_the_pass_and_the_next_one_counts(situation: Situation) -> None:
    _resting(situation, todo=True)
    situation.hub.clock.advance(601)
    with situation.hub.pool.connection() as holder, holder.transaction():
        holder.execute(chain.WAIT_AUDIT_LOCK, (chain.AUDIT_LOCK,))
        assert _run(situation) == 0
    assert _details(situation) == []
    assert _run(situation) == 1


def test_a_busy_audit_lock_leaves_an_old_record_to_the_next_pass(situation: Situation) -> None:
    task = _resting(situation, todo=True)
    situation.desk.execute("UPDATE hub.task_attention SET hub_next = NULL WHERE task_id = %s", task)
    situation.hub.clock.advance(601)
    with situation.hub.pool.connection() as holder, holder.transaction():
        holder.execute(chain.WAIT_AUDIT_LOCK, (chain.AUDIT_LOCK,))
        assert _run(situation) == 0  # counted in no pass while the lock is held
        assert _stored(situation, task) is None
    assert _run(situation) == 1  # derived and counted
    assert _stored(situation, task) == "nothing"


def test_a_failed_pass_counts_nothing_twice(situation: Situation, monkeypatch: pytest.MonkeyPatch) -> None:
    """The audit row and the mark are one transaction: neither stands without the other."""
    _resting(situation, todo=True)
    situation.hub.clock.advance(601)

    def broken(*_args: object) -> None:
        raise psycopg.errors.LockNotAvailable

    with monkeypatch.context() as patched:
        patched.setattr(standstill, "append_audits", broken)
        assert _run(situation) == 0
    assert _run(situation) == 1
    assert len(_details(situation)) == 1
