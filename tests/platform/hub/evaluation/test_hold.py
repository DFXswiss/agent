"""U-HUB-evaluation on PostgreSQL (KONZEPT E-101, ADR-1869 section 7): the job `evaluation.hold` stores what holds the
merge of each open pull request, and the trigger `core_pull_merge_state` ends it with the row it judged, so a page only
reads it. The conditions themselves stand in `tests/platform/hub/pulls/routes/test_merge_hold.py`, as the pages say
them.

Red on the old state: neither the job nor the columns existed; every page worked the hold out in its request."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import datetime, timedelta
from types import SimpleNamespace
from typing import Any

import psycopg
import pytest
from psycopg_pool import ConnectionPool

from agent_hub.evaluation import decide, hold
from agent_hub.features import E93_AGENT_DB_AUTHORITY, MERGE_CRITERIA_HUB, MERGE_EXECUTOR, Switches
from agent_hub.http import maximum, timing
from agent_hub.merging import policy
from agent_hub.openpulls import noted
from agent_hub.pulls import frames, review_source, told
from tests.platform.hub.conftest import FIXED_NOW, FixedClock, HubDatabase
from tests.platform.hub.pulls.decisions import EARLIER, JUDGE, NO_EXECUTOR, UNJUDGED, UNREAD, judge
from tests.platform.hub.pulls.routes.support import SHA_B, Seed
from tests.platform.hub.quiet import quiet

Connection = psycopg.Connection[Any]
ORG, OTHER = "01930000-0000-7000-8000-000000000002", "01930000-0000-7000-8000-000000000003"
READY: dict[str, Any] = {"merge_ready": True, "class": "merge_ready"}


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
    """What the job wakes, and after how many seconds."""
    found: list[tuple[str, float]] = []
    monkeypatch.setattr(hold, "wake", lambda name, after=0.0: found.append((name, after)))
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
    """The status of the resting tasks follows each change as well (rule E-105): it is noted once, and a pass that
    changed nothing notes nothing."""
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
    assert shown(seed.pool) == {
        1: NOTHING_HOLDS,
        2: held(EARLIER),
        3: NOTHING_HOLDS,
        4: (UNJUDGED, None, False, "waiting"),
    }
    framed.clear()
    told_of.clear()
    assert hold.run_job(hub) == 0  # nothing changed: no write, no frame, no note
    assert (framed, told_of) == ([], [])
    assert woken == []  # the facts are good for ten more minutes


@pytest.mark.usefixtures("executor", "framed")
def test_the_clock_alone_ends_a_decision_and_the_pass_for_it_is_ordered_for_then(
    seed: Seed, clock: FixedClock, woken: list[tuple[str, float]]
) -> None:
    """Every verdict: an old decision names no blocker of before either."""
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


@pytest.mark.usefixtures("executor", "woken", "framed")
def test_a_repository_the_hub_does_not_merge_in_is_held_by_nothing(seed: Seed, clock: FixedClock) -> None:
    repo = seed.repo("invented/covered", coordinated=False)
    seed.pull(repo, 1, **READY)
    assert shown(seed.pool)[1] == NOTHING_HOLDS
    assert hold.run_job(context(seed.pool, clock)) == 0


@pytest.mark.usefixtures("executor", "woken", "framed")
def test_a_row_that_changed_since_or_that_another_writer_holds_is_left_to_the_next_pass(
    seed: Seed, clock: FixedClock, writer: Connection
) -> None:
    judged(seed, 1)
    params = hold.asked(hold.of_hub(context(seed.pool, clock)), clock())
    with seed.pool.connection() as connection, connection.transaction():
        [item], _last, _times = hold.page(connection, params, decide.FIRST)
    with writer.transaction():
        writer.execute("UPDATE hub.core_pull SET labels = ARRAY['held'] WHERE number = 1")
        with seed.pool.connection() as connection, connection.transaction():
            connection.execute("SET LOCAL lock_timeout = '1s'")
            assert not hold.write(connection, item)  # it waits for nobody
    seed.run("UPDATE hub.core_pull SET title = 'Another', read_at = %(at)s", {"at": seed.now + timedelta(seconds=1)})
    with seed.pool.connection() as connection, connection.transaction():
        assert not hold.write(connection, item)
    assert shown(seed.pool)[1] == held(UNREAD)


@pytest.mark.usefixtures("executor", "woken", "framed")
def test_a_pass_reads_every_open_pull_request_in_pages(
    seed: Seed, clock: FixedClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(hold, "PAGE", 2)
    repo = seed.repo("invented/pages")
    for number in range(1, 6):
        seed.pull(repo, number, **READY)
        decision(seed, repo, number)
    assert hold.run_job(context(seed.pool, clock)) == 5
    assert set(shown(seed.pool).values()) == {NOTHING_HOLDS}


def test_the_next_pass_is_ordered_only_for_facts_that_end_before_the_interval() -> None:
    now = datetime(2026, 12, 31, tzinfo=FIXED_NOW.tzinfo)

    def built(*left: float) -> list[datetime]:
        return [now - timedelta(seconds=review_source.FACTS_MAX_AGE_S - seconds) for seconds in left]

    assert hold._again([], now) is None
    assert hold._again(built(-1), now) is None  # over already: this pass said so
    assert hold._again(built(hold.INTERVAL_SECONDS), now) is None  # the next pass comes by itself
    assert hold._again(built(400, 4, 2, -5), now) == pytest.approx(2 + hold.AFTER_SECONDS)


def test_the_events_that_change_the_hold_begin_the_next_pass(
    seed: Seed, clock: FixedClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    """KONZEPT E-105: the interval is the safety net. A changed decision and an event of GitHub or a review record each
    wake the job; the freeze is in `tests/platform/hub/pulls/routes/test_merge_hold.py`."""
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


MANY = 3_000
"""Open pull requests of the measured pass, six pages of it: ten times the open ones of the core repositories."""
BOUND_SECONDS = maximum.DEFAULT_SECONDS
"""ADR-1191 section 1: every statement within the maximum, each single one."""


@pytest.mark.timing
@pytest.mark.usefixtures("executor", "woken", "framed")
def test_every_statement_of_a_pass_stays_within_the_maximum(
    seed: Seed, clock: FixedClock, owner: Connection, migrated_db: HubDatabase
) -> None:
    """ADR-1191 at the hub: the first pass writes the hold of every pull request, the next ones find nothing to write,
    and one follows for which every decision ended. Each statement is measured by itself (`agent_hub.http.timing`)."""
    repo = seed.repo("invented/volume")
    owner.execute(
        "INSERT INTO hub.core_pull (id, org_id, repo_id, number, title, author, draft, state, base, head, head_sha,"
        " created_at, updated_at, class, counted, merge_ready, release, read_at, written_by)"
        " SELECT gen_random_uuid(), %s, %s, n, 'Invented change', 'dev-one', false, 'open', 'develop', 'feature',"
        " lpad(to_hex(n), 40, '0'), %s, %s, 'merge_ready', true, true, false, %s, 'reconcile'"
        " FROM generate_series(1, %s::integer) n",
        (ORG, repo, seed.now, seed.now, seed.now, MANY),
    )
    owner.execute(JUDGE, judge(seed.now))
    owner.execute(
        "INSERT INTO hub.core_pull_facts (repo_id, number, org_id, head_sha, base_ref, facts, checks_read, built_at,"
        " source_read_at, merge_sha) SELECT %s, n, %s, lpad(to_hex(n), 40, '0'), 'develop', '{}', true, %s, %s,"
        " md5(n::text) || repeat('1', 8) FROM generate_series(1, %s::integer) n",
        (repo, ORG, seed.now, seed.now, MANY),
    )
    owner.execute(
        "INSERT INTO hub.core_check (id, org_id, repo_id, head_sha, kind, workflow, name, status, conclusion,"
        " github_id, read_at) SELECT gen_random_uuid(), %s, %s, md5(n::text) || repeat('1', 8), 'check_run', 'CI',"
        " 'check-' || c, 'completed', 'success', n * 100 + c, %s"
        " FROM generate_series(1, %s::integer) n CROSS JOIN generate_series(1, 20) c",
        (ORG, repo, seed.now, MANY),
    )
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
