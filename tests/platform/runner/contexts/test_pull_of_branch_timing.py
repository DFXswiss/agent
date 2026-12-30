"""The pull request of a reused branch (`agent_runner.contexts.store.pull_of_branch`, #2439; since Review 1 of #4461 two
statements and a judgement of every candidate with all the device knows of it) stays within the statement budget of
100 ms at a long history of this device's `runner.operation` (the bound of ADR-1191 for every statement).

Volume: `ROWS` succeeded operations of other tasks and of the measured task over `REPOS` repositories (the measured one
among them) and the pull request numbers 1 to `NUMBERS`, each number in one repository, every repository with every
type - `github.update_issue`, `github.get_pull_request`, `github.get_issue`, `github.create_pull_request` and
`github.merge_base` (one in seven: several thousand merge preparations) that name a pull request, and other operations
beside them. Then the measured branch: `CANDIDATES` open pull requests of it (#9001 onward), each opened by the task,
read twice and prepared for its merge once - the merge preparation of every tenth by another task -, and #9000, opened
on it earlier and closed. Then the concentration of Review 2 of #4461: `CONCENTRATED` reads of ONE pull request of the
measured branch, the task's newest candidate, half of them without the ID of its head's repository.

Measured, `ROUNDS` times each: the call of `pull_of_branch` of the task, which names its newest pull request, and the
one with `others`, which names the newest one another task prepared; every statement of each at most `BOUND_MS`. The
plan of every statement reads `runner.operation` by index alone (no `Seq Scan` of it): the candidates by the index
`operation_pull_named` of runner migration `20261230131500_operation_pull_seen`, their rows by
`operation_pull_created` (migration `20261224091000_operation_pull_state`) and `operation_pull_seen`, the concentrated
number as its classes and stretches of time by `operation_pull_seen`. The test marked `timing` holds the bound, in a
measuring run of the response times
(`-p response_times_recorder`). The test of every run (ADR-3753) judges the same answers and plans on the smaller
volume `PLANNED`, no time."""

from __future__ import annotations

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
from .test_involvement import OTHER_TASK, REPO, UP

ROWS = 200_000
REPOS = 20
NUMBERS = 2_000
CANDIDATES = 300
CONCENTRATED = 200_000
ROUNDS = 20
PLANNED = {"ROWS": 20_000, "NUMBERS": 400, "CANDIDATES": 60, "CONCENTRATED": 2_000, "ROUNDS": 1}
"""The volume of the test of every run, whose plans must meet the same conditions (`_by_index`)."""
BOUND_MS = 100.0
BRANCH = "measured/reused"
SEED = (
    "INSERT INTO runner.operation (id, session_id, task_id, wg_id, org_id, type, state, params, result, created_at)"
    " SELECT gen_random_uuid(), %(session)s::uuid, (CASE WHEN mod(i, 7) = 0 THEN %(task)s ELSE %(other)s END)::uuid,"
    " %(wg)s::uuid, %(org)s::uuid, (ARRAY['github.update_issue', 'github.get_pull_request', 'github.get_issue',"
    " 'github.create_pull_request', 'github.merge_base', 'github.push', 'github.comment'])[1 + mod(i / %(repos)s, 7)],"
    " 'succeeded', jsonb_build_object('repo', CASE WHEN mod(i, %(repos)s) = 0 THEN %(repo)s::text"
    " ELSE 'Owner/Seed' || mod(i, %(repos)s) END, 'number', number,"
    " 'state', CASE WHEN mod(i, 3) = 0 THEN 'closed' ELSE 'open' END,"
    " 'head', 'seed/' || number, 'branch', 'seed/' || number),"
    " jsonb_build_object('number', number, 'state', CASE WHEN mod(i, 5) = 0 THEN 'closed' ELSE 'open' END,"
    " 'pull_request', true, 'head', jsonb_build_object('ref', 'seed/' || number), 'branch', 'seed/' || number,"
    " 'head_repo_id', %(head)s::bigint),"
    " %(start)s::timestamptz + make_interval(secs => i)"
    " FROM (SELECT i, 1 + mod(i, %(numbers)s) AS number FROM generate_series(1, %(rows)s) AS i) numbered"
)
"""The volume (module docstring), older than every measured operation: the type follows `i / REPOS`, so every
repository (`mod(i, REPOS)`) gets every type. Numbers start at 1, as those of GitHub do."""
MEASURED = (
    "INSERT INTO runner.operation (id, session_id, task_id, wg_id, org_id, type, state, params, result, created_at)"
    " SELECT gen_random_uuid(), %(session)s::uuid,"
    " (CASE WHEN kind = 3 AND mod(n, 10) = 0 THEN %(other)s ELSE %(task)s END)::uuid, %(wg)s::uuid, %(org)s::uuid,"
    " (ARRAY['github.create_pull_request', 'github.get_pull_request', 'github.get_pull_request',"
    " 'github.merge_base'])[kind + 1], 'succeeded',"
    " CASE WHEN kind = 0 THEN jsonb_build_object('repo', %(repo)s::text, 'head', %(branch)s::text, 'base', 'develop')"
    " ELSE jsonb_build_object('repo', %(repo)s::text, 'number', 9000 + n) END,"
    " CASE WHEN kind = 0 THEN jsonb_build_object('number', 9000 + n, 'id', 70000 + n, 'head_repo_id', %(head)s::bigint)"
    " WHEN kind = 3 THEN jsonb_build_object('branch', %(branch)s::text, 'up_to_date', false,"
    " 'head_repo_id', %(head)s::bigint)"
    " ELSE jsonb_build_object('head', jsonb_build_object('ref', %(branch)s::text), 'state', 'open',"
    " 'head_repo_id', %(head)s::bigint) END,"
    " %(start)s::timestamptz + make_interval(secs => n * 4 + kind)"
    " FROM generate_series(1, %(candidates)s) AS n, generate_series(0, 3) AS kind"
)
"""The open candidates of the measured branch (module docstring), one after the other: each opened, read twice and
prepared for its merge."""
CONCENTRATE = (
    "INSERT INTO runner.operation (id, session_id, task_id, wg_id, org_id, type, state, params, result, created_at)"
    " SELECT gen_random_uuid(), %(session)s::uuid, %(task)s::uuid, %(wg)s::uuid, %(org)s::uuid,"
    " 'github.get_pull_request', 'succeeded', jsonb_build_object('repo', %(repo)s::text, 'number', %(number)s::int),"
    " jsonb_build_object('head', jsonb_build_object('ref', %(branch)s::text), 'state', 'open',"
    " 'head_repo_id', CASE WHEN mod(i, 2) = 0 THEN %(head)s::bigint END),"
    " %(start)s::timestamptz + make_interval(secs => i * 0.002)"
    " FROM generate_series(1, %(concentrated)s) AS i"
)
"""Review 2 of #4461: `CONCENTRATED` reads of ONE pull request of the measured branch, the task's newest candidate,
after its opening and before the measured moment; every second one without the ID of its head's repository, so both
reads of the classes run (`store._reduced`)."""
INDEXES = ("operation_pull_named", "operation_pull_created", "operation_pull_seen")


class Explaining:
    """A connection that keeps the plan of every statement before it runs it, and the ms each took."""

    def __init__(self, conn: Any, *, explain: bool) -> None:
        self.conn = conn
        self.explain = explain
        self.plans: list[str] = []
        self.took: list[float] = []

    async def execute(self, query: str, params: Any = None) -> Any:
        if self.explain:
            plan = await (await self.conn.execute("EXPLAIN " + query, params)).fetchall()
            self.plans.append("\n".join(str(row[0]) for row in plan))
        began = time.perf_counter()
        cur = await self.conn.execute(query, params)
        self.took.append((time.perf_counter() - began) * 1000)
        return cur


async def seed(ck: Any, now: datetime) -> None:
    """The volume, then the measured branch: #9000 opened and closed, then the open candidates."""
    seeded = {
        "session": session_id(1),
        "task": TASK,
        "other": OTHER_TASK,
        "wg": WG,
        "org": ORG,
        "repo": REPO,
        "head": UP,
    }
    start = now - timedelta(seconds=ROWS + 4 * CANDIDATES + 7200)
    async with ck.contexts.sessions.transaction() as conn:
        await conn.execute(SEED, {**seeded, "repos": REPOS, "numbers": NUMBERS, "start": start, "rows": ROWS})
        closed = now - timedelta(seconds=4 * CANDIDATES + 3600)
        await conn.execute(
            "INSERT INTO runner.operation (id, session_id, task_id, wg_id, org_id, type, state, params, result,"
            " created_at) VALUES (gen_random_uuid(), %(session)s, %(task)s, %(wg)s, %(org)s,"
            " 'github.create_pull_request', 'succeeded', jsonb_build_object('repo', %(repo)s::text, 'head',"
            " %(branch)s::text), jsonb_build_object('number', 9000, 'head_repo_id', %(head)s::bigint), %(at)s),"
            " (gen_random_uuid(), %(session)s, %(task)s, %(wg)s, %(org)s, 'github.update_issue', 'succeeded',"
            " jsonb_build_object('repo', %(repo)s::text, 'number', 9000, 'state', 'closed'), '{}'::jsonb,"
            " %(at)s + interval '1 minute')",
            {**seeded, "branch": BRANCH, "at": closed},
        )
        measured = {"branch": BRANCH, "candidates": CANDIDATES, "start": now - timedelta(seconds=4 * CANDIDATES + 600)}
        await conn.execute(MEASURED, {**seeded, **measured})
        concentrated = {
            "branch": BRANCH,
            "number": 9000 + CANDIDATES,
            "concentrated": CONCENTRATED,
            "start": now - timedelta(seconds=500),
        }
        await conn.execute(CONCENTRATE, {**seeded, **concentrated})
        await conn.execute("ANALYZE runner.operation")


async def measure(ck: Any, now: datetime, *, others: bool, explain: bool = False) -> tuple[set[int | None], Explaining]:
    """`ROUNDS` calls of `pull_of_branch` (for the measured task, or with `others`), every statement timed."""
    found: set[int | None] = set()
    explaining: Explaining | None = None
    for _round in range(ROUNDS):
        async with ck.contexts.sessions.transaction() as conn:
            current = Explaining(conn, explain=explain)
            found.add(
                await store.pull_of_branch(
                    cast(Any, current), TASK, REPO, BRANCH, at=now, others=others, head_repo=REPO, head_repo_id=UP
                )
            )
            if explaining is None:
                explaining = current
            else:
                explaining.took.extend(current.took)
    assert explaining is not None
    return found, explaining


def _by_index(plans: list[str]) -> None:
    """Every statement reads `runner.operation` by index alone, never a `Seq Scan` of it: the candidates by
    `operation_pull_named`, their rows by `operation_pull_created` and `operation_pull_seen`, and the concentrated
    number (more than `store.ENOUGH` rows) as its classes and stretches by `operation_pull_seen` (three statements)."""
    assert len(plans) == 5, plans
    for plan in plans:
        assert "Seq Scan on operation" not in plan, plan
    assert INDEXES[0] in plans[0], plans[0]
    for index in INDEXES[1:]:
        assert index in plans[1], plans[1]
    for plan in plans[2:]:
        assert INDEXES[2] in plan, plan


def _found(rig: Rig) -> dict[str, list[float]]:
    """The measured branch's pull request by the task's own operations and by those of other tasks, judged by the
    answers and the plans; the ms of every statement of both."""
    times: dict[str, list[float]] = {}

    async def body(env: Any) -> None:
        ck = await ckit(env)
        now = ck.contexts.now()
        await seed(ck, now)
        newest_other = 9000 + max(n for n in range(1, CANDIDATES + 1) if n % 10 == 0)
        for others, expected in ((False, 9000 + CANDIDATES), (True, newest_other)):
            found, timed = await measure(ck, now, others=others)
            print(f"pull_of_branch others={others}: {len(timed.took)} statements, slowest {max(timed.took):.1f} ms")
            assert found == {expected}, found
            times["others" if others else "own"] = timed.took
            _found_plans, explained = await measure(ck, now, others=others, explain=True)
            _by_index(explained.plans[:5])

    run(rig, body)
    return times


def test_the_pull_request_of_a_reused_branch_is_read_by_its_indexes(rig: Rig, monkeypatch: pytest.MonkeyPatch) -> None:
    for name, small in PLANNED.items():
        monkeypatch.setattr(sys.modules[__name__], name, small)
    _found(rig)


@pytest.mark.timing
def test_the_pull_request_of_a_reused_branch_stays_within_the_statement_budget(rig: Rig) -> None:
    times = _found(rig)
    print(f"pull_of_branch volume: {ROWS} rows, {CANDIDATES} candidates, {CONCENTRATED} reads of one pull request")
    print(f"pull_of_branch: {ROUNDS} calls each, {len(times['own'])} statements, slowest {max(times['own']):.1f} ms")
    print(f"pull_of_branch others: {len(times['others'])} statements, slowest {max(times['others']):.1f} ms")
    assert max(times["own"]) <= BOUND_MS, times["own"]
    assert max(times["others"]) <= BOUND_MS, times["others"]
