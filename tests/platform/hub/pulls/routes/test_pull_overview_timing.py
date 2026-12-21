"""U-HUB-pull-overview (timing, ADR-1516, rule E-87): 50 repositories with 1,000 open pull requests each and the
organization's setting at its 50 entries; 200 calls of each route of the open pull request overview - the counts, the
setting, an unchanged save and a save that changes the list of the core organization (which writes no list since
ADR-1191 V51: the job `pulls.sync_overview` follows within a second) - through the hub app as a member's or an
admin's signed request, on a real PostgreSQL. Each request is measured whole (signature, rights, audit, statement,
encoding); every single request stays below 100 ms in the hub's process (the owner's rule counts each request, never
a percentile), and the p95 and the maximum per request are printed as the figures of ADR-1191 section 6."""

from __future__ import annotations

import statistics
import time
from collections.abc import Callable
from dataclasses import replace
from typing import Any
from uuid import UUID

import httpx
import psycopg
import pytest

from agent_hub import github_access
from agent_hub.http import limits
from agent_hub.pulls import handoff, overview, store, sync
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.credentials.support import Desk
from tests.platform.hub.pulls.timing_links import job_summary
from tests.platform.hub.quiet import quiet

REPOS, PULLS, CALLS = 50, 1000, 200
WAITING, OTHER_ORGS = 100_000, 1000
"""Rows waiting in `hub.audit_read_wait` (reads of a long hold of the audit lock) and waiting overview rows of other
organizations: the save's ordering question (`readwait._EARLIER`) must read none of them (ADR-1191 V51)."""
P95_SECONDS = 0.100
V7 = "overlay(gen_random_uuid()::text placing '7' from 15 for 1)::uuid"
SEED = f"""
INSERT INTO hub.core_repo (id, org_id, full_name, listed_at, read_at, reconciled_at, reader, reconcile_seconds)
SELECT {V7}, %(org)s, 'example-org/repo-' || r, %(now)s, %(now)s, %(now)s, 'ok', 60 FROM generate_series(1, {REPOS}) r;
INSERT INTO hub.core_pull (id, org_id, repo_id, number, title, author, draft, labels, state, base, head, head_sha,
  created_at, updated_at, ci, class, counted, merge_ready, release, read_at, written_by)
SELECT {V7}, %(org)s, r.id, n, 'Pull ' || n, 'author-' || (n %% 20), n %% 5 = 0, ARRAY['label'],
  CASE WHEN n %% 10 = 0 THEN 'merged' ELSE 'open' END, 'develop', 'feature-' || n, repeat('b', 40), %(now)s, %(now)s,
  'success', 'waiting', true, false, false, %(now)s, 'reconcile'
FROM hub.core_repo r CROSS JOIN generate_series(1, {PULLS}) n WHERE r.org_id = %(org)s;
INSERT INTO hub.audit_read_wait (at, actor_kind, action, result, detail)
SELECT %(now)s, 'hub', 'read.me', 'ok', '{{}}'::jsonb FROM generate_series(1, {WAITING});
INSERT INTO hub.audit_read_wait (at, actor_kind, action, result, org_id, target_kind, target_id, detail)
SELECT %(now)s, 'hub', 'org.pull_overview', 'ok', o.id, 'org', o.id::text, '{{"before_count": 0, "count": 1}}'::jsonb
FROM (SELECT {V7} AS id FROM generate_series(1, {OTHER_ORGS})) o;
ANALYZE hub.core_repo, hub.core_pull, hub.audit_read_wait;
"""
SEEDED = ("hub.core_repo", "hub.core_pull", "hub.audit_read_wait")
"""The tables `SEED` fills, quieted before the first timed call (`tests/platform/hub/quiet.py`, CONTRIBUTING)."""
SETTING = [f"example-org/repo-{r}" for r in range(1, REPOS + 1)]


def measure(request: Callable[[], httpx.Response]) -> list[float]:
    durations = []
    for _ in range(CALLS):
        started = time.perf_counter()
        response = request()
        durations.append(time.perf_counter() - started)
        assert response.status_code == 200, response.text
    return durations


def statements(desk: Desk) -> dict[str, list[float]]:
    """`CALLS` runs each of the statements ADR-1191 V51 adds to or changes behind a request, at this volume: the
    authorized list (`github_access.AUTHORIZED`), the reader's list (`store.listed`) and the webhook hand-off
    (`handoff.listed_repos`), each with `github_access.IN_EFFECT`, and the list's state (`sync.pending`)."""
    org = desk.scene.org
    config = desk.hub.app.state.hub.config
    found: dict[str, list[float]] = {}
    calls: dict[str, Callable[[psycopg.Connection[Any]], object]] = {
        "statement AUTHORIZED": lambda c: c.execute(github_access.AUTHORIZED, (org,)).fetchall(),
        "statement store.listed": store.listed,
        "statement handoff.listed_repos": lambda c: handoff.listed_repos(c, "example-org/repo-1"),
        "statement sync.pending": lambda c: sync.pending(c, config, UUID(str(org))),
    }
    with desk.hub.pool.connection() as connection:
        for name, call in calls.items():
            found[name] = []
            for _ in range(CALLS):
                started = time.perf_counter()
                call(connection)
                found[name].append(time.perf_counter() - started)
    return found


@pytest.mark.timing
def test_every_request_of_every_route_of_the_overview_stays_below_100_ms(
    desk: Desk, owner: psycopg.Connection[Any], migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setitem(limits.PER_MINUTE, "session", CALLS * 10)
    now = desk.hub.clock()
    for statement in SEED.split(";"):
        if statement.strip():
            owner.execute(statement, {"org": desk.scene.org, "now": now})
    quiet(migrated_db, *SEEDED)  # the seed's checkpoints and autovacuum before the first timed call
    org = desk.scene.org
    setting, counts = f"/v1/orgs/{org}/pull-overview", f"/v1/orgs/{org}/pulls/open-counts"
    admin, reader = desk.scene.admin.browser, desk.scene.reader.browser
    state = desk.hub.app.state
    original = state.hub
    # the core organization throughout: the answer's `list_pending` asks `sync._PENDING` (ADR-1191 V51)
    state.hub = replace(original, config=replace(original.config, core_repos_org=str(org)))
    flip = iter(range(CALLS))

    def changing() -> httpx.Response:
        # every save changes the order, so each one writes the row and its audit row (the job writes the list)
        step = 1 + next(flip) % (REPOS - 1)
        return admin.put(setting, json={"repos": SETTING[step:] + SETTING[:step]})

    try:
        assert admin.put(setting, json={"repos": SETTING}).status_code == 200
        answer = reader.get(counts).json()["repos"]
        assert [row["repo"] for row in answer] == SETTING
        assert {row["open"] for row in answer} == {PULLS - PULLS // 10}
        durations: dict[str, list[float]] = {
            "open-counts": measure(lambda: reader.get(counts)),
            "setting": measure(lambda: reader.get(setting)),
            "unchanged save": measure(lambda: admin.put(setting, json={"repos": SETTING})),
            "save of the core organization": measure(changing),
        }
        durations.update(statements(desk))
    finally:
        state.hub = original
    assert overview.MAX_REPOS == REPOS
    p95s = {name: round(statistics.quantiles(values, n=100)[94], 4) for name, values in durations.items()}
    maxima = {name: round(max(values) * 1000, 1) for name, values in durations.items()}
    print("p95 seconds:", p95s)
    print("per request, the maximum in ms:", maxima)
    job_summary(f"`routes/test_pull_overview_timing.py` (hub routes), per request the maximum in ms: {maxima}")
    assert all(value < P95_SECONDS * 1000 for value in maxima.values()), maxima
