"""U-HUB-automerge: the line of a core repository's default branch, against which a merge owner's head proof counts,
continues only where a delivered push starts exactly at its kept head while nothing puts the order in doubt, and begins
only from a head the hub's background read confirmed (ADR-695 addendum of 2026-12-29, Review 2 of #4414;
`agent_hub.automerge.heads.default_pushed`, `heads.confirm_default`, `hub.core_default_line`).

- finding 1 (HIGH): a forced push from B back to A, then a delayed delivery C->B, made B the newest head of a new line
  and a proof measured against B counted again; the exact order, and generated orders of forced, delayed, doubled and
  lost deliveries with reads in between and overlapping them, never leave a commit on the current line that GitHub's
  branch does not contain once the hub knows of every push;
- finding 2: a newly listed repository with a quiet default branch gets its line from the hub's reads;
- finding 3: a delivery GitHub lists and the hub never stored, and a repeated delivery of an older push, end the line;
- finding 4: a read waits for a delivery of its repository and confirms nothing a delivery overtook;
- finding 5: a default branch switched away and back again ends the line;
- finding 6: a proof probes its base on the line by one index entry, however long the line grows;
- ordinary pushes keep the exemption, and every doubt ends by itself with the hub's reads."""

from __future__ import annotations

import random
from dataclasses import dataclass, field
from typing import Any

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

A, B, C = "a1" * 20, "b2" * 20, "c3" * 20
"""Heads of the scene's default branch in the order of finding 1."""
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
    """The heads of the scene's repository's current line (`hub.core_default_line`), none in doubt."""
    repo, _branch = scene_repo(checkpoints)
    rows = checkpoints.outbox.desk.rows(
        "SELECT sha FROM hub.core_default_head WHERE repo_id = %s AND line = hub.core_default_line(%s) ORDER BY id",
        repo,
        repo,
    )
    return [str(row[0]) for row in rows]


def confirmed(checkpoints: Checkpoints, tip: str, branch: str = MAIN) -> None:
    """The hub's reads found the default branch at `tip` and began its line there (a first read of a repository
    without rows only names the head)."""
    read_found(checkpoints, tip, branch=branch)
    read_found(checkpoints, tip, branch=branch)
    assert current(checkpoints)[-1:] == [tip]


def proved_against(checkpoints: Checkpoints, ops: Ops, base: str) -> str:
    """The owner's finished pull request whose present head the owner's task pushed, measured against `base` of the
    default branch; its head."""
    owners_pull(checkpoints, proved=False)
    _branch, sha = head_of(checkpoints)
    wrote(checkpoints, ops, "owner", sha, [], base=base, line=False)
    opened_at_the_write(checkpoints)
    return sha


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


# ------------------------------------------------------------------ finding 1, ordinary pushes


def test_a_delayed_delivery_after_a_forced_push_back_proves_nothing(checkpoints: Checkpoints, ops: Ops) -> None:
    """Finding 1 of Review 2 of #4414 (HIGH), the exact order: the default branch goes from A to B, is forced back to
    A, and then a delayed delivery C->B arrives. Before, it began a line at B, a commit GitHub's branch no longer has,
    and the owner's clean proof measured against B counted again. Now the forced push and the delivery out of order
    leave the line in doubt; the reads find A, so B never returns to the line, and the owner's next push measured
    against A merges without a person."""
    sha = proved_against(checkpoints, ops, B)
    confirmed(checkpoints, A)
    before_the_force = tick(checkpoints)
    delivered(checkpoints, before=A, after=B, pushed=before_the_force)
    assert current(checkpoints) == [A, B]
    tick(checkpoints)
    delivered(checkpoints, before=B, after=A, forced=True)
    tick(checkpoints)
    delivered(checkpoints, before=C, after=B, pushed=before_the_force)  # the delayed delivery of an older push
    assert current(checkpoints) == []
    assert hub_pass(checkpoints) == 0
    tick(checkpoints)
    confirmed(checkpoints, A)
    assert B not in current(checkpoints)
    assert hub_pass(checkpoints) == 0
    assert requests(checkpoints) == 0
    wrote(checkpoints, ops, "owner", sha, [], base=A, line=False)  # the owner's next push, measured against A
    assert hub_pass(checkpoints) == 1


def test_ordinary_pushes_keep_the_exemption(checkpoints: Checkpoints, ops: Ops) -> None:
    """Pushes that each start at the kept head continue the line at once, in the delivery's transaction, with no read
    between: the owner's proof measured against the head the line began with still counts, and so does one measured
    against a later head."""
    sha = proved_against(checkpoints, ops, BASE)
    confirmed(checkpoints, BASE)
    for before, after in ((BASE, A), (A, B), (B, NEXT)):
        tick(checkpoints)
        delivered(checkpoints, before=before, after=after)
    assert current(checkpoints) == [BASE, A, B, NEXT]
    assert hub_pass(checkpoints) == 1
    assert requests(checkpoints) == 1
    repo, _branch = scene_repo(checkpoints)
    branch, _head = head_of(checkpoints)
    wrote(checkpoints, ops, "owner", sha, [], base=B, line=False)
    chain = "SELECT hub.core_head_chain(%s, %s, %s) IS NOT NULL"
    assert checkpoints.outbox.desk.rows(chain, repo, branch, sha) == [(True,)]


# ------------------------------------------------------------------ finding 1, generated orders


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
    """A push GitHub made and sends as a delivery."""

    before: str | None
    after: str
    forced: bool
    pushed: int


class Generated:
    """The hub's side of a generated order: deliveries and reads through `heads`, as the hand-off and the reader call
    them, on one default branch of the scene's repository."""

    def __init__(self, checkpoints: Checkpoints, seed: int) -> None:
        self.checkpoints = checkpoints
        self.desk = checkpoints.outbox.desk
        self.repo, _kept = scene_repo(checkpoints)
        self.name = f"main-{seed}"
        self.chance = random.Random(seed)  # a reproducible order, no secret
        self.branch = Branch(seed)
        self.late: list[Push] = []
        self.desk.execute("UPDATE hub.core_repo SET default_branch = %s WHERE id = %s", self.name, self.repo)

    def pushed(self, step: str) -> None:
        """GitHub takes a push (`push`) or a forced push (`force`, back to an older head or onto a rewritten one), or
        the hub's read asks GitHub right before either and writes after its delivery (`overlap`); the push is
        delivered at once, late, twice or never (a delivery gap)."""
        chance, branch = self.chance, self.branch
        mark, seen, started = self.mark(), branch.tip, self.desk.hub.clock()
        if step == "force" or (step == "overlap" and chance.random() < 0.5):
            target = chance.choice(sorted(branch.contains[branch.tip]))
            after = target if chance.random() < 0.5 else branch.commit(target)
            push = Push(branch.tip, after, True, int(started.timestamp()))
        else:
            push = Push(branch.tip, branch.commit(branch.tip), False, int(started.timestamp()))
        branch.tip = push.after
        fate = chance.choices(["now", "late", "twice", "lost"], weights=[5, 2, 1, 1])[0]
        if fate in {"now", "twice"}:
            self.deliver(push)
        if fate in {"late", "twice"}:
            self.late.insert(chance.randrange(len(self.late) + 1), push)
        if fate == "lost":
            gap(self.checkpoints, started)
        if step == "overlap":
            self.confirm(seen, mark, started)

    def deliver_late(self) -> None:
        """One of the late deliveries arrives, any of them."""
        if self.late:
            self.deliver(self.late.pop(self.chance.randrange(len(self.late))))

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

    def confirm(self, tip: str, mark: int | None, started: Any) -> None:
        with storing(self.desk.hub.pool) as connection:
            heads.confirm_default(connection, self.repo, branch=self.name, tip=tip, mark=mark, started=started)

    def read(self, tip: str) -> None:
        started = self.desk.hub.clock()
        self.confirm(tip, self.mark(), started)


def foreign(checkpoints: Checkpoints, branch: Branch) -> list[str]:
    """The heads of the current line GitHub's branch does not contain."""
    return [sha for sha in current(checkpoints) if sha not in branch.contains[branch.tip]]


@pytest.mark.parametrize("seed", range(24))
def test_generated_orders_of_deliveries_never_let_a_foreign_commit_onto_the_line(
    checkpoints: Checkpoints, seed: int
) -> None:
    """Finding 1, generated: pushes and forced pushes (back to an older head or onto a rewritten one), each delivered at
    once, late, twice or never (a delivery gap), with the hub's reads in between and reads that a delivery overtakes
    while GitHub answers. Whenever the hub holds every push GitHub made, delivered or listed as lost, every head of the
    current line is a commit GitHub's branch contains; after the last delivery two reads begin the line at GitHub's
    head again, without a push."""
    hub = Generated(checkpoints, seed)
    branch = hub.branch
    branch.tip = branch.commit(None)
    hub.read(branch.tip)  # the branch is new to the hub: the first read names it, the second begins its line
    hub.read(branch.tip)
    assert current(checkpoints) == [branch.tip]
    for _ in range(30):
        tick(checkpoints)
        step = hub.chance.choices(["push", "force", "read", "overlap", "deliver"], weights=[5, 2, 2, 1, 3])[0]
        if step == "read":
            hub.read(branch.tip)
        elif step == "deliver":
            hub.deliver_late()
        else:
            hub.pushed(step)
        if not hub.late:  # the hub holds every push GitHub made, delivered or listed as lost
            assert foreign(checkpoints, branch) == [], (seed, step)
    while hub.late:
        hub.deliver_late()
    assert foreign(checkpoints, branch) == [], seed
    tick(checkpoints)
    hub.read(branch.tip)
    hub.read(branch.tip)
    assert current(checkpoints)[-1:] == [branch.tip], seed


# ------------------------------------------------------------------ finding 2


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
    tick(checkpoints)
    assert read_found(checkpoints, BASE, branch=MAIN)  # the second finds it again and begins the line
    assert hub_pass(checkpoints) == 1
    assert requests(checkpoints) == 1


# ------------------------------------------------------------------ finding 3


@pytest.mark.parametrize("how", ["a delivery gap", "a repeated delivery of an older push"])
def test_a_lost_or_repeated_delivery_ends_the_line_until_the_next_read(
    checkpoints: Checkpoints, ops: Ops, how: str
) -> None:
    """Finding 3 of Review 2 of #4414: a push GitHub lists as delivered and the hub never stored may have rewritten the
    default branch, and a repeated delivery of an older push starts at the kept head without being the next push.
    Both end the line now; the next read of the repository begins it again by itself."""
    proved_against(checkpoints, ops, BASE)
    confirmed(checkpoints, BASE)
    read_at = tick(checkpoints, 0)
    tick(checkpoints)
    if how == "a delivery gap":
        gap(checkpoints, checkpoints.outbox.desk.hub.clock())
    else:
        delivered(checkpoints, before=BASE, after=NEXT, pushed=read_at - STEP)
    assert current(checkpoints) == []
    assert hub_pass(checkpoints) == 0
    tick(checkpoints)
    found = NEXT if how != "a delivery gap" else BASE
    confirmed(checkpoints, found)
    wrote(checkpoints, ops, "owner", head_of(checkpoints)[1], [], base=found, line=False)
    assert hub_pass(checkpoints) == 1


# ------------------------------------------------------------------ finding 4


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
    transaction ends: the read waits, and after the delivery's commit the read, which asked GitHub before it, begins
    nothing."""
    confirmed(checkpoints, BASE)
    repo, _branch = scene_repo(checkpoints)
    desk = checkpoints.outbox.desk
    started = desk.hub.clock()
    with storing(desk.hub.pool) as connection:
        kept = heads.newest(connection, repo)
    assert kept is not None
    role = migrated_db.writer_role
    with migrated_db.connect(role, autocommit=True) as first, migrated_db.connect(role, autocommit=True) as second:
        with first.transaction():
            values: dict[str, Any] = {"after": NEXT, "forced": True, "pushed": tick(checkpoints), "now": started}
            heads.default_pushed(first, repo, MAIN, before=BASE, **values)
            with pytest.raises(psycopg.errors.LockNotAvailable):
                confirm_waiting(second, repo, kept.id, started)
        assert not confirm_waiting(second, repo, kept.id, started)
    assert current(checkpoints) == []


# ------------------------------------------------------------------ finding 5


def test_a_default_branch_switched_away_and_back_ends_the_line(checkpoints: Checkpoints, ops: Ops) -> None:
    """Finding 5 of Review 2 of #4414: while another branch was the default one, the hub kept no delivery of the old
    one, so switched back its old line counted again although it may have been forced meanwhile. A read that names
    another default branch than the newest row ends the line now; reads of the branch begin it again."""
    proved_against(checkpoints, ops, BASE)
    confirmed(checkpoints, BASE)
    tick(checkpoints)
    read_found(checkpoints, None, branch="trunk")  # a default branch the hub does not list: no head read
    tick(checkpoints)
    read_found(checkpoints, BASE, branch=MAIN)  # switched back
    assert current(checkpoints) == []
    assert hub_pass(checkpoints) == 0
    tick(checkpoints)
    assert read_found(checkpoints, BASE, branch=MAIN)
    assert hub_pass(checkpoints) == 1


# ------------------------------------------------------------------ finding 6


def test_a_proof_probes_its_base_on_the_line_by_one_index_entry(checkpoints: Checkpoints, ops: Ops) -> None:
    """Finding 6 of Review 2 of #4414: the proof read every head of the line for each row it looked at, so its cost
    grew with the line. It probes the index (`repo_id`, `sha`) now (`EXISTS`), and a base deep in a long line still
    proves the head (`test_merge_owners_timing.py` measures 1,000 pushes)."""
    desk = checkpoints.outbox.desk
    found = desk.rows("SELECT indexdef FROM pg_indexes WHERE tablename = 'core_default_head'")
    indexes = [str(row[0]) for row in found]
    assert any(index.endswith("(repo_id, sha) INCLUDE (line)") for index in indexes), indexes
    assert not any("(repo_id, line)" in index for index in indexes), indexes
    [(source,)] = desk.rows("SELECT prosrc FROM pg_proc WHERE proname = 'core_head_chain'")
    assert "d.sha = x.base_sha" in source
    assert "IN (SELECT bases.sha" not in source
    proved_against(checkpoints, ops, BASE)
    confirmed(checkpoints, BASE)
    last = BASE
    tick(checkpoints)  # past the margin of the read that began the line
    for number in range(1, 60):
        after = format(number, "040x")
        delivered(checkpoints, before=last, after=after, pushed=tick(checkpoints, 1))
        last = after
    assert len(current(checkpoints)) == 60
    assert hub_pass(checkpoints) == 1
