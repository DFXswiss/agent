"""U-HUB-evaluation, KONZEPT E-105: the whole way from an event to the live frame `pulls`, on PostgreSQL with the
running loop of the job `evaluation.decide`. The writer commits and names the pull request, the job decides it and
stores its view, and the frame that makes an open page read it goes out - each within one second, measured with
`time.perf_counter` from before the event's commit to the first frame at which the stored row already says it. No
interval helps: the batch of the job is due once a minute.

Red before (Review 2 of #4664): only a review record began a pass, so what newly built facts say reached the page with
the job's next cycle, and no stored view sent a frame.
"""

from __future__ import annotations

import asyncio
import threading
import time
from collections.abc import Callable, Iterator
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass, field, replace
from datetime import timedelta
from typing import Any
from uuid import UUID

import httpx
import psycopg
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from psycopg.types.json import Jsonb
from psycopg_pool import ConnectionPool

from agent_hub.automerge import hubfacts
from agent_hub.evaluation import decide
from agent_hub.evaluation.jobs import JOBS
from agent_hub.features import RECORDS_DECIDE
from agent_hub.jobs.runner import JobRunner, no_offsets
from agent_hub.mergepolicy import tree
from agent_hub.pulls import frames, handoff, store, told
from agent_hub.pulls.github_app import AppCredentials, GitHubApp, GitHubAppError
from agent_hub.pulls.queue import DirtyQueue
from agent_hub.pulls.reader import Reader
from tests.platform.hub.conftest import FIXED_NOW, FixedClock
from tests.platform.hub.evaluation import test_decide_db as scene
from tests.platform.hub.mergepolicy.corpus import HEAD, NOW
from tests.platform.hub.pulls.github_double import FakePull, FakeRepo, GitHub
from tests.platform.hub.pulls.test_repo_revision_timing import _repo

Pool = ConnectionPool[psycopg.Connection[Any]]
Owner = psycopg.Connection[Any]
EVENT_SECONDS = 1.0
"""The bound of KONZEPT E-105, from the event to the pushed update."""
NUMBER = scene.OPEN_WITH_FACTS
READABLE = (
    "UPDATE hub.core_repo SET reader = 'ok', reader_reset_at = NULL, reconcile_seconds = 60, read_error = NULL"
    " WHERE id = %s"
)


@dataclass
class Page:
    """An open page: it reads the stored rows (`shown`) with every frame, and only then."""

    frames: int = 0
    shown: Callable[[], bool] | None = None
    at: list[float] = field(default_factory=list)

    def told(self) -> None:
        now = time.perf_counter()
        self.frames += 1
        if self.shown is not None and self.shown():
            self.shown = None
            self.at.append(now)

    def after(self, event: Callable[[], None], shown: Callable[[], bool]) -> float:
        """The moment of the first frame after `event` with which the page reads what `shown` waits for."""
        assert not shown(), "the page shows it already"
        self.at.clear()
        self.shown = shown
        event()
        until = time.perf_counter() + 10 * EVENT_SECONDS
        while not self.at:
            assert time.perf_counter() < until, "the change never reached the page"
            time.sleep(0.002)
        return self.at[0]

    def seconds(self, event: Callable[[], None], shown: Callable[[], bool]) -> float:
        started = time.perf_counter()
        return self.after(event, shown) - started


@pytest.fixture(autouse=True)
def fresh_memory(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.setattr(handoff, "QUEUE", DirtyQueue())

    def reset() -> None:
        decide._after[0], decide._OUTDATED[0], decide._BATCH_AT[0] = decide.FIRST, False, 0.0
        decide._BEGAN[0], decide._LOOKED[0] = -decide.SPACING_SECONDS, decide.NO_LOOK
        decide._ASKED.clear()
        decide._LEFT.clear()
        decide._LEFT_EVERY[0], decide._LOOK_AGAIN[0], decide._LEFT_AT[0] = False, False, float("inf")
        told.TOLD.clear()

    reset()
    yield
    reset()


@pytest.fixture
def page(monkeypatch: pytest.MonkeyPatch) -> Page:
    found, original = Page(), frames.send

    def send(orgs: Any) -> list[UUID]:
        sent = original(orgs)
        assert sent == [scene.ORG]
        found.told()
        return sent

    monkeypatch.setattr(frames, "send", send)
    return found


def during(pool: Pool, clock: Any, steps: Callable[[], None]) -> None:
    """`steps` on a thread of its own while the job's loop runs, after its first pass."""
    jobs = [replace(job, initial_delay_seconds=0) for job in JOBS]

    async def run() -> None:
        context = scene._context(pool, clock, *scene.ALL_ON, RECORDS_DECIDE)
        runner = JobRunner(jobs, context, workers=1, start_offsets=no_offsets)
        runner.start()
        try:
            async with asyncio.timeout(20):
                while decide._BATCH_AT[0] == 0.0:
                    await asyncio.sleep(0.01)
            await asyncio.to_thread(steps)
        finally:
            await runner.stop()

    asyncio.run(run())


def test_every_event_is_pushed_within_a_second_and_a_decision_that_says_the_same_sends_nothing(
    owner: Owner, hub_pool: Pool, page: Page
) -> None:
    repo, clock = scene._seed(owner), FixedClock(NOW)
    key = (repo, NUMBER)

    def view() -> tuple[Any, ...]:
        """The verdict, whether the facts are read again, the approvals, the entry of Review 1 and the time of the
        decision."""
        row = owner.execute(
            "SELECT verdict, (shown_rules -> 'refreshing')::boolean, shown_rules -> 'approvals',"
            " shown_rules -> 'reviews' -> 'review1', assessed_at FROM hub.core_pull_decision"
            " WHERE repo_id = %s AND number = %s",
            key,
        ).fetchone()
        assert row is not None
        return tuple(row)

    def built(approvals: int) -> None:
        """A build of the facts was kept (`hubfacts._build_one`)."""
        at = clock.advance(1)
        owner.execute(
            "UPDATE hub.core_pull_facts SET facts = facts || %s, failure = NULL, built_at = %s, source_read_at = %s"
            " WHERE repo_id = %s AND number = %s",
            (Jsonb({"approvals": approvals}), at, at, *key),
        )
        hubfacts._decide_again(key)

    def changed() -> None:
        """A delivery changed the pull request or a check of it."""
        owner.execute(
            "UPDATE hub.core_pull SET changed_at = %s WHERE repo_id = %s AND number = %s", (clock.advance(1), *key)
        )
        told.announce([key])

    def throttled() -> None:
        owner.execute(scene.THROTTLED, (repo,))
        told.outdated()

    def readable() -> None:
        owner.execute(READABLE, (repo,))
        told.outdated()

    def state(value: str) -> None:
        closed = clock.advance(1) if value == "closed" else None
        owner.execute(
            "UPDATE hub.core_pull SET state = %s, closed_at = %s WHERE repo_id = %s AND number = %s",
            (value, closed, *key),
        )
        told.announce([key])

    took: dict[str, float] = {}

    def steps() -> None:
        assert view()[1] is False
        took["facts built"] = page.seconds(lambda: built(3), lambda: view()[1:3] == (False, 3))
        took["changed"] = page.seconds(changed, lambda: view()[1] is True)
        took["built again"] = page.seconds(lambda: built(4), lambda: view()[1:3] == (False, 4))
        took["throttled"] = page.seconds(throttled, lambda: view()[1] is True)
        took["readable"] = page.seconds(readable, lambda: view()[1] is False)
        blocked = [tree.OPEN, "review_blocked"]
        took["reviewed"] = page.seconds(lambda: scene._recorded(owner, repo, 1, 1), lambda: view()[3] == blocked)
        took["closed"] = page.seconds(lambda: state("closed"), lambda: view()[0] == "ended")
        took["reopened"] = page.seconds(lambda: state("open"), lambda: view()[0] != "ended")
        time.sleep(EVENT_SECONDS)
        before, decided_at = page.frames, view()[4]
        clock.advance(1)
        decide.again(*key)
        time.sleep(EVENT_SECONDS)
        assert view()[4] > decided_at, "the job decided it once more"
        assert page.frames == before, "the same decision again tells nobody"

    during(hub_pool, clock, steps)
    print({name: f"{seconds * 1000:.0f} ms" for name, seconds in took.items()})
    assert max(took.values()) < EVENT_SECONDS, took


def test_a_repository_that_can_be_read_again_or_not_turns_all_its_views_within_a_second(
    owner: Owner, hub_pool: Pool, page: Page
) -> None:
    """One event that changes many pull requests, more than one batch of the job."""
    repo, clock = scene._many(owner, hub_pool), FixedClock(NOW)
    clock.advance(1)
    owner.execute("UPDATE hub.core_pull_decision SET repo_revision = %s", (scene._repo_revision(owner, repo),))
    took: dict[str, float] = {}

    def steps() -> None:
        for name, statement, wanted in (("throttled", scene.THROTTLED, True), ("readable", READABLE, False)):

            def event(statement: Any = statement) -> None:
                owner.execute(statement, (repo,))
                told.outdated()

            def turned(wanted: bool = wanted) -> bool:
                return set(scene._marks(owner).values()) == {wanted}

            took[name] = page.seconds(event, turned)

    during(hub_pool, clock, steps)
    print({name: f"{seconds * 1000:.0f} ms" for name, seconds in took.items()}, len(scene._marks(owner)), "views")
    assert max(took.values()) < EVENT_SECONDS, took


def test_a_view_that_ages_is_pushed_at_its_time_without_an_event(owner: Owner, hub_pool: Pool, page: Page) -> None:
    """The age of facts has no event but the time itself: the loop waits until it and no longer (`jobs.next_pass`)."""
    scene._seed(owner)
    ahead = 2.0
    began, base = time.perf_counter(), NOW + timedelta(seconds=hubfacts.MAX_AGE_S - 60 - ahead)
    ages_at = began + ahead  # the facts of the scene were built a minute before `NOW`
    late: list[float] = []

    def running() -> Any:
        return base + timedelta(seconds=time.perf_counter() - began)

    def steps() -> None:
        late.append(page.after(lambda: None, lambda: scene._marks(owner) == {NUMBER: True}) - ages_at)

    during(hub_pool, running, steps)
    print(f"aged: {late[0] * 1000:.0f} ms after its time")
    assert 0 <= late[0] < EVENT_SECONDS


def test_a_view_that_ages_while_a_pass_runs_is_pushed_within_a_second_too(
    owner: Owner, hub_pool: Pool, page: Page, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 1 of #4848. Red before: the pass that ran at that time asked only for views that age after its end, so
    this one waited for the batch, up to a minute."""
    repo = scene._seed(owner)
    ahead, other, decides = 3.0, scene.OPEN_WITHOUT, decide.decide_switched
    began, base = time.perf_counter(), NOW + timedelta(seconds=hubfacts.MAX_AGE_S - 60 - ahead)
    ages_at = began + ahead
    found: list[float] = []

    def slow(connection: Any, repo_id: UUID, number: int, *more: Any, **named: Any) -> str:
        """The decision of `other` takes long: here over the time at which the view of `NUMBER` ages."""
        if number == other:
            time.sleep(0.45)
        return decides(connection, repo_id, number, *more, **named)

    def running() -> Any:
        return base + timedelta(seconds=time.perf_counter() - began)

    def steps() -> None:
        ahead_of_it = ages_at - 0.2 - time.perf_counter()
        assert ahead_of_it > 0, "the first pass took too long for this test"
        time.sleep(ahead_of_it)
        found.append(page.after(lambda: decide.again(repo, other), lambda: scene._marks(owner) == {NUMBER: True}))

    monkeypatch.setattr(decide, "decide_switched", slow)
    during(hub_pool, running, steps)
    print(f"aged during a pass: {(found[0] - ages_at) * 1000:.0f} ms after its time")
    assert 0 <= found[0] - ages_at < EVENT_SECONDS


def test_a_view_that_ages_right_after_a_look_is_pushed_within_a_second_of_two_long_decisions(
    owner: Owner, hub_pool: Pool, page: Page, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 2 of #5145: the view ages 50 ms after the look a pass begins with, and two decisions of 450 ms follow.
    Red before: neither looked again and the spacing came on top, so the frame followed 1.10 s after that time."""
    repo = scene._seed(owner)
    ahead, others, decides = 3.0, (scene.OPEN_WITHOUT, scene.CLOSED), decide.decide_switched
    began, base = time.perf_counter(), NOW + timedelta(seconds=hubfacts.MAX_AGE_S - 60 - ahead)
    ages_at = began + ahead
    found: list[float] = []

    def slow(connection: Any, repo_id: UUID, number: int, *more: Any, **named: Any) -> str:
        if number in others:
            time.sleep(0.45)
        return decides(connection, repo_id, number, *more, **named)

    def running() -> Any:
        return base + timedelta(seconds=time.perf_counter() - began)

    def both() -> None:
        """One pass takes both names: the first is kept without a wake."""
        decide._ASKED[(repo, others[1])] = None
        decide.again(repo, others[0])

    def steps() -> None:
        ahead_of_it = ages_at - 0.05 - time.perf_counter()
        assert ahead_of_it > 0, "the first pass took too long for this test"
        time.sleep(ahead_of_it)
        found.append(page.after(both, lambda: scene._marks(owner) == {NUMBER: True}))

    monkeypatch.setattr(decide, "decide_switched", slow)
    during(hub_pool, running, steps)
    print(f"aged right after a look: {(found[0] - ages_at) * 1000:.0f} ms after its time")
    assert 0 <= found[0] - ages_at < EVENT_SECONDS


def test_a_view_that_ages_while_the_next_expiry_is_read_is_pushed_within_a_second(
    owner: Owner, hub_pool: Pool, page: Page, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 2 of #5302: the statement that reads the next expiry takes 380 ms, and the view ages while it runs
    before a decision of 450 ms. Red before: the pass compared the expiry with the clock from before the statement, so
    the view waited for that decision and for the same statement after it, over a second."""
    repo = scene._seed(owner)
    takes, decides = {scene.OPEN_WITHOUT: 0.15, scene.CLOSED: 0.45}, decide.decide_switched
    ahead, before = 4.0, 0.25
    began, base = time.perf_counter(), NOW + timedelta(seconds=hubfacts.MAX_AGE_S - 60 - ahead)
    ages_at = began + ahead
    found: list[float] = []

    def slow(connection: Any, repo_id: UUID, number: int, *more: Any, **named: Any) -> str:
        time.sleep(takes.get(number, 0.0))
        return decides(connection, repo_id, number, *more, **named)

    def running() -> Any:
        return base + timedelta(seconds=time.perf_counter() - began)

    def both() -> None:
        """One pass takes both names, `OPEN_WITHOUT` first: the other is kept without a wake."""
        decide._ASKED[(repo, scene.CLOSED)] = None
        decide.again(repo, scene.OPEN_WITHOUT)

    def steps() -> None:
        ahead_of_it = ages_at - before - time.perf_counter()
        assert ahead_of_it > 0, "the first pass took too long for this test"
        time.sleep(ahead_of_it)
        found.append(page.after(both, lambda: scene._marks(owner) == {NUMBER: True}))

    waited = "WITH waited AS MATERIALIZED (SELECT pg_sleep(0.38)) SELECT n.* FROM waited, ("
    monkeypatch.setattr(decide, "_NEXT_BUILT", waited + decide._NEXT_BUILT + ") n")
    monkeypatch.setattr(decide, "decide_switched", slow)
    during(hub_pool, running, steps)
    print(f"aged during the read of the expiry: {(found[0] - ages_at) * 1000:.0f} ms after its time")
    assert 0 <= found[0] - ages_at < EVENT_SECONDS


def test_a_cleared_read_failure_is_pushed_while_the_next_page_of_the_reconciliation_still_waits(
    owner: Owner, hub_pool: Pool, page: Page, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 2 of #4848: the first page commits what makes the facts of a repository decide again. Red before: the job
    was woken only after the whole reconciliation, and never when GitHub refused a later page."""
    name, clock = scene.APP.name.lower(), FixedClock(NOW)
    row = _repo(scene._seed(owner), org_id=scene.ORG, full_name=name)
    pulls = {number: FakePull(number, HEAD) for number in (NUMBER, scene.OPEN_WITHOUT)}
    github = GitHub({name: FakeRepo(default_branch="develop", pulls=pulls)}, page=1)
    answers, asked, go_on = github._reconcile, threading.Event(), threading.Event()

    def paged(repo: FakeRepo, variables: dict[str, Any]) -> dict[str, Any]:
        if variables.get("cursor") is not None:
            asked.set()
            assert go_on.wait(20)
            raise httpx.ConnectError("the later page never comes")
        return answers(repo, variables)

    monkeypatch.setattr(github, "_reconcile", paged)
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    # the double's tokens and rate windows are of the day of `FIXED_NOW`
    app = GitHubApp(
        AppCredentials(app_id=42, installation_id=77, key=key),
        transport=github.transport(),
        clock=FIXED_NOW.timestamp,
        api_url="https://api.github.test",
    )
    reads = Reader(app, queue=DirtyQueue())
    context = scene._context(hub_pool, clock)
    took: list[float] = []

    def failed() -> None:
        store.set_read_failure(owner, row, store.Failure("unavailable", 503, None, 0, clock()), clock())
        told.outdated()

    def steps() -> None:
        clock.advance(1)
        page.seconds(failed, lambda: scene._marks(owner) == {NUMBER: True})
        clock.advance(1)
        with ThreadPoolExecutor(1) as alone:
            reading: list[Future[Any]] = []

            def reconcile() -> None:
                reading.append(alone.submit(reads.loop.run_until_complete, reads.reconcile(context, row, clock())))

            try:
                took.append(page.seconds(reconcile, lambda: scene._marks(owner) == {NUMBER: False}))
                assert asked.wait(20), "the second page is asked"
                assert not reading[0].done(), "and nothing answered it when the page was told"
            finally:
                go_on.set()
            with pytest.raises(GitHubAppError):
                reading[0].result(20)

    during(hub_pool, clock, steps)
    print(f"cleared with the first page: {took[0] * 1000:.0f} ms")
    assert took[0] < EVENT_SECONDS


def test_a_repository_whose_failed_read_was_followed_by_a_good_one_counts_as_changed(owner: Owner) -> None:
    """`store.write_repo` clears the failed read. Red before: it said that nothing changed, so neither the job nor the
    pages heard that the facts of the repository decide again."""
    row = _repo(scene._seed(owner))

    def changed() -> bool:
        written = store.write_repo(
            owner, row, github_id=4242, private=False, default_branch="develop", open_issues=7, one_review_authors=(),
            now=NOW,
        )  # fmt: skip
        return written[0]

    changed()
    assert changed() is False
    store.set_read_failure(owner, row, store.Failure("unavailable", 503, None, 0, NOW), NOW)
    assert changed() is True
    assert changed() is False
