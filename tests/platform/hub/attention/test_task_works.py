"""U-HUB-tasks (ADR-4581, ADR-4759): a task is `idle` only when nothing of it works or waits - after its main session
ended its turn a subagent on its way or an operation to be carried out keep it `pending`, a machine busy with an
operation keeps it `working`, a device that does not answer makes it `unknown` - and a turn the model provider
refused is the reason of the session and of its idle task, with the time of the stop, until that session works again.
The task row, its attention record and the state word the clients show are read after every writer's own transaction:
session transitions, the registration of an operation, its reported steps and the expiry job."""

from __future__ import annotations

import json
import logging
from datetime import datetime, timedelta
from uuid import UUID

import pytest

from agent_hub import signals
from agent_hub.attention import signals as attention_signals
from agent_hub.attention.derive import agent_state
from agent_hub.crypto.encoding import format_time
from agent_hub.notifications import rules
from agent_hub.notifications import signals as notification_signals
from agent_hub.operations import jobs as operation_jobs
from agent_hub.sessions import signals as session_signals
from agent_hub.sessions.effects import Effects
from agent_hub.sessions.taskstate import HUB, lock_task, refresh_task
from agent_hub.sessions.work import RETIRED_SQL, RETRY_STARTS, STOP_REPORT_WAIT, WAITS_MAX
from agent_hub.stream import presence
from agent_hub.tasks import completion
from tests.platform.hub.attention.support import Situation
from tests.platform.hub.orgs.support import new_id


def _state(situation: Situation, task: str) -> tuple[str, str | None]:
    return tuple(situation.desk.rows("SELECT state, state_reason FROM hub.task WHERE id = %s", task)[0])


def _waits(situation: Situation, task: str) -> list[tuple[str, str]]:
    """The cause and the beginning of each stored wait of the task."""
    ((found,),) = situation.desk.rows("SELECT waits FROM hub.task WHERE id = %s", task)
    return [(wait["cause"], wait["since"]) for wait in found]


def _requested(situation: Situation, operation: str) -> str:
    """When the operation was requested, as its row says it: the beginning of its wait."""
    ((created,),) = situation.desk.rows("SELECT created_at FROM hub.operation WHERE id = %s", operation)
    return format_time(created)


def _word(situation: Situation, task: str) -> str:
    kind = situation.kind(task)
    assert kind is not None
    return agent_state(*kind)


def test_a_task_with_a_working_subagent_and_an_ended_main_session_is_not_idle(situation: Situation) -> None:
    task, session = situation.working()
    situation.hub.clock.advance(1)
    operation, answer = situation.ops.decide(session, "subagent.request", dedupe="helper")
    child = answer["child_session_id"]
    situation.scene.sessions[child] = (task, situation.desk.wg)
    situation.ops.finish(operation)
    # while the main session works, the start of its subagent stands beside its work
    begun = format_time(situation.desk.rows("SELECT created_at FROM hub.session WHERE id = %s", child)[0][0])
    assert _state(situation, task) == ("working", None)
    assert _waits(situation, task) == [("starting", begun)]
    # the main session ends its turn while its subagent has not begun to work: the task waits for that start, since
    # the subagent was requested
    situation.step(session, "idle")
    assert _state(situation, task) == ("pending", "starting")
    assert (situation.kind(task), _word(situation, task)) == (("pending", "starting"), "starting")
    record = situation.record(task)
    assert record is not None
    assert format_time(record.since) == begun
    situation.step(child, "working")
    assert _state(situation, task) == ("working", None)
    assert _waits(situation, task) == []
    assert (situation.kind(task), _word(situation, task)) == (("working", "subagents"), "working")
    # the subagent's turn ended and nothing of the task runs any more: only now it is idle
    situation.step(child, "idle")
    assert _state(situation, task) == ("idle", None)
    assert (situation.kind(task), _word(situation, task)) == (("done", "idle"), "result")


def test_an_operation_of_a_resting_session_works_only_while_it_is_carried_out(situation: Situation) -> None:
    task, session = situation.working()
    situation.hub.clock.advance(1)
    operation, _answer = situation.ops.decide(session, "github.comment")
    situation.ops.step(operation, "executing")
    situation.step(session, "idle")  # the turn ended, the operation's end wakes the session
    assert _state(situation, task) == ("working", None)
    assert (situation.kind(task), _word(situation, task)) == (("working", "operation"), "working")
    situation.ops.finish(operation)  # the reported step settles the task in its own transaction
    assert _state(situation, task) == ("idle", None)
    # nothing works any more, and the hub wakes the session for the end it was not told of (ADR-4685)
    assert situation.kind(task) == ("blocked", "wake_pending")
    # an operation registered while the session rests is no work before it is carried out, and its expiry ends the wait
    waiting, _answer = situation.ops.decide(session, "github.comment")
    assert _state(situation, task) == ("pending", "operation")
    assert (situation.kind(task), _word(situation, task)) == (("pending", "operation"), "waits")
    situation.hub.clock.advance(31 * 60)
    assert operation_jobs.expire(situation.hub.app.state.hub) == 1
    assert situation.ops.state(waiting) == "expired"
    assert _state(situation, task) == ("idle", None)
    assert situation.kind(task) == ("blocked", "wake_pending")


def test_a_test_works_from_the_moment_its_runner_reports_that_the_command_runs(situation: Situation) -> None:
    task, session = situation.working()
    situation.hub.clock.advance(1)
    operation, _answer = situation.ops.decide(session, "test.run")
    requested = _requested(situation, operation)
    situation.ops.step(operation, "executing", test_vm="waiting")
    situation.step(session, "idle")
    assert _state(situation, task) == ("pending", "test_vm")
    assert _waits(situation, task) == [("test_vm", requested)]
    assert (situation.kind(task), _word(situation, task)) == (("pending", "test_vm"), "waits")
    # the command starts: the report alone derives the task, without a pass of a job
    situation.hub.clock.advance(60)
    assert [status for _seq, status, _error in situation.ops.step(operation, "executing", test_vm="running")] == ["ok"]
    assert (_state(situation, task), _waits(situation, task)) == (("working", None), [])
    assert (situation.kind(task), _word(situation, task)) == (("working", "operation"), "working")
    # the operation's own row and its steps stay as they are: the state is still the one the runner reported first
    assert [row[1] for row in situation.ops.transitions(operation)].count("executing") == 1
    # another attempt waits for another VM, since the request; a repeated item changes nothing
    for _ in range(2):
        situation.ops.step(operation, "executing", test_vm="waiting")
        assert _waits(situation, task) == [("test_vm", requested)]
    assert operation_jobs.settle_lagging(situation.hub.app.state.hub) == 0
    situation.ops.step(operation, "executing", test_vm="running")
    situation.ops.finish(operation)
    assert _state(situation, task) == ("idle", None)


def test_a_test_whose_runner_reports_nothing_is_unknown_and_no_other_operation_names_a_vm(situation: Situation) -> None:
    task, session = situation.working()
    situation.hub.clock.advance(1)
    operation, _answer = situation.ops.decide(session, "test.run")
    requested = _requested(situation, operation)
    situation.ops.step(operation, "executing")
    situation.step(session, "idle")
    assert _state(situation, task) == ("unknown", "test_unreported")
    assert _waits(situation, task) == [("test_unreported", requested)]
    assert (situation.kind(task), _word(situation, task)) == (("unknown", "test_unreported"), "unknown")
    situation.ops.finish(operation)
    assert _state(situation, task) == ("idle", None)
    other, _answer = situation.ops.decide(session, "github.comment")
    ((_seq, status, error),) = situation.ops.step(other, "executing", test_vm="running")
    assert (status, error) == ("rejected", "request_invalid")


def test_a_test_the_hub_placed_waits_for_its_vm_until_it_starts(situation: Situation, bound: None) -> None:
    """The hub knows of its own attempt that it waits, also under a runner that reports nothing."""
    task, session = situation.working()
    situation.hub.clock.advance(1)
    operation, _answer = situation.ops.decide(session, "test.run")
    requested = _requested(situation, operation)
    situation.ops.step(operation, "executing")
    situation.step(session, "idle")
    assert _state(situation, task) == ("unknown", "test_unreported")
    now, device, attempt = situation.hub.clock(), situation.scene.device.id, new_id()
    until = now + timedelta(minutes=2)
    situation.desk.execute(
        "INSERT INTO hub.work_start (session_id, caller, ticket, cpus, memory_mib, kind, created_at, expires_at,"
        " retry_at, operation_id) VALUES (%s, %s, 'fedcba9876543210', 2, 4096, 'run', %s, %s, %s, %s)",
        *(session, device, now, until, now, operation),
    )
    situation.desk.execute(
        "INSERT INTO hub.run_placement (id, work_start, operation_id, session_id, task_id, source, target, cpus,"
        " memory_mib, disk_mib, state, created_at, expires_at) SELECT %s, w.seq, w.operation_id, w.session_id, %s,"
        " w.caller, w.caller, 2, 4096, 30720, 'placed', %s, %s FROM hub.work_start w WHERE w.operation_id = %s",
        *(attempt, task, now, until, operation),
    )
    signals.emit("run.placement", task_id=task)
    notification_signals.wait()
    assert (_state(situation, task), _waits(situation, task)) == (("pending", "test_vm"), [("test_vm", requested)])
    # the start makes it work, and an attempt that ended after its start leaves the test waiting for its result
    move = "UPDATE hub.run_placement SET state = %s, started_at = %s, ended_at = %s WHERE id = %s"
    situation.desk.execute(move, "running", now, None, attempt)
    signals.emit("run.placement", task_id=task)
    notification_signals.wait()
    assert (_state(situation, task), _waits(situation, task)) == (("working", None), [])
    situation.desk.execute(move, "ended", now, now, attempt)
    signals.emit("run.placement", task_id=task)
    notification_signals.wait()
    assert _waits(situation, task) == [("operation", requested)]
    # an attempt that ended before its start is no wait the hub can name
    situation.desk.execute(move, "refused", None, now, attempt)
    signals.emit("run.placement", task_id=task)
    notification_signals.wait()
    assert _state(situation, task) == ("unknown", "test_unreported")


def test_an_operation_of_an_ended_session_wakes_nobody(situation: Situation) -> None:
    task, session = situation.working()
    situation.hub.clock.advance(1)
    situation.ops.decide(session, "github.comment")
    situation.step(session, "stopped")
    assert _state(situation, task) == ("idle", None)


def test_a_running_operation_of_a_session_on_a_failed_device_does_not_hide_the_failure(situation: Situation) -> None:
    task, session = situation.working()
    situation.hub.clock.advance(1)
    operation, _answer = situation.ops.decide(session, "github.comment")
    situation.ops.step(operation, "executing")
    # the device failed while the operation ran: the hub marks the session interrupted and derives the task again
    # (`agent_hub.failover.sweep`); the operation stays `executing`, since nothing reports its end
    situation.hub.clock.advance(1)
    now = situation.hub.clock()
    situation.desk.execute("UPDATE hub.session SET interrupted_at = %s WHERE id = %s", now, session)
    effects = Effects()
    with situation.hub.pool.connection() as connection, connection.transaction():
        row = lock_task(connection, task)
        assert row is not None
        refresh_task(connection, row, now, HUB, effects)
    effects.flush()
    assert situation.ops.state(operation) == "executing"
    assert _state(situation, task) == ("scheduling", "device_failed")
    assert situation.kind(task) == ("blocked", "device_failed")


def _derive(situation: Situation, task: str) -> None:
    effects = Effects()
    with situation.hub.pool.connection() as connection, connection.transaction():
        row = lock_task(connection, task)
        assert row is not None
        refresh_task(connection, row, situation.hub.clock(), HUB, effects)
    effects.flush()


def test_an_operation_of_a_resting_subagent_does_not_hide_the_interrupted_main_session(situation: Situation) -> None:
    task, session = situation.working()
    situation.hub.clock.advance(1)
    operation, answer = situation.ops.decide(session, "subagent.request", dedupe="helper")
    child = answer["child_session_id"]
    situation.scene.sessions[child] = (task, situation.desk.wg)
    situation.ops.finish(operation)
    situation.step(child, "working")
    running, _answer = situation.ops.decide(child, "github.comment")
    situation.ops.step(running, "executing")
    situation.step(child, "idle")  # the subagent rests while its operation runs: the sweep never interrupts it
    assert _state(situation, task) == ("working", None)
    situation.hub.clock.advance(1)
    now = situation.hub.clock()
    situation.desk.execute("UPDATE hub.session SET interrupted_at = %s WHERE id = %s", now, session)
    _derive(situation, task)
    assert situation.ops.state(running) == "executing"
    assert _state(situation, task) == ("scheduling", "device_failed")
    assert situation.kind(task) == ("blocked", "device_failed")


def _resting_with_operation(situation: Situation) -> tuple[str, str]:
    task, session = situation.working()
    situation.hub.clock.advance(1)
    operation, _answer = situation.ops.decide(session, "github.comment")
    situation.ops.step(operation, "executing")
    situation.step(session, "idle")
    assert _state(situation, task) == ("working", None)
    situation.hub.clock.advance(1)
    return task, operation


def test_the_task_follows_its_device_by_the_signal_of_the_change(situation: Situation, bound: None) -> None:
    task, operation = _resting_with_operation(situation)
    device = situation.scene.device.id
    context = situation.hub.app.state.hub
    # the device goes away: nothing reports the operation's end, and a resting session is never interrupted; the
    # signal of the change makes the task follow at once, without a pass of a job
    situation.desk.execute("UPDATE hub.device SET offline_since = %s WHERE id = %s", situation.hub.clock(), device)
    presence.announce_presence(device, False)
    notification_signals.wait()
    assert situation.ops.state(operation) == "executing"
    assert _state(situation, task) == ("unknown", "device_silent")
    assert situation.kind(task) == ("unknown", "device_silent")
    assert operation_jobs.settle_lagging(context) == 0  # the comparison finds nothing the event path lost
    # back online, the task works again without a step of the operation
    situation.desk.execute("UPDATE hub.device SET offline_since = NULL WHERE id = %s", device)
    presence.announce_presence(device, True)
    notification_signals.wait()
    assert _state(situation, task) == ("working", None)
    assert situation.kind(task) == ("working", "operation")
    # the signal of a retired device has the same subscriber (the row's change stands for the retirement here)
    situation.desk.execute("UPDATE hub.device SET offline_since = %s WHERE id = %s", situation.hub.clock(), device)
    signals.emit("device.retired", device_id=device)
    notification_signals.wait()
    assert _state(situation, task) == ("unknown", "device_silent")
    assert operation_jobs.settle_lagging(context) == 0


def test_a_resting_task_whose_operation_runs_on_a_silent_device_says_unknown(situation: Situation, bound: None) -> None:
    """ADR-4783: nobody hears the end of the operation, so the hub promises neither that nothing follows nor that it
    does; the signal of the device alone says so and takes it back."""
    task, _operation = _resting_with_operation(situation)
    device, silent = situation.scene.device.id, situation.hub.clock()
    stored = "SELECT hub_next, stands_since FROM hub.task_attention WHERE task_id = %s"
    assert situation.desk.rows(stored, task) == [("works", None)]
    situation.desk.execute("UPDATE hub.device SET offline_since = %s WHERE id = %s", silent, device)
    situation.hub.clock.advance(5)
    presence.announce_presence(device, False)
    notification_signals.wait()
    assert situation.kind(task) == ("unknown", "device_silent")
    assert situation.desk.rows(stored, task) == [("unknown", silent)]
    situation.desk.execute("UPDATE hub.device SET offline_since = NULL WHERE id = %s", device)
    presence.announce_presence(device, True)
    notification_signals.wait()
    assert situation.desk.rows(stored, task) == [("works", None)]


def test_the_comparison_logs_and_corrects_a_task_the_event_path_lost(
    situation: Situation, caplog: pytest.LogCaptureFixture
) -> None:
    task, operation = _resting_with_operation(situation)
    device = situation.scene.device.id
    situation.desk.execute("UPDATE hub.device SET offline_since = %s WHERE id = %s", situation.hub.clock(), device)
    # no signal reached a subscriber (the hub process ended first): the job of the operations finds the task
    context = situation.hub.app.state.hub
    with caplog.at_level(logging.WARNING, logger="agent_hub.operations"):
        assert operation_jobs.settle_lagging(context) == 1
    assert operation_jobs.LAGGING_METRIC in caplog.text
    assert str(task) in caplog.text
    assert situation.ops.state(operation) == "executing"
    assert _state(situation, task) == ("unknown", "device_silent")
    assert situation.kind(task) == ("unknown", "device_silent")
    assert operation_jobs.settle_lagging(context) == 0
    # back online, the job makes the task work again without a step of the operation
    situation.desk.execute("UPDATE hub.device SET offline_since = NULL WHERE id = %s", device)
    assert operation_jobs.settle_lagging(context) == 1
    assert _state(situation, task) == ("working", None)
    assert situation.kind(task) == ("working", "operation")
    assert operation_jobs.settle_lagging(context) == 0


@pytest.mark.parametrize("lost", [False, True])
def test_the_comparison_logs_a_lost_change_also_beside_a_passed_end(
    situation: Situation, caplog: pytest.LogCaptureFixture, lost: bool
) -> None:
    task, _operation = _resting_with_operation(situation)
    due = situation.hub.clock() + timedelta(minutes=3)
    situation.desk.execute("UPDATE hub.session SET retry_wait_until = %s WHERE task_id = %s", due, task)
    _derive(situation, task)
    assert _state(situation, task) == ("working", None)
    assert [cause for cause, _since in _waits(situation, task)] == ["model_retry"]
    # the continuation counts as due while its turn starts (`RETRY_STARTS`), then the wait ends without a write
    situation.hub.clock.advance(181 + int(RETRY_STARTS.total_seconds()))
    if lost:
        now, device = situation.hub.clock(), situation.scene.device.id
        situation.desk.execute("UPDATE hub.device SET offline_since = %s WHERE id = %s", now, device)
    with caplog.at_level(logging.WARNING, logger="agent_hub.operations"):
        assert operation_jobs.settle_lagging(situation.hub.app.state.hub) == 1
    assert (operation_jobs.LAGGING_METRIC in caplog.text) is lost
    assert _state(situation, task) == (("unknown", "device_silent") if lost else ("working", None))
    assert [cause for cause, _since in _waits(situation, task)] == (["device_silent"] if lost else [])


def _many_waits(situation: Situation, session: str, count: int) -> None:
    """`count` waits for a mail of the session, requested one second after another from now on."""
    situation.desk.execute(
        "INSERT INTO hub.operation (id, task_id, session_id, org_id, wg_id, device_id, actor_id, type, state,"
        " created_at, decided_at, started_at) SELECT gen_random_uuid(), s.task_id, s.id, s.org_id, s.wg_id,"
        " s.device_id, s.owner_id, 'mail.find', 'executing', k.at, k.at, k.at FROM hub.session s"
        " CROSS JOIN LATERAL (SELECT %s::timestamptz + make_interval(secs => n) AS at"
        " FROM generate_series(1, %s) n) k WHERE s.id = %s",
        *(situation.hub.clock(), count, session),
    )


def test_a_running_test_behind_many_newer_waits_still_works(situation: Situation) -> None:
    """The state is decided from every open operation; only the list of waits is bounded (ADR-4759)."""
    task, session = situation.working()
    situation.hub.clock.advance(1)
    operation, _answer = situation.ops.decide(session, "test.run")
    situation.ops.step(operation, "executing")
    situation.desk.execute("UPDATE hub.operation SET test_vm = 'running' WHERE id = %s", operation)
    situation.step(session, "idle")
    _many_waits(situation, session, 120)
    situation.hub.clock.advance(200)
    _derive(situation, task)
    assert _state(situation, task) == ("working", None)
    assert [cause for cause, _since in _waits(situation, task)] == ["mail"] * WAITS_MAX
    # the runner takes the word back: the test is unknown, and stays named behind older waits as well
    situation.desk.execute(
        "UPDATE hub.operation SET test_vm = NULL, created_at = %s WHERE id = %s", situation.hub.clock(), operation
    )
    _derive(situation, task)
    assert _state(situation, task) == ("unknown", "test_unreported")
    causes = [cause for cause, _since in _waits(situation, task)]
    assert causes == ["mail"] * (WAITS_MAX - 1) + ["test_unreported"]
    record = situation.record(task)
    assert record is not None
    assert (record.kind, format_time(record.since)) == (
        ("unknown", "test_unreported"),
        _requested(situation, operation),
    )


def test_the_record_names_the_wait_that_decides_with_its_time(situation: Situation) -> None:
    """An older wait for GitHub stands beside a device that fell silent later: the record names the silence, its
    beginning and no end, never the beginning or the end of the older wait."""
    task, operation = _resting_with_operation(situation)
    began = situation.hub.clock()
    situation.desk.execute(
        "UPDATE hub.session SET github_wait_until = %s, github_wait_at = %s WHERE task_id = %s",
        *(began + timedelta(hours=1), began, task),
    )
    situation.hub.clock.advance(300)
    silent = situation.hub.clock()
    device = situation.scene.device.id
    situation.desk.execute("UPDATE hub.device SET offline_since = %s WHERE id = %s", silent, device)
    # the quota holds only calls to GitHub: the operation of the silent device is another one
    situation.desk.execute("UPDATE hub.operation SET type = 'loki.query' WHERE id = %s", operation)
    _derive(situation, task)
    assert [cause for cause, _since in _waits(situation, task)] == ["github_wait", "device_silent"]
    record = situation.record(task)
    assert record is not None
    assert (record.kind, record.since) == (("unknown", "device_silent"), silent)
    assert situation.desk.rows("SELECT wait_until FROM hub.task_attention WHERE task_id = %s", task) == [(None,)]


def test_a_held_subagent_behind_many_waits_is_not_counted_as_active(situation: Situation) -> None:
    """The counter reads what the derivation stored of each session, not the bounded list of waits. That list always
    holds the oldest wait of each cause, so the held subagent is left out of it only behind an older wait of its own
    cause: another subagent waits for the model quota longer."""
    task, _session, child = _helped(situation)
    situation.step(child, "idle")
    record = situation.record(task)
    assert record is not None
    assert record.subagents_active == 0
    situation.step(child, "working")
    record = situation.record(task)
    assert record is not None
    assert record.subagents_active == 1
    older, newer = (_another_helper(situation, task, name) for name in ("older", "newer"))
    _hold(situation, older)
    _many_waits(situation, newer, 30)
    situation.hub.clock.advance(60)
    _hold(situation, newer)
    _derive(situation, task)
    ((waits,),) = situation.desk.rows("SELECT waits FROM hub.task WHERE id = %s", task)
    assert [wait["cause"] for wait in waits] == ["quota_wait"] + ["mail"] * (WAITS_MAX - 1)
    assert waits[0]["session_id"] == older  # the wait of the newer one is not in the list
    record = situation.record(task)
    assert record is not None
    assert (record.kind, record.subagents_total, record.subagents_active) == (("working", "subagents"), 3, 1)
    for held in (older, newer):
        assert situation.desk.rows("SELECT meaning ->> 'cause' FROM hub.session WHERE id = %s", held) == [
            ("quota_wait",)
        ]


def _hold(situation: Situation, session: str) -> None:
    """The model requests of the session are held from now on for an hour."""
    now = situation.hub.clock()
    situation.desk.execute(
        "UPDATE hub.session SET wait_until = %s, wait_at = %s WHERE id = %s", now + timedelta(hours=1), now, session
    )


def _another_helper(situation: Situation, task: str, name: str) -> str:
    """Another subagent of the task's main session, whose turn runs."""
    ((session,),) = situation.desk.rows("SELECT id::text FROM hub.session WHERE task_id = %s AND depth = 0", task)
    situation.hub.clock.advance(1)
    operation, answer = situation.ops.decide(session, "subagent.request", dedupe=name)
    child: str = answer["child_session_id"]
    situation.scene.sessions[child] = (task, situation.desk.wg)
    situation.ops.finish(operation)
    situation.step(child, "working")
    return child


def test_the_comparison_finds_the_wait_of_a_resting_task_no_hub_derived(situation: Situation) -> None:
    """The first comparison after the release: the task rests, nothing of it runs and no refusal holds it, but its
    subagent waits for the model quota."""
    task, _session, child = _helped(situation)
    situation.step(child, "idle")
    situation.step(child, "suspended", "model_quota_exhausted")
    now = situation.hub.clock()
    _order(situation, child, "model_quota_exhausted", now, now + timedelta(hours=2))
    # as the hub before stored it
    situation.desk.execute("UPDATE hub.session SET meaning = NULL WHERE task_id = %s", task)
    assert _state(situation, task) == ("idle", None)
    context = situation.hub.app.state.hub
    assert operation_jobs.settle_lagging(context) == 1
    assert _state(situation, task) == ("pending", "quota_wait")
    assert situation.kind(task) == ("pending", "quota_wait")
    assert operation_jobs.settle_lagging(context) == 0


def test_the_comparison_counts_and_logs_a_held_session_only_once_its_meaning_is_written(
    situation: Situation, caplog: pytest.LogCaptureFixture
) -> None:
    """The comparison runs while another transaction still holds the session whose meaning is all that is outdated: it
    changes nothing of the task, so it neither counts nor logs it. The comparison after that transaction does both."""
    task, _session, child = _helped(situation)
    meaning = "SELECT meaning ->> 'kind' FROM hub.session WHERE id = %s"
    context = situation.hub.app.state.hub
    with caplog.at_level(logging.WARNING, logger="agent_hub.operations"):
        with situation.hub.pool.connection() as holder, holder.transaction():
            situation.desk.execute("UPDATE hub.session SET state = 'idle' WHERE id = %s", child)
            holder.execute("SELECT 1 FROM hub.session WHERE id = %s FOR NO KEY UPDATE", (child,))
            _derive(situation, task)
            assert _state(situation, task) == ("idle", None)
            assert operation_jobs.settle_lagging(context) == 0
            assert situation.desk.rows(meaning, child) == [("work",)]
        assert operation_jobs.LAGGING_METRIC not in caplog.text
        assert operation_jobs.settle_lagging(context) == 1
        assert situation.desk.rows(meaning, child) == [("rest",)]
        assert operation_jobs.settle_lagging(context) == 0
    lines = [line for line in caplog.messages if operation_jobs.LAGGING_METRIC in line]
    assert len(lines) == 1
    assert f"tasks={task}:" in lines[0]


def test_a_meaning_skipped_for_a_held_session_is_written_by_the_comparison(situation: Situation) -> None:
    """Another transaction holds the session's row while its task is derived: the task is committed as resting, and the
    outdated meaning itself brings the task back to the comparison until it is written."""
    task, _session, child = _helped(situation)
    meaning = "SELECT meaning ->> 'kind' FROM hub.session WHERE id = %s"
    assert situation.desk.rows(meaning, child) == [("work",)]
    with situation.hub.pool.connection() as holder, holder.transaction():
        # the end of the turn is stored, and the row is held again by another writer before the task is derived
        situation.desk.execute("UPDATE hub.session SET state = 'idle' WHERE id = %s", child)
        holder.execute("SELECT 1 FROM hub.session WHERE id = %s FOR NO KEY UPDATE", (child,))
        _derive(situation, task)
    assert _state(situation, task) == ("idle", None)
    assert situation.desk.rows(meaning, child) == [("work",)]
    context = situation.hub.app.state.hub
    assert operation_jobs.settle_lagging(context) == 1
    assert situation.desk.rows(meaning, child) == [("rest",)]
    assert operation_jobs.settle_lagging(context) == 0


@pytest.mark.parametrize("stored", ["rest", None])
def test_a_resting_session_of_a_retired_device_skipped_while_held_is_ended_by_the_comparison(
    situation: Situation, stored: str | None
) -> None:
    """The device of a resting session is retired while another transaction holds the session's row: its meaning stays
    at rest, or not stored at all, and neither says that anything is outdated. The comparison finds the task by the
    retired device, without another write of the task, until the end is stored."""
    task, session = situation.working()
    situation.step(session, "idle")
    if stored is None:  # as the hub before stored it
        situation.desk.execute("UPDATE hub.session SET meaning = NULL WHERE id = %s", session)
    meaning = "SELECT meaning ->> 'kind' FROM hub.session WHERE id = %s"
    with situation.hub.pool.connection() as holder, holder.transaction():
        situation.desk.execute(
            "UPDATE hub.device SET state = 'removed', retired_at = %s, retired_by = %s, retire_reason = 'broken'"
            " WHERE id = %s",
            *(situation.hub.clock(), situation.scene.writer.id, situation.scene.device.id),
        )
        holder.execute("SELECT 1 FROM hub.session WHERE id = %s FOR NO KEY UPDATE", (session,))
        _derive(situation, task)
    assert _state(situation, task) == ("idle", None)
    assert situation.desk.rows(meaning, session) == [(stored,)]
    context = situation.hub.app.state.hub
    assert operation_jobs.settle_lagging(context) == 1
    assert situation.desk.rows(meaning, session) == [("end",)]
    assert operation_jobs.settle_lagging(context) == 0


@pytest.mark.parametrize("retired_first", [True, False])
def test_a_closed_task_is_no_longer_read_for_its_retired_device(situation: Situation, retired_first: bool) -> None:
    """The comparison never derives a closed task, and it does not read one again and again either: the close takes
    every live session of the task to `stopping` in its own transaction, so a session at rest whose end was never stored
    leaves the read of the retired devices, whichever of the two came first."""
    task, session = situation.working()
    situation.step(session, "idle")

    def retire() -> None:
        situation.desk.execute(
            "UPDATE hub.device SET state = 'removed', retired_at = %s, retired_by = %s, retire_reason = 'broken'"
            " WHERE id = %s",
            *(situation.hub.clock(), situation.scene.writer.id, situation.scene.device.id),
        )

    if retired_first:
        retire()
        assert situation.desk.rows(RETIRED_SQL) == [(UUID(task),)]
    response = situation.scene.writer.browser.post(f"/v1/tasks/{task}/close", json={})
    assert response.status_code == 200, response.text
    if not retired_first:
        retire()
    stored = "SELECT state, meaning ->> 'kind' FROM hub.session WHERE id = %s"
    assert situation.desk.rows(stored, session) == [("stopping", "rest")]  # its end is still not stored
    assert situation.desk.rows(RETIRED_SQL) == []
    with situation.hub.pool.connection() as connection:
        assert operation_jobs._active(connection, None) == []


def test_a_held_subagent_whose_device_went_silent_is_not_counted_as_active(situation: Situation) -> None:
    """Review 2 of #5165: another transaction holds the row of a working subagent while its device goes silent. The
    task is derived as unknown, the meaning `work` stays on the held session, and the record refreshed in the same
    step still counts no active subagent."""
    task, _session, child = _helped(situation)
    record = situation.record(task)
    assert record is not None
    assert (record.kind, record.subagents_active) == (("working", "subagents"), 1)
    situation.hub.clock.advance(60)
    silent = situation.hub.clock()
    with situation.hub.pool.connection() as holder, holder.transaction():
        situation.desk.execute(
            "UPDATE hub.device SET offline_since = %s WHERE id = (SELECT device_id FROM hub.session WHERE id = %s)",
            *(silent, child),
        )
        holder.execute("SELECT 1 FROM hub.session WHERE id = %s FOR NO KEY UPDATE", (child,))
        _derive(situation, task)
        assert _state(situation, task) == ("unknown", "device_silent")
        assert situation.desk.rows("SELECT meaning ->> 'kind' FROM hub.session WHERE id = %s", child) == [("work",)]
        record = situation.record(task)
        assert record is not None
        assert (record.kind, record.subagents_total, record.subagents_active) == (("unknown", "device_silent"), 1, 0)


@pytest.mark.parametrize("hold", ["quota", "interrupted", "access"])
def test_a_held_turn_whose_meaning_could_not_be_written_is_not_counted_as_active(
    situation: Situation, hold: str
) -> None:
    """Review 2 of #5284: the model requests of a working subagent are held, its device fails or no access exists for
    it, while another transaction holds its row. The derivation skips the write of its meaning, `work` stays on the
    session, and the record refreshed in the same step still counts no active subagent: its own columns say that its
    turn does not run (ADR-4759 sets no grace time)."""
    task, _session, child = _helped(situation)
    record = situation.record(task)
    assert record is not None
    assert (record.kind, record.subagents_active) == (("working", "subagents"), 1)
    situation.hub.clock.advance(60)
    now = situation.hub.clock()
    if hold == "quota":
        held = "UPDATE hub.session SET wait_until = %s, wait_at = %s WHERE id = %s"
        situation.desk.execute(held, now + timedelta(hours=1), now, child)
    elif hold == "interrupted":
        situation.desk.execute("UPDATE hub.session SET interrupted_at = %s WHERE id = %s", now, child)
    else:
        _order(situation, child, "model_access_unavailable", now, now + timedelta(minutes=15))
    with situation.hub.pool.connection() as holder, holder.transaction():
        holder.execute("SELECT 1 FROM hub.session WHERE id = %s FOR NO KEY UPDATE", (child,))
        _derive(situation, task)
        assert _state(situation, task)[0] != "working"
        assert situation.desk.rows("SELECT meaning ->> 'kind' FROM hub.session WHERE id = %s", child) == [("work",)]
        record = situation.record(task)
        assert record is not None
        assert (record.subagents_total, record.subagents_active) == (1, 0)
        assert record.kind != ("working", "subagents")


def _compared(situation: Situation) -> list[str]:
    """The tasks the comparison of the operations' job derives in its first page."""
    first = {"after": None, "page": operation_jobs.PAGE}
    with situation.hub.pool.connection() as connection:
        return [str(task) for (task,) in connection.execute(operation_jobs.ACTIVE_SQL, first).fetchall()]


def test_a_resting_session_of_a_retired_device_is_stored_as_ended(situation: Situation) -> None:
    """Review 2 of #5284: the subagent rests when its device is retired. No column of its row changes, so neither the
    index of the unsettled sessions nor a part of its task names it. The subscriber of the retirement derives its task
    all the same; while another transaction holds the row the write is skipped, and the comparison of the job finds
    the task by the session until the meaning `end` is stored."""
    task, _session, child = _helped(situation)
    situation.step(child, "idle")
    kept = "SELECT meaning ->> 'kind' FROM hub.session WHERE id = %s"
    assert situation.desk.rows(kept, child)[0][0] in (None, "rest")
    assert task not in _compared(situation)
    situation.hub.clock.advance(60)
    ((device, owner),) = situation.desk.rows("SELECT device_id, owner_id FROM hub.session WHERE id = %s", child)
    context = situation.hub.app.state.hub
    retired = "UPDATE hub.device SET state = 'removed', retired_at = %s, retired_by = %s, retire_reason = 'gone'"
    situation.desk.execute(f"{retired} WHERE id = %s", situation.hub.clock(), owner, device)
    assert task in _compared(situation)
    with situation.hub.pool.connection() as holder, holder.transaction():
        holder.execute("SELECT 1 FROM hub.session WHERE id = %s FOR NO KEY UPDATE", (child,))
        assert session_signals.follow_device(context, device) == 1
        assert situation.desk.rows(kept, child)[0][0] in (None, "rest")  # the write was skipped
    assert task in _compared(situation)
    assert operation_jobs.settle_lagging(context) == 1
    assert situation.desk.rows(kept, child) == [("end",)]
    assert task not in _compared(situation)


def test_the_stop_that_still_holds_gives_the_task_its_time(situation: Situation) -> None:
    task, session = situation.working()
    situation.hub.clock.advance(1)
    operation, answer = situation.ops.decide(session, "subagent.request", dedupe="helper")
    child = answer["child_session_id"]
    situation.scene.sessions[child] = (task, situation.desk.wg)
    situation.ops.finish(operation)
    situation.step(child, "working")
    situation.step(session, "idle", "model_billing_error")
    older = situation.hub.clock()
    situation.hub.clock.advance(300)
    situation.step(child, "idle", "model_billing_error")
    newer = situation.hub.clock()
    assert _state(situation, task) == ("idle", "model_billing_error")
    assert situation.desk.rows("SELECT state_at FROM hub.task WHERE id = %s", task) == [(newer,)]
    # the subagent with the newer stop ends: the main session's older stop of the same class still holds
    situation.hub.clock.advance(60)
    situation.step(child, "stopped")
    assert _state(situation, task) == ("idle", "model_billing_error")
    assert situation.desk.rows("SELECT state_at FROM hub.task WHERE id = %s", task) == [(older,)]
    record = situation.record(task)
    assert record is not None
    assert (record.kind, record.since) == (("needs_decision", "model_refused"), older)


def test_the_comparison_names_a_stop_whose_continuation_was_never_reported(situation: Situation) -> None:
    task, session = situation.working()
    situation.hub.clock.advance(60)
    situation.step(session, "idle", "model_overloaded")
    stopped = situation.hub.clock()
    context = situation.hub.app.state.hub
    assert situation.kind(task) == ("blocked", "model_retry")
    assert operation_jobs.settle_lagging(context) == 0  # the report of the continuation is still expected
    # the time passes without a report and without another write of the task: the job alone names the stop
    situation.hub.clock.advance(int(STOP_REPORT_WAIT.total_seconds()) + 1)
    assert operation_jobs.settle_lagging(context) == 1
    record = situation.record(task)
    assert record is not None
    assert (record.kind, record.since) == (("needs_decision", "model_refused"), stopped)
    assert _word(situation, task) == "question"
    assert operation_jobs.settle_lagging(context) == 0


def test_the_task_rests_in_the_step_that_names_its_stop_for_a_person(situation: Situation) -> None:
    """Review 2 of #5165: once the last time of a continuation has passed, the job of the times settles the task
    together with its record. No reader finds a task that still waits beside a record that asks a person, and the
    comparison of the operations' job has nothing to correct."""
    task, session = situation.working()
    situation.hub.clock.advance(60)
    situation.step(session, "idle", "model_overloaded")
    stopped = situation.hub.clock()
    context = situation.hub.app.state.hub
    assert (_state(situation, task), situation.kind(task)) == (("pending", "model_retry"), ("blocked", "model_retry"))
    assert attention_signals.follow_times(context) == 0  # the report of the continuation is still expected
    assert _state(situation, task) == ("pending", "model_retry")
    situation.hub.clock.advance(int(STOP_REPORT_WAIT.total_seconds()) + 1)
    assert attention_signals.follow_times(context) == 1
    found = situation.desk.rows("SELECT state, state_reason, waits FROM hub.task WHERE id = %s", task)
    assert found == [("idle", "model_overloaded", [])]
    record = situation.record(task)
    assert record is not None
    assert (record.kind, record.since) == (("needs_decision", "model_refused"), stopped)
    assert operation_jobs.settle_lagging(context) == 0


def test_a_continuation_reported_after_the_stop_replaces_the_expected_time(situation: Situation) -> None:
    task, session = situation.working()
    situation.hub.clock.advance(60)
    situation.step(session, "idle", "model_rate_limit")
    stopped = situation.hub.clock()
    # the runner's report of its continuation arrives after the transition and sets the session's time
    # (`agent_hub.models.outbox`, the item `session_wait`): the record names that time, not the expected one
    due = stopped + timedelta(minutes=3)
    situation.desk.execute("UPDATE hub.session SET retry_wait_until = %s WHERE id = %s", due, session)
    _derive(situation, task)
    assert situation.kind(task) == ("blocked", "model_retry")
    assert situation.desk.rows("SELECT wait_until FROM hub.task_attention WHERE task_id = %s", task) == [(due,)]
    # past the expected time the turn still counts as continued, until the reported time passes too
    situation.hub.clock.advance(int(STOP_REPORT_WAIT.total_seconds()) + 1)
    _derive(situation, task)
    assert situation.kind(task) == ("blocked", "model_retry")
    situation.hub.clock.advance(180)
    assert operation_jobs.settle_lagging(situation.hub.app.state.hub) == 1
    record = situation.record(task)
    assert record is not None
    assert (record.kind, record.since) == (("needs_decision", "model_refused"), stopped)


def test_a_stop_by_the_model_provider_carries_its_reason_and_its_time(situation: Situation) -> None:
    task, session = situation.working()
    situation.hub.clock.advance(60)
    situation.step(session, "idle", "model_rate_limit")
    stopped = situation.hub.clock()
    # the task waits for its continuation (ADR-4759); the class of the stop stands with the session that had it
    assert _state(situation, task) == ("pending", "model_retry")
    assert [cause for cause, _since in _waits(situation, task)] == ["model_retry"]
    assert situation.desk.rows("SELECT state, state_reason FROM hub.session WHERE id = %s", session) == [
        ("idle", "model_rate_limit")
    ]
    # the runner reports its continuation in a later item: until that report is due the task waits for the provider
    waiting = situation.record(task)
    assert waiting is not None
    assert (waiting.kind, _word(situation, task)) == (("blocked", "model_retry"), "paused")
    assert situation.desk.rows("SELECT wait_until FROM hub.task_attention WHERE task_id = %s", task) == [
        (stopped + STOP_REPORT_WAIT,)
    ]
    assert situation.desk.rows("SELECT state_at FROM hub.task WHERE id = %s", task) == [(stopped,)]
    # no continuation was reported: a pause and a resume without a turn do not end the stop, and the task keeps its
    # reason and the time of the stop
    situation.hub.clock.advance(600)
    situation.step(session, "suspended")
    assert _state(situation, task) == ("idle", "model_rate_limit")
    record = situation.record(task)
    assert record is not None
    assert (record.kind, record.ref_kind, record.ref_id) == (("needs_decision", "model_refused"), "session", session)
    assert record.since == stopped  # the record names the time of the stop, not the time the wait for a report ended
    assert _word(situation, task) == "question"
    situation.step(session, "resuming", "platform_wake")
    assert _state(situation, task) == ("starting", None)
    situation.step(session, "idle")
    assert _state(situation, task) == ("idle", "model_rate_limit")
    assert situation.kind(task) == ("needs_decision", "model_refused")
    assert situation.desk.rows("SELECT state_at FROM hub.task WHERE id = %s", task) == [(stopped,)]
    # the next turn ends it, and a turn that ends normally leaves a plain idle task
    situation.step(session, "working")
    assert _state(situation, task) == ("working", None)
    situation.step(session, "idle")
    assert _state(situation, task) == ("idle", None)
    assert (situation.kind(task), _word(situation, task)) == (("done", "idle"), "result")


def _helped(situation: Situation) -> tuple[str, str, str]:
    """A task whose main session ended its turn while its subagent works: the task, the main session, the subagent."""
    task, session = situation.working()
    situation.hub.clock.advance(1)
    operation, answer = situation.ops.decide(session, "subagent.request", dedupe="helper")
    child = answer["child_session_id"]
    situation.scene.sessions[child] = (task, situation.desk.wg)
    situation.ops.finish(operation)
    situation.step(child, "working")
    situation.step(session, "idle")
    return task, session, child


def _instructed(situation: Situation, session: str) -> str:
    """A running instruction of the main session to its subagent."""
    situation.hub.clock.advance(1)
    operation, _answer = situation.ops.decide(session, "subagent.instruct")
    situation.ops.step(operation, "executing")
    return operation


def _order(situation: Situation, child: str, reason: str, since: datetime, until: datetime) -> None:
    """The subagent's access order names no access and waits, as `agent_hub.models.access.record` writes it."""
    situation.desk.execute(
        "INSERT INTO hub.session_access (session_id, seq, wait, cause, applied, decided_at)"
        " VALUES (%s, 1, %s, %s, false, %s) ON CONFLICT (session_id) DO UPDATE SET seq = session_access.seq + 1,"
        " kind = NULL, source = NULL, key = NULL, wait = EXCLUDED.wait, cause = EXCLUDED.cause,"
        " applied = false, decided_at = EXCLUDED.decided_at",
        child,
        json.dumps({"until": format_time(until), "dfx_choice": False}),
        json.dumps({"trigger": "timer", "reason": reason, "since": format_time(since)}),
        situation.hub.clock(),
    )


def _served(situation: Situation, child: str) -> None:
    situation.desk.execute(
        "UPDATE hub.session_access SET kind = 'subscription', source = 'own', wait = NULL, cause = cause - 'since'"
        " WHERE session_id = %s",
        child,
    )


def _busy(situation: Situation, task: str) -> bool:
    with situation.hub.pool.connection() as connection:
        return UUID(task) in completion._busy_all(connection, [UUID(task)])


def _told(situation: Situation, task: str) -> int:
    """How many notices `rules.access_rule` writes for the task now."""
    with situation.hub.pool.connection() as connection, connection.transaction():
        return len(rules.access_rule(connection, UUID(task), situation.hub.clock()))


def test_an_instruction_behind_a_refused_login_is_no_work(situation: Situation) -> None:
    """ADR-4686, KONZEPT E-106: the instruction stays `executing` until the subagent takes it."""
    task, session, child = _helped(situation)
    situation.step(child, "idle", "model_authentication_failed")
    stopped = situation.hub.clock()
    operation = _instructed(situation, session)
    assert situation.ops.state(operation) == "executing"
    assert _state(situation, task) == ("pending", "model_retry")
    assert situation.kind(task) == ("blocked", "model_retry")  # the runner's report is still expected
    assert _busy(situation, task)
    situation.hub.clock.advance(int(STOP_REPORT_WAIT.total_seconds()) + 1)
    situation.refresh(task)
    record = situation.record(task)
    assert record is not None
    assert (record.kind, record.since) == (("needs_decision", "model_refused"), stopped)
    assert _busy(situation, task)
    # the login works again and the subagent takes the instruction: its turn runs, and the task works
    situation.step(child, "working")
    assert _state(situation, task) == ("working", None)
    assert situation.kind(task) == ("working", "subagents")
    # the subagent's turn ends well: the instruction that still runs waits for the subagent and is no work (ADR-4759)
    situation.step(child, "idle")
    assert _state(situation, task) == ("pending", "subagent")
    assert situation.kind(task) == ("pending", "subagent")


def test_an_instruction_to_a_suspended_subagent_waits_with_its_cause(situation: Situation) -> None:
    task, session, child = _helped(situation)
    situation.step(child, "idle")
    situation.step(child, "suspended", "model_quota_exhausted")
    _instructed(situation, session)
    since = situation.hub.clock()
    until = since + timedelta(hours=2)
    _order(situation, child, "model_quota_exhausted", since, until)
    _derive(situation, task)
    # the subagent waits for its quota, a wait that ends by itself at a time (ADR-4759): the task is `pending` for it
    assert _state(situation, task) == ("pending", "quota_wait")
    assert (situation.kind(task), _word(situation, task)) == (("pending", "quota_wait"), "paused")
    assert situation.desk.rows("SELECT wait_until FROM hub.task_attention WHERE task_id = %s", task) == [(until,)]
    assert _busy(situation, task)  # no agent works, but the task is not finished: the hub does not close it
    assert _told(situation, task) == 0
    # no access exists any more: nothing goes on by itself, so the task rests (the order derives it,
    # `agent_hub.models.access._written`) with the cause and the beginning of that wait, and its owner is told
    situation.hub.clock.advance(60)
    gone = situation.hub.clock()
    _order(situation, child, "model_access_unavailable", gone, gone + timedelta(minutes=15))
    _derive(situation, task)
    assert _state(situation, task) == ("idle", None)
    record = situation.record(task)
    assert record is not None
    assert (record.kind, record.since) == (("blocked", "model_access_missing"), gone)
    assert _busy(situation, task)
    assert [_told(situation, task) for _again in range(2)] == [1, 0]
    # an access serves again and the subagent resumes for the instruction: a start is a wait, never work (ADR-4759)
    _served(situation, child)
    situation.step(child, "resuming", "platform_wake")
    assert _state(situation, task) == ("pending", "subagent")
    assert situation.kind(task) == ("pending", "subagent")
    situation.step(child, "working")
    assert _state(situation, task) == ("working", None)


def test_a_suspended_subagent_nobody_waits_for_is_no_wait(situation: Situation) -> None:
    task, _session, child = _helped(situation)
    situation.step(child, "idle")
    situation.step(child, "suspended")
    now = situation.hub.clock()
    _order(situation, child, "model_access_unavailable", now, now + timedelta(minutes=15))
    _derive(situation, task)
    situation.refresh(task)
    assert situation.kind(task) == ("done", "idle")
    assert not _busy(situation, task)
    assert _told(situation, task) == 0


def test_a_refused_subagent_without_an_access_keeps_the_beginning_of_its_wait(situation: Situation) -> None:
    """ADR-4686: a rate limit refused the subagent's turn, then its credential was deleted. The orders end every 15
    minutes; the record names the missing access since the first of them and no next try, and its owner is told once."""
    task, _session, child = _helped(situation)
    situation.step(child, "idle", "model_rate_limit")
    due = situation.hub.clock() + timedelta(minutes=5)
    situation.desk.execute("UPDATE hub.session SET retry_wait_until = %s WHERE id = %s", due, child)
    situation.refresh(task)
    assert situation.kind(task) == ("blocked", "model_retry")
    situation.hub.clock.advance(60)
    since = situation.hub.clock()
    found = []
    told = 0
    for _renewal in range(4):
        now = situation.hub.clock()
        _order(situation, child, "model_access_unavailable", since, now + timedelta(minutes=15))
        situation.refresh(task)
        told += _told(situation, task)
        situation.desk.execute("UPDATE hub.notification SET read_at = %s WHERE read_at IS NULL", now)
        found.append(situation.record(task))
        situation.hub.clock.advance(15 * 60)
    assert found[0] is not None
    assert (found[0].kind, found[0].since) == (("blocked", "model_access_missing"), since)
    assert found == [found[0]] * 4
    assert situation.desk.rows("SELECT wait_until FROM hub.task_attention WHERE task_id = %s", task) == [(None,)]
    assert told == 1
    # an access serves again: the wait is over; a later one is told anew
    _served(situation, child)
    situation.refresh(task)
    assert situation.kind(task) == ("needs_decision", "model_refused")
    later = situation.hub.clock()
    _order(situation, child, "model_access_unavailable", later, later + timedelta(minutes=15))
    situation.refresh(task)
    record = situation.record(task)
    assert record is not None
    assert (record.kind, record.since) == (("blocked", "model_access_missing"), later)
    assert _told(situation, task) == 1


def test_a_refused_login_is_expected_to_continue_in_a_subagent_only(situation: Situation) -> None:
    """The runner continues a subagent's turn after a refused login, never a main session's: the hub waits for the
    report of the first and names the second at once."""
    task, session = situation.working()
    situation.hub.clock.advance(1)
    operation, answer = situation.ops.decide(session, "subagent.request", dedupe="helper")
    child = answer["child_session_id"]
    situation.scene.sessions[child] = (task, situation.desk.wg)
    situation.ops.finish(operation)
    situation.step(child, "working")
    situation.step(session, "idle")
    situation.step(child, "idle", "model_authentication_failed")
    stopped = situation.hub.clock()
    assert _state(situation, task) == ("pending", "model_retry")
    assert situation.kind(task) == ("blocked", "model_retry")
    assert situation.desk.rows("SELECT wait_until FROM hub.task_attention WHERE task_id = %s", task) == [
        (stopped + STOP_REPORT_WAIT,)
    ]
    # the wait is the subagent's, not the main session's, which ended its turn normally
    ((waits,),) = situation.desk.rows("SELECT waits FROM hub.task WHERE id = %s", task)
    assert [wait["session_id"] for wait in waits] == [child]
    # the runner reported no continuation in time: the record names the stop
    situation.hub.clock.advance(int(STOP_REPORT_WAIT.total_seconds()) + 1)
    assert operation_jobs.settle_lagging(situation.hub.app.state.hub) == 1
    assert _state(situation, task) == ("idle", "model_authentication_failed")
    record = situation.record(task)
    assert record is not None
    assert (record.kind, record.since) == (("needs_decision", "model_refused"), stopped)
    # a main session's refused login is never continued
    situation.step(child, "stopped")
    situation.step(session, "working")
    situation.step(session, "idle", "model_authentication_failed")
    assert _state(situation, task) == ("idle", "model_authentication_failed")
    assert situation.kind(task) == ("needs_decision", "model_refused")


def test_a_stop_of_a_subagent_is_the_reason_of_its_idle_task(situation: Situation) -> None:
    task, session = situation.working()
    situation.hub.clock.advance(1)
    operation, answer = situation.ops.decide(session, "subagent.request", dedupe="helper")
    child = answer["child_session_id"]
    situation.scene.sessions[child] = (task, situation.desk.wg)
    situation.ops.finish(operation)
    situation.step(child, "working")
    situation.step(session, "idle")
    # a billing refusal is never continued: the record names the stop at once
    situation.step(child, "idle", "model_billing_error")
    assert _state(situation, task) == ("idle", "model_billing_error")
    assert situation.kind(task) == ("needs_decision", "model_refused")
    situation.step(child, "stopped")  # an ended session holds no stop
    assert _state(situation, task) == ("idle", None)
