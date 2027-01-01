"""U-HUB-pulls-counts (KONZEPT E-101 and E-105): the job `pulls.counts` stores how many open pull requests each core
repository has before a page asks, and begins by the event. What the pages make of the rows stands in
`tests/platform/hub/pulls/routes/test_pulls_limits.py`, `test_pulls_ignores.py` and `test_owner.py`.

Red on the old state: neither the job nor the table existed; every request counted the open pull requests."""

from __future__ import annotations

import logging
from collections.abc import Callable, Iterator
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
def framed(monkeypatch: pytest.MonkeyPatch) -> Iterator[list[str]]:
    found: list[str] = []
    monkeypatch.setattr(frames, "send", lambda orgs: found.extend(str(org) for org in orgs))
    yield found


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


def test_newer_counts_of_another_hub_are_never_replaced(
    seed: Quiet, clock: FixedClock, woken: list[tuple[str, float]], framed: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = seed.repo("invented/one")
    seed.pull(repo, 1)
    hub = context(seed.pool, clock)
    counts.run_job(hub)
    framed.clear()
    seed.pull(repo, 2)
    store = counts.store

    def overtaken(connection: Connection, *args: Any, **kwargs: Any) -> int:
        connection.execute("SELECT 1 FROM hub.core_pull LIMIT 1").fetchone()  # this hub's snapshot is taken
        seed.pull(repo, 3)
        with seed.pool.connection() as other, other.transaction():
            store(other, *args, **kwargs)
        return store(connection, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(counts, "store", overtaken)
        assert counts.run_job(hub) == 0
    assert (woken, framed) == ([(counts.JOB.name, counts.RETRY_SECONDS)], [])
    assert opened(seed.pool) == (3, 3, 0)


@pytest.mark.usefixtures("framed")
def test_what_the_timer_alone_found_is_logged_as_a_lost_event(
    seed: Quiet, clock: FixedClock, woken: list[tuple[str, float]], caplog: pytest.LogCaptureFixture
) -> None:
    repo = seed.repo("invented/one")
    hub = context(seed.pool, clock)

    def lost() -> int:
        found = sum("defect of the event path" in record.getMessage() for record in caplog.records)
        caplog.clear()
        return found

    with caplog.at_level(logging.WARNING, logger="agent_hub.pulls"):
        counts.run_job(hub)  # the first pass of the process finds what happened while it was down
        counts.run_job(hub)
        assert lost() == 0
        seed.pull(repo, 1)
        counts.run_job(hub)
        assert lost() == 0  # an event may be on its way while the pass reads
        counts.run_job(hub)
        assert lost() == 1
        seed.pull(repo, 2)
        woken.append((counts.JOB.name, 0.0))
        counts.run_job(hub)
        counts.run_job(hub)
        assert lost() == 0  # an event began it
        seed.pull(repo, 3)
        counts.run_job(hub)
        woken.append((counts.JOB.name, 0.0))  # the event came while the timed pass read
        counts.run_job(hub)
        assert lost() == 0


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
    quiet(migrated_db, "hub.core_pull", "hub.core_pull_ignore")
    figures = timing.Timings()
    run: Callable[[Any], int] = timing.owned("job", counts.JOB.name, counts.run_job)
    hub = context(seed.pool, clock)
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(timing, "TIMINGS", figures)
        assert run(hub) == (REPOS + 1) * (PERSONS + 1)
        for _ in range(20):
            assert run(hub) == 0
    found = figures.snapshot()
    assert found.failures == 0
    slowest = max(found.statements, key=lambda one: one.largest)
    print(f"the slowest statement: {slowest.largest * 1000:.1f} ms of {slowest.count}: {slowest.shape.text[:90]!r}")
    assert slowest.largest < BOUND_SECONDS, slowest
