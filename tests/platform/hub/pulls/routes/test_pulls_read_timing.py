"""U-HUB-pulls-read (timing, ADR-1137 section 7): 50 core repositories with 1,000 open pull requests each and their
task links (`timing_links`); the p95 of 200 calls of each of the four read routes, the list with `task=none` included,
stays below 100 ms in the hub's process, on a real PostgreSQL. Each call is
a member's signed request through the hub app, as the route tests make it: the signature and rights check, the worker
thread, the read audit, the statement and the JSON encoding of the answer are all inside the measured time (the
client's contract validation of the answer is not, it is no part of the hub)."""

from __future__ import annotations

import statistics
import time
from typing import Any

import psycopg
import pytest

from agent_hub.http import limits
from agent_hub.pulls import read
from tests.platform.hub.contexts.support import NOT_CONTRACT
from tests.platform.hub.credentials.support import Desk
from tests.platform.hub.pulls.timing_links import LINKS, NO_TASK_EVERY

REPOS, PULLS, CALLS = 50, 1000, 200
P95_SECONDS = 0.100
V7 = "overlay(gen_random_uuid()::text placing '7' from 15 for 1)::uuid"
CLASSES = "ARRAY['waiting','draft','conflict','red','merge_ready','superseded','release']"
SEED = f"""
INSERT INTO hub.core_repo (id, org_id, full_name, listed_at, read_at, open_issues, reader, reconcile_seconds)
SELECT {V7}, %(org)s, 'dfxswiss/repo-' || r, %(now)s, %(now)s, r, 'ok', 60 FROM generate_series(1, {REPOS}) r;
INSERT INTO hub.core_branch (id, org_id, repo_id, name, listed_at, head_sha, ci)
SELECT {V7}, %(org)s, r.id, b, %(now)s, repeat('a', 40), 'success'
FROM hub.core_repo r CROSS JOIN unnest(ARRAY['develop', 'staging', 'main']) b WHERE r.org_id = %(org)s;
INSERT INTO hub.core_pull (id, org_id, repo_id, number, title, author, draft, labels, state, base, head, head_sha,
  created_at, updated_at, mergeable, mergeable_head_sha, ci, class, counted, merge_ready, release, read_at, written_by)
SELECT {V7}, %(org)s, r.id, n, 'Pull ' || n, 'author-' || (n %% 20), c.class = 'draft', ARRAY['label'],
  'open', CASE WHEN c.class = 'release' THEN 'staging' ELSE 'develop' END,
  CASE WHEN c.class = 'release' THEN 'develop' ELSE 'feature-' || n END, repeat('b', 40), %(now)s, %(now)s,
  CASE WHEN c.class = 'conflict' THEN 'conflict' ELSE 'clean' END, repeat('b', 40),
  CASE WHEN c.class = 'red' THEN 'failure' ELSE 'success' END, c.class, c.class <> 'release',
  c.class = 'merge_ready', c.class = 'release', %(now)s, 'reconcile'
FROM hub.core_repo r CROSS JOIN generate_series(1, {PULLS}) n
CROSS JOIN LATERAL (SELECT ({CLASSES})[1 + n %% 7] AS class) c WHERE r.org_id = %(org)s;
INSERT INTO hub.core_check (id, org_id, repo_id, head_sha, kind, workflow, name, status, conclusion, github_id, read_at)
SELECT {V7}, %(org)s, r.id, repeat('b', 40), 'check_run', 'ci', 'check-' || k, 'completed', 'success', k, %(now)s
FROM hub.core_repo r CROSS JOIN generate_series(1, 20) k WHERE r.org_id = %(org)s;
INSERT INTO hub.core_pull_change (id, org_id, repo_id, number, at, kind, to_value, cause)
SELECT {V7}, %(org)s, r.id, n, %(now)s + n * interval '1 millisecond', 'opened', 'open', 'reconcile'
FROM hub.core_repo r CROSS JOIN generate_series(1, 100) n WHERE r.org_id = %(org)s;
{LINKS}
ANALYZE hub.core_repo, hub.core_branch, hub.core_pull, hub.core_check, hub.core_pull_change, hub.core_pull_task;
"""
ROUTES: dict[str, tuple[str, dict[str, str]]] = {
    "summary": ("/summary", {}),
    "pulls": ("", {}),
    "pulls of one repository and class": ("", {"repo": "dfxswiss/repo-25", "class": "conflict"}),
    "pull": ("/dfxswiss/repo-25/500", {}),
    "pulls without a task": ("", {"task": "none"}),
    "changes": ("/changes", {}),
}


def call(desk: Desk, path: str, params: dict[str, str], contract: bool = False) -> dict[str, Any]:
    """One member's signed read of a route; the answer's contract is checked only when asked for."""
    extensions = {} if contract else NOT_CONTRACT
    url = f"/v1/orgs/{desk.scene.org}/pulls{path}"
    response = desk.scene.reader.browser.get(url, params=params, extensions=extensions)
    assert response.status_code == 200, response.text
    return dict(response.json())


def p95(desk: Desk, path: str, params: dict[str, str]) -> float:
    durations = []
    for _ in range(CALLS):
        started = time.perf_counter()
        call(desk, path, params)
        durations.append(time.perf_counter() - started)
    return statistics.quantiles(durations, n=100)[94]


@pytest.mark.timing
def test_every_route_stays_below_100_ms_at_the_95th_percentile(
    desk: Desk, owner: psycopg.Connection[Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    # The test measures the reads, not the rate limit: its 1,006 calls of one browser session within the fixed test
    # clock are more than the 600 a session may make per minute (`agent_hub.http.limits`), so that limit is raised.
    monkeypatch.setitem(limits.PER_MINUTE, "session", (len(ROUTES) * CALLS) * 2)
    for statement in SEED.split(";"):
        if statement.strip():
            params = {"org": desk.scene.org, "now": desk.hub.clock()} if "%(" in statement else None
            owner.execute(statement, params)
    summary = call(desk, *ROUTES["summary"], contract=True)
    assert len(summary["repos"]) == REPOS
    assert summary["totals"]["open"] == REPOS * sum(1 for n in range(1, PULLS + 1) if n % 7 != 6)
    assert len(call(desk, *ROUTES["pulls"], contract=True)["pulls"]) == read.PULLS_MAX
    assert {item["class"] for item in call(desk, *ROUTES["pulls of one repository and class"])["pulls"]} == {"conflict"}
    assert len(call(desk, *ROUTES["pull"], contract=True)["checks"]) == 20
    none = call(desk, *ROUTES["pulls without a task"], contract=True)
    assert not none["more"]
    assert {item["task"] is None for item in none["pulls"]} == {True}
    assert {(item["repo"], item["number"]) for item in none["pulls"]} == {
        (f"dfxswiss/repo-{r}", n)
        for r in range(1, REPOS + 1)
        for n in range(NO_TASK_EVERY, PULLS + 1, NO_TASK_EVERY)
        if n % 7 != 6
    }
    assert call(desk, *ROUTES["changes"], contract=True)["changes"]
    measured = {name: p95(desk, path, params) for name, (path, params) in ROUTES.items()}
    print("p95 seconds:", {name: round(value, 4) for name, value in measured.items()})
    assert all(value < P95_SECONDS for value in measured.values()), measured
