"""U-HUB-ghmirror (timing, ADR-1191): every statement of the mirror's projector, of its comparison, of its figures and
of its rebuilder stays within the maximum on each single call, on a real PostgreSQL, at the volume plan section 9 names
- 50 repositories and 50 000 pull requests.

The jobs run outside every request, but each of their statements holds rows a request may need, so each one is bounded
like a request's (ADR-1191 section 3, plan section 9: "every statement of the projector ... is timed as a job's
statement"). Seeded: `KNOWN_REPOS` repositories, `REPOS` of them with `PULLS` pull requests (`EVENTS` actions and
`COMMENTS` comments each, every tenth comment an A38 record), `RAW` stored deliveries (more than a day at the measured
peak of 6 417 an hour), `REASONS` reasons of which every `REASONS_EVERY`th is open, a year of
counts, the pull reader's rows of the same pull requests and their review records, and the comparison's results of
both subjects: 1 000 000 rows of `hub.gh_compare` that differ - until the import of S3c nearly every row is
`not_projected` -, with the running totals of all three (`agent_hub.ghmirror.totals`).
Measured: every statement of `store.STATEMENTS`, `projector.STATEMENTS`, `compare.STATEMENTS`, `figures.STATEMENTS`,
`rebuild.STATEMENTS` and `totals.STATEMENTS`, each call, never an average; every statement of a check of the totals at
this volume; and every step of a rebuild by the projector, with bodies of the sizes GitHub sends. The plan of each
reads by its index or key; the one table a plan may read whole is `hub.gh_total`, which holds at most
`totals.ROWS_MAX` rows whatever the counted tables hold (asserted). Each timed call of a write changes at least one row
(`_each_change`): a write that changes a row once - a reason closed, a record ended, an event inserted, a position
moved - takes a row of its own on each call, prepared before the timer starts.

The timed tests run only in a measuring run of the response times (ADR-3753). What the statements read is judged in
every test run by `test_the_mirror_s_statements_read_by_their_indexes`, on the small volume `SMALL`: the same
assertions about the plans and the figures (`_projector_plans`, `_store_plans`, `_compare_plans`, `_figures_plans`,
`_rebuild_plans`), with the planner's normal settings and without a clock, and the rows a page reads (`_page_rows`).
Both only name `projector.LOCK`, `store.RECORD`, `compare.LOCK`, `compare.WRITE` and
`rebuild.REQUEST` and look at no plan of them; the batches of the checks and the reviews are judged in their own files.
"""

from __future__ import annotations

import functools
import json
import re
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, timedelta
from types import ModuleType
from typing import Any
from uuid import UUID

import psycopg
import pytest

from agent_doubles.github import webhooks as gh
from agent_hub.ghmirror import cli, compare, figures, projector, rebuild, store, totals
from agent_hub.http import maximum
from tests.platform.hub.conftest import FIXED_NOW, HubDatabase
from tests.platform.hub.ghmirror.support import Sent, deliver, double, pull, retotal
from tests.platform.hub.quiet import quiet

BOUND = maximum.DEFAULT_SECONDS
CALLS = 20
REPOS = 50
KNOWN_REPOS = 2_000
"""The repositories the mirror holds: the 50 with pull requests and every other one of the hooked owners whose
deliveries the hub stores (O-2, decided yes by the owner on 2026-12-23: the mirror projects every repository it
receives)."""
PULLS = 50_000
EVENTS = 6
COMMENTS = 6
RAW = 160_000
REASONS = 300_000
REASONS_EVERY = 10
"""Every tenth reason is open (30,000), the others closed by a newer fact of their object."""
DAYS = 365
REVIEWS_COMPARED = 950_000
"""Results of the review records' comparison; with the 50 000 pull requests 1 000 000 rows of `hub.gh_compare`, every
one a difference: the figures read none of them (`agent_hub.ghmirror.totals`)."""
OWNER = "invented-org"
"""The owner whose hook spoke for every seeded row of the pull requests (ADR-2032 S3b)."""
OTHER_OWNERS = 3
"""Other owners whose hooks named every repository as well, each a row of its own (`store.OTHERS` reads them)."""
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
    "hub.gh_total",
    "hub.github_delivery_raw",
    "hub.core_repo",
    "hub.core_pull",
    "hub.core_review",
)


@dataclass(frozen=True)
class Volume:
    """How many rows `_seed` writes of what grows with the data."""

    known_repos: int
    pulls: int
    raw: int
    reasons: int
    reviews_compared: int


FULL = Volume(KNOWN_REPOS, PULLS, RAW, REASONS, REVIEWS_COMPARED)
"""The volume the timed tests measure at (module docstring)."""
SMALL = Volume(known_repos=2_000, pulls=10_000, raw=20_000, reasons=200_000, reviews_compared=50_000)
"""The volume of the test every run executes: enough rows that PostgreSQL chooses every index with its normal settings,
and more of each table read in pages than a page holds (`_page_rows`). With 20,000 results of the comparison it reads
them whole to find the 200 of a page, and with 10,000 open reasons it reads and sorts them all for a page of 5,000."""
SHA = "lpad(to_hex(n), 40, '0')"
DIGEST = "sha256(n::text::bytea)"


def _seed(owner: psycopg.Connection[Any], *, raw: bool = True, volume: Volume = FULL) -> None:
    """The volume of the module docstring, or another `volume`; `raw` False leaves out the stored deliveries, for a test
    that seeds its own (the route's timing test of `tests/platform/hub/monitoring/test_delivery_ledger_timing.py`)."""
    per = volume.pulls // REPOS
    owner.execute(
        "INSERT INTO hub.gh_repo (id, owner, owner_id, owner_login, full_name, private, fork, archived, default_ref,"
        " fact_digest, seq, as_of, written_at, source) SELECT n, %s, 70, 'invented-org', 'invented-org/repo-' || n,"
        f" false, false, false, 'main', {DIGEST}, 1, %s, %s, 'delivery' FROM generate_series(1, %s) n",
        (OWNER, NOW, NOW, volume.known_repos),
    )
    owner.execute(  # the same repositories as other owners' hooks named them (ADR-2032 S3b): rows of their own
        "INSERT INTO hub.gh_repo (id, owner, owner_id, owner_login, full_name, private, fork, archived, default_ref,"
        " fact_digest, seq, as_of, written_at, source) SELECT n, 'other-' || o, 80 + o, 'other-' || o,"
        f" 'other-' || o || '/repo-' || n, false, false, false, 'main', {DIGEST}, 1, %s, %s, 'delivery'"
        " FROM generate_series(1, %s) n, generate_series(1, %s) o",
        (NOW, NOW, volume.known_repos, OTHER_OWNERS),
    )
    owner.execute(
        "INSERT INTO hub.gh_pull (id, owner, repository_id, number, state, merged, draft, author_id, author_login,"
        " head_ref, head_sha, base_ref, base_sha, label_ids, labels, created_at, auto_merge, declared_switches,"
        " text_seq, text_digest, fact_digest, seq, as_of, written_at, source)"
        " SELECT n, %s, (n - 1) / %s + 1, (n - 1) %% %s + 1, CASE WHEN n %% 20 = 0 THEN 'open' ELSE 'closed' END,"
        f" n %% 20 <> 0, false, 5, 'dev-one', 'feature-' || n, {SHA}, 'develop', {SHA}, '{{1,2}}', '{{ci,ready}}',"
        f" %s, false, '{{}}', 1, {DIGEST}, {DIGEST}, 1, %s, %s, 'delivery' FROM generate_series(1, %s) n",
        (OWNER, per, per, NOW, NOW, NOW, volume.pulls),
    )
    owner.execute(
        "INSERT INTO hub.gh_pull_event (id, pull_id, owner, repository_id, number, action, at, actor_id, actor_login,"
        " seq, written_at, source) SELECT gen_random_uuid(), n, %s, (n - 1) / %s + 1, (n - 1) %% %s + 1, 'labeled',"
        " %s::timestamptz + k * interval '1 second', 5, 'dev-one', 1, %s, 'delivery'"
        " FROM generate_series(1, %s) n, generate_series(1, %s) k",
        (OWNER, per, per, NOW, NOW, volume.pulls, EVENTS),
    )
    owner.execute(
        "INSERT INTO hub.gh_label (id, owner, repository_id, name, fact_digest, seq, written_at, source)"
        f" SELECT n, %s, n %% {REPOS} + 1, 'label-' || n, {DIGEST}, 1, %s, 'delivery' FROM generate_series(1, 2500) n",
        (OWNER, NOW),
    )
    owner.execute(
        "INSERT INTO hub.gh_comment (id, owner, repository_id, number, target, author_id, created_at, text_seq,"
        " text_digest, fact_digest, seq, as_of, written_at, source) SELECT n, %s, (p - 1) / %s + 1, (p - 1) %% %s + 1,"
        f" 'pull', 5, %s, 1, {DIGEST}, {DIGEST}, 1, %s, %s, 'delivery'"
        " FROM generate_series(1, %s) p, LATERAL (SELECT p * 100 + k AS n FROM generate_series(1, %s) k) c",
        (OWNER, per, per, NOW, NOW, NOW, volume.pulls, COMMENTS),
    )
    owner.execute(
        "INSERT INTO hub.gh_a38_review (id, owner, repository_id, number, run, head_sha, outcome, defects,"
        " author_login, at, seq, as_of, written_at, source) SELECT id, owner, repository_id, number, 1,"
        " lpad(to_hex(id), 40, '0'), 'no_defect', 0, 'reviewer', created_at, 1, as_of, written_at, 'delivery'"
        " FROM hub.gh_comment WHERE id %% %s = 1",
        (10,),
    )
    owner.execute(
        "INSERT INTO hub.gh_sync_reason (id, kind, object_id, repository_id, owner, cause, seq, opened_at, closed_at,"
        " closed_seq) SELECT gen_random_uuid(), 'pull', n, 1, %s, 'tie', 1, %s,"
        " CASE WHEN n %% %s = 0 THEN NULL ELSE %s END, CASE WHEN n %% %s = 0 THEN NULL ELSE 2 END"
        " FROM generate_series(1, %s) n",
        (OWNER, NOW, REASONS_EVERY, NOW, REASONS_EVERY, volume.reasons),
    )
    owner.execute(
        "INSERT INTO hub.gh_count (day, outcome, name, count) SELECT %s::date - d, o, 'event_' || e, 7"
        " FROM generate_series(0, %s) d, unnest(ARRAY['projected', 'skipped']) o, generate_series(1, 40) e",
        (NOW, DAYS - 1),
    )
    if raw:
        owner.execute(
            "INSERT INTO hub.github_delivery_raw (seq, delivery_id, hook_id, event, owner, headers, body, size, digest,"
            " received_at) SELECT n, 'delivery-' || n, %s, 'pull_request', %s, '{}', '{}'::bytea, 2,"
            " sha256('{}'::bytea), %s::timestamptz - (%s - n) * interval '500 milliseconds'"
            " FROM generate_series(1, %s) n",
            (ORG, OWNER, NOW, volume.raw, volume.raw),
        )
    owner.execute("UPDATE hub.gh_position SET seq = %s WHERE name = 'projector'", (volume.raw - 100,))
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
        (ORG, per, per, NOW, NOW, NOW, volume.pulls),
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
        (NOW, volume.reviews_compared),
    )
    retotal(owner)  # the counted tables seeded directly: their running totals as their statements would have moved them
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


def _each_change(
    label: str, connection: psycopg.Connection[Any], statement: str, params_of: Callable[[int], Any]
) -> None:
    """`_each_call` of a write: each call takes the parameters `params_of` makes for its index - with the row it
    changes, prepared before the timer starts - and changes at least one row, so no timed call is a write that finds
    nothing left to do (a row its call before already closed, ended, inserted or moved)."""
    for index in range(CALLS + 1):
        params = params_of(index)
        started = time.perf_counter()
        changed = connection.execute(statement, params).rowcount
        took = time.perf_counter() - started
        assert changed >= 1, f"{label} call {index} changed no row"
        if index:  # the first call warms the plan cache, as the job's first pass does
            assert took <= BOUND, f"{label} call {index} took {took * 1000:.1f} ms (ADR-1191)"
            SLOWEST[label] = max(SLOWEST.get(label, 0.0), took * 1000)


def _advanced(index: int) -> tuple[Any, ...]:
    """The parameters of `projector.ADVANCE` for call `index` of `_each_change`: a position behind the one before."""
    seq = RAW - 50 + index
    return (seq, NOW, seq, seq)


def _name(module: ModuleType, statement: str) -> str:
    """`<module>.<CONSTANT>` of a statement, as the record names it."""
    found = [name for name, value in vars(module).items() if name.isupper() and value == statement]
    return f"{module.__name__.rsplit('.', 1)[-1]}.{found[0]}"


def _plan_lines(connection: psycopg.Connection[Any], statement: str, params: Any) -> list[str]:
    return [str(row[0]) for row in connection.execute("EXPLAIN " + statement, params).fetchall()]


def _plan(connection: psycopg.Connection[Any], statement: str, params: Any) -> str:
    return " ".join(_plan_lines(connection, statement, params))


BOUNDED = "gh_total"
"""The one table a plan may read whole: at most `totals.ROWS_MAX` rows (`_bounded_rows`)."""


def _uses(connection: psycopg.Connection[Any], statement: str, params: Any, *indexes: str) -> None:
    """The plan of `statement` names each index, every scan by one of them enters it by its first column (the scan's
    `Index Cond`) and so walks no index whole, and it reads no table whole but `hub.gh_total`. A statement without a
    `WHERE` has nothing to enter an index by: its scan stands directly under a `Limit`, which ends it after the first
    rows in the index's order (the newest stored delivery, `agent_hub.deliveryledger.store.NEWEST_DELIVERY`)."""
    lines = _plan_lines(connection, statement, params)
    plan = " ".join(lines)
    unconditional = "WHERE" not in statement
    for index in indexes:
        assert index in plan, (index, plan)
        [(first,)] = connection.execute(
            "SELECT pg_catalog.pg_get_indexdef(('hub.' || %s)::regclass, 1, true)", (index,)
        ).fetchall()
        for above, line, below in zip(["", *lines[:-1]], lines, [*lines[1:], ""], strict=True):
            if re.search(rf"(using|Index Scan on) {index}\b", line):
                if unconditional and re.match(r"\W*Limit\b", above):
                    continue
                assert re.search(rf"Index Cond: .*\b{first}\b", below), (index, first, plan)
    assert set(re.findall(r"Seq Scan on (\w+)", plan)) <= {BOUNDED}, plan


def _bounded_rows(connection: psycopg.Connection[Any]) -> int:
    """The rows of `hub.gh_total`: at most `totals.ROWS_MAX`, whatever the counted tables hold."""
    found = connection.execute("SELECT count(*) FROM hub.gh_total").fetchone()
    assert found is not None
    rows = int(found[0])
    assert rows <= totals.ROWS_MAX, rows
    return rows


def test_the_mirror_s_statements_read_by_their_indexes(
    writer: psycopg.Connection[Any], owner: psycopg.Connection[Any]
) -> None:
    """The statements of the projector, the facts, the comparison, the figures, the totals and the rebuild, but the
    five the module docstring names, find their rows by the index named for them and enter it by its first column, an
    upsert decides its conflict by its key, and no plan reads a table whole but the bounded `hub.gh_total`; the figures
    are read from the totals and equal what the rows hold, and a page reads no row beyond its limit. Every plan is
    PostgreSQL's own choice: no planner setting is changed."""
    _seed(owner, volume=SMALL)
    _projector_plans(writer)
    _store_plans(writer)
    _compare_plans(writer)
    _figures_plans(writer, SMALL)
    _rebuild_plans(writer)
    _page_rows(writer)


def _rows_read(plan: dict[str, Any], table: str) -> int:
    """The rows every scan of `hub.<table>` below `plan` read, also those a filter removed."""
    read = 0
    if plan.get("Relation Name") == table and plan["Node Type"] != "ModifyTable":
        removed = plan.get("Rows Removed by Filter", 0) + plan.get("Rows Removed by Index Recheck", 0)
        read = round((plan["Actual Rows"] + removed) * plan["Actual Loops"])
    return read + sum(_rows_read(part, table) for part in plan.get("Plans", ()))


def _page_rows(writer: psycopg.Connection[Any]) -> None:
    """The first page of each table read in pages, run with `EXPLAIN (ANALYZE)`, reads exactly its limit of rows, and a
    batch of the clearing twice its limit: the keys of the batch and the rows it deletes. A plan that reads a whole
    index and sorts it enters the index as well (`_uses`), so only the rows tell the two apart."""
    pages: list[tuple[str, Any, str, int]] = [
        (compare.PULLS, (compare.FIRST, compare.PAGE), "core_pull", compare.PAGE),
        (compare.REVIEWS, COMPARE_REVIEWS, "core_review", compare.PAGE),
        (totals.COUNTS, (date(1, 1, 1), "", "", totals.PAGE), "gh_count", totals.PAGE),
        (totals.COMPARED, (compare.FIRST, totals.PAGE), "gh_compare", totals.PAGE),
        (totals.OPEN_REASONS, (UUID(int=0), totals.PAGE), "gh_sync_reason", totals.PAGE),
    ]
    pages += [
        (statement, rebuild.clear_params(rebuild.START_KEY, rebuild.BATCH), table, 2 * rebuild.BATCH)
        for table, statement in rebuild.CLEAR.items()
        if table not in rebuild.CHECK_TABLES | rebuild.REVIEW_TABLES
    ]
    for statement, params, table, rows in pages:
        with writer.transaction(force_rollback=True):
            [(explained,)] = writer.execute("EXPLAIN (ANALYZE, FORMAT JSON) " + statement, params).fetchall()
        assert _rows_read(explained[0]["Plan"], table) == rows, (table, explained)


@pytest.mark.timing
def test_every_statement_of_the_mirror_stays_within_the_maximum(
    writer: psycopg.Connection[Any], owner: psycopg.Connection[Any], migrated_db: HubDatabase
) -> None:
    _seed(owner)
    quiet(migrated_db, *SEEDED)
    _projector(writer)
    _store(writer)
    _compare(writer)
    _figures(writer)
    _held_by_pages(writer, migrated_db)
    _rebuild(writer, migrated_db)
    for label, slowest in sorted(SLOWEST.items(), key=lambda item: -item[1]):
        print(f"slowest {slowest:6.1f} ms  {label}")
    print(
        f"clearing with a held snapshot: {CLEARING['steps']:.0f} steps, slowest {CLEARING['slowest']:.1f} ms,"
        f" all {CLEARING['total']:.0f} ms"
    )
    print(
        f"check of the totals: {CHECK['statements']:.0f} statements, slowest {CHECK['slowest']:.1f} ms,"
        f" all {CHECK['total']:.0f} ms"
    )
    for label, plan in PLANS.items():
        print(f"plan {label}: {plan}")


MIDDLE = PULLS // 2
COMMENT = MIDDLE * 100 + 1
"""The first comment of the pull request in the middle, an A38 record (every tenth comment is one)."""


def _projector_plans(writer: psycopg.Connection[Any]) -> None:
    """The projector's own statements: its state, the next delivery by the primary key, the count and the position; its
    lock is only named."""
    assert set(projector.STATEMENTS) == {
        projector.LOCK,
        projector.STATE,
        projector.NEXT,
        projector.ADVANCE,
        projector.COUNT,
    }
    _uses(writer, projector.STATE, (), "gh_position_pkey")
    _uses(writer, projector.NEXT, (RAW - 100,), "github_delivery_raw_pkey")
    _uses(writer, projector.ADVANCE, (RAW, NOW, RAW, RAW), "gh_position_pkey")
    counted = projector.count_params("projected", "pull_request", NOW)
    _uses(writer, projector.COUNT, counted, "gh_count_pkey", "gh_total_pkey")


def _projector(writer: psycopg.Connection[Any]) -> None:
    """The plans of the projector's own statements, and each of them timed."""
    _projector_plans(writer)
    with writer.transaction(force_rollback=True):
        _each_call("projector.LOCK", lambda: writer.execute(projector.LOCK).fetchone())
        _each_call("projector.STATE", lambda: writer.execute(projector.STATE).fetchone())
        _each_call("projector.NEXT", lambda: writer.execute(projector.NEXT, (RAW - 100,)).fetchone())
        _each_change("projector.ADVANCE", writer, projector.ADVANCE, _advanced)
        _each_call("projector.COUNT", lambda: projector.count(writer, "projected", "pull_request", NOW))


def _superseded(object_id: int, seq: int) -> dict[str, Any]:
    """The parameters of `store.SUPERSEDE` for a later failing delivery `seq` of a pull request whose `tie` is open."""
    return {
        "id": UUID(int=seq),
        "now": NOW,
        "seq": seq,
        "kind": "pull",
        "object": object_id,
        "repository": 1,
        "owner": OWNER,
        "cause": "tie",
        "detail": None,
        "head": None,
    }


def _moved(repository: int) -> dict[str, Any]:
    """The parameters of `store.MOVED` for the rows of the other owners of one repository (ADR-2032 S3b) and the
    reason without an owner of an ID more owners hold than one step decides (`store.MOVED_MAX`)."""
    owners: list[str | None] = [f"other-{number}" for number in range(1, OTHER_OWNERS + 1)]
    owners.append(None)
    return {
        "object": repository,
        "seq": 2,
        "now": NOW,
        "ids": [UUID(int=repository * 100 + index) for index in range(len(owners))],
        "owners": owners,
    }


Planned = dict[str, tuple[tuple[Any, ...], str]]
"""Statements, each with its parameters and the index its plan must name."""


def _store_plans(writer: psycopg.Connection[Any]) -> tuple[Planned, Planned]:
    """The facts' reads and writes, each by GitHub's identifier: those found by an index, and the upserts with the
    index that decides their conflict; `store.RECORD`, an insert alone, is only named."""
    middle, comment = MIDDLE, COMMENT
    digest = b"\x01" * 32
    later = NOW + timedelta(days=1)
    finds: Planned = {
        store.FIND_REPO: ((REPOS // 2, OWNER), "gh_repo_pkey"),
        store.OTHERS: ((REPOS // 2, OWNER, store.MOVED_MAX + 1), "gh_repo_newest"),
        store.FIND_PULL: ((middle, OWNER), "gh_pull_pkey"),
        store.FIND_LABEL: ((1200, OWNER), "gh_label_pkey"),
        store.FIND_COMMENT: ((comment, OWNER), "gh_comment_pkey"),
        store.END_REVIEW: ((1, NOW, NOW, comment, OWNER), "gh_a38_review_pkey"),
        store.CLOSE: ((NOW, 2, "pull", REASONS_EVERY * 7, OWNER), "gh_sync_reason_open"),
        store.FIND_OPEN: (("pull", REASONS_EVERY * 7, OWNER), "gh_sync_reason_open"),
        store.REPAIR: (
            (NOW, 2, "pull", REASONS_EVERY * 7, OWNER, list(store.REPAIRED), 2),
            "gh_sync_reason_open",
        ),
        store.REPAIR_OWN: (
            (NOW, 2, "pull", REASONS_EVERY * 7, OWNER, list(store.REPAIRED), 2),
            "gh_sync_reason_open",
        ),
    }
    for statement, (params, index) in finds.items():
        _uses(writer, statement, params, index)
    # the move of the reasons' totals in the same statement
    for statement in (store.CLOSE, store.REPAIR, store.REPAIR_OWN):
        _uses(writer, statement, finds[statement][0], "gh_total_pkey")
    opened = (UUID(int=2), "pull", MIDDLE, 25, OWNER, "tie", None, 2, NOW, None)
    _uses(writer, store.OPEN, opened, "gh_total_pkey")
    _uses(writer, store.SUPERSEDE, _superseded(REASONS_EVERY * 7, 10**9), "gh_sync_reason_open", "gh_total_pkey")
    _uses(writer, store.MOVED, _moved(REASONS_EVERY * 7), "gh_sync_reason_open", "gh_total_pkey")
    repo = (
        REPOS // 2,
        OWNER,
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
        OWNER,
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
    label = (1200, OWNER, 1, "renamed", "00ff00", False, digest, 2, NOW)
    comment_row = (comment, OWNER, 25, 500, "pull", 5, "dev-one", NOW, False, 2, digest, digest, 2, later, NOW)
    review = (comment, OWNER, 25, 500, 2, "c" * 40, "defects", 2, "model-1", True, "reviewer", NOW, 2, later, NOW)
    event = (UUID(int=1), middle, OWNER, 25, 500, "closed", later, 5, "dev-one", None, 2, NOW)
    labels = (OWNER, 25, 2, NOW, [9001, 9002], ["new-a", "new-b"], ["00ff00", None], [digest, digest])
    writes: Planned = {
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
    assert set(store.STATEMENTS) == {*finds, *writes, *_changes(writer)}
    return finds, writes


def _store(writer: psycopg.Connection[Any]) -> None:
    """The plans of the facts' reads and writes, and each of them timed."""
    finds, writes = _store_plans(writer)
    changes = _changes(writer)
    with writer.transaction(force_rollback=True):
        for statement, (params, _index) in finds.items():
            if statement not in changes:  # a read: each call reads the same row
                _each_call(_name(store, statement), functools.partial(writer.execute, statement, params))
        for statement, (params, _index) in writes.items():
            if statement not in changes:  # an upsert that writes its row again on each call
                _each_change(_name(store, statement), writer, statement, _fixed(params))
        for statement, params_of in changes.items():
            _each_change(_name(store, statement), writer, statement, params_of)
        _each_call(
            "store.record_reason", lambda: store.record_reason(writer, store.Subject("delivery"), "failed", 2, NOW)
        )


def _fixed(params: tuple[Any, ...]) -> Callable[[int], tuple[Any, ...]]:
    """The same parameters for every call of `_each_change`: an upsert that writes its row again on each call."""
    return lambda _index: params


def _changes(writer: psycopg.Connection[Any]) -> dict[str, Callable[[int], Any]]:
    """The writes of `store.STATEMENTS` that change a row once - a reason closed, opened, superseded or marked, a
    record ended, an event or a label inserted -, each with the parameters of a row of its own per call
    (`_each_change`)."""
    return {
        # an open `tie` of the seeded reasons (every `REASONS_EVERY`th), of another pull request on each call
        store.CLOSE: lambda index: (NOW, 2, "pull", REASONS_EVERY * (100 + index), OWNER),
        store.REPAIR: functools.partial(_failing, writer),
        store.REPAIR_OWN: functools.partial(_failing_own, writer),
        # the A38 record of the first comment of another seeded pull request on each call
        store.END_REVIEW: lambda index: (2, NOW, NOW, (MIDDLE + 1 + index) * 100 + 1, OWNER),
        store.ADD_EVENT: _event,
        store.ADD_LABELS: _labels,
        store.OPEN: lambda index: (UUID(int=20_000 + index), "pull", MIDDLE, 25, OWNER, "tie", None, 2, NOW, None),
        store.RECORD: _recorded,
        store.MOVED: lambda index: _moved(10 + index),  # a repository of its own on each call: its rows marked once
        # a later failing delivery of one object with an open `tie` on each call, which supersedes the one before
        store.SUPERSEDE: lambda index: _superseded(REASONS_EVERY * 7, 10**9 + index),
    }


def _failing(writer: psycopg.Connection[Any], index: int) -> tuple[Any, ...]:
    """`store.REPAIR` of call `index`: an object no seeded reason names gets an open `failed` reason of delivery 2 here,
    before the timer starts, and the timed call closes it as the replay of delivery 2 does."""
    object_id = REASONS + 1 + index
    writer.execute(store.OPEN, (UUID(int=30_000 + index), "pull", object_id, 1, OWNER, "failed", None, 2, NOW, None))
    return (NOW, 3, "pull", object_id, OWNER, list(store.REPAIRED), 2)


def _failing_own(writer: psycopg.Connection[Any], index: int) -> tuple[Any, ...]:
    """`store.REPAIR_OWN` of call `index`: as `_failing`, with an object and a reason of its own, which the timed call
    closes as the replay of delivery 2 does whose fact changes nothing."""
    object_id = REASONS + 1_000 + index
    writer.execute(store.OPEN, (UUID(int=50_000 + index), "pull", object_id, 1, OWNER, "failed", None, 2, NOW, None))
    return (NOW, 3, "pull", object_id, OWNER, list(store.REPAIRED), 2)


def _event(index: int) -> tuple[Any, ...]:
    """`store.ADD_EVENT` of call `index`: an action of a second of its own, so each call inserts its row."""
    at = NOW + timedelta(days=1, seconds=index)
    return (UUID(int=10_000 + index), MIDDLE, OWNER, 25, 500, "closed", at, 5, "dev-one", None, 2, NOW)


def _recorded(index: int) -> tuple[Any, ...]:
    """`store.RECORD` of call `index`: the closed record of a delivery of its own."""
    return (UUID(int=40_000 + index), None, 25, OWNER, "unreadable", None, 2, NOW, NOW, 2, None)


def _labels(index: int) -> tuple[Any, ...]:
    """`store.ADD_LABELS` of call `index`: two labels no call before inserted."""
    ids, digest = [100_000 + 2 * index, 100_001 + 2 * index], b"\x01" * 32
    return (OWNER, 25, 2, NOW, ids, ["new-a", "new-b"], ["00ff00", None], [digest, digest])


def _held_by_pages(writer: psycopg.Connection[Any], migrated_db: HubDatabase) -> None:
    """The projector's `ADVANCE` while pages of the comparison run beside it: a page share-locks the projector's row
    (`compare.POSITION`), so `ADVANCE` - and a rebuild's `START` - waits at most for the page in flight."""
    done = threading.Event()

    def pages() -> None:
        with migrated_db.connect(migrated_db.writer_role, autocommit=True) as other:
            for _ in range(CALLS):
                for subject in ("pull", "review"):
                    with other.transaction():
                        compare.compare_page(other, subject, NOW)
        done.set()

    thread = threading.Thread(target=pages)
    thread.start()
    advance = (RAW - 50, NOW, RAW - 50, RAW - 50)
    while not done.is_set():
        started = time.perf_counter()
        with writer.transaction(force_rollback=True):
            writer.execute(projector.ADVANCE, advance)
        took = time.perf_counter() - started
        assert took <= BOUND, f"projector.ADVANCE beside the comparison took {took * 1000:.1f} ms (ADR-1191)"
        SLOWEST["projector.ADVANCE beside pages"] = max(SLOWEST.get("projector.ADVANCE beside pages", 0.0), took * 1000)
    thread.join()


COMPARE_COUNT = {
    "day": NOW.date(),
    "subject": "pull",
    "found": ["mirror_behind", "not_projected", "tie"],
    "found_counts": [3, 2, 1],
    "figures": ["count", "count", "count", "difference", "difference"],
    "names": ["mirror_behind", "not_projected", "tie", "equal", "not_projected"],
    "counts": [3, 2, 1, 6, -6],
}
"""A page's `compare.COUNT`: three new differences counted and six rows moved from one cause to another."""


COMPARE_REVIEWS = (False, compare.FIRST, compare.PAGE)
"""The first page of the review records, the switch `records_decide` off."""


def _compare_plans(writer: psycopg.Connection[Any]) -> list[Any]:
    """The comparison: a page of each table by its primary key, the stored results, the position and the count; its lock
    and the write of the changed results are only named. The IDs of the first page of the pull requests."""
    _uses(
        writer,
        compare.PULLS,
        (compare.FIRST, compare.PAGE),
        "core_pull_pkey",
        "gh_repo_full_name",
        "gh_pull_repository_id_number_owner_key",
    )
    _uses(writer, compare.REVIEWS, COMPARE_REVIEWS, "core_review_pkey", "gh_a38_review_pkey")
    rows = writer.execute(compare.PULLS, (compare.FIRST, compare.PAGE)).fetchall()
    assert len(rows) == compare.PAGE
    assert all(row[9] for row in rows)
    ids = [row[0] for row in rows]
    _uses(writer, compare.STORED, (ids,), "gh_compare_pkey")
    _uses(writer, compare.POSITION, ("compare_pull",), "gh_position_pkey")
    _uses(writer, compare.MOVE, (None, NOW, "compare_pull"), "gh_position_pkey")
    _uses(writer, compare.COUNT, COMPARE_COUNT, "gh_count_pkey", "gh_total_pkey")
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
    return ids


def _compare(writer: psycopg.Connection[Any]) -> None:
    """The plans of the comparison's statements, and each of them timed."""
    ids = _compare_plans(writer)
    page = (compare.FIRST, compare.PAGE)
    with writer.transaction(force_rollback=True):
        _each_call("compare.PULLS", lambda: writer.execute(compare.PULLS, page).fetchall())
        _each_call("compare.REVIEWS", lambda: writer.execute(compare.REVIEWS, COMPARE_REVIEWS).fetchall())
        _each_call("compare.STORED", lambda: writer.execute(compare.STORED, (ids,)).fetchall())
        _each_call("compare.POSITION", lambda: writer.execute(compare.POSITION, ("compare_pull",)).fetchone())
        _each_call("compare.MOVE", lambda: writer.execute(compare.MOVE, (None, NOW, "compare_pull")))
        written = ("pull", NOW, ids, ["mirror_behind"] * len(ids), ["draft"] * len(ids))
        _each_call("compare.WRITE", lambda: writer.execute(compare.WRITE, written))
        _each_call("compare.LOCK", lambda: writer.execute(compare.LOCK).fetchone())
        _each_call("compare.COUNT", lambda: writer.execute(compare.COUNT, COMPARE_COUNT))
        _each_call("compare.compare_page pull", lambda: compare.compare_page(writer, "pull", NOW))
        _each_call("compare.compare_page review", lambda: compare.compare_page(writer, "review", NOW))
        _each_call(
            "compare.compare_page review records",
            lambda: compare.compare_page(writer, "review", NOW, records=True),
        )


PLANS: dict[str, str] = {}
"""The plans of the totals the figures read (module docstring), printed at the end."""
CHECK: dict[str, float] = {}
"""A check of the totals at the volume: its statements and their slowest and total time in ms."""


def _fetch(connection: psycopg.Connection[Any], statement: str, params: Any) -> list[Any]:
    return connection.execute(statement, params).fetchall()


class _Timed:
    """A connection whose every statement is timed and held to the bound (a check's walk)."""

    def __init__(self, connection: psycopg.Connection[Any]) -> None:
        self.connection = connection

    def execute(self, statement: str, params: Any = None) -> Any:
        started = time.perf_counter()
        found = self.connection.execute(statement, params)
        took = time.perf_counter() - started
        assert took <= BOUND, f"a statement of the totals' check took {took * 1000:.1f} ms (ADR-1191)"
        CHECK["statements"] = CHECK.get("statements", 0) + 1
        CHECK["slowest"] = max(CHECK.get("slowest", 0.0), took * 1000)
        CHECK["total"] = CHECK.get("total", 0.0) + took * 1000
        return found


def _figures_plans(writer: psycopg.Connection[Any], volume: Volume) -> Planned:
    """The figures of the textfile and of the route: the position and the running totals, never a count of rows; and
    the pages of the check of the totals, each with its parameters and its index (none for `hub.gh_total`)."""
    _uses(writer, figures.POSITION, (), "gh_position_pkey", "github_delivery_raw_pkey")
    PLANS["figures.TOTALS"] = _plan(writer, figures.TOTALS, ())
    _uses(writer, figures.TOTALS, ())
    assert not {"gh_count", "gh_compare", "gh_sync_reason"} & set(re.findall(r" on (\w+)", PLANS["figures.TOTALS"]))
    _bounded_rows(writer)
    found = figures.measure(writer, NOW)
    assert (found.behind, len(found.deliveries)) == (100, 80)
    assert sum(count for _subject, _cause, count in found.differences) == volume.pulls + volume.reviews_compared
    assert sum(count for _kind, _cause, count in found.reasons) == volume.reasons // REASONS_EVERY
    first: Planned = {
        totals.COUNTS: ((date(1, 1, 1), "", "", totals.PAGE), "gh_count_pkey"),
        totals.COMPARED: ((compare.FIRST, totals.PAGE), "gh_compare_pkey"),
        totals.OPEN_REASONS: ((UUID(int=0), totals.PAGE), "gh_sync_reason_id_open"),
        totals.STORED: ((), ""),
        totals.READ: ((), ""),
    }
    assert set(first) == set(totals.STATEMENTS)
    for statement, (params, index) in first.items():
        _uses(writer, statement, params, *([index] if index else []))
    return first


def _figures(writer: psycopg.Connection[Any]) -> None:
    """The plans of the figures and of the totals' check, each statement timed, and the check at the volume."""
    first = _figures_plans(writer, FULL)
    for statement in figures.STATEMENTS:
        _each_call(_name(figures, statement), functools.partial(writer.execute, statement))
    _each_call("figures.measure", lambda: figures.measure(writer, NOW))
    for statement, (params, _index) in first.items():
        _each_call(_name(totals, statement), functools.partial(_fetch, writer, statement, params))
    with writer.transaction():
        writer.execute(totals.SNAPSHOT)
        assert totals.check(_Timed(writer)) == []
    print(f"gh_total rows: {_bounded_rows(writer)}")


CLEARING: dict[str, float] = {}
"""The clearing of the whole volume under a held snapshot: its steps and their slowest and total time in ms."""


CLEARED_THROUGH = ("gh_pull", 7, 0, OWNER, NOW)
"""Where a clearing stands: amid the pull requests."""


def _rebuild_plans(writer: psycopg.Connection[Any]) -> None:
    """The rebuild's own statements: its start, the progress and the end of the clearing, and the batches of the
    clearing, forward by key; the request is only named."""
    assert set(rebuild.STATEMENTS) == {
        *rebuild.CLEAR.values(),
        rebuild.REQUEST,
        rebuild.START,
        rebuild.CLEARED_THROUGH,
        rebuild.CLEARED,
    }
    _uses(writer, rebuild.START, (NOW,), "gh_position_pkey")
    _uses(writer, rebuild.CLEARED, (NOW, True), "gh_position_pkey")
    _uses(writer, rebuild.CLEARED_THROUGH, CLEARED_THROUGH, "gh_position_pkey")
    for table, statement in rebuild.CLEAR.items():
        if table in rebuild.CHECK_TABLES | rebuild.REVIEW_TABLES:
            continue  # their batches, seeded and checked at volume by test_checks_timing and test_reviews_timing
        _uses(writer, statement, rebuild.clear_params(rebuild.START_KEY, rebuild.BATCH), f"{table}_pkey")


def _rebuild(writer: psycopg.Connection[Any], migrated_db: HubDatabase) -> None:
    """The plans of the rebuild's own statements, and each of them timed; then every step of the clearing of the whole
    volume, each a transaction of its own, while another transaction holds a REPEATABLE READ snapshot that keeps every
    deleted row (a backup's export, a long report): forward by key, no batch passes over the rows deleted before."""
    _rebuild_plans(writer)
    with writer.transaction(force_rollback=True):
        _each_call("rebuild.REQUEST", lambda: writer.execute(rebuild.REQUEST, (NOW,)).fetchone())
        _each_call("rebuild.START", lambda: writer.execute(rebuild.START, (NOW,)))
        _each_call("rebuild.CLEARED_THROUGH", lambda: writer.execute(rebuild.CLEARED_THROUGH, CLEARED_THROUGH))
        _each_call("rebuild.CLEARED", lambda: writer.execute(rebuild.CLEARED, (NOW, True)))
    writer.execute(rebuild.START, (NOW,))
    took: list[float] = []
    with migrated_db.connect(migrated_db.writer_role) as reader:
        reader.execute("BEGIN ISOLATION LEVEL REPEATABLE READ")
        reader.execute("SELECT count(*) FROM hub.gh_comment").fetchone()
        while True:
            started = time.perf_counter()
            with writer.transaction():
                step = projector.project_one(writer, NOW)
            took.append(time.perf_counter() - started)
            assert took[-1] <= BOUND, f"{step} took {took[-1] * 1000:.1f} ms with a held snapshot (ADR-1191)"
            assert step is not None
            if step.name == "cleared":
                break
        reader.rollback()
    CLEARING.update(steps=len(took), slowest=max(took) * 1000, total=sum(took) * 1000)


REPLAYED = 600
"""Stored deliveries the replay is measured with: pull request actions and comments of 50 pull requests."""
PULL_BYTES = 25_000
COMMENT_BYTES = 12_000
"""The sizes of a `pull_request` and an `issue_comment` body as GitHub sends them (their repository, accounts and links
make up most of it); the double's payloads are filled up to these sizes with links of the same kind."""


def _sized(payload: dict[str, Any], size: int) -> dict[str, Any]:
    links: dict[str, str] = {}
    while len(json.dumps({**payload, "links": links})) < size:
        links[f"url_{len(links)}"] = f"https://api.github.com/repos/invented-org/mirror/{len(links)}/{'x' * 60}"
    return {**payload, "links": links}


@pytest.mark.timing
def test_a_rebuild_replays_each_stored_delivery_in_a_step_within_the_maximum(writer: psycopg.Connection[Any]) -> None:
    """Each step of a rebuild - its start, each batch of its clearing, each replayed delivery - is one transaction
    within the maximum; the replay's time per stored delivery is printed (hub-call-inventory/F-PR2110.md cites it)."""
    sent = []
    for index in range(REPLAYED):
        number = index % 50 + 1
        if index % 3:
            action = gh.pull_request(double(), pull(number, labels=["ci", f"l{index % 7}"]), "labeled", 2000 + index)
            sent.append(Sent("pull_request", _sized(action, PULL_BYTES)))
        else:
            comment = gh.issue_comment(double(), number, "created", 2000 + index, comment=10_000 + index, body="x")
            sent.append(Sent("issue_comment", _sized(comment, COMMENT_BYTES)))
    deliver(writer, sent, NOW)
    with writer.transaction():
        cli.request_rebuild(writer, NOW)
    took: dict[str, list[float]] = {}
    while True:
        started = time.perf_counter()
        with writer.transaction():
            step = projector.project_one(writer, NOW)
        elapsed = time.perf_counter() - started
        if step is None:
            break
        assert elapsed <= BOUND, f"{step} took {elapsed * 1000:.1f} ms (ADR-1191)"
        took.setdefault(step.outcome, []).append(elapsed)
    assert len(took["replayed"]) == REPLAYED
    replay = took["replayed"]
    print(
        f"rebuild: {len(took['rebuild'])} steps of start and clearing, slowest {max(took['rebuild']) * 1000:.1f} ms;"
        f" {REPLAYED} deliveries replayed, {sum(replay) / REPLAYED * 1000:.2f} ms each on average,"
        f" slowest {max(replay) * 1000:.1f} ms"
    )
