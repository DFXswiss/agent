"""The pull request of a reused branch outside the core repositories (`agent_runner.contexts.store.pull_of_branch` with
`open_only`, #2439) stays within the statement budget of 100 ms at a representative volume of this device's
`runner.operation` (the bound of ADR-1191 for every statement).

Volume: `ROWS` succeeded operations of other tasks and of the measured task over `REPOS` repositories (the measured one
among them) and the pull request numbers 1 to `NUMBERS`, each number in one repository, every repository with every
type - `github.update_issue`, `github.get_pull_request`, `github.get_issue` and `github.create_pull_request` that
observe a state, and other operations beside them.
Then the measured branch: the task opened #9001 on it, read it `READS` times (`github.get_pull_request` of its head,
one in ten by another task, `github.update_issue` without `state` beside them; the oldest `STATED` reads with `state`,
the newer ones without it, as rows written before the plain result kept it), closed it and opened #9002 on the branch.
So the probe of the reads of #9001 walks every newer read without `state`, and #9001 is a candidate of two thirds of
the `READS` rows.

Measured, `ROUNDS` times each: the statement of `pull_of_branch` with `open_only` that names #9002, the task's newest
and open one, and the one with `others`, whose only candidate is the closed #9001 and which therefore names none, each
call at most `BOUND_MS`. The plan of both reads the newest observation of a candidate number by the two indexes of
runner migration `20261224091000_operation_pull_state`, for the four operation types above, and by the second one the
creation whose outcome counts. Not judged is how it finds the candidates and how it reads that outcome itself
(`runner.pr_outcome`, empty here). The test marked `timing` holds the bound. The test of every run (ADR-3753) judges
the same answers and plans on the smaller volume `PLANNED`, no time."""

from __future__ import annotations

import re
import sys
import time
from datetime import datetime, timedelta
from typing import Any, cast

import pytest

from agent_runner.contexts import store

from ..prompts.kit import run
from ..reconcile.rig import Rig
from ..sessions.kit import ORG, TASK, WG, session_id
from .kit import ckit
from .test_involvement import CREATE, OTHER_TASK, REPO, UP, op, pull

ROWS = 100_000
REPOS = 20
NUMBERS = 2_000
READS = 900
STATED = 300
ROUNDS = 20
PLANNED = {"ROWS": 20_000, "NUMBERS": 400, "READS": 180, "STATED": 60, "ROUNDS": 1}
"""The volume of the test of every run, whose plans must meet the same conditions (`_newest_by_number`)."""
BOUND_MS = 100.0
BRANCH = "measured/reused"
SEED = (
    "INSERT INTO runner.operation (id, session_id, task_id, wg_id, org_id, type, state, params, result, created_at)"
    " SELECT gen_random_uuid(), %(session)s::uuid, (CASE WHEN mod(i, 7) = 0 THEN %(task)s ELSE %(other)s END)::uuid,"
    " %(wg)s::uuid, %(org)s::uuid, (ARRAY['github.update_issue', 'github.get_pull_request', 'github.get_issue',"
    " 'github.create_pull_request', 'github.push', 'github.comment'])[1 + mod(i / %(repos)s, 6)], 'succeeded',"
    " jsonb_build_object('repo', CASE WHEN mod(i, %(repos)s) = 0 THEN %(repo)s::text"
    " ELSE 'Owner/Seed' || mod(i, %(repos)s) END, 'number', number,"
    " 'state', CASE WHEN mod(i, 3) = 0 THEN 'closed' ELSE 'open' END,"
    " 'head', 'seed/' || number, 'branch', 'seed/' || number),"
    " jsonb_build_object('number', number, 'state', CASE WHEN mod(i, 5) = 0 THEN 'closed' ELSE 'open' END,"
    " 'pull_request', true, 'head', jsonb_build_object('ref', 'seed/' || number), 'head_repo_id', %(head)s::bigint),"
    " %(start)s::timestamptz + make_interval(secs => i)"
    " FROM (SELECT i, 1 + mod(i, %(numbers)s) AS number FROM generate_series(1, %(rows)s) AS i) numbered"
)
"""The volume (module docstring), older than every measured operation: the type follows `i / REPOS`, so every
repository (`mod(i, REPOS)`) gets every type. Numbers start at 1, as those of GitHub do."""
MEASURED = (
    "INSERT INTO runner.operation (id, session_id, task_id, wg_id, org_id, type, state, params, result, created_at)"
    " SELECT gen_random_uuid(), %(session)s::uuid, (CASE WHEN mod(i, 10) = 0 THEN %(other)s ELSE %(task)s END)::uuid,"
    " %(wg)s::uuid, %(org)s::uuid,"
    " CASE WHEN mod(i, 3) = 0 THEN 'github.update_issue' ELSE 'github.get_pull_request' END, 'succeeded',"
    " jsonb_build_object('repo', %(repo)s::text, 'number', %(number)s::int, 'title', 'measured'),"
    " jsonb_strip_nulls(jsonb_build_object('number', %(number)s::int, 'head_repo_id', %(head)s::bigint,"
    " 'head', jsonb_build_object('ref', %(branch)s::text), 'state', CASE WHEN i <= %(stated)s THEN 'open' END)),"
    " %(start)s::timestamptz + make_interval(secs => i) FROM generate_series(1, %(reads)s) AS i"
)
"""The reads of the closed candidate on the measured branch (module docstring), oldest with `state`, newest without."""
NEWEST = {
    "operation_pull_state": ("(type = ", "((params ->> 'number'::text) = (found.number)::text)", "(created_at <= "),
    "operation_pull_created": ("((result ->> 'number'::text) = (found.number)::text)", "(created_at <= "),
}
"""The indexes of the newest observations, each with the conditions of one candidate number beside its repository."""


class Explaining:
    """A connection that keeps the plan of every statement before it runs it."""

    def __init__(self, conn: Any) -> None:
        self.conn = conn
        self.plans: list[str] = []

    async def execute(self, query: str, params: Any = None) -> Any:
        plan = await (await self.conn.execute("EXPLAIN " + query, params)).fetchall()
        self.plans.append("\n".join(str(row[0]) for row in plan))
        return await self.conn.execute(query, params)


async def seed(ck: Any, now: datetime) -> None:
    """The volume, then the measured branch: #9001 opened, read `READS` times, closed, and #9002 opened."""
    seeded = {
        "session": session_id(1),
        "task": TASK,
        "other": OTHER_TASK,
        "wg": WG,
        "org": ORG,
        "repo": REPO,
        "head": UP,
    }
    start = now - timedelta(seconds=ROWS + 7200)
    async with ck.contexts.sessions.transaction() as conn:
        await conn.execute(SEED, {**seeded, "repos": REPOS, "numbers": NUMBERS, "start": start, "rows": ROWS})
    await op(ck, CREATE, {"repo": REPO, "head": BRANCH}, {"number": 9001}, age=timedelta(minutes=50))
    measured = {"number": 9001, "branch": BRANCH, "stated": STATED, "reads": READS}
    async with ck.contexts.sessions.transaction() as conn:
        await conn.execute(MEASURED, {**seeded, **measured, "start": now - timedelta(minutes=45)})
        await conn.execute("ANALYZE runner.operation")
    await op(ck, "github.update_issue", pull(9001, state="closed"), age=timedelta(minutes=5))
    await op(ck, CREATE, {"repo": REPO, "head": BRANCH}, {"number": 9002})


async def measure(ck: Any, now: datetime, *, others: bool) -> tuple[int | None, list[float]]:
    """`ROUNDS` calls of `pull_of_branch` with `open_only` (for the measured task, or with `others`), each in ms."""
    took: list[float] = []
    found: set[int | None] = set()
    for _round in range(ROUNDS):
        async with ck.contexts.sessions.transaction() as conn:
            began = time.perf_counter()
            found.add(
                await store.pull_of_branch(
                    conn,
                    TASK,
                    REPO,
                    BRANCH,
                    at=now,
                    others=others,
                    timed=not others,
                    open_only=True,
                    head_repo=REPO,
                    head_repo_id=UP,
                )
            )
            took.append((time.perf_counter() - began) * 1000)
    (number,) = found
    return number, took


def _newest_by_number(plan: str) -> None:
    """The newest observation of a candidate, one read for each of the four operation types that observe a state: each
    walks its index backward from the instant asked for, entered by the candidate's repository and number
    (`Index Cond`), not by the repository alone, which reads every operation of it. The fifth observation, the outcome
    merged or closed, looks up the creation of the candidate (`o` in `store.OBSERVED`) by a forward scan, entered by
    repository and number: its time is the outcome's, no column of the index."""
    lines = plan.splitlines()
    found, outcomes = [], 0
    for number, line in enumerate(lines[:-1]):
        backward = re.search(r"Index Scan Backward using (\w+) on ", line)
        forward = re.search(r"Index Scan using operation_pull_created on operation o(?:_\d+)? ", line)
        if backward is None and forward is None:
            continue
        key = lines[number + 1]
        assert key.strip().startswith("Index Cond: "), plan
        assert "(lower((params ->> 'repo'::text)) = " in key, plan
        if backward is not None:
            found.append(backward[1])
            assert [condition for condition in NEWEST[backward[1]] if condition not in key] == [], plan
        else:
            outcomes += 1
            assert NEWEST["operation_pull_created"][0] in key, plan
    assert sorted(found) == ["operation_pull_created", *["operation_pull_state"] * 3], plan
    assert outcomes == 1, plan


async def plans(ck: Any, now: datetime) -> list[str]:
    """The plans of both measured calls."""
    async with ck.contexts.sessions.transaction() as conn:
        explaining = Explaining(conn)
        for others in (False, True):
            await store.pull_of_branch(
                cast(Any, explaining),
                TASK,
                REPO,
                BRANCH,
                at=now,
                others=others,
                timed=not others,
                open_only=True,
                head_repo=REPO,
                head_repo_id=UP,
            )
    return explaining.plans


def _found(rig: Rig) -> dict[str, list[float]]:
    """The measured branch's pull request by the task's own operations and by those of other tasks, judged by the
    answers and the plans; the ms of every call of both."""
    times: dict[str, list[float]] = {}

    async def body(env: Any) -> None:
        ck = await ckit(env)
        now = ck.contexts.now()
        await seed(ck, now)
        own, times["own"] = await measure(ck, now, others=False)
        assert own == 9002
        other, times["others"] = await measure(ck, now, others=True)
        assert other is None
        found = await plans(ck, now)
        assert len(found) == 2
        for plan in found:
            _newest_by_number(plan)

    run(rig, body)
    return times


def test_the_pull_request_of_a_reused_branch_is_the_open_one_and_read_by_its_indexes(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    for name, small in PLANNED.items():
        monkeypatch.setattr(sys.modules[__name__], name, small)
    _found(rig)


@pytest.mark.timing
def test_the_pull_request_of_a_reused_branch_stays_within_the_statement_budget(rig: Rig) -> None:
    times = _found(rig)
    print(f"pull_of_branch open_only: {ROUNDS} calls each, slowest {max(times['own']):.1f} ms")
    print(f"pull_of_branch others, open_only: slowest {max(times['others']):.1f} ms")
    assert max(times["own"]) <= BOUND_MS, times["own"]
    assert max(times["others"]) <= BOUND_MS, times["others"]
