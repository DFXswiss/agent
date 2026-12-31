"""U-HUB-tasks (ADR-4581): a task is `idle` only when nothing of it works - a subagent on its way to work and a running
operation of a live session keep it `working` after its main session ended its turn - and a turn the model provider
refused is the reason of the session and of its idle task, with the time of the stop, until that session works again.
The task row, its attention record and the state word the clients show are read after every writer's own transaction:
session transitions, the registration of an operation, its reported steps and the expiry job."""

from __future__ import annotations

import logging
from datetime import timedelta

import pytest

from agent_hub import signals
from agent_hub.attention import jobs as attention_jobs
from agent_hub.attention.derive import STOP_REPORT_WAIT, agent_state
from agent_hub.notifications import signals as notification_signals
from agent_hub.operations import jobs as operation_jobs
from agent_hub.sessions.effects import Effects
from agent_hub.sessions.taskstate import HUB, lock_task, refresh_task
from agent_hub.stream import presence
from tests.platform.hub.attention.support import Situation


def _state(situation: Situation, task: str) -> tuple[str, str | None]:
    return tuple(situation.desk.rows("SELECT state, state_reason FROM hub.task WHERE id = %s", task)[0])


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
    # the main session ends its turn while its subagent has not begun to work: the task waits for its start (ADR-4783)
    situation.step(session, "idle")
    assert _state(situation, task) == ("working", None)
    assert situation.kind(task) == ("working", "subagent_wait")
    situation.step(child, "working")
    assert _state(situation, task) == ("working", None)
    assert (situation.kind(task), _word(situation, task)) == (("working", "subagents"), "working")
    # the subagent's turn ended and nothing of the task runs any more: only now it is idle
    situation.step(child, "idle")
    assert _state(situation, task) == ("idle", None)
    assert (situation.kind(task), _word(situation, task)) == (("done", "idle"), "result")


def test_a_running_operation_of_a_resting_session_keeps_the_task_working(situation: Situation) -> None:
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
    # an operation registered while the session rests makes the task work again, and its expiry ends that
    waiting, _answer = situation.ops.decide(session, "github.comment")
    assert _state(situation, task) == ("working", None)
    assert situation.kind(task) == ("working", "operation")
    situation.hub.clock.advance(31 * 60)
    assert operation_jobs.expire(situation.hub.app.state.hub) == 1
    assert situation.ops.state(waiting) == "expired"
    assert _state(situation, task) == ("idle", None)
    assert situation.kind(task) == ("blocked", "wake_pending")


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
    assert _state(situation, task) == ("idle", None)
    assert situation.kind(task) == ("done", "idle")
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
    assert _state(situation, task) == ("idle", None)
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
    assert situation.kind(task) == ("done", "idle")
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
    assert _state(situation, task) == ("idle", None)
    assert situation.kind(task) == ("done", "idle")
    assert operation_jobs.settle_lagging(context) == 0
    # back online, the job makes the task work again without a step of the operation
    situation.desk.execute("UPDATE hub.device SET offline_since = NULL WHERE id = %s", device)
    assert operation_jobs.settle_lagging(context) == 1
    assert _state(situation, task) == ("working", None)
    assert situation.kind(task) == ("working", "operation")
    assert operation_jobs.settle_lagging(context) == 0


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
    assert (record.kind, record.since) == (("blocked", "model_refused"), older)


def test_the_recheck_names_a_stop_whose_continuation_was_never_reported(situation: Situation) -> None:
    task, session = situation.working()
    situation.hub.clock.advance(60)
    situation.step(session, "idle", "model_overloaded")
    stopped = situation.hub.clock()
    context = situation.hub.app.state.hub
    assert situation.kind(task) == ("blocked", "model_retry")
    assert attention_jobs.recheck(context) == 1  # looked at, and the report of the continuation is still expected
    assert situation.kind(task) == ("blocked", "model_retry")
    # the time passes without a report and without another write of the task: the job alone names the stop
    situation.hub.clock.advance(int(STOP_REPORT_WAIT.total_seconds()) + 1)
    assert attention_jobs.recheck(context) == 1
    record = situation.record(task)
    assert record is not None
    assert (record.kind, record.since) == (("blocked", "model_refused"), stopped)
    assert _word(situation, task) == "failed"
    assert attention_jobs.recheck(context) == 0


def test_a_continuation_reported_after_the_stop_replaces_the_expected_time(situation: Situation) -> None:
    task, session = situation.working()
    situation.hub.clock.advance(60)
    situation.step(session, "idle", "model_rate_limit")
    stopped = situation.hub.clock()
    # the runner's report of its continuation arrives after the transition and sets the session's time
    # (`agent_hub.models.outbox`, the item `session_wait`): the record names that time, not the expected one
    due = stopped + timedelta(minutes=3)
    situation.desk.execute("UPDATE hub.session SET retry_wait_until = %s WHERE id = %s", due, session)
    assert situation.refresh(task)
    assert situation.kind(task) == ("blocked", "model_retry")
    assert situation.desk.rows("SELECT wait_until FROM hub.task_attention WHERE task_id = %s", task) == [(due,)]
    # past the expected time the turn still counts as continued, until the reported time passes too
    situation.hub.clock.advance(int(STOP_REPORT_WAIT.total_seconds()) + 1)
    situation.refresh(task)
    assert situation.kind(task) == ("blocked", "model_retry")
    situation.hub.clock.advance(180)
    assert attention_jobs.recheck(situation.hub.app.state.hub) == 1
    record = situation.record(task)
    assert record is not None
    assert (record.kind, record.since) == (("blocked", "model_refused"), stopped)


def test_a_stop_by_the_model_provider_carries_its_reason_and_its_time(situation: Situation) -> None:
    task, session = situation.working()
    situation.hub.clock.advance(60)
    situation.step(session, "idle", "model_rate_limit")
    stopped = situation.hub.clock()
    assert _state(situation, task) == ("idle", "model_rate_limit")
    assert situation.desk.rows("SELECT state, state_reason FROM hub.session WHERE id = %s", session) == [
        ("idle", "model_rate_limit")
    ]
    # the runner reports its continuation in a later item: until that report is due the turn counts as continued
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
    assert (record.kind, record.ref_kind, record.ref_id) == (("blocked", "model_refused"), "session", session)
    assert record.since == stopped  # the record names the time of the stop, not the time the wait for a report ended
    assert _word(situation, task) == "failed"
    situation.step(session, "resuming", "platform_wake")
    assert _state(situation, task) == ("starting", None)
    situation.step(session, "idle")
    assert _state(situation, task) == ("idle", "model_rate_limit")
    assert situation.kind(task) == ("blocked", "model_refused")
    assert situation.desk.rows("SELECT state_at FROM hub.task WHERE id = %s", task) == [(stopped,)]
    # the next turn ends it, and a turn that ends normally leaves a plain idle task
    situation.step(session, "working")
    assert _state(situation, task) == ("working", None)
    situation.step(session, "idle")
    assert _state(situation, task) == ("idle", None)
    assert (situation.kind(task), _word(situation, task)) == (("done", "idle"), "result")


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
    assert _state(situation, task) == ("idle", "model_authentication_failed")
    assert situation.kind(task) == ("blocked", "model_retry")  # nothing works meanwhile (ADR-4783)
    assert situation.desk.rows("SELECT wait_until FROM hub.task_attention WHERE task_id = %s", task) == [
        (stopped + STOP_REPORT_WAIT,)
    ]
    # the runner reported no continuation in time: the record names the stop
    situation.hub.clock.advance(int(STOP_REPORT_WAIT.total_seconds()) + 1)
    assert attention_jobs.recheck(situation.hub.app.state.hub) == 1
    record = situation.record(task)
    assert record is not None
    assert (record.kind, record.since) == (("blocked", "model_refused"), stopped)
    # a main session's refused login is never continued
    situation.step(child, "stopped")
    situation.step(session, "working")
    situation.step(session, "idle", "model_authentication_failed")
    assert _state(situation, task) == ("idle", "model_authentication_failed")
    assert situation.kind(task) == ("blocked", "model_refused")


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
    assert situation.kind(task) == ("blocked", "model_refused")
    situation.step(child, "stopped")  # an ended session holds no stop
    assert _state(situation, task) == ("idle", None)
