"""The pull request of a reused branch outside the core repositories (`agent_runner.contexts.store.pull_of_branch` with
`open_only`, #2439) stays within the statement budget of 100 ms at a representative volume of this device's
`runner.operation` (the bound of ADR-1191 for every statement).

Volume: `ROWS` succeeded operations of other tasks and of the measured task over `REPOS` repositories (the measured one
among them) and `NUMBERS` pull request numbers each - `github.update_issue`, `github.get_pull_request`,
`github.get_issue` and `github.create_pull_request` that observe a state, and other operations beside them - then the
measured task's branch, used for a pull request that was closed and again for a new one.

Measured, `ROUNDS` times: the one statement of `pull_of_branch` that names the new pull request, each call at most
`BOUND_MS`. The plan reads the newest observation of each candidate by the two indexes of runner migration
`20261224090004_operation_pull_state`. Marked `timing`: CI runs it without coverage tracing."""

from __future__ import annotations

import time
from datetime import timedelta
from typing import Any

import pytest

from agent_runner.contexts import store

from ..prompts.kit import run
from ..reconcile.rig import Rig
from ..sessions.kit import ORG, TASK, WG, session_id
from .kit import ckit
from .test_involvement import CREATE, OTHER_TASK, REPO, op, pull

ROWS = 100_000
REPOS = 20
NUMBERS = 2_000
ROUNDS = 20
BOUND_MS = 100.0
BRANCH = "measured/reused"
SEED = (
    "INSERT INTO runner.operation (id, session_id, task_id, wg_id, org_id, type, state, params, result, created_at)"
    " SELECT gen_random_uuid(), %(session)s::uuid, (CASE WHEN mod(i, 7) = 0 THEN %(task)s ELSE %(other)s END)::uuid,"
    " %(wg)s::uuid, %(org)s::uuid, (ARRAY['github.update_issue', 'github.get_pull_request', 'github.get_issue',"
    " 'github.create_pull_request', 'github.push', 'github.comment'])[1 + mod(i, 6)], 'succeeded',"
    " jsonb_build_object('repo', CASE WHEN mod(i, %(repos)s) = 0 THEN %(repo)s::text"
    " ELSE 'Owner/Seed' || mod(i, %(repos)s) END, 'number', mod(i, %(numbers)s),"
    " 'state', CASE WHEN mod(i, 3) = 0 THEN 'closed' ELSE 'open' END,"
    " 'head', 'seed/' || mod(i, %(numbers)s), 'branch', 'seed/' || mod(i, %(numbers)s)),"
    " jsonb_build_object('number', mod(i, %(numbers)s), 'state', CASE WHEN mod(i, 5) = 0 THEN 'closed' ELSE 'open' END,"
    " 'pull_request', true, 'head', jsonb_build_object('ref', 'seed/' || mod(i, %(numbers)s))),"
    " %(start)s::timestamptz + make_interval(secs => i) FROM generate_series(1, %(rows)s) AS i"
)
"""The volume (module docstring), older than every measured operation."""
INDEXES = ("operation_pull_state", "operation_pull_created")


class Explaining:
    """A connection that keeps the plan of every statement before it runs it."""

    def __init__(self, conn: Any) -> None:
        self.conn = conn
        self.plans: list[str] = []

    async def execute(self, query: str, params: Any = None) -> Any:
        plan = await (await self.conn.execute("EXPLAIN " + query, params)).fetchall()
        self.plans.append("\n".join(str(row[0]) for row in plan))
        return await self.conn.execute(query, params)


@pytest.mark.timing
def test_the_pull_request_of_a_reused_branch_stays_within_the_statement_budget(rig: Rig) -> None:
    async def body(env: Any) -> None:
        ck = await ckit(env)
        now = ck.contexts.now()
        seeded = {"session": session_id(1), "task": TASK, "other": OTHER_TASK, "wg": WG, "org": ORG, "repo": REPO}
        start = now - timedelta(seconds=ROWS + 3600)
        async with ck.contexts.sessions.transaction() as conn:
            await conn.execute(SEED, {**seeded, "repos": REPOS, "numbers": NUMBERS, "start": start, "rows": ROWS})
            await conn.execute("ANALYZE runner.operation")
        await op(ck, CREATE, {"repo": REPO, "head": BRANCH}, {"number": 9001})
        await op(ck, "github.update_issue", pull(9001, state="closed"))
        await op(ck, CREATE, {"repo": REPO, "head": BRANCH}, {"number": 9002})
        took: list[float] = []
        for _round in range(ROUNDS):
            async with ck.contexts.sessions.transaction() as conn:
                began = time.perf_counter()
                found = await store.pull_of_branch(
                    conn, TASK, REPO, BRANCH, at=now, others=False, timed=True, open_only=True
                )
                took.append((time.perf_counter() - began) * 1000)
            assert found == 9002
        async with ck.contexts.sessions.transaction() as conn:
            explaining: Any = Explaining(conn)
            assert (
                await store.pull_of_branch(
                    explaining, TASK, REPO, BRANCH, at=now, others=False, timed=True, open_only=True
                )
                == 9002
            )
        (plan,) = explaining.plans
        for index in INDEXES:
            assert index in plan, (index, plan)
        print(f"pull_of_branch open_only: {ROUNDS} calls at {ROWS} operations, slowest {max(took):.1f} ms")
        assert max(took) <= BOUND_MS, took

    run(rig, body)
