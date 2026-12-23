"""U-HUB-pulls-read (timing, ADR-1137 section 7): 50 core repositories with 1,000 open pull requests each, their task
links (`timing_links`) and 500,000 changes, a reader who ignores 500 of them; the p95 of 200 calls of each read route
(the list with `task=none`, the ignore list and the feed with `ignored=0` and `ignored=1` included) stays below 100 ms
in the hub's process, on a real PostgreSQL. Each pull request has a stored decision (`hub.core_pull_decision`), which
one pull request reads by its key while the switch `pull_decision_read` is on, as it is in the test hub.
Each call is a member's signed request through the hub app, as the route tests make it: the signature and rights
check, the worker thread, the read audit, the statement and the JSON encoding of the answer are all inside the
measured time (the client's contract validation of the answer is not, it is no part of the hub)."""

from __future__ import annotations

import statistics
import time
from datetime import timedelta
from typing import Any

import psycopg
import pytest

from agent_hub.crypto.encoding import format_time
from agent_hub.http import limits
from agent_hub.pulls import read
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.contexts.support import NOT_CONTRACT
from tests.platform.hub.credentials.support import Desk
from tests.platform.hub.pulls.timing_links import LINKS, NO_TASK_EVERY, job_summary
from tests.platform.hub.quiet import quiet

REPOS, PULLS, CALLS = 50, 1000, 200
CHANGES, IGNORED = 10, 10
"""Changes per pull request (500,000 rows in all) and the pull requests per repository the reader ignores (500 rows,
`ignores.IGNORE_MAX`)."""
LATE_MS = 100_000_000
"""The changes of the ignored pull requests come after every other one (the worst case of the feed of only them)."""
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
SELECT {V7}, %(org)s, r.id, n,
  %(now)s + ((CASE WHEN n <= {IGNORED} THEN {LATE_MS} ELSE 0 END) + k * {PULLS} + n) * interval '1 millisecond',
  'ci', 'success', 'reconcile'
FROM hub.core_repo r CROSS JOIN generate_series(1, {PULLS}) n CROSS JOIN generate_series(1, {CHANGES}) k
WHERE r.org_id = %(org)s;
INSERT INTO hub.core_pull_ignore (id, org_id, user_id, core_pull_id, created_at)
SELECT {V7}, %(org)s, %(user)s, p.id, %(now)s FROM hub.core_pull p WHERE p.org_id = %(org)s AND p.number <= {IGNORED};
INSERT INTO hub.core_pull_decision (repo_id, number, org_id, head_sha, assessed_sha, verdict, blockers, rule_version,
  assessed_at, facts_built_at, source_changed_at)
SELECT p.repo_id, p.number, p.org_id, p.head_sha, p.head_sha, CASE WHEN p.merge_ready THEN 'merge' ELSE 'wait' END,
  CASE WHEN p.merge_ready THEN ARRAY[]::text[] ELSE ARRAY['ci_pending', 'review1_missing'] END, 'mergepolicy/1',
  %(now)s, %(now)s, %(now)s
FROM hub.core_pull p WHERE p.org_id = %(org)s;
{LINKS}
"""
SEEDED = (
    "hub.core_repo",
    "hub.core_branch",
    "hub.core_pull",
    "hub.core_check",
    "hub.core_pull_change",
    "hub.task",
    "hub.core_pull_task",
    "hub.core_pull_ignore",
    "hub.core_pull_decision",
)
"""The tables `SEED` writes (with `timing_links`): `quiet` vacuums and analyzes them as the server's superuser, waits
for autovacuum and takes a checkpoint before the first timed call. ADR-1191 section 2 measures the hub's own work per
request; the seed's write-back and autovacuum are no work of the routes (single calls of 76 to 86 ms beside a median of
about 40 ms came from them, #1497). The bound, the calls and every measured route stay as they were."""
ROUTES: dict[str, tuple[str, dict[str, str]]] = {
    "summary": ("/summary", {}),
    "pulls": ("", {}),
    "pulls of one repository and class": ("", {"repo": "dfxswiss/repo-25", "class": "conflict"}),
    "ignored pulls": ("", {"ignored": "1"}),
    "pull": ("/dfxswiss/repo-25/500", {}),
    "pulls without a task": ("", {"task": "none"}),
    "changes": ("/changes", {}),
    "changes ignored=1": ("/changes", {"ignored": "1"}),
    "ignores": ("/ignores", {}),
}
LATE = "changes ignored=0 where only ignored ones follow"
"""The feed without the ignored pull requests, read from where only their 5,000 changes follow (its worst case)."""


def call(desk: Desk, path: str, params: dict[str, str], contract: bool = False) -> dict[str, Any]:
    """One member's signed read of a route; the answer's contract is checked only when asked for."""
    extensions = {} if contract else NOT_CONTRACT
    url = f"/v1/orgs/{desk.scene.org}/pulls{path}"
    response = desk.scene.reader.browser.get(url, params=params, extensions=extensions)
    assert response.status_code == 200, response.text
    return dict(response.json())


def p95(desk: Desk, path: str, params: dict[str, str], kept: list[float] | None = None) -> float:
    """The 95th percentile in seconds of `CALLS` requests; with `kept` the time of each request added to it."""
    durations = []
    for _ in range(CALLS):
        started = time.perf_counter()
        call(desk, path, params)
        durations.append(time.perf_counter() - started)
    if kept is not None:
        kept.extend(durations)
    return statistics.quantiles(durations, n=100)[94]


@pytest.mark.timing
def test_every_route_stays_below_100_ms_at_the_95th_percentile(
    desk: Desk, owner: psycopg.Connection[Any], migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The test measures the reads, not the rate limit: its 1,006 calls of one browser session within the fixed test
    # clock are more than the 600 a session may make per minute (`agent_hub.http.limits`), so that limit is raised.
    monkeypatch.setitem(limits.PER_MINUTE, "session", ((len(ROUTES) + 1) * CALLS) * 2)
    now = desk.hub.clock()
    for statement in SEED.split(";"):
        if statement.strip():
            params = {"org": desk.scene.org, "user": desk.scene.reader.id, "now": now} if "%(" in statement else None
            owner.execute(statement, params)
    quiet(migrated_db, *SEEDED)  # the seed's checkpoint and autovacuum before the first timed call
    routes = {**ROUTES, LATE: ("/changes", {"since": format_time(now + timedelta(milliseconds=LATE_MS))})}
    summary = call(desk, *ROUTES["summary"], contract=True)
    assert len(summary["repos"]) == REPOS
    counted = sum(1 for n in range(1, PULLS + 1) if n % 7 != 6) - sum(1 for n in range(1, IGNORED + 1) if n % 7 != 6)
    assert (summary["totals"]["open"], summary["ignored"]) == (REPOS * counted, REPOS * IGNORED)
    assert len(call(desk, *ROUTES["pulls"], contract=True)["pulls"]) == read.PULLS_MAX
    assert {item["class"] for item in call(desk, *ROUTES["pulls of one repository and class"])["pulls"]} == {"conflict"}
    assert len(call(desk, *ROUTES["ignored pulls"], contract=True)["pulls"]) == REPOS * IGNORED
    one = call(desk, *ROUTES["pull"], contract=True)
    assert len(one["checks"]) == 20
    # the test hub has `pull_decision_read` on: the one statement also reads the stored decision by its key
    assert (one["decision"]["verdict"], one["decision"]["current"]) == ("wait", True)
    none = call(desk, *ROUTES["pulls without a task"], contract=True)
    assert not none["more"]
    assert {item["task"] is None for item in none["pulls"]} == {True}
    assert {(item["repo"], item["number"]) for item in none["pulls"]} == {
        (f"dfxswiss/repo-{r}", n)
        for r in range(1, REPOS + 1)
        for n in range(NO_TASK_EVERY, PULLS + 1, NO_TASK_EVERY)
        if n % 7 != 6
    }
    assert len(call(desk, *ROUTES["changes"], contract=True)["changes"]) == read.CHANGES_MAX
    ignored = call(desk, *ROUTES["changes ignored=1"], contract=True)
    assert (len(ignored["changes"]), ignored["more"]) == (read.CHANGES_MAX, True)
    assert call(desk, *routes[LATE], contract=True)["changes"] == []
    assert len(call(desk, *ROUTES["ignores"], contract=True)["ignores"]) == REPOS * IGNORED
    durations: dict[str, list[float]] = {name: [] for name in routes}
    measured = {name: p95(desk, path, params, durations[name]) for name, (path, params) in routes.items()}
    print("p95 seconds:", {name: round(value, 4) for name, value in measured.items()})
    # the measure of ADR-1191 section 2 is each request: its maximum per route, also in the job summary of the run
    maxima = {name: round(max(values) * 1000, 1) for name, values in durations.items()}
    print("per request, the maximum in ms:", maxima)
    job_summary(f"`routes/test_pulls_read_timing.py` (hub routes), per request the maximum in ms: {maxima}")
    assert all(value < P95_SECONDS for value in measured.values()), measured
