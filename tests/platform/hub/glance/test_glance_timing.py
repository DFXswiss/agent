"""U-HUB-glance-timing (TASK-GLANCE): with 50 core repositories of 1,000 pull requests each, 150 of them the task's (by
operation and by title, merged ones with their stages, release pull requests and reverts), the p95 of 200 reads of a
task's glance (`agent_hub.glance.read.glance`, everything `GET /v1/tasks/{task}/glance` reads) stays below 100 ms in
the hub's process, on a real PostgreSQL."""

from __future__ import annotations

import statistics
import time
from collections.abc import Iterator
from uuid import UUID

import pytest

from agent_hub.glance import read
from tests.platform.hub import statement_budget
from tests.platform.hub.budget_classes import Seen, check, classify
from tests.platform.hub.conftest import FIXED_NOW, HubDatabase
from tests.platform.hub.operations.support import Ops
from tests.platform.hub.pulls.timing_links import job_summary
from tests.platform.hub.quiet import quiet

REPOS, PULLS, CALLS = 50, 1000, 200
P95_SECONDS = 0.100
V7 = "overlay(gen_random_uuid()::text placing '7' from 15 for 1)::uuid"
SEED = f"""
INSERT INTO hub.core_repo (id, org_id, full_name, listed_at, read_at, reader, reconcile_seconds)
SELECT {V7}, %(org)s, 'dfxswiss/repo-' || r, %(now)s, %(now)s, 'ok', 60 FROM generate_series(1, %(repos)s) r;
INSERT INTO hub.core_pull (id, org_id, repo_id, number, title, author, draft, state, base, head, head_sha, created_at,
  updated_at, merged_at, closed_at, ci, class, counted, merge_ready, release, read_at, written_by)
SELECT {V7}, %(org)s, r.id, n,
  CASE WHEN n %% 100 = 1 THEN %(prefix)s || 'Pull ' || n ELSE 'Pull ' || n END, 'author', false,
  CASE WHEN n %% 3 = 0 THEN 'merged' ELSE 'open' END,
  CASE WHEN n %% 50 = 0 THEN 'staging' ELSE 'develop' END,
  CASE WHEN n %% 50 = 0 THEN 'develop' ELSE 'feature-' || n END, repeat('b', 40),
  %(now)s - n * interval '1 minute', %(now)s,
  CASE WHEN n %% 3 = 0 THEN %(now)s - n * interval '1 second' END,
  CASE WHEN n %% 3 = 0 THEN %(now)s - n * interval '1 second' END,
  'success', CASE WHEN n %% 50 = 0 THEN 'release' ELSE 'waiting' END, true, false, n %% 50 = 0, %(now)s, 'reconcile'
FROM hub.core_repo r CROSS JOIN generate_series(1, %(pulls)s) n WHERE r.org_id = %(org)s;
INSERT INTO hub.core_pull_task (id, org_id, repo_id, number, task_id, operation_id, role, source, at)
SELECT {V7}, %(org)s, r.id, n, %(task)s, {V7}, 'created', 'operation', %(now)s
FROM hub.core_repo r CROSS JOIN generate_series(2, 5) n WHERE r.org_id = %(org)s AND r.full_name <= 'dfxswiss/repo-3';
INSERT INTO hub.core_pull_task (id, org_id, repo_id, number, task_id, operation_id, role, source, at)
SELECT {V7}, %(org)s, r.id, n, %(other)s, {V7}, 'created', 'operation', %(now)s
FROM hub.core_repo r CROSS JOIN generate_series(6, 400) n WHERE r.org_id = %(org)s;
INSERT INTO hub.core_pull_stage (id, org_id, repo_id, number, branch, state, via, reached_at, merge_sha, carrier_sha,
  release_number, branch_sha, checked_at)
SELECT {V7}, %(org)s, p.repo_id, p.number, b, 'reached', 'ancestor', %(now)s, repeat('c', 40), repeat('c', 40), 50,
  repeat('d', 40), %(now)s
FROM hub.core_pull p CROSS JOIN unnest(ARRAY['staging', 'main']) b WHERE p.org_id = %(org)s AND p.state = 'merged';
INSERT INTO hub.core_pull_revert (id, org_id, repo_id, number, by_number, found_at)
SELECT {V7}, %(org)s, p.repo_id, p.number, p.number + 1, %(now)s
FROM hub.core_pull p WHERE p.org_id = %(org)s AND p.state = 'merged' AND p.number %% 9 = 0;
ANALYZE hub.core_repo, hub.core_pull, hub.core_pull_task, hub.core_pull_stage, hub.core_pull_revert
"""
SEEDED = ("hub.core_repo", "hub.core_pull", "hub.core_pull_task", "hub.core_pull_stage", "hub.core_pull_revert")
"""The tables `SEED` fills, quieted before the first timed read (`tests/platform/hub/quiet.py`, CONTRIBUTING)."""


def seeded(ops: Ops, migrated_db: HubDatabase, repos: int, pulls: int) -> UUID:
    """The task of the module docstring with `repos` repositories of `pulls` pull requests each, loaded as the
    fixture's setup (`statement_budget.fixture_setup`): its bulk inserts are the test's own SQL, reported with the test;
    the requests of the hub that make the task stay counted."""
    with statement_budget.fixture_setup("glance_volume"):
        created, _session = ops.session()
        task = UUID(created)
        [(org,)] = ops.desk.rows("SELECT org_id FROM hub.task WHERE id = %s", created)
        # the links of another task of the organization, with other first eight hex digits (a row of a task the hub
        # does not know is skipped by the rule of ADR-1137 section 6, so the other task exists)
        other = f"0bbbbbbb{created[8:]}"
        columns = [
            str(row[0])
            for row in ops.desk.rows(
                "SELECT column_name FROM information_schema.columns WHERE table_schema = 'hub' AND table_name = 'task'"
                " ORDER BY ordinal_position"
            )
        ]
        # the copy takes a rank of its own (the trigger `task_rank_assign`): a copied rank breaks `task_rank_unique` of
        # migration `20261214072649_boards`
        copied = ", ".join(
            "%s" if c == "id" else "number + 100000" if c == "number" else "NULL" if c == "rank" else c for c in columns
        )
        ops.desk.execute(
            f"INSERT INTO hub.task ({', '.join(columns)}) SELECT {copied} FROM hub.task WHERE id = %s", other, created
        )
        params = {
            "org": org,
            "now": FIXED_NOW,
            "task": task,
            "other": other,
            "prefix": f"{created[:8]} - ",
            "repos": repos,
            "pulls": pulls,
        }
        with ops.hub.pool.connection() as connection, connection.transaction():
            for statement in SEED.split(";"):
                if statement.strip():
                    connection.execute(statement, params if "%(" in statement else None)
    quiet(migrated_db, *SEEDED)  # the seed's checkpoints and autovacuum before the first timed call
    return task


@pytest.fixture
def glance_volume(ops: Ops, migrated_db: HubDatabase) -> UUID:
    return seeded(ops, migrated_db, REPOS, PULLS)


@pytest.fixture
def small_glance_volume(ops: Ops, migrated_db: HubDatabase) -> UUID:
    """The same seed, small, for the test of its class (`test_the_seed_is_fixture_setup_and_the_hub_stays_counted`)."""
    return seeded(ops, migrated_db, 4, 20)


@pytest.fixture
def classified() -> Iterator[list[Seen]]:
    with classify() as seen:
        yield seen


def test_the_seed_is_fixture_setup_and_the_hub_stays_counted(
    classified: list[Seen], small_glance_volume: UUID, ops: Ops
) -> None:
    """The statement budget reports the seed of `glance_volume` as the fixture's setup, and counts every statement of
    the hub: the requests in the setup and the glance's reads in the call (`budget_classes`)."""
    with ops.hub.pool.connection() as connection:
        assert read.glance(connection, small_glance_volume)["pulls_total"] > 0
    seeds = ("INSERT INTO hub.task", "INSERT INTO hub.core_repo", "INSERT INTO hub.core_pull ")
    check(classified, "glance_volume", (*seeds, "INSERT INTO hub.core_pull_task", "INSERT INTO hub.core_pull_stage"))
    assert any(entry.hub and not entry.in_call for entry in classified), classified  # the requests of the setup


@pytest.mark.timing
def test_a_glance_stays_below_100_ms_at_the_95th_percentile(ops: Ops, glance_volume: UUID) -> None:
    task = glance_volume
    with ops.hub.pool.connection() as connection:
        found = read.glance(connection, task)
        # by operation: 4 in each of the 23 repositories named up to repo-3; by title: 7 in each repository
        assert found["pulls_total"] == 23 * 4 + REPOS * 7
        assert len(found["pulls"]) == read.LIMIT
        assert any(pull["stages"] for pull in found["pulls"])
        durations = []
        for _ in range(CALLS):
            started = time.perf_counter()
            with connection.transaction():
                read.glance(connection, task)
            durations.append(time.perf_counter() - started)
    p95 = statistics.quantiles(durations, n=100)[94]
    print("p95 seconds:", round(p95, 4))
    # the measure of ADR-1191 section 2 is each read: its maximum, also in the job summary of the run
    slowest = round(max(durations) * 1000, 1)
    print("per read, the maximum in ms:", slowest)
    job_summary(f"`glance/test_glance_timing.py` (the task glance), per read the maximum in ms: {slowest}")
    assert p95 < P95_SECONDS
