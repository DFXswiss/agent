"""The reconciliation in a job of its own beside the hub's reader (`agent_hub.pulls.reconciler`, ADR-4716 sections 2 and
4): together the two ask GitHub no more than the one reader did, on a real PostgreSQL with GitHub as a double."""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterator
from datetime import timedelta
from types import SimpleNamespace
from typing import Any
from uuid import UUID

import httpx
import psycopg
import pytest

from agent_hub import github_access
from agent_hub.pulls import reader, reconciler, told
from agent_hub.pulls.queue import DirtyQueue, Key
from agent_hub.pulls.reconciler import FOUND_WAIT_SECONDS, REACH_SECONDS, Reconciler
from tests.platform.hub.conftest import FIXED_NOW
from tests.platform.hub.pulls.test_pull_reader import DOCS_NAME, NAME, ORG, Scene, entries, frames, key, pool, scene

__all__ = ["entries", "frames", "key", "pool", "scene"]  # the neighbours' fixtures


class Two:
    """The hub's reader without the reconciliation and the job's beside it, with one clock, client and database."""

    def __init__(self, scene: Scene) -> None:
        self.scene = scene
        scene.reader.reconciles, scene.reader.beside = False, True
        self.job = Reconciler(
            scene.reader.app, queue=DirtyQueue(clock=scene.now), beside=True, found_wait=FOUND_WAIT_SECONDS
        )
        reconciler._STATE["reconciler"] = self.job
        reader._state["reader"] = scene.reader

    def both(self) -> None:
        """One second of the two jobs: the reconciliation first, which is the harder order, the reader after it."""
        reconciler.reconcile(self.scene.context)
        self.scene.run(0.5)
        self.scene.clock.advance(0.5)


@pytest.fixture
def two(scene: Scene) -> Iterator[Two]:
    told.TOLD.clear()
    try:
        yield Two(scene)
    finally:
        reconciler.reset()
        reader._state["reader"] = None
        told.TOLD.clear()


def change(scene: Scene, number: int, title: str, *, event: bool = True) -> None:
    """A pull request changes at GitHub, and its delivery queues the hub's read."""
    pull = scene.github.repos[NAME].pulls[number]
    pull.title, pull.updated = title, scene.clock().strftime("%Y-%m-%dT%H:%M:%SZ")
    if event:
        scene.reader.queue.enqueue(Key.pull(scene.repo().id, number), "pull_request")


@pytest.mark.parametrize("apart", [False, True])
def test_two_readers_ask_github_as_often_as_the_one_did(scene: Scene, apart: bool) -> None:
    """The same 75 seconds with one reader and with two: each repository is reconciled on its minute, and a change is
    read once, also one whose event and whose reconciliation come in the same second."""
    pair = Two(scene) if apart else None
    try:
        for second in range(75):
            if second == 30:
                change(scene, 12, "Changed between two reconciliations")
            if second == 60:
                change(scene, 11, "Changed with the reconciliation")
            if pair is None:
                scene.run(0)
                scene.clock.advance(1)
            else:
                pair.both()
    finally:
        reconciler.reset()
        reader._state["reader"] = None
    assert Counter(scene.operations()) == {"reconcile": 3, "pull": 5}
    assert scene.pull(12, "title") == ("Changed between two reconciliations",)
    assert scene.pull(11, "title") == ("Changed with the reconciliation",)
    [marked] = scene.one("SELECT reconciled_at FROM hub.core_repo WHERE full_name = %s", NAME)
    assert marked >= FIXED_NOW + timedelta(seconds=60)


def test_a_new_holder_goes_on_where_the_last_reconciliation_stood(two: Two) -> None:
    """ADR-4716 section 3: the process that takes the job over knows from the database when each repository was
    reconciled last, so each stays on its minute; one that is overdue is read at once."""
    scene = two.scene
    ages: list[float] = []

    def oldest() -> float:
        rows = [scene.one("SELECT reconciled_at FROM hub.core_repo WHERE full_name = %s", n) for n in (NAME, DOCS_NAME)]
        return max(float((scene.clock() - row[0]).total_seconds()) for row in rows)

    def taken_over() -> None:
        two.job = Reconciler(
            scene.reader.app, queue=DirtyQueue(clock=scene.now), beside=True, found_wait=FOUND_WAIT_SECONDS
        )
        reconciler._STATE["reconciler"] = two.job

    for _ in range(80):
        two.both()
    taken_over()
    count = len(scene.github.queries)
    two.both()
    assert "reconcile" not in scene.operations()[count:]  # neither is due yet
    for _ in range(80):
        two.both()
        ages.append(oldest())
    assert max(ages) <= 65
    scene.clock.advance(600)  # nobody ran the job
    taken_over()
    count = len(scene.github.queries)
    for _ in range(5):
        two.both()
    assert scene.operations()[count:].count("reconcile") == 2  # each at once, and not again before its minute


def test_a_change_without_an_event_is_read_by_the_reconciliation_and_announced(two: Two) -> None:
    for _ in range(5):
        two.both()
    told.TOLD.clear()
    change(two.scene, 12, "Nobody said it", event=False)
    two.scene.clock.advance(56)
    count = len(two.scene.github.queries)
    two.both()
    assert two.scene.operations()[count:] == ["reconcile"] * 2  # the found one waits for the read of its event
    two.both()
    two.both()
    assert two.scene.operations()[count:].count("pull") == 1
    assert two.scene.pull(12, "title") == ("Nobody said it",)
    assert (two.scene.repo().id, 12) in told.TOLD.known()


def test_an_event_the_reconciliation_answered_meanwhile_is_not_read_again(two: Two) -> None:
    """The hub's reader was busy: what the other one read after the event is done, and a pull request GitHub never
    listed is read."""
    scene = two.scene
    for _ in range(4):
        two.both()
    repo = scene.repo()
    change(scene, 12, "Read by the reconciliation")
    two.job.queue.enqueue(Key.pull(repo.id, 12), "reconcile")
    scene.clock.advance(3)
    count = len(scene.github.queries)
    reconciler.reconcile(scene.context)
    assert scene.operations()[count:] == ["pull"]
    scene.run(0.5)
    assert scene.operations()[count:] == ["pull"]
    assert scene.pull(12, "title") == ("Read by the reconciliation",)
    scene.reader.queue.enqueue(Key.pull(repo.id, 99), "pull_request")  # no row: nothing is answered
    scene.run()
    assert scene.operations()[count:] == ["pull", "pull"]


def test_only_the_later_of_two_readers_asks_again_for_a_merge_state(two: Two) -> None:
    """GitHub still computes when both have asked: the one that asked last goes on, the other's tries end."""
    scene = two.scene
    scene.github.repos[NAME].pulls[12].mergeable = "UNKNOWN"
    reconciler.reconcile(scene.context)
    scene.clock.advance(2)
    reconciler.reconcile(scene.context)  # reads the three it found
    asked = Key.pull(scene.repo().id, 12)
    assert set(two.job.retries) == {asked}
    scene.reader.queue.enqueue(asked, "comment")
    scene.run(1)
    assert set(scene.reader.retries) == {asked}
    count = len(scene.github.queries)
    scene.clock.advance(3)
    reconciler.reconcile(scene.context)  # its own try is due
    assert scene.operations()[count:] == []
    assert (two.job.retries, two.job.asked) == ({}, {})
    scene.github.repos[NAME].pulls[12].mergeable = "MERGEABLE"
    scene.run()
    assert scene.operations()[count:] == ["pull"]
    assert scene.pull(12, "mergeable, mergeable_current") == ("clean", True)
    assert (scene.reader.retries, scene.reader.asked) == ({}, {})


def test_an_answer_older_than_the_stored_one_writes_nothing(two: Two) -> None:
    """A read that began before the stored one ends after it: the row keeps the later answer."""
    scene = two.scene
    for _ in range(4):
        two.both()
    change(scene, 12, "The later answer", event=False)
    repo, later = scene.repo(), scene.clock()
    scene.reader.loop.run_until_complete(scene.reader.read_pull(scene.context, repo, 12, False))
    scene.github.repos[NAME].pulls[12].title = "The earlier answer"
    before = SimpleNamespace(**{**vars(scene.context), "clock": lambda: later - timedelta(seconds=1)})
    assert two.job.loop.run_until_complete(two.job.read_pull(before, repo, 12, True)) is False
    assert scene.pull(12, "title, read_at") == ("The later answer", later)


def test_a_hold_of_either_reader_stops_both_and_every_repository_follows_it_at_once(two: Two) -> None:
    """Both read under one guard. A refusal of GitHub ends the reconciliation's pass, no pass asks while it lasts, and
    then every repository is due."""
    scene = two.scene
    scene.github.answers.append(httpx.Response(429, headers={"retry-after": "30"}))
    assert reconciler.reconcile(scene.context) == set()
    assert (two.job.was_held, two.job.reconciling) == (True, {})
    count = len(scene.github.queries)
    scene.run(1)
    reconciler.reconcile(scene.context)
    assert scene.operations()[count:] == []
    scene.clock.advance(30)
    reconciler.reconcile(scene.context)
    assert scene.operations()[count:] == ["reconcile", "reconcile"]
    assert two.job.app is not None
    assert scene.reader.app is not None
    assert two.job.app.guard is scene.reader.app.guard


def test_without_a_client_the_job_reads_nothing(two: Two) -> None:
    two.job.app = None
    assert reconciler.reconcile(two.scene.context) == set()
    assert two.scene.github.queries == []


def test_the_mirror_process_takes_the_reached_repositories_from_the_database(
    two: Two, writer: psycopg.Connection[Any]
) -> None:
    """GitHub is asked for the list only without a kept answer or for one older than `REACH_SECONDS`; a newer kept
    answer replaces the earlier one, and only the repositories it names are read."""
    scene = two.scene
    asks: list[int] = []

    def ask() -> frozenset[str]:
        asks.append(1)
        return frozenset({NAME})

    two.job.scope = github_access.Scope(ORG, ask)
    two.job.kept_scope = True
    reconciler.reconcile(scene.context)
    assert (len(asks), scene.operations()) == (1, ["reconcile"])

    def keep(repos: list[str], age: float) -> None:
        with writer.transaction():
            writer.execute(
                "INSERT INTO hub.installation_reach (org_id, repos, read_at) VALUES (%s, %s, %s)"
                " ON CONFLICT (org_id) DO UPDATE SET repos = EXCLUDED.repos, read_at = EXCLUDED.read_at",
                (UUID(ORG), repos, scene.clock() - timedelta(seconds=age)),
            )

    keep([DOCS_NAME], 10)
    reconciler.reconcile(scene.context)
    assert two.job.scope.repos == {DOCS_NAME}
    reconciler.reconcile(scene.context)  # the same answer: taken once
    kept = two.job.kept_at
    keep([DOCS_NAME, NAME], 5)
    reconciler.reconcile(scene.context)
    assert two.job.scope.repos == {DOCS_NAME, NAME}
    assert two.job.kept_at != kept
    assert len(asks) == 1
    assert two.job._reach_read(scene.context, scene.clock() + timedelta(seconds=REACH_SECONDS)) is False
    two.job.kept_scope = False
    assert two.job._reach_read(scene.context, scene.clock()) is False


def test_the_job_makes_its_reader_once_and_waits_for_the_apps_key(monkeypatch: pytest.MonkeyPatch) -> None:
    """Without a client at first, as while the App's key has not arrived; each pass asks again, and the client it gets
    reads under the guard of the hub's reader."""
    made: list[Any] = [None]
    monkeypatch.setattr(reader, "app_of", lambda _config: made[0])
    monkeypatch.setattr(github_access, "scope_of", lambda _context: None)
    reader._state["reader"] = None
    reconciler.reset()
    context: Any = SimpleNamespace(config=SimpleNamespace(dfx_app=object()))
    try:
        reconciler.scope_kept(True)
        first = reconciler.reconciler_of(context)
        assert (first.app, first.kept_scope, first.beside, first.found_wait) == (None, True, True, FOUND_WAIT_SECONDS)
        assert reconciler.current() is first
        guard = object()
        monkeypatch.setitem(reader._state, "reader", SimpleNamespace(app=SimpleNamespace(guard=guard)))
        made[0] = SimpleNamespace(guard=object())
        assert reconciler.reconciler_of(context) is first
        assert first.app is not None
        assert first.app.guard is guard
    finally:
        reconciler.scope_kept(False)
        reconciler.reset()


def test_the_hub_s_reader_leaves_the_reconciliation_while_it_runs_apart(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(reader, "app_of", lambda _config: None)
    monkeypatch.setattr(github_access, "scope_of", lambda _context: None)
    reader._state["reader"] = None
    context: Any = SimpleNamespace(config=SimpleNamespace())
    try:
        reader.set_apart(True)
        found = reader.reader_of(context)
        assert (found.reconciles, found.beside) == (False, True)
        reader.set_apart(False)
        assert (found.reconciles, found.beside) == (True, False)
    finally:
        reader.set_apart(False)
        reader._state["reader"] = None
