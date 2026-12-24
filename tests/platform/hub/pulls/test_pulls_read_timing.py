"""U-HUB-pulls-read (timing, ADR-1137 section 7): 50 core repositories with 1,000 open pull requests each, their task
links (`timing_links`) and 500,000 changes, a reader who ignores 500 of them; the p95 of 200 calls of each read of the
routes (`agent_hub.pulls.read`, the one statement each route runs), `task=none` included, stays below 100 ms in the
hub's process, on a real PostgreSQL."""

from __future__ import annotations

import statistics
import time
from collections.abc import Callable
from datetime import timedelta
from typing import Any
from uuid import UUID

import psycopg
import pytest

from agent_hub.pulls import read, tasks
from tests.platform.hub.conftest import FIXED_NOW, HubDatabase
from tests.platform.hub.pulls.timing_links import LINKS, NO_TASK_EVERY, job_summary
from tests.platform.hub.quiet import quiet

REPOS, PULLS, CALLS = 50, 1000, 200
CHANGES, IGNORED = 10, 10
"""Changes per pull request (500,000 rows in all) and the pull requests per repository the reader ignores (500 rows,
`ignores.IGNORE_MAX`)."""
LATE_MS = 100_000_000
"""The changes of the ignored pull requests come after every other one: the feed of only them (`ignored=1`) that
walked the organization's changes in time order read all 495,000 others first."""
P95_SECONDS = 0.100
ORG = UUID("01a2742e-0000-7000-8000-0000000000aa")
USER = UUID("01a2742e-0000-7000-8000-0000000000bb")
V7 = "overlay(gen_random_uuid()::text placing '7' from 15 for 1)::uuid"
CLASSES = "ARRAY['waiting','draft','conflict','red','merge_ready','superseded','release']"
SEED = f"""
INSERT INTO hub.core_repo (id, org_id, full_name, listed_at, read_at, open_issues, reader, reconcile_seconds)
SELECT {V7}, %(org)s, 'dfxswiss/repo-' || r, %(now)s, %(now)s, r, 'ok', 60 FROM generate_series(1, {REPOS}) r;
INSERT INTO hub.core_branch (id, org_id, repo_id, name, listed_at, head_sha, ci)
SELECT {V7}, %(org)s, r.id, b, %(now)s, repeat('a', 40), 'success'
FROM hub.core_repo r CROSS JOIN unnest(ARRAY['develop', 'staging', 'main']) b WHERE r.org_id = %(org)s;
INSERT INTO hub.core_pull (id, org_id, repo_id, number, title, author, draft, labels, state, base, head, head_sha,
  created_at, updated_at, mergeable, mergeable_head_sha, ci, class, counted, merge_ready, release, read_at, written_by,
  review1_count, review1_result, review1_head_sha, review1_on_head)
SELECT {V7}, %(org)s, r.id, n, 'Pull ' || n, 'author-' || (n %% 20), c.class = 'draft', ARRAY['label'],
  'open', CASE WHEN c.class = 'release' THEN 'staging' ELSE 'develop' END,
  CASE WHEN c.class = 'release' THEN 'develop' ELSE 'feature-' || n END, repeat('b', 40), %(now)s, %(now)s,
  CASE WHEN c.class = 'conflict' THEN 'conflict' ELSE 'clean' END, repeat('b', 40),
  CASE WHEN c.class = 'red' THEN 'failure' ELSE 'success' END, c.class, c.class <> 'release',
  c.class = 'merge_ready', c.class = 'release', %(now)s, 'reconcile', 1, 'no_defect', repeat('b', 40), true
FROM hub.core_repo r CROSS JOIN generate_series(1, {PULLS}) n
CROSS JOIN LATERAL (SELECT ({CLASSES})[1 + n %% 7] AS class) c WHERE r.org_id = %(org)s;
INSERT INTO hub.core_review (id, org_id, repo_id, number, comment_id, run, head_sha, result, defects, author, at,
  read_at)
SELECT {V7}, %(org)s, p.repo_id, p.number, p.number, 1, p.head_sha, 'no_defect', 0, 'reviewer', %(now)s, %(now)s
FROM hub.core_pull p WHERE p.org_id = %(org)s;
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
ANALYZE hub.core_repo, hub.core_branch, hub.core_pull, hub.core_check, hub.core_pull_change, hub.core_pull_task,
  hub.core_pull_ignore, hub.core_review;
"""
SEEDED = (
    "hub.core_repo",
    "hub.core_branch",
    "hub.core_pull",
    "hub.core_review",
    "hub.core_check",
    "hub.core_pull_change",
    "hub.core_pull_task",
    "hub.core_pull_ignore",
    "hub.task",
)
"""The tables `SEED` fills (with the tasks of `LINKS`), quieted before the first timed read
(`tests/platform/hub/quiet.py`, CONTRIBUTING)."""


def p95(
    connection: psycopg.Connection[Any],
    read_once: Callable[[psycopg.Connection[Any]], object],
    kept: list[float] | None = None,
) -> float:
    """The 95th percentile in seconds of `CALLS` reads; with `kept` the time of each read added to it."""
    durations = []
    for _ in range(CALLS):
        started = time.perf_counter()
        with connection.transaction():
            read_once(connection)
        durations.append(time.perf_counter() - started)
    if kept is not None:
        kept.extend(durations)
    return statistics.quantiles(durations, n=100)[94]


@pytest.mark.timing
def test_every_read_stays_below_100_ms_at_the_95th_percentile(
    owner: psycopg.Connection[Any], migrated_db: HubDatabase
) -> None:
    for statement in SEED.split(";"):
        if statement.strip():
            owner.execute(statement, {"org": ORG, "user": USER, "now": FIXED_NOW} if "%(" in statement else None)
    quiet(migrated_db, *SEEDED)  # the seed's checkpoints and autovacuum before the first timed call
    owner.execute("SET search_path = pg_catalog, hub, pg_temp")
    # the reader ignores ten pull requests of every repository (ADR-1035 amendment 1): each read filters by them; the
    # feed without them read from where only their changes follow walks those 5,000 and finds none
    late = FIXED_NOW + timedelta(milliseconds=LATE_MS)
    # every pull request holds a clean Review 1 of its head by a comment only: with `records_decide` on, each row tests
    # both sources (`review_source.hidden`, the counted one finds nothing), the most a page reads for its reviews
    reads: dict[str, Callable[[psycopg.Connection[Any]], object]] = {
        "summary": lambda c: read.summary(c, ORG, USER, records=True),
        "pulls": lambda c: read.pulls(c, ORG, USER, read.Filter(), records=True),
        "pulls of one repository and class": lambda c: read.pulls(
            c, ORG, USER, read.Filter(repo="dfxswiss/repo-25", pull_class="conflict"), records=True
        ),
        "ignored pulls": lambda c: read.pulls(c, ORG, USER, read.Filter(ignored=True), records=True),
        "pull": lambda c: read.pull(c, ORG, USER, "dfxswiss/repo-25", 500, records=True),
        "pulls without a task": lambda c: read.pulls(c, ORG, USER, read.Filter(no_task=True), records=True),
        "changes": lambda c: read.changes(c, ORG, USER),
        "changes ignored=1": lambda c: read.changes(c, ORG, USER, ignored=True),
        "changes ignored=0 where only ignored ones follow": lambda c: read.changes(c, ORG, USER, since=late),
    }
    summary = read.summary(owner, ORG, USER, records=True)
    assert len(summary["repos"]) == REPOS
    assert summary["totals"]["merge_ready"] == 0  # the comments authorize nothing while the records decide
    assert read.summary(owner, ORG, USER)["totals"]["merge_ready"] > 0
    counted = sum(1 for n in range(1, PULLS + 1) if n % 7 != 6) - sum(1 for n in range(1, IGNORED + 1) if n % 7 != 6)
    assert summary["totals"]["open"] == REPOS * counted
    assert summary["ignored"] == REPOS * IGNORED
    assert len(read.pulls(owner, ORG, USER, read.Filter())["pulls"]) == read.PULLS_MAX
    assert len(read.pulls(owner, ORG, USER, read.Filter(ignored=True))["pulls"]) == REPOS * IGNORED
    # `task=none` answers exactly the open non-release pull requests the rule names no task for (all on one page)
    every = owner.execute("SELECT repo_id, number FROM hub.core_pull WHERE org_id = %s", (ORG,)).fetchall()
    responsible = tasks.responsible(owner, ORG, [(row[0], row[1]) for row in every])
    numbers = {pull[1] for pull, found in responsible.items() if found is None}
    assert numbers == set(range(NO_TASK_EVERY, PULLS + 1, NO_TASK_EVERY))
    none = read.pulls(owner, ORG, USER, read.Filter(no_task=True))
    assert not none["more"]
    assert {(item["repo"], item["number"]) for item in none["pulls"]} == {
        (f"dfxswiss/repo-{r}", n) for r in range(1, REPOS + 1) for n in numbers if n % 7 != 6
    }
    first = read.changes(owner, ORG, USER, ignored=True)
    assert (len(first["changes"]), first["more"]) == (read.CHANGES_MAX, True)
    assert {item["number"] for item in first["changes"]} <= set(range(1, IGNORED + 1))
    assert read.changes(owner, ORG, USER, since=late)["changes"] == []
    assert len(read.changes(owner, ORG, USER)["changes"]) == read.CHANGES_MAX
    assert len(read.pull(owner, ORG, USER, "dfxswiss/repo-25", 500)["checks"]) == 20
    durations: dict[str, list[float]] = {name: [] for name in reads}
    measured = {name: p95(owner, read_once, durations[name]) for name, read_once in reads.items()}
    print("p95 seconds:", {name: round(value, 4) for name, value in measured.items()})
    # the measure of ADR-1191 section 2 is each read: its maximum per read, also in the job summary of the run
    maxima = {name: round(max(values) * 1000, 1) for name, values in durations.items()}
    print("per read, the maximum in ms:", maxima)
    job_summary(f"`test_pulls_read_timing.py` (read functions), per read the maximum in ms: {maxima}")
    assert all(value < P95_SECONDS for value in measured.values()), measured
