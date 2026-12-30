"""U-HUB-events (removed events, timing; KONZEPT E-87, ADR-1191 section 6): `GET /v1/scopes/{scope_id}/removed-events`
answers within the maximum at a volume above production's. `hub.event_removed` holds 2,000,000 placeholders. The number
of events the class `event-contents-2026-12` removes on production is not measured; with the owner's extrapolation of
about 8.5 GB and more than 8192 sealed bytes each, it is at most about 1,040,000 (8.5 GB / 8,193 bytes). They are spread
over 20,000 tasks of two scopes, and the read task holds 50,000 of them. Every single one of 200 calls of each read (the
newest page of 1,000, a page from the middle, the last page and a task without placeholders) stays below the maximum in
the hub's process, on a real PostgreSQL, and so does the statement alone: the bound is the slowest call (ADR-1191
section 2: a percentile is a reporting aid, never the bound); the max, p99, median and p95 are printed beside it. Each
call is a member's signed request through the hub app: signature and rights check, worker thread, read audit, the
statement on `event_removed_task` and the JSON encoding are inside the measured time (the client's contract validation
is not). The seeded table is quieted before the first call (`tests/platform/hub/quiet.py`)."""

from __future__ import annotations

import statistics
import time
from typing import Any

import psycopg
import pytest

from agent_hub.http import limits, maximum
from tests.platform.hub.autofix.test_autofix_timing import figures
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.contexts.support import NOT_CONTRACT
from tests.platform.hub.events.support import Scene
from tests.platform.hub.orgs.support import new_id
from tests.platform.hub.quiet import quiet

TOTAL, TASKS, MINE, CALLS = 2_000_000, 20_000, 50_000, 200
BOUND_SECONDS = maximum.of_seconds("GET /v1/scopes/{scope_id}/removed-events")
"""ADR-1191: no single call and no statement over the maximum."""
V7 = "overlay(gen_random_uuid()::text placing '7' from 15 for 1)::uuid"
SEED = f"""
INSERT INTO hub.event_removed (scope_id, scope_seq, id, org_id, wg_id, task_id, session_id, author_id, kind, ts, size,
  received_at, reason, removed_at)
SELECT CASE WHEN n %% 2 = 0 THEN %(wg)s::uuid ELSE %(other)s::uuid END, 1000000 + n, {V7}, %(org)s, %(wg)s,
  ('01930037-0000-7000-8000-' || lpad(to_hex(n %% {TASKS}), 12, '0'))::uuid, {V7}, %(author)s,
  (ARRAY['session.tool', 'operation.result', 'workvm.run', 'session.file'])[1 + n %% 4],
  %(now)s - n * interval '1 second', 9000 + n %% 100000, %(now)s - n * interval '1 second', 'cleanup-2026-12', %(now)s
FROM generate_series(1, {TOTAL - MINE}) n;
INSERT INTO hub.event_removed (scope_id, scope_seq, id, org_id, wg_id, task_id, session_id, author_id, kind, ts, size,
  received_at, reason, removed_at)
SELECT %(wg)s, n, {V7}, %(org)s, %(wg)s, %(task)s, %(session)s, %(author)s, 'workvm.run',
  %(now)s - (1000000 - n) * interval '1 second', 9000 + n, %(now)s - (1000000 - n) * interval '1 second',
  'cleanup-2026-12', %(now)s
FROM generate_series(1, {MINE}) n;
ANALYZE hub.event_removed
"""


def call(scene: Scene, task: str, **query: str) -> dict[str, Any]:
    response = scene.reader.browser.get(
        f"/v1/scopes/{scene.wg}/removed-events", params={"task": task, **query}, extensions=NOT_CONTRACT
    )
    assert response.status_code == 200, response.text
    return dict(response.json())


def measure(scene: Scene, task: str, query: dict[str, str]) -> list[float]:
    """The durations of `CALLS` calls in seconds."""
    durations = []
    for _ in range(CALLS):
        started = time.perf_counter()
        call(scene, task, **query)
        durations.append(time.perf_counter() - started)
    return durations


@pytest.mark.timing
def test_every_call_of_the_removed_events_read_stays_below_the_maximum(
    scene: Scene, owner: psycopg.Connection[Any], migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    # the test measures the read, not the rate limit of one browser session (`agent_hub.http.limits`)
    monkeypatch.setitem(limits.PER_MINUTE, "session", 5 * CALLS * 2)
    task, session = scene.start_session()
    params = {
        "wg": scene.wg,
        "other": scene.draft.default_wg,
        "org": scene.org,
        "task": task,
        "session": session,
        "author": scene.device.id,
        "now": scene.world.hub.clock(),
    }
    for statement in SEED.split(";"):
        owner.execute(statement, params if "%(" in statement else None)
    quiet(migrated_db, "hub.event_removed")
    newest = call(scene, task)
    assert [item["scope_seq"] for item in newest["removed"]][:2] == [MINE, MINE - 1]
    assert (len(newest["removed"]), newest["next_before"]) == (1000, MINE - 999)
    reads = {
        "newest page": {},
        "a page from the middle": {"before": str(MINE // 2)},
        "the last page": {"before": "500"},
        "a task without placeholders": {},
    }
    found: dict[str, list[float]] = {}
    for name, query in reads.items():
        found[name] = measure(scene, new_id() if name == "a task without placeholders" else task, query)
    for name, durations in found.items():
        print("ms max/p99/median", name, [round(value, 1) for value in figures(durations)])
        print("ms p95", name, round(statistics.quantiles(durations, n=100)[94] * 1000, 1))
    # the statement alone, as the route runs it (`agent_hub.events.removed.removed_of_task`), on the newest page
    plan = owner.execute(
        "EXPLAIN (ANALYZE, FORMAT JSON) SELECT scope_seq, kind, ts, task_id, session_id, author_id, received_at,"
        " removed_at, reason FROM hub.event_removed WHERE task_id = %s AND scope_id = %s AND scope_seq < %s"
        " ORDER BY scope_seq DESC LIMIT %s",
        (task, scene.wg, 10**16, 1001),
    ).fetchone()
    assert plan is not None
    statement_ms = plan[0][0]["Execution Time"]
    print({"statement_ms": statement_ms, "plan": plan[0][0]["Plan"]["Plans"][0]["Node Type"]})
    assert statement_ms < BOUND_SECONDS * 1000
    for name, durations in found.items():
        assert max(durations) < BOUND_SECONDS, (name, max(durations))
