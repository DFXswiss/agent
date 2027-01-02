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

A second scene (`_MERGED`) has idle tasks whose pull requests are all merged, so the same statement also asks whether
the hub is about to book them (`agent_hub.tasks.completion.closes_sql`) down to its last condition: the hub's own clean
reviews of each link and what a close may lose. Measured for one task and a batch of `BATCH`, with the custom and the
generic plan, among `PULLS` merged pull requests, nearly all of them of one other task.

Every measured call is a transaction of its own, as in the hub (`_alone`): the reads turn the JIT compilation off for
their transaction alone (`agent_hub.attention.pulls.NO_JIT`). In autocommit that setting ended before the statement it
is for, so the test measured about half a second of compilation the hub never does. That every reader of the hub has
such a transaction is held by `test_store.py`.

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
from tests.platform.hub import resting_sessions, statement_budget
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


BATCH = 20
"""The tasks of one batch of the jobs (`agent_hub.attention.jobs.BATCH`)."""
MERGED_LINKS = 10
"""The merged pull requests of each task of the second scene."""
PULLS = 50_000
"""The merged pull requests of the second scene; those beyond its tasks belong to one task of the history."""
MERGED_SEEDED = (
    "hub.task",
    "hub.session",
    "hub.session_transition",
    "hub.pr_link",
    "hub.pr_link_watch",
    "hub.merge_review",
    "hub.core_pull",
    "hub.core_pull_task",
)
MERGED_SCANNED = tuple(f"Seq Scan on {table.removeprefix('hub.')} " for table in MERGED_SEEDED[3:])
"""The tables with a row for each of the `PULLS`; the scene's few sessions and transitions fit on a page or two."""
_OF = f"CASE WHEN i <= {BATCH * MERGED_LINKS} THEN (i - 1) / {MERGED_LINKS} + 1 ELSE 0 END"
"""The number of the task that opened pull request `i`, 0 for the one of the history."""
_TAG = "rpad(md5('merged-tag-' || i), 42, 'x') || 'A'"
_MERGED = (
    "INSERT INTO hub.org (id, private, default_wg, created_by, created_at, log_head_seq, log_head_hash)"
    " VALUES (%(org)s, false, %(wg)s, %(owner)s, %(now)s, 0, '')",
    "INSERT INTO hub.wg (id, org_id, is_default, created_seq) VALUES (%(wg)s, %(org)s, true, 0)",
    "INSERT INTO hub.task (id, org_id, wg_id, owner_id, state, created_at, state_at, last_activity_at, number,"
    " status_at, rank) SELECT md5('merged-' || n)::uuid, %(org)s, %(wg)s, %(owner)s, 'idle', %(now)s, %(now)s, %(now)s,"
    f" n, %(now)s, 'a' FROM generate_series(1, {BATCH}) AS n",
    "INSERT INTO hub.session (id, task_id, org_id, wg_id, owner_id, depth, state, created_at, active_at,"
    " checked_turn_seq, worked_turn_seq)"
    " SELECT md5('merged-session-' || n)::uuid, md5('merged-' || n)::uuid, %(org)s, %(wg)s, %(owner)s, 0, 'idle',"
    f" %(now)s, %(now)s, 2, 2 FROM generate_series(1, {BATCH}) AS n",
    # the device's report of each rest follows from these transitions (`merged`)
    "INSERT INTO hub.session_transition (session_id, seq, state, at, received_at)"
    " SELECT md5('merged-session-' || n)::uuid, k, CASE WHEN k = 1 THEN 'working' ELSE 'idle' END, %(now)s, %(now)s"
    f" FROM generate_series(1, {BATCH}) AS n CROSS JOIN generate_series(1, 2) AS k",
    "INSERT INTO hub.core_repo (id, org_id, full_name, github_id, listed_at, reader, reconcile_seconds, coordinated)"
    " VALUES (%(repo)s, %(org)s, 'example-org/example-repo', 1001, %(now)s, 'ok', 60, true)",
    "INSERT INTO hub.core_pull (id, org_id, repo_id, number, title, author, draft, state, base, head, head_sha,"
    " created_at, updated_at, merged_at, closed_at, review1_count, review1_result, review1_on_head, review2_count,"
    " review2_result, review2_on_head, class, counted, merge_ready, release, read_at, written_by)"
    " SELECT md5('merged-pull-' || i)::uuid, %(org)s, %(repo)s, i, 'A change', 'someone', false, 'merged', 'develop',"
    " 'feature/x', lpad(to_hex(i), 40, '0'), %(now)s, %(now)s, %(now)s, %(now)s, 1, 'no_defect', true, 1, 'no_defect',"
    f" true, 'waiting', false, false, false, %(now)s, 'reconcile' FROM generate_series(1, {PULLS}) AS i",
    "INSERT INTO hub.core_pull_task (id, org_id, repo_id, number, task_id, role, source, operation_id, at)"
    f" SELECT md5('merged-tie-' || i)::uuid, %(org)s, %(repo)s, i, md5('merged-' || {_OF})::uuid, 'created',"
    f" 'operation', md5('merged-operation-' || i)::uuid, %(now)s FROM generate_series(1, {PULLS}) AS i",
    "INSERT INTO hub.pr_link (wg_id, epoch, tag, task_id, session_id, created_at, outcome, outcome_at, outcome_seen_at)"
    f" SELECT %(wg)s, 1, {_TAG}, md5('merged-' || {_OF})::uuid, md5('merged-session-' || {_OF})::uuid, %(now)s,"
    f" 'merged', %(now)s, %(now)s FROM generate_series(1, {PULLS}) AS i",
    "INSERT INTO hub.pr_link_watch (wg_id, epoch, tag, state, checked_at, polled_at, repo_id, number)"
    f" SELECT %(wg)s, 1, {_TAG}, 'merged', %(now)s, %(now)s, %(repo)s, i FROM generate_series(1, {PULLS}) AS i",
    # the hub booked each merge, and no device brought its review facts
    "INSERT INTO hub.merge_review (wg_id, epoch, tag, seq, at)"
    f" SELECT %(wg)s, 1, {_TAG}, 1, %(now)s FROM generate_series(1, {PULLS}) AS i",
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


@pytest.fixture
def merged(migrated_db: HubDatabase) -> list[UUID]:
    """`_MERGED` before the test's call as marked fixture setup, then its vacuum, analyze and checkpoint (`quiet`); the
    idle tasks. What the devices report of the resting sessions comes from the trigger every other hub scene has
    (`resting_sessions`), the only one that runs for these rows: the hub closes no task without that report
    (`agent_hub.tasks.pending.unsaved_sql`), and a scene with a copy of its columns misses the next one it needs."""
    values = {"org": _v7(), "wg": _v7(), "owner": _v7(), "repo": _v7(), "now": FIXED_NOW}
    with (
        statement_budget.fixture_setup("merged"),
        migrated_db.admin(autocommit=False) as admin,
        admin.transaction(),
    ):
        admin.execute(resting_sessions.FIXTURES)
        admin.execute("ALTER TABLE hub.session_transition ENABLE ALWAYS TRIGGER fixture_rest")
        admin.execute("SET LOCAL session_replication_role = replica")
        for statement in _MERGED:
            admin.execute(statement, values)
        tasks = [row[0] for row in admin.execute("SELECT id FROM hub.task ORDER BY id").fetchall()]
    quiet(migrated_db, *MERGED_SEEDED)
    return tasks


def _slowest(call: Callable[[], object]) -> float:
    """The slowest of `TRIES` calls, each measured on its own (ADR-1191 section 2: every single call, no percentile)."""
    slowest = 0.0
    for _ in range(TRIES):
        started = time.perf_counter()
        call()
        slowest = max(slowest, time.perf_counter() - started)
    return slowest


def _alone[T](connection: psycopg.Connection[Any], read: Callable[[], T]) -> T:
    """`read` in a transaction of its own, as every reader of the hub has one: a setting for the transaction alone
    (`pulls.NO_JIT`) then covers the statements after it."""
    with connection.transaction():
        return read()


def _inputs(connection: psycopg.Connection[Any], tasks: list[UUID], now: datetime) -> dict[UUID, store.Read]:
    return _alone(connection, partial(store.read_inputs_all, connection, tasks, now))


def _rows(
    connection: psycopg.Connection[Any], query: str, tasks: list[UUID], now: datetime, *, prepare: bool
) -> list[Any]:
    """The answer of `_INPUTS_ALL` for `tasks`, read as `store.read_inputs_all` reads it: after `pulls.NO_JIT`, in one
    transaction; with `prepare` as a prepared statement (its generic plan under
    `plan_cache_mode = force_generic_plan`)."""
    with connection.transaction():
        connection.execute(pulls.NO_JIT)
        return connection.execute(query, {"tasks": tasks, "now": now}, prepare=prepare).fetchall()


def _explained(connection: psycopg.Connection[Any], query: str, tasks: list[UUID], now: datetime) -> str:
    """The plan `_rows` runs for these values, with what ran; the server compiled nothing of it."""
    plan = "\n".join(str(row[0]) for row in _rows(connection, f"EXPLAIN (ANALYZE) {query}", tasks, now, prepare=False))
    assert "\nJIT:" not in plan, plan
    return plan


def _lacks(connection: psycopg.Connection[Any], tasks: list[UUID]) -> dict[UUID, str]:
    with connection.transaction():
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
        connection.autocommit = True  # each call begins and ends its own transaction (`_alone`)
        # the plan of the statement for the measured task: no scan of the other task's rows
        plan = _explained(connection, query, [measured], now)
        assert not scanned(plan), plan
        assert "pr_link_task_open" in plan, plan
        assert "operation_task_running" in plan, plan
        # what the derivation finds: the other task's open link and running operation, none for the measured task
        reads = _inputs(connection, [measured, other], now)
        # (no link of the other task is named, so nothing is known of its pull requests)
        assert (reads[measured].inputs.pull, reads[measured].inputs.operation_running) == (None, False)
        assert (reads[other].inputs.pull, reads[other].inputs.operation_running) == ("pull_unread", True)
        for name, tasks in (("measured", [measured]), ("other", [other]), ("both", [measured, other])):
            figures[f"read_inputs_all ({name})"] = _slowest(partial(_inputs, connection, tasks, now))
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


@pytest.mark.timing
def test_the_attention_inputs_of_tasks_the_hub_is_about_to_close(hub_pool: Pool, merged: list[UUID]) -> None:
    now = datetime.now(UTC)
    query, _params = store._inputs_query(merged, now)
    figures: dict[str, float] = {}
    with hub_pool.connection() as connection:
        connection.autocommit = True  # each call begins and ends its own transaction (`_alone`)
        # every condition of `closes_sql` was asked, down to the last: the hub books each of these tasks
        reads = _inputs(connection, merged, now)
        assert [reads[task].inputs.closes for task in merged] == [True] * BATCH
        for name, tasks in (("one", merged[:1]), ("batch", merged)):
            # the plan for these values; the generic plan below is held by its time alone
            plan = _explained(connection, query, tasks, now)
            assert not [scan for scan in MERGED_SCANNED if scan in f"{plan} "], f"{name}\n{plan}"
            figures[f"read_inputs_all ({name})"] = _slowest(partial(_inputs, connection, tasks, now))
            for mode in ("force_custom_plan", "force_generic_plan"):
                connection.execute(f"SET plan_cache_mode = {mode}")
                try:
                    read = partial(_rows, connection, query, tasks, now, prepare=True)
                    figures[f"_INPUTS_ALL {mode} ({name})"] = _slowest(read)
                finally:
                    connection.execute("RESET plan_cache_mode")
    print("\n".join(f"ADR-1191 about to close, {name}: {value * 1000:.2f} ms" for name, value in figures.items()))
    assert all(seconds < BOUND for seconds in figures.values()), figures
