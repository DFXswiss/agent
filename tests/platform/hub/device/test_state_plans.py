"""U-HUB-device-api (state, ADR-1191): the plans of `GET /v1/device/state` under its own setting, one plan per statement
for all values (`agent_hub.device.routes.STATE_SNAPSHOT`, `plan_cache_mode = force_generic_plan`; V1 of the hub call
inventory).

Such a plan knows none of the values, so it could read a table whole where a plan for the values reads an index. Every
statement of the read is therefore taken as the route runs it, for the devices of the scene that holds every kind of
record (`varied_state.Varied`) beside a history of ended work (`_history`), and prepared and executed with its own
values under that setting: no table of `MANY` rows or more is read whole, nothing starts parallel workers and nothing
is compiled. And the setting ends with the transaction."""

from __future__ import annotations

import json
from typing import Any
from uuid import UUID

import psycopg
from psycopg import sql
from psycopg._queries import PostgresQuery
from psycopg.adapt import Transformer

from agent_hub.db import kept
from agent_hub.device import state
from agent_hub.device.routes import STATE_SNAPSHOT
from agent_hub.http import timing
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.device.varied_state import Varied
from tests.platform.hub.models.test_program_limits_timing import clone
from tests.platform.hub.operations.test_remote_children_timing import _v7
from tests.platform.hub.orgs.support import World

Connection = psycopg.Connection[Any]

MANY = 1_000
"""Rows from which a table counts as one that grows: PostgreSQL rightly reads a table of a few pages whole."""
TASKS, SESSIONS, ROWS = 4_000, 24_000, 40_000
"""The history: ended tasks and sessions, and rows of the audit, of credentials and of operations."""
GROWN = {"task", "session", "session_transition", "audit", "credential", "operation"}
"""The tables `_history` fills: the test asserts that they count as grown."""

_STEPS = """
INSERT INTO hub.session_transition (session_id, seq, state, at, received_at)
SELECT s.id, 1000 + n, 'stopped', s.created_at, s.created_at FROM hub.session s, generate_series(1, 2) n
WHERE s.state = 'stopped'
"""
_AUDIT = """
INSERT INTO hub.audit (seq, at, actor_kind, action, result, org_id, task_id, session_id, detail, prev_hash, hash)
SELECT top.seq + n, date_trunc('milliseconds', now()), 'device', 'session.usage', 'ok', p.org_id, p.task_id, p.id,
  '{}'::jsonb, md5(n::text) || md5(n::text), md5((n + 1)::text) || md5((n + 1)::text)
FROM (SELECT max(seq) AS seq FROM hub.audit) top, generate_series(1, %(rows)s) n
  JOIN (SELECT id, task_id, org_id, row_number() OVER (ORDER BY id) AS r FROM hub.session WHERE state = 'stopped') p
  ON p.r = 1 + n %% %(sessions)s
"""
"""Audit rows of the ended sessions with placeholder hashes: the chain is not read here."""
_CREDENTIALS = f"""
INSERT INTO hub.credential (id, owner_id, kind, version, epoch, header_text, ct, sig, updated_at, created_at,
  is_primary)
SELECT {_v7("'credential' || i")}, {_v7("'owner' || i")}, 'github', 1, 1, '{{}}', '\\x00',
  decode(repeat('00', 64), 'hex'), date_trunc('milliseconds', now()), date_trunc('milliseconds', now()), true
FROM generate_series(1, %(rows)s) i
"""
_OPERATIONS = f"""
INSERT INTO hub.operation (id, org_id, wg_id, task_id, session_id, device_id, actor_id, type, state, created_at,
  decided_at, finished_at, executor_id)
SELECT {_v7("'operation' || i")}, p.org_id, p.wg_id, p.task_id, p.id, p.device_id, p.owner_id, 'github.commit',
  'succeeded', p.created_at, p.created_at, p.created_at, %(executor)s
FROM generate_series(1, %(rows)s) i
  JOIN (SELECT *, row_number() OVER (ORDER BY id) AS r FROM hub.session WHERE state = 'stopped') p
  ON p.r = 1 + i %% %(sessions)s
"""
"""Ended operations of the ended sessions, all routed to the central executor of the scene."""
_COUNTS = "SELECT relname, reltuples FROM pg_class WHERE relnamespace = 'hub'::regnamespace AND relkind = 'r'"
_SETTINGS = (
    "SELECT current_setting('plan_cache_mode'), current_setting('jit'), current_setting('transaction_isolation')"
)


def _history(varied: Varied, database: HubDatabase) -> None:
    """Ended work of the scene's runner device beside its open sessions: copies of the scene's task and session, written
    by the superuser without the hub's triggers (history, not new writes) - but for the credentials, whose
    `record_digest` only a trigger fills (ADR-1963) -, then every table analyzed."""
    with database.admin() as admin:
        admin.execute("SET session_replication_role = replica")
        place = {"id": _v7("'task' || i"), "number": "1000000 + i", "rank": "hub.rank_head(i)"}
        clone(admin, "task", varied.task, TASKS, place)
        ended = {
            "id": _v7("'ended' || i"),
            "task_id": _v7("'task' || (1 + i %% %(tasks)s)"),
            "device_id": "%(device)s::uuid",
            "vm_id": "NULL",
            "state": "'stopped'",
            "ended_at": "t.created_at",
        }
        clone(admin, "session", varied.session, SESSIONS, ended, tasks=TASKS, device=varied.runner.id)
        admin.execute(_STEPS)
        admin.execute(_AUDIT, {"rows": ROWS, "sessions": SESSIONS})
        admin.execute(_OPERATIONS, {"rows": ROWS, "sessions": SESSIONS, "executor": varied.executor.id})
        admin.execute("SET session_replication_role = origin")
        admin.execute(_CREDENTIALS, {"rows": ROWS})
        admin.execute("ANALYZE")


def _statements(connection: Connection, varied: Varied, device: str, kind: str) -> dict[str, Any]:
    """The texts of the statements of one read of the device's state, each with the values of its first run. Only those
    of `connection`: the pool resets the connection given back before in a thread of its own meanwhile."""
    found: dict[str, Any] = {}
    execute = timing.TimedCursor.execute

    def noted(self: Any, query: Any, params: Any = None, **options: Any) -> Any:
        if self.connection is connection:
            found.setdefault(timing.query_text(query), params)
        return execute(self, query, params, **options)

    hub = varied.world.hub
    timing.TimedCursor.execute = noted  # type: ignore[method-assign]
    try:
        with kept.every_list():  # also the lists without rows, which a request only counts
            state.active_state(connection, UUID(device), hub.config, hub.clock(), device_kind=kind)
    finally:
        timing.TimedCursor.execute = execute  # type: ignore[method-assign]
    return found


def _executed(connection: Connection, name: str, text: str, params: Any) -> dict[str, Any]:
    """The executed plan of the statement as the route's connections keep it: prepared with the types of its values,
    executed with them under the setting of the transaction."""
    query = PostgresQuery(Transformer(connection))
    query.convert(text, params)
    values = [] if params is None else [params[key] for key in query._order] if query._order else list(params)
    given = ", ".join(sql.Literal(value).as_string(connection) for value in values)
    raw = connection.pgconn
    made = raw.prepare(name.encode(), query.query, query.types)
    assert made.status == psycopg.pq.ExecStatus.COMMAND_OK, made.error_message
    explained = raw.exec_(f"EXPLAIN (ANALYZE, FORMAT JSON) EXECUTE {name}{f' ({given})' if given else ''}".encode())
    assert explained.status == psycopg.pq.ExecStatus.TUPLES_OK, explained.error_message
    plan = explained.get_value(0, 0)
    assert plan is not None
    found: dict[str, Any] = json.loads(plan)[0]
    return found


def _nodes(node: dict[str, Any]) -> list[dict[str, Any]]:
    """`node` of a plan and every node below it."""
    return [node, *(found for child in node.get("Plans", []) for found in _nodes(child))]


def test_no_statement_reads_a_grown_table_whole_with_one_plan_for_all_values(
    world: World, migrated_db: HubDatabase
) -> None:
    varied = Varied(world)
    varied.grow(4)
    for device in varied.devices.values():
        varied.state(device)  # closes the bookings that passed: the reads below write nothing
    _history(varied, migrated_db)
    judged, faults = 0, []
    for name, device in varied.devices.items():
        kind = "org" if name == "device of one organization" else "platform"
        with varied.connection() as connection:
            connection.execute(STATE_SNAPSHOT, prepare=False)
            grown = {table for table, rows in connection.execute(_COUNTS).fetchall() if rows >= MANY}
            assert grown >= GROWN
            for number, (text, params) in enumerate(_statements(connection, varied, device.id, kind).items()):
                if text.split(None, 1)[0].upper() not in ("SELECT", "WITH"):
                    faults.append(f"{name}: not judged: {text[:100]}")
                    continue
                top = _executed(connection, f"judged_{number}", text, params)
                judged += 1
                nodes = _nodes(top["Plan"])
                whole = {node["Relation Name"] for node in nodes if node["Node Type"] == "Seq Scan"} & grown
                parallel = any(node["Node Type"].startswith("Gather") for node in nodes)
                if whole or parallel or "JIT" in top:
                    faults.append(f"{name}: whole {whole}, parallel {parallel}, JIT {'JIT' in top}: {text[:160]}")
            connection.rollback()  # and with it every statement prepared here
    print(f"\n{judged} executed plans of {len(varied.devices)} devices judged")
    assert faults == [], "\n".join(faults)
    assert judged > 5 * 30


def test_the_setting_ends_with_the_transaction(migrated_db: HubDatabase) -> None:
    """On the very connection, without the pool's reset between two borrowers: the next transaction plans as every
    other one of the hub."""
    with psycopg.connect(migrated_db.writer_url) as connection:
        before = connection.execute(_SETTINGS).fetchone()
        connection.commit()
        for ends in (connection.commit, connection.rollback):
            connection.execute(STATE_SNAPSHOT, prepare=False)
            assert connection.execute(_SETTINGS).fetchone() == ("force_generic_plan", "off", "repeatable read")
            ends()
            assert connection.execute(_SETTINGS).fetchone() == before
            connection.commit()
    assert before is not None
    assert before[0] == "auto"
