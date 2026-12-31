"""U-HUB-sessions (timing, ADR-1191 sections 2 and 6): the two statements that decide whether a task works (ADR-4581)
are measured in every single run for a task with `SESSIONS` subagent sessions of `STEPS` transitions each, beside
`ROWS` operations of another task, and read no table by a sequential scan. The figures go to the row
`WORK taskstate.works` of the response times, which alone judges them (ADR-3753).

`taskstate._DERIVE` is the one statement `refresh_task` runs at every session transition: the main session, the parts of
the task that work, wait or are unknown (ADR-4759), and the stop by the model provider that holds it.
`taskstate._SETTLE` is the one statement a registration, a reported step and an expiry of an operation add: the task
row, locked, with what its state is derived from. Neither runs once per subagent: the sessions of the task are read
inside the statement.

The rows are written by the database's superuser with `session_replication_role = replica`, so no trigger runs for
them (history, not writes of the hub), as `tests/platform/hub/attention/test_inputs_timing.py` seeds its rows."""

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

from agent_hub.sessions import taskstate, work
from agent_hub.sessions.derive import TaskState
from tests.platform.hub import statement_budget
from tests.platform.hub.conftest import FIXED_NOW, HubDatabase
from tests.platform.hub.measured import measured as figure
from tests.platform.hub.quiet import quiet

Pool = ConnectionPool[psycopg.Connection[Any]]
WORK = "taskstate.works"
"""The row `WORK taskstate.works` of the response times (`measured-work.csv`): the slowest figure of this test."""
TRIES = 20
SESSIONS = 500
"""Subagent sessions of the measured task: far above the 100 waiting ones a device takes for one parent."""
STEPS = 40
"""Transitions of each session: twenty turns."""
ROWS = 200_000
"""Operations of the other task."""
RUNNING = 3
SEEDED = ("hub.task", "hub.session", "hub.session_transition", "hub.operation")
SCANNED = ("Seq Scan on operation", "Seq Scan on session_transition")
"""What the plans never hold: a scan of a table that grows with every task's history."""


def _v7() -> UUID:
    """A random UUID with the version digit of a UUIDv7."""
    raw = bytearray(uuid4().bytes)
    raw[6] = (raw[6] & 0x0F) | 0x70
    return UUID(bytes=bytes(raw))


_TASK = (
    "INSERT INTO hub.task (id, org_id, wg_id, owner_id, state, created_at, state_at, last_activity_at, number,"
    " status_at, rank) VALUES (%s, %s, %s, %s, 'idle', %s, %s, %s, %s, %s, 'a')"
)
_MAIN = (
    "INSERT INTO hub.session (id, task_id, org_id, wg_id, owner_id, depth, state, created_at, active_at)"
    " VALUES (%s, %s, %s, %s, %s, 0, 'idle', %s, %s)"
)
_CHILDREN = (
    "INSERT INTO hub.session (id, task_id, org_id, wg_id, owner_id, parent_session_id, depth, state, created_at,"
    " active_at, agent_path)"
    " SELECT md5('child-' || n)::uuid, %(task)s, %(org)s, %(wg)s, %(owner)s, %(main)s, 1,"
    " CASE WHEN n %% 3 = 0 THEN 'stopped' WHEN n %% 3 = 1 THEN 'idle' ELSE 'suspended' END,"
    " %(now)s + make_interval(secs => n), %(now)s, n::text FROM generate_series(1, %(sessions)s) AS n"
)
_STEPS = (
    "INSERT INTO hub.session_transition (session_id, seq, state, reason, at, received_at)"
    " SELECT s.id, n, CASE WHEN n %% 2 = 1 THEN 'working' ELSE 'idle' END,"
    " CASE WHEN n = %(steps)s AND s.id = %(stopped)s THEN 'model_rate_limit' END,"
    " %(now)s + make_interval(secs => n), %(now)s + make_interval(secs => n)"
    " FROM hub.session s, generate_series(1, %(steps)s) AS n WHERE s.task_id = %(task)s"
)
_OPERATIONS = (
    "INSERT INTO hub.operation (id, task_id, session_id, org_id, wg_id, device_id, actor_id, type, state, created_at,"
    " decided_at)"
    " SELECT md5('op-' || n)::uuid, %(task)s, %(session)s, %(org)s, %(wg)s, %(owner)s, %(owner)s, 'github.comment',"
    " CASE WHEN n <= %(running)s THEN 'executing' WHEN n %% 3 = 0 THEN 'succeeded' ELSE 'failed' END,"
    " %(now)s - make_interval(secs => n), %(now)s - make_interval(secs => n) FROM generate_series(1, %(rows)s) AS n"
)


_DEVICE = (
    "INSERT INTO hub.device (id, kind, kem_pub, sig_pub, state, enrolled_at, agent_version, os, arch, capacity,"
    " updated_at, offline_since) VALUES (%s, 'platform', sha256('k'::bytea), sha256('s'::bytea), 'active', %s, '0.1.0',"
    " 'macos', 'arm64', '{}'::jsonb, %s, %s)"
)
_AWAY = (
    "INSERT INTO hub.operation (id, task_id, session_id, org_id, wg_id, device_id, actor_id, type, state, created_at,"
    " decided_at)"
    " SELECT md5('away-' || n)::uuid, %(task)s, %(session)s, %(org)s, %(wg)s, %(owner)s, %(owner)s, 'github.comment',"
    " 'executing', %(now)s - make_interval(secs => n), %(now)s - make_interval(secs => n)"
    " FROM generate_series(1, %(away)s) AS n"
)
AWAY = 200
"""Running operations of the third task, all of a resting session on a device that is offline: the statement reads
the newest of them with their session and their device."""


def _seed(database: HubDatabase) -> tuple[UUID, UUID, UUID]:
    """An organization with three idle tasks: the measured one with its main session and `SESSIONS` resting or ended
    subagents of `STEPS` transitions each, one of which the model provider stopped; the other with `ROWS` operations,
    `RUNNING` of them running; the third with `AWAY` running operations of a session on an offline device. The three
    task IDs."""
    org, wg, owner = _v7(), _v7(), _v7()
    measured, other, away = _v7(), _v7(), _v7()
    mains = {measured: _v7(), other: _v7(), away: _v7()}
    device = _v7()
    with database.admin(autocommit=False) as admin, admin.transaction():
        admin.execute("SET LOCAL session_replication_role = replica")
        admin.execute(
            "INSERT INTO hub.org (id, private, default_wg, created_by, created_at, log_head_seq, log_head_hash)"
            " VALUES (%s, false, %s, %s, %s, 0, '')",
            (org, wg, owner, FIXED_NOW),
        )
        admin.execute("INSERT INTO hub.wg (id, org_id, is_default, created_seq) VALUES (%s, %s, true, 0)", (wg, org))
        for number, task in enumerate(mains, start=1):
            admin.execute(_TASK, (task, org, wg, owner, FIXED_NOW, FIXED_NOW, FIXED_NOW, number, FIXED_NOW))
            admin.execute(_MAIN, (mains[task], task, org, wg, owner, FIXED_NOW, FIXED_NOW))
        values = {"org": org, "wg": wg, "owner": owner, "now": FIXED_NOW}
        admin.execute(_CHILDREN, {**values, "task": measured, "main": mains[measured], "sessions": SESSIONS})
        # the subagent `child-1` is idle (1 % 3 = 1): its newest transition is the stop
        stopped = admin.execute("SELECT md5('child-1')::uuid").fetchone()
        assert stopped is not None
        admin.execute(_STEPS, {**values, "task": measured, "steps": STEPS, "stopped": stopped[0]})
        admin.execute(_OPERATIONS, {**values, "task": other, "session": mains[other], "rows": ROWS, "running": RUNNING})
        admin.execute(_DEVICE, (device, FIXED_NOW, FIXED_NOW, FIXED_NOW))
        admin.execute("UPDATE hub.session SET device_id = %s WHERE id = %s", (device, mains[away]))
        admin.execute(_AWAY, {**values, "task": away, "session": mains[away], "away": AWAY})
    return measured, other, away


@pytest.fixture
def seeded(migrated_db: HubDatabase) -> tuple[UUID, UUID, UUID]:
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


def _derive(connection: psycopg.Connection[Any], task: UUID, *, prepare: bool = False) -> Any:
    return connection.execute(taskstate._DERIVE, {"task": task}, prepare=prepare).fetchone()


def _settle(connection: psycopg.Connection[Any], tasks: list[UUID], *, prepare: bool = False) -> list[Any]:
    return connection.execute(taskstate._SETTLE, (sorted(tasks),), prepare=prepare).fetchall()


def _row(task: UUID) -> taskstate.TaskRow:
    return taskstate.TaskRow(task, task, task, task, "idle", None)


def _plan(connection: psycopg.Connection[Any], query: str, values: Any) -> str:
    return "\n".join(str(row[0]) for row in connection.execute(f"EXPLAIN (ANALYZE) {query}", values).fetchall())


@pytest.mark.timing
def test_whether_a_task_works_is_one_bounded_statement_for_many_sessions(
    hub_pool: Pool, seeded: tuple[UUID, UUID, UUID]
) -> None:
    measured, other, away = seeded
    figures: dict[str, float] = {}
    with hub_pool.connection() as connection:
        connection.autocommit = True
        for plan in (
            _plan(connection, taskstate._DERIVE, {"task": measured}),
            _plan(connection, taskstate._DERIVE, {"task": other}),
            _plan(connection, taskstate._SETTLE, ([measured, other],)),
            _plan(connection, taskstate._DERIVE, {"task": away}),
        ):
            assert not [scan for scan in SCANNED if scan in plan], plan
        # what the statements find: the measured task rests with the stop of its subagent, the other one works, and the
        # third one is unknown with its device
        now = FIXED_NOW + timedelta(hours=1)
        found = {
            name: taskstate._derived(connection, _row(task), _derive(connection, task), now)
            for name, task in (("measured", measured), ("other", other), ("away", away))
        }
        assert found["measured"].state.reason == "model_rate_limit"
        assert (found["measured"].state.state, found["measured"].waits) == ("idle", [])
        assert (found["other"].state, found["other"].waits) == (TaskState("working"), [])
        assert found["away"].state == TaskState("unknown", "device_silent", FIXED_NOW)
        assert len(found["away"].waits) == work.WAITS_MAX
        assert [row[0] for row in _settle(connection, [measured, other])] == sorted([measured, other])
        # the stop is the newest transition of a resting session: a subagent that worked on after it holds none
        assert STEPS % 2 == 0
        for name, task in (("many sessions", measured), ("many operations", other)):
            figures[f"_DERIVE ({name})"] = _slowest(partial(_derive, connection, task))
            figures[f"_SETTLE ({name})"] = _slowest(partial(_settle, connection, [task]))
        figures["_SETTLE (both)"] = _slowest(partial(_settle, connection, [measured, other]))
        # the generic plan, which knows no task: the same bound in every run
        connection.execute("SET plan_cache_mode = force_generic_plan")
        try:
            for name, task in (("many sessions", measured), ("many operations", other), ("device away", away)):
                figures[f"_DERIVE generic ({name})"] = _slowest(partial(_derive, connection, task, prepare=True))
                figures[f"_SETTLE generic ({name})"] = _slowest(partial(_settle, connection, [task], prepare=True))
        finally:
            connection.execute("RESET plan_cache_mode")
    for name, seconds in figures.items():  # the row `WORK taskstate.works` takes the slowest; no test judges it
        figure(WORK, seconds, name)
