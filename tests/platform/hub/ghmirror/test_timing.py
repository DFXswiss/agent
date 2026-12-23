"""U-HUB-ghmirror (timing, ADR-1191): every statement of the mirror's projector, of its comparison, of its figures and
of its rebuilder stays within 100 ms on each single call, on a real PostgreSQL, at the volume plan section 9 names - 50
repositories and 50 000 pull requests.

The jobs run outside every request, but each of their statements holds rows a request may need, so each one is bounded
like a request's (ADR-1191 section 3, plan section 9: "every statement of the projector ... is timed as a job's
statement"). Seeded: `KNOWN_REPOS` repositories, `REPOS` of them with `PULLS` pull requests (`EVENTS` actions and
`COMMENTS` comments each, every tenth comment an A38 record), `RAW` stored deliveries (more than a day at the measured
peak of 6 417 an hour) through `HOOKS` hooks, `REASONS` reasons of which every `REASONS_EVERY`th is open, a year of
counts, the pull reader's rows of the same pull requests and their review records, and the comparison's results of
both subjects: `DIFFERING` rows that differ - until the import of S3c nearly every row is `not_projected`.
Measured: every statement of `store.STATEMENTS`, `projector.STATEMENTS`, `compare.STATEMENTS`, `figures.STATEMENTS`
and `projections.STATEMENTS`, each call, never an average. The plan of each reads by its index, but two:
`figures.COUNTS` sums every row of `hub.gh_count` - the counters of every day since the first, a full read by design,
measured at a year of counts - and `figures.DIFFERENCES` counts the differing rows through their partial index, which at
this volume is every row of `hub.gh_compare`, so the planner may read the table instead; both are measured each call.
"""

from __future__ import annotations

import functools
import time
from collections.abc import Callable
from datetime import timedelta
from types import ModuleType
from typing import Any
from uuid import UUID

import psycopg
import pytest

from agent_hub.ghmirror import compare, figures, projections, projector, store
from tests.platform.hub.conftest import FIXED_NOW, HubDatabase
from tests.platform.hub.quiet import quiet

BOUND = 0.100
CALLS = 20
REPOS = 50
KNOWN_REPOS = 2_000
"""The repositories the mirror holds: the 50 with pull requests and every other one of the hooked owners whose
deliveries the hub stores (open decision O-2 as recommended: the mirror projects every repository it receives)."""
PULLS = 50_000
EVENTS = 6
COMMENTS = 6
RAW = 160_000
REASONS = 200_000
REASONS_EVERY = 10
"""Every tenth reason is open (20,000), the others closed by a newer fact of their object."""
DAYS = 365
HOOKS = 2_000
"""Hooks of `hub.github_hook`, the retired ones of years of rotations among them."""
REVIEWS_COMPARED = 50_000
"""Results of the review records' comparison; with the 50 000 pull requests about 100 000 differing rows."""
ORG = UUID("01a2a000-0000-7000-8000-0000000000d0")
NOW = FIXED_NOW
SEEDED = (
    "hub.gh_repo",
    "hub.gh_pull",
    "hub.gh_pull_event",
    "hub.gh_label",
    "hub.gh_comment",
    "hub.gh_a38_review",
    "hub.gh_sync_reason",
    "hub.gh_count",
    "hub.gh_compare",
    "hub.github_delivery_raw",
    "hub.github_hook",
    "hub.core_repo",
    "hub.core_pull",
    "hub.core_review",
)
SHA = "lpad(to_hex(n), 40, '0')"
DIGEST = "sha256(n::text::bytea)"


def _seed(owner: psycopg.Connection[Any]) -> None:
    per = PULLS // REPOS
    owner.execute(
        "INSERT INTO hub.gh_repo (id, owner_id, owner_login, full_name, private, fork, archived, default_ref,"
        " fact_digest, seq, as_of, written_at, source) SELECT n, 70, 'invented-org', 'invented-org/repo-' || n,"
        f" false, false, false, 'main', {DIGEST}, 1, %s, %s, 'delivery' FROM generate_series(1, %s) n",
        (NOW, NOW, KNOWN_REPOS),
    )
    owner.execute(
        "INSERT INTO hub.gh_pull (id, repository_id, number, state, merged, draft, author_id, author_login, head_ref,"
        " head_sha, base_ref, base_sha, label_ids, labels, created_at, auto_merge, declared_switches, text_seq,"
        " text_digest, fact_digest, seq, as_of, written_at, source)"
        " SELECT n, (n - 1) / %s + 1, (n - 1) %% %s + 1, CASE WHEN n %% 20 = 0 THEN 'open' ELSE 'closed' END,"
        f" n %% 20 <> 0, false, 5, 'dev-one', 'feature-' || n, {SHA}, 'develop', {SHA}, '{{1,2}}', '{{ci,ready}}',"
        f" %s, false, '{{}}', 1, {DIGEST}, {DIGEST}, 1, %s, %s, 'delivery' FROM generate_series(1, %s) n",
        (per, per, NOW, NOW, NOW, PULLS),
    )
    owner.execute(
        "INSERT INTO hub.gh_pull_event (id, pull_id, repository_id, number, action, at, actor_id, actor_login, seq,"
        " written_at, source) SELECT gen_random_uuid(), n, (n - 1) / %s + 1, (n - 1) %% %s + 1, 'labeled',"
        " %s::timestamptz + k * interval '1 second', 5, 'dev-one', 1, %s, 'delivery'"
        " FROM generate_series(1, %s) n, generate_series(1, %s) k",
        (per, per, NOW, NOW, PULLS, EVENTS),
    )
    owner.execute(
        "INSERT INTO hub.gh_label (id, repository_id, name, fact_digest, seq, written_at, source)"
        f" SELECT n, n %% {REPOS} + 1, 'label-' || n, {DIGEST}, 1, %s, 'delivery' FROM generate_series(1, 2500) n",
        (NOW,),
    )
    owner.execute(
        "INSERT INTO hub.gh_comment (id, repository_id, number, target, author_id, created_at, text_seq, text_digest,"
        f" fact_digest, seq, as_of, written_at, source) SELECT n, (p - 1) / %s + 1, (p - 1) %% %s + 1, 'pull', 5, %s,"
        f" 1, {DIGEST}, {DIGEST}, 1, %s, %s, 'delivery'"
        " FROM generate_series(1, %s) p, LATERAL (SELECT p * 100 + k AS n FROM generate_series(1, %s) k) c",
        (per, per, NOW, NOW, NOW, PULLS, COMMENTS),
    )
    owner.execute(
        "INSERT INTO hub.gh_a38_review (id, repository_id, number, run, head_sha, outcome, defects, author_login, at,"
        " seq, as_of, written_at, source) SELECT id, repository_id, number, 1, lpad(to_hex(id), 40, '0'), 'no_defect',"
        " 0, 'reviewer', created_at, 1, as_of, written_at, 'delivery' FROM hub.gh_comment WHERE id %% %s = 1",
        (10,),
    )
    owner.execute(
        "INSERT INTO hub.gh_sync_reason (id, kind, object_id, repository_id, cause, seq, opened_at, closed_at,"
        " closed_seq) SELECT gen_random_uuid(), 'pull', n, 1, 'tie', 1, %s,"
        " CASE WHEN n %% %s = 0 THEN NULL ELSE %s END, CASE WHEN n %% %s = 0 THEN NULL ELSE 2 END"
        " FROM generate_series(1, %s) n",
        (NOW, REASONS_EVERY, NOW, REASONS_EVERY, REASONS),
    )
    owner.execute(
        "INSERT INTO hub.gh_count (day, outcome, name, count) SELECT %s::date - d, o, 'event_' || e, 7"
        " FROM generate_series(0, %s) d, unnest(ARRAY['projected', 'skipped']) o, generate_series(1, 40) e",
        (NOW, DAYS - 1),
    )
    hook = "('01a2a000-0000-7000-8000-' || lpad(to_hex({}), 12, '0'))::uuid"
    owner.execute(
        "INSERT INTO hub.github_hook (id, owner, secret, created_at, created_by, retired_at)"
        f" SELECT {hook.format('n')}, 'owner-' || n %% 100, sha256(n::text::bytea),"
        " %s::timestamptz - n * interval '1 hour', %s,"
        " CASE WHEN n > 20 THEN %s::timestamptz - (n - 1) * interval '1 hour' END FROM generate_series(1, %s) n",
        (NOW, ORG, NOW, HOOKS),
    )
    owner.execute(
        "INSERT INTO hub.github_delivery_raw (seq, delivery_id, hook_id, event, headers, body, size, digest,"
        f" received_at) SELECT n, 'delivery-' || n, {hook.format('n %% 20 + 1')}, 'pull_request', '{{}}',"
        " '{}'::bytea, 2, sha256('{}'::bytea), %s::timestamptz - (%s - n) * interval '500 milliseconds'"
        " FROM generate_series(1, %s) n",
        (NOW, RAW, RAW),
    )
    owner.execute("UPDATE hub.gh_position SET seq = %s WHERE name = 'projector'", (RAW - 100,))
    owner.execute(
        "INSERT INTO hub.core_repo (id, org_id, full_name, listed_at) SELECT"
        " ('01a2a000-0000-7000-8000-' || lpad(to_hex(n), 12, '0'))::uuid, %s, 'invented-org/repo-' || n, %s"
        " FROM generate_series(1, %s) n",
        (ORG, NOW, REPOS),
    )
    owner.execute(
        "INSERT INTO hub.core_pull (id, org_id, repo_id, number, title, author, draft, labels, state, base, head,"
        " head_sha, created_at, updated_at, class, counted, merge_ready, release, read_at, written_by)"
        " SELECT gen_random_uuid(), %s, ('01a2a000-0000-7000-8000-' || lpad(to_hex((n - 1) / %s + 1), 12, '0'))::uuid,"
        " (n - 1) %% %s + 1, 'Invented', 'dev-one', false, '{ci,ready}', CASE WHEN n %% 20 = 0 THEN 'open' ELSE"
        f" 'merged' END, 'develop', 'feature-' || n, {SHA}, %s, %s, 'waiting', true, false, false, %s, 'reconcile'"
        " FROM generate_series(1, %s) n",
        (ORG, per, per, NOW, NOW, NOW, PULLS),
    )
    owner.execute(
        "INSERT INTO hub.core_review (id, org_id, repo_id, number, comment_id, run, head_sha, result, defects, author,"
        " at, read_at) SELECT gen_random_uuid(), %s, ('01a2a000-0000-7000-8000-' || lpad(to_hex(repository_id), 12,"
        " '0'))::uuid, number, id, 1, head_sha, 'no_defect', 0, 'reviewer', at, %s FROM hub.gh_a38_review",
        (ORG, NOW),
    )
    owner.execute(
        "INSERT INTO hub.gh_compare (id, subject, cause, fields, since) SELECT id, 'pull',"
        " CASE WHEN number %% 50 = 0 THEN 'mirror_behind' ELSE 'not_projected' END, '{}', %s FROM hub.core_pull",
        (NOW,),
    )
    owner.execute(
        "INSERT INTO hub.gh_compare (id, subject, cause, fields, since) SELECT id, 'review', 'not_projected', '{}', %s"
        " FROM hub.core_review",
        (NOW,),
    )
    owner.execute(
        "INSERT INTO hub.gh_compare (id, subject, cause, fields, since) SELECT gen_random_uuid(), 'review',"
        " 'not_projected', '{}', %s FROM generate_series(1, %s - (SELECT count(*) FROM hub.core_review))",
        (NOW, REVIEWS_COMPARED),
    )
    owner.execute("ANALYZE " + ", ".join(SEEDED))


SLOWEST: dict[str, float] = {}
"""The slowest call of each measured statement in ms, printed at the end (hub-call-inventory/F-PR2110.md cites them)."""


def _each_call(label: str, call: Callable[[], object]) -> None:
    call()  # the first call warms the plan cache, as the job's first pass does
    for index in range(CALLS):
        started = time.perf_counter()
        call()
        took = time.perf_counter() - started
        assert took <= BOUND, f"{label} call {index} took {took * 1000:.1f} ms (ADR-1191)"
        SLOWEST[label] = max(SLOWEST.get(label, 0.0), took * 1000)


def _name(module: ModuleType, statement: str) -> str:
    """`<module>.<CONSTANT>` of a statement, as the record names it."""
    found = [name for name, value in vars(module).items() if name.isupper() and value == statement]
    return f"{module.__name__.rsplit('.', 1)[-1]}.{found[0]}"


def _plan(connection: psycopg.Connection[Any], statement: str, params: tuple[Any, ...]) -> str:
    rows = connection.execute("EXPLAIN " + statement, params).fetchall()
    return " ".join(str(row[0]) for row in rows)


def _uses(connection: psycopg.Connection[Any], statement: str, params: tuple[Any, ...], *indexes: str) -> None:
    plan = _plan(connection, statement, params)
    for index in indexes:
        assert index in plan, (index, plan)
    assert "Seq Scan" not in plan, plan


@pytest.mark.timing
def test_every_statement_of_the_mirror_stays_within_100_ms(
    writer: psycopg.Connection[Any], owner: psycopg.Connection[Any], migrated_db: HubDatabase
) -> None:
    _seed(owner)
    quiet(migrated_db, *SEEDED)
    _projector(writer)
    _store(writer)
    _compare(writer)
    _figures(writer)
    _projections(writer)
    for label, slowest in sorted(SLOWEST.items(), key=lambda item: -item[1]):
        print(f"slowest {slowest:6.1f} ms  {label}")
    for label, plan in PLANS.items():
        print(f"plan {label}: {plan}")


MIDDLE = PULLS // 2
COMMENT = MIDDLE * 100 + 1
"""The first comment of the pull request in the middle, an A38 record (every tenth comment is one)."""


def _projector(writer: psycopg.Connection[Any]) -> None:
    """The projector's own statements: its lock, the next delivery by the primary key, the count and the position."""
    assert set(projector.STATEMENTS) == {projector.LOCK, projector.NEXT, projector.ADVANCE, projector.COUNT}
    _uses(writer, projector.NEXT, (), "github_delivery_raw_pkey", "gh_position_pkey", "github_hook_pkey")
    _uses(writer, projector.ADVANCE, (RAW, NOW, RAW), "gh_position_pkey")
    _uses(writer, projector.COUNT, (NOW.date(), "projected", "pull_request", 1), "gh_count_pkey")
    with writer.transaction(force_rollback=True):
        _each_call("projector.LOCK", lambda: writer.execute(projector.LOCK).fetchone())
        _each_call("projector.NEXT", lambda: writer.execute(projector.NEXT).fetchone())
        _each_call("projector.ADVANCE", lambda: writer.execute(projector.ADVANCE, (RAW - 50, NOW, RAW - 50)))
        _each_call("projector.COUNT", lambda: projector.count(writer, "projected", "pull_request", NOW))


def _store(writer: psycopg.Connection[Any]) -> None:
    """The facts' reads and writes, each by GitHub's identifier."""
    middle, comment = MIDDLE, COMMENT
    digest = b"\x01" * 32
    later = NOW + timedelta(days=1)
    finds: dict[str, tuple[tuple[Any, ...], str]] = {
        store.FIND_REPO: ((REPOS // 2,), "gh_repo_pkey"),
        store.FIND_PULL: ((middle,), "gh_pull_pkey"),
        store.FIND_LABEL: ((1200,), "gh_label_pkey"),
        store.FIND_COMMENT: ((comment,), "gh_comment_pkey"),
        store.END_REVIEW: ((1, NOW, NOW, comment), "gh_a38_review_pkey"),
        store.CLOSE: ((NOW, 2, "pull", REASONS_EVERY * 7), "gh_sync_reason_open"),
        store.FIND_OPEN: (("pull", REASONS_EVERY * 7), "gh_sync_reason_open"),
    }
    for statement, (params, index) in finds.items():
        _uses(writer, statement, params, index)
    repo = (
        REPOS // 2,
        70,
        "invented-org",
        "invented-org/repo-25",
        False,
        False,
        False,
        "main",
        False,
        digest,
        2,
        later,
        NOW,
    )
    pull: tuple[Any, ...] = (
        middle,
        25,
        1000,
        "open",
        False,
        True,
        5,
        "dev-one",
        "feature",
        "a" * 40,
        None,
        "develop",
        "b" * 40,
        [1],
        ["ci"],
        NOW,
        None,
        None,
        None,
        None,
        False,
        None,
        [],
        2,
        digest,
        digest,
        2,
        later,
        NOW,
    )
    label = (1200, 1, "renamed", "00ff00", False, digest, 2, NOW)
    comment_row = (comment, 25, 500, "pull", 5, "dev-one", NOW, False, 2, digest, digest, 2, later, NOW)
    review = (comment, 25, 500, 2, "c" * 40, "defects", 2, "model-1", True, "reviewer", NOW, 2, later, NOW)
    event = (UUID(int=1), middle, 25, 500, "closed", later, 5, "dev-one", None, 2, NOW)
    labels = (25, 2, NOW, [9001, 9002], ["new-a", "new-b"], ["00ff00", None], [digest, digest])
    writes: dict[str, tuple[tuple[Any, ...], str]] = {
        store.WRITE_REPO: (repo, "gh_repo_pkey"),
        store.WRITE_PULL: (pull, "gh_pull_pkey"),
        store.WRITE_LABEL: (label, "gh_label_pkey"),
        store.WRITE_COMMENT: (comment_row, "gh_comment_pkey"),
        store.WRITE_REVIEW: (review, "gh_a38_review_pkey"),
        store.ADD_EVENT: (event, "gh_pull_event_once"),
        store.ADD_LABELS: (labels, "gh_label_pkey"),
    }
    for statement, (params, index) in writes.items():
        assert f"Conflict Arbiter Indexes: {index}" in _plan(writer, statement, params), statement
    assert set(store.STATEMENTS) == {*finds, *writes, store.OPEN, store.RECORD}
    with writer.transaction(force_rollback=True):
        for statement, (params, _index) in {**finds, **writes}.items():
            _each_call(_name(store, statement), functools.partial(writer.execute, statement, params))
        counter = iter(range(3, 10_000))
        _each_call(
            "store.OPEN",
            lambda: writer.execute(store.OPEN, (UUID(int=next(counter)), "pull", middle, 25, "tie", None, 2, NOW)),
        )
        _each_call(
            "store.RECORD",
            lambda: writer.execute(
                store.RECORD, (UUID(int=next(counter)), None, 25, "unreadable", None, 2, NOW, NOW, 2)
            ),
        )
        _each_call(
            "store.record_reason", lambda: store.record_reason(writer, store.Subject("delivery"), "failed", 2, NOW)
        )


def _compare(writer: psycopg.Connection[Any]) -> None:
    """The comparison: a page of each table by its primary key, the stored results and the changed ones."""
    _uses(
        writer,
        compare.PULLS,
        (compare.FIRST, compare.PAGE),
        "core_pull_pkey",
        "gh_repo_full_name",
        "gh_pull_repository_id_number_key",
    )
    _uses(writer, compare.REVIEWS, (compare.FIRST, compare.PAGE), "core_review_pkey", "gh_a38_review_pkey")
    rows = writer.execute(compare.PULLS, (compare.FIRST, compare.PAGE)).fetchall()
    assert len(rows) == compare.PAGE
    assert all(row[9] for row in rows)
    ids = [row[0] for row in rows]
    _uses(writer, compare.STORED, (ids,), "gh_compare_pkey")
    _uses(writer, compare.POSITION, ("compare_pull",), "gh_position_pkey")
    _uses(writer, compare.MOVE, (None, NOW, "compare_pull"), "gh_position_pkey")
    page = (compare.FIRST, compare.PAGE)
    with writer.transaction(force_rollback=True):
        _each_call("compare.PULLS", lambda: writer.execute(compare.PULLS, page).fetchall())
        _each_call("compare.REVIEWS", lambda: writer.execute(compare.REVIEWS, page).fetchall())
        _each_call("compare.STORED", lambda: writer.execute(compare.STORED, (ids,)).fetchall())
        _each_call("compare.POSITION", lambda: writer.execute(compare.POSITION, ("compare_pull",)).fetchone())
        _each_call("compare.MOVE", lambda: writer.execute(compare.MOVE, (None, NOW, "compare_pull")))
        written = ("pull", NOW, ids, ["mirror_behind"] * len(ids), ["draft"] * len(ids))
        _each_call("compare.WRITE", lambda: writer.execute(compare.WRITE, written))
        _each_call("compare.LOCK", lambda: writer.execute(compare.LOCK).fetchone())
        found = (NOW.date(), "pull", ["mirror_behind", "not_projected", "tie"], [3, 2, 1])
        _each_call("compare.COUNT", lambda: writer.execute(compare.COUNT, found))
        _each_call("compare.compare_page pull", lambda: compare.compare_page(writer, "pull", NOW))
        _each_call("compare.compare_page review", lambda: compare.compare_page(writer, "review", NOW))
    assert set(compare.STATEMENTS) == {
        compare.LOCK,
        compare.PULLS,
        compare.REVIEWS,
        compare.STORED,
        compare.WRITE,
        compare.COUNT,
        compare.POSITION,
        compare.MOVE,
    }


PLANS: dict[str, str] = {}
"""The plans of the two statements that read more than an index range (module docstring), printed at the end."""


def _figures(writer: psycopg.Connection[Any]) -> None:
    """The figures of the textfile."""
    _uses(writer, figures.POSITION, (), "gh_position_pkey", "github_delivery_raw_pkey")
    _uses(writer, figures.REASONS, (), "gh_sync_reason_open")
    PLANS["figures.COUNTS"] = _plan(writer, figures.COUNTS, ())
    PLANS["figures.DIFFERENCES"] = _plan(writer, figures.DIFFERENCES, ())
    assert "gh_count" in PLANS["figures.COUNTS"]
    assert "gh_compare" in PLANS["figures.DIFFERENCES"]
    found = figures.measure(writer, NOW)
    assert (found.behind, len(found.deliveries)) == (100, 80)
    assert sum(count for _subject, _cause, count in found.differences) == PULLS + REVIEWS_COMPARED
    assert sum(count for _kind, _cause, count in found.reasons) == REASONS // REASONS_EVERY
    for statement in figures.STATEMENTS:
        _each_call(_name(figures, statement), functools.partial(writer.execute, statement))
    _each_call("figures.measure", lambda: figures.measure(writer, NOW))


def _projections(writer: psycopg.Connection[Any]) -> None:
    """The rebuilder's own statements: a page of stored deliveries and a batch of each table it empties."""
    assert set(projections.STATEMENTS) == {*projections.CLEAR.values(), projections.PAGE}
    _uses(writer, projections.PAGE, (RAW - 300, projections.PAGE_ROWS), "github_delivery_raw_pkey", "github_hook_pkey")
    with writer.transaction(force_rollback=True):
        _each_call(
            "projections.PAGE", lambda: writer.execute(projections.PAGE, (RAW - 300, projections.PAGE_ROWS)).fetchall()
        )
        for table, statement in projections.CLEAR.items():
            _uses(writer, statement, (projections.BATCH,), f"{table}_pkey")
            batch = functools.partial(writer.execute, statement, (projections.BATCH,))
            _each_call(f"projections.CLEAR {table}", batch)
