"""U-HUB-automerge: GitHub answers the ancestry of a core repository's default branch, against which a merge owner's
head proof counts; the hub derives none (ADR-695 addendum of 2026-12-30, Review 2 of #4440; `agent_hub.automerge.heads`,
`hub.core_head_chain`, hub migration `20261230100000_core_default_ancestry`).

A model of the real repository (`World`: commits with their parents, the default branch, its tip, GitHub's ID) runs
generated orders against the hub's statements: plain and forced pushes, a switched and a renamed default branch, the
repository created again with another GitHub ID, the owner's pushes and late reports, deliveries late, lost (found by
the ledger or never), reversed and doubled, GitHub's clock ahead or behind the hub's, replicas' stale answers, and the
hub of before writing its rows during the rollout. After every step:

- (a) safety: the proof never holds while the base it was measured against is not in the REAL default branch of the
  REAL repository, except in the one window the addendum names: from GitHub's step back until the hub commits its first
  sign of it (the hand-off of a delivery it can recognise, the ledger's gap, the old hub's row in doubt, or a read that
  began `heads.STALE_S` seconds after the step back);
- (b) liveness: once the deliveries are quiet, at most three reads that each begin `heads.STALE_S` seconds after the
  hub's last sign and answer the current state give the proof back by themselves (a read that sees a step back is a
  sign itself, so the next one gives it back); a proof of more bases than one read asks is answered over several reads.

The answers stay per base (`hub.core_default_answer`); a read in which the tip it asked is no longer in the current
one, that names another GitHub ID or default branch, or that finds a base outside that was contained voids them all,
so the window stays the one above (points 1 and 2 of the analysis of #4457 at e237e300, tests `test_point_*`).

Each finding of Review 2 of #4440 has a test of its own here or through the hub's entry points
(`tests/platform/hub/pulls/test_default_line_entry_points.py`, findings 3 to 5), each red on the code of #4440."""

from __future__ import annotations

import heapq
import random
from dataclasses import dataclass, field
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest

from agent_hub.automerge import heads
from agent_hub.crypto.ids import uuid7
from tests.platform.hub.automerge.support import NUMBER
from tests.platform.hub.automerge.test_merge_owner_authority import (
    engine_reset,
    fresh_memory,
    fresh_told,
    head_of,
    opened_at_the_write,
    owners_pull,
    recorded,
    scene_repo,
)
from tests.platform.hub.contexts.support import Checkpoints
from tests.platform.hub.seeding import storing

__all__ = ["engine_reset", "fresh_memory", "fresh_told", "recorded"]  # the neighbours' fixtures

A, B, C = "a1" * 20, "b2" * 20, "c3" * 20
"""Heads of the default branch in the order of finding 1."""
GITHUB_ID = 4242
"""The repository's GitHub ID in the scenes."""
ROOT = Path(__file__).resolve().parents[4]


# ------------------------------------------------------------------ the scene


@dataclass
class Hub:
    """The scene's repository as the hub keeps it, and the owner's head; `start` the hub's time of the scene's start."""

    checkpoints: Checkpoints
    repo: Any
    branch: str
    task: str
    head: str
    start: Any

    @property
    def desk(self) -> Any:
        return self.checkpoints.outbox.desk

    def now(self) -> Any:
        return self.desk.hub.clock()

    def at(self, seconds: float) -> Any:
        """The hub's clock at `seconds` after the scene's start; it only goes forward."""
        target = self.start + timedelta(seconds=seconds)
        if target > self.now():
            self.desk.hub.clock.advance((target - self.now()).total_seconds())
        return self.now()

    def kept(self) -> tuple[Any, ...]:
        """`default_branch`, `github_id`, `ancestry_doubt_at` of the hub's row."""
        [row] = self.desk.rows(
            "SELECT default_branch, github_id, ancestry_doubt_at FROM hub.core_repo WHERE id = %s", self.repo
        )
        return tuple(row)

    def written(self, head: str, base: str, boundaries: list[str]) -> None:
        """A push of the owner's task of `head`, its walk measured against `base` of the default branch with
        `boundaries`, kept now (`hub.core_head_write`, as `heads.published` keeps it)."""
        self.desk.execute(
            "INSERT INTO hub.core_head_write (operation_id, org_id, task_id, repo_id, branch, head_sha, created,"
            " boundaries, base_sha, at) VALUES (%s, %s, %s, %s, %s, %s, false, %s, %s, %s)",
            str(uuid7()),
            self.desk.org,
            self.task,
            self.repo,
            self.branch,
            head,
            boundaries,
            base,
            self.now(),
        )

    def wanted_now(self, base: str) -> None:
        """The base of a push the hub kept is wanted at once, as `heads.published` names it for the next read."""
        with storing(self.desk.hub.pool) as connection:
            connection.execute(heads._WANTED, {"repo": self.repo, "bases": [base], "now": self.now()})

    def pushed(self, head: str, base: str, boundaries: list[str] | None = None) -> None:
        """The owner's push of `head` as the pull request's present head (`written`)."""
        self.desk.execute("UPDATE hub.core_pull SET head_sha = %s WHERE number = %s", head, NUMBER)
        self.written(head, base, [] if boundaries is None else boundaries)
        self.head = head

    def proves(self) -> bool:
        """Whether `hub.core_head_chain` proves the pull request's present head now."""
        [(found,)] = self.desk.rows(
            "SELECT hub.core_head_chain(%s, %s, %s) IS NOT NULL", self.repo, self.branch, self.head
        )
        return bool(found)

    def explain(self, base: str) -> str:
        """What the hub keeps of the default branch and of `base`, for the message of a failed check."""
        [repo] = self.desk.rows(
            "SELECT default_branch, github_id, ancestry_read_at, ancestry_github_id, ancestry_branch, ancestry_tip,"
            " ancestry_doubt_at, hub.core_default_since(id) FROM hub.core_repo WHERE id = %s",
            self.repo,
        )
        answer = self.desk.rows(
            "SELECT wanted_at, asked_at, contained_at FROM hub.core_default_answer WHERE repo_id = %s AND base = %s",
            self.repo,
            base,
        )
        rows = self.desk.rows(
            "SELECT base_sha, at FROM hub.core_head_write WHERE repo_id = %s AND head_sha = %s", self.repo, self.head
        )
        return f"repo {tuple(repo)}, answer of {base}: {answer}, rows of the head {self.head}: {rows}"

    def wanted(self) -> heads.Ask:
        with storing(self.desk.hub.pool) as connection:
            return heads.wanted(connection, self.repo)

    def doubt(self) -> Any:
        return self.kept()[2]

    def read(self, began: Any, state: State, known: frozenset[str] | None = None, ask: heads.Ask | None = None) -> bool:
        """A read that began at `began` and was answered from `state` (a replica's view): for each asked commit
        contained, outside when GitHub knows it (`known`, every commit of the scene by default), else no answer. True
        when the read was a sign of a step back itself (it moved the doubt)."""
        asked = self.wanted() if ask is None else ask
        before = self.doubt()
        answers = {
            commit: True if commit in state.contained else False if known is None or commit in known else None
            for commit in asked.asked
        }
        self.answered(began, state.github_id, state.branch, state.tip, answers, ask=asked)
        return bool(self.doubt() != before)

    def doubted(self, branch: str, before: str | None, after: str | None, forced: bool, github_id: int) -> None:
        """The new hub's hand-off of a push delivery (`handoff._push`: plain is `forced` false with both heads)."""
        plain = forced is False and before is not None and after is not None
        with storing(self.desk.hub.pool) as connection:
            heads.doubted(connection, self.repo, branch=branch, plain=plain, github_id=github_id, now=self.now())

    def old_hub(self, branch: str, plain: bool, sha: str | None) -> None:
        """The hub of before kept a delivery of its default branch in `hub.core_default_head`: in doubt (no line) unless
        plain, as its `default_pushed` did; a push of another branch it did not keep."""
        if branch != self.kept()[0]:
            return
        self.desk.execute(
            "INSERT INTO hub.core_default_head (id, org_id, repo_id, branch, sha, line, at)"
            " SELECT n.id, %s, %s, %s, %s, CASE WHEN %s THEN n.id END, %s"
            " FROM (SELECT nextval('hub.core_default_head_id_seq') AS id) n",
            self.desk.org,
            self.repo,
            branch,
            sha,
            plain,
            self.now(),
        )

    def gap(self, github_id: int | None, skew: int) -> None:
        """The delivery ledger found, now, a push the hub never stored; GitHub's time of it `skew` seconds off."""
        self.desk.execute(
            "INSERT INTO hub.gh_delivery_gap (hook, delivery_id, event, http_status, reason, delivered_at, listed_at,"
            " repository_id) VALUES ('app:agent', %s, 'push', 502, 'failed', %s, %s, %s)",
            str(uuid7()),
            self.now() + timedelta(seconds=skew),
            self.now(),
            github_id,
        )

    def answered(
        self,
        began: Any,
        github_id: int,
        branch: str,
        tip: str,
        answers: dict[str, bool | None] | list[str],
        *,
        ask: heads.Ask | None = None,
    ) -> bool:
        """The reader kept a read that began at `began` (`reader._write_first`: `heads.answered` at the hub's time now,
        then the repository's row); `answers` per asked commit, or the asked commits GitHub named contained (each other
        one asked outside)."""
        asked = self.wanted() if ask is None else ask
        if isinstance(answers, list):
            answers = {commit: commit in answers or commit == tip for commit in asked.asked}
        with storing(self.desk.hub.pool) as connection:
            found = heads.answered(
                connection,
                self.repo,
                ask=asked,
                github_id=github_id,
                branch=branch,
                tip=tip,
                answers=answers,
                began=began,
                now=self.now(),
            )
            connection.execute(
                "UPDATE hub.core_repo SET default_branch = %s, github_id = %s WHERE id = %s",
                (branch, github_id, self.repo),
            )
        return found


def scene(checkpoints: Checkpoints) -> Hub:
    """The owner's finished pull request on the scene's repository (GitHub ID `GITHUB_ID`, default branch `main`)."""
    owners_pull(checkpoints, proved=False)
    branch, head = head_of(checkpoints)
    opened_at_the_write(checkpoints)
    repo, _kept = scene_repo(checkpoints)
    desk = checkpoints.outbox.desk
    desk.execute("UPDATE hub.core_repo SET default_branch = 'main', github_id = %s WHERE id = %s", GITHUB_ID, repo)
    [(task,)] = desk.rows(
        "SELECT ct.task_id::text FROM hub.core_pull_task ct WHERE ct.number = %s AND ct.role = 'created'", NUMBER
    )
    return Hub(checkpoints, repo, branch, str(task), head, desk.hub.clock())


# ------------------------------------------------------------------ the model of the real repository


@dataclass(frozen=True)
class State:
    """GitHub's repository at one moment: its ID, the default branch, its tip and every commit the tip contains."""

    github_id: int
    branch: str
    tip: str
    contained: frozenset[str]


@dataclass
class World:
    """GitHub's real repository (module docstring)."""

    github_id: int = GITHUB_ID
    branch: str = "main"
    parents: dict[str, str | None] = field(default_factory=dict)
    tip: str = ""
    made: int = 0
    history: list[tuple[float, State]] = field(default_factory=list)

    def commit(self, parent: str | None, mark: str = "f") -> str:
        self.made += 1
        sha = f"{mark}{self.made:039x}"
        self.parents[sha] = parent
        return sha

    def ancestors(self, sha: str | None) -> frozenset[str]:
        found: set[str] = set()
        while sha is not None and sha not in found:
            found.add(sha)
            sha = self.parents.get(sha)
        return frozenset(found)

    def state(self) -> State:
        return State(self.github_id, self.branch, self.tip, self.ancestors(self.tip))

    def keep(self, at: float) -> None:
        self.history.append((at, self.state()))

    def seen(self, at: float) -> State:
        """The state a replica answers that is as old as `at`: the newest kept at or before it."""
        return [state for when, state in self.history if when <= max(at, 0)][-1]


@dataclass(order=True)
class Event:
    at: float
    order: int
    kind: str = field(compare=False)
    data: dict[str, Any] = field(compare=False, default_factory=dict)


@dataclass
class Run:
    """One generated order (module docstring) and its bookkeeping."""

    rng: random.Random
    hub: Hub
    rollout: bool
    world: World = field(default_factory=World)
    queue: list[Event] = field(default_factory=list)
    count: int = 0
    open: dict[int, float] = field(default_factory=dict)
    """The step backs whose window is open: their number and GitHub's time of them."""
    signs: list[float] = field(default_factory=list)
    """The times of the hub's signs (doubts, gaps, the old hub's rows in doubt, reads of another branch)."""
    base: str = ""
    """The base the pull request's present head was built on: every commit below the head but the owner's."""
    reading: bool = False
    checks: int = 0
    proved: int = 0
    recovered: int = 0

    def put(self, at: float, kind: str, **data: Any) -> None:
        self.count += 1
        heapq.heappush(self.queue, Event(at, self.count, kind, data))

    # --- GitHub

    def push(self, at: float, before: str | None, after: str | None, *, forced: bool, step: int | None) -> None:
        """GitHub delivers a push of the default branch: on time, late, doubled, or lost (found by the ledger later,
        with GitHub's time an hour ahead or behind, or never found)."""
        world, rng = self.world, self.rng
        data: dict[str, Any] = {"branch": world.branch, "before": before, "after": after, "forced": forced}
        data |= {"github_id": world.github_id, "step": step}
        fate = rng.random()
        if fate < 0.55:
            self.put(at + rng.randint(0, 20), "delivery", **data)
        elif fate < 0.7:
            self.put(at + rng.randint(60, 400), "delivery", **data)
        elif fate < 0.8:
            self.put(at + rng.randint(0, 30), "delivery", **data)
            self.put(at + rng.randint(30, 300), "delivery", **data)
        elif fate < 0.93:
            skew = rng.randint(-3600, 3600)
            self.put(at + rng.randint(30, 600), "gap", github_id=world.github_id, step=step, skew=skew)

    def step_back(self, at: float) -> int:
        self.count += 1
        self.open[self.count] = at
        return self.count

    def act(self, at: float) -> None:
        """One action on GitHub at `at`."""
        world, rng = self.world, self.rng
        choice = rng.random()
        if choice < 0.4:  # a plain push of the default branch
            before = world.tip
            world.tip = world.commit(before)
            self.push(at, before, world.tip, forced=False, step=None)
        elif choice < 0.62:  # the owner's task pushes a new head built on the default branch as it is now
            lag = rng.choice((0, 0, 0, rng.randint(1, 300)))  # a report that reaches the hub late
            self.put(at + lag, "owner", head=world.commit(world.tip, "e"), base=world.tip, late=lag > 0)
        elif choice < 0.77:  # forced back to an older commit, or to a new commit beside it
            before = world.tip
            line = sorted(world.ancestors(before))
            older = line[rng.randrange(len(line))]
            world.tip = older if rng.random() < 0.5 else world.commit(world.parents.get(older))
            self.push(at, before, world.tip, forced=True, step=self.step_back(at))
        elif choice < 0.83:  # another branch becomes the default branch: GitHub delivers no push
            world.branch = f"trunk{world.made}"
            world.tip = world.commit(rng.choice(sorted(world.ancestors(world.tip))))
            self.step_back(at)
        elif choice < 0.88:  # the default branch renamed: the same commits
            world.branch = f"renamed{world.made}"
        elif choice < 0.92:  # the repository deleted and created again under its name
            world.github_id += 1000
            world.branch = "main"
            world.tip = world.commit(None, "9")
            self.push(at, None, world.tip, forced=False, step=self.step_back(at))
        world.keep(at)

    # --- the hub

    def delivered(self, event: Event) -> None:
        data, hub = event.data, self.hub
        default, kept_id, _doubt = hub.kept()
        plain = data["forced"] is False and data["before"] is not None and data["after"] is not None
        if self.rollout and self.rng.random() < 0.5:  # the hub of before takes it
            hub.old_hub(data["branch"], plain, data["after"])
            recognised = data["branch"] == default and not plain
        else:
            hub.doubted(data["branch"], data["before"], data["after"], data["forced"], data["github_id"])
            recognised = (data["branch"] == default and not plain) or data["github_id"] != kept_id
        if recognised:
            self.sign(event.at, data["step"])

    def sign(self, at: float, step: int | None) -> None:
        self.signs.append(at)
        if step is not None:
            self.open.pop(step, None)

    def began(self, event: Event) -> None:
        if self.reading:
            return
        self.reading = True
        lag = self.rng.randint(0, heads.STALE_S - 1)
        ask = self.hub.wanted()
        self.put(event.at + self.rng.randint(0, 3), "answer", began=event.at, ask=ask, seen=event.at - lag)

    def answered(self, event: Event) -> None:
        data, hub, world = event.data, self.hub, self.world
        state = world.seen(data["seen"])
        ask: heads.Ask = data["ask"]
        current = state == world.state()
        quiet = all(at < data["began"] - heads.STALE_S for at in self.signs)
        signed = hub.read(hub.start + timedelta(seconds=data["began"]), state, ask=ask)
        self.reading = False
        for step, at in list(self.open.items()):  # a read that began a minute after a step back answers it
            if at <= data["began"] - heads.STALE_S:
                del self.open[step]
        if signed:
            # a read of another default branch or GitHub ID, one whose asked tip left the branch or one in which a base
            # contained before is outside is a doubt itself
            self.sign(event.at, None)
        elif current and quiet and self.base in ask.asked and self.base in state.contained:
            assert hub.proves(), (
                f"(b) the good read that began at {data['began']} did not give the proof back: {hub.explain(self.base)},"
                f" ask {ask}, signs {self.signs[-3:]}"
            )
            self.recovered += 1

    def owner(self, event: Event) -> None:
        """The hub keeps the owner's push: its walk was measured against the default branch at the push, and its base is
        wanted at once (`heads.published`), also by a read that already asked GitHub and finds it as the kept tip."""
        data = event.data
        if data["late"]:
            self.hub.written(data["head"], data["base"], [])  # the pull request's head has moved on meanwhile
        else:
            self.hub.pushed(data["head"], data["base"])
            self.base = data["base"]
        self.hub.wanted_now(data["base"])

    def check(self, at: float) -> None:
        """(a) after every step."""
        self.checks += 1
        if not self.hub.proves():
            return
        self.proved += 1
        world = self.world
        assert self.base in world.ancestors(world.tip) or self.open, (
            f"(a) at {at}: the proof holds while the base {self.base} is not in the real default branch"
            f" {world.branch} of the repository {world.github_id}, and no window is open"
        )

    def run(self, until: float) -> None:
        hub, world, rng = self.hub, self.world, self.rng
        world.tip = world.commit(None)
        for _ in range(3):
            world.tip = world.commit(world.tip)
        world.keep(0)
        self.base = world.tip
        hub.pushed(world.commit(world.tip, "e"), world.tip)
        at = 1.0
        while at < until:
            self.put(at, "act")
            at += rng.choice((3, 5, 10, 20, 40, 60))
        at = 2.0
        while at < until + 400:
            self.put(at, "read")
            at += rng.choice((20, 45, 60, 90))
        while self.queue:
            event = heapq.heappop(self.queue)
            hub.at(event.at)
            if event.kind == "act":
                self.act(event.at)
            elif event.kind == "delivery":
                self.delivered(event)
            elif event.kind == "gap":
                hub.gap(event.data["github_id"], event.data["skew"])
                self.sign(event.at, event.data["step"])
            elif event.kind == "read":
                self.began(event)
            elif event.kind == "answer":
                self.answered(event)
            else:
                self.owner(event)
            self.check(event.at)

    def recover(self) -> None:
        """(b) at the end: with GitHub quiet, the owner's push on the default branch as it is and one read that begins a
        minute after the hub's last sign and is no sign itself give the proof back; a read that is a sign (another
        branch or ID, the asked tip gone, a base gone) is followed by one more read a minute later."""
        hub, world = self.hub, self.world
        elapsed = (hub.now() - hub.start).total_seconds()
        hub.at(max([*self.signs, elapsed]) + heads.STALE_S + 1)
        self.base = world.tip
        hub.pushed(world.commit(world.tip, "e"), world.tip)
        hub.wanted_now(world.tip)
        for _ in range(3):
            ask = hub.wanted()
            assert self.base in ask.asked, "the base of the owner's push is not asked at the next read"
            if not hub.read(hub.now(), world.state(), ask=ask):
                break
            hub.at((hub.now() - hub.start).total_seconds() + heads.STALE_S + 1)
        assert hub.proves(), "(b) one good read that is no sign itself did not give the proof back"


@pytest.mark.parametrize("seed", range(12))
@pytest.mark.parametrize("rollout", [False, True], ids=["new hub", "rollout"])
def test_generated_orders_never_prove_a_base_outside_the_real_default_branch(
    checkpoints: Checkpoints, seed: int, rollout: bool
) -> None:
    """(a) and (b) of the module docstring over a generated order of 20 minutes of GitHub's actions, deliveries, gaps
    and reads; in `rollout` the hub of before takes half of the deliveries."""
    run = Run(random.Random(seed * 2 + rollout), scene(checkpoints), rollout)
    run.run(1200)
    run.recover()
    print("seed", seed, rollout, "checks", run.checks, "proved", run.proved, "recovered", run.recovered)
    assert run.checks > 50


# ------------------------------------------------------------------ the findings of Review 2 of #4440


def state(tip: str, *contained: str, branch: str = "main", github_id: int = GITHUB_ID) -> State:
    """GitHub's repository with the default branch `branch` at `tip`, which contains `contained` besides it."""
    return State(github_id, branch, tip, frozenset({tip, *contained}))


def test_finding_1_rows_of_the_hub_of_before_never_make_a_proof(checkpoints: Checkpoints) -> None:
    """Review 2 of #4440, finding 1 (HIGH): rows the hub of before wrote into `hub.core_default_head` (a late A->B and
    an A->C after the rewind B->A) made a false line through B, and the proof measured against B counted. Now no row of
    that table counts, whenever it was written: only GitHub's answers do, and a row in doubt the old hub still writes
    voids them as a doubt of the new hub would."""
    hub = scene(checkpoints)
    hub.pushed("e5" * 20, B)
    for sha, read in ((A, True), (B, False), (C, False), (B, True)):  # the old hub's line A -> B -> C -> B, read
        hub.desk.execute(
            "INSERT INTO hub.core_default_head (id, org_id, repo_id, branch, sha, line, read, checked, clean, at)"
            " SELECT n.id, %s, %s, 'main', %s, (SELECT COALESCE(min(d.id), n.id) FROM hub.core_default_head d"
            "   WHERE d.repo_id = %s), %s, n.id, true, %s"
            " FROM (SELECT nextval('hub.core_default_head_id_seq') AS id) n",
            hub.desk.org,
            hub.repo,
            sha,
            hub.repo,
            read,
            hub.now(),
        )
    assert hub.kept()[2] is None  # rows with a line set no doubt
    assert not hub.proves(), "a line of the hub of before proved a head without GitHub's answer"
    hub.at(10)
    hub.read(hub.now(), state(A))  # GitHub: main is at A, B is not in it
    assert not hub.proves(), "a proof measured against B counted although GitHub's answer does not contain B"
    hub.pushed("e6" * 20, A)
    hub.at(20)
    hub.read(hub.now(), state(A))
    assert hub.proves()
    hub.at(30)
    hub.old_hub("main", False, B)  # the hub of before takes a forced push during the rollout: a row in doubt
    assert hub.kept()[2] == hub.now()
    assert not hub.proves(), "the old hub's row in doubt did not void the answer"
    hub.at(30 + heads.STALE_S + 1)
    hub.read(hub.now(), state(A))
    assert hub.proves(), "one read did not give the proof back"


def test_finding_2_a_gap_counts_by_the_hubs_clock_never_by_github_s(checkpoints: Checkpoints) -> None:
    """Review 2 of #4440, finding 2 (HIGH): the gap check compared GitHub's `delivered_at` with the hub's clock, so a
    lost forced push whose GitHub time lay before the read (GitHub's clock behind) was taken as answered. Now only the
    hub's time the ledger found the gap (`listed_at`) counts: a gap listed after the read began voids it whatever
    GitHub's time, one listed long before it voids nothing, even with GitHub's time after the read; the next kept read
    folds it into the doubt."""
    hub = scene(checkpoints)
    hub.pushed("e5" * 20, A)
    hub.gap(GITHUB_ID, skew=3600)  # GitHub's time an hour ahead, listed ten minutes before the read
    hub.at(600)
    hub.read(hub.now(), state(A))
    assert hub.proves(), "a gap listed ten minutes before the read voided it because of GitHub's time"
    hub.at(630)
    hub.gap(GITHUB_ID, skew=-3600)  # GitHub's time an hour before the read, listed after it began
    assert not hub.proves(), "a gap listed after the read began did not void it (GitHub's clock behind)"
    hub.at(630 + heads.STALE_S - 10)
    hub.read(hub.now(), state(A))
    assert not hub.proves(), "a read that began within the minute after the gap counted"
    assert hub.kept()[2] is not None, "the kept read did not fold the gap into the doubt"
    hub.at(630 + heads.STALE_S + 1)
    hub.read(hub.now(), state(A))
    assert hub.proves(), "one read did not give the proof back"
    hub.at(700 + heads.STALE_S)
    hub.gap(987_654_321, skew=0)  # a push of an ID no repository of the hub has: maybe this one created again
    assert not hub.proves(), "a gap of an unknown GitHub ID did not void the answer"


def test_finding_3_a_repository_created_again_voids_the_answer(checkpoints: Checkpoints) -> None:
    """Review 2 of #4440, finding 3 (HIGH): a repository created again under its name with another GitHub ID inherited
    the line. Now a push of another ID than the hub keeps voids the answers at once, a plain one too, and they count
    only for the repository's current GitHub ID."""
    hub = scene(checkpoints)
    hub.pushed("e5" * 20, A)
    hub.read(hub.now(), state(A))
    assert hub.proves()
    hub.at(10)
    hub.doubted("main", A, B, False, GITHUB_ID + 1)  # a plain push, but of the repository created again
    assert not hub.proves(), "a push of another GitHub ID did not void the answer"
    hub.at(10 + heads.STALE_S + 1)
    assert hub.read(hub.now(), state(B, github_id=GITHUB_ID + 1))  # the new repository has no A: a sign itself
    assert not hub.proves()
    hub.desk.execute(
        "UPDATE hub.core_repo SET ancestry_github_id = %s, ancestry_doubt_at = NULL WHERE id = %s", GITHUB_ID, hub.repo
    )
    hub.desk.execute(
        "UPDATE hub.core_default_answer SET asked_at = %s, contained_at = %s WHERE repo_id = %s",
        hub.now(),
        hub.now(),
        hub.repo,
    )
    assert not hub.proves(), "an answer for another GitHub ID than the repository's counted"


def test_a_read_of_another_default_branch_is_a_doubt_itself(checkpoints: Checkpoints) -> None:
    """Finding 4 of Review 2 of #4440 and the race it opens: a forced push of the new default branch delivered before
    the read that names the new branch was compared with the old name and taken as no doubt. So that read is a doubt
    itself, at the hub's time it keeps the answer; a later read gives the proof back."""
    hub = scene(checkpoints)
    hub.pushed("e5" * 20, A)
    hub.doubted("trunk", B, C, True, GITHUB_ID)  # GitHub's default branch is trunk already; the hub still keeps main
    assert hub.kept()[2] is None
    hub.at(heads.STALE_S + 1)
    assert hub.read(hub.now() - timedelta(seconds=30), state(B, A, branch="trunk"))  # a replica from before
    assert hub.kept()[0] == "trunk"
    assert hub.kept()[2] == hub.now()
    assert not hub.proves(), "the read that found another default branch counted"
    hub.at(2 * heads.STALE_S + 2)
    assert hub.read(hub.now(), state(C, branch="trunk"))  # A left with the forced push: the tip B and A are gone
    assert not hub.proves()
    hub.pushed("e6" * 20, C)
    hub.at(3 * heads.STALE_S + 3)
    assert not hub.read(hub.now(), state(C, branch="trunk"))
    assert hub.proves()


def test_finding_6_the_decision_records_name_the_rule_that_holds() -> None:
    """Review 2 of #4440, finding 6 (LOW): ADR-695 and 02-data-model.md named the line of `hub.core_default_head` as the
    rule while the code made an exception for chains. Both now name GitHub's answers kept per base."""
    adr = (ROOT / "docs/platform/adr/695-auto-merge-per-task-and-pull-request.md").read_text(encoding="utf-8")
    model = (ROOT / "docs/platform/spec/02-data-model.md").read_text(encoding="utf-8")
    for text in (adr, model):
        assert "20261230100000_core_default_ancestry" in text
        assert "core_default_answer" in text
        assert "core_default_since" in text


def test_the_reader_asks_the_heads_the_ways_back_rest_on(checkpoints: Checkpoints) -> None:
    """`heads.wanted` names the base of the owner's newest row of each open pull request's head and of each boundary
    of its way back, the newest first; a row of anybody else's task asks nothing, and the proof needs every base of its
    way back contained."""
    hub = scene(checkpoints)
    hub.pushed("e5" * 20, A, ["e6" * 20])
    hub.at(1)
    hub.written("e6" * 20, B, [])
    assert hub.wanted().bases == (B, A)
    hub.at(2)
    hub.desk.execute(
        "INSERT INTO hub.core_head_write (operation_id, org_id, task_id, repo_id, branch, head_sha, created,"
        " boundaries, base_sha, at) VALUES (%s, %s, %s, %s, 'x', %s, false, '{}', %s, %s)",
        str(uuid7()),
        hub.desk.org,
        str(uuid7()),
        hub.repo,
        "e5" * 20,
        C,
        hub.now(),
    )
    assert hub.wanted().bases == (B, A)
    hub.read(hub.now(), state(A))
    assert not hub.proves(), "a way back counted with a base GitHub did not name contained"
    hub.at(3)
    hub.read(hub.now(), state(A, B))
    assert hub.proves()


# ------------------------------------------------------------------ the second analysis before the merge of #4457


def chain(hub: Hub, count: int, world: World) -> list[str]:
    """The owner's present head with a way back of `count` rows, each measured against another head of the default
    branch, all contained in GitHub's branch; the bases, the oldest push first."""
    bases = []
    for _ in range(count):
        world.tip = world.commit(world.tip)
        bases.append(world.tip)
    heads_of = [world.commit(None, "e") for _ in range(count)]
    for index in reversed(range(1, count)):
        hub.at(count - index)
        hub.written(heads_of[index], bases[index], [heads_of[index + 1]] if index + 1 < count else [])
    hub.at(count)
    hub.pushed(heads_of[0], bases[0], [heads_of[1]] if count > 1 else [])
    return bases


def test_point_1_a_proof_of_more_bases_than_a_read_asks_counts_and_the_oldest_is_asked(
    checkpoints: Checkpoints,
) -> None:
    """Second analysis of #4457, point 1 (HIGH, liveness): with more than 50 bases the newest 50 were always asked and
    the oldest never, and a proof of more than 50 bases never counted, because every read replaced the whole answer.
    Now the answers stay per base: a way back of 120 rows with 120 bases counts after at most ceil(120 / 16) + 1 reads,
    every base is asked, the oldest included, and no read gives the proof before every base has an answer."""
    hub, world = scene(checkpoints), World()
    world.tip = world.commit(None)
    bases = chain(hub, 120, world)
    asked: set[str] = set()
    reads = 0
    while not hub.proves():
        assert reads <= -(-120 // heads.BASES_PER_READ) + 1, "the proof did not come back within the bound of reads"
        ask = hub.wanted()
        assert len(ask.bases) <= heads.BASES_PER_READ
        asked |= set(ask.asked)
        hub.at(200 + reads)
        assert not hub.read(hub.now(), world.state(), ask=ask)
        reads += 1
        assert hub.proves() == (set(bases) <= asked)
    assert bases[-1] in asked
    assert bases[0] in asked
    assert reads > 120 // heads.BASES_PER_READ


def test_point_1_bases_of_gone_heads_never_starve_the_proof_the_read_walks(checkpoints: Checkpoints) -> None:
    """Second analysis of #4457, point 1 (liveness): after a sign every answer is void, also those of 30 bases of heads
    no open pull request has any more, asked before the base of the present head. The base the read's walk names is
    asked at the next read all the same, so the proof comes back with it, not after the stale bases."""
    hub = scene(checkpoints)
    stale = [f"{number:040x}" for number in range(1, 31)]
    with storing(hub.desk.hub.pool) as connection:
        connection.execute(heads._WANTED, {"repo": hub.repo, "bases": stale, "now": hub.now()})
    for second in (1, 2):  # both reads ask the stale bases, GitHub answers them outside
        hub.at(second)
        hub.read(hub.now(), state(C, A))
    asked = hub.desk.rows("SELECT base FROM hub.core_default_answer WHERE asked_at IS NOT NULL")
    assert set(stale) <= {row[0] for row in asked}
    hub.at(10)
    hub.pushed("e5" * 20, A)
    assert not hub.read(hub.now(), state(C, A))
    assert hub.proves()
    hub.at(20)
    hub.doubted("main", C, B, forced=True, github_id=GITHUB_ID)
    assert not hub.proves()
    hub.at(20 + heads.STALE_S + 1)
    ask = hub.wanted()
    assert ask.tip == C
    assert A in ask.bases, "the base of the present head waited behind the bases of gone heads"
    assert not hub.read(hub.now(), state(C, A), ask=ask)
    assert hub.proves()


def test_point_1_a_lost_forced_push_is_a_sign_of_the_next_read(checkpoints: Checkpoints) -> None:
    """Second analysis of #4457, point 1, the guard that makes keeping the answers safe: GitHub forces the default
    branch back, and neither the delivery nor a gap ever reaches the hub. The proof may count only in the window, until
    the first read that began a minute after the step back: the tip it asks (the one the read before found) is not in
    the current tip, so that read voids every answer kept before, its own too; the read after it gives the proof
    back."""
    hub, world = scene(checkpoints), World()
    world.tip = world.commit(None)
    world.tip = world.commit(world.tip)
    hub.pushed("e5" * 20, world.tip)
    gone = world.tip
    assert not hub.read(hub.now(), world.state())
    assert hub.proves()
    hub.at(100)
    old_world = world.state()
    world.tip = world.commit(world.parents[gone])  # forced beside it: `gone` left the branch; nothing delivered
    hub.at(130)
    assert hub.proves()  # the window: no sign yet
    assert not hub.read(hub.now() - timedelta(seconds=20), old_world)  # a read before the step back, stale: window
    hub.at(100 + heads.STALE_S + 1)
    assert hub.read(hub.now(), world.state()), "the read after the lost forced push did not see the step back"
    assert not hub.proves(), "a proof measured against a head the lost forced push took away counted after the read"
    hub.pushed("e6" * 20, world.tip)
    hub.at(100 + 2 * heads.STALE_S + 2)
    assert not hub.read(hub.now(), world.state())
    assert hub.proves()
    hub.pushed("e7" * 20, gone)
    hub.at(100 + 3 * heads.STALE_S + 3)
    hub.read(hub.now(), world.state())
    assert not hub.proves(), "a head the step back took away counted again"


def test_point_2_a_read_of_another_github_id_is_a_doubt(checkpoints: Checkpoints) -> None:
    """Second analysis of #4457, point 2: a read that names another GitHub ID than the hub kept is a sign itself, so a
    stale answer of the old repository cannot count; a read a minute later gives the proof back."""
    hub = scene(checkpoints)
    hub.pushed("e5" * 20, A)
    hub.read(hub.now(), state(A))
    assert hub.proves()
    hub.at(10)
    assert hub.read(hub.now(), state(A, github_id=GITHUB_ID + 7))
    assert not hub.proves(), "a read of another GitHub ID counted"
    hub.at(10 + heads.STALE_S - 5)
    hub.read(hub.now(), state(A, github_id=GITHUB_ID + 7))
    assert not hub.proves(), "a read that began within the minute counted"
    hub.at(10 + heads.STALE_S + 1)
    assert not hub.read(hub.now(), state(A, github_id=GITHUB_ID + 7))
    assert hub.proves()


def test_point_2_a_base_contained_before_and_outside_now_is_a_doubt(checkpoints: Checkpoints) -> None:
    """Second analysis of #4457, point 2: a read in which a base an earlier read found contained is outside is a sign
    itself, also when its tip still contains the tip asked (the comparisons of one answer from replicas of different
    age), so a stale answer of a read begun less than a minute later cannot bring the old state back."""
    hub = scene(checkpoints)
    hub.pushed("e5" * 20, A)
    hub.read(hub.now(), state(C, A))
    assert hub.proves()
    hub.at(10)
    ask = hub.wanted()
    assert ask.tip == C
    assert hub.read(hub.now(), state(C), ask=ask), "a base found contained before and outside now was no sign"
    assert not hub.proves()
    hub.at(40)
    assert not hub.read(hub.now(), state(C, A))  # stale, begun 30 seconds after the sign
    assert not hub.proves(), "a stale answer within the minute brought the old state back"
    hub.at(10 + heads.STALE_S + 1)
    assert not hub.read(hub.now(), state(C, A))
    assert hub.proves()


def test_point_1_the_kept_answers_are_bounded(checkpoints: Checkpoints, monkeypatch: pytest.MonkeyPatch) -> None:
    """Second analysis of #4457, point 1: a read removes the answers beyond `heads.ANSWERS_MAX`, the ones a walk or a
    push named longest ago first, so a repository never keeps more."""
    monkeypatch.setattr(heads, "ANSWERS_MAX", 5)
    hub = scene(checkpoints)
    for number in range(20):
        hub.at(number)
        with storing(hub.desk.hub.pool) as connection:
            connection.execute(heads._WANTED, {"repo": hub.repo, "bases": [f"{number:040x}"], "now": hub.now()})
    hub.at(30)
    hub.read(hub.now(), state(A))
    rows = hub.desk.rows("SELECT base FROM hub.core_default_answer WHERE repo_id = %s ORDER BY base", hub.repo)
    assert len(rows) == 5
    assert [row[0] for row in rows][-1] == f"{19:040x}"
