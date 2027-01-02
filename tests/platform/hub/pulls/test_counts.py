"""U-HUB-pulls-counts (KONZEPT E-101 and E-105): the job `pulls.counts` stores how many open pull requests each core
repository has before a page asks, and begins by the event. What the pages make of the rows stands in
`tests/platform/hub/pulls/routes/test_pulls_limits.py`, `test_pulls_ignores.py` and `test_owner.py`.

Red on the old state: neither the job nor the table existed; every request counted the open pull requests."""

from __future__ import annotations

import logging
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from types import SimpleNamespace
from typing import Any
from uuid import UUID

import psycopg
import pytest
from psycopg_pool import ConnectionPool

from agent_hub.evaluation import decide
from agent_hub.features import RECORDS_DECIDE, Switches
from agent_hub.http import timing
from agent_hub.pulls import counts, frames, read, told
from agent_hub.stream.publish import Audience
from tests.platform.hub.conftest import FIXED_NOW, FixedClock, HubDatabase
from tests.platform.hub.pulls.routes.support import Seed
from tests.platform.hub.quiet import quiet

Connection = psycopg.Connection[Any]
ORG, OTHER = "01930000-0000-7000-8000-000000000002", "01930000-0000-7000-8000-000000000003"
PERSON = UUID("01930000-0000-7000-8000-00000000000a")
NOBODY = UUID("01930000-0000-7000-8000-00000000000b")
BOUND_SECONDS = 0.5


class Quiet(Seed):
    """Seeds without counting: the job does it here."""

    def run(self, query: str, params: dict[str, Any]) -> None:
        with self.pool.connection() as connection:
            connection.execute(query, params)

    def ignore(self, pull: str, **values: Any) -> str:
        row = {"id": self.id(), "org_id": self.org, "user_id": PERSON, "core_pull_id": pull, "created_at": self.now}
        self.insert("core_pull_ignore", {**row, **values})
        return str(row["id"])

    def member(self, person: UUID) -> None:
        row = {"org_id": self.org, "principal_id": person, "kind": "user", "role": "member", "joined_seq": 1}
        self.insert("org_member", row)


@pytest.fixture(autouse=True)
def fresh_memory(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(counts, "WATCH", counts._Watch())


@pytest.fixture
def seed(hub_pool: ConnectionPool[Connection]) -> Quiet:
    return Quiet(hub_pool, ORG, FIXED_NOW)


@pytest.fixture
def woken(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, float]]:
    """What the job wakes, and after how many seconds; a test that appends to it is an event."""
    found: list[tuple[str, float]] = []
    monkeypatch.setattr(counts, "wake", lambda name, after=0.0: found.append((name, after)))
    monkeypatch.setattr(counts, "wakes", lambda _name: len(found))
    return found


@pytest.fixture
def framed(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    found: list[str] = []
    monkeypatch.setattr(frames, "send", lambda orgs: found.extend(str(org) for org in orgs))
    return found


def context(pool: Any, clock: Any, *on: str) -> Any:
    return SimpleNamespace(config=SimpleNamespace(features=Switches("dev", frozenset(on))), pool=pool, clock=clock)


def summary(pool: Any, user: UUID = NOBODY, org: str = ORG) -> dict[str, Any]:
    with pool.connection() as connection, connection.transaction():
        return read.summary(connection, UUID(org), user)


def opened(pool: Any, user: UUID = NOBODY, org: str = ORG) -> tuple[int, int, int]:
    """The open pull requests of the first repository and of all of them, and how many the person ignores."""
    found = summary(pool, user, org)
    return found["repos"][0]["counts"]["open"], found["totals"]["open"], found["ignored"]


@pytest.mark.usefixtures("woken")
def test_a_pass_stores_every_changed_count_once_and_tells_the_browsers(
    seed: Quiet, clock: FixedClock, framed: list[str]
) -> None:
    first, second = seed.repo("invented/one"), seed.repo("invented/two")
    pulls = [seed.pull(first, number) for number in (1, 2, 3)]
    seed.pull(second, 1)
    seed.pull(second, 2, state="closed", closed_at=seed.now)
    other = Quiet(seed.pool, OTHER, seed.now)
    other.pull(other.repo("invented/three"), 1)
    for name, values in (("invented/covered", {"coordinated": False}), ("invented/gone", {"unlisted_at": seed.now})):
        seed.pull(seed.repo(name, **values), 1)
    seed.ignore(pulls[0])
    seed.ignore(pulls[1], removed_at=seed.now, removed_by=PERSON)
    hub = context(seed.pool, clock)
    assert opened(seed.pool) == (0, 0, 0)  # nothing is counted by a read
    # two repositories and their sum, the person's repository and sum, and the other organization's two rows
    assert counts.run_job(hub) == 7
    assert framed == [ORG, OTHER]
    assert opened(seed.pool) == (3, 4, 0)
    assert opened(seed.pool, PERSON) == (2, 3, 1)
    assert opened(seed.pool, org=OTHER) == (1, 1, 0)
    framed.clear()
    assert counts.run_job(hub) == 0
    assert framed == []
    # the last repository of an organization leaves the list: its sum falls to nothing
    other.run("UPDATE hub.core_repo SET unlisted_at = %(now)s WHERE full_name = 'invented/three'", {"now": seed.now})
    assert counts.run_job(hub) == 1
    found = summary(seed.pool, org=OTHER)
    assert (found["repos"], found["totals"]["open"]) == ([], 0)


@pytest.mark.usefixtures("woken", "framed")
def test_a_review_of_the_source_that_does_not_count_puts_no_draft_into_review(seed: Quiet, clock: FixedClock) -> None:
    """The switch `records_decide` is the hub's, so the count of the page of an owner and the list behind it agree."""
    repo = seed.repo("invented/one")
    sha = "a" * 40
    reviewed = {"review1_count": 1, "review1_result": "defects", "review1_head_sha": sha, "review1_on_head": True}
    seed.pull(repo, 1, draft=True, **reviewed, **{"class": "draft"})
    row = {"id": seed.id(), "org_id": ORG, "repo_id": repo, "number": 1, "comment_id": 7, "run": 1, "head_sha": sha}
    said = {"result": "defects", "defects": 1, "author": "a", "at": seed.now, "read_at": seed.now}
    seed.insert("core_review", {**row, **said})

    def states() -> list[Any]:
        with seed.pool.connection() as connection:
            query = "SELECT state_review, state_progress FROM hub.core_pull_count WHERE repo_id = %s"
            return list(connection.execute(query, (repo,)).fetchall())

    counts.run_job(context(seed.pool, clock))
    assert states() == [(1, 0)]
    counts.run_job(context(seed.pool, clock, RECORDS_DECIDE))
    assert states() == [(0, 1)]


def test_an_older_snapshot_never_replaces_the_count_of_another_hub(
    seed: Quiet, clock: FixedClock, woken: list[tuple[str, float]], framed: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """One pull request is counted. This hub's pass takes its snapshot after the close; it is opened again, and the
    pass of another hub comes before this one writes. Red before: the other hub found its row unchanged and wrote
    nothing, so PostgreSQL saw no conflict and this hub stored none open after it, until the next event."""
    repo = seed.repo("invented/one")
    seed.pull(repo, 1)
    here, there = context(seed.pool, clock), context(seed.pool, clock)
    counts.run_job(here)
    framed.clear()
    store = counts.store

    def overtaken(connection: Connection, *args: Any, **kwargs: Any) -> list[UUID | None]:
        connection.execute("SELECT 1 FROM hub.core_pull LIMIT 1").fetchone()  # this hub's snapshot is taken
        seed.run("UPDATE hub.core_pull SET state = 'open', closed_at = NULL", {})
        with monkeypatch.context() as patch:
            patch.setattr(counts, "store", store)
            counts.run_job(there)
        return store(connection, *args, **kwargs)

    seed.run("UPDATE hub.core_pull SET state = 'closed', closed_at = %(now)s", {"now": seed.now})
    with monkeypatch.context() as patch:
        patch.setattr(counts, "store", overtaken)
        counts.run_job(here)
    # the other hub waits for nothing and comes again; its snapshot is then younger than the count stored before
    for name, _after in list(woken):
        assert name == counts.JOB.name
        counts.run_job(there)
    assert opened(seed.pool) == (1, 1, 0)
    assert woken == [(counts.JOB.name, counts.RETRY_SECONDS)]
    assert framed == [ORG, ORG]


@pytest.mark.usefixtures("framed")
def test_an_organization_another_hub_counts_delays_no_other_one(
    seed: Quiet,
    clock: FixedClock,
    *,
    writer: Connection,
    woken: list[tuple[str, float]],
    caplog: pytest.LogCaptureFixture,
) -> None:
    """The pass that follows has the cause of the one that left the organization: after an event nothing was lost, and
    what a timed pass left and the next one finds is still a lost event."""
    repo = seed.repo("invented/one")
    other = Quiet(seed.pool, OTHER, seed.now)
    far = other.repo("invented/two")
    hub = context(seed.pool, clock)
    counts.run_job(hub)
    with caplog.at_level(logging.WARNING, logger="agent_hub.pulls"):
        for event, lines in ((True, 0), (False, 2)):
            before = opened(seed.pool)[0]
            seed.pull(repo, 1 + before)
            other.pull(far, 1 + before)
            if event:
                woken.append((counts.JOB.name, 0.0))
            with counts.held(writer, UUID(ORG)):
                counts.run_job(hub)
            assert (opened(seed.pool)[0], opened(seed.pool, org=OTHER)[0]) == (before, before + 1)
            assert woken[-1] == (counts.JOB.name, counts.RETRY_SECONDS)
            counts.run_job(hub)
            assert opened(seed.pool)[0] == before + 1
            assert sum("defect of the event path" in one.getMessage() for one in caplog.records) == lines


@pytest.mark.usefixtures("framed")
def test_what_the_timer_alone_found_is_logged_as_a_lost_event(
    seed: Quiet, clock: FixedClock, woken: list[tuple[str, float]], caplog: pytest.LogCaptureFixture
) -> None:
    """With the repair itself. Red before: the next pass wrote the line, and a wake of anything else in between, such
    as an event of another organization, took it back."""
    repo = seed.repo("invented/one")
    hub = context(seed.pool, clock)

    def lost() -> list[str]:
        found = [one.getMessage() for one in caplog.records if "defect of the event path" in one.getMessage()]
        caplog.clear()
        return found

    with caplog.at_level(logging.WARNING, logger="agent_hub.pulls"):
        counts.run_job(hub)  # the first pass of the process finds what happened while it was down
        counts.run_job(hub)
        assert lost() == []
        seed.pull(repo, 1)
        counts.run_job(hub)
        woken.append((counts.JOB.name, 0.0))  # of another organization: it says nothing of this one
        counts.run_job(hub)
        [line] = lost()
        assert f"org={ORG} " in line
        seed.pull(repo, 2)
        woken.append((counts.JOB.name, 0.0))
        counts.run_job(hub)
        counts.run_job(hub)
        assert lost() == []  # an event began it


def _tell_all(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, str, str]]:
    """Every frame `pulls` of the job: to what kind of receiver, to which one and the organization it names."""
    told_to: list[tuple[str, str, str]] = []

    def publish(audience: Audience, frame: str, data: Any) -> None:
        assert frame == frames.FRAME
        told_to.append((audience.kind, str(audience.id), data["org_id"]))

    monkeypatch.setattr(frames, "publish", publish)
    return told_to


@pytest.mark.usefixtures("woken")
def test_what_one_person_ignores_makes_no_page_of_another_one_read_again(
    seed: Quiet, clock: FixedClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Red before: a change of one person's own counts went to the whole organization, so one who ignored pull requests
    all the time had the pages of everybody else read again and again."""
    told_to = _tell_all(monkeypatch)
    seed.member(PERSON)
    repo = seed.repo("invented/one")
    pulls = [seed.pull(repo, number) for number in (1, 2)]
    hub = context(seed.pool, clock)
    counts.run_job(hub)
    assert told_to == [("org", ORG, ORG)]
    told_to.clear()
    seed.ignore(pulls[0])
    assert counts.run_job(hub) == 2  # the person's row of the repository and the one of all of them
    assert opened(seed.pool, PERSON) == (1, 1, 1)
    assert told_to == [("user", str(PERSON), ORG)]
    told_to.clear()
    seed.ignore(pulls[1], user_id=NOBODY)
    seed.pull(repo, 3)  # a count of everybody changed as well: one frame for all of them
    counts.run_job(hub)
    assert told_to == [("org", ORG, ORG)]


@pytest.mark.usefixtures("woken")
def test_the_frame_of_a_persons_own_counts_goes_to_members_alone(
    seed: Quiet, clock: FixedClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Two persons ignore the one open pull request; one of them left the organization and is a member of another one
    alone. Another pull request takes its place, so no count of everybody changes. Red before: both got the frame."""
    told_to = _tell_all(monkeypatch)
    left, stays = PERSON, NOBODY
    other = Quiet(seed.pool, OTHER, seed.now)
    for one, person in ((seed, left), (seed, stays), (other, left)):
        one.member(person)
    repos = [(seed, seed.repo("invented/one")), (other, other.repo("invented/two"))]
    for one, repo in repos:
        pull = one.pull(repo, 1)
        for person in (left, stays):
            one.ignore(pull, user_id=person)
    hub = context(seed.pool, clock)
    counts.run_job(hub)
    told_to.clear()
    leave = "UPDATE hub.org_member SET removed_seq = 2 WHERE org_id = %(org)s AND principal_id = %(person)s"
    seed.run(leave, {"org": ORG, "person": left})
    seed.run("UPDATE hub.core_pull SET state = 'closed', closed_at = %(now)s", {"now": seed.now})
    for one, repo in repos:
        one.pull(repo, 2)
    assert counts.run_job(hub) == 8  # in each organization both persons' rows of the repository and of all of them
    assert opened(seed.pool) == (1, 1, 0)
    assert opened(seed.pool, left) == opened(seed.pool, stays) == (1, 1, 0)  # kept, and right after a return
    assert told_to == [("user", str(stays), ORG), ("user", str(left), OTHER)]


@pytest.mark.usefixtures("woken")
def test_a_pass_that_cannot_read_the_members_leaves_the_change_to_the_next_one(
    seed: Quiet, clock: FixedClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Red before: the counts were stored already, so the next pass found nothing changed, and the person's pages heard
    of it only with the next change of something else."""
    told_to = _tell_all(monkeypatch)
    seed.member(PERSON)
    pull = seed.pull(seed.repo("invented/one"), 1)
    other = Quiet(seed.pool, OTHER, seed.now)
    far = other.repo("invented/two")
    hub = context(seed.pool, clock)
    counts.run_job(hub)
    told_to.clear()
    seed.ignore(pull)
    other.pull(far, 1)
    with monkeypatch.context() as patch:
        patch.setattr(counts, "MEMBERS", "SELECT 1 / 0")
        with pytest.raises(psycopg.errors.DivisionByZero):
            counts.run_job(hub)
    assert told_to == []
    assert opened(seed.pool, PERSON) == (1, 1, 0)  # nothing of it is stored
    assert counts.run_job(hub) == 4  # the person's two rows, and the two of the organization after it
    assert opened(seed.pool, PERSON) == (0, 0, 1)
    assert told_to == [("user", str(PERSON), ORG), ("org", OTHER, OTHER)]


@pytest.mark.usefixtures("framed")
def test_an_organization_a_timed_pass_could_not_count_is_logged_by_the_pass_that_counts_it(
    seed: Quiet,
    clock: FixedClock,
    *,
    writer: Connection,
    woken: list[tuple[str, float]],
    caplog: pytest.LogCaptureFixture,
) -> None:
    """An event of another organization wakes the job before the other hub gives the first one back. Red before: that
    pass is no timed one, so what it made up for showed nowhere."""
    repo = seed.repo("invented/one")
    other = Quiet(seed.pool, OTHER, seed.now)
    far = other.repo("invented/two")
    hub = context(seed.pool, clock)
    counts.run_job(hub)
    seed.pull(repo, 1)
    with caplog.at_level(logging.WARNING, logger="agent_hub.pulls"):
        with counts.held(writer, UUID(ORG)):
            counts.run_job(hub)  # the timer alone began it
            other.pull(far, 1)
            woken.append((counts.JOB.name, 0.0))
            counts.run_job(hub)
        assert opened(seed.pool, org=OTHER) == (1, 1, 0)
        assert [one for one in caplog.records if "defect of the event path" in one.getMessage()] == []
        woken.append((counts.JOB.name, 0.0))
        counts.run_job(hub)
        assert opened(seed.pool) == (1, 1, 0)
        [line] = [one.getMessage() for one in caplog.records if "defect of the event path" in one.getMessage()]
    assert f"org={ORG} " in line
    assert counts.WATCH.timed == set()


@pytest.mark.usefixtures("framed", "woken")
def test_the_pass_for_an_organization_left_to_another_hub_counts_that_one_alone(
    seed: Quiet,
    clock: FixedClock,
    *,
    writer: Connection,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Red before: every organization was counted again each 0.1 s while another hub held one. The safety net of the
    others stays: after the interval the pass counts each of them, and says what it made up for."""
    seed.repo("invented/one")
    other = Quiet(seed.pool, OTHER, seed.now)
    far = other.repo("invented/two")
    hub = context(seed.pool, clock)
    counted: list[str] = []
    store = counts.store

    def noted(connection: Connection, org: Any, *args: Any, **kwargs: Any) -> Any:
        counted.append(str(org))
        return store(connection, org, *args, **kwargs)

    monkeypatch.setattr(counts, "store", noted)
    with counts.held(writer, UUID(ORG)):
        counts.run_job(hub)
        assert counted == [OTHER]
        other.pull(far, 1)
        counts.run_job(hub)
        assert counted == [OTHER]
        clock.advance(counts.INTERVAL_SECONDS)
        with caplog.at_level(logging.WARNING, logger="agent_hub.pulls"):
            counts.run_job(hub)
        assert counted == [OTHER, OTHER]
        assert [f"org={OTHER} " in one.getMessage() for one in caplog.records] == [True]
    counted.clear()
    counts.run_job(hub)
    assert counted == [ORG]
    counts.run_job(hub)
    assert counted == [ORG, ORG, OTHER]


class ExitFails:
    """A connection whose first transaction fails on its exit, after its statements were carried out."""

    def __init__(self, real: Connection) -> None:
        self.real, self.failed = real, False

    def __getattr__(self, name: str) -> Any:
        return getattr(self.real, name)

    @contextmanager
    def transaction(self) -> Iterator[None]:
        with self.real.transaction():
            yield
        if not self.failed:
            self.failed = True
            raise psycopg.OperationalError("invented")


def test_a_lock_whose_own_transaction_fails_is_given_back(
    seed: Quiet, clock: FixedClock, *, writer: Connection, hub_pool: ConnectionPool[Connection]
) -> None:
    """Red before: the connection went back to the pool with the lock of its session, and no other hub counted the
    organization until that connection ended."""

    class Lending:
        @contextmanager
        def connection(self) -> Iterator[Any]:
            with hub_pool.connection() as real:
                yield ExitFails(real)

    with pytest.raises(psycopg.OperationalError, match="invented"):
        counts._count(context(Lending(), clock), UUID(ORG), records=False)
    with counts.held(writer, UUID(ORG)):  # another session gets it at once
        pass


def test_what_an_event_announced_or_outdated_begins_the_next_pass(monkeypatch: pytest.MonkeyPatch) -> None:
    """Every change of a pull request and of the list of repositories goes through `told` (KONZEPT E-105); what holds a
    merge is in `tests/platform/hub/evaluation/test_hold.py`."""
    woken: list[str] = []
    for module in (told, decide):
        monkeypatch.setattr(module, "wake", lambda name, after=0.0: woken.append(name))
    told.announce([])
    told.outdated()
    assert woken.count(counts.JOB.name) == 2
    assert (counts.JOB.wakeable, counts.JOB.spacing_seconds) == (True, counts.SPACING_SECONDS)


MANY, REPOS, PERSONS = 1_000, 10, 20


@pytest.mark.timing
@pytest.mark.usefixtures("framed", "woken")
def test_every_statement_of_a_pass_stays_below_the_maximum(
    seed: Quiet, clock: FixedClock, owner: Connection, migrated_db: HubDatabase
) -> None:
    """ADR-1191 at the hub: 10,000 open pull requests in ten repositories and 20 persons who ignore 500 each."""
    repos = [seed.repo(f"invented/repo-{index}") for index in range(REPOS)]
    for repo in repos:
        owner.execute(
            "INSERT INTO hub.core_pull (id, org_id, repo_id, number, title, author, draft, state, base, head, head_sha,"
            " created_at, updated_at, class, counted, merge_ready, release, read_at, written_by)"
            " SELECT gen_random_uuid(), %s, %s, n, 'Invented change', 'dev-one', n %% 2 = 0, 'open', 'develop',"
            " 'feature', lpad(to_hex(n), 40, '0'), %s, %s, 'waiting', true, false, false, %s, 'reconcile'"
            " FROM generate_series(1, %s::integer) n",
            (ORG, repo, seed.now, seed.now, seed.now, MANY),
        )
    owner.execute(
        "INSERT INTO hub.core_pull_ignore (id, org_id, user_id, core_pull_id, created_at)"
        " SELECT gen_random_uuid(), p.org_id, u.id, p.id, %s FROM hub.core_pull p"
        " CROSS JOIN (SELECT gen_random_uuid() AS id FROM generate_series(1, %s::integer)) u WHERE p.number <= 50",
        (seed.now, PERSONS),
    )
    owner.execute(
        "INSERT INTO hub.org_member (org_id, principal_id, kind, role, joined_seq) SELECT %s, u.id, 'user', 'member', 1"
        " FROM (SELECT DISTINCT user_id AS id FROM hub.core_pull_ignore"
        " UNION ALL SELECT gen_random_uuid() FROM generate_series(1, %s::integer)) u",
        (ORG, MANY),
    )
    quiet(migrated_db, "hub.core_pull", "hub.core_pull_ignore", "hub.org_member")
    figures = timing.Timings()
    run: Callable[[Any], int] = timing.owned("job", counts.JOB.name, counts.run_job)
    hub = context(seed.pool, clock)
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(timing, "TIMINGS", figures)
        assert run(hub) == (REPOS + 1) * (PERSONS + 1)
        for _ in range(20):
            assert run(hub) == 0
        # another pull request takes the place of an ignored one: the frame goes to the persons, by their membership
        owner.execute(
            "UPDATE hub.core_pull SET state = 'closed', closed_at = %s WHERE repo_id = %s AND number = 1",
            (seed.now, repos[0]),
        )
        seed.pull(repos[0], MANY + 1)
        assert run(hub) == 2 * PERSONS
    found = figures.snapshot()
    assert any("hub.org_member" in one.shape.text for one in found.statements)
    assert found.failures == 0
    slowest = max(found.statements, key=lambda one: one.largest)
    print(f"the slowest statement: {slowest.largest * 1000:.1f} ms of {slowest.count}: {slowest.shape.text[:90]!r}")
    assert slowest.largest < BOUND_SECONDS, slowest
