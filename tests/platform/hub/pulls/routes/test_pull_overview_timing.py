"""U-HUB-pull-overview (timing, ADR-1516, rule E-87): 50 repositories with 1,000 open pull requests each and the
organization's setting at its 50 entries; 200 calls of each route of the open pull request overview - the counts, a page
of one repository's open pull requests, the setting, an unchanged save and a save that changes the list of the core
organization (which writes the reader's list in its transaction) - through the hub app as a member's or an admin's
signed request, on a real PostgreSQL. Each request is measured whole (signature, rights, audit, statement, encoding);
every request stays below 100 ms in the hub's process (ADR-1191), and the p95 and the maximum per request are printed
as the figures of ADR-1191 section 6."""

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
LIMIT_SECONDS = 0.100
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
ANALYZE hub.core_repo, hub.core_pull;
"""
HISTORY = 3000
"""The person's closed tasks beside the working one: a person's tasks of years, every one a task of the filter."""
CLAIMED = 10
"""The repositories whose every open pull request has a task link (`claimed`): 9,000 pull requests the filter by
responsible person looks at, half of them each person's."""
CLAIMS = f"""
INSERT INTO hub.task (id, org_id, wg_id, owner_id, state, created_at, state_at, last_activity_at)
VALUES (%(mine)s, %(org)s, %(wg)s, %(reader)s, 'working', %(now)s, %(now)s, %(now)s),
  (%(theirs)s, %(org)s, %(wg)s, %(writer)s, 'working', %(now)s, %(now)s, %(now)s);
INSERT INTO hub.task (id, org_id, wg_id, owner_id, state, created_at, state_at, last_activity_at, closed_at)
SELECT {V7}, %(org)s, %(wg)s, %(reader)s, 'closed', %(now)s, %(now)s, %(now)s, %(now)s
FROM generate_series(1, {HISTORY});
INSERT INTO hub.core_pull_task (id, org_id, repo_id, number, task_id, operation_id, role, source, at)
SELECT {V7}, %(org)s, p.repo_id, p.number, CASE WHEN p.number %% 2 = 0 THEN %(mine)s ELSE %(theirs)s END::uuid,
  {V7}, 'created', 'operation', %(now)s
FROM hub.core_pull p JOIN hub.core_repo r ON r.id = p.repo_id
WHERE r.org_id = %(org)s AND p.state = 'open' AND r.full_name IN (SELECT 'example-org/repo-' || n FROM
  generate_series(1, {CLAIMED}) n);
ANALYZE hub.task, hub.core_pull_task, hub.core_pull;
"""
SEEDED = ("hub.core_repo", "hub.core_pull", "hub.task", "hub.core_pull_task")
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
def test_every_request_of_the_overview_stays_below_100_ms(
    desk: Desk, owner: psycopg.Connection[Any], migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setitem(limits.PER_MINUTE, "session", CALLS * 10)
    now = desk.hub.clock()
    tasks = {
        "mine": "abcdef01-0000-7000-8000-000000000001",
        "theirs": "abcdef02-0000-7000-8000-000000000002",
        "wg": desk.scene.wg,
        "reader": str(desk.scene.reader.id),
        "writer": str(desk.scene.writer.id),
    }
    for statement in (SEED + CLAIMS).split(";"):
        if statement.strip():
            owner.execute(statement, {"org": desk.scene.org, "now": now, **tasks})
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
    mine = {"person": tasks["reader"]}
    by_person = {row["repo"]: row["open"] for row in reader.get(counts, params=mine).json()["repos"]}
    half = PULLS // 2 - PULLS // 10  # the even numbers (the reader's task) that are open (no tenth is)
    assert [by_person[f"example-org/repo-{r}"] for r in range(1, REPOS + 1)] == [half] * CLAIMED + [0] * (
        REPOS - CLAIMED
    )
    durations: dict[str, list[float]] = {
        "open-counts": measure(lambda: reader.get(counts)),
        # the filter by responsible person over 9,000 claimed open pull requests (ADR-1516 section 6)
        "open-counts by person": measure(lambda: reader.get(counts, params=mine)),
        "open-list by person": measure(lambda: reader.get(listed, params={"repo": "example-org/repo-1", **mine})),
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
    # ADR-1191: every request, not only the 95th percentile, stays below 100 ms
    slow = {name: sum(1 for value in values if value >= LIMIT_SECONDS) for name, values in durations.items()}
    assert all(count == 0 for count in slow.values()), (slow, maxima)
