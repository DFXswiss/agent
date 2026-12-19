"""U-HUB-subscriptions (timing, ADR-1191 sections 2 and 6): the statement by which the job `subscriptions.courses` finds
the users who read the page lately, `course.READERS`, stays below 100 ms in every execution on a large `hub.audit`,
also once PostgreSQL has switched it to a generic plan, and reads the partial index `audit_summary_reads` (migration
`20261219054003_audit_summary_reads`).

The scene: `OTHER` audit rows of other actions over the last 30 days (reads of other routes, writes), and the read log's
rows of the page for `READERS` users, one per user and query every 5 minutes over the last `DAYS` days - as many as the
read log writes for users who keep the page open with two ranges all day. The statement runs `EXECUTIONS` times on one
connection with the hub's defaults (the server may keep custom plans there) and `EXECUTIONS` times with
`plan_cache_mode = force_generic_plan` (a setting of that test connection alone); every execution is timed from the
call to the last row fetched and must stay below `BOUND_MS`; no average, percentile or repetition excuses one. The
generic plan must read `audit_summary_reads`, so a statement or an index the planner cannot use fails here before any
figure does."""

from __future__ import annotations

import time
from datetime import UTC, datetime, timedelta
from typing import Any

import psycopg
import pytest

from agent_hub.crypto.ids import uuid7
from agent_hub.subscriptions import course
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.quiet import quiet

pytestmark = [pytest.mark.timing]
OTHER = 2_000_000
"""Audit rows of other actions."""
READERS = 400
"""Users who read the page."""
DAYS = 3
"""Days of reads of the page, one row per user and query every 5 minutes (2 queries)."""
EXECUTIONS = 16
"""Executions per connection: the first five custom, from the sixth prepared on the server, then generic plans."""
BOUND_MS = 100.0

_OTHER = """
INSERT INTO hub.audit (seq, at, actor_kind, actor_id, action, result, prev_hash, hash)
SELECT s.base + k, date_trunc('milliseconds', %(now)s::timestamptz - make_interval(secs => k * 1.3)), 'user',
  %(actor)s::uuid,
  (ARRAY['read.me.subscriptions', 'read.tasks', 'task.update', 'read.me.subscriptions.usage'])[1 + k %% 4],
  'ok', md5('p' || k) || md5('q' || k), md5('h' || k) || md5('j' || k)
FROM (SELECT coalesce(max(seq), 1) AS base FROM hub.audit) s CROSS JOIN generate_series(1, %(count)s) k
"""
"""`OTHER` rows of other actions, one every 1.3 s back from now (about 30 days), continuing the chain's sequence after
its newest row; the statement reads none of the chain's columns."""
_READS = """
INSERT INTO hub.audit (seq, at, actor_kind, actor_id, action, result, prev_hash, hash)
SELECT s.base + row_number() OVER (), date_trunc('milliseconds', %(now)s::timestamptz - make_interval(secs => k * 150)
  - make_interval(secs => u.n %% 150)), 'user', u.id, 'read.me.subscriptions.summary', 'ok',
  md5(u.id::text || 'p' || k) || md5('q' || k), md5(u.id::text || 'h' || k) || md5('j' || k)
FROM (SELECT coalesce(max(seq), 1) AS base FROM hub.audit) s,
  unnest(%(users)s::uuid[]) WITH ORDINALITY AS u(id, n) CROSS JOIN generate_series(0, %(steps)s) k
"""
"""The read log's rows of the page: per user one every 150 s (one per query of two every 5 minutes) over `DAYS` days."""


def _seed(database: HubDatabase, now: datetime) -> list[str]:
    users = [str(uuid7()) for _ in range(READERS)]
    with database.admin() as admin:
        admin.execute(_OTHER, {"now": now, "actor": uuid7(), "count": OTHER})
        admin.execute(_READS, {"now": now, "users": users, "steps": DAYS * 86_400 // 150})
    quiet(database, "hub.audit")
    return users


def _timed(connection: psycopg.Connection[Any], since: datetime) -> tuple[list[float], set[str]]:
    took, found = [], set()
    for _ in range(EXECUTIONS):
        started = time.perf_counter()
        rows = connection.execute(course.READERS, {"since": since}).fetchall()
        took.append((time.perf_counter() - started) * 1000)
        found = {str(user) for (user,) in rows}
    return took, found


def test_the_readers_statement_reads_its_index_and_stays_within_the_bound(migrated_db: HubDatabase) -> None:
    now = datetime.now(UTC)
    users = _seed(migrated_db, now)
    since = now - timedelta(seconds=course.READ_SECONDS)
    with migrated_db.connect(migrated_db.writer_role, autocommit=True) as default:
        by_default, found = _timed(default, since)
        [(custom, generic)] = default.execute(
            "SELECT custom_plans, generic_plans FROM pg_catalog.pg_prepared_statements"
        ).fetchall()
    with migrated_db.connect(migrated_db.writer_role, autocommit=True) as forced:
        forced.execute("SET plan_cache_mode = force_generic_plan")
        by_force, forced_found = _timed(forced, since)
        generic_query = course.READERS.replace("%(since)s", "$1::timestamptz")
        plan = "\n".join(row[0] for row in forced.execute(f"EXPLAIN (GENERIC_PLAN) {generic_query}").fetchall())
    print(
        f"\nE-87 course.READERS over {OTHER} other rows and {READERS} readers of {DAYS} days, ms per execution,"
        f" hub defaults ({custom} custom, {generic} generic plans):",
        [round(v, 1) for v in by_default],
    )
    print("E-87 course.READERS, force_generic_plan:", [round(v, 1) for v in by_force])
    print(plan)
    # every reader of the last 15 minutes, nobody else
    assert found == forced_found == set(users)
    # whichever plan the server keeps by default, the forced connection measured the generic one
    assert "audit_summary_reads" in plan, plan
    over = [round(v, 1) for v in by_default + by_force if v >= BOUND_MS]
    assert over == [], f"executions at or over {BOUND_MS} ms: {over} (defaults {by_default}, forced {by_force})"
