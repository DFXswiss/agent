"""U-HUB-operations (ADR-4685): the end or the loss of a step wakes the task that waits for it, exactly once.

A main session ends its turn while a step of it runs. The hub writes the durable ping of the step's end, whoever ended
it and wherever the session went, asks the device at most three times and stores why it gave up. The three tasks of
2026-12-31 that nobody woke are rebuilt at the end of the file."""

from __future__ import annotations

import itertools
import logging
import threading
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from uuid import UUID

import pytest

from agent_core.record.connection import parse_connection_string
from agent_hub import signals
from agent_hub.attention import store as attention_store
from agent_hub.audit.chain import AUDIT_LOCK, AuditRow, append_audit, append_audits
from agent_hub.audit.details import detail_violation
from agent_hub.db import migrate
from agent_hub.db.pool import open_pool
from agent_hub.device import decisions
from agent_hub.failover import sweep as failover
from agent_hub.failover import watchdog
from agent_hub.notifications import steps
from agent_hub.operations import jobs
from agent_hub.sessions import prompts, recovery, run_lifetime
from agent_hub.sessions.effects import Effects
from agent_hub.sessions.signals import follow_device
from agent_hub.stream.publish import MemoryPublisher
from agent_runner.operations import pipeline
from agent_runner.pings import note, send
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.operations.support import Ops
from tests.platform.hub.operations.test_task_delivered import checked
from tests.platform.hub.orgs.support import new_id
from tests.platform.hub.outbox.support import item as outbox_item
from tests.platform.hub.tasks.support import audit_rows


def context(ops: Ops) -> Any:
    return ops.hub.app.state.hub


def later(ops: Ops, seconds: float, *, online: bool = True) -> None:
    """Time passes; the scene's device keeps its connection unless `online` is False."""
    ops.hub.clock.advance(seconds)
    if online:
        ops.desk.online(ops.device)


def main_of(ops: Ops) -> tuple[str, str]:
    """A task and its working main session with all its transitions, on the scene's device."""
    task, session = ops.desk.started()
    ops.desk.walk(session, "vm_assigning", "prompt_delivering", "working")
    ops.scene.sessions[session] = (task, ops.desk.wg)
    return task, session


def two_mains(ops: Ops) -> tuple[tuple[str, str], tuple[str, str]]:
    """`main_of` twice: only the scene's device is online, so the second session is not placed on the other one."""
    ops.desk.offline(ops.scene.other_device)
    return main_of(ops), main_of(ops)


def step_of(ops: Ops, session: str, op_type: str = "github.get_checks") -> str:
    """An operation of the session that executes."""
    operation, answer = ops.decide(session, op_type)
    assert answer["state"] == "accepted"
    assert ops.step(operation, "executing")[0][1] == "ok"
    return operation


def ended(ops: Ops, operation: str) -> str | None:
    """The runner reports the end of the executing operation; the ID of its result event."""
    result = ops.finish(operation, "failed")
    assert ops.state(operation) == "failed"
    return result


def closed(ops: Ops, task: str) -> None:
    ops.desk.execute("UPDATE hub.task SET state = 'closed', closed_at = %s WHERE id = %s", ops.hub.clock(), task)


def rest(ops: Ops, session: str) -> None:
    later(ops, 1)
    ops.desk.transition(session, "idle")


def pings(ops: Ops, session: str) -> list[tuple[Any, ...]]:
    """`(kind, ref, attempts, whether one is due, why the hub gave up)` of the session's pings, oldest first."""
    found = ops.desk.rows(
        "SELECT kind, ref, attempts, next_at IS NOT NULL AND next_at < 'infinity', gave_up_reason"
        " FROM hub.session_ping WHERE session_id = %s ORDER BY created_at, id",
        session,
    )
    return [tuple(row) for row in found]


def wakes(ops: Ops) -> list[tuple[str, str, int]]:
    """`(step, cause, attempt)` of the audit rows `session.wake`."""
    return [(row[3]["step_id"], row[3]["cause"], row[3]["attempt"]) for row in audit_rows(ops.desk, "session.wake")]


def asked(published: MemoryPublisher) -> int:
    """How many hints `ping` went out."""
    return sum(1 for item in published.items() if item.audience.kind == "device" and item.frame == steps.HINT)


def listed(ops: Ops, session: str) -> list[str]:
    """The refs of the session's pings in the desired state of the scene's device."""
    response = ops.fleet.client(ops.device).get("/v1/device/state")
    assert response.status_code == 200, response.text
    return [item["ref"] for item in response.json()["pings"] if item["session_id"] == session]


def newest_main(ops: Ops, task: str) -> str:
    [(found,)] = ops.desk.rows(
        "SELECT id::text FROM hub.session WHERE task_id = %s AND depth = 0 ORDER BY created_at DESC, id DESC LIMIT 1",
        task,
    )
    return str(found)


def record(ops: Ops, task: str) -> tuple[str, str]:
    [found] = ops.desk.rows("SELECT category, reason FROM hub.task_attention WHERE task_id = %s", task)
    return found[0], found[1]


def waits(ops: Ops, task: str) -> tuple[str, str, Any]:
    """The stored state of the task with its cause and its beginning."""
    [found] = ops.desk.rows("SELECT state, state_reason, state_at FROM hub.task WHERE id = %s", task)
    return found[0], found[1], found[2]


def requested(ops: Ops, operation: str) -> Any:
    """When the session requested the operation: the beginning of the wait for it."""
    return ops.desk.rows("SELECT created_at FROM hub.operation WHERE id = %s", operation)[0][0]


def delivered(ops: Ops, session: str, ping: UUID) -> None:
    """The device acknowledges the delivery of the ping."""
    detail = {"ping_id": str(ping), "kind": steps.OPERATION, "via": "hook"}
    ops.outbox.ok(ops.outbox.audit(ops.outbox.position() + 1, "ping.delivered", detail, session_id=session))


def expired(ops: Ops, operation: str, limit: timedelta = jobs.EXECUTING_LIMIT) -> None:
    """The hub ends the operation, whose end nobody reported within its bound."""
    ops.desk.execute("UPDATE hub.operation SET started_at = %s WHERE id = %s", ops.hub.clock() - limit, operation)
    assert jobs.expire(context(ops)) == 1
    assert ops.operation(operation)[:2] == ("expired", "timeout")


def real_end(ops: Ops, operation: str, state: str) -> tuple[str, str]:
    """The runner reports the end of an operation the hub ended already; the report's status and the result's ID."""
    event = ops.scene.wg_event(ops.device, "operation.result", ref=operation)
    result = str(event["header"]["id"])
    ops.outbox.ok(ops.outbox.event(ops.outbox.position() + 1, event))
    extra = {"error_code": "upstream_error", "retryable": True} if state == "failed" else {}
    return ops.step(operation, state, result_event_id=result, **extra)[0][1], result


def succeeded_by(ops: Ops, task: str, session: str) -> str:
    """The main session ends and the next prompt starts its successor, placed on the scene's device."""
    ops.desk.transition(session, "stopped")
    later(ops, 1)
    assert ops.desk.prompt(ops.scene.writer, task).status_code < 300
    found = newest_main(ops, task)
    assert found != session
    ops.desk.execute("UPDATE hub.session SET device_id = %s WHERE id = %s", ops.device.id, found)
    return found


@pytest.fixture
def occasions() -> Iterator[list[dict[str, Any]]]:
    """Every signal `task.attention` that would notify a person (the discovered subscribers stay)."""
    seen: list[dict[str, Any]] = []
    found = {name: list(items) for name, items in signals.configure().items()}
    found.setdefault(attention_store.SIGNAL, []).append(lambda _name, ids: seen.append(dict(ids)))
    signals.configure(found)
    yield seen
    signals.configure()


def child_of(ops: Ops, parent: str, turn: str | None = None) -> str:
    """A subagent of the session whose turn runs; `turn` is the reason of that turn, None for an instruction."""
    child = new_id()
    ops.desk.execute(
        "INSERT INTO hub.session (id, task_id, org_id, wg_id, owner_id, device_id, parent_session_id, depth, state,"
        " agent_kind, created_at) SELECT %s, task_id, org_id, wg_id, owner_id, device_id, id, 1, 'vm_assigning',"
        " agent_kind, created_at FROM hub.session WHERE id = %s",
        child,
        parent,
    )
    ops.desk.walk(child, "prompt_delivering")
    ops.desk.transition(child, "working", turn)
    return child


def moded(ops: Ops, task: str) -> None:
    """A person put the task into the working mode whose own driver wakes it."""
    ops.desk.execute(
        "INSERT INTO hub.task_mode (task_id, mode, version, state, chosen_by, way, changed_at, changed_by)"
        " VALUES (%s, 'coordinator', 1, 'on', %s, 'web', %s, %s)",
        task,
        ops.scene.writer.id,
        ops.hub.clock(),
        ops.scene.writer.id,
    )


def nothing_set(ops: Ops) -> bool:
    """No task is in a working mode and no workgroup has the setting with which the hub leads its pull requests."""
    [(modes, settings)] = ops.desk.rows(
        "SELECT (SELECT count(*) FROM hub.task_mode), (SELECT count(*) FROM hub.wg_hub_leads)"
    )
    return (modes, settings) == (0, 0)


# --- the parity with the runner ---


def test_the_ping_is_the_one_the_runner_gives() -> None:
    """The hub's ping of a session's own operation has the ID of the runner's own one, so a device that made it and
    then finds it in its desired state holds one ping and wakes the session once."""
    ref = new_id()
    for kind in steps.KINDS:
        assert str(steps.ping_id(kind, UUID(ref))) == send.stable_ping_id(kind, ref)
    assert steps.ping_id(steps.OPERATION, UUID(ref), new_id()) != steps.ping_id(steps.OPERATION, UUID(ref))
    assert steps.ASK == note.ASK
    assert len(steps.WAITS) == steps.MAX_ATTEMPTS


def test_every_audit_row_of_a_wake_fits_its_contract() -> None:
    """Whatever the hub writes about a wake, the audit chain takes it: every step, cause and reason, from no attempt -
    a kept ping whose device went away before the hub asked it once - to the last one."""
    for step, attempts in itertools.product(steps.STEPS.values(), range(steps.MAX_ATTEMPTS + 1)):
        ref = {"step": step, "step_id": new_id()}
        for cause in (steps.ENDED, steps.CARRIED, steps.MISSED, steps.AGAIN):
            wake = {**ref, "cause": cause, "attempt": attempts, "attempts": steps.MAX_ATTEMPTS}
            assert detail_violation("session.wake", wake) is None, wake
        for reason in (steps.UNDELIVERED, steps.DEVICE_OFFLINE):
            gave_up = {**ref, "reason": reason, "attempts": attempts}
            assert detail_violation("session.wake_undelivered", gave_up) is None, gave_up


# --- who is told ---


def test_the_end_of_a_step_wakes_the_resting_session_once(ops: Ops, published: MemoryPublisher) -> None:
    """While the step runs nothing disturbs the session; its end writes one ping, one audit row and one hint, and the
    device finds the ping in its desired state until it acknowledges the delivery."""
    _task, session = main_of(ops)
    operation = step_of(ops, session)
    rest(ops, session)
    published.clear()
    later(ops, 600)
    assert steps.wake_due(context(ops)) == 0
    assert (pings(ops, session), asked(published)) == ([], 0)
    ended(ops, operation)
    assert pings(ops, session) == [("operation.finished", operation, 1, True, None)]
    assert wakes(ops) == [(operation, "ended", 1)]
    assert asked(published) == 1
    assert listed(ops, session) == [operation]
    ping = str(steps.ping_id(steps.OPERATION, UUID(operation)))
    detail = {"ping_id": ping, "kind": "operation.finished", "via": "hook"}
    ops.outbox.ok(ops.outbox.audit(ops.outbox.position() + 1, "ping.delivered", detail, session_id=session))
    assert pings(ops, session) == [("operation.finished", operation, 1, False, None)]
    assert listed(ops, session) == []
    later(ops, 7200)
    assert steps.wake_due(context(ops)) == 0
    assert len(wakes(ops)) == 1


def test_an_end_reported_twice_wakes_once(ops: Ops) -> None:
    _task, session = main_of(ops)
    operation = step_of(ops, session)
    rest(ops, session)
    result = ended(ops, operation)
    ops.step(operation, "failed", error_code="upstream_error", retryable=True, result_event_id=result)
    with ops.hub.pool.connection() as connection, connection.transaction():
        again = steps.operation_ended(connection, UUID(operation), ops.hub.clock(), Effects(), told=True)
    assert again is False
    assert len(pings(ops, session)) == len(wakes(ops)) == 1


def test_a_working_session_is_told_by_its_runner_alone(ops: Ops) -> None:
    """A session at work sees the runner's own ping with its next tool call: the hub writes none."""
    _task, session = main_of(ops)
    ended(ops, step_of(ops, session))
    assert (pings(ops, session), wakes(ops)) == ([], [])


def test_an_operation_nobody_waits_for_wakes_nobody(ops: Ops) -> None:
    _task, session = main_of(ops)
    operation = step_of(ops, session)
    ops.desk.execute("UPDATE hub.operation SET type = 'workvm.release' WHERE id = %s", operation)
    rest(ops, session)
    ended(ops, operation)
    assert pings(ops, session) == []


def test_the_step_of_a_closed_task_wakes_nobody(ops: Ops) -> None:
    task, session = main_of(ops)
    operation = step_of(ops, session)
    rest(ops, session)
    closed(ops, task)
    ended(ops, operation)
    assert pings(ops, session) == []


def test_several_ends_wait_together(ops: Ops) -> None:
    """The ends of several steps are listed together, so the device hands them over with one prompt
    (`tests/platform/runner/pings/test_wake.py`)."""
    _task, session = main_of(ops)
    running = [step_of(ops, session) for _ in range(3)]
    rest(ops, session)
    for operation in running:
        ended(ops, operation)
    assert sorted(listed(ops, session)) == sorted(running)
    assert len(wakes(ops)) == 3


# --- without and with the working mode that has a driver of its own ---


def test_a_wake_needs_no_mode_and_no_setting(ops: Ops) -> None:
    """The setting of the workgroup and the working mode are off from the first step to the delivery, for the end of a
    step, for a lost one and for a new main session; nothing switches them on."""
    assert nothing_set(ops)
    task, first = main_of(ops)
    done, lost = step_of(ops, first), step_of(ops, first)
    rest(ops, first)
    ended(ops, done)
    long_ago = ops.hub.clock() - jobs.EXECUTING_LIMIT
    ops.desk.execute("UPDATE hub.operation SET started_at = %s WHERE id = %s", long_ago, lost)
    assert jobs.expire(context(ops)) == 1
    assert sorted(listed(ops, first)) == sorted([done, lost])
    later(ops, steps.WAITS[0].total_seconds())
    assert steps.wake_due(context(ops)) == 2
    ops.desk.transition(first, "stopped")
    later(ops, 1)
    assert ops.desk.prompt(ops.scene.writer, task).status_code < 300
    second = newest_main(ops, task)
    assert sorted(row[1] for row in pings(ops, second)) == sorted([done, lost])
    ops.desk.execute("UPDATE hub.session SET device_id = %s WHERE id = %s", ops.device.id, second)
    for operation in (done, lost):
        ping = str(steps.ping_id(steps.OPERATION, UUID(operation), UUID(second)))
        detail = {"ping_id": ping, "kind": "operation.finished", "via": "hook"}
        ops.outbox.ok(ops.outbox.audit(ops.outbox.position() + 1, "ping.delivered", detail, session_id=second))
    assert [row[3] for row in pings(ops, second)] == [False, False]
    assert nothing_set(ops)


def test_a_task_in_the_mode_stays_as_it_was(ops: Ops) -> None:
    """The mode's own driver wakes the task: no ping for an ended step or a subagent, no bound for a running one."""
    task, session = main_of(ops)
    done, running = step_of(ops, session), step_of(ops, session)
    moded(ops, task)
    child = child_of(ops, session)
    rest(ops, session)
    ended(ops, done)
    later(ops, 60)
    ops.desk.transition(child, "idle")
    later(ops, steps.MISSED_AFTER.total_seconds())
    assert steps.wake_due(context(ops)) == 0
    later(ops, jobs.EXECUTING_LIMIT.total_seconds() + 1)
    assert jobs.expire(context(ops)) == 0
    assert ops.state(running) == "executing"
    assert (pings(ops, session), wakes(ops)) == ([], [])


def test_a_wake_that_waits_when_the_mode_is_chosen_is_dropped(ops: Ops) -> None:
    task, first = main_of(ops)
    operation = step_of(ops, first)
    rest(ops, first)
    ended(ops, operation)
    moded(ops, task)
    ops.desk.transition(first, "stopped")
    later(ops, 1)
    assert ops.desk.prompt(ops.scene.writer, task).status_code < 300
    second = newest_main(ops, task)
    assert second != first
    assert pings(ops, second) == []
    later(ops, steps.WAITS[0].total_seconds())
    assert steps.wake_due(context(ops)) == 0
    assert pings(ops, first)[0][2:] == (1, False, None)
    assert wakes(ops) == [(operation, "ended", 1)]


def test_a_task_in_the_mode_whose_device_is_gone_stays_as_it_was(ops: Ops) -> None:
    task, first = main_of(ops)
    step_of(ops, first)
    moded(ops, task)
    rest(ops, first)
    ops.desk.offline(ops.device)
    ops.desk.execute("UPDATE hub.device SET offline_since = %s WHERE id = %s", ops.hub.clock(), ops.device.id)
    later(ops, context(ops).config.device_failover_seconds + 1, online=False)
    ops.desk.online(ops.scene.other_device)
    failover.sweep(context(ops))
    assert newest_main(ops, task) == first
    assert pings(ops, first) == []


# --- a lost step ---


@pytest.mark.parametrize("state", ["idle", "working"])
def test_an_operation_that_never_reports_its_end_is_ended_and_told(ops: Ops, state: str) -> None:
    """The executor is gone and the device is online: the operation ends within the bound, and its session is told,
    also while it works, because no runner tells this end."""
    _task, session = main_of(ops)
    operation = step_of(ops, session)
    if state == "idle":
        rest(ops, session)
    [(started,)] = ops.desk.rows("SELECT started_at FROM hub.operation WHERE id = %s", operation)
    bound = started + jobs.EXECUTING_LIMIT
    later(ops, (bound - ops.hub.clock()).total_seconds() - 1)
    assert jobs.expire(context(ops)) == 0
    later(ops, 1)
    assert jobs.expire(context(ops)) == 1
    assert ops.operation(operation)[:2] == ("expired", "timeout")
    assert [row[1:3] for row in pings(ops, session)] == [(operation, 1)]
    assert jobs.expire(context(ops)) == 0


def test_a_step_that_waits_for_a_subagent_gets_the_long_bound(ops: Ops) -> None:
    _task, session = main_of(ops)
    operation = step_of(ops, session)
    ops.desk.execute("UPDATE hub.operation SET type = 'subagent.request' WHERE id = %s", operation)
    later(ops, jobs.EXECUTING_LIMIT.total_seconds() + 1)
    assert jobs.expire(context(ops)) == 0
    later(ops, (jobs.LONG_LIMIT - jobs.EXECUTING_LIMIT).total_seconds())
    assert jobs.expire(context(ops)) == 1


# --- the delivery ---


def test_three_attempts_then_the_reason_is_stored_and_shown(ops: Ops, published: MemoryPublisher) -> None:
    """A device that never delivers is asked three times; then the hub stores why, and the task shows it until its
    session begins a turn. Nothing but the database holds the state, so every pass may be one of a new process."""
    task, session = main_of(ops)
    operation = step_of(ops, session)
    rest(ops, session)
    published.clear()
    ended(ops, operation)
    assert steps.wake_due(context(ops)) == 0  # not due yet
    for attempt, wait in ((2, steps.WAITS[0]), (3, steps.WAITS[1])):
        later(ops, wait.total_seconds())
        assert steps.wake_due(context(ops)) == 1
        assert pings(ops, session)[0][2:] == (attempt, True, None)
    assert record(ops, task) != ("blocked", "wake_undelivered")
    later(ops, steps.WAITS[2].total_seconds())
    assert steps.wake_due(context(ops)) == 0
    assert pings(ops, session)[0][2:] == (3, False, "undelivered")
    assert wakes(ops) == [(operation, "ended", 1), (operation, "again", 2), (operation, "again", 3)]
    assert asked(published) == 3
    [gave_up] = audit_rows(ops.desk, "session.wake_undelivered")
    assert gave_up[3] == {"step": "operation", "step_id": operation, "reason": "undelivered", "attempts": 3}
    assert record(ops, task) == ("blocked", "wake_undelivered")
    assert listed(ops, session) == [operation]  # a device that recovers still delivers it
    later(ops, 7200)
    assert steps.wake_due(context(ops)) == 0
    ops.desk.transition(session, "working")
    assert record(ops, task)[0] == "working"
    later(ops, 1)
    ops.desk.transition(session, "idle")
    assert record(ops, task) != ("blocked", "wake_undelivered")


def test_only_the_acknowledgement_ends_the_wait(ops: Ops) -> None:
    """A turn of the session is no proof that it was told: while it works no attempt counts, and once it rests again
    without an acknowledgement the hub asks again."""
    task, session = main_of(ops)
    operation = step_of(ops, session)
    rest(ops, session)
    ended(ops, operation)
    later(ops, 1)
    ops.desk.transition(session, "working")
    later(ops, steps.WAITS[0].total_seconds())
    assert steps.wake_due(context(ops)) == 0
    assert pings(ops, session)[0][2:] == (1, True, None)
    rest(ops, session)
    assert record(ops, task) == ("blocked", "wake_pending")
    later(ops, steps.SOON.total_seconds())
    assert steps.wake_due(context(ops)) == 1
    delivered(ops, session, steps.ping_id(steps.OPERATION, UUID(operation)))
    assert pings(ops, session)[0][2:] == (2, False, None)
    assert record(ops, task) == ("done", "idle")
    later(ops, 7200)
    assert steps.wake_due(context(ops)) == 0


def test_an_old_turn_reported_in_one_batch_with_the_end_hides_no_wake(ops: Ops) -> None:
    """The device was away and reports the beginning and the end of an old turn together with the end of the step, all
    received at once. The session was told nothing: the wait stays shown, and every attempt is made. Nor does a turn of
    before that arrives after the hub gave up clear what it shows."""
    task, session = main_of(ops)
    operation = step_of(ops, session)
    rest(ops, session)
    later(ops, 600)
    received = ops.hub.clock()
    ops.desk.transition(session, "working", at=received - timedelta(seconds=500))
    ops.desk.transition(session, "idle", at=received - timedelta(seconds=400))
    ended(ops, operation)
    assert pings(ops, session) == [("operation.finished", operation, 1, True, None)]
    assert record(ops, task) == ("blocked", "wake_pending")
    for wait, asked_for in zip(steps.WAITS, (1, 1, 0), strict=True):
        later(ops, wait.total_seconds())
        assert steps.wake_due(context(ops)) == asked_for
    assert wakes(ops) == [(operation, "ended", 1), (operation, "again", 2), (operation, "again", 3)]
    assert record(ops, task) == ("blocked", "wake_undelivered")
    later(ops, 1)
    received = ops.hub.clock()
    ops.desk.transition(session, "working", at=received - timedelta(seconds=900))
    ops.desk.transition(session, "idle", at=received - timedelta(seconds=800))
    assert record(ops, task) == ("blocked", "wake_undelivered")


def test_a_batch_sent_again_after_a_restart_of_the_runner_keeps_its_wake(ops: Ops) -> None:
    """One push holds the beginning and the end of an old turn and the end of the step. Its answer is lost, the runner
    restarts, sends the stored items again and reports the present state of the session. That is one wake, which stays
    open until the device acknowledges it: the hub asks again, and the next main session takes it over."""
    task, session = main_of(ops)
    operation = step_of(ops, session)
    rest(ops, session)
    later(ops, 600)
    box = ops.outbox
    first = box.position() + 1
    result = ops.scene.wg_event(ops.device, "operation.result", ref=operation)
    end = {
        "operation_id": operation,
        "state": "failed",
        "at": box.now(-300),
        "result_event_id": str(result["header"]["id"]),
        "error_code": "upstream_error",
        "retryable": True,
    }
    batch = [
        box.transition(first, session, "working", at=box.now(-500)),
        box.transition(first + 1, session, "idle", at=box.now(-400)),
        box.event(first + 2, result),
        outbox_item(first + 3, "operation_transition", end),
    ]
    assert [status for _seq, status, _error in box.statuses(*batch)] == ["ok"] * 4
    assert [status for _seq, status, _error in box.statuses(*batch)] == ["replayed"] * 4
    assert box.statuses(box.transition(first + 4, session, "idle", resync=True)) == [(first + 4, "ok", None)]
    assert pings(ops, session) == [("operation.finished", operation, 1, True, None)]
    assert record(ops, task) == ("blocked", "wake_pending")
    assert listed(ops, session) == [operation]
    later(ops, steps.WAITS[0].total_seconds())
    assert steps.wake_due(context(ops)) == 1
    second = succeeded_by(ops, task, session)
    assert pings(ops, second) == [("operation.finished", operation, None, True, None)]
    assert wakes(ops) == [(operation, "ended", 1), (operation, "again", 2), (operation, "carried", 0)]
    delivered(ops, second, steps.ping_id(steps.OPERATION, UUID(operation), UUID(second)))
    later(ops, steps.WAITS[0].total_seconds())
    assert steps.wake_due(context(ops)) == 0


def test_a_device_that_stays_away_is_named(ops: Ops) -> None:
    """No attempt counts while the device is offline; after an hour the reason says so."""
    task, session = main_of(ops)
    operation = step_of(ops, session)
    rest(ops, session)
    ended(ops, operation)
    ops.desk.offline(ops.device)
    later(ops, steps.OFFLINE_LIMIT.total_seconds() - 1, online=False)
    assert steps.wake_due(context(ops)) == 0
    assert pings(ops, session)[0][2:] == (1, True, None)
    later(ops, steps.SOON.total_seconds(), online=False)
    assert steps.wake_due(context(ops)) == 0
    assert pings(ops, session)[0][2:] == (1, False, "device_offline")
    assert record(ops, task) == ("blocked", "wake_undelivered")


@pytest.mark.parametrize(
    ("away", "minutes", "reason"),
    [
        (0, 23, "undelivered"),  # online and silent: three attempts and their waits
        (120, 63, "device_offline"),  # gone for good
        (59, 90, "undelivered"),  # back just before the hour is over, then silent
    ],
)
def test_a_wake_nobody_takes_ends_in_a_stored_reason_within_its_bound(
    ops: Ops, away: int, minutes: int, reason: str
) -> None:
    """Whatever the device does, a wake that is not delivered ends with its reason stored and shown, within `minutes`
    of passes a minute apart, after at most three attempts."""
    task, session = main_of(ops)
    operation = step_of(ops, session)
    rest(ops, session)
    ended(ops, operation)
    if away:
        ops.desk.offline(ops.device)
    for minute in range(1, minutes + 1):
        later(ops, 60, online=minute >= away)
        steps.wake_due(context(ops))
        if pings(ops, session)[0][4] is not None:
            break
    assert pings(ops, session)[0][3:] == (False, reason)
    assert record(ops, task) == ("blocked", "wake_undelivered")
    assert len(wakes(ops)) <= steps.MAX_ATTEMPTS
    assert len(audit_rows(ops.desk, "session.wake_undelivered")) == 1


def test_a_session_that_holds_its_prompts_uses_up_no_attempt(ops: Ops, published: MemoryPublisher) -> None:
    """Not even the first one: after the release the hub asks as often as it asks any other session."""
    _task, session = main_of(ops)
    operation = step_of(ops, session)
    rest(ops, session)
    ops.desk.transition(session, "suspended", "credit_exhausted")
    published.clear()
    ended(ops, operation)
    for _ in range(5):
        later(ops, steps.HELD.total_seconds())
        assert steps.wake_due(context(ops)) == 0
    assert pings(ops, session)[0][2:] == (None, True, None)
    assert (listed(ops, session), asked(published)) == ([operation], 0)
    ops.desk.execute("UPDATE hub.session SET state_reason = NULL WHERE id = %s", session)  # the hold ends
    for wait in (steps.HELD, *steps.WAITS[:2]):
        later(ops, wait.total_seconds())
        assert steps.wake_due(context(ops)) == 1
    assert asked(published) == steps.MAX_ATTEMPTS
    told = [(operation, "ended", 0), (operation, "ended", 1), (operation, "again", 2), (operation, "again", 3)]
    assert wakes(ops) == told


def test_an_end_while_the_device_is_away_uses_up_no_attempt(ops: Ops, published: MemoryPublisher) -> None:
    """The hub ends the operation while the device is offline: the first attempt is the one after its return."""
    _task, session = main_of(ops)
    operation = step_of(ops, session)
    rest(ops, session)
    ops.desk.offline(ops.device)
    published.clear()
    expired(ops, operation)
    assert pings(ops, session) == [("operation.finished", operation, None, True, None)]
    later(ops, steps.SOON.total_seconds(), online=False)
    assert steps.wake_due(context(ops)) == 0
    assert asked(published) == 0
    later(ops, steps.SOON.total_seconds())
    assert steps.wake_due(context(ops)) == 1
    assert pings(ops, session)[0][2:] == (1, True, None)
    assert asked(published) == 1


def test_a_session_on_its_way_to_a_turn_uses_up_no_attempt(ops: Ops) -> None:
    _task, session = main_of(ops)
    operation = step_of(ops, session)
    rest(ops, session)
    ended(ops, operation)
    ops.desk.walk(session, "suspended", "resuming")
    for _ in range(3):
        later(ops, steps.WAITS[0].total_seconds())
        assert steps.wake_due(context(ops)) == 0
    assert pings(ops, session)[0][2:] == (1, True, None)


@pytest.mark.parametrize("end", ["session", "task"])
def test_a_ping_whose_session_or_task_ended_is_no_longer_due(ops: Ops, end: str) -> None:
    """The ping of a session that ended waits for the next one; that of a closed task waits for nobody."""
    task, session = main_of(ops)
    operation = step_of(ops, session)
    rest(ops, session)
    ended(ops, operation)
    if end == "session":
        ops.desk.transition(session, "stopped")
    else:
        closed(ops, task)
    later(ops, steps.WAITS[0].total_seconds())
    assert steps.wake_due(context(ops)) == 0
    assert pings(ops, session)[0][2:] == (1, False, None)
    waits = ops.desk.rows("SELECT next_at IS NOT NULL FROM hub.session_ping WHERE session_id = %s", session)
    assert waits == [(end == "session",)]


def test_the_job_leaves_a_held_audit_lock_to_the_next_pass(ops: Ops) -> None:
    _task, session = main_of(ops)
    operation = step_of(ops, session)
    rest(ops, session)
    ended(ops, operation)
    later(ops, steps.WAITS[0].total_seconds())
    with ops.hub.pool.connection() as connection, connection.transaction():
        connection.execute("SELECT pg_advisory_xact_lock(%s)", (AUDIT_LOCK,))
        assert steps.wake_due(context(ops)) == 0
    assert pings(ops, session)[0][2:] == (1, True, None)
    assert steps.wake_due(context(ops)) == 1


def test_the_searches_of_the_job_can_use_their_indexes(ops: Ops) -> None:
    """The job searches every 30 s without a lock: each search has a partial index that answers it."""
    now = ops.hub.clock()
    params = steps._params(context(ops), now)
    searches = (
        (steps.DUE_SQL, params, "session_ping_due"),
        (steps._missed_sql(), looks(ops), "session_child_active"),
    )
    for sql, values, index in searches:
        with ops.hub.pool.connection() as connection, connection.transaction():
            connection.execute("SET LOCAL enable_seqscan = off")  # the tables of a test are too small for an index
            plan = "\n".join(str(row[0]) for row in connection.execute(f"EXPLAIN {sql}", values).fetchall())
        assert index in plan, plan


# --- a session that ended, moved or lost its device ---


@pytest.mark.parametrize("seen", [True, False])
def test_the_next_main_session_takes_over_what_no_earlier_one_was_told(ops: Ops, seen: bool) -> None:
    """The session is gone when its step ends: the ping waits and goes to the next main session, and on to the one after
    it only while nobody saw it."""
    task, first = main_of(ops)
    done = step_of(ops, first)
    rest(ops, first)
    ops.desk.transition(first, "stopped")
    ended(ops, done)
    assert pings(ops, first) == [("operation.finished", done, 0, False, None)]
    later(ops, 1)
    assert ops.desk.prompt(ops.scene.writer, task).status_code < 300
    second = newest_main(ops, task)
    assert second != first
    assert pings(ops, second) == [("operation.finished", done, None, True, None)]  # it has no device to ask yet
    assert wakes(ops) == [(done, "ended", 0), (done, "carried", 0)]
    ops.desk.execute("UPDATE hub.session SET device_id = %s WHERE id = %s", ops.device.id, second)
    ops.desk.walk(second, "vm_assigning", "prompt_delivering", "working")
    if seen:
        delivered(ops, second, steps.ping_id(steps.OPERATION, UUID(done), UUID(second)))
    ops.desk.transition(second, "stopped")
    later(ops, 1)
    assert ops.desk.prompt(ops.scene.writer, task).status_code < 300
    third = newest_main(ops, task)
    assert third != second
    assert pings(ops, third) == ([] if seen else [("operation.finished", done, None, True, None)])


def test_a_wake_the_hub_gave_up_goes_to_the_next_main_session(ops: Ops) -> None:
    task, first = main_of(ops)
    operation = step_of(ops, first)
    rest(ops, first)
    ended(ops, operation)
    for wait in steps.WAITS:
        later(ops, wait.total_seconds())
        steps.wake_due(context(ops))
    assert pings(ops, first)[0][4] == "undelivered"
    ops.desk.transition(first, "stopped")
    later(ops, 1)
    assert ops.desk.prompt(ops.scene.writer, task).status_code < 300
    assert [row[1:4] for row in pings(ops, newest_main(ops, task))] == [(operation, None, True)]


def test_many_wakes_are_taken_over_with_one_append(ops: Ops, monkeypatch: pytest.MonkeyPatch) -> None:
    """The new session's insert holds the global audit lock: the wakes it takes over cost one append, not one each."""
    task, first = main_of(ops)
    running = [step_of(ops, first) for _ in range(3)]
    rest(ops, first)
    for operation in running:
        ended(ops, operation)
    ops.desk.transition(first, "stopped")
    later(ops, 1)
    appended: list[int] = []

    def append(connection: Any, rows: Any) -> Any:
        appended.append(len(rows))
        return append_audits(connection, rows)

    monkeypatch.setattr(steps, "append_audits", append)
    assert ops.desk.prompt(ops.scene.writer, task).status_code < 300
    second = newest_main(ops, task)
    assert appended == [3]
    assert sorted(row[1] for row in pings(ops, second)) == sorted(running)
    carried = [(step, attempt) for step, cause, attempt in wakes(ops) if cause == "carried"]
    assert sorted(carried) == sorted((operation, 0) for operation in running)


def test_a_task_whose_device_is_gone_goes_on_elsewhere_and_learns_the_loss(ops: Ops) -> None:
    """The resting session waited for a step on a device that failed: the step ends `failed`/`device_failed`, and the
    task continues on another device with its last instruction and the ping of the lost step."""
    task, first = main_of(ops)
    operation = step_of(ops, first)
    rest(ops, first)
    ops.desk.offline(ops.device)
    ops.desk.execute("UPDATE hub.device SET offline_since = %s WHERE id = %s", ops.hub.clock(), ops.device.id)
    later(ops, context(ops).config.device_failover_seconds + 1, online=False)
    ops.desk.online(ops.scene.other_device)
    assert failover.sweep(context(ops)) == 1
    assert ops.operation(operation)[:2] == ("failed", "device_failed")
    second = newest_main(ops, task)
    assert second != first
    assert [row[1:4] for row in pings(ops, second)] == [(operation, None, True)]
    with ops.hub.pool.connection() as connection:
        assert len(prompts.routing(connection, [task])[second].pending) == 1
    assert ops.desk.task(task)["state"] != "idle"
    assert failover.sweep(context(ops)) == 0


# --- the safety net for subagents ---


def test_a_missed_end_of_a_subagent_is_told_once_and_logged(ops: Ops, caplog: pytest.LogCaptureFixture) -> None:
    """The runner tells the parent at once; when it did not, the job finds the end, logs it as a defect of that path
    and writes the ping."""
    _task, session = main_of(ops)
    child = child_of(ops, session)
    rest(ops, session)
    later(ops, 60)
    ops.desk.transition(child, "idle")
    later(ops, steps.MISSED_AFTER.total_seconds() - 1)
    assert steps.wake_due(context(ops)) == 0
    assert pings(ops, session) == []
    later(ops, 1)
    with caplog.at_level(logging.WARNING, logger="agent_hub.notifications"):
        steps.wake_due(context(ops))
        steps.wake_due(context(ops))
    assert [row[:3] for row in pings(ops, session)] == [("subagent.finished", child, 1)]
    assert wakes(ops) == [(child, "missed", 1)]
    assert sum(steps.MISSED_METRIC in found.getMessage() for found in caplog.records) == 1


@pytest.mark.parametrize("case", ["told", "works", "typed", "at_work"])
def test_what_is_no_missed_end_of_a_subagent(ops: Ops, case: str) -> None:
    """The parent worked after the end, the subagent works on, a person typed its turn, or the parent still worked
    when the turn ended: nothing was missed."""
    _task, session = main_of(ops)
    child = child_of(ops, session, prompts.TYPED_TURN if case == "typed" else None)
    if case == "at_work":
        ops.desk.transition(child, "idle")
    rest(ops, session)
    later(ops, 60)
    if case in ("told", "typed"):
        ops.desk.transition(child, "idle")
    if case == "told":
        later(ops, 1)
        ops.desk.walk(session, "working")
        later(ops, 1)
        ops.desk.walk(session, "idle")
    later(ops, steps.MISSED_AFTER.total_seconds() + 60)
    steps.wake_due(context(ops))
    assert pings(ops, session) == []


@pytest.mark.parametrize("case", ["rested before", "worked then", "worked since"])
def test_a_rest_the_device_reports_late_decides_over_an_end_read_before(ops: Ops, case: str) -> None:
    """The device of the parent is away when the subagent ends on another one, so the hub still holds the parent for
    working and the pass leaves the subagent out. Hours later the report arrives, and the clock of the parent's device
    says whether it rested before the end."""
    _task, session = main_of(ops)
    child = child_of(ops, session)
    ops.desk.execute("UPDATE hub.session SET device_id = %s WHERE id = %s", ops.scene.other_device.id, child)
    later(ops, 60)
    before = ops.hub.clock()
    later(ops, 60)
    ops.desk.transition(child, "idle", device=ops.scene.other_device)
    later(ops, 60)
    after = ops.hub.clock()
    later(ops, steps.MISSED_AFTER.total_seconds())
    assert steps.wake_due(context(ops)) == 0
    later(ops, 2 * steps.MISSED_WINDOW.total_seconds())
    assert steps.wake_due(context(ops)) == 0  # the cursor is hours past the end of the subagent
    ops.desk.transition(session, "idle", at=after if case == "worked then" else before)
    if case == "worked since":
        ops.desk.transition(session, "working", at=after)
        ops.desk.transition(session, "idle", at=after + timedelta(seconds=30))
    assert steps.wake_due(context(ops)) == 0  # its own runner may still tell it
    later(ops, steps.MISSED_AFTER.total_seconds())
    missed = case == "rested before"
    assert steps.wake_due(context(ops)) == int(missed)
    assert steps.wake_due(context(ops)) == 0
    assert [row[:3] for row in pings(ops, session)] == ([("subagent.finished", child, 1)] if missed else [])


@pytest.mark.parametrize("who", ["subagent", "parent", "both"])
@pytest.mark.parametrize("after", [60, 210], ids=["before-the-pass", "after-the-pass"])
def test_a_late_rest_tells_the_end_of_a_subagent_suspended_since(ops: Ops, who: str, after: int) -> None:
    """The late report of the parent's rest brings back a subagent that ended hours ago. A session suspended a moment
    later has a newer transition than the pass looks at, and the end is told all the same: once, whichever pass reads
    it, also when every pass runs twice, as with two hub processes. All the job knows is in the database, so a hub that
    starts again in between goes on alike."""
    _task, session = main_of(ops)
    child = child_of(ops, session)
    ops.desk.execute("UPDATE hub.session SET device_id = %s WHERE id = %s", ops.scene.other_device.id, child)
    later(ops, 60)
    before = ops.hub.clock()
    later(ops, 60)
    ops.desk.transition(child, "idle", device=ops.scene.other_device)
    later(ops, 3 * steps.MISSED_WINDOW.total_seconds())
    assert steps.wake_due(context(ops)) == 0  # the cursor is hours past the end of the subagent
    ops.desk.transition(session, "idle", at=before)
    for passed in range(30, 601, 30):  # every pass of the job for ten minutes
        later(ops, 30)
        if passed == after:
            if who != "parent":
                ops.desk.transition(child, "suspended", device=ops.scene.other_device)
            if who != "subagent":
                ops.desk.transition(session, "suspended")
        steps.wake_due(context(ops))
        steps.wake_due(context(ops))
    assert [row[:2] for row in pings(ops, session)] == [("subagent.finished", child)]
    assert [(step, cause) for step, cause, _attempt in wakes(ops)].count((child, "missed")) == 1


def looks(ops: Ops) -> dict[str, Any]:
    """The parameters of the safety net for a pass now."""
    with ops.hub.pool.connection() as connection:
        return steps._missed_params(connection, ops.hub.clock())


def test_the_safety_net_reads_a_subagent_once(ops: Ops) -> None:
    """A pass looks only at the transitions since the last complete one, which the database keeps; the first one ever
    looks back an hour. Of two processes the one behind never takes it back."""
    first = looks(ops)
    assert first["looked"] == ops.hub.clock() - steps.MISSED_WINDOW
    assert steps.wake_due(context(ops)) == 0
    later(ops, 30)
    assert looks(ops)["looked"] == first["to"]
    ops.desk.execute(steps.LOOK_SQL, first["to"] - timedelta(seconds=1))
    assert looks(ops)["looked"] == first["to"]


def test_an_end_from_before_an_outage_of_hours_is_told(ops: Ops) -> None:
    """The job stood still for longer than it looks back at first: it goes on from where it looked last."""
    task, session = main_of(ops)
    child = child_of(ops, session)
    rest(ops, session)
    later(ops, 60)
    assert steps.wake_due(context(ops)) == 0
    later(ops, 60)
    ops.desk.transition(child, "idle")
    end = ops.hub.clock()
    later(ops, 5 * steps.MISSED_WINDOW.total_seconds())
    assert steps.wake_due(context(ops)) == 1
    assert wakes(ops) == [(child, "missed", 1)]
    assert (record(ops, task), since(ops, task)) == (("blocked", "wake_pending"), end)
    assert steps.wake_due(context(ops)) == 0


@pytest.mark.parametrize("first", ["parent", "subagent"])
def test_a_batch_keeps_the_order_of_the_device(ops: Ops, first: str) -> None:
    """The parent's rest and the end of its subagent reach the hub at once: by the clock of the device the parent
    rested first, so nobody told it, or it still worked and saw the end with its next tool call."""
    _task, session = main_of(ops)
    child = child_of(ops, session)
    later(ops, 600)
    received = ops.hub.clock()
    earlier, afterwards = received - timedelta(seconds=300), received - timedelta(seconds=200)
    ops.desk.transition(session, "idle", at=earlier if first == "parent" else afterwards)
    ops.desk.transition(child, "idle", at=afterwards if first == "parent" else earlier)
    later(ops, steps.MISSED_AFTER.total_seconds())
    steps.wake_due(context(ops))
    assert [row[1] for row in pings(ops, session)] == ([child] if first == "parent" else [])


def stop_of(ops: Ops, session: str) -> str:
    """A `subagent.stop` of the session that executes; which subagent it names the hub cannot read."""
    operation = step_of(ops, session)
    ops.desk.execute("UPDATE hub.operation SET type = 'subagent.stop' WHERE id = %s", operation)
    return operation


@pytest.mark.parametrize("case", ["stopped", "failed", "two at once", "routed", "refused there"])
def test_a_stop_counts_only_for_the_subagent_it_ended(ops: Ops, case: str) -> None:
    """The end of a subagent the parent stopped itself wakes nobody. A stop that failed stopped nobody, and where
    several ended during one stop the hub does not know which: it tells them."""
    _task, session = main_of(ops)
    children = [child_of(ops, session), child_of(ops, session)]
    operation = stop_of(ops, session)
    rest(ops, session)
    if case in ("routed", "refused there"):
        ops.desk.execute(
            "INSERT INTO hub.child_prompt (operation_id, session_id, routed_at, accepted_at, refusal)"
            " VALUES (%s, %s, %s, %s, %s)",
            operation,
            children[0],
            ops.hub.clock(),
            ops.hub.clock() if case == "routed" else None,
            None if case == "routed" else "not_found",
        )
    later(ops, 1)
    ops.desk.transition(children[0], "stopped")
    if case == "two at once":
        ops.desk.transition(children[1], "stopped")
    later(ops, 1)
    ops.finish(operation, "failed" if case in ("failed", "refused there") else "succeeded")
    later(ops, steps.MISSED_AFTER.total_seconds())
    steps.wake_due(context(ops))
    expected = {"stopped": [], "routed": [], "two at once": children}.get(case, children[:1])
    assert sorted(row[1] for row in pings(ops, session)) == sorted(expected)


def test_the_stop_of_one_subagent_hides_no_end_of_another(ops: Ops) -> None:
    _task, session = main_of(ops)
    stopped, other = child_of(ops, session), child_of(ops, session)
    operation = stop_of(ops, session)
    rest(ops, session)
    later(ops, 1)
    ops.desk.transition(stopped, "stopped")
    later(ops, 1)
    ops.finish(operation)
    later(ops, 60)
    ops.desk.transition(other, "stopped")
    later(ops, steps.MISSED_AFTER.total_seconds())
    assert steps.wake_due(context(ops)) == 1
    assert wakes(ops) == [(other, "missed", 1)]


def test_a_pass_that_found_the_audit_lock_held_looks_again(ops: Ops) -> None:
    _task, session = main_of(ops)
    child = child_of(ops, session)
    rest(ops, session)
    later(ops, 60)
    ops.desk.transition(child, "idle")
    later(ops, steps.MISSED_AFTER.total_seconds())
    with ops.hub.pool.connection() as connection, connection.transaction():
        connection.execute("SELECT pg_advisory_xact_lock(%s)", (AUDIT_LOCK,))
        assert steps.wake_due(context(ops)) == 0
    assert pings(ops, session) == []
    assert steps.wake_due(context(ops)) == 1
    assert [row[1] for row in pings(ops, session)] == [child]


def test_a_full_batch_leaves_the_rest_to_the_next_pass(ops: Ops, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(steps, "BATCH", 1)
    _task, session = main_of(ops)
    children = [child_of(ops, session), child_of(ops, session)]
    rest(ops, session)
    later(ops, 60)
    for child in children:
        ops.desk.transition(child, "idle")
    later(ops, steps.MISSED_AFTER.total_seconds())
    assert [steps.wake_due(context(ops)) for _ in range(3)] == [1, 1, 0]
    assert sorted(row[1] for row in pings(ops, session)) == sorted(children)


# --- the three tasks of 2026-12-31 ---


def test_task_01a2c6b7_is_not_disturbed_while_its_run_executes_and_woken_by_its_end(ops: Ops) -> None:
    """The main session ended its turn 55 s after it started a test run, which ran 42 minutes. In between it was asked
    why it stood still: its step really ran, so no wake was due. The end of the run woke it. The step here waits for
    checks, so the task waits with it since its request (KONZEPT E-106), and that wait is woken like work."""
    task, session = main_of(ops)
    run = step_of(ops, session)
    later(ops, 55)
    ops.desk.transition(session, "idle")
    for _ in range(4):
        later(ops, 600)
        assert (steps.wake_due(context(ops)), jobs.expire(context(ops))) == (0, 0)
    assert waits(ops, task) == ("pending", "checks", requested(ops, run))
    assert pings(ops, session) == []
    ended(ops, run)
    assert [row[1:3] for row in pings(ops, session)] == [(run, 1)]
    assert wakes(ops) == [(run, "ended", 1)]
    assert record(ops, task) == ("blocked", "wake_pending")


def stalls(ops: Ops, session: str) -> None:
    """The main session is ended `failed`/`stalled` by the hub, as its watchdog ends it."""
    task = UUID(ops.scene.sessions[session][0])
    follow = ops.desk.prompt(ops.scene.writer, str(task))
    assert follow.status_code < 300, follow.text
    later(ops, watchdog.PROMPT_SECONDS + 1)
    assert watchdog.run(context(ops)) == 1
    [(state, reason)] = ops.desk.rows("SELECT state, state_reason FROM hub.session WHERE id = %s", session)
    assert (state, reason) == ("failed", "stalled")


@pytest.mark.parametrize("chain", [1, 3])
def test_tasks_01a2c75a_and_01a2c659_learn_the_end_of_a_step_of_a_stalled_session(ops: Ops, chain: int) -> None:
    """Both main sessions rested for a step (a test run; a subagent's run) when the hub ended them `stalled`. The run
    failed for want of a work VM while a row of attempts stalled one after the other. The runner tells an end only to
    the session that asked for the step, and that one was over, so the session that worked at last knew nothing of it.
    The hub keeps the end for the task: the session that works next holds it, however many attempts lie between."""
    task, first = main_of(ops)
    run = step_of(ops, first)
    rest(ops, first)
    stalls(ops, first)
    current = newest_main(ops, task)
    assert current != first
    ended(ops, run)
    for _ in range(chain - 1):
        ops.desk.execute(
            "UPDATE hub.session SET device_id = %s, state = 'stopping' WHERE id = %s", ops.device.id, current
        )
        ops.desk.transition(current, "stopped")
        later(ops, 200)
        assert ops.desk.prompt(ops.scene.writer, task).status_code < 300
        assert newest_main(ops, task) != current
        current = newest_main(ops, task)
    assert [row[:3] for row in pings(ops, current)] == [("operation.finished", run, None)]
    causes = [cause for _step, cause, _attempt in wakes(ops)]
    assert causes == ["ended"] + ["carried"] * (chain - 1)


# --- the bounds of a step that still runs ---


def test_the_limits_stay_apart() -> None:
    """The bound of an executing operation lies above the longest one the platform lets run: a wait for GitHub's quota
    beside its attempts, for a test run each of them with its wait in the queue and the lifetime of its VM."""
    quota = timedelta(seconds=pipeline.QUOTA_HOLD_S)
    pauses = timedelta(seconds=sum(pipeline.RETRY_DELAYS))
    assert quota + pauses + timedelta(hours=1) < jobs.EXECUTING_LIMIT
    attempts = len(pipeline.RETRY_DELAYS) + 1
    queue = decisions.FORMER_DEFAULTS[None, "queue.workvm_s"]
    assert isinstance(queue, int)
    one = timedelta(seconds=queue + run_lifetime.LIMIT_SECONDS)
    assert quota + pauses + attempts * one < jobs.TEST_LIMIT
    assert jobs.EXECUTING_LIMIT < jobs.TEST_LIMIT < jobs.LONG_LIMIT


def test_a_test_run_that_still_has_attempts_is_not_ended(ops: Ops) -> None:
    _task, session = main_of(ops)
    operation = step_of(ops, session)
    ops.desk.execute("UPDATE hub.operation SET type = 'test.run' WHERE id = %s", operation)
    later(ops, jobs.EXECUTING_LIMIT.total_seconds() + 1)
    assert jobs.expire(context(ops)) == 0
    assert ops.state(operation) == "executing"
    later(ops, (jobs.TEST_LIMIT - jobs.EXECUTING_LIMIT).total_seconds())
    assert jobs.expire(context(ops)) == 1


# --- a late real result ---


@pytest.mark.parametrize("state", ["idle", "working"])
@pytest.mark.parametrize("read", [True, False])
def test_a_late_real_result_replaces_the_expiry_and_wakes_once(ops: Ops, state: str, read: bool) -> None:
    """The hub ended the operation for want of a report, and its runner reports the real end after all: the hub takes
    it. A session that was told the expiry already is told once more; one whose wake is still open reads the real
    result with that wake."""
    _task, session = main_of(ops)
    operation = step_of(ops, session)
    if state == "idle":
        rest(ops, session)
    expired(ops, operation)
    if read:
        delivered(ops, session, steps.ping_id(steps.OPERATION, UUID(operation)))
        assert listed(ops, session) == []
    status, result = real_end(ops, operation, "succeeded")
    assert status == "ok"
    assert ops.operation(operation)[:2] == ("succeeded", None)
    assert listed(ops, session) == [operation]
    told = [(operation, "ended", 1)] * (2 if read else 1)
    assert wakes(ops) == told
    # the runner repeats its report: nothing more
    assert ops.step(operation, "succeeded", result_event_id=result)[0][1] == "ok"
    assert wakes(ops) == told
    assert jobs.expire(context(ops)) == 0


def test_a_late_failure_carries_its_own_reason(ops: Ops) -> None:
    _task, session = main_of(ops)
    operation = step_of(ops, session)
    rest(ops, session)
    expired(ops, operation)
    assert real_end(ops, operation, "failed")[0] == "ok"
    assert ops.operation(operation)[:2] == ("failed", "upstream_error")


def test_a_late_real_result_reaches_the_next_main_session(ops: Ops) -> None:
    """The session that asked for the step is over: its successor was told the expiry and learns the real result."""
    task, first = main_of(ops)
    operation = step_of(ops, first)
    rest(ops, first)
    expired(ops, operation)
    second = succeeded_by(ops, task, first)
    assert [row[1:4] for row in pings(ops, second)] == [(operation, None, True)]
    delivered(ops, second, steps.ping_id(steps.OPERATION, UUID(operation), UUID(second)))
    assert real_end(ops, operation, "succeeded")[0] == "ok"
    assert [row[1:4] for row in pings(ops, second)] == [(operation, None, False), (operation, None, True)]
    assert [cause for _step, cause, _attempt in wakes(ops)] == ["ended", "carried", "ended"]


@pytest.mark.parametrize("case", ["the device gave it up", "a booking the hub voided"])
def test_an_expiry_that_stands_takes_no_late_result(ops: Ops, case: str) -> None:
    _task, session = main_of(ops)
    operation = step_of(ops, session)
    if case == "the device gave it up":
        ops.finish(operation, "expired")
    else:
        ops.desk.execute("UPDATE hub.operation SET type = 'mac.request' WHERE id = %s", operation)
        expired(ops, operation, jobs.LONG_LIMIT)
    before = pings(ops, session)
    assert real_end(ops, operation, "succeeded")[0] != "ok"
    assert ops.state(operation) == "expired"
    assert pings(ops, session) == before


# --- an end while the session works ---


def kept(ops: Ops) -> tuple[str, str, str]:
    """`(task, session, operation)`: a long operation ended while its session worked, so the runner tells the end."""
    task, session = main_of(ops)
    operation = step_of(ops, session)
    later(ops, 60)
    ended(ops, operation)
    assert pings(ops, session) == [("operation.finished", operation, 0, True, None)]
    assert (wakes(ops), listed(ops, session)) == ([], [])
    assert record(ops, task)[0] == "working"
    return task, session, operation


def test_only_an_end_the_runner_pings_is_kept() -> None:
    """An operation that ended within the wait of its tool call was answered there: no ping of it exists."""
    assert steps.OWN_PING_AFTER.total_seconds() >= pipeline.MCP_WAIT_S


def test_an_end_the_working_session_saw_wakes_nobody_later(ops: Ops) -> None:
    task, session, operation = kept(ops)
    delivered(ops, session, steps.ping_id(steps.OPERATION, UUID(operation)))
    assert pings(ops, session) == [("operation.finished", operation, 0, False, None)]
    rest(ops, session)
    assert record(ops, task) == ("done", "idle")
    later(ops, 7200)
    assert steps.wake_due(context(ops)) == 0
    assert wakes(ops) == []


def test_an_end_the_working_session_never_saw_wakes_it_when_it_rests(ops: Ops) -> None:
    """The runner lost its own ping: the hub kept the end, shows the wait and wakes the session once."""
    task, session, operation = kept(ops)
    later(ops, steps.WAITS[0].total_seconds())
    assert steps.wake_due(context(ops)) == 0  # it still works: no attempt counts
    rest(ops, session)
    assert record(ops, task) == ("blocked", "wake_pending")
    later(ops, steps.SOON.total_seconds())
    assert steps.wake_due(context(ops)) == 1
    assert wakes(ops) == [(operation, "ended", 1)]
    assert listed(ops, session) == [operation]


def test_no_attempt_counts_while_the_continuation_of_a_refused_turn_is_ahead(ops: Ops) -> None:
    """ADR-4686: the device holds the wake back until the refused turn went on, so asking it would use the attempts
    up."""
    _task, session, operation = kept(ops)
    rest(ops, session)
    due = ops.hub.clock() + timedelta(minutes=30)
    ops.desk.execute("UPDATE hub.session SET retry_wait_until = %s WHERE id = %s", due, session)
    for _look in range(2):
        later(ops, steps.HELD.total_seconds())
        assert steps.wake_due(context(ops)) == 0
    assert pings(ops, session) == [("operation.finished", operation, 0, True, None)]
    later(ops, steps.HELD.total_seconds() + 1)
    assert steps.wake_due(context(ops)) == 1
    assert wakes(ops) == [(operation, "ended", 1)]


def test_an_end_the_lost_session_never_saw_goes_to_the_next_one(ops: Ops) -> None:
    task, first, operation = kept(ops)
    second = succeeded_by(ops, task, first)
    assert pings(ops, second) == [("operation.finished", operation, None, True, None)]
    assert wakes(ops) == [(operation, "carried", 0)]


def test_a_kept_end_is_given_up_without_an_attempt_when_the_device_stays_away(ops: Ops) -> None:
    """The device goes away before the hub asked once: the hub gives up with 0 attempts, and its audit row says so."""
    task, session, operation = kept(ops)
    rest(ops, session)
    ops.desk.offline(ops.device)
    later(ops, steps.OFFLINE_LIMIT.total_seconds() + 1, online=False)
    assert steps.wake_due(context(ops)) == 0
    assert pings(ops, session) == [("operation.finished", operation, None, False, "device_offline")]
    [gave_up] = audit_rows(ops.desk, "session.wake_undelivered")
    assert gave_up[3] == {"step": "operation", "step_id": operation, "reason": "device_offline", "attempts": 0}
    assert record(ops, task) == ("blocked", "wake_undelivered")
    later(ops, 60)
    assert listed(ops, session) == [operation]  # no device was asked for it, so the one that comes back gets it


@pytest.mark.parametrize("seen", [True, False])
def test_a_session_that_failed_in_its_rest_left_an_untold_end_open(ops: Ops, seen: bool) -> None:
    """A main session that fails while it rests only rests, unless an ended step nobody told it is open: then the task
    needs its next session, which the hub starts with the failure and which takes the end over."""
    task, session, operation = kept(ops)
    if seen:
        delivered(ops, session, steps.ping_id(steps.OPERATION, UUID(operation)))
    rest(ops, session)
    with ops.hub.pool.connection() as connection:
        assert recovery.open_below(connection, UUID(session)) is not seen
    ops.desk.transition(session, "suspended", "device_restart")
    ops.desk.transition(session, "failed", "agent_exited")
    following = newest_main(ops, task)
    assert (following == session) is seen
    if seen:
        with ops.hub.pool.connection() as connection:
            assert recovery.rests(connection, UUID(task), UUID(session))
    else:
        assert pings(ops, following) == [("operation.finished", operation, None, True, None)]
        assert wakes(ops) == [(operation, "carried", 0)]


# --- the wait is shown as a wait (KONZEPT E-106) ---


def since(ops: Ops, task: str) -> Any:
    return ops.desk.rows("SELECT since FROM hub.task_attention WHERE task_id = %s", task)[0][0]


def test_the_wait_for_the_wake_has_its_cause_and_beginning_and_notifies_nobody(
    ops: Ops, occasions: list[dict[str, Any]]
) -> None:
    """From the end of the step to the next turn the task shows neither work nor a result: it waits for its agent,
    since the step ended, and unknown while the agent's device is away. Only giving up tells a person."""
    task, session = main_of(ops)
    operation = step_of(ops, session)
    rest(ops, session)
    # until the step ends the task waits for it, since its request
    assert (record(ops, task), since(ops, task)) == (("pending", "checks"), requested(ops, operation))
    ended(ops, operation)
    [(began,)] = ops.desk.rows("SELECT created_at FROM hub.session_ping WHERE session_id = %s", session)
    assert (record(ops, task), since(ops, task)) == (("blocked", "wake_pending"), began)
    device = UUID(ops.device.id)
    later(ops, 30, online=False)
    ops.desk.offline(ops.device)
    ops.desk.execute("UPDATE hub.device SET offline_since = %s WHERE id = %s", ops.hub.clock(), ops.device.id)
    assert follow_device(context(ops), device) == 1
    assert (record(ops, task), since(ops, task)) == (("blocked", "wake_unknown"), began)
    later(ops, 30)
    ops.desk.execute("UPDATE hub.device SET offline_since = NULL WHERE id = %s", ops.device.id)
    assert follow_device(context(ops), device) == 1
    assert (record(ops, task), since(ops, task)) == (("blocked", "wake_pending"), began)
    assert occasions == []
    for wait in steps.WAITS:
        later(ops, wait.total_seconds())
        steps.wake_due(context(ops))
    assert record(ops, task) == ("blocked", "wake_undelivered")
    assert [found["reason"] for found in occasions] == ["wake_undelivered"]
    assert follow_device(context(ops), device) == 0  # nothing is due any more


def test_the_wait_began_with_the_end_of_the_step_however_late_its_ping_is(ops: Ops) -> None:
    """The safety net writes the ping minutes after the end, and the next main session takes it over later still: both
    keep the time of the end, and the task shows it."""
    task, first = main_of(ops)
    child = child_of(ops, first)
    rest(ops, first)
    later(ops, 60)
    ops.desk.transition(child, "idle")
    end = ops.hub.clock()
    later(ops, steps.MISSED_AFTER.total_seconds() + 60)
    assert steps.wake_due(context(ops)) == 1
    assert (record(ops, task), since(ops, task)) == (("blocked", "wake_pending"), end)
    later(ops, 60)
    second = succeeded_by(ops, task, first)
    kept_since = ops.desk.rows("SELECT step_ended_at FROM hub.session_ping WHERE session_id = %s", second)
    assert kept_since == [(end,)]


def test_a_delivered_wake_ends_the_wait(ops: Ops) -> None:
    task, session = main_of(ops)
    operation = step_of(ops, session)
    rest(ops, session)
    ended(ops, operation)
    later(ops, 1)
    ops.desk.transition(session, "working")
    assert record(ops, task)[0] == "working"
    delivered(ops, session, steps.ping_id(steps.OPERATION, UUID(operation)))
    rest(ops, session)
    assert record(ops, task) == ("done", "idle")


# --- one faulty ping stops no other ---


def faulty(patch: pytest.MonkeyPatch, session: str, fault: str) -> None:
    """Every audit row about a wake of the session fails: the chain refuses it, or the database a statement."""

    def append(connection: Any, row: AuditRow) -> object:
        if row.session_id == UUID(session):
            if fault == "statement":
                connection.execute("SELECT 1 / 0")
            row = replace(row, detail={**row.detail, "attempts": -1})
        return append_audit(connection, row)

    patch.setattr(steps, "append_audit", append)


@pytest.mark.parametrize("fault", ["audit row", "statement"])
def test_a_faulty_ping_stops_no_other_and_is_given_up_within_its_bound(
    ops: Ops,
    published: MemoryPublisher,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    fault: str,
) -> None:
    """The ping looked at first fails in every pass: that of the other task gets all its attempts, the faulty one is
    logged by its ID, tried again no more often than any other, and ends with its reason stored and shown."""
    (ill_task, ill), (well_task, well) = two_mains(ops)
    broken, sound = step_of(ops, ill), step_of(ops, well)
    rest(ops, ill)
    rest(ops, well)
    ended(ops, broken)
    later(ops, 1)
    ended(ops, sound)
    published.clear()
    faulty(monkeypatch, ill, fault)
    with caplog.at_level(logging.ERROR, logger="agent_hub.notifications"):
        for attempt, wait in ((2, steps.WAITS[0]), (3, steps.WAITS[1])):
            later(ops, wait.total_seconds())
            assert steps.wake_due(context(ops)) == 1
            assert pings(ops, ill) == [("operation.finished", broken, attempt, True, None)]
            assert pings(ops, well) == [("operation.finished", sound, attempt, True, None)]
        assert asked(published) == 2
        later(ops, steps.WAITS[2].total_seconds())
        assert steps.wake_due(context(ops)) == 0
    assert [pings(ops, session)[0][2:] for session in (ill, well)] == [(3, False, "undelivered")] * 2
    assert record(ops, ill_task) == record(ops, well_task) == ("blocked", "wake_undelivered")
    told = [(sound, "ended", 1), (sound, "again", 2), (sound, "again", 3)]
    assert wakes(ops) == [(broken, "ended", 1), *told]
    assert [row[3]["step_id"] for row in audit_rows(ops.desk, "session.wake_undelivered")] == [sound]
    failures = [found.getMessage() for found in caplog.records if "step_wake_failed" in found.getMessage()]
    assert len(failures) == steps.MAX_ATTEMPTS
    assert all(str(steps.ping_id(steps.OPERATION, UUID(broken))) in found for found in failures)
    later(ops, 7200)
    assert steps.wake_due(context(ops)) == 0


def test_a_missed_end_whose_ping_fails_is_kept_and_stops_no_other(ops: Ops, monkeypatch: pytest.MonkeyPatch) -> None:
    """The safety net reads a subagent once: the ping it could not tell is kept, and the job asks for it later."""
    (_ill_task, ill), (_well_task, well) = two_mains(ops)
    broken, sound = child_of(ops, ill), child_of(ops, well)
    rest(ops, ill)
    rest(ops, well)
    later(ops, 60)
    ops.desk.transition(broken, "idle")
    later(ops, 1)
    ops.desk.transition(sound, "idle")
    later(ops, steps.MISSED_AFTER.total_seconds())
    with monkeypatch.context() as patch:
        faulty(patch, ill, "statement")
        assert steps.wake_due(context(ops)) == 1
    assert pings(ops, ill) == [("subagent.finished", broken, 1, True, None)]
    assert pings(ops, well) == [("subagent.finished", sound, 1, True, None)]
    assert wakes(ops) == [(sound, "missed", 1)]
    later(ops, steps.WAITS[0].total_seconds())
    assert steps.wake_due(context(ops)) == 2
    assert sorted(wakes(ops)) == sorted([(sound, "missed", 1), (sound, "again", 2), (broken, "again", 2)])


# --- what proves a wake: a runner that does not acknowledge an accepted one, and turns of other prompts ---


def turned(ops: Ops, session: str, reason: str | None = prompts.PLATFORM_TURN, read: str | None = None) -> None:
    """The session has a turn a prompt with the reason began, and rests; `read`: the operation it read in the turn. The
    runner reports that the end of the turn was checked, as for every turn: a task whose turn nobody checked is no
    finished one 15 minutes later (`blocked/end_unchecked`, ADR-4681 section 7), whatever became of its wake."""
    later(ops, 1)
    ops.desk.transition(session, "working", reason)
    if read is not None:
        later(ops, 1)
        reads(ops, session, read)
    rest(ops, session)
    assert checked(ops, session) == "ok"


def reads(ops: Ops, session: str, ref: str, kind: str = steps.OPERATION) -> None:
    """The device reports that the session read the result of a step, as every runner does."""
    seq = ops.outbox.position() + 1
    target = {"target_kind": "operation" if kind == steps.OPERATION else "session", "target_id": ref}
    item = ops.outbox.audit(seq, steps.READS[kind], {"result_count": 1}, session_id=session, **target)
    assert ops.outbox.statuses(item) == [(seq, "ok", None)]


@pytest.mark.parametrize("acknowledged", [False, True], ids=["read twice", "acknowledged between"])
def test_the_reads_of_one_push_each_prove_their_own_wake(ops: Ops, acknowledged: bool) -> None:
    """Behind the audit lock, which the first item takes, the open pings of all reads of a push are looked up together:
    each read ends the ping of its own session and step, no other one, and a ping that ended within the push is not
    ended again."""
    mains = two_mains(ops)
    steps_of = [step_of(ops, session) for _task, session in mains]
    unread = step_of(ops, mains[0][1])
    for (_task, session), operation in zip(mains, steps_of, strict=True):
        rest(ops, session)
        ended(ops, operation)
    ended(ops, unread)
    for _task, session in mains:
        later(ops, 1)
        ops.desk.transition(session, "working", prompts.PLATFORM_TURN)
        rest(ops, session)
    seq = itertools.count(ops.outbox.position() + 1)

    def read(session: str, ref: str) -> Any:
        target = {"target_kind": "operation", "target_id": ref}
        return ops.outbox.audit(
            next(seq), steps.READS[steps.OPERATION], {"result_count": 1}, session_id=session, **target
        )

    (first, second), (one, other) = [session for _task, session in mains], steps_of
    alert = {"alert": "vm_budget_exceeded", "value": 1}
    items = [ops.outbox.audit(next(seq), "runner.alert", alert, target_kind="device"), read(first, one)]
    if acknowledged:
        ping = {"ping_id": str(steps.ping_id(steps.OPERATION, UUID(other))), "kind": steps.OPERATION, "via": "hook"}
        items.append(ops.outbox.audit(next(seq), "ping.delivered", ping, session_id=second))
    items += [read(first, one), read(second, other)]
    assert [status for _seq, status, _error in ops.outbox.statuses(*items)] == ["ok"] * len(items)
    told = dict(ops.desk.rows("SELECT ref, delivered_at IS NOT NULL FROM hub.session_ping"))
    assert told == {one: True, other: True, unread: False}


def silent(ops: Ops) -> list[int]:
    """The job runs until it gives up what nobody acknowledged; what each pass answered."""
    answers = []
    for wait in steps.WAITS:
        later(ops, wait.total_seconds())
        answers.append(steps.wake_due(context(ops)))
    return answers


def second_ping(ops: Ops, session: str, operation: str) -> UUID:
    """The ID of the ping that asks once more for the end of the operation."""
    [(end,)] = ops.desk.rows(
        "SELECT DISTINCT step_ended_at FROM hub.session_ping WHERE session_id = %s AND ref = %s", session, operation
    )
    return steps.ping_id(steps.OPERATION, UUID(operation), steps.AGAIN, UUID(session), end.timestamp())


@pytest.mark.parametrize("polled", [False, True], ids=["read once", "polled before"])
@pytest.mark.parametrize("away", [False, True], ids=["online", "offline"])
def test_a_wake_an_older_runner_took_without_a_word_is_never_shown_as_undelivered(
    ops: Ops, away: bool, polled: bool
) -> None:
    """An older runner hands the wake over, its guest does not hold the ping and nothing is acknowledged. The read of
    the operation in that turn proves that the session was told, also when the session polled the operation shortly
    before, so that the read log only counts the read: the hub ends the wait at once, and neither a second report of
    the end nor a later pass - of whatever process - asks again."""
    task, session = main_of(ops)
    operation = step_of(ops, session)
    if polled:
        reads(ops, session, operation)
    rest(ops, session)
    ended(ops, operation)
    turned(ops, session, read=operation)
    if away:
        ops.desk.offline(ops.device)
        later(ops, steps.OFFLINE_LIMIT.total_seconds() + 1, online=False)
        assert steps.wake_due(context(ops)) == 0
    else:
        assert silent(ops) == [0, 0, 0]
    assert pings(ops, session) == [("operation.finished", operation, 1, False, None)]
    assert audit_rows(ops.desk, "session.wake_undelivered") == []
    assert record(ops, task) == ("done", "idle")
    later(ops, 1)
    assert listed(ops, session) == []
    with ops.hub.pool.connection() as connection, connection.transaction():
        assert not steps.operation_ended(connection, UUID(operation), ops.hub.clock(), Effects(), told=True)
    later(ops, 7200)
    assert steps.wake_due(context(ops)) == 0
    assert len(pings(ops, session)) == 1


@pytest.mark.parametrize("first_in_push", ["the turn", "the read"])
def test_a_turn_and_a_read_in_one_push_count_in_their_order(ops: Ops, first_in_push: str) -> None:
    """The device reports both at once, so the hub receives them at the same time: the read of the turn proves the
    wake, one of before the turn does not, and the hub asks once more."""
    _task, session = main_of(ops)
    operation = step_of(ops, session)
    rest(ops, session)
    ended(ops, operation)
    later(ops, 60)
    box = ops.outbox
    first = box.position() + 1
    target = {"target_kind": "operation", "target_id": operation}
    turn, read = (first, first + 1) if first_in_push == "the turn" else (first + 1, first)
    batch = [
        box.transition(turn, session, "working", prompts.PLATFORM_TURN, at=box.now(-30)),
        box.audit(read, steps.READS[steps.OPERATION], {"result_count": 1}, session_id=session, **target),
        box.transition(first + 2, session, "idle"),
    ]
    batch.sort(key=lambda found: int(found["origin_seq"]))
    assert [status for _seq, status, _error in box.statuses(*batch)] == ["ok"] * 3
    told = ("operation.finished", operation, 1, False, None)
    if first_in_push == "the turn":
        assert silent(ops) == [0, 0, 0]
        assert pings(ops, session) == [told]
    else:
        assert silent(ops) == [1, 1, 1]
        assert pings(ops, session) == [(*told[:2], 3, False, None), (*told[:2], 1, True, None)]


@pytest.mark.parametrize("read", ["nothing", "another operation"])
@pytest.mark.parametrize("then", ["acknowledged", "a turn", "silence"])
def test_a_turn_without_a_read_of_the_step_is_asked_for_once_more(ops: Ops, read: str, then: str) -> None:
    """The turn may have been one of another prompt. A device holds a second ping of another ID for a new one and
    delivers it, so the hub asks with that one instead of a report; it is the last, whatever becomes of it, and without
    an acknowledgement or a read it ends with its reason stored and shown, also when another turn followed."""
    task, session = main_of(ops)
    operation = step_of(ops, session)
    rest(ops, session)
    ended(ops, operation)
    end = since(ops, task)
    turned(ops, session, read=new_id() if read == "another operation" else None)
    assert silent(ops) == [1, 1, 1]
    first = ("operation.finished", operation, 3, False, None)
    assert pings(ops, session) == [first, ("operation.finished", operation, 1, True, None)]
    assert wakes(ops)[-1] == (operation, "again", 1)
    assert audit_rows(ops.desk, "session.wake_undelivered") == []
    assert (record(ops, task), since(ops, task)) == (("blocked", "wake_pending"), end)
    assert listed(ops, session) == [operation]
    if then == "acknowledged":
        delivered(ops, session, second_ping(ops, session, operation))
    elif then == "a turn":
        turned(ops, session)
    assert silent(ops) == ([0, 0, 0] if then == "acknowledged" else [1, 1, 0])
    attempts, reason = (1, None) if then == "acknowledged" else (3, "undelivered")
    assert pings(ops, session) == [first, ("operation.finished", operation, attempts, False, reason)]
    assert record(ops, task) == (("done", "idle") if then == "acknowledged" else ("blocked", "wake_undelivered"))
    assert len(audit_rows(ops.desk, "session.wake_undelivered")) == int(then != "acknowledged")
    later(ops, 7200)
    assert steps.wake_due(context(ops)) == 0


@pytest.mark.parametrize("proof", ["a read", "a counted read", "its acknowledgement", "that of the first ping"])
def test_turns_of_other_prompts_hide_no_failed_wake_and_a_late_proof_settles_it(ops: Ops, proof: str) -> None:
    """A conflict notice begins a turn while the first ping is not delivered, a continuation another one after the
    second. Neither tells the session the end of its step: the failure stays shown, also after one more such turn, and
    is listed for the device, without a third ping. A read of the step or a late acknowledgement then settles it."""
    task, session = main_of(ops)
    operation = step_of(ops, session)
    if proof == "a counted read":
        reads(ops, session, operation)  # a poll of the running step: the later read falls into its window
    rest(ops, session)
    ended(ops, operation)
    turned(ops, session)  # the conflict notice
    assert silent(ops) == [1, 1, 1]
    turned(ops, session)  # the continuation
    assert silent(ops) == [1, 1, 0]
    shown = [
        ("operation.finished", operation, 3, False, None),
        ("operation.finished", operation, 3, False, "undelivered"),
    ]
    assert pings(ops, session) == shown
    assert record(ops, task) == ("blocked", "wake_undelivered")
    turned(ops, session)
    later(ops, 7200)
    assert steps.wake_due(context(ops)) == 0
    assert pings(ops, session) == shown
    assert record(ops, task) == ("blocked", "wake_undelivered")
    assert listed(ops, session) == [operation]
    if proof.endswith("read"):
        reads(ops, session, operation)
    elif proof == "its acknowledgement":
        delivered(ops, session, second_ping(ops, session, operation))
    else:
        delivered(ops, session, steps.ping_id(steps.OPERATION, UUID(operation)))
    assert record(ops, task) == ("done", "idle")
    later(ops, 7200)
    assert listed(ops, session) == []
    assert steps.wake_due(context(ops)) == 0
    assert pings(ops, session) == shown


@pytest.mark.parametrize("case", ["a person's turn", "a read alone", "an old turn reported late"])
def test_a_wake_no_turn_of_the_platform_followed_still_ends_visibly(ops: Ops, case: str) -> None:
    task, session = main_of(ops)
    operation = step_of(ops, session)
    rest(ops, session)
    later(ops, 1200)
    ended(ops, operation)
    if case == "a person's turn":
        turned(ops, session, reason=None)
    else:
        if case == "an old turn reported late":
            received = ops.hub.clock()
            old = received - timedelta(seconds=900)
            ops.desk.transition(session, "working", prompts.PLATFORM_TURN, at=old)
            ops.desk.transition(session, "idle", at=old + timedelta(seconds=60))
        reads(ops, session, operation)
    assert silent(ops)[-1] == 0
    assert pings(ops, session) == [("operation.finished", operation, 3, False, "undelivered")]
    assert len(audit_rows(ops.desk, "session.wake_undelivered")) == 1
    assert record(ops, task) == ("blocked", "wake_undelivered")


def test_the_end_of_a_subagent_is_proved_by_the_read_of_its_result(ops: Ops) -> None:
    _task, session = main_of(ops)
    child = child_of(ops, session)
    rest(ops, session)
    later(ops, 60)
    ops.desk.transition(child, "idle")
    later(ops, steps.MISSED_AFTER.total_seconds())
    assert steps.wake_due(context(ops)) == 1
    later(ops, 1)
    ops.desk.transition(session, "working", prompts.PLATFORM_TURN)
    reads(ops, session, child, steps.SUBAGENT)
    rest(ops, session)
    silent(ops)
    assert pings(ops, session) == [("subagent.finished", child, 1, False, None)]
    assert audit_rows(ops.desk, "session.wake_undelivered") == []


# --- the first pass ever keeps its beginning until it is complete ---


@pytest.mark.parametrize("first", ["full", "aborted"])
def test_an_end_near_the_edge_of_the_first_pass_falls_out_of_no_later_one(
    ops: Ops, monkeypatch: pytest.MonkeyPatch, first: str
) -> None:
    """No cursor is stored yet, and the ends lie ten seconds inside the hour the first pass looks back. That pass has
    room for one of them, or finds the audit lock held; the next one is half a minute later, in whatever process."""
    monkeypatch.setattr(steps, "BATCH", 1)
    _task, session = main_of(ops)
    children = [child_of(ops, session), child_of(ops, session)]
    rest(ops, session)
    later(ops, 60)
    for child in children:
        ops.desk.transition(child, "idle")
    later(ops, steps.MISSED_WINDOW.total_seconds() - 10)
    if first == "full":
        assert steps.wake_due(context(ops)) == 1
    else:
        with ops.hub.pool.connection() as connection, connection.transaction():
            connection.execute("SELECT pg_advisory_xact_lock(%s)", (AUDIT_LOCK,))
            assert steps.wake_due(context(ops)) == 0
    for _ in range(3):
        later(ops, 30)
        steps.wake_due(context(ops))
    assert sorted(row[1] for row in pings(ops, session)) == sorted(children)


# --- the wakes an earlier hub dropped (migration 20270101164500_step_wake_asleep) ---

ASLEEP = Path(migrate.__file__).with_name("migrations") / "20270101164500_step_wake_asleep.sql"
GIVEN_UP = ASLEEP.with_name("20270101202500_step_wake_given_up_listed.sql")


def migrated(ops: Ops) -> None:
    """Run the statements of the migration on what the hub holds; what they make due is due now by the test's clock."""
    for statement in filter(str.strip, ASLEEP.read_text(encoding="utf-8").split(";")):
        ops.desk.execute(statement)
    ops.desk.execute(
        "UPDATE hub.session_ping SET next_at = %s"
        " WHERE next_at BETWEEN now() + interval '10 minutes' AND now() + interval '15 minutes'",
        ops.hub.clock(),
    )


def asleep(ops: Ops) -> tuple[str, str, str]:
    """`(task, session, operation)`: an earlier hub took an old turn, reported late with its checked end, for the
    delivery of a wake it had not asked for yet, and dropped it."""
    task, session = main_of(ops)
    operation = step_of(ops, session)
    rest(ops, session)
    later(ops, 600)
    ended(ops, operation)
    old = ops.hub.clock() - timedelta(seconds=300)
    ops.desk.transition(session, "working", at=old)
    ops.desk.execute("UPDATE hub.session_ping SET attempts = 0, next_at = NULL WHERE session_id = %s", session)
    ops.desk.transition(session, "idle", at=old + timedelta(seconds=60))
    assert checked(ops, session) == "ok"
    later(ops, 7200)
    assert steps.wake_due(context(ops)) == 0
    assert listed(ops, session) == []
    assert record(ops, task) == ("done", "idle")
    return task, session, operation


def test_a_task_an_earlier_hub_left_asleep_is_woken(ops: Ops) -> None:
    """The migration makes the dropped wake due, so the job asks for it, lists it and shows the wait."""
    task, session, operation = asleep(ops)
    migrated(ops)
    assert steps.wake_due(context(ops)) == 1
    assert pings(ops, session) == [("operation.finished", operation, 1, True, None)]
    assert listed(ops, session) == [operation]
    assert record(ops, task) == ("blocked", "wake_pending")
    delivered(ops, session, steps.ping_id(steps.OPERATION, UUID(operation)))
    assert record(ops, task) == ("done", "idle")
    migrated(ops)  # nothing is asked for a second time
    assert steps.wake_due(context(ops)) == 0


@pytest.mark.parametrize("gave_up", ["this hub", "an earlier hub"])
def test_a_dropped_wake_reaches_its_session_when_the_device_comes_back(ops: Ops, gave_up: str) -> None:
    """The migration made the wake due without an attempt, and its device is away at that time. Ping and rest are older
    than an hour, so the hub gives it up at once: the ping is listed all the same, and the session gets it once when its
    device is back. An earlier hub stored 0 attempts then, which no device is sent: `GIVEN_UP` lists such a row too."""
    task, session, operation = asleep(ops)
    ops.desk.offline(ops.device)
    migrated(ops)
    assert steps.wake_due(context(ops)) == 0
    if gave_up == "an earlier hub":
        ops.desk.execute("UPDATE hub.session_ping SET attempts = 0 WHERE session_id = %s", session)
        ops.desk.execute(GIVEN_UP.read_text(encoding="utf-8"))
    assert pings(ops, session) == [("operation.finished", operation, None, False, "device_offline")]
    assert record(ops, task) == ("blocked", "wake_undelivered")
    later(ops, 3600)
    assert steps.wake_due(context(ops)) == 0
    assert listed(ops, session) == [operation]
    delivered(ops, session, steps.ping_id(steps.OPERATION, UUID(operation)))
    assert listed(ops, session) == []
    assert record(ops, task) == ("done", "idle")
    later(ops, 7200)
    assert steps.wake_due(context(ops)) == 0
    assert len(pings(ops, session)) == 1


@pytest.mark.parametrize("case", ["it worked since", "another main session", "the task is closed"])
def test_a_dropped_wake_nobody_waits_for_stays_dropped(ops: Ops, case: str) -> None:
    task, session, operation = asleep(ops)
    if case == "it worked since":
        turned(ops, session, reason=None)
    elif case == "another main session":
        succeeded_by(ops, task, session)
    else:
        closed(ops, task)
    migrated(ops)
    later(ops, steps.WAITS[0].total_seconds())
    assert steps.wake_due(context(ops)) == 0
    assert pings(ops, session) == [("operation.finished", operation, 0, False, None)]


@pytest.mark.parametrize("took", [True, False])
def test_a_wake_an_earlier_hub_gave_up_is_decided_anew_by_its_turn(ops: Ops, took: bool) -> None:
    """Only where a turn of the platform began is the report wrong; the other one stays as it is. That hub kept the
    read of the step in the audit chain alone."""
    task, session = main_of(ops)
    operation = step_of(ops, session)
    rest(ops, session)
    ended(ops, operation)
    if took:
        turned(ops, session, read=operation)
    ops.desk.execute(
        "UPDATE hub.session_ping SET attempts = 3, next_at = 'infinity', delivered_at = NULL, gave_up_at = %s,"
        " gave_up_reason = 'undelivered' WHERE session_id = %s",
        ops.hub.clock(),
        session,
    )
    migrated(ops)
    assert steps.wake_due(context(ops)) == 0
    assert pings(ops, session) == [("operation.finished", operation, 3, False, None if took else "undelivered")]
    if took:
        assert record(ops, task) == ("done", "idle")


# --- a stop by the model provider, and two processes ---


@pytest.mark.parametrize("end", ["continued", "given up"])
def test_a_stop_by_the_provider_is_no_end_while_it_may_continue(ops: Ops, end: str) -> None:
    """The model provider stopped the subagent's turn and the runner continues it, however long the pauses between its
    attempts are: the parent is told at the real end - the end of the continued turn, or of the session the runner
    gave up."""
    _task, session = main_of(ops)
    child = child_of(ops, session)
    rest(ops, session)
    later(ops, 60)
    ops.desk.transition(child, "idle", "model_rate_limit")
    due = ops.hub.clock() + 2 * steps.MISSED_AFTER
    ops.desk.execute("UPDATE hub.session SET retry_wait_until = %s WHERE id = %s", due, child)
    later(ops, steps.MISSED_AFTER.total_seconds() + 1)
    assert steps.wake_due(context(ops)) == 0
    ops.desk.execute("UPDATE hub.session SET retry_wait_until = NULL WHERE id = %s", child)
    later(ops, steps.MISSED_AFTER.total_seconds() + 1)
    assert steps.wake_due(context(ops)) == 0
    assert pings(ops, session) == []
    if end == "continued":
        ops.desk.transition(child, "working")
        later(ops, 60)
        ops.desk.transition(child, "idle")
    else:
        ops.desk.transition(child, "stopped")
    later(ops, steps.MISSED_AFTER.total_seconds())
    assert steps.wake_due(context(ops)) == 1
    assert steps.wake_due(context(ops)) == 0
    assert wakes(ops) == [(child, "missed", 1)]


def test_two_hub_processes_in_one_pass_wake_once(ops: Ops, migrated_db: HubDatabase) -> None:
    """During a deployment two processes run the job at the same time: a due ping and a missed end of a subagent are
    each asked for once."""
    _task, session = main_of(ops)
    operation, child = step_of(ops, session), child_of(ops, session)
    rest(ops, session)
    later(ops, 60)
    ended(ops, operation)
    ops.desk.transition(child, "idle")
    later(ops, steps.MISSED_AFTER.total_seconds())
    own = context(ops)
    pool = open_pool(parse_connection_string(migrated_db.writer_url))
    try:
        other = SimpleNamespace(clock=own.clock, config=own.config, pool=pool)
        start = threading.Barrier(2)

        def one(process: Any) -> int:
            start.wait(timeout=30)
            return steps.wake_due(process)

        with ThreadPoolExecutor(max_workers=2) as threads:
            asked_for = list(threads.map(one, (own, other)))
    finally:
        pool.close()
    assert sum(asked_for) == 2
    assert sorted(wakes(ops)) == sorted([(operation, "ended", 1), (operation, "again", 2), (child, "missed", 1)])
