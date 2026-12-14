"""U-HUB-pulls-read (timing, ADR-1137 section 7): 50 core repositories with 1,000 open pull requests each; the p95 of
200 calls of each read of the routes (`agent_hub.pulls.read`, the one statement each route runs) stays below 100 ms
in the hub's process, on a real PostgreSQL."""

from __future__ import annotations

import statistics
import time
from collections.abc import Callable
from typing import Any
from uuid import UUID

import psycopg
import pytest

from agent_hub.pulls import read
from tests.platform.hub.conftest import FIXED_NOW

REPOS, PULLS, CALLS = 50, 1000, 200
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
ANALYZE hub.core_repo, hub.core_branch, hub.core_pull, hub.core_check, hub.core_pull_change, hub.core_pull_task;
"""


def p95(connection: psycopg.Connection[Any], read_once: Callable[[psycopg.Connection[Any]], object]) -> float:
    durations = []
    for _ in range(CALLS):
        started = time.perf_counter()
        with connection.transaction():
            read_once(connection)
        durations.append(time.perf_counter() - started)
    return statistics.quantiles(durations, n=100)[94]


@pytest.mark.timing
def test_every_read_stays_below_100_ms_at_the_95th_percentile(owner: psycopg.Connection[Any]) -> None:
    for statement in SEED.split(";"):
        if statement.strip():
            owner.execute(statement, {"org": ORG, "now": FIXED_NOW} if "%(" in statement else None)
    owner.execute("SET search_path = pg_catalog, hub, pg_temp")
    # the reader ignores one pull request of every repository (ADR-1035 amendment 1): each read filters by it
    owner.execute(
        f"INSERT INTO hub.core_pull_ignore (id, org_id, user_id, core_pull_id, created_at)"
        f" SELECT {V7}, %(org)s, %(user)s, p.id, %(now)s FROM hub.core_pull p"
        " WHERE p.org_id = %(org)s AND p.number = 1",
        {"org": ORG, "user": USER, "now": FIXED_NOW},
    )
    owner.execute("ANALYZE hub.core_pull_ignore")
    reads: dict[str, Callable[[psycopg.Connection[Any]], object]] = {
        "summary": lambda c: read.summary(c, ORG, USER),
        "pulls": lambda c: read.pulls(c, ORG, USER, read.Filter()),
        "pulls of one repository and class": lambda c: read.pulls(
            c, ORG, USER, read.Filter(repo="dfxswiss/repo-25", pull_class="conflict")
        ),
        "ignored pulls": lambda c: read.pulls(c, ORG, USER, read.Filter(ignored=True)),
        "pull": lambda c: read.pull(c, ORG, USER, "dfxswiss/repo-25", 500),
        "changes": lambda c: read.changes(c, ORG, USER),
    }
    summary = read.summary(owner, ORG, USER)
    assert len(summary["repos"]) == REPOS
    assert summary["totals"]["open"] == REPOS * (sum(1 for n in range(1, PULLS + 1) if n % 7 != 6) - 1)
    assert summary["ignored"] == REPOS
    assert len(read.pulls(owner, ORG, USER, read.Filter())["pulls"]) == read.PULLS_MAX
    assert len(read.pulls(owner, ORG, USER, read.Filter(ignored=True))["pulls"]) == REPOS
    assert len(read.pull(owner, ORG, USER, "dfxswiss/repo-25", 500)["checks"]) == 20
    measured = {name: p95(owner, read_once) for name, read_once in reads.items()}
    print("p95 seconds:", {name: round(value, 4) for name, value in measured.items()})
    assert all(value < P95_SECONDS for value in measured.values()), measured
