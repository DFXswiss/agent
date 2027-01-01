"""U-HUB-contexts (timing, ADR-1191 sections 2 and 4): the statement of the untold pass's scan, `watch._LAST_AUDITED`,
stays below the maximum in every execution on one connection, also once PostgreSQL has switched it to a generic plan.

Review 2 of #1725 measured its earlier shape, `task_id = ANY(...) AND target_id = ANY(...)`, at 153.5 to 157.4 ms over
2,001 links from the eleventh execution on a connection: psycopg prepares a statement on the server from its sixth
execution (`prepare_threshold` 5), PostgreSQL plans the first five executions of a prepared statement each for its
values and may then keep one generic plan, and that plan left the links to a filter compared element by element. The
merged shape looks up each pair of task and link in the partial index `audit_untold` (a lateral subquery kept by
`OFFSET 0`), in a custom and a generic plan alike.

The scene is the one of that review: `LINKS` links on tasks of their own with `UNTOLD` untold audits each, the scan's
whole list of links in one statement - five times the links past the bound of `test_untold_pass_timing.py` (401). The
test runs the statement `EXECUTIONS` times on one connection with the hub's defaults, checks that the server kept a
generic plan for it (`pg_prepared_statements.generic_plans`), and `EXECUTIONS` times on a connection with
`plan_cache_mode = force_generic_plan`, a setting of that test connection alone. Every execution is timed from the call
to the last row fetched and must stay below `BOUND_MS`; no average, percentile or repetition excuses one. The generic
plan itself must look up `audit_untold` by both columns of the pair (`EXPLAIN (GENERIC_PLAN)`), so a shape whose
generic plan filters the links fails here before any figure does."""

from __future__ import annotations

import time
from typing import Any

import psycopg
import pytest

from agent_hub.contexts import watch as hub_watch
from agent_hub.crypto.ids import uuid7
from agent_hub.http import maximum
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.quiet import quiet

pytestmark = [pytest.mark.timing]
LINKS = 2001
UNTOLD = 6
"""Untold audits per link, one per epoch and reason the link went through."""
EXECUTIONS = 16
"""Executions per connection: the first five custom, from the sixth prepared on the server, then generic plans."""
BOUND_MS = maximum.DEFAULT_MS

_SEED = f"""
INSERT INTO hub.audit (seq, at, actor_kind, action, result, org_id, task_id, target_kind, target_id, detail, prev_hash,
  hash)
SELECT s.base + row_number() OVER (), date_trunc('milliseconds', now() - make_interval(mins => k)), 'hub',
  '{hub_watch.AUDIT}', 'ok', %(org)s::uuid, l.task_id, 'pr_link', l.tag,
  jsonb_build_object('epoch', 1 + k %% 2, 'event', '{hub_watch.UNTOLD_EVENT}', 'reason', 'r' || k),
  md5(l.tag || 'p' || k) || md5(l.tag || 'q' || k), md5(l.tag || 'h' || k) || md5(l.tag || 'j' || k)
FROM (SELECT coalesce(max(seq), 1) AS base FROM hub.audit) s,
  unnest(%(tasks)s::uuid[], %(tags)s::text[]) AS l(task_id, tag) CROSS JOIN generate_series(1, {UNTOLD}) k
"""
"""`UNTOLD` untold audits of `pr.conflict` for each pair, as `untold_link` writes them, each with an epoch and reason of
its own. They continue the chain's sequence after its newest row, or after 1 in an empty chain, since only the row 1
goes without `prev_hash`; the statement reads none of the chain's columns."""


def _links(database: HubDatabase) -> tuple[list[str], list[str]]:
    """The pairs of the scene, seeded with their untold audits: task IDs and link tags in the order `_audited` passes
    them (sorted by task, then tag)."""
    links = sorted((str(uuid7()), f"untold-plan-{index:05d}") for index in range(LINKS))
    tasks, tags = [task for task, _tag in links], [tag for _task, tag in links]
    with database.admin() as admin:
        admin.execute(_SEED, {"org": uuid7(), "tasks": tasks, "tags": tags})
    quiet(database, "hub.audit")
    return tasks, tags


def _timed(connection: psycopg.Connection[Any], tasks: list[str], tags: list[str]) -> list[float]:
    """The time in ms of each of `EXECUTIONS` executions of the statement on `connection`, each to its last row, and
    checks that every execution answers every pair's newest audit per epoch and reason."""
    took = []
    for _ in range(EXECUTIONS):
        started = time.perf_counter()
        rows = connection.execute(hub_watch._LAST_AUDITED, (tasks, tags)).fetchall()
        took.append((time.perf_counter() - started) * 1000)
        assert len(rows) == LINKS * UNTOLD  # each seeded audit has an epoch and reason of its own
    return took


def test_the_scan_statement_stays_within_the_bound_in_its_generic_plan(migrated_db: HubDatabase) -> None:
    tasks, tags = _links(migrated_db)
    with migrated_db.connect(migrated_db.writer_role, autocommit=True) as default:
        by_default = _timed(default, tasks, tags)
        # the connection prepared nothing but the statement, whatever its shape: exactly one row
        [(custom, generic)] = default.execute(
            "SELECT custom_plans, generic_plans FROM pg_catalog.pg_prepared_statements"
        ).fetchall()
    with migrated_db.connect(migrated_db.writer_role, autocommit=True) as forced:
        forced.execute("SET plan_cache_mode = force_generic_plan")
        by_force = _timed(forced, tasks, tags)
        generic_query = hub_watch._LAST_AUDITED.replace("%s::uuid[]", "$1::uuid[]").replace("%s::text[]", "$2::text[]")
        plan = "\n".join(row[0] for row in forced.execute(f"EXPLAIN (GENERIC_PLAN) {generic_query}").fetchall())
    print(
        f"\nms per execution, hub defaults ({custom} custom, {generic} generic plans):",
        [round(v, 1) for v in by_default],
    )
    print("ms per execution, force_generic_plan:", [round(v, 1) for v in by_force])
    print(plan)
    assert generic > 0, f"the server kept no generic plan ({custom} custom plans), so the switch was not measured"
    assert "audit_untold" in plan, plan
    assert "Index Cond: ((task_id = l.task_id) AND (target_id = l.target_id))" in plan, plan
    assert "ANY" not in plan, plan
    over = [round(v, 1) for v in by_default + by_force if v >= BOUND_MS]
    assert over == [], f"executions at or over {BOUND_MS} ms: {over} (defaults {by_default}, forced {by_force})"
