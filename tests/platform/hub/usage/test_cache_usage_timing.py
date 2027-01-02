"""U-HUB-usage (timing, rule E-87, ADR-1191, ADR-5789 section 4): the two reads of the prompt cache measurement stay
within the maximum on a filled `hub.cache_usage`.

The shape (`seed`): `SESSIONS` sessions of the workspace with every class of `CLASSES` in each of the 168 hours of the
longest span, another organization with as many, and one session of the workspace with a year of hours. The rows are
written hour by hour, as pushes write them, so the rows of a session lie far apart.

The test marked `timing` holds the bound and prints the plans. The test of every run (ADR-3753) reads a few rows of the
same shape and judges the answers alone."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from functools import partial
from typing import Any
from urllib.parse import urlencode

import pytest

from agent_hub.crypto.encoding import format_time
from agent_hub.http import timing
from agent_hub.subscriptions import cache
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.credentials.login_timing import BOUND, TRIES
from tests.platform.hub.orgs.support import new_id
from tests.platform.hub.quiet import quiet
from tests.platform.hub.subscriptions.test_org_owned_timing import AtHub
from tests.platform.hub.usage.support import Meter

HOUR = datetime(2026, 11, 21, 12, tzinfo=UTC)  # the hour of the fixed clock
SESSIONS = 200
YEAR = 365 * 24
CLASSES = (
    ("first", "unknown", "5m"),
    ("lt5m", "no", "5m"),
    ("lt5m", "yes", "5m"),
    ("5m_60m", "no", "5m"),
    ("gt60m", "no", "5m"),
    ("gt60m", "yes", "1h"),
)
_FILL = (
    "INSERT INTO hub.cache_usage (session_id, slot, model_id, gap, changed, ttl, org_id, task_id, requests,"
    " cache_read_tokens, cache_write_tokens, cache_write_5m_tokens, cache_write_1h_tokens)"
    " SELECT s.id, %(newest)s - h * interval '1 hour', 'model-' || s.n %% 3, c.gap, c.changed, c.ttl, %(org)s, s.id,"
    " 1, 1000, 100, 60, 40"
    " FROM generate_series(%(hours)s - 1, 0, -1) h"
    " CROSS JOIN unnest(%(sessions)s::uuid[]) WITH ORDINALITY s(id, n)"
    " CROSS JOIN unnest(%(gaps)s::text[], %(changes)s::text[], %(ttls)s::text[]) c(gap, changed, ttl)"
)


def seed(meter: Meter, database: HubDatabase, sessions: int, hours: int, year: int) -> tuple[str, int]:
    """The rows of the shape (module docstring); the session with a year of hours, and the rows of the table."""
    _task, long = meter.session("subscription")
    gaps, changes, ttls = (list(column) for column in zip(*CLASSES, strict=True))
    classes = {"newest": HOUR, "gaps": gaps, "changes": changes, "ttls": ttls}
    fills: list[dict[str, Any]] = [{"org": meter.desk.org, "sessions": [long], "hours": year}]
    for org in (meter.desk.org, new_id()):
        fills.append({"org": org, "sessions": [new_id() for _ in range(sessions)], "hours": hours})
    with database.connect(database.owner_role, autocommit=True) as connection:
        return long, sum(connection.execute(_FILL, {**classes, **fill}).rowcount for fill in fills)


def _of_year(meter: Meter, session: str, year: int) -> dict[str, Any]:
    answer = meter.scene.writer.browser.get(f"/v1/sessions/{session}/cache")
    assert answer.status_code == 200, answer.text
    found: dict[str, Any] = answer.json()
    assert [row["requests"] for row in found["rows"]] == [year] * len(CLASSES)
    return found


def _of_week(meter: Meter, sessions: int, hours: int, year: int) -> dict[str, Any]:
    now = meter.hub.clock()
    query = urlencode({"since": format_time(now - cache.SPAN), "until": format_time(now)})
    answer = meter.scene.writer.browser.get(f"/v1/orgs/{meter.desk.org}/usage/cache?{query}")
    assert answer.status_code == 200, answer.text
    found: dict[str, Any] = answer.json()
    assert found["complete"] is True
    # the span of seven days from 12:00:00.123 holds the hour it begins in and the one it ends in: 169 hours
    in_span = int(cache.SPAN / timedelta(hours=1)) + 1
    rows = sessions * min(hours, in_span) + min(year, in_span)
    assert sum(row["requests"] for row in found["rows"]) == rows * len(CLASSES)
    return found


def test_the_measurement_of_many_hours_is_summed_whole(meter: Meter, migrated_db: HubDatabase) -> None:
    session, _rows = seed(meter, migrated_db, 3, 4, 200)
    _of_year(meter, session, 200)
    _of_week(meter, 3, 4, 200)


@pytest.mark.timing
@pytest.mark.timeout(900)
def test_the_measurement_of_a_week_and_of_a_year_is_answered_within_the_maximum(
    meter: Meter, migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    session, rows = seed(meter, migrated_db, SESSIONS, 168, YEAR)
    quiet(migrated_db, "hub.cache_usage")
    at_hub = AtHub(meter, monkeypatch)
    now, over = meter.hub.clock(), []
    plans: dict[str, tuple[str, tuple[Any, ...]]] = {
        "GET /v1/sessions/{session}/cache": (cache.SESSION, (session,)),
        "GET /v1/orgs/{org}/usage/cache": (
            cache.ORG,
            (meter.desk.org, HOUR - cache.SPAN, now, cache.ORG_ROWS_MAX + 1),
        ),
    }
    reads = {
        "GET /v1/sessions/{session}/cache": partial(_of_year, meter, session, YEAR),
        "GET /v1/orgs/{org}/usage/cache": partial(_of_week, meter, SESSIONS, 168, YEAR),
    }
    for endpoint, read in reads.items():
        held = timing.Timings()
        monkeypatch.setattr(timing, "TIMINGS", held)
        times = [at_hub.once(read) for _ in range(TRIES)]
        longest = max(item.largest for item in held.snapshot().statements)
        figures = (
            f"E-87 {endpoint} ({rows} rows in the table): slowest of {TRIES} {max(times) * 1000:.1f} ms,"
            f" longest statement {longest * 1000:.1f} ms"
        )
        print("\n" + figures)
        query, values = plans[endpoint]
        # each read takes a large part of this table, so the planner may read it whole; `off` shows the path by the
        # index, which a table with more organizations and sessions takes
        for whole in ("on", "off"):
            with meter.hub.pool.connection() as connection, connection.transaction():
                connection.execute(f"SET LOCAL enable_seqscan = {whole}")
                plan = connection.execute(f"EXPLAIN (ANALYZE, BUFFERS) {query}", values).fetchall()
            print("\n".join([f"  enable_seqscan = {whole}", *(f"  {line}" for (line,) in plan)]))
        if max(longest, *times) >= BOUND:
            over.append(figures)
    assert over == []
