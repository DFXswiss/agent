"""U-HUB-models (timing, rule E-87, ADR-1191 section 6): the statements whose access key names the family of a task
pinned to the second agent program (`limits.ACCESS_KEY`, `limits.LIMIT_KEY`: the task's `hub.task_combination` joined),
the grace read of a family's own record (`limits._RENEWED`) and the limit reads of the second program's own step
(`access.own_step`) answer within the maximum each at a volume like production's - many sessions of many owners, most
of them ended, a long log of decisions and limits, and many stored records - and so do a whole decision of a pinned
session, the device's outbox (`POST /v1/device/outbox`) with an observation, a success and a runner's refusal of that
session, the decision after a stored record of the second program (`occasions.credential_sessions`) and a reading of
the owners' own subscriptions under the family's key (`occasions.unserved`). The reads of the live sessions' orders
start from a partial index of the live sessions (`LIVE_INDEXES`) and never scan `hub.session`. A new login of the first
program's own subscription (ADR-818 amendment of 2026-12-17, `_new_login`): the statements its routes run in the
write - the read of the account naming and the end of the own key's used-up mark; the outbox's `429` of that key now
reads the time of the record's write as well (`_renewed_since`, in the figure of the first program's session), and its
`quota` item that the usage endpoint refused decides again for a session waiting on it (`_unavailable`).

The volume (`volume`, shared with the route timing tests of the logins,
`tests/platform/hub/credentials/login_timing.py`) is an estimate of production's: no production row was read.

The "before" figures of ADR-1191 section 6 are taken by these same tests on the source of the base branch of the
change that measures: a worktree of that base with this file and the timing files the change adds or changes copied
in, run with `AGENT_HUB_E87_BEFORE=1` (`BEFORE`). Before and after are so measured the same way - the same volume,
`TRIES`, client and bound (CONTRIBUTING.md, the rule of the maximum response times: "measured the same way"). Only the
cases of the change's own calls, which the base does not have, are left out (`AFTER_ONLY`, `if not BEFORE`). CI never
sets the variable.

The bound is judged only by a measuring run (ADR-3753). Everything else these calls have to hold (`_measured`: the
plans, the answers, the limits that end and how often an order changes) is judged in every test run as well, over the
same scene at the sizes of `SMALL`."""

from __future__ import annotations

import json
import os
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

import psycopg
import pytest
from psycopg import sql

from agent_hub.crypto.encoding import format_time
from agent_hub.device.features import MODEL_ACCESS_ORDER, TASK_MODEL
from agent_hub.http import maximum
from agent_hub.models import access, limits, occasions
from agent_hub.scheduler import settings
from agent_hub.subscriptions import accounts
from tests.platform.hub import statement_budget
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.contract_checks import contracts_after
from tests.platform.hub.models.support import Keys
from tests.platform.hub.models.test_access import _decide
from tests.platform.hub.models.test_program_limits import (
    FAMILY,
    _claude,
    _now,
    _observe,
    _pinned,
    _record,
    _refuse,
    _wait,
)
from tests.platform.hub.quiet import quiet

BEFORE = os.environ.get("AGENT_HUB_E87_BEFORE") == "1"
"""The run on the base branch's source (module docstring); never set in CI."""
AFTER_ONLY = pytest.mark.skipif(BEFORE, reason="a call of this change has no figure on the base branch")
BOUND = maximum.DEFAULT_SECONDS
"""ADR-1191 section 1: every call within the maximum, each single one."""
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
OBSERVATIONS = 2_000_000
"""What the runners observed of the accesses (`hub.access_observation`, never deleted, E-66): streaks of `429`, their
successes and the providers' refusals of the sessions of many owners; 2 000 more under the writer's keys."""
SMALL = {
    "TRIES": 4,
    "SESSIONS": 20_000,
    "LIVE": 200,
    "OWNERS": 1_000,
    "PINNED": 1_000,
    "DECISIONS": 20_000,
    "LIMITS": 10_000,
    "CREDENTIALS": 1_000,
    "OBSERVATIONS": 10_000,
}
"""The constants above for the run that judges no time: enough rows that the planner prefers an index of the live
sessions to the whole table, and enough calls that the third `429` of a streak is among them."""
VOLUME_TABLES = (
    "hub.task, hub.task_combination, hub.session, hub.session_access, hub.access_decision, hub.access_limit,"
    " hub.access_observation, hub.device"
)
SEEDED = (*VOLUME_TABLES.replace(" ", "").split(","), "hub.credential")
"""The tables `_estate` fills, quieted before the first timed call (`tests/platform/hub/quiet.py`)."""
LIVE_INDEXES = frozenset({"session_live", "session_device_open", "session_task_live"})
"""The partial indexes of hub.session that hold exactly the live sessions (`WHERE state NOT IN ('stopped', 'failed')`,
hub migrations `20261215134311_session_live`, `20261221143853_session_device_open` and
`20261224093000_session_task_live`): a read through any of them meets no ended session, and which one the planner takes
depends on the join."""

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


_SECONDARY = """
SELECT c.relname, i.indexdef FROM pg_indexes i
JOIN pg_class c ON c.relname = i.indexname AND c.relnamespace = 'hub'::regnamespace
JOIN pg_index x ON x.indexrelid = c.oid
WHERE i.schemaname = 'hub' AND i.tablename = ANY(%s) AND NOT x.indisunique
  AND NOT EXISTS (SELECT 1 FROM pg_constraint k WHERE k.conindid = c.oid)
ORDER BY i.tablename, c.relname
"""
"""The secondary indexes of some tables of `hub`: neither unique nor the index of a constraint, so the rows a load
writes without them are the same, and building them afterwards gives the same indexes."""
DEFERRED = ("access_decision", "access_limit", "access_observation")
"""The tables of the volume whose secondary indexes `volume` builds after its load (`deferred_indexes`)."""


@contextmanager
def deferred_indexes(owner: psycopg.Connection[Any], tables: tuple[str, ...]) -> Iterator[None]:
    """The secondary indexes of `hub.<table>` for `tables` (`_SECONDARY`) dropped for a bulk load of test volume and
    built again afterwards from their own definitions, captured before (the owner of the tables, autocommit): a btree
    built once over millions of rows costs a fraction of maintaining it row by row (2,000,000 observations: 35.6 s
    with the indexes, 11.0 s and 3.7 s for building them afterwards). Rows, constraints and indexes after the block are
    the ones a load with the indexes in place leaves."""
    found = [(str(name), str(definition)) for name, definition in owner.execute(_SECONDARY, (list(tables),)).fetchall()]
    for name, _definition in found:
        owner.execute(sql.SQL("DROP INDEX hub.{}").format(sql.Identifier(name)))
    try:
        yield
    finally:
        for _name, definition in found:
            owner.execute(definition)
    rebuilt = [
        (str(name), str(definition)) for name, definition in owner.execute(_SECONDARY, (list(tables),)).fetchall()
    ]
    assert rebuilt == found, rebuilt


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
_OBSERVATIONS = """
INSERT INTO hub.access_observation (id, session_id, seq, org_id, device_id, access_key, status, model, effect, at,
  received_at)
SELECT gen_random_uuid(), md5('session' || (1 + i %% %(sessions)s))::uuid, 1, %(org)s, %(device)s, k.key, k.status,
  NULL, CASE k.status WHEN '429' THEN 'counted' WHEN 'success' THEN 'success' WHEN '401' THEN 'blocked'
    ELSE 'none' END,
  %(now)s - i * interval '1 second', %(now)s - i * interval '1 second'
FROM generate_series(1, %(count)s) i
CROSS JOIN LATERAL (SELECT md5('owner' || i %% %(owners)s)::uuid::text AS owner) o
CROSS JOIN LATERAL (SELECT
  CASE i %% 4 WHEN 0 THEN 'own:' || o.owner WHEN 1 THEN 'own:openai:' || o.owner WHEN 2 THEN gen_random_uuid()::text
    ELSE 'operator:max-' || (i %% 50)::text END AS key,
  (ARRAY['429', '429', '429', 'success', '401', '402'])[1 + (i / 4) %% 6] AS status) k
"""
"""Observations of other owners' accesses: own subscriptions of either program, further subscriptions and
former token files, mostly `429` answers with their successes."""
_OBSERVED = """
INSERT INTO hub.access_observation (id, session_id, seq, org_id, device_id, access_key, status, model, effect, at,
  received_at)
SELECT gen_random_uuid(), %(session)s, 1, %(org)s, %(device)s, k.key,
  CASE WHEN i %% 5 = 1 THEN 'success' ELSE '429' END, NULL, CASE WHEN i %% 5 = 1 THEN 'success' ELSE 'counted' END,
  %(now)s - i * interval '1 minute', %(now)s - i * interval '1 minute'
FROM generate_series(1, 1000) i, unnest(%(keys)s::text[]) k(key)
"""
"""The history under the writer's keys: streaks of `429`, the newest ended by a success a minute ago."""
_PIN = (
    "INSERT INTO hub.task_combination (task_id, agent_program, provider_family, access_kind, created_at)"
    " SELECT task_id, 'codex-app-server', %s, %s, %s FROM hub.session WHERE id = %s"
)
_RECORD = {
    "id": "gen_random_uuid()",
    "owner_id": "gen_random_uuid()",
    "kind": "(ARRAY['claude_subscription', 'openai_subscription', 'anthropic_api_key', 'openai_api_key'])[1 + i %% 4]",
    "updated_at": "t.updated_at - i * interval '1 second'",
    "address": "CASE WHEN i %% 4 < 2 THEN t.address END",
    "address_epoch": "CASE WHEN i %% 4 < 2 THEN t.address_epoch END",
}
"""A record of another owner; only a subscription, the first two kinds, has an address (`credential_address`)."""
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


def _own(writer: str) -> tuple[str, str]:
    """The keys the writer's pinned session runs under: the family's own keys."""
    return limits.own_key(writer, FAMILY), limits.own_api_key(writer, FAMILY)


def place(hub: Any, scene: Any, pinned: str | None) -> str:
    """A live session of the scene's writer on the scene's device, placed now on an order its runner carries out (the
    device announces `model.access_order` and `task.model`, as a runner of this release does); with `pinned` (an access
    kind) its task is pinned to the second program's family first. Shared with the route timing tests."""
    _task, session = scene.start_session()
    now = hub.clock()
    with hub.pool.connection() as connection, connection.transaction():
        for feature in (MODEL_ACCESS_ORDER, TASK_MODEL):
            connection.execute(
                "UPDATE hub.device SET features = array_append(features, %s) WHERE id = %s AND NOT %s = ANY(features)",
                (feature, scene.device.id, feature),
            )
        if pinned is not None:
            connection.execute(_PIN, (FAMILY, pinned, now, session))
    with hub.pool.connection() as connection, connection.transaction():
        order = access.decide(
            connection,
            session,
            now,
            catalog=hub.config.model_catalog,
            root_key=hub.config.platform_root_key,
            trigger=access.START,
        )
    assert order is not None
    assert order.kind is not None, order
    return str(session)


def volume(hub: Any, owner: psycopg.Connection[Any], session: str, keys: list[str]) -> None:
    """The volume around the live session `session` of the scene's writer, whose task is pinned (the template of the
    other tasks): sessions of many owners, most of them ended, with their orders, a long log of decisions, limits and
    observations, and the history under the writer's `keys`; then what autovacuum does after a load (`ANALYZE`, which
    needs the owner of the tables). The secondary indexes of the largest tables are built after the load
    (`deferred_indexes`). Shared with the route timing tests."""
    with deferred_indexes(owner, DEFERRED), hub.pool.connection() as connection, connection.transaction():
        [(task, org, device)] = connection.execute(
            "SELECT task_id, org_id, device_id FROM hub.session WHERE id = %s", (session,)
        ).fetchall()
        values: dict[str, Any] = {
            "task": task,
            "session": session,
            "org": org,
            "device": device,
            "now": hub.clock(),
            "owners": OWNERS,
            "live": LIVE,
            "sessions": SESSIONS,
            "tasks": PINNED - 1,
            "keys": keys,
        }
        clone(connection, "task", task, PINNED - 1, _TASK)
        connection.execute(_COMBINATIONS, values)
        clone(connection, "session", session, SESSIONS, _SESSION, **values)
        connection.execute(_ORDERS, values)
        connection.execute(_LOG, {**values, "count": DECISIONS})
        connection.execute(_LIMITS, {**values, "count": LIMITS})
        connection.execute(_HISTORY, values)
        connection.execute(_OBSERVATIONS, {**values, "count": OBSERVATIONS})
        connection.execute(_OBSERVED, values)
    owner.execute(f"ANALYZE {VOLUME_TABLES}")


def _estate(keys: Keys, owner: psycopg.Connection[Any], session: str) -> None:
    """The volume around the writer's pinned session `session` (`volume`) and the stored records of other owners."""
    writer = keys.bill.scene.writer.id
    # the history under the writer's keys of both programs: the same on the base, whose own keys name no family
    volume(keys.hub, owner, session, sorted({*_own(writer), limits.own_key(writer), limits.own_api_key(writer)}))
    [(record,)] = keys.rows("SELECT id FROM hub.credential WHERE owner_id = %s LIMIT 1", writer)
    with keys.hub.pool.connection() as connection, connection.transaction():
        clone(connection, "credential", record, CREDENTIALS, _RECORD)
    owner.execute("ANALYZE hub.credential")


def _slowest(call: Callable[[], object]) -> list[float]:
    """The durations of `TRIES` calls in seconds, each measured on its own (ADR-1191 section 2: every single call, no
    percentile); the slowest is the figure held to the bound."""
    return _slowest_prepared(lambda: None, call)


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


def _slowest_prepared(prepare: Callable[[], object], call: Callable[[], object]) -> list[float]:
    """`_slowest` of calls that each find what `prepare` made for them outside the measure. The first call is measured
    like every other. The test client's contract checks of a call's request and answer run right after its timer stops
    (`contracts_after`): the client's check of a JSON schema is no part of the hub's call (ADR-1191 section 2), and
    inside the call it fell into the first of identical calls only (`Contracts.validate_text` checks each text once)."""
    found = []
    for _ in range(TRIES):
        prepare()
        with contracts_after():
            started = time.perf_counter()
            call()
            found.append(time.perf_counter() - started)
    return found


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


def _orders(keys: Keys, session: str) -> int:
    """The orders the hub made for the session (a decision that gives the same order records none)."""
    [(count,)] = keys.rows("SELECT count(*) FROM hub.access_decision WHERE session_id = %s", session)
    return int(count)


def _outbox(keys: Keys, session: str, label: str) -> tuple[dict[str, list[float]], dict[str, int]]:
    """`POST /v1/device/outbox` with an observation (`429`), a success and a runner's refusal of `session`, each kind
    `TRIES` times through the hub's application; the figures, and how many orders of the session each kind changed
    (also printed). A changed order is the decision reacting to the fact (written, announced and audited after the
    push); on the base the pinned session's own step did not read its limits, so its order never changed there."""
    figures: dict[str, list[float]] = {}
    changed: dict[str, int] = {}
    pushes: tuple[tuple[str, Callable[[], object]], ...] = (
        ("access_observation", lambda: _ok(_observe(keys, session, "429"))),
        ("usage success", lambda: _ok(keys.bill.meter.usage(session, keys.device, output_tokens=7))),
        ("access_refused", lambda: _ok(_refuse(keys, session))),
    )
    for name, push in pushes:
        made = _orders(keys, session)
        figures[f"POST /v1/device/outbox ({name}, {label})"] = _slowest(push)
        changed[name] = _orders(keys, session) - made
        print(f"\nORDERS {label}, {name}: {changed[name]} changed")
    return figures, changed


STAYED = 200
"""The orders of the session whose newest order `_first_placement` measures, all on one access: far more than a
session gets in its life (an order changes only with its access or its wait)."""


def _first_placement(keys: Keys) -> dict[str, list[float]]:
    """The figures of the ADR-818 amendment of 2026-12-17: the order a refusal names at the newest of `STAYED` orders
    of a session that all named the same access (`limits.ordered_before`: its `EXISTS` finds no other access, so it
    reads every earlier order of the session - the worst case), and a `401` of a first placement within the grace
    pushed through the outbox - it now blocks the own subscription, and the hub decides again for the sessions on it.
    Before each push the session of the push before stops, the limits of the own subscription end and a new session
    is placed on it, so every push finds the same sessions on the record."""
    own = limits.own_key(keys.bill.scene.writer.id)
    figures: dict[str, list[float]] = {}
    keys.execute(
        "UPDATE hub.access_limit SET ended_at = %s WHERE access_key = %s AND ended_at IS NULL", _now(keys), own
    )
    stayed = _claude(keys)
    # its later orders name the same access, as decisions made again that kept it would
    keys.execute(
        "INSERT INTO hub.access_decision (id, session_id, seq, org_id, device_id, trigger, kind, source, chosen, wait,"
        " reason, candidates, applied, decided_at) SELECT gen_random_uuid(), d.session_id, n, d.org_id, d.device_id,"
        " d.trigger, d.kind, d.source, d.chosen, d.wait, d.reason, d.candidates, d.applied, d.decided_at"
        " FROM hub.access_decision d, generate_series(2, %s) n WHERE d.session_id = %s AND d.seq = 1",
        STAYED,
        stayed,
    )
    with keys.hub.pool.connection() as connection:
        # timed from the first call on, its result checked after
        before: list[Any] = []
        figures[f"_ORDERED at the newest of {STAYED} orders on one access (limits.ordered_before)"] = _slowest(
            lambda: before.append(limits.ordered_before(connection, UUID(stayed), STAYED))
        )
        found = before[0]
        assert found is not None
        assert found[2] is False
    keys.execute("UPDATE hub.session SET state = 'stopped' WHERE id = %s", stayed)
    placed: list[str] = []

    def place() -> None:
        if placed:
            keys.execute("UPDATE hub.session SET state = 'stopped' WHERE id = %s", placed[-1])
        keys.execute(
            "UPDATE hub.access_limit SET ended_at = %s WHERE access_key = %s AND ended_at IS NULL", _now(keys), own
        )
        placed.append(_claude(keys))

    figures["POST /v1/device/outbox (access_observation 401 of a first placement)"] = _slowest_prepared(
        place, lambda: _ok(_observe(keys, placed[-1], "401"))
    )
    assert _blocks(keys, own) == 1
    return figures


def _after_only(keys: Keys, codex: str, own: str, now: datetime) -> dict[str, list[float]]:
    """The figures of this change's own calls: the decision after a stored record of the second program and a reading
    under the family's keys."""
    writer = keys.bill.scene.writer.id
    figures: dict[str, list[float]] = {}

    # the routes that store the second program's own subscription (`PUT /v1/me/credentials/{kind}`,
    # `PUT /v1/device/credentials/{owner}/{kind}`) leave the decision for right after their answer; the worker's first
    # transaction of it (`occasions.credential_sessions`, `agent_hub.models.pending`) ends the blocks of the family's
    # key (`limits.renewed`): each call finds one to end
    def stored() -> None:
        with keys.hub.pool.connection() as connection, connection.transaction():
            occasions.credential_sessions(
                connection,
                UUID(writer),
                f"{FAMILY}_subscription",
                now,
                config=keys.hub.config,
                stored=keys.hub.clock(),
            )

    figures["occasions.credential_sessions (openai_subscription stored)"] = _slowest_prepared(
        lambda: _block(keys, own, codex, now), stored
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
        # timed from the first call on, its result checked after
        unserved: list[Any] = []
        figures["occasions.unserved (own:<family>:<owner>)"] = _slowest(
            lambda: unserved.append(occasions.unserved(connection, read, keys.hub.config))
        )
        assert unserved[0] == without
    return figures


def _unavailable(keys: Keys, waiting: str) -> dict[str, list[float]]:
    """`POST /v1/device/outbox` with a `quota` item of the writer's own subscription that the usage endpoint refused
    (`unavailable`), from the device that polls the writer, while the session `waiting` waits on that subscription:
    since the ADR-818 amendment of 2026-12-17 the hub decides again for it after the push (on the base it did not).
    Measured on both sources, the same push each time."""
    meter, writer = keys.bill.meter, keys.bill.scene.writer
    assert _current_wait(keys, waiting)

    def push() -> None:
        meter.desk.online(meter.low)
        body = {"owner_id": writer.id, "unavailable": True, "fetched_at": format_time(_now(keys))}
        _ok(meter.status("quota", body, meter.low))

    return {
        "POST /v1/device/outbox (quota unavailable of the own subscription)": _slowest_prepared(
            lambda: _wait(keys, 1), push
        )
    }


def _current_wait(keys: Keys, session: str) -> bool:
    """The session's current order is a wait."""
    [(wait,)] = keys.rows("SELECT wait FROM hub.session_access WHERE session_id = %s", session)
    return wait is not None


def _new_login(keys: Keys, session: str, now: datetime) -> dict[str, list[float]]:
    """The statements of the ADR-818 amendment of 2026-12-17 (a new login of an own subscription ends its used-up
    mark), which the routes that store an own subscription run in the transaction of the write: the read whether the
    upload is a login of the same account (`accounts.same`) and the end of the `exhausted` marks of the own key
    (`occasions.new_version`, `_RENEWED_MARKS`) among the 250 ended ones of its history (`_HISTORY`) - each call finds
    one mark to end. The whole routes are measured in
    `tests/platform/hub/credentials/test_own_login_store_timing.py`."""
    writer = keys.bill.scene.writer.id
    own = limits.own_key(writer)
    figures: dict[str, list[float]] = {}
    with keys.hub.pool.connection() as connection:
        figures["SAME (accounts.same)"] = _slowest(lambda: accounts.same(connection, UUID(writer), "a" * 64))
    # the version a write of the next one expects: the stored one, so each call ends the mark
    found = keys.rows(occasions._STORED_VERSION, writer, "claude_subscription")
    stored = int(found[0][0]) if found else 0

    def mark() -> None:
        keys.execute(
            "INSERT INTO hub.access_limit (id, access_key, kind, reason, at, until, org_id, session_id, device_id,"
            " created_at) VALUES (gen_random_uuid(), %s, 'exhausted', 'retry_after', %s, %s, %s, %s, %s, %s)",
            own,
            now,
            now + timedelta(days=3),
            keys.org,
            session,
            keys.device.id,
            now,
        )

    def end() -> None:
        with keys.hub.pool.connection() as connection, connection.transaction():
            occasions.new_version(
                connection, UUID(writer), "claude_subscription", now, expected_version=stored, same_account=False
            )

    figures["occasions.new_version (claude_subscription, a mark to end)"] = _slowest_prepared(mark, end)
    [(open_marks,)] = keys.rows(
        "SELECT count(*) FROM hub.access_limit WHERE access_key = %s AND kind = 'exhausted' AND ended_at IS NULL", own
    )
    assert open_marks == 0
    return figures


@pytest.fixture
def pinned_estate(keys: Keys, owner: psycopg.Connection[Any], migrated_db: HubDatabase) -> str:
    """The writer's pinned session over the volume of `_estate`, before the test's call; the load runs as marked
    fixture setup (`tests/platform/hub/statement_budget.py`): its bulk inserts are the test's own SQL, reported with
    the test, not hub work."""
    _record(keys, "subscription")
    codex = _pinned(keys, "subscription")
    with statement_budget.fixture_setup("pinned_estate"):
        _estate(keys, owner, codex)
    quiet(migrated_db, *SEEDED)
    return codex


def _measured(keys: Keys, codex: str) -> dict[str, list[float]]:
    """The calls of the module docstring over the volume around the pinned session `codex`: their figures, and every
    assertion about what they read, answer and change. No time is judged here."""
    writer = keys.bill.scene.writer.id
    own, api = _own(writer)
    session = UUID(codex)
    now = _now(keys)
    with keys.hub.pool.connection() as connection:
        facts = access.facts_of(connection, codex, now, keys.hub.config.platform_root_key)
        assert facts is not None
        # timed from the first call on; the checks of the results and of the plans come after the timed calls
        results: dict[str, list[Any]] = {"ordered": [], "refused": []}
        figures = {
            "_ORDERED (limits.ordered)": _slowest(
                lambda: results["ordered"].append(limits.ordered(connection, session, 1))
            ),
            "_PLACED": _slowest(lambda: connection.execute(limits._PLACED, (session,)).fetchone()),
            "_REFUSED_ORDER": _slowest(
                lambda: results["refused"].append(connection.execute(limits._REFUSED_ORDER, (session, 1)).fetchone())
            ),
            "_SESSIONS (limits.sessions_on)": _slowest(lambda: limits.sessions_on(connection, [own, api])),
            "_SESSIONS waiting": _slowest(lambda: limits.sessions_on(connection, [own], waiting=True)),
            "_UNDECIDED (limits.undecided)": _slowest(lambda: limits.undecided(connection, now)),
            "_RENEWED (limits._renewed_since)": _slowest(
                lambda: limits._renewed_since(connection, own, now - timedelta(hours=1))
            ),
            "limits.refused": _slowest(lambda: limits.refused(connection, own, UUID(keys.device.id), now)),
            "limits.active": _slowest(lambda: limits.active(connection, [own], now)),
            "access.own_step": _slowest(lambda: access.own_step(connection, facts, "subscription")),
        }
        ordered = results["ordered"][0]
        assert ordered is not None
        assert ordered[0] == own
        assert results["refused"][0] == (own,)
        assert limits.sessions_on(connection, [own]) == [session]
        # the reads of the live sessions' orders start from the live sessions: their plans read hub.session through
        # an index that holds only them (LIVE_INDEXES) and never scan the table
        for statement, params in (
            (limits._SESSIONS, limits.sessions_values([own])),
            (limits._UNDECIDED, {"now": now}),
        ):
            nodes = _plan(connection, statement, params)
            scans = [node for node in nodes if node["Node Type"] == "Seq Scan" and _on_session(node)]
            assert scans == [], nodes
            assert any(node.get("Index Name") in LIVE_INDEXES for node in nodes), nodes
    figures["access.decide (pinned session)"] = _slowest(lambda: _decide(keys, codex, now, again=True))
    # the device's outbox (`POST /v1/device/outbox`, an open call of ADR-1191 section 5) with the items whose handlers
    # read the orders and limits this change touches (`agent_hub.models.outbox`: `limits.ordered`, `observe`,
    # `success`, `refuse`), each through the hub's application from the request to the last byte, past the grace of
    # the session's order - for a session of the first program, whose limits the base judged the same way already
    # (the like-for-like figure of the same work on both sources), and for the pinned session. The first program's
    # session goes first: on the base both sessions run under the same key (`own:<owner>`), and the pinned session's
    # streak would mark that key used up and move the first program's session before its own block.
    keys.bill.meter.subscribe(keys.bill.scene.writer)
    first = _claude(keys)
    _wait(keys, 120)
    timed, first_changed = _outbox(keys, first, "first program's session")
    figures.update(timed)
    # its streak marked the own subscription used up: the session waits on it
    figures.update(_unavailable(keys, first))
    timed, _pinned_changed = _outbox(keys, codex, "pinned session")
    figures.update(timed)
    figures.update(_first_placement(keys))
    figures.update(_after_only(keys, codex, own, now))
    if not BEFORE:  # the case of this change's own call (module docstring)
        figures.update(_new_login(keys, first, now))
    # the first program reacts as on the base: its streak's third `429` changes its order once, a success none, and
    # each runner's refusal of its order one
    assert first_changed == {"access_observation": 1, "usage success": 0, "access_refused": TRIES}, first_changed
    return figures


def test_the_second_programs_limit_statements_read_the_live_sessions_by_index(
    keys: Keys, owner: psycopg.Connection[Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """`_measured` in every test run, over the same scene at the sizes of `SMALL`: the reads of the live sessions'
    orders start from the live sessions, and each push changes the order as often as it should."""
    for name, size in SMALL.items():
        monkeypatch.setitem(globals(), name, size)
    _record(keys, "subscription")
    codex = _pinned(keys, "subscription")
    _estate(keys, owner, codex)
    _measured(keys, codex)


@pytest.mark.timing
@pytest.mark.timeout(900)
def test_the_second_programs_limit_statements_answer_within_the_maximum_at_production_volume(
    keys: Keys, pinned_estate: str
) -> None:
    figures = _measured(keys, pinned_estate)
    # one line per figure, each at the start of a line (pytest's progress may stand before the first print): the slowest
    # call (the figure held to the bound), then every call in milliseconds
    print(
        "".join(
            f"\nE-87 {name}: {max(found) * 1000:.1f} ms; every call ms {[round(value * 1000, 1) for value in found]}"
            for name, found in figures.items()
        )
    )
    assert all(max(found) < BOUND for found in figures.values()), figures
