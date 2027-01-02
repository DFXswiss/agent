"""U-HUB-evaluation on PostgreSQL (KONZEPT E-101, ADR-1869 section 7): the job `evaluation.hold` stores what holds the
merge of each open pull request, and the trigger `core_pull_merge_state` ends it with the row it judged, so a page only
reads it. The conditions themselves stand in `tests/platform/hub/pulls/routes/test_merge_hold.py`, as the pages say
them, and the way from an event to the page in `test_hold_events.py`.

Red on the old state: neither the job nor the columns existed; every page worked the hold out in its request."""

from __future__ import annotations

import logging
from collections.abc import Iterator, Sequence
from datetime import datetime, timedelta
from types import SimpleNamespace
from typing import Any
from uuid import UUID

import psycopg
import pytest
from psycopg_pool import ConnectionPool

from agent_hub.coordinator import nextstore
from agent_hub.evaluation import decide, hold
from agent_hub.features import E93_AGENT_DB_AUTHORITY, MERGE_CRITERIA_HUB, MERGE_EXECUTOR, Switches
from agent_hub.http import maximum, timing
from agent_hub.merging import policy
from agent_hub.openpulls import noted
from agent_hub.pulls import frames, review_source, told
from tests.platform.hub.conftest import FIXED_NOW, FixedClock, HubDatabase
from tests.platform.hub.pulls.decisions import EARLIER, JUDGE, NO_EXECUTOR, UNJUDGED, UNREAD, judge
from tests.platform.hub.pulls.routes.support import SHA_A, SHA_B, Seed
from tests.platform.hub.quiet import quiet

Connection = psycopg.Connection[Any]
ORG, OTHER = "01930000-0000-7000-8000-000000000002", "01930000-0000-7000-8000-000000000003"
READY: dict[str, Any] = {"merge_ready": True, "class": "merge_ready"}


@pytest.fixture(autouse=True)
def fresh_memory(monkeypatch: pytest.MonkeyPatch) -> None:
    """Nothing of another test's passes, nor pull requests it named to the job of the stored list."""
    monkeypatch.setattr(hold, "WATCH", hold._Watch())
    monkeypatch.setattr(nextstore, "CHANGED", nextstore.Changed())


@pytest.fixture
def executor() -> Iterator[None]:
    """A hub that hands its merges to the executor, for both organizations."""
    policy.set_hand_over(True, writable=lambda: frozenset((ORG, OTHER)))
    yield
    policy.set_hand_over(False)


@pytest.fixture
def seed(hub_pool: ConnectionPool[Connection]) -> Seed:
    return Seed(hub_pool, ORG, FIXED_NOW)


@pytest.fixture
def woken(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, float]]:
    """The passes the job orders of itself, and after how many seconds; a test that appends to it is an event."""
    found: list[tuple[str, float]] = []

    def wake(name: str, after: float = 0.0) -> None:
        if name == hold.JOB:
            found.append((name, after))

    monkeypatch.setattr(hold, "wake", wake)
    monkeypatch.setattr(hold, "wakes", lambda _name: len(found))
    return found


@pytest.fixture
def framed(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """The organizations whose browsers the job tells."""
    found: list[str] = []
    monkeypatch.setattr(frames, "send", lambda orgs: found.extend(sorted(str(org) for org in orgs)))
    return found


def context(pool: Any, clock: Any) -> Any:
    switches = Switches("dev", frozenset((E93_AGENT_DB_AUTHORITY, MERGE_EXECUTOR, MERGE_CRITERIA_HUB)))
    return SimpleNamespace(config=SimpleNamespace(features=switches), pool=pool, clock=clock)


def judged(seed: Seed, number: int = 1, **values: Any) -> str:
    """A ready pull request with its decision, which no pass of the job has read yet; the repository."""
    repo = seed.repo(f"invented/repo-{number}")
    seed.pull(repo, number, **READY)
    decision(seed, repo, number, **values)
    return repo


def decision(seed: Seed, repo: str, number: int, **values: Any) -> None:
    with seed.pool.connection() as connection:
        connection.execute(JUDGE, judge(seed.now, repo=repo, number=number, **values))


def shown(pool: Any) -> dict[int, tuple[Any, ...]]:
    with pool.connection() as connection:
        rows = connection.execute(
            "SELECT number, decision_hold, merge_hold, shown_merge_ready, shown_class FROM hub.core_pull"
        ).fetchall()
    return {row[0]: tuple(row[1:]) for row in rows}


def identity(pool: Any, number: int) -> UUID:
    with pool.connection() as connection:
        row = connection.execute("SELECT id FROM hub.core_pull WHERE number = %s", (number,)).fetchone()
    return UUID(str(row[0]))


NOTHING_HOLDS = (None, None, True, "merge_ready")


def held(entry: dict[str, Any]) -> tuple[Any, ...]:
    return (entry, entry, False, "waiting")


@pytest.mark.usefixtures("executor")
def test_a_pass_stores_every_change_once_and_tells_the_browsers_of_these_organizations(
    seed: Seed,
    clock: FixedClock,
    woken: list[tuple[str, float]],
    framed: list[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The status of the resting tasks and the stored list of every open pull request follow each change as well (rule
    E-105): it is noted once, and a pass that changed nothing notes nothing."""
    told_of: list[int] = []
    monkeypatch.setattr(noted, "note_pulls", lambda keys: told_of.extend(sorted(number for _repo, number in keys)))
    judged(seed, 1)
    judged(seed, 2, verdict="wait", blockers=["checks"], hold=EARLIER)
    other = Seed(seed.pool, OTHER, seed.now)
    judged(other, 3)
    draft = seed.repo("invented/draft")
    seed.pull(draft, 4)  # its own row waits: the hold is kept, and no page names it
    hub = context(seed.pool, clock)
    assert shown(seed.pool)[1] == held(UNJUDGED)  # what the insert says itself
    assert hold.run_job(hub) == 3
    assert (framed, told_of) == ([ORG, OTHER], [1, 2, 3])
    listed = {identity(seed.pool, number): UUID(ORG if number != 3 else OTHER) for number in (1, 2, 3)}
    assert nextstore.CHANGED.take() == listed
    assert shown(seed.pool) == {
        1: NOTHING_HOLDS,
        2: held(EARLIER),
        3: NOTHING_HOLDS,
        4: (UNJUDGED, None, False, "waiting"),
    }
    framed.clear()
    told_of.clear()
    assert hold.run_job(hub) == 0  # nothing changed: no write, no frame, no note
    assert (framed, told_of, nextstore.CHANGED.take()) == ([], [], {})
    assert woken == []  # the facts are good for ten more minutes


@pytest.mark.usefixtures("executor", "framed")
def test_the_clock_alone_ends_a_decision_and_the_pass_for_it_is_ordered_for_then(
    seed: Seed, clock: FixedClock, woken: list[tuple[str, float]], caplog: pytest.LogCaptureFixture
) -> None:
    """Every verdict: an old decision names no blocker of before either. The pass the job ordered itself for the time is
    no event that was lost."""
    built = seed.now - timedelta(seconds=597)
    judged(seed, 1, built_at=built)
    judged(seed, 2, verdict="wait", blockers=["checks"], hold=EARLIER, built_at=built)
    hub = context(seed.pool, clock)
    hold.run_job(hub)
    assert (shown(seed.pool)[1], shown(seed.pool)[2]) == (NOTHING_HOLDS, held(EARLIER))
    [(name, after)] = woken
    assert name == hold.JOB
    assert after == pytest.approx(3 + hold.AFTER_SECONDS)
    clock.advance(after)
    assert hold.run_job(hub) == 2
    assert (shown(seed.pool)[1], shown(seed.pool)[2]) == (held(UNREAD), held(UNREAD))
    assert hold.run_job(hub) == 0
    assert "defect of the event path" not in caplog.text


@pytest.mark.usefixtures("executor")
def test_the_end_of_the_facts_is_ordered_before_the_writes_and_by_the_present_time(
    seed: Seed, clock: FixedClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Red before: the delay was worked out from the beginning of the pass and ordered after all its commits, so the
    pass came late by as long as they took."""
    judged(seed, 1, built_at=seed.now - timedelta(seconds=597))
    steps: list[tuple[str, float]] = []
    read = hold.page

    def slow(*args: Any) -> Any:
        found = read(*args)
        clock.advance(1)
        return found

    monkeypatch.setattr(hold, "page", slow)
    monkeypatch.setattr(hold, "wake", lambda name, after=0.0: steps.append((name, round(after, 3))))
    monkeypatch.setattr(frames, "send", lambda _orgs: steps.append(("frame", 0.0)))
    assert hold.run_job(context(seed.pool, clock)) == 1
    # the counts of the repositories follow the change as well (`agent_hub.pulls.counts`)
    assert steps == [(hold.JOB, 2 + hold.AFTER_SECONDS), ("frame", 0.0), (frames.COUNTS, 0.0)]


@pytest.mark.usefixtures("executor", "framed")
def test_facts_that_end_while_a_page_is_read_begin_the_next_pass_at_once(
    seed: Seed,
    clock: FixedClock,
    *,
    woken: list[tuple[str, float]],
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """The facts end 10 ms into a read of 30 ms, which took them for valid by the time it began. Red before: an end in
    the past ordered nothing, so the page said ready until the interval of the job."""
    age = review_source.FACTS_MAX_AGE_S
    judged(seed, 1, built_at=seed.now - timedelta(seconds=age) + timedelta(milliseconds=10))
    read = hold.page

    def slow(*args: Any) -> Any:
        found = read(*args)
        clock.advance(0.03)
        return found

    monkeypatch.setattr(hold, "page", slow)
    hub = context(seed.pool, clock)
    assert hold.run_job(hub) == 1
    assert shown(seed.pool)[1] == NOTHING_HOLDS
    [(name, after)] = woken
    assert name == hold.JOB
    assert 0 <= after <= hold.AFTER_SECONDS
    clock.advance(after)
    assert hold.run_job(hub) == 1
    assert shown(seed.pool)[1] == held(UNREAD)
    assert hold.run_job(hub) == 0
    assert len(woken) == 1  # the end is over: nothing more is ordered for it
    assert "defect of the event path" not in caplog.text


def test_a_hub_that_cannot_merge_says_so_and_only_for_its_organizations(
    seed: Seed, clock: FixedClock, woken: list[tuple[str, float]], framed: list[str]
) -> None:
    judged(seed, 1)
    judged(Seed(seed.pool, OTHER, seed.now), 2)
    judged(seed, 3, verdict="wait", blockers=["checks"], hold=EARLIER)
    hub = context(seed.pool, clock)
    hold.run_job(hub)
    assert [shown(seed.pool)[n] for n in (1, 2, 3)] == [held(NO_EXECUTOR), held(NO_EXECUTOR), held(EARLIER)]
    policy.set_hand_over(True, writable=lambda: frozenset((ORG,)))
    try:
        assert hold.run_job(hub) == 1
        assert [shown(seed.pool)[n] for n in (1, 2)] == [NOTHING_HOLDS, held(NO_EXECUTOR)]
    finally:
        policy.set_hand_over(False)


@pytest.mark.usefixtures("executor", "woken", "framed")
def test_a_changed_row_ends_the_hold_in_its_own_statement_and_moves_no_time(seed: Seed, clock: FixedClock) -> None:
    """No reader ever sees a decision of an older state than the row's, and the job's write is no change of it."""
    judged(seed, 1)
    hold.run_job(context(seed.pool, clock))

    def row() -> Any:
        with seed.pool.connection() as connection:
            return connection.execute("SELECT changed_at FROM hub.core_pull WHERE number = 1").fetchone()[0]

    assert (shown(seed.pool)[1], row()) == (NOTHING_HOLDS, seed.now)
    later = {"at": seed.now + timedelta(seconds=1), "head": SHA_B}
    seed.run("UPDATE hub.core_pull SET title = 'Another', read_at = %(at)s", later)
    assert shown(seed.pool)[1] == held(UNREAD)
    seed.run("UPDATE hub.core_pull SET head_sha = %(head)s", later)
    assert shown(seed.pool)[1] == held(UNJUDGED)
    seed.run("UPDATE hub.core_pull SET merge_ready = false, class = 'red'", {})
    assert shown(seed.pool)[1] == (UNJUDGED, None, False, "red")


def test_nothing_holds_a_pull_request_that_is_not_open(seed: Seed) -> None:
    """02-data-model.md: `decision_hold` is what holds an open one. Red before: a read that stored it closed or merged
    the first time wrote `new_commit`, its end wrote `facts_waiting`, and the job, which reads open ones, left it."""
    repo = seed.repo("invented/ended")
    closed = {"state": "closed", "closed_at": seed.now}
    for number, values in enumerate(({**closed, "state": "merged", "merged_at": seed.now}, closed, {}), 1):
        seed.pull(repo, number, **values)
    assert [shown(seed.pool)[number][0] for number in (1, 2, 3)] == [None, None, UNJUDGED]
    at = {"at": seed.now + timedelta(seconds=1)}
    seed.run("UPDATE hub.core_pull SET state = 'closed', closed_at = %(at)s, read_at = %(at)s WHERE number = 3", at)
    assert shown(seed.pool)[3][0] is None
    later = {"at": seed.now + timedelta(seconds=2)}
    seed.run("UPDATE hub.core_pull SET state = 'open', closed_at = NULL, read_at = %(at)s WHERE number = 3", later)
    assert shown(seed.pool)[3][0] == UNREAD


@pytest.mark.usefixtures("executor", "woken", "framed")
def test_a_repository_the_hub_does_not_merge_in_is_held_by_nothing(seed: Seed, clock: FixedClock) -> None:
    repo = seed.repo("invented/covered", coordinated=False)
    seed.pull(repo, 1, **READY)
    assert shown(seed.pool)[1] == NOTHING_HOLDS
    assert hold.run_job(context(seed.pool, clock)) == 0


@pytest.mark.usefixtures("executor", "woken", "framed")
def test_a_row_that_changed_since_is_not_written(seed: Seed, clock: FixedClock) -> None:
    judged(seed, 1)
    params = hold.asked(hold.of_hub(context(seed.pool, clock)), clock())
    with seed.pool.connection() as connection, connection.transaction():
        items, _last, _times = hold.page(connection, params, decide.FIRST)
    assert len(items) == 1
    seed.run("UPDATE hub.core_pull SET title = 'Another', read_at = %(at)s", {"at": seed.now + timedelta(seconds=1)})
    with seed.pool.connection() as connection, connection.transaction():
        assert hold.write(connection, items) == []
    assert shown(seed.pool)[1] == held(UNREAD)


@pytest.mark.usefixtures("executor")
def test_a_row_another_writer_holds_is_stored_right_after_it(
    seed: Seed,
    clock: FixedClock,
    *,
    writer: Connection,
    woken: list[tuple[str, float]],
    framed: list[str],
    caplog: pytest.LogCaptureFixture,
) -> None:
    """The pass waits for nobody, stores the others and orders the next one itself. Red before: the row missed the
    change until the interval of the job, and no line said so."""
    judged(seed, 1)
    judged(seed, 2)
    hub = context(seed.pool, clock)
    with writer.transaction():
        writer.execute("UPDATE hub.core_pull SET labels = ARRAY['held'] WHERE number = 1")
        assert hold.run_job(hub) == 1
        assert shown(seed.pool)[2] == NOTHING_HOLDS
    assert (woken, framed) == ([(hold.JOB, hold.RETRY_SECONDS)], [ORG])
    assert hold.run_job(hub) == 1
    assert (shown(seed.pool)[1], framed) == (NOTHING_HOLDS, [ORG, ORG])
    assert hold.run_job(hub) == 0
    assert woken == [(hold.JOB, hold.RETRY_SECONDS)]  # nothing is left over
    assert "defect of the event path" not in caplog.text
    # a row the timed pass skipped was announced by no event either, so the pass that stores it says so
    seed.run("UPDATE hub.core_pull_decision SET rule_version = 'mp-before' WHERE number = 1", {})
    with writer.transaction():
        writer.execute("UPDATE hub.core_pull SET labels = ARRAY['held again'] WHERE number = 1")
        assert hold.run_job(hub) == 0
    assert hold.run_job(hub) == 1
    assert "defect of the event path" in caplog.text


@pytest.mark.usefixtures("executor", "framed")
def test_a_row_a_timed_pass_found_and_skipped_is_logged_by_the_pass_that_stores_it(
    seed: Seed,
    clock: FixedClock,
    *,
    writer: Connection,
    woken: list[tuple[str, float]],
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Events of other organizations wake the job before the row is free, twice here. Red before: each of their passes
    is no timed one, so the one that stored the row logged nothing."""
    first = judged(seed, 1)
    judged(seed, 2)
    hub = context(seed.pool, clock)
    hold.run_job(hub)

    def lost() -> list[str]:
        found = [record.getMessage() for record in caplog.records]
        return [line for line in found if "defect of the event path" in line]

    seed.run("UPDATE hub.core_pull_decision SET rule_version = 'mp-before' WHERE number = 1", {})
    with caplog.at_level(logging.WARNING, logger="agent_hub.evaluation"):
        with writer.transaction():
            writer.execute("UPDATE hub.core_pull SET labels = ARRAY['held'] WHERE number = 1")
            assert hold.run_job(hub) == 0  # the timer alone began it: it finds the row and skips it
            woken.append((hold.JOB, 0.0))
            assert hold.run_job(hub) == 0
            assert lost() == []  # nothing is repaired yet
        # an event changes the other one meanwhile: that one is no lost event
        seed.run("UPDATE hub.core_pull_decision SET rule_version = 'mp-before' WHERE number = 2", {})
        woken.append((hold.JOB, 0.0))
        assert hold.run_job(hub) == 2
        [line] = lost()
        assert f"repo={first} number=1 and 0 more" in line
        assert hold.WATCH.found == set()
        # a row whose hold is the stored one again is forgotten: what an event changes later is no lost event
        caplog.clear()
        judge_head = "UPDATE hub.core_pull_decision SET head_sha = %(sha)s, assessed_sha = %(sha)s WHERE number = 1"
        seed.run(judge_head, {"sha": SHA_B})
        with writer.transaction():
            writer.execute("UPDATE hub.core_pull SET labels = ARRAY['held again'] WHERE number = 1")
            assert hold.run_job(hub) == 0
        assert len(hold.WATCH.found) == 1
        seed.run(judge_head, {"sha": SHA_A})
        assert hold.run_job(hub) == 0
        seed.run(judge_head, {"sha": SHA_B})
        woken.append((hold.JOB, 0.0))
        assert hold.run_job(hub) == 1
        assert lost() == []


@pytest.mark.usefixtures("executor", "framed")
def test_what_the_timer_alone_found_is_logged_as_a_lost_event(
    seed: Seed, clock: FixedClock, woken: list[tuple[str, float]], caplog: pytest.LogCaptureFixture
) -> None:
    """CONTRIBUTING.md, the hard rule on events: the periodic pass is a safety net, and whatever it makes up for is a
    defect of the event path that shows in the log with the repair itself. Red before: the next pass wrote the line, and
    a wake of anything else in between, such as an event of another organization, took it back."""
    repos = [judged(seed, number) for number in (1, 2)]
    hub = context(seed.pool, clock)

    def policy_moved(version: str) -> None:
        seed.run("UPDATE hub.core_pull_decision SET rule_version = %(version)s", {"version": version})

    def lost() -> list[str]:
        found = [record.getMessage() for record in caplog.records if "defect of the event path" in record.getMessage()]
        caplog.clear()
        return found

    with caplog.at_level(logging.WARNING, logger="agent_hub.evaluation"):
        assert hold.run_job(hub) == 2  # the first pass of the process finds what happened while it was down
        policy_moved("mp-before")
        assert lost() == []
        assert hold.run_job(hub) == 2
        woken.append((hold.JOB, 0.0))  # of another organization: it says nothing of these two
        assert hold.run_job(hub) == 0
        [line] = lost()
        assert f"repo={min(repos)}" in line or f"repo={max(repos)}" in line
        assert "and 1 more" in line
        policy_moved("mp-earlier")
        woken.append((hold.JOB, 0.0))
        assert hold.run_job(hub) == 0  # the same hold: both are of another policy
        seed.run("UPDATE hub.core_pull_decision SET head_sha = %(sha)s, assessed_sha = %(sha)s", {"sha": SHA_B})
        woken.append((hold.JOB, 0.0))
        assert hold.run_job(hub) == 2
        assert hold.run_job(hub) == 0
        assert lost() == []  # an event began it


@pytest.mark.usefixtures("executor", "framed")
def test_a_pass_that_failed_leaves_its_cause_to_the_next(
    seed: Seed,
    clock: FixedClock,
    *,
    woken: list[tuple[str, float]],
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    judged(seed, 1)
    hub = context(seed.pool, clock)
    hold.run_job(hub)
    seed.run("UPDATE hub.core_pull_decision SET rule_version = 'mp-before'", {})
    woken.append((hold.JOB, 0.0))

    def refused(*_args: Any) -> Any:
        raise psycopg.OperationalError("invented")

    with monkeypatch.context() as patch:
        patch.setattr(hold, "page", refused)
        with pytest.raises(psycopg.OperationalError):
            hold.run_job(hub)
    assert hold.run_job(hub) == 1
    assert "defect of the event path" not in caplog.text  # the event of the failed pass brought it


@pytest.mark.usefixtures("executor", "woken")
def test_a_pass_reads_in_pages_and_tells_the_browsers_after_each_batch_it_wrote(
    seed: Seed, clock: FixedClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Red before: one frame at the end, after a commit for every single pull request."""
    monkeypatch.setattr(hold, "PAGE", 3)
    monkeypatch.setattr(hold, "WRITE_ROWS", 2)
    repo = seed.repo("invented/pages")
    for number in range(1, 6):
        seed.pull(repo, number, **READY)
        decision(seed, repo, number)
    seen: list[int] = []

    def ready(orgs: Any) -> None:
        assert orgs == {UUID(ORG)}
        seen.append(sum(one == NOTHING_HOLDS for one in shown(seed.pool).values()))

    monkeypatch.setattr(frames, "send", ready)
    assert hold.run_job(context(seed.pool, clock)) == 5
    assert seen == [2, 3, 5]


def test_the_next_pass_is_ordered_once_for_the_first_facts_that_end_soon(woken: list[tuple[str, float]]) -> None:
    now = datetime(2026, 12, 31, tzinfo=FIXED_NOW.tzinfo)

    def built(*left: float) -> Sequence[datetime]:
        return [now - timedelta(seconds=review_source.FACTS_MAX_AGE_S - seconds) for seconds in left]

    hold._order([], now, now)
    hold._order(built(-1), now, now)  # over when the page was read: this pass said so
    hold._order(built(hold.AHEAD_SECONDS + 1), now, now)  # another pass reads them before
    assert woken == []
    hold._order(built(400, 4, 2, -5), now, now)
    hold._order(built(2, 3), now, now)  # that moment, and one after which the pass for it looks itself
    assert [name for name, _after in woken] == [hold.JOB]
    assert woken[0][1] == pytest.approx(2 + hold.AFTER_SECONDS)
    hold._order(built(1), now, now)
    assert [name for name, _after in woken] == [hold.JOB, hold.JOB]
    assert woken[1][1] == pytest.approx(1 + hold.AFTER_SECONDS)
    hold._order(built(-1, -2), now - timedelta(seconds=3), now)  # both ended while the page was read: one pass, now
    assert woken[2:] == [(hold.JOB, 0.0)]


def test_the_events_that_change_the_hold_begin_the_next_pass(
    seed: Seed, clock: FixedClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    """KONZEPT E-105: the interval is the safety net. A changed decision, an event of GitHub or a review record and a
    change of what outdates the facts each wake the job; the freeze is in
    `tests/platform/hub/pulls/routes/test_merge_hold.py`."""
    woken: list[str] = []

    def wake(name: str, after: float = 0.0) -> bool:
        woken.append(name)
        return True

    for module in (decide, told):
        monkeypatch.setattr(module, "wake", wake)
    seed.pull(seed.repo("invented/first"), 1, **READY)
    decide.sweep(context(seed.pool, clock))
    assert woken == [hold.JOB]
    decide.sweep(context(seed.pool, clock))
    assert woken == [hold.JOB]  # the same decision again changes nothing the pages show
    told.announce([])
    assert woken.count(hold.JOB) == 2
    told.outdated()
    assert woken.count(hold.JOB) == 3


MANY = 3_000
"""Open pull requests of the measured pass, six pages of it: ten times the open ones of the core repositories."""
BOUND_SECONDS = maximum.DEFAULT_SECONDS
"""ADR-1191 section 1: every statement within the maximum, each single one."""


def volume(owner: Connection, repo: str, now: datetime, many: int) -> None:
    """`many` open pull requests of `repo` whose own rows are ready and whose decisions let them merge, each with facts
    of its head and 20 checks of its merge commit."""
    owner.execute(
        "INSERT INTO hub.core_pull (id, org_id, repo_id, number, title, author, draft, state, base, head, head_sha,"
        " created_at, updated_at, class, counted, merge_ready, release, read_at, written_by)"
        " SELECT gen_random_uuid(), %s, %s, n, 'Invented change', 'dev-one', false, 'open', 'develop', 'feature',"
        " lpad(to_hex(n), 40, '0'), %s, %s, 'merge_ready', true, true, false, %s, 'reconcile'"
        " FROM generate_series(1, %s::integer) n",
        (ORG, repo, now, now, now, many),
    )
    owner.execute(JUDGE, judge(now))
    owner.execute(
        "INSERT INTO hub.core_pull_facts (repo_id, number, org_id, head_sha, base_ref, facts, checks_read, built_at,"
        " source_read_at, merge_sha) SELECT %s, n, %s, lpad(to_hex(n), 40, '0'), 'develop',"
        " '{\"heavy_checks\": [\"agent/heavy\"]}', true, %s, %s, md5(n::text) || repeat('1', 8)"
        " FROM generate_series(1, %s::integer) n",
        (repo, ORG, now, now, many),
    )
    owner.execute(
        "INSERT INTO hub.core_check (id, org_id, repo_id, head_sha, kind, workflow, name, status, conclusion,"
        " github_id, read_at) SELECT gen_random_uuid(), %s, %s, md5(n::text) || repeat('1', 8), 'check_run', 'CI',"
        " 'check-' || c, 'completed', 'success', n * 100 + c, %s"
        " FROM generate_series(1, %s::integer) n CROSS JOIN generate_series(1, 20) c",
        (ORG, repo, now, many),
    )


@pytest.mark.timing
@pytest.mark.usefixtures("executor", "woken", "framed")
def test_every_statement_of_a_pass_stays_within_the_maximum(
    seed: Seed, clock: FixedClock, owner: Connection, migrated_db: HubDatabase
) -> None:
    """ADR-1191 at the hub: the first pass writes the hold of every pull request, the next ones find nothing to write,
    and one follows for which every decision ended. Each statement is measured by itself (`agent_hub.http.timing`)."""
    volume(owner, seed.repo("invented/volume"), seed.now, MANY)
    quiet(migrated_db, "hub.core_pull", "hub.core_pull_decision", "hub.core_pull_facts", "hub.core_check")
    figures = timing.Timings()
    run = timing.owned("job", hold.JOB, hold.run_job)
    hub = context(seed.pool, clock)
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(timing, "TIMINGS", figures)
        assert run(hub) == MANY
        for _ in range(20):
            assert run(hub) == 0
        clock.advance(601)
        assert run(hub) == MANY
    found = figures.snapshot()
    assert found.failures == 0
    slowest = max(found.statements, key=lambda one: one.largest)
    print(f"the slowest statement: {slowest.largest * 1000:.1f} ms of {slowest.count}: {slowest.shape.text[:90]!r}")
    assert slowest.largest < BOUND_SECONDS, slowest
