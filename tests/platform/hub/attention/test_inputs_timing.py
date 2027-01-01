"""U-HUB-attention (timing, ADR-1191 sections 2 and 6): the read of the attention inputs (`agent_hub.attention.store.
read_inputs_all`, which every refresh of a task's record runs) answers within the maximum in every single run beside
`ROWS` links, as many watch rows of them and `ROWS` operations of another task, and its statement reads none of these
tables by a sequential scan (`scanned`).

On develop 57db10d its statement took 120.2 ms in the volume test of #1939, which seeds 1,000,000 links of one other
task: the task is a parameter of the correlated lookups, so the planner estimated every link to be the task's, expected
the first match at once and scanned all 1,000,000 links for a task that had none. Where a few tasks hold most links or
operations - an orchestrating task links hundreds of pull requests - the estimate is the same. The lookups now ask for
one row in the order of a partial index that leads with the task (`LINK_OPEN`, `_RUNNING`, `_NEWEST_WORKING`), so the
plan reads at most one index entry whatever the statistics say: measured with the planner's custom plan and with its
generic plan (`plan_cache_mode = force_generic_plan`, as a statement prepared by the pool may run).

The other task's rows are written by the database's superuser with `session_replication_role = replica`, so no
trigger runs for them (history, not writes of the hub), as `tests/platform/hub/volume/scene.py` copies its rows."""

from __future__ import annotations

import re
import time
from collections.abc import Callable
from datetime import UTC, datetime
from functools import partial
from typing import Any
from uuid import UUID, uuid4

import psycopg
import pytest
from psycopg_pool import ConnectionPool

from agent_hub.attention import pulls, store
from agent_hub.http import maximum
from tests.platform.hub import statement_budget
from tests.platform.hub.conftest import FIXED_NOW, HubDatabase
from tests.platform.hub.quiet import quiet

Pool = ConnectionPool[psycopg.Connection[Any]]
BOUND = maximum.DEFAULT_SECONDS
"""ADR-1191 section 1: every call within the maximum, each single one."""
TRIES = 20
ROWS = 1_000_000
"""Links and operations of the other task: the volume of #1939's test that found the overrun."""
RUNNING = 3
"""Running operations of the other task among its `ROWS`, so its own lookup finds one."""
SEEDED = ("hub.task", "hub.session", "hub.pr_link", "hub.pr_link_watch", "hub.operation")
SCANNED = ("pr_link", "pr_link_watch", "operation")
"""The tables that grow with every task's history: the statement's plan never holds a scan of one (`scanned`)."""


def _v7() -> UUID:
    """A random UUID with the version digit of a UUIDv7."""
    raw = bytearray(uuid4().bytes)
    raw[6] = (raw[6] & 0x0F) | 0x70
    return UUID(bytes=bytes(raw))


def scanned(plan: str) -> list[str]:
    """The tables of `SCANNED` a text plan reads by a sequential scan, compared by their whole names: `pr_link` is also
    the beginning of `pr_link_watch`."""
    read = set(re.findall(r"Seq Scan on (\w+)", plan))
    return [table for table in SCANNED if table in read]


_TASK = (
    "INSERT INTO hub.task (id, org_id, wg_id, owner_id, state, created_at, state_at, last_activity_at, number,"
    " status_at, rank) VALUES (%s, %s, %s, %s, 'idle', %s, %s, %s, %s, %s, 'a')"
)
_SESSION = (
    "INSERT INTO hub.session (id, task_id, org_id, wg_id, owner_id, depth, state, created_at, active_at)"
    " VALUES (%s, %s, %s, %s, %s, 0, 'idle', %s, %s)"
)
_LINKS = (
    "INSERT INTO hub.pr_link (wg_id, epoch, tag, task_id, session_id, created_at)"
    " SELECT %(wg)s, 1, rpad(md5('tag-' || n), 42, 'x') || 'A', %(task)s, %(session)s,"
    " %(now)s - make_interval(secs => n) FROM generate_series(1, %(rows)s) AS n"
)
_WATCHES = (
    "INSERT INTO hub.pr_link_watch (wg_id, epoch, tag, state, checked_at, polled_at)"
    " SELECT l.wg_id, l.epoch, l.tag, 'clean', %(now)s, %(now)s FROM hub.pr_link l"
)
"""The hub read each link of the other task as open: an empty table is scanned whatever the statement asks."""
_OPERATIONS = (
    "INSERT INTO hub.operation (id, task_id, session_id, org_id, wg_id, device_id, actor_id, type, state, created_at,"
    " decided_at)"
    " SELECT md5('op-' || n)::uuid, %(task)s, %(session)s, %(org)s, %(wg)s, %(owner)s, %(owner)s, 'github.comment',"
    " CASE WHEN n <= %(running)s THEN 'executing' WHEN n %% 3 = 0 THEN 'succeeded' ELSE 'failed' END,"
    " %(now)s - make_interval(secs => n), %(now)s - make_interval(secs => n) FROM generate_series(1, %(rows)s) AS n"
)


def _seed(database: HubDatabase) -> tuple[UUID, UUID]:
    """An organization with two idle tasks, each with its main session: the measured one without links or operations,
    the other with `ROWS` open links, a watch row of each, and `ROWS` operations, `RUNNING` of them running. The two
    task IDs."""
    org, wg, owner = _v7(), _v7(), _v7()
    measured, other = _v7(), _v7()
    sessions = {measured: _v7(), other: _v7()}
    with database.admin(autocommit=False) as admin, admin.transaction():
        admin.execute("SET LOCAL session_replication_role = replica")
        admin.execute(
            "INSERT INTO hub.org (id, private, default_wg, created_by, created_at, log_head_seq, log_head_hash)"
            " VALUES (%s, false, %s, %s, %s, 0, '')",
            (org, wg, owner, FIXED_NOW),
        )
        admin.execute("INSERT INTO hub.wg (id, org_id, is_default, created_seq) VALUES (%s, %s, true, 0)", (wg, org))
        for number, task in enumerate(sessions, start=1):
            admin.execute(_TASK, (task, org, wg, owner, FIXED_NOW, FIXED_NOW, FIXED_NOW, number, FIXED_NOW))
            admin.execute(_SESSION, (sessions[task], task, org, wg, owner, FIXED_NOW, FIXED_NOW))
        values = {
            "org": org,
            "wg": wg,
            "owner": owner,
            "task": other,
            "session": sessions[other],
            "now": FIXED_NOW,
            "rows": ROWS,
            "running": RUNNING,
        }
        admin.execute(_LINKS, values)
        admin.execute(_WATCHES, values)
        admin.execute(_OPERATIONS, values)
    return measured, other


@pytest.fixture
def seeded(migrated_db: HubDatabase) -> tuple[UUID, UUID]:
    """`_seed` before the test's call as marked fixture setup (`tests/platform/hub/statement_budget.py`): its bulk
    inserts are the test's own SQL; then the seed's vacuum, analyze and checkpoint (`quiet`)."""
    with statement_budget.fixture_setup("seeded"):
        found = _seed(migrated_db)
    quiet(migrated_db, *SEEDED)
    return found


def _slowest(call: Callable[[], object]) -> float:
    """The slowest of `TRIES` calls, each measured on its own (ADR-1191 section 2: every single call, no percentile)."""
    slowest = 0.0
    for _ in range(TRIES):
        started = time.perf_counter()
        call()
        slowest = max(slowest, time.perf_counter() - started)
    return slowest


def _rows(
    connection: psycopg.Connection[Any], query: str, tasks: list[UUID], now: datetime, *, prepare: bool
) -> list[Any]:
    """The answer of `_INPUTS_ALL` for `tasks`; with `prepare` as a prepared statement (its generic plan under
    `plan_cache_mode = force_generic_plan`)."""
    return connection.execute(query, {"tasks": tasks, "now": now}, prepare=prepare).fetchall()


def _lacks(connection: psycopg.Connection[Any], tasks: list[UUID]) -> dict[UUID, str]:
    return pulls.lacks_sent(connection, tasks, datetime.now(UTC))()


@pytest.mark.timing
def test_the_attention_inputs_read_no_other_tasks_links_or_operations(
    hub_pool: Pool, seeded: tuple[UUID, UUID]
) -> None:
    measured, other = seeded
    now = datetime.now(UTC)
    query, _params = store._inputs_query([measured], now)
    figures: dict[str, float] = {}
    with hub_pool.connection() as connection:
        connection.autocommit = True
        # the plan of the statement for the measured task: no scan of the other task's rows
        plan = "\n".join(
            str(row[0])
            for row in connection.execute(f"EXPLAIN (ANALYZE) {query}", {"tasks": [measured], "now": now}).fetchall()
        )
        assert not scanned(plan), plan
        assert "pr_link_task_open" in plan, plan
        assert "operation_task_running" in plan, plan
        # what the derivation finds: the other task's open link and running operation, none for the measured task
        reads = store.read_inputs_all(connection, [measured, other], now)
        # (no link of the other task is named, so nothing is known of its pull requests)
        assert (reads[measured].inputs.pull, reads[measured].inputs.operation_running) == (None, False)
        assert (reads[other].inputs.pull, reads[other].inputs.operation_running) == ("pull_unread", True)
        for name, tasks in (("measured", [measured]), ("other", [other]), ("both", [measured, other])):
            figures[f"read_inputs_all ({name})"] = _slowest(partial(store.read_inputs_all, connection, tasks, now))
            figures[f"_INPUTS_ALL ({name})"] = _slowest(partial(_rows, connection, query, tasks, now, prepare=False))
        # the generic plan, which knows no task: the same bound in every run
        connection.execute("SET plan_cache_mode = force_generic_plan")
        try:
            for name, tasks in (("measured", [measured]), ("other", [other])):
                figures[f"_INPUTS_ALL generic ({name})"] = _slowest(
                    partial(_rows, connection, query, tasks, now, prepare=True)
                )
            # the statement of the pull requests (`agent_hub.attention.pulls`), prepared by its repetition
            figures["lacks_sent generic (both)"] = _slowest(partial(_lacks, connection, [measured, other]))
        finally:
            connection.execute("RESET plan_cache_mode")
    print("\n".join(f"ADR-1191 {name}: {seconds * 1000:.2f} ms" for name, seconds in figures.items()))
    assert all(seconds < BOUND for seconds in figures.values()), figures
