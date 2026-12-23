"""U-HUB-ghmirror (timing, ADR-1191, ADR-2032 S4): every statement S4 adds to the mirror's projector, comparison and
rebuild stays within 100 ms on each single call, on a real PostgreSQL, at production-like volume.

Seeded beside the volume of `test_timing._seed` (50 repositories, 50 000 pull requests and their reader's rows): a week
of checks - the peak hour had 2 654 `check_run`, 2 134 `workflow_run` and 927 `check_suite` deliveries
(plan section 9), so `HEADS` commits with `RUNS_PER_HEAD` check runs each (75 peak hours of runs),
`STATUSES_PER_HEAD` statuses, a suite and a workflow run per head with `ATTEMPTS` attempts and `JOBS_PER_RUN` jobs per
attempt, the CI state of every head and `REASONS` reasons of S4's kinds of which every tenth is open. Measured: every
statement of `checkstore.STATEMENTS`, the consumer's `ci.STATEMENTS` and S4's batches of `rebuild.CLEAR`, each call,
never an average; the plan of each reads by its index or key and no table whole but `hub.gh_total`."""

from __future__ import annotations

import functools
from datetime import timedelta
from typing import Any

import psycopg
import pytest
from psycopg.types.json import Jsonb

from agent_hub.ghmirror import checkstore, ci, rebuild
from tests.platform.hub.conftest import FIXED_NOW, HubDatabase
from tests.platform.hub.ghmirror.test_timing import REPOS, SEEDED, SLOWEST, _each_call, _seed, _uses
from tests.platform.hub.quiet import quiet

NOW = FIXED_NOW
HEADS = 20_000
RUNS_PER_HEAD = 10
STATUSES_PER_HEAD = 3
ATTEMPTS = 2
JOBS_PER_RUN = 4
REASONS = 100_000
SHA = "lpad(to_hex(h), 40, '0')"
DIGEST = "sha256(n::text::bytea)"
S4_TABLES = (
    "hub.gh_check_suite",
    "hub.gh_check_run",
    "hub.gh_status",
    "hub.gh_workflow_run",
    "hub.gh_workflow_job",
    "hub.gh_ci_head",
    "hub.gh_sync_reason",
)


def _repository(head: str) -> str:
    """The repository of a head: the heads are spread over the repositories of the pull requests."""
    return f"(({head} - 1) %% {REPOS} + 1)"


def _seed_checks(owner: psycopg.Connection[Any]) -> None:
    repo = _repository("h")
    owner.execute(
        "INSERT INTO hub.gh_check_suite (id, repository_id, head_sha, app_id, app_slug, status, conclusion,"
        f" pull_numbers, fact_digest, seq, as_of, written_at, source) SELECT h, {repo}, {SHA}, 15368,"
        " 'github-actions', 'completed', 'success', '{}', sha256(h::text::bytea), 1, %s, %s, 'delivery'"
        " FROM generate_series(1, %s) h",
        (NOW, NOW, HEADS),
    )
    owner.execute(
        "INSERT INTO hub.gh_check_run (id, repository_id, head_sha, name, suite_id, app_id, app_slug, status,"
        " conclusion, started_at, completed_at, pull_numbers, fact_digest, seq, as_of, written_at, source)"
        f" SELECT n, {repo}, {SHA}, 'check-' || (n %% %s), h, 15368, 'github-actions', 'completed',"
        f" CASE WHEN n %% 13 = 0 THEN 'failure' ELSE 'success' END, %s, %s, '{{}}', {DIGEST}, 1, %s, %s, 'delivery'"
        " FROM generate_series(1, %s) h, LATERAL (SELECT h * 100 + k AS n FROM generate_series(1, %s) k) r",
        (RUNS_PER_HEAD, NOW, NOW, NOW, NOW, HEADS, RUNS_PER_HEAD),
    )
    owner.execute(
        "INSERT INTO hub.gh_status (repository_id, sha, context, id, state, fact_digest, seq, as_of,"
        f" written_at, source) SELECT {repo}, {SHA}, 'context-' || k, h * 10 + k, 'success',"
        " sha256((h * 10 + k)::text::bytea), 1, %s, %s, 'delivery' FROM generate_series(1, %s) h,"
        " generate_series(1, %s) k",
        (NOW, NOW, HEADS, STATUSES_PER_HEAD),
    )
    owner.execute(
        "INSERT INTO hub.gh_workflow_run (id, attempt, repository_id, head_sha, trigger_event, status, conclusion,"
        f" pull_numbers, fact_digest, seq, as_of, written_at, source) SELECT h, a, {repo}, {SHA}, 'pull_request',"
        " 'completed', 'success', '{}', sha256((h * 10 + a)::text::bytea), 1, %s, %s, 'delivery'"
        " FROM generate_series(1, %s) h, generate_series(1, %s) a",
        (NOW, NOW, HEADS, ATTEMPTS),
    )
    owner.execute(
        "INSERT INTO hub.gh_workflow_job (id, run_id, attempt, repository_id, head_sha, name, status, conclusion,"
        f" fact_digest, seq, as_of, written_at, source) SELECT (h * 10 + a) * 10 + j, h, a, {repo}, {SHA},"
        " 'job-' || j, 'completed', 'success', sha256(((h * 10 + a) * 10 + j)::text::bytea), 1, %s, %s, 'delivery'"
        " FROM generate_series(1, %s) h, generate_series(1, %s) a, generate_series(1, %s) j",
        (NOW, NOW, HEADS, ATTEMPTS, JOBS_PER_RUN),
    )
    owner.execute(
        "INSERT INTO hub.gh_ci_head (repository_id, head_sha, ci, ci_counts, runs, statuses, unsettled, as_of,"
        f" seq, written_at) SELECT {repo}, {SHA}, 'success', %s, %s, %s, 0, %s, 1, %s"
        " FROM generate_series(1, %s) h",
        (Jsonb({"success": RUNS_PER_HEAD + STATUSES_PER_HEAD}), RUNS_PER_HEAD, STATUSES_PER_HEAD, NOW, NOW, HEADS),
    )
    owner.execute(
        "INSERT INTO hub.gh_sync_reason (id, kind, object_id, repository_id, cause, seq, opened_at, closed_at,"
        " closed_seq) SELECT gen_random_uuid(), CASE WHEN n %% 2 = 0 THEN 'check_run' ELSE 'status' END, n * 7, 1,"
        " 'tie', 1, %s, CASE WHEN n %% 10 = 0 THEN NULL ELSE %s END, CASE WHEN n %% 10 = 0 THEN NULL ELSE 2 END"
        " FROM generate_series(1, %s) n",
        (NOW, NOW, REASONS),
    )
    owner.execute("ANALYZE " + ", ".join(S4_TABLES))


MIDDLE = HEADS // 2
MIDDLE_SHA = f"{MIDDLE:040x}"
MIDDLE_REPO = (MIDDLE - 1) % REPOS + 1


@pytest.mark.timing
def test_every_statement_of_s4_stays_within_100_ms(
    writer: psycopg.Connection[Any], owner: psycopg.Connection[Any], migrated_db: HubDatabase
) -> None:
    _seed(owner)
    _seed_checks(owner)
    quiet(migrated_db, *SEEDED, *S4_TABLES)
    _store(writer)
    _consumer(writer)
    _clear(writer)
    for label, slowest in sorted(SLOWEST.items(), key=lambda item: -item[1]):
        print(f"slowest {slowest:6.1f} ms  {label}")


def _store(writer: psycopg.Connection[Any]) -> None:
    """S4's reads and writes, each by GitHub's identifier or the key of one commit."""
    run_id, digest, later = MIDDLE * 100 + 1, b"\x01" * 32, NOW + timedelta(days=1)
    head = {"repository": MIDDLE_REPO, "sha": MIDDLE_SHA}
    finds: dict[str, tuple[Any, tuple[str, ...]]] = {
        checkstore.FIND_SUITE: ((MIDDLE,), ("gh_check_suite_pkey",)),
        checkstore.FIND_RUN: ((run_id,), ("gh_check_run_pkey",)),
        checkstore.FIND_STATUS: ((MIDDLE_REPO, MIDDLE_SHA, "context-1"), ("gh_status_pkey",)),
        checkstore.FIND_WORKFLOW_RUN: ((MIDDLE, 1), ("gh_workflow_run_pkey",)),
        checkstore.FIND_JOB: (((MIDDLE * 10 + 1) * 10 + 1,), ("gh_workflow_job_pkey",)),
        checkstore.HEAD_ROWS: (head, ("gh_check_run_head", "gh_status_pkey", "gh_sync_reason_open")),
    }
    for statement, (params, indexes) in finds.items():
        _uses(writer, statement, params, *indexes)
    writes: dict[str, tuple[Any, ...]] = {
        checkstore.WRITE_SUITE: (
            MIDDLE, MIDDLE_REPO, MIDDLE_SHA, "feature", 15368, "github-actions", "completed", "success", [12], 2, NOW,
            digest, 2, later, later,
        ),
        checkstore.WRITE_RUN: (
            run_id, MIDDLE_REPO, MIDDLE_SHA, "check-1", MIDDLE, 15368, "github-actions", "completed", "success", NOW,
            later, [12], 0, digest, 2, later, later,
        ),
        checkstore.WRITE_STATUS: (
            MIDDLE_REPO, MIDDLE_SHA, "context-1", MIDDLE * 10 + 9, "success", NOW, digest, 2, later, later,
        ),
        checkstore.WRITE_WORKFLOW_RUN: (
            MIDDLE, 1, MIDDLE_REPO, MIDDLE_SHA, "feature", None, 90, "CI", ".github/workflows/ci.yml", "pull_request",
            31, MIDDLE, "completed", "success", [12], "dev-one", "dev-one", NOW, NOW, digest, 2, later, later,
        ),
        checkstore.WRITE_JOB: (
            (MIDDLE * 10 + 1) * 10 + 1, MIDDLE, 1, MIDDLE_REPO, MIDDLE_SHA, "feature", "job-1", "CI", run_id,
            "completed", "success", NOW, NOW, later, digest, 2, later, later,
        ),
        checkstore.WRITE_CI: (
            MIDDLE_REPO, MIDDLE_SHA, "success", Jsonb({"success": 13}), 10, 3, 0, later, 2, later,
        ),
    }  # fmt: skip
    for statement, params in writes.items():
        _uses(writer, statement, params)
    assert set(checkstore.STATEMENTS) == set(finds) | set(writes)
    with writer.transaction(force_rollback=True):
        for statement, (params, _) in finds.items():
            _each_call(statement[:40], functools.partial(_fetch, writer, statement, params))
        for statement, params in writes.items():
            _each_call(statement[:40], functools.partial(_fetch, writer, statement, params, rows=False))


def _fetch(writer: psycopg.Connection[Any], statement: str, params: Any, *, rows: bool = True) -> object:
    """Run one statement, with its rows unless `rows` is False."""
    cursor = writer.execute(statement, params)
    return cursor.fetchall() if rows else None


def _consumer(writer: psycopg.Connection[Any]) -> None:
    """The consumer's read of the CI state of one commit: by the primary keys of `gh_position` and `gh_ci_head` and the
    next stored delivery by the primary key of `github_delivery_raw`."""
    params = (MIDDLE_REPO, MIDDLE_SHA)
    _uses(writer, ci.HEAD_CI, params, "gh_position_pkey", "gh_ci_head_pkey", "github_delivery_raw_pkey")
    assert set(ci.STATEMENTS) == {ci.HEAD_CI}
    _each_call("ci.HEAD_CI", lambda: writer.execute(ci.HEAD_CI, params).fetchone())


def _clear(writer: psycopg.Connection[Any]) -> None:
    """S4's batches of the rebuild's clearing, forward by the key from the middle of each table."""
    after = {
        "gh_check_suite": MIDDLE,
        "gh_check_run": MIDDLE * 100,
        "gh_status": MIDDLE * 10,
        "gh_workflow_run": MIDDLE,
        "gh_workflow_job": MIDDLE * 100,
    }
    for table, start in after.items():
        statement = rebuild.CLEAR[table]
        _uses(writer, statement, (start, rebuild.BATCH), f"{table}_pkey" if table != "gh_status" else "gh_status_id")
        with writer.transaction(force_rollback=True):
            _each_call(f"rebuild.CLEAR[{table}]", functools.partial(_fetch, writer, statement, (start, rebuild.BATCH)))
