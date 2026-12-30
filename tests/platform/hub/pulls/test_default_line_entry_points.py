"""U-HUB-automerge through the hub's real entry points: GitHub's answer of a core repository's default branch, against
which a merge owner's head proof counts (ADR-695 addendum of 2026-12-30, Review 2 of #4440). The reader's
reconciliation asks it in the first page it reads anyway (`reader.Reader.run` against the GitHub double:
`defaultBranchRef { name target compare }`, `heads.answered`), and the hand-off of GitHub's push deliveries keeps what
may void it (`handoff.hand_off_safely`, `heads.doubted`).

- finding 1 of #4414 and of Review 1 of #4440 in their exact orders: A->B, forced back to A, the late A->B or C->B and
  a replica's stale answer; a proof measured against B never counts while GitHub's branch does not contain B;
- finding 3 of Review 2 of #4440: the repository created again under its name with another GitHub ID;
- finding 4 of Review 2 of #4440: the default branch renamed to a branch the hub does not list;
- finding 5 of Review 2 of #4440: pushes every five seconds and answers six seconds behind;
- a delivery that commits while GitHub answers voids that read, and the next one alone gives the proof back;
- the hand-off and the reader of one repository in two sessions at once: no deadlock, each wait measured.

`heads.wanted` (the heads the proofs of the open pull requests rest on, by the owners' rows) is replaced by the heads a
test names; its statement is tested in `tests/platform/hub/automerge/test_default_line.py`. Each finding test fails on
the code of #4440, which asked no tip of an unlisted branch, kept a line from deliveries and took any push as a step."""

from __future__ import annotations

import threading
import time
from collections.abc import Callable, Iterator
from datetime import datetime, timedelta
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
ASKED: list[str] = []
"""The heads the reader asks GitHub about in the test (`heads.wanted`)."""


@pytest.fixture(autouse=True)
def asked(monkeypatch: pytest.MonkeyPatch) -> Iterator[list[str]]:
    """The reader asks GitHub about the heads of `ASKED`."""
    ASKED[:] = [A, B, C]
    monkeypatch.setattr(heads, "wanted", lambda connection, repo: list(ASKED))
    yield ASKED
    ASKED.clear()


def github(tip: str, *contained: str, branch: str = "develop") -> GitHub:
    """GitHub with the core repository, whose default branch `branch` is at `tip` and contains `contained`."""
    double = GitHub()
    double.repos[NAME] = FakeRepo(
        default_branch=branch, branches={branch: FakeBranch(tip)}, default_tip=tip, contained=set(contained)
    )
    double.repos["dfxswiss/invented-docs"] = FakeRepo(default_branch="main", guard=None)
    return double


def at(scene: Scene, tip: str, *contained: str) -> None:
    """GitHub's `develop` is at `tip` now and contains `contained` besides it."""
    repo = scene.github.repos[NAME]
    repo.branches[str(repo.default_branch)] = FakeBranch(tip)
    repo.default_tip, repo.contained = tip, set(contained)


def delivered(
    scene: Scene, seq: int, before: str | None, after: str | None, *, forced: bool, sender: Repo = SENDER
) -> None:
    """GitHub's delivery of a push to `develop`, handed off as the relay does it, in a transaction of its own, and the
    reads it queues after the commit (`handoff.enqueue`); None names the all-zero head (created or deleted)."""
    zero = "0" * 40
    payload: dict[str, Any] = {
        **gh.push(sender, "refs/heads/develop", before or zero, after or zero, int(scene.now())),
        "forced": forced,
    }
    with scene.writer.transaction():
        reads = handoff.hand_off_safely(scene.writer, "push", payload, seq, scene.clock())
    handoff.enqueue(reads, scene.reader.queue, clock=scene.now)


def proof(scene: Scene, base: str, owned: str = OWNED) -> Any:
    """The tasks `hub.core_head_chain` names for the owner's head `owned` whose push was measured against `base` of
    the default branch; None when it proves nothing."""
    repo = scene.repo().id
    org = scene.one("SELECT org_id FROM hub.core_repo WHERE id = %s", repo)[0]
    with scene.writer.transaction():
        scene.writer.execute(
            "INSERT INTO hub.core_head_write (operation_id, org_id, task_id, repo_id, branch, head_sha, created,"
            " boundaries, base_sha, at) VALUES (%s, %s, %s, %s, 'feature', %s, true, '{}', %s, %s)",
            (uuid4(), org, uuid4(), repo, owned, base, scene.clock() + timedelta(seconds=1)),
        )
    return scene.one("SELECT hub.core_head_chain(%s, 'feature', %s)", repo, owned)[0]


def answer(scene: Scene) -> Any:
    """What `hub.core_repo` keeps of the newest read: its start, the GitHub ID, the branch, the tip, the bases."""
    return scene.one(
        "SELECT ancestry_read_at, ancestry_github_id, ancestry_branch, ancestry_tip, ancestry_bases FROM hub.core_repo"
        " WHERE id = %s",
        scene.repo().id,
    )


def read(scene: Scene) -> None:
    """A reconciliation more than `heads.STALE_S` seconds after the last event (`Reader.run`)."""
    scene.run(heads.STALE_S + 241)


def known(scene: Scene) -> None:
    """The hub's first reads of the repository: the first one names the default branch the hub did not know yet, which
    is a doubt itself (`heads._ANSWERED`), the second one counts."""
    read(scene)
    read(scene)


def test_the_first_read_asks_github_and_a_plain_push_voids_nothing(
    writer: psycopg.Connection[Any], pool: Any, key: Any, frames: Any
) -> None:
    """The first page of the reconciliation names the tip and the asked heads GitHub answers contained, in the request
    the reader makes anyway (one `reconcile` query per page, no other); a proof measured against a contained head
    counts, one against another head does not; a plain push of the default branch voids nothing."""
    scene = Scene(writer, pool, key, github(B, A))
    known(scene)
    began, github_id, branch, tip, bases = answer(scene)
    assert (github_id, branch, tip, sorted(bases)) == (4242, "develop", B, sorted([A, B]))
    assert began is not None
    first = [variables for name, variables in scene.github.queries if name == "reconcile" and variables["first"]]
    assert first
    assert all(variables.get("base0") == A for variables in first)
    assert {name for name, _ in scene.github.queries} <= {"reconcile", "pull", "lists"}
    assert proof(scene, A) is not None
    assert proof(scene, C, "e6" * 20) is None
    delivered(scene, 1, B, C, forced=False)
    at(scene, C, A, B)
    assert proof(scene, A, "f7" * 20) is not None, "a plain forward push voided the answer"


def test_finding_1_of_4414_and_of_review_1_of_4440_in_their_exact_orders(
    writer: psycopg.Connection[Any], pool: Any, key: Any, frames: Any
) -> None:
    """Review 2 of #4414, finding 1, and Review 1 of #4440, finding 1: develop goes from A to B, is forced back to A;
    the late delivery A->B (or C->B) arrives afterwards, and a replica answers B once more. A proof measured against B
    counts only while GitHub's answer names B contained and nothing since voided it: the forced push voids it, the late
    plain deliveries change nothing, and the reads that find A never name B again."""
    scene = Scene(writer, pool, key, github(A))
    known(scene)
    at(scene, B, A)  # A->B pushed, its delivery delayed
    read(scene)
    assert proof(scene, B) is not None  # GitHub: develop contains B
    scene.clock.advance(5)
    delivered(scene, 3, B, A, forced=True)  # forced back to A, delivered at once
    at(scene, A)
    assert proof(scene, B, "e6" * 20) is None, "the forced push did not void the answer that named B"
    delivered(scene, 2, A, B, forced=False)  # the late delivery of A->B
    delivered(scene, 4, C, B, forced=False)  # and of an older C->B
    at(scene, B, A)  # a replica's stale answer, a few seconds after the forced push
    scene.run(5)
    assert proof(scene, B, "f7" * 20) is None, "a stale answer within the minute after the forced push counted B"
    at(scene, A)
    read(scene)
    assert proof(scene, B, "0a" * 20) is None, "a proof measured against B, which develop no longer has, counts"
    assert proof(scene, A, "0b" * 20) is not None, "the read that found A did not give the proof back"


def test_finding_3_a_repository_created_again_under_its_name(
    writer: psycopg.Connection[Any], pool: Any, key: Any, frames: Any
) -> None:
    """Review 2 of #4440, finding 3 (HIGH): the repository is deleted and created again under its name with another
    GitHub ID and other content. On #4440 the new repository inherited the line of the old one. Now a push of the new
    repository (another ID than the hub keeps) voids the answer at once, and only GitHub's answer for the new ID counts,
    with what the new repository contains."""
    scene = Scene(writer, pool, key, github(B, A))
    known(scene)
    assert proof(scene, A) is not None
    again = Repo("DFXswiss", "Invented-Core", 5151, 70, "Organization", False, "develop", None, 0)
    delivered(scene, 7, None, C, forced=False, sender=again)  # the new repository's first push: created
    delivered(scene, 8, C, B, forced=False, sender=again)  # and a plain one: another ID all the same
    assert proof(scene, A, "e6" * 20) is None, "the new repository inherited the answer of the old one"
    core = scene.github.repos[NAME]
    core.github_id = 5151
    at(scene, B, C)  # the new repository's develop contains C and B, not A
    read(scene)
    assert answer(scene)[1] == 5151
    assert scene.one("SELECT github_id FROM hub.core_repo WHERE id = %s", scene.repo().id)[0] == 5151
    assert proof(scene, A, "f7" * 20) is None, "a head of the old repository counted in the new one"
    assert proof(scene, C, "0a" * 20) is not None


def test_finding_4_the_default_branch_renamed_to_a_branch_the_hub_does_not_list(
    writer: psycopg.Connection[Any], pool: Any, key: Any, frames: Any
) -> None:
    """Review 2 of #4440, finding 4 (MEDIUM): GitHub's default branch is renamed to `trunk`, which the hub does not
    list. On #4440 the reader asked the tips of the listed branches only, so the tip of the default branch was never
    asked and no proof counted again. Now the answer names the default branch's own tip (`defaultBranchRef.target`)
    whatever the hub lists, and the proofs measured against what it contains count from the second read on."""
    scene = Scene(writer, pool, key, github(A))
    known(scene)
    core = scene.github.repos[NAME]
    core.default_branch = "trunk"
    core.branches = {"develop": FakeBranch(A), "trunk": FakeBranch(B)}
    core.default_tip, core.contained = B, {A}
    read(scene)
    _began, _id, branch, tip, bases = answer(scene)
    assert "trunk" not in scene.repo().branches
    assert (branch, tip, sorted(bases)) == ("trunk", B, sorted([A, B])), "the tip of the unlisted default branch"
    assert scene.one("SELECT default_branch FROM hub.core_repo WHERE id = %s", scene.repo().id)[0] == "trunk"
    # the read that found another default branch is a doubt itself (a forced push of `trunk` delivered before it was
    # compared with `develop`); the next read alone gives the proof
    assert proof(scene, B) is None
    read(scene)
    assert proof(scene, B, "0c" * 20) is not None
    delivered(scene, 9, B, C, forced=True)  # a forced push of develop, no longer the default branch
    assert proof(scene, A, "e6" * 20) is not None


def test_finding_5_pushes_every_five_seconds_and_answers_six_seconds_behind(
    writer: psycopg.Connection[Any], pool: Any, key: Any, frames: Any
) -> None:
    """Review 2 of #4440, finding 5 (MEDIUM, liveness): pushes to develop every five seconds, each delivered and handed
    off, and every reconciliation answered by a replica six seconds behind. On #4440 a read had to find the newest head,
    so none ever matched and no proof counted while the train lasted. Now a plain push voids nothing: the proof measured
    against a head GitHub named contained counts through the whole train, and every head counts with the first answer
    that names it."""
    scene = Scene(writer, pool, key, github(A))
    known(scene)
    history = [A]
    ASKED[:] = [A]
    for number in range(1, 37):  # three minutes of pushes
        head = format(number, "040x")
        scene.clock.advance(4)
        delivered(scene, 10 + number, history[-1], head, forced=False)
        history.append(head)
        lagging = history[-2]  # the replica's answer is the head before this one: six seconds behind
        at(scene, lagging, *history[:-2])
        ASKED[:] = list(dict.fromkeys([A, *history[-4:-1]]))  # the base of the owner's proof and the newest heads
        scene.run(1)  # GitHub answers the read the push queued, behind
        if number % 6 == 0:
            assert answer(scene)[3] == lagging, f"push {number}: the read its delivery queued did not run"
            assert proof(scene, A, format(0xD000 + number, "040x")) is not None, f"push {number}: A stopped counting"
            assert proof(scene, lagging, format(0xE000 + number, "040x")) is not None, f"push {number}"


def test_a_delivery_while_github_answers_voids_that_read(
    writer: psycopg.Connection[Any], pool: Any, key: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The read keeps the hub's time before it asks GitHub (`began`); a forced push the hand-off commits while GitHub
    answers is newer than a minute before it, so that answer counts for nothing, and the next read alone gives the
    proof back. A read that names a base has auto-merge decide again once after its commit."""
    scene = Scene(writer, pool, key, github(B, A))
    again: list[UUID] = []
    monkeypatch.setattr(heads, "decide_again", again.append)
    read(scene)
    assert again == [scene.repo().id]
    original = scene.github._reconcile
    core = scene.github.repos[NAME]
    sent: list[bool] = []

    def overtaken(repo: FakeRepo, variables: dict[str, Any]) -> dict[str, Any]:
        if repo is core and variables.get("first") and not sent:
            sent.append(True)
            payload = {**gh.push(SENDER, "refs/heads/develop", B, C, int(scene.now())), "forced": True}
            with pool.connection() as connection, connection.transaction():
                handoff.hand_off_safely(connection, "push", payload, 9, scene.clock())
        return original(repo, variables)

    monkeypatch.setattr(scene.github, "_reconcile", overtaken)
    read(scene)  # GitHub still answers B; the forced push to C committed meanwhile
    monkeypatch.setattr(scene.github, "_reconcile", original)
    assert sent == [True]
    assert proof(scene, A) is None, "a read counted beside a forced push that overtook it"
    at(scene, C, A)
    read(scene)
    assert proof(scene, A, "e6" * 20) is not None


def waits(record: list[float], call: Callable[[], object]) -> None:
    started = time.perf_counter()
    call()
    record.append(time.perf_counter() - started)


def test_the_hand_off_and_the_reader_of_one_repository_in_two_sessions(
    writer: psycopg.Connection[Any], pool: Any, key: Any, migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 2 of #4414, finding 4, for the new statements: 200 deliveries of `develop`, forced and plain in turn,
    and 200 answers of a read run at once in two sessions; both take the repository's row first (`heads.doubted`,
    `heads.answered`), so neither waits for the other in a circle. Each wait is measured and the longest printed."""
    scene = Scene(writer, pool, key, github(A))
    read(scene)
    repo: UUID = scene.repo().id
    read_waits: list[float] = []
    delivery_waits: list[float] = []
    original = heads.doubted

    def timed(*args: Any, **kwargs: Any) -> None:
        waits(delivery_waits, lambda: original(*args, **kwargs))

    monkeypatch.setattr(heads, "doubted", timed)
    failures: list[BaseException] = []

    def deliveries() -> None:
        try:
            with migrated_db.connect(migrated_db.writer_role, autocommit=True) as connection:
                last = A
                for number in range(1, 201):
                    after = format(number, "040x")
                    payload: dict[str, Any] = {
                        **gh.push(SENDER, "refs/heads/develop", last, after, int(scene.now()) + number),
                        "forced": number % 2 == 0,
                    }
                    with connection.transaction():
                        handoff.hand_off_safely(connection, "push", payload, 100 + number, scene.clock())
                    last = after
        except BaseException as error:  # reported by the test below
            failures.append(error)

    def reads() -> None:
        try:
            with migrated_db.connect(migrated_db.writer_role, autocommit=True) as connection:
                for number in range(200):
                    began = scene.clock() + timedelta(seconds=number + 1)
                    with connection.transaction():

                        def answer(began: datetime = began) -> bool:
                            return heads.answered(
                                connection,
                                repo,
                                github_id=4242,
                                branch="develop",
                                tip=A,
                                bases=[A],
                                began=began,
                                now=began,
                            )

                        waits(read_waits, answer)
                        connection.execute("UPDATE hub.core_branch SET read_at = %s WHERE repo_id = %s", (began, repo))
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
        "wait ms max/median: read answered",
        round(max(read_waits) * 1000, 3),
        round(sorted(read_waits)[100] * 1000, 3),
        "delivery doubted",
        round(max(delivery_waits) * 1000, 3),
        round(sorted(delivery_waits)[100] * 1000, 3),
    )
