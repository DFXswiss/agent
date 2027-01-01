"""U-HUB-failover (timing, ADR-1191): the calls and statements the hold rule of a suspended session reads (#1859) stay
within the maximum on a real PostgreSQL.

The rule: a session suspended for model quota holds its prompts while `wait_until` is set, while its current access
order still waits (`hub.session_access.wait`, `agent_hub.failover.watchdog.HOLDS_SQL`) or, credit first, while its
organization's credit is used up. It is read by `GET /v1/tasks/{task}/queue` (`agent_hub.tasks.queue.session_states`),
by the attention refresh (`agent_hub.attention.store._INPUTS`, here through `PUT /v1/tasks/{task}/fields`) and by the
watchdog (`_WATCHED`, and `_locked` with `_due` for one session), each measured as in
`tests/platform/hub/supervision/test_supervision_timing.py`.

The volume is that of the monitor notices' timing test (`_seed`: 202,000 ended main sessions, 2,000 hosted orchestrator
tasks of other users) and beside it `PAUSED` main sessions on the measured device suspended for model quota, one per
such task, every second one with a waiting access order. The measured task's main session is suspended for model quota
with its wait lifted and holds a prompt older than the queue's `UNDELIVERED_AFTER`, so every measured call reads the
credit of its organization as well.

The watchdog also reads what a session requested (`WORKED_SQL`, and `NEWEST_SQL` with the locked row) and how far the
reports of its device run behind (`LAG_SQL`, over every open session of the device). For these its test adds
`OWN_OPERATIONS` operations of the measured session and `EACH_OPERATIONS` of each paused session of the device."""

from __future__ import annotations

import gc
import time
from collections.abc import Callable
from datetime import timedelta
from typing import Any
from uuid import UUID

import psycopg
import pytest

from agent_hub.failover import watchdog
from agent_hub.models import moves
from agent_hub.scheduler import load
from agent_hub.tasks import queue as task_queue
from tests.platform.hub.autofix.test_autofix_timing import BOUND_SECONDS, CALLS, WARM, figures, ok
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.failover.test_watchdog import placed_on
from tests.platform.hub.monitorops.test_notices_timing import SEEDED, _measure, _seed
from tests.platform.hub.operations.support import Ops
from tests.platform.hub.quiet import quiet

PAUSED = 2_000
PAUSED_SQL = (
    "INSERT INTO hub.session SELECT r.* FROM hub.session s, hub.task t,"
    " LATERAL jsonb_populate_record(NULL::hub.session, to_jsonb(s) || jsonb_build_object('id', gen_random_uuid(),"
    " 'task_id', t.id, 'device_id', %s::uuid, 'state', 'suspended', 'state_reason', 'model_quota_exhausted',"
    " 'created_at', s.created_at + interval '1 second')) r"
    " WHERE s.id = %s AND t.number > 100000 AND t.id <> %s"
)
"""A main session suspended for model quota on the measured device for each hosted orchestrator task of other users."""
ORDERS_SQL = (
    "INSERT INTO hub.session_access (session_id, seq, kind, source, key, wait, cause, applied, decided_at)"
    " SELECT s.id, 1, NULL, NULL, NULL, CASE WHEN row_number() OVER (ORDER BY s.id) %% 2 = 0"
    " THEN jsonb_build_object('until', '2026-12-19T23:00:00.000Z', 'dfx_choice', false) END, '{}', true, %s"
    " FROM hub.session s WHERE s.device_id = %s::uuid AND s.state = 'suspended'"
    " AND s.state_reason = 'model_quota_exhausted' ON CONFLICT (session_id) DO NOTHING"
)
"""The current access order of each of them, every second one without an access and still waiting."""
OWN_OPERATIONS, EACH_OPERATIONS = 20_000, 100
OPERATIONS_SQL = (
    "INSERT INTO hub.operation (id, org_id, wg_id, task_id, session_id, device_id, actor_id, type, state, created_at)"
    " SELECT gen_random_uuid(), s.org_id, s.wg_id, s.task_id, s.id, s.device_id, s.owner_id, 'github.comment',"
    " 'succeeded', %(now)s - make_interval(secs => g) FROM hub.session s,"
    " generate_series(1, CASE WHEN s.id = %(session)s THEN %(own)s ELSE %(each)s END) g"
    " WHERE s.device_id = %(device)s AND (s.id = %(session)s OR s.state_reason = 'model_quota_exhausted')"
)
"""The operations of the measured session, one a second back from now, and of every paused session of its device."""
REPORTED_AGO, LATE = timedelta(seconds=10), timedelta(seconds=20)
REPORTS_SQL = (
    "INSERT INTO hub.session_transition (session_id, seq, state, at, received_at, reported_by)"
    " SELECT s.id, 1, 'suspended', %(at)s, %(received)s, s.device_id FROM hub.session s"
    " WHERE s.device_id = %(device)s AND s.state_reason = 'model_quota_exhausted' AND s.id <> %(session)s"
)
"""The transition the device reported for each paused session, `REPORTED_AGO` ago and `LATE` after its device time, so
`LAG_SQL` reads the newest report of every open session of the device and finds a delay."""


class _Decided(Exception):
    """The watchdog's decision, raised out of the transaction so that it rolls back."""

    def __init__(self, due: bool) -> None:
        super().__init__()
        self.due = due


def _held_task(ops: Ops) -> tuple[str, str]:
    """The measured task: its main session suspended for model quota, the wait lifted, a follow-up prompt past
    `UNDELIVERED_AFTER`; `(task, session)`."""
    desk = ops.desk
    task, session = desk.started()
    device = placed_on(desk, session)
    desk.walk(session, "vm_assigning", "prompt_delivering", "working", "idle", device=device)
    until = desk.hub.clock() + timedelta(hours=1)
    desk.transition(session, "suspended", "model_quota_exhausted", device=device, wait=(until, False))
    event = desk.prompt_event(desk.scene.writer, task)
    ok(desk.scene.writer.browser.post(f"/v1/tasks/{task}/prompts", json={"event": event}))
    with desk.hub.pool.connection() as connection, connection.transaction():
        assert moves.wait(connection, UUID(session), None, False, desk.hub.clock())
    # the routes' clock (`tests/platform/hub/monitor/test_monitor._at`)
    ops.hub.app.state.hub.clock.advance(task_queue.UNDELIVERED_AFTER.total_seconds() + 1)
    desk.online(desk.scene.device)
    desk.online(desk.scene.other_device)
    return task, session


def _volume(ops: Ops, owner: psycopg.Connection[Any], seeded: str, session: str) -> None:
    """The `PAUSED` sessions and their orders on the measured session's device (module docstring)."""
    device = str(ops.desk.session(session)["device_id"])
    owner.execute("ALTER TABLE hub.session DISABLE TRIGGER session_agent_path")
    owner.execute(PAUSED_SQL, (device, seeded, ops.desk.session(session)["task_id"]))
    owner.execute("ALTER TABLE hub.session ENABLE TRIGGER session_agent_path")
    owner.execute(ORDERS_SQL, (ops.desk.hub.clock(), device))
    owner.execute("ANALYZE hub.session")
    owner.execute("ANALYZE hub.session_access")
    [(count,)] = ops.desk.rows(
        "SELECT count(*) FROM hub.session WHERE device_id = %s AND state_reason = 'model_quota_exhausted'", device
    )
    assert count >= PAUSED


def _operations(ops: Ops, owner: psycopg.Connection[Any], session: str) -> None:
    """The operations of the measured session and of the paused sessions of its device, and the late report of each
    paused session (module docstring). All of it goes through the test's own connection: it is the test's SQL, no
    statement of the hub (`tests/platform/hub/statement_budget.py`)."""
    device = str(ops.desk.session(session)["device_id"])
    now = ops.desk.hub.app.state.hub.clock()
    values = {"now": now, "session": session, "device": device, "own": OWN_OPERATIONS, "each": EACH_OPERATIONS}
    owner.execute(OPERATIONS_SQL, values)
    received = now - REPORTED_AGO
    # the trigger that keeps each session's order has its own test
    owner.execute("ALTER TABLE hub.session_transition DISABLE TRIGGER session_transition_active_at")
    owner.execute(REPORTS_SQL, {"at": received - LATE, "received": received, "device": device, "session": session})
    owner.execute("ALTER TABLE hub.session_transition ENABLE ALWAYS TRIGGER session_transition_active_at")
    owner.execute("ANALYZE hub.operation")
    owner.execute("ANALYZE hub.session_transition")
    counted = owner.execute(
        "SELECT count(*) FILTER (WHERE session_id = %(session)s), count(*) FILTER (WHERE session_id <> %(session)s)"
        " FROM hub.operation WHERE device_id = %(device)s",
        {"session": session, "device": device},
    ).fetchone()
    assert counted is not None
    assert counted[0] >= OWN_OPERATIONS
    assert counted[1] >= PAUSED * EACH_OPERATIONS
    reported = owner.execute(
        "SELECT count(*) FROM hub.session_transition WHERE received_at = %s AND reported_by = %s", (received, device)
    ).fetchone()
    assert reported is not None
    assert reported[0] >= PAUSED


@pytest.mark.timing
def test_the_queue_and_the_attention_of_a_held_task_stay_below_the_maximum(
    ops: Ops, owner: psycopg.Connection[Any], migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    seeded, _listed = _seed(ops, owner, monkeypatch)
    task, session = _held_task(ops)
    _volume(ops, owner, seeded, session)
    quiet(migrated_db, *(f"hub.{table}" for table in (*SEEDED, "session_access")))
    browser = ops.desk.scene.writer.browser
    [entry] = ok(browser.get(f"/v1/tasks/{task}/queue"))["prompts"]
    assert entry["undelivered"]["reason"] == "session_paused"
    statuses = ["todo", "inProgress"]

    def put() -> None:
        statuses.reverse()
        ok(browser.put(f"/v1/tasks/{task}/fields", json={"status": statuses[0]}))

    _measure(
        ops,
        monkeypatch,
        {
            "GET /v1/tasks/{task}/queue (held task)": (
                lambda: ok(browser.get(f"/v1/tasks/{task}/queue")),
                lambda: None,
            ),
            "PUT /v1/tasks/{task}/fields (status, held task)": (put, lambda: None),
        },
    )


@pytest.mark.timing
def test_the_statements_of_the_watchdog_stay_below_the_maximum(
    ops: Ops, owner: psycopg.Connection[Any], migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The watchdog is a job, no request, but its statements hold rows a request may wait for: its candidates
    (`_WATCHED`) and the locked read and decision of one held session (`_locked`, `_due`, rolled back). What it reads
    of a session's operations and of the reports of its device before any lock is measured with them: the newest
    operation since a moment (`worked_since`) and the delay of the device's reports (`report_lag`)."""
    seeded, _listed = _seed(ops, owner, monkeypatch)
    task, session = _held_task(ops)
    _volume(ops, owner, seeded, session)
    _operations(ops, owner, session)
    quiet(migrated_db, *(f"hub.{table}" for table in (*SEEDED, "session_access", "operation")))
    context = ops.desk.hub.app.state.hub
    now = context.clock()
    device = UUID(str(ops.desk.session(session)["device_id"]))
    since = now - timedelta(hours=1)
    params = (
        list(watchdog.MAX_SECONDS),
        list(watchdog.WAITING),
        list(watchdog.HOLDING_REASONS),
        now - timedelta(seconds=watchdog.PROMPT_SECONDS),
        load.online_after(now, context.config.device_online_seconds),
    )

    def watched(connection: Any) -> Any:
        return connection.execute(watchdog._WATCHED, params).fetchall()

    def decided(connection: Any) -> bool:
        """The locked read and decision, in a transaction rolled back (its row locks end with it)."""
        try:
            with connection.transaction():
                locked = watchdog._locked(connection, UUID(task), UUID(session), now)
                assert locked is not None
                raise _Decided(watchdog._due(connection, locked[0], locked[1], now))
        except _Decided as decision:
            return decision.due

    def worked(connection: Any) -> None:
        """The newest operation of the session since `since`: it has one a second for longer than that."""
        found = watchdog.worked_since(connection, UUID(session), "vm_ready", since, now)
        assert since < found <= now

    def lag(connection: Any) -> None:
        """The delay of the reports of a device with `PAUSED` open sessions, each with a late report."""
        assert watchdog.report_lag(connection, device, now) == LATE

    statements: dict[str, Callable[[Any], Any]] = {
        "watchdog _WATCHED (candidates)": watched,
        "watchdog _locked and _due (held session)": decided,
        "watchdog worked_since (session with operations)": worked,
        "watchdog report_lag (device with open sessions)": lag,
    }
    measured: dict[str, list[float]] = {}
    with ops.hub.pool.connection() as connection:
        for name, statement in statements.items():
            for _ in range(WARM):
                statement(connection)
            gc.collect()
            found = []
            for _ in range(CALLS):
                start = time.perf_counter()
                statement(connection)
                found.append(time.perf_counter() - start)
            measured[name] = found
    for name, durations in measured.items():
        print("ms max/p99/median", name, [round(value, 1) for value in figures(durations)])
    over = {name: [round(v * 1000, 1) for v in durations if v >= BOUND_SECONDS] for name, durations in measured.items()}
    assert not any(over.values()), {name: found for name, found in over.items() if found}
