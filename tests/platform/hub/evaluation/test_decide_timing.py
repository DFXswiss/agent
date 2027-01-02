"""U-HUB-evaluation (timing, ADR-1191): every statement of the job `evaluation.decide` stays within the maximum on each
single call, on a real PostgreSQL, at a volume above the core repositories' real one.

The job runs outside every request, but each of its statements runs in a transaction of its own and holds rows a
request may need, so each one is bounded like a request's (ADR-1191 section 3). Seeded: `CLOSED` closed pull requests
numbered below the `OPEN` open ones (the read of the open ones must not walk them), the kept facts and a live decision
of every open one, and `ENDED_LIVE` live decisions of closed pull requests that the job ends `decide.ENDED_BATCH` at a
time. The plans of the two bounded statements must use the partial indexes `core_pull_open_number` and
`core_pull_decision_live`. Measured: the read of the open pull requests from the start and from the middle, the setting
each decision's transaction begins with (`decide._DERIVED`), the read of one pull request by its key, of the view its
page shows and of the checks this view excuses, the write of its decision (a changed verdict, so its history row is
written too), the read of the reviews of an ended one with its kept view, the mark of this view and the end of the
ended decisions - every call, never an average.
The reads of the switch `records_decide` join the organization's freeze and its revision by its key (ADR-2363)
and are measured without a freeze row, frozen and thawed.
The write of the switch off is the one from before; with the switch on, the guarded write, which compares the inputs it
was computed from with the current ones by their keys (the pull request, its repository's revision, its facts and the
organization's freeze revision) and with the stored decision's own, is measured when it replaces the decision, when its
times, its freeze revision, its repository's revision or, of the same inputs, its own time are older and when the
stored decision's times or revisions are newer (#2383). The reads of the switch `finding_classes` count the merge
blockers of the review records at the head they read (`engine.HEAD_BLOCKERS`, #2383) over two review records of every
open pull request at its head and two at an older head, on the index `pull_record_review`.
The ageing step has a test of its own: it walks every live decision, so it is measured over all of them, each of its
statements and each whole look (`decide.age`) for the bound of ADR-1869.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from datetime import timedelta
from typing import Any
from uuid import UUID

import psycopg
import pytest
from psycopg.types.json import Jsonb
from psycopg_pool import ConnectionPool

from agent_hub.automerge import hubfacts
from agent_hub.crypto.ids import uuid7
from agent_hub.evaluation import decide
from agent_hub.http import maximum
from agent_hub.mergepolicy import engine, tree
from tests.platform.hub.conftest import FixedClock, HubDatabase
from tests.platform.hub.quiet import quiet

SEEDED = (
    "hub.core_repo",
    "hub.core_pull",
    "hub.core_pull_facts",
    "hub.core_pull_decision",
    "hub.core_check",
    "hub.pull_record",
)
"""The tables `_seed` fills, quieted before the first timed call (`tests/platform/hub/quiet.py`)."""
BOUND = maximum.DEFAULT_SECONDS
LOOK = 0.45
"""The longest look the 0.95 s of ADR-1869 reckon with (`decide`, "The bound from that time to the mark")."""
CALLS = 20
OPEN = 3_000
CLOSED = 20_000
ENDED_LIVE = 2_000
"""Closed pull requests whose decision is still live: more than the job ends in all timed calls together."""
ORG = UUID("01930000-0000-7000-8000-000000000002")
OUTCOMES: dict[str, Any] = {
    "head": "a" * 40,
    "stage": tree.FEATURE,
    "authorization": "person_order",
    "rules": [[code, "fail", "missing"] for code in (*tree.FEATURE_RULES, "not_eligible")],
}
RULES = Jsonb(OUTCOMES)
"""The outcome of every rule of a feature branch, as a decision keeps them (`tree.stored`)."""
VIEW = Jsonb(tree.refreshed(tree.view(OUTCOMES, "develop")))
"""The view of the page beside each seeded decision."""
EXCUSED_CHECKS = 256
"""The excused checks of the measured view, more than the checks of a commit that do not succeed."""
EXCUSED = [
    ["check_run", 10**10 + n, "completed", "failure", "not_applicable", "check_ignored"] for n in range(EXCUSED_CHECKS)
]
LARGEST = Jsonb(
    tree.reviewed(
        tree.refreshed(tree.view({**OUTCOMES, "approvals": 1}, "develop", EXCUSED)),
        ("defects", "defects"),
        "2026-12-31T00:00:00.000Z",
    )
)
SHOWN = (LARGEST, None)
"""The view of the measured decision in its largest form, with the one from before (`decide.view_of`)."""
CHECKS_OF_A_COMMIT = 10
"""The checks of the head of every open pull request, and as many of GitHub's merge commit; every second one failed."""


def _seed(owner: psycopg.Connection[Any], clock: FixedClock) -> UUID:
    repo = UUID(str(uuid7()))
    now = clock()
    owner.execute(
        "INSERT INTO hub.core_repo (id, org_id, full_name, listed_at, reader, reconcile_seconds, private)"
        " VALUES (%s, %s, 'invented-org/invented-volume', now(), 'ok', 60, false)",
        (repo, ORG),
    )
    owner.execute(
        "INSERT INTO hub.core_pull (id, org_id, repo_id, number, title, author, draft, state, base, head, head_sha,"
        " created_at, updated_at, closed_at, class, counted, merge_ready, release, read_at, written_by, changed_at)"
        " SELECT gen_random_uuid(), %s, %s, n, 'Invented change', 'dev-one', false,"
        " CASE WHEN n > %s THEN 'open' ELSE 'closed' END, 'develop', 'feature', lpad(to_hex(n), 40, '0'), %s, %s,"
        " CASE WHEN n > %s THEN NULL ELSE %s::timestamptz END, 'waiting', true, false, false, %s, 'reconcile', %s"
        " FROM generate_series(1, %s::integer) AS n",
        (ORG, repo, CLOSED, now, now, CLOSED, now, now, now, CLOSED + OPEN),
    )
    owner.execute(
        "INSERT INTO hub.core_pull_facts (repo_id, number, org_id, head_sha, base_ref, facts, checks_read, built_at,"
        " source_read_at, merge_sha) SELECT %s, n, %s, lpad(to_hex(n), 40, '0'), 'develop',"
        ' \'{"fork": false, "heavy_rows_v2": "success"}\', true, %s, %s, md5(n::text) || repeat(\'1\', 8)'
        " FROM generate_series(%s::integer, %s::integer) AS n",
        (repo, ORG, now, now, CLOSED + 1, CLOSED + OPEN),
    )
    owner.execute(
        "INSERT INTO hub.core_check (id, org_id, repo_id, head_sha, kind, workflow, name, status, conclusion,"
        " github_id, read_at) SELECT gen_random_uuid(), %s, %s, h.sha, 'check_run', 'CI', 'check-' || c, 'completed',"
        " CASE WHEN c %% 2 = 0 THEN 'success' ELSE 'failure' END, n * 100 + h.place * 50 + c, %s"
        " FROM generate_series(%s::integer, %s::integer) AS n CROSS JOIN generate_series(1, %s::integer) AS c"
        " CROSS JOIN LATERAL (VALUES (0, lpad(to_hex(n), 40, '0')), (1, md5(n::text) || repeat('1', 8)))"
        " AS h (place, sha)",
        (ORG, repo, now, CLOSED + 1, CLOSED + OPEN, CHECKS_OF_A_COMMIT),
    )
    # the open pull request in the middle has as many checks that did not succeed as the measured view excuses
    owner.execute(
        "INSERT INTO hub.core_check (id, org_id, repo_id, head_sha, kind, workflow, name, status, conclusion,"
        " github_id, read_at) SELECT gen_random_uuid(), %s, %s, lpad(to_hex(%s::integer), 40, '0'), 'check_run', 'CI',"
        " 'more-' || c, 'completed', 'failure', 20000000000 + c, %s FROM generate_series(1, %s::integer) AS c",
        (ORG, repo, CLOSED + OPEN // 2, now, EXCUSED_CHECKS - CHECKS_OF_A_COMMIT),
    )
    # a live decision of every open pull request and of the `ENDED_LIVE` newest closed ones
    owner.execute(
        "INSERT INTO hub.core_pull_decision (repo_id, number, org_id, head_sha, verdict, blockers, rule_version,"
        " assessed_at, shown_rules, shown_facts_built_at)"
        " SELECT %s, n, %s, lpad(to_hex(n), 40, '0'), 'blocked', '{review2,checks}', %s, %s, %s, %s"
        " FROM generate_series(%s::integer, %s::integer) AS n",
        (repo, ORG, engine.VERSION, now, VIEW, now, CLOSED - ENDED_LIVE + 1, CLOSED + OPEN),
    )
    # the review records of runs 1 and 2 of every open pull request at its head (one merge blocker together) and at an
    # older head (three each), #2383
    owner.execute(
        "INSERT INTO hub.pull_record (id, org_id, wg_id, repo_id, number, kind, head_sha, session_id, task_id, at,"
        " run, passes, models, blockers, todos, hints)"
        " SELECT gen_random_uuid(), %s, %s, %s, n, 'review', CASE WHEN old THEN md5(n::text) || repeat('0', 8)"
        " ELSE lpad(to_hex(n), 40, '0') END, gen_random_uuid(), gen_random_uuid(), %s, run, 1, ARRAY['model-x'],"
        " CASE WHEN old THEN 3 ELSE (n + run) %% 2 END, 0, 0"
        " FROM generate_series(%s::integer, %s::integer) AS n, generate_series(1, 2) AS run,"
        " (VALUES (false), (true)) AS h (old)",
        (ORG, ORG, repo, now, CLOSED + 1, CLOSED + OPEN),
    )
    owner.execute("ANALYZE " + ", ".join(SEEDED))
    return repo


def _each_call(label: str, call: Callable[[], object]) -> None:
    call()  # the first call warms the plan cache, as the job's first pass does
    for index in range(CALLS):
        started = time.perf_counter()
        call()
        took = time.perf_counter() - started
        assert took <= BOUND, f"{label} call {index} took {took * 1000:.1f} ms (ADR-1191)"


def _each_look(
    label: str, pool: ConnectionPool[psycopg.Connection[Any]], ats: list[Any], marks: int, bound: float | None = LOOK
) -> None:
    """Each whole look at the times `ats`, which marks `marks` views, within `bound`; the longest is printed."""
    took: list[float] = []
    for at in ats:
        started = time.perf_counter()
        found = decide.age(pool, at)
        took.append(time.perf_counter() - started)
        assert found == (marks, [])
    print(f"look, {label} ({marks} marked): at most {max(took) * 1000:.1f} ms of {len(took)}")
    assert bound is None or max(took) <= bound, f"look, {label}, took {max(took) * 1000:.1f} ms (ADR-1869)"


def _whole_looks(pool: ConnectionPool[psycopg.Connection[Any]], unmark: Callable[[], None], now: Any) -> None:
    """Whole looks over the seeded views, whose facts are as many milliseconds older than `now` as their number."""
    valid = timedelta(seconds=hubfacts.MAX_AGE_S)
    unmark()
    _each_look("the ended ones, whose facts are not kept", pool, [now], ENDED_LIVE, bound=None)
    _each_look("none aged", pool, [now] * CALLS, 0)
    # the oldest facts first: each look finds the next batch of views that reached their age
    ages = [now + valid - timedelta(milliseconds=CLOSED + OPEN - n * decide.AGED_BATCH) for n in range(1, CALLS + 1)]
    _each_look("a batch aged", pool, ages, decide.AGED_BATCH)
    unmark()
    _each_look("all aged", pool, [now + valid], OPEN + ENDED_LIVE, bound=None)
    _each_look("all marked", pool, [now + valid] * CALLS, 0)


def _plan(connection: psycopg.Connection[Any], statement: str, params: tuple[Any, ...] | dict[str, Any]) -> str:
    return " ".join(str(row[0]) for row in connection.execute("EXPLAIN " + statement, params).fetchall())


RECORDED = (("row with records", decide._ROW_RECORDED), ("both", decide._ROW_RECORDED_BLOCKERS))
"""The statements of the switch `records_decide`, which read the organization's freeze by its key (ADR-2363)."""


def _frozen_reads(
    writer: psycopg.Connection[Any], owner: psycopg.Connection[Any], repo: UUID, number: int, clock: FixedClock
) -> None:
    """The statements of `RECORDED` for an organization without a freeze row (NULL, revision 0), frozen (its first
    change, revision 1) and thawed (revision 2): each finds the freeze and its revision it reads before its last
    two columns, the repository's revision (1, its insert) and the release that stands (none), and each call stays
    within the maximum."""
    states: tuple[bool | None, ...] = (None, True, False)
    for revision, frozen in enumerate(states):
        if frozen is not None:
            owner.execute(
                "INSERT INTO hub.merge_freeze (org_id, frozen, set_by, set_at) VALUES (%s, %s, %s, %s)"
                " ON CONFLICT (org_id) DO UPDATE SET frozen = EXCLUDED.frozen",
                (ORG, frozen, ORG, clock()),
            )
        for name, statement in RECORDED:
            read = _reader(writer, statement, repo, number)
            found = read()
            assert found is not None
            assert found[-4:] == (frozen, revision, 1, None)
            _each_call(f"{name} (frozen {frozen})", read)


def _reader(
    writer: psycopg.Connection[Any], statement: str, repo: UUID, number: int
) -> Callable[[], tuple[Any, ...] | None]:
    """One read of `statement` for the pull request `number` of `repo`."""

    def read() -> tuple[Any, ...] | None:
        return writer.execute(statement, (repo, number)).fetchone()

    return read


def _writes(
    writer: psycopg.Connection[Any], repo: UUID, number: int, found: tuple[Any, ...], now: Any, *, revision: int
) -> None:
    """The decision's writes of the pull request `number` (`found`, its row of `decide._ROW`), each call within the
    maximum. The write while the switch `records_decide` is off (`decide._WRITE`, the one from before) replaces the
    stored decision with a changed verdict, so its history row is written too. While it is on, the guarded write
    (`decide._WRITE_GUARDED`, with the organization's current freeze `revision`) replaces the stored decision with the
    inputs it read still current; with older inputs (an earlier `changed_at`, or an older freeze revision) it writes
    nothing, and so it does with the current inputs against a stored decision of newer times or of a newer freeze
    revision, the guard on the conflicting row (ADR-2363); the same for the repository's revision (`repo`, 1 after the
    repository's insert) and, of the same inputs, for an older time of the computation (#2383)."""
    verdicts = iter(["wait", "blocked"] * (CALLS + 1) * 9)
    written: list[int] = []
    repo_revision = 1

    def writing(
        changed: Any, read: int | None = revision, *, repo_read: int = repo_revision, at: Any = now
    ) -> Callable[[], None]:
        """The write of a decision computed at `at` from the pull request's `changed_at` `changed`, its current facts,
        the freeze revision `read` and the repository's revision `repo_read` (`decide._WRITE_GUARDED`; `read` None: the
        switch off, `decide._WRITE`)."""

        def write() -> None:
            with writer.transaction():
                params = (repo, number, ORG, found[2], None, next(verdicts), ["facts"], engine.VERSION, at, found[7])
                if read is None:
                    written.append(writer.execute(decide._WRITE, (*params, changed, RULES, None, *SHOWN)).rowcount)
                else:
                    guarded = (*params, changed, read, repo_read, RULES, None, *SHOWN)
                    written.append(writer.execute(decide._WRITE_GUARDED, guarded).rowcount)

        return write

    cases: tuple[tuple[str, Callable[[], None], int], ...] = (
        ("write (records off)", writing(found[9], None), 1),
        ("write", writing(found[9]), 1),
        ("write of older inputs", writing(found[9] - timedelta(seconds=1)), 0),
        ("write of an older freeze revision", writing(found[9], revision - 1), 0),
        ("write of an older repository revision", writing(found[9], repo_read=repo_revision - 1), 0),
        ("write of the same inputs computed earlier", writing(found[9], at=now - timedelta(seconds=1)), 0),
    )
    for label, call, rows in cases:
        _each_call(label, call)
        assert set(written) == {rows}
        written.clear()
    writer.execute(  # a decision of a newer `changed_at` is stored: the join of the inputs matches, its guard does not
        "UPDATE hub.core_pull_decision SET source_changed_at = %s WHERE repo_id = %s AND number = %s",
        (found[9] + timedelta(seconds=1), repo, number),
    )
    _each_call("write behind a newer decision", writing(found[9]))
    assert set(written) == {0}
    written.clear()
    writer.execute(  # a decision of a newer freeze revision is stored, of the same times
        "UPDATE hub.core_pull_decision SET source_changed_at = %s, freeze_revision = %s"
        " WHERE repo_id = %s AND number = %s",
        (found[9], revision + 1, repo, number),
    )
    _each_call("write behind a decision of a newer freeze revision", writing(found[9]))
    assert set(written) == {0}
    written.clear()
    writer.execute(  # a decision of a newer repository revision is stored, of the same times and freeze revision
        "UPDATE hub.core_pull_decision SET freeze_revision = %s, repo_revision = %s WHERE repo_id = %s AND number = %s",
        (revision, repo_revision + 1, repo, number),
    )
    _each_call("write behind a decision of a newer repository revision", writing(found[9]))
    assert set(written) == {0}


def _derived(writer: psycopg.Connection[Any]) -> None:
    """The setting the transaction of each decision of the pass begins with (`decide._DERIVED`)."""

    def begin() -> None:
        with writer.transaction():
            assert writer.execute(decide._DERIVED).fetchone() == ("off",)

    _each_call("no wait for the disk", begin)


def _reviews_of_an_ended_one(writer: psycopg.Connection[Any], repo: UUID) -> None:
    """The read of the largest view and the review columns of a pull request that ended (`decide.review_after_end`)."""
    writer.execute(decide._MARK, (LARGEST, repo, CLOSED))

    def read() -> None:
        with writer.transaction():
            kept = writer.execute(decide._ENDED_REVIEWS, (repo, CLOSED)).fetchone()
        assert kept is not None
        assert kept[:2] == (LARGEST.obj, ORG)

    _each_call("reviews of an ended one", read)


def _readable_again(
    writer: psycopg.Connection[Any], owner: psycopg.Connection[Any], repo: UUID, keys: dict[str, Any]
) -> None:
    """`decide._READABLE` over marked views alone, whose decisions read the first revision of the repository."""

    def readable() -> list[tuple[Any, ...]]:
        with writer.transaction():
            return writer.execute(decide._READABLE, keys).fetchall()

    assert readable() == []  # no change of the repository since: nothing to decide again
    _each_call("readable, none", readable)
    owner.execute("UPDATE hub.core_repo SET read_error = 'forbidden' WHERE id = %s", (repo,))
    assert readable() == []  # every one walked, none can decide
    _each_call("readable, all walked", readable)
    owner.execute("UPDATE hub.core_repo SET read_error = NULL WHERE id = %s", (repo,))
    found = readable()
    assert [row[1] for row in found] == list(range(CLOSED + 1, CLOSED + 1 + decide.AGED_BATCH))
    assert all(row[3] is not None and row[8] is not None for row in found), "each with its view and its facts"
    _each_call("readable, a batch", readable)


@pytest.mark.timing
def test_every_statement_of_the_ageing_step_stays_within_the_maximum(
    writer: psycopg.Connection[Any],
    owner: psycopg.Connection[Any],
    clock: FixedClock,
    migrated_db: HubDatabase,
    hub_pool: ConnectionPool[psycopg.Connection[Any]],
) -> None:
    """`decide.age` and `decide._expires_in` over `OPEN` open pull requests and `ENDED_LIVE` that wait for their end:
    while every view is of facts that decide, while every one aged and is marked already (the longest walk, which reads
    each view and finds none), and while a batch is found and marked; `decide._readable` over the marked ones, without
    a change of the repository, while it cannot be read and once it can again. Then whole looks that mark no view and a
    batch each, and two that mark thousands at once, which are printed alone: facts are not all built at one time. Each
    view is of facts of a time of its own, the largest answer of `decide._NEXT_BUILT`."""
    repo = _seed(owner, clock)
    unmarked = Jsonb(tree.view(OUTCOMES, "develop"))
    everything = "UPDATE hub.core_pull_decision SET shown_rules = %s, source_changed_at = %s"
    owner.execute(everything, (unmarked, clock()))
    own_time = "%s::timestamptz - number * interval '1 millisecond'"
    owner.execute(f"UPDATE hub.core_pull_decision SET shown_facts_built_at = {own_time}", (clock(),))
    owner.execute(f"UPDATE hub.core_pull_facts SET source_read_at = %s, built_at = {own_time}", (clock(), clock()))
    owner.execute("UPDATE hub.core_pull SET changed_at = %s WHERE state = 'open'", (clock() - timedelta(seconds=1),))
    owner.execute("ANALYZE " + ", ".join(SEEDED))
    quiet(migrated_db, *SEEDED)
    now, late = clock(), clock() + timedelta(seconds=hubfacts.MAX_AGE_S + 1)

    def keys(at: Any, number: int = CLOSED) -> dict[str, Any]:
        oldest = at - timedelta(seconds=hubfacts.MAX_AGE_S)
        return {"oldest": oldest, "repo": repo, "number": number, "most": decide.AGED_BATCH}

    def aged(at: Any, number: int = CLOSED) -> list[tuple[Any, ...]]:
        with writer.transaction():
            return writer.execute(decide._AGED, keys(at, number)).fetchall()

    def next_built() -> object:
        return writer.execute(decide._NEXT_BUILT, (keys(now)["oldest"],)).fetchone()

    assert "core_pull_decision_live" in _plan(writer, decide._AGED, keys(now))
    assert aged(now) == []
    _each_call("aged, none", lambda: aged(now))
    numbers = range(CLOSED + OPEN, CLOSED - ENDED_LIVE, -1)
    assert next_built() == ([now - timedelta(milliseconds=number) for number in numbers],)
    _each_call("next expiry", next_built)
    found = aged(late)
    assert [row[1] for row in found] == list(range(CLOSED + 1, CLOSED + 1 + decide.AGED_BATCH))
    _each_call("aged, a batch", lambda: aged(late))
    marked: list[int] = []

    def mark() -> None:
        rows = [[row[at] for row in found] for at in (0, 1, 2)]
        views = [Jsonb(tree.refreshed(row[3])) for row in found]
        with writer.transaction():
            marked.append(writer.execute(decide._MARK_AGED, (*rows, views)).rowcount)

    _each_call("mark aged", mark)
    assert set(marked) == {decide.AGED_BATCH}
    owner.execute(everything, (VIEW, clock()))
    quiet(migrated_db, *SEEDED)
    assert aged(late, 0) == []
    _each_call("aged, all marked", lambda: aged(late, 0))
    assert next_built() == ([],)
    _each_call("next expiry, all marked", next_built)
    owner.execute(  # each view is one of the head of its own pull request
        "UPDATE hub.core_pull_decision SET repo_revision = 1,"
        " shown_rules = jsonb_set(shown_rules, '{head}', to_jsonb(head_sha))"
    )
    quiet(migrated_db, *SEEDED)
    _readable_again(writer, owner, repo, keys(now))

    def unmark() -> None:
        owner.execute(everything, (unmarked, clock()))
        quiet(migrated_db, *SEEDED)

    _whole_looks(hub_pool, unmark, now)


@pytest.mark.timing
def test_every_statement_of_the_decision_job_stays_within_the_maximum(
    writer: psycopg.Connection[Any], owner: psycopg.Connection[Any], clock: FixedClock, migrated_db: HubDatabase
) -> None:
    repo = _seed(owner, clock)
    quiet(migrated_db, *SEEDED)  # the seed's checkpoints and autovacuum before the first timed call
    now = clock()
    first = writer.execute(decide._OPEN, (*decide.FIRST, decide.BATCH)).fetchall()
    assert len(first) == decide.BATCH
    assert (first[0][0], first[0][1]) == (repo, CLOSED + 1)
    assert "core_pull_open_number" in _plan(writer, decide._OPEN, (*decide.FIRST, decide.BATCH))
    assert "core_pull_decision_live" in _plan(writer, decide._END, (now, decide.ENDED_BATCH))
    middle = CLOSED + OPEN // 2
    _each_call("open", lambda: writer.execute(decide._OPEN, (*decide.FIRST, decide.BATCH)).fetchall())
    _each_call("open after", lambda: writer.execute(decide._OPEN, (repo, middle, decide.BATCH)).fetchall())
    _derived(writer)
    found = writer.execute(decide._ROW, (repo, middle)).fetchone()
    assert found is not None
    assert found[18] == "open"
    assert found[19] is True
    _each_call("row", lambda: writer.execute(decide._ROW, (repo, middle)).fetchone())
    # the same read with the review columns, while the switch `records_decide` is on
    assert writer.execute(decide._ROW_RECORDED, (repo, middle)).fetchone() is not None
    _each_call("row with records", lambda: writer.execute(decide._ROW_RECORDED, (repo, middle)).fetchone())
    # with the pull request's open merge blockers, while the switch `finding_classes` is on (ADR-2294)

    def reading(statement: str) -> Callable[[], object]:
        """One read of `statement` for the pull request in the middle."""

        def read() -> object:
            return writer.execute(statement, (repo, middle)).fetchone()

        return read

    for name, statement in (("row with blockers", decide._ROW_BLOCKERS), ("both", decide._ROW_RECORDED_BLOCKERS)):
        counted = writer.execute(statement, (repo, middle)).fetchone()
        assert counted is not None
        assert counted[decide.OPEN_BLOCKERS] == 1  # the two records of its head, never those of the older head
        plan = _plan(writer, statement, (repo, middle))
        assert "pull_record_review" in plan or "pull_record_head" in plan  # the head's records by key (#2383)
        _each_call(name, reading(statement))
    kept: dict[str, Any] = {"repo": repo, "number": middle, "built": now}
    writer.execute(
        "UPDATE hub.core_pull_decision SET shown_rules = %s WHERE repo_id = %s AND number = %s", (LARGEST, repo, middle)
    )
    stored = writer.execute(decide._KEPT_VIEW, kept).fetchone()
    assert stored is not None
    assert (stored[:3], len(stored)) == (("develop", LARGEST.obj, now), decide._KEPT_COLUMNS)
    _each_call("kept view", lambda: writer.execute(decide._KEPT_VIEW, kept).fetchone())
    for fresh in (True, False):
        read = {**kept, "head": found[2], "built": now, "fresh": fresh, "changed": found[9]}
        assert len(writer.execute(decide._EXCUSED, read).fetchall()) == EXCUSED_CHECKS  # as many as the write keeps
        plan = _plan(writer, decide._EXCUSED, read)
        assert "core_check_repo_id_head_sha" in plan, plan
        _each_call("excused checks", lambda read=read: writer.execute(decide._EXCUSED, read).fetchall())  # type: ignore[misc]
    _frozen_reads(writer, owner, repo, middle, clock)
    _writes(writer, repo, middle, tuple(found), now, revision=2)  # the freeze revision after the freeze and the thaw
    ended: list[int] = []

    def end() -> None:
        with writer.transaction():
            ended.append(writer.execute(decide._END, (now, decide.ENDED_BATCH)).rowcount)

    _reviews_of_an_ended_one(writer, repo)
    _each_call("mark", lambda: writer.execute(decide._MARK, (LARGEST, repo, middle)))
    _each_call("end", end)
    assert sum(ended) == ENDED_LIVE  # every closed pull request's decision ended, at most a batch per call
    assert max(ended) == decide.ENDED_BATCH
