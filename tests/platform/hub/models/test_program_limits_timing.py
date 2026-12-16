"""U-HUB-models (timing, rule E-87, ADR-1191 section 6): the statements whose access key names the family of a task
pinned to the second agent program (`limits.ACCESS_KEY`, `limits.LIMIT_KEY`: a sub-select on `hub.task_combination`),
the grace read of a family's own record (`limits._RENEWED`) and the limit reads of the second program's own step
(`access.program_step`) answer within 100 ms each at a volume like production's - many sessions of many owners, most
of them ended, a long log of decisions and limits, and many stored records - and so do a whole decision of a pinned
session, the device's outbox (`POST /v1/device/outbox`) with an observation, a success and a runner's refusal of that
session, the decision after a stored record of the second program (`occasions.credential_stored`) and a reading of
the owners' own subscriptions under the family's key (`occasions.unserved`). The reads of the live sessions' orders
start from the partial index `session_live` and never scan `hub.session`."""

from __future__ import annotations

import json
import time
from collections.abc import Callable, Iterator
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

import psycopg
import pytest

from agent_hub.models import access, limits, occasions
from agent_hub.scheduler import settings
from tests.platform.hub.models.support import Keys
from tests.platform.hub.models.test_access import _decide
from tests.platform.hub.models.test_program_limits import FAMILY, _now, _observe, _pinned, _record, _refuse, _wait

BOUND = 0.1
"""ADR-1191 section 1: every call within 100 ms, each single one."""
TRIES = 20
SESSIONS = 300_000
"""Sessions of the hub (`hub.session`, one current order each in `hub.session_access`), never deleted (E-66)."""
LIVE = 2_000
"""The live ones among them; every other one has ended."""
OWNERS = 10_000
PINNED = 20_000
"""Tasks pinned to the second program's family (`hub.task_combination`); every 15th session belongs to one."""
DECISIONS = 2_000_000
"""The log of decisions (`hub.access_decision`)."""
LIMITS = 500_000
"""Limits ever kept (`hub.access_limit`), most of them ended; 500 of them of the writer's second program."""
CREDENTIALS = 100_000
"""Stored records (`hub.credential`) of other owners."""

_COLUMNS = (
    "SELECT column_name FROM information_schema.columns WHERE table_schema = 'hub' AND table_name = %s"
    " AND is_generated = 'NEVER' ORDER BY ordinal_position"
)


def clone(connection: Any, table: str, template: object, count: int, values: dict[str, str], **params: Any) -> None:
    """`count` copies of the row `template` of `hub.<table>` (`i` from 1), each column taken from the template unless
    `values` names an SQL expression for it - test volume only."""
    columns = [str(row[0]) for row in connection.execute(_COLUMNS, (table,)).fetchall()]
    chosen = ", ".join(values.get(column, f"t.{column}") for column in columns)
    connection.execute(
        f"INSERT INTO hub.{table} ({', '.join(columns)}) SELECT {chosen}"
        f" FROM hub.{table} t, generate_series(1, %(count)s) i WHERE t.id = %(template)s",
        {**params, "template": template, "count": count},
    )


_COMBINATIONS = """
INSERT INTO hub.task_combination (task_id, agent_program, provider_family, access_kind, created_at)
SELECT t.id, 'codex-app-server', 'openai', CASE WHEN random() < 0.5 THEN 'subscription' ELSE 'api_key' END, %(now)s
FROM hub.task t WHERE NOT EXISTS (SELECT 1 FROM hub.task_combination c WHERE c.task_id = t.id)
"""
_TASK = {"id": "md5('task' || i)::uuid", "number": "NULL", "rank": "NULL"}
"""A pinned task of its own; the hub's triggers number and rank it."""
_SESSION = {
    "id": "md5('session' || i)::uuid",
    "task_id": "CASE WHEN i %% 15 = 0 THEN md5('task' || (1 + (i / 15) %% %(tasks)s))::uuid"
    " ELSE md5('free' || i)::uuid END",
    "owner_id": "md5('owner' || i %% %(owners)s)::uuid",
    "state": "CASE WHEN i <= %(live)s THEN 'working' ELSE 'stopped' END",
    "created_at": "t.created_at - i * interval '1 second'",
}
"""Sessions of `OWNERS` owners, every 15th of a pinned task, the first `LIVE` live."""
_ORDERS = """
INSERT INTO hub.session_access (session_id, seq, kind, source, key, wait, cause, applied, decided_at)
SELECT s.id, 1, k.kind, k.source, k.key, NULL, '{"trigger": "start", "reason": null}'::jsonb, true, s.created_at
FROM hub.session s CROSS JOIN LATERAL (SELECT abs(hashtext(s.id::text)) %% 10 AS m) h
CROSS JOIN LATERAL (SELECT
  CASE WHEN h.m < 7 THEN 'subscription' WHEN h.m < 9 THEN 'api_key' ELSE 'platform' END AS kind,
  CASE WHEN h.m < 5 THEN 'own' WHEN h.m < 7 THEN 'shared' WHEN h.m < 9 THEN 'own' END AS source,
  CASE WHEN h.m BETWEEN 5 AND 6 THEN gen_random_uuid()::text END AS key) k
WHERE NOT EXISTS (SELECT 1 FROM hub.session_access a WHERE a.session_id = s.id)
"""
_LOG = """
INSERT INTO hub.access_decision (id, session_id, seq, org_id, device_id, trigger, kind, source, chosen, wait, reason,
  candidates, applied, decided_at)
SELECT gen_random_uuid(), md5('session' || (1 + i %% %(sessions)s))::uuid, 10 + i / %(sessions)s,
  %(org)s, %(device)s, 'timer', 'subscription', 'own', NULL, NULL, NULL, '[]'::jsonb, true,
  %(now)s - i * interval '1 second'
FROM generate_series(1, %(count)s) i
"""
_LIMITS = """
INSERT INTO hub.access_limit (id, access_key, kind, reason, model, identity, at, until, ended_at, org_id, session_id,
  device_id, created_at)
SELECT gen_random_uuid(), k.key, k.kind, NULL, CASE WHEN k.kind = 'refused_model' THEN 'gpt-x' END, NULL,
  %(now)s - i * interval '1 minute', %(now)s - i * interval '1 minute' + interval '10 minutes',
  CASE WHEN i %% 10 <> 0 THEN %(now)s - i * interval '1 minute' + interval '5 minutes' END,
  %(org)s, gen_random_uuid(), %(device)s, %(now)s - i * interval '1 minute'
FROM generate_series(1, %(count)s) i
CROSS JOIN LATERAL (SELECT md5('owner' || i %% %(owners)s)::uuid::text AS owner) o
CROSS JOIN LATERAL (SELECT
  CASE i %% 4 WHEN 0 THEN 'own:' || o.owner WHEN 1 THEN 'own:openai:' || o.owner WHEN 2 THEN 'apikey:openai:' || o.owner
    ELSE gen_random_uuid()::text END AS key,
  (ARRAY['exhausted', 'blocked', 'runner_refused', 'refused_model'])[1 + (i / 4) %% 4] AS kind) k
"""
_HISTORY = """
INSERT INTO hub.access_limit (id, access_key, kind, at, until, ended_at, org_id, session_id, device_id, created_at)
SELECT gen_random_uuid(), k.key, 'exhausted', %(now)s - i * interval '1 hour', %(now)s - i * interval '1 hour'
  + interval '10 minutes', %(now)s - i * interval '1 hour' + interval '5 minutes', %(org)s, gen_random_uuid(),
  %(device)s, %(now)s - i * interval '1 hour'
FROM generate_series(1, 250) i, unnest(%(keys)s::text[]) k(key)
"""
_RECORD = {
    "id": "gen_random_uuid()",
    "owner_id": "gen_random_uuid()",
    "kind": "(ARRAY['claude_subscription', 'openai_subscription', 'anthropic_api_key', 'openai_api_key'])[1 + i %% 4]",
    "updated_at": "t.updated_at - i * interval '1 second'",
}
"""A record of another owner."""
_WITHOUT = """
UPDATE hub.session_access a SET kind = NULL, source = NULL, key = NULL
FROM hub.session s WHERE s.id = a.session_id AND s.state NOT IN ('stopped', 'failed') AND s.id <> %s
  AND mod(abs(hashtext(s.id::text)), 10) = 0
"""
"""About every tenth live session (not the writer's pinned one) gets an order without an access."""
_LIVE_WITHOUT = (
    "SELECT s.id, s.owner_id FROM hub.session s JOIN hub.session_access a ON a.session_id = s.id"
    " WHERE a.kind IS NULL AND s.state NOT IN ('stopped', 'failed')"
)
"""Every live session whose order names no access, with its owner."""


@pytest.fixture(autouse=True)
def bound(keys: Keys) -> Iterator[None]:
    settings.bind(keys.hub.config)
    yield
    settings.unbind()


def _estate(keys: Keys, owner: psycopg.Connection[Any], session: str) -> None:
    """The volume around the writer's pinned session `session` (its task is the template of the other tasks)."""
    now = _now(keys)
    [(task,)] = keys.rows("SELECT task_id FROM hub.session WHERE id = %s", session)
    writer = keys.bill.scene.writer.id
    [(record,)] = keys.rows("SELECT id FROM hub.credential WHERE owner_id = %s LIMIT 1", writer)
    values: dict[str, Any] = {
        "task": task,
        "session": session,
        "org": keys.org,
        "device": keys.device.id,
        "now": now,
        "owners": OWNERS,
        "live": LIVE,
        "sessions": SESSIONS,
        "tasks": PINNED - 1,
        "keys": [limits.own_key(writer, FAMILY), limits.own_api_key(writer, FAMILY)],
    }
    with keys.hub.pool.connection() as connection, connection.transaction():
        clone(connection, "task", task, PINNED - 1, _TASK)
        connection.execute(_COMBINATIONS, values)
        clone(connection, "session", session, SESSIONS, _SESSION, **values)
        connection.execute(_ORDERS, values)
        connection.execute(_LOG, {**values, "count": DECISIONS})
        connection.execute(_LIMITS, {**values, "count": LIMITS})
        connection.execute(_HISTORY, values)
        clone(connection, "credential", record, CREDENTIALS, _RECORD)
    # what autovacuum does after a load (`ANALYZE` needs the owner of the tables)
    owner.execute(
        "ANALYZE hub.task, hub.task_combination, hub.session, hub.session_access, hub.access_decision,"
        " hub.access_limit, hub.credential, hub.device"
    )


def _slowest(call: Callable[[], object]) -> float:
    """The slowest of `TRIES` calls, each measured on its own (ADR-1191 section 2: every single call, no percentile)."""
    slowest = 0.0
    for _ in range(TRIES):
        started = time.perf_counter()
        call()
        slowest = max(slowest, time.perf_counter() - started)
    return slowest


def _ok(result: Any) -> None:
    """The hub took the outbox item."""
    assert result == ("ok", None), result


def _nodes(node: dict[str, Any]) -> Iterator[dict[str, Any]]:
    """`node` of a JSON plan and every node below it (sub-plans and init-plans included)."""
    yield node
    for child in node.get("Plans", []):
        yield from _nodes(child)


def _plan(connection: Any, statement: str, params: dict[str, Any]) -> list[dict[str, Any]]:
    """Every node of the plan of `statement` (`EXPLAIN (FORMAT JSON, VERBOSE)`: each scan names its schema)."""
    [(found,)] = connection.execute(f"EXPLAIN (FORMAT JSON, VERBOSE) {statement}", params).fetchall()
    document = json.loads(found) if isinstance(found, str) else found
    return list(_nodes(document[0]["Plan"]))


def _on_session(node: dict[str, Any]) -> bool:
    """The node reads the table hub.session."""
    return node.get("Relation Name") == "session" and node.get("Schema") == "hub"


def _slowest_prepared(prepare: Callable[[], object], call: Callable[[], object]) -> float:
    """`_slowest` of calls that each find what `prepare` made for them outside the measure."""
    slowest = 0.0
    for _ in range(TRIES):
        prepare()
        started = time.perf_counter()
        call()
        slowest = max(slowest, time.perf_counter() - started)
    return slowest


def _blocks(keys: Keys, key: str) -> int:
    """The blocks of `key` that have not ended."""
    [(count,)] = keys.rows(
        "SELECT count(*) FROM hub.access_limit WHERE access_key = %s AND kind = 'blocked' AND ended_at IS NULL", key
    )
    return int(count)


def _block(keys: Keys, key: str, session: str, now: datetime) -> None:
    """A block of `key` by a refusal of `session`, the one before it ended by the previous stored record."""
    assert _blocks(keys, key) == 0
    keys.execute(
        "INSERT INTO hub.access_limit (id, access_key, kind, at, until, ended_at, org_id, session_id, device_id,"
        " created_at) VALUES (gen_random_uuid(), %s, 'blocked', %s, NULL, NULL, %s, %s, %s, %s)",
        key,
        now,
        keys.org,
        session,
        keys.device.id,
        now,
    )


@pytest.mark.timing
@pytest.mark.timeout(900)
def test_the_second_programs_limit_statements_answer_within_100_ms_at_production_volume(
    keys: Keys, owner: psycopg.Connection[Any]
) -> None:
    _record(keys, "subscription")
    codex = _pinned(keys, "subscription")
    _estate(keys, owner, codex)
    writer = keys.bill.scene.writer.id
    own, api = limits.own_key(writer, FAMILY), limits.own_api_key(writer, FAMILY)
    session = UUID(codex)
    now = _now(keys)
    with keys.hub.pool.connection() as connection:
        facts = access.facts_of(connection, codex, now, keys.hub.config.platform_root_key)
        assert facts is not None
        ordered = limits.ordered(connection, session, 1)
        assert ordered is not None
        assert ordered[0] == own
        assert connection.execute(limits._REFUSED_ORDER, (session, 1)).fetchone() == (own,)
        assert limits.sessions_on(connection, [own]) == [session]
        # the reads of the live sessions' orders start from the live sessions: their plans read hub.session through
        # the index session_live (migration 20261215134311_session_live) and never scan the table
        for statement, params in (
            (limits._SESSIONS, {"keys": [own], "waiting": False}),
            (limits._UNDECIDED, {"now": now}),
        ):
            nodes = _plan(connection, statement, params)
            scans = [node for node in nodes if node["Node Type"] == "Seq Scan" and _on_session(node)]
            assert scans == [], nodes
            assert any(node.get("Index Name") == "session_live" for node in nodes), nodes
        figures = {
            "_ORDERED (limits.ordered)": _slowest(lambda: limits.ordered(connection, session, 1)),
            "_PLACED": _slowest(lambda: connection.execute(limits._PLACED, (session,)).fetchone()),
            "_REFUSED_ORDER": _slowest(lambda: connection.execute(limits._REFUSED_ORDER, (session, 1)).fetchone()),
            "_SESSIONS (limits.sessions_on)": _slowest(lambda: limits.sessions_on(connection, [own, api])),
            "_SESSIONS waiting": _slowest(lambda: limits.sessions_on(connection, [own], waiting=True)),
            "_UNDECIDED (limits.undecided)": _slowest(lambda: limits.undecided(connection, now)),
            "_RENEWED (limits._renewed_since)": _slowest(
                lambda: limits._renewed_since(connection, own, now - timedelta(hours=1))
            ),
            "limits.refused": _slowest(lambda: limits.refused(connection, own, UUID(keys.device.id), now)),
            "limits.active": _slowest(lambda: limits.active(connection, [own], now)),
            "access.program_step": _slowest(lambda: access.program_step(connection, facts)),
        }
    figures["access.decide (pinned session)"] = _slowest(lambda: _decide(keys, codex, now, again=True))
    # the device's outbox (`POST /v1/device/outbox`, an open call of ADR-1191 section 5) with the items whose handlers
    # read the orders and limits this change touches (`agent_hub.models.outbox`: `limits.ordered`, `observe`,
    # `success`, `refuse`), each through the hub's application from the request to the last byte, past the grace of
    # the session's order
    _wait(keys, 120)
    keys.bill.meter.subscribe(keys.bill.scene.writer)
    figures["POST /v1/device/outbox (access_observation)"] = _slowest(lambda: _ok(_observe(keys, codex, "429")))
    figures["POST /v1/device/outbox (usage success)"] = _slowest(
        lambda: _ok(keys.bill.meter.usage(codex, keys.device, output_tokens=7))
    )
    figures["POST /v1/device/outbox (access_refused)"] = _slowest(lambda: _ok(_refuse(keys, codex)))
    # the routes that store the second program's own subscription (`PUT /v1/me/credentials/{kind}`,
    # `PUT /v1/device/credentials/{owner}/{kind}`) decide again after their commit (`occasions.credential_stored`),
    # which ends the blocks of the family's key (`limits.renewed`): each call finds one to end
    figures["occasions.credential_stored (openai_subscription stored)"] = _slowest_prepared(
        lambda: _block(keys, own, codex, now),
        lambda: occasions.credential_stored(keys.hub, UUID(writer), f"{FAMILY}_subscription", now),
    )
    assert _blocks(keys, own) == 0
    # a reading of the owners' own subscriptions (`occasions.unserved`), also under `own:<family>:<owner>`: it finds
    # the live sessions whose order names no access - about every tenth live one - by their owners
    keys.execute(_WITHOUT, codex)
    found = keys.rows(_LIVE_WITHOUT)
    without = sorted(UUID(str(row[0])) for row in found)
    assert len(without) > LIVE // 20, len(without)
    owners = sorted({str(row[1]) for row in found})
    read = [limits.own_key(found, FAMILY) for found in owners] + [limits.own_key(found) for found in owners]
    with keys.hub.pool.connection() as connection:
        assert occasions.unserved(connection, read, keys.hub.config) == without
        figures["occasions.unserved (own:<family>:<owner>)"] = _slowest(
            lambda: occasions.unserved(connection, read, keys.hub.config)
        )
    # one line per timed call, each at the start of a line (pytest's progress may stand before the first print)
    print("".join(f"\nE-87 {name}: {seconds * 1000:.1f} ms" for name, seconds in figures.items()))
    assert all(seconds < BOUND for seconds in figures.values()), figures
