"""U-HUB-automerge through the hub's real entry points: the line of a core repository's default branch, which a merge
owner's head proof counts against, kept by the hand-off of GitHub's push deliveries (`handoff.hand_off_safely`, with
`repository.pushed_at` in the payload or without it) and by the reader's reconciliation against the GitHub double
(`reader.Reader.run`: the mark before the answer, the tip and `pushedAt` from the page, the lock, `decide_again`;
ADR-695 addendum of 2026-12-29, Review 2 of #4414, Review 1 of #4440).

- finding 1 of #4414 in its exact order: the branch goes from A to B, is forced back to A, and a delayed delivery C->B
  arrives; a proof measured against B never counts again, and the reads that find A begin the line there by themselves;
- finding 1 of Review 1 of #4440 in its exact order: the late A->B after the forced B->A, and a replica's stale
  answer B;
- finding 2 of Review 1 of #4440 in its exact order: GitHub's clock 30 s ahead, the read right after the forced push,
  then the late A->B whose payload was built late and names a later push to another branch as `pushed_at`;
- two sessions contend for the repository's lock (`heads.lock`): the deliveries and the reads of one repository, each
  wait measured.

The first three run unchanged against the code before each repair (a copy of develop at #4414's merge and of #4440 at
62c40e15), where each fails with its message."""

from __future__ import annotations

import threading
import time
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

import psycopg
import pytest

from agent_doubles.github import webhooks as gh
from agent_doubles.github.repos import Repo
from agent_hub.automerge import heads
from agent_hub.pulls import handoff
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.pulls.github_double import FakeBranch, FakeRepo, GitHub
from tests.platform.hub.pulls.test_pull_reader import NAME, Scene, entries, frames, key, pool

__all__ = ["entries", "frames", "key", "pool"]  # the neighbours' fixtures

A, B, C = "a1" * 20, "b2" * 20, "c3" * 20
"""Heads of the default branch `develop` in the order of finding 1."""
OWNED = "d4" * 20
"""The present head of the owner's branch, whose push was measured against a head of `develop`."""
SENDER = Repo("DFXswiss", "Invented-Core", 4242, 70, "Organization", False, "develop", None, 0)
"""The repository as GitHub's push delivery names it."""
NO_TIME = object()
"""A delivery whose payload names no `repository.pushed_at`."""


def github(tip: str) -> GitHub:
    """GitHub with the core repository, whose default branch `develop` is at `tip`."""
    double = GitHub()
    double.repos[NAME] = FakeRepo(default_branch="develop", branches={"develop": FakeBranch(tip)})
    double.repos["dfxswiss/invented-docs"] = FakeRepo(default_branch="main", guard=None)
    return double


def now(scene: Scene) -> int:
    """GitHub's time of a push made now (epoch seconds), by a clock that agrees with the hub's."""
    return int(scene.clock().timestamp())


def at(scene: Scene, tip: str, pushed: int | None = None) -> None:
    """GitHub's `develop` is at `tip` now, and the repository's newest push is at `pushed` (None: not named)."""
    repo = scene.github.repos[NAME]
    repo.branches["develop"] = FakeBranch(tip)
    repo.pushed_at = None if pushed is None else datetime.fromtimestamp(pushed, UTC)


def delivered(scene: Scene, seq: int, before: str, after: str, *, forced: bool, pushed: object) -> None:
    """GitHub's delivery of a push to `develop`, handed off as the relay does it, in a transaction of its own, and the
    reads it queues after the commit (`handoff.enqueue`: the read of the branch, which the reader's next pass takes);
    `pushed` its `repository.pushed_at` (`NO_TIME`: the payload names none)."""
    when = pushed if isinstance(pushed, int) else now(scene)
    payload: dict[str, Any] = {**gh.push(SENDER, "refs/heads/develop", before, after, when), "forced": forced}
    repository = {name: value for name, value in payload["repository"].items() if name != "pushed_at"}
    payload["repository"] = repository if pushed is NO_TIME else {**repository, "pushed_at": pushed}
    with scene.writer.transaction():
        reads = handoff.hand_off_safely(scene.writer, "push", payload, seq, scene.clock())
    handoff.enqueue(reads, scene.reader.queue, clock=scene.now)


def proof(scene: Scene, base: str, owned: str = OWNED) -> Any:
    """The tasks `hub.core_head_chain` names for the owner's head `owned` whose push was measured against `base` of
    `develop`; None when it proves nothing."""
    repo = scene.repo().id
    org = scene.one("SELECT org_id FROM hub.core_repo WHERE id = %s", repo)[0]
    with scene.writer.transaction():
        scene.writer.execute(
            "INSERT INTO hub.core_head_write (operation_id, org_id, task_id, repo_id, branch, head_sha, created,"
            " boundaries, base_sha, at) VALUES (%s, %s, %s, %s, 'feature', %s, true, '{}', %s, %s)",
            (uuid4(), org, uuid4(), repo, owned, base, scene.clock() + timedelta(seconds=1)),
        )
    return scene.one("SELECT hub.core_head_chain(%s, 'feature', %s)", repo, owned)[0]


def newest(scene: Scene) -> Any:
    return scene.one(
        "SELECT id, sha, line, read, stamp FROM hub.core_default_head WHERE repo_id = %s ORDER BY id DESC LIMIT 1",
        scene.repo().id,
    )


def test_finding_1_through_the_hand_off_and_the_reader(
    writer: psycopg.Connection[Any], pool: Any, key: Any, frames: Any
) -> None:
    """Review 2 of #4414, finding 1 (HIGH), through the real entry points: on develop's code of #4414 the delayed
    delivery C->B began a line at B, so the owner's proof measured against B counted again although GitHub's branch no
    longer has B. Now the forced push and the delivery out of order leave the line in doubt, and the reader's
    reconciliations, which find A, begin it at A: B stays off the line, a proof measured against A counts."""
    scene = Scene(writer, pool, key, github(A))
    scene.run(301)  # the reconciliations find develop at A (and name it as the default branch)
    scene.run(301)
    delivered(scene, 1, "0" * 39 + "1", A, forced=False, pushed=now(scene))
    scene.clock.advance(60)
    older = now(scene)
    delivered(scene, 2, A, B, forced=False, pushed=older)
    at(scene, B)
    scene.clock.advance(60)
    delivered(scene, 3, B, A, forced=True, pushed=now(scene))  # forced back to A
    at(scene, A)
    scene.clock.advance(60)
    delivered(scene, 4, C, B, forced=False, pushed=older - 30)  # the delayed delivery of an older push
    assert proof(scene, B) is None, "a proof measured against B, which GitHub's develop no longer has, counts"
    scene.run(301)
    scene.run(301)
    assert proof(scene, B) is None
    assert proof(scene, A) is not None, "the reads that found A did not begin the line again"


def test_review_1_of_4440_finding_1_a_stale_answer_after_a_late_delivery(
    writer: psycopg.Connection[Any], pool: Any, key: Any, frames: Any
) -> None:
    """Review 1 of #4440, finding 1 (merge blocker), its exact order through the real entry points: A->B pushed at t0,
    its delivery delayed; B->A forced at t1 and delivered; the late A->B arrives with `pushed_at` t0, older than the
    stamp; the read gets a replica's stale answer B. On 62c40e15 the late delivery wrote B as the newest row's head and
    the stale answer began a line at B, so a proof measured against B counted. Now the late delivery names no head."""
    scene = Scene(writer, pool, key, github(A))
    scene.run(301)
    scene.run(301)  # the line begins at A
    t0 = now(scene)
    at(scene, B)  # A->B pushed, its delivery delayed
    scene.clock.advance(60)
    delivered(scene, 3, B, A, forced=True, pushed=now(scene))  # forced back to A, delivered at once
    delivered(scene, 2, A, B, forced=False, pushed=t0)  # the late delivery of A->B
    at(scene, B)  # a replica's stale answer
    scene.run(301)
    assert proof(scene, B) is None, "a stale answer confirmed B from a delivery known to be out of order"
    at(scene, A)
    scene.run(301)
    scene.run(301)
    assert proof(scene, B) is None
    assert proof(scene, A) is not None, "the reads that found A did not begin the line again"


def test_review_1_of_4440_finding_2_github_s_clock_ahead_and_a_late_delivery(
    writer: psycopg.Connection[Any], pool: Any, key: Any, frames: Any
) -> None:
    """Review 1 of #4440, finding 2 (merge blocker), its exact order through the real entry points: GitHub's clock is
    30 s ahead of the hub's; A->B is pushed and its delivery delayed; B->A is forced and delivered at once, and the read
    it queues runs seconds later; then the late A->B arrives, its payload built after a later push to another branch,
    whose time it names as `pushed_at`. On 62c40e15 the read began a line at A with a stamp older than that time, so
    the late delivery continued the line to the foreign B. Now no read decides within the minute after the newest row,
    and a delivery never makes a head count: the time of a payload orders nothing that a read must confirm."""
    scene = Scene(writer, pool, key, github(A))
    scene.run(301)
    scene.run(301)  # the line begins at A
    skew = 30
    pushed = now(scene) + skew
    at(scene, B, pushed)  # A->B pushed, its delivery delayed
    scene.clock.advance(2)
    delivered(scene, 3, B, A, forced=True, pushed=pushed + 2)  # forced back to A, delivered at once
    at(scene, A, pushed + 2)
    scene.run(5)  # the read the delivery queued
    later = pushed + 60  # the time of a later push to another branch, when the late payload was built
    delivered(scene, 2, A, B, forced=False, pushed=later)  # the late delivery of A->B
    assert proof(scene, B) is None, "a late delivery with GitHub's clock ahead extended the line to the foreign B"
    scene.run(301)
    scene.run(301)
    assert proof(scene, B) is None
    assert proof(scene, A) is not None, "the reads that found A did not begin the line again"


def test_review_1_of_4440_at_6339649d_pushes_five_seconds_apart_count_with_their_own_reads(
    writer: psycopg.Connection[Any], pool: Any, key: Any, frames: Any
) -> None:
    """Review 1 of #4440 at 6339649d, merge blocker, through the real entry points: twelve pushes to `develop` five
    seconds apart, each handed off as the relay does it, and the read its delivery queues, which the reader takes
    seconds later. On 6339649d every push was a new row and a read had to begin a minute after the newest one, so no
    head of the train counted while it lasted. Now each head counts with the read its own push queued, and a proof
    measured against it counts at once."""
    scene = Scene(writer, pool, key, github(A))
    scene.run(301)
    scene.run(301)  # the line begins at A
    last = A
    for number in range(1, 13):
        scene.clock.advance(3)
        head = format(number, "040x")
        at(scene, head, now(scene))
        delivered(scene, 10 + number, last, head, forced=False, pushed=now(scene))
        scene.run(2)  # the read the delivery queued
        owned = format(0xD000 + number, "040x")
        assert proof(scene, head, owned) is not None, f"push {number}: its head did not count with its own read"
        last = head


@pytest.mark.parametrize("named", [True, False])
def test_a_push_through_the_hand_off_with_and_without_its_time(
    writer: psycopg.Connection[Any], pool: Any, key: Any, frames: Any, named: bool
) -> None:
    """Review 1 of #4440, item 4: `handoff._push` takes `repository.pushed_at` from the payload. A plain push from the
    line's head with its time keeps the line, its head waiting, and the next reconciliation that finds it counts it;
    one without a time cannot be ordered: it ends the line and names no head, and the reads begin a line at B."""
    scene = Scene(writer, pool, key, github(A))
    at(scene, A, now(scene))
    scene.run(301)
    scene.run(301)  # the line begins at A
    assert newest(scene)[4] == now(scene) - 602  # the read's stamp is GitHub's `pushedAt` of the same answer
    scene.clock.advance(60)
    delivered(scene, 2, A, B, forced=False, pushed=now(scene) if named else NO_TIME)
    at(scene, B, now(scene))
    row = newest(scene)
    assert (row[1], row[2] is not None, row[3]) == ((B, True, False) if named else (None, False, False))
    assert (proof(scene, A) is not None) is named
    scene.run(301)
    if not named:
        assert proof(scene, B) is None  # the first read names B, the second begins the line there
        scene.run(301)
    assert proof(scene, B) is not None


def test_a_read_decides_nothing_a_delivery_overtook_and_decides_again_once(
    writer: psycopg.Connection[Any], pool: Any, key: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 1 of #4440, item 4, `Reader.reconcile`: the read keeps the newest row before it asks GitHub (`mark`) and
    decides under the repository's lock only while that row is still the newest; a delivery that commits while GitHub
    answers makes the read decide nothing. A read that adds a head has auto-merge decide again once."""
    scene = Scene(writer, pool, key, github(A))
    again: list[UUID] = []
    monkeypatch.setattr(heads, "decide_again", again.append)
    scene.run(301)  # the first read names A
    assert again == []
    scene.run(301)  # the second begins the line
    assert again == [scene.repo().id]
    original = scene.github._reconcile
    core = scene.github.repos[NAME]
    sent: list[bool] = []

    def overtaken(repo: FakeRepo, variables: dict[str, Any]) -> dict[str, Any]:
        if repo is core and variables.get("first") and not sent:
            sent.append(True)
            payload = {**gh.push(SENDER, "refs/heads/develop", A, C, now(scene)), "forced": True}
            payload["repository"] = {**payload["repository"], "pushed_at": now(scene)}
            with pool.connection() as connection, connection.transaction():
                handoff.hand_off_safely(connection, "push", payload, 9, scene.clock())
        return original(repo, variables)

    monkeypatch.setattr(scene.github, "_reconcile", overtaken)
    scene.run(301)  # GitHub still answers A; the forced push to C committed meanwhile
    monkeypatch.setattr(scene.github, "_reconcile", original)
    assert sent == [True]
    row = newest(scene)
    assert (row[1], row[2], row[3]) == (C, None, False), "the read decided beside a delivery that overtook it"
    assert proof(scene, A) is None
    assert again == [scene.repo().id]


def waits(record: list[float], call: Callable[[], object]) -> None:
    started = time.perf_counter()
    call()
    record.append(time.perf_counter() - started)


def test_two_sessions_contend_for_the_lock_of_one_repository(
    writer: psycopg.Connection[Any], pool: Any, key: Any, migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 2 of #4414, finding 4: the hand-off of 200 deliveries of `develop` and 200 confirmations of a read run at
    once in two sessions and take the repository's lock in turn. Each wait is measured: the read's lock statement and
    the delivery's whole `heads.default_pushed` (its lock, its newest row and its insert); the longest are printed."""
    scene = Scene(writer, pool, key, github(A))
    scene.run(301)
    scene.run(301)  # the line begins at A
    repo: UUID = scene.repo().id
    read_waits: list[float] = []
    delivery_waits: list[float] = []
    original = heads.default_pushed

    def timed(*args: Any, **kwargs: Any) -> None:
        waits(delivery_waits, lambda: original(*args, **kwargs))

    monkeypatch.setattr(heads, "default_pushed", timed)
    failures: list[BaseException] = []

    def deliveries() -> None:
        try:
            with migrated_db.connect(migrated_db.writer_role, autocommit=True) as connection:
                last, start = A, int(scene.clock().timestamp()) + 60
                for number in range(1, 201):
                    after = format(number, "040x")
                    payload: dict[str, Any] = {
                        **gh.push(SENDER, "refs/heads/develop", last, after, start + number),
                        "forced": False,
                    }
                    payload["repository"] = {**payload["repository"], "pushed_at": start + number}
                    with connection.transaction():
                        handoff.hand_off_safely(connection, "push", payload, 100 + number, scene.clock())
                    last = after
        except BaseException as error:  # reported by the test below
            failures.append(error)

    def reads() -> None:
        try:
            with migrated_db.connect(migrated_db.writer_role, autocommit=True) as connection:
                for _ in range(200):
                    with connection.transaction():
                        waits(read_waits, lambda: heads.lock(connection, repo))
                        kept = heads.newest(connection, repo)
                        mark = None if kept is None else kept.id
                        tip = None if kept is None else kept.sha
                        started = scene.clock() + timedelta(seconds=heads.STALE_S + 1)
                        heads.confirm_default(connection, repo, branch="develop", tip=tip, mark=mark, started=started)
        except BaseException as error:  # reported by the test below
            failures.append(error)

    threads = [threading.Thread(target=deliveries), threading.Thread(target=reads)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=300)
    assert failures == []
    assert len(read_waits) == 200
    assert len(delivery_waits) == 200
    print(
        "lock wait ms max/median: read",
        round(max(read_waits) * 1000, 3),
        round(sorted(read_waits)[100] * 1000, 3),
        "delivery default_pushed",
        round(max(delivery_waits) * 1000, 3),
        round(sorted(delivery_waits)[100] * 1000, 3),
    )
