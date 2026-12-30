"""The table of `agent_runner.contexts.store.pull_of_branch` (Review 2 of #4439, Review 1 of #4448): every kind of
candidate row - a creation, a read (by GitHub with the head's ID, or by the hub without it, its head commit made and
put, found, or put by a fast-forward by the task's own writes in one repository, held by both, or unknown), a merge
preparation - with and without the IDs, open or known closed, for the pull request whose head lies in the repository
the write moved (`RIGHT`) and for one of the same branch name whose head lies in the other (`WRONG`), alone and
together in both orders, against every kind of write: a push to the repository itself, a push to a fork and a rebase
of a fork, without the write's own ID, with one GitHub gave now and with one the response cache kept. Each combination
is a task and a branch of its own in one store.

Judged for each: the answer is the one `expected` reads from the table, with and without `timed`; never a pull request
known closed at the write; and, independent of `expected`, a write to a fork is never booked to the pull request whose
head lies in the repository itself, and a write to the repository itself to the one whose head lies in the fork only
where that one fits by the names alone (no creation, no fresh ID, no commit the task made there); and where develop
before #4403 named an open `RIGHT`, it names one too - but exactly in the undecidable combination the docstring of
`pull_of_branch` names (`undecidable`)."""

from __future__ import annotations

import itertools
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from psycopg.types.json import Jsonb

from agent_runner.contexts import store

from ..prompts.kit import run
from ..reconcile.rig import Rig
from ..sessions.kit import ORG, TASK, WG, session_id
from .kit import ckit

REPO = "Owner/Repo"
FORK = "member/fork"
IDS = {REPO: 1001, FORK: 3003}
WRITES = ("push", "fork push", "fork rebase")
WRITE_IDS = ("none", "fresh", "kept")
"""The write's own ID: none, one GitHub gave now (or confirmed with 304), or one the response cache kept."""
KINDS = ("creation", "read", "merge_base")
TELLS = ("id", "put", "found", "both_put", "both_found", "ff", "nothing")
"""What a row tells of its head's repository: its ID, or (a read alone) its head commit - made by the task and put on
its repository alone, found there alone by a write, made and put on both, found on both, put there by a fast-forward
without the task making it - or nothing."""
SHA = {
    ("put", True): "1" * 40,
    ("put", False): "2" * 40,
    ("found", True): "3" * 40,
    ("found", False): "4" * 40,
    ("ff", True): "5" * 40,
    ("ff", False): "6" * 40,
    ("both_put", True): "7" * 40,
    ("both_put", False): "7" * 40,
    ("both_found", True): "8" * 40,
    ("both_found", False): "8" * 40,
    ("nothing", True): "c" * 40,
    ("nothing", False): "d" * 40,
    ("id", True): "c" * 40,
    ("id", False): "d" * 40,
}
"""The head commit a read of a pull request whose head lies in the write's repository (True) or in the other saw."""
WRITTEN = "b" * 40
INSERT = (
    "INSERT INTO runner.operation (id, session_id, task_id, wg_id, org_id, type, state, params, result, created_at)"
    " VALUES (gen_random_uuid(), %s, %s, %s, %s, %s, 'succeeded', %s, %s, %s)"
)


@dataclass(frozen=True)
class Row:
    kind: str
    tells: str
    closed: bool


@dataclass(frozen=True)
class Case:
    write: str
    write_id: str
    right: Row | None
    wrong: Row | None
    right_first: bool


def rows() -> list[Row | None]:
    found: list[Row | None] = [None]
    for kind, tells, closed in itertools.product(KINDS, TELLS, (False, True)):
        if kind != "read" and tells not in ("id", "nothing"):
            continue  # only a read names a head commit
        if closed and tells not in ("id", "nothing"):
            continue  # known closed decides alone, whatever the head commit
        found.append(Row(kind, tells, closed))
    return found


def cases() -> list[Case]:
    found = []
    for write, write_id, right, wrong, right_first in itertools.product(
        WRITES, WRITE_IDS, rows(), rows(), (True, False)
    ):
        if (right is None or wrong is None) and not right_first:
            continue  # a single row has one order
        found.append(Case(write, write_id, right, wrong, right_first))
    return found


def moved(write: str) -> str:
    return REPO if write == "push" else FORK


def other(write: str) -> str:
    return FORK if write == "push" else REPO


def rank(case: Case, row: Row, here: bool) -> int | None:
    """The table of `store.pull_of_branch` for `row`, whose head lies in the write's repository (`here`) or in the
    other: 0 confirmed, 1 by name, None never."""
    own = case.write == "push"
    by_id = row.tells == "id" and case.write_id != "none"
    if row.closed or (by_id and not here and case.write_id == "fresh"):
        return None  # different IDs exclude only where GitHub gave the write's now
    if (by_id and here) or row.kind == "creation" or (row.kind == "read" and row.tells == "put"):
        return 0 if here else None  # equal IDs (kept or not), a creation's head repository, a commit made there alone
    if row.kind == "merge_base" or row.tells in ("id", "nothing", "both_put", "both_found"):
        return 1 if own else None  # by name: only for a write to the repository itself
    return (0 if here else 1) if own else None  # found or fast-forwarded: confirms `repo` alone, excludes nothing


def expected(case: Case) -> str | None:
    """`RIGHT`, `WRONG` or None by the table: the lowest rank, then the newest row."""
    ranked = []
    for name, row, newest in (("RIGHT", case.right, not case.right_first), ("WRONG", case.wrong, case.right_first)):
        found = None if row is None else rank(case, row, name == "RIGHT")
        if found is not None:
            ranked.append((found, 0 if newest or case.right is None or case.wrong is None else 1, name))
    return min(ranked)[2] if ranked else None


def wrong_by_name(case: Case) -> bool:
    """`WRONG` fits a write to the repository itself by the names alone: no creation, no ID GitHub gave now on both
    sides, no head commit the task made and put on the fork alone."""
    row = case.wrong
    if row is None or row.kind == "creation" or row.tells == "put":
        return False
    return not (row.tells == "id" and case.write_id == "fresh")


def before_4403(case: Case) -> str | None:
    """What develop named before #4403: the task's newest candidate, whatever its repository and state."""
    if case.right is None or case.wrong is None:
        return "RIGHT" if case.right is not None else "WRONG" if case.wrong is not None else None
    return "WRONG" if case.right_first else "RIGHT"


def undecidable(case: Case) -> bool:
    """The combination `store.pull_of_branch` names: a write to a fork whose open `RIGHT` is known only from a read
    or a merge preparation that tells nothing usable (no ID on both sides, no commit the task made and put on the fork
    alone) - it waits for more, never a link to a head that may lie in the repository the fork belongs to."""
    row = case.right
    if case.write == "push" or row is None or row.closed or row.kind == "creation":
        return False
    return not ((row.tells == "id" and case.write_id != "none") or row.tells == "put")


def push(branch: str, to: str, sha: str, before: str | None, at: datetime) -> tuple[str, Any, Any, Any]:
    fork = {"fork": FORK} if to == FORK else {}
    found = {"sha": sha, **fork, **({"before": before} if before else {})}
    return "github.push", {"repo": REPO, "branch": branch, "commit_sha": sha}, found, at


def commit(branch: str, sha: str, at: datetime) -> tuple[str, Any, Any, Any]:
    return "github.commit", {"repo": REPO, "branch": branch, "message": "m"}, {"commit_sha": sha}, at


def write_rows(case: Case, branch: str, base: datetime, at: datetime) -> list[tuple[str, Any, Any, Any]]:
    """Before every candidate the task's commits and pushes that make, put and find the head commits of `SHA` in the
    write's repository and the other, and at `at` the write itself (its own commit made, its head before it found)."""
    here, there = moved(case.write), other(case.write)
    found = [
        commit(branch, SHA["put", True], base),
        commit(branch, SHA["put", False], base),
        commit(branch, SHA["both_put", True], base),
        push(branch, here, SHA["put", True], SHA["found", True], base),
        push(branch, there, SHA["put", False], SHA["found", False], base),
        push(branch, here, SHA["both_put", True], SHA["both_found", True], base),
        push(branch, there, SHA["both_put", True], SHA["both_found", True], base),
        push(branch, here, SHA["ff", True], None, base),
        push(branch, there, SHA["ff", False], None, base),
        commit(branch, WRITTEN, at - timedelta(milliseconds=100)),
    ]
    head_id: dict[str, Any] = {} if case.write_id == "none" else {"head_repo_id": IDS[here]}
    if case.write_id == "kept":
        head_id["head_repo_id_kept"] = True
    if case.write == "fork rebase":
        rebased = {"upstream": REPO, "old_sha": SHA["found", True], "new_sha": WRITTEN, "commits": 1, **head_id}
        found.append(("github.rebase", {"repo": FORK, "branch": branch, "onto": "develop"}, rebased, at))
    else:
        kind, params, result, _ = push(branch, here, WRITTEN, SHA["found", True], at)
        found.append((kind, params, {**result, **head_id}, at))
    return found


def candidate(row: Row, case: Case, branch: str, number: int, *, here: bool) -> tuple[str, Any, Any]:
    """A row of the pull request `number`, whose head lies in the write's repository (`here`) or in the other."""
    head = moved(case.write) if here else other(case.write)
    named = {"head_repo_id": IDS[head]} if row.tells == "id" else {}
    if row.kind == "creation":
        made = {"number": number, **({"fork": FORK} if head == FORK else {}), **named}
        return "github.create_pull_request", {"repo": REPO, "head": branch, "base": "develop"}, made
    if row.kind == "read":
        result = {"head": {"ref": branch, "sha": SHA[row.tells, here]}, **named}
        return "github.get_pull_request", {"repo": REPO, "number": number}, result
    return "github.merge_base", {"repo": REPO, "number": number}, {"branch": branch, **named}


def seeded(
    case: Case, index: int, start: datetime
) -> tuple[list[tuple[Any, ...]], tuple[str, str, datetime, dict[int, str]]]:
    """The rows of one combination and what to ask of it: its task, its branch, the write's time and the numbers'
    names. A task of its own per combination keeps every probe of `operation_task` short."""
    task = str(uuid.uuid5(uuid.UUID(TASK), f"table/{index}"))
    branch, right, wrong = f"table/{index}", 100_000 + 2 * index, 100_001 + 2 * index
    base = start + timedelta(seconds=10 * index)
    at = base + timedelta(seconds=5)
    sid = session_id(1)
    *before, write = write_rows(case, branch, base, at)
    inserts = [(sid, task, WG, ORG, kind, Jsonb(params), Jsonb(result), made) for kind, params, result, made in before]
    ordered = [(case.right, True, right), (case.wrong, False, wrong)]
    for step, (row, here, number) in enumerate(ordered if case.right_first else ordered[::-1], start=1):
        if row is None:
            continue
        kind, params, result = candidate(row, case, branch, number, here=here)
        made = base + timedelta(seconds=step)
        inserts.append((sid, task, WG, ORG, kind, Jsonb(params), Jsonb(result), made))
        if row.closed:  # known closed before the write (`store.OPEN_NOW`)
            closing = {"repo": REPO, "number": number, "state": "closed"}
            shut = made + timedelta(milliseconds=500)
            inserts.append((sid, task, WG, ORG, "github.update_issue", Jsonb(closing), Jsonb({}), shut))
    inserts.append((sid, task, WG, ORG, write[0], Jsonb(write[1]), Jsonb(write[2]), write[3]))
    return inserts, (task, branch, at, {right: "RIGHT", wrong: "WRONG"})


def judged(case: Case, found: dict[bool, str | None]) -> bool:
    """The invariants of the module docstring for one combination's answers, with and without `timed`."""
    closed = {name for name, row in (("RIGHT", case.right), ("WRONG", case.wrong)) if row is not None and row.closed}
    answer = found[False]
    checks = [found[False] == found[True] == expected(case), answer not in closed]
    if case.write != "push":
        checks.append(answer != "WRONG")  # a fork's write never goes to the pull request whose head lies upstream
    else:
        checks.append(answer != "WRONG" or wrong_by_name(case))  # nor the reverse, but by the names alone
    if before_4403(case) == "RIGHT" and case.right is not None and not case.right.closed:
        checks.append((answer is None) == undecidable(case))
    return all(checks)


async def ask(conn: Any, task: str, branch: str, at: datetime, case: Case, *, timed: bool) -> int | None:
    return await store.pull_of_branch(
        conn,
        task,
        REPO,
        branch,
        at=at,
        others=False,
        timed=timed,
        open_only=True,
        head_repo=moved(case.write),
        head_repo_id=None if case.write_id == "none" else IDS[moved(case.write)],
        head_repo_kept=case.write_id == "kept",
    )


def test_every_combination_of_the_table(rig: Rig) -> None:
    async def body(env: Any) -> None:
        ck = await ckit(env)
        start = ck.contexts.now() - timedelta(days=1)
        planned = []
        inserts: list[tuple[Any, ...]] = []
        for index, case in enumerate(cases()):
            made, asked = seeded(case, index, start)
            inserts.extend(made)
            planned.append((case, *asked))
        async with ck.contexts.sessions.transaction() as conn, conn.cursor() as cur:
            await cur.executemany(INSERT, inserts)
        failed = []
        async with ck.contexts.sessions.transaction() as conn:
            for case, task, branch, at, names in planned:
                found: dict[bool, str | None] = {}
                for timed in (False, True):
                    number = await ask(conn, task, branch, at, case, timed=timed)
                    found[timed] = None if number is None else names[number]
                if not judged(case, found):
                    failed.append((case, found, expected(case)))
        assert failed[:20] == []
        assert sum(undecidable(case) for case in cases()) > 0
        assert len(planned) == len(cases()) > 5000

    run(rig, body)


def test_a_repository_made_anew_under_its_name_takes_the_write_with_a_kept_id(rig: Rig) -> None:
    """Review 1 of #4448, finding 2: the pull request of a repository deleted since (its creation names the old ID,
    GitHub has closed it, the store does not know) and a newer one of the repository made anew under the same name
    (the new ID): a write whose ID the cache kept from the old repository is confirmed for both - the old by its ID,
    the new by its name - and the newer takes it; with the old ID fresh from GitHub, the old one alone."""

    async def body(env: Any) -> None:
        ck = await ckit(env)
        task, branch = str(uuid.uuid5(uuid.UUID(TASK), "made-anew")), "made/anew"
        at = ck.contexts.now()
        sid = session_id(1)
        opened = {"repo": REPO, "head": branch, "base": "develop"}
        creations = [
            ("github.create_pull_request", opened, {"number": 71, "head_repo_id": 5}, at - timedelta(minutes=3)),
            ("github.create_pull_request", opened, {"number": 72, "head_repo_id": 6}, at - timedelta(minutes=2)),
        ]
        async with ck.contexts.sessions.transaction() as conn:
            async with conn.cursor() as cur:
                await cur.executemany(
                    INSERT, [(sid, task, WG, ORG, kind, Jsonb(p), Jsonb(r), made) for kind, p, r, made in creations]
                )
            found = {}
            for kept in (True, False):
                found[kept] = await store.pull_of_branch(
                    conn,
                    task,
                    REPO,
                    branch,
                    at=at,
                    others=False,
                    open_only=True,
                    head_repo=REPO,
                    head_repo_id=5,
                    head_repo_kept=kept,
                )
        assert found == {True: 72, False: 71}

    run(rig, body)
