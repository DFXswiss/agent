"""U-HUB-usage (timing, rule E-87, ADR-1191): `GET /v1/me/subscriptions/usage` reads the use of its subscriptions in
one statement per `usage.USES_AT_ONCE` of them instead of about six per subscription, and answers every request within
100 ms.

Two shapes, each measured at the hub (`AtHub`) for every subscription, for one with its sessions and for the sessions
of one task on every subscription (ADR-103 section 8):

- `week`: 82 subscriptions with 75,073 five-minute rows of the last seven days, as production held them on 2026-12-25
  (docs/platform/hub-call-inventory/V10.md), in 8,342 sessions of nine slots over 40 people.
- `many`: 400 subscriptions - 100 own ones, 200 of the workspace, 100 others the caller used - with 24 slots of two
  people each.

A chosen span is ordered and fetched (SUB-USAGE-ORDER, ADR-103 section 9): 30 days of that use, read from the
five-minute rows alone, as a span from before the sums per hour. Its figures take longer than 100 ms to make; every
request - the one that leaves the order, those that find it in work and the one that fetches the answer - and every
statement of the work stay within them. So do those of a client that names no order and repeats its request (an agent
tool from before SUB-USAGE-ORDER).

The tests marked `timing` hold the bound. The test of every run (ADR-3753) reads both shapes with as many subscriptions
and few rows (`WEEK_ROWS`, `MANY_SLOTS`) and judges the answers and the number of statements, no time."""

from __future__ import annotations

import secrets
import sys
import time
from datetime import timedelta
from functools import partial
from typing import Any

import pytest
from psycopg.types.json import Jsonb

from agent_hub.crypto.encoding import format_time
from agent_hub.http import timing
from agent_hub.subscriptions.outbox import slot_of
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.credentials.login_timing import BOUND
from tests.platform.hub.orgs.support import Actor, new_id
from tests.platform.hub.quiet import quiet
from tests.platform.hub.subscriptions.outcome_support import FAILED
from tests.platform.hub.subscriptions.test_org_owned_timing import AtHub
from tests.platform.hub.usage.support import Meter

ROUTE = "/v1/me/subscriptions/usage"
KINDS = ("claude_subscription", "openai_subscription")
CALLS = 40
WEEK_ROWS = 75_073
"""The five-minute rows of the shape `week`."""
MANY_SLOTS = 24
"""The slots of each person of the shape `many`."""
OF_TASK = 200
"""The sessions of one task, on as many subscriptions."""
DAY = 24 * 12
"""The five-minute slots of a day."""
WEEK = 7 * DAY
LONG_DAYS = 30
ORDERS = 5
"""How often each long span is ordered, by a client that names its order and by one that does not."""
_SESSIONS = (
    "INSERT INTO hub.session (id, task_id, org_id, wg_id, owner_id, depth, state, created_at, ended_at)"
    " SELECT i, t.id, t.org_id, t.wg_id, t.owner_id, 0, 'stopped', %(now)s, %(now)s"
    " FROM hub.task t CROSS JOIN unnest(%(sessions)s::uuid[]) i WHERE t.id = %(task)s"
)
_USAGE = (
    "INSERT INTO hub.subscription_usage (credential_id, owner_id, user_id, org_id, session_id, slot, requests,"
    " input_tokens, output_tokens, cache_read_tokens, cache_write_tokens)"
    " SELECT x.record, c.owner_id, x.person, %(org)s, x.session, %(newest)s - (x.back + k) * interval '5 minutes',"
    " 1, 7, 70, 700, 7000 FROM unnest(%(records)s::uuid[], %(people)s::uuid[], %(sessions)s::uuid[], %(backs)s::int[])"
    " AS x(record, person, session, back) JOIN hub.credential c ON c.id = x.record"
    " CROSS JOIN generate_series(0, %(slots)s - 1) k"
)


def _records(meter: Meter, connection: Any, owner: Actor, count: int, *, shared: bool = False) -> list[str]:
    """`count` further subscriptions, each with the outcome of a measurement, without which none is listed (ADR-1892
    section 6d): of the first program and `owner`'s, `shared` with the scene's organization. Of the shared ones every
    second is of the second program and the organization's own: a person holds no further one of that program
    (`credential_primary_check`)."""
    now, found = meter.hub.clock(), [new_id() for _ in range(count)]
    for index, record in enumerate(found):
        of_org = shared and index % 2 == 1
        holder, holder_kind = (meter.desk.org, "org") if of_org else (owner.id, "user")
        sealed = (secrets.token_bytes(1500), secrets.token_bytes(64))
        connection.execute(
            "INSERT INTO hub.credential (id, owner_id, owner_kind, kind, version, epoch, header_text, ct, sig,"
            " updated_at, created_at, is_primary) VALUES (%s, %s, %s, %s, 1, 1, 'h', %s, %s, %s, %s, false)",
            (record, holder, holder_kind, KINDS[of_org], *sealed, now, now),
        )
        connection.execute(FAILED, (record,))
        if shared and not of_org:
            connection.execute(
                "INSERT INTO hub.subscription_use (credential_id, owner_id, pool, orgs, set_at)"
                " VALUES (%s, %s, false, %s, %s)",
                (record, owner.id, Jsonb([meter.desk.org]), now),
            )
    return found


def _use(meter: Meter, connection: Any, uses: list[tuple[str, str, int]], slots: int) -> int:
    """One session per use (its subscription, its person, how many slots ago it ended), `slots` rows each, in tasks of
    `OF_TASK` sessions."""
    now, sessions = meter.hub.clock(), [new_id() for _ in uses]
    for start in range(0, len(sessions), OF_TASK):
        task, _ = meter.session("subscription")
        connection.execute(_SESSIONS, {"now": now, "sessions": sessions[start : start + OF_TASK], "task": task})
    return int(
        connection.execute(
            _USAGE,
            {
                "org": meter.desk.org,
                "newest": slot_of(now - timedelta(minutes=5)),
                "records": [use[0] for use in uses],
                "people": [use[1] for use in uses],
                "sessions": sessions,
                "backs": [use[2] for use in uses],
                "slots": slots,
            },
        ).rowcount
    )


def seed(meter: Meter, database: HubDatabase, shape: str) -> tuple[int, int]:
    """The subscriptions and the five-minute rows of a shape (module docstring); the caller is the scene's writer.
    Written beside the hub's pool, whose statements are held to the bound."""
    writer, reader = meter.scene.writer, meter.scene.reader
    with database.connect(database.writer_role, autocommit=True) as connection, connection.transaction():
        if shape == "week":
            records = _records(meter, connection, reader, 82, shared=True)
            people = [writer.id, reader.id, *(new_id() for _ in range(38))]
            count = WEEK_ROWS // 9 + 1
            uses = [(records[at % 82], people[(at // 82) % 40], 1 + (at * 37) % (WEEK - 12)) for at in range(count)]
            return len(records), _use(meter, connection, uses, 9)
        records = _records(meter, connection, writer, 100)
        records += _records(meter, connection, reader, 200, shared=True)
        records += _records(meter, connection, reader, 100)
        uses = [(record, person.id, 1) for record in records for person in (writer, reader)]
        return len(records), _use(meter, connection, uses, MANY_SLOTS)


def seed_days(meter: Meter, database: HubDatabase, days: int) -> tuple[list[str], int]:
    """82 subscriptions of the workspace with `days` days of the use of `week`: them and the five-minute rows."""
    writer, reader = meter.scene.writer, meter.scene.reader
    with database.connect(database.writer_role, autocommit=True) as connection, connection.transaction():
        records = _records(meter, connection, reader, 82, shared=True)
        people = [writer.id, reader.id, *(new_id() for _ in range(38))]
        ago = days * DAY - 12
        uses = [
            (records[at % 82], people[(at // 82) % 40], 1 + (at * 37) % ago) for at in range(75_073 // 9 * days // 7)
        ]
        return records, _use(meter, connection, uses, 9)


def _ordered_times(at_hub: AtHub, meter: Meter, query: str, *, named: bool = True) -> tuple[list[float], Any]:
    """The time of every request of one order at the hub, and the answer it gave; not `named`: of a client that
    repeats its request instead of naming the order."""
    writer, times, order = meter.scene.writer, [], "&order=new" if named else ""
    until = time.monotonic() + 60
    while True:
        meter.hub.app.state.hub.limiter._buckets["session"].clear()
        answers: list[Any] = []
        read = partial(writer.browser.get, f"{ROUTE}?{query}{order}", extensions={"one_answer": True})
        times.append(at_hub.once(lambda read=read, answers=answers: answers.append(read())))
        [answer] = answers
        assert answer.status_code == 200 or (not named and answer.status_code == 429), answer.text
        body = answer.json()
        if answer.status_code == 200 and "order" not in body:
            return times, body
        assert time.monotonic() < until
        if named:
            order = f"&order={body['order']['id']}"
        time.sleep(0.02)


@pytest.mark.timing
@pytest.mark.timeout(900)
def test_a_long_span_is_ordered_and_every_request_and_statement_stays_within_100_ms(
    meter: Meter, migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    records, rows = seed_days(meter, migrated_db, LONG_DAYS)
    tables = ("credential", "subscription_usage", "subscription_usage_hour", "subscription_use", "session")
    quiet(migrated_db, *(f"hub.{table}" for table in tables))
    at_hub = AtHub(meter, monkeypatch)
    [(task, session)] = meter.rows("SELECT task_id::text, min(id::text) FROM hub.session GROUP BY 1 ORDER BY 1 LIMIT 1")
    span = f"period=range&since={format_time(meter.hub.clock() - timedelta(days=LONG_DAYS))}"
    over = []
    for asked, narrow in (("all", ""), ("one", f"&subscription={records[0]}"), ("task", f"&task={task}"),
                          ("session", f"&session={session}")):  # fmt: skip
        held = timing.Timings()
        monkeypatch.setattr(timing, "TIMINGS", held)
        times, entries = [], 0
        for at in range(2 * ORDERS):
            found, body = _ordered_times(at_hub, meter, span + narrow, named=at % 2 == 0)
            assert len(found) > 1  # the first request leaves the order and never holds the figures
            times += found
            entries = len(body["subscriptions"])
        assert entries >= {"all": 82, "task": 2}.get(asked, 1)
        longest = max(item.largest for item in held.snapshot().statements)
        figures = (
            f"SUB-USAGE-ORDER GET {ROUTE} (range, {asked}: {LONG_DAYS} days, {rows} rows, {entries} subscriptions):"
            f" slowest of {len(times)} requests {max(times) * 1000:.1f} ms, longest statement {longest * 1000:.1f} ms"
        )
        print("\n" + figures)
        if longest >= BOUND or max(times) >= BOUND:
            over.append(figures)
    assert over == []


def _reads(
    meter: Meter, migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch, shape: str
) -> list[tuple[float, str]]:
    """`CALLS` reads of each kind on a seeded shape, judged by their answers and by fewer statements than
    subscriptions; the slowest request or statement of each kind in seconds, with its figures."""
    subscriptions, rows = seed(meter, migrated_db, shape)
    tables = ("credential", "subscription_usage", "subscription_usage_hour", "subscription_use", "session")
    quiet(migrated_db, *(f"hub.{table}" for table in tables))
    at_hub = AtHub(meter, monkeypatch)
    writer = meter.scene.writer
    # the subscription with the most sessions, and a task whose sessions used many subscriptions
    [(busiest,)] = meter.rows(
        "SELECT credential_id::text FROM hub.subscription_usage GROUP BY 1"
        " ORDER BY count(DISTINCT session_id) DESC, 1 LIMIT 1"
    )
    [(task,)] = meter.rows("SELECT task_id::text FROM hub.session GROUP BY 1 ORDER BY count(*) DESC, 1 LIMIT 1")
    found_slowest = []
    asks = {"all": "", "people": "&people=10", "one": f"&subscription={busiest}", "task": f"&task={task}"}
    for asked, query in asks.items():
        times, longest, statements, listed, size = [], 0.0, 0, 0, 0
        for _ in range(CALLS):
            held = timing.Timings()
            monkeypatch.setattr(timing, "TIMINGS", held)
            meter.hub.app.state.hub.limiter._buckets["session"].clear()
            answers: list[Any] = []
            read = partial(writer.browser.get, f"{ROUTE}?period=week{query}")
            times.append(at_hub.once(lambda read=read, answers=answers: answers.append(read())))
            [answer] = answers
            assert answer.status_code == 200, answer.text
            entries = answer.json()["subscriptions"]
            assert len(entries) == {"all": subscriptions, "people": 0, "one": 1}.get(asked, len(entries))
            uses = [person.get("by_session", []) for entry in entries for person in entry["people"]]
            listed, size = sum(len(found) for found in uses), len(answer.content)
            assert (listed == 0) is (asked in ("all", "people"))
            found = held.snapshot().statements
            statements = max(statements, sum(item.count for item in found))
            longest = max([longest, *(item.largest for item in found)])
        figures = (
            f"E-87 GET {ROUTE} ({shape}, {asked}: {subscriptions} subscriptions, {rows} rows, {listed} sessions listed,"
            f" {size} bytes): slowest {max(times) * 1000:.1f} ms, median {sorted(times)[CALLS // 2] * 1000:.1f} ms,"
            f" longest statement {longest * 1000:.1f} ms, {statements} statements"
        )
        print("\n" + figures)
        assert statements < subscriptions, figures
        found_slowest.append((max(longest, *times), figures))
    return found_slowest


def _vacuumed(database: HubDatabase, *tables: str) -> None:
    """The statistics `quiet` gives the seeded tables, without its wait for the autovacuum and its checkpoint: the test
    of every run judges no time, so nothing of the server has to be idle."""
    with database.admin() as admin:
        for table in tables:
            admin.execute(f"VACUUM (ANALYZE, PARALLEL 0) {table}")


@pytest.mark.parametrize("shape", ["week", "many"])
def test_the_use_of_many_subscriptions_is_read_in_fewer_statements_than_subscriptions(
    meter: Meter, migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch, shape: str
) -> None:
    for name, few in {"CALLS": 1, "WEEK_ROWS": 3_000, "MANY_SLOTS": 2}.items():
        monkeypatch.setattr(sys.modules[__name__], name, few)
    monkeypatch.setattr(sys.modules[__name__], "quiet", _vacuumed)
    _reads(meter, migrated_db, monkeypatch, shape)


@pytest.mark.timing
@pytest.mark.timeout(900)
@pytest.mark.parametrize("shape", ["week", "many"])
def test_the_use_of_many_subscriptions_is_read_in_a_few_statements_and_answered_within_100_ms(
    meter: Meter, migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch, shape: str
) -> None:
    slowest = _reads(meter, migrated_db, monkeypatch, shape)
    assert [figures for seconds, figures in slowest if seconds >= BOUND] == []
