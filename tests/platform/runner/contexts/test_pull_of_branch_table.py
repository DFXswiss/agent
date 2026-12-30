"""`agent_runner.contexts.store.pull_of_branch` against simulated worlds (Review 2 of #4454): the answer is judged by
what is true in the world, never by a restated table of the rule.

Each of `WORLDS` seeds makes one world of repositories and pull requests of one branch name:

- the repository itself (`REPO`, GitHub's ID 1001), sometimes deleted and made anew under its name (ID 1002) - the pull
  requests into the deleted one close with it;
- a member's fork (`FORK`, ID 3001), sometimes renamed (`RENAMED`) and sometimes deleted - its open pull requests close
  with it -, and sometimes a new fork (ID 3002) made under the old name once that is free;
- one to four pull requests of the branch, each with its head in one of them, opened, closed, reopened, the branch used
  again after one was closed - at most one open per head, as GitHub keeps it; the same commits are in every
  repository, so no commit tells them apart (none is stored);
- three writes (a push) into a repository that exists at the time, each with the ID GitHub gave now (`fresh`), the one
  the response cache kept for the name some minutes before (`kept`: a repository that bore the name then, which may be
  another one) or none.

What the device got to know of a world is drawn anew for each write: its creations of the pull requests (with and
without the head's ID, also one that found the pull request open already), reads (with and without the head's ID and
the state, some answered from the cache with the state of minutes before), merge preparations, the closings and
reopenings it made itself, each by the task that works the pull request or another one - and of all that only what it
stored before the write was registered (at once, after seconds, minutes or long after). Each write gets a task, a branch
and pull request numbers of its own in one store.

True for a write (`truth`): the pull request whose head is the written repository and which was open at the write, else
the first one of that head opened (or reopened) after it, else none. Judged (`excuses`): the answer is the truth or no
pull request; a wrong one only where the device cannot tell it from its knowledge, each such case named:

- `head_unknown`: nothing the device knows names the wrong pull request's head repository - no name of it, and no ID
  of it where the write names one - and the write went to the repository itself (or the right one is known as little,
  for a write to a fork);
- `same_name_other_repository`: the wrong pull request's head bore the written repository's name (a repository made
  anew under its name, a fork renamed and its name taken again), and no fresh ID on both sides tells them apart;
- `stale_cached_id`: the write's kept ID is that of another repository that bore the name when it was cached, and
  names the wrong pull request (or excludes the right one, known by its ID alone);
- `renamed_unseen`: the right pull request is known only by an older name of its repository, and no ID ties it to the
  written one;
- `closed_unseen`: the wrong pull request was closed at the write, and the device knows no closing of it by then;
- `cached_state`: as `closed_unseen`, but a read answered from the cache said it was open;
- `opened_unseen`: the wrong pull request was opened only after the write, and the device knows no creation of it;
- `truth_unknown`: the device stored no row that names the right pull request with the branch (a creation, read or
  merge preparation) before the registration - a closing or reopening alone names no branch;
- `reopened_unseen`: the right pull request was reopened - before the write, unseen, or only after it -, and the
  device knows it closed at the write.

Not generated: a pull request number used again by a repository made anew (its rows would be one pull request's).
Liveness: a write whose truth the device created with the head's ID, to a world of that pull request alone, with the
write's fresh ID, gets it; and most writes whose truth a row of the device names with the branch get it (`FLOOR`)."""

from __future__ import annotations

import asyncio
import math
import random
import uuid
from collections import Counter
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any, cast

from psycopg.types.json import Jsonb

from agent_runner.contexts import store

from ..prompts.kit import run
from ..reconcile.rig import Rig
from ..sessions.kit import ORG, TASK, WG, session_id
from .kit import ckit

REPO = "Owner/Repo"
FORK = "member/fork"
RENAMED = "member/renamed"
WORLDS = 500
"""The seeds of one run, each one world with `WRITES` writes."""
WRITES = 3
END = 1000.0
"""The seconds of a world."""
FLOOR = 0.8
"""The share of the writes whose truth a row of the device names with the branch at the registration that must get
it."""
INSERT = (
    "INSERT INTO runner.operation (id, session_id, task_id, wg_id, org_id, type, state, params, result, created_at)"
    " VALUES (gen_random_uuid(), %s, %s, %s, %s, %s, 'succeeded', %s, %s, %s)"
)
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

    @property
    def opened(self) -> float:
        return self.spans[0][0]

    def open_at(self, at: float) -> bool:
        return any(start <= at < end for start, end in self.spans)


@dataclass
class World:
    repositories: list[Repository]
    pulls: list[Pull]


def _upstream_at(world: World, at: float) -> Repository | None:
    return next((r for r in world.repositories if r.upstream and r.alive(at)), None)


def _place(rng: random.Random, world: World, number: int) -> Pull | None:
    """A pull request of the branch with its head in a repository of the world, or None where the draw fits none."""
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
    start = opened
    while True:
        end = rng.uniform(start + 1, END) if rng.random() < 0.6 else math.inf
        if end < ends:
            shut.append(end)
        end = min(end, ends)
        spans.append((start, end))
        if end >= ends or end >= END - 3 or rng.random() >= 0.3:
            break
        start = rng.uniform(end + 1, END - 1)  # reopened
    pull = Pull(number, head, base, spans, shut)
    for other in world.pulls:
        if other.head is head and any(
            a < d and c < b for a, b in pull.spans for c, d in other.spans
        ):  # one open pull request per head and branch
            return None
    return pull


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
    return world


def truth(world: World, written: Repository, at: float) -> Pull | None:
    """The pull request the write belongs to (module docstring)."""
    for pull in world.pulls:
        if pull.head is written and pull.open_at(at):
            return pull
    later = [(start, pull.number, pull) for pull in world.pulls if pull.head is written for start, _ in pull.spans]
    later = [item for item in later if item[0] > at]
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

    def pull(self, number: int) -> Pull:
        return next(pull for pull in self.world.pulls if self.number(pull) == number)


def _identified(rng: random.Random, pull: Pull, at: float, chance: float) -> dict[str, Any]:
    return {"head_repo_id": pull.head.id} if pull.head.alive(at) and rng.random() < chance else {}


def knowledge(rng: random.Random, write: Write, workers: dict[int, str]) -> list[Row]:
    """What the device stored of the world's pull requests before the write was registered (module docstring)."""
    rows: list[Row] = []
    for pull in write.world.pulls:
        task = workers[pull.number]
        number = write.number(pull)
        named = {"repo": REPO, "number": number}

        def creation(at: float, existing: bool, pull: Pull = pull, task: str = task, number: int = number) -> None:
            name = pull.head.name_at(at)
            fork = {} if pull.head.upstream or name is None else {"fork": name}
            made = {"number": number, **fork, **_identified(rng, pull, at, 0.7)}
            if existing:
                made["existing"] = True
            params = {"repo": REPO, "head": write.branch, "base": "develop"}
            rows.append(
                Row("github.create_pull_request", pull, at, task, params, made, "open", False, made.get("head_repo_id"))
            )
            rows[-1].name = (name or REPO).lower() if not pull.head.upstream else REPO.lower()

        if rng.random() < 0.6:
            creation(pull.opened + 0.001, False)
        if rng.random() < 0.15:
            start, end = rng.choice(pull.spans)
            creation(rng.uniform(start, min(end, END)), True)
        for _read in range(rng.randint(0, 3)):
            at = rng.uniform(pull.opened, min(END, pull.base.died - 0.001))
            cached = rng.random() < 0.15
            seen = max(pull.opened, at - rng.uniform(0, 120)) if cached else at
            state = "open" if pull.open_at(seen) else "closed"
            answer: dict[str, Any] = {"head": {"ref": write.branch}, **_identified(rng, pull, at, 0.5)}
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
        if rng.random() < 0.2:
            start, end = rng.choice(pull.spans)
            at = rng.uniform(start, min(end, END))
            prepared = {"branch": write.branch, "up_to_date": False, **_identified(rng, pull, at, 0.6)}
            rows.append(
                Row("github.merge_base", pull, at, task, named, prepared, None, False, prepared.get("head_repo_id"))
            )
        changes = [(end, "closed") for end in pull.shut_by_hand] + [(start, "open") for start, _ in pull.spans[1:]]
        for at, state in changes:
            if rng.random() < 0.4:
                rows.append(Row("github.update_issue", pull, at, task, {**named, "state": state}, {}, state))
    return [row for row in rows if row.at <= write.registered]


def draw_write(rng: random.Random, world: World, index: int) -> Write | None:
    at = rng.uniform(5, END - 5)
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
    workers = {p.number: (task if p is right or rng.random() < 0.5 else other) for p in world.pulls}
    write.rows = knowledge(rng, write, workers)
    return write


def _ids(write: Write, pull: Pull) -> set[int]:
    return {row.head_id for row in write.rows if row.pull is pull and row.head_id is not None}


def _names(write: Write, pull: Pull) -> set[str]:
    return {row.name for row in write.rows if row.pull is pull and row.name is not None}


def _newest_state(write: Write, pull: Pull) -> Row | None:
    stated = [row for row in write.rows if row.pull is pull and row.state is not None and row.at <= write.at]
    return max(stated, key=lambda row: row.at) if stated else None


def _branched(write: Write, pull: Pull) -> bool:
    """Whether a stored row names `pull` with the branch (`NAMING`): only such a row makes it a candidate."""
    return any(row.pull is pull and row.kind in NAMING for row in write.rows)


def _unknown_head(write: Write, pull: Pull) -> bool:
    return not _names(write, pull) and (write.write_id is None or not _ids(write, pull))


def _other_repository(write: Write, answer: Pull) -> set[str]:
    """Why the device may take `answer`, whose head lies in another repository than the written one."""
    found: set[str] = set()
    ids, names, moved = _ids(write, answer), _names(write, answer), write.moved.lower()
    if _unknown_head(write, answer) and moved == REPO.lower():
        found.add("head_unknown")
    if moved in names and (write.write_id is None or not ids or write.kept):
        found.add("same_name_other_repository")
    if write.kept and write.write_id in ids:
        found.add("stale_cached_id")
    return found


def _right_missed(write: Write, right: Pull) -> set[str]:
    """Why the device may not take the truth `right`."""
    found: set[str] = set()
    newest = _newest_state(write, right)
    right_ids, right_names, moved = _ids(write, right), _names(write, right), write.moved.lower()
    if not _branched(write, right):
        found.add("truth_unknown")
    if newest is not None and newest.state == "closed":
        found.add("reopened_unseen")
    if write.kept and write.write_id not in right_ids and right_ids and not right_names:
        found.add("stale_cached_id")
    if right_names and moved not in right_names and (write.write_id not in right_ids):
        found.add("renamed_unseen")
    if _unknown_head(write, right) and moved != REPO.lower():
        found.add("head_unknown")
    return found


def excuses(write: Write, answer: Pull, right: Pull | None) -> set[str]:
    """The named cases (module docstring) that explain a wrong `answer` from the device's knowledge."""
    if answer.head is not write.written:
        return _other_repository(write, answer)
    found: set[str] = set() if right is None else _right_missed(write, right)
    if answer.opened <= write.at and not answer.open_at(write.at):
        newest = _newest_state(write, answer)
        if newest is None or newest.state != "closed":
            found.add("cached_state" if newest is not None and newest.cached else "closed_unseen")
    if answer.opened > write.at and not any(
        row.pull is answer and row.kind == "github.create_pull_request" and "existing" not in row.result
        for row in write.rows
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


def described(write: Write, answer: Pull | None, right: Pull | None) -> str:
    """A wrong answer with its world and the device's knowledge, for the failure message."""

    def pull(item: Pull | None) -> str:
        return "none" if item is None else f"#{item.number} head {item.head.id} spans {item.spans}"

    rows = [
        f"{row.kind.split('.')[1]} #{row.pull.number} at {row.at:.1f} state {row.state} id {row.head_id}"
        f" name {row.name} {'own' if row.task == write.task else 'other'}{' cached' if row.cached else ''}"
        for row in sorted(write.rows, key=lambda row: row.at)
    ]
    return (
        f"write to {write.written.id} as {write.moved} at {write.at:.1f} id {write.write_id} kept {write.kept}"
        f" registered {write.registered:.1f}; right {pull(right)}; answer {pull(answer)}; rows {rows}"
    )


def test_every_simulated_write_names_its_pull_request_or_one_it_cannot_tell_apart(rig: Rig) -> None:
    async def body(env: Any) -> None:
        ck = await ckit(env)
        start = ck.contexts.now() - timedelta(days=1)
        writes: list[Write] = []
        for seed in range(WORLDS):
            rng = random.Random(seed)
            world = make_world(rng)
            for _write in range(WRITES):
                write = draw_write(rng, world, len(writes))
                if write is not None:
                    writes.append(write)

        def when(at: float) -> datetime:
            return start + timedelta(seconds=at)

        inserts = [
            (
                session_id(1),
                row.task,
                WG,
                ORG,
                row.kind,
                Jsonb(row.params),
                Jsonb(row.result),
                when(row.at),
            )
            for write in writes
            for row in write.rows
        ]
        async with ck.contexts.sessions.transaction() as conn, conn.cursor() as cur:
            await cur.executemany(INSERT, inserts)
        wrong: list[str] = []
        seen: Counter[str] = Counter()
        right_ones = with_truth = cleared = 0
        async with ck.contexts.sessions.transaction() as conn:
            for write in writes:
                asked: dict[str, Any] = {
                    "at": when(write.at),
                    "head_repo": write.moved,
                    "head_repo_id": write.write_id,
                    "head_repo_kept": write.kept,
                }
                number = await store.pull_of_branch(conn, write.task, REPO, write.branch, others=False, **asked)
                if number is None:
                    number = await store.pull_of_branch(conn, write.task, REPO, write.branch, others=True, **asked)
                answer = None if number is None else write.pull(number)
                right = truth(write.world, write.written, write.at)
                if right is not None and _branched(write, right):
                    with_truth += 1
                    right_ones += answer is right
                if clear(write, right):
                    cleared += 1
                    if answer is not right:
                        wrong.append("clear: " + described(write, answer, right))
                if answer is None or answer is right:
                    continue
                named = excuses(write, answer, right)
                seen.update(named)
                if not named:
                    wrong.append(described(write, answer, right))
        stats = f"{len(writes)} writes, {with_truth} with a known truth, {right_ones} right, {cleared} clear; {seen}"
        print(stats)
        for item in wrong[:5]:
            print("wrong:", item)
        assert len(wrong) == 0, stats
        assert len(writes) > 1000, stats
        assert cleared > 5, stats
        assert right_ones >= FLOOR * with_truth, stats
        assert set(seen) <= set(CATEGORIES), stats

    run(rig, body)


class Recording:
    """A connection that keeps every statement and answers no row."""

    def __init__(self) -> None:
        self.statements: list[str] = []

    async def execute(self, query: str, params: Any = None) -> Any:
        self.statements.append(query)
        return self

    async def fetchone(self) -> None:
        return None


def test_the_rule_reads_no_history_of_the_tasks_writes() -> None:
    """Red at fd2daf35 (Review 2 of #4448, finding 4, LOW): the statement read the whole history of the task's pushes,
    rebases and commits of the branch for every write (`WRITTEN`, without a bound of rows). A commit decides nothing
    now, so the statement reads the candidate rows and their observations alone, each by its index."""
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
