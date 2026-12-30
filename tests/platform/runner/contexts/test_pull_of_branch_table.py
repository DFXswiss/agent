"""Generated cases of `agent_runner.contexts.store.pull_of_branch` (Review 2 of #4448): two repositories that hold the
same commits - the repository itself `REPO` and a member's fork of it -, the fork also renamed since, or replaced by a
new fork of the same name with another ID. Each case is one write - a push to the repository itself, a push to the
fork or a rebase of it, a push to the renamed fork, a push to the replacement - with its ID missing, given by GitHub now
(`fresh`) or kept by the response cache (`kept`; for the replacement the kept ID is still the old fork's), and the
rows of the pull request whose head lies in the write's repository (`RIGHT`) and of one with the same branch name whose
head lies in another one (`WRONG`): a creation, a read or a merge preparation, each with and without its head's ID,
alone and together in both orders. Every case is seeded three times with the same commits in both repositories: none,
the task's commit pushed to the repository itself and the fork fast-forwarded to it, and the reverse; every read saw
that commit, and the write found it. Each seeding is a task and a branch of its own in one store.

Judged from what each case's world is, independently of the table of `pull_of_branch`:

- the answer is the same with and without `timed` and for each of the three seedings: a commit decides nothing;
- never a pull request of a repository known to be another one: a row whose ID differs from the write's fresh ID, or
  from its kept one for a write to the repository itself (Review 1 of #4454), or a creation whose head repository has
  another name where the IDs are not equal;
- never worse than before #4403, which named the task's newest candidate: where that was `RIGHT` and its row names the
  write's repository (equal IDs, a creation by the moved repository's name, or a row without the head's repository for
  a write to the repository itself), the answer is `RIGHT` - except where the write's kept ID is the replaced fork's
  (`stale`): rule (a) lets an equal ID outrank a row whose ID differs from it;
- and the answer the table gives (`expected`)."""

from __future__ import annotations

import asyncio
import itertools
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, cast

from psycopg.types.json import Jsonb

from agent_runner.contexts import store

from ..prompts.kit import run
from ..reconcile.rig import Rig
from ..sessions.kit import ORG, TASK, WG, session_id
from .kit import ckit

REPO = "Owner/Repo"


@dataclass(frozen=True)
class Repository:
    key: str
    id: int
    named: str
    """The name its rows carry: the name it had when they were made."""


UP = Repository("up", 1001, REPO)
FORK = Repository("fork", 3003, "member/fork")
NEW = Repository("new", 3004, "member/fork")
"""The fork made anew under the old fork's name after that was deleted: another ID."""


@dataclass(frozen=True)
class Write:
    label: str
    kind: str
    repository: Repository
    moved: str
    """The name of the repository the write moved, as the write names it now."""


WRITES = (
    Write("push", "github.push", UP, REPO),
    Write("fork push", "github.push", FORK, FORK.named),
    Write("fork rebase", "github.rebase", FORK, FORK.named),
    Write("renamed fork push", "github.push", FORK, "member/renamed"),
    Write("replacement push", "github.push", NEW, NEW.named),
)
WRONG_OF = {"up": (FORK, NEW), "fork": (UP,), "new": (UP, FORK)}
"""The other repositories whose pull request of the branch may be known at a write to one."""
WRITE_IDS = ("none", "fresh", "kept")
KINDS = ("creation", "read", "merge_base")
SEEDINGS = ("none", "up first", "fork first")
"""The task's commit `SHARED` pushed to one repository, the other fast-forwarded to it (pushed without a commit)."""
SHARED = "5" * 40
WRITTEN = "b" * 40
INSERT = (
    "INSERT INTO runner.operation (id, session_id, task_id, wg_id, org_id, type, state, params, result, created_at)"
    " VALUES (gen_random_uuid(), %s, %s, %s, %s, %s, 'succeeded', %s, %s, %s)"
)


@dataclass(frozen=True)
class Row:
    kind: str
    identified: bool


ROWS = tuple(Row(kind, identified) for kind in KINDS for identified in (True, False))


@dataclass(frozen=True)
class Case:
    write: Write
    write_id: str
    wrong_repository: Repository
    right: Row | None
    wrong: Row | None
    right_first: bool


def cases() -> list[Case]:
    found = []
    for write, write_id in itertools.product(WRITES, WRITE_IDS):
        for wrong_repository in WRONG_OF[write.repository.key]:
            for right, wrong, right_first in itertools.product((None, *ROWS), (None, *ROWS), (True, False)):
                if right is None and wrong is None:
                    continue
                if (right is None or wrong is None) and not right_first:
                    continue  # a single row has one order
                found.append(Case(write, write_id, wrong_repository, right, wrong, right_first))
    return found


def write_id(case: Case) -> int | None:
    """The ID the write names: none, its repository's own, or the kept one - the old fork's for the replacement."""
    if case.write_id == "none":
        return None
    if case.write_id == "kept" and case.write.repository is NEW:
        return FORK.id
    return case.write.repository.id


def stale(case: Case) -> bool:
    return case.write_id == "kept" and case.write.repository is NEW


def known_other(case: Case, repository: Repository, row: Row) -> bool:
    """What the write and the row name tells that the row's head lies in another repository than the write's."""
    named = write_id(case)
    if row.identified and named is not None:
        if repository.id == named:
            return False
        if case.write_id == "fresh" or case.write.moved == REPO:
            return True  # the repository itself is not made anew within the cache's minutes (Review 1 of #4454)
    return row.kind == "creation" and repository.named.lower() != case.write.moved.lower()


def identifies(case: Case, row: Row) -> bool:
    """`RIGHT`'s row names the write's repository: equal IDs, a creation by the moved name, or for a write to the
    repository itself a row that names no repository of its head."""
    named = write_id(case)
    if row.identified and named is not None:
        return named == case.write.repository.id
    if row.kind == "creation":
        return case.write.repository.named.lower() == case.write.moved.lower()
    return case.write.moved == REPO


def newest(case: Case) -> str:
    if case.right is None:
        return "WRONG"
    if case.wrong is None:
        return "RIGHT"
    return "WRONG" if case.right_first else "RIGHT"


def rank(case: Case, repository: Repository, row: Row) -> int | None:
    """The table of `pull_of_branch` (its docstring), restated."""
    named = write_id(case)
    both = row.identified and named is not None
    if both and repository.id == named:
        return 0
    if both and (case.write_id != "kept" or case.write.moved == REPO):
        return None
    by_name = repository.named.lower() == case.write.moved.lower()
    fits = by_name if row.kind == "creation" else case.write.moved == REPO
    if not fits:
        return None
    return 3 if both else 1 if row.kind == "creation" else 2


def expected(case: Case) -> str | None:
    """The lowest rank, then the newest row."""
    ranked = []
    for name, repository, row in (
        ("RIGHT", case.write.repository, case.right),
        ("WRONG", case.wrong_repository, case.wrong),
    ):
        found = None if row is None else rank(case, repository, row)
        if found is not None:
            ranked.append((found, 0 if newest(case) == name else 1, name))
    return min(ranked)[2] if ranked else None


def judged(case: Case, answers: list[str | None]) -> list[str]:
    """The broken invariants of the module docstring for one case's answers (each seeding, untimed and timed)."""
    broken = []
    answer = answers[0]
    if len(set(answers)) != 1:
        broken.append("depends on the commits or on timed")
    if answer == "WRONG" and case.wrong is not None and known_other(case, case.wrong_repository, case.wrong):
        broken.append("a repository known to be another one")
    right = case.right
    named = right is not None and identifies(case, right) and not stale(case)
    if newest(case) == "RIGHT" and named and answer != "RIGHT":
        broken.append("worse than before #4403")
    if answer != expected(case):
        broken.append("not the table's answer")
    return broken


def fork_of(name: str) -> dict[str, str]:
    return {} if name == REPO else {"fork": name}


def head_id(case: Case) -> dict[str, Any]:
    """The write's ID as its plain result keeps it (`operations.records.DEVICE_ONLY`)."""
    named = write_id(case)
    found: dict[str, Any] = {} if named is None else {"head_repo_id": named}
    return {**found, "head_repo_id_kept": True} if case.write_id == "kept" and named is not None else found


def history(case: Case, seeding: str, branch: str, base: datetime) -> list[tuple[str, Any, Any, datetime]]:
    """The task's commit `SHARED`, pushed to one repository, and the other fast-forwarded to it (module docstring)."""
    if seeding == "none":
        return []
    names = [case.write.moved, case.wrong_repository.named]
    first, second = names if (seeding == "up first") == (case.write.moved == REPO) else names[::-1]
    committed = ("github.commit", {"repo": REPO, "branch": branch, "message": "m"}, {"commit_sha": SHARED}, base)
    pushed = [
        (
            "github.push",
            {"repo": REPO, "branch": branch, "commit_sha": SHARED},
            {"sha": SHARED, **fork_of(name)},
            base + timedelta(milliseconds=step),
        )
        for step, name in ((10, first), (20, second))
    ]
    return [committed, *pushed]


def the_write(case: Case, seeding: str, branch: str, at: datetime) -> tuple[str, Any, Any, datetime]:
    """The write at `at`: it found the branch at `SHARED` where the seeding put it there."""
    if case.write.kind == "github.rebase":
        rebased = {"upstream": REPO, "new_sha": WRITTEN, "commits": 1, **head_id(case)}
        if seeding != "none":
            rebased["old_sha"] = SHARED
        return "github.rebase", {"repo": case.write.moved, "branch": branch, "onto": "develop"}, rebased, at
    pushed = {"sha": WRITTEN, **fork_of(case.write.moved), **head_id(case)}
    if seeding != "none":
        pushed["before"] = SHARED
    return "github.push", {"repo": REPO, "branch": branch, "commit_sha": WRITTEN}, pushed, at


def candidate(row: Row, repository: Repository, branch: str, number: int) -> tuple[str, Any, Any]:
    """A row of the pull request `number` whose head lies in `repository`."""
    named = {"head_repo_id": repository.id} if row.identified else {}
    if row.kind == "creation":
        made = {"number": number, **fork_of(repository.named), **named}
        return "github.create_pull_request", {"repo": REPO, "head": branch, "base": "develop"}, made
    if row.kind == "read":
        read = {"head": {"ref": branch, "sha": SHARED}, "state": "open", **named}
        return "github.get_pull_request", {"repo": REPO, "number": number}, read
    return "github.merge_base", {"repo": REPO, "number": number}, {"branch": branch, **named}


@dataclass(frozen=True)
class Seeded:
    task: str
    branch: str
    at: datetime
    names: dict[int, str]


def seeded(case: Case, seeding: str, index: int, start: datetime) -> tuple[list[tuple[Any, ...]], Seeded]:
    """The rows of one case in one seeding and what to ask of it; a task of its own keeps every probe short."""
    task = str(uuid.uuid5(uuid.UUID(TASK), f"generated/{index}"))
    branch, right, wrong = f"generated/{index}", 200_000 + 2 * index, 200_001 + 2 * index
    base = start + timedelta(seconds=10 * index)
    at = base + timedelta(seconds=5)
    sid = session_id(1)
    made = [*history(case, seeding, branch, base)]
    ordered = [(case.right, case.write.repository, right), (case.wrong, case.wrong_repository, wrong)]
    for step, (row, repository, number) in enumerate(ordered if case.right_first else ordered[::-1], start=1):
        if row is not None:
            made.append((*candidate(row, repository, branch, number), base + timedelta(seconds=step)))
    made.append(the_write(case, seeding, branch, at))
    inserts = [(sid, task, WG, ORG, kind, Jsonb(params), Jsonb(result), when) for kind, params, result, when in made]
    return inserts, Seeded(task, branch, at, {right: "RIGHT", wrong: "WRONG"})


async def ask(conn: Any, case: Case, one: Seeded, *, timed: bool) -> str | None:
    named = write_id(case)
    number = await store.pull_of_branch(
        conn,
        one.task,
        REPO,
        one.branch,
        at=one.at,
        others=False,
        timed=timed,
        open_only=True,
        head_repo=case.write.moved,
        head_repo_id=named,
        head_repo_kept=case.write_id == "kept" and named is not None,
    )
    return None if number is None else one.names[number]


def test_every_generated_case(rig: Rig) -> None:
    async def body(env: Any) -> None:
        ck = await ckit(env)
        start = ck.contexts.now() - timedelta(days=1)
        planned: list[tuple[Case, list[Seeded]]] = []
        inserts: list[tuple[Any, ...]] = []
        index = 0
        for case in cases():
            asked: list[Seeded] = []
            for seeding in SEEDINGS:
                made, one = seeded(case, seeding, index, start)
                inserts.extend(made)
                asked.append(one)
                index += 1
            planned.append((case, asked))
        async with ck.contexts.sessions.transaction() as conn, conn.cursor() as cur:
            await cur.executemany(INSERT, inserts)
        failed = []
        async with ck.contexts.sessions.transaction() as conn:
            for case, asked in planned:
                answers = [await ask(conn, case, one, timed=timed) for one in asked for timed in (False, True)]
                if broken := judged(case, answers):
                    failed.append((case, answers, broken))
        assert failed[:20] == []
        assert len(planned) == len(cases()) > 1500
        assert sum(stale(case) for case in cases()) > 0

    run(rig, body)


def test_a_repository_made_anew_under_its_name_never_outranks_the_equal_id(rig: Rig) -> None:
    """Rule (a) of Review 2 of #4448: the pull request of a fork deleted since (its creation names the old ID, the
    store does not know it closed) and a newer one of the fork made anew under the same name (the new ID). A write whose
    ID the cache kept from the old fork confirms the old one by its equal ID, and the new one, whose ID differs from it,
    never outranks that; with the old ID fresh from GitHub the new one counts for none. Alone, the new one takes the
    fork's write with the kept ID (finding 3 of Review 2 of #4448). A write to the repository itself, which is not made
    anew within the cache's minutes, never takes a row of another known ID, kept or fresh (Review 1 of #4454)."""

    async def body(env: Any) -> None:
        ck = await ckit(env)
        at = ck.contexts.now()
        found = {}
        async with ck.contexts.sessions.transaction() as conn:
            for moved in (FORK.named, REPO):
                task, alone = (str(uuid.uuid5(uuid.UUID(TASK), f"{name}/{moved}")) for name in ("anew", "alone"))
                branch = f"made/anew/{moved}"
                opened = Jsonb({"repo": REPO, "head": branch, "base": "develop"})
                creations = [
                    (task, 71, 5, at - timedelta(minutes=3)),
                    (task, 72, 6, at - timedelta(minutes=2)),
                    (alone, 73, 6, at - timedelta(minutes=2)),
                ]
                create = "github.create_pull_request"
                rows = []
                for owner, number, named, when in creations:
                    made = Jsonb({"number": number, "head_repo_id": named, **fork_of(moved)})
                    rows.append((session_id(1), owner, WG, ORG, create, opened, made, when))
                async with conn.cursor() as cur:
                    await cur.executemany(INSERT, rows)
                for owner, kept in ((task, True), (task, False), (alone, True), (alone, False)):
                    found[moved == REPO, owner == alone, kept] = await store.pull_of_branch(
                        conn,
                        owner,
                        REPO,
                        branch,
                        at=at,
                        others=False,
                        open_only=True,
                        head_repo=moved,
                        head_repo_id=5,
                        head_repo_kept=kept,
                    )
        assert found == {
            (False, False, True): 71,
            (False, False, False): 71,
            (False, True, True): 73,
            (False, True, False): None,
            (True, False, True): 71,
            (True, False, False): 71,
            (True, True, True): None,
            (True, True, False): None,
        }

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
    for others, timed, open_only in itertools.product((False, True), (False, True), (False, True)):
        found = asyncio.run(
            store.pull_of_branch(
                cast(Any, recording),
                TASK,
                REPO,
                "a/branch",
                at=datetime(2026, 12, 30, tzinfo=UTC),
                others=others,
                timed=timed,
                open_only=open_only,
                head_repo=FORK.named,
                head_repo_id=FORK.id,
                head_repo_kept=True,
            )
        )
        assert found is None
    assert len(recording.statements) == 8
    for statement in recording.statements:
        assert [kind for kind in ("github.push", "github.rebase", "github.commit") if kind in statement] == []
