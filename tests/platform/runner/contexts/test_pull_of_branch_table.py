"""The table of `agent_runner.contexts.store.pull_of_branch` (Review 2 of #4439): every kind of candidate row - a
creation, a read (by GitHub with the head's ID, or by the hub without it, its head commit placed by the task's own
writes or not), a merge preparation - with and without the IDs, open or known closed, for the pull request whose head
lies in the repository the write moved (`RIGHT`) and for one of the same branch name whose head lies in the other
(`WRONG`), alone and together in both orders, against every kind of write: a push to the repository itself, a push to
a fork and a rebase of a fork, with and without the write's own ID. Each combination is a branch and a pair of numbers
of its own in one store.

Judged for each: the answer is the one `expected` reads from the table, with and without `timed`; it never names
`WRONG` where its head is known to lie in the other repository, nor a pull request known closed at the write; and where
develop before #4403 named an open `RIGHT` (the task's newest candidate, whatever its repository), it names one too -
but exactly in the undecidable combination the docstring of `pull_of_branch` names (`undecidable`)."""

from __future__ import annotations

import itertools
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
KINDS = ("creation", "read", "merge_base")
TELLS = ("id", "placed", "nothing")
"""What a row tells of its head's repository: its ID (the write's own counts only where it names one too), a head
commit the task's own writes put on a repository (a read alone), or nothing."""
HERE, ELSEWHERE, UNPLACED_HERE, UNPLACED_ELSEWHERE = "a" * 40, "e" * 40, "c" * 40, "d" * 40
"""The head commits a read saw: the write's own head before it, a commit the task pushed to the other repository, and
two no write of the task names."""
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
    write_id: bool
    right: Row | None
    wrong: Row | None
    right_first: bool


def rows() -> list[Row | None]:
    found: list[Row | None] = [None]
    for kind, tells, closed in itertools.product(KINDS, TELLS, (False, True)):
        if kind != "read" and tells == "placed":
            continue  # only a read names a head commit
        found.append(Row(kind, tells, closed))
    return found


def cases() -> list[Case]:
    found = []
    for write, write_id, right, wrong, right_first in itertools.product(
        WRITES, (True, False), rows(), rows(), (True, False)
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
    if row.closed:
        return None
    if (row.tells == "id" and case.write_id) or row.kind == "creation" or row.tells == "placed":
        return 0 if here else None  # the IDs, a creation's head repository by name, a placed head commit
    return 1 if case.write == "push" else None  # by name: only for a write to the repository itself


def expected(case: Case) -> str | None:
    """`RIGHT`, `WRONG` or None by the table: the lowest rank, then the newest row."""
    ranked = []
    for name, row, newest in (("RIGHT", case.right, not case.right_first), ("WRONG", case.wrong, case.right_first)):
        found = None if row is None else rank(case, row, name == "RIGHT")
        if found is not None:
            ranked.append((found, 0 if newest or case.right is None or case.wrong is None else 1, name))
    return min(ranked)[2] if ranked else None


def known_other(case: Case) -> bool:
    """`WRONG`'s head is known to lie in the other repository: by the IDs, its creation or a placed read."""
    row = case.wrong
    if row is None:
        return False
    return (row.tells == "id" and case.write_id) or row.kind == "creation" or row.tells == "placed"


def before_4403(case: Case) -> str | None:
    """What develop named before #4403: the task's newest candidate, whatever its repository and state."""
    if case.right is None or case.wrong is None:
        return "RIGHT" if case.right is not None else "WRONG" if case.wrong is not None else None
    return "WRONG" if case.right_first else "RIGHT"


def undecidable(case: Case) -> bool:
    """The combination `store.pull_of_branch` names: a write to a fork whose open `RIGHT` is known only from a read
    or a merge preparation that tells nothing usable (no ID on both sides, no placed head commit) - it waits for more,
    never a link to a head that may lie in the repository the fork belongs to."""
    row = case.right
    if case.write == "push" or row is None or row.closed or row.kind == "creation":
        return False
    return row.tells == "nothing" or (row.tells == "id" and not case.write_id)


def write_rows(case: Case, branch: str, base: datetime, at: datetime) -> list[tuple[str, dict[str, Any], Any, Any]]:
    """Before every candidate a push of the task to the other repository (it places a read of `ELSEWHERE` there), and
    at `at` the write itself (its head before it, `before` or `old_sha`, places a read of `HERE`)."""
    head_id = {"head_repo_id": IDS[moved(case.write)]} if case.write_id else {}
    to_other = {"sha": ELSEWHERE, **({"fork": FORK} if case.write == "push" else {})}
    found: list[tuple[str, dict[str, Any], Any, Any]] = [
        ("github.push", {"repo": REPO, "branch": branch, "commit_sha": ELSEWHERE}, to_other, base)
    ]
    pushed = {"repo": REPO, "branch": branch, "commit_sha": "b" * 40}
    if case.write == "push":
        found.append(("github.push", pushed, {"sha": "b" * 40, "before": HERE, **head_id}, at))
    elif case.write == "fork push":
        found.append(("github.push", pushed, {"sha": "b" * 40, "before": HERE, "fork": FORK, **head_id}, at))
    else:
        rebased = {"upstream": REPO, "old_sha": HERE, "new_sha": "b" * 40, **head_id}
        found.append(("github.rebase", {"repo": FORK, "branch": branch, "onto": "develop"}, rebased, at))
    return found


def candidate(row: Row, case: Case, branch: str, number: int, *, here: bool) -> tuple[str, Any, Any]:
    """A row of the pull request `number`, whose head lies in the write's repository (`here`) or in the other."""
    head = moved(case.write) if here else other(case.write)
    named = {"head_repo_id": IDS[head]} if row.tells == "id" else {}
    if row.kind == "creation":
        made = {"number": number, **({"fork": FORK} if head == FORK else {}), **named}
        return "github.create_pull_request", {"repo": REPO, "head": branch, "base": "develop"}, made
    if row.kind == "read":
        placed, unplaced = (HERE, UNPLACED_HERE) if here else (ELSEWHERE, UNPLACED_ELSEWHERE)
        sha = placed if row.tells == "placed" else unplaced
        return (
            "github.get_pull_request",
            {"repo": REPO, "number": number},
            {"head": {"ref": branch, "sha": sha}, **named},
        )
    return "github.merge_base", {"repo": REPO, "number": number}, {"branch": branch, **named}


def seeded(
    case: Case, index: int, start: datetime
) -> tuple[list[tuple[Any, ...]], tuple[str, datetime, dict[int, str]]]:
    """The rows of one combination and what to ask of it: its branch, the write's time and the numbers' names."""
    branch, right, wrong = f"table/{index}", 100_000 + 2 * index, 100_001 + 2 * index
    base = start + timedelta(seconds=10 * index)
    at = base + timedelta(seconds=5)
    sid = session_id(1)
    before, write = write_rows(case, branch, base, at)
    inserts = [(sid, TASK, WG, ORG, before[0], Jsonb(before[1]), Jsonb(before[2]), before[3])]
    ordered = [(case.right, True, right), (case.wrong, False, wrong)]
    for step, (row, here, number) in enumerate(ordered if case.right_first else ordered[::-1], start=1):
        if row is None:
            continue
        kind, params, result = candidate(row, case, branch, number, here=here)
        made = base + timedelta(seconds=step)
        inserts.append((sid, TASK, WG, ORG, kind, Jsonb(params), Jsonb(result), made))
        if row.closed:  # known closed before the write (`store.OPEN_NOW`)
            closing = {"repo": REPO, "number": number, "state": "closed"}
            shut = made + timedelta(milliseconds=500)
            inserts.append((sid, TASK, WG, ORG, "github.update_issue", Jsonb(closing), Jsonb({}), shut))
    inserts.append((sid, TASK, WG, ORG, write[0], Jsonb(write[1]), Jsonb(write[2]), write[3]))
    return inserts, (branch, at, {right: "RIGHT", wrong: "WRONG"})


def judged(case: Case, found: dict[bool, str | None]) -> bool:
    """The invariants of the module docstring for one combination's answers, with and without `timed`."""
    closed = {name for name, row in (("RIGHT", case.right), ("WRONG", case.wrong)) if row is not None and row.closed}
    answer = found[False]
    checks = [found[False] == found[True] == expected(case), answer not in closed]
    checks.append(answer != "WRONG" or not known_other(case))
    if before_4403(case) == "RIGHT" and case.right is not None and not case.right.closed:
        checks.append((answer is None) == undecidable(case))
    return all(checks)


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
            for case, branch, at, names in planned:
                found: dict[bool, str | None] = {}
                for timed in (False, True):
                    number = await store.pull_of_branch(
                        conn,
                        TASK,
                        REPO,
                        branch,
                        at=at,
                        others=False,
                        timed=timed,
                        open_only=True,
                        head_repo=moved(case.write),
                        head_repo_id=IDS[moved(case.write)] if case.write_id else None,
                    )
                    found[timed] = None if number is None else names[number]
                if not judged(case, found):
                    failed.append((case, found, expected(case)))
        assert failed == []
        assert sum(undecidable(case) for case in cases()) > 0
        assert len(planned) == len(cases()) > 1000

    run(rig, body)
