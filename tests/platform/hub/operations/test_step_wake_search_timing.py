"""U-HUB-operations (timing, ADR-1191 sections 2 and 6): the reads the wakes of a task add (ADR-4685) are measured in
every single run at a volume beyond production's, and none scans a table that grows with the hub's history.

- `steps._missed_sql`, the search of the job `notifications.wake_steps` for the ends of subagents nobody told, once per
  pass: row `WORK step_wake.missed`. Measured with the stored cursor of an ordinary pass, with the look-back of the
  first pass ever, which has no stored cursor yet (a later process goes on from the stored one), and with a cursor that
  is `OUTAGE` old, as after a long stop of the hub.
- `steps._turn_read`, which the same job asks once before it gives up a wake: figures of the same row, for a step the
  session read in one of `AUDIT_EVERY` of `AUDITS` audit rows, each read failed, so it looks through all the rows it
  may.
- `steps.read_open`, which every read of a step asks that a device reports through its outbox: figures of the same row.
- `attention.store.read_inputs_all`, which every refresh of a task's record runs, for a main session with `WAKES`
  undelivered pings and for a batch of tasks: row `WORK step_wake.attention`.

The rows of the response times alone judge the figures (ADR-3753). The volume: `MAINS` resting main sessions, one every
`EVERY` seconds back from now, each with `CHILDREN` subagents whose ends it was told; every 50th reported its rest late.
`LOST` further ones rested before their subagent ended, on another device, and reported it hours later: their subagents
are what the search finds. Every second of those subagents was stopped after its parent had stopped `STOPS` others, so
the search reads all these stops before it finds it. `PINGS` pings are over, one in a hundred given up.

The rows are written by the database's superuser with `session_replication_role = replica`, so no ordinary trigger runs
for them (history, not writes of the hub), as `test_task_state_timing.py` seeds its rows, and as a restore writes them
(`agent_hub.restoring`): the trigger `session_active_at` runs all the same and would set `active_at`, which the search
goes by, to the creation of a session whose transitions are not written yet."""

from __future__ import annotations

import time
from collections.abc import Callable
from datetime import timedelta
from functools import partial
from typing import Any
from uuid import UUID, uuid4

import psycopg
import pytest
from psycopg_pool import ConnectionPool

from agent_hub.attention import pulls, store
from agent_hub.notifications import steps
from agent_hub.sessions.prompts import PLATFORM_TURN, TYPED_TURN
from tests.platform.hub import statement_budget
from tests.platform.hub.conftest import FIXED_NOW, HubDatabase
from tests.platform.hub.measured import measured as figure
from tests.platform.hub.quiet import quiet

Pool = ConnectionPool[psycopg.Connection[Any]]
MISSED_WORK = "step_wake.missed"
ATTENTION_WORK = "step_wake.attention"
"""The rows `WORK <name>` of the response times (`measured-work.csv`): each takes the slowest of its figures."""
TRIES = 20
MAINS = 20_000
EVERY = 100
CHILDREN = 5
LOST = steps.BATCH
"""Main sessions whose late report makes the search find their subagent: a full batch."""
STOPS = 500
"""Stops a lost main session carried out before its own subagent was stopped by something else."""
PINGS = 200_000
WAKES = 1_000
"""Undelivered pings of one resting main session, every second given up: far more than one task ever waited for."""
TASKS = 50
"""Tasks of one refresh of many records."""
OUTAGE = timedelta(hours=12)
AUDITS = 200_000
"""Audit rows, one in `AUDIT_EVERY` a read of `READ_STEP` by main session 3, whose last turn a prompt of the platform
began."""
AUDIT_EVERY = 100
"""The step has 2,000 reads, twice what the lookup may look through, scattered among those of other steps."""
READ_STEP = UUID("0193cccc-0000-7000-8000-000000000003")
SEEDED = (
    "hub.audit",
    "hub.task",
    "hub.session",
    "hub.session_transition",
    "hub.session_ping",
    "hub.operation",
    "hub.operation_transition",
)
SCANNED = ("Seq Scan on session_transition", "Seq Scan on session_ping", "Seq Scan on audit")
"""What the plans never hold: a scan of a table that grows with the hub's history."""

_RESTED = (
    "(%(now)s::timestamptz - make_interval(secs => 240 + CASE WHEN n <= %(mains)s THEN n * %(every)s"
    " ELSE n - %(mains)s END))"
)
"""SQL: when the hub heard of the newest rest of main session `n`; the lost ones follow after the told ones."""
_TASKS = (
    "INSERT INTO hub.task (id, org_id, wg_id, owner_id, state, created_at, state_at, last_activity_at, number,"
    " status_at, rank)"
    " SELECT md5('task-' || n)::uuid, %(org)s, %(wg)s, %(owner)s, 'idle', %(now)s, %(now)s, %(now)s, n, %(now)s,"
    " 'a' || lpad(n::text, 8, '0') || 'i' FROM generate_series(1, %(all)s) AS n"
)
_MAINS = (
    "INSERT INTO hub.session (id, task_id, org_id, wg_id, owner_id, device_id, depth, state, created_at, active_at)"
    " SELECT md5('main-' || n)::uuid, md5('task-' || n)::uuid, %(org)s, %(wg)s, %(owner)s, %(device)s, 0, 'idle',"
    f" {_RESTED} - interval '1 day', {_RESTED} FROM generate_series(1, %(all)s) AS n"
)
_MAIN_TURNS = (
    "INSERT INTO hub.session_transition (session_id, seq, state, at, received_at, reported_by, reason)"
    f" SELECT md5('main-' || n)::uuid, v.seq, v.state, {_RESTED} - make_interval(secs =>"
    f" CASE WHEN v.seq = 4 AND n %% 50 = 0 THEN 140 ELSE v.before END), {_RESTED} - make_interval(secs => v.before),"
    " %(device)s, CASE WHEN n = 3 AND v.seq = 3 THEN %(platform)s::text END"
    " FROM generate_series(1, %(mains)s) AS n CROSS JOIN"
    " (VALUES (1, 'working', 600), (2, 'idle', 300), (3, 'working', 150), (4, 'idle', 0)) AS v (seq, state, before)"
)
"""A told main session: it rested, its subagents ended, it worked again and rests. A prompt of the platform began the
last turn of main session 3; the reason is written with the row, since no transition is ever changed."""
_LOST_TURNS = (
    "INSERT INTO hub.session_transition (session_id, seq, state, at, received_at, reported_by)"
    f" SELECT md5('main-' || n)::uuid, v.seq, v.state, {_RESTED} - make_interval(secs => v.before),"
    f" {_RESTED} - make_interval(secs => v.heard), %(device)s"
    " FROM generate_series(%(mains)s + 1, %(all)s) AS n CROSS JOIN"
    " (VALUES (1, 'working', 14400, 14400), (2, 'idle', 10800, 0)) AS v (seq, state, before, heard)"
)
"""A lost one: it rested three hours before the hub heard of it, and its subagent ended in between."""
_CHILDREN = (
    "INSERT INTO hub.session (id, task_id, org_id, wg_id, owner_id, device_id, parent_session_id, depth, state,"
    " created_at, active_at, agent_path)"
    " SELECT md5('child-' || n || '-' || k)::uuid, md5('task-' || n)::uuid, %(org)s, %(wg)s, %(owner)s, %(other)s,"
    " md5('main-' || n)::uuid, 1, CASE WHEN n > %(mains)s AND n %% 2 = 0 THEN 'stopped' ELSE 'idle' END,"
    f" {_RESTED} - interval '1 day',"
    f" {_RESTED} - make_interval(secs => CASE WHEN n <= %(mains)s THEN 200 - k ELSE 7200 END), k::text"
    " FROM generate_series(1, %(all)s) AS n CROSS JOIN generate_series(1, %(children)s) AS k"
    " WHERE n <= %(mains)s OR k = 1"
)
_CHILD_TURNS = (
    "INSERT INTO hub.session_transition (session_id, seq, state, at, received_at, reported_by)"
    " SELECT c.id, v.seq, CASE WHEN v.seq = 1 THEN 'working' ELSE c.state END,"
    " c.active_at - make_interval(secs => v.before), c.active_at - make_interval(secs => v.before), c.device_id"
    " FROM hub.session c CROSS JOIN (VALUES (1, 250), (2, 0)) AS v (seq, before) WHERE c.parent_session_id IS NOT NULL"
)
_STOPS = (
    "INSERT INTO hub.operation (id, task_id, session_id, org_id, wg_id, device_id, actor_id, type, state, created_at,"
    " decided_at)"
    " SELECT md5('stop-' || n || '-' || k)::uuid, md5('task-' || n)::uuid, md5('main-' || n)::uuid, %(org)s, %(wg)s,"
    f" %(device)s, %(owner)s, 'subagent.stop', 'succeeded', {_RESTED} - make_interval(secs => 10800 + k * 5),"
    f" {_RESTED} - make_interval(secs => 10800 + k * 5)"
    " FROM generate_series(%(mains)s + 1, %(all)s) AS n CROSS JOIN generate_series(1, %(stops)s) AS k"
)
"""The stops of a lost main session, all from its last turn and over hours before its subagent was stopped."""
_STOP_TURNS = (
    "INSERT INTO hub.operation_transition (operation_id, seq, state, at)"
    " SELECT o.id, v.seq, v.state, o.created_at + make_interval(secs => v.after) FROM hub.operation o CROSS JOIN"
    " (VALUES (1, 'received', 0), (2, 'accepted', 0), (3, 'executing', 1), (4, 'succeeded', 3))"
    " AS v (seq, state, after) WHERE o.type = 'subagent.stop'"
)
_PINGS = (
    "INSERT INTO hub.session_ping (id, session_id, kind, level, ref, created_at, attempts, next_at, delivered_at,"
    " gave_up_at, gave_up_reason)"
    " SELECT md5('ping-' || n)::uuid, md5('main-' || 2 + n %% (%(mains)s - 1))::uuid,"
    " CASE WHEN n %% 2 = 0 THEN 'operation.finished' ELSE 'subagent.finished' END, NULL,"
    " md5('ended-' || n)::uuid::text, %(now)s - make_interval(secs => n), 1,"
    " CASE WHEN n %% 100 = 0 THEN 'infinity'::timestamptz END, CASE WHEN n %% 100 <> 0 THEN %(now)s::timestamptz END,"
    " CASE WHEN n %% 100 = 0 THEN %(now)s::timestamptz END, CASE WHEN n %% 100 = 0 THEN 'undelivered' END"
    " FROM generate_series(1, %(pings)s) AS n"
)
_WAKES = (
    "INSERT INTO hub.session_ping (id, session_id, kind, level, ref, created_at, attempts, next_at, gave_up_at,"
    " gave_up_reason)"
    " SELECT md5('wake-' || n)::uuid, md5('main-1')::uuid, 'operation.finished', NULL, md5('step-' || n)::uuid::text,"
    " %(now)s - make_interval(secs => n * 0.1), 1,"
    " CASE WHEN n %% 2 = 0 THEN 'infinity'::timestamptz ELSE %(now)s + interval '1 minute' END,"
    " CASE WHEN n %% 2 = 0 THEN %(now)s::timestamptz END, CASE WHEN n %% 2 = 0 THEN 'undelivered' END"
    " FROM generate_series(1, %(wakes)s) AS n"
)
_AUDITS = (
    "INSERT INTO hub.audit (seq, at, actor_kind, action, result, org_id, session_id, target_kind, target_id, prev_hash,"
    " hash)"
    " SELECT n, date_trunc('milliseconds', %(now)s - make_interval(secs => (%(audits)s - n) * 0.01)), 'session',"
    " 'read.session.get_operation', CASE WHEN n %% %(audit_every)s = 0 THEN 'failed' ELSE 'ok' END, %(org)s,"
    " md5('main-' || CASE WHEN n %% %(audit_every)s = 0 THEN 3 ELSE n END)::uuid, 'operation',"
    " CASE WHEN n %% %(audit_every)s = 0 THEN %(read_step)s ELSE md5('other-' || n)::uuid::text END,"
    " CASE WHEN n > 1 THEN repeat('0', 64) END,"
    " encode(sha256(('row-' || n)::bytea), 'hex') FROM generate_series(1, %(audits)s) AS n"
)
"""Failed reads of the step and reads of other ones: none proves the wake the lookup asks for."""
_IDS = "SELECT n, md5(%s::text || n)::uuid FROM generate_series(%s::int, %s::int) AS n ORDER BY n"


def _v7() -> UUID:
    """A random UUID with the version digit of a UUIDv7."""
    raw = bytearray(uuid4().bytes)
    raw[6] = (raw[6] & 0x0F) | 0x70
    return UUID(bytes=bytes(raw))


def _seed(database: HubDatabase) -> None:
    """An organization with the volume of the module docstring."""
    org, wg, owner = _v7(), _v7(), _v7()
    values = {
        "org": org,
        "wg": wg,
        "owner": owner,
        "device": _v7(),
        "other": _v7(),
        "now": FIXED_NOW,
        "mains": MAINS,
        "all": MAINS + LOST,
        "every": EVERY,
        "children": CHILDREN,
        "stops": STOPS,
        "pings": PINGS,
        "wakes": WAKES,
        "audits": AUDITS,
        "audit_every": AUDIT_EVERY,
        "read_step": str(READ_STEP),
        "platform": PLATFORM_TURN,
    }
    with database.admin(autocommit=False) as admin, admin.transaction():
        admin.execute("SET LOCAL session_replication_role = replica")
        admin.execute("SET LOCAL agent_hub.restoring = 'on'")
        admin.execute(
            "INSERT INTO hub.org (id, private, default_wg, created_by, created_at, log_head_seq, log_head_hash)"
            " VALUES (%s, false, %s, %s, %s, 0, '')",
            (org, wg, owner, FIXED_NOW),
        )
        admin.execute("INSERT INTO hub.wg (id, org_id, is_default, created_seq) VALUES (%s, %s, true, 0)", (wg, org))
        sessions = (_TASKS, _MAINS, _MAIN_TURNS, _LOST_TURNS, _CHILDREN, _CHILD_TURNS)
        for write in (*sessions, _STOPS, _STOP_TURNS, _PINGS, _WAKES, _AUDITS):
            admin.execute(write, values)


@pytest.fixture
def seeded(migrated_db: HubDatabase) -> None:
    """`_seed` before the test's call as marked fixture setup (`tests/platform/hub/statement_budget.py`): its bulk
    inserts are the test's own SQL; then the seed's vacuum, analyze and checkpoint (`quiet`)."""
    with statement_budget.fixture_setup("seeded"):
        _seed(migrated_db)
    quiet(migrated_db, *SEEDED)


def _slowest(call: Callable[[], object]) -> float:
    """The slowest of `TRIES` calls, each measured on its own (ADR-1191 section 2: every single call, no percentile)."""
    slowest = 0.0
    for _ in range(TRIES):
        started = time.perf_counter()
        call()
        slowest = max(slowest, time.perf_counter() - started)
    return slowest


def _since(age: timedelta) -> dict[str, Any]:
    """The parameters of the search whose last complete pass looked up to `age` before the end of this one."""
    to = FIXED_NOW - steps.MISSED_AFTER
    looked = to - age
    return {
        "looked": looked,
        "from": looked,
        "to": to,
        "late": steps.LATE,
        "typed": TYPED_TURN,
        "batch": steps.BATCH,
    }


def _found(connection: psycopg.Connection[Any], values: dict[str, Any], *, prepare: bool = False) -> set[UUID]:
    return {row[0] for row in connection.execute(steps._missed_sql(), values, prepare=prepare).fetchall()}


def _plan(connection: psycopg.Connection[Any], query: str, values: dict[str, Any]) -> str:
    return "\n".join(str(row[0]) for row in connection.execute(f"EXPLAIN (ANALYZE) {query}", values).fetchall())


def _ids(connection: psycopg.Connection[Any], name: str, first: int, last: int) -> list[UUID]:
    return [row[1] for row in connection.execute(_IDS, (name, first, last)).fetchall()]


@pytest.mark.timing
def test_the_search_for_missed_ends_at_volume(hub_pool: Pool, seeded: None) -> None:
    with hub_pool.connection() as connection:
        connection.autocommit = True
        first = MAINS + 1
        lost = connection.execute(
            "SELECT md5('child-' || n || '-1')::uuid FROM generate_series(%s::int, %s::int) AS n",
            (first, MAINS + LOST),
        ).fetchall()
        expected = {row[0] for row in lost}
        assert len(expected) == LOST
        passes: dict[str, tuple[timedelta, set[UUID]]] = {
            "an ordinary pass": (timedelta(seconds=30), set()),
            "the first pass ever, without a cursor": (steps.MISSED_WINDOW, expected),
            "a cursor twelve hours old": (OUTAGE, expected),
        }
        for name, (age, children) in passes.items():
            values = _since(age)
            plan = _plan(connection, steps._missed_sql(), values)
            assert not [scan for scan in SCANNED if scan in plan], plan
            if age <= steps.MISSED_WINDOW:  # for many hours the planner may join whole tables of sessions instead
                assert "session_child_active" in plan, plan
                assert "session_main_rested" in plan, plan
            assert _found(connection, values) == children, name
            figure(MISSED_WORK, _slowest(partial(_found, connection, values)), name)
        connection.execute("SET plan_cache_mode = force_generic_plan")
        try:
            for name, (age, _children) in passes.items():
                seconds = _slowest(partial(_found, connection, _since(age), prepare=True))
                figure(MISSED_WORK, seconds, f"{name}, generic")
        finally:
            connection.execute("RESET plan_cache_mode")


@pytest.mark.timing
def test_the_lookup_of_a_turn_before_a_wake_is_given_up_at_volume(hub_pool: Pool, seeded: None) -> None:
    with hub_pool.connection() as connection:
        connection.autocommit = True
        [session] = _ids(connection, "main-", 3, 3)
        [(org,)] = connection.execute("SELECT org_id FROM hub.session WHERE id = %s", (session,)).fetchall()
        step, written = str(READ_STEP), FIXED_NOW - timedelta(hours=1)
        values = steps._turn_params(org, session, steps.OPERATION, step, written)
        plan = _plan(connection, steps._TURN_SQL, values)
        assert not [scan for scan in SCANNED if scan in plan], plan
        assert "audit_org_target_action_newest" in plan, plan
        assert steps._turn_read(connection, org, session, steps.OPERATION, step, created=written) is False
        read = partial(steps._turn_read, connection, org, session, steps.OPERATION, step, created=written)
        figure(MISSED_WORK, _slowest(read), "the turn of a wake about to be given up")
        connection.execute("SET plan_cache_mode = force_generic_plan")
        try:
            generic = partial(connection.execute, steps._TURN_SQL, values, prepare=True)
            figure(MISSED_WORK, _slowest(lambda: generic().fetchall()), "the turn of a wake, generic")
        finally:
            connection.execute("RESET plan_cache_mode")


@pytest.mark.timing
def test_the_lookup_of_the_wake_a_read_proves_at_volume(hub_pool: Pool, seeded: None) -> None:
    """Every read of a step a device reports asks it: once for a step nobody waits for, once for one of many wakes."""
    with hub_pool.connection() as connection:
        connection.autocommit = True
        [session] = _ids(connection, "main-", 1, 1)
        [step] = _ids(connection, "step-", WAKES, WAKES)
        connection.execute(
            "UPDATE hub.session_ping SET created_at = %s WHERE ref = %s", (FIXED_NOW - timedelta(hours=2), str(step))
        )
        for name, ref, expected in (("no wake", str(_v7()), 0), ("one of many wakes", str(step), 1)):
            values = {"session": session, "kind": steps.OPERATION, "ref": ref, "late": steps.LATE}
            plan = _plan(connection, steps.READ_OPEN_SQL, values)
            assert not [scan for scan in SCANNED if scan in plan], plan
            read = partial(steps.read_open, connection, session, steps.OPERATION, ref)
            assert len(read()) == expected
            figure(MISSED_WORK, _slowest(read), f"the wake a read proves, {name}")
        # the reads of one push together, as its first read behind the audit lock asks for them
        reads = [(session, steps.OPERATION, ref) for ref in (str(step), *(str(_v7()) for _ in range(15)))]
        sessions, kinds, refs = (list(column) for column in zip(*reads, strict=True))
        values = {"sessions": sessions, "kinds": kinds, "refs": refs, "late": steps.LATE}
        plan = _plan(connection, steps.OPEN_READS_SQL, values)
        assert not [scan for scan in SCANNED if scan in plan], plan
        together = partial(steps.reads_open, connection, reads)
        assert {ref: len(found) for (_session, _kind, ref), found in together().items() if found} == {str(step): 1}
        figure(MISSED_WORK, _slowest(together), "the wakes the reads of a push prove")
        connection.execute("SET plan_cache_mode = force_generic_plan")
        try:
            generic = partial(connection.execute, steps.OPEN_READS_SQL, values, prepare=True)
            figure(MISSED_WORK, _slowest(lambda: generic().fetchall()), "the wakes the reads of a push prove, generic")
        finally:
            connection.execute("RESET plan_cache_mode")


def _inputs(connection: psycopg.Connection[Any], tasks: list[UUID]) -> dict[UUID, store.Read]:
    """The attention inputs of the tasks, read in a transaction of their own as every reader of the hub has one: the
    reads turn the JIT compilation off for their transaction alone (`pulls.NO_JIT`)."""
    with connection.transaction():
        return store.read_inputs_all(connection, tasks, FIXED_NOW)


def _generic_inputs(connection: psycopg.Connection[Any], query: str, values: dict[str, Any]) -> list[Any]:
    """The first query of `_inputs` as a prepared statement, in such a transaction as well."""
    with connection.transaction():
        connection.execute(pulls.NO_JIT)
        return connection.execute(query, values, prepare=True).fetchall()


@pytest.mark.timing
def test_the_attention_lookup_of_the_wakes_at_volume(hub_pool: Pool, seeded: None) -> None:
    with hub_pool.connection() as connection:
        connection.autocommit = True  # each read begins and ends its own transaction (`_inputs`)
        tasks = _ids(connection, "task-", 1, TASKS)
        query, values = store._inputs_query(tasks[:1], FIXED_NOW)
        with connection.transaction():
            connection.execute(pulls.NO_JIT)
            plan = _plan(connection, query, values)
        assert "\nJIT:" not in plan, plan
        assert not [scan for scan in SCANNED if scan in plan], plan
        assert "session_ping_undelivered" in plan, plan
        for name, asked in (("one task with many wakes", tasks[:1]), ("a batch of tasks", tasks)):
            assert set(_inputs(connection, asked)) == set(asked)
            figure(ATTENTION_WORK, _slowest(partial(_inputs, connection, asked)), name)
        connection.execute("SET plan_cache_mode = force_generic_plan")
        try:
            read = partial(_generic_inputs, connection, query, values)
            figure(ATTENTION_WORK, _slowest(read), "one task with many wakes, generic")
        finally:
            connection.execute("RESET plan_cache_mode")
