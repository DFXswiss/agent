"""U-HUB-operations (ADR-1191 sections 2 and 3): the expiry job `operations.expire` beside `ROWS` operations.

Every audited write of the hub waits for the global audit lock, so each single search of the job and each single
transaction that holds the lock stays within the maximum; the statement budget
(`tests/platform/hub/statement_budget.py`) holds every statement to it as well. The searches read the partial indexes
`operation_unstarted` and `operation_executing`, never the table.
The test marked `timing` holds the bound; the test of every run (ADR-3753) proves the search, the transactions and
their number beside `PLANNED_ROWS` operations and judges no time.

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

from agent_hub.http import maximum
from agent_hub.operations import jobs, waiting
from tests.platform.hub import statement_budget
from tests.platform.hub.conftest import FIXED_NOW, HubDatabase, uuid7
from tests.platform.hub.quiet import quiet

BOUND = maximum.DEFAULT_SECONDS
"""ADR-1191 section 1: every single one within the maximum."""
ROWS = 1_000_000
PLANNED_ROWS = 20_000
"""Ended operations in the test of every run: enough that the planner takes the index as beside `ROWS`."""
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
    # an ID of version 7: the audit row of the wake names the ended step (ADR-4685)
    " SELECT overlay(gen_random_uuid()::text placing '7' from 15 for 1)::uuid, %(task)s, %(session)s, %(org)s,"
    " %(wg)s, %(owner)s, %(owner)s, 'github.comment', %(state)s, %(at)s - make_interval(secs => n),"
    " %(at)s - make_interval(secs => n)"
    " FROM generate_series(1, %(rows)s) AS n"
)


def _operations(database: HubDatabase, ids: dict[str, UUID], *groups: tuple[str, int, timedelta]) -> None:
    """`(state, rows, age)` operations of the task, one second apart."""
    with database.admin(autocommit=False) as admin, admin.transaction():
        admin.execute("SET LOCAL session_replication_role = replica")
        for state, rows, age in groups:
            admin.execute(_OPERATIONS, {**ids, "state": state, "rows": rows, "at": FIXED_NOW - age})


def _scene(database: HubDatabase, rows: int) -> dict[str, UUID]:
    """A task with `rows` ended operations and `WAITING` accepted ones that are not overdue."""
    found = {name: uuid7() for name in ("org", "wg", "owner", "task", "session")}
    org, wg, owner, task, session = found.values()
    with statement_budget.fixture_setup("ids"):
        with database.admin(autocommit=False) as admin, admin.transaction():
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
        _operations(database, found, ("succeeded", rows, timedelta(0)), ("accepted", WAITING, timedelta(0)))
    quiet(database, "hub.operation", "hub.task", "hub.session")
    return found


@pytest.fixture
def ids(migrated_db: HubDatabase) -> dict[str, UUID]:
    """The scene the bound is measured on."""
    return _scene(migrated_db, ROWS)


@pytest.fixture
def planned_ids(migrated_db: HubDatabase) -> dict[str, UUID]:
    """The scene of the test of every run."""
    return _scene(migrated_db, PLANNED_ROWS)


def _expired(
    database: HubDatabase,
    pool: ConnectionPool[psycopg.Connection[Any]],
    ids: dict[str, UUID],
    monkeypatch: pytest.MonkeyPatch,
    passes: int,
) -> dict[str, list[float]]:
    """The search by its index, `passes` passes that find nothing and one that ends `DUE` operations in as many
    transactions as they fill; the seconds of each search and of each transaction."""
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
    context = SimpleNamespace(clock=lambda: FIXED_NOW, pool=pool)
    values = {**jobs._limits(FIXED_NOW), "skipped": [], "batch": jobs.BATCH, "since": FIXED_NOW}
    # the job `operations.waiting` reads the waiting operations by the same index
    unstarted = (jobs.DUE_SQL, waiting.WAITING_SQL, waiting.COMING_SQL)
    with pool.connection() as connection:
        for sql in (*unstarted, jobs.LOST_DUE_SQL):
            index = "operation_unstarted" if sql in unstarted else "operation_executing"
            plan = "\n".join(str(row[0]) for row in connection.execute(f"EXPLAIN {sql}", values).fetchall())
            assert index in plan, plan
            assert "Seq Scan on operation" not in plan, plan

    for _ in range(passes):
        assert jobs.expire(context) == 0
    assert (len(figures["_due"]), len(figures["_expire"])) == (passes, 0)  # nothing due: no transaction with the lock

    _operations(database, ids, ("accepted", DUE, timedelta(hours=1)))
    assert jobs.expire(context) == DUE
    assert len(figures["_expire"]) == -(-DUE // jobs.BATCH)
    return figures


def test_the_expiry_job_searches_by_its_index_and_takes_the_lock_once_per_batch(
    migrated_db: HubDatabase,
    hub_pool: ConnectionPool[psycopg.Connection[Any]],
    planned_ids: dict[str, UUID],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _expired(migrated_db, hub_pool, planned_ids, monkeypatch, passes=1)


@pytest.mark.timing
def test_the_expiry_job_holds_no_one_up(
    migrated_db: HubDatabase,
    hub_pool: ConnectionPool[psycopg.Connection[Any]],
    ids: dict[str, UUID],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    figures = _expired(migrated_db, hub_pool, ids, monkeypatch, PASSES)
    for name, seconds in figures.items():
        print(f"ADR-1191 {name}: {len(seconds)} calls, slowest {max(seconds) * 1000:.2f} ms")
    assert all(max(seconds) < BOUND for seconds in figures.values()), figures
