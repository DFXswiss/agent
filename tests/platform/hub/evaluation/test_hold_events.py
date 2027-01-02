"""U-HUB-evaluation, KONZEPT E-105: the whole way from an event to the page for what holds the merges, on PostgreSQL
with the running loops of the jobs `evaluation.hold` and `coordinator.changed_pulls`. Each event happens as in the hub -
a delivery handed over, the list of the repositories written, the App verified or refused - and nothing forces the
settlement: no test calls a pass or wakes a job. It is measured with `time.perf_counter` from before the event's
commit to the first frame `pulls` at which the stored rows already say it, and no interval helps, since both jobs are
due once an hour here.

Red before (Review 2 of #4878): none of these events began a pass, so each waited for the interval of five seconds."""

from __future__ import annotations

import asyncio
import time
from collections.abc import Callable, Iterator
from dataclasses import replace
from typing import Any
from uuid import UUID

import psycopg
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa

from agent_doubles.github import webhooks as gh
from agent_doubles.github.repos import CheckRun, Repo
from agent_hub.coordinator import nextstore
from agent_hub.dfx_app.provider import DfxAppError
from agent_hub.evaluation import hold
from agent_hub.evaluation.jobs import JOBS
from agent_hub.jobs.runner import JobRunner, no_offsets
from agent_hub.merging import policy
from agent_hub.pulls import frames, handoff, sync
from agent_hub.pulls.core_repos import CoreRepo
from agent_hub.pulls.queue import DirtyQueue
from tests.platform.hub.conftest import FIXED_NOW, FixedClock, HubDatabase
from tests.platform.hub.dfx_app.support import GitHub, provider
from tests.platform.hub.evaluation.test_hold import NOTHING_HOLDS, ORG, context, held, shown, volume
from tests.platform.hub.pulls.decisions import NO_EXECUTOR, UNREAD
from tests.platform.hub.pulls.routes.support import Seed
from tests.platform.hub.quiet import quiet

Connection = psycopg.Connection[Any]
EVENT_SECONDS = 1.0
"""The bound of KONZEPT E-105, from the event to the pushed update."""
MANY = 1_000
"""Open pull requests of the hub, three times the ones of the core repositories; an event may change every one."""
NAME = "invented-org/core"


@pytest.fixture(autouse=True)
def fresh_memory(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.setattr(hold, "WATCH", hold._Watch())
    monkeypatch.setattr(nextstore, "CHANGED", nextstore.Changed())
    policy.set_hand_over(True)
    yield
    policy.set_hand_over(False)


class Page:
    """An open page: it reads the stored rows with every frame of the organization, and only then."""

    def __init__(self) -> None:
        self.shows: Callable[[], bool] | None = None
        self.at = 0.0

    def told(self, orgs: Any) -> list[UUID]:
        now = time.perf_counter()
        if self.shows is not None and self.shows():
            self.shows, self.at = None, now
        return list(orgs)

    def waits(self) -> bool:
        """Whether no frame has shown yet what the page waits for; `told` ends it on the thread of a job."""
        return self.shows is not None

    def seconds(self, event: Callable[[], object], shows: Callable[[], bool]) -> float:
        """The time from before `event` to the first frame with which the page reads what `shows` waits for."""
        assert not shows(), "the page shows it already"
        self.shows = shows
        started = time.perf_counter()
        event()
        while self.waits():
            assert time.perf_counter() < started + 10 * EVENT_SECONDS, "the change never reached the page"
            time.sleep(0.002)
        return self.at - started


@pytest.fixture
def page(monkeypatch: pytest.MonkeyPatch) -> Page:
    found = Page()
    monkeypatch.setattr(frames, "send", found.told)
    return found


def during(pool: Any, clock: Any, steps: Callable[[], None]) -> None:
    """`steps` on a thread of its own while the loops of the two jobs run, after the first pass of the holds."""
    jobs = [
        replace(job, interval_seconds=3600, initial_delay_seconds=0)
        for job in (*JOBS, nextstore.CHANGED_PULLS)
        if job.name in (hold.JOB, nextstore.CHANGED_JOB)
    ]

    async def run() -> None:
        runner = JobRunner(jobs, context(pool, clock), workers=2, start_offsets=no_offsets)
        runner.start()
        try:
            async with asyncio.timeout(20):
                while not hold.WATCH.started or hold.WATCH.owed:
                    await asyncio.sleep(0.01)
            await asyncio.to_thread(steps)
        finally:
            await runner.stop()

    asyncio.run(run())


@pytest.fixture
def core(hub_pool: Any, owner: Connection, migrated_db: HubDatabase) -> str:
    """The repository with `MANY` pull requests nothing of the hub holds."""
    repo = Seed(hub_pool, ORG, FIXED_NOW).repo(NAME)
    volume(owner, repo, FIXED_NOW, MANY)
    quiet(migrated_db, "hub.core_pull", "hub.core_pull_decision", "hub.core_pull_facts", "hub.core_check")
    return repo


def every(pool: Any, expected: tuple[Any, ...], *, but: int | None = None) -> bool:
    return all(row == expected for number, row in shown(pool).items() if number != but)


def test_a_check_of_githubs_merge_commit_reaches_the_page_within_a_second(
    hub_pool: Any, owner: Connection, clock: FixedClock, core: str, page: Page
) -> None:
    """A check that fails or runs on the synthetic commit moves no row of the pull request and is the head of none."""
    del core
    row = owner.execute("SELECT merge_sha FROM hub.core_pull_facts WHERE number = 7").fetchone()
    assert row is not None
    double = Repo("Invented-Org", "Core", 7, 70, "Organization", False, "main", None, 0)
    clock.advance(1)

    def delivered() -> None:
        run = CheckRun(9_000_000, "late", str(row[0]), "completed", "failure")
        with owner.transaction():
            reads = handoff.hand_off_safely(
                owner, "check_run", gh.check_run(double, run, "completed", 2000), 1, clock()
            )
        handoff.enqueue(reads, DirtyQueue())

    took: list[float] = []

    def steps() -> None:
        assert every(hub_pool, NOTHING_HOLDS)
        took.append(page.seconds(delivered, lambda: shown(hub_pool)[7] == held(UNREAD)))
        assert every(hub_pool, NOTHING_HOLDS, but=7)

    during(hub_pool, clock, steps)
    print(f"merge commit: {took[0] * 1000:.0f} ms")
    assert took[0] < EVENT_SECONDS


def test_an_event_of_every_pull_request_reaches_the_page_within_a_second(
    hub_pool: Any, owner: Connection, clock: FixedClock, core: str, page: Page
) -> None:
    """The repository leaves and joins the ones the hub merges in, and the App the executor writes with is refused and
    verified again: each changes the hold of all of them."""
    del core
    github = GitHub()
    app = provider(github, rsa.generate_private_key(public_exponent=65537, key_size=2048))
    app.verify()
    policy.set_hand_over(True, writable=lambda: frozenset((ORG,)) if app.ready() else frozenset())

    def refused() -> None:
        github.installation["suspended_at"] = "2026-12-19T00:00:00Z"
        with pytest.raises(DfxAppError):
            app.verify()

    def verified() -> None:
        github.installation["suspended_at"] = None
        app.verify()

    def listed(*entries: CoreRepo, names: tuple[str, ...] = ()) -> None:
        with owner.transaction():
            result = sync.write_list(owner, ORG, entries, {}, clock(), overview_names=names)
            sync._show(owner, ORG, result)
        sync._announce(result)

    took: dict[str, float] = {}

    def steps() -> None:
        assert every(hub_pool, NOTHING_HOLDS)
        took["refused"] = page.seconds(refused, lambda: every(hub_pool, held(NO_EXECUTOR)))
        took["not coordinated"] = page.seconds(lambda: listed(names=(NAME,)), lambda: every(hub_pool, NOTHING_HOLDS))
        took["coordinated"] = page.seconds(
            lambda: listed(CoreRepo(NAME, None, ())), lambda: every(hub_pool, held(NO_EXECUTOR))
        )
        took["verified"] = page.seconds(verified, lambda: every(hub_pool, NOTHING_HOLDS))

    during(hub_pool, clock, steps)
    print({name: f"{seconds * 1000:.0f} ms" for name, seconds in took.items()}, MANY, "pull requests")
    assert max(took.values()) < EVENT_SECONDS, took
