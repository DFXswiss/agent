"""The pull request of a reused branch (`agent_runner.contexts.store.pull_of_branch`, #2439; since Review 1 of #4461 two
statements and a judgement of every candidate with all the device knows of it) stays within the statement budget of
the default maximum at a long history of this device's `runner.operation` (ADR-1191, for every statement).

Volume: `ROWS` succeeded operations of other tasks and of the measured task over `REPOS` repositories (the measured one
among them) and the pull request numbers 1 to `NUMBERS`, each number in one repository, every repository with every
type - `github.update_issue`, `github.get_pull_request`, `github.get_issue`, `github.create_pull_request` and
`github.merge_base` (one in seven: several thousand merge preparations) that name a pull request, and other operations
beside them. Then the measured branch: `CANDIDATES` open pull requests of it (#9001 onward), each opened by the task,
read twice and prepared for its merge once - the merge preparation of every tenth by another task -, and #9000, opened
on it earlier and closed. Then the concentration of Review 2 of #4461: `CONCENTRATED` reads of ONE pull request of the
measured branch, the task's newest candidate, half of them without the ID of its head's repository. Then the spread of
Review 1 of #4532 (`SPREAD`): for 1, 5, 10, 20 and 40 tasks, with 2,000 and with 60,000 rows each, one pull request
of a branch of its own whose rows those tasks made in `CLASSES` classes each, most of them placed by time; and with
60,000 rows 20 tasks and 10 creations, 10 tasks and 50, 40 tasks and 10 (the opening and adoptions among the rows).
The same three with every creation an opening (`OPENINGS`, follow-up of #4532), and the shape of Review 2 of #4532
(`UNNAMED`): N pull requests of one number one after the other, known by reads alone, and reads of it as an issue by N
other tasks spread over all of them, for N = 10, 20 and 40.

Measured, `ROUNDS` + 1 times each, the first call after the seeding included: the call of `pull_of_branch` of the task,
which names its newest pull request, and the one with `others`, which names the newest one another task prepared, and
both calls of each spread branch; every statement of each at most `BOUND_MS`, the await of every whole call at most
`CALL_MS`, and the openings of each spread number and the batches of every call as the shape makes them. The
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

from agent_hub.http import maximum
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
SPREAD = (
    *((tasks, reads, 1) for reads in (2_000, 60_000) for tasks in (1, 5, 10, 20, 40)),
    (20, 60_000, 10),
    (10, 60_000, 50),
    (40, 60_000, 10),
)
"""Review 1 of #4532: many tasks on one pull request, `(tasks, reads, creations)` - each its own branch and pull request
with `reads` closings, reopenings, reads and merge preparations spread over `tasks` tasks in `CLASSES` classes each,
opened once and adopted `creations - 1` times among them (Review 1 of #4532 at `ee9eb262`: 20 tasks and 10 creations,
10 tasks and 50, 40 tasks and 10)."""
CLASSES = 10
OPENINGS = ((20, 60_000, 10), (10, 60_000, 50), (40, 60_000, 10))
"""Follow-up of #4532: the shapes of `SPREAD` with creations, each creation an opening of the number (a repository made
anew under one name each time, so no creation found it open): 76 to 144 ms at the head of #4532."""
UNNAMED = (10, 20, 40)
"""Review 2 of #4532: for N in these, N reads of ONE number of its own branch, each on another ID of its head's
repository (N pull requests of the number one after the other, no opening), then a read of it on `UP`; between them
`UNNAMED_READS` reads of it as an issue, open or closed, by N other tasks, each task's spread over all of them. Read per
task the steps grew with N squared (every task's two classes cut at the two moments of every pull request)."""
UNNAMED_READS = 20_000
PLANNED = {
    "ROWS": 20_000,
    "NUMBERS": 400,
    "CANDIDATES": 60,
    "CONCENTRATED": 2_000,
    "ROUNDS": 1,
    "SPREAD": ((1, 200, 1), (5, 400, 4)),
    "OPENINGS": ((5, 400, 4),),
    "UNNAMED": (4,),
    "UNNAMED_READS": 400,
    "STATEMENTS": 5,
}
"""The volume of the test of every run, whose plans must meet the same conditions (`_by_index`)."""
STATEMENTS: int | None = None
"""The statements of one call exactly (`_by_index`): five at `PLANNED`, where every read of the stretches fits one
statement of `store._BATCH` pairs; at the measured volume more, one for every further batch, each held to `BOUND_MS`
and the whole call to `CALL_MS`."""
BOUND_MS = maximum.DEFAULT_MS
CALL_MS = maximum.DEFAULT_MS
"""The bound of one whole call of `pull_of_branch`, all its statements together: the default maximum of an endpoint in
the list of response times, held for the call since its statements grow with the batches."""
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
SPREAD_ROWS = (
    "INSERT INTO runner.operation (id, session_id, task_id, wg_id, org_id, type, state, params, result, created_at)"
    " SELECT gen_random_uuid(), %(session)s::uuid,"
    " (CASE WHEN k = 0 THEN %(task)s::uuid ELSE md5(%(branch)s || '/' || k)::uuid END), %(wg)s::uuid, %(org)s::uuid,"
    " (ARRAY['github.get_pull_request', 'github.get_pull_request', 'github.get_pull_request',"
    " 'github.get_pull_request', 'github.get_issue', 'github.get_issue', 'github.update_issue', 'github.update_issue',"
    " 'github.merge_base', 'github.merge_base'])[c + 1], 'succeeded',"
    " jsonb_build_object('repo', %(repo)s::text, 'number', %(number)s::int) || CASE WHEN c IN (6, 7)"
    " THEN jsonb_build_object('state', CASE WHEN c = 6 THEN 'open' ELSE 'closed' END) ELSE '{}'::jsonb END,"
    " CASE WHEN c < 4 THEN jsonb_build_object('head', jsonb_build_object('ref', %(branch)s::text),"
    " 'state', CASE WHEN c < 2 THEN 'open' ELSE 'closed' END)"
    " WHEN c < 6 THEN jsonb_build_object('pull_request', true, 'state', CASE WHEN c = 4 THEN 'open' ELSE 'closed' END)"
    " WHEN c < 8 THEN '{}'::jsonb ELSE jsonb_build_object('branch', %(branch)s::text, 'up_to_date', false) END"
    " || CASE WHEN c IN (0, 2, 8) THEN jsonb_build_object('head_repo_id', %(head)s::bigint) ELSE '{}'::jsonb END,"
    " %(start)s::timestamptz + make_interval(secs => i * 0.005)"
    " FROM (SELECT i, mod(i, %(tasks)s) AS k, mod(i / %(tasks)s, %(classes)s) AS c"
    " FROM generate_series(1, %(reads)s) AS i) spread"
)
"""Review 1 of #4532: `reads` rows of ONE pull request of its own branch, row `i` by task `i mod tasks` (the first the
measured task) in class `(i / tasks) mod CLASSES`: reads of the branch open or closed, with and without the ID of its
head's repository, `github.get_issue` open or closed, closings and reopenings, merge preparations with and without the
ID - so 7 of the 10 classes of each task are placed by time (`store._reduced`)."""
SPREAD_ENDS = (
    "INSERT INTO runner.operation (id, session_id, task_id, wg_id, org_id, type, state, params, result, created_at)"
    " VALUES (gen_random_uuid(), %(session)s, %(task)s, %(wg)s, %(org)s, 'github.create_pull_request', 'succeeded',"
    " jsonb_build_object('repo', %(repo)s::text, 'head', %(branch)s::text),"
    " jsonb_build_object('number', %(number)s::int, 'id', 80000 + %(number)s::int, 'head_repo_id', %(head)s::bigint),"
    " %(start)s), (gen_random_uuid(), %(session)s, %(task)s, %(wg)s, %(org)s, 'github.get_pull_request', 'succeeded',"
    " jsonb_build_object('repo', %(repo)s::text, 'number', %(number)s::int),"
    " jsonb_build_object('head', jsonb_build_object('ref', %(branch)s::text), 'state', 'open',"
    " 'head_repo_id', %(head)s::bigint), %(start)s::timestamptz + make_interval(secs => (%(reads)s + 1) * 0.005))"
)
"""The pull request's opening by the measured task before its rows, and a read of it open after them."""
SPREAD_ADOPTIONS = (
    "INSERT INTO runner.operation (id, session_id, task_id, wg_id, org_id, type, state, params, result, created_at)"
    " SELECT gen_random_uuid(), %(session)s::uuid,"
    " (CASE WHEN mod(j, %(tasks)s) = 0 THEN %(task)s::uuid ELSE md5(%(branch)s || '/' || mod(j, %(tasks)s))::uuid END),"
    " %(wg)s::uuid, %(org)s::uuid, 'github.create_pull_request', 'succeeded',"
    " jsonb_build_object('repo', %(repo)s::text, 'head', %(branch)s::text, 'base', 'develop'),"
    " jsonb_build_object('number', %(number)s::int, 'id', CASE WHEN %(existing)s THEN 80000 + %(number)s::int"
    " ELSE 90000000 + %(number)s::int * 100 + j END, 'head_repo_id', %(head)s::bigint,"
    " 'existing', %(existing)s::boolean),"
    " %(start)s::timestamptz + make_interval(secs => j * %(reads)s * 0.005 / %(creations)s)"
    " FROM generate_series(1, %(creations)s - 1) AS j"
)
"""Review 1 of #4532 at `ee9eb262`: the creations after the opening, spread evenly among the rows, adoption `j` by task
`j mod tasks` (`existing`: they found the pull request open, and name its ID); without `existing` each an opening of a
pull request of its own, with an ID of its own (finding 182 of the review of #4598: with the ID of the first one,
`store._openings` took every one of them for the same pull request, so `OPENINGS` measured one opening)."""
UNNAMED_HEADS = (
    "INSERT INTO runner.operation (id, session_id, task_id, wg_id, org_id, type, state, params, result, created_at)"
    " SELECT gen_random_uuid(), %(session)s::uuid,"
    " (CASE WHEN mod(k, 2) = 0 THEN %(other)s ELSE %(task)s END)::uuid, %(wg)s::uuid, %(org)s::uuid,"
    " 'github.get_pull_request', 'succeeded', jsonb_build_object('repo', %(repo)s::text, 'number', %(number)s::int),"
    " jsonb_build_object('head', jsonb_build_object('ref', %(branch)s::text), 'state', 'open',"
    " 'head_repo_id', CASE WHEN k > %(heads)s THEN %(head)s::bigint ELSE 50000 + k END),"
    " %(start)s::timestamptz + make_interval(secs => k)"
    " FROM generate_series(1, %(heads)s + 1) AS k"
)
"""Review 2 of #4532 (`UNNAMED`): read `k` of the number on the head's repository `50000 + k`, one second apart, by the
measured task or (every second one) another, then read `heads + 1` on `UP` by the measured task."""
UNNAMED_ROWS = (
    "INSERT INTO runner.operation (id, session_id, task_id, wg_id, org_id, type, state, params, result, created_at)"
    " SELECT gen_random_uuid(), %(session)s::uuid, md5(%(branch)s || '/' || mod(i, %(heads)s))::uuid, %(wg)s::uuid,"
    " %(org)s::uuid, 'github.get_issue', 'succeeded', jsonb_build_object('repo', %(repo)s::text, 'number',"
    " %(number)s::int), jsonb_build_object('pull_request', true, 'state', CASE WHEN mod(i / %(heads)s, 2) = 0"
    " THEN 'open' ELSE 'closed' END), %(start)s::timestamptz + make_interval(secs => 1 + %(heads)s * (i - 0.5)"
    " / %(reads)s) FROM generate_series(1, %(reads)s) AS i"
)
"""Review 2 of #4532 (`UNNAMED`): the reads of the number as an issue, row `i` by task `i mod heads` (none of them the
measured one), open or closed, spread evenly between the first and the last read of the number on a head."""
INDEXES = ("operation_pull_named", "operation_pull_created", "operation_pull_seen")
UNNAMED_INDEX = "operation_pull_unnamed"
"""The index of the rows that name no branch and no ID of the head's repository, read without their task (runner
migration `20261230234500_operation_pull_unnamed`)."""


class Explaining:
    """A connection that keeps the plan of every statement before it runs it, and the ms each took."""

    def __init__(self, conn: Any, *, explain: bool) -> None:
        self.conn = conn
        self.explain = explain
        self.plans: list[str] = []
        self.took: list[float] = []
        self.calls: list[float] = []
        """The ms of each whole call of `pull_of_branch` (`measure`): the await of it, all its statements and the work
        between them together."""
        self.batches: list[int] = []
        """The statements of each `store._picked` of the calls on this connection (`counting`)."""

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
        for existing, shapes, first in ((True, SPREAD, SPREAD_NUMBER), (False, OPENINGS, OPENINGS_NUMBER)):
            for index, (tasks, reads, creations) in enumerate(shapes):
                spread = {
                    "branch": spread_branch(tasks, reads, creations, opened=not existing),
                    "number": first + index,
                    "tasks": tasks,
                    "reads": reads,
                    "creations": creations,
                    "existing": existing,
                    "classes": CLASSES,
                    "start": now - timedelta(seconds=reads * 0.005 + 60),
                }
                await conn.execute(SPREAD_ENDS, {**seeded, **spread})
                await conn.execute(SPREAD_ROWS, {**seeded, **spread})
                await conn.execute(SPREAD_ADOPTIONS, {**seeded, **spread})
        for index, heads in enumerate(UNNAMED):
            unnamed = {
                "branch": unnamed_branch(heads),
                "number": UNNAMED_NUMBER + index,
                "heads": heads,
                "reads": UNNAMED_READS,
                "start": now - timedelta(seconds=heads + 60),
            }
            await conn.execute(UNNAMED_HEADS, {**seeded, **unnamed})
            await conn.execute(UNNAMED_ROWS, {**seeded, **unnamed})
        await conn.execute("ANALYZE runner.operation")


SPREAD_NUMBER = 30_000
"""The number of the pull request of the first `SPREAD` case; the next ones follow it."""
OPENINGS_NUMBER = 31_000
"""The same of `OPENINGS`."""
UNNAMED_NUMBER = 32_000
"""The same of `UNNAMED`."""


def spread_branch(tasks: int, reads: int, creations: int, *, opened: bool = False) -> str:
    return f"{'opened' if opened else 'spread'}/{tasks}/{reads}/{creations}"


def unnamed_branch(heads: int) -> str:
    return f"unnamed/{heads}"


OPENED: dict[str, int] = {}
"""The most openings `store._openings` found of each number in any call (`counting`)."""


def counting(monkeypatch: pytest.MonkeyPatch) -> None:
    """Count the openings of each number (`OPENED`) and the statements of every `store._picked` (one for each batch of
    at most `store._BATCH` pairs, `Explaining.batches`) of every call of `pull_of_branch` from now on."""
    openings, picked = store._openings, store._picked

    def opened(rows: list[Any]) -> list[Any]:
        found = openings(rows)
        for number in {row.number for row in rows}:
            mine = len([row for row in found if row.number == number])
            OPENED[number] = max(OPENED.get(number, 0), mine)
        return found

    async def batched(conn: Any, values: Any, asked: Any, merged: Any) -> Any:
        before = len(conn.took) if isinstance(conn, Explaining) else 0
        found = await picked(conn, values, asked, merged)
        if isinstance(conn, Explaining):
            conn.batches.append(len(conn.took) - before)
        return found

    OPENED.clear()
    monkeypatch.setattr(store, "_openings", opened)
    monkeypatch.setattr(store, "_picked", batched)


def _batches(timed: Explaining, found: set[int | None], *, several: bool = False) -> None:
    """Every call ran `_CANDIDATES`, then, where the scope names a candidate, `_KNOWN` and, for a number with more than
    `store.ENOUGH` rows, `_CLASSES` and the batches of its two reads of the stretches (`counting`), each at least one
    and the same in every call; at `PLANNED` exactly one each (five statements). Without a candidate (no link) the
    call ends after `_CANDIDATES`. `several`: the shape needs more pairs of a class and a stretch than one statement
    of `store._BATCH` asks (Review 2 of #4598: the shapes of `OPENINGS` at the measured volume), so the reads of the
    stretches take more than two statements in every call."""
    calls = len(timed.calls)
    assert not several or (timed.batches and sum(timed.batches[:2]) > 2), (timed.batches, calls)
    if not timed.batches:
        alone = {calls} if found == {None} else set()
        assert len(timed.took) in alone | {2 * calls}, (len(timed.took), calls, found)
        return
    assert len(timed.batches) == 2 * calls, timed.batches
    assert min(timed.batches) >= 1, timed.batches
    assert timed.batches == timed.batches[:2] * calls, timed.batches
    assert len(timed.took) == 3 * calls + sum(timed.batches), (len(timed.took), timed.batches)
    assert STATEMENTS is None or timed.batches == [1] * (2 * calls), timed.batches


async def measure(
    ck: Any, now: datetime, *, others: bool, explain: bool = False, branch: str = BRANCH
) -> tuple[set[int | None], Explaining]:
    """`ROUNDS` + 1 calls of `pull_of_branch` (for the measured task, or with `others`), every statement and the await
    of every whole call timed, the first one included (finding 183 of the review of #4598: the first call of a case
    right after the seeding, which reads cold pages and plans, was not timed, and a call was timed as the sum of its
    statements, without the work between them)."""
    found: set[int | None] = set()
    explaining: Explaining | None = None
    for _round in range(ROUNDS + 1):
        async with ck.contexts.sessions.transaction() as conn:
            current = Explaining(conn, explain=explain)
            began = time.perf_counter()
            found.add(
                await store.pull_of_branch(
                    cast(Any, current), TASK, REPO, branch, at=now, others=others, head_repo=REPO, head_repo_id=UP
                )
            )
            current.calls.append((time.perf_counter() - began) * 1000)
            if explaining is None:
                explaining = current
            else:
                explaining.took.extend(current.took)
                explaining.calls.extend(current.calls)
                explaining.batches.extend(current.batches)
    assert explaining is not None
    return found, explaining


def _by_index(plans: list[str], *, unnamed: bool = False) -> None:
    """Every statement of one call reads `runner.operation` by index alone, never a `Seq Scan` of it: the candidates by
    `operation_pull_named`, their rows by `operation_pull_created` and `operation_pull_seen`, and the concentrated
    number (more than `store.ENOUGH` rows) as its classes and stretches by `operation_pull_seen` (`_CLASSES`, then the
    two reads of the stretches, each one statement for every `store._BATCH` pairs of a class and a stretch or fewer, so
    five statements where each read fits one batch, `STATEMENTS` at the planned volume, and as many more as the pairs
    need); with `unnamed` the rows that name no branch and no ID of the head's repository by `operation_pull_unnamed`
    too (every read of the stretches)."""
    assert len(plans) == STATEMENTS if STATEMENTS is not None else len(plans) >= 5, plans
    for plan in plans:
        assert "Seq Scan on operation" not in plan, plan
    assert INDEXES[0] in plans[0], plans[0]
    for index in INDEXES[1:]:
        assert index in plans[1], plans[1]
    for plan in plans[2:]:
        assert INDEXES[2] in plan, plan
    for plan in plans[3:] if unnamed else []:
        assert UNNAMED_INDEX in plan, plan


def _found(rig: Rig, monkeypatch: pytest.MonkeyPatch) -> tuple[dict[str, list[float]], dict[str, list[float]]]:
    """The measured branch's pull request by the task's own operations and by those of other tasks, judged by the
    answers, the plans, the statements of every call and the openings of each spread number; the ms of every statement
    of both, and of every whole call."""
    times: dict[str, list[float]] = {}
    calls: dict[str, list[float]] = {}
    counting(monkeypatch)

    async def body(env: Any) -> None:
        ck = await ckit(env)
        now = ck.contexts.now()
        await seed(ck, now)
        newest_other = 9000 + max(n for n in range(1, CANDIDATES + 1) if n % 10 == 0)
        for others, expected in ((False, 9000 + CANDIDATES), (True, newest_other)):
            found, timed = await measure(ck, now, others=others)
            print(f"pull_of_branch others={others}: {len(timed.took)} statements, slowest {max(timed.took):.1f} ms")
            assert found == {expected}, found
            _batches(timed, found)
            times["others" if others else "own"] = timed.took
            calls["others" if others else "own"] = timed.calls
            _found_plans, explained = await measure(ck, now, others=others, explain=True)
            _by_index(explained.plans)
        for opened, shapes, first in ((False, SPREAD, SPREAD_NUMBER), (True, OPENINGS, OPENINGS_NUMBER)):
            for index, (tasks, reads, creations) in enumerate(shapes):
                branch = spread_branch(tasks, reads, creations, opened=opened)
                for others in (False, True):
                    found, timed = await measure(ck, now, others=others, branch=branch)
                    wanted = None if others and tasks == 1 else first + index
                    assert found == {wanted}, (branch, others, found)
                    _batches(timed, found, several=opened and STATEMENTS is None)
                    # every creation of `OPENINGS` an opening of its own, of `SPREAD` the first one alone
                    assert OPENED[str(first + index)] == (creations if opened else 1), (branch, OPENED)
                    times[f"{branch} {'others' if others else 'own'}"] = timed.took
                    calls[f"{branch} {'others' if others else 'own'}"] = timed.calls
                _found_plans, explained = await measure(ck, now, others=False, explain=True, branch=branch)
                _by_index(explained.plans, unnamed=True)
        for index, heads in enumerate(UNNAMED):
            branch = unnamed_branch(heads)
            for others in (False, True):
                found, timed = await measure(ck, now, others=others, branch=branch)
                # the last read, on `UP`, is the measured task's: other tasks' rows name only pull requests over by then
                assert found == {None if others else UNNAMED_NUMBER + index}, (branch, others, found)
                _batches(timed, found)
                times[f"{branch} {'others' if others else 'own'}"] = timed.took
                calls[f"{branch} {'others' if others else 'own'}"] = timed.calls
            _found_plans, explained = await measure(ck, now, others=False, explain=True, branch=branch)
            _by_index(explained.plans, unnamed=True)

    run(rig, body)
    return times, calls


def test_the_pull_request_of_a_reused_branch_is_read_by_its_indexes(rig: Rig, monkeypatch: pytest.MonkeyPatch) -> None:
    for name, small in PLANNED.items():
        monkeypatch.setattr(sys.modules[__name__], name, small)
    _found(rig, monkeypatch)


@pytest.mark.timing
def test_the_pull_request_of_a_reused_branch_stays_within_the_statement_budget(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    times, calls = _found(rig, monkeypatch)
    print(f"pull_of_branch volume: {ROWS} rows, {CANDIDATES} candidates, {CONCENTRATED} reads of one pull request")
    own = times["own"]
    print(f"pull_of_branch: {ROUNDS + 1} calls each, {len(own)} statements, slowest {max(own):.1f} ms")
    print(f"pull_of_branch others: {len(times['others'])} statements, slowest {max(times['others']):.1f} ms")
    for opened, shapes in ((False, SPREAD), (True, OPENINGS)):
        for tasks, reads, creations in shapes:
            branch = spread_branch(tasks, reads, creations, opened=opened)
            own, others = times[f"{branch} own"], times[f"{branch} others"]
            each = [round(max(own[place :: len(own) // (ROUNDS + 1)]), 1) for place in range(len(own) // (ROUNDS + 1))]
            print(
                f"pull_of_branch {'openings' if opened else 'spread'}: {tasks} tasks x {CLASSES} classes, {reads}"
                f" reads, {creations} creations: slowest own {max(own):.1f} ms (per statement {each}), others"
                f" {max(others):.1f} ms, {len(own) + len(others)} statements"
            )
    for heads in UNNAMED:
        own, others = times[f"{unnamed_branch(heads)} own"], times[f"{unnamed_branch(heads)} others"]
        each = [round(max(own[place :: len(own) // (ROUNDS + 1)]), 1) for place in range(len(own) // (ROUNDS + 1))]
        print(
            f"pull_of_branch unnamed: {heads} heads, {heads} tasks, {UNNAMED_READS} reads as an issue: slowest own"
            f" {max(own):.1f} ms (per statement {each}), others {max(others):.1f} ms"
        )
    for name, took in calls.items():
        print(
            f"pull_of_branch call {name}: {len(times[name]) // (ROUNDS + 1)} statements, first call {took[0]:.1f} ms,"
            f" slowest call {max(took):.1f} ms"
        )
    for name, took in times.items():
        assert max(took) <= BOUND_MS, (name, took)
    for name, took in calls.items():
        assert max(took) <= CALL_MS, (name, took)
