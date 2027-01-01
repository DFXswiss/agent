"""Who opened a pull request found again (`agent_runner.operations.creations`) stays within the statement budget of
100 ms at a long history of this device (the bound of ADR-1191 for every statement; follow-up of #5010).

Volume: `ROWS` other operations, `CREATIONS` creations of `HEADS` heads of one repository with the `POST` of each, every
fourth of them with a lost answer, and `UNDECIDED` undecided finds that stay undecided, each because the answer to the
`POST` of another session was lost. Beside them one undecided find whose other `POST` was refused: the first call makes
it its session's creation.

Measured, `ROUNDS` + 1 times each, the first call after the seeding included: `creations.settle` of every repository
(the rounds of the registrations) and of one (the end of an operation, the CI controller's question),
`creations.judge` (the find itself) and `creations.keep_one` (the stored result of a creation). No plan reads `runner.operation` or `runner.creation_post` by a `Seq Scan`; the
undecided finds come from the index `operation_undecided`, the `POST`s of a head from `creation_post_branch` (runner
migration `20270101094500_creation_post`). The test marked `timing` holds the bound, in a measuring run of the
response times (`-p response_times_recorder`). The test of every run (ADR-3753) judges the same answers and plans on the
smaller volume `PLANNED`, no time."""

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
PLANNED = {"ROWS": 20_000, "CREATIONS": 8_000, "HEADS": 800, "UNDECIDED": 20, "ROUNDS": 1}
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
POSTS = (
    "INSERT INTO runner.creation_post (id, operation_id, session_id, repo, head, base, sent_at, ended_at, outcome,"
    " pull_id) SELECT gen_random_uuid(), o.id, o.session_id, 'o/r', 'o:' || (o.params->>'head'), 'main', o.created_at,"
    " o.updated_at, CASE WHEN o.state = 'failed' THEN 'sent' ELSE 'opened' END, (o.result->>'id')::bigint"
    " FROM runner.operation o WHERE o.type = 'github.create_pull_request'"
)
"""The `POST` of each of them."""
WAITING = (
    "INSERT INTO runner.creation_post (id, operation_id, session_id, repo, head, base, sent_at, ended_at, outcome)"
    " SELECT md5('post ' || i)::uuid, gen_random_uuid(), gen_random_uuid(), 'o/r', 'o:h/' || i, 'main', %(now)s,"
    " %(now)s::timestamptz + interval '1 minute', CASE WHEN i = 0 THEN 'refused' ELSE 'sent' END"
    " FROM generate_series(0, %(undecided)s) AS i"
)
"""The `POST` of another session each undecided find waits for; the one of find 0 was refused."""
FINDS = (
    INSERT + " 'github.create_pull_request', 'succeeded', jsonb_build_object('repo', 'O/R', 'head', 'h/' || i, 'base',"
    " 'main'), jsonb_build_object('number', i + 1, 'id', 1000 + i, 'existing', true, 'undecided_by',"
    " jsonb_build_array(md5('post ' || i)::uuid)), %(now)s, %(now)s::timestamptz + interval '1 minute'"
    " FROM generate_series(0, %(undecided)s) AS i"
)
"""The undecided finds, each with its own pull request."""
MINE = (
    "INSERT INTO runner.creation_post (id, operation_id, session_id, repo, head, base, sent_at, ended_at)"
    " VALUES (gen_random_uuid(), gen_random_uuid(), %(session_id)s, 'o/r', 'o:h/1', 'main', %(now)s,"
    " %(now)s::timestamptz + interval '1 minute')"
)
"""The lost `POST` of the session whose find is measured."""


class Timed:
    """A connection that keeps the plan of every statement where asked, and the ms each took."""

    def __init__(self, conn: Any, *, explain: bool) -> None:
        self.conn = conn
        self.explain = explain
        self.plans: list[str] = []
        self.took: list[float] = []

    def transaction(self) -> Any:
        return self.conn.transaction()

    async def execute(self, query: str, params: Any = None) -> Any:
        if self.explain:
            plan = await (await self.conn.execute("EXPLAIN " + query, params)).fetchall()
            self.plans.append("\n".join(str(row[0]) for row in plan))
        began = time.perf_counter()
        cur = await self.conn.execute(query, params)
        self.took.append((time.perf_counter() - began) * 1000)
        return cur


async def _seed(pool: Any, now: datetime, session_id: str) -> None:
    values = {
        "now": now,
        "start": now - timedelta(days=30),
        "rows": ROWS,
        "creations": CREATIONS,
        "heads": HEADS,
        "undecided": UNDECIDED,
        "session_id": session_id,
    }
    async with session(pool) as conn:
        for statement in (OTHERS, SEEDED, POSTS, WAITING, FINDS, MINE):
            await conn.execute(statement, values)
        await conn.execute("ANALYZE runner.operation")
        await conn.execute("ANALYZE runner.creation_post")


def _measured(dsn: str) -> dict[str, list[float]]:
    """The ms of every call, by what was asked; the answers and the plans are judged here."""
    times: dict[str, list[float]] = {}

    async def main() -> None:
        async with kit_env(dsn) as env:
            pool, now, mine = env.context.pool, datetime.now(UTC) - timedelta(hours=1), uuid7()
            await _seed(pool, now, mine)
            found = {
                "session_id": mine,
                "repo": REPO,
                "head": "h/1",
                "base": "main",
                "opened_at": now + timedelta(seconds=1),
                "number": 2,
                "pull_id": 1001,
            }
            async with session(pool) as conn:
                cur = await conn.execute("SELECT md5('post 1')::uuid::text")
                waits = [str((await cur.fetchall())[0][0])]
                cur = await conn.execute("SELECT id::text FROM runner.operation WHERE result->>'id' = '500001'")
                kept = str((await cur.fetchall())[0][0])
            asked: dict[str, tuple[Callable[[Any], Awaitable[Any]], list[Any], tuple[str, ...]]] = {
                "every repository": (creations.settle, [1, *[0] * ROUNDS], ("operation_undecided",)),
                "one repository": (
                    lambda conn: creations.settle(conn, REPO),
                    [0] * (ROUNDS + 1),
                    ("operation_undecided",),
                ),
                "one find": (
                    lambda conn: creations.judge(conn, found),
                    [waits] * (ROUNDS + 1),
                    ("creation_post_branch", "operation_pull_created"),
                ),
                "one result": (
                    lambda conn: creations.keep_one(conn, kept),
                    [None] * (ROUNDS + 1),
                    ("operation_pull_created",),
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
                plans = "\n\n".join(explained.plans)
                assert "Seq Scan on operation" not in plans, (name, plans)
                assert "Seq Scan on creation_post" not in plans, (name, plans)
                for index in indexes:
                    assert index in plans, (name, plans)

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
