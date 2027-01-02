"""U-HUB-sessions (timing, ADR-1191 sections 2 and 6): the reads of the job `sessions.end_finished`
(`agent_hub.sessions.finished`) are measured in every single run at a volume beyond production's, and none scans a table
that grows with the hub's history.

- `finished._RESTING`, the next resting subagents after the cursor, once per pass;
- `finished._FINISHED`, the judgement of a batch, once per pass, and of one subagent, once more under the locks before
  each end;
- `finished._NOTED`, the resting subagents an event names: one, those of a main session and those of a device;
- `finished._ENDING`, the one statement an instruction's registration adds (`finished.refuse_instruct`).

All are figures of the row `WORK sessions.end_finished`, and the rows of the response times alone judge them
(ADR-3753). The volume: `MAINS` working main sessions with `CHILDREN` subagents each, one of them resting with its job
done and the others ended; `OPERATIONS` ended operations of each main session, one in `INSTRUCT_EVERY` an instruction to
a subagent, and `RUNNING` that run; of each resting subagent `OWN_OPERATIONS` ended operations and `BELOW` ended
subagents of its own, all older than the bound, so each question about them reads rows that keep nobody; `AUDITS` audit
rows, one in `TUNNEL_EVERY` the beginning of a terminal tunnel to a resting subagent and the row after it the end of
that tunnel, ten closed tunnels for each of them within the life of a request; `PINGS` delivered pings of ends of
subagents; a work VM of every subagent that carries no job, and of each resting one a job sampled by a device the hub
placed nothing of it on, so the placements are read for it; `PLACEMENTS` ended work VMs and as many ended test runs of
the main sessions on `TARGETS` devices.

The rows are written by the database's superuser with `session_replication_role = replica`, as
`tests/platform/hub/operations/test_step_wake_search_timing.py` seeds its rows."""

from __future__ import annotations

import time
from collections.abc import Callable
from functools import partial
from typing import Any
from uuid import UUID, uuid4

import psycopg
import pytest
from psycopg_pool import ConnectionPool

from agent_hub.config import DEFAULT_DEVICE_ONLINE_SECONDS
from agent_hub.requests.store import TTL_BY_KIND
from agent_hub.scheduler import load
from agent_hub.sessions import due, finished
from agent_hub.supervision.rules import DELIVERY_BOUND
from tests.platform.hub import statement_budget
from tests.platform.hub.conftest import FIXED_NOW, HubDatabase
from tests.platform.hub.measured import measured as figure
from tests.platform.hub.quiet import quiet

Pool = ConnectionPool[psycopg.Connection[Any]]
WORK = "sessions.end_finished"
"""The row `WORK <name>` of the response times (`measured-work.csv`): it takes the slowest of the figures."""
TRIES = 20
MAINS = 200
CHILDREN = 100
OPERATIONS = 1_000
INSTRUCT_EVERY = 20
RUNNING = 20
OWN_OPERATIONS = 500
BELOW = 50
AUDITS = 200_001
"""One more than a multiple of `TUNNEL_EVERY`, so the last tunnel has its end as well."""
TUNNEL_EVERY = 100
PINGS = 100_000
PLACEMENTS = 50_000
TARGETS = 50
SEEDED = (
    "hub.audit",
    "hub.task",
    "hub.session",
    "hub.session_transition",
    "hub.session_ping",
    "hub.operation",
    "hub.workvm_assignment",
    "hub.work_placement",
    "hub.run_placement",
)
SCANNED = (
    "Seq Scan on session_transition",
    "Seq Scan on session_ping",
    "Seq Scan on audit",
    "Seq Scan on operation",
    "Seq Scan on workvm_assignment",
    "Seq Scan on work_placement",
    "Seq Scan on run_placement",
)
"""What the plans never hold: a scan of a table that grows with the hub's history."""

_TASKS = (
    "INSERT INTO hub.task (id, org_id, wg_id, owner_id, state, created_at, state_at, last_activity_at, number,"
    " status_at, rank)"
    " SELECT md5('task-' || n)::uuid, %(org)s, %(wg)s, %(owner)s, 'working', %(now)s, %(now)s, %(now)s, n, %(now)s,"
    " 'a' || lpad(n::text, 8, '0') || 'i' FROM generate_series(1, %(mains)s) AS n"
)
_MAINS = (
    "INSERT INTO hub.session (id, task_id, org_id, wg_id, owner_id, device_id, depth, state, created_at, active_at)"
    " SELECT md5('main-' || n)::uuid, md5('task-' || n)::uuid, %(org)s, %(wg)s, %(owner)s, %(device)s, 0, 'working',"
    " %(now)s - interval '1 day', %(now)s - interval '1 hour' FROM generate_series(1, %(mains)s) AS n"
)
_MAIN_TURNS = (
    "INSERT INTO hub.session_transition (session_id, seq, state, at, received_at, reported_by)"
    " SELECT md5('main-' || n)::uuid, 1, 'working', %(now)s - interval '1 hour', %(now)s - interval '1 hour',"
    " %(device)s FROM generate_series(1, %(mains)s) AS n"
)
_CHILDREN = (
    "INSERT INTO hub.session (id, task_id, org_id, wg_id, owner_id, device_id, parent_session_id, depth, state,"
    " created_at, active_at, agent_path)"
    " SELECT md5('child-' || n || '-' || k)::uuid, md5('task-' || n)::uuid, %(org)s, %(wg)s, %(owner)s, %(device)s,"
    " md5('main-' || n)::uuid, 1, CASE WHEN k = 1 THEN 'idle' ELSE 'stopped' END, %(now)s - interval '1 day',"
    " %(now)s - interval '30 minutes', k::text"
    " FROM generate_series(1, %(mains)s) AS n CROSS JOIN generate_series(1, %(children)s) AS k"
)
"""The first subagent of each main session rests with its job done; the others ended."""
_CHILD_TURNS = (
    "INSERT INTO hub.session_transition (session_id, seq, state, at, received_at, reported_by)"
    " SELECT c.id, v.seq, CASE WHEN v.seq = 1 THEN 'working' ELSE c.state END,"
    " c.active_at - make_interval(secs => v.before), c.active_at - make_interval(secs => v.before), c.device_id"
    " FROM hub.session c CROSS JOIN (VALUES (1, 600), (2, 0)) AS v (seq, before) WHERE c.parent_session_id IS NOT NULL"
)
_OPERATIONS = (
    "INSERT INTO hub.operation (id, task_id, session_id, org_id, wg_id, device_id, actor_id, type, state, created_at,"
    " decided_at, finished_at)"
    " SELECT md5('op-' || n || '-' || k)::uuid, md5('task-' || n)::uuid, md5('main-' || n)::uuid, %(org)s, %(wg)s,"
    " %(device)s, %(owner)s, CASE WHEN k %% %(instruct_every)s = 0 THEN 'subagent.instruct' ELSE 'github.push' END,"
    " 'succeeded', %(now)s - make_interval(secs => 7200 + k * 5), %(now)s - make_interval(secs => 7200 + k * 5),"
    " %(now)s - make_interval(secs => 7200 + k * 5)"
    " FROM generate_series(1, %(mains)s) AS n CROSS JOIN generate_series(1, %(operations)s) AS k"
)
"""The ended operations of each main session, the instructions among them all older than the bound."""
_RUNNING = (
    "INSERT INTO hub.operation (id, task_id, session_id, org_id, wg_id, device_id, actor_id, type, state, created_at,"
    " decided_at)"
    " SELECT md5('run-' || n || '-' || k)::uuid, md5('task-' || n)::uuid, md5('main-' || n)::uuid, %(org)s, %(wg)s,"
    " %(device)s, %(owner)s, 'test.run', 'executing', %(now)s - make_interval(secs => k), %(now)s"
    " FROM generate_series(1, %(mains)s) AS n CROSS JOIN generate_series(1, %(running)s) AS k"
)
"""What runs in the task of a resting subagent and is not its own: the rows of `operation_task_running`."""
_OWN_OPERATIONS = (
    "INSERT INTO hub.operation (id, task_id, session_id, org_id, wg_id, device_id, actor_id, type, state, created_at,"
    " decided_at, finished_at)"
    " SELECT md5('own-' || n || '-' || k)::uuid, md5('task-' || n)::uuid, md5('child-' || n || '-1')::uuid, %(org)s,"
    " %(wg)s, %(device)s, %(owner)s, 'github.push', 'succeeded', %(now)s - make_interval(secs => 1800 + k * 5),"
    " %(now)s - make_interval(secs => 1800 + k * 5), %(now)s - make_interval(secs => 1800 + k * 5)"
    " FROM generate_series(1, %(mains)s) AS n CROSS JOIN generate_series(1, %(own_operations)s) AS k"
)
"""The ended operations of each resting subagent, older than the bound."""
_BELOW = (
    "INSERT INTO hub.session (id, task_id, org_id, wg_id, owner_id, device_id, parent_session_id, depth, state,"
    " created_at, active_at, ended_at, agent_path)"
    " SELECT md5('below-' || n || '-' || k)::uuid, md5('task-' || n)::uuid, %(org)s, %(wg)s, %(owner)s, %(device)s,"
    " md5('child-' || n || '-1')::uuid, 2, 'stopped', %(now)s - interval '1 day', %(now)s - interval '40 minutes',"
    " %(now)s - interval '30 minutes', '1.' || k"
    " FROM generate_series(1, %(mains)s) AS n CROSS JOIN generate_series(1, %(below)s) AS k"
)
"""The subagents of each resting subagent, all ended before the bound."""
_PINGS = (
    "INSERT INTO hub.session_ping (id, session_id, kind, level, ref, created_at, attempts, next_at, delivered_at)"
    " SELECT md5('ping-' || n)::uuid, md5('main-' || 1 + n %% %(mains)s)::uuid, 'subagent.finished', NULL,"
    " md5('child-' || 1 + n %% %(mains)s || '-' || 1 + n %% %(children)s)::uuid::text,"
    " %(now)s - make_interval(secs => n), 1, NULL, %(now)s::timestamptz FROM generate_series(1, %(pings)s) AS n"
)
_VMS = (
    "INSERT INTO hub.workvm_assignment (vm_id, session_id, device_id, ts, role, executing)"
    " SELECT 'vm-' || lpad(to_hex(row_number() OVER ()), 8, '0'), c.id, c.device_id, %(now)s - interval '1 minute',"
    " 'session', false FROM hub.session c WHERE c.parent_session_id IS NOT NULL"
)
_FOREIGN_VMS = (
    "INSERT INTO hub.workvm_assignment (vm_id, session_id, device_id, ts, role, executing)"
    " SELECT 'foreign-' || n, md5('child-' || n || '-1')::uuid, md5('foreign')::uuid, %(now)s - interval '1 minute',"
    " 'session', true FROM generate_series(1, %(mains)s) AS n"
)
"""A job in a work VM of each resting subagent, as a device says that holds none of it."""
_PLACEMENTS = (
    "INSERT INTO hub.{table} (id, work_start, session_id, task_id, source, target, cpus, memory_mib, disk_mib, state,"
    " created_at, expires_at, started_at, ended_at{operation}) SELECT md5('{table}-' || n)::uuid, n,"
    " md5('main-' || 1 + n %% %(mains)s)::uuid, md5('task-' || 1 + n %% %(mains)s)::uuid, %(device)s,"
    " md5('target-' || n %% %(targets)s)::uuid, 1, 2048, 15360, 'ended', %(now)s, %(now)s, %(now)s, %(now)s{value}"
    " FROM generate_series(1, %(placements)s) AS n"
)
_WORK_PLACEMENTS = _PLACEMENTS.format(table="work_placement", operation="", value="")
_RUN_PLACEMENTS = _PLACEMENTS.format(
    table="run_placement", operation=", operation_id", value=", md5('placed-' || n)::uuid"
)
_AUDITS = (
    "INSERT INTO hub.audit (seq, at, actor_kind, action, result, session_id, target_kind, target_id, detail,"
    " prev_hash, hash)"
    " SELECT n, date_trunc('milliseconds', %(now)s - make_interval(secs => (%(audits)s - n) * 0.01)), 'session',"
    " CASE n %% %(tunnel_every)s WHEN 0 THEN 'terminal.connect' WHEN 1 THEN 'terminal.close'"
    " ELSE 'read.session.get_operation' END, 'ok',"
    " CASE WHEN n %% %(tunnel_every)s > 1 THEN md5('main-' || 1 + n %% %(mains)s)::uuid END, 'device_request',"
    " md5('request-' || n - n %% %(tunnel_every)s)::uuid::text,"
    " CASE n %% %(tunnel_every)s WHEN 0 THEN jsonb_build_object('session_id',"
    " md5('child-' || 1 + (n / %(tunnel_every)s) %% %(mains)s || '-1')::uuid::text, 'access', 'write')"
    " WHEN 1 THEN jsonb_build_object('reason', 'client_left', 'seconds', 1, 'bytes', 0) ELSE '{}'::jsonb END,"
    " CASE WHEN n > 1 THEN repeat('0', 64) END, encode(sha256(('row-' || n)::bytea), 'hex')"
    " FROM generate_series(1, %(audits)s) AS n"
)
"""Every `TUNNEL_EVERY`th row begins a terminal tunnel to the resting subagent of a main session, and the row after it
ends that tunnel (the same request): each resting subagent has many tunnels, all of them closed."""


def _v7() -> UUID:
    """A random UUID with the version digit of a UUIDv7."""
    raw = bytearray(uuid4().bytes)
    raw[6] = (raw[6] & 0x0F) | 0x70
    return UUID(bytes=bytes(raw))


def _seed(database: HubDatabase) -> None:
    """An organization with the volume of the module docstring."""
    org, wg, owner, device = _v7(), _v7(), _v7(), _v7()
    values = {
        "org": org,
        "wg": wg,
        "owner": owner,
        "device": device,
        "now": FIXED_NOW,
        "mains": MAINS,
        "children": CHILDREN,
        "operations": OPERATIONS,
        "instruct_every": INSTRUCT_EVERY,
        "running": RUNNING,
        "own_operations": OWN_OPERATIONS,
        "below": BELOW,
        "pings": PINGS,
        "audits": AUDITS,
        "tunnel_every": TUNNEL_EVERY,
        "placements": PLACEMENTS,
        "targets": TARGETS,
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
        admin.execute(
            "INSERT INTO hub.device_presence (device_id, hub_instance, connected_at, last_heartbeat_at,"
            " runner_reported) VALUES (%s, 'test', %s, %s, true)",
            (device, FIXED_NOW, FIXED_NOW),
        )
        sessions = (_TASKS, _MAINS, _MAIN_TURNS, _CHILDREN, _BELOW, _CHILD_TURNS)
        vms = (_VMS, _FOREIGN_VMS, _WORK_PLACEMENTS, _RUN_PLACEMENTS)
        for write in (*sessions, _OPERATIONS, _RUNNING, _OWN_OPERATIONS, _PINGS, *vms, _AUDITS):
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


def _plan(connection: psycopg.Connection[Any], query: str, values: dict[str, Any]) -> str:
    return "\n".join(str(row[0]) for row in connection.execute(f"EXPLAIN (ANALYZE) {query}", values).fetchall())


def _resting(connection: psycopg.Connection[Any], values: dict[str, Any], *, prepare: bool = False) -> list[UUID]:
    return [row[0] for row in connection.execute(finished._RESTING, values, prepare=prepare).fetchall()]


def _read(query: Callable[[], psycopg.Cursor[Any]]) -> list[Any]:
    return query().fetchall()


@pytest.mark.timing
def test_the_reads_of_the_end_of_finished_subagents_at_volume(hub_pool: Pool, seeded: None) -> None:
    now = FIXED_NOW
    with hub_pool.connection() as connection:
        connection.autocommit = True
        cursor = {"after": finished._FIRST, "batch": finished.BATCH}
        plan = _plan(connection, finished._RESTING, cursor)
        assert "session_child_rested" in plan, plan
        batch = _resting(connection, cursor)
        assert len(batch) == finished.BATCH
        figure(WORK, _slowest(partial(_resting, connection, cursor)), "the next resting subagents")
        judged = {
            "ids": batch,
            "online": load.online_after(now, DEFAULT_DEVICE_ONLINE_SECONDS),
            "rested": now - DELIVERY_BOUND,
            "attached": now - TTL_BY_KIND[finished.TERMINAL],
        }
        plan = _plan(connection, finished._FINISHED, judged)
        assert not [scan for scan in SCANNED if scan in plan], plan
        for index in (
            "operation_instruct",
            "operation_session_finished",
            "operation_task_running",
            "session_parent",
            "workvm_assignment_in_use",
            "work_placement_session",
            "run_placement_session_target",
            "audit_terminal_connect",
            "audit_terminal_close",
        ):
            assert index in plan, plan
        judge = partial(finished.finished, now=now, online_seconds=DEFAULT_DEVICE_ONLINE_SECONDS)
        assert [child.id for child in judge(connection, batch)] == batch
        figure(WORK, _slowest(partial(judge, connection, batch)), "the judgement of a batch")
        figure(WORK, _slowest(partial(judge, connection, batch[:1])), "the judgement of one")
        [(parent, device)] = connection.execute(
            "SELECT parent_session_id, device_id FROM hub.session WHERE id = %s", (batch[0],)
        ).fetchall()
        ending = {"parent": parent, "since": now}
        plan = _plan(connection, finished._ENDING, ending)
        assert "Seq Scan" not in plan, plan
        refuse = partial(finished.refuse_instruct, connection, parent, now)
        figure(WORK, _slowest(refuse), "whether an instruction waits")
        notes = ((due.SESSION, batch[0], 1), (due.CHILDREN, parent, 1), (due.DEVICE, device, finished.BATCH))
        for kind, key, count in notes:
            named = {**cursor, "key": key}
            plan = _plan(connection, finished._NOTED[kind], named)
            assert "Seq Scan" not in plan, plan
            query = partial(connection.execute, finished._NOTED[kind], named)
            assert len(_read(query)) == count
            figure(WORK, _slowest(partial(_read, query)), f"the subagents a note names ({kind})")
        connection.execute("SET plan_cache_mode = force_generic_plan")
        try:
            figure(WORK, _slowest(partial(_resting, connection, cursor, prepare=True)), "resting subagents, generic")
            generic = partial(connection.execute, finished._FINISHED, judged, prepare=True)
            figure(WORK, _slowest(lambda: generic().fetchall()), "the judgement of a batch, generic")
        finally:
            connection.execute("RESET plan_cache_mode")
