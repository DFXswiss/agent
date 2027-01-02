"""U-HUB-operations (timing, ADR-1191 sections 2 and 6): what makes the task states follow a device (ADR-4581) is
measured in every single run at a volume, and its statements read no table that grows with the hub's history by a
sequential scan.

- The search of the comparison of the job `operations.expire` (`jobs._lagging`), once per pass over the tasks that
  work, wait or are unknown and those with a running operation, in pages of `jobs.PAGE`: each statement of a page
  (`jobs.ACTIVE_SQL`, then the derivation of its tasks, `taskstate.outdated`), row `WORK taskstate.lagging`. The read of
  a page is measured for the first page and for the one after a task, each in its first call and repeated, with the
  plan for its values and with the generic one.
- `sessions.signals.DEVICE_TASKS`, the read of the subscriber of `device.presence` and `device.retired`: row
  `WORK taskstate.device_tasks`.
- The time a batch of ten tasks holds the global audit lock while their states are derived again (`settle_all`, ten
  times `refresh_task` with the task's frame and attention record): row `WORK taskstate.settle_batch`. Every audited
  writer of the hub waits for that time. The comparison itself sizes its parts by `jobs.HOLD_SECONDS`, up
  to ten tasks (`test_first_pass_timing.py` measures them).

The rows of the response times alone judge the figures (ADR-3753). The volume: `RUNNING` tasks with a running operation
of a resting session on one device, `LAGGING` of them stored `idle` against the derivation; `RESTING` further resting
tasks without one, `GONE` of them with a session on one of `RETIRED` retired devices, the sessions of `WOKEN` of them on
the device and being woken for the end of a step; `EMPTY` further retired devices and `IN_USE` further devices in use,
all without a session; `HISTORY` ended sessions that were once placed on the same device;
`ROWS` ended operations; `PINGS` pings that are over; for the last figure `OPEN` open waits of one task
(`_with_open_waits`).

The statements read the running operations by the partial index `operation_task_running`, the read of a device
also the open wakes (the partial index `session_ping_due`): the search never walks the resting tasks of the hub,
and the read of a device with a history never walks the sessions the device ever had (`session_device`).

The rows are written by the database's superuser with `session_replication_role = replica`, so no trigger runs for
them (history, not writes of the hub), as `tests/platform/hub/sessions/test_task_works_timing.py` seeds its rows."""

from __future__ import annotations

import time
from collections.abc import Callable
from functools import partial
from types import SimpleNamespace
from typing import Any
from uuid import UUID, uuid4

import psycopg
import pytest
from psycopg_pool import ConnectionPool

from agent_hub.audit.chain import wait_audit_lock
from agent_hub.operations import jobs
from agent_hub.sessions import signals as session_signals
from agent_hub.sessions.effects import Effects
from agent_hub.sessions.taskstate import HUB, outdated, settle_all
from tests.platform.hub import statement_budget
from tests.platform.hub.conftest import FIXED_NOW, HubDatabase
from tests.platform.hub.measured import measured as figure
from tests.platform.hub.quiet import quiet

Pool = ConnectionPool[psycopg.Connection[Any]]
LAGGING_WORK = "taskstate.lagging"
DEVICE_WORK = "taskstate.device_tasks"
BATCH_WORK = "taskstate.settle_batch"
"""The rows `WORK <name>` of the response times (`measured-work.csv`): each takes the slowest of its figures."""
TRIES = 20
RUNNING = 300
"""Tasks with a running operation of a resting session on the measured device."""
LAGGING = 60
"""Those of them stored `idle` although they work: six batches of ten."""
RESTING = 20_000
"""Resting tasks without a running operation, which the search must never walk."""
HISTORY = 50_000
"""Ended sessions once placed on the measured device, which the read of the device must never walk."""
ROWS = 200_000
"""Ended operations of the task of that history."""
OPEN = 1_000
"""Waits for a mail of one task, all requested after the operation by which it works: its state is decided from every
open operation, so the derivation reads them all."""
WOKEN = 200
"""Further resting tasks whose session on the measured device is being woken for the end of a step (ADR-4685)."""
RETIRED = 20
GONE = 1_000
"""Retired devices and the open sessions that rested on them, all stored as ended: each pass reads them and derives
none of their tasks."""
EMPTY = 300
IN_USE = 2_000
"""Further retired devices, each of which a read of a page looks up although it has no open session, and further devices
in use, which it passes over."""
PINGS = 200_000
"""Pings of the ended sessions of that history: all delivered but every hundredth, which the hub gave up."""
SEEDED = ("hub.task", "hub.session", "hub.operation", "hub.device", "hub.session_ping")
SCANNED = ("Seq Scan on operation", "Seq Scan on session", "Seq Scan on session_ping", "Seq Scan on task")
"""What the plans never hold: a scan of a table that grows with the hub's history."""


def _v7() -> UUID:
    """A random UUID with the version digit of a UUIDv7."""
    raw = bytearray(uuid4().bytes)
    raw[6] = (raw[6] & 0x0F) | 0x70
    return UUID(bytes=bytes(raw))


# every task has its own rank and number: the hub's own writes of the measured batch check them (`task_rank_unique`);
# a rank never ends in `0` (`task_rank_form`), hence the letter behind the number
_TASKS = (
    "INSERT INTO hub.task (id, org_id, wg_id, owner_id, state, created_at, state_at, last_activity_at, number,"
    " status_at, rank)"
    " SELECT md5('task-' || n)::uuid, %(org)s, %(wg)s, %(owner)s,"
    " CASE WHEN n > %(lagging)s AND n <= %(running)s THEN 'working' ELSE 'idle' END,"
    " %(now)s, %(now)s, %(now)s, n, %(now)s, 'a' || lpad(n::text, 8, '0') || 'i'"
    " FROM generate_series(1, %(tasks)s) AS n"
)
_MAINS = (
    "INSERT INTO hub.session (id, task_id, org_id, wg_id, owner_id, device_id, depth, state, created_at, active_at)"
    " SELECT md5('main-' || n)::uuid, md5('task-' || n)::uuid, %(org)s, %(wg)s, %(owner)s, %(device)s, 0, 'idle',"
    " %(now)s, %(now)s FROM generate_series(1, %(mains)s) AS n"
)
_WAKES = (
    "INSERT INTO hub.session_ping (id, session_id, kind, level, ref, created_at, attempts, next_at)"
    " SELECT md5('wake-' || n)::uuid, md5('main-' || n)::uuid, 'operation.finished', NULL,"
    " md5('step-' || n)::uuid::text, %(now)s, 1, %(now)s + make_interval(secs => n)"
    " FROM generate_series(%(running)s + 1, %(mains)s) AS n"
)
_PINGS = (
    "INSERT INTO hub.session_ping (id, session_id, kind, level, ref, created_at, attempts, next_at, delivered_at,"
    " gave_up_at, gave_up_reason)"
    " SELECT md5('ping-' || n)::uuid, md5('past-' || 1 + n %% %(history)s)::uuid, 'operation.finished', NULL,"
    " md5('ended-' || n)::uuid::text, %(now)s - make_interval(secs => n), 1,"
    " CASE WHEN n %% 100 = 0 THEN 'infinity'::timestamptz END, CASE WHEN n %% 100 <> 0 THEN %(now)s::timestamptz END,"
    " CASE WHEN n %% 100 = 0 THEN %(now)s::timestamptz END, CASE WHEN n %% 100 = 0 THEN 'undelivered' END"
    " FROM generate_series(1, %(pings)s) AS n"
)
_RUNNING = (
    "INSERT INTO hub.operation (id, task_id, session_id, org_id, wg_id, device_id, actor_id, type, state, created_at,"
    " decided_at)"
    " SELECT md5('run-' || n)::uuid, md5('task-' || n)::uuid, md5('main-' || n)::uuid, %(org)s, %(wg)s, %(device)s,"
    " %(owner)s, 'github.comment', 'executing',"
    " %(now)s - make_interval(secs => n), %(now)s - make_interval(secs => n) FROM generate_series(1, %(running)s) AS n"
)
_OPEN = (
    "INSERT INTO hub.operation (id, task_id, session_id, org_id, wg_id, device_id, actor_id, type, state, created_at,"
    " decided_at)"
    " SELECT md5('open-' || n)::uuid, s.task_id, s.id, s.org_id, s.wg_id, s.device_id,"
    " s.owner_id, 'mail.find', 'executing', %(now)s, %(now)s FROM hub.session s, generate_series(1, %(open)s) AS n"
    " WHERE s.id = md5('main-1')::uuid"
)
_HISTORY = (
    "INSERT INTO hub.session (id, task_id, org_id, wg_id, owner_id, device_id, parent_session_id, depth, state,"
    " created_at, active_at, agent_path)"
    " SELECT md5('past-' || n)::uuid, %(task)s, %(org)s, %(wg)s, %(owner)s, %(device)s, %(main)s, 1, 'stopped',"
    " %(now)s - make_interval(secs => n), %(now)s, n::text FROM generate_series(1, %(history)s) AS n"
)
_ENDED = (
    "INSERT INTO hub.operation (id, task_id, session_id, org_id, wg_id, device_id, actor_id, type, state, created_at,"
    " decided_at)"
    " SELECT md5('ended-' || n)::uuid, %(task)s, %(main)s, %(org)s, %(wg)s, %(device)s, %(owner)s, 'github.comment',"
    " CASE WHEN n %% 3 = 0 THEN 'succeeded' ELSE 'failed' END,"
    " %(now)s - make_interval(secs => n), %(now)s - make_interval(secs => n) FROM generate_series(1, %(rows)s) AS n"
)
_DEVICE = (
    "INSERT INTO hub.device (id, kind, kem_pub, sig_pub, state, enrolled_at, agent_version, os, arch, capacity,"
    " updated_at) VALUES (%s, 'platform', sha256(%s::bytea), sha256(%s::bytea), 'active', %s, '0.1.0', 'macos',"
    " 'arm64', '{}'::jsonb, %s)"
)


_RETIRED = (
    "INSERT INTO hub.device (id, kind, kem_pub, sig_pub, state, enrolled_at, agent_version, os, arch, capacity,"
    " updated_at, retired_at, retired_by, retire_reason)"
    " SELECT md5('gone-device-' || n)::uuid, 'platform', sha256(('gk' || n)::bytea), sha256(('gs' || n)::bytea),"
    " 'removed', %(now)s, '0.1.0', 'macos', 'arm64', '{}'::jsonb, %(now)s, %(now)s, %(owner)s, 'broken'"
    " FROM generate_series(0, %(retired)s + %(empty)s - 1) AS n"
)
_IN_USE = (
    "INSERT INTO hub.device (id, kind, kem_pub, sig_pub, state, enrolled_at, agent_version, os, arch, capacity,"
    " updated_at) SELECT md5('used-device-' || n)::uuid, 'platform', sha256(('uk' || n)::bytea),"
    " sha256(('us' || n)::bytea), 'active', %(now)s, '0.1.0', 'macos', 'arm64', '{}'::jsonb, %(now)s"
    " FROM generate_series(1, %(in_use)s) AS n"
)
_ON_RETIRED = (
    "INSERT INTO hub.session (id, task_id, org_id, wg_id, owner_id, device_id, depth, state, created_at, active_at,"
    " meaning) SELECT md5('gone-' || n)::uuid, md5('task-' || %(mains)s + n)::uuid, %(org)s, %(wg)s, %(owner)s,"
    " md5('gone-device-' || n %% %(retired)s)::uuid, 0, 'idle', %(now)s, %(now)s,"
    """ '{"kind": "end", "cause": null, "since": null}'::jsonb FROM generate_series(1, %(gone)s) AS n"""
)


def _seed(database: HubDatabase) -> tuple[UUID, UUID]:
    """An organization with the volume of the module docstring; the measured device, which is online, and another
    device without a session."""
    org, wg, owner, device, other = _v7(), _v7(), _v7(), _v7(), _v7()
    with database.admin(autocommit=False) as admin, admin.transaction():
        admin.execute("SET LOCAL session_replication_role = replica")
        admin.execute(
            "INSERT INTO hub.org (id, private, default_wg, created_by, created_at, log_head_seq, log_head_hash)"
            " VALUES (%s, false, %s, %s, %s, 0, '')",
            (org, wg, owner, FIXED_NOW),
        )
        admin.execute("INSERT INTO hub.wg (id, org_id, is_default, created_seq) VALUES (%s, %s, true, 0)", (wg, org))
        for name, each in (("k", device), ("o", other)):
            admin.execute(_DEVICE, (each, name.encode(), (name + "s").encode(), FIXED_NOW, FIXED_NOW))
        values = {"org": org, "wg": wg, "owner": owner, "device": device, "now": FIXED_NOW}
        counts = {
            "running": RUNNING,
            "lagging": LAGGING,
            "mains": RUNNING + WOKEN,
            "tasks": RUNNING + RESTING + 1,
            "retired": RETIRED,
            "gone": GONE,
            "empty": EMPTY,
            "in_use": IN_USE,
        }
        admin.execute(_TASKS, {**values, **counts})
        admin.execute(_MAINS, {**values, **counts})
        admin.execute(_RETIRED, {**values, **counts})
        admin.execute(_IN_USE, {**values, **counts})
        admin.execute(_ON_RETIRED, {**values, **counts})
        admin.execute(_WAKES, {**values, **counts})
        admin.execute(_PINGS, {**values, "history": HISTORY, "pings": PINGS})
        admin.execute(_RUNNING, {**values, **counts})
        # the last task holds the history: its main session, the ended sessions of the device and the ended operations
        past = admin.execute("SELECT md5('task-' || %s)::uuid", (RUNNING + RESTING + 1,)).fetchone()
        assert past is not None
        main = _v7()
        admin.execute(
            "INSERT INTO hub.session (id, task_id, org_id, wg_id, owner_id, device_id, depth, state, created_at,"
            " active_at) VALUES (%s, %s, %s, %s, %s, %s, 0, 'idle', %s, %s)",
            (main, past[0], org, wg, owner, device, FIXED_NOW, FIXED_NOW),
        )
        admin.execute(_HISTORY, {**values, "task": past[0], "main": main, "history": HISTORY})
        admin.execute(_ENDED, {**values, "task": past[0], "main": main, "rows": ROWS})
    return device, other


@pytest.fixture
def seeded(migrated_db: HubDatabase) -> tuple[UUID, UUID]:
    """`_seed` before the test's call as marked fixture setup (`tests/platform/hub/statement_budget.py`): its bulk
    inserts are the test's own SQL; then the seed's vacuum, analyze and checkpoint (`quiet`)."""
    with statement_budget.fixture_setup("seeded"):
        found = _seed(migrated_db)
    quiet(migrated_db, *SEEDED)
    return found


def _with_open_waits(database: HubDatabase) -> UUID:
    """The first task after `OPEN` waits were added to it: only once every other figure is taken, because their number
    would change the plans of the statements that start from the running operations of the whole hub."""
    setup = statement_budget.fixture_setup("open waits")
    with setup, database.admin(autocommit=False) as admin, admin.transaction():
        admin.execute("SET LOCAL session_replication_role = replica")
        admin.execute(_OPEN, {"open": OPEN, "now": FIXED_NOW})
    quiet(database, "hub.operation")
    with database.admin() as admin:
        found = admin.execute("SELECT md5('task-1')::uuid").fetchone()
    assert found is not None
    task: UUID = found[0]
    return task


def _slowest(call: Callable[[], object]) -> float:
    """The slowest of `TRIES` calls, each measured on its own (ADR-1191 section 2: every single call, no percentile)."""
    slowest = 0.0
    for _ in range(TRIES):
        started = time.perf_counter()
        call()
        slowest = max(slowest, time.perf_counter() - started)
    return slowest


def _page(connection: psycopg.Connection[Any], after: UUID | None = None) -> list[UUID]:
    """The page of the tasks the comparison derives after the task `after`, the first one without it, read as the job
    reads it."""
    return jobs._active(connection, after)


def _first_call(connection: psycopg.Connection[Any], after: UUID | None = None) -> tuple[float, list[UUID]]:
    """The seconds of one read of a page, and the page."""
    started = time.perf_counter()
    page = _page(connection, after)
    return time.perf_counter() - started, page


def _outdated(connection: psycopg.Connection[Any], page: list[UUID]) -> list[UUID]:
    return list(outdated(connection, page, FIXED_NOW))


def _lagging(pool: Pool) -> list[UUID]:
    """What the whole search of a pass finds."""
    return list(jobs._lagging(SimpleNamespace(pool=pool), FIXED_NOW))


def _device_tasks(connection: psycopg.Connection[Any], device: UUID, *, prepare: bool = False) -> list[UUID]:
    found = connection.execute(session_signals.DEVICE_TASKS, {"device": device}, prepare=prepare).fetchall()
    return [row[0] for row in found]


def _plan(connection: psycopg.Connection[Any], query: str, values: Any) -> str:
    return "\n".join(str(row[0]) for row in connection.execute(f"EXPLAIN (ANALYZE) {query}", values).fetchall())


def _check_plans(connection: psycopg.Connection[Any], device: UUID, other: UUID, middle: UUID) -> None:
    """The plans of the read of a page, the first one and the one after the task `middle`, and of the read of a device,
    `device` and `other` without a session: none walks a table that grows with the hub's history."""
    plans = {
        "ACTIVE_SQL": _plan(connection, jobs.ACTIVE_SQL, {"after": None, "page": jobs.PAGE}),
        "ACTIVE_SQL (after a task)": _plan(connection, jobs.ACTIVE_SQL, {"after": middle, "page": jobs.PAGE}),
        "DEVICE_TASKS": _plan(connection, session_signals.DEVICE_TASKS, {"device": device}),
        "DEVICE_TASKS (no session)": _plan(connection, session_signals.DEVICE_TASKS, {"device": other}),
    }
    for name, plan in plans.items():
        assert not [scan for scan in SCANNED if scan in plan], plan
        assert "operation_task_running" in plan, plan  # it starts from the running operations
        # and the read of a device from the open wakes, never from the pings of the hub's history
        active = name.startswith("ACTIVE_SQL")
        assert active or "session_ping_due" in plan, plan
        # the waits and the skipped meanings of resting tasks by their own index, never from every live session
        assert not active or "session_unsettled" in plan, plan
        # the sessions of the retired devices by the open ones of each device
        assert not active or "session_device_open" in plan, plan
        # never from the sessions the device ever had; a device without a session has none to walk, and there the
        # planner may read the empty range of `session_device` first
        assert name.endswith("(no session)") or "session_device " not in plan, plan


def _hold(pool: Pool, batch: list[UUID]) -> float:
    """The seconds a transaction that derives the tasks of `batch` again holds the audit lock, from the statement
    that takes it to the end of its commit; the lock is free when it is asked for, so the figure holds no wait."""
    effects = Effects()
    with pool.connection() as connection:
        with connection.transaction():
            started = time.perf_counter()
            wait_audit_lock(connection)
            corrected = settle_all(connection, batch, FIXED_NOW, HUB, effects)
        seconds = time.perf_counter() - started
    assert corrected == sorted(batch)  # every task of the batch was derived again: ten times `refresh_task`
    return seconds


@pytest.mark.timing
def test_the_statements_that_follow_a_device_and_a_batch_under_the_audit_lock_at_volume(
    hub_pool: Pool, migrated_db: HubDatabase, seeded: tuple[UUID, UUID]
) -> None:
    device, other = seeded
    lagging: dict[str, float] = {}
    of_device: dict[str, float] = {}
    holds: list[float] = []
    assert jobs.BATCH == session_signals.BATCH == 10
    with hub_pool.connection() as connection:
        connection.autocommit = True
        # before any other statement of the test reads these tables: what the first calls of a connection take
        lagging["a page, first call"], page = _first_call(connection)
        middle = page[-1]  # the job goes on after the last task of a page
        lagging["the page after a task, first call"], later = _first_call(connection, middle)
        assert len(page) == len(later) == jobs.PAGE
        assert max(page) < min(later)
        _check_plans(connection, device, other, middle)
        # what the statements find
        found = _lagging(hub_pool)
        assert len(found) == LAGGING
        assert found == sorted(found)
        assert len(_device_tasks(connection, device)) == RUNNING + WOKEN
        assert _device_tasks(connection, other) == []
        ((gone,),) = connection.execute("SELECT md5('gone-device-0')::uuid").fetchall()
        assert _device_tasks(connection, gone) == []  # its sessions are stored as ended
        lagging["a page"] = _slowest(partial(_page, connection))
        lagging["the page after a task"] = _slowest(partial(_page, connection, middle))
        lagging["the derivation of a page"] = _slowest(partial(_outdated, connection, page))
        of_device["the device"] = _slowest(partial(_device_tasks, connection, device))
        of_device["a device without a session"] = _slowest(partial(_device_tasks, connection, other))
        of_device["a retired device"] = _slowest(partial(_device_tasks, connection, gone))
        connection.execute("SET plan_cache_mode = force_generic_plan")
        try:
            # the calls before prepared the statement, so the setting holds for it
            lagging["a page, generic"] = _slowest(partial(_page, connection))
            lagging["the page after a task, generic"] = _slowest(partial(_page, connection, middle))
            assert (_page(connection), _page(connection, middle)) == (page, later)  # the plan changes no answer
            lagging["the derivation of a page, generic"] = _slowest(partial(_outdated, connection, page))
            of_device["the device, generic"] = _slowest(partial(_device_tasks, connection, device, prepare=True))
        finally:
            connection.execute("RESET plan_cache_mode")
        # batches of ten, each under the audit lock, until nothing lags any more
        stored = "SELECT count(*) FROM hub.task WHERE state = 'working'"
        assert connection.execute(stored).fetchall() == [(RUNNING - LAGGING,)]
        for start in range(0, LAGGING, jobs.BATCH):
            holds.append(_hold(hub_pool, found[start : start + jobs.BATCH]))
        assert _lagging(hub_pool) == []
        assert connection.execute(stored).fetchall() == [(RUNNING,)]
        lagging["the derivation of a page, nothing lags"] = _slowest(partial(_outdated, connection, page))
        busiest = _with_open_waits(migrated_db)
        assert _outdated(connection, [busiest]) == [busiest]  # its waits are not stored yet
        lagging["the derivation of a task with 1,000 open waits"] = _slowest(partial(_outdated, connection, [busiest]))
    # the rows `WORK taskstate.…` take the slowest figure each; no test judges them
    for name, seconds in lagging.items():
        figure(LAGGING_WORK, seconds, name)
    for name, seconds in of_device.items():
        figure(DEVICE_WORK, seconds, name)
    for number, seconds in enumerate(holds, start=1):
        figure(BATCH_WORK, seconds, f"batch {number} of ten tasks")
