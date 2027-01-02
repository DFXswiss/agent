"""U-HUB-operations (timing, ADR-1191 sections 2 and 6): the searches of the jobs that look at resting tasks (ADR-4681)
are measured in every single run at a volume: both of `contexts.pulls_done` (`completion.pulls_ended` and
`delivered.candidates`, row `WORK pulls_done.candidates`) and the one of `supervision.todos` (`todos.candidates`, row
`WORK supervision_todos.candidates`).

Each asks its lookups by the task of every open task. Most run for few tasks or none, but the planner estimates them for
all, so at this volume the estimates of `delivered.candidates` and `todos.candidates` pass the server's thresholds for
JIT compilation, and compiling took longer than the search: 736 of 770 ms of the first one. The connections of the hub's
pool run without it (`agent_hub.db.pool.OPTIONS`), and the calls are measured on such a connection (`hub_pool`), each in
a transaction of its own, as in the jobs.

The rows of the response times alone judge the figures (ADR-3753). The volume: `OPEN` resting tasks and `CLOSED` closed
ones, each with a main session of two turns, `CHILDREN` subagents, `OPERATIONS` ended operations and an attention
record; `LINKS` ended pull requests of each open task, one of them still open for every third. The open tasks have the
reasons of `REASONS` in turn, every fifth an open to-do and a wake for it, every tenth a dropped to-do. A few changed
just now, each in one of the ways the searches know; the test names them.

The rows are written by the database's superuser with `session_replication_role = replica`, so no trigger runs for
them (history, not writes of the hub), as `test_step_wake_search_timing.py` seeds its rows."""

from __future__ import annotations

import time
from collections.abc import Callable
from functools import partial
from typing import Any
from uuid import UUID, uuid4

import psycopg
import pytest
from psycopg_pool import ConnectionPool

from agent_hub.supervision import todos
from agent_hub.supervision.jobs import SWEEP_LIMIT
from agent_hub.tasks import completion, delivered
from tests.platform.hub import statement_budget
from tests.platform.hub.conftest import FIXED_NOW, HubDatabase
from tests.platform.hub.measured import measured as figure
from tests.platform.hub.quiet import quiet

Pool = ConnectionPool[psycopg.Connection[Any]]
Read = Callable[[psycopg.Connection[Any]], list[UUID]]
DONE_WORK = "pulls_done.candidates"
TODOS_WORK = "supervision_todos.candidates"
"""The rows `WORK <name>` of the response times (`measured-work.csv`): each takes the slowest of its figures."""
TRIES = 20
OPEN = 3_000
CLOSED = 20_000
CHILDREN = 3
OPERATIONS = 10
LINKS = 3
REASONS = ("idle", "end_unchecked", completion.UNREAD, "files_unsaved", "files_unknown", "ended_early", "pull_unread")
"""The reasons of the records of the open tasks, in turn; the last one is none of a task at rest (`derive.RESTS`)."""
SEEDED = (
    "hub.task",
    "hub.session",
    "hub.session_transition",
    "hub.operation",
    "hub.task_attention",
    "hub.task_todo_item",
    "hub.task_supervision",
    "hub.pr_link",
    "hub.early_stop_event",
)

_RESTED = "(%(now)s::timestamptz - make_interval(secs => 930 + n * 120))"
"""SQL: when task `n` came to rest; the first two within the last minutes a pass still looks back to."""
_SEED = (
    "INSERT INTO hub.org (id, private, default_wg, created_by, created_at, log_head_seq, log_head_hash)"
    " VALUES (%(org)s, false, %(wg)s, %(owner)s, %(now)s, 0, '')",
    "INSERT INTO hub.wg (id, org_id, is_default, created_seq) VALUES (%(wg)s, %(org)s, true, 0)",
    "INSERT INTO hub.task (id, org_id, wg_id, owner_id, state, created_at, state_at, last_activity_at, number,"
    " status, status_at, rank, closed_at, open_todos)"
    " SELECT md5('task-' || n)::uuid, %(org)s, %(wg)s, %(owner)s,"
    f" CASE WHEN n <= %(open)s THEN 'idle' ELSE 'closed' END, {_RESTED} - interval '1 day', {_RESTED}, {_RESTED}, n,"
    f" CASE WHEN n <= %(open)s THEN 'inProgress' ELSE 'completed' END, {_RESTED}, 'a' || lpad(n::text, 8, '0') || 'i',"
    f" CASE WHEN n > %(open)s THEN {_RESTED} END, CASE WHEN n <= %(open)s AND n %% 5 = 0 THEN 1 ELSE 0 END"
    " FROM generate_series(1, %(all)s) AS n",
    "INSERT INTO hub.session (id, task_id, org_id, wg_id, owner_id, depth, state, created_at, active_at, ended_at)"
    " SELECT md5('main-' || n)::uuid, md5('task-' || n)::uuid, %(org)s, %(wg)s, %(owner)s, 0,"
    f" CASE WHEN n <= %(open)s THEN 'idle' ELSE 'stopped' END, {_RESTED} - interval '1 day', {_RESTED},"
    f" CASE WHEN n > %(open)s THEN {_RESTED} END FROM generate_series(1, %(all)s) AS n",
    "INSERT INTO hub.session (id, task_id, org_id, wg_id, owner_id, parent_session_id, depth, state, created_at,"
    " active_at, ended_at, agent_path)"
    " SELECT md5('child-' || n || '-' || k)::uuid, md5('task-' || n)::uuid, %(org)s, %(wg)s, %(owner)s,"
    f" md5('main-' || n)::uuid, 1, 'stopped', {_RESTED} - interval '1 hour', {_RESTED} - interval '30 minutes',"
    f" {_RESTED} - interval '30 minutes', k::text"
    " FROM generate_series(1, %(all)s) AS n CROSS JOIN generate_series(1, %(children)s) AS k",
    "INSERT INTO hub.session_transition (session_id, seq, state, at, received_at)"
    " SELECT md5('main-' || n)::uuid, k, CASE WHEN k %% 2 = 1 THEN 'working' ELSE 'idle' END,"
    f" {_RESTED} - make_interval(mins => 4 - k), {_RESTED} - make_interval(mins => 4 - k)"
    " FROM generate_series(1, %(all)s) AS n CROSS JOIN generate_series(1, 4) AS k",
    # of a task whose record waits for a wake the newest operation ended after the turn, for every tenth of them so
    # long ago that the wake is lost
    "INSERT INTO hub.operation (id, task_id, session_id, org_id, wg_id, device_id, actor_id, type, state, created_at,"
    " decided_at, finished_at)"
    " SELECT md5('operation-' || n || '-' || k)::uuid, md5('task-' || n)::uuid, md5('main-' || n)::uuid, %(org)s,"
    f" %(wg)s, %(owner)s, %(owner)s, 'github.comment', 'succeeded', {_RESTED} - make_interval(hours => k),"
    f" {_RESTED} - make_interval(hours => k), CASE WHEN k > 1 OR n > %(open)s OR n %% %(reasons)s <> 2"
    f" OR n %% 10 = 9 THEN {_RESTED} - make_interval(hours => k) ELSE %(now)s::timestamptz - interval '10 minutes' END"
    " FROM generate_series(1, %(all)s) AS n CROSS JOIN generate_series(1, %(operations)s) AS k",
    "INSERT INTO hub.task_attention (task_id, org_id, wg_id, owner_id, category, reason, since, seq, subagents_total,"
    " subagents_active, updated_at)"
    " SELECT md5('task-' || n)::uuid, %(org)s, %(wg)s, %(owner)s, CASE WHEN n > %(open)s OR n %% %(reasons)s = 0"
    " THEN 'done' ELSE 'blocked' END, CASE WHEN n > %(open)s THEN 'closed' ELSE"
    f" (%(names)s::text[])[1 + n %% %(reasons)s] END, {_RESTED}, 1, %(children)s, 0,"
    f" CASE WHEN n %% 100 = 1 THEN %(now)s::timestamptz - interval '1 minute' ELSE {_RESTED} END"
    " FROM generate_series(1, %(all)s) AS n",
    "INSERT INTO hub.task_todo_item (id, org_id, wg_id, task_id, position, origin, session_id, created_at, state,"
    " state_at, dropped_by)"
    " SELECT md5('todo-' || n)::uuid, %(org)s, %(wg)s, md5('task-' || n)::uuid, 1, 'session', md5('main-' || n)::uuid,"
    f" {_RESTED}, CASE WHEN n %% 5 = 0 THEN 'open' ELSE 'dropped' END,"
    f" CASE WHEN n %% 100 = 3 THEN %(now)s::timestamptz - interval '1 minute' ELSE {_RESTED} END,"
    " CASE WHEN n %% 5 <> 0 THEN %(owner)s::uuid END"
    " FROM generate_series(1, %(all)s) AS n WHERE (n %% 5 = 0 AND n <= %(open)s) OR n %% 10 = 3",
    "INSERT INTO hub.task_supervision (id, org_id, task_id, session_id, event, key, person_at, heads, at)"
    " SELECT md5('wake-' || n)::uuid, %(org)s, md5('task-' || n)::uuid, md5('main-' || n)::uuid, 'woken',"
    f""" repeat('e', 64), {_RESTED}, '[{{"todo": "one"}}]'::jsonb,"""
    f" CASE WHEN n %% 100 = 5 THEN %(now)s::timestamptz - interval '16 minutes' ELSE {_RESTED} END"
    " FROM generate_series(1, %(open)s) AS n WHERE n %% 5 = 0",
    "INSERT INTO hub.pr_link (wg_id, epoch, tag, task_id, session_id, created_at, outcome, outcome_at, outcome_seen_at)"
    " SELECT %(wg)s, 1, rpad(md5('tag-' || n || '-' || k), 42, 'x') || 'A', md5('task-' || n)::uuid,"
    f" md5('main-' || n)::uuid, {_RESTED}, CASE WHEN k > 1 OR n %% 3 > 0 THEN 'closed' END,"
    f" CASE WHEN k > 1 OR n %% 3 > 0 THEN {_RESTED} END, CASE WHEN k > 1 OR n %% 3 > 0 THEN {_RESTED} END"
    " FROM generate_series(1, %(open)s) AS n CROSS JOIN generate_series(1, %(links)s) AS k",
    "INSERT INTO hub.early_stop_event (id, case_id, org_id, wg_id, task_id, session_id, event, rule, cause, turn_at,"
    " turn_seq, device_id, at)"
    " SELECT md5('stop-' || n)::uuid, md5('stop-' || n)::uuid, %(org)s, %(wg)s, md5('task-' || n)::uuid,"
    f" md5('main-' || n)::uuid, 'found', 1, 'question', {_RESTED}, 4, %(owner)s, {_RESTED}"
    " FROM generate_series(1, %(all)s) AS n WHERE n %% %(reasons)s = 5",
)


def _v7() -> UUID:
    """A random UUID with the version digit of a UUIDv7."""
    raw = bytearray(uuid4().bytes)
    raw[6] = (raw[6] & 0x0F) | 0x70
    return UUID(bytes=bytes(raw))


def _seed(database: HubDatabase) -> None:
    """An organization with the volume of the module docstring."""
    values = {
        "org": _v7(),
        "wg": _v7(),
        "owner": _v7(),
        "now": FIXED_NOW,
        "open": OPEN,
        "all": OPEN + CLOSED,
        "children": CHILDREN,
        "operations": OPERATIONS,
        "links": LINKS,
        "names": list(REASONS),
        "reasons": len(REASONS),
    }
    with database.admin(autocommit=False) as admin, admin.transaction():
        admin.execute("SET LOCAL session_replication_role = replica")
        admin.execute("SET LOCAL agent_hub.restoring = 'on'")
        for statement in _SEED:
            admin.execute(statement, values)


@pytest.fixture
def seeded(migrated_db: HubDatabase) -> None:
    """`_seed` before the test's call as marked fixture setup (`tests/platform/hub/statement_budget.py`): its bulk
    inserts are the test's own SQL; then the seed's vacuum, analyze and checkpoint (`quiet`)."""
    with statement_budget.fixture_setup("seeded"):
        _seed(migrated_db)
    quiet(migrated_db, *SEEDED)


def _ended(connection: psycopg.Connection[Any]) -> list[UUID]:
    return completion.pulls_ended(connection, FIXED_NOW)


def _delivered(connection: psycopg.Connection[Any]) -> list[UUID]:
    return list(delivered.candidates(connection, FIXED_NOW))


def _todos(connection: psycopg.Connection[Any]) -> list[UUID]:
    return list(todos.candidates(connection, SWEEP_LIMIT, FIXED_NOW))


def _alone(connection: psycopg.Connection[Any], read: Read) -> list[UUID]:
    """`read` in a transaction of its own, as the jobs run it."""
    with connection.transaction():
        return read(connection)


def _slowest(call: Callable[[], object]) -> float:
    """The slowest of `TRIES` calls, each measured on its own (ADR-1191 section 2: every single call, no percentile)."""
    slowest = 0.0
    for _ in range(TRIES):
        started = time.perf_counter()
        call()
        slowest = max(slowest, time.perf_counter() - started)
    return slowest


READS: dict[str, tuple[str, Read]] = {
    "the ended pull requests": (DONE_WORK, _ended),
    "the delivered results": (DONE_WORK, _delivered),
    "the open to-dos": (TODOS_WORK, _todos),
}


@pytest.mark.timing
def test_the_searches_for_resting_tasks_are_measured_at_volume(hub_pool: Pool, seeded: None) -> None:
    with hub_pool.connection() as connection:
        connection.autocommit = True  # each read begins and ends its own transaction (`_alone`)
        numbers = {
            row[1]: row[0]
            for row in connection.execute(
                "SELECT n, md5('task-' || n)::uuid FROM generate_series(1, %s::int) AS n", (OPEN,)
            ).fetchall()
        }
        found = {numbers[task] for task in _alone(connection, _delivered)}
        # one of each way a task changed: it came to rest, its record, a to-do, and a wake that is lost
        assert {1, 2} <= found
        assert {101, 103, 9} <= found
        assert not [n for n in found if n % 5 == 0 or REASONS[n % len(REASONS)] == "pull_unread"]
        assert _alone(connection, _todos)
        for mode in ("force_custom_plan", "force_generic_plan"):
            connection.execute(f"SET plan_cache_mode = {mode}")
            try:
                for name, (work, read) in READS.items():
                    figure(work, _slowest(partial(_alone, connection, read)), f"{name}, {mode}")
            finally:
                connection.execute("RESET plan_cache_mode")
