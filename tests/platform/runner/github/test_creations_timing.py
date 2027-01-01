"""Who opened a pull request found again (`agent_runner.operations.creations`) stays within the statement budget of
100 ms at a long history of this device's `runner.operation` (the bound of ADR-1191 for every statement; follow-up of
#5010).

Volume: `ROWS` other operations, `CREATIONS` creations of `HEADS` heads of one repository, every fourth of them failed,
and `UNDECIDED` undecided finds that stay undecided, each because a failed creation of another session may have opened
its pull request. Beside them one undecided find whose other session found the pull request open: the first call makes
it its session's creation.

Measured, `ROUNDS` + 1 times each, the first call after the seeding included: `creations.settle` of every repository
(the round of link registrations) and of one (the CI controller's question), and `creations.other` (the find itself).
No plan reads `runner.operation` by a `Seq Scan`; the undecided finds come from the index `operation_undecided`, the
operations of other sessions from `operation_creation` (runner migration `20270101080000_operation_creation`). The test
marked `timing` holds the bound, in a measuring run of the response times (`-p response_times_recorder`). The test of
every run (ADR-3753) judges the same answers and plans on the smaller volume `PLANNED`, no time."""

from __future__ import annotations

import asyncio
import sys
import time
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from agent_runner.crypto.ids import uuid7
from agent_runner.operations import creations
from agent_runner.orgs.db import session

from ..credentials.kit import kit_env

ROWS = 200_000
CREATIONS = 40_000
HEADS = 2_000
UNDECIDED = 500
ROUNDS = 20
PLANNED = {"ROWS": 20_000, "CREATIONS": 4_000, "HEADS": 400, "UNDECIDED": 20, "ROUNDS": 1}
"""The volume of the test of every run, whose plans must meet the same conditions."""
BOUND_MS = 100.0
REPO = "o/r"
INSERT = (
    "INSERT INTO runner.operation (id, session_id, task_id, wg_id, org_id, type, state, params, result, created_at,"
    " updated_at) SELECT gen_random_uuid(), gen_random_uuid(), gen_random_uuid(), gen_random_uuid(), gen_random_uuid(),"
)
OTHERS = (
    INSERT + " 'github.push', 'succeeded', jsonb_build_object('repo', 'O/R', 'branch', 'h/' || mod(i, %(heads)s)),"
    " '{}'::jsonb, %(start)s::timestamptz + make_interval(secs => i), %(start)s::timestamptz + make_interval(secs => i)"
    " FROM generate_series(1, %(rows)s) AS i"
)
"""The operations of other types (module docstring)."""
SEEDED = (
    INSERT + " 'github.create_pull_request', CASE WHEN mod(i, 4) = 0 THEN 'failed' ELSE 'succeeded' END,"
    " jsonb_build_object('repo', 'O/R', 'head', 'h/' || mod(i, %(heads)s), 'base', 'main'),"
    " CASE WHEN mod(i, 4) <> 0 THEN jsonb_build_object('number', 10000 + i, 'id', 500000 + i) END,"
    " %(start)s::timestamptz + make_interval(secs => i), %(start)s::timestamptz + make_interval(secs => i + 1)"
    " FROM generate_series(1, %(creations)s) AS i"
)
"""The creations of the long history, each ended long before the undecided finds began."""
FINDS = (
    INSERT + " 'github.create_pull_request', CASE WHEN k = 0 THEN 'succeeded' ELSE 'failed' END,"
    " jsonb_build_object('repo', 'O/R', 'head', 'h/' || i, 'base', 'main'),"
    " CASE WHEN k = 0 THEN jsonb_build_object('number', i, 'id', 1000 + i, 'existing', true, 'undecided_at',"
    " %(now)s::timestamptz + interval '1 second') END, %(now)s, %(now)s::timestamptz + interval '1 minute'"
    " FROM generate_series(1, %(undecided)s) AS i, generate_series(0, 1) AS k"
)
"""The finds that stay undecided (`k` 0), each with the failed creation of another session in the same span."""
DECIDED = (
    INSERT + " 'github.create_pull_request', 'succeeded', jsonb_build_object('repo', 'O/R', 'head', 'decided', 'base',"
    " 'main'), jsonb_build_object('number', 9000, 'id', 9001, 'existing', true) || CASE WHEN k = 0"
    " THEN jsonb_build_object('undecided_at', %(now)s::timestamptz + interval '1 second') ELSE '{}'::jsonb END,"
    " %(now)s, %(now)s::timestamptz + interval '1 minute' FROM generate_series(0, 1) AS k"
)
"""The undecided find (`k` 0) whose other session found the pull request open."""


class Timed:
    """A connection that keeps the plan of every statement where asked, and the ms each took."""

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


async def _seed(pool: Any, now: datetime) -> None:
    values = {
        "now": now,
        "start": now - timedelta(days=30),
        "rows": ROWS,
        "creations": CREATIONS,
        "heads": HEADS,
        "undecided": UNDECIDED,
    }
    async with session(pool) as conn:
        for statement in (OTHERS, SEEDED, FINDS, DECIDED):
            await conn.execute(statement, values)
        await conn.execute("ANALYZE runner.operation")


def _measured(dsn: str) -> dict[str, list[float]]:
    """The ms of every call, by what was asked; the answers and the plans are judged here."""
    times: dict[str, list[float]] = {}

    async def main() -> None:
        async with kit_env(dsn) as env:
            pool, now = env.context.pool, datetime.now(UTC) - timedelta(hours=1)
            await _seed(pool, now)
            found = {
                "session_id": uuid7(),
                "id": uuid7(),
                "repo": REPO,
                "head": "h/1",
                "base": "main",
                "opened_at": now + timedelta(seconds=1),
                "number": 1,
                "pull_id": 1001,
            }
            asked: dict[str, tuple[Callable[[Any], Awaitable[Any]], list[Any], tuple[str, ...]]] = {
                "every repository": (
                    creations.settle,
                    [1, *[0] * ROUNDS],
                    ("operation_undecided", "operation_creation"),
                ),
                "one repository": (
                    lambda conn: creations.settle(conn, REPO),
                    [0] * (ROUNDS + 1),
                    ("operation_undecided", "operation_creation"),
                ),
                "one find": (
                    lambda conn: creations.other(conn, found),
                    [True] * (ROUNDS + 1),
                    ("operation_creation",),
                ),
            }
            for name, (call, answers, indexes) in asked.items():
                took: list[float] = []
                given: list[Any] = []
                for _round in range(ROUNDS + 1):
                    async with session(pool) as conn:
                        timed = Timed(conn, explain=False)
                        given.append(await call(timed))
                        took.extend(timed.took)
                assert given == answers, (name, given)
                times[name] = took
                async with session(pool) as conn:
                    explained = Timed(conn, explain=True)
                    await call(explained)
                for plan in explained.plans:
                    assert "Seq Scan on operation" not in plan, (name, plan)
                    for index in indexes:
                        assert index in plan, (name, plan)

    asyncio.run(main())
    return times


def test_who_opened_a_pull_request_is_read_by_its_indexes(store_dsn: str, monkeypatch: pytest.MonkeyPatch) -> None:
    for name, small in PLANNED.items():
        monkeypatch.setattr(sys.modules[__name__], name, small)
    _measured(store_dsn)


@pytest.mark.timing
def test_who_opened_a_pull_request_stays_within_the_statement_budget(store_dsn: str) -> None:
    times = _measured(store_dsn)
    for name, took in times.items():
        print(f"creations {name}: {len(took)} calls, first {took[0]:.1f} ms, slowest {max(took):.1f} ms")
    for name, took in times.items():
        assert max(took) <= BOUND_MS, (name, took)
