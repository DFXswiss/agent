"""U-HUB-monitorops notices (ADR-1191): an outcome of a notice of the kind `monitor` that changes nothing takes no row
lock, so its transaction gets no transaction ID and its commit waits for no flush of the write-ahead log - a repeated
`delivered` of the orchestrator's notices and dead-man messages (`agent_hub.monitorops.notices.delivered`), and `held`,
`refused` and a repeated `delivered` of a restart prompt (`agent_hub.monitorops.messages.restart_outcome`). Only the
first `delivered` takes the rows and writes them; a second report that read them open while the first was not
committed waits for the rows and then finds them delivered.

On develop d5b9c6cc a repeated `delivered` took every listed notice `FOR UPDATE` (platform-runner run 50459683229, job
155696991810: `POST /v1/device/notices/{id} delivered (repeated)` 101.5 ms in one request)."""

from __future__ import annotations

import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from typing import Any
from uuid import UUID

from agent_hub.crypto.ids import uuid7
from agent_hub.notices import monitor
from tests.platform.hub.monitor.test_monitor import _checked, _now, _on, _sweep
from tests.platform.hub.monitorops.test_deadman import _notices
from tests.platform.hub.monitorops.test_notices import _insert, _orchestrator
from tests.platform.hub.monitorops.test_placement import _fail, _main_sessions
from tests.platform.hub.operations.support import Ops
from tests.platform.hub.tasks.support import audit_rows

WAITING = (
    "SELECT count(*) FROM pg_catalog.pg_stat_activity WHERE datname = pg_catalog.current_database()"
    " AND wait_event_type = 'Lock'"
)


def _reported(ops: Ops, key: str, session: str, covers: list[str], outcome: str) -> tuple[dict[str, Any], Any]:
    """The answer of the outcome in a transaction of its own, and that transaction's ID when it got one (a row it locked
    or wrote: its commit waits for a flush of the write-ahead log)."""
    with ops.hub.pool.connection() as connection, connection.transaction():
        answer = monitor.outcome(
            connection,
            UUID(str(ops.device.id)),
            UUID(key),
            outcome,
            session=UUID(session),
            covers=[UUID(item) for item in covers],
            now=_now(ops),
        )
        [(xid,)] = connection.execute("SELECT pg_catalog.pg_current_xact_id_if_assigned()").fetchall()
    return answer, xid


def _orchestrator_prompt(ops: Ops) -> tuple[str, str, list[str]]:
    """The owner's orchestrator prompt of one notice and one dead-man message: its key, its session and its covers."""
    session = _orchestrator(ops)
    now = _now(ops)
    task, _session = _on(ops)
    message = str(uuid7())
    ops.desk.execute(
        "INSERT INTO hub.monitor_message (id, task_id, owner_id, channel, event, text, ordered_at)"
        " VALUES (%s, %s, %s, 'orchestrator', 'down', 'Monitor #1 läuft nicht mehr.', %s)",
        message,
        task,
        ops.scene.writer.id,
        now - timedelta(seconds=10),
    )
    notice = _insert(ops, task, "degraded", now)
    [listed] = [item for item in _notices(ops) if item["session_id"] == session]
    assert (listed["id"], listed["covers"]) == (notice, [message, notice])
    return notice, session, [message, notice]


def _restart_prompt(ops: Ops) -> tuple[str, str]:
    """A restart prompt listed to its live placed session on the device: its key and that session."""
    now = _now(ops)
    task, session = _on(ops)
    _checked(ops, task)
    _fail(ops, session, now - timedelta(seconds=10))
    _sweep(ops, now)
    placed = _main_sessions(ops, task)[-1][0]
    ops.desk.execute("UPDATE hub.session SET state = 'working', device_id = %s WHERE id = %s", ops.device.id, placed)
    [listed] = _notices(ops, session=placed)
    return listed["id"], placed


def test_a_repeated_delivery_of_the_orchestrator_s_prompt_takes_no_row_lock(ops: Ops) -> None:
    key, session, covers = _orchestrator_prompt(ops)
    assert _reported(ops, key, session, covers, "held") == ({"state": "open"}, None)
    answer, xid = _reported(ops, key, session, covers, "delivered")
    assert (answer, xid is not None) == ({"state": "delivered"}, True)
    assert _reported(ops, key, session, covers, "delivered") == ({"state": "delivered"}, None)
    assert ops.desk.rows("SELECT outcome FROM hub.monitor_message WHERE id = %s", covers[0]) == [("delivered",)]
    assert ops.desk.rows("SELECT delivered_at IS NOT NULL FROM hub.monitor_notice WHERE id = %s", key) == [(True,)]


def test_an_outcome_of_a_restart_prompt_that_changes_nothing_takes_no_row_lock(ops: Ops) -> None:
    key, session = _restart_prompt(ops)
    assert _reported(ops, key, session, [key], "held") == ({"state": "open"}, None)
    assert _reported(ops, key, session, [key], "refused") == ({"state": "open"}, None)
    answer, xid = _reported(ops, key, session, [key], "delivered")
    assert (answer, xid is not None) == ({"state": "delivered"}, True)
    assert _reported(ops, key, session, [key], "delivered") == ({"state": "delivered"}, None)
    assert _reported(ops, key, session, [key], "held") == ({"state": "delivered"}, None)
    assert ops.desk.rows("SELECT outcome FROM hub.monitor_message WHERE id = %s", key) == [("delivered",)]


def _second_waits(ops: Ops, first: Callable[[Any], dict[str, Any]], second: Callable[[], Any]) -> Any:
    """`first` delivers in an open transaction; `second` starts meanwhile and must wait for a row lock until the first
    commits. The second's answer and transaction ID."""
    executor = ThreadPoolExecutor(max_workers=1)
    try:
        with ops.hub.pool.connection() as connection, connection.transaction():
            assert first(connection) == {"state": "delivered"}
            pending = executor.submit(second)
            deadline = time.monotonic() + 30
            while ops.desk.rows(WAITING) == [(0,)]:  # the second report waits for the rows
                assert time.monotonic() < deadline
                assert not pending.done()
                time.sleep(0.01)
        return pending.result(timeout=30)
    finally:
        executor.shutdown()


def test_a_second_delivery_of_the_orchestrator_s_prompt_waits_for_the_first_and_writes_nothing(ops: Ops) -> None:
    key, session, covers = _orchestrator_prompt(ops)

    def first(connection: Any) -> dict[str, Any]:
        return monitor.outcome(
            connection,
            UUID(str(ops.device.id)),
            UUID(key),
            "delivered",
            session=UUID(session),
            covers=[UUID(item) for item in covers],
            now=_now(ops),
        )

    answer, _xid = _second_waits(ops, first, lambda: _reported(ops, key, session, covers, "delivered"))
    assert answer == {"state": "delivered"}
    notices = [row for row in audit_rows(ops.desk, "monitor.notice") if row[3].get("delivery_id") == key]
    delivered = [
        row
        for row in audit_rows(ops.desk, "monitor.message")
        if row[3].get("outcome") == "delivered" and row[3].get("notice_id") == covers[0]
    ]
    assert (len(notices), len(delivered)) == (1, 1)


def test_a_second_delivery_of_a_restart_prompt_waits_for_the_first_and_writes_nothing(ops: Ops) -> None:
    key, session = _restart_prompt(ops)

    def first(connection: Any) -> dict[str, Any]:
        return monitor.outcome(
            connection,
            UUID(str(ops.device.id)),
            UUID(key),
            "delivered",
            session=UUID(session),
            covers=[UUID(key)],
            now=_now(ops),
        )

    answer, _xid = _second_waits(ops, first, lambda: _reported(ops, key, session, [key], "delivered"))
    assert answer == {"state": "delivered"}
    delivered = [
        row
        for row in audit_rows(ops.desk, "monitor.message")
        if row[3].get("outcome") == "delivered" and row[3].get("channel") == "session"
    ]
    assert len(delivered) == 1
