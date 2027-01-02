"""U-HUB-pulls-read (timing, ADR-1137 section 7): 50 core repositories with 1,000 open pull requests each, their task
links (`timing_links`) and 500,000 changes, a reader who ignores 500 of them; the p95 of 200 calls of each read route
(the list with `task=none`, the ignore list and the feed with `ignored=0` and `ignored=1` included) stays below the
maximum in the hub's process, on a real PostgreSQL. Each pull request has a stored decision (`hub.core_pull_decision`),
which one pull request reads by its key while `pull_decision_read` and `e93_agent_db_authority` are on, as in the test
hub, and four A38 review comments; every seeded task has main and subagent sessions. Every single request of one pull
request stays below the maximum as well.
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
from agent_hub.http import limits, maximum
from agent_hub.mergepolicy import engine
from agent_hub.pulls import read
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.contexts.support import NOT_CONTRACT
from tests.platform.hub.credentials.support import Desk
from tests.platform.hub.pulls.decisions import settle
from tests.platform.hub.pulls.routes.support import count
from tests.platform.hub.pulls.timing_links import LINKS, NO_TASK_EVERY, job_summary
from tests.platform.hub.quiet import quiet

REPOS, PULLS, CALLS = 50, 1000, 200
CHANGES, IGNORED = 10, 10
"""Changes per pull request (500,000 rows in all) and the pull requests per repository the reader ignores (500 rows,
`ignores.IGNORE_MAX`)."""
LATE_MS = 100_000_000
"""The changes of the ignored pull requests come after every other one (the worst case of the feed of only them)."""
OLD_CHECKS = 10
"""Checks of an older head of each pull request (500,000 rows of `hub.core_check` beside the 20 of the current head per
repository): one pull request reads the 20 of its head among them by the index of its key."""
REVIEWS, MAINS, SUBAGENTS = 4, 4, 2
"""A38 review comments per pull request (two of each run, 200,000 rows in all, `hub.core_review`), main sessions per
seeded task (the newest still working while the task is open, 8,000 rows) and subagent sessions per main session
(16,000 rows, `hub.session`): the `living` probe of the responsible task reads real sessions."""
DISPLAYS, GENUINE = 40, 100
"""The check runs of the mirror on the head: those of the hub's App that only show a run, and the others."""
FIELDS = 700
"""The further fields of each display's delivery: about 33 KiB, twice what GitHub sends of a check run."""
P95_SECONDS = maximum.DEFAULT_SECONDS
SLOWEST_SECONDS = maximum.DEFAULT_SECONDS
"""Every single request of one pull request (owner's rule of ADR-1191: percentiles never excuse a request)."""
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
{LINKS}
"""
ROUTE_SEED = f"""
INSERT INTO hub.core_check (id, org_id, repo_id, head_sha, kind, workflow, name, status, conclusion, github_id, read_at)
SELECT {V7}, %(org)s, r.id, md5(r.id::text || '-' || n) || substr(md5(n::text), 1, 8), 'check_run', 'ci', 'check-' || k,
  'completed', 'success', 100 + k, %(now)s
FROM hub.core_repo r CROSS JOIN generate_series(1, {PULLS}) n CROSS JOIN generate_series(1, {OLD_CHECKS}) k
WHERE r.org_id = %(org)s;
INSERT INTO hub.core_review (id, org_id, repo_id, number, comment_id, run, head_sha, result, defects, author, at,
  read_at)
SELECT {V7}, %(org)s, p.repo_id, p.number, p.number * 100 + k, CASE WHEN k <= {REVIEWS} / 2 THEN 1 ELSE 2 END,
  p.head_sha, CASE WHEN k %% 2 = 1 THEN 'defects' ELSE 'no_defect' END, CASE WHEN k %% 2 = 1 THEN 2 ELSE 0 END,
  'reviewer-' || k, %(now)s - ({REVIEWS} - k) * interval '1 hour', %(now)s
FROM hub.core_pull p CROSS JOIN generate_series(1, {REVIEWS}) k WHERE p.org_id = %(org)s;
INSERT INTO hub.core_pull_decision (repo_id, number, org_id, head_sha, assessed_sha, verdict, blockers, rule_version,
  assessed_at, facts_built_at, source_changed_at)
SELECT p.repo_id, p.number, p.org_id, p.head_sha, p.head_sha, CASE WHEN p.merge_ready THEN 'merge' ELSE 'wait' END,
  CASE WHEN p.merge_ready THEN ARRAY[]::text[] ELSE ARRAY['ci_pending', 'review1_missing'] END, '{engine.VERSION}',
  %(now)s, %(now)s, p.changed_at
FROM hub.core_pull p WHERE p.org_id = %(org)s;
INSERT INTO hub.session (id, task_id, org_id, wg_id, owner_id, depth, state, created_at, ended_at)
SELECT {V7}, t.id, t.org_id, t.wg_id, t.owner_id, 0,
  CASE WHEN s = {MAINS} AND t.state <> 'closed' THEN 'working' ELSE 'stopped' END,
  %(now)s - ({MAINS} - s) * interval '1 day',
  CASE WHEN s = {MAINS} AND t.state <> 'closed' THEN NULL
    ELSE %(now)s - ({MAINS} - s) * interval '1 day' + interval '1 hour' END
FROM hub.task t CROSS JOIN generate_series(1, {MAINS}) s
WHERE t.org_id = %(org)s AND t.id::text LIKE '01a2742f-%%';
INSERT INTO hub.session (id, task_id, org_id, wg_id, owner_id, parent_session_id, depth, state, created_at, ended_at)
SELECT {V7}, m.task_id, m.org_id, m.wg_id, m.owner_id, m.id, 1, 'stopped', m.created_at + k * interval '1 minute',
  m.created_at + k * interval '2 minutes'
FROM hub.session m CROSS JOIN generate_series(1, {SUBAGENTS}) k
WHERE m.org_id = %(org)s AND m.depth = 0 AND m.task_id::text LIKE '01a2742f-%%'
"""
"""What only this test adds to `SEED` (which the timing tests of the merge decisions and the auto-fix reuse, at the
volume they were measured at): the older heads' checks, the stored decisions, the review comments and the sessions
that the statement of one pull request reads."""
MIRROR_SEED = f"""
INSERT INTO hub.gh_repo (id, owner, owner_id, owner_login, full_name, private, fork, archived, default_ref,
  fact_digest, seq, as_of, written_at, source)
SELECT r, 'dfxswiss', 70, 'dfxswiss', 'dfxswiss/repo-' || r, false, false, false, 'main', sha256(r::text::bytea), 1,
  %(now)s, %(now)s, 'delivery' FROM generate_series(1, {REPOS}) r;
INSERT INTO hub.gh_check_run (id, repository_id, head_sha, name, suite_id, app_id, app_slug, status, conclusion,
  owner, fact_digest, seq, as_of, written_at, source)
SELECT r * 100000 + n * 10 + k, r, md5(r || '-' || n) || substr(md5(n::text), 1, 8), 'check-' || k, n, 15368,
  'github-actions', 'completed', 'success', 'dfxswiss', sha256(n::text::bytea), 1, %(now)s, %(now)s, 'delivery'
FROM generate_series(1, {REPOS}) r CROSS JOIN generate_series(1, {PULLS}) n CROSS JOIN generate_series(1, 4) k;
INSERT INTO hub.gh_check_run (id, repository_id, head_sha, name, suite_id, app_id, app_slug, status, conclusion,
  owner, fact_digest, seq, as_of, written_at, source)
SELECT 90000000 + r * 1000 + k, r, repeat('b', 40), CASE WHEN k <= {DISPLAYS} THEN 'heavy run ' ELSE 'check-' END || k,
  k, CASE WHEN k <= {DISPLAYS} THEN 6080269 ELSE 15368 END,
  CASE WHEN k <= {DISPLAYS} THEN 'dfx-agent' ELSE 'github-actions' END, 'completed', 'success', 'dfxswiss',
  sha256(k::text::bytea), k, %(now)s, %(now)s, 'delivery'
FROM generate_series(1, {REPOS}) r CROSS JOIN generate_series(1, {DISPLAYS} + {GENUINE}) k;
INSERT INTO hub.github_delivery_raw (seq, delivery_id, hook_id, event, owner, headers, body, size, digest,
  received_at)
SELECT k, 'display-' || k, gen_random_uuid(), 'check_run', 'dfxswiss', '{{}}'::jsonb, b.body, octet_length(b.body),
  sha256(b.body), %(now)s
FROM generate_series(1, {DISPLAYS}) k CROSS JOIN LATERAL (SELECT convert_to(jsonb_build_object('check_run',
  jsonb_build_object('id', k, 'status', 'completed', 'completed_at',
    to_char(%(now)s::timestamptz AT TIME ZONE 'UTC', 'YYYY-MM-DD"T"HH24:MI:SS.US"Z"')),
  'repository', (SELECT jsonb_object_agg('url_' || n, md5(k || '-' || n)) FROM generate_series(1, {FIELDS}) n)
  )::text, 'UTF8') AS body) b;
INSERT INTO hub.gh_status (id, repository_id, sha, context, state, creator_login, owner, seq, as_of, written_at, source)
SELECT r * 1000 + k, r, repeat('b', 40), 'context-' || k, 'success', 'dev-one', 'dfxswiss', 1, %(now)s, %(now)s,
  'delivery' FROM generate_series(1, {REPOS}) r CROSS JOIN generate_series(1, 20) k;
UPDATE hub.gh_position SET seq = 1000, checks_since = 0, checks_through = 1000, checks_cleared = true
WHERE name = 'projector'
"""
"""The mirror of the same repositories, from which one pull request reads the entries of its head that only show
something (`agent_hub.ghmirror.displays`): 200,000 check runs of other commits, and on the head `DISPLAYS` displays
beside `GENUINE` checks and 20 statuses, and the deliveries that wrote these displays."""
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
    "hub.core_review",
    "hub.session",
    "hub.gh_repo",
    "hub.gh_check_run",
    "hub.gh_status",
    "hub.github_delivery_raw",
)
"""The tables `SEED` writes (with `timing_links`): `quiet` vacuums and analyzes them as the server's superuser, waits
for autovacuum and takes a checkpoint before the first timed call. ADR-1191 section 2 measures the hub's own work per
request; the seed's write-back and autovacuum are no work of the routes (single calls of 76 to 86 ms beside a median of
about 40 ms came from them, #1497). The bound, the calls and every measured route stay as they were."""
ROUTES: dict[str, tuple[str, dict[str, str]]] = {
    "summary": ("/summary", {}),
    "pulls": ("", {}),
    "pulls of one repository and class": ("", {"repo": "dfxswiss/repo-25", "class": "conflict"}),
    "pulls of a count of the overview": ("", {"repo": "dfxswiss/repo-25", "counted_as": "review"}),
    "ignored pulls": ("", {"ignored": "1"}),
    # 501, not a multiple of `NO_TASK_EVERY`: it has a responsible task, so its statement reads the task's sessions
    "pull": ("/dfxswiss/repo-25/501", {}),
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
def test_every_route_stays_below_the_maximum_at_the_95th_percentile(
    desk: Desk, owner: psycopg.Connection[Any], migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The test measures the reads, not the rate limit: its 1,006 calls of one browser session within the fixed test
    # clock are more than the 600 a session may make per minute (`agent_hub.http.limits`), so that limit is raised.
    monkeypatch.setitem(limits.PER_MINUTE, "session", ((len(ROUTES) + 1) * CALLS) * 2)
    now = desk.hub.clock()
    for statement in (SEED + ";" + ROUTE_SEED + ";" + MIRROR_SEED).split(";"):
        if statement.strip():
            params = {"org": desk.scene.org, "user": desk.scene.reader.id, "now": now} if "%(" in statement else None
            owner.execute(statement, params)
    settle(owner, now)  # what holds each, as the job `evaluation.hold` stores it
    count(owner, now)
    quiet(migrated_db, *SEEDED)  # the seed's checkpoint and autovacuum before the first timed call
    routes = {**ROUTES, LATE: ("/changes", {"since": format_time(now + timedelta(milliseconds=LATE_MS))})}
    summary = call(desk, *ROUTES["summary"], contract=True)
    assert len(summary["repos"]) == REPOS
    counted = sum(1 for n in range(1, PULLS + 1) if n % 7 != 6) - sum(1 for n in range(1, IGNORED + 1) if n % 7 != 6)
    assert (summary["totals"]["open"], summary["ignored"]) == (REPOS * counted, REPOS * IGNORED)
    assert len(call(desk, *ROUTES["pulls"], contract=True)["pulls"]) == read.PULLS_MAX
    assert {item["class"] for item in call(desk, *ROUTES["pulls of one repository and class"])["pulls"]} == {"conflict"}
    assert len(call(desk, *ROUTES["ignored pulls"], contract=True)["pulls"]) == REPOS * IGNORED
    assert len(call(desk, *ROUTES["pulls of a count of the overview"], contract=True)["pulls"]) > IGNORED
    one = call(desk, *ROUTES["pull"], contract=True)
    assert (len(one["checks"]), len(one["reviews"])) == (20, REVIEWS)
    assert len(one["displays"]["entries"]) == DISPLAYS
    assert one["task"] is not None  # its `living` read the newest main session of the task
    # the test hub has `pull_decision_read` and `e93_agent_db_authority` on: the one statement also reads the stored
    # decision by its key (501 is of the class `merge_ready`)
    assert (one["decision"]["verdict"], one["decision"]["on_head"]) == ("merge", True)
    assert (one["merge_ready"], one["merge_hold"]) == (True, None)
    assert summary["totals"]["merge_ready"] > 0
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
    one_pull = sorted(durations["pull"])
    print(
        "pull, median / p95 / slowest in ms:",
        round(statistics.median(one_pull) * 1000, 1),
        round(measured["pull"] * 1000, 1),
        round(one_pull[-1] * 1000, 1),
    )
    assert all(value < P95_SECONDS for value in measured.values()), measured
    assert one_pull[-1] < SLOWEST_SECONDS, maxima["pull"]
