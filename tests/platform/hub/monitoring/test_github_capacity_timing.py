"""E-87 / ADR-1191 for the routes ADR-1914 adds or changes: every single request of
`GET /v1/platform/github-capacity?hours=168` and of `POST /v1/device/github-budgets` with held reads (the hour row and
the defect's counter and audit rows besides the minute row) holds the bound of 100 ms at a volume above production's.

The tables the routes read and write are seeded first: `hub.github_budget_hour` with `BUDGETS` identities and
resources of `HOURS` hours each (a year; production reports about a dozen budgets since 2026-12-12),
`hub.github_budget_count` with the minutes of `COUNT_BUDGETS` budgets over `COUNT_DAYS` days, and `hub.audit` with
`AUDIT_ROWS` rows (a report with a held read appends audit rows, which read the chain's head). The seeded tables are
quieted (`tests/platform/hub/quiet.py`), then each route runs `RUNS` times, each request measured as ADR-1191 section 2
says, at the hub: from the request handed to the application to the last byte of the answer. The bound is asserted for
every single request; the figures and the plan of the capacity statement are printed (`pytest -s`).

Marked `timing` like the other volume tests of the hub: it runs without the coverage tracer.
"""

from __future__ import annotations

import statistics
import time
from collections import defaultdict
from datetime import UTC, datetime, timedelta

import pytest
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from agent_hub.github_budgets import capacity
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.monitoring.support import Watch
from tests.platform.hub.monitoring.test_fleet import admin
from tests.platform.hub.monitoring.test_github_budgets import PATH, item
from tests.platform.hub.quiet import quiet

BUDGETS = 20
HOURS = 24 * 365
COUNT_BUDGETS = 10
COUNT_DAYS = 30
AUDIT_ROWS = 300_000
RUNS = 100
BOUND_S = 0.100
CAPACITY = "/v1/platform/github-capacity"
MEASURED = (("GET", CAPACITY), ("POST", PATH))
SEEDED = ("hub.github_budget_hour", "hub.github_budget_count", "hub.audit")
SEED_HOURS = """
INSERT INTO hub.github_budget_hour (identity, resource, hour, rate_limit, remaining_min, counted_write, counted_read,
  counted_background, held_write, held_read, held_background, longest_write, longest_read, longest_background)
SELECT 'installation:' || b, 'core', %(end)s - make_interval(hours => h), 6750, (h * 37 + b) %% 6750,
  h %% 50, h %% 900, h %% 300, 0, CASE WHEN h %% 97 = 0 THEN 2 ELSE 0 END, h %% 7, 0, h %% 60, h %% 600
FROM generate_series(1, %(budgets)s) b CROSS JOIN generate_series(0, %(hours)s - 1) h
"""
SEED_MINUTES = """
INSERT INTO hub.github_budget_count (identity, resource, minute, rate_limit, remaining_min, counted_write,
  counted_read, counted_background)
SELECT 'installation:' || b, 'core', %(end)s - make_interval(mins => m), 6750, (m * 7 + b) %% 6750, m %% 5, m %% 30,
  m %% 9
FROM generate_series(1, %(budgets)s) b CROSS JOIN generate_series(1, %(minutes)s) m
"""
SEED_AUDIT = """
INSERT INTO hub.audit (seq, at, actor_kind, action, result, org_id, detail, prev_hash, hash)
SELECT %(head)s + i, %(at)s + i * interval '1 millisecond', 'user', 'read.org.audit', 'ok', NULL, '{}'::jsonb,
  CASE WHEN i = 1 THEN %(hash)s ELSE encode(sha256(convert_to((%(head)s + i - 1)::text, 'UTF8')), 'hex') END,
  encode(sha256(convert_to((%(head)s + i)::text, 'UTF8')), 'hex')
FROM generate_series(1, %(count)s) i
"""


class HubTime:
    """ADR-1191 section 2 at the hub, per method and path of `MEASURED` (as `test_build_rules_timing.HubTime`)."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app
        self.seconds: dict[tuple[str, str], list[float]] = defaultdict(list)

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or (scope["method"], scope["path"]) not in MEASURED:
            await self.app(scope, receive, send)
            return
        begun, key = time.perf_counter(), (scope["method"], scope["path"])

        async def timed_send(message: Message) -> None:
            await send(message)
            if message["type"] == "http.response.body" and not message.get("more_body", False):
                self.seconds[key].append(time.perf_counter() - begun)

        await self.app(scope, receive, timed_send)


def _seed(watch: Watch) -> None:
    end = watch.now().replace(minute=0, second=0, microsecond=0) - timedelta(hours=1)
    with watch.hub.pool.connection() as connection:
        connection.autocommit = True
        connection.execute(SEED_HOURS, {"end": end, "budgets": BUDGETS, "hours": HOURS})
        connection.execute(
            SEED_MINUTES, {"end": end, "budgets": COUNT_BUDGETS, "minutes": COUNT_DAYS * 24 * 60}
        )
        found = connection.execute("SELECT seq, hash, at FROM hub.audit ORDER BY seq DESC LIMIT 1").fetchone()
        head, last, at = (0, "0" * 64, None) if found is None else (found[0], found[1], found[2])
        connection.execute(SEED_AUDIT, {"head": head, "hash": last, "at": at or datetime.now(UTC), "count": AUDIT_ROWS})


def _plan(watch: Watch) -> str:
    end = watch.now().replace(minute=0, second=0, microsecond=0)
    with watch.hub.pool.connection() as connection:
        rows = connection.execute(
            "EXPLAIN (ANALYZE, BUFFERS) " + capacity.ROWS, (end - timedelta(hours=capacity.MAX_HOURS - 1), end)
        ).fetchall()
    text = "\n".join(str(row[0]) for row in rows)
    print(f"plan:\n{text}")
    return text


def _figures(name: str, seconds: list[float]) -> None:
    ordered = sorted(seconds)
    p99 = ordered[max(0, round(0.99 * len(ordered)) - 1)] * 1000
    print(
        f"{name}: budgets={BUDGETS} hours={HOURS} minutes={COUNT_BUDGETS * COUNT_DAYS * 1440} audit={AUDIT_ROWS}"
        f" runs={len(ordered)} p50_ms={statistics.median(ordered) * 1000:.2f} p99_ms={p99:.2f}"
        f" max_ms={ordered[-1] * 1000:.2f}"
    )


@pytest.mark.timing
def test_the_capacity_view_and_a_report_with_holds_hold_the_bound(
    watch: Watch, migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    _seed(watch)
    quiet(migrated_db, *SEEDED)  # the seed's checkpoint and autovacuum before the first timed call
    assert "github_budget_hour_hour" in _plan(watch)  # the index on `hour`, never the year of every budget
    stack = watch.hub.app.middleware_stack
    assert stack is not None
    hub_time = HubTime(stack)
    monkeypatch.setattr(watch.hub.app, "middleware_stack", hub_time)
    reader, device = admin(watch).browser, watch.fleet.client(watch.shared)
    budgets = [item(watch, 4000, identity=f"installation:{n}", counted={"read": 3}) for n in range(1, 11)]
    budgets[0] = item(watch, 300, identity="installation:1", held={"read": 2}, longest={"read": 4})
    budgets[1] = item(watch, 300, identity="installation:2", held={"write": 1, "read": 1}, longest={"write": 2})
    for _run in range(RUNS):
        answer = reader.get(CAPACITY, params={"hours": "168"})
        assert answer.status_code == 200, answer.text
        assert len(answer.json()["budgets"]) >= BUDGETS
        sent = device.post(PATH, json={"budgets": budgets})
        assert sent.status_code == 200, sent.text
    for method, path in MEASURED:
        seconds = hub_time.seconds[(method, path)]
        _figures(f"{method} {path}", seconds)
        assert len(seconds) == RUNS
        over = [f"{value * 1000:.1f} ms" for value in seconds if value > BOUND_S]
        assert not over, f"{method} {path}: {len(over)} requests over 100 ms: {over}"
