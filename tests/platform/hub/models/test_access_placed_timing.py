"""U-HUB-models (timing, rule E-87, ADR-1191 sections 2 and 6): the count of the sessions on the subscriptions of a
model-access decision (`agent_hub.models.assigned.COUNT`) answers within the maximum, every single statement, and so
does the whole decision, however long the history of ended sessions is.

What counts is defined in [KONZEPT E-73](docs/platform/KONZEPT.md#e-73) alone. The two statements the count replaced
stand here as text (`OLD_LIVE`, `OLD_SINCE`, of pull request #2487): the live placements of each subscription, and
those after its reading. They are measured the same way in the same run.

Three volumes (`VOLUMES`), estimates, no production row was read:

- `production`: the figures production reported on 2026-12-24 - 18,895 orders that a runner carried out, twelve further
  subscriptions holding 4,416 of them (the largest 755);
- `growth`: 100,000 sessions, 85 % on ten further subscriptions;
- `history`: 300,000 sessions, 100 of them live, and 70 further subscriptions a decision compares.

One order a minute back in time; the first `Volume.live` sessions live, in every state a live session rests, starts or
works in; the subscriptions read five minutes ago, one a day ago and one never. Each statement is timed by the hub's own
measure (`agent_hub.http.timing`), by the client and by the database server (`EXPLAIN ANALYZE`), each of `TRIES` single
runs.

The whole decision before the change is measured by this same file on the source of the base branch, run with
`AGENT_HUB_E87_BEFORE=1` (`BEFORE`, as `tests/platform/hub/models/test_program_limits_timing.py` describes); CI never
sets the variable.

The bound is judged only by a measuring run (ADR-3753). What the count reads and sends is judged in every test run as
well, at `PLANS` (`test_the_count_reads_the_live_sessions_alone_and_sends_one_row_per_subscription`)."""

from __future__ import annotations

import json
import random
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from functools import partial
from typing import Any

import psycopg
import pytest

from agent_hub.crypto.ids import uuid7
from agent_hub.http import maximum, timing
from agent_hub.scheduler import settings
from tests.platform.hub import statement_budget
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.contract_checks import contracts_after
from tests.platform.hub.models.support import Keys
from tests.platform.hub.models.test_access import _decide, _further, _session
from tests.platform.hub.models.test_program_limits_timing import AFTER_ONLY, BEFORE, clone
from tests.platform.hub.quiet import quiet

if not BEFORE:  # the base branch has no such module (module docstring)
    from agent_hub.models import assigned

BOUND = maximum.DEFAULT_SECONDS
"""ADR-1191 section 1: every call and every statement within the maximum, each single one."""
TRIES = 20
OLD_LIVE = (
    "SELECT k.n, count(l.key), max(l.decided_at) FILTER (WHERE l.runs AND l.decided_at >= k.since)"
    " FROM unnest(%s::text[], %s::timestamptz[]) WITH ORDINALITY AS k(key, since, n)"
    " LEFT JOIN (SELECT a.key, a.wait IS NULL AS runs, a.decided_at"
    " FROM hub.session s JOIN hub.session_access a ON a.session_id = s.id"
    " WHERE s.state NOT IN ('stopped', 'failed') AND a.applied AND a.key = ANY(%s) AND a.session_id <> %s) l"
    " ON l.key = k.key GROUP BY k.n"
)
OLD_SINCE = (
    "SELECT k.n, x.placed FROM unnest(%s::text[], %s::timestamptz[]) WITH ORDINALITY AS k(key, since, n)"
    " CROSS JOIN LATERAL (SELECT count(*) AS placed FROM hub.session_access a"
    " WHERE a.key = k.key AND a.key IS NOT NULL AND a.applied AND COALESCE(a.placed_at, a.decided_at) > k.since"
    " AND a.session_id <> %s AND (SELECT true FROM hub.session s WHERE s.id = a.session_id)) x"
)


@dataclass(frozen=True)
class Volume:
    """A volume of the test (module docstring)."""

    sessions: int
    live: int
    candidates: tuple[int, ...]
    """The orders on each of the decision's further subscriptions."""
    elsewhere: int
    """The orders on subscriptions of other organizations; every other order names the session's own subscription."""


VOLUMES = {
    "production": Volume(18_895, 150, (755, 640, 520, 450, 400, 350, 300, 280, 250, 200, 150, 121), 7_000),
    "growth": Volume(100_000, 300, (8_500,) * 10, 0),
    "history": Volume(300_000, 100, (3_500,) * 70, 30_000),
}
PLANS = Volume(20_000, 60, (1_700,) * 10, 0)
"""The volume of the plans alone, enough that the planner reads the orders of the live sessions by key."""
_LIVE_STATES = "(ARRAY['working', 'idle', 'suspended', 'resuming', 'working', 'agent_starting'])[1 + i %% 6]"
_AGO = "%(now)s - i * interval '1 minute'"
_SESSION = {
    "id": "md5(%(prefix)s || i)::uuid",
    "task_id": "md5(%(prefix)s || 'task' || i)::uuid",
    "state": f"CASE WHEN i <= %(live)s THEN {_LIVE_STATES} WHEN i %% 7 = 0 THEN 'failed' ELSE 'stopped' END",
    "state_reason": "CASE WHEN i <= %(live)s AND i %% 6 = 2 THEN 'model_quota_exhausted' END",
    "created_at": _AGO,
    "active_at": _AGO,
}
"""Sessions of the writer's organization, the first `live` live, one a minute back in time."""
_ORDERS = f"""
INSERT INTO hub.session_access (session_id, seq, kind, source, key, wait, cause, applied, decided_at, placed_at)
SELECT md5(%(prefix)s || i)::uuid, 2, 'subscription', CASE WHEN k.key IS NULL THEN 'own' ELSE 'shared' END, k.key,
  CASE WHEN i %% 9 = 0 THEN '{{"until": "2026-12-08T13:00:00.000Z", "dfx_choice": false}}'::jsonb END,
  '{{"trigger": "start", "reason": null}}'::jsonb, true, {_AGO}, {_AGO}
FROM generate_series(1, %(sessions)s) i CROSS JOIN LATERAL (SELECT (%(keys)s::text[])[i] AS key) k
"""
"""Their orders, each on the subscription `keys` names for it (NULL: the session's own subscription); every ninth
waits."""
_TRANSITIONS = f"""
INSERT INTO hub.session_transition (session_id, seq, state, at, received_at)
SELECT md5(%(prefix)s || i)::uuid, n, (ARRAY['working', 'suspended'])[n], {_AGO}, {_AGO}
FROM generate_series(1, %(sessions)s) i CROSS JOIN generate_series(1, 2) n
"""
"""The end of the last work of every session, ended ones included; the count reads it for a suspended one alone."""


def _readings(now: datetime, count: int) -> list[datetime | None]:
    """The times of the subscriptions' readings: the first a day ago, the second never, the others five minutes ago."""
    return [now - timedelta(days=1), None, *[now - timedelta(minutes=5)] * (count - 2)]


def _probation(records: list[str], now: datetime) -> dict[str, datetime | None]:
    """One record on probation: its newest running placement is asked for."""
    return {records[2]: now - timedelta(hours=2)}


@pytest.fixture(autouse=True)
def bound(keys: Keys) -> Iterator[None]:
    settings.bind(keys.hub.config)
    yield
    settings.unbind()


@pytest.fixture(params=sorted(VOLUMES))
def estate(
    request: pytest.FixtureRequest, keys: Keys, owner: psycopg.Connection[Any], migrated_db: HubDatabase
) -> tuple[str, list[str], datetime, str]:
    """The volume (module docstring), loaded as the fixture's setup (`statement_budget.fixture_setup`): the asking
    session, the further subscriptions, the time of the decisions and the volume's name."""
    with statement_budget.fixture_setup("estate"):
        name = str(request.param)
        return (*_load(keys, owner, migrated_db, VOLUMES[name]), name)


@pytest.fixture
def small(keys: Keys, owner: psycopg.Connection[Any], migrated_db: HubDatabase) -> tuple[str, list[str], datetime]:
    """The volume `PLANS`, loaded as the fixture's setup like `estate`: a measuring run judges every statement of a
    test's call, also its own load."""
    with statement_budget.fixture_setup("small"):
        return _load(keys, owner, migrated_db, PLANS)


def _load(
    keys: Keys, owner: psycopg.Connection[Any], migrated_db: HubDatabase, volume: Volume
) -> tuple[str, list[str], datetime]:
    now = keys.hub.clock()
    writer = keys.bill.scene.writer.id
    records = [
        _further(keys, writer) if fetched is None else _further(keys, writer, 10.0, fetched=fetched)
        for fetched in _readings(now, len(volume.candidates))
    ]
    others = [uuid7() for _ in range(40)]
    placed: list[str | None] = []
    for record, count in zip(records, volume.candidates, strict=True):
        placed += [record] * count
    placed += [others[number % len(others)] for number in range(volume.elsewhere)]
    placed += [None] * (volume.sessions - len(placed))
    random.Random(7).shuffle(placed)
    template = _session(keys)
    values = {"now": now, "live": volume.live, "prefix": f"placed-{uuid7()}"}
    with keys.hub.pool.connection() as connection, connection.transaction():
        clone(connection, "session", template, volume.sessions, _SESSION, **values)
        connection.execute(_ORDERS, {**values, "keys": placed, "sessions": volume.sessions})
        connection.execute(_TRANSITIONS, {**values, "sessions": volume.sessions})
    owner.execute("ANALYZE hub.session, hub.session_access, hub.session_transition")
    quiet(migrated_db, "hub.session", "hub.session_access", "hub.session_transition")
    return _session(keys), records, now


def _timed(call: Callable[[], object]) -> list[float]:
    """The durations of `TRIES` calls in seconds, each on its own (ADR-1191 section 2: every single call)."""
    found = []
    for _ in range(TRIES):
        with contracts_after():
            started = time.perf_counter()
            call()
            found.append(time.perf_counter() - started)
    return found


def _nodes(node: dict[str, Any]) -> Iterator[dict[str, Any]]:
    yield node
    for child in node.get("Plans", []):
        yield from _nodes(child)


@dataclass(frozen=True)
class Server:
    """What the database server says of one run of a statement (`EXPLAIN ANALYZE`)."""

    seconds: float
    compiled: bool
    """It compiled the plan (JIT)."""
    met: dict[str, int]
    """The most rows one node met of each table of the sessions, those it filtered out included."""


def _server(connection: Any, statement: str, params: Any) -> Server:
    [(found,)] = connection.execute(f"EXPLAIN (ANALYZE, FORMAT JSON) {statement}", params).fetchall()
    [document] = json.loads(found) if isinstance(found, str) else found
    met: dict[str, int] = {}
    for node in _nodes(document["Plan"]):
        table = str(node.get("Relation Name"))
        if table in ("session", "session_access", "session_transition"):
            removed = node.get("Rows Removed by Filter", 0) + node.get("Rows Removed by Index Recheck", 0)
            rows = round((node["Actual Rows"] + removed) * node["Actual Loops"])
            met[table] = max(met.get(table, 0), rows)
    return Server(float(document["Execution Time"]) / 1000, "JIT" in document, met)


def _largest(owner: str, statement: str) -> float:
    """The largest duration of `statement` under `owner` in the hub's measure, in seconds."""
    shape = timing.shape_of(statement)
    found = [
        item.largest
        for item in timing.TIMINGS.snapshot().statements
        if item.owner.endswith(owner) and item.shape.digest == shape.digest
    ]
    assert found, f"the hub's measure holds no statement {shape.text!r} of {owner}"
    return max(found)


@dataclass
class Measured:
    """The figures of one volume (module docstring), by label: client durations, the hub's largest, the server's run and
    the rows sent to the hub."""

    client: dict[str, list[float]] = field(default_factory=dict)
    hub: dict[str, float] = field(default_factory=dict)
    server: dict[str, Server] = field(default_factory=dict)
    rows: dict[str, int] = field(default_factory=dict)


COUNT = "after: assigned.COUNT"


def _statements(session: str, records: list[str], now: datetime) -> dict[str, tuple[str, Any]]:
    """The statements that count for a decision over `records`, with their values: the two before the change and, on
    the changed source, the one after it."""
    since = [(key, at) for key, at in zip(records, _readings(now, len(records)), strict=True) if at is not None]
    probation = _probation(records, now)
    found: dict[str, tuple[str, Any]] = {
        "before: live": (OLD_LIVE, (records, [probation.get(key) for key in records], records, session)),
        "before: since": (OLD_SINCE, ([key for key, _at in since], [at for _key, at in since], session)),
    }
    if not BEFORE:
        found[COUNT] = (assigned.COUNT, assigned.values(session, records, probation, now))
    return found


def _rows(connection: Any, statement: str, params: Any) -> list[Any]:
    return list(connection.execute(statement, params).fetchall())


def _measure(connection: Any, session: str, records: list[str], now: datetime, name: str) -> Measured:
    found = Measured()
    for label, (statement, params) in _statements(session, records, now).items():
        owner = f"access-placed-{name}-{label.replace(' ', '')}"
        with timing.attributed(owner), connection.transaction():
            if label.startswith("before"):
                connection.execute("SET LOCAL jit = off")  # as the decision ran them
            found.client[label] = _timed(partial(_rows, connection, statement, params))
            found.rows[label] = len(_rows(connection, statement, params))
        found.hub[label] = _largest(owner, statement)
        with connection.transaction():
            if label.startswith("before"):
                connection.execute("SET LOCAL jit = off")
            found.server[label] = _server(connection, statement, params)
    return found


def _judge_reads(found: Server, rows: int, volume: Volume) -> None:
    """One row per subscription goes to the hub, and no node meets more rows than there are live sessions (and the few
    the test itself makes): an ended session, its order and its transitions are never read."""
    assert rows == len(volume.candidates)
    assert found.met, "the plan reads no table of the sessions"
    # two transitions of each live session
    most = {"session_transition": 2 * volume.live}
    assert all(met <= most.get(table, volume.live + 10) for table, met in found.met.items()), found


def _report(name: str, found: Measured, decided: list[timing.StatementFigures]) -> None:
    volume, side = VOLUMES[name], "base branch" if BEFORE else "this change"
    head = f"\nE-87 {name}"
    lines = [
        f"{head} volume: {volume.sessions} sessions, {volume.live} live, {sum(volume.candidates)} orders on the"
        f" {len(volume.candidates)} candidates; decision of the {side}"
    ]
    for label, values in found.client.items():
        every = [round(value * 1000, 1) for value in values]
        lines.append(f"{head} {label}: client slowest {max(every)} ms, every call {every}")
    for label, server in found.server.items():
        lines.append(
            f"{head} {label}: hub largest {found.hub[label] * 1000:.2f} ms, server {server.seconds * 1000:.2f} ms,"
            f" jit {server.compiled}, met {server.met}, {found.rows[label]} rows to the hub"
        )
    for item in sorted(decided, key=lambda item: -item.largest)[:5]:
        lines.append(f"{head} decide statement {item.largest * 1000:.1f} ms x{item.count}: {item.shape.text[:100]}")
    print("".join(lines))


@AFTER_ONLY
def test_the_count_reads_the_live_sessions_alone_and_sends_one_row_per_subscription(
    keys: Keys, small: tuple[str, list[str], datetime]
) -> None:
    session, records, now = small
    statement, params = _statements(session, records, now)[COUNT]
    with keys.hub.pool.connection() as connection:
        rows = connection.execute(statement, params).fetchall()
        _judge_reads(_server(connection, statement, params), len(rows), PLANS)
    assert sum(int(row[1]) for row in rows) > 0  # the volume is no empty one


@pytest.mark.timing
@pytest.mark.timeout(1200)
def test_the_sessions_of_a_decision_are_counted_within_the_maximum(
    keys: Keys, estate: tuple[str, list[str], datetime, str]
) -> None:
    session, records, now, name = estate
    with keys.hub.pool.connection() as connection:
        found = _measure(connection, session, records, now, name)
    # the whole decision of a session over these candidates, every statement of it in the hub's measure
    owner = f"access-placed-{name}-decide"
    with timing.attributed(owner):
        found.client["access.decide (start)"] = _timed(lambda: _decide(keys, session, now))
    decided = [item for item in timing.TIMINGS.snapshot().statements if item.owner.endswith(owner)]
    _report(name, found, decided)
    if BEFORE:
        return
    # at the smallest volume the planner may read the orders whole and hash them, a few milliseconds
    if name != "production":
        _judge_reads(found.server[COUNT], found.rows[COUNT], VOLUMES[name])
    assert max(found.client[COUNT]) < BOUND, found.client
    assert max(found.client["access.decide (start)"]) < BOUND, found.client
    assert found.hub[COUNT] < BOUND, found.hub
    assert found.server[COUNT].seconds < BOUND, found.server
    assert all(item.largest < BOUND for item in decided), [(item.shape.text, item.largest) for item in decided]
