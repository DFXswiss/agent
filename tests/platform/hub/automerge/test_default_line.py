"""U-HUB-automerge: the line of a core repository's default branch, against which a merge owner's head proof counts. A
head counts only when the hub's own read found it, or a later head of a chain of plain pushes from it, on the default
branch, with the newest row still the newest: at once when the read found exactly the head of a waiting newest row,
otherwise a read that began `heads.STALE_S` seconds after the newest row; a delivery alone never makes a head count,
and any doubt about the order ends the line (ADR-695 addendum of 2026-12-29, Review 2 of #4414, Reviews 1 of #4440;
`agent_hub.automerge.heads.default_pushed`, `heads.confirm_default`, `hub.core_default_line`).

- finding 1 of #4414 (HIGH): a forced push from B back to A, then a delayed delivery C->B, made B the newest head of a
  new line; the exact order, and generated orders of forced, delayed, doubled and lost deliveries, stale answers and
  GitHub's clock ahead or behind, never count a commit GitHub's branch does not contain;
- Review 1 of #4440, finding 1: a delivery known to be out of order names no head, so a stale answer cannot confirm it;
- Review 1 of #4440, finding 2: GitHub's clock ahead or behind the hub's, a late payload with the time of a later push
  and a tie of seconds never let a late delivery extend a confirmed line;
- Review 1 of #4440, item 3: a read that finds another head than a holding line's newest one ends the line;
- Review 1 of #4440, item 5: after a gap or a late delivery that named no head, a read that finds the newest counted
  head again lets the same line go on;
- Review 1 of #4440 at 6339649d, the liveness invariant: with deliveries in order and correct answers every head of a
  train of pushes counts with the read its own push queues, at the latest with the read of the next push, also with
  pushes 5, 30 or 60 s apart, reads overtaken, missed or delayed; a late copy after a waiting head keeps the line;
- Review 1 of #4440 at 362b5d17, item 2: after a lost delivery, a reversed pair, a tie or a too new time a train counts
  again a minute after the doubt (a chain from its head), and a late rewound push with a chain from it stays blocked;
- findings 2 to 6 of #4414: a new repository's line from the reads, gaps and repeated deliveries, the lock, a switched
  default branch, one index probe per proof;
- the measuring run tr-aa033694d01e of #4440: the proof reads each head once, with the same answer for every kind of
  way back (`CHAIN_CASES`)."""

from __future__ import annotations

import random
from dataclasses import dataclass, field
from typing import Any
from uuid import UUID

import psycopg
import pytest

from agent_hub.automerge import heads
from tests.platform.hub.automerge.support import NUMBER
from tests.platform.hub.automerge.test_hubdecide import hub_pass, requests
from tests.platform.hub.automerge.test_merge_owner_authority import (
    NEXT,
    delivered,
    engine_reset,
    fresh_memory,
    fresh_told,
    head_of,
    opened_at_the_write,
    owners_pull,
    read_found,
    recorded,
    scene_repo,
    wrote,
)
from tests.platform.hub.automerge.test_merge_owners import BASE
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.contexts.support import Checkpoints
from tests.platform.hub.device.support import Fleet
from tests.platform.hub.operations.support import Ops
from tests.platform.hub.seeding import storing

__all__ = ["engine_reset", "fresh_memory", "fresh_told", "recorded"]  # the neighbours' fixtures

A, B, C, X = "a1" * 20, "b2" * 20, "c3" * 20, "e5" * 20
"""Heads of the scene's default branch in the order of finding 1, and a head a forced push leaves."""
MAIN = "main"
STEP = 120
"""Seconds between two events of a test: more than the minute a delivery gap counts before a read."""


@pytest.fixture
def ops(checkpoints: Checkpoints, fleet: Fleet) -> Ops:
    return Ops(checkpoints.outbox, fleet)


def tick(checkpoints: Checkpoints, seconds: int = STEP) -> int:
    """Advance the hub's clock; GitHub's time of a push made now (epoch seconds)."""
    return int(checkpoints.outbox.desk.hub.clock.advance(seconds).timestamp())


def current(checkpoints: Checkpoints) -> list[str]:
    """The heads a proof counts on the scene's repository's current line (`hub.core_default_line`, up to the line's
    newest read row, `checked`), each once in the order the line got it; none in doubt."""
    repo, _branch = scene_repo(checkpoints)
    rows = checkpoints.outbox.desk.rows(
        "SELECT d.sha FROM hub.core_default_head d WHERE d.repo_id = %s AND d.line = hub.core_default_line(%s)"
        " AND d.id <= (SELECT n.checked FROM hub.core_default_head n WHERE n.repo_id = %s ORDER BY n.id DESC LIMIT 1)"
        " ORDER BY d.id",
        repo,
        repo,
        repo,
    )
    return list(dict.fromkeys(str(row[0]) for row in rows))


def line_of(checkpoints: Checkpoints) -> int | None:
    repo, _branch = scene_repo(checkpoints)
    [(line,)] = checkpoints.outbox.desk.rows("SELECT hub.core_default_line(%s)", repo)
    return None if line is None else int(line)


def newest(checkpoints: Checkpoints) -> heads.Newest:
    repo, _branch = scene_repo(checkpoints)
    with storing(checkpoints.outbox.desk.hub.pool) as connection:
        kept = heads.newest(connection, repo)
    assert kept is not None
    return kept


def confirmed(checkpoints: Checkpoints, tip: str, branch: str = MAIN, pushed: int | None = None) -> None:
    """The hub's reads found the default branch at `tip` and the line counts it (a first read of a repository without
    rows, or one after a doubt that named another head, only names the head)."""
    read_found(checkpoints, tip, branch=branch, pushed=pushed)
    read_found(checkpoints, tip, branch=branch, pushed=pushed)
    assert current(checkpoints)[-1:] == [tip]


def proved_against(checkpoints: Checkpoints, ops: Ops, base: str) -> str:
    """The owner's finished pull request whose present head the owner's task pushed, measured against `base` of the
    default branch; its head."""
    owners_pull(checkpoints, proved=False)
    _branch, sha = head_of(checkpoints)
    wrote(checkpoints, ops, "owner", sha, [], base=base, line=False)
    opened_at_the_write(checkpoints)
    return sha


def proves(checkpoints: Checkpoints) -> bool:
    """Whether `hub.core_head_chain` proves the owner's present head now."""
    repo, _kept = scene_repo(checkpoints)
    branch, sha = head_of(checkpoints)
    [(found,)] = checkpoints.outbox.desk.rows("SELECT hub.core_head_chain(%s, %s, %s) IS NOT NULL", repo, branch, sha)
    return bool(found)


def gap(checkpoints: Checkpoints, at: Any) -> None:
    """GitHub's list of deliveries names a push of the scene's repository the hub never stored, sent at `at`
    (`hub.gh_delivery_gap`, as the ledger keeps it)."""
    checkpoints.outbox.desk.execute(
        "INSERT INTO hub.gh_delivery_gap (hook, delivery_id, event, http_status, reason, delivered_at, listed_at,"
        " repository_id) SELECT 'app:1', gen_random_uuid()::text, 'push', 0, 'failed', %s, now(), r.github_id"
        " FROM hub.core_repo r JOIN hub.core_pull p ON p.repo_id = r.id WHERE p.number = %s",
        at,
        NUMBER,
    )


# ------------------------------------------------------------------ finding 1 of #4414, ordinary pushes


def test_a_delayed_delivery_after_a_forced_push_back_proves_nothing(checkpoints: Checkpoints, ops: Ops) -> None:
    """Finding 1 of Review 2 of #4414 (HIGH), the exact order: the default branch goes from A to B, is forced back to
    A, and then a delayed delivery C->B arrives. Before, it began a line at B, a commit GitHub's branch no longer has,
    and the owner's clean proof measured against B counted again. Now B only waits for a read, the forced push and the
    delivery out of order end the line, the reads find A, so B never counts, and the owner's next push measured
    against A merges without a person."""
    sha = proved_against(checkpoints, ops, B)
    confirmed(checkpoints, A)
    before_the_force = tick(checkpoints, 30)  # short steps: the facts of the pull request stay fresh
    delivered(checkpoints, before=A, after=B, pushed=before_the_force)
    assert current(checkpoints) == [A]  # B waits for a read
    tick(checkpoints, 30)
    delivered(checkpoints, before=B, after=A, forced=True)
    tick(checkpoints, 30)
    delivered(checkpoints, before=C, after=B, pushed=before_the_force)  # the delayed delivery of an older push
    assert current(checkpoints) == []
    assert newest(checkpoints).sha is None  # known to be out of order: it names no head
    assert hub_pass(checkpoints) == 0
    confirmed(checkpoints, A)  # each read begins a minute after the row before it
    assert B not in current(checkpoints)
    assert hub_pass(checkpoints) == 0
    assert requests(checkpoints) == 0
    wrote(checkpoints, ops, "owner", sha, [], base=A, line=False)  # the owner's next push, measured against A
    assert hub_pass(checkpoints) == 1


def test_ordinary_pushes_keep_the_exemption_and_count_with_the_next_read(checkpoints: Checkpoints, ops: Ops) -> None:
    """Pushes that each start at the kept head keep the line, in the delivery's transaction: the owner's proof
    measured against the head the line began with still counts. Their heads wait; the next read that finds the newest
    of them counts it and every one before it, so a proof measured against an intermediate head counts too."""
    sha = proved_against(checkpoints, ops, BASE)
    confirmed(checkpoints, BASE)
    for before, after in ((BASE, A), (A, B), (B, NEXT)):
        tick(checkpoints)
        delivered(checkpoints, before=before, after=after)
    assert current(checkpoints) == [BASE]
    assert hub_pass(checkpoints) == 1
    assert requests(checkpoints) == 1
    assert read_found(checkpoints, NEXT)
    assert current(checkpoints) == [BASE, A, B, NEXT]
    wrote(checkpoints, ops, "owner", sha, [], base=B, line=False)
    assert proves(checkpoints)


# ------------------------------------------------------------------ Review 1 of #4440, findings 1 and 2


def test_a_stale_answer_never_confirms_a_delivery_known_to_be_out_of_order(checkpoints: Checkpoints, ops: Ops) -> None:
    """Review 1 of #4440, finding 1 (merge blocker): A->B pushed at t0, its delivery delayed; B->A forced at t1 and
    delivered; the late A->B arrives with `pushed` t0, older than the stamp. On 62c40e15 it wrote a doubt row with B as
    the newest head, and a stale answer B of a replica began a line at B. Now the row names no head (`sha` null), the
    stale answer only adds a doubt with B, and B never counts."""
    proved_against(checkpoints, ops, B)
    confirmed(checkpoints, A)
    t0 = tick(checkpoints)  # A->B pushed, its delivery delayed
    tick(checkpoints)
    delivered(checkpoints, before=B, after=A, forced=True)
    delivered(checkpoints, before=A, after=B, pushed=t0)  # the late delivery
    assert newest(checkpoints).sha is None
    assert not read_found(checkpoints, B)  # a replica's stale answer
    assert B not in current(checkpoints)
    assert not proves(checkpoints)
    assert not read_found(checkpoints, A)
    assert read_found(checkpoints, A)
    assert current(checkpoints) == [A]
    assert not proves(checkpoints)
    assert hub_pass(checkpoints) == 0


@pytest.mark.parametrize(
    ("skew", "late_payload"),
    [(30, False), (-30, False), (600, False), (30, True), (-30, True)],
)
def test_a_late_delivery_never_extends_a_confirmed_line_whatever_its_time(
    checkpoints: Checkpoints, ops: Ops, skew: int, late_payload: bool
) -> None:
    """Review 1 of #4440, finding 2 (merge blocker): the read's stamp was the hub's clock plus 10 s against GitHub's
    `pushed_at`; with GitHub's clock ahead (`skew`) a late A->B continued the line the read began at A to the foreign
    B. Now the read's stamp is GitHub's `pushedAt` of the same answer, and a delivery never makes a head count: a late
    A->B older than the stamp ends the line and names no head (the next read that finds A lets the same line go on),
    and one whose payload names the time of a later push to another branch (`late_payload`) only waits, so the next
    read that finds A ends that line. B never counts, at no step."""
    proved_against(checkpoints, ops, B)
    github = tick(checkpoints, 0) + skew  # GitHub's clock
    confirmed(checkpoints, A, pushed=github)
    tick(checkpoints)
    t0 = github + STEP  # A->B pushed, its delivery delayed
    tick(checkpoints, 2)
    t1 = t0 + 2
    delivered(checkpoints, before=B, after=A, forced=True, pushed=t1)  # forced back, delivered at once
    assert current(checkpoints) == []
    assert read_found(checkpoints, A, pushed=t1)  # the read after the forced push begins a line at A
    line = line_of(checkpoints)
    assert current(checkpoints) == [A]
    delivered(checkpoints, before=A, after=B, pushed=t1 + 500 if late_payload else t0)
    assert B not in current(checkpoints)
    assert not proves(checkpoints)
    if late_payload:
        assert current(checkpoints) == [A]  # B waits and does not count
        assert not read_found(checkpoints, A, pushed=t1 + 500)  # the read finds A: B is not the branch's head
        assert current(checkpoints) == []
        assert read_found(checkpoints, A, pushed=t1 + 500)
    else:
        assert current(checkpoints) == []
        assert newest(checkpoints).sha is None
        assert read_found(checkpoints, A, pushed=t1)  # item 5: the same line goes on
        assert line_of(checkpoints) == line
    assert current(checkpoints)[-1:] == [A]
    assert B not in current(checkpoints)
    assert not proves(checkpoints)


def test_a_push_in_the_same_second_as_the_stamp_never_keeps_the_line(checkpoints: Checkpoints, ops: Ops) -> None:
    """Review 1 of #4440, finding 2: a delivery whose `pushed` equals the stamp could be the late copy of the push the
    read already saw, so a tie is no newer: it ends the line and names its head, which the next read confirms."""
    proved_against(checkpoints, ops, BASE)
    stamp = tick(checkpoints, 0)
    confirmed(checkpoints, BASE, pushed=stamp)
    delivered(checkpoints, before=BASE, after=NEXT, pushed=stamp)
    assert current(checkpoints) == []
    kept = newest(checkpoints)
    assert (kept.line, kept.sha, kept.clean) == (None, NEXT, False)
    assert read_found(checkpoints, NEXT)
    assert current(checkpoints) == [NEXT]


@pytest.mark.parametrize("pushed", [None, "older"])
def test_a_delivery_without_a_time_or_with_an_older_one_names_no_head(
    checkpoints: Checkpoints, ops: Ops, pushed: str | None
) -> None:
    """Review 1 of #4440, finding 1: a delivery that names no GitHub time of the push, or an older one than the
    stamp, cannot be ordered: it ends the line and names no head; it stays clean (a plain push), so a read that finds
    the newest counted head again lets the same line go on."""
    proved_against(checkpoints, ops, BASE)
    stamp = tick(checkpoints, 0)
    confirmed(checkpoints, BASE, pushed=stamp)
    line = line_of(checkpoints)
    repo, branch = scene_repo(checkpoints)
    desk = checkpoints.outbox.desk
    with storing(desk.hub.pool) as connection:
        when = None if pushed is None else stamp - 1
        now = desk.hub.clock()
        heads.default_pushed(connection, repo, branch, before=BASE, after=NEXT, forced=False, pushed=when, now=now)
    kept = newest(checkpoints)
    assert (kept.line, kept.sha, kept.clean) == (None, None, True)
    assert current(checkpoints) == []
    assert read_found(checkpoints, BASE)
    assert line_of(checkpoints) == line


# ------------------------------------------------------------------ Review 1 of #4440, items 3 and 5


def test_a_read_that_finds_another_head_ends_a_holding_line(checkpoints: Checkpoints, ops: Ops) -> None:
    """Review 1 of #4440, item 3: the delivery of a forced push from A to X is lost and the ledger has not listed it
    yet; the line still holds. A read that begins a minute after the newest row and finds X ends it at once with a doubt
    naming X; the next read begins a line at X. A read that began within the minute decides nothing."""
    proved_against(checkpoints, ops, A)
    confirmed(checkpoints, A)
    assert proves(checkpoints)
    repo, branch = scene_repo(checkpoints)
    delivered(checkpoints, before=A, after=B)  # B waits
    started = checkpoints.outbox.desk.hub.clock()
    with storing(checkpoints.outbox.desk.hub.pool) as connection:
        mark = heads.newest(connection, repo)
        assert mark is not None
        early = heads.confirm_default(connection, repo, branch=branch, tip=X, mark=mark.id, started=started)
    assert not early
    assert newest(checkpoints).id == mark.id  # nothing written within the minute
    assert not read_found(checkpoints, X)  # B was forced away to X, that delivery lost
    assert current(checkpoints) == []
    assert not proves(checkpoints)
    assert read_found(checkpoints, X)
    assert current(checkpoints) == [X]


@pytest.mark.parametrize("how", ["a delivery gap", "a late delivery of an older push", "a second hook's late copy"])
def test_the_same_line_goes_on_after_a_doubt_that_rewound_nothing(checkpoints: Checkpoints, ops: Ops, how: str) -> None:
    """Review 1 of #4440, item 5: a gap, a late delivery of an older push, or a second hook's late copy of one, ends
    the line; every head of a valid line is an ancestor of its newest read head, so a read that begins a minute after
    the doubt and finds the branch still at that head proves them all still in the branch: the same line goes on, and
    the owner's proof measured against an earlier head of it counts again without a push."""
    proved_against(checkpoints, ops, BASE)
    stamp = tick(checkpoints, 0)
    confirmed(checkpoints, BASE, pushed=stamp)
    tick(checkpoints)
    delivered(checkpoints, before=BASE, after=NEXT, pushed=stamp + STEP)
    assert read_found(checkpoints, NEXT, pushed=stamp + STEP)
    line = line_of(checkpoints)
    assert current(checkpoints) == [BASE, NEXT]
    assert proves(checkpoints)
    tick(checkpoints)
    if how == "a delivery gap":
        gap(checkpoints, checkpoints.outbox.desk.hub.clock())
    elif how == "a late delivery of an older push":
        delivered(checkpoints, before=A, after=BASE, pushed=stamp - STEP)
    else:
        delivered(checkpoints, before=BASE, after=NEXT, pushed=stamp + STEP)  # a copy of the newest push: nothing
        assert current(checkpoints) == [BASE, NEXT]
        delivered(checkpoints, before=A, after=BASE, pushed=stamp)  # the late copy of the push to BASE
    assert current(checkpoints) == []
    assert not proves(checkpoints)
    tick(checkpoints)  # the read begins more than a minute after the push the gap names
    assert read_found(checkpoints, NEXT)
    assert line_of(checkpoints) == line
    assert current(checkpoints) == [BASE, NEXT]
    assert proves(checkpoints)


@pytest.mark.parametrize("how", ["forced away and back", "a delivery that names another newer head"])
def test_a_forced_push_or_another_head_begins_a_new_line(checkpoints: Checkpoints, ops: Ops, how: str) -> None:
    """Review 1 of #4440, item 5, its limits: after a forced push, or a delivery that names another newer head, the
    branch may have lost heads of the line meanwhile, so a read that finds the newest read head again begins a new line
    there; the heads of the old line no longer count."""
    proved_against(checkpoints, ops, BASE)
    stamp = tick(checkpoints, 0)
    confirmed(checkpoints, BASE, pushed=stamp)
    tick(checkpoints)
    delivered(checkpoints, before=BASE, after=NEXT, pushed=stamp + STEP)
    assert read_found(checkpoints, NEXT, pushed=stamp + STEP)
    line = line_of(checkpoints)
    tick(checkpoints)
    if how == "forced away and back":
        delivered(checkpoints, before=NEXT, after=X, forced=True, pushed=stamp + 2 * STEP)
        delivered(checkpoints, before=X, after=NEXT, forced=True, pushed=stamp + 2 * STEP + 1)
        assert read_found(checkpoints, NEXT)
    else:
        delivered(checkpoints, before=A, after=X, pushed=stamp + 2 * STEP)  # a push from elsewhere, a newer head
        assert not read_found(checkpoints, NEXT)
        assert read_found(checkpoints, NEXT)
    assert line_of(checkpoints) not in {None, line}
    assert current(checkpoints) == [NEXT]
    assert not proves(checkpoints)


# ------------------------------------------------------------------ Review 1 of #4440 at 6339649d: liveness


def read_at_once(checkpoints: Checkpoints, tip: str, mark: int | None = None) -> bool:
    """The hub's read that begins now, without waiting, and found the default branch at `tip` (`heads.confirm_default`,
    as the reader calls it); `mark` the newest row's ID it kept before it asked GitHub, the newest one now unless
    named; whether a head joined the line."""
    desk = checkpoints.outbox.desk
    repo, branch = scene_repo(checkpoints)
    kept = newest(checkpoints).id if mark is None else mark
    with storing(desk.hub.pool) as connection:
        joined = heads.confirm_default(connection, repo, branch=branch, tip=tip, mark=kept, started=desk.hub.clock())
    if joined:
        heads.decide_again(repo)
    return joined


def counting_read(checkpoints: Checkpoints, counted_at: dict[str, int], tip: str, mark: int | None = None) -> bool:
    """`read_at_once`, and the hub's time (epoch seconds) at which each head of the current line first counted."""
    joined = read_at_once(checkpoints, tip, mark)
    now = tick(checkpoints, 0)
    for sha in current(checkpoints):
        counted_at.setdefault(sha, now)
    return joined


def test_a_new_head_counts_with_the_read_its_own_push_queues(checkpoints: Checkpoints, ops: Ops) -> None:
    """Review 1 of #4440 at 6339649d, merge blocker: the minute counted from the newest row, and every push is a new
    row, so with pushes less than a minute apart no read ever counted a new head. Now a read that finds exactly the head
    of a waiting newest row counts it at once: the read the push queues, two seconds after its delivery. A read within
    the minute that finds another head writes nothing, and a doubt still waits for the minute."""
    sha = proved_against(checkpoints, ops, BASE)
    confirmed(checkpoints, BASE)
    tick(checkpoints, 10)
    delivered(checkpoints, before=BASE, after=A)
    tick(checkpoints, 2)
    kept = newest(checkpoints)
    assert not read_at_once(checkpoints, BASE)  # a stale answer within the minute: nothing written
    assert newest(checkpoints).id == kept.id
    assert read_at_once(checkpoints, A), "the read the push queued did not count its head"
    assert current(checkpoints) == [BASE, A]
    wrote(checkpoints, ops, "owner", sha, [], base=A, line=False)
    assert proves(checkpoints)
    tick(checkpoints, 2)
    delivered(checkpoints, before=A, after=X, forced=True)
    tick(checkpoints, 2)
    assert not read_at_once(checkpoints, X)  # a doubt: only a read a minute after it decides
    assert current(checkpoints) == []


@pytest.mark.parametrize("then", ["the next push", "a read of the waiting head"])
def test_a_late_copy_after_a_waiting_head_lets_the_same_line_go_on(
    checkpoints: Checkpoints, ops: Ops, then: str
) -> None:
    """Review 1 of #4440 at 6339649d, item 2: a second hook's late copy of an older push after a waiting head was no
    clean doubt, since clean needed the line's newest row to be a read, so a new line began and every older proof
    dropped. Now it is clean after a waiting row too: the next plain push from the line's newest head waits on the same
    line without a read row (nothing counts until a read), and the read that finds it, or a read that finds the waiting
    head, counts every waiting head on the same line; each is an ancestor of the head found."""
    proved_against(checkpoints, ops, BASE)
    stamp = tick(checkpoints, 0)
    confirmed(checkpoints, BASE, pushed=stamp)
    line = line_of(checkpoints)
    tick(checkpoints, 5)
    delivered(checkpoints, before=BASE, after=A)  # A waits
    tick(checkpoints, 5)
    delivered(checkpoints, before=X, after=BASE, pushed=stamp - 1)  # a second hook's late copy of an older push
    kept = newest(checkpoints)
    assert (kept.line, kept.sha, kept.clean) == (None, None, True)
    assert current(checkpoints) == []
    if then == "the next push":
        tick(checkpoints, 5)
        delivered(checkpoints, before=A, after=B)
        kept = newest(checkpoints)
        assert (kept.line, kept.sha, kept.read, kept.checked) == (line, B, False, None)
        assert current(checkpoints) == []  # no read row stands: nothing counts yet
        tick(checkpoints, 2)
        assert read_at_once(checkpoints, B)
        assert current(checkpoints) == [BASE, A, B]
    else:
        assert not read_at_once(checkpoints, A)  # a clean doubt still waits for the minute
        assert read_found(checkpoints, A)
        assert current(checkpoints) == [BASE, A]
    assert line_of(checkpoints) == line
    assert proves(checkpoints)


@pytest.mark.parametrize("every", [5, 30, 60])
def test_every_head_of_a_train_counts_at_the_latest_with_the_read_of_the_next_push(
    checkpoints: Checkpoints, every: int
) -> None:
    """Review 1 of #4440 at 6339649d, the liveness invariant: pushes `every` seconds apart for 30 minutes, delivered in
    order, each queuing a read that finds its head two seconds later; every 7th read is overtaken by the next push's
    delivery while GitHub answers, every 11th is missed, every 13th runs only after the next push's delivery (a merged
    or delayed queue), and a periodic read comes every minute. Every head counts with its own read, at the latest with
    the next read that runs, so with the read of the next push or the periodic one; the delays are printed."""
    owners_pull(checkpoints, proved=False)  # the scene's core repository with the owner's pull request
    confirmed(checkpoints, BASE)
    pushed_at: dict[str, int] = {}
    counted_at: dict[str, int] = {}
    own: set[str] = set()
    tip, delayed = BASE, False
    overtaken: tuple[str, int] | None = None
    periodic = tick(checkpoints, 0) + 60
    for number in range(1, 1800 // every + 1):
        after = format(number, "040x")
        pushed_at[after] = tick(checkpoints, every - 2)
        delivered(checkpoints, before=tip, after=after)
        tip = after
        if overtaken is not None:  # it asked GitHub before this delivery and decides after it: nothing
            assert not counting_read(checkpoints, counted_at, *overtaken)
            overtaken = None
        if delayed:  # the read of the push before runs only now and finds this push's head
            counting_read(checkpoints, counted_at, tip)
            delayed = False
        tick(checkpoints, 2)
        if number % 7 == 0:
            overtaken = (tip, newest(checkpoints).id)
        elif number % 11 == 0:
            pass  # its queue entry is missed
        elif number % 13 == 0:
            delayed = True
        else:
            counting_read(checkpoints, counted_at, tip)
            own.add(tip)
            assert set(pushed_at) <= set(current(checkpoints)), (every, number)
        if tick(checkpoints, 0) >= periodic:
            counting_read(checkpoints, counted_at, tip)
            periodic += 60
    tick(checkpoints, 2)
    counting_read(checkpoints, counted_at, tip)
    assert set(pushed_at) <= set(counted_at), every
    delays = [counted_at[sha] - pushed_at[sha] for sha in pushed_at]
    assert all(counted_at[sha] - pushed_at[sha] <= 2 for sha in own), "a head missed its own read"
    assert max(delays) <= 60 + every + 2, (every, max(delays))
    print(
        f"train every {every} s: {len(delays)} heads, delay to count max {max(delays)} s,"
        f" mean {sum(delays) / len(delays):.1f} s, {len(own)} counted by their own read within 2 s"
    )


# ------------------------------------------------------------------ Review 1 of #4440 at 362b5d17: after a doubt


def troubled_delivery(checkpoints: Checkpoints, how: str, pushes: list[tuple[str, str, int]], every: int) -> None:
    """Deliver the newest of the train's pushes `pushes` (before, after, GitHub's time), with the doubt `how` at push
    `TROUBLE`: its delivery lost, held back until after the next push's (`reversed`), with the time of the push before
    (`tie`), or with the time of a later push to another branch (`too new`)."""
    before, after, pushed = pushes[-1]
    at_trouble = len(pushes) == TROUBLE
    if at_trouble and how in {"lost", "reversed"}:
        return
    if at_trouble and how == "tie":
        pushed = pushes[-2][2]
    if at_trouble and how == "too new":
        pushed += every + 7
    delivered(checkpoints, before=before, after=after, pushed=pushed)
    if how == "reversed" and len(pushes) == TROUBLE + 1:
        held_before, held_after, held_pushed = pushes[-2]
        delivered(checkpoints, before=held_before, after=held_after, pushed=held_pushed)


TROUBLE = 20
"""The push of the train whose delivery brings the doubt (`troubled_delivery`)."""


@pytest.mark.parametrize("how", ["lost", "reversed", "tie", "too new"])
@pytest.mark.parametrize("every", [5, 30])
def test_a_train_after_a_doubt_counts_again_a_minute_after_the_doubt(
    checkpoints: Checkpoints, every: int, how: str
) -> None:
    """Review 1 of #4440 at 362b5d17, item 2: after a doubt the minute counted from the newest row, so a new line waited
    for a pause of a minute in the pushes. Now it counts from the doubt: plain pushes chained from the doubt's head wait
    on a chain, and the first read a minute after the doubt that finds exactly the newest of them begins the line with
    all of them. A lost delivery, two deliveries in reverse order, a tie of `pushed_at` or a payload with a later push's
    time amid pushes `every` seconds apart (each with its read two seconds later, a periodic read every minute): the
    train counts again within a minute and a few pushes of the doubt, and every head after that with its own read."""
    owners_pull(checkpoints, proved=False)
    confirmed(checkpoints, BASE)
    pushes: list[tuple[str, str, int]] = []
    tip, trouble, doubted, again = BASE, 0, False, 0
    for number in range(1, TROUBLE + 600 // every + 1):
        after = format(number, "040x")
        pushes.append((tip, after, tick(checkpoints, every - 2)))
        troubled_delivery(checkpoints, how, pushes, every)
        tip = after
        if number == TROUBLE:
            trouble = tick(checkpoints, 0)
        tick(checkpoints, 2)
        read_at_once(checkpoints, tip)
        counts = current(checkpoints)[-1:] == [tip]
        if number < TROUBLE or again:
            assert counts, (every, how, number)  # before the doubt, and after the train counts again
        elif not counts:
            doubted = True
        elif doubted:
            again = tick(checkpoints, 0)
    assert again, (every, how)
    print(f"after a doubt ({how}, every {every} s): the train counts again {again - trouble} s after the doubt")
    assert again - trouble <= 60 + 4 * every + 2, (every, how, again - trouble)


def test_a_late_rewound_push_and_a_chain_from_it_never_count_before_a_minute_after_the_doubt(
    checkpoints: Checkpoints, ops: Ops
) -> None:
    """Review 1 of #4440 at 362b5d17, the order that stays blocked: X was pushed and forced away to Z long ago; a late
    delivery of a push to X (with a skewed time) and a plain chain X->Y follow; a replica's answer up to a minute old
    still shows Y. Beginning at once would count Y. The chain waits for a read a minute after the doubt, and such a
    read finds Z (assumption 1), so Y never counts and Z begins the line."""
    proved_against(checkpoints, ops, BASE)
    confirmed(checkpoints, A)
    tick(checkpoints)
    delivered(checkpoints, before=B, after=X, pushed=tick(checkpoints, 0) + 90)  # late and skewed: starts elsewhere
    tick(checkpoints, 5)
    delivered(checkpoints, before=X, after=C, pushed=tick(checkpoints, 0) + 95)  # the plain chain X -> Y
    for _ in range(10):
        tick(checkpoints, 5)
        assert not read_at_once(checkpoints, C)  # an answer up to a minute old
        assert current(checkpoints) == []
    tick(checkpoints, 5)
    assert not read_at_once(checkpoints, NEXT)  # a minute after the doubt: GitHub's branch is at Z
    assert C not in current(checkpoints)
    confirmed(checkpoints, NEXT)
    assert C not in current(checkpoints)
    assert not proves(checkpoints)


# ------------------------------------------------------------------ generated orders


@dataclass
class Branch:
    """The default branch as GitHub has it in a generated order: each commit with every commit it contains."""

    seed: int
    tip: str = ""
    contains: dict[str, frozenset[str]] = field(default_factory=dict)
    made: int = 0

    def commit(self, parent: str | None) -> str:
        self.made += 1
        sha = format(self.seed * 100_000 + self.made, "040x")
        self.contains[sha] = frozenset({sha}) | (self.contains[parent] if parent is not None else frozenset())
        return sha


@dataclass(frozen=True)
class Push:
    """A push GitHub made and sends as a delivery; `pushed` its time by GitHub's clock."""

    before: str | None
    after: str
    forced: bool
    pushed: int


class Generated:
    """The hub's side of a generated order: deliveries and reads through `heads`, as the hand-off and the reader call
    them, on one default branch of the scene's repository. GitHub's clock is `skew` seconds ahead of the hub's (behind
    for a negative one). `dense`: the steps follow each other 5 to 45 seconds apart, and each push delivered at once
    queues a read that finds GitHub's head two seconds later."""

    def __init__(self, checkpoints: Checkpoints, seed: int, *, dense: bool = False) -> None:
        self.dense = dense
        self.checkpoints = checkpoints
        self.desk = checkpoints.outbox.desk
        self.repo, _kept = scene_repo(checkpoints)
        self.name = f"main-{seed}"
        self.chance = random.Random(seed)  # a reproducible order, no secret
        self.skew = self.chance.choice([-90, -30, -11, 0, 11, 30, 90])
        self.branch = Branch(seed)
        self.late: list[Push] = []
        self.newest_push: int | None = None
        self.desk.execute("UPDATE hub.core_repo SET default_branch = %s WHERE id = %s", self.name, self.repo)

    def github_now(self) -> int:
        return int(self.desk.hub.clock().timestamp()) + self.skew

    def pushed(self, step: str) -> None:
        """GitHub takes a push (`push`) or a forced push (`force`, back to an older head or onto a rewritten one), or
        the hub's read asks GitHub right before either and writes after its delivery (`overlap`), or asks within the
        minute after it and gets the answer before it (`stale`); the push is delivered at once, late (some with the time
        of a later push in the payload), twice or never (a delivery gap)."""
        chance, branch = self.chance, self.branch
        mark, seen, started, known = self.mark(), branch.tip, self.desk.hub.clock(), self.newest_push
        if step == "force" or (step in {"overlap", "stale"} and chance.random() < 0.5):
            target = chance.choice(sorted(branch.contains[branch.tip]))
            after = target if chance.random() < 0.5 else branch.commit(target)
            push = Push(branch.tip, after, True, self.github_now())
        else:
            push = Push(branch.tip, branch.commit(branch.tip), False, self.github_now())
        branch.tip = push.after
        self.newest_push = push.pushed
        fate = chance.choices(["now", "late", "twice", "lost"], weights=[5, 2, 1, 1])[0]
        if fate in {"now", "twice"}:  # some payloads tie the time of the push before or name a later push's
            payload = chance.choices([push.pushed, known or push.pushed, push.pushed + 20], weights=[6, 1, 1])[0]
            self.deliver(Push(push.before, push.after, push.forced, payload))
        if fate in {"late", "twice"}:
            self.late.insert(chance.randrange(len(self.late) + 1), push)
        if fate == "lost":
            gap(self.checkpoints, started)
        if self.dense and fate in {"now", "twice"} and step in {"push", "force"}:
            self.desk.hub.clock.advance(2)
            self.read(branch.tip)  # the read the delivery queued
        if step == "overlap":
            self.confirm(seen, mark, started, known)
        if step == "stale":
            self.desk.hub.clock.advance(30)
            self.confirm(seen, self.mark(), self.desk.hub.clock(), known)

    def deliver_late(self) -> None:
        """One of the late deliveries arrives, any of them; some payloads name the time of a later push."""
        if self.late:
            push = self.late.pop(self.chance.randrange(len(self.late)))
            if self.chance.random() < 0.3:
                push = Push(push.before, push.after, push.forced, self.github_now())
            self.deliver(push)

    def deliver(self, push: Push) -> None:
        with storing(self.desk.hub.pool) as connection:
            heads.default_pushed(
                connection,
                self.repo,
                self.name,
                before=push.before,
                after=push.after,
                forced=push.forced,
                pushed=push.pushed,
                now=self.desk.hub.clock(),
            )

    def mark(self) -> int | None:
        with storing(self.desk.hub.pool) as connection:
            kept = heads.newest(connection, self.repo)
        return None if kept is None else kept.id

    def confirm(self, tip: str, mark: int | None, started: Any, pushed: int | None) -> None:
        """The read's decision; `pushed` the `pushedAt` its answer named (GitHub's newest push time then)."""
        with storing(self.desk.hub.pool) as connection:
            joined = heads.confirm_default(
                connection, self.repo, branch=self.name, tip=tip, mark=mark, started=started, pushed=pushed
            )
        if joined:
            heads.decide_again(self.repo)

    def read(self, tip: str) -> None:
        started = self.desk.hub.clock()
        self.confirm(tip, self.mark(), started, self.newest_push)


def foreign(checkpoints: Checkpoints, branch: Branch) -> list[str]:
    """The counted heads of the current line GitHub's branch does not contain."""
    return [sha for sha in current(checkpoints) if sha not in branch.contains[branch.tip]]


@pytest.mark.parametrize("dense", [False, True])
@pytest.mark.parametrize("seed", range(32))
def test_generated_orders_of_deliveries_never_let_a_foreign_commit_onto_the_line(
    checkpoints: Checkpoints, seed: int, dense: bool
) -> None:
    """Finding 1 of #4414 and findings 1 and 2 of Review 1 of #4440, generated: pushes and forced pushes (back to an
    older head or onto a rewritten one), each delivered at once, late (some with the time of a later push in the
    payload), twice or never (a delivery gap), GitHub's clock ahead of or behind the hub's, with the hub's reads in
    between, reads that a delivery overtakes while GitHub answers, and stale answers within the minute after a push;
    `dense` with steps 5 to 45 seconds apart and the read each delivered push queues (Review 1 of #4440 at 6339649d).
    Whenever the hub holds every push GitHub made, delivered or listed as lost, and with steps two minutes apart also
    after every read, every counted head is a commit GitHub's branch contains (within the minute after a push whose
    delivery is still on its way, the line holds as before it: assumption 3); after the last delivery two reads count
    GitHub's head again, without a push."""
    owners_pull(checkpoints, proved=False)  # the scene's core repository with the owner's pull request
    hub = Generated(checkpoints, seed, dense=dense)
    branch = hub.branch
    branch.tip = branch.commit(None)
    hub.read(branch.tip)  # the branch is new to the hub: the first read names it, the second begins its line
    tick(checkpoints)
    hub.read(branch.tip)
    assert current(checkpoints) == [branch.tip]
    for _ in range(40):
        tick(checkpoints, hub.chance.choice([5, 15, 30, 45]) if dense else STEP)
        steps = ["push", "force", "read", "overlap", "stale", "deliver"]
        step = hub.chance.choices(steps, weights=[5, 2, 3, 1, 1, 3])[0]
        if step == "read":
            hub.read(branch.tip)
        elif step == "deliver":
            hub.deliver_late()
        else:
            hub.pushed(step)
        if (step == "read" and not dense) or not hub.late:  # a read, or the hub holds every push GitHub made
            assert foreign(checkpoints, branch) == [], (seed, step)
    while hub.late:
        hub.deliver_late()
    assert foreign(checkpoints, branch) == [], seed
    tick(checkpoints)
    hub.read(branch.tip)
    tick(checkpoints)
    hub.read(branch.tip)
    assert current(checkpoints)[-1:] == [branch.tip], seed


# ------------------------------------------------------------------ findings 2 to 6 of #4414


def test_a_quiet_default_branch_of_a_new_repository_gets_its_line_from_the_reads(
    checkpoints: Checkpoints, ops: Ops
) -> None:
    """Finding 2 of Review 2 of #4414: a repository listed anew whose default branch is not pushed had no line even
    after a successful read, so the owner's proven pull request waited until the branch moved. Now the hub's reads
    begin the line at the head they found, and the pull request merges without a push."""
    proved_against(checkpoints, ops, BASE)
    assert current(checkpoints) == []
    assert hub_pass(checkpoints) == 0
    assert not read_found(checkpoints, BASE, branch=MAIN)  # the first read names the head
    assert read_found(checkpoints, BASE, branch=MAIN)  # the second finds it again and begins the line
    assert hub_pass(checkpoints) == 1
    assert requests(checkpoints) == 1


@pytest.mark.parametrize("how", ["a delivery gap", "a repeated delivery of an older push"])
def test_a_lost_or_repeated_delivery_ends_the_line_until_the_next_read(
    checkpoints: Checkpoints, ops: Ops, how: str
) -> None:
    """Finding 3 of Review 2 of #4414: a push GitHub lists as delivered and the hub never stored may have rewritten the
    default branch, and a repeated delivery of an older push starts at the kept head without being the next push.
    Both end the line now; the next read of the repository lets it go on by itself."""
    proved_against(checkpoints, ops, BASE)
    read_at = tick(checkpoints, 0)
    confirmed(checkpoints, BASE, pushed=read_at)
    tick(checkpoints)
    if how == "a delivery gap":
        gap(checkpoints, checkpoints.outbox.desk.hub.clock())
    else:
        delivered(checkpoints, before=BASE, after=NEXT, pushed=read_at - STEP)
    assert current(checkpoints) == []
    assert hub_pass(checkpoints) == 0
    tick(checkpoints)
    assert read_found(checkpoints, BASE)
    assert hub_pass(checkpoints) == 1


def confirm_waiting(connection: psycopg.Connection[Any], repo: Any, mark: int | None, started: Any) -> bool:
    """A read's confirmation that waits at most 200 ms for the repository's lock."""
    with connection.transaction():
        connection.execute("SET LOCAL lock_timeout = '200ms'")
        return heads.confirm_default(connection, repo, branch=MAIN, tip=NEXT, mark=mark, started=started)


def test_a_read_waits_for_a_delivery_of_its_repository_and_confirms_nothing_it_overtook(
    checkpoints: Checkpoints, migrated_db: HubDatabase
) -> None:
    """Finding 4 of Review 2 of #4414: deliveries of one repository arrive in parallel, and a read's confirmation could
    be written beside a delivery whose transaction had not ended. Now each takes the repository's lock until its
    transaction ends: the read waits, and after the delivery's commit the read, which asked GitHub before it, decides
    nothing."""
    owners_pull(checkpoints, proved=False)  # the scene's core repository with the owner's pull request
    confirmed(checkpoints, BASE)
    repo, _branch = scene_repo(checkpoints)
    desk = checkpoints.outbox.desk
    started = desk.hub.clock.advance(heads.STALE_S)
    with storing(desk.hub.pool) as connection:
        kept = heads.newest(connection, repo)
    assert kept is not None
    role = migrated_db.writer_role
    with migrated_db.connect(role, autocommit=True) as first, migrated_db.connect(role, autocommit=True) as second:
        with first.transaction():
            values: dict[str, Any] = {"after": NEXT, "forced": True, "pushed": tick(checkpoints, 0), "now": started}
            heads.default_pushed(first, repo, MAIN, before=BASE, **values)
            with pytest.raises(psycopg.errors.LockNotAvailable):
                confirm_waiting(second, repo, kept.id, started)
        assert not confirm_waiting(second, repo, kept.id, started)
    assert current(checkpoints) == []


def test_a_default_branch_switched_away_and_back_ends_the_line(checkpoints: Checkpoints, ops: Ops) -> None:
    """Finding 5 of Review 2 of #4414: while another branch was the default one, the hub kept no delivery of the old
    one, so switched back its old line counted again although it may have been forced meanwhile. A read that names
    another default branch than the newest row ends the line now; reads of the branch begin it again."""
    proved_against(checkpoints, ops, BASE)
    confirmed(checkpoints, BASE)
    read_found(checkpoints, None, branch="trunk")  # a default branch the hub does not list: no head read
    read_found(checkpoints, BASE, branch=MAIN)  # switched back
    assert current(checkpoints) == []
    assert hub_pass(checkpoints) == 0
    assert read_found(checkpoints, BASE, branch=MAIN)
    assert hub_pass(checkpoints) == 1


def test_a_proof_probes_its_base_on_the_line_by_one_index_entry(checkpoints: Checkpoints, ops: Ops) -> None:
    """Finding 6 of Review 2 of #4414: the proof read every head of the line for each row it looked at, so its cost
    grew with the line. It probes the index (`repo_id`, `sha`) now (`EXISTS`), and a base deep in a long line still
    proves the head once a read counted the line's newest head (`test_merge_owners_timing.py` measures 1,000 pushes).
    `line + 0` and `id + 0` keep the planner from walking the repository's rows by `id` instead (tr-6fc3e945df57)."""
    desk = checkpoints.outbox.desk
    found = desk.rows("SELECT indexdef FROM pg_indexes WHERE tablename = 'core_default_head'")
    indexes = [str(row[0]) for row in found]
    assert any(index.endswith("(repo_id, sha) INCLUDE (line, id)") for index in indexes), indexes
    assert not any("(repo_id, line)" in index for index in indexes), indexes
    [(source,)] = desk.rows("SELECT prosrc FROM pg_proc WHERE proname = 'core_head_chain'")
    assert "d.sha = x.base_sha" in source
    assert "d.line + 0 = kept_line AND d.id + 0 <= kept_checked" in source
    assert "IN (SELECT bases.sha" not in source
    proved_against(checkpoints, ops, BASE)
    confirmed(checkpoints, BASE)
    last = BASE
    tick(checkpoints)
    for number in range(1, 60):
        after = format(number, "040x")
        delivered(checkpoints, before=last, after=after, pushed=tick(checkpoints, 1))
        last = after
    assert current(checkpoints) == [BASE]
    assert read_found(checkpoints, last)
    assert len(current(checkpoints)) == 60
    assert hub_pass(checkpoints) == 1


TASKS = ("10" * 16, "20" * 16, "30" * 16)
"""The tasks of the rows of `CHAIN_CASES` (UUIDs as hex)."""
Row = tuple[int, str, list[int] | None]
"""A recorded push of a head of a case: its task's index in `TASKS`, the default branch's head it was measured against
and its boundaries by their index in the case (None: the device named none); the rows of a head oldest first."""


def straight(count: int) -> dict[int, list[Row]]:
    """A way back of `count` heads, each the only boundary of the one before it."""
    return {i: [(0, BASE, [i + 1] if i < count - 1 else [])] for i in range(count)}


CHAIN_CASES: tuple[tuple[str, dict[int, list[Row]], set[int] | None], ...] = (
    ("the newest row lies off the line, an older one on it", {0: [(0, BASE, []), (1, X, [])]}, {0}),
    ("the newest row names no boundaries, an older one does", {0: [(0, BASE, []), (1, BASE, None)]}, {0}),
    ("the newest row on the line breaks, an older one would prove", {0: [(0, BASE, []), (1, BASE, [1])]}, None),
    ("two heads of two tasks", {0: [(0, BASE, [1])], 1: [(1, BASE, [])]}, {0, 1}),
    ("a boundary whose only row lies off the line", {0: [(0, BASE, [1])], 1: [(1, X, [])]}, None),
    ("a boundary without a row", {0: [(0, BASE, [1])]}, None),
    ("measured against a head that waits for a read", {0: [(0, A, [])]}, None),
    ("a cycle", {0: [(0, BASE, [1])], 1: [(0, BASE, [0])]}, None),
    (
        "two ways to one head",
        {0: [(0, BASE, [1, 2])], 1: [(0, BASE, [3])], 2: [(1, BASE, [3])], 3: [(2, BASE, [])]},
        {0, 1, 2},
    ),
    ("200 heads", straight(200), {0}),
    ("201 heads", straight(201), None),
)
"""Ways back of `hub.core_head_chain` and the tasks it answers (None: no proof)."""


def test_the_proof_takes_the_newest_row_on_the_line_of_each_head_once(checkpoints: Checkpoints) -> None:
    """The measuring run tr-aa033694d01e of #4440: `hubdecide._FINISHED_PULLS` took 105.4 ms; it asks
    `hub.core_head_chain` of every pull request of its window, which read every head of a proof twice, once for its
    boundaries and once for its task. It reads each head once now and keeps the task of the row whose boundaries it
    followed. The table holds the answer of
    every kind of way back: a head's row is the newest one with boundaries measured against a head the line counts, so
    a newer row off the line or without boundaries never hides an older one that counts, a newer one that breaks is
    never passed over for an older one that would prove, and a cycle, a missing row, a waiting base or more than
    `owners.CHAIN_MAX` heads give no proof."""
    owners_pull(checkpoints, proved=False)
    confirmed(checkpoints, BASE)
    tick(checkpoints)
    delivered(checkpoints, before=BASE, after=A)  # A waits for a read: a proof against it counts not yet
    assert current(checkpoints) == [BASE]
    desk = checkpoints.outbox.desk
    repo, _branch = scene_repo(checkpoints)
    for case, (name, way, tasks) in enumerate(CHAIN_CASES):
        named = set(way) | {bound for rows in way.values() for _t, _b, bounds in rows for bound in bounds or []}
        sha = [f"{case + 1:02x}{index:038x}" for index in range(max(named) + 1)]
        for index, rows in way.items():
            for order, (task, base, bounds) in enumerate(rows):
                desk.execute(
                    "INSERT INTO hub.core_head_write (operation_id, org_id, task_id, repo_id, branch, head_sha,"
                    " before_sha, created, boundaries, base_sha, at) SELECT gen_random_uuid(), r.org_id, %s, r.id,"
                    " 'feature', %s, NULL, false, %s, %s, now() + make_interval(secs => %s) FROM hub.core_repo r"
                    " WHERE r.id = %s",
                    TASKS[task],
                    sha[index],
                    None if bounds is None else [sha[bound] for bound in bounds],
                    base,
                    order,
                    repo,
                )
        [(found,)] = desk.rows("SELECT hub.core_head_chain(%s, 'feature', %s)", repo, sha[0])
        wanted = None if tasks is None else sorted(str(UUID(TASKS[task])) for task in tasks)
        assert (None if found is None else sorted(str(task) for task in found)) == wanted, name
