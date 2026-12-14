"""U-HUB-monitorops placement: the main session of a monitor is placed again for its due run (ADR-940 section 3)."""

from __future__ import annotations

import uuid
from datetime import timedelta

from agent_hub.monitorops import placement
from agent_hub.sessions.effects import Effects
from tests.platform.hub.monitor.test_monitor import _checked, _now, _on, _put, _run, _sweep
from tests.platform.hub.operations.support import Ops
from tests.platform.hub.orgs.support import new_id


def _main_sessions(ops: Ops, task: str) -> list[tuple[str, str, str | None]]:
    rows = ops.desk.rows(
        "SELECT s.id::text, s.state, (SELECT t.reason FROM hub.session_transition t WHERE t.session_id = s.id"
        " AND t.seq = 1) FROM hub.session s WHERE s.task_id = %s AND s.depth = 0 ORDER BY s.created_at, s.id",
        task,
    )
    return [(row[0], row[1], row[2]) for row in rows]


def test_a_due_run_places_the_ended_main_session_again(ops: Ops) -> None:
    now = _now(ops)
    task, session = _on(ops)
    _checked(ops, task)
    ops.desk.execute("UPDATE hub.session SET state = 'stopped' WHERE id = %s", session)
    assert _sweep(ops, now) == 0
    [_old, (placed, state, reason)] = _main_sessions(ops, task)
    assert (state, reason) == ("requested", placement.REASON)
    assert ops.desk.rows("SELECT device_id::text FROM hub.session WHERE id = %s", placed) == [(ops.scene.device.id,)]
    _sweep(ops, now)
    assert len(_main_sessions(ops, task)) == 2  # it has not ended: no second one
    ops.desk.execute("UPDATE hub.session SET state = 'working' WHERE id = %s", placed)
    assert _run(ops, task, now)  # live again: the run is ordered for it
    ops.desk.execute("UPDATE hub.session SET state = 'failed' WHERE id = %s", placed)
    _sweep(ops, now + timedelta(seconds=1))
    assert len(_main_sessions(ops, task)) == 2  # a run is still ordered (not overdue yet)


def test_no_placement_after_its_own_failure_a_person_s_stop_or_without_a_due_run(ops: Ops) -> None:
    now = _now(ops)
    task, session = _on(ops)
    _checked(ops, task)
    ops.desk.execute("UPDATE hub.session SET state = 'failed' WHERE id = %s", session)
    _sweep(ops, now)
    [_old, (placed, _state, _reason)] = _main_sessions(ops, task)
    ops.desk.execute("UPDATE hub.session SET state = 'failed' WHERE id = %s", placed)
    _sweep(ops, now + timedelta(seconds=1))
    assert len(_main_sessions(ops, task)) == 2  # a session this placement started failed: no loop

    stopped, live = _on(ops)
    _checked(ops, stopped)
    response = ops.scene.writer.browser.post(f"/v1/sessions/{live}/control", json={"action": "stop"})
    assert response.status_code == 200, response.text
    ops.desk.execute("UPDATE hub.session SET state = 'stopped' WHERE id = %s", live)
    _sweep(ops, now)
    assert len(_main_sessions(ops, stopped)) == 1  # a person stopped it

    paused, paused_session = _on(ops)
    _checked(ops, paused)
    assert _put(ops, paused, {"paused": True}).status_code == 200
    ops.desk.execute("UPDATE hub.session SET state = 'stopped' WHERE id = %s", paused_session)
    _sweep(ops, now)
    assert len(_main_sessions(ops, paused)) == 1  # paused: no run is due


def test_place_refuses_what_may_not_run(ops: Ops) -> None:
    now = _now(ops)
    with ops.hub.pool.connection() as connection, connection.transaction():
        assert not placement.place(connection, uuid.UUID(new_id()), now, online_seconds=60, effects=Effects())
    task, session = _on(ops)
    _checked(ops, task)
    ops.desk.execute("UPDATE hub.session SET state = 'stopped' WHERE id = %s", session)
    ops.desk.execute("UPDATE hub.task SET state = 'closed', closed_at = now() WHERE id = %s", task)
    with ops.hub.pool.connection() as connection, connection.transaction():
        assert not placement.place(connection, uuid.UUID(task), now, online_seconds=60, effects=Effects())
    ops.desk.execute("UPDATE hub.task SET state = 'idle', closed_at = NULL WHERE id = %s", task)
    ops.desk.execute("UPDATE hub.session SET state = 'working' WHERE id = %s", session)
    with ops.hub.pool.connection() as connection, connection.transaction():
        assert not placement.place(connection, uuid.UUID(task), now, online_seconds=60, effects=Effects())  # live
