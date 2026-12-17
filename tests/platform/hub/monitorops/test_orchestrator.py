"""U-HUB-monitorops orchestrator: the owner's hosted orchestrator is placed again while its monitor notices or dead-man
messages wait and its newest main session has ended (ADR-1495 section 3, `agent_hub.monitorops.orchestrator`)."""

from __future__ import annotations

import uuid
from datetime import timedelta
from typing import Any

from agent_hub.monitorops import orchestrator
from agent_hub.sessions.effects import Effects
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

    _fail(ops, first, now + timedelta(seconds=20))  # k = 1: 120 s after its end
    _sweep(ops, now + timedelta(seconds=139))
    assert len(_main_sessions(ops, task)) == 2
    _sweep(ops, now + timedelta(seconds=140))
    assert len(_main_sessions(ops, task)) == 3
    _fail(ops, _main_sessions(ops, task)[-1][0], now + timedelta(seconds=200))  # k = 2: 240 s
    _sweep(ops, now + timedelta(seconds=439))
    assert len(_main_sessions(ops, task)) == 3
    _sweep(ops, now + timedelta(seconds=440))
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


def test_the_test_message_places_an_ended_orchestrator_at_once(ops: Ops) -> None:
    session = _orchestrator(ops)
    task = _task_of(ops, session)
    ops.desk.execute("UPDATE hub.session SET state = 'stopped' WHERE id = %s", session)
    answer = ops.scene.writer.browser.post("/v1/me/telegram/test", json={})
    assert answer.status_code == 200, answer.text
    [_old, (_new, state, reason)] = _main_sessions(ops, task)
    assert (state, reason) == ("requested", orchestrator.REASON)
    [placed] = _placements(ops)
    assert (placed["ended_session_id"], placed["ended_state"], placed["attempt"]) == (session, "stopped", 1)
    again = ops.scene.writer.browser.post("/v1/me/telegram/test", json={})
    assert again.json()["ordered"] is False  # the open one: nothing written, no second placement
    assert len(_main_sessions(ops, task)) == 2
