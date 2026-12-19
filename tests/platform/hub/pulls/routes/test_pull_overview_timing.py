"""U-HUB-pull-overview (timing, ADR-1516, rule E-87): 50 repositories with 1,000 open pull requests each and the
organization's setting at its 50 entries; 200 calls of each route of the open pull request overview - the counts, a page
of one repository's open pull requests, the setting, an unchanged save and a save that changes the list of the core
organization (which writes the reader's list in its transaction) - through the hub app as a member's or an admin's
signed request, on a real PostgreSQL. Each request is measured whole (signature, rights, audit, statement, encoding);
the p95 stays below 100 ms in the hub's process, and the maximum per request is printed as the figure of ADR-1191
section 6."""

from __future__ import annotations

import statistics
import time
from collections.abc import Callable
from dataclasses import replace
from typing import Any

import httpx
import psycopg
import pytest

from agent_hub.http import limits
from agent_hub.pulls import overview
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.credentials.support import Desk
from tests.platform.hub.pulls.timing_links import job_summary
from tests.platform.hub.quiet import quiet

REPOS, PULLS, CALLS = 50, 1000, 200
P95_SECONDS = 0.100
V7 = "overlay(gen_random_uuid()::text placing '7' from 15 for 1)::uuid"
SEED = f"""
INSERT INTO hub.core_repo (id, org_id, full_name, listed_at, read_at, reader, reconcile_seconds)
SELECT {V7}, %(org)s, 'example-org/repo-' || r, %(now)s, %(now)s, 'ok', 60 FROM generate_series(1, {REPOS}) r;
INSERT INTO hub.core_pull (id, org_id, repo_id, number, title, author, draft, labels, state, base, head, head_sha,
  created_at, updated_at, ci, class, counted, merge_ready, release, read_at, written_by)
SELECT {V7}, %(org)s, r.id, n, 'Pull ' || n, 'author-' || (n %% 20), n %% 5 = 0, ARRAY['label'],
  CASE WHEN n %% 10 = 0 THEN 'merged' ELSE 'open' END, 'develop', 'feature-' || n, repeat('b', 40), %(now)s, %(now)s,
  'success', 'waiting', true, false, false, %(now)s, 'reconcile'
FROM hub.core_repo r CROSS JOIN generate_series(1, {PULLS}) n WHERE r.org_id = %(org)s;
ANALYZE hub.core_repo, hub.core_pull;
"""
SEEDED = ("hub.core_repo", "hub.core_pull")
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


@pytest.mark.timing
def test_every_route_of_the_overview_stays_below_100_ms_at_the_95th_percentile(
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
    assert admin.put(setting, json={"repos": SETTING}).status_code == 200
    answer = reader.get(counts).json()["repos"]
    assert [row["repo"] for row in answer] == SETTING
    assert {row["open"] for row in answer} == {PULLS - PULLS // 10}
    state = desk.hub.app.state
    original = state.hub
    flip = iter(range(CALLS))

    def changing() -> httpx.Response:
        # every save changes the order, so each one writes the row, the audit and the reader's list
        step = 1 + next(flip) % (REPOS - 1)
        return admin.put(setting, json={"repos": SETTING[step:] + SETTING[:step]})

    listed = f"/v1/orgs/{org}/pulls/open-list"
    first = reader.get(listed, params={"repo": "example-org/repo-1"}).json()
    assert (first["open"], len(first["pulls"]), first["more"]) == (PULLS - PULLS // 10, overview.OPEN_LIST_MAX, True)
    durations: dict[str, list[float]] = {
        "open-counts": measure(lambda: reader.get(counts)),
        # the first page of a repository and a page deep in it (the owner's decision of 2026-12-19)
        "open-list": measure(lambda: reader.get(listed, params={"repo": "example-org/repo-1"})),
        "open-list deep": measure(lambda: reader.get(listed, params={"repo": "example-org/repo-50", "after": "101"})),
        "setting": measure(lambda: reader.get(setting)),
        "unchanged save": measure(lambda: admin.put(setting, json={"repos": SETTING})),
    }
    state.hub = replace(original, config=replace(original.config, core_repos_org=str(org)))
    try:
        durations["save of the core organization"] = measure(changing)
    finally:
        state.hub = original
    assert overview.MAX_REPOS == REPOS
    p95s = {name: round(statistics.quantiles(values, n=100)[94], 4) for name, values in durations.items()}
    maxima = {name: round(max(values) * 1000, 1) for name, values in durations.items()}
    print("p95 seconds:", p95s)
    print("per request, the maximum in ms:", maxima)
    job_summary(f"`routes/test_pull_overview_timing.py` (hub routes), per request the maximum in ms: {maxima}")
    assert all(value < P95_SECONDS for value in p95s.values()), p95s
