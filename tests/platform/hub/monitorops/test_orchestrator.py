"""U-HUB-monitorops orchestrator: the owner's hosted orchestrator is placed again while its monitor notices or dead-man
messages wait and its newest main session has ended (ADR-1495 section 3, `agent_hub.monitorops.orchestrator`)."""

from __future__ import annotations

import uuid
from datetime import timedelta
from typing import Any

import psycopg
import pytest

from agent_hub.failover import outdated
from agent_hub.monitorops import messages, orchestrator
from agent_hub.orchestration import passes
from agent_hub.sessions.effects import Effects
from tests.platform.hub.images.occupancy_switch import counts_the_occupancy
from tests.platform.hub.monitor.test_monitor import _now, _on, _sweep
from tests.platform.hub.monitorops.test_notices import _insert, _orchestrator
from tests.platform.hub.monitorops.test_placement import _fail, _main_sessions
from tests.platform.hub.operations.support import Ops
from tests.platform.hub.tasks.support import audit_rows


def _task_of(ops: Ops, session: str) -> str:
    return str(ops.desk.rows("SELECT task_id FROM hub.session WHERE id = %s", session)[0][0])


def _placements(ops: Ops) -> list[dict[str, Any]]:
    return [row[3] for row in audit_rows(ops.desk, "monitor.orchestrator")]


def test_an_ended_orchestrator_is_placed_again_with_a_backoff_up_to_the_cap(ops: Ops) -> None:
    now = _now(ops)
    session = _orchestrator(ops)
    task = _task_of(ops, session)
    monitor_task, _monitor_session = _on(ops)
    _sweep(ops, now)
    assert len(_main_sessions(ops, task)) == 1  # live: nothing to place
    _insert(ops, monitor_task, "stale", now)
    _fail(ops, session, now - timedelta(seconds=10))
    _sweep(ops, now)
    [_old, (first, state, reason)] = _main_sessions(ops, task)
    assert (state, reason) == ("requested", orchestrator.REASON)
    [placed] = _placements(ops)
    assert placed == {
        "session_id": first,
        "ended_session_id": session,
        "ended_state": "failed",
        "ended_reason": "stalled",
        "attempt": 1,
    }
    _sweep(ops, now + timedelta(seconds=15))
    assert len(_main_sessions(ops, task)) == 2  # it has not ended: no second one

    _fail(ops, first, now + timedelta(seconds=20))  # k = 1: 30 s after its end
    _sweep(ops, now + timedelta(seconds=49))
    assert len(_main_sessions(ops, task)) == 2
    _sweep(ops, now + timedelta(seconds=50))
    assert len(_main_sessions(ops, task)) == 3
    _fail(ops, _main_sessions(ops, task)[-1][0], now + timedelta(seconds=200))  # k = 2: 120 s
    _sweep(ops, now + timedelta(seconds=319))
    assert len(_main_sessions(ops, task)) == 3
    _sweep(ops, now + timedelta(seconds=320))
    assert len(_main_sessions(ops, task)) == 4
    _fail(ops, _main_sessions(ops, task)[-1][0], now + timedelta(seconds=500))  # three in the hour: the cap
    _sweep(ops, now + timedelta(seconds=3000))
    assert len(_main_sessions(ops, task)) == 4
    assert [item["attempt"] for item in _placements(ops)] == [1, 2, 3]
    _sweep(ops, now + timedelta(seconds=3700))  # the first left the window
    assert len(_main_sessions(ops, task)) == 5


def test_no_placement_without_waiting_notices_after_a_person_s_stop_or_for_a_closed_task(ops: Ops) -> None:
    now = _now(ops)
    session = _orchestrator(ops)
    task = _task_of(ops, session)
    monitor_task, _monitor_session = _on(ops)
    ops.desk.execute("UPDATE hub.session SET state = 'stopped' WHERE id = %s", session)
    _sweep(ops, now)
    assert len(_main_sessions(ops, task)) == 1  # nothing waits

    notice = _insert(ops, monitor_task, "stale", now)
    ops.desk.execute("UPDATE hub.task SET state = 'closed', closed_at = now() WHERE id = %s", task)
    _sweep(ops, now)
    assert len(_main_sessions(ops, task)) == 1  # a closed orchestrator task is not placed
    ops.desk.execute("UPDATE hub.task SET state = 'idle', closed_at = NULL WHERE id = %s", task)

    ops.desk.execute("UPDATE hub.session SET state = 'working' WHERE id = %s", session)
    response = ops.scene.writer.browser.post(f"/v1/sessions/{session}/control", json={"action": "stop"})
    assert response.status_code == 200, response.text
    ops.desk.execute("UPDATE hub.session SET state = 'stopped' WHERE id = %s", session)
    _sweep(ops, now)
    assert len(_main_sessions(ops, task)) == 1  # a person stopped it
    assert _placements(ops) == []
    with ops.hub.pool.connection() as connection, connection.transaction():
        owner = uuid.UUID(ops.scene.writer.id)
        assert orchestrator.place(connection, owner, uuid.UUID(task), now, online_seconds=60, effects=Effects()) is None
    assert ops.desk.rows("SELECT delivered_at FROM hub.monitor_notice WHERE id = %s", notice) == [(None,)]


def test_an_open_pass_places_an_ended_orchestrator_again(ops: Ops) -> None:
    """A pass of the hosted orchestrator (`agent_hub.orchestration.passes`) waits like a notice: its ended session is
    placed again within the same bounds, and the pass counts as work of the task for the runner's update."""
    now = _now(ops)
    session = _orchestrator(ops)
    task, owner = _task_of(ops, session), uuid.UUID(ops.scene.writer.id)
    watched, _watched_session = ops.session()  # without a watched task there is no pass (ADR-2807)
    ops.desk.execute(
        "INSERT INTO hub.orchestrator_watch (user_id, task_id, since) VALUES (%s, %s, %s)", owner, watched, now
    )
    ops.desk.execute("UPDATE hub.session SET state = 'stopped' WHERE id = %s", session)
    _sweep(ops, now)
    assert len(_main_sessions(ops, task)) == 1  # no pass is open
    with ops.hub.pool.connection() as connection, connection.transaction():
        assert outdated.monitor_work(connection, [uuid.UUID(task)], now) == set()
        assert passes.step(connection, owner, now) is None  # ordered, and no session to fetch it
        assert passes.view(connection, owner, now)["reason"] == passes.SESSION_ENDED
        assert outdated.monitor_work(connection, [uuid.UUID(task)], now) == {uuid.UUID(task)}
    _sweep(ops, now)
    [_old, (_placed, state, reason)] = _main_sessions(ops, task)
    assert (state, reason) == ("requested", orchestrator.REASON)
    _sweep(ops, now + timedelta(seconds=15))
    assert len(_main_sessions(ops, task)) == 2  # it has not ended: no second one


def test_the_test_message_places_an_ended_orchestrator_at_once(ops: Ops) -> None:
    session = _orchestrator(ops)
    task = _task_of(ops, session)
    ops.desk.execute("UPDATE hub.session SET state = 'stopped' WHERE id = %s", session)
    with counts_the_occupancy():
        answer = ops.scene.writer.browser.post("/v1/me/telegram/test", json={})
    assert answer.status_code == 200, answer.text
    [_old, (_new, state, reason)] = _main_sessions(ops, task)
    assert (state, reason) == ("requested", orchestrator.REASON)
    [placed] = _placements(ops)
    assert (placed["ended_session_id"], placed["ended_state"], placed["attempt"]) == (session, "stopped", 1)
    again = ops.scene.writer.browser.post("/v1/me/telegram/test", json={})
    assert again.json()["ordered"] is False  # the open one: nothing written, no second placement
    assert len(_main_sessions(ops, task)) == 2


def test_the_test_message_locks_the_orchestrator_s_task_before_its_audit_row(
    ops: Ops, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The lock order task -> audit of every other writer of the task (the sweep's `place`): while the test message
    takes the audit lock, the orchestrator's task row is already held, and no other transaction can take it."""
    session = _orchestrator(ops)
    task = _task_of(ops, session)
    ops.desk.execute("UPDATE hub.session SET state = 'stopped' WHERE id = %s", session)
    held: list[bool] = []
    order_test = messages.order_test

    def checked(connection: Any, user: uuid.UUID, now: Any) -> tuple[uuid.UUID, bool]:
        try:  # another transaction, as the sweep's `place` would take the row
            with ops.hub.pool.connection() as other, other.transaction():
                other.execute("SELECT id FROM hub.task WHERE id = %s FOR NO KEY UPDATE NOWAIT", (task,))
            held.append(False)
        except psycopg.errors.LockNotAvailable:
            held.append(True)
        return order_test(connection, user, now)

    monkeypatch.setattr(messages, "order_test", checked)
    answer = ops.scene.writer.browser.post("/v1/me/telegram/test", json={})
    assert answer.status_code == 200, answer.text
    assert held == [True]  # the task row was locked before the audit row of the test message
    assert len(_main_sessions(ops, task)) == 2  # and `place` placed the session under that lock
