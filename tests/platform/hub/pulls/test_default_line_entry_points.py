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
- the hand-off and the reader of one repository in two sessions at once: no deadlock, each wait measured;
- points 1, 3 and 4 of the analysis of #4457 at e237e300: more bases than a read asks are all answered over several
  reads; where GitHub takes no commit as `headRef` the reader asks GitHub's REST compare, where it takes one it asks
  none; a first page that fails with the comparisons is asked again without them;
- points 1 and 3 of Review 2 of #4457: a rate limit of the REST compare keeps what the first page proved, and every
  delivery of another GitHub ID is a sign, a tag push and an event the reader takes nothing of too;
- points S5 and R3 of the follow-up of #4526: a first page GitHub answered in part keeps what it proves before the read
  fails, and a hold of the REST compare records no successful read;
- the follow-up of #4558: a first page that failed on the default branch, a comparison or no named part keeps another
  GitHub ID, and the expiry and the relay's signs lock the repositories in the order of their id;
- the follow-up of #4589: a read that failed on the default branch never writes an older branch over the one another
  reader stored meanwhile.

`heads.wanted` (the heads the proofs of the open pull requests rest on, by the owners' rows) is replaced by the heads a
test names, the kept tip always first (`ASKED` empty: the real one); its statements are tested in
`tests/platform/hub/automerge/test_default_line.py`. Each finding test fails on the code of #4440, which asked no tip
of an unlisted branch, kept a line from deliveries and took any push as a step."""

from __future__ import annotations

import threading
import time
from collections.abc import Callable, Iterator
from dataclasses import replace
from datetime import datetime, timedelta
from types import SimpleNamespace
from typing import Any
from uuid import UUID, uuid4

import psycopg
import pytest

from agent_doubles.github import webhooks as gh
from agent_doubles.github.repos import Repo
from agent_hub.automerge import heads
from agent_hub.pulls import derive, handoff, store
from agent_hub.pulls.github_app import GitHubAppError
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
    """The reader asks GitHub about the kept tip and the heads of `ASKED`, all as waiting for an answer and named by a
    walk; an empty `ASKED` leaves `heads.wanted` as it is."""
    ASKED[:] = [A, B, C]
    real = heads.wanted

    def named(connection: Any, repo: UUID, **options: Any) -> heads.Ask:
        found = real(connection, repo, **options)
        if not ASKED:
            return found
        bases = tuple(base for base in ASKED if base != found.tip)
        return replace(found, bases=bases, found=tuple((base, 1) for base in ASKED))

    monkeypatch.setattr(heads, "wanted", named)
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
    """What the hub keeps of the newest kept read: its start, the GitHub ID, the branch, the tip, and the bases an
    answer found contained (`hub.core_default_answer`)."""
    return scene.one(
        "SELECT r.ancestry_read_at, r.ancestry_github_id, r.ancestry_branch, r.ancestry_tip, ARRAY(SELECT a.base FROM"
        " hub.core_default_answer a WHERE a.repo_id = r.id AND a.contained_at IS NOT NULL ORDER BY a.base)"
        " FROM hub.core_repo r WHERE r.id = %s",
        scene.repo().id,
    )


def read(scene: Scene) -> None:
    """A reconciliation more than `heads.STALE_S` seconds after the last event (`Reader.run`)."""
    scene.run(heads.STALE_S + 241)


def known(scene: Scene) -> None:
    """The hub's first reads of the repository: the first one names the default branch the hub did not know yet, which
    is a doubt itself (`heads.answered`), the second one counts."""
    read(scene)
    read(scene)


def compared(variables: dict[str, Any]) -> list[str]:
    """The commits a first page asked GitHub to compare with the default branch."""
    return [value for name, value in sorted(variables.items()) if name.startswith("base")]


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
    first = [
        variables
        for name, variables in scene.github.queries
        if name == "reconcile" and variables["first"] and f"{variables['owner']}/{variables['name']}".lower() == NAME
    ]
    assert first
    assert all(A in compared(variables) for variables in first)
    assert compared(first[-1])[0] == B, "the kept tip is asked first"
    assert {name for name, _ in scene.github.queries} <= {"reconcile", "pull", "lists"}
    assert scene.github.rest == [], "GitHub takes a commit as headRef: no REST compare"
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
    read(scene)  # the tip B it asks is not in A: a sign itself, which voids every answer kept before, its own too
    assert proof(scene, B, "0a" * 20) is None, "a proof measured against B, which develop no longer has, counts"
    assert proof(scene, A, "0b" * 20) is None, "the read that saw the step back counted"
    read(scene)
    assert proof(scene, B, "0c" * 20) is None
    assert proof(scene, A, "0d" * 20) is not None, "the read after it did not give the proof back"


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
    assert proof(scene, C, "0a" * 20) is None, "the read of another GitHub ID counted"
    read(scene)
    assert proof(scene, A, "0b" * 20) is None
    assert proof(scene, C, "0c" * 20) is not None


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
    _began, _id, branch, tip, _bases = answer(scene)
    assert "trunk" not in scene.repo().branches
    assert (branch, tip) == ("trunk", B), "the tip of the unlisted default branch"
    assert scene.one("SELECT default_branch FROM hub.core_repo WHERE id = %s", scene.repo().id)[0] == "trunk"
    # the read that found another default branch breaks the chain (a forced push of `trunk` delivered before it was
    # compared with `develop`); the next read alone gives the proof
    assert proof(scene, B) is None
    read(scene)
    assert sorted(answer(scene)[4]) == sorted([A, B])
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
    proof back. A read that confirms the chain has auto-merge decide again once after its commit; the first read,
    which names the default branch the hub did not know yet, breaks it and decides nothing."""
    scene = Scene(writer, pool, key, github(B, A))
    again: list[UUID] = []
    monkeypatch.setattr(heads, "decide_again", again.append)
    read(scene)
    assert again == []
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
    read(scene)  # the tip B it asks left the branch with the forced push: a sign itself
    assert proof(scene, A, "e6" * 20) is None
    read(scene)
    assert proof(scene, A, "f7" * 20) is not None


def test_point_1_more_bases_than_a_read_asks_are_all_answered_through_the_reader(
    writer: psycopg.Connection[Any], pool: Any, key: Any, frames: Any
) -> None:
    """Second analysis of #4457, point 1 (HIGH, liveness), through the reader: 60 bases the owner's pushes named
    (`heads.pushed` keeps each as wanted), more than one read asks (`heads.BASES_PER_READ`). On e237e300 the newest
    50 were asked every time and the oldest never; now every base gets its answer within a bounded number of reads
    and keeps it while no sign comes: the first read breaks the chain (it names the default branch), each one after
    it answers 16."""
    ASKED.clear()
    bases = [format(0xBA5E0000 + number, "040x") for number in range(60)]
    scene = Scene(writer, pool, key, github(B, A, *bases))
    repo = scene.repo().id
    with writer.transaction():
        for number, base in enumerate(bases):  # the oldest push first, as `heads.pushed` keeps a base
            moment = scene.clock() - timedelta(seconds=600 - number)
            writer.execute(
                "INSERT INTO hub.core_default_answer (org_id, repo_id, base, wanted_at)"
                " SELECT org_id, id, %s, %s FROM hub.core_repo WHERE id = %s",
                (base, moment, repo),
            )

    def proved(round_: int) -> list[int]:
        """The numbers of the bases a proof measured against counts now."""
        owned = (format(0xD000000 + round_ * 100 + number, "040x") for number in range(60))
        pairs = enumerate(zip(bases, owned, strict=True))
        return [number for number, (base, head) in pairs if proof(scene, base, head)]

    reads = 0
    while (found := proved(reads)) != list(range(60)):
        assert reads < -(-60 // heads.BASES_PER_READ) + 2, f"after {reads} reads only {found} were answered"
        read(scene)
        reads += 1
    first = [variables for name, variables in scene.github.queries if name == "reconcile" and variables["first"]]
    assert all(len(compared(variables)) <= heads.BASES_PER_READ + 1 for variables in first)


def test_point_3_github_takes_no_commit_as_head_ref_the_reader_asks_rest(
    writer: psycopg.Connection[Any], pool: Any, key: Any, frames: Any, caplog: pytest.LogCaptureFixture
) -> None:
    """Second analysis of #4457, point 3: where GitHub does not take a commit as `headRef` (every comparison null), the
    kept tip compared with itself is not `IDENTICAL`; the reader then asks GitHub's REST compare
    `/repos/{repo}/compare/{tip}...{commit}` for the moved tip and the bases without a valid answer, at most
    `heads.REST_MAX` a read, logs that once and asks no comparison in the first page any more. On e237e300 no proof ever
    counted there."""
    scene = Scene(writer, pool, key, github(B, A))
    scene.github.repos[NAME].commit_heads = False
    caplog.set_level("WARNING", logger="agent_hub.pulls")
    known(scene)  # each read asks REST what the page left unanswered; the second one probes the kept tip and switches
    assert scene.reader.compare_rest
    assert proof(scene, A) is not None, "the REST answer did not give the proof"
    assert proof(scene, C, "e6" * 20) is None
    both = [f"/repos/{NAME}/compare/{B}...{A}", f"/repos/{NAME}/compare/{B}...{C}"]
    assert scene.github.rest == both + both
    at(scene, C, A, B)  # a plain push: the tip moved
    scene.github.rest.clear()
    read(scene)
    assert scene.github.rest[0] == f"/repos/{NAME}/compare/{C}...{B}", "the moved tip is asked first"
    assert len(scene.github.rest) <= heads.REST_MAX
    assert proof(scene, A, "f7" * 20) is not None
    first = [variables for name, variables in scene.github.queries if name == "reconcile" and variables["first"]]
    assert compared(first[-1]) == [], "a first page still asked comparisons GitHub does not answer"
    ASKED[:] = [format(0xF00 + number, "040x") for number in range(10)]
    scene.github.rest.clear()
    read(scene)
    assert len(scene.github.rest) == heads.REST_MAX, "more REST compares than the bound of a read"
    assert sum("asked over REST" in record.getMessage() for record in caplog.records) == 1


def test_a_low_core_window_holds_the_rest_compares_to_one_read_per_slow_period(
    writer: psycopg.Connection[Any], pool: Any, key: Any, frames: Any
) -> None:
    """The period of the reconciliation does not follow `core` (`RateGuard.reconcile_seconds`), so the REST compares of
    a read do: while a window of `core` has fewer than 1,000 points left, one read per `SLOW_RECONCILE_SECONDS` makes
    them, at most `heads.REST_MAX`, and the reads between make none while the default branch's tip stands. Such
    a read is a whole reconciliation all the same, marked as one. Once the window is over every read compares again."""
    scene = Scene(writer, pool, key, github(B, A))
    scene.github.repos[NAME].commit_heads = False
    known(scene)  # both reads compared over REST; the second one is where the slow period counts from
    assert scene.reader.compare_rest
    app = scene.reader.app
    assert app is not None
    mark = "SELECT reconciled_at FROM hub.core_repo WHERE full_name = %s"
    ASKED[:] = [format(0xF00 + number, "040x") for number in range(10)]
    app.guard.observe(999, scene.now() + 400, "core", now=scene.now())
    assert app.guard.reconcile_seconds(scene.now()) == 60
    scene.github.rest.clear()
    for _ in range(4):  # 60 to 240 seconds after the last compares
        before = scene.one(mark, NAME)[0]
        scene.run(60)
        assert scene.github.rest == [], "a read spent the low window of core on compares"
        assert scene.one(mark, NAME)[0] > before, "a read without compares was not marked as a reconciliation"
    scene.run(60)  # 300 seconds: the read of the slow period
    assert len(scene.github.rest) == heads.REST_MAX
    scene.run(60)  # the window is still low, 40 seconds before its end
    assert len(scene.github.rest) == heads.REST_MAX
    scene.run(60)  # it is over
    assert len(scene.github.rest) == 2 * heads.REST_MAX


def test_a_spared_read_compares_a_moved_kept_tip_alone(
    writer: psycopg.Connection[Any], pool: Any, key: Any, frames: Any
) -> None:
    """Review 1 of #5916, finding 1: while a window of `core` is low, a read that spares the bases made no compare at
    all, so after a push to the default branch the moved kept tip waited for the next round of the slow period. Now that
    read compares the kept tip alone and confirms the chain with the new tip; with a tip that stands it compares
    nothing. The one compare is no round: the bases come 300 seconds after the last one, not later."""
    scene = Scene(writer, pool, key, github(B, A))
    scene.github.repos[NAME].commit_heads = False
    known(scene)  # the last round of compares
    app = scene.reader.app
    assert app is not None
    ASKED[:] = [format(0xF00 + number, "040x") for number in range(10)]
    app.guard.observe(999, scene.now() + 3000, "core", now=scene.now())
    scene.github.rest.clear()
    at(scene, C, A, B)  # a plain push: the tip moved
    scene.run(60)
    alone = [f"/repos/{NAME}/compare/{C}...{B}"]
    assert scene.github.rest == alone, "a spared read compares the moved kept tip and nothing else"
    assert answer(scene)[3] == C, "the spared read did not confirm the chain with the new tip"
    for _ in range(3):  # 120 to 240 seconds after the round, the tip stands
        scene.run(60)
        assert scene.github.rest == alone
    scene.run(60)  # 300 seconds
    assert len(scene.github.rest) == 1 + heads.REST_MAX, "the compare of the tip alone put the next round off"


@pytest.mark.parametrize(
    ("error", "sent"),
    [(GitHubAppError("unavailable", 502), heads.REST_MAX), (GitHubAppError("rate_limited", 403), 1)],
    ids=["every compare fails", "a hold"],
)
def test_a_round_of_compares_github_answers_nothing_of_is_made_again_by_the_next_read(
    writer: psycopg.Connection[Any],
    pool: Any,
    key: Any,
    frames: Any,
    monkeypatch: pytest.MonkeyPatch,
    *,
    error: GitHubAppError,
    sent: int,
) -> None:
    """Review 1 of #5916, finding 2: the time of a round was kept before its first request, so a round that a hold ended
    or whose compares all failed spared the bases for 300 seconds although GitHub had answered nothing. Only an answer
    counts now: the next read makes the round again, and the one after that answered round spares the bases."""
    scene = Scene(writer, pool, key, github(B, A))
    scene.github.repos[NAME].commit_heads = False
    known(scene)
    app = scene.reader.app
    assert app is not None
    ASKED[:] = [format(0xF00 + number, "040x") for number in range(10)]
    app.guard.observe(999, scene.now() + 3000, "core", now=scene.now())
    usual = app.rest
    tried: list[str] = []

    async def failing(path: str, *_args: Any, **_kwargs: Any) -> Any:
        tried.append(path)
        raise error

    monkeypatch.setattr(app, "rest", failing)
    scene.run(300)  # the round of the slow period
    assert len(tried) == sent
    monkeypatch.setattr(app, "rest", usual)
    scene.github.rest.clear()
    scene.run(60)
    assert len(scene.github.rest) == heads.REST_MAX, "a round without an answer spared the next read's compares"
    scene.run(60)
    assert len(scene.github.rest) == heads.REST_MAX, "the answered round did not spare the bases"


def test_a_round_of_bases_github_does_not_know_counts_as_answered(
    writer: psycopg.Connection[Any], pool: Any, key: Any, frames: Any
) -> None:
    """A 404 is GitHub's answer that it does not know the commit: a round of such bases is not made again by every read
    of a low window of `core`, which would spend `heads.REST_MAX` requests every 60 seconds."""
    scene = Scene(writer, pool, key, github(B, A))
    scene.github.repos[NAME].commit_heads = False
    known(scene)
    app = scene.reader.app
    assert app is not None
    ASKED[:] = [format(0xF00 + number, "040x") for number in range(10)]
    scene.github.repos[NAME].unknown = set(ASKED)
    app.guard.observe(999, scene.now() + 3000, "core", now=scene.now())
    scene.github.rest.clear()
    scene.run(300)  # the round of the slow period
    assert len(scene.github.rest) == heads.REST_MAX
    scene.run(60)
    assert len(scene.github.rest) == heads.REST_MAX, "a round of unknown commits was made again at once"


def test_point_3_github_takes_a_commit_as_head_ref_no_rest(
    writer: psycopg.Connection[Any], pool: Any, key: Any, frames: Any
) -> None:
    """Second analysis of #4457, point 3, the other way: GitHub answers the kept tip compared with itself `IDENTICAL`,
    so the reader asks no REST compare, read after read."""
    scene = Scene(writer, pool, key, github(B, A))
    known(scene)
    read(scene)
    assert not scene.reader.compare_rest
    assert scene.github.rest == []
    assert proof(scene, A) is not None


def test_point_4_a_first_page_that_fails_with_comparisons_is_asked_again_without_them(
    writer: psycopg.Connection[Any], pool: Any, key: Any, frames: Any
) -> None:
    """Second analysis of #4457, point 4: the comparisons are not measured at GitHub. A first page that fails as a whole
    with them is asked once more without them, so the reconciliation of the repository goes on, and its bases stay
    unanswered; on e237e300 the whole read failed."""
    scene = Scene(writer, pool, key, github(B, A))
    scene.github.compare_breaks = True
    read(scene)
    first = [variables for name, variables in scene.github.queries if name == "reconcile" and variables["first"]]
    assert compared(first[0])
    assert not compared(first[-1])
    assert scene.one("SELECT default_branch FROM hub.core_repo WHERE id = %s", scene.repo().id)[0] == "develop"
    assert answer(scene)[4] == [], "the read that broke the chain kept answers"
    assert proof(scene, A) is None
    scene.github.compare_breaks = False
    known(scene)
    assert proof(scene, A, "e6" * 20) is not None


def test_point_1_reads_that_cannot_tell_hold_the_proof_after_the_greatest_age(
    writer: psycopg.Connection[Any], pool: Any, key: Any, frames: Any
) -> None:
    """Third analysis of #4457, point 1 (MEDIUM), through the reader: the default branch moves on and GitHub answers
    nothing for the kept tip (its comparison null, the REST compare 404), so no read can tell whether the chain holds.
    Such a read keeps nothing; the proof counts on until the newest kept read began more than `heads.MAX_AGE_S` seconds
    ago, then the reader's pass holds it, and the first read that finds the kept tip contained again gives it back.
    Red on 8952407e: the proof counted on without end."""
    scene = Scene(writer, pool, key, github(B, A))
    known(scene)
    assert proof(scene, A) is not None
    core = scene.github.repos[NAME]
    core.unknown = {B}
    line = [A, B]
    for number in range(3):  # 3 x 301 seconds: past the greatest age
        line.append(format(0xC0DE + number, "040x"))
        at(scene, line[-1], *line[:-1])
        read(scene)
        assert answer(scene)[3] == B, "a read that could not tell moved the kept tip"
        if number == 0:
            assert proof(scene, A, format(0xE100 + number, "040x")) is not None, "held before the greatest age"
    assert proof(scene, A, "e6" * 20) is None, "reads that could not tell kept the proof past the greatest age"
    assert not scene.reader.compare_rest, "a moved tip without an answer switched to REST"
    core.unknown = set()
    read(scene)
    assert answer(scene)[3] == line[-1]
    assert proof(scene, A, "f7" * 20) is not None, "the read that confirmed the chain did not give the proof back"


def test_point_5_github_takes_no_commit_as_head_ref_while_the_tip_moves_before_every_read(
    writer: psycopg.Connection[Any], pool: Any, key: Any, frames: Any
) -> None:
    """Third analysis of #4457, point 5 (HIGH, liveness): the switch to GitHub's REST compare needed the asked tip to be
    the tip found, which never happens while develop moves before every read, so no proof ever counted. Now the read
    asks the REST compare for the kept tip first in the same read, confirms the chain with its answer and switches.
    Red on 8952407e: no proof after six reads."""
    scene = Scene(writer, pool, key, github(B, A))
    core = scene.github.repos[NAME]
    core.commit_heads = False
    line = [A, B]
    for number in range(6):
        line.append(format(0xF1F0 + number, "040x"))
        at(scene, line[-1], *line[:-1])
        read(scene)
        if number >= 1:
            assert scene.reader.compare_rest
            assert proof(scene, A, format(0xE200 + number, "040x")) is not None, f"read {number + 1}: no proof"
    assert scene.github.rest[-4] == f"/repos/{NAME}/compare/{line[-1]}...{line[-2]}", "the kept tip is asked first"


def test_review_2_of_4558_rest_only_reads_of_a_moving_tip_answer_three_bases_each(
    writer: psycopg.Connection[Any], pool: Any, key: Any, frames: Any
) -> None:
    """Review 2 of #4558 (ADR-695, the progress of REST-only reads): where GitHub takes no commit as `headRef` and the
    default branch moves before every read, the kept tip takes one of the `heads.REST_MAX` compares of a read, so a
    read answers `heads.REST_MAX - 1` bases, not `heads.REST_MAX`; every base gets its answer all the same, within the
    bound the ADR states, and keeps it while the tip moves on."""
    ASKED.clear()
    bases = [format(0xBA5E0000 + number, "040x") for number in range(12)]
    scene = Scene(writer, pool, key, github(B, A, *bases))
    scene.github.repos[NAME].commit_heads = False
    repo = scene.repo().id
    with writer.transaction():
        for number, base in enumerate(bases):  # the oldest push first, as `heads.pushed` keeps a base
            writer.execute(
                "INSERT INTO hub.core_default_answer (org_id, repo_id, base, wanted_at)"
                " SELECT org_id, id, %s, %s FROM hub.core_repo WHERE id = %s",
                (base, scene.clock() - timedelta(seconds=600 - number), repo),
            )

    def proved(round_: int) -> list[int]:
        """The numbers of the bases a proof measured against counts now."""
        owned = (format(0xD100000 + round_ * 100 + number, "040x") for number in range(12))
        pairs = enumerate(zip(bases, owned, strict=True))
        return [number for number, (base, head) in pairs if proof(scene, base, head)]

    per_read = heads.REST_MAX - 1
    line = [A, B]
    reads, before = 0, 0
    while (found := proved(reads)) != list(range(12)):
        assert reads < -(-12 // per_read) + 3, f"after {reads} reads of a moving tip only {found} were answered"
        if reads >= 3:  # the reads before named the default branch, kept its tip and switched to REST
            gained = len(found) - before
            assert gained >= min(per_read, 12 - before), f"read {reads}: {gained} answered"
        before = len(found)
        line.append(format(0x7100 + reads, "040x"))
        at(scene, line[-1], *bases, *line[:-1])
        scene.github.rest.clear()
        read(scene)
        reads += 1
        assert len(scene.github.rest) <= heads.REST_MAX, "more REST compares than the bound of a read"
        if scene.reader.compare_rest and reads >= 2:
            assert scene.github.rest[0] == f"/repos/{NAME}/compare/{line[-1]}...{line[-2]}", "the kept tip first"
            asked = [path for path in scene.github.rest[1:] if path.rsplit("...", 1)[1] in bases]
            assert len(asked) <= per_read, "a read of a moving tip asked as many bases as one of a tip that stays"


def test_review_2_point_1_a_rate_limit_of_the_rest_compare_keeps_what_the_page_proved(
    writer: psycopg.Connection[Any], pool: Any, key: Any, frames: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 2 of #4457, point 1 (HIGH): a rate limit of GitHub's REST compare in the same read was raised before the
    first page was written, so the break that page showed (here the repository created again under its name, another
    GitHub ID and a default branch without the kept tip) was thrown away and the old proof counted on. Now the read
    keeps what the page proved first, in a transaction of its own, then the hold ends the pass. Red on develop."""
    scene = Scene(writer, pool, key, github(B, A))
    scene.github.repos[NAME].commit_heads = False  # every read asks GitHub's REST compare
    known(scene)
    assert proof(scene, A) is not None
    core = scene.github.repos[NAME]
    core.github_id = 5151
    at(scene, C)

    async def limited(*_args: Any, **_kwargs: Any) -> Any:
        raise GitHubAppError("rate_limited", 403)

    assert scene.reader.app is not None
    monkeypatch.setattr(scene.reader.app, "rest", limited)
    read(scene)
    assert answer(scene)[1] == 5151, "the GitHub ID the page named was thrown away with the rate limit"
    assert proof(scene, A, "e6" * 20) is None, "the proof counted on past the break the page showed"


def test_r3_a_hold_of_the_rest_compare_records_no_successful_read(
    writer: psycopg.Connection[Any], pool: Any, key: Any, frames: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Follow-up of #4526, point R3: a hold of GitHub's REST compare in the same read wrote the repository's row from
    the first page (`store.write_repo`: `read_at` now, the failure cleared) before it raised, so the read was recorded
    as a success beside its failure. Now only what the page proved of the default branch's ancestry is kept, and the
    repository's row, its branches and lists wait for a read that ends. Red on develop: `read_at` moved."""
    scene = Scene(writer, pool, key, github(B, A))
    scene.github.repos[NAME].commit_heads = False  # every read asks GitHub's REST compare
    known(scene)
    before = scene.one("SELECT read_at, github_id FROM hub.core_repo WHERE id = %s", scene.repo().id)
    scene.github.repos[NAME].github_id = 5151
    at(scene, C)

    async def limited(*_args: Any, **_kwargs: Any) -> Any:
        raise GitHubAppError("rate_limited", 403)

    assert scene.reader.app is not None
    monkeypatch.setattr(scene.reader.app, "rest", limited)
    read(scene)
    after = scene.one("SELECT read_at, github_id, read_failure FROM hub.core_repo WHERE id = %s", scene.repo().id)
    assert tuple(after[:2]) == tuple(before), "the held read wrote the repository's row as a successful read"
    assert after[2] is not None, "the held read was not recorded as failed"
    assert answer(scene)[1] == 5151, "what the page proved was not kept"
    assert proof(scene, A, "e6" * 20) is None


def test_s5_a_partial_first_page_keeps_what_it_proves_before_it_fails(
    writer: psycopg.Connection[Any], pool: Any, key: Any, frames: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Follow-up of #4526, point S5: GitHub answered the first page in part - a null pull request node beside its
    error - and the page failed to parse before the reader kept what it proved, so the break it showed (here the
    repository created again under its name, another GitHub ID and a default branch without the kept tip) was thrown
    away and the old proof counted on. Now the reader keeps that first (`graphql.parse_chain`, `heads.answered` without
    a confirmation), then the read fails; a partial page that would confirm the chain gives no proof back, and the next
    whole read does. Red on develop: the GitHub ID stayed and the proof counted."""
    scene = Scene(writer, pool, key, github(B, A))
    known(scene)
    assert proof(scene, A) is not None
    original = scene.github._reconcile

    def partial(repo: FakeRepo, variables: dict[str, Any]) -> dict[str, Any]:
        data = original(repo, variables)
        data["pullRequests"]["nodes"].append(None)
        return data

    monkeypatch.setattr(scene.github, "_reconcile", partial)
    error = {"type": "FORBIDDEN", "path": ["repository", "pullRequests", "nodes", 0], "message": "Resource protected"}
    scene.github.part_errors = [error]
    scene.github.repos[NAME].github_id = 5151
    at(scene, C)
    read(scene)
    assert answer(scene)[1] == 5151, "the GitHub ID the partial page named was thrown away with its failure"
    assert proof(scene, A, "e6" * 20) is None, "the proof counted on past the break the partial page showed"
    read(scene)  # the partial page of the new repository would confirm the chain: it confirms nothing
    assert proof(scene, C, "f7" * 20) is None, "a partial page confirmed the chain"
    monkeypatch.setattr(scene.github, "_reconcile", original)
    scene.github.part_errors = []
    read(scene)
    read(scene)
    assert proof(scene, C, "0a" * 20) is not None, "the whole reads after it did not give the proof back"


@pytest.mark.parametrize("failed", ["default branch", "comparison", "no part"])
def test_a_partial_first_page_that_failed_on_the_default_branch_keeps_another_github_id(
    writer: psycopg.Connection[Any], pool: Any, key: Any, frames: Any, *, monkeypatch: pytest.MonkeyPatch, failed: str
) -> None:
    """Follow-up of #4558: a first page GitHub answered in part whose error also names the default branch, one of its
    comparisons or no part at all made `graphql.parse_chain` answer nothing, so the other GitHub ID of the repository
    created again under its name, on that same page, was dropped and the old proof counted on. Now the ID is read on its
    own and breaks the chain; what GitHub failed on is no answer, and a partial page of the same ID that failed there
    confirms nothing and breaks nothing. Red on develop at f52d8254: the GitHub ID stayed 4242 and the proof counted."""
    scene = Scene(writer, pool, key, github(B, A))
    known(scene)
    assert proof(scene, A) is not None
    original = scene.github._reconcile

    def partial(repo: FakeRepo, variables: dict[str, Any]) -> dict[str, Any]:
        data = original(repo, variables)
        data["pullRequests"]["nodes"].append(None)
        if failed == "default branch":
            data["defaultBranchRef"] = None
        elif failed == "comparison" and isinstance(data.get("defaultBranchRef"), dict):
            data["defaultBranchRef"]["base0"] = None
        return data

    errors: list[dict[str, Any]] = [
        {"type": "FORBIDDEN", "path": ["repository", "pullRequests", "nodes", 0], "message": "Resource protected"}
    ]
    paths = {
        "default branch": ["repository", "defaultBranchRef"],
        "comparison": ["repository", "defaultBranchRef", "base0"],
    }
    if failed in paths:
        errors.append({"type": "INTERNAL", "path": paths[failed], "message": "Something went wrong"})
    else:
        errors.append({"type": "INTERNAL", "message": "Something went wrong"})

    def failing(on: bool) -> None:
        monkeypatch.setattr(scene.github, "_reconcile", partial if on else original)
        scene.github.part_errors = errors if on else []

    failing(True)
    before = answer(scene)
    read(scene)  # the same repository: GitHub failed on the default branch, which tells nothing
    assert tuple(answer(scene)[:4]) == tuple(before[:4]), "a page that failed on the default branch moved the chain"
    assert proof(scene, A, "e6" * 20) is not None, "a page of the same ID that failed on the default branch broke it"
    failing(False)
    read(scene)  # a whole read keeps the newest kept read younger than `heads.MAX_AGE_S`
    assert proof(scene, A, "e7" * 20) is not None
    failing(True)
    scene.github.repos[NAME].github_id = 5151
    at(scene, C)
    read(scene)
    assert answer(scene)[1] == 5151, "the GitHub ID of the partial page was dropped with the default branch's failure"
    assert proof(scene, A, "f7" * 20) is None, "the proof counted on past the other GitHub ID the partial page named"


def whole_page_without_default(scene: Scene, monkeypatch: pytest.MonkeyPatch, *, error: bool) -> Any:
    """GitHub answers every first page whole but with the default branch null, beside an error of it (`error`) or
    alone (a repository without a default branch); the function that gives the answers back."""
    original = scene.github._reconcile

    def without(repo: FakeRepo, variables: dict[str, Any]) -> dict[str, Any]:
        data = original(repo, variables)
        data["defaultBranchRef"] = None
        return data

    monkeypatch.setattr(scene.github, "_reconcile", without)
    failed = {"type": "INTERNAL", "path": ["repository", "defaultBranchRef"], "message": "Something went wrong"}
    scene.github.part_errors = [failed] if error else []

    def restore() -> None:
        monkeypatch.setattr(scene.github, "_reconcile", original)
        scene.github.part_errors = []

    return restore


def stored_branch(scene: Scene) -> Any:
    """The default branch the hub keeps of the repository (`hub.core_repo.default_branch`)."""
    return scene.one("SELECT default_branch FROM hub.core_repo WHERE id = %s", scene.repo().id)[0]


def test_review_2_of_4558_point_3_a_whole_page_that_failed_on_the_default_branch_keeps_the_stored_branch(
    writer: psycopg.Connection[Any], pool: Any, key: Any, frames: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 2 of #4558, point 3: an otherwise whole first page whose default branch GitHub failed on (null beside its
    error) was read as a repository without a default branch: the read broke the chain and wrote NULL over the stored
    branch and tip. Now it keeps the stored branch, tip and answers and confirms nothing (`Page.default_read`). Red on
    develop: the branch became NULL and the proof was void."""
    scene = Scene(writer, pool, key, github(B, A))
    known(scene)
    assert proof(scene, A) is not None
    before, branch = answer(scene), stored_branch(scene)
    whole_page_without_default(scene, monkeypatch, error=True)
    read(scene)
    assert tuple(answer(scene)[:4]) == tuple(before[:4]), "a failure on the default branch moved the kept read"
    assert stored_branch(scene) == branch, "a failure on the default branch wrote over the stored branch"
    assert proof(scene, A, "e6" * 20) is not None, "a failure of GitHub on the default branch broke the chain"


@pytest.mark.parametrize("renamed", [True, False], ids=["another name", "the same name"])
def test_review_1_of_4589_a_failed_tip_under_another_default_branch_name_breaks_the_chain(
    writer: psycopg.Connection[Any], pool: Any, key: Any, frames: Any, *, monkeypatch: pytest.MonkeyPatch, renamed: bool
) -> None:
    """Review 1 of #4589, point 1 (security): where GitHub named the default branch but failed on its tip, the page
    threw the name away with the tip, so a default branch changed from the kept one to `trunk` kept the old branch and
    its proof counted on. Now a name that parses counts: another one breaks the chain; only a failed tip under the same
    name is no answer. Red at 2feb9173 for another name: the proof counted on."""
    scene = Scene(writer, pool, key, github(B, A))
    known(scene)
    assert proof(scene, A) is not None
    before = answer(scene)
    name = "trunk" if renamed else before[2]
    original = scene.github._reconcile

    def tipless(repo: FakeRepo, variables: dict[str, Any]) -> dict[str, Any]:
        data = original(repo, variables)
        data["defaultBranchRef"] = {"name": name, "target": None}
        return data

    monkeypatch.setattr(scene.github, "_reconcile", tipless)
    path = ["repository", "defaultBranchRef", "target"]
    scene.github.part_errors = [{"type": "INTERNAL", "path": path, "message": "Something went wrong"}]
    read(scene)
    if renamed:
        assert answer(scene)[2] == "trunk", "the name GitHub gave beside the failed tip was thrown away"
        assert proof(scene, A, "e6" * 20) is None, "the proof counted on under another default branch"
    else:
        assert tuple(answer(scene)[:4]) == tuple(before[:4]), "a failed tip under the same name moved the kept read"
        assert proof(scene, A, "e6" * 20) is not None, "a failed tip under the same name broke the chain"


def test_review_1_of_4589_a_break_by_another_id_keeps_the_branch_and_no_tip_so_the_new_chain_recovers(
    writer: psycopg.Connection[Any], pool: Any, key: Any, frames: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 1 of #4589, point 2: a whole first page of another GitHub ID whose default branch GitHub failed on broke
    the chain but kept the old repository's tip; the repository created again does not know that commit, so every later
    read asked it, got no answer, neither confirmed nor broke the chain, and the exemption was lost for good. Now such a
    break voids every answer and is a sign as before, keeps the branch name and stores no tip: the first whole read
    after the doubt starts the chain again from GitHub's answers. Red at 2feb9173: the proof never came back."""
    scene = Scene(writer, pool, key, github(B, A))
    known(scene)
    assert proof(scene, A) is not None
    before = answer(scene)
    restore = whole_page_without_default(scene, monkeypatch, error=True)
    scene.github.repos[NAME].github_id = 5151
    at(scene, C)
    read(scene)
    kept = answer(scene)
    assert kept[1] == 5151, "the other GitHub ID did not break the chain"
    assert (kept[2], kept[3]) == (before[2], None), "the break did not keep the branch name and drop the old tip"
    assert proof(scene, A, "f7" * 20) is None, "the proof counted on past the other GitHub ID"
    scene.github.repos[NAME].unknown = {A, B}  # the new repository knows neither old tip
    restore()
    read(scene)
    read(scene)
    assert proof(scene, C, "0b" * 20) is not None, "the whole reads after the break did not give the proof back"


def test_follow_up_of_4589_a_failed_default_branch_never_writes_an_older_branch_over_a_newer_one(
    writer: psycopg.Connection[Any],
    pool: Any,
    key: Any,
    frames: Any,
    migrated_db: HubDatabase,
    *,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Review 1 of #4589, follow-up (MEDIUM): a reader whose first page GitHub failed on the default branch, without a
    name, wrote the branch its pass had read before (`store.listed`) and counted with it; another reader that stored
    `trunk` meanwhile lost it to the older `develop`. Here the other reader holds the row with `trunk` while this read
    takes its lock to write the repository (`store.superseded`), and commits once this one waits for it. Now the branch
    the row has under its lock stays, and the reconciliation counts with it (`store.write_repo`,
    `derive.counting_base`). Red on develop at 6557536f: `develop` was written over `trunk` and counted."""
    scene = Scene(writer, pool, key, github(B, A))
    known(scene)
    assert stored_branch(scene) == "develop"
    whole_page_without_default(scene, monkeypatch, error=True)
    real_lock, real_counting = store.superseded, derive.counting_base
    counted: list[str | None] = []
    written: list[bool] = []
    waited: list[bool] = []

    def counting(branches: Any, default_branch: str | None) -> str | None:
        if written and not counted:  # the reconciliation's own, right after its write of the repository
            counted.append(default_branch)
        return real_counting(branches, default_branch)

    target = scene.repo().id

    def racing(connection: Any, repo: store.Repo, began: datetime) -> Any:
        if written or repo.id != target:
            return real_lock(connection, repo, began)
        result: list[Any] = []
        pid = connection.info.backend_pid
        with migrated_db.connect(migrated_db.writer_role, autocommit=True) as other:
            with other.transaction():  # the other reader stores `trunk` and holds the row
                other.execute("UPDATE hub.core_repo SET default_branch = 'trunk' WHERE id = %s", (repo.id,))
                thread = threading.Thread(target=lambda: result.append(real_lock(connection, repo, began)))
                thread.start()
                deadline = time.monotonic() + 10
                blocking = "SELECT %s = ANY(pg_blocking_pids(%s))"
                while not waited and time.monotonic() < deadline:
                    if other.execute(blocking, (other.info.backend_pid, pid)).fetchone() == (True,):
                        waited.append(True)
                    time.sleep(0.02)
            thread.join(timeout=30)
        written.append(True)
        return result[0]

    monkeypatch.setattr(store, "superseded", racing)
    monkeypatch.setattr(derive, "counting_base", counting)
    read(scene)
    assert waited, "this read did not wait for the other reader's lock of the repository"
    assert written, "the reconciliation wrote no repository"
    assert stored_branch(scene) == "trunk", "a read that failed on the default branch wrote an older branch over trunk"
    assert counted[:1] == ["trunk"], f"the reconciliation counted with another branch than the row has: {counted}"


@pytest.mark.parametrize("tip", [True, False], ids=["a whole page", "a page that failed on the tip"])
def test_follow_up_of_4731_a_read_that_began_before_the_stored_one_never_writes_an_older_default_branch(
    writer: psycopg.Connection[Any], pool: Any, key: Any, frames: Any, *, monkeypatch: pytest.MonkeyPatch, tip: bool
) -> None:
    """Follow-up of #4731 and #4777 (to-do 212, MEDIUM): a read that began before another reader stored `trunk` and
    answers after it wrote its `develop` over the newer row, its older start too, and marked its reconciliation, so the
    older answer counted. Reads are ordered by when they began (`hub.core_repo.read_at`): this one writes nothing and
    marks no reconciliation (`store.superseded`), whether GitHub answered the tip or failed on it (a name that
    parses beside a failed tip). Red on develop at 12dfc55b: `develop` was written over `trunk`."""
    scene = Scene(writer, pool, key, github(B, A))
    known(scene)
    repo = scene.repo()
    later = scene.clock() + timedelta(seconds=30)
    with scene.writer.transaction():  # the other reader's read, which began after this one
        scene.writer.execute(
            "UPDATE hub.core_repo SET default_branch = 'trunk', read_at = %s WHERE id = %s", (later, repo.id)
        )
    marked = scene.one("SELECT reconciled_at FROM hub.core_repo WHERE id = %s", repo.id)[0]
    if not tip:
        original = scene.github._reconcile

        def tipless(fake: FakeRepo, variables: dict[str, Any]) -> dict[str, Any]:
            data = original(fake, variables)
            data["defaultBranchRef"] = {"name": "develop", "target": None}
            return data

        monkeypatch.setattr(scene.github, "_reconcile", tipless)
        path = ["repository", "defaultBranchRef", "target"]
        scene.github.part_errors = [{"type": "INTERNAL", "path": path, "message": "Something went wrong"}]
    older = SimpleNamespace(**{**vars(scene.context), "clock": lambda: later - timedelta(seconds=1)})
    changed = scene.reader.loop.run_until_complete(scene.reader.reconcile(older, repo))
    assert stored_branch(scene) == "trunk", "a read that began before the stored one wrote its older default branch"
    assert changed is False
    found = scene.one("SELECT read_at, reconciled_at FROM hub.core_repo WHERE id = %s", repo.id)
    assert tuple(found) == (later, marked), "the older read moved the row's read or marked a reconciliation"


def test_review_2_of_4558_point_3_a_default_branch_missing_without_an_error_breaks_the_chain(
    writer: psycopg.Connection[Any], pool: Any, key: Any, frames: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 2 of #4558, point 3: a first page whose default branch is null without an error of GitHub names a
    repository without a default branch; that still breaks the chain, as before (`heads.answered`)."""
    scene = Scene(writer, pool, key, github(B, A))
    known(scene)
    assert proof(scene, A) is not None
    whole_page_without_default(scene, monkeypatch, error=False)
    read(scene)
    assert answer(scene)[2] is None, "a repository without a default branch kept a branch"
    assert proof(scene, A, "e6" * 20) is None, "a repository without a default branch kept the proof"


@pytest.mark.parametrize("event", ["push of a tag", "workflow_run", "issues"])
def test_review_2_point_3_every_delivery_of_another_github_id_is_a_sign(
    writer: psycopg.Connection[Any], pool: Any, key: Any, frames: Any, event: str
) -> None:
    """Review 2 of #4457, point 3 (HIGH): the hand-off compared the GitHub ID only for a push of a branch, after the
    early returns of a tag push and of an event it hands nothing of. Now every delivery that names a listed core
    repository compares the ID first, in a savepoint of its own (`handoff.signs`): a tag push, a `workflow_run` and an
    `issues` delivery of the repository created again under its name each suspend the answers; the same of the
    repository itself suspends nothing. Red on develop for all three."""
    scene = Scene(writer, pool, key, github(B, A))
    known(scene)
    assert proof(scene, A) is not None
    again = Repo("DFXswiss", "Invented-Core", 5151, 70, "Organization", False, "develop", None, 0)
    for sender, seq in ((SENDER, 41), (again, 42)):
        repository = gh.push(sender, "refs/tags/v1", "0" * 40, C, int(scene.now()))["repository"]
        payload: dict[str, Any] = {"action": "completed", "repository": repository}
        name = "push" if event.startswith("push") else event
        if name == "push":
            payload = {**gh.push(sender, "refs/tags/v1", "0" * 40, C, int(scene.now())), "forced": False}
        elif name == "issues":
            payload = {**payload, "action": "opened", "issue": {"number": 9}}
        with scene.writer.transaction():
            handoff.hand_off_safely(scene.writer, name, payload, seq, scene.clock())
        if sender is SENDER:
            assert proof(scene, A, "e6" * 20) is not None, f"a {event} of the repository itself was a sign"
    assert proof(scene, A, "f7" * 20) is None, f"a {event} of another GitHub ID did not suspend the answer"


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
                                ask=heads.Ask(A, (B,)),
                                github_id=4242,
                                branch="develop",
                                tip=A,
                                answers={A: True, B: False},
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


def test_the_expiry_and_the_relay_s_signs_lock_the_repositories_in_the_order_of_their_id(
    writer: psycopg.Connection[Any], pool: Any, key: Any, migrated_db: HubDatabase
) -> None:
    """Follow-up of #4558: `heads.expire` (in the claim of the hub's Ready, `prflow.ready._by_admin`, and in the passes
    of the reader and the decision) updated every repository whose newest kept read is too old in the order the table
    scan met them, while the relay's signs take the repositories a delivery names in the order of their id
    (`handoff.signs`, `listed_repos`, `heads.doubted`). With the higher id stored first, the relay held the lower row
    and waited for the higher one the expiry held while it waited for the lower one: PostgreSQL ended one of them as a
    deadlock. Now the expiry locks its rows in the order of their id first. Red on develop at f52d8254: a deadlock.

    Follow-up of #4589: the test passed as well with an expiry that does nothing, since the relay signs both rows
    after its wait ran out. Now the expiry must be seen waiting for the relay's lock before the relay signs the higher
    row, and a third due row that only the expiry signs must carry its sign. Red with `heads.expire` a no-op."""
    scene = Scene(writer, pool, key, github(A))
    read(scene)
    low, high = (row[0] for row in writer.execute("SELECT id FROM hub.core_repo ORDER BY id LIMIT 2").fetchall())
    now = scene.clock()
    third = uuid4()
    with writer.transaction():
        writer.execute(
            "INSERT INTO hub.core_repo (id, org_id, full_name, listed_at) SELECT %s, org_id, 'dfxswiss/invented-third',"
            " %s FROM hub.core_repo WHERE id = %s",
            (third, now, low),
        )
        writer.execute(
            "UPDATE hub.core_repo SET ancestry_read_at = %s, ancestry_doubt_at = NULL WHERE id IN (%s, %s, %s)",
            (now - timedelta(hours=1), low, high, third),
        )
        # the lower id's row a newer version, stored after the higher one: the scan meets the higher id first
        writer.execute("UPDATE hub.core_repo SET ancestry_doubt_at = NULL WHERE id = %s", (low,))
    scanned = writer.execute("SELECT id FROM hub.core_repo WHERE id IN (%s, %s) ORDER BY ctid", (low, high))
    stored = [row[0] for row in scanned.fetchall()]
    assert stored == [high, low], "the scan does not meet the higher id first: the order this test needs"
    failures: list[BaseException] = []
    with (
        migrated_db.connect(migrated_db.writer_role, autocommit=True) as relay,
        migrated_db.connect(migrated_db.writer_role, autocommit=True) as ready,
    ):
        for connection in (relay, ready):
            connection.execute("SET statement_timeout = '20s'")
        pid = ready.info.backend_pid

        def expiry() -> None:
            try:
                with ready.transaction():
                    heads.expire(ready, now)
            except BaseException as error:  # reported below
                failures.append(error)

        thread = threading.Thread(target=expiry)
        blocked = False
        try:
            with relay.transaction():
                heads.doubted(relay, low, branch=None, plain=True, github_id=1, now=now)  # the lower id first
                thread.start()
                # the lock manager's live view (`pg_stat_activity` keeps one snapshot per transaction)
                waited = "SELECT %s = ANY(pg_blocking_pids(%s))"
                deadline = time.monotonic() + 10
                while not blocked and time.monotonic() < deadline:
                    blocked = relay.execute(waited, (relay.info.backend_pid, pid)).fetchone() == (True,)
                    time.sleep(0 if blocked else 0.05)
                heads.doubted(relay, high, branch=None, plain=True, github_id=1, now=now)
        except psycopg.errors.DeadlockDetected as error:
            failures.append(error)
        thread.join(timeout=30)
    assert failures == [], f"the expiry and the relay's signs waited for each other in a circle: {failures}"
    assert blocked, "the expiry never waited for the relay's lock of the lower id: it locked nothing"
    doubts = writer.execute(
        "SELECT count(*) FROM hub.core_repo WHERE id IN (%s, %s) AND ancestry_doubt_at IS NOT NULL", (low, high)
    )
    assert doubts.fetchone() == (2,)
    signed = writer.execute(
        "SELECT ancestry_doubt_at = ancestry_read_at - make_interval(secs => %s) + interval '1 microsecond'"
        " FROM hub.core_repo WHERE id = %s",
        (heads.WINDOW_S, third),
    )
    assert signed.fetchone() == (True,), "the expiry did not sign the third due row, which the relay never signs"
