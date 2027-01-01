"""U-HUB-automerge: GitHub answers the ancestry of a core repository's default branch, against which a merge owner's
head proof counts; the hub derives none (ADR-695 addendum of 2026-12-30, Review 2 of #4440; `agent_hub.automerge.heads`,
`hub.core_head_chain`, hub migration `20261230100000_core_default_ancestry`).

The specification the tests are written from (the module docstring of `agent_hub.automerge.heads`): Git ancestry does
not change, so an answer stays true while the chain of confirmed tips is unbroken. A sign (a delivery that is no plain
forward push or of another GitHub ID, a gap of the repository's ID or of none, the old hub's row in doubt, a read that
broke the chain, the reader's pass after `heads.MAX_AGE_S` without a kept read) suspends every answer until a read that
began `heads.WINDOW_S` seconds after it by the reader's clock confirms the chain; then all answers since the last break
count again. Only a
read that finds the kept tip outside the tip it found, or another GitHub ID or default branch, voids them for good. A
read that can tell neither keeps nothing.

A model of the real repository (`World`: commits with their parents, the default branch, its tip, GitHub's ID) runs
generated orders against the hub's statements: plain and forced pushes, a switched and a renamed default branch, the
repository created again with another GitHub ID, the owner's pushes and late reports, deliveries late, lost (found by
the ledger or never), reversed and doubled, GitHub's clock ahead or behind the hub's, replicas' stale answers, reads
that cannot tell (a comparison null, a first page asked again without comparisons) alone and fifteen minutes of them in
a row, and the hub of before writing its rows during the rollout; and since the follow-up of #4526: a lost push the
ledger closes as `stored` minutes before the relay hands it on (S1), a reader's clock up to `heads.SKEW_S` ahead or
behind (S2), a `repository` delivery outside `deliveries.EVENTS` through either kind of hook (S3), a merge write sent
seconds after the executor's question, after a token's renewal (S4), and first pages with a failed part (S5). After
every step:

- (a) safety: the proof never holds, and no merge write on the exemption is sent, while the base it was measured
  against is not in the REAL default branch of the REAL repository, except in the one window the addendum names: from
  GitHub's step back until the hub commits its first sign of it (the hand-off of a delivery it can recognise, the
  ledger's gap or its closing, the old hub's row in doubt) or a read that began `heads.STALE_S` real seconds after the
  step back answers, and never longer than `heads.STALE_S` + `heads.MAX_AGE_S` seconds and the seconds the reader's
  clock is ahead;
- (b) liveness: a read that the specification says confirms the chain, that began `heads.WINDOW_S` seconds after every
  sign by the reader's clock and answered the current state, gives the proof back when an answer of a confirmed read
  since the last break
  found the base contained (the model's own `valid`, from the specification); and at the end, once the deliveries are
  quiet, the owner's push on the default branch is proven after a bounded number of reads.

Each finding of Review 2 of #4440 and of the analyses of #4457 has a test of its own here or through the hub's entry
points (`tests/platform/hub/pulls/test_default_line_entry_points.py`)."""

from __future__ import annotations

import heapq
import itertools
import json
import random
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import timedelta
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest

from agent_hub.automerge import heads, hubdecide, owners
from agent_hub.crypto.ids import uuid7
from agent_hub.merging import policy as merging_policy
from agent_hub.prflow import ready as prflow_ready
from agent_hub.pulls import graphql, handoff
from agent_hub.pulls.github_app import GraphQLAnswer, GraphQLIssue
from agent_hub.webhooks import relay
from agent_hub.webhooks import store as webhook_store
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
GAP_REASONS = {"failed": 502, "signature": 401, "unstored": 500, "request": 400, "owner": 403, "size": 413}
"""Every reason of a gap of the delivery ledger (hub migration `20261222182000_github_delivery_ledger`) and an HTTP
status of it: none of them shows that the lost push was not the repository's (`agent_hub.automerge.mirrored`)."""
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

    def wanted_now(self, base: str, task: str | None = None) -> int:
        """The base of a push of `task` (the owner's unless named) the hub kept, as `heads.published` names it for the
        next read (`heads.pushed`); the rows it named."""
        with storing(self.desk.hub.pool) as connection:
            return int(heads.pushed(connection, self.repo, base=base, task=task or self.task, now=self.now()))

    def pushed(self, head: str, base: str, boundaries: list[str] | None = None) -> None:
        """The owner's push of `head` as the pull request's present head (`written`)."""
        self.desk.execute("UPDATE hub.core_pull SET head_sha = %s WHERE number = %s", head, NUMBER)
        self.written(head, base, [] if boundaries is None else boundaries)
        self.head = head

    def proves(self, head: str | None = None) -> bool:
        """Whether `hub.core_head_chain` proves `head` (the pull request's present head unless named) now."""
        [(found,)] = self.desk.rows(
            "SELECT hub.core_head_chain(%s, %s, %s) IS NOT NULL", self.repo, self.branch, head or self.head
        )
        return bool(found)

    def explain(self, base: str) -> str:
        """What the hub keeps of the default branch and of `base`, for the message of a failed check."""
        [repo] = self.desk.rows(
            "SELECT default_branch, github_id, ancestry_read_at, ancestry_github_id, ancestry_branch, ancestry_tip,"
            " ancestry_doubt_at, ancestry_void_at, hub.core_default_since(id) FROM hub.core_repo WHERE id = %s",
            self.repo,
        )
        answer = self.desk.rows(
            "SELECT wanted_at, number, asked_at, contained_at, due_at FROM hub.core_default_answer"
            " WHERE repo_id = %s AND base = %s",
            self.repo,
            base,
        )
        rows = self.desk.rows(
            "SELECT base_sha, at FROM hub.core_head_write WHERE repo_id = %s AND head_sha = %s", self.repo, self.head
        )
        return f"repo {tuple(repo)}, answer of {base}: {answer}, rows of the head {self.head}: {rows}"

    def wanted(self) -> heads.Ask:
        with storing(self.desk.hub.pool) as connection:
            return heads.wanted(connection, self.repo, now=self.now())

    def doubt(self) -> Any:
        return self.kept()[2]

    def expire(self) -> None:
        """The reader's pass at the hub's clock (`heads.expire`)."""
        with storing(self.desk.hub.pool) as connection:
            heads.expire(connection, self.now())

    def read(
        self,
        began: Any,
        state: State,
        known: frozenset[str] | None = None,
        ask: heads.Ask | None = None,
        *,
        fail: bool = False,
    ) -> bool:
        """A read that began at `began` and was answered from `state` (a replica's view): for each asked commit
        contained, outside when GitHub knows it (`known`, every commit of the scene by default), else no answer; with
        `fail` no comparison answered (a first page asked again without them, a REST compare that failed). True when
        the read was a sign of a step back itself (it moved the doubt)."""
        asked = self.wanted() if ask is None else ask
        before = self.doubt()

        def reply(commit: str) -> bool | None:
            if fail:
                return None
            if commit in state.contained:
                return True
            return False if known is None or commit in known else None

        answers = {commit: reply(commit) for commit in asked.asked}
        self.answered(began, state.github_id, state.branch, state.tip, answers, ask=asked)
        return bool(self.doubt() != before)

    def doubted(
        self, branch: str, before: str | None, after: str | None, forced: bool, github_id: int, *, tag: bool = False
    ) -> None:
        """The new hub's hand-off of a push delivery of `branch`, or of a tag with `tag`, as GitHub sends it
        (`handoff.signs`, the delivery's first step: plain is `forced` false with both heads)."""
        zero = "0" * 40
        [(name,)] = self.desk.rows("SELECT full_name FROM hub.core_repo WHERE id = %s", self.repo)
        payload = {
            "ref": f"refs/tags/v{self.now().timestamp():.0f}" if tag else f"refs/heads/{branch}",
            "before": before or zero,
            "after": after or zero,
            "forced": forced,
            "repository": {"id": github_id, "full_name": name, "owner": {"login": str(name).split("/")[0]}},
        }
        with storing(self.desk.hub.pool) as connection:
            handoff.signs(connection, "push", payload, self.now())

    def decides(self) -> bool:
        """The executor's question right before it writes a merge on the exemption, at the hub's clock now
        (`owners.holds`); its answer, whether or not the scene's pull request is the owner's."""
        [(name,)] = self.desk.rows("SELECT full_name FROM hub.core_repo WHERE id = %s", self.repo)
        with storing(self.desk.hub.pool) as connection:
            keys = {"org": self.desk.org, "repo": str(name), "number": NUMBER}
            return owners.holds(connection, **keys, now=self.now(), marked=[])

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

    def gap(self, github_id: int | None, skew: int, reason: str = "failed", delivery: str | None = None) -> str:
        """The delivery ledger found, now, a push the hub never stored, for `reason` (`GAP_REASONS`); GitHub's time of
        it `skew` seconds off. Its delivery ID."""
        delivery = delivery or str(uuid7())
        self.desk.execute(
            "INSERT INTO hub.gh_delivery_gap (hook, delivery_id, event, http_status, reason, delivered_at, listed_at,"
            " repository_id) VALUES ('app:agent', %s, 'push', %s, %s, %s, %s, %s)",
            delivery,
            GAP_REASONS[reason],
            reason,
            self.now() + timedelta(seconds=skew),
            self.now(),
            github_id,
        )
        return delivery

    def stored(self, delivery: str) -> None:
        """GitHub delivered the gap's push again and the hub stored it: the ledger closes the gap now, as
        `deliveryledger.store.CLOSE_STORED` does, before the relay hands the delivery on (follow-up of #4526, S1)."""
        self.desk.execute(
            "UPDATE hub.gh_delivery_gap SET closed_at = %s, closed_by = 'stored' WHERE delivery_id = %s"
            " AND closed_at IS NULL",
            self.now(),
            delivery,
        )

    def relayed(self, event: str, github_id: int, kind: str) -> None:
        """The relay hands on a stored delivery of `event` outside `deliveries.EVENTS` (a `repository` delivery) that
        names the scene's repository with `github_id`, from a hook of `kind` (`relay._hand_on`; follow-up of #4526,
        S3)."""
        [(name,)] = self.desk.rows("SELECT full_name FROM hub.core_repo WHERE id = %s", self.repo)
        repository = {"id": github_id, "full_name": name, "owner": {"login": str(name).split("/")[0]}}
        body = json.dumps({"action": "created", "repository": repository}).encode()
        stored = webhook_store.Stored(0, str(uuid7()), uuid4(), event, body, self.now(), kind)
        with storing(self.desk.hub.pool) as connection:
            relay._hand_on(connection, stored, self.now())

    def answered(
        self,
        began: Any,
        github_id: int,
        branch: str,
        tip: str,
        answers: dict[str, bool | None] | list[str],
        *,
        ask: heads.Ask | None = None,
        partial: bool = False,
    ) -> bool:
        """The reader kept a read that began at `began` (`reader._write_first`: `heads.answered` at the hub's time now,
        then the repository's row); `answers` per asked commit, or the asked commits GitHub named contained (each other
        one asked outside). With `partial` a first page GitHub answered with a null pull request node beside its error:
        the reader keeps what `graphql.parse_chain` reads of it without a confirmation and writes no row of the
        repository (`reader._partial`; follow-up of #4526, S5)."""
        asked = self.wanted() if ask is None else ask
        if isinstance(answers, list):
            answers = {commit: commit in answers or commit == tip for commit in asked.asked}
        if partial:
            chain = graphql.parse_chain(partial_page(github_id, branch, tip, answers, asked), asked.asked)
            assert chain is not None
            github_id, branch, tip = chain.github_id, str(chain.default_branch), str(chain.default_tip)
            answers = dict(chain.compared)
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
                confirm=not partial,
            )
            if partial:
                return found
            connection.execute(
                "UPDATE hub.core_repo SET default_branch = %s, github_id = %s WHERE id = %s",
                (branch, github_id, self.repo),
            )
        return found

    def count(self) -> int:
        """The answers the hub keeps of the repository."""
        [(found,)] = self.desk.rows("SELECT count(*) FROM hub.core_default_answer WHERE repo_id = %s", self.repo)
        return int(found)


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


def partial_page(
    github_id: int, branch: str, tip: str, answers: Mapping[str, bool | None], ask: heads.Ask
) -> GraphQLAnswer:
    """A first page as GitHub answers it when a part fails: the repository's ID, the default branch with its tip and
    each asked comparison (`base<index>`, null where `answers` has none), and a null pull request node beside its
    error (follow-up of #4526, S5)."""
    default: dict[str, Any] = {"name": branch, "target": {"oid": tip}}
    for index, commit in enumerate(ask.asked):
        state = answers.get(commit)
        compared = {"status": "BEHIND" if state else "DIVERGED", "aheadBy": 0 if state else 1}
        target = {"headTarget": {"oid": commit}, "baseTarget": {"oid": tip}}
        default[f"base{index}"] = None if state is None else compared | target
    data = {"repository": {"databaseId": github_id, "defaultBranchRef": default, "pullRequests": {"nodes": [None]}}}
    return GraphQLAnswer(data, (GraphQLIssue("NOT_FOUND", ("repository", "pullRequests", "nodes", 0)),))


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
class Spec:
    """What the specification (module docstring) says the hub keeps, computed by the model alone: the chain's tip,
    GitHub ID and branch of the newest kept read, the repository's ID and branch the reader wrote last, and the bases a
    confirmed read since the last break found contained."""

    tip: str | None = None
    github_id: int | None = None
    branch: str | None = None
    kept_id: int = GITHUB_ID
    kept_branch: str = "main"
    read_at: float | None = None
    valid: set[str] = field(default_factory=set)

    def read(
        self, ask: heads.Ask, state: State, answers: dict[str, bool | None], began: float, *, partial: bool = False
    ) -> str:
        """`confirmed`, `broken` or `nothing` for a read that asked `ask` and was answered `answers` from `state`; a
        `partial` one (a first page with a failed part) writes no row of the repository and confirms nothing, but a
        break it shows counts."""
        answers = dict(answers)
        if state.tip in ask.asked:
            answers[state.tip] = True
        other = state.github_id != self.kept_id or state.branch != self.kept_branch
        other = other or (self.github_id is not None and state.github_id != self.github_id)
        other = other or (self.branch is not None and state.branch != self.branch)
        link = (True if self.tip is None else None) if ask.tip is None else answers.get(ask.tip)
        if not partial:
            self.kept_id, self.kept_branch = state.github_id, state.branch
        if other or link is False:
            self.valid.clear()
            self.tip, self.github_id, self.branch, self.read_at = state.tip, state.github_id, state.branch, began
            return "broken"
        if partial or link is not True or self.tip != ask.tip:
            return "nothing"
        self.tip, self.github_id, self.branch, self.read_at = state.tip, state.github_id, state.branch, began
        self.valid |= {commit for commit in ask.asked if answers.get(commit) is True}
        self.valid -= {commit for commit in ask.asked if answers.get(commit) is False}
        return "confirmed"


@dataclass
class Run:
    """One generated order (module docstring) and its bookkeeping."""

    rng: random.Random
    hub: Hub
    rollout: bool
    world: World = field(default_factory=World)
    spec: Spec = field(default_factory=Spec)
    queue: list[Event] = field(default_factory=list)
    count: int = 0
    open: dict[int, float] = field(default_factory=dict)
    """The step backs whose window is open: their number and GitHub's time of them."""
    signs: list[float] = field(default_factory=list)
    """The times of the hub's signs (doubts, gaps, the old hub's rows in doubt, reads that broke the chain, expiry)."""
    base: str = ""
    """The base the pull request's present head was built on: every commit below the head but the owner's."""
    outage: tuple[float, float] = (0.0, 0.0)
    """A time in which every read can tell nothing (the comparisons fail, GitHub keeps refusing)."""
    stall: tuple[float, float] = (0.0, 0.0)
    """A time in which the reader stands still: no read begins and its pass sets no sign (point 5 of Review 2 of
    #4457); the deliveries, the ledger and the executor go on."""
    held: int = 0
    """The checks at which the executor's question held the exemption."""
    skew: int = 0
    """How many seconds the reader's clock is ahead of the hub's other processes (behind when negative), at most
    `heads.SKEW_S` either way: a read's start is kept by it (follow-up of #4526, S2)."""
    sent: int = 0
    """The merge writes sent on the exemption after the writer renewed its token or answered a 401 (`send`)."""
    partials: int = 0
    """The reads whose first page GitHub answered with a failed part (follow-up of #4526, S5)."""
    reading: bool = False
    checks: int = 0
    proved: int = 0
    recovered: int = 0
    failed: int = 0

    def put(self, at: float, kind: str, **data: Any) -> None:
        self.count += 1
        heapq.heappush(self.queue, Event(at, self.count, kind, data))

    # --- GitHub

    def push(
        self, at: float, before: str | None, after: str | None, *, forced: bool, step: int | None, tag: bool = False
    ) -> None:
        """GitHub delivers a push of the default branch, or of a tag with `tag`: on time, late, doubled, or lost (found
        by the ledger later with any reason of a gap, with GitHub's time an hour ahead or behind, or never found), or
        lost, found by the ledger, delivered again and stored - the ledger closes the gap as `stored` - and handed on by
        the relay only minutes after that (follow-up of #4526, S1)."""
        world, rng = self.world, self.rng
        data: dict[str, Any] = {"branch": world.branch, "before": before, "after": after, "forced": forced}
        data |= {"github_id": world.github_id, "step": step, "tag": tag}
        fate = rng.random()
        if fate < 0.55:
            self.put(at + rng.randint(0, 20), "delivery", **data)
        elif fate < 0.7:
            self.put(at + rng.randint(60, 400), "delivery", **data)
        elif fate < 0.8:
            self.put(at + rng.randint(0, 30), "delivery", **data)
            self.put(at + rng.randint(30, 300), "delivery", **data)
        elif fate < 0.87:
            skew, reason = rng.randint(-3600, 3600), rng.choice(sorted(GAP_REASONS))
            self.put(at + rng.randint(30, 600), "gap", github_id=world.github_id, step=step, skew=skew, reason=reason)
        elif fate < 0.94:  # the ledger lists it, GitHub delivers it again, the ledger closes it, the relay hands it on
            listed = at + rng.randint(30, 300)
            closed = listed + rng.randint(1, 300)
            delivery = str(uuid7())
            gap = {"github_id": world.github_id, "step": step, "skew": 0, "reason": "failed", "delivery": delivery}
            self.put(listed, "gap", **gap)
            self.put(closed, "stored", github_id=world.github_id, delivery=delivery)
            self.put(closed + rng.randint(1, 400), "delivery", **data)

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
            self.put(at + rng.randint(heads.STALE_S + 1, 120), "read", fail=True)  # a read that fails after the page
        elif choice < 0.88:  # the default branch renamed: the same commits
            world.branch = f"renamed{world.made}"
        elif choice < 0.92:  # the repository deleted and created again under its name, its first push maybe a tag's
            world.github_id += 1000
            world.branch = "main"
            world.tip = world.commit(None, "9")
            step = self.step_back(at)
            self.push(at, None, world.tip, forced=False, step=step, tag=rng.random() < 0.5)
            # its `repository` delivery, an event outside `deliveries.EVENTS`, through a hook of either kind (S3)
            hook = rng.choice((webhook_store.OWNER, webhook_store.APP))
            self.put(at + rng.randint(0, 60), "repository", github_id=world.github_id, step=step, hook=hook)
            self.put(at + rng.randint(heads.STALE_S + 1, 120), "read", fail=True)
        elif choice < 0.95:  # a tag pushed: no sign
            self.push(at, None, world.commit(world.tip, "7"), forced=False, step=None, tag=True)
        world.keep(at)

    # --- the hub

    def delivered(self, event: Event) -> None:
        data, hub = event.data, self.hub
        default, kept_id, _doubt = hub.kept()
        plain = data["forced"] is False and data["before"] is not None and data["after"] is not None
        branch = None if data["tag"] else data["branch"]
        if self.rollout and self.rng.random() < 0.5:  # the hub of before takes it, a tag never
            if branch is not None:
                hub.old_hub(branch, plain, data["after"])
            recognised = branch == default and not plain
        else:  # a tag push and any push of another GitHub ID are compared by the ID (point 3 of Review 2 of #4457)
            pushed = (data["branch"], data["before"], data["after"], data["forced"], data["github_id"])
            hub.doubted(*pushed, tag=data["tag"])
            recognised = (branch == default and not plain) or data["github_id"] != kept_id
        if recognised:
            self.sign(event.at, data["step"])

    def gap(self, event: Event) -> None:
        """A gap counts for the repository whose GitHub ID the hub keeps (point 2 of the third analysis); one of the
        repository created again names an ID the hub does not know yet and is no sign: the next read answers it."""
        data = event.data
        self.hub.gap(data["github_id"], data["skew"], data["reason"], data.get("delivery"))
        if data["github_id"] == self.hub.kept()[1]:  # whatever its reason (point 2 of Review 2 of #4457)
            self.sign(event.at, data["step"])
        elif data["github_id"] == self.world.github_id:  # it counts once a read keeps the new ID: no proof before
            self.signs.append(event.at)

    def stored(self, event: Event) -> None:
        """The ledger closes a gap as `stored` before the relay hands the delivery on: the closing is a sign itself, so
        no window opens again between the two (follow-up of #4526, S1)."""
        data = event.data
        self.hub.stored(data["delivery"])
        if data["github_id"] in (self.hub.kept()[1], self.world.github_id):
            self.sign(event.at, None)

    def repository(self, event: Event) -> None:
        """A `repository` delivery of the repository created again, outside `deliveries.EVENTS`: a sign of another
        GitHub ID through every hook but an `app` hook while the relay hands those to no reader (S3)."""
        data = event.data
        kept_id = self.hub.kept()[1]
        self.hub.relayed("repository", data["github_id"], data["hook"])
        app = data["hook"] == webhook_store.APP and not relay.APP_HOOK_HANDOFF
        if data["github_id"] != kept_id and not app:
            self.sign(event.at, data["step"])

    def send(self, event: Event) -> None:
        """The writer sends the merge on the exemption after it renewed its token or answered a 401, seconds after the
        executor's question held (`check`): it asks again right before the send (`executor._proof`, which asks
        `owners.holds` as `decides` does; follow-up of #4526, S4), and a send it lets through is checked as (a)."""
        before = self.hub.doubt()
        holds = self.hub.decides()
        if self.hub.doubt() != before:
            self.sign(self.since_doubt(), None)
        if holds and self.hub.proves():
            self.sent += 1
            self.safe(event.at, "the merge write sent after the token's renewal")

    def since_doubt(self) -> float:
        """The hub's doubt in seconds after the scene's start, as `expire` set it: `heads.WINDOW_S` less a microsecond
        before the newest kept read's start, by the reader's clock."""
        return float((self.hub.doubt() - self.hub.start).total_seconds())

    def sign(self, at: float, step: int | None) -> None:
        self.signs.append(at)
        if step is not None:
            self.open.pop(step, None)

    def began(self, event: Event) -> None:
        if self.reading or self.stall[0] <= event.at < self.stall[1]:  # the reader stands still: no read begins
            return
        self.reading = True
        lag = self.rng.randint(0, heads.STALE_S - 1)
        ask = self.hub.wanted()
        fail = self.outage[0] <= event.at < self.outage[1] or self.rng.random() < 0.15
        fail = fail or bool(event.data.get("fail"))  # a read that fails after the page showed a break
        partial = not fail and self.rng.random() < 0.1  # a null pull request node beside its error (S5)
        later = event.at + self.rng.randint(0, 3)
        self.put(later, "answer", began=event.at, ask=ask, seen=event.at - lag, fail=fail, partial=partial)

    def answered(self, event: Event) -> None:
        """A read's answer kept: its start by the reader's clock (`skew`), the real start for what GitHub answered."""
        data, hub, world = event.data, self.hub, self.world
        state = world.seen(data["seen"])
        ask: heads.Ask = data["ask"]
        current = state == world.state()
        fail, partial = bool(data["fail"]), bool(data["partial"])
        answers: dict[str, bool | None] = {commit: None if fail else commit in state.contained for commit in ask.asked}
        stamped = data["began"] + self.skew
        expected = self.spec.read(ask, state, answers, stamped, partial=partial)
        began = hub.start + timedelta(seconds=stamped)
        confirmed = hub.answered(began, state.github_id, state.branch, state.tip, answers, ask=ask, partial=partial)
        self.reading = False
        self.failed += fail
        self.partials += partial
        assert confirmed == (expected == "confirmed"), f"the read that began at {data['began']} was {expected}: {ask}"
        if expected != "nothing":  # a read that began a minute after a step back and could tell answers it
            for step, at in list(self.open.items()):
                if at <= data["began"] - heads.STALE_S:
                    del self.open[step]
        if expected == "broken":
            self.sign(event.at, None)
        quiet = all(at <= stamped - heads.WINDOW_S for at in self.signs)
        if expected == "confirmed" and current and quiet and self.base in self.spec.valid:
            assert hub.proves(), (
                f"(b) the confirming read that began at {data['began']} did not give the proof back:"
                f" {hub.explain(self.base)}, ask {ask}, signs {self.signs[-3:]}"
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

    def expired(self, at: float) -> None:
        """The reader's pass: once the newest kept read is older than `heads.MAX_AGE_S`, a sign a minute before now;
        none while the reader stands still."""
        if self.stall[0] <= at < self.stall[1]:
            return
        before = self.hub.doubt()
        self.hub.expire()
        if self.hub.doubt() != before:
            self.sign(self.since_doubt(), None)

    def check(self, at: float) -> None:
        """(a) after every step, as the executor asks it right before it writes (`owners.holds`, which sees the age of
        the newest kept read itself, also while the reader stands still): a sign it sets is a sign of the model too.
        Where it holds, the writer may send seconds later, after it renewed its token or answered a 401 (`send`)."""
        self.checks += 1
        before = self.hub.doubt()
        holds = self.hub.decides()
        self.held += holds
        if self.hub.doubt() != before:
            self.sign(self.since_doubt(), None)
        if holds and self.rng.random() < 0.2:
            self.put(at + self.rng.randint(1, 30), "send")
        if self.hub.proves():
            self.proved += 1
            self.safe(at, "the proof holds")

    def safe(self, at: float, what: str) -> None:
        """(a) at `at`: the base is in the real default branch, or a window of a step back is open, and none longer
        than `heads.STALE_S` + `heads.MAX_AGE_S` and the seconds the reader's clock is ahead (module docstring of
        `heads`)."""
        world = self.world
        if self.base in world.ancestors(world.tip):
            return
        assert self.open, (
            f"(a) at {at}: {what} while the base {self.base} is not in the real default branch"
            f" {world.branch} of the repository {world.github_id}, and no window is open"
        )
        longest = heads.STALE_S + max(self.skew, 0) + heads.MAX_AGE_S
        assert any(at - since <= longest for since in self.open.values()), (
            f"(a) at {at}: {what} {at - max(self.open.values())} seconds after the step back, longer than {longest}"
        )

    def run(self, until: float) -> None:
        hub, world, rng = self.hub, self.world, self.rng
        world.tip = world.commit(None)
        for _ in range(3):
            world.tip = world.commit(world.tip)
        world.keep(0)
        self.base = world.tip
        hub.pushed(world.commit(world.tip, "e"), world.tip)
        start = rng.uniform(100, until - 900)
        self.outage = (start, start + 900)
        still = rng.uniform(100, until - 1200)
        self.stall = (still, still + 1200)
        at = 1.0
        while at < until:
            self.put(at, "act")
            at += rng.choice((3, 5, 10, 20, 40, 60))
        at = 2.0
        while at < until + 400:
            self.put(at, "read")
            at += rng.choice((20, 45, 60, 90))
        handlers: dict[str, Callable[[Event], None]] = {
            "act": lambda event: self.act(event.at),
            "delivery": self.delivered,
            "gap": self.gap,
            "stored": self.stored,
            "repository": self.repository,
            "send": self.send,
            "read": self.began,
            "answer": self.answered,
            "owner": self.owner,
        }
        while self.queue:
            event = heapq.heappop(self.queue)
            hub.at(event.at)
            self.expired(event.at)
            handlers[event.kind](event)
            self.check(event.at)

    def recover(self) -> None:
        """(b) at the end: with GitHub quiet, the owner's push on the default branch as it is and reads that each begin
        a minute after the hub's last sign give the proof back: one that breaks the chain, then one that confirms it
        and asks the base, behind at most every other base the hub keeps, `heads.BASES_PER_READ` a read."""
        hub, world = self.hub, self.world
        elapsed = (hub.now() - hub.start).total_seconds()
        hub.at(max([*self.signs, elapsed]) + heads.WINDOW_S - min(self.skew, 0) + 1)  # by the reader's clock
        self.base = world.tip
        hub.pushed(world.commit(world.tip, "e"), world.tip)
        hub.wanted_now(world.tip)
        bound = 3 + -(-hub.count() // heads.BASES_PER_READ)
        for _ in range(bound):
            if hub.proves():
                break
            hub.read(hub.now() + timedelta(seconds=self.skew), world.state())
            hub.at((hub.now() - hub.start).total_seconds() + heads.WINDOW_S + 1)
        assert hub.proves(), f"(b) {bound} quiet reads did not give the proof back: {hub.explain(self.base)}"


@pytest.mark.parametrize("seed", range(12))
@pytest.mark.parametrize("rollout", [False, True], ids=["new hub", "rollout"])
def test_generated_orders_never_prove_a_base_outside_the_real_default_branch(
    checkpoints: Checkpoints, seed: int, rollout: bool
) -> None:
    """(a) and (b) of the module docstring over a generated order of 40 minutes of GitHub's actions, deliveries (tag
    pushes among them), gaps of every reason and reads, fifteen minutes of them reads that cannot tell, reads that fail
    after their page showed a break, and twenty minutes in which the reader stands still; in `rollout` the hub of before
    takes half of the deliveries."""
    run = Run(random.Random(seed * 2 + rollout), scene(checkpoints), rollout)
    run.skew = run.rng.randint(-heads.SKEW_S, heads.SKEW_S)
    run.run(2400)
    run.recover()
    counts = f"checks {run.checks} proved {run.proved} recovered {run.recovered} held {run.held} sent {run.sent}"
    print("seed", seed, rollout, "skew", run.skew, counts, "partial", run.partials)
    assert run.checks > 50
    assert run.failed > 5


# ------------------------------------------------------------------ the findings of Review 2 of #4440


def state(tip: str, *contained: str, branch: str = "main", github_id: int = GITHUB_ID) -> State:
    """GitHub's repository with the default branch `branch` at `tip`, which contains `contained` besides it."""
    return State(github_id, branch, tip, frozenset({tip, *contained}))


def test_finding_1_rows_of_the_hub_of_before_never_make_a_proof(checkpoints: Checkpoints) -> None:
    """Review 2 of #4440, finding 1 (HIGH): rows the hub of before wrote into `hub.core_default_head` (a late A->B and
    an A->C after the rewind B->A) made a false line through B, and the proof measured against B counted. Now no row of
    that table counts, whenever it was written: only GitHub's answers do, and a row in doubt the old hub still writes
    suspends them as a doubt of the new hub would, until a read a minute later confirms the chain."""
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
    assert not hub.proves(), "the old hub's row in doubt did not suspend the answer"
    hub.at(30 + heads.WINDOW_S + 1)
    hub.read(hub.now(), state(A))
    assert hub.proves(), "one read did not give the proof back"


def test_finding_2_a_gap_counts_by_the_hubs_clock_never_by_github_s(checkpoints: Checkpoints) -> None:
    """Review 2 of #4440, finding 2 (HIGH): the gap check compared GitHub's `delivered_at` with the hub's clock, so a
    lost forced push whose GitHub time lay before the read (GitHub's clock behind) was taken as answered. Now only the
    hub's time the ledger found the gap (`listed_at`) counts: a gap listed after the newest kept read began less a
    minute suspends the answers whatever GitHub's time, one listed long before it nothing, even with GitHub's time
    after the read; a read that began a minute after the gap gives them back."""
    hub = scene(checkpoints)
    hub.pushed("e5" * 20, A)
    hub.gap(GITHUB_ID, skew=3600)  # GitHub's time an hour ahead, listed ten minutes before the read
    hub.at(600)
    hub.read(hub.now(), state(A))
    assert hub.proves(), "a gap listed ten minutes before the read suspended it because of GitHub's time"
    hub.at(630)
    hub.gap(GITHUB_ID, skew=-3600)  # GitHub's time an hour before the read, listed after it began
    assert not hub.proves(), "a gap listed after the read began did not suspend it (GitHub's clock behind)"
    hub.at(630 + heads.WINDOW_S - 10)
    hub.read(hub.now(), state(A))
    assert not hub.proves(), "a read that began within the two minutes after the gap counted"
    hub.at(630 + heads.WINDOW_S + 1)
    hub.read(hub.now(), state(A))
    assert hub.proves(), "one read did not give the proof back"


def test_a_break_voids_the_answers_of_a_reader_whose_clock_runs_ahead(checkpoints: Checkpoints) -> None:
    """Follow-up of #4558 (case `new hub-10` of the generated orders): a break voided the answers kept before at the
    hub's time it kept the read, while an answer counts from its read's start by the reader's clock. With that clock
    60 seconds ahead, an answer kept 20 seconds before the repository was created again outlived the break and proved
    the old base again once a read confirmed the new chain, with no window open. Now the void is at least the start
    of the break and of the newest kept read before it. Red on develop: the old base proved after the new chain."""
    ahead = timedelta(seconds=60)
    hub = scene(checkpoints)
    hub.pushed("e5" * 20, A)
    hub.at(10)
    hub.read(hub.now() + ahead, state(A))
    assert hub.proves()
    hub.at(30)  # the repository created again: another GitHub ID, a commit that does not contain A
    hub.read(hub.now() + ahead, state(C, github_id=GITHUB_ID + 1000))
    assert not hub.proves()
    hub.at(30 + heads.WINDOW_S + 61)
    hub.read(hub.now() + ahead, state(C, github_id=GITHUB_ID + 1000))
    assert not hub.proves(), "an answer kept before the break proved the old base again after the new chain"


def unread(hub: Hub, began: Any, branch: str | None, ask: heads.Ask) -> bool:
    """A read whose default branch or tip GitHub failed on (`heads.answered` with `default` false), then the
    repository's row as the reader writes it (`store.write_repo` keeps the stored branch where GitHub gave no name): it
    names the GitHub ID and `branch` (None: GitHub gave no name), no tip and no answer."""
    with storing(hub.desk.hub.pool) as connection:
        found = heads.answered(
            connection,
            hub.repo,
            ask=ask,
            github_id=GITHUB_ID,
            branch=branch,
            tip=None,
            answers=dict.fromkeys(ask.asked),
            began=began,
            now=hub.now(),
            default=False,
        )
        if branch is not None:
            connection.execute("UPDATE hub.core_repo SET default_branch = %s WHERE id = %s", (branch, hub.repo))
    return found


def contained(hub: Hub, base: str) -> Any:
    """The start of the newest kept read that found `base` contained (`hub.core_default_answer.contained_at`)."""
    rows = hub.desk.rows(
        "SELECT contained_at FROM hub.core_default_answer WHERE repo_id = %s AND base = %s", hub.repo, base
    )
    return rows[0][0] if rows else None


def kept_tip(hub: Hub) -> Any:
    """The tip of the newest kept read (`hub.core_repo.ancestry_tip`)."""
    [(tip,)] = hub.desk.rows("SELECT ancestry_tip FROM hub.core_repo WHERE id = %s", hub.repo)
    return tip


def test_review_of_4589_a_read_that_asked_the_old_tip_after_a_break_without_a_tip_confirms_nothing(
    checkpoints: Checkpoints,
) -> None:
    """Review of #4589 (to-do 188 of the task): no test ran a read that asked the tip kept before a break whose
    read GitHub failed on the default branch (`default` false, no tip stored), with commits GitHub answers
    contained; the generated orders never use `default` false. Such a read was asked before the break and must
    confirm nothing: its tip is no longer the kept one, so B, which GitHub's main never contained before, gets no
    answer."""
    hub = scene(checkpoints)
    hub.pushed("e5" * 20, B)
    hub.at(10)
    hub.read(hub.now(), state(A))  # the chain at A; B is outside
    assert kept_tip(hub) == A
    stale = heads.Ask(A, (B,))  # asked before the break: the old tip and B
    hub.at(20)
    assert not unread(hub, hub.now(), "trunk", heads.Ask(A, (B,)))  # renamed, tip failed: a break without a tip
    assert (hub.kept()[0], kept_tip(hub)) == ("trunk", None)
    hub.at(20 + heads.WINDOW_S + heads.STALE_S + 1)
    assert not hub.answered(hub.now(), GITHUB_ID, "trunk", C, {A: True, B: True}, ask=stale)
    assert kept_tip(hub) is None, "a read that asked the old tip after a break without a tip moved the chain"
    assert contained(hub, B) is None, "a read that asked the old tip after a break without a tip confirmed B"
    assert not hub.proves(), "the proof against B counted"


def test_review_of_4589_two_breaks_without_a_tip_with_a_read_between_that_asked_none(
    checkpoints: Checkpoints,
) -> None:
    """Review of #4589 (to-do 188 of the task): two breaks whose reads GitHub failed on the default branch (each under
    another name, so each breaks the chain and stores no tip), and between them a read that asked no tip (the chain
    started again at C). A read asked before the first break (the old tip A) and one asked before the second (the tip C
    of the read between) each confirm nothing afterwards: after the second break no tip is kept, so neither tip they
    asked is the kept one, and B, never found contained, stays without an answer."""
    hub = scene(checkpoints)
    hub.pushed("e5" * 20, B)
    hub.at(10)
    hub.read(hub.now(), state(A))
    before_first = heads.Ask(A, (B,))
    hub.at(20)
    assert not unread(hub, hub.now(), "trunk", heads.Ask(A, (B,)))
    assert kept_tip(hub) is None
    hub.at(20 + heads.WINDOW_S + heads.STALE_S + 1)
    between = heads.Ask(None, (B,))  # the read between asked no tip: it starts the chain again at C, outside B
    hub.answered(hub.now(), GITHUB_ID, "trunk", C, {B: False}, ask=between)
    assert kept_tip(hub) == C
    before_second = heads.Ask(C, (B,))
    hub.at(2 * (heads.WINDOW_S + heads.STALE_S) + 30)
    assert not unread(hub, hub.now(), "main", heads.Ask(C, (B,)))  # renamed back, tip failed: the second break
    assert (hub.kept()[0], kept_tip(hub)) == ("main", None)
    hub.at(3 * (heads.WINDOW_S + heads.STALE_S) + 40)
    for stale in (before_first, before_second):
        assert not hub.answered(hub.now(), GITHUB_ID, "main", C, {A: True, B: True}, ask=stale)
        assert kept_tip(hub) is None, f"a read that asked {stale.tip} after the second break moved the chain"
        assert contained(hub, B) is None, f"a read that asked {stale.tip} after the second break confirmed B"
        hub.at(3 * (heads.WINDOW_S + heads.STALE_S) + 50)
    assert not hub.proves(), "the proof against B counted"


def test_the_first_turn_asks_the_base_of_the_push_named_first(checkpoints: Checkpoints) -> None:
    """Follow-up of #4558, point (2) of Review 2: the first turn of a read (`heads._OPEN`, lane `pushed`) ordered bases
    never asked by their SHA, so a base named later with a lower SHA went first, every time. Now it orders them by the
    time they were named, as the second turn does. Red on develop: A, named later, came before B."""
    hub = scene(checkpoints)
    hub.at(10)
    hub.wanted_now(B)  # named first, the higher SHA
    hub.at(20)
    hub.wanted_now(A)
    asked = [commit for commit in hub.wanted().asked if commit in (A, B)]
    assert asked[:1] == [B], f"the first turn did not ask the base named first: {asked}"


def test_point_2_a_gap_counts_for_its_own_repository_and_one_without_an_id_for_every_one(
    checkpoints: Checkpoints,
) -> None:
    """Third analysis of #4457, point 2 (MEDIUM, availability): a gap of a GitHub ID no repository of the hub has
    counted against every repository, so anybody who can push to any repository of any installation could hold the
    owner's proofs. Now a gap that names an ID counts for that repository only; a gap that names none counts for every
    repository (the ledger cannot place it, and nobody outside can make one: a push names its repository). Red on
    8952407e: the foreign gap suspended the proof."""
    hub = scene(checkpoints)
    hub.pushed("e5" * 20, A)
    hub.read(hub.now(), state(A))
    assert hub.proves()
    hub.at(60)
    hub.gap(987_654_321, skew=0)  # a push of an ID no repository of the hub has
    assert hub.proves(), "a gap of another repository suspended the owner's proof"
    hub.gap(GITHUB_ID + 1, skew=0)
    assert hub.proves(), "a gap of another repository suspended the owner's proof"
    hub.gap(None, skew=0)  # the ledger names no repository
    assert not hub.proves(), "a gap without a repository did not suspend the answer"
    hub.at(60 + heads.WINDOW_S + 1)
    hub.read(hub.now(), state(A))
    assert hub.proves()
    hub.gap(GITHUB_ID, skew=0)
    assert not hub.proves(), "a gap of the repository itself did not suspend the answer"


def test_finding_3_a_repository_created_again_voids_the_answer(checkpoints: Checkpoints) -> None:
    """Review 2 of #4440, finding 3 (HIGH): a repository created again under its name with another GitHub ID inherited
    the line. Now a push of another ID than the hub keeps suspends the answers at once, a plain one too, the read that
    names the other ID voids them, and they count only for the repository's current GitHub ID."""
    hub = scene(checkpoints)
    hub.pushed("e5" * 20, A)
    hub.read(hub.now(), state(A))
    assert hub.proves()
    hub.at(10)
    hub.doubted("main", A, B, False, GITHUB_ID + 1)  # a plain push, but of the repository created again
    assert not hub.proves(), "a push of another GitHub ID did not suspend the answer"
    hub.at(10 + heads.WINDOW_S + 1)
    assert hub.read(hub.now(), state(B, github_id=GITHUB_ID + 1))  # the new repository has no A: a sign itself
    assert not hub.proves()
    hub.desk.execute(
        "UPDATE hub.core_repo SET ancestry_github_id = %s, ancestry_doubt_at = NULL, ancestry_void_at = NULL"
        " WHERE id = %s",
        GITHUB_ID,
        hub.repo,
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
    the read that names the new branch was compared with the old name and taken as no doubt. So that read breaks the
    chain, at the hub's time it keeps it; a later read gives the proof back."""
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
    hub.at(2 * heads.STALE_S + heads.WINDOW_S + 3)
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
        assert "ancestry_void_at" in text


def test_the_reader_asks_the_heads_the_ways_back_rest_on(checkpoints: Checkpoints) -> None:
    """`heads.wanted` names the base of the owner's newest row of each open pull request's head and of each boundary
    of its way back; a row of anybody else's task asks nothing, and the proof needs every base of its way back
    contained. A base found outside is asked again only after its wait (`due_at`)."""
    hub = scene(checkpoints)
    hub.pushed("e5" * 20, A, ["e6" * 20])
    hub.at(1)
    hub.written("e6" * 20, B, [])
    assert set(hub.wanted().bases) == {A, B}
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
    assert set(hub.wanted().bases) == {A, B}
    hub.read(hub.now(), state(A))
    assert not hub.proves(), "a way back counted with a base GitHub did not name contained"
    hub.at(3)
    assert B not in hub.wanted().bases, "a base found outside was asked again before its wait"
    hub.at(2 + 2 * heads.STALE_S)
    assert hub.wanted().bases == (B,)
    hub.read(hub.now(), state(A, B))
    assert hub.proves()


# ------------------------------------------------------------------ the analyses of #4457


def chain(hub: Hub, count: int, world: World, *, number: int = NUMBER) -> list[str]:
    """The present head of the pull request `number` with a way back of `count` rows, each measured against another
    head of the default branch, all contained in GitHub's branch; the bases, the oldest push first."""
    bases = []
    for _ in range(count):
        world.tip = world.commit(world.tip)
        bases.append(world.tip)
    heads_of = [world.commit(None, "e") for _ in range(count)]
    for index in reversed(range(1, count)):
        hub.written(heads_of[index], bases[index], [heads_of[index + 1]] if index + 1 < count else [])
    hub.desk.execute("UPDATE hub.core_pull SET head_sha = %s WHERE number = %s", heads_of[0], number)
    hub.written(heads_of[0], bases[0], [heads_of[1]] if count > 1 else [])
    if number == NUMBER:
        hub.head = heads_of[0]
    return bases


def test_point_1_a_proof_of_more_bases_than_a_read_asks_counts_and_the_oldest_is_asked(
    checkpoints: Checkpoints,
) -> None:
    """Second analysis of #4457, point 1 (HIGH, liveness): with more than 50 bases the newest 50 were always asked and
    the oldest never. Now the answers stay per base: a way back of 120 rows with 120 bases counts after
    ceil(120 / 16) reads, every base is asked once, and no read gives the proof before every base has an answer."""
    hub, world = scene(checkpoints), World()
    world.tip = world.commit(None)
    hub.at(1)
    bases = chain(hub, 120, world)
    asked: list[str] = []
    reads = 0
    while not hub.proves():
        assert reads < -(-120 // heads.BASES_PER_READ), "the proof did not come back within the bound of reads"
        ask = hub.wanted()
        assert len(ask.bases) <= heads.BASES_PER_READ
        asked += ask.bases
        hub.at(200 + reads)
        assert not hub.read(hub.now(), world.state(), ask=ask)
        reads += 1
        assert hub.proves() == (set(bases) <= {world.tip, *asked})
    assert len(asked) == len(set(asked)), "a valid answer was asked again"
    assert reads == -(-120 // heads.BASES_PER_READ)


def test_point_1_a_sign_followed_by_a_confirmed_chain_gives_every_answer_back(checkpoints: Checkpoints) -> None:
    """Third analysis of #4457, the principle: a sign suspends the answers and does not delete them. After a forced
    push the proof of 120 bases is held; one read that began a minute later and finds the kept tip contained in its tip
    (the default branch moved on meanwhile) gives it back without asking any base again. Red on 8952407e: every base
    had to be asked again, 8 reads."""
    hub, world = scene(checkpoints), World()
    world.tip = world.commit(None)
    hub.at(1)
    chain(hub, 120, world)
    for second in range(8):
        hub.at(200 + second)
        hub.read(hub.now(), world.state())
    assert hub.proves()
    hub.at(300)
    hub.doubted("main", world.tip, world.tip, True, GITHUB_ID)  # forced, to where it was
    assert not hub.proves(), "the forced push did not suspend the answers"
    world.tip = world.commit(world.tip)  # a plain push on top
    hub.at(300 + heads.WINDOW_S + 1)
    ask = hub.wanted()
    assert ask.bases == (), "a base with a valid answer was asked again"
    assert not hub.read(hub.now(), world.state(), ask=ask)
    assert hub.proves(), "the confirmed chain did not give the answers back"


def test_point_1_reads_that_fail_in_a_row_hold_the_proof_after_a_bounded_time(checkpoints: Checkpoints) -> None:
    """Third analysis of #4457, point 1 (MEDIUM): a read without comparisons (a first page asked again, a rate limit)
    skipped the tip check, wrote no sign and kept the old answers valid without end. Now such a read keeps nothing and
    confirms nothing while the tip moved; once the newest kept read began more than `heads.MAX_AGE_S` seconds ago, the
    reader's pass sets a sign and the proof is held, and the first read that confirms the chain gives it back. A read
    that finds the same tip confirms it without a comparison. Red on 8952407e: the proof held after twenty minutes."""
    hub, world = scene(checkpoints), World()
    world.tip = world.commit(None)
    hub.pushed("e5" * 20, world.tip)
    hub.read(hub.now(), world.state())
    assert hub.proves()
    for minute in range(1, 21):  # the tip moves, every read fails
        world.tip = world.commit(world.tip)
        hub.at(60 * minute)
        hub.expire()
        assert not hub.read(hub.now(), world.state(), fail=True)
        if 60 * minute <= heads.MAX_AGE_S:
            assert hub.proves(), "a failed read held the proof before its time"
    assert not hub.proves(), "reads that failed for twenty minutes kept the proof"
    hub.at(60 * 21)
    hub.expire()
    assert not hub.read(hub.now(), world.state())  # the kept tip is in the tip found: the chain holds
    assert hub.proves(), "the first read that confirmed the chain did not give the proof back"
    for minute in range(22, 40):  # GitHub answers no comparison, but the tip stays where it is: it confirms itself
        hub.at(60 * minute)
        hub.expire()
        assert not hub.read(hub.now(), world.state(), fail=True)
    assert hub.proves(), "a read of the same tip did not confirm the chain"


def test_point_1_a_step_back_followed_by_a_return(checkpoints: Checkpoints) -> None:
    """The principle, the other way: GitHub forces the default branch back, so the base leaves it, and later brings
    the old history back. The read that finds the kept tip outside its tip voids the answers for good; after the return
    the base is asked again and counts once a read finds it contained. Red on 8952407e: none (the same outcome)."""
    hub, world = scene(checkpoints), World()
    world.tip = world.commit(None)
    old = world.commit(world.tip)
    world.tip = old
    hub.pushed("e5" * 20, old)
    hub.read(hub.now(), world.state())
    assert hub.proves()
    gone = world.state()
    world.tip = world.commit(world.parents[old])  # forced beside it: nothing delivered
    hub.at(100)
    assert hub.read(hub.now(), world.state()), "the step back was no sign"
    assert not hub.proves()
    world.tip = world.commit(old)  # the old history comes back, with a commit on top
    hub.at(100 + heads.STALE_S + 1)
    assert hub.read(hub.now(), world.state()), "the kept tip of the step back is outside the return: a break"
    assert not hub.proves()
    hub.at(100 + heads.STALE_S + heads.WINDOW_S + 2)
    assert old in hub.wanted().bases or hub.wanted().tip == old
    assert not hub.read(hub.now(), world.state())
    assert hub.proves(), "the base the return brought back did not count again"
    assert old in gone.contained


def test_point_1_bases_of_gone_heads_never_starve_the_proof_the_read_walks(checkpoints: Checkpoints) -> None:
    """Second analysis of #4457, point 1 (liveness): 30 bases of heads no open pull request has any more, never
    answered, wait before the base of the present head. Each is asked, found outside and then waits ever longer, so
    the base the read's walk names is asked at the next read and the proof comes back with it."""
    hub = scene(checkpoints)
    stale = [f"{number:040x}" for number in range(1, 31)]
    for base in stale:
        assert hub.wanted_now(base) == 1
    for second in (1, 2):  # both reads ask the stale bases, GitHub answers them outside
        hub.at(second)
        hub.read(hub.now(), state(C, A))
    asked = hub.desk.rows("SELECT base FROM hub.core_default_answer WHERE asked_at IS NOT NULL")
    assert set(stale) <= {row[0] for row in asked}
    hub.at(10)
    hub.pushed("e5" * 20, A)
    assert A in hub.wanted().bases
    assert not hub.read(hub.now(), state(C, A))
    assert hub.proves()


def test_point_1_a_lost_forced_push_is_a_sign_of_the_next_read(checkpoints: Checkpoints) -> None:
    """Second analysis of #4457, point 1, the guard that makes keeping the answers safe: GitHub forces the default
    branch back, and neither the delivery nor a gap ever reaches the hub. The proof may count only in the window, until
    the first read that began a minute after the step back: the tip it asks (the one the read before found) is not in
    the current tip, so that read voids every answer kept before; the read after it gives the proof back."""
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
    hub.at(100 + heads.STALE_S + heads.WINDOW_S + 2)
    assert not hub.read(hub.now(), world.state())
    assert hub.proves()
    hub.pushed("e7" * 20, gone)
    hub.at(100 + heads.STALE_S + heads.WINDOW_S + 3)
    hub.read(hub.now(), world.state())
    assert not hub.proves(), "a head the step back took away counted again"


def test_point_2_a_read_of_another_github_id_is_a_doubt(checkpoints: Checkpoints) -> None:
    """Second analysis of #4457, point 2: a read that names another GitHub ID than the hub kept breaks the chain, so a
    stale answer of the old repository cannot count; a read a minute later gives the proof back."""
    hub = scene(checkpoints)
    hub.pushed("e5" * 20, A)
    hub.read(hub.now(), state(A))
    assert hub.proves()
    hub.at(10)
    assert hub.read(hub.now(), state(A, github_id=GITHUB_ID + 7))
    assert not hub.proves(), "a read of another GitHub ID counted"
    hub.at(10 + heads.WINDOW_S - 5)
    hub.read(hub.now(), state(A, github_id=GITHUB_ID + 7))
    assert not hub.proves(), "a read that began within the two minutes counted"
    hub.at(10 + heads.WINDOW_S + 1)
    assert not hub.read(hub.now(), state(A, github_id=GITHUB_ID + 7))
    assert hub.proves()


def test_point_3_only_a_merge_owners_push_names_a_base(checkpoints: Checkpoints) -> None:
    """Third analysis of #4457, point 3 (MEDIUM, availability): `heads.published` put the base of every task's push into
    the queue, also of members who are no merge owners, and never-asked rows went first. Now a push names a base only
    when its task is a merge owner's, by the same check as the walk. Red on 8952407e: the member's base was queued."""
    hub = scene(checkpoints)
    assert hub.wanted_now("d4" * 20, task=str(uuid7())) == 0, "a push of a task no merge owner has named its base"
    assert hub.count() == 0
    assert hub.wanted_now("d4" * 20) == 1
    assert "d4" * 20 in hub.wanted().bases


def test_point_3_a_base_github_cannot_answer_is_asked_ever_more_rarely(checkpoints: Checkpoints) -> None:
    """Third analysis of #4457, point 3: a base GitHub does not know (no answer) waits twice as long after each answer
    of none, up to `heads.BACKOFF_MAX_S`, so it never holds the others: every other base is asked beside it. Red on
    8952407e: it was asked at every read."""
    hub = scene(checkpoints)
    unknown = "d4" * 20
    hub.wanted_now(unknown)
    asked_at: list[float] = []
    for second in range(0, 4000, 30):
        hub.at(second)
        ask = hub.wanted()
        if unknown in ask.bases:
            asked_at.append(second)
        hub.read(hub.now(), state(A), known=frozenset({A}), ask=ask)
    waits = [later - earlier for earlier, later in itertools.pairwise(asked_at)]
    assert len(asked_at) < 12, f"the unanswerable base was asked {len(asked_at)} times: {asked_at}"
    assert all(later >= earlier for earlier, later in itertools.pairwise(waits)), waits
    assert max(waits) <= heads.BACKOFF_MAX_S + 30


def test_point_6_the_kept_answers_are_bounded_also_by_pushes_without_reads(
    checkpoints: Checkpoints, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Third analysis of #4457, point 6 (MEDIUM): the trim removed at most 1005 rows per read, so pushes published
    without reads grew the table beyond `heads.ANSWERS_MAX`. Now every read and every push that names a base removes all
    rows beyond it. Red on 8952407e: 20 rows stayed after the pushes."""
    monkeypatch.setattr(heads, "ANSWERS_MAX", 5)
    hub = scene(checkpoints)
    hub.read(hub.now(), state(A))
    for number in range(20):
        hub.at(number + 1)
        assert hub.wanted_now(f"{number:040x}") == 1
        assert hub.count() <= heads.ANSWERS_MAX, f"{hub.count()} rows after {number + 1} pushes"


def test_point_4_open_pull_requests_are_completed_one_after_the_other(checkpoints: Checkpoints) -> None:
    """Third analysis of #4457, point 4 (HIGH, liveness): 25 open pull requests with ways back of 200 heads on 200
    distinct bases each need 5,000 answers, more than `heads.ANSWERS_MAX`; the trim by age evicted answers before any
    proof was complete, for ever. Now the answers rank by the walk's round and the lowest pull request: over committed
    reads (each in its own transaction) the pull requests are proven one after the other, the lowest first, each within
    ceil(200 x its rank / 14) + 1 reads, the hub never keeps more than `heads.ANSWERS_MAX` answers, the five beyond the
    limit wait, and once the lower ones are closed the next ones are proven. Red on 8952407e: no proof after 300
    reads."""
    hub, world = scene(checkpoints), World()
    world.tip = world.commit(None)
    hub.desk.execute(
        "INSERT INTO hub.core_pull (id, org_id, repo_id, number, title, author, draft, labels, state, base, head,"
        " head_sha, created_at, updated_at, mergeable, mergeable_head_sha, ci, class, counted, merge_ready, release,"
        " read_at, written_by)"
        " SELECT gen_random_uuid(), p.org_id, p.repo_id, p.number + n, p.title, p.author, false, p.labels, 'open',"
        " p.base, p.head || '-' || n, p.head_sha, p.created_at, p.updated_at, p.mergeable, p.mergeable_head_sha, p.ci,"
        " p.class, p.counted, p.merge_ready, p.release, p.read_at, p.written_by"
        " FROM hub.core_pull p CROSS JOIN generate_series(1, 24) n WHERE p.number = %s",
        NUMBER,
    )
    numbers = [NUMBER + n for n in range(25)]
    tops: dict[int, str] = {}
    for number in numbers:
        chain(hub, heads.DEPTH, world, number=number)
        [(top,)] = hub.desk.rows("SELECT head_sha FROM hub.core_pull WHERE number = %s", number)
        tops[number] = str(top)
    done: dict[int, int] = {}
    reads = 0

    def read() -> None:
        nonlocal reads
        reads += 1
        hub.at(10_000 + reads)
        hub.expire()
        assert not hub.read(hub.now(), world.state())
        assert hub.count() <= heads.ANSWERS_MAX

    turns = heads.BASES_PER_READ - 2  # the first two turns of a read may go to bases that waited longest (`LANES`)
    while len(done) < 20:
        assert reads <= -(-20 * heads.DEPTH // turns) + 1, f"after {reads} reads only {sorted(done)}"
        read()
        rank = len(done) + 1
        first, after = numbers[rank - 1], numbers[rank]
        if hub.proves(tops[first]):
            done[first] = reads
            assert reads <= -(-rank * heads.DEPTH // turns) + 1, (first, reads)
        else:  # the next pull request is never proven before the one below it: one after the other
            assert not hub.proves(tops[after]), f"pull request {after} was proven before {first}"
    for _ in range(10):
        read()
    assert not any(hub.proves(tops[number]) for number in numbers[20:]), "a proof beyond the limit came"
    assert all(hub.proves(tops[number]) for number in numbers[:20]), "a finished proof was evicted"
    hub.desk.execute("UPDATE hub.core_pull SET state = 'closed' WHERE number < %s", numbers[20])
    first = reads
    while not hub.proves(tops[numbers[20]]):
        # the rows of the closed ones rank first until two rounds of the walk passed them by (`cycle`)
        assert reads - first <= 4 + -(-heads.DEPTH // turns), "the next pull request waited"
        read()
    print("reads to the first proof", done[numbers[0]], "to twenty", max(done.values()), "the next", reads - first)


# ------------------------------------------------------------------ Review 2 of #4457


@pytest.mark.parametrize("reason", sorted(GAP_REASONS))
def test_review_2_point_2_a_gap_of_the_repository_suspends_whatever_its_reason(
    checkpoints: Checkpoints, reason: str
) -> None:
    """Review 2 of #4457, point 2 (HIGH): `hub.core_default_since` left out a gap with the reason `owner` (403), which
    never shows whose delivery it was, so a lost forced push the ledger listed so kept the proof. Now a gap of the
    repository's GitHub ID suspends the answers whatever its reason, until a read that began a minute later. Red on
    develop for `owner`."""
    hub = scene(checkpoints)
    hub.pushed("e5" * 20, A)
    hub.read(hub.now(), state(A))
    assert hub.proves()
    hub.at(60)
    hub.gap(GITHUB_ID, skew=0, reason=reason)
    assert not hub.proves(), f"a lost push of the repository listed with the reason {reason} kept the proof"
    hub.at(60 + heads.WINDOW_S + 1)
    hub.read(hub.now(), state(A))
    assert hub.proves(), "one read did not give the proof back"


def test_review_2_point_3_a_tag_push_compares_the_github_id(checkpoints: Checkpoints) -> None:
    """Review 2 of #4457, point 3 (HIGH): the hand-off of a push returned for a ref that is no branch before it compared
    the GitHub ID, so a tag push of the repository created again under its name was no sign. Now every delivery that
    names the repository compares the ID first (`handoff.signs`): a tag push of the repository itself is no sign, one
    of another ID is. Red on develop."""
    hub = scene(checkpoints)
    hub.pushed("e5" * 20, A)
    hub.read(hub.now(), state(A))
    assert hub.proves()
    hub.at(10)
    hub.doubted("main", None, B, False, GITHUB_ID, tag=True)
    assert hub.proves(), "a tag push of the repository itself suspended the answer"
    hub.doubted("main", None, C, False, GITHUB_ID + 1, tag=True)
    assert not hub.proves(), "a tag push of another GitHub ID did not suspend the answer"


def test_review_2_point_4_bases_of_pushes_alone_never_come_before_an_open_pull_requests(
    checkpoints: Checkpoints,
) -> None:
    """Review 2 of #4457, point 4 (HIGH, liveness): 208 bases only pushes named, each asked once without an answer and
    due again, ranked before the base an open pull request's proof needs, so a read asked 16 of them and never that one.
    Now the bases an open pull request needs come first. Red on develop: the base of the present head was not asked."""
    hub = scene(checkpoints)
    for number in range(1, 209):
        assert hub.wanted_now(f"{number:040x}") == 1
    hub.desk.execute(  # each asked once without an answer, due again now
        "UPDATE hub.core_default_answer SET asked_at = %s, due_at = %s WHERE repo_id = %s",
        hub.now(),
        hub.now(),
        hub.repo,
    )
    hub.at(1)
    hub.pushed("e5" * 20, A)  # the present head of the open pull request, measured against A
    ask = hub.wanted()
    assert A in ask.bases, f"the base of the open pull request was not asked: {ask.bases}"
    assert not hub.read(hub.now(), state(C, A), ask=ask)
    assert hub.proves()


def test_review_2_point_5_a_reader_that_stands_still_holds_the_proof(checkpoints: Checkpoints) -> None:
    """Review 2 of #4457, point 5 (MEDIUM): only the reader's pass set the sign of an old read, so a reader that stood
    still kept the proof valid without end. Now the executor's question right before it writes sees the age itself
    (`owners.holds`, at the hub's clock): once the newest kept read began more than `heads.MAX_AGE_S` seconds ago, with
    no read and no pass of the reader since, the proof holds no more; a read that began after that gives it back. Red
    on develop: the proof held after the greatest age."""
    hub = scene(checkpoints)
    hub.pushed("e5" * 20, A)
    hub.read(hub.now(), state(A))
    assert hub.proves()
    hub.at(heads.MAX_AGE_S - 1)
    hub.decides()
    assert hub.proves(), "the executor held the proof before the greatest age"
    hub.at(heads.MAX_AGE_S + 1)  # neither a read nor a pass of the reader since
    assert not hub.decides(), "the executor held the exemption on a read older than the greatest age"
    assert not hub.proves(), "a reader that stands still kept the proof past the greatest age"
    hub.at(heads.MAX_AGE_S + 2)
    assert not hub.read(hub.now(), state(A))
    assert hub.proves(), "the read after it did not give the proof back"


# ------------------------------------------------------------------ the follow-up of #4526


def test_s1_a_gap_closed_as_stored_suspends_until_a_read_after_its_closing(checkpoints: Checkpoints) -> None:
    """Follow-up of #4526, point S1 (HIGH): the ledger closes a lost forced push's gap as `stored` once the redelivery
    is stored, before the relay hands it on; `hub.core_default_since` left such a gap out, so between the two neither
    the gap nor a sign counted and the old proof held again. Now the closing counts as a sign by its `closed_at`, until
    a read that began `heads.WINDOW_S` seconds after it confirms the chain. Red on develop: the proof held after the
    closing."""
    hub = scene(checkpoints)
    hub.pushed("e5" * 20, A)
    hub.read(hub.now(), state(A))
    assert hub.proves()
    hub.at(60)
    delivery = hub.gap(GITHUB_ID, skew=0)
    assert not hub.proves()
    hub.at(100)
    hub.stored(delivery)  # GitHub delivered it again; the relay has not handed it on yet
    assert not hub.proves(), "the gap closed as stored, before the relay handed the delivery on, lifted the sign"
    hub.at(60 + heads.WINDOW_S + 5)  # after the gap's listing, within the two minutes after its closing
    hub.read(hub.now(), state(A))
    assert not hub.proves(), "a read that began within the two minutes after the closing counted"
    hub.at(100 + heads.WINDOW_S + 1)
    hub.read(hub.now(), state(A))
    assert hub.proves(), "one read after the closing did not give the proof back"


def test_s2_a_reader_whose_clock_is_ahead_lifts_no_sign_within_the_stale_minute(checkpoints: Checkpoints) -> None:
    """Follow-up of #4526, point S2 (HIGH): a sign is kept at the clock of the process that sees it, a read's start at
    the reader's, and `hub.core_default_since` compared them with one minute, though the clocks may go apart by
    `heads.SKEW_S`. A reader 45 seconds ahead lifted a forced push's sign, and a live gap's, with a read that began 15
    real seconds after it, inside GitHub's stale minute. Now the two clocks' difference is added (`heads.WINDOW_S`).
    Red on develop: the stale reads gave the proof back."""
    hub = scene(checkpoints)
    hub.pushed("e5" * 20, A)
    hub.read(hub.now(), state(A))
    assert hub.proves()
    ahead = timedelta(seconds=45)
    hub.at(100)
    hub.doubted("main", A, B, True, GITHUB_ID)  # a forced push, seen by the hand-off at its clock
    hub.at(115)
    hub.read(hub.now() + ahead, state(A))  # began 15 real seconds later by the reader's clock 45 seconds ahead: stale
    assert not hub.proves(), "a stale read of a reader whose clock is ahead lifted the sign"
    hub.at(100 + heads.WINDOW_S - 45 + 1)
    hub.read(hub.now() + ahead, state(A))  # two minutes after the sign by the reader's clock
    assert hub.proves()
    hub.at(400)
    hub.gap(GITHUB_ID, skew=0)
    hub.at(415)
    hub.read(hub.now() + ahead, state(A))
    assert not hub.proves(), "a stale read of a reader whose clock is ahead lifted a live gap"


def test_s3_a_repository_delivery_of_another_github_id_is_a_sign(checkpoints: Checkpoints) -> None:
    """Follow-up of #4526, point S3 (HIGH): the relay returned for a delivery outside `deliveries.EVENTS` (such as
    `repository`, which GitHub sends when a repository is created again under its name) before the delivery's signs.
    Now such a delivery keeps its signs (`relay._signs`): one of another GitHub ID suspends the answers, one of the
    repository itself nothing; a delivery of an `app` hook keeps none while the relay hands those to no reader (the
    trust boundary of `relay.APP_HOOK_HANDOFF`). Red on develop: the `repository` delivery of another ID was no sign."""
    hub = scene(checkpoints)
    hub.pushed("e5" * 20, A)
    hub.read(hub.now(), state(A))
    assert hub.proves()
    hub.at(10)
    hub.relayed("repository", GITHUB_ID, webhook_store.OWNER)
    assert hub.proves(), "a repository delivery of the repository itself was a sign"
    assert relay.APP_HOOK_HANDOFF is False
    hub.relayed("repository", GITHUB_ID + 1, webhook_store.APP)
    assert hub.proves(), "a delivery of an app hook, handed to no reader, set a sign"
    hub.relayed("repository", GITHUB_ID + 1, webhook_store.OWNER)
    assert not hub.proves(), "a repository delivery of another GitHub ID did not suspend the answers"


def lower_rows(hub: Hub, count: int) -> None:
    """`count` bases of a lower pull request that GitHub never answers, due again at every read (as more of them wait
    than a read asks before each is due again) and named in the current round."""
    hub.desk.execute(  # without `named_at`, so the rows are the same on develop: each was asked before
        "INSERT INTO hub.core_default_answer (org_id, repo_id, base, wanted_at, number, cycle, asked_at, due_at)"
        " SELECT r.org_id, r.id, 'dd' || lpad(to_hex(n), 38, '0'), %s, %s, COALESCE(r.ancestry_cycle, 0), %s, %s"
        " FROM hub.core_repo r CROSS JOIN generate_series(1, %s) n WHERE r.id = %s",
        hub.now(),
        NUMBER - 1,
        hub.now() - timedelta(seconds=7200),
        hub.now() - timedelta(seconds=1),
        count,
        hub.repo,
    )


def due_again(hub: Hub) -> None:
    """The lower bases are due again now, in the current round of the walk."""
    hub.desk.execute(
        "UPDATE hub.core_default_answer a SET due_at = %s, cycle = COALESCE(r.ancestry_cycle, 0) FROM hub.core_repo r"
        " WHERE a.repo_id = r.id AND r.id = %s AND a.base LIKE 'dd%%'",
        hub.now() - timedelta(seconds=1),
        hub.repo,
    )


def test_r1_every_open_pull_request_gets_its_turn_behind_unanswered_lower_bases(checkpoints: Checkpoints) -> None:
    """Follow-up of #4526, point R1 (liveness): the rank asked the bases of the lowest pull request first, so 48 bases
    of a lower (or closed) pull request that GitHub never answers, due again at every read, held the base of a higher
    pull request without end, and a base only a push named came last. Now each read gives its first turn to the base a
    push named that waited longest and its second to the base that waited longest of all, each within the first
    `heads.REST_MAX` - 1 compares after the kept tip, so it is answered also where only GitHub's REST compare answers.
    Red on develop: neither base was asked in ten reads."""
    hub = scene(checkpoints)
    hub.pushed("e5" * 20, A)  # the open pull request's present head, measured against A: the walk names A
    lower_rows(hub, 48)
    asked: list[int] = []
    for number in range(10):
        hub.at(100 + 60 * number)
        due_again(hub)
        ask = hub.wanted()
        if A in ask.bases[: heads.REST_MAX - 1]:
            asked.append(number)
        hub.read(hub.now(), state(C, A), known=frozenset({C, A}), ask=ask)
    assert asked, "the base of the higher pull request was never asked behind the unanswered lower bases"
    assert asked[0] <= 1, f"the base of the higher pull request waited {asked[0]} reads"
    pushed = "e9" * 20
    assert hub.wanted_now(pushed) == 1
    hub.at(800)
    due_again(hub)
    assert hub.wanted().bases[0] == pushed, "the base a push named was not asked first"


def test_r2_the_hubs_ready_sees_the_age_of_the_newest_kept_read(checkpoints: Checkpoints) -> None:
    """Follow-up of #4526, point R2 (MEDIUM): the hub's Ready of a merge owner's pull request (`prflow.ready._by_admin`)
    asked the head proof without `heads.expire`, so a reader that stood still kept it deciding Ready on a read older
    than `heads.MAX_AGE_S`. Now it sets the sign of an old read first, at the hub's time it is given, as the executor
    does. Red on develop: it took no time and set no sign."""
    hub = scene(checkpoints)
    hub.pushed("e5" * 20, A)
    hub.read(hub.now(), state(A))
    assert hub.proves()
    hub.at(heads.MAX_AGE_S + 1)
    with storing(hub.desk.hub.pool) as connection:
        prflow_ready._by_admin(connection, (None, hub.repo, NUMBER), hub.now(), [])
    assert hub.doubt() is not None, "the hub's Ready set no sign on a read older than the greatest age"
    assert not hub.proves(), "the hub's Ready decided on a read older than the greatest age"


def test_r4_the_hubs_decision_pass_sets_the_sign_of_an_old_read(
    checkpoints: Checkpoints, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Follow-up of #4526, point R4: the expiry of every pass of the hub's decision (`hubdecide.decide_finished`, which
    #4526 added) was tested through the executor's helper only. Here the real pass runs at the hub's clock: before the
    greatest age it leaves the proof, after it the proof is held. Green on develop too: a test of code #4526 added."""
    monkeypatch.setattr(merging_policy, "hands_over", lambda: True)
    hub = scene(checkpoints)
    hub.pushed("e5" * 20, A)
    hub.read(hub.now(), state(A))
    hub.at(heads.MAX_AGE_S - 1)
    hubdecide.decide_finished(hub.desk.hub.pool, hub.desk.hub.clock)
    assert hub.proves(), "the decision pass held the proof before the greatest age"
    hub.at(heads.MAX_AGE_S + 1)
    hubdecide.decide_finished(hub.desk.hub.pool, hub.desk.hub.clock)
    assert not hub.proves(), "the decision pass kept the proof past the greatest age"


def test_r5_the_walk_behind_wanted_is_never_compiled(checkpoints: Checkpoints, monkeypatch: pytest.MonkeyPatch) -> None:
    """Follow-up of #4526, point R5: the recursive walk behind `heads.wanted` ran with PostgreSQL's JIT on wherever the
    server turns it on. Its measured estimate stays below the default `jit_above_cost` (`heads.NO_JIT`), so JIT is not
    the cause of the one slow run of 124.8 ms, whose cause no measurement shows; `wanted` runs in a transaction whose
    plans are never compiled all the same, a guard only. Red on develop: `jit` was on inside the walk."""
    hub = scene(checkpoints)
    hub.pushed("e5" * 20, A, ["e6" * 20])
    seen: list[Any] = []

    with storing(hub.desk.hub.pool) as connection:
        connection.execute("SELECT pg_catalog.set_config('jit', 'on', true)")
        real = type(connection).execute

        def probed(self: Any, query: Any, *args: Any, **kwargs: Any) -> Any:
            if isinstance(query, str) and "WITH RECURSIVE" in query:
                seen.append(real(self, "SELECT current_setting('jit')").fetchone())
            return real(self, query, *args, **kwargs)

        monkeypatch.setattr(type(connection), "execute", probed)
        assert A in heads.wanted(connection, hub.repo, now=hub.now()).bases
        monkeypatch.undo()
    assert seen == [("off",)], f"the walk ran with jit {seen}"
