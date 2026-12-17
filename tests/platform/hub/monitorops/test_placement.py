"""U-HUB-monitorops placement: the main session of a monitor is placed again for its due run (ADR-940 section 3), and
again after a failed one with a backoff and a cap (ADR-1495 section 1)."""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta
from typing import Any

from agent_hub.crypto.encoding import format_time
from agent_hub.monitor import store
from agent_hub.monitorops import placement
from agent_hub.sessions import recovery
from agent_hub.sessions.effects import Effects
from tests.platform.hub.monitor.test_monitor import _checked, _now, _on, _put, _run, _sweep
from tests.platform.hub.operations.support import Ops
from tests.platform.hub.orgs.support import new_id
from tests.platform.hub.tasks.support import audit_rows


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


def _fail(ops: Ops, session: str, ended: datetime, reason: str = "stalled") -> None:
    ops.desk.execute(
        "UPDATE hub.session SET state = 'failed', state_reason = %s, ended_at = %s WHERE id = %s",
        reason,
        ended,
        session,
    )


def _restarts(ops: Ops, task: str) -> list[dict[str, Any]]:
    return [row[3] for row in audit_rows(ops.desk, "monitor.restart") if row[3]["session_id"] in _ids(ops, task)]


def _ids(ops: Ops, task: str) -> set[str]:
    return {row[0] for row in _main_sessions(ops, task)}


def test_a_failed_monitor_session_is_placed_again_with_a_backoff_up_to_the_cap(ops: Ops) -> None:
    """ADR-1495 section 1: after a failed monitor placement the next one waits 30 s, then 120 s (the spacing of
    `agent_hub.sessions.recovery.BACKOFF_SECONDS`); the fourth
    placement within the hour is refused (the cap of three), and the hour moving on places again. Each placement after
    a failed session gets one restart prompt and is audited `monitor.restart`."""
    now = _now(ops)
    task, session = _on(ops)
    _checked(ops, task)
    _fail(ops, session, now - timedelta(seconds=30))  # the person's session failed: placed at once, a restart
    _sweep(ops, now)
    [_old, (first, state, reason)] = _main_sessions(ops, task)
    assert (state, reason) == ("requested", placement.REASON)
    [restart] = _restarts(ops, task)
    assert (restart["failed_session_id"], restart["failed_reason"], restart["attempt"]) == (session, "stalled", 1)
    [(text, target)] = ops.desk.rows(
        "SELECT text, session_id::text FROM hub.monitor_message WHERE id = %s", restart["notice_id"]
    )
    assert target == first
    assert text.startswith(f"The monitor stalled at {format_time(now - timedelta(seconds=30))}; resume the monitor")
    assert "since the last successful run at never." in text

    assert placement.RESTART_CAP == recovery.MAX_ATTEMPTS
    assert placement.BACKOFF_SECONDS == recovery.BACKOFF_SECONDS == (30, 120, 600)
    _fail(ops, first, now + timedelta(seconds=10))  # k = 1: 30 s after its end
    _sweep(ops, now + timedelta(seconds=39))
    assert len(_main_sessions(ops, task)) == 2
    _sweep(ops, now + timedelta(seconds=40))
    second = _main_sessions(ops, task)[-1][0]
    assert len(_main_sessions(ops, task)) == 3

    _fail(ops, second, now + timedelta(seconds=200))  # k = 2: 120 s after its end
    _sweep(ops, now + timedelta(seconds=319))
    assert len(_main_sessions(ops, task)) == 3
    _sweep(ops, now + timedelta(seconds=320))
    third = _main_sessions(ops, task)[-1][0]
    assert len(_main_sessions(ops, task)) == 4
    assert [item["attempt"] for item in _restarts(ops, task)] == [1, 2, 3]

    _fail(ops, third, now + timedelta(seconds=500))  # three monitor placements in the hour: the cap
    _sweep(ops, now + timedelta(seconds=3000))
    assert len(_main_sessions(ops, task)) == 4
    with ops.hub.pool.connection() as connection:
        monitor = store.load(connection, uuid.UUID(task))
        assert monitor is not None
        state_now = placement.restart_state(connection, uuid.UUID(task), monitor, now + timedelta(seconds=3000))
    assert state_now == placement.FAILED
    # an hour after the first placement it leaves the window: placed again
    _sweep(ops, now + timedelta(seconds=3700))
    assert len(_main_sessions(ops, task)) == 5


def test_a_normal_end_places_without_a_restart_prompt(ops: Ops) -> None:
    now = _now(ops)
    task, session = _on(ops)
    _checked(ops, task)
    ops.desk.execute("UPDATE hub.session SET state = 'stopped' WHERE id = %s", session)
    _sweep(ops, now)
    assert len(_main_sessions(ops, task)) == 2
    assert _restarts(ops, task) == []
    assert ops.desk.rows("SELECT count(*) FROM hub.monitor_message WHERE task_id = %s", task) == [(0,)]


def test_no_placement_after_a_person_s_stop_or_without_a_due_run(ops: Ops) -> None:
    now = _now(ops)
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
