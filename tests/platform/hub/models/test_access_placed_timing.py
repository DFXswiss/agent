"""U-HUB-models (timing, rule E-87, ADR-1191 sections 2 and 6): the placements a model-access decision counts are read
within 100 ms at 100,000 sessions placed on the organization's subscriptions over time, every single statement.

The decision read the order of every session ever placed on its candidates (`OLD_PLACED` of
`tests/platform/hub/models/test_access_placed.py`): an ended session's order stays in `hub.session_access` for good
(E-66), so the read grew with the history and ran in every pass of the job `models.access_review`. It now reads the
live sessions from `session_live` (`access.PLACED`) and counts the others after each reading by the index
`session_access_placed` (`access.PLACED_SINCE`, hub migration 20261224093006_session_access_placed).

The volume (`_load`): `SESSIONS` sessions of the writer's organization, `LIVE` of them live, most placed on one of
`RECORDS` further subscriptions released for the organization, one placement a minute back in time; the subscriptions
read five minutes ago, one a day ago, one never. It is an estimate of production's: no production row was read. Each
statement is timed by the hub's own measure (`agent_hub.http.timing`, the statement's largest duration under the
test's owner), by the client and by the database server (`EXPLAIN ANALYZE`); the read before the change is measured
the same way in the same run and printed as the figure before (it decides nothing)."""

from __future__ import annotations

import json
import time
from collections.abc import Callable, Iterator
from datetime import datetime, timedelta
from typing import Any

import psycopg
import pytest

from agent_hub.http import timing
from agent_hub.models import access
from agent_hub.scheduler import settings
from tests.platform.hub import statement_budget
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.contract_checks import contracts_after
from tests.platform.hub.models.support import Keys
from tests.platform.hub.models.test_access import _decide, _further, _session
from tests.platform.hub.models.test_access_placed import OLD_PLACED
from tests.platform.hub.models.test_program_limits_timing import clone
from tests.platform.hub.quiet import quiet

pytestmark = pytest.mark.timing

BOUND = 0.1
"""ADR-1191 section 1: every call and every statement within 100 ms, each single one."""
TRIES = 20
SESSIONS = 100_000
LIVE = 300
RECORDS = 10
OWNER = "access-placed-timing"
"""The owner of the timed statements in the hub's measure (`timing.attributed`)."""
_SESSION = {
    "id": "md5('placed' || i)::uuid",
    "task_id": "md5('placed-task' || i)::uuid",
    "state": "CASE WHEN i <= %(live)s THEN 'working' WHEN i %% 7 = 0 THEN 'failed' ELSE 'stopped' END",
    "created_at": "%(now)s - i * interval '1 minute'",
}
"""Sessions of the writer's organization, the first `LIVE` live, one a minute back in time."""
_ORDERS = """
INSERT INTO hub.session_access (session_id, seq, kind, source, key, wait, cause, applied, decided_at, placed_at)
SELECT md5('placed' || i)::uuid, 1, 'subscription', CASE WHEN i %% 20 < 17 THEN 'shared' ELSE 'own' END,
  CASE WHEN i %% 20 < 17 THEN (%(records)s::text[])[1 + i %% %(count)s] END, NULL,
  '{"trigger": "start", "reason": null}'::jsonb, true,
  %(now)s - i * interval '1 minute', %(now)s - i * interval '1 minute'
FROM generate_series(1, %(sessions)s) i
"""
"""Their orders: 85 % on one of the further subscriptions, the others on their own subscription."""


def _readings(now: datetime) -> list[datetime | None]:
    """The times of the subscriptions' readings: the first a day ago, the second never, the others five minutes ago."""
    return [now - timedelta(days=1), None, *[now - timedelta(minutes=5)] * (RECORDS - 2)]


@pytest.fixture(autouse=True)
def bound(keys: Keys) -> Iterator[None]:
    settings.bind(keys.hub.config)
    yield
    settings.unbind()


@pytest.fixture
def estate(keys: Keys, owner: psycopg.Connection[Any], migrated_db: HubDatabase) -> tuple[str, list[str], datetime]:
    """The volume (module docstring), loaded as the fixture's setup (`statement_budget.fixture_setup`): the asking
    session, the further subscriptions and the time of the decisions."""
    with statement_budget.fixture_setup("estate"):
        return _load(keys, owner, migrated_db)


def _load(keys: Keys, owner: psycopg.Connection[Any], migrated_db: HubDatabase) -> tuple[str, list[str], datetime]:
    now = keys.hub.clock()
    writer = keys.bill.scene.writer.id
    # a record never read counts the live placements alone
    records = [
        _further(keys, writer) if fetched is None else _further(keys, writer, 10.0, fetched=fetched)
        for fetched in _readings(now)
    ]
    template = _session(keys)
    with keys.hub.pool.connection() as connection, connection.transaction():
        clone(connection, "session", template, SESSIONS, _SESSION, now=now, live=LIVE)
        connection.execute(_ORDERS, {"now": now, "records": records, "count": RECORDS, "sessions": SESSIONS})
    owner.execute("ANALYZE hub.session, hub.session_access")
    quiet(migrated_db, "hub.session", "hub.session_access")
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


def _server(connection: Any, statement: str, params: tuple[Any, ...]) -> tuple[float, list[str]]:
    """The server's execution time of `statement` in seconds (`EXPLAIN ANALYZE`) and the tables it scans whole."""
    [(found,)] = connection.execute(f"EXPLAIN (ANALYZE, FORMAT JSON) {statement}", params).fetchall()
    document = json.loads(found) if isinstance(found, str) else found
    scanned = [
        str(node.get("Relation Name")) for node in _nodes(document[0]["Plan"]) if node.get("Node Type") == "Seq Scan"
    ]
    return float(document[0]["Execution Time"]) / 1000, scanned


def _largest(shape: timing.Shape) -> float:
    """The largest duration of the statement `shape` under the test's owner in the hub's measure, in seconds."""
    found = [
        item.largest
        for item in timing.TIMINGS.snapshot().statements
        if OWNER in item.owner and item.shape.digest == shape.digest
    ]
    assert found, f"the hub's measure holds no statement {shape.text!r} of {OWNER}"
    return max(found)


def test_the_placements_of_a_decision_are_read_within_100_ms_at_100000_sessions(
    keys: Keys, estate: tuple[str, list[str], datetime]
) -> None:
    session, records, now = estate
    readings = _readings(now)
    wanted = list(zip(records, readings, strict=True))
    since = [(key, at) for key, at in wanted if at is not None]
    figures: dict[str, list[float]] = {}
    server: dict[str, float] = {}
    with keys.hub.pool.connection() as connection:
        # before: the read of every order ever placed (the figure before the change; it decides nothing)
        before = _timed(lambda: connection.execute(OLD_PLACED, (records, session)).fetchall())
        server["before: the full read"], _scanned = _server(connection, OLD_PLACED, (records, session))
        with timing.attributed(OWNER):
            live: dict[str, list[datetime]] = {}
            figures["access.PLACED"] = _timed(lambda: live.update(access.placements(connection, session, records)[0]))
            figures["access.PLACED_SINCE"] = _timed(lambda: access.counted(connection, session, live, wanted))
        server["access.PLACED"], scanned_live = _server(connection, access.PLACED, (records, session))
        server["access.PLACED_SINCE"], scanned_since = _server(
            connection,
            access.PLACED_SINCE,
            ([key for key, _at in since], [at for _key, at in since], session),
        )
        hub = {
            "access.PLACED": _largest(timing.shape_of(access.PLACED)),
            "access.PLACED_SINCE": _largest(timing.shape_of(access.PLACED_SINCE)),
        }
        counts = access.counted(connection, session, live, wanted)
    # the whole decision of a session over these candidates, every statement of it in the hub's measure
    with timing.attributed(OWNER + "-decide"):
        figures["access.decide (start)"] = _timed(lambda: _decide(keys, session, now))
    decided = [item for item in timing.TIMINGS.snapshot().statements if OWNER + "-decide" in item.owner]
    print(
        f"\nE-87 before, the full read: client {max(before) * 1000:.1f} ms (slowest of {TRIES}), server"
        f" {server['before: the full read'] * 1000:.1f} ms"
        + "".join(
            f"\nE-87 {name}: client {max(found) * 1000:.1f} ms (slowest of {TRIES}); every call ms"
            f" {[round(value * 1000, 1) for value in found]}"
            for name, found in figures.items()
        )
        + "".join(f"\nE-87 {name}: hub {value * 1000:.2f} ms (largest)" for name, value in hub.items())
        + "".join(f"\nE-87 {name}: server {value * 1000:.2f} ms" for name, value in server.items())
        + "".join(
            f"\nE-87 decide statement {item.largest * 1000:.1f} ms x{item.count}: {item.shape.text[:100]}"
            for item in sorted(decided, key=lambda found: -found.largest)[:5]
        )
    )
    # the volume is what the module docstring says: thousands of ended placements on each subscription
    assert len(live[records[2]]) < LIVE
    assert counts[(records[0], readings[0])] > 100  # a day of placements after the day-old reading
    assert counts[(records[1], None)] == len(live.get(records[1], ()))
    assert scanned_live == [], scanned_live
    assert scanned_since == [], scanned_since
    assert all(max(found) < BOUND for found in figures.values()), figures
    assert all(value < BOUND for value in hub.values()), hub
    assert server["access.PLACED"] < BOUND, server
    assert server["access.PLACED_SINCE"] < BOUND, server
    assert all(item.largest < BOUND for item in decided), [(item.shape.text, item.largest) for item in decided]
