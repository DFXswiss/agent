"""`agent_runner.contexts.store.pull_of_branch` against simulated worlds (Review 2 of #4454, Review 1 of #4461): the
answer is judged by what is true in the world, never by a restated table of the rule.

Each of `WORLDS` seeds makes one world of repositories and pull requests of one branch name:

- the repository itself (`REPO`, GitHub's ID 1001), sometimes deleted and made anew under its name (ID 1002) - the pull
  requests into the deleted one close with it, and the new one numbers its pull requests from 1 again;
- a member's fork (`FORK`, ID 3001), sometimes renamed (`RENAMED`) and sometimes deleted - its open pull requests close
  with it -, and sometimes a new fork (ID 3002) made under the old name once that is free;
- one to four pull requests, each with its head in one of them, most of the branch, some of another branch of the same
  head; opened, closed, reopened, merged (never opened again), the branch used again after one was closed - at most one
  open per head and branch, as GitHub keeps it; the same commits are in every repository, so no commit tells them apart
  (none is stored);
- three writes (a push) into a repository that exists at the time, each with the ID GitHub gave now (`fresh`), the one
  the response cache kept for the name some minutes before (`kept`: a repository that bore the name then, which may be
  another one) or none.

Two kinds of worlds are drawn on purpose besides (`_reopened_world`, `_adoption_world`): two pull requests of one head
and branch, closed and opened again around the write (the one closed before the write and opened again after the other
was opened and closed, or both closed before it and opened again after it, in either order); and a repository made
anew whose new #1 the device read before it adopted it (a creation that found it open), while the old #1 is known
from its creation; in half of these the new #1 is closed (when of the branch) and #2 of the branch is opened after the
writes (`Tally.reached`: a closing after an adoption, a creation under a number used again, a second pull request of
the branch).

What the device got to know of a world is drawn anew for each write: its creations of the pull requests (with and
without the head's ID and the pull request's own ID, also one that found the pull request open already) and their
outcome `merged` or `closed` (`runner.pr_outcome`), reads (with and without the head's ID and the state, some answered
from the cache with the state of minutes before), merge preparations (which prove it open), the closings and reopenings
it made itself (in the shapes of Review 2 of #4461 always the closing, and the reopening where the new #1 was opened
again, Review 1 of #4532), each by the task that works the pull request or another one - and of all that only what it
stored before the write was registered (at once, after seconds, minutes or long after). Each write gets a task, a
branch and pull request numbers of its own in one store.

True for a write (`truth`): the pull request of the branch whose head is the written repository and which was open at
the write, else the first one of that head opened (or reopened) after it, else none. The rule's answer is the pull
request whose rows it judged (`store.proof_of_branch`): right only where every one of those rows is of the truth; rows
of two pull requests are a wrong answer, named `number_reused` only where two histories fit the device's rows.
Judged (`excuses`): the answer is the truth or no pull request; a wrong one only where the device cannot tell it from
its knowledge, each such case named, and never one the device knows over at the write (`_over`: a newer pull request
of its number proven by then):

- `head_unknown`: nothing the device knows names the wrong pull request's head repository - no name of it, and no ID
  of it where the write names one - the write went to the repository itself, and no candidate of the device fits by an
  ID or a name (or the right one is known as little, for a write to a fork);
- `same_name_other_repository`: the wrong pull request's head bore the written repository's name (a repository made
  anew under its name, a fork renamed and its name taken again), and no fresh ID on both sides tells them apart;
- `stale_cached_id`: the write's kept ID is that of another repository that bore the name when it was cached, and
  names the wrong pull request (or excludes the right one, known by its ID alone);
- `renamed_unseen`: the right pull request is known only by an older name of its repository, and no ID ties it to the
  written one;
- `closed_unseen`: the wrong pull request was closed at the write, and the device knows no closing, merge or outcome
  of it by then;
- `cached_state`: as `closed_unseen`, but a read answered from the cache said it was open;
- `opened_unseen`: the wrong pull request was opened only after the write, and the device knows no creation of it; or
  the right one was, and the device knows no creation of it, so a later one it opened itself comes first;
- `truth_unknown`: the device stored no row that names the right pull request with the branch (a creation, read or
  merge preparation) before the registration - a closing or reopening alone names no branch;
- `reopened_unseen`: the right pull request was reopened - before the write, unseen, or only after it -, the device
  knows it closed at the write, and stored no reopening of its own after it;
- `number_reused`: the pull request's number belongs to another one the device knows as well (a repository made anew),
  the two follow each other, and two histories fit every row the device stored of them and give different answers:
  no stored opening tells when the newer one began, and between the older one's last row that contradicts the newer
  one and the newer one's first row that contradicts the older one (`_conflict`) lies the write, or a row that states
  a state at or before the write, or the device's own opening again after it (`_undecided`); or the answer's rows
  hold the right one and rows of the other one that lie between these two rows, which the device cannot place
  (`_unplaced`).

A wrong answer the device knows merged or closed at the write (`_shut_known`) is excused by `number_reused` alone,
never by what the device did not see of the right one (Review 2 of #4461).

Liveness: a write whose truth the device created with the head's ID, to a world of that pull request alone, with the
write's fresh ID, gets it; and most writes whose truth a row of the device names with the branch get it (`FLOOR`).
Reach: the drawn worlds hold writes of both kinds above (`Tally.reached`).

Develop's rule (`_develop`, the statement of 042cda88 with `open_only`, `timed` as outside the core repositories while
the hub keeps them and without it as for a core repository) answers the same writes, its number read as the truth
wherever the truth bears it: every write it links rightly and the rule does not fails the test unless a named case
holds for that write; each such write is printed with its world and the device's rows."""

from __future__ import annotations

import asyncio
import math
import random
import uuid
from collections import Counter
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from itertools import permutations
from typing import Any, cast

import pytest
from psycopg import AsyncConnection
from psycopg.types.json import Jsonb

from agent_runner.contexts import store

from ..prompts.kit import run
from ..reconcile.rig import Rig
from ..sessions.kit import ORG, TASK, WG, session_id
from .develop_pull import develop_proof
from .kit import ckit

REPO = "Owner/Repo"
FORK = "member/fork"
RENAMED = "member/renamed"
WORLDS = 500
"""The seeds of one run, each one world with `WRITES` writes."""
PURPOSED = 200
"""The seeds after `WORLDS`, each a world drawn on purpose (module docstring), half of each kind."""
WRITES = 3
END = 1000.0
"""The seconds of a world."""
FLOOR = 0.8
"""The share of the writes whose truth a row of the device names with the branch at the registration that must get
it."""
INSERT = (
    "INSERT INTO runner.operation (id, session_id, task_id, wg_id, org_id, type, state, params, result, created_at)"
    " VALUES (%s, %s, %s, %s, %s, %s, 'succeeded', %s, %s, %s)"
)
OUTCOME = "INSERT INTO runner.pr_outcome (operation_id, outcome, outcome_at, checked_at) VALUES (%s, %s, %s, %s)"
CATEGORIES = (
    "head_unknown",
    "same_name_other_repository",
    "stale_cached_id",
    "renamed_unseen",
    "closed_unseen",
    "cached_state",
    "opened_unseen",
    "truth_unknown",
    "reopened_unseen",
    "number_reused",
)
"""The cases the device cannot tell apart from its knowledge (module docstring)."""
NAMING = frozenset({"github.create_pull_request", "github.get_pull_request", "github.merge_base"})
"""The rows that name a pull request with its branch; a closing or reopening (`github.update_issue`) names none."""


@dataclass
class Repository:
    id: int
    born: float
    died: float = math.inf
    names: list[tuple[float, str]] = field(default_factory=list)
    upstream: bool = False

    def alive(self, at: float) -> bool:
        return self.born <= at < self.died

    def name_at(self, at: float) -> str | None:
        if not self.alive(at):
            return None
        return [name for since, name in self.names if since <= at][-1]


@dataclass
class Pull:
    number: int
    head: Repository
    base: Repository
    spans: list[tuple[float, float]]
    """The times it was open, `[start, end)`; an end of `math.inf` is open at the end of the world."""
    shut_by_hand: list[float] = field(default_factory=list)
    """The closings a person made (the others came with a deleted repository)."""
    merged: bool = False
    """Its last closing was a merge: never opened again."""
    other_branch: bool = False
    """Its head is another branch of the same repository."""
    uid: int = 0
    """GitHub's immutable ID of the pull request."""

    @property
    def opened(self) -> float:
        return self.spans[0][0]

    @property
    def ended(self) -> float:
        return self.spans[-1][1]

    def open_at(self, at: float) -> bool:
        return any(start <= at < end for start, end in self.spans)


@dataclass
class World:
    repositories: list[Repository]
    pulls: list[Pull]
    focus: tuple[float, float] | None = None
    """Where most writes of a world drawn on purpose fall."""
    adopted: bool = False
    """The device mostly adopts the new repository's pull request (`_adoption_world`)."""
    shape: str = ""
    """Review 2 of #4461 (`_adoption_world`, `_shaped`): `stale`, a read of the old #1 from the cache between two reads
    of the new one; `split`, the adoption of the new #1 stored without an ID of its head's repository between two reads
    that name one; either followed by the device's closing of the new #1 and, in half of them, by its reopening
    (Review 1 of #4532)."""


def _upstream_at(world: World, at: float) -> Repository | None:
    return next((r for r in world.repositories if r.upstream and r.alive(at)), None)


def _place(rng: random.Random, world: World, number: int) -> Pull | None:
    """A pull request with its head in a repository of the world, or None where the draw fits none."""
    head = rng.choice(world.repositories)
    last = min(head.died, END) - 2
    if last <= head.born:
        return None
    opened = rng.uniform(head.born, last)
    base = _upstream_at(world, opened)
    if base is None or (head.upstream and head is not base) or (not head.upstream and head.born < base.born):
        return None  # a fork opens pull requests only into the repository it was forked from
    ends = min(head.died, base.died)
    spans, shut = [], []
    start, merged = opened, False
    while True:
        end = rng.uniform(start + 1, END) if rng.random() < 0.6 else math.inf
        if end < ends:
            shut.append(end)
            merged = rng.random() < 0.3
        end = min(end, ends)
        spans.append((start, end))
        if merged or end >= ends or end >= END - 3 or rng.random() >= 0.3:
            break
        start = rng.uniform(end + 1, END - 1)  # reopened
    pull = Pull(number, head, base, spans, shut, merged, rng.random() < 0.2)
    for other in world.pulls:
        if (
            other.head is head
            and other.other_branch == pull.other_branch
            and any(a < d and c < b for a, b in pull.spans for c, d in other.spans)
        ):  # one open pull request per head and branch
            return None
    return pull


def _numbered(pulls: list[Pull], base: Repository) -> None:
    for index, pull in enumerate(sorted(pulls, key=lambda pull: pull.opened), start=1):
        pull.number, pull.uid = index, base.id * 100 + index


def _reopened_world(rng: random.Random) -> World:
    """Two pull requests of the repository's own head and one branch, closed and opened again around the write (module
    docstring), never open at the same time."""
    up = Repository(1001, 0.0, names=[(0.0, REPO)], upstream=True)
    times = sorted(rng.uniform(5, END - 5) for _ in range(8))
    if rng.random() < 0.5:  # A closed, the write, B opened and closed, A opened again
        spans = [[(times[0], times[1]), (times[4], math.inf)], [(times[2], times[3])]]
        focus = (times[1], times[2])
    else:  # both closed before the write and opened again after it, in either order
        again = [[(times[4], times[5])], [(times[6], math.inf)]]
        rng.shuffle(again)
        spans = [[(times[0], times[1]), *again[0]], [(times[2], times[3]), *again[1]]]
        focus = (times[3], times[4])
    pulls = [Pull(0, up, up, span, [end for _, end in span if end < math.inf]) for span in spans]
    _numbered(pulls, up)
    return World([up], pulls, focus)


def _adoption_world(rng: random.Random) -> World:
    """The repository made anew; its new #1, mostly of another branch, which the device mostly adopts (module
    docstring), and the old #1, closed by hand or with the old repository. In half of them the new #1 is closed (when
    of the branch) and the new #2 of the branch is opened after the writes: a closing after an adoption, a second pull
    request of the branch, a creation under a number used again."""
    gone = rng.uniform(200, 500)
    old = Repository(1001, 0.0, gone, names=[(0.0, REPO)], upstream=True)
    new = Repository(1002, gone + 1, names=[(gone + 1, REPO)], upstream=True)
    opened_old = rng.uniform(5, gone - 50)
    shut_old = rng.uniform(opened_old + 1, gone) if rng.random() < 0.4 else gone
    first = Pull(1, old, old, [(opened_old, shut_old)], [shut_old] if shut_old < gone else [], uid=100101)
    opened = rng.uniform(gone + 2, gone + 200)
    other = rng.random() < 0.7
    if rng.random() < 0.3:  # the shapes of Review 2 of #4461: the new #1 of the branch, closed, then #2
        first.other_branch = True
        shut = rng.uniform(opened + 30, opened + 150)
        spans, shut_by_hand = [(opened, shut)], [shut]
        if shut < END - 300 and rng.random() < 0.5:  # Review 1 of #4532: opened again by the device, closed before #2
            again = rng.uniform(shut + 5, shut + 60)
            over = rng.uniform(again + 10, again + 150)
            spans.append((again, over))
            shut_by_hand.append(over)
        later = rng.uniform(spans[-1][1] + 20, END - 20)
        second = Pull(1, new, new, spans, shut_by_hand, uid=100201)
        third = Pull(2, new, new, [(later, math.inf)], uid=100202)
        shape = rng.choice(("stale", "split"))
        return World([old, new], [first, second, third], (shut + 1, later - 1), adopted=True, shape=shape)
    if rng.random() < 0.5:
        second = Pull(1, new, new, [(opened, math.inf)], other_branch=other, uid=100201)
        return World([old, new], [first, second], (opened + 1, END - 5), adopted=True)
    shut = rng.uniform(opened + 1, opened + 150)
    later = rng.uniform(shut + 20, END - 20)
    spans = [(opened, math.inf if other and rng.random() < 0.5 else shut)]
    second = Pull(1, new, new, spans, [shut] if spans[0][1] == shut else [], other_branch=other, uid=100201)
    third = Pull(2, new, new, [(later, math.inf)], uid=100202)
    return World([old, new], [first, second, third], (shut + 1, later - 1), adopted=True)


def make_world(rng: random.Random) -> World:
    first = Repository(1001, 0.0, names=[(0.0, REPO)], upstream=True)
    world = World([first], [])
    if rng.random() < 0.25:
        anew = rng.uniform(200, 700)
        first.died = anew
        world.repositories.append(Repository(1002, anew + 1, names=[(anew + 1, REPO)], upstream=True))
    if rng.random() < 0.75:
        born = rng.uniform(0, 300)
        fork = Repository(3001, born, names=[(born, FORK)])
        world.repositories.append(fork)
        free = None
        if rng.random() < 0.35:
            free = rng.uniform(born + 1, 800)
            fork.names.append((free, RENAMED))
        if rng.random() < 0.35:
            fork.died = rng.uniform((free or born) + 1, 900)
            free = fork.died if free is None else free
        if free is not None and rng.random() < 0.8:
            again = rng.uniform(free + 1, 950)
            world.repositories.append(Repository(3002, again, names=[(again, FORK)]))
    wanted = rng.randint(1, 4)
    for _try in range(40):
        if len(world.pulls) == wanted:
            break
        pull = _place(rng, world, len(world.pulls) + 1)
        if pull is not None:
            world.pulls.append(pull)
    for base in world.repositories:  # each repository numbers its pull requests from 1, in the order they were opened
        _numbered([pull for pull in world.pulls if pull.base is base], base)
    return world


def truth(world: World, written: Repository, at: float) -> Pull | None:
    """The pull request the write belongs to (module docstring)."""
    mine = [pull for pull in world.pulls if pull.head is written and not pull.other_branch]
    for pull in mine:
        if pull.open_at(at):
            return pull
    later = [(start, pull.uid, pull) for pull in mine for start, _ in pull.spans if start > at]
    return min(later, key=lambda item: (item[0], item[1]))[2] if later else None


@dataclass
class Row:
    kind: str
    pull: Pull
    at: float
    task: str
    params: dict[str, Any]
    result: dict[str, Any]
    state: str | None = None
    """The state it observed: `open`, `closed` or none."""
    cached: bool = False
    head_id: int | None = None
    name: str | None = None
    id: str = field(default_factory=lambda: str(uuid.uuid4()))
    outcome_of: str | None = None
    """For the `outcome` of a creation (`runner.pr_outcome`, no operation): the creation's operation."""


@dataclass
class Write:
    world: World
    written: Repository
    at: float
    moved: str
    write_id: int | None
    kept: bool
    registered: float
    task: str
    other: str
    branch: str
    offset: int
    rows: list[Row]

    def number(self, pull: Pull) -> int:
        return self.offset + pull.number

    def pulls(self, number: int) -> list[Pull]:
        return [pull for pull in self.world.pulls if self.number(pull) == number]

    def pull(self, number: int) -> Pull:
        """The pull request develop's answer names (develop's rule tells no rows): the right one where it bears the
        number, else the one of the repository alive at the write, else the older - so develop is read at its best."""
        found = self.pulls(number)
        right = truth(self.world, self.written, self.at)
        if right is not None and any(pull is right for pull in found):
            return right
        alive = [pull for pull in found if pull.base.alive(self.at)]
        return (alive or sorted(found, key=lambda pull: pull.opened))[0]


def _identified(rng: random.Random, pull: Pull, at: float, chance: float) -> dict[str, Any]:
    return {"head_repo_id": pull.head.id} if pull.head.alive(at) and rng.random() < chance else {}


def knowledge(rng: random.Random, write: Write, workers: dict[int, str]) -> list[Row]:
    """What the device stored of the world's pull requests before the write was registered (module docstring)."""
    rows: list[Row] = []
    for pull in write.world.pulls:
        task = workers[pull.uid]
        number = write.number(pull)
        named = {"repo": REPO, "number": number}
        branch = write.branch + "/other" if pull.other_branch else write.branch

        def creation(
            at: float,
            existing: bool,
            *,
            pull: Pull = pull,
            task: str = task,
            number: int = number,
            branch: str = branch,
        ) -> Row:
            name = pull.head.name_at(at)
            fork = {} if pull.head.upstream or name is None else {"fork": name}
            made = {"number": number, **fork, **_identified(rng, pull, at, 0.7)}
            if rng.random() < 0.8:
                made["id"] = pull.uid
            if existing:
                made["existing"] = True
            params = {"repo": REPO, "head": branch, "base": "develop"}
            row = Row(
                "github.create_pull_request", pull, at, task, params, made, "open", False, made.get("head_repo_id")
            )
            row.name = (name or REPO).lower() if not pull.head.upstream else REPO.lower()
            rows.append(row)
            return row

        if rng.random() < 0.6:
            made = creation(pull.opened + 0.001, False)
            if pull.ended < END and rng.random() < 0.8:
                outcome = "merged" if pull.merged else "closed"
                rows.append(
                    Row("outcome", pull, pull.ended, task, {"outcome": outcome}, {}, "closed", outcome_of=made.id)
                )
        if rng.random() < (0.8 if write.world.adopted and pull.base.id == 1002 else 0.15):
            start, end = rng.choice(pull.spans)
            creation(rng.uniform(start, min(end, END)), True)
        for _read in range(rng.randint(0, 3)):
            at = rng.uniform(pull.opened, min(END, pull.base.died - 0.001))
            cached = rng.random() < 0.15
            seen = max(pull.opened, at - rng.uniform(0, 120)) if cached else at
            state = "open" if pull.open_at(seen) else "closed"
            answer: dict[str, Any] = {"head": {"ref": branch}, **_identified(rng, pull, at, 0.5)}
            stated = rng.random() < 0.75
            if stated:
                answer["state"] = state
            rows.append(
                Row(
                    "github.get_pull_request",
                    pull,
                    at,
                    task,
                    named,
                    answer,
                    state if stated else None,
                    cached,
                    answer.get("head_repo_id"),
                )
            )
        if rng.random() < 0.25:
            start, end = rng.choice(pull.spans)
            at = rng.uniform(start, min(end, END))
            prepared = {"branch": branch, "up_to_date": rng.random() < 0.3, **_identified(rng, pull, at, 0.6)}
            rows.append(
                Row("github.merge_base", pull, at, task, named, prepared, "open", False, prepared.get("head_repo_id"))
            )
        changes = [(end, "closed") for end in pull.shut_by_hand[: len(pull.shut_by_hand) - pull.merged]]
        changes += [(start, "open") for start, _ in pull.spans[1:]]
        for at, state in changes:
            if rng.random() < 0.4:
                rows.append(Row("github.update_issue", pull, at, task, {**named, "state": state}, {}, state))
    if write.world.shape:
        rows += _shaped(rng, write, workers)
    return [row for row in rows if row.at <= write.registered]


def _shaped(rng: random.Random, write: Write, workers: dict[int, str]) -> list[Row]:
    """The rows of a world's shape (`World.shape`) around the new #1 of the branch, before its closing: a read of it
    that names its head's ID, then a read of the old #1 from the cache (`stale`, of the old #1's branch and ID, open) or
    its adoption without an ID of its head's repository (`split`), then a read of it again; then the device closes
    it, and where it was opened again (half of these worlds, Review 1 of #4532) the device reopens it then."""
    old, new = write.world.pulls[0], write.world.pulls[1]
    shut = new.spans[0][1]
    early, middle, late = sorted(rng.uniform(new.opened + 1, shut - 1) for _ in range(3))
    number, task = write.number(new), workers[new.uid]
    named = {"repo": REPO, "number": number}

    def read(at: float, pull: Pull, branch: str, cached: bool) -> Row:
        answer = {"head": {"ref": branch}, "state": "open", "head_repo_id": pull.head.id}
        return Row("github.get_pull_request", pull, at, workers[pull.uid], named, answer, "open", cached, pull.head.id)

    rows = [read(early, new, write.branch, False), read(late, new, write.branch, False)]
    if write.world.shape == "stale":
        rows.append(read(middle, old, write.branch + "/other", True))
    else:
        params = {"repo": REPO, "head": write.branch, "base": "develop"}
        made = {"number": number, "id": new.uid, "existing": True}
        adoption = Row("github.create_pull_request", new, middle, task, params, made, "open", False, None)
        adoption.name = REPO.lower()
        rows.append(adoption)
    rows.append(Row("github.update_issue", new, shut, task, {**named, "state": "closed"}, {}, "closed"))
    if len(new.spans) > 1:  # Review 1 of #4532: the device opens it again after the closing
        rows.append(Row("github.update_issue", new, new.spans[1][0], task, {**named, "state": "open"}, {}, "open"))
    return rows


def draw_write(rng: random.Random, world: World, index: int) -> Write | None:
    at = rng.uniform(*world.focus) if world.focus is not None and rng.random() < 0.8 else rng.uniform(5, END - 5)
    alive = [r for r in world.repositories if r.alive(at)]
    heads = [r for r in alive if any(p.head is r for p in world.pulls)]
    if not alive:
        return None
    written = rng.choice(heads) if heads and rng.random() < 0.85 else rng.choice(alive)
    moved = cast(str, written.name_at(at))
    kind = rng.choices(("none", "fresh", "kept"), (0.3, 0.4, 0.3))[0]
    write_id, kept = (None, False) if kind == "none" else (written.id, False)
    if kind == "kept":
        cached = at - rng.uniform(0, 600)
        holder = next((r for r in world.repositories if (r.name_at(cached) or "").lower() == moved.lower()), None)
        if holder is not None:  # else GitHub was asked: the ID is fresh
            write_id, kept = holder.id, True
    task, other = (str(uuid.uuid5(uuid.UUID(TASK), f"world/{index}/{who}")) for who in ("own", "other"))
    write = Write(
        world,
        written,
        at,
        moved,
        write_id,
        kept,
        at + rng.choice((0.5, 30.0, 300.0, 5000.0)),
        task,
        other,
        f"world/{index}",
        500_000 + 10 * index,
        [],
    )
    right = truth(world, written, at)
    workers = {p.uid: (task if p is right or rng.random() < 0.5 else other) for p in world.pulls}
    write.rows = knowledge(rng, write, workers)
    return write


def _of(write: Write, pull: Pull) -> list[Row]:
    return [row for row in write.rows if row.pull is pull]


def _ids(write: Write, pull: Pull) -> set[int]:
    return {row.head_id for row in _of(write, pull) if row.head_id is not None}


def _names(write: Write, pull: Pull) -> set[str]:
    return {row.name for row in _of(write, pull) if row.name is not None}


def _newest_state(write: Write, pull: Pull) -> Row | None:
    stated = [row for row in _of(write, pull) if row.state is not None and row.at <= write.at]
    return max(stated, key=lambda row: (row.at, row.state == "open")) if stated else None


def _branched(write: Write, pull: Pull) -> bool:
    """Whether a stored row names `pull` with the branch (`NAMING`): only such a row makes it a candidate."""
    return not pull.other_branch and any(row.kind in NAMING for row in _of(write, pull))


def _unknown_head(write: Write, pull: Pull) -> bool:
    return not _names(write, pull) and (write.write_id is None or not _ids(write, pull))


def _positive(write: Write, pull: Pull) -> bool:
    """Whether the device knows `pull`'s head to fit the write by an ID or a name (`store._fits` True)."""
    ids, names, moved = _ids(write, pull), _names(write, pull), write.moved.lower()
    if write.write_id is not None and write.write_id in ids:
        return True
    if write.write_id is not None and ids and not write.kept:
        return False
    return moved in names


def _facts(row: Row) -> tuple[Any, Any, Any]:
    """What a stored row names that never changes for one pull request: GitHub's ID of it (a creation's), its head
    branch and the ID of its head's repository."""
    if row.kind == "github.create_pull_request":
        return row.result.get("id"), row.params.get("head"), row.head_id
    if row.kind == "github.get_pull_request":
        return None, row.result["head"]["ref"], row.head_id
    if row.kind == "github.merge_base":
        return None, row.result.get("branch"), row.head_id
    return None, None, None


def _conflict(row: Row, other: Row) -> bool:
    """Whether two stored rows name two values of one fact (`_facts`): they are never of one pull request."""
    return any(a is not None and b is not None and a != b for a, b in zip(_facts(row), _facts(other), strict=True))


def _number_rows(write: Write, number: int) -> list[Row]:
    """The stored operations of every pull request of `number`."""
    return [row for row in write.rows if row.kind != "outcome" and write.number(row.pull) == number]


def _operations(write: Write, pull: Pull) -> list[Row]:
    """The stored operations of `pull` (an outcome is a part of its creation)."""
    return [row for row in _of(write, pull) if row.kind != "outcome"]


def _split(write: Write, pull: Pull) -> tuple[Pull, float, float] | None:
    """The older of the two pull requests of `pull`'s number (one per repository that bore the name, which follow each
    other in time) and the time `(low, high)` in which the device's rows leave open when the newer one began: after
    every stored row of the older one that contradicts a stored row of the newer one (`_conflict`), before every row of
    the newer one that contradicts the older one; at its opening exactly where the device stored a creation of it that
    did not find it open. None where the device stored rows of one of them only."""
    pulls = sorted((other for other in write.pulls(write.number(pull)) if _operations(write, other)), key=_born)
    if len(pulls) < 2:
        return None
    older, newer = _operations(write, pulls[0]), _operations(write, pulls[1])
    opened = [row.at for row in newer if row.kind == "github.create_pull_request" and "existing" not in row.result]
    if opened:
        return pulls[0], min(opened), min(opened)
    low = max((row.at for row in older if any(_conflict(row, other) for other in newer)), default=-math.inf)
    high = min((row.at for row in newer if any(_conflict(row, other) for other in older)), default=math.inf)
    return pulls[0], low, high


def _born(pull: Pull) -> float:
    return pull.base.born


def _undecided(write: Write, pull: Pull) -> bool:
    """`number_reused` (module docstring): two histories fit every row the device stored of `pull`'s number and give
    different answers - the newer pull request of the number may have begun before or after the write, or before or
    after a stored row that states a state which tells which one was open at the write (`_split`): one at or before the
    write, or the device's own opening again after it (Review 2 of #4461: a row that tells nothing of the write, such
    as a read after it or one that states nothing, leaves the answer as it is)."""
    split = _split(write, pull)
    if split is None or split[1] >= split[2]:
        return False
    _older, low, high = split
    return low < write.at < high or any(
        low < row.at < high
        and row.state is not None
        and (row.at <= write.at or (row.kind == "github.update_issue" and row.state == "open"))
        for row in _number_rows(write, write.number(pull))
    )


def _shut_known(write: Write, pull: Pull) -> bool:
    """Whether the device's own rows of `pull` say it was over at the write (Review 2 of #4461): merged by then (its
    outcome), or its newest state stored by then a closing that came from no cache, and no opening again of the device
    after it."""
    rows = _of(write, pull)
    if any(row.kind == "outcome" and row.params["outcome"] == "merged" and row.at <= write.at for row in rows):
        return True
    newest = _newest_state(write, pull)
    return (
        newest is not None
        and newest.state == "closed"
        and not newest.cached
        and not any(row.kind == "github.update_issue" and row.state == "open" and row.at > write.at for row in rows)
    )


def _over(write: Write, pull: Pull) -> bool:
    """Whether the device knows `pull` over at the write: it is the older of its number, and a row of the newer one
    that contradicts it, or the newer one's opening, came at or before the write (`_split`)."""
    split = _split(write, pull)
    return split is not None and split[0] is pull and split[2] <= write.at


def _right_missed(write: Write, right: Pull) -> set[str]:
    """Why the device may not take the truth `right`."""
    found: set[str] = set()
    newest = _newest_state(write, right)
    right_ids, right_names, moved = _ids(write, right), _names(write, right), write.moved.lower()
    if not _branched(write, right):
        found.add("truth_unknown")
    if newest is not None and newest.state == "closed":
        if right.open_at(write.at):
            found.add("cached_state" if newest.cached else "reopened_unseen")
        else:  # opened again after the write: told only by the device's own reopening at that moment
            again = min(start for start, _ in right.spans if start > write.at)
            if not any(row.kind == "github.update_issue" and row.at == again for row in _of(write, right)):
                found.add("reopened_unseen")
    if write.kept and write.write_id not in right_ids and right_ids and not right_names:
        found.add("stale_cached_id")
    if right_names and moved not in right_names and (write.write_id not in right_ids):
        found.add("renamed_unseen")
    if _unknown_head(write, right) and moved != REPO.lower():
        found.add("head_unknown")
    if right.opened > write.at and not any(
        row.kind == "github.create_pull_request" and "existing" not in row.result for row in _of(write, right)
    ):
        found.add("opened_unseen")
    if _undecided(write, right):
        found.add("number_reused")
    return found


def _other_repository(write: Write, answer: Pull, right: Pull | None) -> set[str]:
    """Why the device may take `answer`, whose head lies in another repository than the written one."""
    found: set[str] = set()
    ids, names, moved = _ids(write, answer), _names(write, answer), write.moved.lower()
    if (
        _unknown_head(write, answer)
        and moved == REPO.lower()
        and (right is None or not _positive(write, right) or _right_missed(write, right))
    ):
        found.add("head_unknown")
    if moved in names and (write.write_id is None or not ids or write.kept):
        found.add("same_name_other_repository")
    if write.kept and write.write_id in ids:
        found.add("stale_cached_id")
    return found


def _meant(proof: list[Row]) -> list[Pull]:
    """The pull requests whose rows the rule judged, each once."""
    pulls: list[Pull] = []
    for row in proof:
        if not any(pull is row.pull for pull in pulls):
            pulls.append(row.pull)
    return pulls


def excuses(write: Write, proof: list[Row], right: Pull | None) -> set[str]:
    """The named cases (module docstring) that explain a wrong answer, judged by the rows `proof`, from the device's
    knowledge: rows of two pull requests only as `number_reused`, and only where two histories fit the device's rows
    (`_undecided`), or where the right one is among them and the device's rows leave open which of the two every other
    row is of (`_unplaced`); none for a pull request the device knows over at the write (`_over`)."""
    meant = _meant(proof)
    if len(meant) > 1:
        return {"number_reused"} if _undecided(write, meant[0]) or _unplaced(write, proof, right) else set()
    return _excused(write, meant[0], right)


def _unplaced(write: Write, proof: list[Row], right: Pull | None) -> bool:
    """Whether the rows `proof` of two pull requests hold the right one, and every row of the other one lies where the
    device's rows leave open which of the two it is of: after the older one's last row that contradicts the newer one,
    before the newer one's first row that contradicts the older one, with no stored opening between (`_split`). The
    answer is the right one; the device cannot tell where these rows belong."""
    split = None if right is None else _split(write, right)
    if split is None or not any(row.pull is right for row in proof):
        return False
    _older, low, high = split
    return all(low < row.at < high for row in proof if row.pull is not right)


def _excused(write: Write, answer: Pull, right: Pull | None) -> set[str]:
    """The named cases of a wrong `answer`. None for one the device knows over at the write (`_over`), and for one it
    knows merged or closed then (`_shut_known`) only `number_reused`: what the device did not see of the right one
    (an unseen opening, Review 2 of #4461) never excuses taking one it knows shut."""
    found: set[str] = set()
    if _over(write, answer):
        return found
    if _undecided(write, answer):
        found.add("number_reused")
    if _shut_known(write, answer):
        return found
    if answer.head is not write.written:
        return found | _other_repository(write, answer, right)
    found |= set() if right is None else _right_missed(write, right)
    if answer.opened <= write.at and not answer.open_at(write.at):
        newest = _newest_state(write, answer)
        if newest is None or newest.state != "closed":
            found.add("cached_state" if newest is not None and newest.cached else "closed_unseen")
    if answer.opened > write.at and not any(
        row.kind == "github.create_pull_request" and "existing" not in row.result for row in _of(write, answer)
    ):
        found.add("opened_unseen")
    return found


def clear(write: Write, right: Pull | None) -> bool:
    """A case the device must get (module docstring, liveness)."""
    return (
        right is not None
        and len(write.world.pulls) == 1
        and right.open_at(write.at)
        and len(right.spans) == 1
        and write.write_id == write.written.id
        and not write.kept
        and any(
            row.kind == "github.create_pull_request" and row.head_id == right.head.id and row.at <= write.at
            for row in write.rows
        )
    )


def described(write: Write, answer: Pull | list[Pull] | None, right: Pull | None) -> str:
    """A wrong answer with its world and the device's knowledge, for the failure message."""

    def pull(item: Pull | list[Pull] | None) -> str:
        if item is None:
            return "none"
        if isinstance(item, list):
            return " and ".join(map(pull, item))
        spans = [(round(start, 1), round(end, 1)) for start, end in item.spans]
        return f"#{item.number} uid {item.uid} head {item.head.id} other {item.other_branch} spans {spans}"

    rows = [
        f"{row.kind.split('.')[-1]} #{row.pull.number}/{row.pull.uid} at {row.at:.1f} state {row.state}"
        f" id {row.head_id} name {row.name} {'own' if row.task == write.task else 'other'}"
        f"{' cached' if row.cached else ''}"
        for row in sorted(write.rows, key=lambda row: row.at)
    ]
    return (
        f"{write.branch}: write to {write.written.id} as {write.moved} at {write.at:.1f} id {write.write_id}"
        f" kept {write.kept}"
        f" registered {write.registered:.1f}; right {pull(right)}; answer {pull(answer)}; rows {rows}"
    )


_DEV_STATED = (
    "(SELECT {shut} AS shut, created_at AS stated_at FROM runner.operation WHERE type = '{type}'"
    " AND state = 'succeeded' AND lower(params->>'repo') = lower(%(repo)s) AND params->>'number' = found.number::text"
    " AND jsonb_typeof(params->'number') = 'number' AND {seen} AND created_at <= %(at)s"
    " ORDER BY created_at DESC LIMIT 1)"
)
_DEV_CREATED = (
    "(SELECT {shut} AS shut, {stated} AS stated_at FROM runner.operation o{join}"
    " WHERE o.type = 'github.create_pull_request' AND o.state = 'succeeded'"
    " AND lower(o.params->>'repo') = lower(%(repo)s) AND o.result->>'number' = found.number::text"
    " AND jsonb_typeof(o.result->'number') = 'number'"
    " AND {stated} <= %(at)s{seen} ORDER BY {stated} DESC LIMIT 1)"
)
_DEV_OPEN_NOW = (
    "NOT COALESCE((SELECT shut FROM ("
    + " UNION ALL ".join(
        (
            _DEV_STATED.format(
                type="github.update_issue",
                shut="params->>'state' = 'closed'",
                seen="params->>'state' IN ('open', 'closed')",
            ),
            _DEV_STATED.format(
                type="github.get_pull_request",
                shut="result->>'state' = 'closed'",
                seen="result->>'state' IN ('open', 'closed')",
            ),
            _DEV_STATED.format(
                type="github.get_issue",
                shut="result->>'state' = 'closed'",
                seen="result->>'state' IN ('open', 'closed') AND result->>'pull_request' = 'true'",
            ),
            _DEV_CREATED.format(shut="false", stated="o.created_at", join="", seen=""),
            _DEV_CREATED.format(
                shut="true",
                stated="p.outcome_at",
                join=" JOIN runner.pr_outcome p ON p.operation_id = o.id",
                seen=" AND p.outcome IN ('merged', 'closed')",
            ),
        )
    )
    + ") stated ORDER BY stated_at DESC LIMIT 1), false)"
)
_DEV_BOTH = "%(head_id)s::text IS NOT NULL AND result->>'head_repo_id' IS NOT NULL"
_DEV_HEAD_RULE = (
    f"CASE WHEN {_DEV_BOTH} AND result->>'head_repo_id' = %(head_id)s::text THEN 0"
    f" WHEN {_DEV_BOTH} AND (%(own)s OR NOT %(kept)s) THEN NULL WHEN NOT ({{fits}}) THEN NULL WHEN {_DEV_BOTH} THEN 3"
    f" ELSE {{named}} END"
)
_DEV_KINDS = [
    (kind, number, head, typed, _DEV_HEAD_RULE.format(fits=fits, named=named))
    for kind, number, head, typed, fits, named in (
        (
            "github.create_pull_request",
            "result->>'number'",
            "params->>'head'",
            "result->'number'",
            "lower(COALESCE(result->>'fork', params->>'repo')) = lower(%(head)s)",
            1,
        ),
        ("github.get_pull_request", "params->>'number'", "result->'head'->>'ref'", "params->'number'", "%(own)s", 2),
        ("github.merge_base", "params->>'number'", "result->>'branch'", "params->'number'", "%(own)s", 2),
    )
]
_DEV_NAMED = (
    "SELECT ({number})::bigint AS number, task_id, created_at, {rank} AS rank FROM runner.operation"
    " WHERE type = '{type}' AND state = 'succeeded' AND lower(params->>'repo') = lower(%(repo)s)"
    " AND {branch} = %(branch)s AND jsonb_typeof({typed}) = 'number'"
)


async def _develop(
    conn: AsyncConnection[Any], task_id: str, branch: str, asked: dict[str, Any], *, others: bool, timed: bool
) -> int | None:
    """`store.pull_of_branch` of develop (042cda88) with `open_only`, as its `contexts.involvement` called it."""
    union = " UNION ALL ".join(
        _DEV_NAMED.format(number=number, type=kind, branch=head, typed=typed, rank=rank)
        for kind, number, head, typed, rank in _DEV_KINDS
    )
    if others:
        where, order = "task_id <> %(task)s", "abs(extract(epoch FROM created_at - %(at)s))"
    elif timed:
        where = "task_id = %(task)s"
        order = "created_at > %(at)s, CASE WHEN created_at <= %(at)s THEN created_at END DESC NULLS LAST, created_at"
    else:
        where, order = "task_id = %(task)s", "created_at DESC"
    where += " AND rank IS NOT NULL"
    statement = (
        f"WITH named AS MATERIALIZED (SELECT number, task_id, created_at, rank FROM ({union}) found WHERE {where}),"
        f" still_open AS (SELECT number FROM (SELECT DISTINCT number FROM named) found WHERE {_DEV_OPEN_NOW})"
        f" SELECT number FROM named WHERE number IN (SELECT number FROM still_open) ORDER BY rank, {order} LIMIT 1"
    )
    head_id = asked["head_repo_id"]
    values = {
        "branch": branch,
        "repo": REPO,
        "task": task_id,
        "at": asked["at"],
        "head": asked["head_repo"],
        "head_id": None if head_id is None else str(head_id),
        "kept": asked["head_repo_kept"],
        "own": asked["head_repo"].lower() == REPO.lower(),
    }
    cur = await conn.execute(statement, values)
    row = await cur.fetchone()
    return None if row is None else int(row[0])


def _reaches(write: Write) -> list[str]:
    """Which of the worlds drawn on purpose (module docstring) the write reaches with what the device stored: a pull
    request the device opened again after the write while another of the head was opened between; a read of a
    repository's new pull request before the device adopted it, while the old one of the number is known; a closing of
    the device after an adoption before the write, while the other one of the number is known; a creation that did not
    find its pull request open under a number whose older one is known; the write's pull request opened after it while
    another one of its head and branch was opened before it."""
    found = []
    right = truth(write.world, write.written, write.at)
    before = [pull for pull in write.world.pulls if pull.opened < write.at and not pull.other_branch]
    if right is not None and right.opened > write.at and any(pull.head is right.head for pull in before):
        found.append("second")
    for pull in write.world.pulls:
        rows = _of(write, pull)
        split = _split(write, pull)
        if split is not None and split[0] is not pull and split[1] == split[2]:
            found.append("reused_opening")
        took = [row.at for row in rows if row.kind == "github.create_pull_request" and "existing" in row.result]
        if split is not None and any(
            row.kind == "github.update_issue" and row.state == "closed" and min(took, default=math.inf) < row.at
            for row in rows
            if row.at <= write.at
        ):
            found.append("closed_after_adoption")
        again = [
            row.at for row in rows if row.kind == "github.update_issue" and row.state == "open" and row.at > write.at
        ]
        if again and any(
            other is not pull and other.head is pull.head and write.at < other.opened < min(again)
            for other in write.world.pulls
        ):
            found.append("reopened")
        adopted = [row.at for row in rows if row.kind == "github.create_pull_request" and "existing" in row.result]
        if (
            adopted
            and any(row.kind == "github.get_pull_request" and row.at < min(adopted) for row in rows)
            and any(other is not pull and _operations(write, other) for other in write.pulls(write.number(pull)))
        ):
            found.append("adopted")
    shaped = write.world.shape and len(write.world.pulls) > 1
    if shaped and any(
        row.kind == "github.update_issue" and row.pull is write.world.pulls[1] and row.at <= write.at
        for row in write.rows
    ):
        found.append(write.world.shape)  # the closing after the interleaved rows came before the write
    if shaped and any(
        row.kind == "github.update_issue"
        and row.state == "open"
        and row.pull is write.world.pulls[1]
        and row.at <= write.at
        for row in write.rows
    ):
        found.append("shape_reopened")  # and the device's reopening after it (Review 1 of #4532)
    return found


@dataclass
class Tally:
    """What the run found: the wrong answers, the named cases, the liveness counts and develop's comparison."""

    wrong: list[str] = field(default_factory=list)
    seen: Counter[str] = field(default_factory=Counter)
    lost: dict[str, Counter[str]] = field(default_factory=lambda: {"timed": Counter(), "core": Counter()})
    """Per mode of develop: the named cases of the writes develop links rightly and the rule does not."""
    lost_writes: Counter[str] = field(default_factory=Counter)
    """Per mode of develop: how many writes develop links rightly and the rule does not."""
    develop_only: list[str] = field(default_factory=list)
    develop_right: Counter[str] = field(default_factory=Counter)
    unexplained: list[str] = field(default_factory=list)
    reached: Counter[str] = field(default_factory=Counter)
    right_ones: int = 0
    with_truth: int = 0
    cleared: int = 0

    def judge(self, write: Write, proof: list[Row] | None) -> None:
        """The rule's answer for `write`, judged by the rows `proof` it took it from and by the truth (module
        docstring)."""
        right = truth(write.world, write.written, write.at)
        meant = None if proof is None else _meant(proof)
        hit = meant is not None and len(meant) == 1 and meant[0] is right
        self.reached.update(set(_reaches(write)))
        if right is not None and _branched(write, right):
            self.with_truth += 1
            self.right_ones += hit
        if clear(write, right):
            self.cleared += 1
            if not hit:
                self.wrong.append("clear: " + described(write, meant, right))
        if proof is None or hit:
            return
        excused = excuses(write, proof, right)
        self.seen.update(excused)
        if not excused:
            self.wrong.append(described(write, meant, right))

    def compare(self, write: Write, proof: list[Row] | None, mode: str, old: Pull | None) -> None:
        """Develop's answer `old` in `mode`: a write it links rightly and the rule does not, with its named case; one
        without fails the test."""
        right = truth(write.world, write.written, write.at)
        if right is None or old is not right:
            return
        self.develop_right[mode] += 1
        meant = None if proof is None else _meant(proof)
        if meant is not None and len(meant) == 1 and meant[0] is right:
            return
        named = _right_missed(write, right) if proof is None else excuses(write, proof, right)
        self.lost[mode].update(named)
        self.lost_writes[mode] += 1
        line = f"{mode} {sorted(named) or 'UNEXPLAINED'}: " + described(write, meant, right)
        self.develop_only.append(line)
        if not named:
            self.unexplained.append(line)


def _writes() -> list[Write]:
    writes: list[Write] = []
    for seed in range(WORLDS + PURPOSED):
        rng = random.Random(seed)
        purposed = _reopened_world if seed % 2 else _adoption_world
        world = make_world(rng) if seed < WORLDS else purposed(rng)
        for _write in range(WRITES):
            write = draw_write(rng, world, len(writes))
            if write is not None:
                writes.append(write)
    return writes


async def _stored(ck: Any, writes: list[Write], start: datetime) -> None:
    """Every row the device knows of each write's world, with the outcomes of its creations."""
    rows = [row for write in writes for row in write.rows]
    inserts = [
        (
            row.id,
            session_id(1),
            row.task,
            WG,
            ORG,
            row.kind,
            Jsonb(row.params),
            Jsonb(row.result),
            start + timedelta(seconds=row.at),
        )
        for row in rows
        if row.kind != "outcome"
    ]
    outcomes = [
        (row.outcome_of, row.params["outcome"], *[start + timedelta(seconds=row.at)] * 2)
        for row in rows
        if row.kind == "outcome"
    ]
    async with ck.contexts.sessions.transaction() as conn, conn.cursor() as cur:
        await cur.executemany(INSERT, inserts)
        await cur.executemany(OUTCOME, outcomes)


async def _answers(
    conn: AsyncConnection[Any], write: Write, asked: dict[str, Any]
) -> tuple[list[Row] | None, dict[str, Pull | None]]:
    """The rows of the rule's answer (`store.proof_of_branch`) and develop's answer in both modes, each first by the
    task's rows, then by the others'."""
    found = await store.proof_of_branch(conn, write.task, REPO, write.branch, others=False, **asked)
    if found is None:
        found = await store.proof_of_branch(conn, write.task, REPO, write.branch, others=True, **asked)
    proof = None
    if found is not None:
        by_id = {row.id: row for row in write.rows if row.kind != "outcome"}
        proof = [by_id[operation] for operation in found[1]]
        assert {write.number(row.pull) for row in proof} == {found[0]}
    old: dict[str, Pull | None] = {}
    for mode, timed in (("timed", True), ("core", False)):
        number = await _develop(conn, write.task, write.branch, asked, others=False, timed=timed)
        if number is None:
            number = await _develop(conn, write.task, write.branch, asked, others=True, timed=timed)
        old[mode] = None if number is None else write.pull(number)
    return proof, old


def test_every_simulated_write_names_its_pull_request_or_one_it_cannot_tell_apart(rig: Rig) -> None:
    async def body(env: Any) -> None:
        ck = await ckit(env)
        start = ck.contexts.now() - timedelta(days=1)
        writes = _writes()
        await _stored(ck, writes, start)
        tally = Tally()
        async with ck.contexts.sessions.transaction() as conn:
            for write in writes:
                asked: dict[str, Any] = {
                    "at": start + timedelta(seconds=write.at),
                    "head_repo": write.moved,
                    "head_repo_id": write.write_id,
                    "head_repo_kept": write.kept,
                }
                proof, old = await _answers(conn, write, asked)
                tally.judge(write, proof)
                for mode in ("timed", "core"):
                    tally.compare(write, proof, mode, old[mode])
        stats = (
            f"{len(writes)} writes, {tally.with_truth} with a known truth, {tally.right_ones} right,"
            f" {tally.cleared} clear, reached {dict(tally.reached)}; {tally.seen}"
        )
        print(stats)
        for item in tally.develop_only:
            print("develop only:", item)
        for item in tally.wrong[:5]:
            print("wrong:", item)
        for mode in ("timed", "core"):
            right, lost = tally.develop_right[mode], tally.lost_writes[mode]
            print(f"develop {mode}: {right} right, {lost} of them not right now, cases {dict(tally.lost[mode])}")
        assert len(tally.wrong) == 0, stats
        assert len(writes) > 1000, stats
        assert tally.cleared > 5, stats
        assert tally.right_ones >= FLOOR * tally.with_truth, stats
        assert set(tally.seen) <= set(CATEGORIES), stats
        assert tally.reached["reopened"] >= 5, stats
        assert tally.reached["adopted"] >= 5, stats
        for reached in ("second", "reused_opening", "closed_after_adoption", "stale", "split", "shape_reopened"):
            assert tally.reached[reached] >= 5, stats
        assert tally.unexplained == [], tally.unexplained[:3]

    run(rig, body)


CREATE = "github.create_pull_request"
FULL = 10**9
"""`store.ENOUGH` for the full read: every row of a number as it is."""
RANDOM_WORLDS = 100
"""The worlds of `test_the_reduced_read_answers_as_the_full_read_over_random_rows`, each one repository."""
ASKS = 8
"""The writes asked of each world of random rows."""


def _seeded_id(ids: random.Random) -> str:
    """The ID of an operation from a seeded generator: two runs of a test store the same rows."""
    return str(uuid.UUID(int=ids.getrandbits(128), version=4))


def _random_world(
    rng: random.Random, index: int, ids: random.Random
) -> tuple[str, list[tuple[Any, ...]], list[tuple[Any, ...]]]:
    """One repository with the rows of many classes (Review 1 of #4532): two numbers, two branches, two IDs of a head's
    repository and three tasks, creations (opening and adopting, with and without IDs, some merged or closed), reads
    with and without branch, ID and state, `github.get_issue`, closings, reopenings and merge preparations, on a grid of
    whole seconds so that many rows share a moment, and of each number two more openings and three more adoptions at
    random moments; the IDs of the operations from `ids`. The operations to insert and the outcomes of creations."""
    repo = f"owner/same-{index}"
    tasks = [TASK, *(str(uuid.uuid5(uuid.UUID(TASK), f"same/{index}/{who}")) for who in range(2))]
    rows: list[tuple[Any, ...]] = []
    outcomes: list[tuple[Any, ...]] = []
    for _row in range(rng.randint(30, 100)):
        at, number, task = rng.randint(0, 80), rng.choice((1, 1, 2)), rng.choice(tasks)
        head = rng.choice((5, 7, None))
        branch = rng.choice(("a", "b", "a", None))
        state = rng.choice(("open", "closed", None))
        kind = rng.choices(
            ("github.get_pull_request", "github.get_issue", "github.update_issue", "github.merge_base", CREATE),
            (0.35, 0.15, 0.25, 0.1, 0.15),
        )[0]
        params: dict[str, Any] = {"repo": repo, "number": number}
        result: dict[str, Any] = {} if head is None else {"head_repo_id": head}
        if kind == "github.get_pull_request":
            if branch is not None:
                result["head"] = {"ref": branch}
            if state is not None:
                result["state"] = state
        elif kind == "github.get_issue":
            result = {"pull_request": rng.random() < 0.9, "state": state or "open"}
        elif kind == "github.update_issue":
            params["state"] = state or "closed"
            result = {}
        elif kind == "github.merge_base":
            if branch is not None:
                result["branch"] = branch
        else:
            params = {"repo": repo, "head": branch or "a", "base": "develop"}
            result |= {"number": number, "id": rng.choice((1001, 2001, None)), "existing": rng.random() < 0.5}
            result = {key: value for key, value in result.items() if value is not None}
        made = _seeded_id(ids)
        rows.append((made, task, kind, params, result, at))
        if kind == CREATE and rng.random() < 0.25:
            outcomes.append((made, rng.choice(("merged", "closed")), at + rng.randint(0, 20)))
    for number in (1, 2):
        for existing in (False, False, True, True, True):
            # several openings and adoptions of each number at random moments, adoptions between openings among them
            # (Review 1 of #4532 at ee9eb262: an adoption is no cut of the reduced read)
            made = _seeded_id(ids)
            head = rng.choice((5, 7, None))
            result = {"number": number, "existing": existing, "id": rng.choice((1001, 2001, None))}
            result = {key: value for key, value in (result | {"head_repo_id": head}).items() if value is not None}
            params = {"repo": repo, "head": rng.choice(("a", "b")), "base": "develop"}
            rows.append((made, rng.choice(tasks), CREATE, params, result, rng.randint(0, 80)))
    return repo, rows, outcomes


Proof = tuple[int, tuple[str, ...], tuple[bool, bool, float, float]] | None
"""The answer of `store.proof_of_branch`: the number, the operations of the chosen pull request and its place."""


async def _both(conn: AsyncConnection[Any], asked: dict[str, Any]) -> tuple[Proof, Proof]:
    """The answer of `store.proof_of_branch` by the reduced read (every number with a row read as its classes,
    `store._reduced`) and by the full read."""
    answers: list[Proof] = []
    kept = store.ENOUGH
    try:
        for enough in (0, FULL):
            store.ENOUGH = enough
            answers.append(await store.proof_of_branch(conn, **asked))
    finally:
        store.ENOUGH = kept
    return answers[0], answers[1]


async def _identity(conn: AsyncConnection[Any], found: Proof) -> tuple[Any, ...] | None:
    """What tells the chosen pull request and the evidence of the scope it was chosen by (finding F of the review of
    #4532: not its number alone): the number, its creations - which both reads read whole - and its place among the
    candidates (`store._judged`: opened after the write, the newest row of the scope at or before it, the first row
    after it)."""
    if found is None:
        return None
    cur = await conn.execute(
        "SELECT id::text FROM runner.operation WHERE id = ANY(%s::uuid[])"
        " AND type = 'github.create_pull_request' ORDER BY id",
        (list(found[1]),),
    )
    return found[0], tuple(row[0] for row in await cur.fetchall()), found[2]


async def _differ(conn: AsyncConnection[Any], asks: list[dict[str, Any]]) -> tuple[int, list[str]]:
    """Of the asks, how many the full read links, and those whose reduced answer differs (`_both`): another pull
    request, other creations of it, another place, or a row of its proof the full read does not place there."""
    linked = 0
    differ: list[str] = []
    for asked in asks:
        reduced, full = await _both(conn, asked)
        linked += full is not None
        same = await _identity(conn, reduced) == await _identity(conn, full)
        within = reduced is None or full is None or set(reduced[1]) <= set(full[1])
        if not same or not within:
            differ.append(f"{asked['repo']} {asked['branch']} at {asked['at']}: {reduced} != {full}")
    return linked, differ


def test_the_reduced_read_answers_as_the_full_read(rig: Rig) -> None:
    """Review 1 of #4532: the read of a number as its classes (`store._reduced`, the stretches cut at the creations, the
    write and the moments `store._pulls` compares with) answers as the read of every row, for every simulated write, by
    the task's rows and by those of other tasks."""

    async def body(env: Any) -> None:
        ck = await ckit(env)
        start = ck.contexts.now() - timedelta(days=1)
        writes = _writes()
        await _stored(ck, writes, start)
        asks = [
            {
                "task_id": write.task,
                "repo": REPO,
                "branch": write.branch,
                "at": start + timedelta(seconds=write.at),
                "others": others,
                "head_repo": write.moved,
                "head_repo_id": write.write_id,
                "head_repo_kept": write.kept,
            }
            for write in writes
            for others in (False, True)
        ]
        async with ck.contexts.sessions.transaction() as conn:
            linked, differ = await _differ(conn, asks)
        print(f"reduced read: {len(asks)} simulated writes compared, {linked} linked, {len(differ)} differ")
        assert differ == [], differ[:5]
        assert linked >= len(asks) // 10, (len(asks), linked)

    run(rig, body)


async def _random_asks(ck: Any, rng: random.Random, ids: random.Random) -> list[dict[str, Any]]:
    """`RANDOM_WORLDS` worlds of random rows (`_random_world`) in the store, and `ASKS` writes asked of each."""
    start = ck.contexts.now() - timedelta(days=1)
    worlds = [_random_world(rng, index, ids) for index in range(RANDOM_WORLDS)]
    inserts = [
        (made, session_id(1), task, WG, ORG, kind, Jsonb(params), Jsonb(result), start + timedelta(seconds=at))
        for _repo, rows, _outcomes in worlds
        for made, task, kind, params, result, at in rows
    ]
    shut = [
        (made, outcome, *[start + timedelta(seconds=at)] * 2)
        for _repo, _rows, outcomes in worlds
        for made, outcome, at in outcomes
    ]
    async with ck.contexts.sessions.transaction() as conn, conn.cursor() as cur:
        await cur.executemany(INSERT, inserts)
        await cur.executemany(OUTCOME, shut)
    return [
        {
            "task_id": TASK,
            "repo": repo,
            "branch": rng.choice(("a", "b")),
            "at": start + timedelta(seconds=rng.randint(0, 100) + rng.choice((0, 0.5))),
            "others": rng.random() < 0.3,
            "head_repo": rng.choice((repo, FORK)),
            "head_repo_id": rng.choice((5, 7, None)),
            "head_repo_kept": rng.random() < 0.3,
        }
        for repo, _rows, _outcomes in worlds
        for _ask in range(ASKS)
    ]


@pytest.mark.parametrize(("seed", "ids"), [(4532, 5626), (9, 1), (16, 1)])
def test_the_reduced_read_answers_as_the_full_read_over_random_rows(rig: Rig, seed: int, ids: int) -> None:
    """Review 1 of #4532: as `test_the_reduced_read_answers_as_the_full_read`, for writes into worlds of random rows
    with many classes (`_random_world`), by the task's rows and by those of other tasks. The seeds 9 and 16 were red
    before #5626: of two pull requests of one number in the same place the IDs of their rows decided, and the two reads
    hold different rows of them, so they chose different ones, always of the same number."""

    async def body(env: Any) -> None:
        ck = await ckit(env)
        asks = await _random_asks(ck, random.Random(seed), random.Random(ids))
        async with ck.contexts.sessions.transaction() as conn:
            linked, differ = await _differ(conn, asks)
        print(f"reduced read: {len(asks)} writes into random rows compared, {linked} linked, {len(differ)} differ")
        assert differ == [], differ[:5]
        assert linked >= len(asks) // 10, (len(asks), linked)

    run(rig, body)


def test_the_pull_requests_of_a_number_do_not_depend_on_the_order_of_their_rows() -> None:
    """#5626: two pull requests of one number begin at the same moment, a third one later. Whether the third one ends
    the first is the same for every order the store gives the rows in. Red before: in the 8 of 24 orders where the row
    of the first came after both rows of the second, it stood next to the third and was over at the third one's
    beginning."""
    start = datetime(2027, 1, 1, tzinfo=UTC)

    def read(at: int, branch: str, head: str) -> store._Known:
        moment, name = start + timedelta(seconds=at), f"{branch}-{at}"
        fields = ("1", branch, "open", head, None, None, False, None, None, name)
        return store._Known("github.get_pull_request", TASK, moment, *fields)

    rows = [read(10, "a", "5"), read(10, "b", "7"), read(40, "b", "7"), read(30, "c", "9")]
    found = {
        tuple((tuple(sorted(row.id for row in pull)), over, after) for pull, over, after in store._pulls(list(order)))
        for order in permutations(rows)
    }
    assert found == {((("a-10",), None, None), (("b-10", "b-40"), None, None), (("c-30",), None, None))}


@pytest.mark.parametrize("stale", [None, 5], ids=["a read without IDs", "a read with the ID of a head"])
def test_a_stale_read_at_the_moment_of_an_adoption_leaves_the_adoption_open(rig: Rig, stale: int | None) -> None:
    """Review 2 of #5626: the task adopts #1 of branch a (no ID of its head's repository), another task's read of the
    same moment names #1 with branch b, and a later one names it with a and that ID. The later read ends the stale b
    next to it, not the adoption, so the push after it belongs to #1, also when its registration comes only after #1
    closed and the task opened #2 of the same branch."""

    async def body(env: Any) -> None:
        ck = await ckit(env)
        start = ck.contexts.now() - timedelta(days=1)
        other = str(uuid.uuid5(uuid.UUID(TASK), "stale/other"))
        seen = {"repo": REPO, "number": 1}
        made = {"repo": REPO, "head": "a", "base": "develop"}
        old = {"head": {"ref": "b"}, "state": "open"} | ({} if stale is None else {"head_repo_id": stale})
        new = {"head": {"ref": "a"}, "state": "open", "head_repo_id": 7}
        rows: list[tuple[str, str, dict[str, Any], dict[str, Any], int]] = [
            (TASK, CREATE, made, {"number": 1, "existing": True, "id": 2001}, 10),
            (other, "github.get_pull_request", seen, old, 10),
            (other, "github.get_pull_request", seen, new, 30),
            (other, "github.update_issue", seen | {"state": "closed"}, {}, 45),
            (TASK, CREATE, made, {"number": 2, "existing": False, "id": 2002, "head_repo_id": 7}, 50),
        ]
        ids = random.Random(5626)
        inserts = [
            (_seeded_id(ids), session_id(1), task, WG, ORG, kind, Jsonb(params), Jsonb(result), _at(start, at))
            for task, kind, params, result, at in rows
        ]
        asked = {"task_id": TASK, "repo": REPO, "branch": "a", "at": _at(start, 40), "others": False}
        async with ck.contexts.sessions.transaction() as conn, conn.cursor() as cur:
            await cur.executemany(INSERT, inserts)
            answers = await _both(conn, asked | {"head_repo": REPO, "head_repo_id": 7, "head_repo_kept": False})
        assert [answer and answer[0] for answer in answers] == [1, 1]

    run(rig, body)


def _at(start: datetime, seconds: int) -> datetime:
    return start + timedelta(seconds=seconds)


HISTORIES = 300
"""The seeds of `test_the_rule_never_does_worse_than_develop_over_generated_histories`, each one history of one
repository."""
SKEW = 30
"""The seconds by which pushes are drawn on purpose before and after an opening or a recovery: the allowance of the
two clocks of `operations.creations.OWN_SKEW_S`."""
LATE = 2400
"""The seconds of a history; a pull request open at its end has `LATE` as its end."""
OWN = TASK
"""The task of every push asked of a history."""
OTHER = str(uuid.uuid5(uuid.UUID(TASK), "recovered/other"))
UPDATE = "github.update_issue"
READ = "github.get_pull_request"
ISSUE = "github.get_issue"
MERGE = "github.merge_base"
HEAD_IDS = (5, 7)
"""GitHub's ID of the repository of a history in its first life and of the one made anew under its name."""
PURPOSES = (
    "recovered_with_opened_at",
    "recovered_without_opened_at",
    "push_at_skew_of_a_recovery",
    "push_at_skew_of_an_opening",
    "reopened",
    "made_anew",
    "made_anew_with_an_old_closing",
    "another_task",
    "read_of_a_pull_request",
    "merge_preparation",
    "adopted",
    "outcome_merged",
    "outcome_closed",
    "head_ids_present",
    "head_ids_absent",
    "other_branch",
    "cached_read_of_an_old_pull",
    "outcome_of_an_adoption",
    "outcome_ahead",
)
"""What the histories must reach (`_purposes`), each at least five times; the last three since the reviews of #4598 at
da68f602 (a read of the old pull request from the cache after the new one of its number began, an outcome recorded of
an adoption, an outcome recorded by GitHub's clock ahead of the runner's)."""
STATED = (
    "INSERT INTO runner.operation (id, session_id, task_id, wg_id, org_id, type, state, params, result, created_at)"
    " VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)"
)


@dataclass(eq=False)
class Opened:
    """A pull request of a history (`_history`): its number in the life of its repository (0: the repository, 1: the one
    made anew under its name), the task that works it, its head branch (`b`, the one pushed, or `c`), the times it was
    open `[start, end)`, whether its last closing was a merge, and how the device stored its creation (`stored`:
    `normal` at its opening, `recovered` at `row` after the answer of the creation at its opening was lost, `unseen`
    not at all) with the keys of that result beyond its number."""

    number: int
    life: int
    task: str
    branch: str
    spans: list[tuple[int, int]]
    merged: bool = False
    stored: str = "normal"
    row: int = 0
    keys: dict[str, Any] = field(default_factory=dict)

    def open_at(self, at: int) -> bool:
        return any(start <= at < end for start, end in self.spans)


@dataclass(eq=False)
class Kept:
    """A row the device stored of a history: its second, task, type, state (`succeeded` or `failed`), pull request,
    params and result, and for a creation the outcome recorded of it (`runner.pr_outcome`) with its second."""

    at: int
    task: str
    kind: str
    outcome: str
    pull: Opened
    params: dict[str, Any]
    result: dict[str, Any] | None
    recorded: tuple[str, int] | None = None
    id: str = field(default_factory=lambda: str(uuid.uuid4()))


@dataclass
class History:
    """The pull requests of one repository (`repo`), made anew under its name at `gone` (None: never), the rows the
    device stored of them and the pushes of `OWN` to `b` asked, each with the ID of its repository it names (or
    none)."""

    repo: str
    gone: int | None
    pulls: list[Opened]
    rows: list[Kept] = field(default_factory=list)
    pushes: list[tuple[int, int | None]] = field(default_factory=list)


def _free(taken: set[int], at: int) -> int:
    """The first second from `at` on that no row of the history holds yet: two rows never share a moment."""
    while at in taken:
        at += 1
    taken.add(at)
    return at


def _died(history: History, pull: Opened) -> int:
    """When the repository of `pull` was deleted, or the end of the history."""
    return LATE if pull.life == 1 or history.gone is None else history.gone


def _outcome(rng: random.Random, pull: Opened, last: int) -> tuple[str, int]:
    """The outcome recorded of a creation of `pull` closed at `last`: `merged` or `closed`, at `last` or, in half of
    them, by GitHub's clock up to `SKEW` s ahead of the runner's (the reviews of #4598 at da68f602)."""
    return "merged" if pull.merged else "closed", last + (rng.randint(1, SKEW) if rng.random() < 0.5 else 0)


def _kept_rows(rng: random.Random, history: History, pull: Opened, taken: set[int]) -> None:
    """The rows of `pull` (`History.rows`): its creation as `pull.stored` says (a recovery also keeps the failed
    creation at the opening) and most often the outcome `merged` or `closed` of its last closing (`_outcome`); in about
    one of three an adoption (a creation that found it open) with and without the IDs, in half of them with that
    outcome recorded too; most of its closings and reopenings
    (`github.update_issue`, no branch); up to one read of it as an issue and two as a pull request (with and without
    the state and the ID of its head's repository); and a merge preparation while it is open in four of ten, by
    either task."""
    named = {"repo": history.repo, "number": pull.number}
    create = {"repo": history.repo, "head": pull.branch, "base": "develop"}
    made = {"number": pull.number, **pull.keys}
    opened, last, died = pull.spans[0][0], pull.spans[-1][1], _died(history, pull)
    creation = None
    if pull.stored == "normal":
        creation = Kept(_free(taken, opened), pull.task, CREATE, "succeeded", pull, create, made)
    elif pull.stored == "recovered":
        history.rows.append(Kept(_free(taken, opened), pull.task, CREATE, "failed", pull, create, None))
        creation = Kept(_free(taken, pull.row), pull.task, CREATE, "succeeded", pull, create, made)
    if creation is not None:
        history.rows.append(creation)
        if last < died and rng.random() < 0.7:
            creation.recorded = _outcome(rng, pull, last)
    if rng.random() < 0.35:
        start, end = rng.choice(pull.spans)
        found: dict[str, Any] = {"number": pull.number, "existing": True}
        if rng.random() < 0.5:
            found["id"] = 1000 * (pull.life + 1) + pull.number
        if rng.random() < 0.5:
            found["head_repo_id"] = HEAD_IDS[pull.life]
        at = _free(taken, rng.randint(start, end - 1))
        adoption = Kept(at, rng.choice((pull.task, OWN, OTHER)), CREATE, "succeeded", pull, create, found)
        history.rows.append(adoption)
        if last < died and rng.random() < 0.5:
            adoption.recorded = _outcome(rng, pull, last)  # the reviews at da68f602: an outcome of an adoption
    changes = [(end, "closed") for _start, end in pull.spans[: len(pull.spans) - pull.merged] if end < died]
    changes += [(start, "open") for start, _end in pull.spans[1:]]
    for at, state in changes:
        if rng.random() < 0.85:
            row = Kept(_free(taken, at), pull.task, UPDATE, "succeeded", pull, {**named, "state": state}, {})
            history.rows.append(row)
    _read_rows(rng, history, pull, taken)


def _read_rows(rng: random.Random, history: History, pull: Opened, taken: set[int]) -> None:
    """The reads of `pull` (`_kept_rows`): up to one as an issue and two as a pull request, with and without the state
    and the ID of its head's repository, by either task, a merge preparation while it is open in four of ten, and for
    a pull request of a repository later made anew, in six of ten, one or two reads from the response cache after the
    new pull request of its number began."""
    named = {"repo": history.repo, "number": pull.number}
    opened, died = pull.spans[0][0], _died(history, pull)
    result: dict[str, Any]
    for _read in range(rng.randint(0, 1)):
        at = _free(taken, rng.randint(opened, died - 1))
        result = {"state": "open" if pull.open_at(at) else "closed", "pull_request": True}
        history.rows.append(Kept(at, rng.choice((OWN, OTHER)), ISSUE, "succeeded", pull, named, result))
    for _read in range(rng.randint(0, 2)):
        at = _free(taken, rng.randint(opened, died - 1))
        result = {"head": {"ref": pull.branch}}
        if rng.random() < 0.75:
            result["state"] = "open" if pull.open_at(at) else "closed"
        if rng.random() < 0.5:
            result["head_repo_id"] = HEAD_IDS[pull.life]
        history.rows.append(Kept(at, rng.choice((OWN, OTHER, pull.task)), READ, "succeeded", pull, named, result))
    if rng.random() < 0.4:
        start, end = rng.choice(pull.spans)
        at = _free(taken, rng.randint(start, end - 1))
        result = {"branch": pull.branch, "up_to_date": False}
        if rng.random() < 0.5:
            result["head_repo_id"] = HEAD_IDS[pull.life]
        history.rows.append(Kept(at, pull.task, MERGE, "succeeded", pull, named, result))
    newer = [other.spans[0][0] for other in history.pulls if other.life == 1 and other.number == pull.number]
    if pull.life == 0 and newer and rng.random() < 0.6:
        # the reviews of #4598 at da68f602: a read of the old pull request from the response cache, after the new one
        # of its number began - it still says open and names the old head
        for _read in range(rng.randint(1, 2)):
            at = _free(taken, rng.randint(newer[0], min(newer[0] + 300, LATE - 1)))
            result = {"head": {"ref": pull.branch}, "state": "open"}
            if rng.random() < 0.7:
                result["head_repo_id"] = HEAD_IDS[0]
            history.rows.append(Kept(at, rng.choice((OWN, OTHER)), READ, "succeeded", pull, named, result))


def _open_spans(rng: random.Random, start: int, died: int) -> tuple[list[tuple[int, int]], bool]:
    """The times one pull request is open from `start` on - closed and opened again, closed at `died` at the latest
    (its repository deleted, or the end of the history) - and whether its last closing was a merge (never opened
    again)."""
    spans: list[tuple[int, int]] = []
    while True:
        end = start + rng.randint(40, 500)
        if end >= died:
            spans.append((start, died))
            return spans, False
        spans.append((start, end))
        if rng.random() < 0.3:
            return spans, True
        start = end + rng.randint(1, 200)
        if rng.random() < 0.6 or start >= died - 10:
            return spans, False


def _drawn(rng: random.Random, number: int, life: int, spans: list[tuple[int, int]], merged: bool) -> Opened:
    """A pull request of a history and how the device stored its creation: at its opening, recovered after a lost
    answer up to 200 s later - also exactly `SKEW` s and one second around it - or not at all; with and without
    GitHub's ID of it, the ID of its head's repository, `opened_at` and `found_again`, keys develop does not read."""
    branch = "b" if rng.random() < 0.75 else "c"
    pull = Opened(number, life, rng.choice((OWN, OWN, OTHER)), branch, spans, merged)
    first = spans[0]
    chance = rng.random()
    if chance < 0.1:
        pull.stored = "unseen"
    elif chance < 0.55:
        pull.row = first[0] + rng.choice((1, SKEW - 1, SKEW, SKEW + 1, rng.randint(2, 200)))
        pull.stored = "recovered" if pull.row < first[1] else "normal"
    if rng.random() < 0.8:
        pull.keys["id"] = 1000 * (life + 1) + number
    if rng.random() < 0.6:
        pull.keys["head_repo_id"] = HEAD_IDS[life]
    if rng.random() < 0.5:
        pull.keys["opened_at"] = first[0]
    if pull.stored == "recovered" and rng.random() < 0.5:
        pull.keys["found_again"] = True
    return pull


def _history(rng: random.Random, index: int) -> History:
    """A history of one repository: made anew under its name in four of ten; in each life up to four pull requests
    one after another (at most one open at a time, as GitHub keeps it), of `b` or of `c`, each worked by `OWN` or
    `OTHER`, closed, opened again or merged, its rows as `_kept_rows` says; four pushes of `OWN` to `b`, one at random
    and three at an opening or a recovery, exactly `SKEW` s or one second more or less before or after it, or at it,
    each naming the ID of the repository alive then in six of ten."""
    gone = rng.randint(600, 1600) if rng.random() < 0.4 else None
    lives = [(0, LATE if gone is None else gone)] + ([] if gone is None else [(gone + 1, LATE)])
    history = History(f"owner/generated-{index}", gone, [])
    for life, (born, died) in enumerate(lives):
        at, number = born + rng.randint(1, 120), 0
        while at < died - 60 and number < 4:
            number += 1
            spans, merged = _open_spans(rng, at, died)
            pull = _drawn(rng, number, life, spans, merged)
            history.pulls.append(pull)
            at = pull.spans[-1][1] + rng.randint(1, 200)
    taken: set[int] = set()
    for pull in history.pulls:
        _kept_rows(rng, history, pull, taken)
    marks = [pull.spans[0][0] for pull in history.pulls] + [pull.row for pull in history.pulls if pull.row]
    around = (-SKEW - 1, -SKEW, -SKEW + 1, 0, SKEW - 1, SKEW, SKEW + 1)
    pushes = [rng.randint(1, LATE - 1), *(rng.choice(marks) + rng.choice(around) for _push in range(3) if marks)]
    for push in pushes:
        if 0 < push < LATE and push != gone:
            life = 0 if gone is None or push < gone else 1
            history.pushes.append((push, HEAD_IDS[life] if rng.random() < 0.6 else None))
    return history


def _examples() -> list[tuple[History, int]]:
    """The two examples of Review 2 of #4598 at de3a2718, each with the index of its true pull request in
    `History.pulls`. (1) The old repository's #1, opened at 2, closed at 10 (a closing that names no branch); the
    repository made anew at 50; the push at 100; the new #1 opened at 201, recovered at 300 and closed at 400; #2
    opened at 500. (2) `OWN` pushes at 100, opens #1 at 110, recovers it at 200 and closes it at 300; `OTHER` opens #2
    at 500. The truth of both is the #1 opened after the push."""
    again = {"found_again": True}
    first = History("owner/recovered-example-1", 50, [])
    first.pulls = [
        Opened(1, 0, OWN, "b", [(2, 10)], keys={"id": 1001}),
        Opened(1, 1, OWN, "b", [(201, 400)], False, "recovered", 300, {"id": 2001, "opened_at": 201, **again}),
        Opened(2, 1, OWN, "b", [(500, LATE)], keys={"id": 2002}),
    ]
    second = History("owner/recovered-example-2", None, [])
    second.pulls = [
        Opened(1, 0, OWN, "b", [(110, 300)], False, "recovered", 200, {"id": 1001, "opened_at": 110, **again}),
        Opened(2, 0, OTHER, "b", [(500, LATE)], keys={"id": 1002}),
    ]
    for history in (first, second):
        for pull in history.pulls:
            create = {"repo": history.repo, "head": "b", "base": "develop"}
            made = {"number": pull.number, **pull.keys}
            row = pull.row or pull.spans[0][0]
            history.rows.append(Kept(row, pull.task, CREATE, "succeeded", pull, create, made))
            if pull.spans[0][1] < LATE:
                closed = {"repo": history.repo, "number": pull.number, "state": "closed"}
                history.rows.append(Kept(pull.spans[0][1], pull.task, UPDATE, "succeeded", pull, closed, {}))
        history.pushes = [(100, None)]
    return [(first, 1), (second, 0)]


def _true_pull(history: History, at: int) -> Opened | None:
    """The pull request of the push to `b` at `at` (`truth`): of the repository alive then, the one of `b` open at it,
    else the one of `b` opened or opened again first after it."""
    life = 0 if history.gone is None or at < history.gone else 1
    mine = [pull for pull in history.pulls if pull.life == life and pull.branch == "b"]
    for pull in mine:
        if pull.open_at(at):
            return pull
    later = [(start, pull.number, pull) for pull in mine for start, _end in pull.spans if start > at]
    return min(later, key=lambda item: item[:2])[2] if later else None


Proving = Callable[..., Awaitable[tuple[Any, ...] | None]]
"""`store.proof_of_branch` or develop's (`develop_pull.develop_proof`)."""
Meant = frozenset[Opened] | None
"""The pull requests of the rows that name one with its branch among the rows an answer judged (`_pulls_meant`)."""


def _pulls_meant(history: History, found: tuple[Any, ...] | None) -> Meant:
    """The pull requests the answer `found` meant: those of its creations, reads as a pull request and merge
    preparations (a closing, a reopening or a read as an issue names no branch, and develop holds it in every pull
    request that may be open then)."""
    if found is None:
        return None
    by_id = {row.id: row for row in history.rows}
    return frozenset(by_id[made].pull for made in found[1] if made in by_id and by_id[made].kind in NAMING)


async def _pushed(
    conn: AsyncConnection[Any], history: History, start: datetime, push: tuple[int, int | None]
) -> tuple[Meant, Meant, Meant, Meant]:
    """For the push of `OWN` to `b`: the rule's answer by the task's rows and its final one (by the others' rows where
    the task's give none), then develop's two."""
    at, head_id = push
    asked: dict[str, Any] = {"at": start + timedelta(seconds=at), "head_repo": history.repo}
    asked["head_repo_id"] = head_id
    found: list[Meant] = []
    proofs: tuple[Proving, Proving] = (store.proof_of_branch, develop_proof)
    for prove in proofs:
        own = _pulls_meant(history, await prove(conn, OWN, history.repo, "b", others=False, **asked))
        if own is None:
            found += [own, _pulls_meant(history, await prove(conn, OWN, history.repo, "b", others=True, **asked))]
        else:
            found += [own, own]
    return found[0], found[1], found[2], found[3]


def _named(meant: Meant) -> str:
    if meant is None:
        return "none"
    return " and ".join(
        f"#{pull.number} of {pull.branch} in life {pull.life} by {pull.task[:8]}, {pull.stored}, open {pull.spans}"
        for pull in sorted(meant, key=lambda pull: (pull.life, pull.number))
    )


def _of_the_reviews(history: History, rows: list[Kept]) -> set[str]:
    """The purposes of the reviews of #4598 at da68f602 the succeeded rows `rows` of `history` reach (`_purposes`)."""
    found: set[str] = set()
    if any(row.recorded is not None and (row.result or {}).get("existing") for row in rows):
        found.add("outcome_of_an_adoption")
    if any(row.recorded is not None and row.recorded[1] > row.pull.spans[-1][1] for row in rows):
        found.add("outcome_ahead")
    begun = {pull.number: pull.spans[0][0] for pull in history.pulls if pull.life == 1}
    old = [row for row in rows if row.kind == READ and row.pull.life == 0 and row.pull.number in begun]
    if any(row.at >= begun[row.pull.number] for row in old):
        found.add("cached_read_of_an_old_pull")
    return found


def _purposes(history: History, push: tuple[int, int | None]) -> set[str]:
    """What of the purpose of these histories (`PURPOSES`) the push reaches, besides `another_task`."""
    at, head_id = push
    found: set[str] = set()
    for pull in history.pulls:
        if pull.stored == "recovered":
            found.add("recovered_with_opened_at" if "opened_at" in pull.keys else "recovered_without_opened_at")
            if abs(at - pull.row) == SKEW:
                found.add("push_at_skew_of_a_recovery")
        if abs(at - pull.spans[0][0]) == SKEW:
            found.add("push_at_skew_of_an_opening")
        if pull.branch != "b":
            found.add("other_branch")
    rows = [row for row in history.rows if row.outcome == "succeeded"]
    named = {"read_of_a_pull_request": READ, "merge_preparation": MERGE}
    found |= {purpose for purpose, kind in named.items() if any(row.kind == kind for row in rows)}
    if any(row.kind == UPDATE and row.params["state"] == "open" for row in rows):
        found.add("reopened")
    if any(row.kind == CREATE and (row.result or {}).get("existing") for row in rows):
        found.add("adopted")
    found |= {f"outcome_{row.recorded[0]}" for row in rows if row.recorded is not None}
    found |= _of_the_reviews(history, rows)
    ids = any("head_repo_id" in (row.result or {}) for row in rows if row.kind in NAMING)
    found |= {"head_ids_absent"} if head_id is None else ({"head_ids_present"} if ids else set())
    if history.gone is not None:
        found.add("made_anew")
        old = any(row.pull.life == 0 and row.kind == UPDATE for row in rows)
        if old and any(pull.life == 1 and pull.stored == "recovered" for pull in history.pulls):
            found.add("made_anew_with_an_old_closing")
    return found


async def _compared(conn: AsyncConnection[Any], histories: list[History], start: datetime) -> tuple[list[str], str]:
    """Every push of every history, the rule against develop's own and the truth (the test below): the failures and
    what the pushes reached."""
    failures: list[str] = []
    reached: Counter[str] = Counter()
    asked = equal = linked = 0
    for history in histories:
        for push in history.pushes:
            right = _true_pull(history, push[0])
            true = None if right is None else frozenset({right})
            own, head, old_own, old = await _pushed(conn, history, start, push)
            asked, equal, linked = asked + 1, equal + (head == old), linked + (head is not None)
            other = {"another_task"} if own is None and head is not None else set()
            reached.update(_purposes(history, push) | other)
            seen = f"{history.repo} at {push}: right {_named(true)}; develop {_named(old)}; rule {_named(head)}"
            if true is not None and old == true and head != true:
                failures.append("develop right, the rule not: " + seen)
            if head is not None and head not in (true, old):
                failures.append("a wrong link develop did not give: " + seen)
            if own is None and head is not None and head != true and old_own is not None:
                failures.append("another task's wrong pull request where develop's own rows gave one: " + seen)
            if (own, head) != (old_own, old):
                failures.append("otherwise than develop: " + seen)
    if asked <= 800 or any(reached[purpose] < 5 for purpose in PURPOSES):
        failures.append(f"too few pushes or purposes reached: {asked} pushes, {dict(reached)}")
    kinds = dict(Counter(failure.split(":", 1)[0] for failure in failures))
    stats = f"{asked} pushes, {linked} linked, {equal} as develop, failures {kinds}, reached {dict(reached)}"
    return failures, stats


async def _kept(ck: Any, histories: list[History], start: datetime) -> None:
    """Every row of the histories, with the outcomes recorded of their creations."""
    inserts = [
        (
            *(row.id, session_id(1), row.task, WG, ORG, row.kind, row.outcome, Jsonb(row.params)),
            None if row.result is None else Jsonb(_github_times(row.result, start)),
            start + timedelta(seconds=row.at),
        )
        for history in histories
        for row in history.rows
    ]
    recorded = [
        (row.id, row.recorded[0], *[start + timedelta(seconds=row.recorded[1])] * 2)
        for history in histories
        for row in history.rows
        if row.recorded is not None
    ]
    async with ck.contexts.sessions.transaction() as conn, conn.cursor() as cur:
        await cur.executemany(STATED, inserts)
        await cur.executemany(OUTCOME, recorded)


def test_the_rule_never_does_worse_than_develop_over_generated_histories(rig: Rig) -> None:
    """Review 1 of #4598 at 1ab81b29: the rule against develop's own (`develop_pull.develop_proof`, a true copy of its
    statements and functions) over generated histories (`_history`, fixed seeds): creations at the opening, recovered
    with and without `opened_at`, adopted or unseen, with and without the IDs of the pull request and of its head's
    repository, their outcomes `merged` and `closed`, closings and reopenings without a branch, reads as an issue and
    as a pull request, merge preparations, another branch under the numbers, a repository made anew, two tasks, the
    resolution delayed past the task's own wait (the others' rows where the task's own name none), and pushes with and
    without the ID of their repository, exactly `SKEW` s and one second around an opening or a recovery; and the two
    examples of Review 2 of #4598 at de3a2718 (`_examples`). Since the reviews at da68f602 also reads of the old pull
    request from the response cache after the new one of its number began, outcomes recorded of adoptions, and
    outcomes recorded by GitHub's clock up to `SKEW` s ahead of the runner's (`_outcome`). Where develop gives the true
    pull request, the rule gives the same; it gives no wrong one develop did not give; where the task's own rows give
    none, it takes no other task's wrong pull request where develop's own rows gave one; and it answers nowhere
    otherwise than develop (the extensions that did were taken out at da68f602)."""

    async def body(env: Any) -> None:
        ck = await ckit(env)
        start = ck.contexts.now() - timedelta(days=1)
        examples = _examples()
        histories = [_history(random.Random(9000 + seed), seed) for seed in range(HISTORIES)]
        await _kept(ck, [*histories, *(history for history, _right in examples)], start)
        async with ck.contexts.sessions.transaction() as conn:
            failures, stats = await _compared(conn, histories, start)
            for history, right in examples:
                own, _head, _old_own, _old = await _pushed(conn, history, start, (100, None))
                if own != frozenset({history.pulls[right]}):
                    failures.append(f"{history.repo}: the rule names {_named(own)}")
        print(stats)
        assert failures == [], failures[:5]

    run(rig, body)


def _github_times(result: dict[str, Any], start: datetime) -> dict[str, Any]:
    """A result with `opened_at` as GitHub names it (`YYYY-MM-DDTHH:MM:SSZ`) instead of the second of the history."""
    if "opened_at" not in result:
        return result
    opened = start + timedelta(seconds=result["opened_at"])
    return {**result, "opened_at": opened.strftime("%Y-%m-%dT%H:%M:%SZ")}


class Recording:
    """A connection that keeps every statement and answers no row."""

    def __init__(self) -> None:
        self.statements: list[str] = []

    async def execute(self, query: str, params: Any = None) -> Any:
        self.statements.append(query)
        return self

    async def fetchall(self) -> list[Any]:
        return []


def test_the_rule_reads_no_history_of_the_tasks_writes() -> None:
    """Red at fd2daf35 (Review 2 of #4448, finding 4, LOW): the statement read the whole history of the task's pushes,
    rebases and commits of the branch for every write (`WRITTEN`, without a bound of rows). A commit decides nothing
    now, so the rule reads the candidates of the branch and the rows of their numbers alone, each by its index: one
    statement where the branch names no candidate."""
    recording = Recording()
    for others in (False, True):
        found = asyncio.run(
            store.pull_of_branch(
                cast(Any, recording),
                TASK,
                REPO,
                "a/branch",
                at=datetime(2026, 12, 30, tzinfo=UTC),
                others=others,
                head_repo=FORK,
                head_repo_id=3001,
                head_repo_kept=True,
            )
        )
        assert found is None
    assert len(recording.statements) == 2
    for statement in recording.statements:
        assert [kind for kind in ("github.push", "github.rebase", "github.commit") if kind in statement] == []
