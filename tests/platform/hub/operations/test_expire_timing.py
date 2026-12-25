"""U-HUB-operations (timing, ADR-1191 sections 2 and 3): the expiry job `operations.expire` beside `ROWS` operations.

Every audited write of the hub waits for the global audit lock, so each single search of the job and each single
transaction that holds the lock stays within 100 ms; the statement budget (`tests/platform/hub/statement_budget.py`)
holds every statement to it as well. The search reads the partial index `operation_unstarted`, never the table.

The seed is written by the database's superuser with `session_replication_role = replica`, so no trigger runs for it."""

from __future__ import annotations

import time
from datetime import timedelta
from types import SimpleNamespace
from typing import Any
from uuid import UUID

import psycopg
import pytest
from psycopg_pool import ConnectionPool

from agent_hub.operations import jobs
from tests.platform.hub import statement_budget
from tests.platform.hub.conftest import FIXED_NOW, HubDatabase, uuid7
from tests.platform.hub.quiet import quiet

BOUND = 0.1
"""ADR-1191 section 1: every single one within 100 ms."""
ROWS = 1_000_000
PASSES = 50
DUE = 95
"""Overdue operations of the last pass: more than one batch, the last one not full."""
WAITING = 50
"""Accepted operations that are not overdue."""

_TASK = (
    "INSERT INTO hub.task (id, org_id, wg_id, owner_id, state, created_at, state_at, last_activity_at, number,"
    " status_at, rank) VALUES (%s, %s, %s, %s, 'idle', %s, %s, %s, 1, %s, 'a')"
)
_SESSION = (
    "INSERT INTO hub.session (id, task_id, org_id, wg_id, owner_id, depth, state, created_at, active_at)"
    " VALUES (%s, %s, %s, %s, %s, 0, 'idle', %s, %s)"
)
_OPERATIONS = (
    "INSERT INTO hub.operation (id, task_id, session_id, org_id, wg_id, device_id, actor_id, type, state, created_at,"
    " decided_at)"
    " SELECT gen_random_uuid(), %(task)s, %(session)s, %(org)s, %(wg)s, %(owner)s, %(owner)s, 'github.comment',"
    " %(state)s, %(at)s - make_interval(secs => n), %(at)s - make_interval(secs => n)"
    " FROM generate_series(1, %(rows)s) AS n"
)


def _operations(database: HubDatabase, ids: dict[str, UUID], *groups: tuple[str, int, timedelta]) -> None:
    """`(state, rows, age)` operations of the task, one second apart."""
    with database.admin(autocommit=False) as admin, admin.transaction():
        admin.execute("SET LOCAL session_replication_role = replica")
        for state, rows, age in groups:
            admin.execute(_OPERATIONS, {**ids, "state": state, "rows": rows, "at": FIXED_NOW - age})


@pytest.fixture
def ids(migrated_db: HubDatabase) -> dict[str, UUID]:
    """A task with `ROWS` ended operations and `WAITING` accepted ones that are not overdue."""
    found = {name: uuid7() for name in ("org", "wg", "owner", "task", "session")}
    org, wg, owner, task, session = found.values()
    with statement_budget.fixture_setup("ids"):
        with migrated_db.admin(autocommit=False) as admin, admin.transaction():
            admin.execute("SET LOCAL session_replication_role = replica")
            admin.execute(
                "INSERT INTO hub.org (id, private, default_wg, created_by, created_at, log_head_seq, log_head_hash)"
                " VALUES (%s, false, %s, %s, %s, 0, '')",
                (org, wg, owner, FIXED_NOW),
            )
            admin.execute(
                "INSERT INTO hub.wg (id, org_id, is_default, created_seq) VALUES (%s, %s, true, 0)", (wg, org)
            )
            admin.execute(_TASK, (task, org, wg, owner, FIXED_NOW, FIXED_NOW, FIXED_NOW, FIXED_NOW))
            admin.execute(_SESSION, (session, task, org, wg, owner, FIXED_NOW, FIXED_NOW))
        _operations(migrated_db, found, ("succeeded", ROWS, timedelta(0)), ("accepted", WAITING, timedelta(0)))
    quiet(migrated_db, "hub.operation", "hub.task", "hub.session")
    return found


@pytest.mark.timing
def test_the_expiry_job_holds_no_one_up(
    migrated_db: HubDatabase,
    hub_pool: ConnectionPool[psycopg.Connection[Any]],
    ids: dict[str, UUID],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    figures: dict[str, list[float]] = {"_due": [], "_expire": []}

    def timed(name: str) -> None:
        call = getattr(jobs, name)

        def measured(*args: Any) -> Any:
            started = time.perf_counter()
            answer = call(*args)
            figures[name].append(time.perf_counter() - started)
            return answer

        monkeypatch.setattr(jobs, name, measured)

    timed("_due")
    timed("_expire")
    context = SimpleNamespace(clock=lambda: FIXED_NOW, pool=hub_pool)
    values = {**jobs._limits(FIXED_NOW), "skipped": [], "batch": jobs.BATCH}
    with hub_pool.connection() as connection:
        plan = "\n".join(str(row[0]) for row in connection.execute(f"EXPLAIN {jobs.DUE_SQL}", values).fetchall())
    assert "operation_unstarted" in plan, plan
    assert "Seq Scan" not in plan, plan

    for _ in range(PASSES):
        assert jobs.expire(context) == 0
    assert (len(figures["_due"]), len(figures["_expire"])) == (PASSES, 0)  # nothing due: no transaction with the lock

    _operations(migrated_db, ids, ("accepted", DUE, timedelta(hours=1)))
    assert jobs.expire(context) == DUE
    assert len(figures["_expire"]) == -(-DUE // jobs.BATCH)
    for name, seconds in figures.items():
        print(f"ADR-1191 {name}: {len(seconds)} calls, slowest {max(seconds) * 1000:.2f} ms")
    assert all(max(seconds) < BOUND for seconds in figures.values()), figures
