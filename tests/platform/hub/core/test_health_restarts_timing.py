"""The time of the hub's start record (`agent_hub.health.restarts`, task 01a29f27), marked `timing`.

- `GET /v1/platform/fleet` (`hub_starts`) and `agent_hub.prom` count the starts from the memory of the process, so
  every single count, with the most starts the hub keeps (`WINDOW_LIMIT`), stays far within the hub's budget of
  100 ms (`agent_hub.http.timing.BUDGET_SECONDS`, ADR-1191).
- Each of the record's statements - the newest row, the starts of the last 24 hours, the row `start` and the row
  `stop` - stays within the budget at a table of `ROWS` rows (decades of starts at a few a day, and the
  `WINDOW_LIMIT` starts of a crash loop within the last 24 hours), every single run judged and printed.

It runs in the job `timing` of `platform-runner.yml`, one test at a time with its call untraced (CONTRIBUTING, "Tests
marked `timing`")."""

from __future__ import annotations

import time
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any

import psycopg
import pytest

from agent_hub.health import restarts
from agent_hub.http import timing

NOW = datetime(2026, 12, 22, 20, 0, tzinfo=UTC)
ROUNDS = 100
"""Counts measured; every single one is judged, not their mean."""
ROWS = 50_000
"""Rows of the table the statements are measured at: `WINDOW_LIMIT` starts within the last 24 hours, the rest one an
hour back from there."""
CHUNK = 2_000
"""Rows per seeding statement, each far within the budget the statement check of the test run holds every statement
to."""
STATEMENT_ROUNDS = 20


@pytest.mark.timing
def test_every_single_count_stays_within_the_budget() -> None:
    state = restarts.State(
        starts=tuple((NOW - timedelta(seconds=60 * index), False) for index in range(restarts.WINDOW_LIMIT)),
        events={"max": 1, "oom": 1, "oom_kill": 1},
        started=True,
    )
    slowest = 0.0
    for _ in range(ROUNDS):
        begun = time.perf_counter()
        served = state.served(NOW)
        restarts.prom_lines(state, NOW)
        slowest = max(slowest, time.perf_counter() - begun)
    assert served is not None
    assert served["starts_24h"] == restarts.WINDOW_LIMIT
    assert slowest < timing.BUDGET_SECONDS, f"slowest count {slowest * 1000:.1f} ms"


def _seed(owner: psycopg.Connection[Any]) -> None:
    """`ROWS` rows: `WINDOW_LIMIT` starts a minute apart before `NOW`, then one row an hour further back."""
    recent = restarts.WINDOW_LIMIT
    for first in range(0, ROWS, CHUNK):
        owner.execute(
            "INSERT INTO hub.hub_start (id, kind, at, version, commit_sha, clean)"
            " SELECT gen_random_uuid(), CASE WHEN mod(n, 2) = 0 OR n <= %(recent)s THEN 'start' ELSE 'stop' END,"
            " CASE WHEN n <= %(recent)s THEN %(now)s - n * interval '1 minute'"
            " ELSE %(now)s - interval '1 day' - (n - %(recent)s) * interval '1 hour' END,"
            " 'x', 'unknown', CASE WHEN mod(n, 2) = 0 OR n <= %(recent)s THEN false END"
            " FROM generate_series(%(first)s::integer, %(last)s::integer) n",
            {"recent": recent, "now": NOW, "first": first + 1, "last": first + CHUNK},
        )
    owner.execute("VACUUM ANALYZE hub.hub_start")


@pytest.mark.timing
def test_every_statement_of_the_record_stays_within_the_budget(
    writer: psycopg.Connection[Any], owner: psycopg.Connection[Any]
) -> None:
    _seed(owner)
    shapes: dict[str, Callable[[psycopg.Connection[Any]], object]] = {
        "newest": lambda c: c.execute("SELECT kind FROM hub.hub_start ORDER BY at DESC LIMIT 1").fetchone(),
        "window": lambda c: c.execute(
            "SELECT at, clean FROM hub.hub_start WHERE kind = 'start' AND at > %s ORDER BY at DESC LIMIT %s",
            (NOW - restarts.WINDOW, restarts.WINDOW_LIMIT),
        ).fetchall(),
        "insert start": lambda c: restarts.insert(c, "start", NOW, "unknown", clean=True, oom_kill=0),
        "insert stop": lambda c: restarts.insert(c, "stop", NOW, "unknown"),
    }
    figures: dict[str, list[float]] = {name: [] for name in shapes}
    found = restarts.read_previous(writer, NOW)
    assert len(found.starts) == restarts.WINDOW_LIMIT
    for _ in range(STATEMENT_ROUNDS):
        with writer.transaction():
            for name, run in shapes.items():
                begun = time.perf_counter()
                run(writer)
                figures[name].append(time.perf_counter() - begun)
    for name, runs in figures.items():
        median = sorted(runs)[len(runs) // 2]
        print(f"hub_start {name}: slowest {max(runs) * 1000:.2f} ms, median {median * 1000:.2f} ms")
    slowest = max(max(runs) for runs in figures.values())
    assert slowest < timing.BUDGET_SECONDS, figures
