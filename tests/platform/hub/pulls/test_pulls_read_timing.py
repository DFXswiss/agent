"""U-HUB-pulls-read (timing, ADR-1137 section 7, ADR-1191 section 2): 50 core repositories with 1,000 open pull requests
each, their task links (`timing_links`) and 500,000 changes, a reader who ignores 500 of them; each of 200 calls of
each read of the routes (`agent_hub.pulls.read`, the one statement each route runs), `task=none` included, stays below
the maximum in the hub's process, on a real PostgreSQL.

Every pull request holds a defect-free Review 1 and Review 2 of its head in its review columns, and the rows of
`hub.core_review` that hold them are only of the source the switch `records_decide` does not count
(`agent_hub.pulls.review_source`): review comments for the switch on, review records for the switch off (`SOURCES`). So
no review of a page's row counts (`review_source.join_once` finds only rows of the other source); each read of a page
is also measured with the switch in its other state, where every review counts. Beside them the statements of the hub's
sweeps that #2437 changed
(`SWEEPS`: the coordinator, the guard of the open pull requests, the supervision, the reader's reconciliation and the
mirror's comparison), each with `records_decide` on, below the maximum in each of 200 calls. Each test measures one half
of the reads after its own seed."""

from __future__ import annotations

import statistics
import time
from collections.abc import Callable
from dataclasses import replace
from datetime import timedelta
from itertools import count
from typing import Any
from uuid import UUID

import psycopg
import pytest

from agent_hub.coordinator import carry
from agent_hub.coordinator import store as coordinator_store
from agent_hub.ghmirror import compare
from agent_hub.http import maximum
from agent_hub.openpulls import store as openpulls_store
from agent_hub.pulls import awaiting, derive, read, tasks
from agent_hub.pulls import store as pulls_store
from agent_hub.supervision import facts
from tests.platform.hub.conftest import FIXED_NOW, HubDatabase
from tests.platform.hub.pulls.decisions import JUDGE, judge, settle
from tests.platform.hub.pulls.routes.support import count as store_counts
from tests.platform.hub.pulls.timing_links import LINKS, NO_TASK_EVERY, job_summary
from tests.platform.hub.quiet import quiet

REPOS, PULLS, CALLS = 50, 1000, 200
CHANGES, IGNORED = 10, 10
"""Changes per pull request (500,000 rows in all) and the pull requests per repository the reader ignores (500 rows,
`ignores.IGNORE_MAX`)."""
LATE_MS = 100_000_000
"""The changes of the ignored pull requests come after every other one: the feed of only them (`ignored=1`) that
walked the organization's changes in time order read all 495,000 others first."""
BOUND_SECONDS = maximum.DEFAULT_SECONDS
LEFT = "dfxswiss/repo-26"
"""The repository on whose heads an earlier CI controller left the red status of a heavy check (ADR-4552): the
reconciliation judges every check of its red pull requests (`agent_hub.pulls.derive.superseding`), here a failed
run and the newer one 21 that supersedes it."""
ORG = UUID("01a2742e-0000-7000-8000-0000000000aa")
USER = UUID("01a2742e-0000-7000-8000-0000000000bb")
TASK = UUID("01a2742f-0002-7000-8000-000000000002")
"""Task 2 of `timing_links`, open, with links of every role to pull requests of every repository (the supervision's
sweep reads those that move the head)."""
V7 = "overlay(gen_random_uuid()::text placing '7' from 15 for 1)::uuid"
CLASSES = "ARRAY['waiting','draft','conflict','red','merge_ready','superseded','release']"
SEED = f"""
INSERT INTO hub.core_repo (id, org_id, full_name, listed_at, read_at, open_issues, reader, reconcile_seconds)
SELECT {V7}, %(org)s, 'dfxswiss/repo-' || r, %(now)s, %(now)s, r, 'ok', 60 FROM generate_series(1, {REPOS}) r;
INSERT INTO hub.core_branch (id, org_id, repo_id, name, listed_at, head_sha, ci)
SELECT {V7}, %(org)s, r.id, b, %(now)s, repeat('a', 40), 'success'
FROM hub.core_repo r CROSS JOIN unnest(ARRAY['develop', 'staging', 'main']) b WHERE r.org_id = %(org)s;
INSERT INTO hub.core_pull (id, org_id, repo_id, number, title, author, draft, labels, state, base, head, head_sha,
  created_at, updated_at, changed_at, mergeable, mergeable_head_sha, ci, class, counted, merge_ready, release, read_at,
  written_by, review1_count, review1_result, review1_head_sha, review1_on_head, review2_count, review2_result,
  review2_head_sha, review2_on_head)
SELECT {V7}, %(org)s, r.id, n, 'Pull ' || n, 'author-' || (n %% 20), c.class = 'draft', ARRAY['label'],
  'open', CASE WHEN c.class = 'release' THEN 'staging' ELSE 'develop' END,
  CASE WHEN c.class = 'release' THEN 'develop' ELSE 'feature-' || n END, repeat('b', 40), %(now)s, %(now)s, %(now)s,
  CASE WHEN c.class = 'conflict' THEN 'conflict' ELSE 'clean' END, repeat('b', 40),
  CASE WHEN c.class = 'red' THEN 'failure' ELSE 'success' END, c.class, c.class <> 'release',
  c.class = 'merge_ready', c.class = 'release', %(now)s, 'reconcile', 1, 'no_defect', repeat('b', 40), true, 1,
  'no_defect', repeat('b', 40), true
FROM hub.core_repo r CROSS JOIN generate_series(1, {PULLS}) n
CROSS JOIN LATERAL (SELECT ({CLASSES})[1 + n %% 7] AS class) c WHERE r.org_id = %(org)s;
INSERT INTO hub.core_pull_facts (repo_id, number, org_id, head_sha, base_ref, facts, checks_read, built_at,
  source_read_at)
SELECT p.repo_id, p.number, p.org_id, p.head_sha, 'develop',
  jsonb_build_object('migrations', 'success', 'migration_files', true, 'migrations_shown', 'passed')
    || CASE WHEN r.full_name = '{LEFT}' THEN '{{"heavy_checks": ["agent/coverage"]}}'::jsonb ELSE '{{}}'::jsonb END,
  true, %(now)s, %(now)s
FROM hub.core_pull p JOIN hub.core_repo r ON r.id = p.repo_id WHERE p.org_id = %(org)s;
INSERT INTO hub.core_check (id, org_id, repo_id, head_sha, kind, name, status, conclusion, github_id, read_at)
SELECT {V7}, %(org)s, r.id, repeat('b', 40), 'status', 'agent/coverage', 'completed', 'error', 900, %(now)s
FROM hub.core_repo r WHERE r.org_id = %(org)s AND r.full_name = '{LEFT}';
INSERT INTO hub.core_check (id, org_id, repo_id, head_sha, kind, workflow, name, status, conclusion, github_id, read_at)
SELECT {V7}, %(org)s, r.id, repeat('b', 40), 'check_run', 'ci', 'check-' || k, 'completed', 'success', k, %(now)s
FROM hub.core_repo r CROSS JOIN generate_series(1, 20) k WHERE r.org_id = %(org)s;
UPDATE hub.core_check c SET conclusion = 'failure' FROM hub.core_repo r
WHERE r.id = c.repo_id AND r.org_id = %(org)s AND r.full_name = '{LEFT}' AND c.name = 'check-1';
INSERT INTO hub.core_check (id, org_id, repo_id, head_sha, kind, name, status, conclusion, github_id, read_at)
SELECT {V7}, %(org)s, r.id, repeat('b', 40), 'check_run', 'check-1', 'completed', 'success', 21, %(now)s
FROM hub.core_repo r WHERE r.org_id = %(org)s AND r.full_name = '{LEFT}';
INSERT INTO hub.core_run_check (repo_id, run_id, org_id, head_sha, attempt, name, check_run_id, state, conclusion,
  posted_at)
SELECT r.id, k, %(org)s, repeat('b', 40), 1, 'run-' || k %% 5, k, 'completed', 'success', %(now)s
FROM hub.core_repo r CROSS JOIN generate_series(1, 10) k WHERE r.org_id = %(org)s;
INSERT INTO hub.core_head_light (repo_id, head_sha, org_id, number, workflows, state, description, target_url,
  posted_at, form, check_run_id)
SELECT r.id, repeat('b', 40), %(org)s, 1, '{{ci.yml}}', 'success', 'passed', 'https://github.com/x', %(now)s,
  'check_run', 99
FROM hub.core_repo r WHERE r.org_id = %(org)s;
INSERT INTO hub.core_pull_awaited (repo_id, number, org_id, head_sha, runs, unordered, at)
SELECT p.repo_id, p.number, p.org_id, p.head_sha,
  CASE WHEN p.number %% 10 = 0 THEN '[["ci", "check-1", 1, "failure", null, false]]'::jsonb ELSE '[]'::jsonb END,
  false, %(now)s
FROM hub.core_pull p WHERE p.org_id = %(org)s;
UPDATE hub.core_repo r SET github_id = split_part(r.full_name, '-', 2)::bigint WHERE r.org_id = %(org)s;
INSERT INTO hub.gh_check_run (id, repository_id, head_sha, name, suite_id, app_id, app_slug, status, conclusion,
  owner, fact_digest, seq, as_of, written_at, source)
SELECT CASE WHEN r = 26 AND n = 1 THEN 21 ELSE r * 100000 + n END, r, repeat('b', 40), 'check-1', r * 100000 + n,
  15368, 'github-actions', 'completed', 'success', 'dfxswiss', sha256(n::text::bytea), 1, %(now)s, %(now)s, 'delivery'
FROM generate_series(1, {REPOS}) r CROSS JOIN generate_series(1, {PULLS}) n;
INSERT INTO hub.gh_workflow_run (id, repository_id, head_sha, attempt, check_suite_id, status, linked_numbers, owner,
  workflow_name, fact_digest, seq, as_of, written_at, source)
SELECT r * 100000 + n, r, repeat('b', 40), 1, r * 100000 + n, 'completed', '{{}}', 'dfxswiss', 'nightly',
  sha256(n::text::bytea), 1, %(now)s, %(now)s, 'delivery'
FROM generate_series(1, {REPOS}) r CROSS JOIN generate_series(1, {PULLS}) n;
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
COMMENTS = f"""
INSERT INTO hub.core_review (id, org_id, repo_id, number, comment_id, run, head_sha, result, defects, author, at,
  read_at)
SELECT {V7}, %(org)s, p.repo_id, p.number, p.number * 10 + k, k, p.head_sha, 'no_defect', 0, p.author, %(now)s, %(now)s
FROM hub.core_pull p CROSS JOIN generate_series(1, 2) k WHERE p.org_id = %(org)s;
"""
"""A defect-free review comment of each run at the head of every pull request."""
RECORDS = f"""
INSERT INTO hub.pull_record (id, org_id, wg_id, repo_id, number, kind, head_sha, session_id, task_id, at, run, passes,
  models, blockers, todos, hints)
SELECT {V7}, %(org)s, %(org)s, p.repo_id, p.number, 'review', p.head_sha, {V7}, {V7}, %(now)s, k, 1,
  ARRAY['model-a'], 0, 0, 0
FROM hub.core_pull p CROSS JOIN generate_series(1, 2) k WHERE p.org_id = %(org)s;
INSERT INTO hub.core_review (id, org_id, repo_id, number, record_id, run, head_sha, result, defects, author, at,
  read_at)
SELECT {V7}, x.org_id, x.repo_id, x.number, x.id, x.run, x.head_sha, 'no_defect', 0, p.author, x.at, x.at
FROM hub.pull_record x JOIN hub.core_pull p ON p.repo_id = x.repo_id AND p.number = x.number
WHERE x.org_id = %(org)s AND x.kind = 'review';
"""
"""A defect-free review record of each run at the head of every pull request with its review row, as
`agent_hub.records.store.decide_review` writes it."""
SOURCES = {True: COMMENTS, False: RECORDS}
"""The review rows of the source `records_decide` does not count, by the switch's state."""
ANALYZE = """
ANALYZE hub.core_repo, hub.core_branch, hub.core_pull, hub.core_check, hub.core_pull_change, hub.core_pull_task,
  hub.core_pull_ignore, hub.core_review, hub.pull_record, hub.core_run_check, hub.core_head_light, hub.core_pull_facts,
  hub.core_pull_decision, hub.core_pull_awaited, hub.gh_check_run, hub.gh_workflow_run;
"""
SEEDED = (
    "hub.core_repo",
    "hub.core_branch",
    "hub.core_pull",
    "hub.core_review",
    "hub.pull_record",
    "hub.core_check",
    "hub.core_pull_change",
    "hub.core_pull_task",
    "hub.core_pull_ignore",
    "hub.core_run_check",
    "hub.core_head_light",
    "hub.core_pull_facts",
    "hub.core_pull_decision",
    "hub.core_pull_awaited",
    "hub.gh_check_run",
    "hub.gh_workflow_run",
    "hub.task",
)
"""The tables `SEED`, `SOURCES` and `JUDGE` fill (with the tasks of `LINKS`), quieted before the first timed read
(`tests/platform/hub/quiet.py`, CONTRIBUTING)."""
Read = Callable[[psycopg.Connection[Any]], object]


def durations(connection: psycopg.Connection[Any], read_once: Read) -> list[float]:
    """The time in seconds of each of `CALLS` reads, each in its own transaction."""
    found: list[float] = []
    for _ in range(CALLS):
        started = time.perf_counter()
        with connection.transaction():
            read_once(connection)
        found.append(time.perf_counter() - started)
    return found


def seed(owner: psycopg.Connection[Any], migrated_db: HubDatabase, records: bool, state: bool) -> None:
    """The volume of the module docstring with the review rows of the source `records_decide` does not count while it
    is `records` (`SOURCES`), then the hub's decision of each pull request (a review moves the row it was made on, so
    the decisions come last) and what holds each on a hub whose switch is `state`, which a page's word follows."""
    for statement in (SEED + SOURCES[records]).split(";"):
        if statement.strip():
            owner.execute(statement, {"org": ORG, "user": USER, "now": FIXED_NOW} if "%(" in statement else None)
    owner.execute(JUDGE, judge(FIXED_NOW))
    settle(owner, FIXED_NOW, records=state)
    store_counts(owner, FIXED_NOW, records=state)
    owner.execute(ANALYZE)
    quiet(migrated_db, *SEEDED)  # the seed's checkpoints and autovacuum before the first timed call
    owner.execute("SET search_path = pg_catalog, hub, pg_temp")


def check_volume(owner: psycopg.Connection[Any], hidden: bool) -> None:
    """The seed is there before the measurement, and the reads answer what they answer at this volume."""
    summary = read.summary(owner, ORG, USER)
    assert len(summary["repos"]) == REPOS
    # the rows of the source that does not count authorize nothing; in the other state they do
    assert (summary["totals"]["merge_ready"] == 0) == hidden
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
    assert read.changes(owner, ORG, USER, since=FIXED_NOW + timedelta(milliseconds=LATE_MS))["changes"] == []
    assert len(read.changes(owner, ORG, USER)["changes"]) == read.CHANGES_MAX
    one = read.pull(owner, ORG, USER, "dfxswiss/repo-25", 500)
    assert (len(one["checks"]), one["migrations"]) == (20, "passed")


def page_reads(records: bool) -> dict[str, Read]:
    """Each read of the pages with the switch `records`: the rows of the other source make it the expensive one, the
    rows of the counted source the other (module docstring)."""
    late = FIXED_NOW + timedelta(milliseconds=LATE_MS)
    state = "on" if records else "off"
    reads: dict[str, Read] = {
        "summary": lambda c: read.summary(c, ORG, USER),
        "pulls": lambda c: read.pulls(c, ORG, USER, read.Filter(), records=records),
        "pulls of one repository and class": lambda c: read.pulls(
            c, ORG, USER, read.Filter(repo="dfxswiss/repo-25", pull_class="conflict"), records=records
        ),
        "pulls ready to merge": lambda c: read.pulls(
            c, ORG, USER, read.Filter(pull_class="merge_ready"), records=records
        ),
        "ignored pulls": lambda c: read.pulls(c, ORG, USER, read.Filter(ignored=True), records=records),
        "pull": lambda c: read.pull(c, ORG, USER, "dfxswiss/repo-25", 500, records=records),
        "pull with its decision": lambda c: read.pull(
            c, ORG, USER, "dfxswiss/repo-25", 500, decision=True, records=records
        ),
        "pulls without a task": lambda c: read.pulls(c, ORG, USER, read.Filter(no_task=True), records=records),
    }
    found = {f"{name} (records_decide {state})": read_once for name, read_once in reads.items()}
    if records:  # the feed reads no review: measured once
        found["changes"] = lambda c: read.changes(c, ORG, USER)
        found["changes ignored=1"] = lambda c: read.changes(c, ORG, USER, ignored=True)
        found["changes ignored=0 where only ignored ones follow"] = lambda c: read.changes(c, ORG, USER, since=late)
    return found


def sweeps(owner: psycopg.Connection[Any], comments: bool) -> dict[str, Read]:
    """The statements of the hub's sweeps that #2437 changed, each with `records_decide` on, for one pull request of the
    seed, the task `TASK` and the repository of that pull request (module docstring); `comments` is whether the review
    rows of the seed are comments (`SOURCES`). `cistart.store.PULL` is measured by its route
    (`tests/platform/hub/cistart/test_routes_timing.py`)."""
    of_name = "SELECT id FROM hub.core_repo WHERE org_id = %s AND full_name = %s"
    row = owner.execute(of_name, (ORG, "dfxswiss/repo-25")).fetchone()
    assert row is not None
    repo_id = UUID(str(row[0]))
    pull = (repo_id, 500, "b" * 40)
    repo = pulls_store.Repo(
        repo_id, ORG, "dfxswiss/repo-25", None, "develop", None, "ok", 60, None, ("develop", "staging", "main")
    )
    moved_since = FIXED_NOW - timedelta(days=1)
    with owner.transaction():
        assert facts.pulls_of(owner, TASK, moved_since, guard=True, records=True)  # the task's open pull requests
    # with the comments only, every pull request's runs rest on the source that does not count, and the reconciliation
    # reads each again (`review_source.stale`); with the records none
    stale = {stored.stale_source for stored in pulls_store.stored_pulls(owner, repo, records=True).values()}
    assert stale == {comments}
    row = owner.execute(of_name, (ORG, LEFT)).fetchone()
    assert row is not None
    left = replace(repo, id=UUID(str(row[0])), full_name=LEFT)
    judged = pulls_store.stored_pulls(owner, left, records=True).values()
    red = {(stored.miscounted, stored.superseded_by) for stored in judged if stored.ci == "failure"}
    assert red == {(False, frozenset({21}))}
    assert len(awaiting.of_repo(owner, repo.id)) == PULLS // 10
    assert (21, "nightly") in {(run.github_id, run.workflow) for run in pulls_store.head_runs(owner, left, 500)[1]}
    runs = frozenset({derive.CheckRow("check_run", "ci", "check-1", 1, "failure", FIXED_NOW)})
    calls = count(1)

    def keep(connection: psycopg.Connection[Any], number: int) -> None:
        """Write what is awaited on a pull request, each time another row than the one before."""
        now = awaiting.Awaited("b" * 40, runs, frozenset(), next(calls) % 2 == 0, FIXED_NOW)
        awaiting.keep(connection, repo, number, None, now)

    return {
        "coordinator.store._REVIEWS": lambda c: c.execute(coordinator_store._REVIEWS[True], pull).fetchall(),
        "coordinator.carry.OWN": lambda c: c.execute(carry.OWN[True], pull).fetchall(),
        "openpulls.store._REVIEW2": lambda c: c.execute(openpulls_store._REVIEW2[True], pull).fetchall(),
        # as the supervision runs it, with its own step before the statement
        "supervision.facts._PULLS": lambda c: facts.pulls_of(c, TASK, moved_since, guard=True, records=True),
        "pulls.store.stored_pulls (the reader's reconciliation)": lambda c: pulls_store.stored_pulls(
            c, repo, records=True
        ),
        "pulls.store.stored_pulls (heads with the status of a heavy check)": lambda c: pulls_store.stored_pulls(
            c, left, records=True
        ),
        "pulls.store.head_runs": lambda c: pulls_store.head_runs(c, repo, 500),
        "pulls.store.head_runs (a run whose workflow the mirror names)": lambda c: pulls_store.head_runs(c, left, 500),
        "pulls.awaiting.keep (a new row)": lambda c: keep(c, PULLS + next(calls)),
        "pulls.awaiting.keep (a changed row)": lambda c: keep(c, 500),
        "pulls.awaiting.of_pull": lambda c: awaiting.of_pull(c, repo.id, 500),
        "pulls.awaiting.of_repo": lambda c: awaiting.of_repo(c, repo.id),
        "pulls.store.stored_pulls (one pull request)": lambda c: pulls_store.stored_pulls(c, repo, number=500),
        "ghmirror.compare.REVIEWS": lambda c: c.execute(
            compare.REVIEWS, (True, compare.FIRST, compare.PAGE)
        ).fetchall(),
    }


@pytest.mark.timing
@pytest.mark.parametrize("hidden", [True, False], ids=["reviews_of_the_other_source", "reviews_counted"])
@pytest.mark.parametrize("records", [True, False], ids=["records_decide_on", "records_decide_off"])
def test_every_read_and_sweep_statement_stays_below_the_maximum_in_each_call(
    owner: psycopg.Connection[Any], migrated_db: HubDatabase, records: bool, hidden: bool
) -> None:
    """The seed for the switch `records`, then half of the reads: the pages with the switch in that state (`hidden`: no
    review of the seed counts), or the pages with it in the other state and the sweeps. Both halves in one test were
    4,600 reads after one seed, which a runner 3.5 times slower than a test VM did not end within the 180 s of a test
    (run 52098656169: stopped in the middle of the reads, no statement waited)."""
    started = time.perf_counter()
    seed(owner, migrated_db, records, records if hidden else not records)
    seeded = time.perf_counter()
    with owner.transaction():  # as the routes run them: `read.NO_JIT` holds in a transaction alone
        check_volume(owner, hidden)
    checked = time.perf_counter()
    # the reader ignores ten pull requests of every repository (ADR-1035 amendment 1): each read filters by them; the
    # feed without them read from where only their changes follow walks those 5,000 and finds none
    measured = page_reads(records) if hidden else {**page_reads(not records), **sweeps(owner, records)}
    times = {name: durations(owner, read_once) for name, read_once in measured.items()}
    ended = time.perf_counter()  # the test's 180 s hold the seed as well
    print(f"seed {seeded - started:.1f} s, its check {checked - seeded:.1f} s, reads {ended - checked:.1f} s:")
    print("  s per read:", {name: round(sum(values), 1) for name, values in times.items()})
    print("p95 seconds:", {name: round(statistics.quantiles(values, n=100)[94], 4) for name, values in times.items()})
    # the measure of ADR-1191 section 2 is each call: its maximum per read and statement, also in the job summary
    maxima = {name: round(max(values) * 1000, 1) for name, values in times.items()}
    print("per call, the maximum in ms:", maxima)
    rows = "comments" if records else "records"
    job_summary(f"`test_pulls_read_timing.py` (reads and sweeps, review rows of {rows}), per call the maximum in ms:")
    job_summary(str(maxima))
    over = {name: value for name, value in maxima.items() if max(times[name]) >= BOUND_SECONDS}
    assert not over, over  # these alone: the log of a run cuts the line of every maximum
