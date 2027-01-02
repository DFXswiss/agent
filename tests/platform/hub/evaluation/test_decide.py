"""U-HUB-evaluation (KONZEPT E-93 points 4 to 6, ADR-1869 part 1): the job `evaluation.decide` keeps one stored decision
per open core pull request with the merge executor's own assessment, read only from the Agent DB - nothing while the
switch is off, every failing rule at once, fail closed on missing, stale, failed or contradictory data, bounded
statements by key, a cycle over every open pull request and the end of the decisions of ended ones.

Red on the old state of the pull request: the job ran whatever the switch said (it tested the switch's name) and took
no context, and its decision rules were a copy of their own beside the executor's assessment.
"""

from __future__ import annotations

import dataclasses
import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager, nullcontext, suppress
from datetime import timedelta
from functools import partial
from itertools import combinations, pairwise, product
from types import SimpleNamespace
from typing import Any
from uuid import UUID

import pytest

from agent_hub.automerge import check_details, holds, hubfacts, mergereleases, mergerules, review_columns, selfmerge
from agent_hub.automerge.rules import checks
from agent_hub.crypto.encoding import format_time
from agent_hub.db.pool import transaction
from agent_hub.evaluation import decide, hold
from agent_hub.evaluation.jobs import JOBS
from agent_hub.features import (
    E93_AGENT_DB_AUTHORITY,
    FINDING_CLASSES,
    MERGE_CRITERIA_HUB,
    MERGE_EXECUTOR,
    RECORDS_DECIDE,
    Switches,
)
from agent_hub.mergepolicy import contract, engine, tree
from agent_hub.mergepolicy.assess import assess
from agent_hub.mergepolicy.inputs import KEY, config_subset
from agent_hub.merging import freeze
from agent_hub.merging.policy import Pinned
from agent_hub.openpulls import jobs as openpulls
from agent_hub.registry import JOBS as JOB_POINT
from agent_hub.registry import discover
from tests.platform.hub.mergepolicy.corpus import HEAD, NOW, REPOS, feature_facts

APP = REPOS[1]
REPO_ID = UUID("01a28a0c-0000-7000-8000-000000000001")
ORG_ID = UUID("01a28a0c-0000-7000-8000-000000000002")
OTHER = "b" * 40


def forget() -> None:
    """A process that just started knows no time at which a view ages."""
    decide._AGES.clear()
    decide._TOLD.clear()
    decide._KNOWN[0], decide._UNREAD[0], decide._FAILED[0] = False, 0, 0
    decide._READ_BEGAN[0] = float("-inf")
    decide._UNWALKED[0] = 0


@pytest.fixture(autouse=True)
def fresh_position() -> Iterator[None]:
    def reset() -> None:
        decide._after[0] = decide.FIRST
        decide._ASKED.clear()
        decide._EVERY[0], decide._OUTDATED[0], decide._BATCH_AT[0] = False, False, 0.0
        decide._BEGAN[0] = -decide.SPACING_SECONDS
        decide._LOOKED[0] = decide.NO_LOOK
        decide._BEGINS[0] = float("-inf")
        forget()

    reset()
    yield
    reset()


def stored(facts: Any) -> dict[str, Any]:
    """The facts as `hub.core_pull_facts.facts` keeps them, with the inputs of the merge assessment, built as a hub of
    the switch `records_decide` builds them (`review_columns.BUILT`, which only the switch's decision reads)."""
    data = dataclasses.asdict(facts)
    for name in ("head_key", "facts_key", "head_sha", "named_checks"):
        data.pop(name)
    data["head_at"] = format_time(facts.head_at)
    data["merge_methods"] = list(facts.merge_methods)
    data[KEY] = {"config": config_subset(APP.config()), "release_gate": None}
    data[review_columns.BUILT] = True
    data[checks.ROWS] = "success"  # every build names the state of the rows of the heavy runs (ADR-3478)
    return data


def row(
    facts: Any,
    *,
    built_head: str | None = HEAD,
    state: str = "open",
    live: bool = True,
    open_blockers: int | None = None,
) -> tuple[Any, ...]:
    """A row of `decide._ROW`, or with `open_blockers` one of `decide._ROW_BLOCKERS` (the switch `finding_classes`)."""
    built = NOW - timedelta(minutes=1)
    kept = facts is not None
    return (
        "develop",
        "feature/x",
        HEAD,
        built_head if kept else None,
        facts,
        True if kept else None,
        None,
        built if kept else None,
        built if kept else None,
        None,
        "ok",
        None,
        None,
        REPO_ID,
        42,
        ORG_ID,
        APP.name,
        "develop",
        state,
        live,
        *(() if open_blockers is None else (open_blockers,)),
    )


SWITCHED = [(False, False), (False, True), (True, False), (True, True)]
"""Each state of the switches `finding_classes` and `records_decide`: off/off, records only, classes only, both."""
ROWS = {decide.row_statement(classes=classes, records=records) for classes, records in SWITCHED}
"""Step 2's statement of each state of the switches `finding_classes` and `records_decide`."""


class FakePool:
    """Answers `decide._OPEN` with `opened`, each statement of `ROWS` with `rows` by number, `release` as the last
    column of each (`decide._RELEASE`), and counts `decide._END`."""

    def __init__(
        self, opened: list[tuple[UUID, int]], rows: dict[int, tuple[Any, ...] | None], ended: int = 0, written: int = 1
    ) -> None:
        self.opened = opened
        self.rows = rows
        self.release: dict[str, Any] | None = None
        self.ended = ended
        self.ended_view: dict[str, Any] | None = None
        """The view `decide._END` returns with each decision it ended: one that says its facts are current."""
        self.written_rows = written
        """The `rowcount` of the decision's write: 0 when the guarded write (`decide._WRITE_GUARDED`) stored nothing."""
        self.asked: list[tuple[str, Any]] = []
        self.kept: tuple[Any, ...] = ("develop", None, None)
        """The answer of `decide._KEPT_VIEW`: the base of the kept facts, the stored view and the time of its facts."""
        self.checks: list[tuple[Any, ...]] = []
        """The rows of `decide._EXCUSED`: the checks that did not succeed and that the facts read."""
        self.ended_reviews: tuple[Any, ...] | None = None
        """The row of `decide._ENDED_REVIEWS`: the view kept of a pull request that ended and its review columns."""
        self.aged: list[tuple[Any, ...]] = []
        """The rows of `decide._AGED`, found once: the views whose facts can no longer decide."""
        self.next_built: Any = None
        """The answer of `decide._NEXT_BUILT`: the time of the facts of one view, a list of them, or None."""
        self.readable: list[tuple[Any, ...]] = []
        """The rows of `decide._READABLE`: the marked views whose facts can decide again."""
        self.ended_views: list[tuple[UUID, int]] | None = []
        """The ended pull requests `decide._ENDED_VIEWS` finds; None: the statement fails."""
        self.paged = False
        """Whether `decide._OPEN` answers the page its position and its limit ask for, not all of `opened`."""
        self.expiry_read: Callable[[], None] = lambda: None
        """Called while `decide._NEXT_BUILT` runs, for a statement that takes time."""
        self.batch_read: Callable[[], None] = lambda: None
        """The same for `decide._OPEN`."""

    @contextmanager
    def connection(self) -> Iterator[Any]:
        pool = self

        class Connection:
            @contextmanager
            def transaction(self) -> Iterator[None]:
                yield

            def execute(self, sql: str, params: Any = None) -> Any:
                if sql == decide._DERIVED:  # a setting of the transaction, no read or write
                    return None
                pool.asked.append((sql, params))
                built = pool.next_built
                times = built if isinstance(built, list) else [] if built is None else [built]
                if sql == decide._NEXT_BUILT:
                    times = [time for time in times if time >= params[0]]
                lists: dict[str, list[Any]] = {
                    decide._OPEN: pool.opened,
                    decide._AGED: pool.aged,
                    decide._READABLE: pool.readable,
                    decide._NEXT_BUILT: [(times,)],
                    decide._EXCUSED: pool.checks,
                }
                keys = pool.ended_views if sql == decide._ENDED_VIEWS else pool.opened if pool.paged else None
                if sql in (decide._OPEN, decide._ENDED_VIEWS) and keys is not None:
                    lists[sql] = [key for key in keys if key > tuple(params[:2])][: params[2]]
                if sql == decide._NEXT_BUILT:
                    pool.expiry_read()
                if sql == decide._OPEN:
                    pool.batch_read()
                if sql in lists:
                    pool.aged = [] if sql == decide._AGED else pool.aged
                    return SimpleNamespace(fetchall=lambda: lists[sql])
                if sql in (decide._KEPT_VIEW, decide._ENDED_REVIEWS):
                    return SimpleNamespace(
                        fetchone=lambda: pool.kept if sql == decide._KEPT_VIEW else pool.ended_reviews
                    )
                if sql in ROWS:
                    found = pool.rows.get(params[1])
                    return SimpleNamespace(fetchone=lambda: None if found is None else (*found, pool.release))
                if sql == decide._END:
                    ended = [(REPO_ID, n, pool.ended_view, ORG_ID) for n in range(pool.ended)]
                    return SimpleNamespace(fetchall=lambda: ended)
                return SimpleNamespace(rowcount=pool.written_rows)

        yield Connection()

    def written(self) -> list[Any]:
        return [params for sql, params in self.asked if sql in (decide._WRITE, decide._WRITE_GUARDED)]


class Untouched:
    def connection(self) -> Any:
        raise AssertionError("the job touched the database while the switch is off")


def context(pool: Any, *features: str) -> Any:
    return SimpleNamespace(
        config=SimpleNamespace(features=Switches("dev", frozenset(features))), pool=pool, clock=lambda: NOW
    )


def test_the_job_is_discovered_and_runs_every_minute_and_at_once_when_woken() -> None:
    found = [job for area, jobs in discover(JOB_POINT) if area == "evaluation" for job in jobs]
    assert [(job.name, job.interval_seconds, job.wakeable) for job in found] == [
        ("evaluation.decide", 60.0, True),
        ("evaluation.hold", 5.0, True),
    ]
    assert [job.run for job in JOBS] == [decide.run, hold.run_job]


def frames_of(monkeypatch: pytest.MonkeyPatch) -> list[set[UUID]]:
    """The organizations of every live frame `pulls` sent from here on."""
    sent: list[set[UUID]] = []
    monkeypatch.setattr("agent_hub.pulls.frames.send", lambda orgs: sent.append(set(orgs)))
    return sent


def test_the_pass_ages_first_and_a_failure_of_it_stops_no_decision(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """The view is stored as being read again with the transformation of `decide.end`, guarded by the time of the
    decision it was read with; one beside newer facts is decided in the same pass although no batch runs."""
    pool = FakePool([], {})
    pool.aged = [(REPO_ID, 42, NOW, VIEW, False, ORG_ID), (REPO_ID, 43, NOW, VIEW, True, ORG_ID)]
    pool.written_rows = 2
    sent = frames_of(monkeypatch)
    row_43 = [decide._AGED, decide._MARK_AGED, decide._ROW]
    assert decide.sweep(context(pool, E93_AGENT_DB_AUTHORITY), batch=False) == {decide.AGED: 2, "not_open": 1}
    assert sent == [{ORG_ID}], "one frame tells the pages of the marked views"
    assert [sql for sql, _params in pool.asked][:3] == row_43
    del pool.asked[3:]  # the end of the pull request that is not open any more
    assert [sql for sql, _params in pool.asked] == [decide._AGED, decide._MARK_AGED, decide._ROW]
    repos, numbers, times, views = pool.asked[1][1]
    assert (repos, numbers, times) == ([REPO_ID] * 2, [42, 43], [NOW] * 2)
    assert [view.obj for view in views] == [tree.refreshed(VIEW)] * 2
    assert pool.asked[2][1] == (REPO_ID, 43)
    monkeypatch.setattr(decide, "age", _broken)
    assert decide.sweep(context(FakePool([(REPO_ID, 42)], {}), E93_AGENT_DB_AUTHORITY)) == {"not_open": 1}
    assert "ageing of the stored views failed" in caplog.text


def test_a_pass_an_event_begins_leaves_the_batch_to_its_interval_and_asks_for_the_next_expiry(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The batch runs once per interval whatever woke the job; the next pass comes when the next view ages, never
    sooner than the spacing, so nothing loops without a pause."""
    at = [1000.0]
    asked: list[tuple[str, float]] = []
    monkeypatch.setattr(decide, "_monotonic", lambda: at[0])
    monkeypatch.setattr(decide, "next_pass", lambda name, seconds: asked.append((name, round(seconds, 3))))
    pool = FakePool([], {})
    valid = timedelta(seconds=hubfacts.MAX_AGE_S)

    def batches(*, later: float, built: Any) -> int:
        at[0] += later
        pool.asked.clear()
        pool.next_built = built
        decide.run(context(pool, E93_AGENT_DB_AUTHORITY))
        return len([sql for sql, _params in pool.asked if sql == decide._OPEN])

    assert batches(later=0, built=None) == 1
    assert batches(later=10, built=NOW - valid + timedelta(seconds=20)) == 0
    assert batches(later=10, built=NOW - valid) == 0
    assert batches(later=10, built=NOW) == 0
    assert batches(later=30, built=None) == 1
    seconds = [60.0, 20.0, decide.SPACING_SECONDS, 30.0, 60.0]
    assert asked == [(decide.JOB, one) for one in seconds]
    asked.clear()
    decide.run(context(Untouched()))
    assert asked == [], "off, the job asks for nothing"


def test_events_that_outdate_facts_begin_one_pass_with_a_space_to_the_last(monkeypatch: pytest.MonkeyPatch) -> None:
    at = [1000.0]
    woken: list[tuple[str, float]] = []

    def wake(name: str, after: float = 0.0) -> bool:
        woken.append((name, round(after, 3)))
        return True

    monkeypatch.setattr(decide, "_monotonic", lambda: at[0])
    monkeypatch.setattr(decide, "wake", wake)
    for _event in range(3):
        decide.outdated()
    assert woken == [(decide.JOB, 0.0)], "the pass that is coming looks at every view"
    decide._take(decide._At.SWEEP)  # it begins
    at[0] += 0.1
    decide.outdated()
    assert woken[1:] == [(decide.JOB, round(decide.SPACING_SECONDS - 0.1, 3))]
    decide._take(decide._At.SWEEP)
    monkeypatch.setattr(decide, "wake", lambda _name, after=0.0: False)
    decide.outdated()
    assert decide._OUTDATED == [False], "without a loop of the job nothing is waited for"


def overrun(monkeypatch: pytest.MonkeyPatch, pool: FakePool) -> list[int]:
    """More names than `ASKED_MAX`, then one more; what is decided from here on, where 41 names 99 meanwhile."""
    monkeypatch.setattr(decide, "ASKED_MAX", 2)
    monkeypatch.setattr(decide, "BATCH", 2)
    decided: list[int] = []

    def one(_connection: Any, _repo: UUID, number: int, _now: Any, _switches: Switches, **_told: Any) -> str:
        decided.append(number)
        if number == 41 and 99 not in decided:
            decide.again(REPO_ID, 99)
        return "wait"

    monkeypatch.setattr(decide, "decide_switched", one)
    pool.opened = [(REPO_ID, number) for number in range(41, 46)]
    pool.ended_views = [(REPO_ID, number) for number in range(1, 4)]
    pool.paged = True
    for number in (41, 1, 41, 3):
        decide.again(REPO_ID, number)
    assert (decide._ASKED, decide._EVERY) == ({}, [True]), "a process without the job's loop keeps a bounded number"
    decide.again(REPO_ID, 45)
    return decided


def test_more_names_than_are_kept_begin_a_pass_over_every_pull_request(monkeypatch: pytest.MonkeyPatch) -> None:
    """KONZEPT E-105, Review 2 of #5053. Red before: the oldest name was dropped without a word, so its decision waited
    for the cycle, and that of an ended pull request for ever. The pass needs no batch and no timer, goes over the open
    ones and the ended ones with a kept view in bounded pages, and an event meanwhile still goes first."""
    pool = FakePool([], {})
    decided = overrun(monkeypatch, pool)
    decide.sweep(context(pool, E93_AGENT_DB_AUTHORITY), batch=False)
    assert decided == [45, 41, 99, 42, 43, 44, 1, 2, 3], "45 was decided after the walk began"
    pages = [params[2] for sql, params in pool.asked if sql in (decide._OPEN, decide._ENDED_VIEWS)]
    assert pages == [2] * 5
    assert decide._after[0] == decide.FIRST, "the cycle keeps its own position"
    decided.clear()
    decide.sweep(context(pool, E93_AGENT_DB_AUTHORITY), batch=False)
    assert decided == []


def test_an_overrun_whose_pages_cannot_be_read_is_left_to_the_next_pass(monkeypatch: pytest.MonkeyPatch) -> None:
    at = [1000.0]
    monkeypatch.setattr(decide, "_monotonic", lambda: at[0])
    pool = FakePool([], {})
    decided = overrun(monkeypatch, pool)
    ended, pool.ended_views = pool.ended_views, None
    with pytest.raises(AttributeError):
        decide.sweep(context(pool, E93_AGENT_DB_AUTHORITY), batch=False)
    assert decide._EVERY == [True]
    decided.clear()
    pool.ended_views = ended
    at[0] += decide.SPACING_SECONDS
    decide.sweep(context(pool, E93_AGENT_DB_AUTHORITY), batch=False)
    assert decided == [41, 99, 42, 43, 44, 45, 1, 2, 3]


def test_a_walk_whose_page_failed_begins_again_after_a_wait(monkeypatch: pytest.MonkeyPatch) -> None:
    """Reviews of #5722 and #5758. The second page of the open pull requests fails, then the first one. The walk ends
    there and begins with the first page again after `_retry`, also when an event begins a pass meanwhile. Red before:
    the next pass came with the batch, up to a minute later, or with any event."""
    at, waits, reads = [1000.0], list[float](), list[float]()
    monkeypatch.setattr(decide, "_monotonic", lambda: at[0])
    monkeypatch.setattr(decide, "next_pass", lambda _name, seconds: waits.append(round(seconds, 3)))
    pool = FakePool([], {})
    decided = overrun(monkeypatch, pool)
    decide._BATCH_AT[0] = at[0] + decide.INTERVAL_SECONDS

    def read() -> None:
        reads.append(at[0])
        if len(reads) in (2, 3):
            raise RuntimeError("the page failed")

    def run() -> list[int]:
        decided.clear()
        decide.run(context(pool, E93_AGENT_DB_AUTHORITY))
        return list(decided)

    pool.batch_read = read
    with pytest.raises(RuntimeError, match="the page failed"):
        run()
    assert (decided, waits) == ([45, 41, 99, 42], [0.25])
    at[0] += 0.25
    with pytest.raises(RuntimeError, match="the page failed"):
        run()
    assert (decided, waits[1:]) == ([], [0.5])
    at[0] += 0.1
    decide.again(REPO_ID, 7)
    assert run() == [7], "an event brings the walk no sooner"
    assert waits[2:] == [0.4]
    at[0] += 0.4
    assert run() == [41, 99, 42, 43, 44, 45, 1, 2, 3]
    assert reads == [1000.0, 1000.0, 1000.25, 1000.75, 1000.75, 1000.75]
    assert (decide._EVERY, decide._UNWALKED) == ([False], [0])


def test_a_walk_that_an_earlier_error_left_begins_with_the_next_pass(monkeypatch: pytest.MonkeyPatch) -> None:
    """Review 1 of #5722. The read of the batch fails before the walk over every pull request begins. Red before: the
    next pass came with the next batch."""
    job, decided = Simulated(monkeypatch), list[int]()

    def one(_connection: Any, _repo: UUID, number: int, _now: Any, _switches: Switches, **_told: Any) -> str:
        decided.append(number)
        return "wait"

    monkeypatch.setattr(decide, "decide_switched", one)
    job.read, job.fails, decide._EVERY[0] = 0.0, True, True
    job.pool.opened, job.pool.paged = [(REPO_ID, 41)], True
    job.run()
    assert decided == []
    job.wait()
    assert job.at <= decide.SPACING_SECONDS + 0.1
    job.run()
    assert decided == [41]


def test_what_is_opened_during_a_walk_does_not_prolong_it(monkeypatch: pytest.MonkeyPatch) -> None:
    """Review 2 of #5722. Each of the first 20 decisions opens one more pull request behind the last one, which its own
    event names. Red before: each had its turn in the walk as well."""
    monkeypatch.setattr(decide, "BATCH", 2)
    decided, pool = list[int](), FakePool([(REPO_ID, number) for number in range(41, 46)], {})

    def one(_connection: Any, _repo: UUID, number: int, _now: Any, _switches: Switches, **_told: Any) -> str:
        decided.append(number)
        if len(decided) <= 20:
            pool.opened.append((REPO_ID, 100 + len(decided)))
            decide.again(REPO_ID, 100 + len(decided))
        return "wait"

    monkeypatch.setattr(decide, "decide_switched", one)
    pool.paged = decide._EVERY[0] = True
    decide.sweep(context(pool, E93_AGENT_DB_AUTHORITY), batch=False)
    assert sorted(decided) == [*range(41, 46), *range(101, 121)]
    assert decide._EVERY == [False]


def test_a_walk_decides_each_page_before_it_reads_the_next_one(monkeypatch: pytest.MonkeyPatch) -> None:
    """Review 1 of #5758. What a look found goes before the first page, and no more than a page of keys is kept. Red
    before: all pages were read before the first decision."""
    monkeypatch.setattr(decide, "BATCH", 2)
    order, pool = list[int | str](), FakePool([(REPO_ID, number) for number in range(41, 46)], {})

    def one(_connection: Any, _repo: UUID, number: int, _now: Any, _switches: Switches, **_told: Any) -> str:
        order.append(number)
        return "wait"

    monkeypatch.setattr(decide, "decide_switched", one)
    pool.batch_read = lambda: order.append("page")
    pool.paged = decide._EVERY[0] = True
    work = decide._Pass(context(pool, E93_AGENT_DB_AUTHORITY))
    work.find([(REPO_ID, 200)])
    work.everything()
    assert order == [200, "page", 41, 42, "page", 43, 44, "page", 45]
    assert work.decided == set(), "the walk keeps none of its own"


def test_a_find_goes_before_each_page_of_a_walk_without_turns(monkeypatch: pytest.MonkeyPatch) -> None:
    """Review 1 of #5758. Every pull request of the walk was decided by its name since it began, so none has a turn that
    decides it, but the step before each that is left out takes a find, and so does each read: 203, 206 and 209 go
    before one. Red before: each of them waited for all reads."""
    monkeypatch.setattr(decide, "BATCH", 2)
    opened = [(REPO_ID, number) for number in range(41, 47)]
    order, pool = list[int | str](), FakePool(opened, {})

    def one(_connection: Any, _repo: UUID, number: int, _now: Any, _switches: Switches, **_told: Any) -> str:
        order.append(number)
        return "wait"

    monkeypatch.setattr(decide, "decide_switched", one)
    pool.batch_read = lambda: order.append("page")
    pool.paged = True
    work = decide._Pass(context(pool, E93_AGENT_DB_AUTHORITY))
    work.walk = decide._Walk(decided=dict.fromkeys(opened, decide._OPEN))
    work.find([(REPO_ID, number) for number in range(200, 210)])
    work.everything()
    assert order == [200, "page", 201, 202, 203, "page", 204, 205, 206, "page", 207, 208, 209, "page"]


def test_a_walk_keeps_only_what_it_did_not_pass(monkeypatch: pytest.MonkeyPatch) -> None:
    """Review 1 of #5758. The walk stands at 43 and keeps two at most: 42 is behind it, 46 is one more and has its turn
    all the same, and 45, which no page lists, goes with the page after it. Red before: each stayed until the walk
    ended."""
    monkeypatch.setattr(decide, "BATCH", 1)
    monkeypatch.setattr(decide, "ASKED_MAX", 2)
    decided, kept = list[int](), dict[int, list[int]]()
    pool = FakePool([(REPO_ID, number) for number in (44, 46, 47)], {})
    walk = decide._Walk({decide._OPEN: (REPO_ID, 43)})

    def one(_connection: Any, _repo: UUID, number: int, _now: Any, _switches: Switches, **_told: Any) -> str:
        decided.append(number)
        kept[number] = sorted(number for _repo, number in walk.decided)
        return "wait"

    monkeypatch.setattr(decide, "decide_switched", one)
    pool.paged = True
    work = decide._Pass(context(pool, E93_AGENT_DB_AUTHORITY))
    work.walk = walk
    for number in (42, 44, 45, 46):
        work.decide((REPO_ID, number))
    assert sorted(walk.decided) == [(REPO_ID, 44), (REPO_ID, 45)]
    work.everything()
    assert decided == [42, 44, 45, 46, 46, 47]
    assert kept[47] == []


def test_a_walk_keeps_each_key_only_for_the_range_that_lists_it(monkeypatch: pytest.MonkeyPatch) -> None:
    """Review 1 of #5758. Seven open pull requests, three ended ones, and a walk that keeps two at most. During 45
    events name 41, which the walk passed, and 3, which ended. Red before: while the ended ones had not begun, the walk
    kept every open one it passed, its own turns too, so 3 found no room and had a second turn."""
    monkeypatch.setattr(decide, "ASKED_MAX", 2)
    decided, kept = list[int](), list[list[int]]()
    pool = FakePool([(REPO_ID, number) for number in range(41, 48)], {})

    def one(_connection: Any, _repo: UUID, number: int, _now: Any, _switches: Switches, **_told: Any) -> str:
        assert work.walk is not None
        decided.append(number)
        kept.append(sorted(number for _repo, number in work.walk.decided))
        if number == 45:
            for named in (3, 41):
                decide.again(REPO_ID, named)
        return "not_open" if number < 10 else "wait"

    monkeypatch.setattr(decide, "decide_switched", one)
    pool.ended_views = [(REPO_ID, number) for number in (1, 2, 3)]
    pool.paged = decide._EVERY[0] = True
    work = decide._Pass(context(pool, E93_AGENT_DB_AUTHORITY))
    work.sweep(batch=False)
    assert decided == [41, 42, 43, 44, 45, 3, 41, 46, 47, 1, 2]
    assert kept == [[]] * 6 + [[3]] * 5


def test_an_ended_one_of_the_batch_keeps_its_turn_in_the_walk(monkeypatch: pytest.MonkeyPatch) -> None:
    """42 ends between the page of the batch and its turn there, which writes no reviews into its view
    (`review_after_end`): only its turn in the walk does, so that one stays."""
    decided, pool = list[int](), FakePool([(REPO_ID, 41), (REPO_ID, 42)], {})

    def one(_connection: Any, _repo: UUID, number: int, _now: Any, _switches: Switches, **_told: Any) -> str:
        decided.append(number)
        if number == 41:
            pool.opened, pool.ended_views = [(REPO_ID, 41)], [(REPO_ID, 42)]
        return "wait" if number == 41 else "not_open"

    monkeypatch.setattr(decide, "decide_switched", one)
    pool.paged = decide._EVERY[0] = True
    decide.sweep(context(pool, E93_AGENT_DB_AUTHORITY))
    assert decided == [41, 42, 42]


WHOLE = ("wait", "ended")
"""The outcomes that wrote all they had to; `ended` with the reviews of the ended pull request."""
NOT_WHOLE = ("failed", decide.SUPERSEDED, "reviews failed")
"""Those that did not; the last one is `not_open`, and then its second transaction fails (`review_after_end`)."""
IN_BATCH = "ended in the batch"
"""An ended pull request the batch decided, which writes no reviews: not whole either."""


def answering(monkeypatch: pytest.MonkeyPatch, answer_of: Callable[[int], str]) -> list[int]:
    """Every decision from here on has the outcome `answer_of` its number; the numbers decided."""
    decided, answers = list[int](), list[str]()

    def one(_connection: Any, _repo: UUID, number: int, _now: Any, _switches: Switches, **_told: Any) -> str:
        decided.append(number)
        answers.append(answer_of(number))
        if answers[-1] == "failed":
            raise RuntimeError("the decision failed")
        return answers[-1] if answers[-1] in ("wait", decide.SUPERSEDED) else "not_open"

    def reviews(*_args: Any) -> None:
        if answers[-1] == "reviews failed":
            raise RuntimeError("the reviews failed")

    monkeypatch.setattr(decide, "decide_switched", one)
    monkeypatch.setattr(decide, "review_after_end", reviews)
    return decided


@pytest.mark.parametrize("turn", ["a find", "the batch", "the walk"])
def test_a_turn_is_left_out_only_while_the_last_decision_was_whole(monkeypatch: pytest.MonkeyPatch, turn: str) -> None:
    """Review 2 of #5758. 42 is decided one to three times before its turn, with every sequence of outcomes: it has the
    turn exactly when the last decision did not write all it had to. Red before: one whole decision left the turn out
    for good, so after `ended` and then `reviews failed` the view of an ended pull request kept its old reviews."""
    key, wrong, count = (REPO_ID, 42), dict[tuple[str, ...], int](), 0
    outcomes = (*WHOLE, *NOT_WHOLE, *((IN_BATCH,) if turn in ("a find", "the walk") else ()))
    for sequence in (found for length in (1, 2, 3) for found in product(outcomes, repeat=length)):
        known = [outcome for outcome in sequence if outcome != "failed"]
        ended = bool(known) and known[-1] not in ("wait", decide.SUPERSEDED)
        answers = iter([*sequence, "ended" if ended else "wait"])
        pool = FakePool([] if ended else [key], {})
        pool.ended_views, pool.paged = [key] if ended else [], True
        decided = answering(monkeypatch, partial(lambda left, _number: next(left), answers))
        work = decide._Pass(context(pool, E93_AGENT_DB_AUTHORITY, RECORDS_DECIDE))
        work.walk = decide._Walk() if turn == "the walk" else None
        if turn == "a find":
            work.find([key])
        for outcome in sequence:
            work._decide(key, named=outcome != IN_BATCH)
        if turn == "the batch":
            work.turn(key, work.decided, named=False)
        elif turn == "a find":
            work.late()
        else:
            work.everything()
        turns, count = len(decided) - len(sequence), count + 1
        if turns != (sequence[-1] not in WHOLE):
            wrong[sequence] = turns
    print(f"{turn}: {count} sequences of outcomes")
    assert wrong == {}


@pytest.mark.parametrize("second", [*WHOLE, *NOT_WHOLE])
def test_a_later_decision_that_wrote_nothing_gives_an_ended_one_its_turn_in_the_walk_back(
    monkeypatch: pytest.MonkeyPatch, second: str
) -> None:
    """Review 2 of #5758, its order. During the walk an event names the ended 7, whose decision writes its reviews; then
    a new review names it again, and that decision fails once, in either transaction, or is superseded. Red before: the
    walk left its turn out, and no cycle writes the reviews of an ended one."""
    answers = iter(["ended", second])
    decided = answering(monkeypatch, lambda number: next(answers, "ended") if number == 7 else named(number))

    def named(number: int) -> str:
        if number in (41, 42):
            decide.again(REPO_ID, 7)
        return "wait"

    pool = FakePool([(REPO_ID, number) for number in (41, 42, 43)], {})
    pool.ended_views, pool.paged, decide._EVERY[0] = [(REPO_ID, 7)], True, True
    decide.sweep(context(pool, E93_AGENT_DB_AUTHORITY, RECORDS_DECIDE), batch=False)
    assert decided == [41, 7, 42, 7, 43, *([] if second in WHOLE else [7])]


@pytest.mark.parametrize("outcome", ["whole", *NOT_WHOLE])
@pytest.mark.parametrize(
    "comes",
    ["the page", "the look before it", "the look beside it", "another decision before it"],
    ids=["at-the-page", "look-before", "look-beside", "other-decision"],
)
@pytest.mark.parametrize("turn", ["ended-walk", "open-walk", "batch", "find"])
def test_a_name_that_comes_before_a_turn_is_never_left_out_with_it(
    monkeypatch: pytest.MonkeyPatch, turn: str, comes: str, outcome: str
) -> None:
    """Review 2 of #5758. 7 was decided whole by its name, so its turn is to be left out. Then a new event names it
    during whatever runs right before that turn: the read of its page, the look ahead of the turn, the one beside it or
    the decision of 99, and the first decision after that has each outcome. 7 ends with a whole decision, and has no
    second one when that is whole. Red before for the batch and both walks: the turn was left out before the name was
    taken, which then went before the turn of 8, where its decision failed, and no other turn of 7 was left. One order
    of them is that of the review: the ended 7, the read of its page and the reviews that fail."""
    job, looks = Simulated(monkeypatch), [0]
    job.context.config = context(job.pool, E93_AGENT_DB_AUTHORITY, RECORDS_DECIDE).config
    whole, ended = "ended" if turn == "ended-walk" else "wait", turn == "ended-walk"
    answers, found = iter([whole, whole if outcome == "whole" else outcome]), [[(REPO_ID, 7)]] if turn == "find" else []

    def answer(number: int) -> str:
        job.spend(0.01)
        if number == 99:
            decide.again(REPO_ID, 7)
        return next(answers, whole) if number == 7 else whole

    def look(_pool: Any, _now: Any) -> tuple[int, list[tuple[UUID, int]]]:
        job.spend(0.06)
        looks[0] = max(0, looks[0] - 1)
        if looks[0]:  # another view ages during this look, so the next one runs beside the step
            decide._TOLD.append(job.at - 0.01)
        elif armed:
            armed.clear()
            decide.again(REPO_ID, 7)
        return (1, found.pop()) if found else (0, [])

    armed, original = list[bool](), decide._Pass.page
    statement = decide._ENDED_VIEWS if ended else decide._OPEN

    def page(work: Any, sql: str, after: tuple[UUID, int]) -> list[tuple[UUID, int]]:
        listed = original(work, sql, after)
        if sql == statement and after == decide.FIRST:
            job.spend(0.1)
            if comes == "the page":
                decide.again(REPO_ID, 7)
            elif comes == "another decision before it":
                decide.again(REPO_ID, 99)
            else:
                armed.append(True)
                looks[0] = 2 if comes == "the look beside it" else 1
                decide._TOLD.append(job.at - 0.01)
        return listed

    monkeypatch.setattr(decide, "age", look)
    monkeypatch.setattr(decide._Pass, "page", page)
    decided = answering(monkeypatch, answer)
    numbers = [8, 9] if turn == "find" else [7, 8]
    job.pool.opened = [(REPO_ID, 41)] if ended else [(REPO_ID, number) for number in numbers]
    job.pool.ended_views = [(REPO_ID, number) for number in numbers] if ended else []
    job.pool.paged, decide._EVERY[0] = True, turn in ("ended-walk", "open-walk")
    decide.again(REPO_ID, 7)
    decide.sweep(job.context, batch=turn in ("batch", "find"))
    assert decided[0] == 7
    assert not armed, "the name came"
    assert decided.count(7) == (2 if outcome == "whole" else 3), decided
    assert next(answers, None) is None, "the name was decided with its outcome, and what follows is whole"
    assert not decide._ASKED


def test_the_turn_of_the_batch_answers_a_name_as_a_named_one(monkeypatch: pytest.MonkeyPatch) -> None:
    """Review 2 of #5758, the same class. 7 was decided and has ended, and its name comes right before its turn in the
    batch, which else writes no reviews of an ended one: here it does, so the name is answered and not decided again."""
    decided = answering(monkeypatch, lambda _number: "ended")
    work = decide._Pass(context(FakePool([], {}), E93_AGENT_DB_AUTHORITY, RECORDS_DECIDE))
    work.decided.add((REPO_ID, 7))
    decide._ASKED[(REPO_ID, 7)] = None
    work._own((REPO_ID, 7), has=lambda: False, named=False)
    assert (decided, decide._ASKED) == ([7], {})


class Raising:
    """Every decision stores a change, and the first one of `number` is followed by an error: in `decide.stored`, or in
    the frame that is due then."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch, number: int, where: str, outcome: str = "wait") -> None:
        self.decided, self.number, self.where, self.outcome = list[int](), number, where, outcome
        self.names, self.left = list[int](), 1
        monkeypatch.setattr(decide, "TELL_SECONDS", 0.0)
        monkeypatch.setattr(decide, "decide_switched", self.one)
        monkeypatch.setattr(decide, "stored", lambda *_args: self.follows("stored"))
        monkeypatch.setattr("agent_hub.pulls.frames.send", lambda _orgs: self.follows("the frame"))

    def one(self, _connection: Any, _repo: UUID, number: int, _now: Any, _switches: Switches, *, told: Any) -> str:
        self.decided.append(number)
        told(decide.Decision("wait", HEAD, ("checks",), tell=ORG_ID, ages=NOW))
        for name in self.names if number == 41 else ():
            decide.again(REPO_ID, name)
        return self.outcome if number == self.number else "wait"

    def follows(self, where: str) -> None:
        if where == self.where and self.decided[-1:] == [self.number] and self.left:
            self.left = 0
            raise RuntimeError("after the decision")


@pytest.mark.parametrize("where", ["stored", "the frame"])
@pytest.mark.parametrize("outcome", ["wait", decide.SUPERSEDED])
def test_a_name_stays_when_an_error_follows_a_turn_that_is_not_whole(
    monkeypatch: pytest.MonkeyPatch, outcome: str, where: str
) -> None:
    """Review 1 of #5758. 7 is named right at its turn, which takes the name; the decision stores nothing of its own,
    and then an error follows. Red before: the name was gone, where it had stayed for the next pass."""
    raising = Raising(monkeypatch, 7, where, outcome)
    work = decide._Pass(context(FakePool([], {}), E93_AGENT_DB_AUTHORITY))
    decide._ASKED[(REPO_ID, 7)] = None
    with pytest.raises(RuntimeError, match="after the decision"):
        work._own((REPO_ID, 7), has=lambda: False, named=True)
    assert raising.decided == [7]
    assert list(decide._ASKED) == ([] if outcome == "wait" else [(REPO_ID, 7)])


@pytest.mark.parametrize("where", ["stored", "the frame"])
@pytest.mark.parametrize("come", ["before the pass", "during it"])
def test_the_names_behind_an_error_stay(monkeypatch: pytest.MonkeyPatch, come: str, where: str) -> None:
    """Review 1 of #5758, the same shape: a pass takes the names 1 to 3 at once, and an error follows the decision of 1.
    Red before: 2 and 3 were gone, and no event says them again."""
    raising = Raising(monkeypatch, 1, where)
    pool = FakePool([(REPO_ID, 41), (REPO_ID, 42)] if come == "during it" else [], {})
    decide._BATCH_AT[0] = 0.0 if come == "during it" else decide._monotonic() + decide.INTERVAL_SECONDS
    raising.names = [1, 2, 3]
    for name in raising.names if come == "before the pass" else ():
        decide.again(REPO_ID, name)
    with pytest.raises(RuntimeError, match="after the decision"):
        decide.run(context(pool, E93_AGENT_DB_AUTHORITY))
    assert raising.decided == [*([41] if come == "during it" else []), 1]
    assert sorted(decide._ASKED) == [(REPO_ID, 2), (REPO_ID, 3)]
    decide.run(context(pool, E93_AGENT_DB_AUTHORITY))
    assert raising.decided[-2:] == [2, 3]
    if come == "during it":
        assert decide._after[0] == (REPO_ID, 41), "the turn of 42 did not come"


@pytest.mark.parametrize("where", ["stored", "the frame"])
def test_the_turns_of_the_batch_behind_an_error_come_with_the_next_one(
    monkeypatch: pytest.MonkeyPatch, where: str
) -> None:
    """Review 1 of #5758, the same shape: the batch read 41 and 42, and an error follows the decision of 41. Red before:
    its position was behind both already, so 42 waited for the next cycle. 41 had its turn and keeps none waiting."""
    monkeypatch.setattr(decide, "BATCH", 2)
    raising = Raising(monkeypatch, 41, where)
    pool = FakePool([(REPO_ID, number) for number in range(41, 45)], {})
    pool.paged = True
    with pytest.raises(RuntimeError, match="after the decision"):
        decide.sweep(context(pool, E93_AGENT_DB_AUTHORITY))
    for _batch in range(2):
        decide.sweep(context(pool, E93_AGENT_DB_AUTHORITY))
    assert raising.decided == [41, 42, 43, 44]


def failing_read(monkeypatch: pytest.MonkeyPatch, fails: list[tuple[str, int] | None]) -> list[str]:
    """The read of a page fails where `fails[0]` names its statement and how many reads of that came before it; the
    statements read, which a test clears before each try."""
    original, reads = decide._Pass.page, list[str]()

    def page(work: Any, statement: str, after: tuple[UUID, int]) -> list[tuple[UUID, int]]:
        place = (statement, reads.count(statement))
        reads.append(statement)
        if place == fails[0]:
            raise RuntimeError("the page failed")
        return original(work, statement, after)

    monkeypatch.setattr(decide._Pass, "page", page)
    return reads


@pytest.mark.parametrize("later", [0.1, 0.25], ids=["before the walk may be tried", "when it may"])
def test_a_closed_one_is_ended_after_a_walk_whose_open_page_failed(
    monkeypatch: pytest.MonkeyPatch, later: float
) -> None:
    """Review 2 of #5758, its order. 7 is closed with a live verdict, and more were named than are kept. The read of the
    open ones fails; then the name of an open one wakes the job, where the batch is a minute away. The walk begins with
    the first page again, so 7 is decided and its verdict ended, as it always was. Red before: the ended ones had their
    turn in the pass that failed, whose error came before the end, and no later walk went there."""
    at, ends = [1000.0], list[float]()
    monkeypatch.setattr(decide, "_monotonic", lambda: at[0])

    def end(*_args: Any) -> int:
        ends.append(at[0])
        return 0

    monkeypatch.setattr(decide, "end", end)
    decided = answering(monkeypatch, lambda number: "ended" if number == 7 else "wait")
    failing_read(monkeypatch, [(decide._OPEN, 0)])
    pool = FakePool([(REPO_ID, 42)], {})
    pool.ended_views, pool.paged, decide._EVERY[0] = [(REPO_ID, 7)], True, True
    decide._BATCH_AT[0] = at[0] + decide.INTERVAL_SECONDS
    with pytest.raises(RuntimeError, match="the page failed"):
        decide.run(context(pool, E93_AGENT_DB_AUTHORITY, RECORDS_DECIDE))
    assert (decided, ends) == ([], []), "nothing of the other statement runs in that pass"
    at[0] += later
    decide.again(REPO_ID, 42)
    decide.run(context(pool, E93_AGENT_DB_AUTHORITY, RECORDS_DECIDE))
    if at[0] < 1000.25 and not ends:
        assert decided == [42]
        at[0] = 1000.25
        decide.run(context(pool, E93_AGENT_DB_AUTHORITY, RECORDS_DECIDE))
    assert (sorted(set(decided)), decided.count(7)) == ([7, 42], 1)
    assert len(ends) == 1


@pytest.mark.parametrize("named", [None, 42, 2], ids=["no event", "an open one named", "an ended one named"])
def test_a_walk_after_failed_pages_decides_every_one_and_ends(
    monkeypatch: pytest.MonkeyPatch, named: int | None
) -> None:
    """Review 2 of #5758. Three open and two ended pull requests, one a page. A page fails at every position of both
    statements in one try or in two, where the decisions before it are whole or fail, and an event names one of them
    before the next try. Each try decides what comes before its page, in the order of the pages, and ends nothing; the
    one that succeeds decides every one, once and whole, and then the ended decisions end."""
    at, ends, count, wrong = [1000.0], list[float](), 0, list[Any]()
    monkeypatch.setattr(decide, "_monotonic", lambda: at[0])

    def end(*_args: Any) -> int:
        ends.append(at[0])
        return 0

    monkeypatch.setattr(decide, "end", end)
    monkeypatch.setattr(decide, "BATCH", 1)
    monkeypatch.setattr(decide.LOG, "disabled", True)
    opened, ended, fails = [41, 42, 43], [1, 2], list[tuple[str, int] | None]([None])
    before = {(decide._OPEN, page): opened[:page] for page in range(4)}
    before |= {(decide._ENDED_VIEWS, page): [*opened, *ended[:page]] for page in range(3)}
    whole, breaks = [True], [""]
    answers = dict.fromkeys(opened, "wait") | dict.fromkeys(ended, "ended")
    decided = answering(monkeypatch, lambda number: answers[number] if whole[0] else breaks[0])
    reads = failing_read(monkeypatch, fails)
    pool = FakePool([(REPO_ID, number) for number in opened], {})
    pool.ended_views, pool.paged = [(REPO_ID, number) for number in ended], True

    def run() -> tuple[list[int], int]:
        for kept in (decided, ends, reads):
            kept.clear()
        with suppress(RuntimeError) if fails[0] else nullcontext():
            decide.run(context(pool, E93_AGENT_DB_AUTHORITY, RECORDS_DECIDE))
        return list(decided), len(ends)

    for first, second, breaks[0] in product(before, (None, *before), ("", "failed", "reviews failed")):
        decide._EVERY[0], decide._BATCH_AT[0] = True, at[0] + 1000.0
        found, expected = list[Any](), list[Any]()
        for place in (one for one in (first, second) if one):
            whole[0], fails[0] = not breaks[0], place
            found.append(run())
            expected.append((before[place], 0))
            if named is not None:
                whole[0], fails[0] = True, None
                decide.again(REPO_ID, named)
                found.append(run())
                expected.append(([named], int(named in ended)))
            at[0] += decide.RETRY_SECONDS
        whole[0], fails[0] = True, None
        found.append(run())
        expected.append(([*opened, *ended], 1))
        if found != expected or decide._EVERY[0]:
            wrong.append((first, second, breaks[0], found))
        count, at[0] = count + 1, at[0] + decide.RETRY_SECONDS
    print(f"failing pages: {count} combinations")
    assert wrong == []


@pytest.mark.parametrize("turn", ["its name", "the walk"])
def test_an_open_one_is_not_repeated_as_a_find(monkeypatch: pytest.MonkeyPatch, turn: str) -> None:
    """Review 2 of #5758. 42 is named behind the position of the walk and superseded, or 44 fails in its own turn. Red
    before: each was decided a second time at once, although the batch covers both. Nor does either leave a walk."""
    number, answer = (42, decide.SUPERSEDED) if turn == "its name" else (44, "failed")

    def one(asked: int) -> str:
        if asked == 45 and turn == "its name":
            decide.again(REPO_ID, number)
        return answer if asked == number and (turn == "the walk" or 45 in decided) else "wait"

    decided = answering(monkeypatch, one)
    pool = FakePool([(REPO_ID, 42), (REPO_ID, 44), (REPO_ID, 45)], {})
    pool.paged = decide._EVERY[0] = True
    decide.sweep(context(pool, E93_AGENT_DB_AUTHORITY, RECORDS_DECIDE), batch=False)
    assert decided == [42, 44, 45, *([42] if turn == "its name" else [])]
    assert (decide._EVERY, decide._UNWALKED) == ([False], [0])


def test_a_find_decided_beside_its_look_is_one_again_when_a_later_decision_fails(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Review 2 of #5758, the same class: what the decision beside a look settled (`_Pass.seen`) is left out only while
    no later decision failed."""
    decided = answering(monkeypatch, lambda _number: "failed" if len(decided) == 1 else "wait")
    work = decide._Pass(context(FakePool([], {}), E93_AGENT_DB_AUTHORITY))
    look = decide._Look(work.context)
    look.renewed = [(REPO_ID, 42)]
    work.seen(look, {(REPO_ID, 42)})
    work.late()
    assert decided == []
    work.decide((REPO_ID, 42))
    for _call in range(2):
        work.late()
    assert decided == [42, 42]


def test_an_error_after_the_commit_keeps_what_the_pages_are_told(monkeypatch: pytest.MonkeyPatch) -> None:
    """The same class, an error outside the transactions: the decision is stored, so it counts, and its frame goes out
    with the end of the pass. Red before: the frame was lost."""

    def one(*_args: Any, told: Any) -> str:
        told(decide.Decision("wait", HEAD, ("checks",), tell=ORG_ID, ages=NOW))
        return "wait"

    def broken(*_args: Any) -> None:
        raise RuntimeError("after the commit")

    sent = frames_of(monkeypatch)
    monkeypatch.setattr(decide, "decide_switched", one)
    monkeypatch.setattr(decide, "stored", broken)
    decide._BATCH_AT[0] = decide._monotonic() + decide.INTERVAL_SECONDS
    decide.again(REPO_ID, 42)
    with pytest.raises(RuntimeError, match="after the commit"):
        decide.run(context(FakePool([], {}), E93_AGENT_DB_AUTHORITY))
    assert sent == [{ORG_ID}]


@pytest.mark.parametrize(
    ("brings", "frame_before"),
    [("outdated", False), ("named", False), ("outdated", True), ("aged", True)],
    ids=[
        "a look at every view follows",
        "a named decision alone follows",
        "a frame went out right before",
        "after that frame a view ages",
    ],
)
def test_a_change_of_the_walk_reaches_its_pages_before_what_events_bring(
    monkeypatch: pytest.MonkeyPatch, brings: str, frame_before: bool
) -> None:
    """Review 2 of #5758, KONZEPT E-105. 43, on the second page, changes 270 ms after the pass began, and events follow:
    a look, the step back and a named decision take 400 ms each. Red before: the read of that page, with nothing to
    tell, began the wait of its frame anew, which came after all of them. Right after another frame the change waits
    for its time and the step that runs then, and for no second one."""
    at, looks, waited, changed_at = [1000.0], list[float](), list[float](), list[float]()
    monkeypatch.setattr(decide, "_monotonic", lambda: at[0])
    monkeypatch.setattr(decide, "BATCH", 2)

    def send(_orgs: Any) -> None:
        waited.extend(at[0] - since for since in changed_at)
        changed_at.clear()

    def look(_pool: Any, _now: Any) -> tuple[int, list[tuple[UUID, int]]]:
        at[0] += 0.4 if looks else 0.0
        looks.append(at[0])
        return 0, []

    def back(*_args: Any, **_named: Any) -> list[Any]:
        at[0] += 0.4
        return []

    def one(_connection: Any, _repo: UUID, number: int, _now: Any, _switches: Switches, *, told: Any) -> str:
        at[0] += {41: 0.25, 43: 0.02, 44: 0.4, 99: 0.4}.get(number, 0.0)
        if number == 43 or (number == 41 and frame_before):
            changed_at.append(at[0])
            told(decide.Decision("wait", HEAD, ("checks",), tell=ORG_ID))
        if number == 43 and brings != "aged":
            decide.again(REPO_ID, 99)
        if number == 43 and brings == "outdated":
            decide.outdated()
        return "wait"

    monkeypatch.setattr("agent_hub.pulls.frames.send", send)
    monkeypatch.setattr(decide, "wake", lambda _name, after=0.0: True)  # without the job's loop `outdated` is dropped
    monkeypatch.setattr(decide, "age", look)
    monkeypatch.setattr(decide, "_readable", back)
    monkeypatch.setattr(decide, "decide_switched", one)
    decide._AGES[:] = [1000.26] if brings == "aged" else []
    pool = FakePool([(REPO_ID, number) for number in range(41, 45)], {})
    pool.paged = decide._EVERY[0] = True
    decide.sweep(context(pool, E93_AGENT_DB_AUTHORITY), batch=False)
    assert (len(waited), changed_at) == (2 if frame_before else 1, [])
    print(f"a change before what events bring: told after {max(waited) * 1000:.0f} ms, looks at {looks}")
    assert (len(looks) > 1 and looks[1] == pytest.approx(1000.67)) == (brings != "named"), "the look follows the change"
    assert max(waited) <= decide.TELL_SECONDS + (0.4 if frame_before else 0.0)


def test_looks_in_a_row_bring_no_frame_each(monkeypatch: pytest.MonkeyPatch) -> None:
    """Review 1 of #5758. A view ages every 50 ms, so a look goes before each decision, and each of these takes 60 ms
    and changes a page. Red before: each look sent the change of the decision before it in a frame of its own."""
    at, looks, sent = [1000.0], list[float](), list[float]()
    waited, changed_at = list[float](), list[float]()
    monkeypatch.setattr(decide, "_monotonic", lambda: at[0])

    def send(_orgs: Any) -> None:
        sent.append(at[0])
        waited.extend(at[0] - since for since in changed_at)
        changed_at.clear()

    def look(_pool: Any, _now: Any) -> tuple[int, list[tuple[UUID, int]]]:
        looks.append(at[0])
        at[0] += 0.001
        return 0, []

    def one(*_args: Any, told: Any) -> str:
        at[0] += 0.06
        changed_at.append(at[0])
        told(decide.Decision("wait", HEAD, ("checks",), tell=ORG_ID))
        return "wait"

    monkeypatch.setattr("agent_hub.pulls.frames.send", send)
    monkeypatch.setattr(decide, "age", look)
    monkeypatch.setattr(decide, "decide_switched", one)
    decide._KNOWN[0], decide._AGES[:] = True, [1000.0 + 0.05 * number for number in range(1, 41)]
    decide.sweep(context(FakePool([(REPO_ID, number) for number in range(1, 21)], {}), E93_AGENT_DB_AUTHORITY))
    print(f"looks in a row: {len(looks)} looks, {len(sent)} frames, longest wait {max(waited) * 1000:.0f} ms")
    assert len(looks) >= 15, "a look before each decision"
    assert (len(waited), changed_at) == (20, [])
    assert all(later - sooner >= decide.TELL_SECONDS for sooner, later in pairwise(sent[:-1]))
    assert max(waited) <= decide.TELL_SECONDS + 0.061


@pytest.mark.parametrize("takes", [0.0, 0.2])
def test_what_a_walk_stored_before_its_page_failed_is_told(monkeypatch: pytest.MonkeyPatch, takes: float) -> None:
    """Review 1 of #5758. 1 to 3, the first page, each store a change, the read of the second one fails, and the pass
    raises: the frames before it named all of them, since no later pass does."""
    at, told_of, changed = [1000.0], list[int](), list[int]()
    monkeypatch.setattr(decide, "_monotonic", lambda: at[0])
    monkeypatch.setattr(decide, "BATCH", 3)

    def send(_orgs: Any) -> None:
        told_of.extend(changed)
        changed.clear()

    def one(_connection: Any, _repo: UUID, number: int, _now: Any, _switches: Switches, *, told: Any) -> str:
        at[0] += takes
        changed.append(number)
        told(decide.Decision("wait", HEAD, ("checks",), tell=ORG_ID))
        return "wait"

    monkeypatch.setattr("agent_hub.pulls.frames.send", send)
    monkeypatch.setattr(decide, "decide_switched", one)
    failing_read(monkeypatch, [(decide._OPEN, 1)])
    pool = FakePool([(REPO_ID, number) for number in (1, 2, 3)], {})
    pool.paged = decide._EVERY[0] = True
    decide._BATCH_AT[0] = 1000.0 + decide.INTERVAL_SECONDS
    with pytest.raises(RuntimeError, match="the page failed"):
        decide.run(context(pool, E93_AGENT_DB_AUTHORITY))
    assert (told_of, changed) == ([1, 2, 3], [])


def test_a_look_that_failed_reports_how_late_its_marks_were(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """Review 2 of #5758. The first batch marks a view 1.1 s after its age, the second one fails 5 s later: what it took
    to fail is not counted. Red before: nothing was logged, and the repeat finds no view to mark."""
    at, begun = [1001.1], list[float]()
    monkeypatch.setattr(decide, "_monotonic", lambda: at[0])
    monkeypatch.setattr(decide, "AGED_BATCH", 1)

    @contextmanager
    def opened(pool: Any) -> Iterator[Any]:
        begun.append(at[0])
        if len(begun) == 2:
            at[0] += 5.0
            raise RuntimeError("the transaction failed")
        with transaction(pool) as connection:
            yield connection

    monkeypatch.setattr(decide, "transaction", opened)
    pool = FakePool([], {})
    pool.aged, decide._AGES[:] = [(REPO_ID, 99, NOW, VIEW, False, ORG_ID)], [1000.0]
    work = decide._Pass(context(pool, E93_AGENT_DB_AUTHORITY))
    for _look in range(2):
        work.look()
    late = [record.getMessage() for record in caplog.records if "evaluation.decide late" in record.getMessage()]
    assert late == ["evaluation.decide late: 1 stored views marked 1.10 s after the first one aged"]
    assert (len(begun), decide._FAILED) == (3, [0])


def test_no_frame_waits_for_a_page_of_the_walk(monkeypatch: pytest.MonkeyPatch) -> None:
    """Review 2 of #5758, KONZEPT E-105. Every decision of the batch and the walk is quick and changes a page, and each
    read of a page takes 400 ms. Red before: the frame of the batch waited for every read, 1.2 s."""
    at, stored_at, waited = [1000.0], list[float](), list[float]()
    monkeypatch.setattr(decide, "_monotonic", lambda: at[0])
    monkeypatch.setattr(decide, "BATCH", 2)

    def send(_orgs: Any) -> None:
        waited.extend(at[0] - since for since in stored_at)
        stored_at.clear()

    def one(*_args: Any, told: Any) -> str:
        at[0] += 0.01
        stored_at.append(at[0])
        told(decide.Decision("wait", HEAD, ("checks",), tell=ORG_ID))
        return "wait"

    def read() -> None:
        at[0] += 0.4

    monkeypatch.setattr("agent_hub.pulls.frames.send", send)
    monkeypatch.setattr(decide, "decide_switched", one)
    pool = FakePool([(REPO_ID, number) for number in range(41, 48)], {})
    pool.batch_read, pool.paged, decide._EVERY[0] = read, True, True
    decide.sweep(context(pool, E93_AGENT_DB_AUTHORITY))
    assert (len(waited), stored_at) == (7, [])
    print(f"frames during a walk of slow pages: longest wait {max(waited) * 1000:.0f} ms")
    assert max(waited) <= decide.TELL_SECONDS


@pytest.mark.parametrize("later", [False, True], ids=["an overrun before the sweep", "one more after the find"])
@pytest.mark.parametrize("batch", [False, True], ids=["without the batch", "with the batch"])
def test_a_find_of_the_look_before_a_walk_has_no_turn_in_it(
    monkeypatch: pytest.MonkeyPatch, batch: bool, later: bool
) -> None:
    """Review 2 of #5758. The overrun was there when the sweep began, whose look finds 42: that decision, and each of
    the batch, already read what the lost names said. Those lost after it can have named 42 again. Red before: the walk
    decided 42 again in the first case too."""
    decided, pool = list[int](), FakePool([(REPO_ID, number) for number in (41, 42, 43)], {})

    def one(_connection: Any, _repo: UUID, number: int, _now: Any, _switches: Switches, **_told: Any) -> str:
        decided.append(number)
        if later and len(decided) == 1:
            decide._EVERY[0] = True
        return "wait"

    found = [[(REPO_ID, 42)]]
    monkeypatch.setattr(decide, "age", lambda _pool, _now: (1, found.pop()) if found else (0, []))
    monkeypatch.setattr(decide, "decide_switched", one)
    pool.paged = decide._EVERY[0] = True
    decide.sweep(context(pool, E93_AGENT_DB_AUTHORITY), batch=batch)
    first = [42, 41, 43] if batch or not later else [42]
    assert decided == [*first, *([41, 42, 43] if later else [])]


@pytest.mark.parametrize("named", [False, True], ids=["as finds", "and by an event"])
@pytest.mark.parametrize("owed", ["the batch", "every pull request"])
def test_a_find_that_is_also_a_key_of_the_walk_is_decided_once(
    monkeypatch: pytest.MonkeyPatch, owed: str, named: bool
) -> None:
    """Review 2 of #5722. A look finds 200 to 202; while the tail decides 200, a walk becomes due whose first key is
    201, and with `named` an event names its last one, 300, during that of 201. Red before: what goes ahead of a turn
    decided 201, and then its turn did again."""
    job, decided = Simulated(monkeypatch), list[int]()
    job.read, job.ages_at = 0.0, 0.05

    def look(_pool: Any, _now: Any) -> tuple[int, list[tuple[UUID, int]]]:
        aged = job.at > job.ages_at and not job.marks
        job.spend(0.1)
        job.marks += [job.at] if aged else []
        return int(aged), [(REPO_ID, number) for number in (200, 201, 202)] if aged else []

    def one(_connection: Any, _repo: UUID, number: int, _now: Any, _switches: Switches, **_told: Any) -> str:
        decided.append(number)
        job.spend(0.1)
        if number == 200 and owed == "the batch":
            decide._BATCH_AT[0] = job.at
        elif number == 200:
            decide._EVERY[0] = True
        if number == 201 and named and decided.count(201) == 1:
            decide.again(REPO_ID, 300)
        return "wait"

    monkeypatch.setattr(decide, "age", look)
    monkeypatch.setattr(decide, "decide_switched", one)
    job.pool.next_built, decide._KNOWN[0], decide._AGES[:] = job.built(), True, [job.ages_at]
    decide._BATCH_AT[0], decide._LOOKED[0] = decide.INTERVAL_SECONDS, (0.0, NOW)
    job.pool.opened, job.pool.paged = [(REPO_ID, 201), (REPO_ID, 300)], True
    for number in (1, 2):
        decide.again(REPO_ID, number)
    decide.run(job.context)
    print(f"{owed} over the keys of finds: decided {decided}")
    assert decided == [1, 2, 200, 201, *((300, 202) if named else (202, 300))]


@pytest.mark.parametrize(
    ("fails", "number"), [(2, 99), (3, 77)], ids=["a look at every view", "the step back after it"]
)
def test_what_was_stored_before_a_later_batch_failed_is_decided(
    monkeypatch: pytest.MonkeyPatch, fails: int, number: int
) -> None:
    """Review 2 of #5592. One view per transaction; the one after the first that found something fails. Red before: the
    pull request of the committed one was lost, and no later look finds its view again, so it waited for the cycle."""
    begun, decided, original, sent = list[int](), list[int](), transaction, frames_of(monkeypatch)

    @contextmanager
    def opened(pool: Any) -> Iterator[Any]:
        begun.append(len(begun) + 1)
        if begun[-1] == fails:
            raise RuntimeError("the transaction failed")
        with original(pool) as connection:
            yield connection

    def one(_connection: Any, _repo: UUID, number: int, _now: Any, _switches: Switches, **_told: Any) -> str:
        decided.append(number)
        return "wait"

    monkeypatch.setattr(decide, "AGED_BATCH", 1)
    monkeypatch.setattr(decide, "transaction", opened)
    monkeypatch.setattr(decide, "decide_switched", one)
    pool = FakePool([], {})
    if number == 99:
        pool.aged = [(REPO_ID, 99, NOW, VIEW, True, ORG_ID)]
    else:
        pool.readable = [(REPO_ID, 77, NOW, None, ORG_ID, *(None,) * 11)]
    counted = decide.sweep(context(pool, E93_AGENT_DB_AUTHORITY), batch=number == 77)
    assert decided == [number]
    assert (counted.get(decide.AGED), sent, decide._FAILED) == (
        (1, [{ORG_ID}], [1]) if number == 99 else (None, [], [0])
    ), "a look that failed is repeated all the same"


def test_a_pass_that_raises_tells_the_pages_what_it_stored(monkeypatch: pytest.MonkeyPatch) -> None:
    """Review 2 of #5592. The batch stores a change and the end of the ended ones fails right after it. Red before: the
    organization was dropped with the pass, and no later one tells it, since nothing changes again."""
    monkeypatch.setattr(decide, "_monotonic", lambda: 1000.0)
    monkeypatch.setattr(decide, "end", _broken)
    sent = frames_of(monkeypatch)

    def one(*_args: Any, told: Any) -> str:
        told(decide.Decision("wait", HEAD, ("checks",), tell=ORG_ID))
        return "wait"

    monkeypatch.setattr(decide, "decide_switched", one)
    with pytest.raises(ValueError, match="not for the log"):
        decide.run(context(FakePool([(REPO_ID, 42)], {}), E93_AGENT_DB_AUTHORITY))
    assert sent == [{ORG_ID}]


def test_facts_outdated_during_a_look_bring_the_next_one_without_a_pause(monkeypatch: pytest.MonkeyPatch) -> None:
    """Review 2 of #5722, the order `EXPIRY_SECONDS` does not space: an event outdates facts during a look of 10 ms in a
    pass that began half a second ago. It may have missed that view, so every view is looked at once more at once."""
    job, looks = Simulated(monkeypatch), list[float]()
    job.read, job.takes = 0.0, (0.0, 0.5, 0.5)

    def look(_pool: Any, _now: Any) -> tuple[int, list[tuple[UUID, int]]]:
        looks.append(job.at)
        job.spend(0.01)
        if len(looks) == 2:
            decide.outdated()
        return 0, []

    monkeypatch.setattr(decide, "age", look)
    job.pool.opened = [(REPO_ID, 1), (REPO_ID, 2)]
    job.run()
    assert looks == [pytest.approx(at, abs=0.001) for at in (0.0, 0.51, 0.52)]
    assert looks[2] - looks[1] < decide.EXPIRY_SECONDS


def test_a_new_review_record_begins_the_next_pass_with_its_pull_request(monkeypatch: pytest.MonkeyPatch) -> None:
    """KONZEPT E-101: the entries of the reviews are stored, so the view follows a record with the next pass and not
    with the pull request's turn in the cycle. Each name counts once, for one pass, and moves the cycle nowhere."""
    woken: list[str] = []
    monkeypatch.setattr(decide, "wake", woken.append)
    monkeypatch.setattr(decide, "BATCH", 2)
    decided: list[int] = []

    def one(_connection: Any, _repo: UUID, number: int, _now: Any, _switches: Switches, **_told: Any) -> str:
        decided.append(number)
        return "wait"

    monkeypatch.setattr(decide, "decide_switched", one)
    pool = FakePool([(REPO_ID, 42), (REPO_ID, 43)], {})
    for number in (43, 99, 43):
        decide.again(REPO_ID, number)
    assert woken == [decide.JOB] * 3
    assert decide.sweep(context(pool, E93_AGENT_DB_AUTHORITY)) == {"wait": 3}
    assert decided == [43, 99, 42]
    assert decide._after[0] == (REPO_ID, 43), "the position is that of the batch"
    decide.sweep(context(pool, E93_AGENT_DB_AUTHORITY))
    assert decided[3:] == [42, 43]


def test_an_event_during_a_pass_is_decided_before_its_next_pull_request(monkeypatch: pytest.MonkeyPatch) -> None:
    """KONZEPT E-105. Red before: the name waited for the end of the whole pass. What makes facts decide or not is
    looked at once more in the same pass, `SPACING_SECONDS` after the last look at the earliest."""
    at = [1000.0]
    monkeypatch.setattr(decide, "_monotonic", lambda: at[0])
    monkeypatch.setattr(decide, "wake", lambda _name, after=0.0: True)
    decided: list[int] = []
    pool = FakePool([(REPO_ID, 42), (REPO_ID, 43), (REPO_ID, 44)], {})

    def one(_connection: Any, _repo: UUID, number: int, _now: Any, _switches: Switches, **_told: Any) -> str:
        decided.append(number)
        if number == 42:
            decide.again(REPO_ID, 99)
            decide.outdated()
            pool.readable = [(REPO_ID, 77, NOW, None, ORG_ID, *(None,) * 11)]
        if number == 99:
            at[0] += decide.SPACING_SECONDS
        return "wait"

    monkeypatch.setattr(decide, "decide_switched", one)
    decide.sweep(context(pool, E93_AGENT_DB_AUTHORITY))
    assert decided == [42, 99, 43, 77, 44]
    assert len([sql for sql, _params in pool.asked if sql == decide._AGED]) == 2
    assert (decide._ASKED, decide._OUTDATED) == ({}, [False])


def _looks(pool: FakePool) -> int:
    return len([sql for sql, _params in pool.asked if sql == decide._AGED])


def test_a_long_pass_looks_for_aged_views_between_its_decisions(monkeypatch: pytest.MonkeyPatch) -> None:
    """Review 1 of #4848. Red before: a view that aged during a pass waited for its end and up to a minute more. One
    beside newer facts that the look of the very last decision finds is decided in the same pass as well."""
    at = [1000.0]
    monkeypatch.setattr(decide, "_monotonic", lambda: at[0])
    sent = frames_of(monkeypatch)
    decided: list[int] = []
    pool = FakePool([(REPO_ID, 42), (REPO_ID, 43), (REPO_ID, 44)], {})

    def one(_connection: Any, _repo: UUID, number: int, _now: Any, _switches: Switches, **_told: Any) -> str:
        decided.append(number)
        at[0] += 0.3
        if number == 43:
            pool.aged = [(REPO_ID, 99, NOW, VIEW, True, ORG_ID)]
        return "wait"

    monkeypatch.setattr(decide, "decide_switched", one)
    assert decide.sweep(context(pool, E93_AGENT_DB_AUTHORITY)) == {decide.AGED: 1, "wait": 4}
    assert decided == [42, 43, 44, 99]
    assert sent == [{ORG_ID}], "its page is told before the next decision"
    assert _looks(pool) == 2, "at the start and once the last look was half a second ago"


def test_a_view_that_ages_during_a_pass_begins_the_next_one_at_once(monkeypatch: pytest.MonkeyPatch) -> None:
    """Review 1 of #4848. Red before: the wait for the next expiry counted from the end of the pass, by which the view
    had its age already, so the next look came with the batch. The time the decision took counts for the space to the
    last look (Review 2 of #5145), so nothing is left to wait for. The look is due, so no read of the ages comes before
    it (Review 1 of #5355), and the worker is not handed back before it (Review 2 of #5392). A pass with the batch looks
    itself before its end (Review 1 of #5374), so this is one that an event began."""
    asked: list[float] = []
    now, valid = [NOW], timedelta(seconds=hubfacts.MAX_AGE_S)
    monkeypatch.setattr(decide, "_monotonic", lambda: (now[0] - NOW) / timedelta(seconds=1))
    monkeypatch.setattr(decide, "next_pass", lambda _name, seconds: asked.append(seconds))
    decide._BATCH_AT[0] = decide.INTERVAL_SECONDS
    decide.again(REPO_ID, 42)
    pool = FakePool([], {})
    pool.next_built = NOW - valid + timedelta(seconds=10)

    def one(_connection: Any, _repo: UUID, _number: int, _now: Any, _switches: Switches, **_told: Any) -> str:
        now[0] += timedelta(seconds=30)
        return "wait"

    monkeypatch.setattr(decide, "decide_switched", one)
    running = context(pool, E93_AGENT_DB_AUTHORITY)
    running.clock = lambda: now[0]
    decide.run(running)
    order = [sql for sql, _params in pool.asked if sql in (decide._NEXT_BUILT, decide._AGED)]
    assert order == [decide._NEXT_BUILT, decide._AGED, decide._AGED, decide._NEXT_BUILT]
    assert asked == [decide.INTERVAL_SECONDS - 30]


@pytest.mark.parametrize(
    ("begins", "decisions", "marked_at"),
    [(0.0, 2, 0.45), (0.12, 2, 0.12), (0.04, 2, 0.49), (0.04, 1, 0.49), (0.04, 0, 0.25)],
    ids=["before the second", "before the first", "before the second, later", "after the only one", "without one"],
)
def test_a_view_that_ages_right_after_a_look_waits_for_one_decision_at_most(
    monkeypatch: pytest.MonkeyPatch, begins: float, decisions: int, marked_at: float
) -> None:
    """Review 2 of #5145. A view ages 50 ms after a look, and the pass that begins at `begins` takes 450 ms for each
    of its final decisions. Red before: neither decision looked again, since the last look was less than half a second
    ago, and the whole spacing came on top of the pass, so the first case marked the view 1.10 s after its time."""
    at, waits = [0.0], [0.0]
    marks: list[float] = []
    expires, valid = 0.05, timedelta(seconds=hubfacts.MAX_AGE_S)
    pool = FakePool([], {})
    pool.next_built = NOW + timedelta(seconds=expires) - valid

    def aged(_pool: Any, now: Any) -> tuple[int, list[tuple[UUID, int]]]:
        if now <= NOW + timedelta(seconds=expires) or marks:
            return 0, []
        marks.append(at[0])
        pool.next_built = None
        return 1, []

    def one(_connection: Any, _repo: UUID, _number: int, _now: Any, _switches: Switches, **_told: Any) -> str:
        at[0] += 0.45
        return "wait"

    monkeypatch.setattr(decide, "_monotonic", lambda: at[0])
    monkeypatch.setattr(decide, "age", aged)
    monkeypatch.setattr(decide, "decide_switched", one)
    monkeypatch.setattr(decide, "wake", lambda _name, after=0.0: True)
    monkeypatch.setattr(decide, "next_pass", lambda _name, seconds: waits.append(seconds))
    running = context(pool, E93_AGENT_DB_AUTHORITY)
    running.clock = lambda: NOW + timedelta(seconds=at[0])
    decide._BATCH_AT[0] = decide.INTERVAL_SECONDS
    decide._LOOKED[0] = (0.0, NOW)
    at[0] = begins
    for number in range(decisions):
        decide.again(REPO_ID, number)
    decide.run(running)
    while not marks:
        at[0] += waits[-1]
        decide.run(running)
    assert marks == [pytest.approx(marked_at)]
    assert marks[0] - expires < 1.0


@pytest.mark.parametrize(
    ("begins", "decisions", "expires", "marked_at"),
    [(0.105, 1, 0.11, 0.485), (0.105, 2, 0.11, 0.485), (0.04, 0, 0.4, 0.42), (0.099, 1, 0.01, 0.479)],
    ids=["before the last decision", "before the first of two", "in the wait after the pass", "before it is asked for"],
)
def test_the_time_of_the_statement_that_reads_the_expiry_counts(
    monkeypatch: pytest.MonkeyPatch, begins: float, decisions: int, expires: float, marked_at: float
) -> None:
    """Review 2 of #5302. Every read of the next expiry takes 380 ms and every decision 450 ms; the last look was at 0.
    Red before: the time was compared with the clock from before the read, so a view that aged while the statement ran
    waited for the decision after it and the read after that, 1.20 s in the first case, and the wait after the pass
    began only after the read, so the third case came 0.38 s late. In the first two the read ends before
    `LOOK_SECONDS`, so the fresh comparison alone brings the look. The last is the to-do of Review 1 of #5355: the read
    came before the look also when that was due after the decision, so the mark came 0.92 s late. The process starts
    here, so the read comes before the first decision (Review 2 of #5374)."""
    at, waits = [0.0], [0.0]
    marks: list[float] = []
    pool = FakePool([], {})
    pool.next_built = NOW + timedelta(seconds=expires) - timedelta(seconds=hubfacts.MAX_AGE_S)

    def read() -> None:
        at[0] += 0.38

    def aged(_pool: Any, now: Any) -> tuple[int, list[tuple[UUID, int]]]:
        if now <= NOW + timedelta(seconds=expires) or marks:
            return 0, []
        marks.append(at[0])
        return 1, []

    def one(_connection: Any, _repo: UUID, _number: int, _now: Any, _switches: Switches, **_told: Any) -> str:
        at[0] += 0.45
        return "wait"

    pool.expiry_read = read
    monkeypatch.setattr(decide, "_monotonic", lambda: at[0])
    monkeypatch.setattr(decide, "age", aged)
    monkeypatch.setattr(decide, "decide_switched", one)
    monkeypatch.setattr(decide, "wake", lambda _name, after=0.0: True)
    monkeypatch.setattr(decide, "next_pass", lambda _name, seconds: waits.append(seconds))
    running = context(pool, E93_AGENT_DB_AUTHORITY)
    running.clock = lambda: NOW + timedelta(seconds=at[0])
    decide._BATCH_AT[0] = decide.INTERVAL_SECONDS
    decide._LOOKED[0] = (0.0, NOW)
    at[0] = begins
    for number in range(decisions):
        decide.again(REPO_ID, number)
    decide.run(running)
    while not marks:
        at[0] += waits[-1]
        decide.run(running)
    print(f"marked {(marks[0] - expires) * 1000:.0f} ms after its time")
    assert marks[0] - expires < 1.0
    assert marks == [pytest.approx(marked_at, abs=0.001)]


BRINGS = 100
"""The pull request of a simulated batch during whose decision the names of a case arrive (`Simulated.late`)."""


class Simulated:
    """The job on a simulated clock, which every read of the ages, every look (it marks at its end), the step back,
    every decision, the read of the batch and the end of the ended decisions move by what a case names. Without
    `stores_at` the view stands from the start; with it another writer commits it then, whatever runs."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.at, self.ages_at, self.stores_at = 0.0, 0.0, float("inf")
        self.takes: tuple[float, ...] = ()
        self.read, self.statements = 0.38, 0.0
        self.looks: tuple[float, ...] = (0.1,)
        """What each look from now on takes; the last one counts for all after it."""
        self.over = False
        """The last pull request is not open any more, so a pass without a batch ends decisions too."""
        self.marks: list[float] = []
        self.waits, self.woken = 0.0, float("inf")
        self.fails = False
        """The next read of the batch fails at its end."""
        self.renews = 0
        """How many of the next looks find the first pull request beside newer facts."""
        self.outdates = False
        """The other writer calls `decide.outdated` instead of storing a view."""
        self.admission = 0.0
        """What the runner takes from the time of a pass to its begin on a worker."""
        self.pool = FakePool([], {})
        self.pool.expiry_read = lambda: self.spend(self.read)
        self.pool.batch_read = self.batch
        self.context = context(self.pool, E93_AGENT_DB_AUTHORITY)
        self.context.clock = lambda: NOW + timedelta(seconds=self.at)
        for name in ("age", "end", "wake", "next_pass"):
            monkeypatch.setattr(decide, name, getattr(self, name))
        monkeypatch.setattr(decide, "_monotonic", lambda: self.at)
        monkeypatch.setattr(decide, "_sleep", self.spend)
        monkeypatch.setattr(decide, "_beside", self.beside)
        monkeypatch.setattr(decide, "decide_switched", self.one)
        monkeypatch.setattr(decide, "_readable", self.back)

    def batch(self) -> None:
        self.spend(self.statements)
        if self.fails:
            self.fails = False
            raise RuntimeError("the batch failed")

    def run(self) -> None:
        """A pass; only one whose batch `fails` raises, and only that error."""
        with pytest.raises(RuntimeError, match="the batch failed") if self.fails else nullcontext():
            decide.run(self.context)

    def back(self, *_args: Any, **_named: Any) -> list[Any]:
        self.spend(self.statements)
        return []

    def beside(self, look: Callable[[], None], work: Callable[[], Any]) -> Any:
        """Both begin now; this returns when the longer one ended."""
        begun = self.at
        look()
        ended, self.at = self.at, begun
        try:
            return work()
        finally:
            self.at = max(self.at, ended)

    def spend(self, seconds: float) -> None:
        until = self.at + seconds
        if self.stores_at <= until:
            self.commit()
        self.at = until

    def commit(self) -> None:
        """The other writer commits its view and says when that ages, or, with `outdates`, what outdates its facts."""
        self.at, self.stores_at = max(self.at, self.stores_at), float("inf")
        if self.outdates:
            self.pool.next_built = NOW  # by age it is due long after
            decide.outdated()
            return
        self.pool.next_built = self.built()
        decide.stored(decide.Decision("wait", HEAD, (), tell=ORG_ID, ages=self.built()), self.context.clock)

    def built(self) -> Any:
        return NOW + timedelta(seconds=self.ages_at - hubfacts.MAX_AGE_S)

    def age(self, _pool: Any, _now: Any) -> tuple[int, list[tuple[UUID, int]]]:
        found = self.pool.next_built is not None and self.at >= self.ages_at - 2e-6 and not self.marks
        self.spend(self.looks[0])
        self.looks = self.looks[1:] or self.looks
        self.marks += [self.at] if found else []
        self.renews, renewed = max(0, self.renews - 1), [(REPO_ID, 0)] if self.renews else []
        return int(found), renewed

    def one(self, _connection: Any, _repo: UUID, number: int, _now: Any, _switches: Switches, **_told: Any) -> str:
        if number >= BRINGS:
            self.spend(0.02)
            for name in range(len(self.takes) if number == BRINGS else 0):
                decide.again(REPO_ID, name)
            return "wait"
        self.spend(self.takes[number])
        return "not_open" if self.over and number == len(self.takes) - 1 else "wait"

    def end(self, _connection: Any, _now: Any, _orgs: Any) -> int:
        self.spend(self.statements)
        return 0

    def wake(self, _name: str, after: float = 0.0) -> bool:
        self.woken = min(self.woken, self.at + after)
        return True

    def next_pass(self, _name: str, seconds: float) -> None:
        self.waits = seconds

    def wait(self) -> None:
        """Until the time the pass asked for or a wake, also one that comes meanwhile, and the admission."""
        until = min(self.at + self.waits, self.woken)
        if self.stores_at < until:
            self.commit()
            until = min(until, self.woken)
        self.spend(max(0.0, until - self.at) + 1e-6 + self.admission)  # a pass never begins exactly at its time
        self.woken = float("inf")

    def late(
        self,
        ages_at: float,
        takes: tuple[float, ...],
        *,
        begins: float = 0.0,
        stores_at: float | None = None,
        ends: str = "",
        statements: float = 0.0,
        look: float | tuple[float, ...] = 0.1,
        read: float = 0.38,
        known: bool = False,
        mid: bool = False,
        looked: float = 0.0,
        starts: bool = False,
        every: bool = False,
        admission: float = 0.0,
        fails: bool = False,
        renews: int = 0,
        outdates: bool = False,
    ) -> float:
        """The seconds from the age of the view, or from its commit when that comes later, to its mark. The last look
        began at `looked` and the pass begins at `begins`, with a look when that was long ago; a tuple as `look` names
        each look from there on. `ends` names what ends decisions in the pass: its `batch`, or an event of a pull
        request that is not open any more (`over`). With `known` a pass at 0 already read the ages; with `mid` the names
        arrive during the first decision of the batch. A pass long before read the ages, unless the process `starts`.
        With `every` more were named than are kept, so the pass goes over every pull request, the first one again. Each
        pass after the first waits `admission` for a worker. With `fails` the read of the batch fails at its end; each
        of the first `renews` looks finds the first pull request beside newer facts, which the pass decides. With
        `outdates` the last look failed, facts are outdated as the pass begins and again at `stores_at`, which alone
        outdates the view."""
        self.fails, self.renews, self.outdates = False, 0, outdates
        self.marks, self.ages_at, self.takes, self.over = [], ages_at, (), False
        self.stores_at, self.pool.opened, self.admission = float("inf"), [], admission
        self.pool.next_built = self.built() if stores_at is None else None
        forget()
        decide._LOOKED[0] = decide.NO_LOOK
        if not starts:
            self.at, self.read, self.looks, self.statements = -10.0, 0.0, (0.0,), 0.0
            decide._BATCH_AT[0] = decide.INTERVAL_SECONDS
            decide.run(self.context)
            decide._LOOKED[0] = (looked, NOW + timedelta(seconds=looked))
        self.at, self.takes, self.over = 0.0 if known else begins, takes, ends == "over"
        self.read, self.looks, self.statements = read, look if isinstance(look, tuple) else (look,), statements
        self.stores_at = float("inf") if stores_at is None else max(self.at, stores_at)
        since = max(ages_at, 0.0 if stores_at is None else self.stores_at)
        decide._BATCH_AT[0] = 0.0 if ends == "batch" else decide.INTERVAL_SECONDS
        self.pool.opened = [(REPO_ID, BRINGS), (REPO_ID, BRINGS + 1)] if mid else [(REPO_ID, 0)] if every else []
        self.pool.paged = decide._EVERY[0] = every
        if known:
            decide.run(self.context)
            self.spend(max(0.0, begins - self.at))
        for number in range(0 if mid else len(takes)):
            decide.again(REPO_ID, number)
        if outdates:
            decide._FAILED[0] = 1
            decide.outdated()
        self.woken, self.fails, self.renews = float("inf"), fails, renews
        self.run()
        passes = 1
        while not self.marks:
            self.wait()
            self.run()
            passes += 1
            assert passes <= 5, "no pass begins without a reason"
        return self.marks[0] - since


LONGEST = 0.45
"""The longest single step and the longest look of the bound in the module docstring of `decide`."""


def test_no_order_of_events_marks_a_view_a_second_late(monkeypatch: pytest.MonkeyPatch) -> None:
    """Review 1 and 2 of #5355 and of #5374: three decisions in every order, in a pass alone, with its batch and with
    the end of ended decisions, begun up to 0.2 s after a look, with a look or at the start of the process, and a view
    that ages at any of the times, there from the start or committed by another writer before, at or after its age. In
    further passes the ages were just read before the names come, or they come in the middle of a batch. A look, a read
    of the ages, a decision and each other statement take up to `LONGEST`, and the runner up to 0.2 s to admit a pass.
    Every case keeps the bound of the module docstring: one step, or the spacing and the admission, and one look, never
    the sum of several.
    Red before: 1.04 s, when a view aged during a look and a decision or a read came before the next one."""
    job = Simulated(monkeypatch)
    ages_at = (0.001, 0.05, 0.11, 0.2, 0.3, 0.36, 0.451, 0.5, 0.6, 0.75, 0.91, 1.1, 1.4)
    each = (0.0, 0.09, 0.24, 0.349, LONGEST)
    slow = {"statements": LONGEST, "look": LONGEST, "read": LONGEST}
    passes: dict[str, list[dict[str, Any]]] = {
        "no end": [{"begins": begins} for begins in (0.0, 0.099, 0.2)],
        "over": [{"begins": begins, "ends": "over", "statements": LONGEST} for begins in (0.0, 0.099, 0.2)],
        "batch": [
            {"ends": "batch", "statements": statements, "look": look}
            for statements, look in ((0.09, 0.02), (LONGEST, 0.02), (LONGEST, 0.1))
        ],
        "known ages": [{"begins": begins, "known": True, "read": 0.01, "look": 0.12} for begins in (0.12, 0.2)],
        "names in a batch": [
            {"ends": "batch", "statements": 0.09, "mid": True, "read": read, "look": look}
            for read, look in ((0.01, 0.12), (0.38, 0.1))
        ],
        "a look first": [{"looked": -1.0, "ends": ends, **slow} for ends in ("", "over", "batch")],
        "a short look first": [{"looked": -1.0, **slow, "look": (0.01, LONGEST)}],
        "every step slow": [{"begins": begins, "ends": "over", **slow} for begins in (0.0, 0.2)],
        "a wait for a worker": [
            {"begins": 0.1, "ends": "over", **slow, "admission": admission} for admission in (0.15, 0.2)
        ],
        "a wait for a worker alone": [{"begins": 0.1, "read": 0.01, "look": LONGEST, "admission": 0.2}],
        "a failed statement": [
            {"ends": "batch", **slow, "fails": True, "admission": admission} for admission in (0.0, 0.2)
        ],
        "a renewed tail": [{"begins": 0.1, "looked": looked, **slow, "renews": 3} for looked in (0.0, -1.0)],
        "the start of the process": [{"starts": True, "ends": ends, **slow} for ends in ("", "batch")],
    }
    late: dict[str, tuple[float, Any]] = {}
    count = 0
    each_pass = [(name, how) for name, hows in passes.items() for how in hows]
    for (name, how), ages, takes in product(each_pass, ages_at, product(each, repeat=3)):
        look = how.get("look", 0.1)
        longest_look = max(look) if isinstance(look, tuple) else look
        step = max(*takes, how.get("statements", 0.0), how.get("read", 0.38), longest_look)
        waits = decide.SPACING_SECONDS + how.get("admission", 0.0)
        bound = max(waits, decide.EXPIRY_SECONDS + step) + longest_look + 1e-4
        for ahead in (None, 0.2, 0.0, -0.05):
            found = job.late(ages, takes, stores_at=None if ahead is None else ages - ahead, **how)
            assert found <= bound, (name, ages, takes, ahead, how)
            kind = f"{name}, {'there from the start' if ahead is None else 'another writer'}"
            if found > late.get(kind, (0.0, None))[0]:
                late[kind] = found, (ages, takes, ahead, how)
            count += 1
    for kind, (seconds, case) in late.items():
        print(f"longest with {kind}: {seconds * 1000:.0f} ms, {case}")
    longest = max(seconds for seconds, _case in late.values())
    print(f"longest of {count} cases: {longest * 1000:.0f} ms")
    assert longest <= decide.EXPIRY_SECONDS + 2 * LONGEST + 1e-4 < 1.0


def test_what_outdates_facts_after_a_failed_look_waits_for_no_batch(monkeypatch: pytest.MonkeyPatch) -> None:
    """Review 1 of #5592, in the simulation: a look failed at 0, facts are outdated while its retry is held, and again
    at any time after it, which outdates the view. Red before: what was kept for the repeated look stayed when that
    look ran inside a pass, so the second event began none and its mark waited for the batch, a minute."""
    job, count, late = Simulated(monkeypatch), 0, list[tuple[float, Any]]()
    each = (0.0, 0.09, 0.24, 0.349, LONGEST)
    for ends, look, admission in product(("", "over", "batch"), (0.1, LONGEST), (0.0, 0.2)):
        how: dict[str, Any] = {"ends": ends, "statements": LONGEST, "look": look, "read": LONGEST}
        for at, takes in product((0.11, 0.2, 0.3, 0.451, 0.6, 0.91, 1.4, 2.0, 3.0), product(each, repeat=3)):
            case = {**how, "begins": 0.1, "admission": admission}
            late.append((job.late(at, takes, stores_at=at, outdates=True, **case), (at, takes, case)))
            # the look at every view that just began, the step back, the step it went ahead of, the read of the ages,
            # the hand-over and the look that marks; names decided until `LOOK_SECONDS` after a look take no longer
            assert late[-1][0] <= 3 * LONGEST + 2 * look + admission + 1e-4, late[-1]
            count += 1
    longest, where = max(late, key=lambda found: found[0])
    print(f"outdated after a failed look: longest of {count} cases {longest * 1000:.0f} ms, {where}")


@pytest.mark.parametrize("batch", [False, True], ids=["before a decision", "with the batch"])
def test_a_repeated_look_inside_a_pass_loses_no_later_event(monkeypatch: pytest.MonkeyPatch, batch: bool) -> None:
    """Review 1 of #5592. A look fails at 0 and an event outdates facts at 100 ms, while the retry is held; the repeat
    succeeds before the second of two decisions of 300 ms, or as the look of the batch. Red before: the flag stayed, so
    the event at 2 s found it set and woke nobody, and its look came with the next batch."""
    job, looks, backs = Simulated(monkeypatch), list[float](), list[float]()

    def look(_pool: Any, _now: Any) -> tuple[int, list[tuple[UUID, int]]]:
        looks.append(job.at)
        if len(looks) == 1:
            raise RuntimeError("the look failed")
        job.spend(0.1)
        return 0, []

    def back(*_args: Any, **_named: Any) -> list[tuple[UUID, int]]:
        backs.append(job.at)
        return []

    monkeypatch.setattr(decide, "age", look)
    monkeypatch.setattr(decide, "_readable", back)
    job.read, job.takes = 0.0, (0.3, 0.3)
    decide._BATCH_AT[0] = decide.INTERVAL_SECONDS
    job.run()
    job.at = 0.1
    if batch:
        decide._BATCH_AT[0] = job.at
    for number in range(0 if batch else 2):
        decide.again(REPO_ID, number)
    decide.outdated()
    job.woken = float("inf")
    job.run()
    while min(job.at + job.waits, job.woken) < 2.0:
        job.wait()
        job.run()
    assert backs == [pytest.approx(0.2 if batch else 0.9, abs=0.001)], "the step back of the first event"
    job.waits, job.at = job.waits - (2.0 - job.at), 2.0
    decide.outdated()
    job.wait()
    job.run()
    print(f"outdated at 2 s after a failed look: looked {(looks[-1] - 2.0) * 1000:.0f} ms later, looks at {looks}")
    wanted = (0.0, 0.1, 2.0) if batch else (0.0, 0.4, 0.8, 2.0)
    assert looks == [pytest.approx(at, abs=0.001) for at in wanted]


def test_a_name_after_outdated_facts_waits_for_two_looks_and_the_step_back(monkeypatch: pytest.MonkeyPatch) -> None:
    """Review 1 of #5592, the figure of ADR-1869: a view ages during each look of 450 ms, and the step back takes as
    long. The name waits for the look at every view, the step back with a look beside it, and one look more."""
    job, looks, begun = Simulated(monkeypatch), list[float](), list[float]()
    job.read, job.statements = 0.0, LONGEST

    def look(_pool: Any, _now: Any) -> tuple[int, list[tuple[UUID, int]]]:
        looks.append(job.at)
        if len(looks) <= 10:
            job.ages_at = job.at + 0.01
            decide.stored(decide.Decision("wait", HEAD, (), ages=job.built()), job.context.clock)
        job.spend(LONGEST)
        return 1, []

    def one(*_args: Any, **_told: Any) -> str:
        begun.append(job.at)
        return "wait"

    monkeypatch.setattr(decide, "age", look)
    monkeypatch.setattr(decide, "decide_switched", one)
    decide._BATCH_AT[0] = decide.INTERVAL_SECONDS
    decide.again(REPO_ID, 1)
    decide.outdated()
    job.run()
    print(f"named after outdated facts: waited {begun[0] * 1000:.0f} ms")
    assert begun == [pytest.approx(3 * LONGEST, abs=0.001)]
    assert looks[:3] == [pytest.approx(at, abs=0.001) for at in (0.0, LONGEST, 2 * LONGEST)]


def test_a_pass_over_every_pull_request_looks_before_each_page(monkeypatch: pytest.MonkeyPatch) -> None:
    """Review 1 of #5392. Each step takes `LONGEST`, a page holds one pull request, and the view ages during the read of
    the first page, whose pull request an event named. Its turn is left out, but the look goes before it all the same.
    Red without a step there and before a page: the read of the second page comes first and the mark 1.34 s after the
    age."""
    monkeypatch.setattr(decide, "BATCH", 1)
    job = Simulated(monkeypatch)
    late = job.late(0.56, (LONGEST,), begins=0.1, every=True, statements=LONGEST, look=LONGEST, read=LONGEST)
    print(f"aged during a pass over every pull request: marked {late * 1000:.0f} ms after its time")
    assert late <= decide.EXPIRY_SECONDS + 2 * LONGEST + 1e-4


def failing(job: Simulated, monkeypatch: pytest.MonkeyPatch, fails: float) -> list[float]:
    """Each of the first `fails` looks once the view aged takes 0.1 s and fails; when each of them began."""
    begun: list[float] = []

    def look(pool: Any, now: Any) -> tuple[int, list[tuple[UUID, int]]]:
        if job.at < job.ages_at or len(begun) >= fails:
            return job.age(pool, now)
        begun.append(job.at)
        job.spend(0.1)
        raise RuntimeError("the look failed")

    monkeypatch.setattr(decide, "age", look)
    return begun


@pytest.mark.parametrize(("fails", "marked"), [(1, 0.35), (2, 0.85), (3, 1.85)])
def test_a_failed_look_is_repeated_soon_and_a_late_mark_is_logged(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, fails: int, marked: float
) -> None:
    """Review 1 of #5392. Red before: a look took the times that had passed out before it succeeded, so after a failed
    one the job waited for its batch, up to a minute. The wait doubles with each failure, and the time from the age to
    the mark is logged once it is longer than a second."""
    job = Simulated(monkeypatch)
    begun = failing(job, monkeypatch, fails)
    late = job.late(5.0, ())
    print(f"{fails} failed looks: marked {late * 1000:.0f} ms after its time")
    assert late == pytest.approx(marked, abs=0.001)
    assert begun == [pytest.approx(at, abs=0.001) for at in (5.0, 5.25, 5.75)[:fails]]
    said = [record.getMessage() for record in caplog.records if "decide late" in record.getMessage()]
    wanted = [f"evaluation.decide late: 1 stored views marked {marked:.2f} s after the first one aged"]
    assert said == (wanted if marked > decide.LATE_SECONDS else [])
    assert decide._FAILED == [0]


def test_a_look_that_keeps_failing_is_no_busy_loop(monkeypatch: pytest.MonkeyPatch) -> None:
    """The next one begins at most every `RETRY_SECONDS`; each pass between them decides what was named as before."""
    job = Simulated(monkeypatch)
    begun = failing(job, monkeypatch, float("inf"))
    with pytest.raises(AssertionError, match="no pass begins without a reason"):
        job.late(5.0, ())
    while len(begun) < 9:
        job.wait()
        decide.run(job.context)
    gaps = [after - before for before, after in pairwise(begun)]
    assert gaps == [pytest.approx(gap, abs=0.001) for gap in (0.25, 0.5, 1.0, 2.0, 4.0, 5.0, 5.0, 5.0)]


def test_a_failed_first_look_is_repeated_for_views_nobody_knows(monkeypatch: pytest.MonkeyPatch) -> None:
    """A view that aged before the process began is in no known time (`decide._expires_in`): its failed look is owed all
    the same. Red before: it waited for the next batch."""
    job = Simulated(monkeypatch)
    monkeypatch.setattr(decide, "_expires_in", lambda *_args, **_named: [])
    begun = failing(job, monkeypatch, 1)
    assert job.late(-5.0, (), starts=True) == pytest.approx(0.35, abs=0.001), "after the process began"
    assert begun == [0.0]


def test_a_failed_first_read_of_the_ages_is_repeated_soon(monkeypatch: pytest.MonkeyPatch) -> None:
    """Review 1 of #5392. Red before: the views stored before the process began were unknown until the next batch, so
    one that aged meanwhile was marked up to a minute late."""
    job, reads, original = Simulated(monkeypatch), list[float](), decide._expires_in

    def read(*args: Any, **named: Any) -> list[float]:
        reads.append(job.at)
        if len(reads) <= 2:
            raise RuntimeError("the read failed")
        return original(*args, **named)

    monkeypatch.setattr(decide, "_expires_in", read)
    assert job.late(3.0, (), starts=True, read=0.01) == pytest.approx(0.1, abs=0.001)
    assert reads[:3] == [pytest.approx(at, abs=0.001) for at in (0.0, 0.25, 0.75)]
    assert decide._UNREAD == [0]


def test_a_repeated_first_read_keeps_a_notice_that_is_due(monkeypatch: pytest.MonkeyPatch) -> None:
    """Review 1 of #5517. The first read takes 100 ms and fails, a look begins then, another writer commits a view at
    230 ms that aged before that look, and an event begins a pass at 260 ms, whose read leaves the view out. Red before:
    that read took the notice out, and within the spacing no look followed, so the mark came with the next batch."""
    job, reads, original = Simulated(monkeypatch), list[float](), decide._expires_in

    def read(*args: Any, **named: Any) -> list[float]:
        reads.append(job.at)
        found = original(*args, **named)
        job.read = 0.01
        if len(reads) == 1:
            raise RuntimeError("the read failed")
        return found

    monkeypatch.setattr(decide, "_expires_in", read)
    job.read, job.ages_at, job.takes = 0.1, 0.05, (0.1,)
    decide._BATCH_AT[0] = decide.INTERVAL_SECONDS
    decide.run(job.context)
    assert decide._LOOKED[0][0] == pytest.approx(0.1)
    job.stores_at = 0.23
    job.spend(0.26 - job.at)
    decide.again(REPO_ID, 0)
    job.woken = float("inf")
    decide.run(job.context)
    while not job.marks:
        job.wait()
        decide.run(job.context)
    late = job.marks[0] - 0.23
    print(f"said before a repeated first read: marked {late * 1000:.0f} ms after its commit")
    assert reads[:2] == [pytest.approx(0.0), pytest.approx(0.26)]
    assert late == pytest.approx(0.03 + 0.01 + 0.1, abs=0.001), "until the event, the read and the look"


def test_a_pass_that_raises_asks_for_the_next_look_all_the_same(monkeypatch: pytest.MonkeyPatch) -> None:
    """Red before: where the statement after a look failed too, the pass ended without asking for its next one, so the
    job waited its whole interval whatever it knew. The batch itself keeps its interval."""
    job = Simulated(monkeypatch)
    job.ages_at, job.read = 5.0, 0.0
    job.pool.next_built, job.pool.batch_read = job.built(), _broken
    with pytest.raises(ValueError, match="not for the log"):
        decide.run(job.context)
    assert job.at + job.waits == pytest.approx(5.0)
    assert [pytest.approx(job.at + decide.INTERVAL_SECONDS)] == decide._BATCH_AT


def test_a_view_committed_after_its_age_counts_from_its_commit(monkeypatch: pytest.MonkeyPatch) -> None:
    """The measured time is the job's own: it cannot mark a view before that is stored."""
    job = Simulated(monkeypatch)
    job.at, job.ages_at = 10.0, 7.0
    decide.stored(decide.Decision("wait", HEAD, (), ages=job.built()), job.context.clock)
    assert decide._TOLD == [10.0]


@pytest.mark.parametrize(
    ("takes", "look", "marked"),
    [((), (0.6, 0.1), 0.69), ((0.45,), (0.3,), 0.59)],
    ids=["a pass that decides nothing", "before a decision"],
)
def test_a_view_that_ages_during_a_look_is_looked_at_before_anything_else(
    monkeypatch: pytest.MonkeyPatch, takes: tuple[float, ...], look: tuple[float, ...], marked: float
) -> None:
    """Review 2 of #5374, its two counterexamples: the view ages 10 ms after a look began. Red before: after a look of
    600 ms a pass without a decision read the next expiry for 380 ms before the look of 100 ms, 1.07 s; and after one of
    300 ms the pass took a decision of 450 ms before the next one, 1.04 s."""
    late = Simulated(monkeypatch).late(0.01, takes, looked=-1.0, look=look)
    print(f"aged during a look, {len(takes)} decisions: marked {late * 1000:.0f} ms after its time")
    assert late == pytest.approx(marked, abs=0.001)


BEFORE = decide._Snapshot(decide._At.DECISION, 10.0, float("inf"), looked_at=9.9)
"""A pass whose last look began 0.1 s ago, and no view is due."""
At, Next = decide._At, decide._Next
FAILED: dict[str, Any] = {"at": At.SWEEP, "first": float("-inf"), "looked_at": 10.0, "failed": 2}


@pytest.mark.parametrize(
    "timeline",
    [
        [  # a view that is due is said between the due check and the read of the ages
            ({"at": At.END}, Next.AGES),
            ({"at": At.READ, "first": 9.8}, Next.AGAIN),
            ({"at": At.SWEEP, "first": 9.8}, Next.LOOK),
            ({"at": At.END, "now": 10.2, "looked_at": 10.1}, Next.AGES),
            ({"at": At.READ, "now": 10.2, "looked_at": 10.1}, Next.REST),
        ],
        [  # a view ages while the last step of a pass runs; a look that failed waits without the worker
            ({"at": At.STATEMENT}, Next.STEP),
            ({"at": At.END, "first": 9.99}, Next.AGAIN),
            ({"at": At.SWEEP, "first": 9.99}, Next.LOOK),
            ({"at": At.END, "first": float("-inf"), "failed": 1}, Next.REST),
        ],
        [  # a statement fails while a view is due, and a second view ages during the look after it
            ({"at": At.RAISED, "first": 9.99}, Next.AGAIN),
            ({"at": At.SWEEP, "first": 9.99}, Next.LOOK),
            ({"at": At.RAISED, "first": 9.99, "looked": True}, Next.AGAIN),
            ({"at": At.RAISED, "first": float("-inf"), "failed": 1}, Next.REST),
            ({"at": At.RAISED}, Next.REST),
        ],
        [  # events name pull requests while a pass decides what its looks found
            ({"at": At.FOUND, "renewed": True}, Next.STEP),
            ({"at": At.FOUND, "renewed": True, "named": ((REPO_ID, 2),)}, Next.EVENTS),
            ({"at": At.FOUND, "first": 9.99, "looked": True, "named": ((REPO_ID, 2),)}, Next.EVENTS),
            ({"at": At.TURN, "renewed": True}, Next.EVENTS),
            ({"at": At.TURN, "renewed": True, "looked": True}, Next.STEP),
            ({"at": At.STATEMENT, "named": ((REPO_ID, 2),)}, Next.EVENTS),
            ({"at": At.BACK, "named": ((REPO_ID, 2),)}, Next.STEP),
            ({"at": At.FOUND, "outdated": True, "began": 9.7}, Next.EVENTS),
        ],
        [  # events wake the job after two failed looks, whose retry ends half a second after the last one
            ({**FAILED, "now": 10.4}, Next.STEP),
            ({**FAILED, "now": 10.4, "outdated": True}, Next.STEP),
            ({**FAILED, "now": 10.5}, Next.LOOK),
            ({**FAILED, "now": 10.4, "batch": True}, Next.LOOK),
            ({**FAILED, "at": At.DECISION, "now": 12.5, "failed": 5}, Next.STEP),
        ],
        [  # and after a first read of the ages that failed
            ({"at": At.START, "known": False, "read_at": 10.25}, Next.STEP),
            ({"at": At.START, "known": False, "read_at": 10.25, "now": 10.25}, Next.AGES),
            ({"at": At.START, "known": False, "read_at": float("-inf")}, Next.AGES),
        ],
        [  # the tail of a sweep, after a find that left more
            ({"at": At.TAIL, "renewed": True}, Next.STEP),
            ({"at": At.TAIL, "renewed": True, "every": True}, Next.AGAIN),
            ({"at": At.TAIL, "renewed": True, "batch_at": 10.5}, Next.STEP),
            ({"at": At.TAIL, "renewed": True, "batch_at": 10.0, "looked": True}, Next.AGAIN),
            ({"at": At.END, "renewed": True, "every": True}, Next.AGAIN),
            ({"at": At.READ, "renewed": True, "batch_at": 10.0}, Next.AGAIN),
            ({"at": At.RAISED, "every": True, "batch_at": 10.0}, Next.REST),
        ],
        [  # a walk that failed waits for its time, and what else is due does not wait for it
            ({"at": At.TAIL, "renewed": True, "every": True, "walk_at": 10.25}, Next.STEP),
            ({"at": At.READ, "every": True, "walk_at": 10.25}, Next.REST),
            ({"at": At.READ, "every": True, "walk_at": 10.25, "batch_at": 10.0}, Next.AGAIN),
            ({"at": At.READ, "every": True, "walk_at": 10.25, "now": 10.25}, Next.AGAIN),
        ],
        [  # a view ages during every look, and events name pull requests
            ({"at": At.SWEEP, "first": 9.99, "named": ((REPO_ID, 1),)}, Next.LOOK),
            ({"first": 9.99, "looked": True}, Next.BESIDE),
            ({"at": At.TURN, "first": 9.99, "named": ((REPO_ID, 2),)}, Next.EVENTS),
            ({"first": 9.99}, Next.LOOK),
            ({"first": 9.99, "looked": True, "looked_at": 9.96}, Next.STEP),
            ({"at": At.TURN, "looked": True}, Next.STEP),
        ],
    ],
    ids=[
        "a notice before the read",
        "the hand-over",
        "a failed statement",
        "the renewed tail",
        "wakes after failed looks",
        "wakes after a failed first read",
        "the end of the tail",
        "a walk that failed",
        "looks and named events",
    ],
)
def test_one_function_decides_what_runs_next(timeline: list[tuple[dict[str, Any], decide._Next]]) -> None:
    """Review 2 of #5392 and of #5517, their timelines, each step from one snapshot (`decide._next`). The tests below
    run them through the whole job."""
    for changed, expected in timeline:
        assert decide._next(dataclasses.replace(BEFORE, **changed)) is expected, changed


def ordered(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """What `decide._next` answers from here on, by name."""
    found, original = list[str](), decide._next

    def answered(seen: decide._Snapshot) -> decide._Next:
        found.append(original(seen).name)
        return original(seen)

    monkeypatch.setattr(decide, "_next", answered)
    return found


def test_a_notice_between_the_due_check_and_the_read_of_the_ages_is_kept(monkeypatch: pytest.MonkeyPatch) -> None:
    """Review 2 of #5392, its first counterexample: a view ages 50 ms before a look, another writer commits it 101 ms
    after that look began, right before the last read of the pass, which leaves it out because it aged before the look.
    Red before: the read counted the notice as seen and took it out, so the mark came with the next batch."""
    job, original = Simulated(monkeypatch), decide._read_ages

    def read(running: Any, seen: decide._Snapshot) -> None:
        if job.stores_at < float("inf"):
            job.spend(0.001)
        original(running, seen)

    monkeypatch.setattr(decide, "_read_ages", read)
    order = ordered(monkeypatch)
    late = job.late(-0.05, (), begins=0.1, stores_at=0.101, read=0.01)
    print(f"said before the read: marked {late * 1000:.0f} ms after its commit")
    assert late == pytest.approx(0.01 + 0.1, abs=0.001), "the read that runs and one look"
    assert order[-6:] == ["STEP", "AGES", "AGAIN", "LOOK", "AGES", "REST"]


def test_a_due_view_does_not_wait_for_a_worker(monkeypatch: pytest.MonkeyPatch) -> None:
    """Review 2 of #5392, its second counterexample: the view ages 1 ms into the last read of the pass, and read and
    look take 450 ms each. Red before: the look waited for the runner's admission of 150 ms too, 1.05 s. A view that
    ages while the job rests waits for that alone."""
    order = ordered(monkeypatch)
    late = Simulated(monkeypatch).late(0.101, (), begins=0.1, read=LONGEST, look=LONGEST, admission=0.15)
    print(f"aged during the last read: marked {late * 1000:.0f} ms after its time")
    assert late == pytest.approx(2 * LONGEST - 0.001, abs=0.001)
    assert order[-6:] == ["STEP", "AGES", "AGAIN", "LOOK", "AGES", "REST"]
    resting = Simulated(monkeypatch).late(5.0, (), begins=0.1, read=LONGEST, look=LONGEST, admission=0.15)
    assert resting == pytest.approx(0.15 + LONGEST, abs=0.001)


def test_what_an_event_named_waits_for_one_look_at_most(monkeypatch: pytest.MonkeyPatch) -> None:
    """Review 2 of #5392, its third finding. Another writer stores a view that ages 10 ms into each of 40 looks of
    300 ms; one pull request is named before the pass and one during the fifth look. Red before: the looks followed each
    other until no view aged any more, so the first decision began after 12 s. Each mark keeps its bound."""
    job, due, late = Simulated(monkeypatch), list[float](), list[float]()
    job.read, looks, begun, said = 0.0, list[float](), dict[int, float](), dict[int, float]()

    def look(_pool: Any, _now: Any) -> tuple[int, list[tuple[UUID, int]]]:
        began, aged = job.at, [ages_at for ages_at in due if ages_at < job.at]
        looks.append(began)
        due[:] = [ages_at for ages_at in due if ages_at >= began]
        if len(looks) <= 40:
            job.ages_at = began + 0.01
            due.append(job.ages_at)
            decide.stored(decide.Decision("wait", HEAD, (), ages=job.built()), job.context.clock)
        if len(looks) == 5:
            said[2] = began
            decide.again(REPO_ID, 2)
        job.spend(0.3)
        late.extend(job.at - ages_at for ages_at in aged)
        return len(aged), []

    def one(_connection: Any, _repo: UUID, number: int, _now: Any, _switches: Switches, **_told: Any) -> str:
        begun[number] = job.at
        job.spend(0.1)
        return "wait"

    monkeypatch.setattr(decide, "age", look)
    monkeypatch.setattr(decide, "decide_switched", one)
    decide._BATCH_AT[0], said[1] = decide.INTERVAL_SECONDS, 0.0
    decide.again(REPO_ID, 1)
    decide.run(job.context)
    while 2 not in begun:
        job.wait()
        decide.run(job.context)
    waited = {number: begun[number] - said[number] for number in said}
    print("named events waited", {number: f"{seconds * 1000:.0f} ms" for number, seconds in waited.items()})
    print(f"{len(late)} marks, the latest {max(late) * 1000:.0f} ms after its time")
    assert waited[1] == pytest.approx(0.3, abs=0.001)
    assert waited[2] <= 2 * 0.3 + 1e-4, "the look that runs and one more"
    assert len(late) == 40
    assert max(late) <= 2 * 0.3 + 1e-4


@pytest.mark.parametrize(("during", "waits"), [(4, 0.6), (5, 0.3)], ids=["a look beside a step", "a look alone"])
def test_names_are_served_while_a_pass_decides_what_its_looks_found(
    monkeypatch: pytest.MonkeyPatch, during: int, waits: float
) -> None:
    """Review 2 of #5517. Each of 40 looks of 300 ms finds another pull request beside newer facts while the next view
    ages, and each decision takes 300 ms. `during` one of them an event names one, and the ended decisions wait for
    their step. Red before: the decisions of the finds never asked for names, so this one waited for the last look."""
    job, looks, begun, named_at = Simulated(monkeypatch), list[float](), dict[int, float](), list[float]()
    job.read, ended = 0.0, list[float]()

    def look(_pool: Any, _now: Any) -> tuple[int, list[tuple[UUID, int]]]:
        looks.append(job.at)
        number = len(looks)
        if number <= 40:
            job.ages_at = job.at + 0.01
            decide.stored(decide.Decision("wait", HEAD, (), ages=job.built()), job.context.clock)
        if number == during:
            named_at.append(job.at)
            decide.again(REPO_ID, 1)
        job.spend(0.3)
        return 1, [(REPO_ID, 100 + number)] if number <= 40 else []

    def one(_connection: Any, _repo: UUID, number: int, _now: Any, _switches: Switches, **_told: Any) -> str:
        begun[number] = job.at
        job.spend(0.3)
        return "not_open" if number == 101 else "wait"  # so the pass ends decisions too

    def end(*_args: Any) -> int:
        ended.append(job.at)
        return 0

    monkeypatch.setattr(decide, "age", look)
    monkeypatch.setattr(decide, "decide_switched", one)
    monkeypatch.setattr(decide, "end", end)
    decide._BATCH_AT[0] = decide.INTERVAL_SECONDS
    decide.run(job.context)
    while 1 not in begun:
        job.wait()
        decide.run(job.context)
    waited = begun[1] - named_at[0]
    print(f"named while the finds are decided: waited {waited * 1000:.0f} ms, the end {ended[0] * 1000:.0f} ms")
    assert waited == pytest.approx(waits, abs=0.001), "what runs, and one look after a step"
    assert ended[0] < 3.0, "the end of the ended ones waits for no end of the finds either"
    assert set(begun) == {1, *range(101, 141)}


def test_a_view_that_ages_during_the_look_after_a_failed_statement(monkeypatch: pytest.MonkeyPatch) -> None:
    """Review 2 of #5517. The read of the batch fails while a view is due, and a second one ages 1 ms into the look of
    450 ms that follows. Red before: that look handed the worker back whatever aged during it, so the second mark waited
    for the admission of 250 ms too. The error still reaches the runner."""
    job, due, late = Simulated(monkeypatch), list[float](), list[float]()
    job.read, job.statements, job.fails, job.admission = 0.0, 0.1, True, 0.25

    def look(_pool: Any, _now: Any) -> tuple[int, list[tuple[UUID, int]]]:
        aged = [ages_at for ages_at in due if ages_at < job.at]
        due[:] = [ages_at for ages_at in due if ages_at >= job.at]
        if aged and not late:
            store(job.at + 0.001)
        job.spend(0.45 if aged else 0.0)
        late.extend(job.at - ages_at for ages_at in aged)
        return len(aged), []

    def store(ages_at: float) -> None:
        job.ages_at = ages_at
        due.append(ages_at)
        decide.stored(decide.Decision("wait", HEAD, (), ages=job.built()), job.context.clock)

    monkeypatch.setattr(decide, "age", look)
    decide._KNOWN[0] = True
    store(0.15)
    with pytest.raises(RuntimeError, match="the batch failed"):
        decide.run(job.context)
    while len(late) < 2:
        job.wait()
        decide.run(job.context)
    print(f"after a failed statement: marked {late[0] * 1000:.0f} and {late[1] * 1000:.0f} ms after their time")
    assert late == [pytest.approx(0.5, abs=0.001), pytest.approx(0.899, abs=0.001)]


def found_before_an_error(
    monkeypatch: pytest.MonkeyPatch,
    names: int,
    views: tuple[float, ...],
    take: float = 0.3,
    look: float = 0.1,
    *,
    statements: float = 0.0,
    outdates: bool = False,
) -> tuple[dict[int, float], dict[int, float]]:
    """A pass that begins at 100 ms with so many `names`, the first one not open any more, and whose end of the ended
    ones fails after 100 ms; without names it has its batch, whose read fails. Each of the `views` ages at its time
    beside newer facts, number 200 and on. When each of these was found and when its decision began. The step back and
    the read of the batch take `statements` each; with `outdates` an event outdates facts during the end that fails."""
    job, found, begun = Simulated(monkeypatch), dict[int, float](), dict[int, float]()
    job.read, job.fails, broken, decided = 0.0, not names, [True] if names else [], list[int]()
    job.statements = statements
    job.pool.next_built = [NOW + timedelta(seconds=ages_at - hubfacts.MAX_AGE_S) for ages_at in views]

    def looks(_pool: Any, _now: Any) -> tuple[int, list[tuple[UUID, int]]]:
        aged = [200 + at for at, ages_at in enumerate(views) if ages_at < job.at and 200 + at not in found]
        job.spend(look)
        found.update(dict.fromkeys(aged, job.at))  # marked: no later look finds it
        return len(aged), [(REPO_ID, number) for number in aged]

    def one(_connection: Any, _repo: UUID, number: int, _now: Any, _switches: Switches, **_told: Any) -> str:
        decided.append(number)
        begun[number] = job.at
        job.spend(take)
        return "not_open" if number == 1 else "wait"

    def end(*_args: Any) -> int:
        job.spend(0.1)
        if broken:
            broken.clear()
            if outdates:
                decide.outdated()
            raise RuntimeError("the end failed")
        return 0

    monkeypatch.setattr(decide, "age", looks)
    monkeypatch.setattr(decide, "decide_switched", one)
    monkeypatch.setattr(decide, "end", end)
    forget()
    job.at, decide._KNOWN[0], decide._LOOKED[0] = 0.1, True, (0.0, NOW)
    decide._AGES[:] = sorted(views)
    decide._BATCH_AT[0] = decide.INTERVAL_SECONDS if names else 0.0
    for number in range(1, names + 1):
        decide.again(REPO_ID, number)
    job.woken = float("inf")
    with pytest.raises(RuntimeError, match="the end failed" if names else "the batch failed"):
        decide.run(job.context)
    for _pass in range(5):
        if len(found) < len(views) or set(found) - set(begun):
            job.wait()
            decide.run(job.context)
    assert len(decided) == len(begun), "each one once"
    return found, begun


@pytest.mark.parametrize(
    ("names", "views", "statements", "begins"),
    [
        (2, (0.2, 0.75), 0.0, (0.9, 1.4)),
        (0, (0.05, 0.35), 0.1, (0.5, 0.8)),
        (1, (0.2,), 0.0, (0.6,)),
        (0, (0.05,), 0.0, (0.2,)),
    ],
    ids=["while the finds are decided", "with a view due after the error", "right before the end", "before the batch"],
)
def test_an_error_loses_nothing_the_looks_found(
    monkeypatch: pytest.MonkeyPatch,
    names: int,
    views: tuple[float, ...],
    statements: float,
    begins: tuple[float, ...],
) -> None:
    """Review 2 of #5592. In the first case the look before the decision of the first find marks a second view beside
    newer facts, and the end of the ended ones, which comes before its decision, fails while no view is due. Red before:
    the pass dropped the find, and no later look finds a view that is marked, so it was never decided. In the second
    the same pass goes on, since the second view ages while the read of the batch fails."""
    _found, begun = found_before_an_error(monkeypatch, names, views, statements=statements)
    print("found before an error:", {number: f"{at * 1000:.0f} ms" for number, at in begun.items() if number >= 200})
    assert {number: at for number, at in begun.items() if number >= 200} == {
        200 + number: pytest.approx(at, abs=0.001) for number, at in enumerate(begins)
    }


def test_no_order_of_finds_and_an_error_loses_one(monkeypatch: pytest.MonkeyPatch) -> None:
    """Review 2 of #5592, in the simulation: three views age at any time around the statement that fails. Each find is
    decided once, after at most the other decisions, each with a look ahead of it, the failed end with one, and the look
    ahead of its own decision."""
    count, longest = 0, 0.0
    ages_at = (0.05, 0.2, 0.45, 0.75, 0.91, 1.25, 1.7)
    for names, views, take, look in product(
        (0, 1, 2), combinations(ages_at, 3), (0.0, 0.09, 0.3, LONGEST), (0.02, 0.1, LONGEST)
    ):
        found, begun = found_before_an_error(monkeypatch, names, views, take, look)
        case = (names, views, take, look)
        assert set(found) == {200, 201, 202} <= set(begun), case
        waited = max(begun[number] - at for number, at in found.items())
        others = names + len(views) - 1
        assert waited <= others * (look + take) + (look + 0.1) + look + 1e-4, case
        longest = max(longest, waited)
        count += 1
    print(f"found before an error: longest of {count} cases {longest * 1000:.0f} ms until the decision")
    assert longest <= 10 * LONGEST


class Telling(Simulated):
    """The simulated job whose every decision stores a change and whose looks find a pull request beside newer facts
    for each time that passed. It keeps what begins while a frame is due, and how long each change waited."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        super().__init__(monkeypatch)
        monkeypatch.setattr("agent_hub.pulls.frames.send", self.send)
        self.changes, self.framed_at, self.begun_late = list[float](), 0.0, list[float]()
        self.longest, self.overdue = 0.0, 0.0
        """The longest wait of a change, and the longest after the frame may go: `TELL_SECONDS` after the last one, or
        the change itself when that is later."""
        self.views, self.decided, self.breaks, self.brings = list[float](), 0, "", ""

    def send(self, _orgs: Any) -> None:
        for stored_at in self.changes:
            self.longest = max(self.longest, self.at - stored_at)
            self.overdue = max(self.overdue, self.at - max(stored_at, self.framed_at + decide.TELL_SECONDS))
        self.changes, self.framed_at = [], self.at

    def spend(self, seconds: float) -> None:
        """Whatever takes time begins here: a look, a decision, a statement and a pause."""
        if seconds > 0 and self.changes and self.at - self.framed_at >= decide.TELL_SECONDS:
            self.begun_late.append(self.at)
        super().spend(seconds)

    def broken(self, what: str) -> None:
        if self.breaks == what:
            self.breaks = ""
            raise RuntimeError(f"{what} failed")

    def batch(self) -> None:
        self.spend(self.statements)
        self.broken("the open ones")

    def end(self, _connection: Any, _now: Any, _orgs: Any) -> int:
        self.spend(self.statements)
        self.broken("the end")
        return 0

    def wake(self, _name: str, after: float = 0.0) -> bool:
        return super().wake(_name, after) if _name == decide.JOB else True

    def age(self, _pool: Any, _now: Any) -> tuple[int, list[tuple[UUID, int]]]:
        begun, aged = self.at, [ages_at for ages_at in self.views if ages_at < self.at]
        self.spend(self.looks[0])
        self.looks = self.looks[1:] or self.looks
        self.broken("a look")
        self.views = [ages_at for ages_at in self.views if ages_at >= begun]
        return len(aged), [(REPO_ID, 200 + len(self.views))] if aged else []

    def one(self, _connection: Any, _repo: UUID, number: int, _now: Any, _switches: Switches, **_told: Any) -> str:
        self.spend(self.takes[self.decided % len(self.takes)])
        self.decided += 1
        if self.decided == 2 and self.brings:
            decide.again(REPO_ID, 50)
            if self.brings == "outdated":
                decide.outdated()
        self.changes.append(self.at)
        _told["told"](decide.Decision("wait", HEAD, ("checks",), tell=ORG_ID))
        return "wait"

    def order(self, owed: str, breaks: str, brings: str, views: tuple[float, ...], takes: tuple[float, ...]) -> None:
        """Up to three passes from 0 on, two names first; `owed` names the walks that are due and whether the process
        begins, `breaks` what fails once, `brings` what an event says during the second decision."""
        forget()
        decide._ASKED.clear()
        decide._after[0], decide._BEGAN[0], decide._OUTDATED[0] = decide.FIRST, float("-inf"), False
        decide._KNOWN[0], decide._AGES[:] = "begins" not in owed, sorted(views)
        decide._EVERY[0], decide._LOOKED[0] = "every" in owed, (0.0, NOW)
        decide._BATCH_AT[0] = 0.0 if "batch" in owed else decide.INTERVAL_SECONDS
        self.at, self.woken, self.decided, self.views = 0.0, float("inf"), 0, list(views)
        self.takes, self.breaks, self.brings = takes, breaks, brings
        self.pool.next_built = [NOW + timedelta(seconds=ages_at - hubfacts.MAX_AGE_S) for ages_at in views]
        ended = [(REPO_ID, number) for number in (11, 12, 13)]
        self.pool.ended_views = None if breaks == "the ended ones" else ended
        for number in (1, 2):
            decide.again(REPO_ID, number)
        for _pass in range(3):
            self.framed_at = self.at
            with suppress(RuntimeError, AttributeError) if breaks else nullcontext():
                decide.run(self.context)
            assert not self.changes, "a pass ends with nothing to tell"
            self.pool.ended_views = ended
            if self.waits > 1.0:
                break
            self.wait()


def test_no_order_keeps_a_change_from_its_pages(monkeypatch: pytest.MonkeyPatch) -> None:
    """Review 2 of #5758, KONZEPT E-105: the one bound of ADR-1869. Whatever is owed, fails, ages or is said meanwhile,
    nothing that takes time begins while a frame is due, so a change is told `TELL_SECONDS` after the last frame, or
    after the begin of the pass, and at the end of the one step that runs then, with the look beside it. Red before: a
    quick last decision ended before the look beside it, an error ended the sweep, and the further one began with a look
    of its own: 1,020 ms."""
    job, reached = Telling(monkeypatch), set[tuple[decide._At, decide._Next]]()
    original, count, slowest = decide._next, 0, 0.0

    def answered(seen: decide._Snapshot) -> decide._Next:
        found = original(seen)
        reached.add((seen.at, found))
        return found

    monkeypatch.setattr(decide, "_next", answered)
    job.pool.opened, job.pool.paged = [(REPO_ID, number) for number in range(1, 5)], True
    quick, middle = 0.01, 0.22
    said = product(
        ("names", "the batch", "every one", "every one and the batch", "the batch as the process begins"),
        ("", "the open ones", "the ended ones", "the end", "a look"),
        ("", "a name", "outdated"),
    )
    views = ((), (0.02,), (0.3, 0.31), tuple(0.02 + 0.11 * number for number in range(15)))
    each = ((quick, quick), (quick, LONGEST), (LONGEST, quick), (middle, quick), (middle, middle), (LONGEST, LONGEST))
    times = product(views, each, (quick, 0.04, LONGEST), (quick, LONGEST))
    for (owed, breaks, brings), (ages_at, takes, look, statements) in product(said, times):
        case = (owed, breaks, brings, ages_at, takes, look, statements)
        job.looks, job.statements, job.read, job.overdue = (look,), statements, statements, 0.0
        job.order(owed, breaks, brings, ages_at, takes)
        assert not job.begun_late, case
        assert job.overdue <= max(*takes, look, statements, decide.EXPIRY_SECONDS) + 1e-9, case
        count, slowest = count + 1, max(slowest, job.overdue)
    print(f"frames in {count} orders: longest wait {job.longest * 1000:.0f} ms, {slowest * 1000:.0f} ms once due")
    assert job.longest <= decide.TELL_SECONDS + LONGEST + 1e-9
    assert ({at for at, _found in reached}, {found for _at, found in reached}) == (set(decide._At), set(decide._Next))


def test_a_due_frame_goes_before_the_pause_of_a_further_sweep(monkeypatch: pytest.MonkeyPatch) -> None:
    """The one order the grid above does not meet. An error right after the commit of the second decision, at 240 ms,
    ends the sweep beside a look from 230 to 270 ms while a third view ages. The frame is due at 250 ms, the pause runs
    from 270 to 280 ms."""
    job = Telling(monkeypatch)
    job.looks, job.statements, job.read = (0.06, 0.04), 0.01, 0.0
    pauses = list[float]()

    def sleep(seconds: float) -> None:
        pauses.append(job.at)
        job.spend(seconds)

    def stored(*_args: Any) -> None:
        if job.decided == 2:
            job.broken("after the commit")

    monkeypatch.setattr(decide, "_sleep", sleep)
    monkeypatch.setattr(decide, "stored", stored)
    job.order("names", "after the commit", "", (0.1, 0.2, 0.25), (0.17, 0.01))
    assert pauses[0] == pytest.approx(0.27)
    assert not job.begun_late


@pytest.mark.parametrize(
    ("answers", "times"),
    [("wait", 1), (decide.SUPERSEDED, 2), ("aged", 2)],
    ids=["it read the newer facts", "its write stored nothing", "it stored a view of facts too old"],
)
def test_a_find_of_the_look_beside_its_own_decision_is_decided_once(
    monkeypatch: pytest.MonkeyPatch, answers: str, times: int
) -> None:
    """Review 2 of #5758. A look beside the decision of 1 marks its view and finds it beside newer facts; then the
    decision reads these and commits, while the look still runs. Red before: what the look found was kept, so the tail
    decided 1 again. It stays a find when that decision did not store a view of facts that can decide."""
    job, looks, decided = Simulated(monkeypatch), list[float](), list[float]()

    def look(_pool: Any, _now: Any) -> tuple[int, list[tuple[UUID, int]]]:
        looks.append(job.at)
        job.spend(0.1)
        return (1, [(REPO_ID, 1)]) if len(looks) == 2 else (0, [])

    def one(*_args: Any, told: Any) -> str:
        decided.append(job.at)
        job.spend(0.05)
        if len(decided) > 1 or answers != decide.SUPERSEDED:
            ages = None if answers == "aged" else NOW
            told(decide.Decision("wait", HEAD, ("checks",), tell=ORG_ID, ages=ages))
            return "wait"
        return decide.SUPERSEDED

    monkeypatch.setattr(decide, "age", look)
    monkeypatch.setattr(decide, "decide_switched", one)
    job.at, decide._KNOWN[0], decide._AGES[:] = 0.1, True, [0.05, 0.15]
    decide._BATCH_AT[0], decide._LOOKED[0] = decide.INTERVAL_SECONDS, (0.0, NOW)
    decide.again(REPO_ID, 1)
    decide.sweep(job.context, batch=False)
    assert looks[1] == decided[0], "the second look runs beside the decision"
    assert len(decided) == times


@pytest.mark.parametrize("owed", ["the batch", "every pull request"])
@pytest.mark.parametrize("first", ["a find", "a name"])
@pytest.mark.parametrize("answers", [decide.SUPERSEDED, "wait"])
def test_a_decision_that_stored_nothing_leaves_the_turn(
    monkeypatch: pytest.MonkeyPatch, answers: str, first: str, owed: str
) -> None:
    """Review 2 of #5758. 42 is decided as a find or by its name, and its write stores nothing because its inputs moved
    on. Red before: it counted as decided, so neither the batch nor the walk decided it again."""
    decided, pool = list[int](), FakePool([(REPO_ID, number) for number in (41, 42, 43)], {})

    def one(_connection: Any, _repo: UUID, number: int, _now: Any, _switches: Switches, **_told: Any) -> str:
        decided.append(number)
        return answers if len(decided) == 1 else "wait"

    found = [[(REPO_ID, 42)]] if first == "a find" else []
    monkeypatch.setattr(decide, "age", lambda _pool, _now: (1, found.pop()) if found else (0, []))
    monkeypatch.setattr(decide, "decide_switched", one)
    pool.paged, decide._EVERY[0] = True, owed == "every pull request"
    if first == "a name":
        decide.again(REPO_ID, 42)
    decide.sweep(context(pool, E93_AGENT_DB_AUTHORITY), batch=owed == "the batch")
    assert decided == ([42, 41, 42, 43] if answers == decide.SUPERSEDED else [42, 41, 43])


def test_a_named_find_that_stored_nothing_keeps_its_own_turn(monkeypatch: pytest.MonkeyPatch) -> None:
    """Review 2 of #5758. An event names a find, and that decision is superseded. Its own turn decides it once more,
    and no more often when that one stores nothing either. Red before: it was no find any more."""
    decided = list[int]()

    def one(_connection: Any, _repo: UUID, number: int, _now: Any, _switches: Switches, **_told: Any) -> str:
        decided.append(number)
        return decide.SUPERSEDED

    monkeypatch.setattr(decide, "decide_switched", one)
    work = decide._Pass(context(FakePool([], {}), E93_AGENT_DB_AUTHORITY))
    work.find([(REPO_ID, 42)])
    work.decide((REPO_ID, 42))
    for _call in range(2):
        work.late()
    assert (decided, work.undecided, work.decided) == ([42, 42], {}, set())


def test_a_find_left_by_an_error_waits_for_what_outdated_facts(monkeypatch: pytest.MonkeyPatch) -> None:
    """Review 2 of #5592, the figure of ADR-1869: an event outdates facts while the end fails that left a find. The next
    pass looks at every view, steps back and looks again before the decision, each for `LONGEST`."""
    found, begun = found_before_an_error(monkeypatch, 1, (0.2,), look=LONGEST, statements=LONGEST, outdates=True)
    failed = found[200] + 0.1
    print(f"left by an error, with outdated facts: waited {(begun[200] - failed) * 1000:.0f} ms after it")
    assert begun[200] - failed == pytest.approx(3 * LONGEST, abs=0.001)


def test_the_first_of_two_errors_on_one_worker_is_logged(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """Review 2 of #5592. The read of the batch fails while a view ages, so the same pass sweeps again, and there the
    read of the walk over every pull request fails too: the runner gets the last error, the log the one before it."""
    job, reads = Simulated(monkeypatch), list[float]()

    def read() -> None:
        job.spend(0.1)
        reads.append(job.at)
        raise RuntimeError(f"read {len(reads)} failed")

    job.pool.batch_read, job.ages_at = read, 0.15
    job.pool.next_built, decide._KNOWN[0], decide._AGES[:] = job.built(), True, [job.ages_at]
    decide._EVERY[0] = True
    with pytest.raises(RuntimeError, match="read 2 failed"):
        decide.run(job.context)
    assert reads == [pytest.approx(0.2), pytest.approx(0.4)], "the look of 100 ms between them"
    logged = [record for record in caplog.records if "a sweep failed before another one" in record.getMessage()]
    assert [str(record.exc_info[1]) for record in logged if record.exc_info] == ["read 1 failed"]
    assert decide._EVERY == [True], "the walk is left to the next pass"


@pytest.mark.parametrize("owed", ["every pull request", "the batch"])
def test_a_stream_of_finds_keeps_no_pass_from_its_walk(monkeypatch: pytest.MonkeyPatch, owed: str) -> None:
    """Review 2 of #5592. For 90 s every look of 100 ms finds another pull request beside newer facts while the next
    view ages, and each decision takes 300 ms. At 5 s more are named than are kept, or the batch is due; ten pull
    requests are open. Red before: the tail of the sweep went on as long as a look found something, so either walk began
    after the stream."""
    times = dict[int, float]()
    job, decided, walks, named_at = Simulated(monkeypatch), list[int](), list[float](), list[float]()
    looks, job.read = list[float](), 0.0
    monkeypatch.setattr(decide, "ASKED_MAX", 2)

    def look(_pool: Any, _now: Any) -> tuple[int, list[tuple[UUID, int]]]:
        looks.append(job.at)
        if job.at >= 90.0:
            return 0, []
        job.ages_at = job.at + 0.01
        decide.stored(decide.Decision("wait", HEAD, (), ages=job.built()), job.context.clock)
        job.spend(0.1)
        return 1, [(REPO_ID, 1000 + len(looks))]

    def one(_connection: Any, _repo: UUID, number: int, _now: Any, _switches: Switches, **_told: Any) -> str:
        decided.append(number)
        job.spend(0.3)
        times.setdefault(number, job.at)
        if owed == "every pull request" and job.at >= 5.0 and not named_at:
            named_at.append(job.at)
            for name in (1, 2, 3):
                decide.again(REPO_ID, name)
        return "wait"

    monkeypatch.setattr(decide, "age", look)
    monkeypatch.setattr(decide, "decide_switched", one)
    job.pool.batch_read = lambda: walks.append(job.at)
    job.pool.opened, job.pool.paged = [(REPO_ID, number) for number in range(10, 20)], True
    decide._BATCH_AT[0] = 5.0 if owed == "the batch" else 1000.0
    job.run()
    while job.at < 90.0:
        job.wait()
        job.run()
    since = named_at or [5.0]
    print(f"{owed} owed in a stream of finds: began {(walks[0] - since[0]) * 1000:.0f} ms later, all at {walks}")
    each = 0.1 + 0.3  # a decision with a look ahead of it
    assert walks[0] - since[0] <= 4 * each, "the find that runs, the look of the sweep and what that found"
    ended = max(times[number] for number in range(10, 20))
    print(f"{owed}: ten turns took {(ended - walks[0]) * 1000:.0f} ms")
    assert ended - walks[0] <= (10 + 1) * 2 * each, "a find before each turn, and what the look of the sweep found"
    if owed == "the batch":
        assert walks[1] - walks[0] <= decide.INTERVAL_SECONDS + (10 + 1) * 2 * each + 4 * each
    finds = [number for number in decided if number >= 1000]
    assert len(finds) == len(set(finds)), "each find once"
    assert len(finds) == len([at for at in looks if at < 90.0]), "and none is lost"


@pytest.mark.parametrize("named", [201, 202], ids=["the one whose turn it is", "a later one"])
@pytest.mark.parametrize("ahead", [1, 2], ids=["at their turn", "in the tail"])
def test_a_find_that_an_event_names_is_decided_once(monkeypatch: pytest.MonkeyPatch, ahead: int, named: int) -> None:
    """Review 2 of #5592. A look finds three pull requests; while the first is decided, an event names another one of
    them, which goes first then. Red before: the list of the finds had its own turn for it as well."""
    job, decided = Simulated(monkeypatch), list[int]()
    job.read, job.ages_at = 0.0, 0.05

    def look(_pool: Any, _now: Any) -> tuple[int, list[tuple[UUID, int]]]:
        aged = job.at > job.ages_at and not job.marks
        job.spend(0.1)
        job.marks += [job.at] if aged else []
        return int(aged), [(REPO_ID, number) for number in (200, 201, 202)] if aged else []

    def one(_connection: Any, _repo: UUID, number: int, _now: Any, _switches: Switches, **_told: Any) -> str:
        decided.append(number)
        job.spend(0.1)
        if number == 200:
            decide.again(REPO_ID, named)
        return "wait"

    monkeypatch.setattr(decide, "age", look)
    monkeypatch.setattr(decide, "decide_switched", one)
    job.pool.next_built, decide._KNOWN[0], decide._AGES[:] = job.built(), True, [job.ages_at]
    decide._BATCH_AT[0], decide._LOOKED[0] = decide.INTERVAL_SECONDS, (0.0, NOW)
    for number in range(
        1, ahead + 1
    ):  # the view ages during the first: before a second the look leaves them to the tail
        decide.again(REPO_ID, number)
    decide.run(job.context)
    print(f"{named} named while 200 is decided: decided {decided}")
    assert decided == [*range(1, ahead + 1), 200, named, 403 - named]


@pytest.mark.parametrize("fails", [1, 9], ids=["fails once", "keeps failing"])
@pytest.mark.parametrize("named", [201, 202], ids=["the one whose turn it is", "a later one"])
@pytest.mark.parametrize("ahead", [1, 2, 0], ids=["at their turn", "in the tail", "between the turns of the batch"])
def test_a_find_whose_named_decision_failed_keeps_its_own_turn(
    monkeypatch: pytest.MonkeyPatch, ahead: int, named: int, fails: int
) -> None:
    """Review of #5722. A look finds three pull requests; while the first is decided, an event names another one of
    them, whose decision fails then. Its own turn decides it once more, and no more often when that fails too. Red
    before: the failed decision took the find out, so its marked view waited for the cycle."""
    job, decided = Simulated(monkeypatch), list[int]()
    job.read, job.ages_at = 0.0, 0.05 if ahead else 0.15  # during the first decision, also after the look of the batch

    def look(_pool: Any, _now: Any) -> tuple[int, list[tuple[UUID, int]]]:
        aged = job.at > job.ages_at and not job.marks
        job.spend(0.1)
        job.marks += [job.at] if aged else []
        return int(aged), [(REPO_ID, number) for number in (200, 201, 202)] if aged else []

    def one(_connection: Any, _repo: UUID, number: int, _now: Any, _switches: Switches, **_told: Any) -> str:
        decided.append(number)
        job.spend(0.1)
        if number == 200:
            decide.again(REPO_ID, named)
        if number == named and decided.count(named) <= fails:
            raise RuntimeError("the transaction failed")
        return "wait"

    monkeypatch.setattr(decide, "age", look)
    monkeypatch.setattr(decide, "decide_switched", one)
    job.pool.next_built, decide._KNOWN[0], decide._AGES[:] = job.built(), True, [job.ages_at]
    decide._BATCH_AT[0], decide._LOOKED[0] = decide.INTERVAL_SECONDS if ahead else 0.0, (0.0, NOW)
    job.pool.opened = [] if ahead else [(REPO_ID, number) for number in range(1, 7)]
    for number in range(1, ahead + 1):
        decide.again(REPO_ID, number)
    work = decide._Pass(job.context)
    monkeypatch.setattr(decide, "_Pass", lambda _context: work)
    counted = decide.run(job.context)
    print(f"{named} named while 200 is decided, fails {fails} times at most: decided {decided}")
    assert [number for number in decided if number >= 200] == [200, named, 201, 202]
    assert counted["failed"] == min(fails, 2)
    assert not work.undecided, "nothing is kept after its own turn"


@pytest.mark.parametrize("wake", ["named", "outdated"])
@pytest.mark.parametrize("fails", ["look", "read"])
def test_no_wake_brings_a_retry_forward(monkeypatch: pytest.MonkeyPatch, fails: str, wake: str) -> None:
    """Review 2 of #5517. Events wake the job every 50 ms while each look, or each first read of the ages, fails. Red
    before: a wake by a name looked again after 250 ms each, one after `outdated` with every wake, and every pass
    repeated the read."""
    job, asked = Simulated(monkeypatch), list[float]()
    job.looks, job.read, job.takes = (0.0,), 0.0, (0.0,)

    def broken(*_args: Any, **_named: Any) -> Any:
        asked.append(job.at)
        raise RuntimeError("the database failed")

    monkeypatch.setattr(decide, "age" if fails == "look" else "_expires_in", broken)
    decide._BATCH_AT[0] = decide.INTERVAL_SECONDS
    for tick in range(80):
        job.at = tick / 20
        if wake == "named":
            decide.again(REPO_ID, 0)
        else:
            decide.outdated()
        decide.run(job.context)
    print(f"a failing {fails}, {wake} every 50 ms: asked {len(asked)} times in 4 s, {[round(at, 2) for at in asked]}")
    assert asked == [0.0, 0.25, 0.75, 1.75, 3.75]
    if (fails, wake) == ("look", "outdated"):
        assert decide._OUTDATED == [True], "kept until its look may run"


def test_a_look_beside_a_step_runs_while_it_runs() -> None:
    """On real threads: each of the two ends only once the other began, and a step that raises leaves no look behind."""
    looking, working, done = threading.Event(), threading.Event(), list[str]()

    def look() -> None:
        looking.set()
        done.append("look" if working.wait(10) else "the step never began")

    def work() -> str:
        working.set()
        return "step" if looking.wait(10) else "the look never began"

    assert decide._beside(look, work) == "step"
    assert done == ["look"]
    with pytest.raises(ValueError, match="not for the log"):
        decide._beside(look, _broken)
    assert len(done) == 2


def test_views_that_age_during_every_look_keep_no_decision_for_good(monkeypatch: pytest.MonkeyPatch) -> None:
    """Ten views age one after the other while each look takes 300 ms: every look answers times that passed before it,
    the decision waits for the first of them alone and runs beside the second (Review 2 of #5392), and no further look
    or read comes without a reason: one read before the first look and one after the last."""
    job, done = Simulated(monkeypatch), list[str]()
    job.looks, job.read, job.takes, job.ages_at = (0.3,), 0.0, (0.1,), 100.0
    job.pool.next_built = [NOW + timedelta(seconds=0.01 + number / 10 - hubfacts.MAX_AGE_S) for number in range(10)]

    def look(*args: Any) -> tuple[int, list[tuple[UUID, int]]]:
        done.append("look")
        return job.age(*args)

    def one(*args: Any, **told: Any) -> str:
        done.append("decision")
        return job.one(*args, **told)

    monkeypatch.setattr(decide, "age", look)
    monkeypatch.setattr(decide, "decide_switched", one)
    decide._BATCH_AT[0] = decide.INTERVAL_SECONDS
    decide.again(REPO_ID, 0)
    decide.run(job.context)
    assert done == ["look", "look", "decision", "look", "look", "look"]
    assert _expiry_reads(job.pool) == 2
    assert job.waits == pytest.approx(decide.INTERVAL_SECONDS - job.at)


def test_a_restored_view_says_when_it_ages(monkeypatch: pytest.MonkeyPatch) -> None:
    """The step back stores a view as current again, so its time is known like that of a decision."""
    monkeypatch.setattr(decide, "_monotonic", lambda: 1000.0)
    monkeypatch.setattr(decide, "_restored", lambda *_args, **_named: VIEW)
    frames_of(monkeypatch)
    pool, built = FakePool([], {}), NOW - timedelta(minutes=1)
    pool.readable = [(REPO_ID, 42, NOW, VIEW, ORG_ID, *(None,) * 5, built, *(None,) * 5)]
    decide._Pass(context(pool, E93_AGENT_DB_AUTHORITY)).age(look=True)
    assert [pytest.approx(1000.0 + hubfacts.MAX_AGE_S - 60)] == decide._TOLD


def test_a_view_another_writer_stored_during_a_pass_waits_for_one_decision(monkeypatch: pytest.MonkeyPatch) -> None:
    """Review 1 of #5374. During the first decision the merge executor commits a view that ages at once. Red before:
    0.94 s, since nothing told the pass, which looked only once its last look was half a second ago and a decision of
    450 ms had begun just before."""
    late = Simulated(monkeypatch).late(0.11, (0.019, 0.45), begins=0.1, stores_at=0.105)
    print(f"stored by another writer: marked {late * 1000:.0f} ms after its time")
    assert late == pytest.approx(0.109, abs=0.005)


@pytest.mark.parametrize("mid", [False, True], ids=["names begin the pass", "names come during a batch"])
def test_no_known_expiry_outlives_the_view_another_writer_stored(monkeypatch: pytest.MonkeyPatch, mid: bool) -> None:
    """Review 2 of #5355, its counterexample: a look at 0, at 10 ms the answer that no view ages, at 20 ms the merge
    executor commits a view that ages at 30 ms, three names come at 120 ms, two decisions take 370 and 450 ms, and a
    look takes 120 ms. Red before: the known answer kept the pass from asking, so the third decision brought the look
    at 940 ms and the mark came 1.03 s after the age. The same with the names in the middle of a running batch, whose
    first decision read that answer: 0.915 s."""
    job = Simulated(monkeypatch)
    if mid:
        late = job.late(0.145, (0.34, 0.45, 0.0), stores_at=0.14, ends="batch", mid=True, read=0.01, look=0.12)
    else:
        late = job.late(0.03, (0.37, 0.45, 0.0), begins=0.12, stores_at=0.02, known=True, read=0.01, look=0.12)
    print(f"known before the write, {'mid-pass' if mid else 'new pass'}: marked {late * 1000:.0f} ms after its time")
    assert late == pytest.approx(0.455 if mid else 0.21, abs=0.001)


def test_a_view_another_writer_stored_begins_the_pass_of_a_job_that_waits(monkeypatch: pytest.MonkeyPatch) -> None:
    """Review 1 of #5374. Red before: the job waited for what it knew itself, here for its batch a minute later. A view
    that ages after the next pass begins, and a second one after the first, bring no wake."""
    job = Simulated(monkeypatch)
    assert job.late(5.0, (), stores_at=2.0) == pytest.approx(0.1, abs=0.001)
    decide._BEGINS[0], job.at = 20.0, 10.0
    decide._TOLD.clear()
    job.woken = float("inf")
    for ages_at, woken in ((20.5, float("inf")), (15.0, 15.0), (16.0, 15.0)):
        job.ages_at = ages_at
        decide.stored(decide.Decision("wait", HEAD, (), ages=job.built()), job.context.clock)
        assert job.woken == pytest.approx(woken)
    assert [pytest.approx(20.5), pytest.approx(15.0), pytest.approx(16.0)] == decide._TOLD
    job.woken = float("inf")
    decide.stored(decide.Decision("wait", HEAD, (), tell=ORG_ID), job.context.clock)
    assert job.woken == float("inf"), "a view that does not age says nothing"


@pytest.mark.parametrize("ends", ["batch", "over"])
def test_a_pass_looks_before_it_ends_the_ended_decisions(monkeypatch: pytest.MonkeyPatch, ends: str) -> None:
    """Review 1 of #5374. Red before: a view that aged right after a look waited for the decision, for the end of the
    ended ones and only then for the look."""
    ages_at, begins, took = (0.4, 0.0, (0.07, 0.45)) if ends == "batch" else (0.1, 0.09, (0.45,))
    late = Simulated(monkeypatch).late(ages_at, took, begins=begins, ends=ends, statements=0.3, look=0.02)
    print(f"{ends}: marked {late * 1000:.0f} ms after its time")
    assert late < 0.6


def test_every_other_writer_says_when_its_view_ages(monkeypatch: pytest.MonkeyPatch) -> None:
    """The merge executor and the status of a resting task, each after its commit; a view of facts a minute old ages in
    nine. A decision that stored nothing new says nothing."""
    monkeypatch.setattr(decide, "_monotonic", lambda: 1000.0)
    frames_of(monkeypatch)
    ages_at = 1000.0 + hubfacts.MAX_AGE_S - 60
    pool = FakePool([], {42: row(stored(feature_facts(APP, change_class="tests")))})
    running = context(pool, E93_AGENT_DB_AUTHORITY)
    found = openpulls._Found((REPO_ID, 42), ORG_ID, ORG_ID, True, False, None, True, [ORG_ID])
    assert openpulls._judged(running, [found], NOW) == []
    assert [pytest.approx(ages_at)] == decide._TOLD

    switches = Switches("dev", frozenset((E93_AGENT_DB_AUTHORITY,)))
    with pool.connection() as connection:
        decision = decide.decided(connection, REPO_ID, 42, NOW, switches)
    assert decision is not None
    assert decision.ages == NOW - timedelta(minutes=1)
    answers = [decision, dataclasses.replace(decision, tell=None)]
    monkeypatch.setattr(decide, "decided", lambda *_args: answers.pop(0))
    request = Pinned("", APP.name, 42, "develop", HEAD, engine.VERSION, 0, origin="order", person=False)
    asked = ("order", *row(None)[:15])
    monkeypatch.setattr(pool, "connection", lambda: _answering(asked))
    assessor = engine.HubAssessor(
        pool, lambda: NOW, criteria_on_hub=True, criteria=lambda *_args: None, decided=True, switches=switches
    )
    for expected in ([pytest.approx(ages_at)], []):
        decide._TOLD.clear()
        assessor.assess(request)
        assert expected == decide._TOLD


def test_a_frame_that_cannot_be_sent_loses_no_time_of_a_view(monkeypatch: pytest.MonkeyPatch) -> None:
    """The job learns when a stored view ages before its pages are told, from the merge executor and from the step
    back."""
    monkeypatch.setattr(decide, "_monotonic", lambda: 1000.0)
    monkeypatch.setattr("agent_hub.pulls.frames.send", _broken)
    monkeypatch.setattr(decide, "_restored", lambda *_args, **_named: VIEW)
    built, ages_at = NOW - timedelta(minutes=1), pytest.approx(1000.0 + hubfacts.MAX_AGE_S - 60)
    pool = FakePool([], {})
    pool.readable = [(REPO_ID, 42, NOW, VIEW, ORG_ID, *(None,) * 5, built, *(None,) * 5)]
    decide._Pass(context(pool, E93_AGENT_DB_AUTHORITY)).age(look=True)
    assert [ages_at] == decide._TOLD
    decide._TOLD.clear()
    decision = decide.Decision("wait", HEAD, (), tell=ORG_ID, ages=built)
    monkeypatch.setattr(decide, "decided", lambda *_args: decision)
    monkeypatch.setattr(pool, "connection", lambda: _answering(("order", *row(None)[:15])))
    switches = Switches("dev", frozenset((E93_AGENT_DB_AUTHORITY,)))
    assessor = engine.HubAssessor(
        pool, lambda: NOW, criteria_on_hub=True, criteria=lambda *_args: None, decided=True, switches=switches
    )
    with pytest.raises(ValueError, match="not for the log"):
        assessor.assess(Pinned("", APP.name, 42, "develop", HEAD, engine.VERSION, 0, origin="order", person=False))
    assert [ages_at] == decide._TOLD


@contextmanager
def _answering(found: tuple[Any, ...]) -> Iterator[Any]:
    """A connection whose every statement finds the one row."""

    @contextmanager
    def transaction() -> Iterator[None]:
        yield

    yield SimpleNamespace(transaction=transaction, execute=lambda *_args: SimpleNamespace(fetchone=lambda: found))


def test_a_slow_look_alone_brings_no_further_look(monkeypatch: pytest.MonkeyPatch) -> None:
    """However long its look took, a pass during which no view aged begins no other one, so the job comes to rest."""
    at = [1000.0]
    waits: list[float] = []

    def slow(_pool: Any, _now: Any) -> tuple[int, list[tuple[UUID, int]]]:
        at[0] += 0.6
        return 1, []

    monkeypatch.setattr(decide, "_monotonic", lambda: at[0])
    monkeypatch.setattr(decide, "age", slow)
    monkeypatch.setattr(decide, "next_pass", lambda _name, seconds: waits.append(seconds))
    pool = FakePool([], {})
    decide.run(context(pool, E93_AGENT_DB_AUTHORITY))
    assert _expiry_reads(pool) == 1
    assert waits == [pytest.approx(decide.INTERVAL_SECONDS)]


def test_a_pass_at_the_very_end_of_the_spacing_looks(monkeypatch: pytest.MonkeyPatch) -> None:
    """`run` begins the next pass `SPACING_SECONDS` after the last look when a known expiry has passed. Red before: for
    some times the rounded difference was below the spacing, so that pass neither looked nor read and began again."""
    at = [0.0]
    monkeypatch.setattr(decide, "_monotonic", lambda: at[0])
    for looked in (number / 10 for number in range(1, 500)):
        decide._LOOKED[0], at[0] = (looked, NOW), looked + decide.SPACING_SECONDS
        pool = FakePool([], {})
        decide.sweep(context(pool, E93_AGENT_DB_AUTHORITY), batch=False)
        assert _looks(pool) == 1, looked


def _expiry_reads(pool: FakePool) -> int:
    return len([sql for sql, _params in pool.asked if sql == decide._NEXT_BUILT])


def test_a_stream_of_named_passes_reads_the_next_expiry_once_each(monkeypatch: pytest.MonkeyPatch) -> None:
    """Review 1 of #5302. Red before: a pass forgot the expiry the one before had read, so each that began 0.1 s to
    0.25 s after a look read it before its decision and once more at its end. The known age still makes the pass look at
    once when it is reached."""
    at = [0.0]
    monkeypatch.setattr(decide, "_monotonic", lambda: at[0])
    monkeypatch.setattr(decide, "wake", lambda _name, after=0.0: True)
    monkeypatch.setattr(decide, "next_pass", lambda _name, _seconds: None)
    pool = FakePool([], {})
    pool.next_built = NOW + timedelta(seconds=0.2) - timedelta(seconds=hubfacts.MAX_AGE_S)
    running = context(pool, E93_AGENT_DB_AUTHORITY)
    running.clock = lambda: NOW + timedelta(seconds=at[0])
    found = []
    for begins in (0.0, 0.12, 0.16, 0.24):
        at[0] = begins
        pool.asked.clear()
        decide.again(REPO_ID, 42)
        decide.run(running)
        found.append((_expiry_reads(pool), _looks(pool)))
    assert found == [(1, 1), (1, 0), (1, 0), (1, 1)]


@pytest.mark.parametrize("changed", [False, True])
def test_a_decision_that_changed_a_view_says_when_it_ages(monkeypatch: pytest.MonkeyPatch, changed: bool) -> None:
    """The view it stored may age before every other one, so the running pass looks then, without a statement that asks
    for the time (Review 2 of #5374)."""
    at = [0.0]
    monkeypatch.setattr(decide, "_monotonic", lambda: at[0])
    monkeypatch.setattr(decide, "wake", lambda _name, after=0.0: True)
    monkeypatch.setattr(decide, "next_pass", lambda _name, _seconds: None)
    frames_of(monkeypatch)

    def one(_connection: Any, _repo: UUID, number: int, _now: Any, _switches: Switches, *, told: Any) -> str:
        at[0] += 0.06
        if changed and number == 1:
            ages = NOW + timedelta(seconds=0.1 - hubfacts.MAX_AGE_S)
            told(decide.Decision("wait", HEAD, ("checks",), tell=ORG_ID, ages=ages))
        return "wait"

    monkeypatch.setattr(decide, "decide_switched", one)
    pool = FakePool([], {})
    pool.next_built = NOW
    running = context(pool, E93_AGENT_DB_AUTHORITY)
    decide.run(running)
    pool.asked.clear()
    at[0] = 0.01
    for number in (1, 2, 3, 4):
        decide.again(REPO_ID, number)
    decide.run(running)
    assert (_expiry_reads(pool), _looks(pool)) == (1, 1 if changed else 0)


def test_a_pass_reads_the_ages_once_and_a_failed_read_stops_nothing(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """Many short decisions cost no statement each; a failure to read the ages stops neither them nor the next pass,
    which begins at once here, since the decisions took longer than the wait before the read is tried again."""
    at = [1000.0]
    waits: list[float] = []
    monkeypatch.setattr(decide, "_monotonic", lambda: at[0])
    monkeypatch.setattr(decide, "next_pass", lambda _name, seconds: waits.append(seconds))
    decided: list[int] = []

    def one(_connection: Any, _repo: UUID, number: int, _now: Any, _switches: Switches, **_told: Any) -> str:
        decided.append(number)
        at[0] += 0.04
        return "wait"

    monkeypatch.setattr(decide, "decide_switched", one)
    numbers = list(range(1, 11))
    pool = FakePool([(REPO_ID, number) for number in numbers], {})
    pool.next_built = NOW
    running = context(pool, E93_AGENT_DB_AUTHORITY)
    decide.run(running)
    assert (_expiry_reads(pool), _looks(pool)) == (1, 1)
    monkeypatch.setattr(decide, "_expires_in", _broken)
    forget()
    at[0] += decide.INTERVAL_SECONDS
    decide.run(running)
    assert decided == numbers * 2
    assert _looks(pool) == 2
    assert waits == [pytest.approx(decide.INTERVAL_SECONDS), 0.0]
    assert "reading the ages of the stored views failed" in caplog.text


def test_passes_of_named_events_keep_the_space_between_two_looks_at_every_view(monkeypatch: pytest.MonkeyPatch) -> None:
    """A stream of events begins passes without a pause; the walk over every view does not come with each."""
    at = [1000.0]
    monkeypatch.setattr(decide, "_monotonic", lambda: at[0])
    monkeypatch.setattr(decide, "wake", lambda _name, after=0.0: True)
    pool = FakePool([], {})
    found = []
    for later in (0.0, 0.1, decide.SPACING_SECONDS - 0.1):
        at[0] += later
        decide.again(REPO_ID, 42)
        assert decide.sweep(context(pool, E93_AGENT_DB_AUTHORITY), batch=False) == {"not_open": 1}
        found.append(_looks(pool))
    assert found == [1, 1, 2]
    decide.outdated()
    decide.sweep(context(pool, E93_AGENT_DB_AUTHORITY), batch=False)
    assert _looks(pool) == 3, "facts that were outdated are looked at all the same"


def test_a_pass_tells_the_pages_only_what_changed_and_never_later_than_its_bound(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """KONZEPT E-105: the frame follows each stored change within `TELL_SECONDS` while the pass goes on, one frame
    for all of an organization, and a decision that says the same again sends none. What the cycle finds changed in a
    current view although no event named it is logged as a defect of the event path."""
    at = [1000.0]
    monkeypatch.setattr(decide, "_monotonic", lambda: at[0])
    sent = frames_of(monkeypatch)
    woken: list[str] = []
    monkeypatch.setattr(decide, "wake", woken.append)
    told = {42: True, 43: True, 44: None, 45: False}

    def one(_connection: Any, _repo: UUID, number: int, _now: Any, _switches: Switches, *, told: Any) -> str:
        at[0] += 0.15
        if (found := tells[number]) is not None:
            told(decide.Decision("wait", HEAD, ("checks",), tell=ORG_ID, found=found))
        return "wait"

    tells = told
    monkeypatch.setattr(decide, "decide_switched", one)
    pool = FakePool([(REPO_ID, number) for number in told], {})
    decide.sweep(context(pool, E93_AGENT_DB_AUTHORITY))
    assert sent == [{ORG_ID}] * 2, "42 and 43 in one frame, 45 in the next"
    assert woken == [hold.JOB] * 2, "what holds the merges is stored again after each of them, not after the pass"
    assert caplog.text.count("changed without an event that named it") == 2
    caplog.clear()
    decide.again(REPO_ID, 42)
    decide.sweep(context(FakePool([], {}), E93_AGENT_DB_AUTHORITY), batch=False)
    assert (len(sent), caplog.text) == (3, "")


@pytest.mark.parametrize(
    ("features", "kept", "asked", "written"),
    [
        ((RECORDS_DECIDE,), True, True, True),
        ((RECORDS_DECIDE,), False, True, False),
        ((RECORDS_DECIDE,), True, False, False),
        ((), True, True, False),
    ],
    ids=["a record after the end", "no view kept", "nothing recorded", "the records do not decide"],
)
def test_a_record_after_the_end_changes_only_the_reviews_of_the_kept_view(
    monkeypatch: pytest.MonkeyPatch, *, features: tuple[str, ...], kept: bool, asked: bool, written: bool
) -> None:
    monkeypatch.setattr(decide, "wake", lambda _name: True)
    view = {**VIEW, "rules": [["review2", "not_applicable", "missing"], ["merge_blockers", "pass", None]]}
    pool = FakePool([(REPO_ID, 42)], {})
    pool.ended_reviews = (view, ORG_ID, "no_defect", True, "defects", True, None, None, NOW) if kept else None
    sent = frames_of(monkeypatch)
    if asked:
        decide.again(REPO_ID, 42)
    assert decide.sweep(context(pool, E93_AGENT_DB_AUTHORITY, *features)) == {"not_open": 1}
    marks = [params for sql, params in pool.asked if sql == decide._MARK]
    assert sent == ([{ORG_ID}] if written else [])
    if not written:
        assert marks == []
        return
    [(found, repo_id, number)] = marks
    assert (repo_id, number) == (REPO_ID, 42)
    entries = {"review1": [tree.MET, "review_clean"], "review2": [tree.NOT_NEEDED, "review_found"]}
    assert found.obj == {**view, "reviews": entries, "reviews_at": format_time(NOW)}
    pool.asked.clear()
    pool.ended_reviews = (found.obj, *(pool.ended_reviews or ())[1:])
    decide.again(REPO_ID, 42)
    decide.sweep(context(pool, E93_AGENT_DB_AUTHORITY, *features))
    assert (decide._MARK in [sql for sql, _params in pool.asked], len(sent)) == (False, 1), "the same again"


@pytest.mark.parametrize("found", ["fresh", "aged", "none", "failed"])
def test_every_view_holds_the_reviews_of_the_records_with_the_time_they_were_read(found: str) -> None:
    """KONZEPT E-101. Red before: the request combined them with the stored rule and stamped its own time. With the
    switch `records_decide` off the view names none, and the rules alone answer."""
    facts = stored(feature_facts(APP, change_class="tests", review1="missing", review2="missing"))
    base = {"fresh": row(facts), "aged": aged(facts), "none": row(None),
            "failed": row({"head_at": "never", checks.ROWS: "success"})}[found]  # fmt: skip
    kept: Any = ("develop", None, None)

    def view(records: bool) -> Any:
        columns = ONLY_REVIEW1 if records else ()
        decision = decide.decision_of((*base, *columns), APP.name, "develop", NOW, records=records)
        return decide.view_of(decision, HEAD, "develop", base[7], kept)[0]

    told = view(True)
    assert (told["head"], told["base"], told["reviews_at"]) == (HEAD, "develop", format_time(NOW))
    assert told["reviews"]["review1"] == [tree.MET, "review_clean"]
    judged = found in ("fresh", "aged")
    assert told["reviews"]["review2"] == [tree.OPEN if judged else tree.UNKNOWN, "review_missing"]
    assert tree.before(told)["reviews"]["review1"] == [tree.MET, "review_clean"]
    unrecorded = view(False)
    assert unrecorded is None or "reviews" not in unrecorded


def test_off_the_job_reads_and_writes_nothing() -> None:
    assert decide.sweep(context(Untouched())) == {}
    assert decide._after[0] == decide.FIRST


def test_the_decision_is_the_executors_own_assessment_with_every_blocker() -> None:
    clean = decide.decision_of(row(stored(feature_facts(APP, change_class="tests"))), APP.name, "develop", NOW)
    assert clean == decide.Decision("merge", HEAD, ())
    person = decide.decision_of(row(stored(feature_facts(APP, change_class="none"))), APP.name, "develop", NOW)
    assert (person.verdict, person.assessed_sha) == ("person", HEAD)
    red = stored(feature_facts(APP, checks="failure", red_checks=True, review2="defects", mergeable=False))
    blocked = decide.decision_of(row(red), APP.name, "develop", NOW)
    assert blocked.verdict not in ("merge", "person")
    assert len(blocked.blockers) >= 2  # every failing rule, not only the first
    request = Pinned("", APP.name, 42, "develop", HEAD, engine.VERSION, 0, origin=decide.ORIGIN, person=False)
    inputs, _origin = engine.inputs_of((decide.ORIGIN, *row(red)[:15]), request, NOW)
    expected = assess(inputs)
    assert (blocked.verdict, blocked.blockers) == (expected.verdict, engine.failing(expected))


NO_RECORD = (None, None, None, None, None, None, None, None, 0, 0)
"""The review columns of `decide._ROW_RECORDED` (from `decide.REVIEWS` on) without a review record, the classes their
records confirm and the time of the Review 1 record of the head (none), then the freeze column `z.frozen` and the
freeze revision (0) of an organization without a freeze row, then the repository's revision (0, never changed)."""
RECORDED = ("no_defect", True, "no_defect", True, None, None, NOW, None, 0, 0)
"""The review columns of a clean Review 1 and Review 2 record of the head that confirm no class, Review 1 given at
`NOW`, then no freeze row and the repository's revision."""
ONLY_REVIEW1 = ("no_defect", True, None, False, None, None, NOW, None, 0, 0)
"""The review columns of a clean Review 1 record of the head and no Review 2, then no freeze row and the repository's
revision."""


def recorded(frozen: bool | None, revision: int = 0, repo_revision: int = 0) -> tuple[Any, ...]:
    """`RECORDED` with the freeze column `z.frozen` of `frozen` (None: the organization has no freeze row), the freeze
    revision `revision` and the repository's revision `repo_revision`."""
    return (*RECORDED[: review_columns.COUNT], frozen, revision, repo_revision)


@pytest.mark.parametrize("records", [False, True])
def test_with_records_the_stored_verdict_follows_the_record_not_the_comment(records: bool) -> None:
    """Switch `records_decide` (docs/platform/pull-request-records.md, "The record decides"): on, the stored decision
    takes Review 1 and Review 2 from the pull request's review columns, which only review records set; a comment the
    kept facts were built from counts for nothing. Off, the comments decide and the columns are not read."""
    commented = (*row(stored(feature_facts(APP, change_class="tests"))), *NO_RECORD)
    unread = stored(feature_facts(APP, change_class="tests", review1="missing", review2="missing"))
    recorded = (*row(unread), *RECORDED)
    by_comment = decide.decision_of(commented, APP.name, "develop", NOW, records=records)
    by_record = decide.decision_of(recorded, APP.name, "develop", NOW, records=records)
    merged = decide.Decision("merge", HEAD, ())
    assert (by_comment == merged, by_record == merged) == (not records, records)
    assert (by_record if not records else by_comment).blockers  # what does not count names why


def test_the_statement_of_the_switch_off_is_the_one_from_before_and_the_switched_one_adds_the_review_columns() -> None:
    """Review 2 of #2296, defect 4: with the switch off the job reads exactly the statement from before the switch
    (`_ROW`, `REVIEWS` columns); only with it on does it read `_ROW_RECORDED`, the same statement with the review
    columns appended (`review_columns.COLUMNS`). The last column of each is the admin's release (ADR-1153)."""
    columns, rest = parts()
    assert len(columns.replace(holds.FACTS, "facts").split(",")) == decide.REVIEWS
    assert "review" not in columns.replace(holds.FACTS, "")  # the setting of the merge names Review 2
    assert "open_blockers" not in decide._ROW + decide._ROW_RECORDED
    # the switch-off statement reads no record; the switched one reads them only through the review columns, which test
    # a review record of exactly the head (`review_columns._RECORD_OF_HEAD`, the visual carry `_CARRIED`)
    assert "pull_record" not in decide._ROW
    assert "pull_record" not in decide._ROW_RECORDED.replace(review_columns.COLUMNS, "")
    assert "merge_freeze" not in decide._ROW + decide._ROW_BLOCKERS
    assert "decision_revision" not in decide._ROW + decide._ROW_BLOCKERS
    assert columns + ", " + review_columns.COLUMNS + FREEZE + RELEASE + FROM + frozen(rest) == decide._ROW_RECORDED
    assert decide.row_statement(classes=False, records=False) == decide._ROW
    assert decide.row_statement(classes=False, records=True) == decide._ROW_RECORDED


FROM = " FROM hub.core_pull p "
"""Where the tables of the statement begin: the kept facts (`holds.FACTS`) hold reads of their own."""
FREEZE = ", z.frozen, COALESCE(z.revision, 0), r.decision_revision"
"""The freeze and its revision (ADR-2363), then the repository's revision (#2383), before the release the last three
columns of the statements of the switch `records_decide`."""
RELEASE = ", " + mergereleases.STANDING
"""The admin's release that holds for the pull request, the last column of every statement (ADR-1153)."""
HEAD_BLOCKERS = (
    "(SELECT sum(b.blockers) FROM hub.pull_record b WHERE b.repo_id = p.repo_id AND b.number = p.number"
    " AND b.head_sha = p.head_sha AND b.kind IN ('review', 'carried_review'))"
)
"""The merge blockers of the review records at the head the statement reads, counted by key (#2383): the executor and
the stored decision read the same expression, never the kept `p.open_blockers`."""


def parts() -> tuple[str, str]:
    """The columns of `decide._ROW` before the release, and what follows `FROM`."""
    columns, rest = decide._ROW.split(FROM, 1)
    assert columns.endswith(RELEASE)
    return columns.removesuffix(RELEASE), rest


def frozen(rest: str) -> str:
    """The `FROM` part of `rest` with the organization's freeze joined by its key (switch `records_decide`)."""
    tables, where = rest.split(" WHERE ", 1)
    return tables + " LEFT JOIN hub.merge_freeze z ON z.org_id = r.org_id WHERE " + where


def test_the_statements_of_finding_classes_add_open_blockers_before_the_review_columns() -> None:
    """ADR-2294 as amended by #2383: only while the switch `finding_classes` is on does step 2 read the merge blockers
    of the review records at the head it reads (`HEAD_BLOCKERS`, the executor's own expression), at `OPEN_BLOCKERS`,
    never the kept `p.open_blockers`; the review columns of `records_decide` follow it (`reviews_at`), then the freeze
    (`frozen_at`, ADR-2363) and the repository's revision (`repo_revision_at`)."""
    columns, rest = parts()
    assert engine.HEAD_BLOCKERS == HEAD_BLOCKERS
    assert decide.row_statement(classes=True, records=False) == columns + ", " + HEAD_BLOCKERS + RELEASE + FROM + rest
    assert decide.row_statement(classes=True, records=True) == (
        columns + ", " + HEAD_BLOCKERS + ", " + review_columns.COLUMNS + FREEZE + RELEASE + FROM + frozen(rest)
    )
    assert all("open_blockers" not in statement for statement in ROWS)
    assert decide.OPEN_BLOCKERS == decide.REVIEWS
    assert (decide.reviews_at(False), decide.reviews_at(True)) == (decide.REVIEWS, decide.REVIEWS + 1)
    assert decide.frozen_at(False) == decide.REVIEWS + review_columns.COUNT
    assert decide.frozen_at(True) == decide.REVIEWS + 1 + review_columns.COUNT
    assert all(decide.revision_at(classes) == decide.frozen_at(classes) + 1 for classes in (False, True))
    assert all(decide.repo_revision_at(classes) == decide.revision_at(classes) + 1 for classes in (False, True))
    assert len(ROWS) == len(SWITCHED)


@pytest.mark.parametrize("records", [False, True])
def test_with_classes_a_head_without_a_review_record_is_unknown_and_holds(records: bool) -> None:
    """#2383: no review record of the head is a NULL count, which is unknown and never met - the decision names
    `merge_blockers` and is no merge, as with an open merge blocker; a count of 0 at the head passes."""
    unread = feature_facts(APP, change_class="tests", review1="missing", review2="missing")
    facts = stored(unread if records else feature_facts(APP, change_class="tests"))
    reviews = RECORDED if records else ()
    unknown = decide.decision_of(
        (*row(facts, open_blockers=0)[:-1], None, *reviews), APP.name, "develop", NOW, classes=True, records=records
    )
    assert unknown == decide.Decision("wait", HEAD, ("merge_blockers",))
    clean = decide.decision_of(
        (*row(facts, open_blockers=0), *reviews), APP.name, "develop", NOW, classes=True, records=records
    )
    assert clean == decide.Decision("merge", HEAD, ())


@pytest.mark.parametrize("classes", [False, True])
@pytest.mark.parametrize("change_class", ["tests", "none"])
def test_with_records_a_frozen_organization_is_the_first_blocker_and_blocks(classes: bool, change_class: str) -> None:
    """ADR-2363: with the switch `records_decide` on, a frozen organization (`z.frozen` true) is the gate `frozen`,
    first among the blockers, before the hub-wide gates, and turns `merge` and `person` into `blocked`; no freeze row
    (NULL) and a thawed one (false) change nothing."""
    facts = stored(feature_facts(APP, change_class=change_class, review1="missing", review2="missing"))
    found = row(facts, open_blockers=0 if classes else None)
    verdict = "merge" if change_class == "tests" else "person"
    for thawed in (None, False):
        free = decide.decision_of((*found, *recorded(thawed)), APP.name, "develop", NOW, classes=classes, records=True)
        assert (free.verdict, free.assessed_sha, free.blockers) == (verdict, HEAD, ())
        assert free.method == "squash"
        assert free.stage == "feature"
    held = decide.decision_of((*found, *recorded(True)), APP.name, "develop", NOW, classes=classes, records=True)
    assert held == decide.Decision("blocked", HEAD, (decide.FROZEN,))
    assert held.method is None
    gated = decide.decision_of(
        (*found, *recorded(True)), APP.name, "develop", NOW, (engine.CRITERIA,), classes=classes, records=True
    )
    assert gated == decide.Decision("blocked", HEAD, (decide.FROZEN, engine.CRITERIA))
    assert decide.FROZEN == "frozen"


def test_with_records_a_frozen_organization_keeps_the_rules_that_fail_after_it() -> None:
    """A frozen organization comes first and the pull request's own failing rules follow it; an unread head stays
    `unknown` behind the freeze, so the executor still waits for its facts (`Decision.unread`)."""
    red = stored(feature_facts(APP, checks="failure", red_checks=True, review1="missing", review2="missing"))
    open_rules = decide.decision_of((*row(red), *recorded(None)), APP.name, "develop", NOW, records=True)
    held = decide.decision_of((*row(red), *recorded(True)), APP.name, "develop", NOW, records=True)
    assert held.blockers == (decide.FROZEN, *open_rules.blockers)
    assert held.verdict == open_rules.verdict
    unread = decide.decision_of((*row(None), *recorded(True)), APP.name, "develop", NOW, records=True)
    assert (unread.verdict, unread.blockers) == ("unknown", (decide.FROZEN, "facts"))
    assert unread.unread() is True
    assert unread.stage is not None
    assert decide.Decision("unknown", None, (decide.FAILED,)).unread() is False
    assert decide.Decision("unknown", None, (decide.CONTRADICTORY, "facts")).unread() is False


def test_without_records_the_freeze_is_not_read() -> None:
    """Switch `records_decide` off: the statement reads no freeze, and a trailing column is never taken for one."""
    found = (*row(stored(feature_facts(APP, change_class="tests"))), True)
    assert decide.decision_of(found, APP.name, "develop", NOW) == decide.Decision("merge", HEAD, ())


@pytest.mark.parametrize("review2", ["missing", "waived"])
def test_with_records_a_one_review_author_with_only_review_1_is_no_merge(review2: str) -> None:
    """`one_review_authors` waives no Review 2 for a merge (ADR-1153, `automerge.conditions`): with the switch on, a
    clean Review 1 record alone - whoever opened the pull request, whatever the kept facts say of Review 2 (the guard's
    `waived` of an older runner, or missing) - leaves Review 2 missing, and the stored decision is no merge."""
    unread = stored(feature_facts(APP, change_class="tests", review1="missing", review2=review2))
    found = decide.decision_of((*row(unread), *ONLY_REVIEW1), APP.name, "develop", NOW, records=True)
    assert found.verdict != "merge"
    assert "review2" in found.blockers
    assert "review1" not in found.blockers  # the record's Review 1 counts


@pytest.mark.parametrize(
    "found",
    [
        row(None),  # no facts kept: missing data
        row(stored(feature_facts(APP, change_class="tests")), built_head=OTHER),  # facts of another head: stale
    ],
)
def test_missing_or_stale_facts_block_and_name_no_head(found: tuple[Any, ...]) -> None:
    decision = decide.decision_of(found, APP.name, "develop", NOW)
    assert decision.verdict != "merge"
    assert decision.assessed_sha is None
    assert decision.blockers


def test_a_contradictory_merge_is_stored_as_unknown(monkeypatch: pytest.MonkeyPatch) -> None:
    def moved(inputs: Any) -> contract.Assessment:
        return dataclasses.replace(assess(inputs), head_sha=OTHER)

    monkeypatch.setattr(decide, "assess", moved)
    found = decide.decision_of(row(stored(feature_facts(APP, change_class="tests"))), APP.name, "develop", NOW)
    assert found == decide.Decision("unknown", OTHER, (decide.CONTRADICTORY,))


def test_a_failed_assessment_blocks(monkeypatch: pytest.MonkeyPatch) -> None:
    def broken(inputs: Any) -> contract.Assessment:
        raise ValueError("broken facts")

    monkeypatch.setattr(decide, "assess", broken)
    found = decide.decision_of(row(stored(feature_facts(APP))), APP.name, "develop", NOW)
    assert found == decide.Decision("unknown", None, (decide.FAILED,))


def test_the_hub_wide_gates_follow_the_executors_switches() -> None:
    assert decide.gates(Switches("dev", frozenset({MERGE_EXECUTOR, MERGE_CRITERIA_HUB}))) == ()
    assert decide.gates(Switches("dev", frozenset({MERGE_EXECUTOR}))) == (engine.CRITERIA,)
    assert decide.gates(Switches("dev", frozenset({MERGE_CRITERIA_HUB}))) == (decide.UNASSESSED,)
    assert decide.gates(Switches("prd")) == (decide.UNASSESSED, engine.CRITERIA)


def test_without_the_kept_constraints_check_merge_criteria_blocks(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(engine, "WORKGROUP_CRITERIA", engine.no_kept_criteria)
    assert decide.gates(Switches("dev", frozenset({MERGE_EXECUTOR, MERGE_CRITERIA_HUB}))) == (engine.CRITERIA,)


@pytest.mark.parametrize("change_class", ["tests", "none"])
def test_a_closed_gate_never_leaves_merge_or_person(change_class: str) -> None:
    """The executor refuses every request on `merge_criteria` while `merge_criteria_hub` is off (ADR-1316 D-7), so the
    decision never reads `merge` or `person` then: the gate is the first blocker, the pull request's own rules
    follow."""
    found = row(stored(feature_facts(APP, change_class=change_class)))
    gated = decide.decision_of(found, APP.name, "develop", NOW, (engine.CRITERIA,))
    assert gated == decide.Decision("blocked", HEAD, (engine.CRITERIA,))
    red = row(stored(feature_facts(APP, checks="failure", red_checks=True, review2="defects")))
    open_rules = decide.decision_of(red, APP.name, "develop", NOW)
    both = decide.decision_of(red, APP.name, "develop", NOW, (decide.UNASSESSED, engine.CRITERIA))
    assert both.blockers == (decide.UNASSESSED, engine.CRITERIA, *open_rules.blockers)
    assert both.verdict == open_rules.verdict


def test_a_pass_writes_one_decision_per_open_pull_request_by_its_key_and_ends_the_ended() -> None:
    facts = stored(feature_facts(APP, change_class="tests"))
    pool = FakePool([(REPO_ID, 42), (REPO_ID, 43), (REPO_ID, 44)], {42: row(facts), 43: row(facts, state="closed")}, 2)
    counted = decide.sweep(context(pool, E93_AGENT_DB_AUTHORITY, MERGE_EXECUTOR, MERGE_CRITERIA_HUB))
    assert counted == {"merge": 1, "not_open": 2, "ended": 2}
    written = pool.written()
    assert len(written) == 1
    repo_id, number, org_id, head, assessed, verdict, blockers, version, at = written[0][:9]
    assert (repo_id, number, org_id, head, assessed, verdict, blockers) == (
        REPO_ID,
        42,
        ORG_ID,
        HEAD,
        HEAD,
        "merge",
        [],
    )
    assert (version, at) == (engine.VERSION, NOW)
    assert [sql for sql, _params in pool.asked[:2]] == [decide._AGED, decide._READABLE]
    assert pool.asked[2] == (decide._OPEN, (*decide.FIRST, decide.BATCH))
    assert pool.asked[-1] == (decide._END, (NOW, decide.ENDED_BATCH))
    assert decide._after[0] == decide.FIRST  # a short batch reached the end: the next pass starts a new cycle
    gated = FakePool([(REPO_ID, 42)], {42: row(facts)})
    assert decide.sweep(context(gated, E93_AGENT_DB_AUTHORITY, MERGE_EXECUTOR)) == {"blocked": 1}
    assert gated.written()[0][5:7] == ("blocked", [engine.CRITERIA])


@pytest.mark.parametrize(("classes", "blockers"), [(False, None), (True, 0)])
def test_without_an_open_merge_blocker_or_the_switch_the_decision_is_as_before(
    classes: bool, blockers: int | None
) -> None:
    """Switch `finding_classes` off (ADR-2294): the row carries no count of open merge blockers and the decision is the
    one from before; on, a count of zero changes none either."""
    found = row(stored(feature_facts(APP, change_class="tests")), open_blockers=blockers)
    assert decide.decision_of(found, APP.name, "develop", NOW, classes=classes) == decide.Decision("merge", HEAD, ())


@pytest.mark.parametrize(("classes", "records"), SWITCHED)
def test_each_state_of_the_two_switches_takes_its_columns_of_its_row(classes: bool, records: bool) -> None:
    """The source of Review 1 and Review 2 is the switch `records_decide`'s, what blocks a merge the switch
    `finding_classes`'s: with `records` the clean review record of the head stands for the missing comments, with
    `classes` an open merge blocker holds the merge, also when both are on (the review columns follow the count)."""
    unread = feature_facts(APP, change_class="tests", review1="missing", review2="missing")
    facts = stored(unread if records else feature_facts(APP, change_class="tests"))
    found = (*row(facts, open_blockers=1 if classes else None), *(RECORDED if records else ()))
    expected = decide.Decision("wait", HEAD, ("merge_blockers",)) if classes else decide.Decision("merge", HEAD, ())
    assert decide.decision_of(found, APP.name, "develop", NOW, classes=classes, records=records) == expected
    if classes:
        cleared = (*row(facts, open_blockers=0), *(RECORDED if records else ()))
        merged = decide.decision_of(cleared, APP.name, "develop", NOW, classes=classes, records=records)
        assert merged == decide.Decision("merge", HEAD, ())


def test_with_the_switch_on_an_open_merge_blocker_is_a_blocker_of_the_decision() -> None:
    """Switch on: the decision names `merge_blockers` exactly as the executor's assessor refuses on it; the stored
    decision on a real database is `tests/platform/hub/automerge/test_merge_blockers_lifecycle.py`."""
    found = row(stored(feature_facts(APP, change_class="tests")), open_blockers=1)
    on = decide.decision_of(found, APP.name, "develop", NOW, classes=True)
    assert on == decide.Decision("wait", HEAD, ("merge_blockers",))


@pytest.mark.parametrize("records", [False, True])
def test_a_pass_stores_the_verdict_of_the_record_with_the_switch_on(records: bool) -> None:
    """The job's next cycle stores the verdict the record decides (switch `records_decide`): a comment without a record
    no longer merges, a record without a comment does; off, as before."""
    switches = (E93_AGENT_DB_AUTHORITY, MERGE_EXECUTOR, MERGE_CRITERIA_HUB, *((RECORDS_DECIDE,) if records else ()))
    commented = (*row(stored(feature_facts(APP, change_class="tests"))), *NO_RECORD)
    unread = stored(feature_facts(APP, change_class="tests", review1="missing", review2="missing"))
    pool = FakePool([(REPO_ID, 42), (REPO_ID, 43)], {42: commented, 43: (*row(unread), *RECORDED)})
    decide.sweep(context(pool, *switches))
    verdicts = [params[5] for params in pool.written()]
    assert (verdicts[0] == "merge", verdicts[1] == "merge") == (not records, records)
    read = {sql for sql, _params in pool.asked if sql in ROWS}
    assert read == {decide._ROW_RECORDED if records else decide._ROW}


@pytest.mark.parametrize(("classes", "records"), SWITCHED)
def test_a_pass_reads_the_one_statement_of_the_switches_through_decide_switched(
    classes: bool, records: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Every pull request of a pass is decided through `decide_switched`, the one reader of the switches, and its row is
    the statement of exactly their state (both off: `decide._ROW`, the one from before both)."""
    called: list[Switches] = []
    switched = decide.decide_switched

    def counted(connection: Any, repo_id: UUID, number: int, now: Any, switches: Switches, *, told: Any) -> str:
        called.append(switches)
        return switched(connection, repo_id, number, now, switches, told=told)

    monkeypatch.setattr(decide, "decide_switched", counted)
    on = (*((FINDING_CLASSES,) if classes else ()), *((RECORDS_DECIDE,) if records else ()))
    facts = stored(feature_facts(APP, change_class="tests"))
    found = (*row(facts, open_blockers=0 if classes else None), *(RECORDED if records else ()))
    pool = FakePool([(REPO_ID, 42)], {42: found})
    assert decide.sweep(context(pool, E93_AGENT_DB_AUTHORITY, MERGE_EXECUTOR, MERGE_CRITERIA_HUB, *on)) == {"merge": 1}
    assert len(called) == 1
    read = [sql for sql, _params in pool.asked if sql in ROWS]
    assert read == [decide.row_statement(classes=classes, records=records)]


@pytest.mark.parametrize("records", [False, True])
def test_decided_returns_the_decision_it_stores_and_none_for_a_pull_request_that_is_not_open(records: bool) -> None:
    """ADR-2363: `decided` is steps 2 and 3 once - it returns the decision it writes by the pull request's key, with the
    merge method and the stage the executor reads, and None where `decide_switched` answers `not_open`; with the switch
    `records_decide` the freeze of the row is its first blocker."""
    on = (MERGE_EXECUTOR, MERGE_CRITERIA_HUB, *((RECORDS_DECIDE,) if records else ()))
    switches = Switches("dev", frozenset(on))
    facts = stored(feature_facts(APP, change_class="none"))
    rows: dict[int, tuple[Any, ...] | None] = {
        42: (*row(facts), *(recorded(True) if records else ())),
        43: row(facts, state="closed"),
    }
    pool = FakePool([], rows)
    with pool.connection() as connection:
        found = decide.decided(connection, REPO_ID, 42, NOW, switches)
        assert decide.decided(connection, REPO_ID, 43, NOW, switches) is None
        assert decide.decided(connection, REPO_ID, 44, NOW, switches) is None
        assert decide.decide_switched(connection, REPO_ID, 43, NOW, switches) == "not_open"
    assert found is not None
    expected = decide.Decision("blocked", HEAD, (decide.FROZEN,)) if records else decide.Decision("person", HEAD, ())
    assert found == expected
    assert (found.method, found.stage) == (None if records else "squash", "feature")
    written = pool.written()
    assert len(written) == 1
    assert written[0][:7] == (REPO_ID, 42, ORG_ID, HEAD, HEAD, found.verdict, list(found.blockers))


def test_a_decision_whose_write_a_newer_computation_won_is_not_stored_and_answers_superseded() -> None:
    """ADR-2363, switch `records_decide` on: `decide._WRITE_GUARDED` carries the freeze revision the decision read and
    stores nothing when the inputs the computation read are no longer current (`rowcount` 0); `decided` then says so
    (`Decision.stored` false) and the verdict is `superseded`, never the stale one. The write itself on PostgreSQL is
    `test_decide_db.py`."""
    switches = Switches("dev", frozenset({MERGE_EXECUTOR, MERGE_CRITERIA_HUB, RECORDS_DECIDE}))
    facts = stored(feature_facts(APP, change_class="tests"))
    rows: dict[int, tuple[Any, ...] | None] = {42: (*row(facts), *recorded(False, 7, 5))}
    lost = FakePool([], rows, written=0)
    with lost.connection() as connection:
        found = decide.decided(connection, REPO_ID, 42, NOW, switches)
        assert decide.decide_switched(connection, REPO_ID, 42, NOW, switches) == decide.SUPERSEDED
    assert found is not None
    assert (found.stored, found.tell) == (False, None), "nothing stored, nothing to tell"
    read = [sql for sql, _params in lost.asked[:4]]
    assert read == [decide._ROW_RECORDED, decide._KEPT_VIEW, decide._EXCUSED, decide._WRITE_GUARDED]
    written = lost.written()[0]
    assert len(written) == 17
    assert found.rules is not None
    outcomes = tree.view({**found.rules, "approvals": facts["approvals"]}, "develop")
    shown = tree.reviewed(outcomes, ("clean", "clean"), format_time(NOW))
    assert (written[15].obj, written[16]) == (shown, rows[42][7])  # type: ignore[index]
    assert written[14] == HEAD  # the head the decision found ready
    assert written[11:13] == (7, 5)  # the freeze's and the repository's revisions the decision read
    assert written[13].obj == found.rules
    won = FakePool([], rows)
    with won.connection() as connection:
        kept = decide.decided(connection, REPO_ID, 42, NOW, switches)
    assert kept is not None
    assert (kept.verdict, kept.stored) == (found.verdict, True)
    # both guards: the inputs joined by their keys (also for the first insert) and the stored decision's own inputs
    assert "JOIN hub.core_pull p ON p.repo_id = v.repo_id AND p.number = v.number" in decide._WRITE_GUARDED
    assert "LEFT JOIN hub.merge_freeze z ON z.org_id = v.org_id" in decide._WRITE_GUARDED
    assert "AND COALESCE(z.revision, 0) = v.freeze_revision ON CONFLICT" in decide._WRITE_GUARDED
    assert "EXCLUDED.source_changed_at >= hub.core_pull_decision.source_changed_at" in decide._WRITE_GUARDED
    assert "EXCLUDED.facts_built_at >= hub.core_pull_decision.facts_built_at" in decide._WRITE_GUARDED
    assert "EXCLUDED.freeze_revision >= hub.core_pull_decision.freeze_revision" in decide._WRITE_GUARDED
    # #2383: the repository's revision, joined by its key and compared with the stored one, and the time of the
    # computation as the last key of the order of the same inputs
    assert "JOIN hub.core_repo r ON r.id = p.repo_id AND r.decision_revision = v.repo_revision" in decide._WRITE_GUARDED
    assert "EXCLUDED.repo_revision >= hub.core_pull_decision.repo_revision" in decide._WRITE_GUARDED
    assert decide._WRITE_GUARDED.endswith(" AND " + decide._STORED_ORDER)
    assert decide._STORED_ORDER.startswith("(COALESCE(EXCLUDED.source_changed_at, '-infinity'),")
    assert decide._STORED_ORDER.endswith("hub.core_pull_decision.assessed_at)")


@pytest.mark.parametrize(
    ("verdict", "blockers", "ready"),
    [
        ("merge", (), True),
        ("person", (), True),
        ("blocked", ("fork", "protected_path"), True),
        ("blocked", ("protected_path", "frozen"), False),
        ("wait", ("not_mergeable",), False),
        ("unknown", ("facts",), False),
        ("unknown", (), False),
        ("blocked", (), False),
    ],
)
def test_a_decision_names_its_head_ready_only_while_nothing_but_the_merge_is_missing(
    verdict: str, blockers: tuple[str, ...], ready: bool
) -> None:
    assert decide.Decision(verdict, HEAD, blockers).ready() == (HEAD if ready else None)
    assert decide.Decision(verdict, None, blockers).ready() is None


@pytest.mark.parametrize("change_class", ["tests", "none"])
def test_the_decision_keeps_the_outcome_of_every_rule_and_never_a_text(change_class: str) -> None:
    """The tree of the merge conditions shows exactly what the decision used (`tree.stored`): every rule of the
    assessment with its outcome, the class as its own entry and the head they judged; a failed assessment keeps none."""
    facts = stored(feature_facts(APP, change_class=change_class, checks="pending"))
    found = decide.decision_of(row(facts), APP.name, "develop", NOW)
    assert found.rules is not None
    assert (found.rules["head"], found.rules["base"], found.rules["stage"]) == (HEAD, "develop", "feature")
    outcomes = {code: (outcome, word) for code, outcome, word in found.rules["rules"]}
    assert set(outcomes) == {*tree.FEATURE_RULES, "not_eligible", "not_admin"} - {"merge_blockers"}
    assert outcomes["checks"] == ("fail", "pending")
    assert outcomes["not_admin"] == ("pass", None)
    assert outcomes["not_eligible"] == (("pass", "tests") if change_class == "tests" else ("fail", "no_class"))
    assert {code for code, (outcome, _word) in outcomes.items() if outcome != "pass"} - {"not_eligible"} == {
        *found.blockers
    }
    unread = decide.decision_of(row(None), APP.name, "develop", NOW)
    assert unread.rules is not None
    assert [rule[:2] for rule in unread.rules["rules"]] == [["facts", "unknown"]]
    failed = decide.decision_of(row({"head_at": "never", checks.ROWS: "success"}), APP.name, "develop", NOW)
    assert (failed.blockers, failed.rules) == ((decide.FAILED,), None)


STANDING = {"level": "task", "set_by": "01a28a0c-0000-7000-8000-000000000003", "set_at": NOW.isoformat(),
            "task_id": "01a28a0c-0000-7000-8000-000000000004", "wg_id": None}  # fmt: skip


@pytest.mark.parametrize("built", [timedelta(minutes=1), timedelta(hours=1)], ids=["fresh facts", "facts too old"])
@pytest.mark.parametrize(
    ("follows", "review2", "release"),
    [("develop", "missing", STANDING), ("develop", "missing", None), (None, "missing", STANDING),
     ("develop", "clean", STANDING)],
    ids=["by a release", "by the setting", "waits", "given"],
)  # fmt: skip
def test_the_decision_keeps_the_release_it_was_taken_with(
    monkeypatch: pytest.MonkeyPatch, follows: str | None, review2: str, release: Any, built: timedelta
) -> None:
    """ADR-1153: where Review 2 follows by an admin's release the stored outcomes name its level, its person and its
    time, without the task, whose ID not every reader may see; nowhere else, and never the release of a later moment."""
    monkeypatch.setattr(selfmerge, "_BOUND", [True])
    facts = {**stored(feature_facts(APP, change_class="tests", review2=review2)), mergerules.KEY: follows}
    pool = FakePool([], {42: aged(facts, built_at=NOW - built, source_at=NOW - built)})
    pool.release = release
    with pool.connection() as connection:
        found = decide.decided(
            connection, REPO_ID, 42, NOW, Switches("dev", frozenset({MERGE_EXECUTOR, MERGE_CRITERIA_HUB}))
        )
    assert found is not None
    lifted = follows is not None and review2 == "missing"
    fresh = built < timedelta(minutes=10)
    assert found.follows is (lifted and fresh)
    kept = {key: format_time(NOW) if key == "set_at" else STANDING[key] for key in ("level", "set_by", "set_at")}
    named = kept if lifted and release is not None else None
    assert found.shown is not None
    assert found.shown.get("release") == named
    view = pool.written()[0][13].obj  # the view of the page keeps it, also while the hub reads the facts again
    assert (view.get("release"), view["refreshing"]) == (named, not fresh)
    assert (found.rules or {}).get("release") == (named if fresh else None)


@pytest.mark.parametrize(("classes", "records"), SWITCHED)
def test_the_release_at_the_end_of_the_row_moves_no_column_of_the_generation(classes: bool, records: bool) -> None:
    """#4721 and ADR-1153: the decision names the generation of the facts it read (`engine.generation_of`, by position)
    in each state of the switches, whether the last column holds a release or none."""
    columns = [column.strip() for column in parts()[0].replace(holds.FACTS, "facts").split(",")]
    assert columns[7:9] == ["f.built_at", "f.source_read_at"]
    built, source = NOW - timedelta(minutes=2), NOW - timedelta(minutes=3)
    found = aged(stored(feature_facts(APP, change_class="tests")), built_at=built, source_at=source)
    pool = FakePool([], {42: (*found, *((0,) if classes else ()), *(RECORDED if records else ()))})
    on = (*((FINDING_CLASSES,) if classes else ()), *((RECORDS_DECIDE,) if records else ()))
    switches = Switches("dev", frozenset({MERGE_EXECUTOR, MERGE_CRITERIA_HUB, *on}))
    for release in (None, STANDING):
        pool.release = release
        with pool.connection() as connection:
            decision = decide.decided(connection, REPO_ID, 42, NOW, switches)
        assert decision is not None
        assert decision.generation == (built, source)


def test_the_decision_keeps_the_condition_that_holds_the_head() -> None:
    """What a page names instead of "merge ready" is stored with the decision it follows (`tree.HOLD`): the first
    blocker as the merge conditions name it, and nothing where nothing holds the head."""
    clean = decide.decision_of(row(stored(feature_facts(APP, change_class="tests"))), APP.name, "develop", NOW)
    assert clean.rules is not None
    assert tree.HOLD not in clean.rules
    facts = stored(feature_facts(APP, change_class="tests", checks="pending"))
    pending = decide.decision_of(row(facts), APP.name, "develop", NOW)
    assert pending.blockers == ("checks",)
    assert pending.rules is not None
    assert pending.rules[tree.HOLD] == {"kind": "all_checks", "found": {"code": "checks_pending", "values": {}}}
    assert pending.shown is not None
    assert tree.HOLD not in pending.shown  # the view of the page holds the outcomes alone
    kept = {"not_started": [], "helpers": [], "time_limit": [], check_details.HELD: [["passed", "aggregate_earlier"]]}
    earlier = decide.decision_of(row({**facts, check_details.KEY: kept}), APP.name, "develop", NOW)
    assert earlier.rules is not None
    assert earlier.rules[tree.HOLD] == {"kind": "all_checks", "found": {"code": "aggregate_earlier", "values": {}}}
    gated = decide.decision_of(row(facts), APP.name, "develop", NOW, (engine.CRITERIA,))
    assert gated.rules is not None
    assert gated.rules[tree.HOLD]["found"]["code"] == "criteria_missing"


def test_a_rule_the_facts_did_not_answer_is_stored_as_unread() -> None:
    """Red before: the decision gave the time of its facts to nobody, so the stored hold said `never_read` of a head
    the hub did read."""
    facts = stored(feature_facts(APP, change_class="tests", wording=None))
    found = decide.decision_of(row(facts), APP.name, "develop", NOW)
    assert found.blockers == ("pr_text",)
    assert found.rules is not None
    assert found.rules[tree.HOLD] == {"kind": "text", "found": {"code": "unread", "values": {}}}


@pytest.mark.parametrize("count", [2, 0])
def test_the_merge_blockers_of_the_head_are_the_hold_with_their_count(count: int) -> None:
    facts = stored(feature_facts(APP, change_class="tests"))
    found = decide.decision_of(row(facts, open_blockers=count), APP.name, "develop", NOW, classes=True)
    assert found.rules is not None
    expected = {"kind": "review1_blockers", "found": {"code": "blockers", "values": {"count": count}}}
    assert found.rules.get(tree.HOLD) == (expected if count else None)


def test_a_condition_that_cannot_be_named_leaves_the_decision_as_it_is(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    facts = stored(feature_facts(APP, change_class="tests", checks="pending"))
    named = decide.decision_of(row(facts), APP.name, "develop", NOW)

    def broken(*args: Any, **kwargs: Any) -> None:
        raise KeyError("kind")

    monkeypatch.setattr(tree, "held", broken)
    with caplog.at_level("WARNING"):
        found = decide.decision_of(row(facts), APP.name, "develop", NOW)
    assert (found.verdict, found.blockers) == (named.verdict, named.blockers)
    assert found.rules is not None
    assert named.rules is not None
    assert found.rules == {key: value for key, value in named.rules.items() if key != tree.HOLD}
    assert "number=42 failed: KeyError" in caplog.text


HOUR = timedelta(hours=1)


def aged(facts: Any, **changes: Any) -> tuple[Any, ...]:
    """`row` with facts built an hour ago; `changes` by the name of a column of it."""
    at = {"built_head": 3, "failure": 6, "built_at": 7, "source_at": 8, "changed_at": 9, "reader": 10}
    found = list(row(facts))
    for name, value in {"built_at": NOW - HOUR, "source_at": NOW - HOUR, **changes}.items():
        found[at[name]] = value
    return tuple(found)


@pytest.mark.parametrize(
    "found",
    [
        aged(stored(feature_facts(APP, change_class="tests", draft=True))),
        aged(
            stored(feature_facts(APP, change_class="tests", draft=True)),
            built_at=NOW - timedelta(minutes=1),
            source_at=NOW - timedelta(minutes=1),
            changed_at=NOW,
        ),
        aged(
            stored(feature_facts(APP, change_class="tests", draft=True)),
            built_at=NOW - timedelta(minutes=1),
            source_at=NOW - timedelta(minutes=1),
            reader="throttled",
        ),
    ],
    ids=["too old", "changed since", "a throttled reader"],
)
def test_facts_too_old_to_decide_on_are_shown_and_decide_nothing(found: tuple[Any, ...]) -> None:
    """Red before: the decision without fresh facts kept the one rule `facts`, so the page showed every condition as
    unknown although the hub still kept facts of exactly this head."""
    decision = decide.decision_of(found, APP.name, "develop", NOW)
    assert decision == decide.Decision("unknown", None, ("facts",))
    assert (decision.unread(), decision.ready(), decision.method) == (True, None, None)
    assert decision.rules is not None
    assert [rule[0] for rule in decision.rules["rules"]] == ["facts"]
    assert decision.shown is not None
    assert (decision.shown["head"], decision.shown["stage"]) == (HEAD, "feature")
    outcomes = {code: outcome for code, outcome, _word in decision.shown["rules"]}
    assert (outcomes["draft"], outcomes["pr_text"], outcomes["checks"]) == ("fail", "pass", "pass")
    pool = FakePool([], {42: found})
    with pool.connection() as connection:
        switches = Switches("dev", frozenset({MERGE_EXECUTOR, MERGE_CRITERIA_HUB}))
        assert decide.decide_switched(connection, REPO_ID, 42, NOW, switches) == "unknown"
    written = pool.written()[0]
    assert (written[4], written[5], written[6]) == (None, "unknown", ["facts"])
    shown = tree.refreshed(tree.view(decision.shown, "develop"))
    assert (written[13].obj, written[14]) == (shown, found[7])


def test_the_view_of_the_page_is_made_with_the_decision_and_says_itself_what_is_read_again() -> None:
    """KONZEPT E-101: the job stores the view in the form the page shows, so no request compares an age or picks between
    two judgements. Facts that decide bring it as they are; the same facts grown too old bring it as read again, with
    nothing of it held as met and with the view from before for a pull request that ends."""
    fresh, facts = FakePool([], {}), stored(feature_facts(APP, change_class="tests", draft=True))
    switches = Switches("dev", frozenset({MERGE_EXECUTOR, MERGE_CRITERIA_HUB}))
    fresh.rows = {42: row(facts)}
    late = FakePool([], {42: aged(facts)})
    for pool in (fresh, late):
        with pool.connection() as connection:
            decide.decided(connection, REPO_ID, 42, NOW, switches)
    for pool in (fresh, late):  # the base of the facts and what is stored so far are read for every decision
        read = [sql for sql, _params in pool.asked]
        assert read == [decide._ROW, decide._KEPT_VIEW, decide._EXCUSED, decide._WRITE]
        assert pool.asked[1][1] == {"repo": REPO_ID, "number": 42, "built": pool.rows[42][7]}  # type: ignore[index]
    now, before = fresh.written()[0][13].obj, late.written()[0][13].obj
    assert (now["refreshing"], now["head"], now["base"], now["stage"]) == (False, HEAD, "develop", "feature")
    assert (before["refreshing"], before[tree.BEFORE]) == (True, now)
    assert {outcome for _code, outcome, _word in before["rules"]}.isdisjoint({"pass", "not_applicable"})
    outcomes = {code: outcome for code, outcome, _word in before["rules"]}
    assert (outcomes["draft"], outcomes["pr_text"]) == ("fail", tree.HELD)
    assert late.written()[0][14] == NOW - HOUR


VIEW = tree.view(
    {"head": HEAD, "stage": "feature", "authorization": None, "rules": [["pr_text", "pass", None]]}, "develop"
)


def test_the_view_keeps_the_checks_the_passed_rule_excused_and_the_approvals_of_its_facts() -> None:
    """KONZEPT E-101: the request compares no time of a check. Facts that decide bring the checks they read; the same
    facts grown too old keep the ones the view before names, also when their rows can no longer be told from newer
    ones; a rule that failed excuses none, so nothing is read for it."""
    switches = Switches("dev", frozenset({MERGE_EXECUTOR, MERGE_CRITERIA_HUB}))
    facts = stored(feature_facts(APP, change_class="tests"))

    def decided(found: tuple[Any, ...], kept: Any = None, *checks: tuple[Any, ...]) -> tuple[Any, list[Any]]:
        pool = FakePool([], {42: found})
        pool.kept, pool.checks = ("develop", kept, None if kept is None else NOW - HOUR), list(checks)
        with pool.connection() as connection:
            decide.decided(connection, REPO_ID, 42, NOW, switches)
        return pool.written()[0][13].obj, [params for sql, params in pool.asked if sql == decide._EXCUSED]

    red = ("check_run", "cancel", "CI", "completed", "failure", 7, NOW)
    now, [read] = decided(row(facts), None, red)
    assert now["excused"] == [["check_run", 7, "completed", "failure", "not_applicable", "check_ignored"]]
    assert now["approvals"] == facts["approvals"]
    assert (read["head"], read["built"], read["fresh"]) == (HEAD, row(facts)[7], True)
    before, [read] = decided(aged(facts), now)
    assert before["excused"] == [["check_run", 7, "completed", "failure", tree.UNASKED, "check_ignored"]]
    assert (read["fresh"], read["built"]) == (False, NOW - HOUR)
    assert decided(aged(facts), before)[0] == before, "the next cycle finds the same"
    newer, _read = decided(aged(facts, built_at=NOW - 2 * HOUR), now)
    assert newer["excused"] == [], "a view of other facts says nothing of these"
    failed, read_none = decided(row(stored(feature_facts(APP, checks="failure", red_checks=True))), None, red)
    assert (failed["excused"], read_none) == ([], [])


def _broken(*_args: Any, **_named: Any) -> Any:
    raise ValueError("not for the log")


@pytest.mark.parametrize(
    ("module", "name", "found", "view"),
    [
        (tree, "shown", row(stored(feature_facts(APP, change_class="tests"))), True),
        (tree, "excuses", row(stored(feature_facts(APP, change_class="tests"))), True),
        (tree, "view", row(stored(feature_facts(APP, change_class="tests"))), True),
        (tree, "view", aged(stored(feature_facts(APP))), True),
        (tree, "refreshed", aged(stored(feature_facts(APP))), False),
        (decide, "branch_rules", row(None), True),
        (decide, "view_of", row(None), True),
    ],
    ids=["the outcomes", "the excused checks", "the view", "the view of aged facts", "the mark", "the branches",
         "the choice of the view"],
)  # fmt: skip
def test_an_error_while_the_view_is_built_neither_loses_nor_changes_the_decision(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    *,
    module: Any,
    name: str,
    found: tuple[Any, ...],
    view: bool,
) -> None:
    """Red before: the exception ended the pass of this pull request and its decision was not stored. The view of before
    stays, marked as being read again with the time of its facts; when that fails too, one that says nothing is stored,
    without a time."""
    switches = Switches("dev", frozenset({MERGE_EXECUTOR, MERGE_CRITERIA_HUB}))
    nothing = (tree.view(tree.of_branches((), HEAD), "develop"), None)

    def decided() -> tuple[Any, Any]:
        pool = FakePool([], {42: found})
        pool.kept = ("develop", VIEW, NOW - HOUR)
        with pool.connection() as connection:
            decision = decide.decided(connection, REPO_ID, 42, NOW, switches)
        return decision, pool.written()[0]

    expected = (tree.refreshed(VIEW), NOW - HOUR)
    whole, before = decided()
    monkeypatch.setattr(module, name, _broken)
    decision, written = decided()
    assert decision == whole
    assert decision.rules == whole.rules
    assert written[:11] == before[:11]
    assert (written[11].obj, written[12]) == (before[11].obj, before[12])
    assert (written[13].obj, written[14]) == (expected if view else nothing)
    assert "ValueError" in caplog.text
    assert "not for the log" not in caplog.text


@pytest.mark.parametrize(
    ("kept", "expected"),
    [
        (("develop", VIEW, NOW - HOUR), (tree.refreshed(VIEW), NOW - HOUR)),
        (("develop", tree.refreshed(VIEW), NOW - HOUR), (tree.refreshed(VIEW), NOW - HOUR)),
        ((None, VIEW, NOW - HOUR), (tree.refreshed(VIEW), NOW - HOUR)),
        (("develop", {**VIEW, "head": OTHER}, NOW - HOUR), (None, None)),
        (("develop", {**VIEW, "base": "staging"}, NOW - HOUR), (None, None)),
        (("develop", {key: VIEW[key] for key in ("head", "stage", "rules")}, NOW - HOUR), (None, None)),
        (("develop", VIEW, None), (None, None)),
        ((None, None, None), (None, None)),
    ],
    ids=["the view before", "already read again", "no facts any more", "another head", "another base",
         "a row of the hub before", "of the branches alone", "nothing"],
)  # fmt: skip
def test_without_readable_facts_the_view_before_of_the_same_head_and_base_stays_with_its_time(
    kept: tuple[Any, ...], expected: tuple[Any, ...]
) -> None:
    decision = decide.decision_of(row(None), APP.name, "develop", NOW)
    assert decide.view_of(decision, HEAD, "develop", None, kept) == expected


def test_the_view_of_an_ended_pull_request_is_marked_and_one_that_cannot_be_is_dropped(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    sent = frames_of(monkeypatch)

    def marked() -> list[Any]:
        pool = FakePool([], {}, ended=1)
        pool.ended_view = VIEW
        assert decide.sweep(context(pool, E93_AGENT_DB_AUTHORITY)) == {"ended": 1}
        return [params for sql, params in pool.asked if sql == decide._MARK]

    [(view, repo_id, number)] = marked()
    assert (view.obj, repo_id, number) == (tree.refreshed(VIEW), REPO_ID, 0)
    monkeypatch.setattr(tree, "refreshed", _broken)
    assert marked() == [(None, REPO_ID, 0)]
    assert sent == [{ORG_ID}] * 2
    assert "ValueError" in caplog.text


def test_facts_built_for_another_base_are_not_shown() -> None:
    """Their rules on the base would be about the wrong branch: after a move to another base the view starts anew."""
    decision = decide.decision_of(aged(stored(feature_facts(APP))), APP.name, "develop", NOW)
    assert decision.shown is not None
    assert decide.view_of(decision, HEAD, "develop", NOW - HOUR, ("staging", None, None)) == (None, None)


@pytest.mark.parametrize("known", [False, True])
def test_fresh_facts_built_for_another_base_decide_as_before_and_are_not_shown(known: bool) -> None:
    """Red before: a pull request moved to another base at the same head got a view that called the outcomes on the
    facts of the old base those of the new one. The decision itself is the same; the view shows the one before of the
    head and the new base, else nothing but the branches, which is empty here and names no time."""
    decision = decide.decision_of(row(stored(feature_facts(APP, change_class="tests"))), APP.name, "develop", NOW)
    assert decision == decide.Decision("merge", HEAD, ())
    kept = ("staging", VIEW if known else {**VIEW, "base": "staging"}, NOW - HOUR)
    view, built = decide.view_of(decision, HEAD, "develop", NOW, kept)
    assert view is not None
    if known:
        assert (view, built) == (tree.refreshed(VIEW), NOW - HOUR)
    else:
        assert (view["head"], view["base"], view["rules"], view["stage"], built) == (HEAD, "develop", [], None, None)


def test_a_decision_tells_its_organization_only_when_the_pages_show_something_else() -> None:
    """KONZEPT E-105: the write is compared with what is stored: the same decision again says nothing, also with a later
    time of the decision; another verdict, blocker, outcome, time of the facts or head does."""
    switches = Switches("dev", frozenset({MERGE_EXECUTOR, MERGE_CRITERIA_HUB}))
    facts = stored(feature_facts(APP, change_class="tests"))
    pool = FakePool([], {42: row(facts)})

    def told(found: tuple[Any, ...] | None = None, kept: tuple[Any, ...] | None = None) -> tuple[Any, ...]:
        """The organization to tell and whether it is a find of the cycle, with the row stored as `_KEPT_VIEW` reads
        it."""
        pool.rows[42] = row(facts) if found is None else found
        pool.kept = pool.kept if kept is None else kept
        with pool.connection() as connection:
            decision = decide.decided(connection, REPO_ID, 42, NOW, switches)
        assert decision is not None
        params = pool.written()[-1]
        pool.kept = ("develop", params[13].obj, params[14], params[5], params[3], params[6], params[7], params[10],
                     params[11].obj)  # fmt: skip
        return decision.tell, decision.found

    assert told() == (ORG_ID, False), "the first decision"
    same = pool.kept
    assert told() == (None, False)
    for place, other in ((2, NOW - HOUR), (3, "wait"), (5, ["checks"]), (7, NOW), (8, None)):
        assert told(None, (*same[:place], other, *same[place + 1 :])) == (ORG_ID, True), place
    for place, other in ((4, OTHER), (6, "older rules")):
        assert told(None, (*same[:place], other, *same[place + 1 :])) == (ORG_ID, False), place
    assert told(aged(facts), same) == (ORG_ID, True), "facts too old: read again"
    assert told(aged(facts)) == (None, False)


@pytest.mark.parametrize(("head", "outcome"), [("staging", "pass"), ("feature/x", "fail")])
def test_a_new_head_without_facts_shows_what_its_branches_alone_answer(head: str, outcome: str) -> None:
    """Red before: whether a head branch may be released into its base was unknown until the facts of the head came,
    although the approval policy of the hub says it. The bases of the other pull requests stand in the trusted
    configuration of the repository, which comes with the facts, so nothing is said of them."""
    found = (*row(None)[:1], head, *row(None)[2:])
    decision = decide.decision_of(found, APP.name, "main", NOW)
    assert (decision.verdict, decision.blockers, decision.shown) == ("unknown", ("facts",), None)
    shown, built_at = decide.view_of(decision, HEAD, "main", None, (None, None, None))
    assert shown is not None
    assert (shown["head"], shown["base"], shown["stage"], shown["refreshing"]) == (HEAD, "main", None, False)
    assert {code: result for code, result, _word in shown["rules"]}["release_head"] == outcome
    assert built_at is None
    assert decide.decision_of(found, APP.name, "develop", NOW).branches is None


@pytest.mark.parametrize(
    "found",
    [
        row(None),
        aged(stored(feature_facts(APP)), built_head=OTHER),
        aged(stored(feature_facts(APP)), failure="moved"),
        aged({"head_at": "never"}),
    ],
    ids=["no facts", "another head", "a failed build", "facts it cannot read"],
)
def test_without_readable_facts_of_the_head_a_decision_brings_nothing_to_show(found: tuple[Any, ...]) -> None:
    """The time of a failed build stands in the row in place of that of its facts, so the view the decision before
    stored for the same head stays (`decide.view_of`)."""
    decision = decide.decision_of(found, APP.name, "develop", NOW)
    assert (decision.verdict, decision.blockers, decision.shown) == ("unknown", ("facts",), None)


def test_with_records_off_the_write_has_no_guard_and_the_decision_is_always_stored() -> None:
    """ADR-2363, switch `records_decide` off: `decided` reads no freeze, writes with the statement without guards
    (`decide._WRITE`, without a freeze revision) and returns the decision as stored whatever the
    `rowcount`, so `decide_switched` answers the verdict as before and never `superseded`."""
    switches = Switches("dev", frozenset({MERGE_EXECUTOR, MERGE_CRITERIA_HUB}))
    rows: dict[int, tuple[Any, ...] | None] = {42: row(stored(feature_facts(APP, change_class="tests")))}
    pool = FakePool([], rows, written=0)
    with pool.connection() as connection:
        found = decide.decided(connection, REPO_ID, 42, NOW, switches)
        assert decide.decide_switched(connection, REPO_ID, 42, NOW, switches) == "merge"
    assert found is not None
    assert (found.verdict, found.stored) == ("merge", True)
    read = [decide._ROW, decide._KEPT_VIEW, decide._EXCUSED, decide._WRITE]
    assert [sql for sql, _params in pool.asked] == read * 2
    assert decide._WRITE.endswith("rules = EXCLUDED.rules, " + decide.READY_KEPT + ", " + decide.SHOWN_KEPT)
    assert f" VALUES ({', '.join(['%s'] * 15)}) ON CONFLICT" in decide._WRITE
    assert "WHERE" not in decide._WRITE
    assert "freeze_revision" not in decide._WRITE
    assert "repo_revision" not in decide._WRITE  # a write with the switch off leaves both revisions as they are


@pytest.mark.parametrize("change", [True, False])
def test_a_change_of_the_freeze_runs_only_its_statements_from_before(
    monkeypatch: pytest.MonkeyPatch, change: bool
) -> None:
    """ADR-2363 point 5: in every state of the switches the freeze route runs the statements it ran before, its read,
    its lock of the row and its write, then the audit row, and no other; the database moves the freeze's revision
    (the trigger `merge_freeze_revision`), so the route never waits for a decision. The same state again reads
    only."""
    asked: list[str] = []
    audited: list[str] = []

    def nothing(*args: Any, **kwargs: Any) -> None:
        return None

    def audit(connection: Any, row: Any) -> None:
        audited.append(asked[-1])

    class Connection:
        def execute(self, sql: str, params: Any) -> Any:
            asked.append(sql)
            found = (sql.startswith("UPDATE"), ORG_ID, NOW)

            def fetchone() -> tuple[Any, ...]:
                return found

            return SimpleNamespace(fetchone=fetchone)

    monkeypatch.setattr("agent_hub.merging.freeze.managers.require", nothing)
    monkeypatch.setattr(freeze, "unchanged", nothing)
    monkeypatch.setattr(freeze, "append_audit", audit)
    connection: Any = Connection()
    answer = freeze.put(connection, ORG_ID, ORG_ID, frozen_=change, now=NOW)
    assert answer["frozen"] is change
    if change:
        assert asked[:2] == [freeze._ONE, f"{freeze._ONE} FOR UPDATE"]
        assert asked[2] == (
            "UPDATE hub.merge_freeze SET frozen = %s, set_by = %s, set_at = %s WHERE org_id = %s"
            " RETURNING frozen, set_by, set_at"
        )
        assert len(asked) == 3
        assert audited == [asked[2]]  # the audit row right after the write
    else:
        assert asked == [freeze._ONE]  # the same state again: a read only
    assert "revision" not in " ".join(asked)


def test_a_full_batch_moves_the_position_on(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(decide, "BATCH", 2)
    pool = FakePool([(REPO_ID, 42), (REPO_ID, 43)], {})
    decide.sweep(context(pool, E93_AGENT_DB_AUTHORITY))
    assert decide._after[0] == (REPO_ID, 43)
    decide.sweep(context(pool, E93_AGENT_DB_AUTHORITY))
    assert pool.asked[-4] == (decide._OPEN, (REPO_ID, 43, 2))


def test_one_failing_pull_request_never_stops_the_pass(monkeypatch: pytest.MonkeyPatch) -> None:
    def broken(connection: Any, repo_id: UUID, number: int, now: Any, switches: Switches) -> decide.Decision | None:
        raise RuntimeError("lost connection")

    monkeypatch.setattr(decide, "decided", broken)
    pool = FakePool([(REPO_ID, 42), (REPO_ID, 43)], {})
    assert decide.sweep(context(pool, E93_AGENT_DB_AUTHORITY)) == {"failed": 2}
    assert pool.asked[-1][0] == decide._END


def test_every_statement_is_by_a_key_or_bounded() -> None:
    assert decide._OPEN.endswith("LIMIT %s")
    assert "p.state = 'open'" in decide._OPEN
    assert "LIMIT %s)" in decide._END
    assert "d.verdict <> 'ended'" in decide._END
    assert decide._MARK.endswith("WHERE repo_id = %s AND number = %s")
    assert " WHERE p.repo_id = %s AND p.number = %s AND p.state <> 'open'" in decide._ENDED_REVIEWS
    assert all(statement.endswith("WHERE p.repo_id = %s AND p.number = %s") for statement in ROWS)
    assert "ON CONFLICT (repo_id, number)" in decide._WRITE
    assert "ON CONFLICT (repo_id, number)" in decide._WRITE_GUARDED
    assert decide._AGED.endswith("LIMIT %(most)s")
    assert decide._READABLE.endswith("LIMIT %(most)s")
    assert "d.verdict <> 'ended'" in decide._READABLE
    assert "d.verdict <> 'ended'" in decide._AGED
    assert "d.verdict <> 'ended'" in decide._NEXT_BUILT
    assert "WHERE d.repo_id = v.repo_id AND d.number = v.number AND" in decide._MARK_AGED
    # by a key without a `LIMIT`: one row, and all checks of two commits, which a cut would show wrongly
    assert "f.repo_id = k.repo_id AND f.number = k.number" in decide._KEPT_VIEW
    assert "d.repo_id = k.repo_id AND d.number = k.number" in decide._KEPT_VIEW
    assert " WHERE c.repo_id = %(repo)s AND c.head_sha = ANY(ARRAY[" in decide._EXCUSED
    assert "LIMIT" not in decide._KEPT_VIEW + decide._EXCUSED
    of_views = (decide._KEPT_VIEW, decide._EXCUSED, decide._AGED, decide._READABLE, decide._MARK_AGED)
    written = (decide._WRITE, decide._WRITE_GUARDED, decide._END, decide._MARK)
    statements = (decide._OPEN, *ROWS, *written, *of_views, decide._NEXT_BUILT)
    assert "DELETE" not in " ".join(statements).upper()
    assert {*contract.VERDICTS, "ended"} == decide.VERDICTS
