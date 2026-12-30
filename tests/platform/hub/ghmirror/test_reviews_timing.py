"""U-HUB-ghmirror (timing, ADR-1191, ADR-2032 S3b): every statement the reviews add to the mirror's projector and its
rebuild stays within the maximum on each single call, on a real PostgreSQL, at production-like volume.

Seeded: `REVIEWS` reviews and `THREADS` review threads of `OWNER`, and rows of another owner (`OTHER`) with the same IDs
around the middle one (ADR-2032 S3b), so each statement by GitHub's identifier and the owner passes over another
owner's entry of its key. Measured: every statement of `reviewstore.STATEMENTS` - the read of a review's order key, and
each write changing its row on every call - and the reviews' batches of `rebuild.CLEAR`, forward by the key from the
middle of each table, each call deleting a whole batch; each call, never an average; the plan of each reads by its
primary key and no table whole.

The timed test runs only in a measuring run of the response times (ADR-3753). The plans, the owner's one row and the
bound of a batch are judged in every test run by
`test_every_statement_of_the_reviews_reads_by_its_key_and_answers_for_its_owner`, on the small volume `SMALL` and
without a clock (`_store_plans`, `_clear_plans`)."""

from __future__ import annotations

import functools
from datetime import timedelta
from typing import Any

import psycopg
import pytest

from agent_hub.ghmirror import rebuild, reviewstore
from tests.platform.hub.conftest import FIXED_NOW, HubDatabase
from tests.platform.hub.ghmirror.test_checks_timing import _each_batch
from tests.platform.hub.ghmirror.test_timing import SLOWEST, _each_call, _each_change, _fixed, _name, _uses
from tests.platform.hub.quiet import quiet

NOW = FIXED_NOW
REVIEWS = 200_000
"""Reviews of `OWNER`: several per pull request of the 50 000 of `test_timing`, about a year of the hooked owners'."""
THREADS = 150_000
"""Review threads of `OWNER`, one per diff-line comment that opened one."""
OWNER = "invented-org"
OTHER = "forger"
"""Another owner whose hook named reviews and threads of the same IDs around `MIDDLE`, each a row of its own."""
MIDDLE = 100_000
NEAR = (MIDDLE - 50, MIDDLE + 50)
TABLES = ("hub.gh_review", "hub.gh_review_thread")
FULL = ((1, REVIEWS), (1, THREADS))
"""The IDs of the reviews and of the threads of `OWNER` the timed test measures at."""
SMALL = ((MIDDLE - 1_000, MIDDLE + 3_000), (MIDDLE - 1_000, MIDDLE + 3_000))
"""More rows from the middle on than a batch of the clearing (`rebuild.BATCH`) deletes, and as many before it."""


def _seed_reviews(owner: psycopg.Connection[Any], reviews: tuple[int, int], threads: tuple[int, int]) -> None:
    for login, (low, high) in ((OWNER, reviews), (OTHER, NEAR)):
        owner.execute(
            "INSERT INTO hub.gh_review (id, owner, repository_id, number, author_id, author_login, state, commit_id,"
            " fact_digest, seq, as_of, written_at, source) SELECT n, %s, n %% 50 + 1, n %% 1000 + 1, 4000 + n %% 7,"
            " 'reviewer-' || n %% 7, CASE WHEN n %% 5 = 0 THEN 'CHANGES_REQUESTED' ELSE 'APPROVED' END,"
            " lpad(to_hex(n), 40, '0'), sha256(n::text::bytea), 1, %s, %s, 'delivery' FROM generate_series(%s, %s) n",
            (login, NOW, NOW, low, high),
        )
    for login, (low, high) in ((OWNER, threads), (OTHER, NEAR)):
        owner.execute(
            "INSERT INTO hub.gh_review_thread (id, owner, repository_id, number, resolution, seq, written_at, source)"
            " SELECT n, %s, n %% 50 + 1, n %% 1000 + 1, CASE WHEN n %% 3 = 0 THEN 'unresolved' ELSE 'resolved' END,"
            " 1, %s, 'delivery' FROM generate_series(%s, %s) n",
            (login, NOW, low, high),
        )


def test_every_statement_of_the_reviews_reads_by_its_key_and_answers_for_its_owner(
    writer: psycopg.Connection[Any], owner: psycopg.Connection[Any]
) -> None:
    """The plan of every statement of the reviews names its primary key and reads no table whole, also where another
    owner holds rows of the same IDs; a read finds the owner's row alone, and a batch of the clearing deletes exactly
    its bound of rows. Sequential scans are switched off, so a small table is read whole only where no index serves the
    statement."""
    _seed_reviews(owner, *SMALL)
    owner.execute("ANALYZE " + ", ".join(TABLES))
    writer.execute("SET enable_seqscan = off")
    _store_plans(writer)
    for statement, params in _clear_plans(writer).values():
        with writer.transaction(force_rollback=True):
            found = writer.execute(statement, params).fetchone()
        assert found is not None
        assert found[0] == rebuild.BATCH


@pytest.mark.timing
def test_every_statement_of_the_reviews_stays_within_the_maximum(
    writer: psycopg.Connection[Any], owner: psycopg.Connection[Any], migrated_db: HubDatabase
) -> None:
    _seed_reviews(owner, *FULL)
    quiet(migrated_db, *TABLES)
    _store(writer)
    _clear(writer)
    for label, slowest in sorted(SLOWEST.items(), key=lambda item: -item[1]):
        print(f"slowest {slowest:6.1f} ms  {label}")


def _fetch(writer: psycopg.Connection[Any], statement: str, params: Any) -> object:
    return writer.execute(statement, params).fetchall()


FIND = (MIDDLE, OWNER)
"""The review in the middle, whose ID another owner holds as well."""


def _store_plans(writer: psycopg.Connection[Any]) -> dict[str, tuple[Any, ...]]:
    """The reviews' read and writes by GitHub's identifier and the owner, where another owner holds the same IDs; the
    writes with their parameters."""
    later = NOW + timedelta(days=1)
    _uses(writer, reviewstore.FIND_REVIEW, FIND, "gh_review_pkey")
    assert len(writer.execute(reviewstore.FIND_REVIEW, FIND).fetchall()) == 1  # the owner's row alone
    writes: dict[str, tuple[tuple[Any, ...], str]] = {
        reviewstore.WRITE_REVIEW: (
            (MIDDLE, 1, 12, 4001, "reviewer-1", "DISMISSED", "a" * 40, OWNER, b"\x01" * 32, 2, later, later),
            "gh_review_pkey",
        ),
        reviewstore.EDITED: ((MIDDLE, OWNER), "gh_review_pkey"),
        reviewstore.WRITE_THREAD: ((MIDDLE, OWNER, 1, 12, "unresolved", 2, later), "gh_review_thread_pkey"),
    }
    for statement, (params, index) in writes.items():
        _uses(writer, statement, params, index)
    assert set(reviewstore.STATEMENTS) == {reviewstore.FIND_REVIEW, *writes}
    return {statement: params for statement, (params, _index) in writes.items()}


def _store(writer: psycopg.Connection[Any]) -> None:
    """The plans of the reviews' read and writes, and each of them timed; each write is an upsert that writes its row
    again on each call, so each timed call changes a row."""
    writes = _store_plans(writer)
    with writer.transaction(force_rollback=True):
        found = functools.partial(_fetch, writer, reviewstore.FIND_REVIEW, FIND)
        _each_call(_name(reviewstore, reviewstore.FIND_REVIEW), found)
        for statement, params in writes.items():
            _each_change(_name(reviewstore, statement), writer, statement, _fixed(params))


def _clear_plans(writer: psycopg.Connection[Any]) -> dict[str, tuple[str, dict[str, Any]]]:
    """The reviews' batches of the rebuild's clearing, forward by the key from just before the middle of each table,
    so each batch passes over the other owner's rows of the same IDs: the statement and the parameters of each."""
    batches: dict[str, tuple[str, dict[str, Any]]] = {}
    for table in sorted(rebuild.REVIEW_TABLES):
        statement, params = rebuild.CLEAR[table], rebuild.clear_params((NEAR[0] - 1, 0, ""), rebuild.BATCH)
        _uses(writer, statement, params, f"{table}_pkey")
        batches[table] = (statement, params)
    return batches


def _clear(writer: psycopg.Connection[Any]) -> None:
    """The plans of the reviews' batches, and each timed call a whole batch (`_each_batch`)."""
    for table, (statement, params) in _clear_plans(writer).items():
        _each_batch(f"rebuild.CLEAR[{table}]", writer, statement, params)
