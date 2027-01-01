"""The production-shape volume of the timing tests of ADR-1914 (E-87, ADR-1191): the data builder the five timing files
share, one per measured path - `test_github_capacity_read_timing.py` (`GET /v1/platform/github-capacity`),
`test_github_breakdown_read_timing.py` (`GET /v1/platform/github-capacity/breakdown`),
`test_github_budgets_report_timing.py` (`POST /v1/device/github-budgets`), `test_github_budgets_fold_timing.py` (the job
`github_budgets.fold`) and `test_github_hub_meter_timing.py` (the job `github_budgets.hub_meter`).

Each file seeds, with `seed`, the tables its path reads or writes, each at the same volume (above production's):

- `hub.github_budget_hour`: `BUDGETS` identities with `HOURS` hours each (a year; production reports about a dozen
  budgets since 2026-12-12);
- `hub.github_budget_count`: the minutes of `COUNT_BUDGETS` budgets over `COUNT_DAYS` days;
- `hub.github_call_hour`: `BUDGETS` budgets with `LABELS` callers, endpoints and outcomes in each of `CALL_HOURS` hours
  (6 types x 25 endpoints x 2 outcomes), the breakdown's volume (ADR-1914 addendum);
- `hub.github_task_hour`: `TASKS` tasks per budget and hour of `CALL_HOURS`;
- `hub.audit`: `AUDIT_ROWS` rows after the scene's own (a pass with holds appends audit rows, which read the chain's
  head).

Every table is written by one set-based statement (`generate_series`) as the test server's superuser
(`HubDatabase.admin`), outside the hub's pool, whose statements the suite's guard measures; `hub.github_call_hour`
without evaluating its CHECK constraints per seeded row (`_unchecked`). The seeded tables are then quieted
(`tests/platform/hub/quiet.py`). `largest_reports` builds the two largest reports the report route takes, for the
report and fold files.
"""

from __future__ import annotations

import json
import statistics
from datetime import UTC, datetime, timedelta
from typing import Any

from psycopg import sql

from agent_hub.github_budgets import routes
from agent_hub.http import maximum
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.monitoring.support import Watch
from tests.platform.hub.monitoring.test_github_budgets import item
from tests.platform.hub.quiet import quiet

BUDGETS = 20
HOURS = 24 * 365
COUNT_BUDGETS = 10
COUNT_DAYS = 30
AUDIT_ROWS = 300_000
CALL_HOURS = 24 * 30
LABELS = 300
TASKS = 20
RUNS = 100
"""The requests of each measured route, and the rounds of each measured job."""
BOUND_S = maximum.DEFAULT_SECONDS

HOUR_TABLE = "hub.github_budget_hour"
MINUTE_TABLE = "hub.github_budget_count"
CALL_TABLE = "hub.github_call_hour"
TASK_TABLE = "hub.github_task_hour"
AUDIT_TABLE = "hub.audit"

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
CHECKS = (
    "SELECT conname, pg_catalog.pg_get_constraintdef(oid) FROM pg_catalog.pg_constraint"
    " WHERE conrelid = %s::regclass AND contype = 'c' ORDER BY conname"
)
"""The CHECK constraints of a table with their definitions (`_unchecked`)."""
ROWS = (
    "SELECT n.nspname || '.' || c.relname, c.reltuples::bigint FROM pg_catalog.pg_class c"
    " JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace"
    " WHERE n.nspname || '.' || c.relname = ANY(%s::text[]) ORDER BY 1"
)
"""The rows of the seeded tables as their analyze estimated them (`seed`)."""
SEED_AUDIT = """
INSERT INTO hub.audit (seq, at, actor_kind, action, result, org_id, detail, prev_hash, hash)
SELECT %(head)s + i, %(at)s + i * interval '1 millisecond', 'user', 'read.org.audit', 'ok', NULL, '{}'::jsonb,
  CASE WHEN i = 1 THEN %(hash)s ELSE encode(sha256(convert_to((%(head)s + i - 1)::text, 'UTF8')), 'hex') END,
  encode(sha256(convert_to((%(head)s + i)::text, 'UTF8')), 'hex')
FROM generate_series(1, %(count)s) i
"""


def seed(watch: Watch, database: HubDatabase, *tables: str) -> None:
    """`tables` at the module's volume (module docstring), then quieted: the seed's checkpoint and autovacuum before
    the first timed call."""
    end = watch.now().replace(minute=0, second=0, microsecond=0) - timedelta(hours=1)
    current = end + timedelta(hours=1)  # the breakdown's rows include the current hour
    with database.admin() as connection:
        if HOUR_TABLE in tables:
            connection.execute(SEED_HOURS, {"end": end, "budgets": BUDGETS, "hours": HOURS})
        if MINUTE_TABLE in tables:
            minutes = COUNT_DAYS * 24 * 60
            connection.execute(SEED_MINUTES, {"end": end, "budgets": COUNT_BUDGETS, "minutes": minutes})
        if CALL_TABLE in tables:
            values = {"end": current, "budgets": BUDGETS, "hours": CALL_HOURS, "labels": LABELS}
            _unchecked(connection, CALL_TABLE, SEED_CALLS, values)
        if TASK_TABLE in tables:
            connection.execute(SEED_TASKS, {"end": current, "budgets": BUDGETS, "hours": CALL_HOURS, "tasks": TASKS})
        if AUDIT_TABLE in tables:
            found = connection.execute("SELECT seq, hash, at FROM hub.audit ORDER BY seq DESC LIMIT 1").fetchone()
            head, last, at = (0, "0" * 64, None) if found is None else (found[0], found[1], found[2])
            values = {"head": head, "hash": last, "at": at or datetime.now(UTC), "count": AUDIT_ROWS}
            connection.execute(SEED_AUDIT, values)
    quiet(database, *tables)
    with database.admin() as connection:  # the rows the analyze counted, as evidence of the volume (`pytest -s`)
        counted = connection.execute(ROWS, (list(tables),)).fetchall()
    print("seeded, rows as analyzed: " + ", ".join(f"{table} {rows:,}" for table, rows in counted))


def _unchecked(connection: Any, table: str, statement: str, values: dict[str, Any]) -> None:
    """`statement` into `table` without evaluating the table's CHECK constraints for each seeded row, in one
    transaction: they are dropped, the rows written and each added back as it was, `NOT VALID`, so every row the hub
    writes afterwards is checked as in production. The seed's rows meet them by construction. The patterns of
    `hub.github_call_hour` (identity, type, endpoint) cost about 18 us per row in PostgreSQL's regular expressions:
    91 to 93 s of a 1-core work VM for its 4.3 million rows, against about 11 s without them (2.2 s for a fifth);
    the indexes are kept and written."""
    schema, name = table.split(".")
    target = sql.Identifier(schema, name)
    with connection.transaction():
        checks = connection.execute(CHECKS, (table,)).fetchall()
        assert checks, f"{table} has no CHECK constraint to leave out"
        for check, _definition in checks:
            connection.execute(sql.SQL("ALTER TABLE {} DROP CONSTRAINT {}").format(target, sql.Identifier(check)))
        connection.execute(statement, values)
        for check, definition in checks:
            added = sql.SQL("ALTER TABLE {} ADD CONSTRAINT {} ").format(target, sql.Identifier(check))
            connection.execute(added + sql.SQL(definition) + sql.SQL(" NOT VALID"))
        restored = connection.execute(CHECKS, (table,)).fetchall()
    assert [(check, f"{definition} NOT VALID") for check, definition in checks] == restored, restored


def figures(name: str, seconds: list[float]) -> None:
    """The volume, the count and the median, 99th percentile and maximum of `seconds` (`pytest -s`)."""
    ordered = sorted(seconds)
    p99 = ordered[max(0, round(0.99 * len(ordered)) - 1)] * 1000
    print(
        f"{name}: budgets={BUDGETS} hours={HOURS} minutes={COUNT_BUDGETS * COUNT_DAYS * 1440} audit={AUDIT_ROWS}"
        f" call_rows={BUDGETS * CALL_HOURS * LABELS} task_rows={BUDGETS * CALL_HOURS * TASKS}"
        f" runs={len(ordered)} p50_ms={statistics.median(ordered) * 1000:.2f} p99_ms={p99:.2f}"
        f" max_ms={ordered[-1] * 1000:.2f}"
    )


def over(seconds: list[float]) -> list[str]:
    """Every measure above `BOUND_S`, by its index."""
    return [f"#{index} {value * 1000:.1f} ms" for index, value in enumerate(seconds) if value > BOUND_S]


BODY_BYTES = 1024 * 1024
"""The body bound of `POST /v1/device/github-budgets` (`agent_hub.http.routing.REQUEST_BODY_BYTES`, 1 MiB)."""


def _budget(watch: Watch, number: int, sessions: list[str]) -> dict[str, Any]:
    """One budget with holds in every lane (an audit and a counter row each) and the window's `sessions`."""
    held = {"write": 1, "read": 2, "background": 3}
    found = item(watch, 300, identity=f"installation:{number}", counted={"read": 3}, held=held, longest={"read": 4})
    found["sessions"] = sessions
    found["calls"], found["session_calls"] = [], []
    return found


def largest_reports(watch: Watch) -> list[list[dict[str, Any]]]:
    """The two largest reports the route takes (Review 2 of 4ac0b44: the report at the contract's maximum), each with
    `MAX_BUDGETS` budgets, holds in every lane and `MAX_SESSIONS` sessions of the window per budget, and a breakdown of
    `MAX_CALLS` labels and `MAX_SESSION_CALLS` session counts in the whole report (`routes.ReportRequest`), the
    sessions those of the scene's tasks:

    - a: the breakdown spread over every budget;
    - b: the breakdown in one budget.
    """
    sessions = [watch.session(watch.shared, watch.mine.default_wg)[1] for _ in range(routes.MAX_SESSIONS)]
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
