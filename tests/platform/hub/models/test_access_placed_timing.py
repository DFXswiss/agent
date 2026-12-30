"""U-HUB-models (timing, rule E-87, ADR-1191 sections 2 and 6): the placements a model-access decision counts are
counted by the database within the maximum, every single statement, at a volume like production's and at 100,000
sessions.

The decision read the order of every session ever placed on its candidates (`OLD_PLACED` of
`tests/platform/hub/models/test_access_placed.py`) and counted them in Python: an ended session's order stays in
`hub.session_access` for good (E-66), so the rows sent to the hub grew with the history, and the job
`models.access_review` ran the read for every live session on a further subscription in every pass. Now the database
counts: `access.PLACED` returns one row per subscription for the live sessions (from `session_live`) and
`access.PLACED_SINCE` one count per subscription and reading time by the index `session_access_placed` (hub migration
20261224094832_session_access_placed).

Two volumes (`VOLUMES`), estimates, no production row was read:

- `production`: the figures production reported on 2026-12-24 - 18,895 orders that a runner carried out, the
  decision's twelve further subscriptions holding 4,416 of them (the largest 755), 94 runs of the read in a pass of the
  job; the other orders on subscriptions of other organizations or on the sessions' own subscriptions;
- `growth`: 100,000 sessions, 85 % on ten further subscriptions, as the history grows.

One placement a minute back in time; the first `Volume.live` sessions live; the subscriptions read five minutes ago,
one a day ago and one never. Each statement is timed by the hub's own measure (`agent_hub.http.timing`, its largest
duration under the test's owner), by the client and by the database server (`EXPLAIN ANALYZE`), each of `TRIES` single
runs and a pass of `PASS` runs. At the volume like production's the read before the change and its counting in Python
are measured the same way in the same run and printed as the figures before (they decide nothing), and the answers of
both are compared.

The bound is judged only by a measuring run (ADR-3753). What the statements read and send and the answers of both reads
are judged in every test run as well, at `PLANS`
(`test_the_placements_of_a_decision_are_counted_by_index_one_row_per_subscription`)."""

from __future__ import annotations

import json
import random
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any

import psycopg
import pytest

from agent_hub.crypto.ids import uuid7
from agent_hub.http import maximum, timing
from agent_hub.models import access
from agent_hub.scheduler import settings
from tests.platform.hub import statement_budget
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.contract_checks import contracts_after
from tests.platform.hub.models.support import Keys
from tests.platform.hub.models.test_access import _decide, _further, _session
from tests.platform.hub.models.test_access_placed import OLD_PLACED, new_answers, old_answers
from tests.platform.hub.models.test_program_limits_timing import LIVE_INDEXES, clone
from tests.platform.hub.quiet import quiet

BOUND = maximum.DEFAULT_SECONDS
"""ADR-1191 section 1: every call and every statement within the maximum, each single one."""
TRIES = 20
PASS = 94
"""Runs of the read in one pass of the job `models.access_review`, as production reported."""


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
}
PLANS = Volume(20_000, 60, (1_700,) * 10, 0)
"""The volume of the plans alone: `growth` with a fifth of its rows, enough that the planner reads the orders of the
live sessions by key as it does there."""
_SESSION = {
    "id": "md5(%(prefix)s || i)::uuid",
    "task_id": "md5(%(prefix)s || 'task' || i)::uuid",
    "state": "CASE WHEN i <= %(live)s THEN 'working' WHEN i %% 7 = 0 THEN 'failed' ELSE 'stopped' END",
    "created_at": "%(now)s - i * interval '1 minute'",
}
"""Sessions of the writer's organization, the first `live` live, one a minute back in time."""
_ORDERS = """
INSERT INTO hub.session_access (session_id, seq, kind, source, key, wait, cause, applied, decided_at, placed_at)
SELECT md5(%(prefix)s || i)::uuid, 1, 'subscription', CASE WHEN k.key IS NULL THEN 'own' ELSE 'shared' END, k.key,
  CASE WHEN i %% 9 = 0 THEN '{"until": "2026-12-08T13:00:00.000Z", "dfx_choice": false}'::jsonb END,
  '{"trigger": "start", "reason": null}'::jsonb, true,
  %(now)s - i * interval '1 minute', %(now)s - i * interval '1 minute'
FROM generate_series(1, %(sessions)s) i CROSS JOIN LATERAL (SELECT (%(keys)s::text[])[i] AS key) k
"""
"""Their orders, each on the subscription `keys` names for it (NULL: the session's own subscription); every ninth
waits."""


def _readings(now: datetime, count: int) -> list[datetime | None]:
    """The times of the subscriptions' readings: the first a day ago, the second never, the others five minutes ago."""
    return [now - timedelta(days=1), None, *[now - timedelta(minutes=5)] * (count - 2)]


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


def _load(
    keys: Keys, owner: psycopg.Connection[Any], migrated_db: HubDatabase, volume: Volume
) -> tuple[str, list[str], datetime]:
    now = keys.hub.clock()
    writer = keys.bill.scene.writer.id
    # a record never read counts the live placements alone
    records = [
        _further(keys, writer) if fetched is None else _further(keys, writer, 10.0, fetched=fetched)
        for fetched in _readings(now, len(volume.candidates))
    ]
    others = [uuid7() for _ in range(40)]
    assigned: list[str | None] = []
    for record, count in zip(records, volume.candidates, strict=True):
        assigned += [record] * count
    assigned += [others[number % len(others)] for number in range(volume.elsewhere)]
    assigned += [None] * (volume.sessions - len(assigned))
    random.Random(7).shuffle(assigned)
    template = _session(keys)
    prefix = f"placed-{uuid7()}"
    with keys.hub.pool.connection() as connection, connection.transaction():
        clone(connection, "session", template, volume.sessions, _SESSION, now=now, live=volume.live, prefix=prefix)
        connection.execute(_ORDERS, {"now": now, "keys": assigned, "sessions": volume.sessions, "prefix": prefix})
    owner.execute("ANALYZE hub.session, hub.session_access")
    quiet(migrated_db, "hub.session", "hub.session_access")
    return _session(keys), records, now


def _timed(call: Callable[[], object], tries: int = TRIES) -> list[float]:
    """The durations of `tries` calls in seconds, each on its own (ADR-1191 section 2: every single call)."""
    found = []
    for _ in range(tries):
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


def _largest(owner: str, shape: timing.Shape) -> float:
    """The largest duration of the statement `shape` under `owner` in the hub's measure, in seconds."""
    found = [
        item.largest
        for item in timing.TIMINGS.snapshot().statements
        if item.owner.endswith(owner) and item.shape.digest == shape.digest
    ]
    assert found, f"the hub's measure holds no statement {shape.text!r} of {owner}"
    return max(found)


@dataclass
class Measured:
    """The figures of one volume (module docstring), by label: client durations, the hub's largest, the server's
    execution time, the rows sent to the hub and the tables read whole."""

    figures: dict[str, list[float]] = field(default_factory=dict)
    hub: dict[str, float] = field(default_factory=dict)
    server: dict[str, float] = field(default_factory=dict)
    rows: dict[str, int] = field(default_factory=dict)
    scanned: dict[str, list[str]] = field(default_factory=dict)


def _statements(session: str, records: list[str], now: datetime) -> dict[str, tuple[str, tuple[Any, ...]]]:
    """The two statements that count, by label, with the values of the decision."""
    since = [(key, at) for key, at in zip(records, _readings(now, len(records)), strict=True) if at is not None]
    probation = _probation(records, now)
    return {
        "after: access.PLACED": (access.PLACED, (records, [probation.get(key) for key in records], records, session)),
        "after: access.PLACED_SINCE": (
            access.PLACED_SINCE,
            ([key for key, _at in since], [at for _key, at in since], session),
        ),
    }


def _probation(records: list[str], now: datetime) -> dict[str, datetime]:
    """One record on probation: its newest running placement."""
    return {records[2]: now - timedelta(hours=2)}


def _same_answers(connection: Any, session: str, records: list[str], now: datetime) -> None:
    """The read before the change and the counts of the database give the same answers at the volume, for the readings
    and the probation of the decision."""
    readings, sinces = _readings(now, len(records)), [None, _probation(records, now)[records[2]]]
    assert new_answers(connection, session, records, readings, sinces) == old_answers(
        connection, session, records, readings, sinces
    )


def _judge_reads(
    records: list[str], now: datetime, rows: dict[str, int], scanned: dict[str, list[str]], *, by_key: bool
) -> None:
    """One row per subscription goes to the hub, and what the two statements read whole: never `hub.session`, and with
    `by_key` no table at all."""
    assert rows["after: access.PLACED"] == len(records)
    assert rows["after: access.PLACED_SINCE"] == len([at for at in _readings(now, len(records)) if at is not None])
    # the live sessions always come from `session_live`; at the small volume like production's the planner may read the
    # orders whole and hash them (a few milliseconds), at 100,000 sessions it reads them by key per live session
    assert "session" not in scanned["after: access.PLACED"], scanned
    if by_key:
        assert scanned["after: access.PLACED"] == [], scanned
    assert scanned["after: access.PLACED_SINCE"] == [], scanned


LOOKUPS: dict[str, dict[str, tuple[str, ...]]] = {
    "after: access.PLACED": {"session_access": ("(session_id = s.id)",)},
    "after: access.PLACED_SINCE": {
        "session_access": ("(key = k.key)", " > k.since)"),
        "session": ("(id = a.session_id)",),
    },
}
"""What every read of a table has in its index condition, by statement; the live sessions of `access.PLACED` come from a
partial index that holds them alone (`LIVE_INDEXES`)."""


def _judge_lookups(connection: Any, statements: dict[str, tuple[str, tuple[Any, ...]]]) -> None:
    """Both statements read each table of `LOOKUPS`, and every read looks its rows up by the key named there: an index
    read whole is no sequential scan, but no lookup either."""
    for label, (statement, params) in statements.items():
        [(found,)] = connection.execute(f"EXPLAIN (FORMAT JSON) {statement}", params).fetchall()
        document = json.loads(found) if isinstance(found, str) else found
        nodes = list(_nodes(document[0]["Plan"]))
        for table, keys in LOOKUPS[label].items():
            reads = [node for node in nodes if node.get("Relation Name") == table]
            assert reads, (label, table, nodes)
            for node in reads:
                # a bitmap heap scan carries the condition of its index scan as its recheck condition
                condition = str(node.get("Index Cond") or node.get("Recheck Cond"))
                assert all(key in condition for key in keys), (label, node)
        if label == "after: access.PLACED":
            live = [node.get("Index Name") for node in nodes if node.get("Relation Name") == "session"]
            assert live, (label, nodes)
            assert set(live) <= LIVE_INDEXES, (label, live)


def _measure(connection: Any, session: str, records: list[str], now: datetime, name: str) -> Measured:
    """The read before and after the change at the volume `name`. The read before is measured at the volume like
    production's only: at 100,000 sessions it is the statement this change repairs and may reach the bound on a slow
    machine, which would fail the statement budget; the answers of both are compared there as well."""
    owner = f"access-placed-{name}"
    readings = _readings(now, len(records))
    wanted = list(zip(records, readings, strict=True))
    probation = _probation(records, now)
    found = Measured()

    def before() -> None:
        # the read before the change and the decision's counting of its rows in Python (`old_answers`)
        old_answers(connection, session, records, readings, [probation.get(records[2])])

    def after() -> None:
        live = access.placements(connection, session, records, probation)
        access.counted(connection, session, live, wanted)

    statements: dict[str, tuple[str, tuple[Any, ...]]] = {
        "before: OLD_PLACED": (OLD_PLACED, (records, session)),
        **_statements(session, records, now),
    }
    if name == "production":
        with timing.attributed(owner + "-before"):
            found.figures["before: read and count in Python"] = _timed(before)
            found.figures[f"before: a pass of {PASS} runs (total)"] = [sum(_timed(before, PASS))]
        found.hub["before: OLD_PLACED"] = _largest(owner + "-before", timing.shape_of(OLD_PLACED))
    else:
        del statements["before: OLD_PLACED"]
    with timing.attributed(owner):
        found.figures["after: PLACED and PLACED_SINCE"] = _timed(after)
        found.figures[f"after: a pass of {PASS} runs (total)"] = [sum(_timed(after, PASS))]
    found.hub["after: access.PLACED"] = _largest(owner, timing.shape_of(access.PLACED))
    found.hub["after: access.PLACED_SINCE"] = _largest(owner, timing.shape_of(access.PLACED_SINCE))
    connection.execute(access.NO_JIT)  # as `counted` runs it
    for label, (statement, params) in statements.items():
        found.server[label], found.scanned[label] = _server(connection, statement, params)
        found.rows[label] = len(connection.execute(statement, params).fetchall())
    if name == "production":
        _same_answers(connection, session, records, now)
    return found


def _report(name: str, records: list[str], found: Measured, decided: list[timing.StatementFigures]) -> None:
    volume = VOLUMES[name]
    print(
        f"\nE-87 volume {name}: {volume.sessions} sessions, {volume.live} live, {sum(volume.candidates)} orders on the"
        f" {len(records)} candidates (largest {max(volume.candidates)})"
        + "".join(
            f"\nE-87 {name} {label}: client {max(values) * 1000:.1f} ms (slowest); every call ms"
            f" {[round(value * 1000, 1) for value in values]}"
            for label, values in found.figures.items()
        )
        + "".join(f"\nE-87 {name} {label}: hub {value * 1000:.2f} ms (largest)" for label, value in found.hub.items())
        + "".join(
            f"\nE-87 {name} {label}: server {value * 1000:.2f} ms, read whole {found.scanned[label]}"
            for label, value in found.server.items()
        )
        + "".join(f"\nE-87 {name} {label}: {count} rows to the hub" for label, count in found.rows.items())
        + "".join(
            f"\nE-87 {name} decide statement {item.largest * 1000:.1f} ms x{item.count}: {item.shape.text[:100]}"
            for item in sorted(decided, key=lambda item: -item.largest)[:5]
        )
    )


def test_the_placements_of_a_decision_are_counted_by_index_one_row_per_subscription(
    keys: Keys, owner: psycopg.Connection[Any], migrated_db: HubDatabase
) -> None:
    """What the decision's two counts read and send at `PLANS`, and the answers of the read before the change."""
    session, records, now = _load(keys, owner, migrated_db, PLANS)
    rows: dict[str, int] = {}
    scanned: dict[str, list[str]] = {}
    with keys.hub.pool.connection() as connection:
        connection.execute(access.NO_JIT)  # as `counted` runs them
        statements = _statements(session, records, now)
        for label, (statement, params) in statements.items():
            _seconds, scanned[label] = _server(connection, statement, params)
            rows[label] = len(connection.execute(statement, params).fetchall())
        _judge_lookups(connection, statements)
        _same_answers(connection, session, records, now)
    _judge_reads(records, now, rows, scanned, by_key=True)


@pytest.mark.timing
def test_the_placements_of_a_decision_are_counted_within_the_maximum(
    keys: Keys, estate: tuple[str, list[str], datetime, str]
) -> None:
    session, records, now, name = estate
    with keys.hub.pool.connection() as connection:
        found = _measure(connection, session, records, now, name)
    # the whole decision of a session over these candidates, every statement of it in the hub's measure
    owner = f"access-placed-{name}-decide"
    with timing.attributed(owner):
        found.figures["access.decide (start)"] = _timed(lambda: _decide(keys, session, now))
    decided = [item for item in timing.TIMINGS.snapshot().statements if item.owner.endswith(owner)]
    _report(name, records, found, decided)
    figures, hub, server = found.figures, found.hub, found.server
    _judge_reads(records, now, found.rows, found.scanned, by_key=name == "growth")
    assert max(figures["after: PLACED and PLACED_SINCE"]) < BOUND, figures
    assert max(figures["access.decide (start)"]) < BOUND, figures
    assert hub["after: access.PLACED"] < BOUND, hub
    assert hub["after: access.PLACED_SINCE"] < BOUND, hub
    assert server["after: access.PLACED"] < BOUND, server
    assert server["after: access.PLACED_SINCE"] < BOUND, server
    assert all(item.largest < BOUND for item in decided), [(item.shape.text, item.largest) for item in decided]
