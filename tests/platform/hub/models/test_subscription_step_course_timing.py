"""U-HUB-subscriptions (timing, ADR-1191, ADR-2721): `GET /v1/me/subscriptions/summary` with
the course of each range of the page - 24 hours, 7, 30 and 90 days, with the page's lead step - answers within 100 ms
on every single request, and every statement of it within 100 ms, for 80 and for 200 subscriptions of another owner
shared with the caller's organization, each measured every 15 minutes over the retention of 90 days. The course comes
in pages (SUB-COURSE-PAGED, ADR-2469): every page of it is a request of its own, timed and bounded on its own.

The volume: the records of the reader (`hub.credential`, signed as the hub stores them) shared with the organization
(`hub.subscription_use`), their samples (`hub.subscription_sample`, 8,640 each: 1.7 million rows for 200), and the steps
of every length the samples give, packed into one row per record and length (`hub.subscription_course`, ADR-3046), and
the figures of each one's newest sample (`hub.subscription_newest`). The backfill is done
(`hub.subscription_step_fill`). Each figure of a step is a fixed share: the timed read never computes a figure from a
sample, so its value does not change the cost.

The tables are measured as autovacuum leaves them while samples keep arriving: after the seed only autovacuum works
on them (the test waits until it has vacuumed and analyzed the sample table once, and runs no VACUUM itself), then
before each round the clock moves by 5 minutes and every record gets a new sample through the hub's write path
(`history.store_sample`, which updates the steps it changes): each packed row it changes is written anew, its old
version left dead.

Every request is timed by the hub itself: its own request measurement (`agent_hub.http.timing.TIMINGS.request`, the
figure of `agent_hub_request_duration_seconds` and of `Server-Timing`) and its own timer of each statement
(`TIMINGS.statement`); `tests/platform/hub/statement_budget.py` fails the test on any statement of the hub over 100
ms besides. With `AGENT_HUB_COLD_COMMAND` (the measurement of docs/platform/hub-call-inventory/F-PR2469.md; never set
in CI) the command runs before each timed request: it restarts the test's PostgreSQL server and drops the page cache
of the operating system. The hub's pool then replaces its broken connections and prepares each new one with the served
hub's own code before it is lent (`pool.Rehearsed` with `subscriptions.rehearsal.Rehearsal`: the catalog caches of each
backend and, once, the reads of the summary), as `open_served_pool` does at the hub's start, before the hub serves. So
a cold request here is one after a start of the database and the hub; a restart of the database under a running hub,
after which nothing is rehearsed, is not what this test measures (F-PR2721 has its figures). The rehearsal's own
statements are timed and bounded as well."""

from __future__ import annotations

import math
import os
import random
import subprocess
import time
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

import pytest
from psycopg.types.json import Jsonb

from agent_hub.crypto.encoding import format_time
from agent_hub.db import pool as db_pool
from agent_hub.db.pool import transaction
from agent_hub.http import timing
from agent_hub.monitoring.rollup import bucket_start
from agent_hub.subscriptions import coursepages, history, stepcourse, steps, summary
from agent_hub.subscriptions.rehearsal import Rehearsal
from tests.platform.hub import statement_budget
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.models.support import Keys
from tests.platform.hub.models.test_subscription_step_course import _window
from tests.platform.hub.models.test_subscription_steps import _record_sample
from tests.platform.hub.models.test_subscription_summary import _record, _use
from tests.platform.hub.orgs.support import new_id
from tests.platform.hub.usage.support import window

COLD = os.environ.get("AGENT_HUB_COLD_COMMAND")
"""The command that makes the server cold (module docstring); never set in CI, where each request is measured warm."""
BOUND = timing.BUDGET_SECONDS
"""ADR-1191 section 1: every request and every statement within 100 ms, each single one."""
RANGES = ((86_400, 300), (604_800, 1800), (2_592_000, 7200), (7_776_000, 21_600))
"""The ranges of the page this change reads from the steps (length and step in seconds); the page's 1 and 5 hours
are steps of 300 s like 24 hours, a part of the same rows."""
EVERY = 900
"""A sample per record every 15 minutes."""
DAYS = 90
ROUNDS = 3
"""Rounds of arriving samples, each followed by every request cold and then warm."""
SUMMARY = "/v1/me/subscriptions/summary"
_SAMPLES = """
INSERT INTO hub.subscription_sample (credential_id, owner_id, bucket, at, reading, state, fable_state)
SELECT c.id, c.owner_id, b.bucket, b.bucket, %(reading)s, %(state)s, %(state)s
FROM (SELECT id, owner_id FROM hub.credential WHERE id = ANY(%(ids)s::uuid[])) c
CROSS JOIN LATERAL (SELECT %(newest)s - i * make_interval(secs => %(every)s) AS bucket
  FROM generate_series(0, %(count)s - 1) i) b
"""
"""The samples of the records, `count` of them `every` seconds apart up to `newest`."""
_STEPS = """
INSERT INTO hub.subscription_course (credential_id, step, owner_id, since, at, general, fable)
SELECT c.id, l.length, c.owner_id, l.low, array_agg(s.at ORDER BY t.ts), array_agg(42.5::float8 ORDER BY t.ts),
  array_agg(17.5::float8 ORDER BY t.ts)
FROM unnest(%(lengths)s::integer[], %(froms)s::timestamptz[], %(tos)s::timestamptz[]) AS l(length, low, high)
CROSS JOIN LATERAL generate_series(l.low, l.high, make_interval(secs => l.length)) AS t(ts)
CROSS JOIN (SELECT id, owner_id FROM hub.credential WHERE id = ANY(%(ids)s::uuid[])) c
CROSS JOIN LATERAL (SELECT x.at FROM hub.subscription_sample x WHERE x.credential_id = c.id
  AND x.bucket < t.ts + make_interval(secs => l.length) ORDER BY x.bucket DESC LIMIT 1) s
GROUP BY l.length, c.id, c.owner_id, l.low
ORDER BY l.length, c.id
"""
"""Every step of every length the tables keep, from the oldest kept one to the one of the newest sample, holding the
newest sample before its end, packed into one row per record and length (ADR-3046) as the migration and the write
path leave it."""
_NEWEST = """
INSERT INTO hub.subscription_newest (credential_id, owner_id, at, starts, general, fable)
SELECT id, owner_id, %(at)s, ARRAY[%(at)s::timestamptz], ARRAY[42.5::float8], ARRAY[17.5::float8]
FROM hub.credential WHERE id = ANY(%(ids)s::uuid[])
"""
"""The figures of the newest samples; the first round of arriving samples replaces them through the write path."""
_VACUUMED = """
SELECT count(*) FROM pg_catalog.pg_stat_user_tables WHERE schemaname = 'hub'
AND relname = 'subscription_sample' AND last_autovacuum IS NOT NULL AND last_autoanalyze IS NOT NULL
"""
AUTOVACUUM_WAIT = 600.0


@pytest.fixture
def captured(monkeypatch: pytest.MonkeyPatch) -> dict[str, list[tuple[str, float]]]:
    """What the hub's own measurement records: each request (`<method> <route>`, seconds) and each statement
    (`<owner> <statement shape>`, seconds), from the moment the test clears it on."""
    found: dict[str, list[tuple[str, float]]] = {"requests": [], "statements": []}
    request, statement = timing.TIMINGS.request, timing.TIMINGS.statement

    def on_request(method: str, route: str, kind: str, seconds: float) -> None:
        found["requests"].append((f"{method} {route}", seconds))
        request(method, route, kind, seconds)

    def on_statement(owner: str, shape: timing.Shape, seconds: float) -> None:
        found["statements"].append((f"{owner} {shape.digest} {shape.text[:90]}", seconds))
        statement(owner, shape, seconds)

    monkeypatch.setattr(timing.TIMINGS, "request", on_request)
    monkeypatch.setattr(timing.TIMINGS, "statement", on_statement)
    return found


@pytest.fixture(params=[80, 200], ids=["80", "200"])
def volume(request: pytest.FixtureRequest, keys: Keys, migrated_db: HubDatabase) -> list[str]:
    """`_seed` of 80 or 200 records before the test's call: its bulk loads are fixture setup, reported with the test
    (`tests/platform/hub/statement_budget.py`)."""
    return _seed(keys, migrated_db, int(request.param))


def _seed(keys: Keys, migrated_db: HubDatabase, count: int) -> list[str]:
    """The records with their samples and steps (module docstring); their ids."""
    meter = keys.bill.meter
    reader = meter.scene.reader
    ids = [new_id() for _ in range(count)]
    now = keys.hub.clock()
    newest = bucket_start(now) - timedelta(minutes=5)
    with statement_budget.fixture_setup("step_course_volume"):
        for record in ids:
            _record(meter, reader, record)
            _use(meter, reader, record, pool=False, orgs=[keys.org])
        reading = {
            "fetched_at": format_time(newest),
            "device_id": meter.low.id,
            "unreadable": False,
            "windows": [window("five_hour", 40, format_time(now + timedelta(hours=2))), window("seven_day", 30)],
        }
        state = {"usable": True, "binding": "seven_day", "release": None}
        samples = DAYS * 86_400 // EVERY
        values = {
            "ids": [UUID(record) for record in ids],
            "reading": Jsonb(reading),
            "state": Jsonb(state),
            "newest": newest,
            "every": EVERY,
            "count": samples,
        }
        with keys.hub.pool.connection() as connection, connection.transaction():
            connection.execute(_SAMPLES, values)
        oldest = newest - timedelta(seconds=EVERY * (samples - 1))
        lengths = list(steps.STEPS)
        froms = [max(steps.kept_from(length, now), _floor(oldest, length)) for length in lengths]
        tos = [_floor(newest, length) for length in lengths]
        rows = {"ids": values["ids"], "lengths": lengths, "froms": froms, "tos": tos}
        with keys.hub.pool.connection() as connection, connection.transaction():
            connection.execute(_STEPS, rows)
            connection.execute(
                "INSERT INTO hub.subscription_step_fill (id, done, newest_done) VALUES (1, true, true)"
                " ON CONFLICT (id) DO UPDATE SET done = true, newest_done = true"
            )
            connection.execute(_NEWEST, {"ids": values["ids"], "at": newest})
    _autovacuumed(migrated_db)
    return ids


def _floor(moment: datetime, length: int) -> datetime:
    seconds = int(moment.timestamp())
    return datetime.fromtimestamp(seconds // length * length, moment.tzinfo)


def _autovacuumed(database: HubDatabase) -> None:
    """Wait until autovacuum has vacuumed and analyzed the sample table once (module docstring); the test vacuums
    nothing itself. The packed rows of the steps are as their inserts left them: a few hundred rows, below the
    thresholds of their autovacuum, read by their primary key with a look at the heap either way."""
    started = time.perf_counter()
    with database.admin() as admin:
        while admin.execute(_VACUUMED).fetchone() != (1,):
            assert time.perf_counter() - started < AUTOVACUUM_WAIT, "autovacuum did not visit the table in time"
            time.sleep(1.0)
    print(f"\nautovacuum visited the sample table after {time.perf_counter() - started:.1f} s")


def _arrive(keys: Keys, ids: list[str], rng: random.Random) -> None:
    """The clock moves by 5 minutes; every record gets a new sample through the hub's write path."""
    keys.hub.clock.advance(300)
    reader = keys.bill.meter.scene.reader
    moment = keys.hub.clock() - timedelta(seconds=rng.randrange(1, 60))
    for record in ids:
        reading, state, fable = _record_sample(rng, moment, keys.bill.meter.low.id)
        with transaction(keys.hub.pool) as connection:
            history.store_sample(
                connection,
                UUID(record),
                UUID(reader.id),
                kind="claude_subscription",
                primary=False,
                at=moment,
                reading=reading,
                state=state,
                fable=fable,
            )


def _cold(keys: Keys, captured: dict[str, list[tuple[str, float]]] | None = None) -> str:
    """The server restarted with an empty page cache (module docstring), the hub's pool open again with every connection
    prepared as the served hub prepares it; nothing without `AGENT_HUB_COLD_COMMAND`. The time and the slowest statement
    of the preparation, for the line of the request."""
    if COLD is None:
        return ""
    subprocess.run(COLD, shell=True, check=True, capture_output=True, timeout=120)
    if captured is not None:
        captured["statements"].clear()
    prepare = db_pool.Rehearsed(Rehearsal(keys.hub.config, keys.hub.clock))
    pools = [keys.hub.pool, *([keys.hub.pool.general] if getattr(keys.hub.pool, "general", None) else [])]
    begun = time.perf_counter()
    for pool in pools:
        pool.check()
        # every connection of the pool open again and prepared, as the served hub's lanes open theirs before one of
        # them is lent (`agent_hub.db.pool.open_served_pool`)
        held = [pool.getconn(timeout=30) for _ in range(pool.max_size)]
        try:
            for connection in held:
                prepare(connection)
        finally:
            for connection in held:
                pool.putconn(connection)
    took = time.perf_counter() - begun
    _settled(pools)
    if captured is None or not captured["statements"]:
        return ""
    name, slowest = max(captured["statements"], key=lambda item: item[1])
    assert slowest < BOUND, f"rehearsal: {slowest * 1000:.1f} ms {name}"
    return f"; before it: {took * 1000:.0f} ms, slowest statement {slowest * 1000:.1f} ms {name}"


SETTLE_SECONDS = 30.0


def _settled(pools: list[Any]) -> None:
    """Wait until every pool has reset and taken back each connection `_cold` lent it. The pool resets a returned
    connection in its worker threads (`pool.reset`), so without the wait those resets ran on the one core during the
    timed request (eight `RESET ALL` among the statements of each cold request, up to 11.6 ms each; F-PR2469), where
    the served hub opens and warms its lane once, before it serves."""
    deadline = time.perf_counter() + SETTLE_SECONDS
    for pool in pools:
        while pool.get_stats().get("pool_available", 0) < pool.max_size:
            assert time.perf_counter() < deadline, "the pool did not take its connections back in time"
            time.sleep(0.005)


@pytest.mark.timing
@pytest.mark.timeout(3600)
def test_the_course_of_every_range_answers_within_100_ms_for_shared_subscriptions_over_90_days(
    keys: Keys,
    migrated_db: HubDatabase,
    volume: list[str],
    captured: dict[str, list[tuple[str, float]]],
) -> None:
    ids, count = volume, len(volume)
    rng = random.Random(count)
    writer = keys.bill.meter.scene.writer
    lines: list[str] = []
    over: list[str] = []

    def timed(turn: int, seconds: int | None, step: int | None, cold: bool) -> None:
        """Every page of the course one after the other (SUB-COURSE-PAGED), each request timed on its own."""
        params = {} if seconds is None or step is None else _window(keys.hub.clock(), seconds, step)
        cursor: str | None = None
        pages = 0
        while True:
            before = _cold(keys, captured) if cold else ""
            captured["requests"].clear()
            captured["statements"].clear()
            answer = writer.browser.get(SUMMARY, params=params if cursor is None else {**params, "cursor": cursor})
            assert answer.status_code == 200, answer.text
            body = answer.json()
            general = body["general"]
            assert len(general["subscriptions"]) == count
            page = body.get("history_page")
            pages += 1
            if seconds is not None and step is not None:
                [line] = general["history"]["lines"]
                assert len(line["values"]) == seconds // step + 1
                assert line["values"][-2] is not None
                assert page is not None
                assert not page["restarted"]
                assert page["counted"] == min(pages * coursepages.PAGE, count)
            [(route, took)] = [item for item in captured["requests"] if item[0].endswith("/summary")]
            ranked = sorted(captured["statements"], key=lambda item: -item[1])
            counted = "" if page is None else f" page={pages} counted={page['counted']}/{page['total']}"
            text = (
                f"STEP-COURSE subscriptions={count} round={turn} range={seconds}s step={step}s{counted}"
                f" {'cold' if cold and COLD else 'warm'}: {route} {took * 1000:.1f} ms,"
                f" header {answer.headers.get('server-timing')}, statements {len(ranked)}"
                f" ({sum(item[1] for item in ranked) * 1000:.1f} ms), slowest"
                + "".join(f" | {item[1] * 1000:.1f} ms {item[0]}" for item in ranked[:3])
                + before
            )
            lines.append(text)
            if took >= BOUND or ranked[0][1] >= BOUND:
                over.append(text)
            if page is None or page["next"] is None:
                break
            cursor = page["next"]
        if seconds is not None:
            assert pages == math.ceil(count / coursepages.PAGE)

    for turn in range(ROUNDS):
        _arrive(keys, ids, rng)
        # each page cold (`_cold`), then the same course again, page by page, on what the first pass read
        timed(turn, None, None, cold=True)
        timed(turn, None, None, cold=False)
        for seconds, step in RANGES:
            timed(turn, seconds, step, cold=True)
            timed(turn, seconds, step, cold=False)
    print("".join(f"\n{text}" for text in lines))
    if COLD is not None:
        _plans(keys, migrated_db, ids)
    assert over == [], over


def _plans(keys: Keys, database: HubDatabase, ids: list[str]) -> None:
    """The measurement run only: the state of the sample and the step table, and the plan of the rows' read of each
    range, each cold (`_cold` before it), with its buffers."""
    now = keys.hub.clock()
    with database.admin() as admin:
        for row in admin.execute(
            "SELECT relname, n_live_tup, n_dead_tup, last_autovacuum, pg_relation_size(relid),"
            " pg_indexes_size(relid) FROM pg_catalog.pg_stat_user_tables WHERE schemaname = 'hub'"
            " AND relname IN ('subscription_course', 'subscription_sample')"
        ):
            print(f"\nSTEP-COURSE TABLE {row}")
    for seconds, step in RANGES:
        span = summary.checked(_window(now, seconds, step), now).span
        assert span is not None
        params = stepcourse._params(span)
        # the rows of one page (`coursepages.PAGE`), as each request of the course reads them
        page = ids[: coursepages.PAGE]
        values = {**params, "ids": [UUID(record) for record in page], "owners": [None] * len(page)}
        values["times"] = [False] * len(page)
        _cold(keys)
        with database.admin() as admin:
            found = admin.execute(f"EXPLAIN (ANALYZE, BUFFERS) {stepcourse.RECORD_ROWS}", values).fetchall()
        text = [str(row[0]).strip() for row in found]
        print(
            f"\nSTEP-COURSE PLAN cold step={step}: "
            + " / ".join(line for line in text if "Index" in line or "Heap" in line or "Buffers" in line)
            + f" / {text[-1]}"
        )
