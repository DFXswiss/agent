"""E-87 / ADR-1191 for the routes ADR-1914 adds or changes: every single request of
`GET /v1/platform/github-capacity?hours=168`, of `GET /v1/platform/github-capacity/breakdown` over 24 hours with the
top 25 (addendum) and of `POST /v1/device/github-budgets` at the contract's maximum (the words, minutes and windows
and the kept report, ADR-1914 section 2b) holds the bound of 100 ms at a volume above production's; so does every pass
of the job `github_budgets.fold`, which folds each report into the hour, the changes of the limit, the breakdown and
the defects of its holds, run after each report until none is left, and every pass of the job
`github_budgets.hub_meter`, which writes the hub's own clients' figures and holds with the same statements (ADR-1914
section 2a).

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

import gc
import json
import statistics
import time
from collections import defaultdict
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from agent_hub.audit.chain import append_audits
from agent_hub.github_budgets import capacity, defects, hub_meter, jobs, routes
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
BREAKDOWN = "/v1/platform/github-capacity/breakdown"
MEASURED = (("GET", CAPACITY), ("GET", BREAKDOWN), ("POST", PATH))
SEEDED = (
    "hub.github_budget_hour",
    "hub.github_budget_count",
    "hub.audit",
    "hub.github_call_hour",
    "hub.github_task_hour",
)
CALL_HOURS = 24 * 30
LABELS = 300
"""The breakdown's volume (ADR-1914 addendum): `BUDGETS` budgets with `LABELS` callers, endpoints and outcomes in
each of `CALL_HOURS` hours (6 types x 25 endpoints x 2 outcomes; the measured budget is one of them), and `TASKS`
tasks per budget and hour."""
TASKS = 20
SEED_CALLS = """
INSERT INTO hub.github_call_hour (identity, resource, hour, kind, endpoint, outcome, calls)
SELECT 'installation:' || b, 'core', %(end)s - make_interval(hours => h), 'kind_' || (l %% 6),
  'GET /repos/{r}/e' || ((l / 6) %% 25), CASE WHEN l < 150 THEN 'counted' ELSE 'fresh' END, 1 + (h * l) %% 97
FROM generate_series(1, %(budgets)s) b CROSS JOIN generate_series(0, %(hours)s - 1) h
  CROSS JOIN generate_series(0, %(labels)s - 1) l
"""
SEED_TASKS = """
INSERT INTO hub.github_task_hour (identity, resource, hour, task_id, calls)
SELECT 'installation:' || b, 'core', %(end)s - make_interval(hours => h), md5('task-' || t)::uuid, 1 + (h + t) %% 50
FROM generate_series(1, %(budgets)s) b CROSS JOIN generate_series(0, %(hours)s - 1) h
  CROSS JOIN generate_series(1, %(tasks)s) t
"""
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


def _seed(watch: Watch, database: HubDatabase) -> None:
    """The volume (module docstring), written as the test server's superuser (`HubDatabase.admin`), outside the hub's
    pool, whose statements the suite's guard measures."""
    end = watch.now().replace(minute=0, second=0, microsecond=0) - timedelta(hours=1)
    with database.admin() as connection:
        connection.execute(SEED_HOURS, {"end": end, "budgets": BUDGETS, "hours": HOURS})
        connection.execute(SEED_MINUTES, {"end": end, "budgets": COUNT_BUDGETS, "minutes": COUNT_DAYS * 24 * 60})
        current = end + timedelta(hours=1)  # the breakdown's rows include the current hour
        connection.execute(SEED_CALLS, {"end": current, "budgets": BUDGETS, "hours": CALL_HOURS, "labels": LABELS})
        connection.execute(SEED_TASKS, {"end": current, "budgets": BUDGETS, "hours": CALL_HOURS, "tasks": TASKS})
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
    _seed(watch, migrated_db)
    quiet(migrated_db, *SEEDED)  # the seed's checkpoint and autovacuum before the first timed call
    assert "github_budget_hour_hour" in _plan(watch)  # the index on `hour`, never the year of every budget
    stack = watch.hub.app.middleware_stack
    assert stack is not None
    hub_time = HubTime(stack)
    monkeypatch.setattr(watch.hub.app, "middleware_stack", hub_time)
    reader, device = admin(watch).browser, watch.fleet.client(watch.shared)
    sessions = [watch.session(watch.shared, watch.mine.default_wg)[1] for _ in range(routes.MAX_SESSIONS)]
    reports = _largest_reports(watch, sessions)
    monkeypatch.setattr(defects, "append_audits", _timed_append(append_audits))  # the name `defects` calls
    LOCKED.clear()
    gc.collect()  # the garbage of the seeding, noise the routes do not cause (as `autofix/test_autofix_timing.py`)
    folds: list[float] = []
    for _run in range(RUNS):
        answer = reader.get(CAPACITY, params={"hours": "168"})
        assert answer.status_code == 200, answer.text
        assert len(answer.json()["budgets"]) >= BUDGETS
        day = reader.get(BREAKDOWN, params={"identity": "installation:3", "hours": "24", "top": "25"})
        assert day.status_code == 200, day.text
        assert len(day.json()["by_hour"]) == 24
        for budgets in reports:
            sent = device.post(PATH, json={"budgets": budgets})
            assert sent.status_code == 200, sent.text
            folds.extend(_fold_passes(watch))  # the job's passes after the report, as it runs every second
    assert len(folds) >= RUNS * len(reports)  # every report folded, one report at the contract's maximum per pass
    assert watch.desk.rows("SELECT count(*) FROM hub.github_budget_report WHERE folded_at IS NULL") == [(0,)]
    _figures("job github_budgets.fold", folds)
    assert len(LOCKED) == len(folds)  # every pass appended its holds' audit rows once, after its other rows
    _figures("job github_budgets.fold audit lock held", LOCKED)
    over = [f"#{index} {value * 1000:.1f} ms" for index, value in enumerate(folds) if value > BOUND_S]
    assert not over, f"github_budgets.fold: {len(over)} passes over 100 ms: {over}"
    for method, path in MEASURED:
        seconds = hub_time.seconds[(method, path)]
        _figures(f"{method} {path}", seconds)
        assert len(seconds) == RUNS * (len(reports) if path == PATH else 1)
        over = [f"#{index} {value * 1000:.1f} ms" for index, value in enumerate(seconds) if value > BOUND_S]
        assert not over, f"{method} {path}: {len(over)} requests over 100 ms: {over}"
    passes = _hub_meter_passes(watch)
    _figures("job github_budgets.hub_meter", passes)
    over = [f"{value * 1000:.1f} ms" for value in passes if value > BOUND_S]
    assert not over, f"github_budgets.hub_meter: {len(over)} passes over 100 ms: {over}"


APPENDS: list[float] = []
"""When the audit append of the running fold pass began (`_timed_append`)."""
LOCKED: list[float] = []
"""How long each fold pass held the global audit lock: from the start of its audit append, which takes the lock, to
the end of its commit, which releases it (ADR-1914 section 2b, Review 1 of 4994c25)."""


def _timed_append(append: Any) -> Any:
    def timed(connection: Any, rows: Any) -> Any:
        APPENDS.append(time.perf_counter())
        return append(connection, rows)

    return timed


def _fold_passes(watch: Watch) -> list[float]:
    """The passes of the job `github_budgets.fold` until no report is left, each timed as a whole (its transaction),
    and the time each held the audit lock (`LOCKED`)."""
    passes: list[float] = []
    while True:
        APPENDS.clear()
        begun = time.perf_counter()
        folded = jobs.fold_reports(watch.hub)
        ended = time.perf_counter()
        if not folded:
            return passes
        passes.append(ended - begun)
        if APPENDS:
            LOCKED.append(ended - APPENDS[0])


BODY_BYTES = 1024 * 1024
"""The body bound of `POST /v1/device/github-budgets` (`agent_hub.http.routing.REQUEST_BODY_BYTES`, 1 MiB)."""


def _budget(watch: Watch, number: int, sessions: list[str]) -> dict[str, Any]:
    """One budget with holds in every lane (an audit and a counter row each) and the window's `sessions`."""
    held = {"write": 1, "read": 2, "background": 3}
    found = item(watch, 300, identity=f"installation:{number}", counted={"read": 3}, held=held, longest={"read": 4})
    found["sessions"] = sessions
    found["calls"], found["session_calls"] = [], []
    return found


def _largest_reports(watch: Watch, sessions: list[str]) -> list[list[dict[str, Any]]]:
    """The two largest reports the route takes (Review 2 of 4ac0b44: the report at the contract's maximum), each with
    `MAX_BUDGETS` budgets, holds in every lane and `MAX_SESSIONS` sessions of the window per budget, and a breakdown of
    `MAX_CALLS` labels and `MAX_SESSION_CALLS` session counts in the whole report (`routes.ReportRequest`):

    - a: the breakdown spread over every budget;
    - b: the breakdown in one budget.
    """
    labels = [
        {"kind": f"kind_{n % 10}", "endpoint": f"GET /repos/{{r}}/e{n // 10}", "outcome": "counted", "count": 1 + n}
        for n in range(routes.MAX_CALLS)
    ]
    counts = [{"session": session, "count": 2} for session in sessions[: routes.MAX_SESSION_CALLS]]
    spread = [_budget(watch, n, sessions) for n in range(1, routes.MAX_BUDGETS + 1)]
    for index, label in enumerate(labels):
        spread[index % len(spread)]["calls"].append(label)
    for index, count in enumerate(counts):
        spread[index % len(spread)]["session_calls"].append(count)
    one = [_budget(watch, n, sessions) for n in range(1, routes.MAX_BUDGETS + 1)]
    one[0]["calls"], one[0]["session_calls"] = labels, counts
    for name, budgets in (("a", spread), ("b", one)):
        size = len(json.dumps({"budgets": budgets}).encode())
        assert size <= BODY_BYTES, size
        print(f"report {name}: budgets={len(budgets)} calls={routes.MAX_CALLS} bytes={size}")
    return [spread, one]


HUB_IDENTITIES = 4
"""The hub's own installations a pass writes (ADR-1914 section 2a): the reader's, the DFX App's and two more."""


def _hub_meter_passes(watch: Watch) -> list[float]:
    """`RUNS` passes of the job `github_budgets.hub_meter` (review finding 1), each with `HUB_IDENTITIES` installations
    in both resources, counted requests and holds in every lane (each hold an audit row and a counter row) against
    the seeded hour, minute and audit tables; each whole pass - one transaction - measured, and its statements by the
    suite's guard."""
    reset = int(watch.now().timestamp()) + 1800
    seconds: list[float] = []
    for run in range(RUNS):
        meter = hub_meter.Meter()
        for number in range(1, HUB_IDENTITIES + 1):
            identity = f"installation:{number}"
            for resource in ("core", "graphql"):
                for lane in ("read", "write"):
                    remaining = 4000 - run
                    meter.reading(
                        identity, resource, limit=5000, remaining=remaining, reset=reset, lane=lane, counted=True
                    )
                    meter.held(identity, resource, lane=lane, seconds=30 + run)
                meter.held(identity, resource, lane="background", seconds=5)
        begun = time.perf_counter()
        assert jobs.flush_hub_meter(watch.hub, meter) == HUB_IDENTITIES * 2
        seconds.append(time.perf_counter() - begun)
    return seconds
