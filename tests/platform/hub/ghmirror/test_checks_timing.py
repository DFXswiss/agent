"""U-HUB-ghmirror (timing, ADR-1191, ADR-2032 S4): every statement S4 adds to the mirror's projector, its rebuild and
its consumer stays within the maximum on each single call, on a real PostgreSQL, at production-like volume.

Seeded beside the volume of `test_timing._seed` (50 repositories, 50 000 pull requests, 160 000 stored deliveries): the
peak hour had 2 654 `check_run` and 2 134 `workflow_run` deliveries (plan section 9), so `HEADS` commits with
`RUNS_PER_HEAD` check runs each (75 peak hours of runs), `STATUSES_PER_HEAD` statuses per head and a workflow run per
head, and `REASONS` reasons of S4's kinds in repository 1, every tenth open, each naming one of the commits; and the
worst case the consumer reads, one commit (`WORST`) of repository 1, the repository whose reasons the index of the
reasons by repository and commit holds, with ten times `ci.MAX_ROWS` check runs and statuses, thousands of workflow
runs of two attempts each and thousands of closed reasons of other kinds than `delivery` naming it, of which the
consumer's reads take only `ci.MAX_ROWS + 1` each (the workflow runs at their newest attempt), newest first by the head
indexes, and none of the closed reasons - it answers `too_many` before the rollup; one commit (`MATCH_SHA`) that a
record of kind `delivery` names; one commit (`RECORDS_SHA`) that `RECORDS` such records name;
and the costliest commit `ci.head_checks` rolls up (`ROLLUP`): exactly `ci.MAX_ROWS`
settled GitHub Actions runs, `ci.MAX_ROWS` workflow runs of `ROLLUP_ATTEMPTS` attempts each, one of them theirs, and
`ci.MAX_ROWS` statuses, in two shapes - every run of its
own name, and every run of one name, the pull reader's worst case (`ci.counted_runs`) -, read current. Every row is
bound to its owner (ADR-2032 S3b): the consumer reads for `OWNER`, and another owner (`OTHER`) holds rows of the same
IDs and commits around the middle commit and on the worst one, every third reason, and the only record of kind
`delivery` naming `OTHER_SHA`, so each statement passes over another owner's entries of its index. Measured: every
statement of `checkstore.STATEMENTS`, the projector's `ADVANCE_CHECKS` and `RECORDED`, the consumer's `ci.STATEMENTS`
and `ci.head_checks` on an ordinary and on the worst commit and through the rollup on both shapes, `ci.UNHELD` on the
worst, the matching and the other owner's commit, and S4's batches of `rebuild.CLEAR`, each call, never an average; the
plan of each reads by its index or key and no table whole but `hub.gh_total`.

The timed test runs only in a measuring run of the response times (ADR-3753). What the statements read and answer is
judged in every test run by `test_every_statement_of_s4_reads_by_its_index_and_answers_for_its_owner`, on the small
volume `SMALL`: the same assertions (`_store_plans`, `_consumer_plans`, `_unheld_answers`, `_rollup_answers`,
`_pull_runs_plans`, `_clear_plans`, `_clear_bounds`), without a clock."""

from __future__ import annotations

import functools
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import timedelta
from typing import Any

import psycopg
import pytest

from agent_hub.ghmirror import checkstore, ci, displays, projector, rebuild, runs, store
from tests.platform.hub.conftest import FIXED_NOW, HubDatabase
from tests.platform.hub.ghmirror.support import retotal
from tests.platform.hub.ghmirror.test_timing import (
    BOUND,
    CALLS,
    RAW,
    REPOS,
    SEEDED,
    SLOWEST,
    _each_call,
    _each_change,
    _fixed,
    _name,
    _seed,
    _uses,
)
from tests.platform.hub.quiet import quiet

NOW = FIXED_NOW
HEADS = 20_000
RUNS_PER_HEAD = 10
STATUSES_PER_HEAD = 3
REASONS = 100_000
SHA = "lpad(to_hex(h), 40, '0')"
S4_TABLES = ("hub.gh_check_run", "hub.gh_status", "hub.gh_workflow_run", "hub.gh_sync_reason")


@dataclass(frozen=True)
class Volume:
    """How many rows `_seed_checks` writes; the commits' names stay the same at every volume."""

    heads: tuple[int, int]
    """The first and the last commit seeded, around `MIDDLE`."""
    reasons: int
    worst_rows: int
    worst_flows: int
    worst_closed: int
    records: int
    rollup_flows: int
    """The workflow runs of each commit of `ROLLUP`, the first of them that of its check runs' suite."""
    other_flows: int
    """The workflow runs of other commits of repository 1, about ten of each. Without them the worst commit and those of
    `ROLLUP` are most of the table, and the server walks all runs by the primary key instead of the commit's index."""


def _seed_checks(owner: psycopg.Connection[Any], volume: Volume) -> None:
    repo = f"((h - 1) %% {REPOS} + 1)"
    # every head's rows of the owner, and the same IDs and commits of another owner around the middle head (S3b); the
    # bounds of the heads are cast, since `generate_series` of two parameters alone is not unique for the server
    near = (OTHER_FIRST, OTHER_LAST)
    for login, (low, high) in ((OWNER, volume.heads), (OTHER, near)):
        owner.execute(
            "INSERT INTO hub.gh_check_run (id, repository_id, head_sha, name, suite_id, app_id, app_slug, status,"
            " conclusion, fact_digest, seq, as_of, written_at, source, owner)"
            f" SELECT n, {repo}, {SHA}, 'check-' || (n %% %s), h, 15368, 'github-actions', 'completed',"
            " CASE WHEN n %% 13 = 0 THEN 'failure' ELSE 'success' END, sha256(n::text::bytea), 1, %s, %s,"
            " 'delivery', %s FROM generate_series(%s::int, %s::int) h,"
            " LATERAL (SELECT h * 100 + k AS n FROM generate_series(1, %s) k) r",
            (RUNS_PER_HEAD, NOW, NOW, login, low, high, RUNS_PER_HEAD),
        )
        owner.execute(
            "INSERT INTO hub.gh_status (id, repository_id, sha, context, state, creator_login, seq, as_of, written_at,"
            f" source, owner) SELECT h * 10 + k, {repo}, {SHA}, 'context-' || k, 'success', 'hub[bot]', 1, %s, %s,"
            " 'delivery', %s FROM generate_series(%s::int, %s::int) h, generate_series(1, %s) k",
            (NOW, NOW, login, low, high, STATUSES_PER_HEAD),
        )
        owner.execute(
            "INSERT INTO hub.gh_workflow_run (id, repository_id, head_sha, attempt, workflow_file, check_suite_id,"
            " status, conclusion, linked_numbers, fact_digest, seq, as_of, written_at, source, owner)"
            f" SELECT h, {repo}, {SHA}, 1, '.github/workflows/ci.yml', h, 'completed', 'success', '{{}}',"
            " sha256(h::text::bytea), 1, %s, %s, 'delivery', %s FROM generate_series(%s::int, %s::int) h",
            (NOW, NOW, login, low, high),
        )
    # every third reason another owner's, so the owner's reads pass over them in the same index entries
    owner.execute(
        "INSERT INTO hub.gh_sync_reason (id, kind, object_id, repository_id, cause, seq, opened_at, closed_at,"
        " closed_seq, head_sha, owner) SELECT gen_random_uuid(), CASE WHEN n %% 2 = 0 THEN 'check_run' ELSE 'status'"
        " END, n * 7, 1, 'tie', 1, %s, CASE WHEN n %% 10 = 0 THEN NULL ELSE %s END,"
        " CASE WHEN n %% 10 = 0 THEN NULL ELSE 2 END, lpad(to_hex(n %% %s + 1), 40, '0'),"
        " CASE WHEN n %% 3 = 0 THEN %s ELSE %s END FROM generate_series(1, %s) n",
        (NOW, NOW, HEADS, OTHER, OWNER, volume.reasons),
    )
    worst = f"{WORST:040x}"
    for login in (OWNER, OTHER):  # the worst commit's rows of both owners, by the same IDs
        owner.execute(
            "INSERT INTO hub.gh_check_run (id, repository_id, head_sha, name, suite_id, app_id, app_slug, status,"
            " conclusion, fact_digest, seq, as_of, written_at, source, owner) SELECT 10000000 + n, 1, %s,"
            " 'check-' || n, n, 15368, 'github-actions', 'completed', 'success', sha256(n::text::bytea), 1, %s, %s,"
            " 'delivery', %s FROM generate_series(1, %s) n",
            (worst, NOW, NOW, login, volume.worst_rows),
        )
        owner.execute(
            "INSERT INTO hub.gh_status (id, repository_id, sha, context, state, creator_login, seq, as_of, written_at,"
            " source, owner) SELECT 10000000 + n, 1, %s, 'context-' || n, 'success', 'hub[bot]', 1, %s, %s,"
            " 'delivery', %s FROM generate_series(1, %s) n",
            (worst, NOW, NOW, login, volume.worst_rows),
        )
        owner.execute(
            "INSERT INTO hub.gh_workflow_run (id, repository_id, head_sha, attempt, workflow_file, check_suite_id,"
            " status, conclusion, linked_numbers, fact_digest, seq, as_of, written_at, source, owner) SELECT"
            " 10000000 + n, 1, %s, a, 'ci-' || n || '.yml', n * 10 + a, 'completed', 'success', '{}',"
            " sha256((n * 10 + a)::text::bytea), 1, %s, %s, 'delivery', %s FROM generate_series(1, %s) n,"
            " generate_series(1, %s) a",
            (worst, NOW, NOW, login, volume.worst_flows, WORST_ATTEMPTS),
        )
    owner.execute(
        "INSERT INTO hub.gh_sync_reason (id, kind, object_id, repository_id, cause, seq, opened_at, closed_at,"
        " closed_seq, head_sha, owner) SELECT gen_random_uuid(), 'check_run', 10000000 + n, 1, 'tie', 1, %s, %s, 2,"
        " %s, %s FROM generate_series(1, %s) n",
        (NOW, NOW, worst, OWNER, volume.worst_closed),
    )
    # a record of a delivery that named no owner holds for every owner; one of another owner never for the owner
    # `login` is a `str` from the loops above: the records' owner, which may be None, has a name of its own
    records: tuple[tuple[str, str | None], ...] = ((MATCH_SHA, None), (OTHER_SHA, OTHER))
    for sha, recorded_by in records:
        owner.execute(
            "INSERT INTO hub.gh_sync_reason (id, kind, object_id, repository_id, cause, seq, opened_at, closed_at,"
            " closed_seq, head_sha, owner) VALUES (gen_random_uuid(), 'delivery', NULL, 1, 'field_missing', 3, %s, %s,"
            " 3, %s, %s)",
            (NOW, NOW, sha, recorded_by),
        )
    # one commit that many closed records of kind `delivery` name, each of a delivery of its own (`projector.RECORDED`)
    owner.execute(
        "INSERT INTO hub.gh_sync_reason (id, kind, object_id, repository_id, cause, seq, opened_at, closed_at,"
        " closed_seq, head_sha, owner) SELECT gen_random_uuid(), 'delivery', NULL::bigint, 1, 'field_missing', %s + n,"
        " %s, %s, %s + n, %s, %s FROM generate_series(1, %s) n",
        (RECORDS_FIRST, NOW, NOW, RECORDS_FIRST, RECORDS_SHA, OWNER, volume.records),
    )
    for shape, sha in enumerate(ROLLUP.values()):
        first, suite = 20_000_000 + shape * 1_000_000, 90_000_001 + shape
        name = "'job'" if shape else "'job-' || n"
        owner.execute(
            "INSERT INTO hub.gh_check_run (id, repository_id, head_sha, name, suite_id, app_id, app_slug, status,"
            f" conclusion, fact_digest, seq, as_of, written_at, source, owner) SELECT %s + n, 1, %s, {name}, %s,"
            " 15368, 'github-actions', 'completed', 'success', sha256(n::text::bytea), 1, %s, %s, 'delivery', %s"
            " FROM generate_series(1, %s) n",
            (first, sha, suite, NOW, NOW, OWNER, ci.MAX_ROWS),
        )
        owner.execute(
            "INSERT INTO hub.gh_workflow_run (id, repository_id, head_sha, attempt, workflow_file, check_suite_id,"
            " status, conclusion, linked_numbers, fact_digest, seq, as_of, written_at, source, owner) SELECT"
            " %s + r * 10, 1, %s, n, '.github/workflows/ci.yml', %s + r * 10, 'completed', 'success', '{}',"
            " sha256(n::text::bytea), 1, %s, %s, 'delivery', %s FROM generate_series(0, %s) r,"
            " generate_series(1, %s) n",
            (30_000_001 + shape, sha, suite, NOW, NOW, OWNER, volume.rollup_flows - 1, ROLLUP_ATTEMPTS),
        )
        owner.execute(
            "INSERT INTO hub.gh_status (id, repository_id, sha, context, state, creator_login, seq, as_of, written_at,"
            " source, owner) SELECT %s + n, 1, %s, 'context-' || n, 'success', 'hub[bot]', 1, %s, %s, 'delivery', %s"
            " FROM generate_series(1, %s) n",
            (first, sha, NOW, NOW, OWNER, ci.MAX_ROWS),
        )
    owner.execute(
        "INSERT INTO hub.gh_workflow_run (id, repository_id, head_sha, attempt, workflow_file, check_suite_id, status,"
        " conclusion, linked_numbers, fact_digest, seq, as_of, written_at, source, owner) SELECT 40000000 + n, 1,"
        " lpad(to_hex(1000000 + n / 10), 40, '0'), 1, '.github/workflows/ci.yml', 95000000 + n, 'completed', 'success',"
        " '{}', sha256(n::text::bytea), 1, %s, %s, 'delivery', %s FROM generate_series(1, %s) n",
        (NOW, NOW, OWNER, volume.other_flows),
    )
    retotal(owner)  # the reasons seeded directly: their running totals as OPEN would have moved them
    owner.execute("ANALYZE " + ", ".join(S4_TABLES))


MIDDLE = HEADS // 2
MIDDLE_SHA = f"{MIDDLE:040x}"
MIDDLE_REPO = (MIDDLE - 1) % REPOS + 1
WORST = HEADS + 1
"""The commit of the worst case of repository 1: `WORST_ROWS` runs and statuses and `WORST_FLOWS` workflow runs of
`WORST_ATTEMPTS` attempts each, as a cron workflow on a default branch's head gathers them (about 96 workflow runs a
day), and `WORST_CLOSED` closed reasons of other kinds than `delivery` naming it, which `ci.UNHELD` must not read."""
WORST_ROWS = 10 * ci.MAX_ROWS
WORST_FLOWS = 5_000
WORST_ATTEMPTS = 2
WORST_CLOSED = 5_000
MATCH_SHA = f"{HEADS + 2:040x}"
"""A commit of repository 1 named by one record of kind `delivery` without an owner: the case in which `ci.UNHELD` finds
its reason, for every owner."""
OWNER = "invented-org"
"""The owner whose hooks wrote the rows the consumer reads (ADR-2032 S3b)."""
OTHER = "forger"
"""Another owner, whose rows hold the same IDs and commits as the owner's around `MIDDLE` and on `WORST`, and whose
record of kind `delivery` names `OTHER_SHA`: the owner's reads pass over them in the same index entries."""
OTHER_FIRST, OTHER_LAST = MIDDLE - 50, MIDDLE + 50
OTHER_SHA = f"{HEADS + 5:040x}"
"""A commit of repository 1 named only by a record of kind `delivery` of `OTHER`, which never holds for `OWNER`."""
RECORDS_SHA = f"{HEADS + 6:040x}"
"""A commit of repository 1 that `RECORDS` closed records of kind `delivery` of `OWNER` name, each of a delivery of its
own (`seq` `RECORDS_FIRST` + 1 and on): all of them entries of the partial index of the reasons by commit, of which
`projector.RECORDED` reads the one of its delivery - the last of them, or none for a delivery that left no record."""
RECORDS = 20_000
RECORDS_FIRST = 1_000
ROLLUP = {"distinct": f"{HEADS + 3:040x}", "shared": f"{HEADS + 4:040x}"}
"""The commits of repository 1 that `ci.head_checks` rolls up at their largest: `ci.MAX_ROWS` settled GitHub Actions
runs of one held workflow run, `Volume.rollup_flows` workflow runs and `ci.MAX_ROWS` statuses; the runs of `distinct`
each of its own name, those of `shared` all of one name, the pull reader's worst case (`ci.counted_runs`). No reason
names them."""
ROLLUP_ATTEMPTS = 51
"""The attempts of each workflow run of each commit of `ROLLUP`, all of one check suite: the first one and the 50
re-runs GitHub allows a workflow run at most. The lookup of a run's workflow file (`ci.RUNS`) takes the newest alone,
the oldest time of the run (`ci.WORKFLOW_RUNS`) reads them all."""
FULL = Volume((1, HEADS), REASONS, WORST_ROWS, WORST_FLOWS, WORST_CLOSED, RECORDS, ci.MAX_ROWS, 200_000)
"""The volume the timed test measures at (module docstring)."""
SMALL = Volume((MIDDLE - 60, MIDDLE + 4_000), 6_000, ci.MAX_ROWS + 100, 600, 1_000, 2_000, 3, 0)
"""More rows than each bound the assertions name: beyond `MIDDLE` and on the worst commit a whole batch of
`rebuild.BATCH` rows of each table, and on the worst commit more runs, statuses and workflow runs than `ci.MAX_ROWS`.
The commits beside the worst one keep its rows a small part of each table, so its index is the cheapest way to them."""
CURRENT = NOW - timedelta(seconds=45)
"""A time at which the seeded projector is current: its next stored delivery arrived 49.5 s before `NOW`
(`test_timing._seed`, `_seed_pulls`), so it waits less than `ci.LAG_SECONDS`."""


def _seed_pulls(owner: psycopg.Connection[Any]) -> None:
    """What the reads of S4 need beside `_seed_checks`, small: `REPOS` repositories with two pull requests of one branch
    each, an event of every pull request, 1,000 stored deliveries and the projector's position 100 before the last."""
    owner.execute(
        "INSERT INTO hub.gh_repo (id, owner, owner_id, owner_login, full_name, private, fork, archived, default_ref,"
        " fact_digest, seq, as_of, written_at, source) SELECT n, %s, 70, %s, %s || '/repo-' || n, false, false, false,"
        " 'main', sha256(n::text::bytea), 1, %s, %s, 'delivery' FROM generate_series(1, %s) n",
        (OWNER, OWNER, OWNER, NOW, NOW, REPOS),
    )
    owner.execute(
        "INSERT INTO hub.gh_pull (id, owner, repository_id, number, state, merged, draft, author_id, author_login,"
        " head_ref, head_sha, base_ref, base_sha, label_ids, labels, created_at, auto_merge, declared_switches,"
        " text_seq, text_digest, fact_digest, seq, as_of, written_at, source)"
        " SELECT n, %s, (n - 1) / 2 + 1, (n - 1) %% 2 + 1, 'open', false, false, 5, 'dev-one', 'feature',"
        " lpad(to_hex(n), 40, '0'), 'develop', lpad(to_hex(n), 40, '0'), '{}', '{}', %s, false, '{}', 1,"
        " sha256(n::text::bytea), sha256(n::text::bytea), 1, %s, %s, 'delivery' FROM generate_series(1, %s) n",
        (OWNER, NOW, NOW, NOW, 2 * REPOS),
    )
    owner.execute(
        "INSERT INTO hub.gh_pull_event (id, pull_id, owner, repository_id, number, action, at, actor_id, actor_login,"
        " seq, written_at, source) SELECT gen_random_uuid(), id, owner, repository_id, number, 'reopened', %s, 5,"
        " 'dev-one', 1, %s, 'delivery' FROM hub.gh_pull",
        (NOW, NOW),
    )
    owner.execute(
        "INSERT INTO hub.github_delivery_raw (seq, delivery_id, hook_id, event, owner, headers, body, size, digest,"
        " received_at) SELECT n, 'delivery-' || n, gen_random_uuid(), 'pull_request', %s, '{}', '{}'::bytea, 2,"
        " sha256('{}'::bytea), %s::timestamptz - (1000 - n) * interval '500 milliseconds'"
        " FROM generate_series(1, 1000) n",
        (OWNER, NOW),
    )
    owner.execute("UPDATE hub.gh_position SET seq = 900 WHERE name = 'projector'")
    owner.execute("ANALYZE hub.gh_repo, hub.gh_pull, hub.gh_pull_event, hub.github_delivery_raw")


def test_every_statement_of_s4_reads_by_its_index_and_answers_for_its_owner(
    writer: psycopg.Connection[Any], owner: psycopg.Connection[Any]
) -> None:
    """Every statement of S4 finds its rows by the index named for it and reads no table whole but `hub.gh_total`, also
    where another owner holds rows of the same IDs and commits; each read answers the owner's rows alone, at most
    `ci.MAX_ROWS + 1` of a commit, the rollup counts every row, and a batch of the clearing deletes at most its bound
    and goes on behind its last key. Sequential scans are switched off, so a small table is read whole only where no
    index serves the statement."""
    _seed_pulls(owner)
    _seed_checks(owner, SMALL)
    writer.execute("SET enable_seqscan = off")
    _store_plans(writer, SMALL)
    _consumer_plans(writer, MIDDLE_REPO, MIDDLE_SHA)
    _consumer_plans(writer, 1, f"{WORST:040x}")
    _displays_plans(writer)
    _unheld_answers(writer)
    with writer.transaction(force_rollback=True):
        _rollup_answers(writer)
    _pull_runs_plans(writer)
    _clear_plans(writer)
    _clear_bounds(writer)


@pytest.mark.timing
def test_every_statement_of_s4_stays_within_the_maximum(
    writer: psycopg.Connection[Any], owner: psycopg.Connection[Any], migrated_db: HubDatabase
) -> None:
    _seed(owner)
    _seed_checks(owner, FULL)
    quiet(migrated_db, *SEEDED, *S4_TABLES)
    _store(writer)
    _consumer(writer, MIDDLE_REPO, MIDDLE_SHA, "middle")
    _consumer(writer, 1, f"{WORST:040x}", "worst")
    _displays(writer)
    _unheld(writer)
    _rollup(writer)
    _pull_runs(writer)
    _clear(writer)
    for label, slowest in sorted(SLOWEST.items(), key=lambda item: -item[1]):
        print(f"slowest {slowest:6.1f} ms  {label}")


def _fetch(writer: psycopg.Connection[Any], statement: str, params: Any, *, rows: bool = True) -> object:
    """Run one statement, with its rows unless `rows` is False."""
    cursor = writer.execute(statement, params)
    return cursor.fetchall() if rows else None


OPEN_RUNS = [7 * n for n in range(10, 400, 10) if n % 3]
"""Check runs with an open reason of `OWNER` (`_seed_checks`: object `n * 7` of an even `n`, open for every tenth `n`,
another owner's for every third), one for each call of `_each_change`."""


def _advanced_checks(index: int) -> dict[str, Any]:
    """`projector.ADVANCE_CHECKS` of call `index` of `_each_change`: a position behind the one before."""
    return {"seq": RAW - 50 + index, "now": NOW}


Finds = dict[str, tuple[Any, str]]
"""Reads, each with its parameters and the index its plan must name."""
Reads = dict[str, tuple[Any, tuple[str, ...]]]
"""Reads, each with its parameters and the indexes its plan must name."""
LATER = NOW + timedelta(days=1)


def _store_plans(
    writer: psycopg.Connection[Any], volume: Volume
) -> tuple[Finds, dict[str, tuple[Any, ...]], dict[str, tuple[int, str, int]]]:
    """S4's reads and writes, each by GitHub's identifier and the owner, where another owner holds the same IDs, and the
    projector's position with the switch on: the reads, the writes and the cases of `projector.RECORDED`."""
    run_id, digest, later = MIDDLE * 100 + 1, b"\x01" * 32, LATER
    finds: Finds = {
        checkstore.FIND_RUN: ((run_id, OWNER), "gh_check_run_pkey"),
        checkstore.FIND_WORKFLOW_RUN: ((MIDDLE, 1, OWNER), "gh_workflow_run_pkey"),
        checkstore.FIND_STATUS: ((MIDDLE * 10 + 1, OWNER), "gh_status_pkey"),
    }
    for statement, (params, index) in finds.items():
        _uses(writer, statement, params, index)
        assert len(writer.execute(statement, params).fetchall()) == 1  # the owner's row alone, not the other's
    writes: dict[str, tuple[Any, ...]] = {
        checkstore.WRITE_RUN: (
            run_id, MIDDLE_REPO, MIDDLE_SHA, "check-1", MIDDLE, 15368, "github-actions", "completed", "success",
            OWNER, digest, 2, later, later,
        ),
        checkstore.WRITE_WORKFLOW_RUN: (
            MIDDLE, MIDDLE_REPO, MIDDLE_SHA, 2, ".github/workflows/ci.yml", MIDDLE, "completed", "success", [12], NOW,
            "pull_request", "feature", MIDDLE_REPO, MIDDLE_SHA, MIDDLE_SHA, "ci", OWNER, digest, 2, later, later,
        ),
        checkstore.ADD_STATUS: (
            HEADS * 10 + 9, MIDDLE_REPO, MIDDLE_SHA, "context-1", "success", "hub[bot]", OWNER, 2, later, later,
        ),
        # a replay's close of an object's reasons up to its delivery, by the partial index of the open reasons
        store.REPLAY_CLOSE: (later, 2, "check_run", 70, OWNER, 2),
    }  # fmt: skip
    for statement, params in writes.items():
        _uses(writer, statement, params)
    assert set(checkstore.STATEMENTS) == set(finds) | set(writes)
    advance = {"seq": RAW - 50, "now": NOW}
    _uses(writer, projector.ADVANCE_CHECKS, advance, "gh_position_pkey")
    recorded = {
        "worst": (1, f"{WORST:040x}", 3),
        "match": (1, MATCH_SHA, 3),
        # among many records of one commit: the last delivery's, and a delivery that left none
        "many": (1, RECORDS_SHA, RECORDS_FIRST + volume.records),
        "many_absent": (1, RECORDS_SHA, RECORDS_FIRST),
    }
    for params in recorded.values():
        _uses(writer, projector.RECORDED, params, "gh_sync_reason_head")
    assert writer.execute(projector.RECORDED, recorded["match"]).fetchone() is not None
    assert writer.execute(projector.RECORDED, recorded["worst"]).fetchone() is None
    assert writer.execute(projector.RECORDED, recorded["many"]).fetchone() is not None
    assert writer.execute(projector.RECORDED, recorded["many_absent"]).fetchone() is None
    # the index holds `seq` after the commit's columns, so the lookup is bound by its delivery, not by the commit's
    # records (hub migration `20261224090005_github_mirror_reason_head_seq`)
    indexed = writer.execute("SELECT indexdef FROM pg_indexes WHERE indexname = 'gh_sync_reason_head'").fetchone()
    assert indexed is not None
    assert "(repository_id, head_sha, seq)" in indexed[0]
    return finds, writes, recorded


def _store(writer: psycopg.Connection[Any]) -> None:
    """The plans of S4's reads and writes, and each of them timed."""
    finds, writes, recorded = _store_plans(writer, FULL)
    changes: dict[str, Callable[[int], Any]] = {
        # a status no call before inserted, and an open reason of the owner's of another check run on each call
        checkstore.ADD_STATUS: lambda index: (HEADS * 10 + 100 + index, *writes[checkstore.ADD_STATUS][1:]),
        store.REPLAY_CLOSE: lambda index: (LATER, 2, "check_run", OPEN_RUNS[index], OWNER, 2),
    }
    with writer.transaction(force_rollback=True):
        for label, params in recorded.items():
            _each_call(f"projector.RECORDED {label}", functools.partial(_fetch, writer, projector.RECORDED, params))
        for statement, (params, _) in finds.items():
            _each_call(_name(checkstore, statement), functools.partial(_fetch, writer, statement, params))
        for statement, params in writes.items():
            made = changes.get(statement, _fixed(params))  # an upsert writes its row again on each call
            _each_change(_name(checkstore, statement), writer, statement, made)
        _each_change("projector.ADVANCE_CHECKS", writer, projector.ADVANCE_CHECKS, _advanced_checks)


def _consumer_plans(writer: psycopg.Connection[Any], repository_id: int, sha: str) -> Reads:
    """The consumer's reads of one commit: the projector's state by the primary keys of `gh_position` and
    `github_delivery_raw`, the runs, statuses and workflow runs by the index of the commit, the repository's open
    reasons of S4's kinds by the partial index of the open reasons; each read for `OWNER`, where `OTHER` holds rows of
    the same IDs and commit."""
    head = (repository_id, sha, OWNER, ci.MAX_ROWS + 1)
    reads: Reads = {
        ci.POSITION: ((), ("gh_position_pkey", "github_delivery_raw_pkey")),
        ci.RUNS: (head, ("gh_check_run_head", "gh_sync_reason_open", "gh_workflow_run_suite")),
        ci.STATUSES: (head, ("gh_status_sha", "gh_sync_reason_open")),
        ci.UNHELD: ((repository_id, sha, OWNER), ("gh_sync_reason_head",)),
        ci.WORKFLOW_RUNS: (head, ("gh_workflow_run_head",)),
        ci.AGAIN: ((), ("gh_position_pkey",)),
    }
    assert set(ci.STATEMENTS) == set(reads)
    for statement, (params, indexes) in reads.items():
        _uses(writer, statement, params, *indexes)
    return reads


def _consumer(writer: psycopg.Connection[Any], repository_id: int, sha: str, label: str) -> None:
    """The plans of the consumer's reads of one commit, each of them timed, and `ci.head_checks` with its Python
    rule."""
    for statement, (params, _indexes) in _consumer_plans(writer, repository_id, sha).items():
        _each_call(f"{_name(ci, statement)} {label}", functools.partial(_fetch, writer, statement, params))
    checks = functools.partial(ci.head_checks, writer, repository_id, OWNER, sha, NOW, enabled=True)
    _each_call(f"ci.head_checks {label}", checks)


def _displays_plans(writer: psycopg.Connection[Any]) -> dict[str, dict[str, Any]]:
    """`displays.HEAD`, which the answer of one pull request reads (ADR-3794), by its indexes on the middle and the
    worst commit; the parameters of each. On the worst it reads its bound of runs and of statuses."""
    asked = {}
    for label, repository_id, sha in (("middle", MIDDLE_REPO, MIDDLE_SHA), ("worst", 1, f"{WORST:040x}")):
        named = "SELECT full_name FROM hub.gh_repo WHERE id = %s AND owner = %s"
        row = writer.execute(named, (repository_id, OWNER)).fetchone()
        assert row is not None
        params = {"name": row[0], "sha": sha, "limit": displays.MAX_ROWS + 1}
        indexes = ("gh_position_pkey", "gh_repo_full_name", "gh_sync_reason_head", "gh_check_run_head", "gh_status_sha")
        _uses(writer, displays.HEAD, params, *indexes)
        found = writer.execute(displays.HEAD, params).fetchone()
        assert found is not None
        assert (len(found[3]) > displays.MAX_ROWS) is (label == "worst")
        assert max(len(found[3]), len(found[4])) <= displays.MAX_ROWS + 1
        asked[label] = params
    return asked


def _displays(writer: psycopg.Connection[Any]) -> None:
    """The statement and the whole read timed on both commits."""
    for label, params in _displays_plans(writer).items():
        _each_call(f"displays.HEAD {label}", functools.partial(_fetch, writer, displays.HEAD, params))
        whole = functools.partial(displays.of_head, writer, params["name"], params["sha"], (), CURRENT)
        _each_call(f"displays.of_head {label}", whole)


def _unheld_of(writer: psycopg.Connection[Any], params: tuple[int, str, str]) -> object:
    """The one value `ci.UNHELD` answers for `params` (repository, commit, owner)."""
    row = writer.execute(ci.UNHELD, params).fetchone()
    assert row is not None
    return row[0]


def _unheld_answers(writer: psycopg.Connection[Any]) -> dict[str, tuple[int, str, str]]:
    """`ci.UNHELD` on the worst commit, whose thousands of closed reasons of other kinds the partial index leaves out,
    on the commit its one record of kind `delivery` without an owner names, and on the commit only another owner's
    record names; and the newest attempt of each workflow run of the owner. The parameters of each case."""
    # labels of their own: `_consumer` measures `ci.UNHELD worst` already
    cases = {
        "closed_reasons": ((1, f"{WORST:040x}", OWNER), False),
        "record": ((1, MATCH_SHA, OWNER), True),
        "other_owner_record": ((1, OTHER_SHA, OWNER), False),
    }
    for label, (params, held) in cases.items():
        _uses(writer, ci.UNHELD, params, "gh_sync_reason_head")
        assert _unheld_of(writer, params) is held, label
    assert _unheld_of(writer, (1, OTHER_SHA, OTHER)) is True
    newest = writer.execute(ci.WORKFLOW_RUNS, (1, f"{WORST:040x}", OWNER, ci.MAX_ROWS + 1)).fetchall()
    assert len(newest) == ci.MAX_ROWS + 1
    assert {row[1] for row in newest} == {WORST_ATTEMPTS}
    return {label: params for label, (params, _held) in cases.items()}


def _unheld(writer: psycopg.Connection[Any]) -> None:
    """The answers of `ci.UNHELD`, and each case timed."""
    for label, params in _unheld_answers(writer).items():
        _each_call(f"ci.UNHELD {label}", functools.partial(_fetch, writer, ci.UNHELD, params))


def _rollup_answers(writer: psycopg.Connection[Any]) -> None:
    """`ci.head_checks` through the whole rollup on the commits of `ROLLUP`: the projector current and its range whole
    (S4's events taken with the switch on since the first stored delivery), so no reason answers before the rollup. The
    caller rolls the position back."""
    writer.execute(
        "UPDATE hub.gh_position SET checks_since = 0, checks_through = seq, checks_cleared = true"
        " WHERE name = 'projector'"
    )
    expected = {"distinct": {"success": 2 * ci.MAX_ROWS}, "shared": {"success": 1 + ci.MAX_ROWS}}
    for shape, sha in ROLLUP.items():
        found = ci.head_checks(writer, 1, OWNER, sha, CURRENT, enabled=True)
        assert (found.state, found.reasons, found.counts) == ("success", (), expected[shape]), shape
        assert len(found.runs) == len(found.statuses) == ci.MAX_ROWS


def _rollup(writer: psycopg.Connection[Any]) -> None:
    """The answers of the whole rollup, and `ci.head_checks` timed on each shape."""
    with writer.transaction(force_rollback=True):
        _rollup_answers(writer)
        for shape, sha in ROLLUP.items():
            checks = functools.partial(ci.head_checks, writer, 1, OWNER, sha, CURRENT, enabled=True)
            _each_call(f"ci.head_checks rollup {shape}", checks)
            flows = functools.partial(_fetch, writer, ci.WORKFLOW_RUNS, (1, sha, OWNER, ci.MAX_ROWS + 1))
            _each_call(f"ci.WORKFLOW_RUNS rollup {shape}", flows)


def _pull_runs_plans(writer: psycopg.Connection[Any]) -> tuple[Reads, tuple[str, int, str]]:
    """The reads of the hub's own writes of workflow runs (`runs.pull_runs`): the repository by its name, the pull
    request by its number with its newest event and another pull request of its branch, and the runs of the worst
    commit; and the pull request read, by its repository's name, its number and its head."""
    row = writer.execute(
        "SELECT r.full_name, p.repository_id, p.number, p.owner, p.head_sha FROM hub.gh_pull p JOIN hub.gh_repo r"
        " ON r.id = p.repository_id AND r.owner = p.owner ORDER BY p.id LIMIT 1"
    ).fetchone()
    assert row is not None
    full_name, repository_id, number, login, sha = row
    reads: Reads = {
        runs.REPOSITORY: ((full_name, login), ("gh_repo_full_name",)),
        runs.PULL: ((sha, repository_id, number, login), ("gh_pull_event_once", "gh_pull_head_sha")),
        runs.RUNS: ((1, f"{WORST:040x}", OWNER, ci.MAX_ROWS + 1), ("gh_workflow_run_head",)),
    }
    assert set(runs.STATEMENTS) == set(reads)
    for statement, (params, indexes) in reads.items():
        _uses(writer, statement, params, *indexes)
        assert writer.execute(statement, params).fetchone() is not None
    return reads, (full_name, number, sha)


def _pull_runs(writer: psycopg.Connection[Any]) -> None:
    """The plans of the reads of `runs.pull_runs`, each of them timed, also the runs of the middle commit, and the whole
    call."""
    reads, (full_name, number, sha) = _pull_runs_plans(writer)
    for statement, (params, _indexes) in reads.items():
        _each_call(_name(runs, statement), functools.partial(_fetch, writer, statement, params))
    middle = (MIDDLE_REPO, MIDDLE_SHA, OWNER, ci.MAX_ROWS + 1)
    _each_call("runs.RUNS middle", functools.partial(_fetch, writer, runs.RUNS, middle))
    whole = functools.partial(runs.pull_runs, writer, full_name, number, sha, CURRENT, enabled=True)
    _each_call("runs.pull_runs", whole)


def _each_batch(label: str, writer: psycopg.Connection[Any], statement: str, params: dict[str, Any]) -> None:
    """`_each_call` of a batch of the clearing: each call deletes a whole batch of `rebuild.BATCH` rows behind the same
    key and answers the same last key, in a transaction rolled back after the timer, so the batch is there again for
    the next call and no timed call finds the rows a call before it deleted."""
    answers: list[tuple[Any, ...]] = []
    for index in range(CALLS + 1):
        with writer.transaction(force_rollback=True):  # the deleted batch comes back after the timer
            started = time.perf_counter()
            found = writer.execute(statement, params).fetchone()
            took = time.perf_counter() - started
        assert found is not None, f"{label} call {index} deleted no row"
        answers.append(tuple(found))
        assert answers[-1] == (rebuild.BATCH, *answers[0][1:]), f"{label} call {index} answered {answers[-1]}"
        if index:  # the first call warms the plan cache, as the job's first pass does
            assert took <= BOUND, f"{label} call {index} took {took * 1000:.1f} ms (ADR-1191)"
            SLOWEST[label] = max(SLOWEST.get(label, 0.0), took * 1000)


def _clear_plans(writer: psycopg.Connection[Any]) -> dict[str, tuple[str, dict[str, Any]]]:
    """S4's batches of the rebuild's clearing, forward by the key from the middle of each table: the statement and the
    parameters of each, whose answer is a whole batch."""
    after = {"gh_check_run": MIDDLE * 100, "gh_status": MIDDLE * 10, "gh_workflow_run": MIDDLE}
    batches: dict[str, tuple[str, dict[str, Any]]] = {}
    for table, start in after.items():
        statement, params = rebuild.CLEAR[table], rebuild.clear_params((start, 0, ""), rebuild.BATCH)
        _uses(writer, statement, params, f"{table}_pkey")
        with writer.transaction(force_rollback=True):
            found = writer.execute(statement, params).fetchone()
        assert found is not None, table
        assert found[0] == rebuild.BATCH, (table, found)
        batches[table] = (statement, params)
    return batches


def _clear(writer: psycopg.Connection[Any]) -> None:
    """The plans of S4's batches, each timed call a whole batch (`_each_batch`), and the bounds of a batch."""
    for table, (statement, params) in _clear_plans(writer).items():
        _each_batch(f"rebuild.CLEAR[{table}]", writer, statement, params)
    _clear_bounds(writer)


def _clear_bounds(writer: psycopg.Connection[Any]) -> None:
    """A batch of the workflow runs deletes at most its bound of rows by the whole key - each attempt of both owners -,
    also when its limit ends amid an ID's rows, and the next batch goes on behind the last key it deleted."""
    flows, before = rebuild.CLEAR["gh_workflow_run"], 10_000_000  # the worst commit's runs start behind it
    rows = WORST_ATTEMPTS * 2  # each run of the worst commit: two attempts of `OWNER` and of `OTHER`
    origin = (before, 0, "")
    _uses(writer, flows, rebuild.clear_params(origin, rebuild.BATCH), "gh_workflow_run_pkey")
    with writer.transaction(force_rollback=True):
        found = writer.execute(flows, rebuild.clear_params(origin, rebuild.BATCH)).fetchone()
        assert found == (rebuild.BATCH, before + rebuild.BATCH // rows, WORST_ATTEMPTS, OWNER)
    with writer.transaction(force_rollback=True):
        first = writer.execute(flows, rebuild.clear_params(origin, rows - 1)).fetchone()
        assert first is not None
        assert tuple(first) == (rows - 1, before + 1, WORST_ATTEMPTS, OTHER)  # the owner's last attempt is left
        cursor = (int(first[1]), int(first[2]), str(first[3]))
        second = writer.execute(flows, rebuild.clear_params(cursor, rows + 1)).fetchone()
        assert second == (rows + 1, before + 2, WORST_ATTEMPTS, OWNER)  # the owner's last attempt, then the next run
        left = "SELECT count(*) FROM hub.gh_workflow_run WHERE id BETWEEN %s AND %s"
        assert writer.execute(left, (before + 1, before + 2)).fetchone() == (0,)
        assert writer.execute(left, (before + 3, before + 3)).fetchone() == (rows,)
