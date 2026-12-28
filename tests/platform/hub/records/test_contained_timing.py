"""U-HUB-records-contained (timing, ADR-1191): every statement of the count of the open to-dos a release pull request
contains (`agent_hub.records.contained`) stays within 100 ms on each single call, on a real PostgreSQL, at the volume of
the core repositories in production and above it.

No request counts: the queue's statements run in the transactions of the writers of a task's count, a stage row, a task
link and a pull request, and the job's statements each in a short transaction of its own; each one is bounded like a
request's (ADR-1191 section 3). Seeded: `MERGED` merged pull requests of one repository with their stage rows for
`staging` and `main`, `OUTSTANDING` of them not yet in `main` (half of those not yet in `staging` either), each
linked to one of `TASKS` tasks with open to-dos; `OPEN` open pull requests; two open release pull requests
(`develop` into `staging`, `staging` into `main`); and `QUEUED` more repositories with a row of the queue, half of them
open, `NEIGHBOURS` of them with the same two releases and `NEAR` outstanding pull requests of their own. Measured,
every call and never an average: the three statements of the queue (a task, a repository, a device's link), the job's
read of the open rows, its claim, its count - unchanged, and after a change of a contained task's count, so it writes -
and its mark, on a row a request opened again before each call, so each mark writes. The plans of the count and of the
job's read must use the partial indexes `core_pull_open_release`, `core_pull_stage_outstanding` and
`release_todos_due_open`, and the queue of a task the index `core_pull_task_task`,
each entered by its key columns (`Index Cond`); the job's read walks its index of the open rows up to its limit.

The test marked `timing` holds the bound. The test of every run (ADR-3753) makes the same calls beside the smaller
seed `PLANNED`, with the same three plans, counts and written rows, and judges no time.
"""

from __future__ import annotations

import re
import sys
import time
from collections.abc import Callable
from typing import Any
from uuid import UUID

import psycopg
import pytest

from agent_hub.records import contained
from tests.platform.hub.conftest import FixedClock, HubDatabase
from tests.platform.hub.quiet import quiet

SEEDED = (
    "hub.core_repo",
    "hub.core_pull",
    "hub.core_pull_stage",
    "hub.core_pull_task",
    "hub.task",
    "hub.release_todos_due",
)
"""The tables `_seed` fills, quieted before the first timed call (`tests/platform/hub/quiet.py`)."""
BOUND = 0.100
CALLS = 20
MERGED = 20_000
OPEN = 3_000
OUTSTANDING = 600
"""The merged pull requests not yet in `main`: the first half not in `staging` either, the second half in `staging`."""
TASKS = 2_000
QUEUED = 1_000
NEIGHBOURS = 40
NEAR = 10
"""The queued repositories with releases of their own, and the merged pull requests of each (`_seed_neighbours`)."""
PLANNED = {"CALLS": 3, "MERGED": 5_000, "OPEN": 750, "OUTSTANDING": 150, "TASKS": 500, "QUEUED": 1_000}
"""The volume of the test of every run: enough rows that the planner takes the indexes it takes at the volume above."""
Times = list[tuple[str, float]]
"""Every timed call by its name, in ms."""
ORG = UUID("01930000-0000-7000-8000-000000000003")
REPO = UUID("01930000-0000-7000-8000-0000000000a1")
NAME = "invented-org/invented-releases"
INTO_STAGING = MERGED + OPEN + 1
INTO_MAIN = MERGED + OPEN + 2
SHA = "c" * 40


def task_id(n: int) -> UUID:
    """The seeded task `n` (1 to `TASKS`)."""
    return UUID(f"{n:08x}-0000-7000-8000-000000000000")


def task_of(number: int) -> int:
    """The task a merged pull request is linked to."""
    return (number - 1) % TASKS + 1


def _seed(owner: psycopg.Connection[Any], now: Any) -> None:
    owner.execute(
        "INSERT INTO hub.core_repo (id, org_id, full_name, listed_at, reader, reconcile_seconds, private)"
        " VALUES (%s, %s, %s, now(), 'ok', 60, false)",
        (REPO, ORG, NAME),
    )
    owner.execute(
        "INSERT INTO hub.task (id, org_id, wg_id, owner_id, state, created_at, state_at, last_activity_at, open_todos)"
        " SELECT (lpad(to_hex(n), 8, '0') || '-0000-7000-8000-000000000000')::uuid, %s, %s, %s, 'working', %s, %s,"
        " %s, n %% 5 FROM generate_series(1, %s::integer) AS n",
        (ORG, ORG, ORG, now, now, now, TASKS),
    )
    owner.execute(
        "INSERT INTO hub.core_pull (id, org_id, repo_id, number, title, author, draft, state, base, head, head_sha,"
        " created_at, updated_at, merged_at, class, counted, merge_ready, release, read_at, written_by)"
        " SELECT gen_random_uuid(), %s, %s, n, 'Invented change', 'dev-one', false,"
        " CASE WHEN n > %s THEN 'open' ELSE 'merged' END, 'develop', 'feature', lpad(to_hex(n), 40, '0'), %s, %s,"
        " CASE WHEN n > %s THEN NULL ELSE %s::timestamptz END, 'waiting', true, false, false, %s, 'reconcile'"
        " FROM generate_series(1, %s::integer) AS n",
        (ORG, REPO, MERGED, now, now, MERGED, now, now, MERGED + OPEN),
    )
    owner.execute(
        "INSERT INTO hub.core_pull (id, org_id, repo_id, number, title, author, draft, state, base, head, head_sha,"
        " created_at, updated_at, class, counted, merge_ready, release, read_at, written_by)"
        " SELECT gen_random_uuid(), %s, %s, number, 'Release', 'dev-one', false, 'open', base, head, %s, %s, %s,"
        " 'release', true, false, true, %s, 'reconcile' FROM (VALUES (%s::integer, 'staging', 'develop'),"
        " (%s::integer, 'main', 'staging')) AS r (number, base, head)",
        (ORG, REPO, SHA, now, now, now, INTO_STAGING, INTO_MAIN),
    )
    # the stages: every merged pull request is in `staging` and `main`, but the `OUTSTANDING` newest
    first = MERGED - OUTSTANDING + 1
    middle = MERGED - OUTSTANDING // 2 + 1
    owner.execute(
        "INSERT INTO hub.core_pull_stage (id, org_id, repo_id, number, branch, state, via, reached_at, carrier_sha,"
        " checked_at) SELECT gen_random_uuid(), %(org)s, %(repo)s, n, b.branch, s.state,"
        " CASE WHEN s.state = 'reached' THEN 'ancestor' END, CASE WHEN s.state = 'reached' THEN %(now)s::timestamptz"
        " END, CASE WHEN s.state = 'reached' THEN %(sha)s END, %(now)s"
        " FROM generate_series(1, %(merged)s::integer) AS n, (VALUES ('staging'), ('main')) AS b (branch),"
        " LATERAL (SELECT CASE WHEN n < %(first)s OR (b.branch = 'staging' AND n >= %(middle)s) THEN 'reached'"
        " ELSE 'outstanding' END AS state) s",
        {"org": ORG, "repo": REPO, "now": now, "sha": SHA, "merged": MERGED, "first": first, "middle": middle},
    )
    owner.execute(
        "INSERT INTO hub.core_pull_task (id, org_id, repo_id, number, task_id, source, at)"
        " SELECT gen_random_uuid(), %s, %s, n, (lpad(to_hex((n - 1) %% %s + 1), 8, '0')"
        " || '-0000-7000-8000-000000000000')::uuid, 'title', %s FROM generate_series(1, %s::integer) AS n",
        (ORG, REPO, TASKS, now, MERGED),
    )
    # more repositories with a row of the queue, every other one open
    owner.execute(
        "INSERT INTO hub.core_repo (id, org_id, full_name, listed_at, reader, reconcile_seconds, private)"
        " SELECT gen_random_uuid(), %s, 'invented-org/queued-' || n, now(), 'ok', 60, false"
        " FROM generate_series(1, %s::integer) AS n",
        (ORG, QUEUED),
    )
    owner.execute(
        "INSERT INTO hub.release_todos_due (repo_id, org_id, requested_at, counted_at)"
        " SELECT id, org_id, %s, CASE WHEN row_number() OVER (ORDER BY id) %% 2 = 0 THEN %s::timestamptz END"
        " FROM hub.core_repo WHERE full_name LIKE 'invented-org/queued-%%'",
        (now, now),
    )
    _seed_neighbours(owner, now)
    owner.execute(
        "ANALYZE hub.core_repo, hub.core_pull, hub.core_pull_stage, hub.core_pull_task, hub.task, hub.release_todos_due"
    )


def _seed_neighbours(owner: psycopg.Connection[Any], now: Any) -> None:
    """The same rows in `NEIGHBOURS` of the queued repositories: the two open releases under the same numbers, and
    `NEAR` merged pull requests outstanding at `main`, every other one also at `staging`, each linked to a task that no
    release of `REPO` contains. So a count that reads the stages of another repository gets another number, and one that
    reads its releases writes more rows."""
    params = {
        "org": ORG,
        "now": now,
        "sha": SHA,
        "staging": INTO_STAGING,
        "main": INTO_MAIN,
        "names": [f"invented-org/queued-{n}" for n in range(1, NEIGHBOURS + 1)],
        "near": NEAR,
    }
    owner.execute(
        "INSERT INTO hub.core_pull (id, org_id, repo_id, number, title, author, draft, state, base, head, head_sha,"
        " created_at, updated_at, merged_at, class, counted, merge_ready, release, read_at, written_by)"
        " SELECT gen_random_uuid(), %(org)s, q.id, p.number, 'Invented change', 'dev-one', false, p.state, p.base,"
        " p.head, %(sha)s, %(now)s, %(now)s, CASE WHEN p.state = 'merged' THEN %(now)s::timestamptz END,"
        " CASE WHEN p.state = 'merged' THEN 'waiting' ELSE 'release' END, true, false, p.state = 'open', %(now)s,"
        " 'reconcile' FROM hub.core_repo q, (SELECT n, 'merged', 'develop', 'feature'"
        " FROM generate_series(1, %(near)s::integer) AS n UNION ALL VALUES"
        " (%(staging)s::integer, 'open', 'staging', 'develop'), (%(main)s::integer, 'open', 'main', 'staging'))"
        " AS p (number, state, base, head) WHERE q.full_name = ANY(%(names)s)",
        params,
    )
    owner.execute(
        "INSERT INTO hub.core_pull_stage (id, org_id, repo_id, number, branch, state, via, reached_at, carrier_sha,"
        " checked_at) SELECT gen_random_uuid(), %(org)s, q.id, n, b.branch, s.state,"
        " CASE WHEN s.state = 'reached' THEN 'ancestor' END, CASE WHEN s.state = 'reached' THEN %(now)s::timestamptz"
        " END, CASE WHEN s.state = 'reached' THEN %(sha)s END, %(now)s"
        " FROM hub.core_repo q, generate_series(1, %(near)s::integer) AS n,"
        " (VALUES ('staging'), ('main')) AS b (branch), LATERAL (SELECT CASE WHEN b.branch = 'staging' AND n %% 2 = 0"
        " THEN 'reached' ELSE 'outstanding' END AS state) s WHERE q.full_name = ANY(%(names)s)",
        params,
    )
    owner.execute(
        "INSERT INTO hub.core_pull_task (id, org_id, repo_id, number, task_id, source, at)"
        " SELECT gen_random_uuid(), %(org)s, q.id, n, (lpad(to_hex(n), 8, '0')"
        " || '-0000-7000-8000-000000000000')::uuid, 'title', %(now)s FROM hub.core_repo q,"
        " generate_series(1, %(near)s::integer) AS n WHERE q.full_name = ANY(%(names)s)",
        params,
    )


def _expected(owner: psycopg.Connection[Any]) -> tuple[int, int]:
    """The counts of the two releases by the definition, computed here: into `staging` the pull requests outstanding at
    `staging` (all merged into `develop`), into `main` those outstanding at `main` that reached `staging`."""
    first = MERGED - OUTSTANDING + 1
    middle = MERGED - OUTSTANDING // 2 + 1
    into_staging = {task_of(n) for n in range(first, middle)}
    into_main = {task_of(n) for n in range(middle, MERGED + 1)}
    counts = dict(owner.execute("SELECT id, open_todos FROM hub.task WHERE org_id = %s", (ORG,)).fetchall())
    return (
        sum(int(counts[task_id(n)]) for n in into_staging),
        sum(int(counts[task_id(n)]) for n in into_main),
    )


def _counted(writer: psycopg.Connection[Any]) -> tuple[int, int]:
    rows = dict(
        writer.execute(
            "SELECT number, contained_open_todos FROM hub.core_pull WHERE repo_id = %s AND number = ANY(%s)",
            (REPO, [INTO_STAGING, INTO_MAIN]),
        ).fetchall()
    )
    return int(rows[INTO_STAGING]), int(rows[INTO_MAIN])


def _each_call(times: Times, label: str, call: Callable[[], object]) -> None:
    call()  # the first call warms the plan cache, as the job's first pass does
    for index in range(CALLS):
        started = time.perf_counter()
        call()
        times.append((f"{label} call {index}", (time.perf_counter() - started) * 1000))


def _plan(connection: psycopg.Connection[Any], statement: str, params: Any) -> str:
    return "\n".join(str(row[0]) for row in connection.execute("EXPLAIN " + statement, params).fetchall())


def _enters(plan: str, index: str, *conditions: str) -> None:
    """Every scan of `index` in `plan` enters it by `conditions`: the line below the scan is its `Index Cond` and holds
    each of them, so a walk of the whole index that only names it fails."""
    lines = plan.splitlines()
    keys = [lines[number + 1] for number, line in enumerate(lines[:-1]) if re.search(rf"\b{index}\b", line)]
    assert keys != [], plan
    for key in keys:
        assert key.strip().startswith("Index Cond: "), plan
        assert [condition for condition in conditions if condition not in key] == [], plan


def _statements(
    writer: psycopg.Connection[Any], owner: psycopg.Connection[Any], clock: FixedClock, migrated_db: HubDatabase
) -> Times:
    """Every statement on the seed: the plans of `contained.TASK`, `DUE` and `COUNT`, the counts and the rows written;
    the time of every call."""
    times: Times = []
    now = clock()
    _seed(owner, now)
    quiet(migrated_db, *SEEDED)  # the seed's checkpoints and autovacuum before the first timed call
    contained_task = task_id(task_of(MERGED))  # linked to pull requests outstanding at `main`
    # the queue, in the transactions of the writers
    task_params = {"task": contained_task, "now": now}
    _enters(_plan(writer, contained.TASK, task_params), "core_pull_task_task", "(task_id = ")
    _each_call(times, "queue of a task", lambda: writer.execute(contained.TASK, task_params))
    _each_call(times, "queue of a repository", lambda: writer.execute(contained.REPO, {"repo": REPO, "now": now}))
    linked = {"org": ORG, "name": NAME, "number": MERGED, "now": now}
    _each_call(times, "queue of a device's link", lambda: writer.execute(contained.LINKED, linked))
    # the job
    # the index holds only the open rows in the order of the read: no condition, no sort, no further than the limit
    due = _plan(writer, contained.DUE, (contained.TAKE,)).splitlines()
    assert len(due) == 2, due
    assert due[0].startswith("Limit "), due
    assert "Index Scan using release_todos_due_open on release_todos_due " in due[1], due
    found = writer.execute(contained.DUE, (contained.TAKE,)).fetchall()
    assert len(found) == contained.TAKE
    _each_call(times, "open rows", lambda: writer.execute(contained.DUE, (contained.TAKE,)).fetchall())

    def claim() -> None:
        with writer.transaction():
            assert writer.execute(contained.CLAIM, (REPO,)).fetchone() == (True,)

    _each_call(times, "claim", claim)
    plan = _plan(writer, contained.COUNT, {"repo": REPO})
    _enters(plan, "core_pull_open_release", "(repo_id = ")
    _enters(plan, "core_pull_stage_outstanding", "(repo_id = o.repo_id)", "(branch = o.base)")
    with writer.transaction():
        assert writer.execute(contained.COUNT, {"repo": REPO}).rowcount == 2
    assert _counted(writer) == _expected(owner)
    unchanged: list[int] = []

    def count() -> None:
        with writer.transaction():
            unchanged.append(writer.execute(contained.COUNT, {"repo": REPO}).rowcount)

    _each_call(times, "count, unchanged", count)
    assert set(unchanged) == {0}
    # a contained task's count changes before every call, so each call writes the count of the release into `main`
    for index in range(CALLS):
        writer.execute("UPDATE hub.task SET open_todos = %s WHERE id = %s", (index % 3 + 10, contained_task))
        started = time.perf_counter()
        with writer.transaction():
            written = writer.execute(contained.COUNT, {"repo": REPO}).rowcount
        times.append((f"count, changed call {index}", (time.perf_counter() - started) * 1000))
        assert written == 1  # the task is contained in the release into `main` only
    assert _counted(writer) == _expected(owner)

    # the three queues above ran `CALLS + 1` times each on the repository's row: the first inserted it with the counter
    # 0, every later one raised it by one (migration `20261224090001_release_todos_due_requests`)
    read = writer.execute("SELECT requests FROM hub.release_todos_due WHERE repo_id = %s", (REPO,)).fetchone()
    assert read is not None
    requests = int(read[0])
    assert requests == 3 * (CALLS + 1) - 1
    _mark_each_call(writer, requests, now, times)
    row = writer.execute("SELECT counted_at FROM hub.release_todos_due WHERE repo_id = %s", (REPO,)).fetchone()
    assert row == (now,)
    return times


def _mark_each_call(writer: psycopg.Connection[Any], requests: int, now: Any, times: Times) -> None:
    """The mark on an open row at every call: before each call, outside its time, one more request of the repository
    raises the counter and opens the row again, so each mark writes its row; the first call warms the plan cache."""
    marked: list[int] = []
    for index in range(CALLS + 1):
        writer.execute(contained.REPO, {"repo": REPO, "now": now})
        requests += 1
        started = time.perf_counter()
        with writer.transaction():
            marked.append(writer.execute(contained.DONE, {"repo": REPO, "requests": requests, "now": now}).rowcount)
        if index > 0:
            times.append((f"mark call {index}", (time.perf_counter() - started) * 1000))
    assert marked == [1] * (CALLS + 1)


def _vacuumed(database: HubDatabase, *tables: str) -> None:
    """The statistics `quiet` gives the seeded tables, without its wait for the autovacuum and its checkpoint: the test
    of every run judges no time, so nothing of the server has to be idle."""
    with database.admin() as admin:
        for table in tables:
            admin.execute(f"VACUUM (ANALYZE, PARALLEL 0) {table}")


def test_a_tasks_queue_the_open_rows_and_the_count_read_by_index_and_only_a_changed_count_is_written(
    writer: psycopg.Connection[Any],
    owner: psycopg.Connection[Any],
    clock: FixedClock,
    migrated_db: HubDatabase,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The plans of `contained.TASK`, `DUE` and `COUNT`; of the other statements only what they answer or write."""
    for name, small in PLANNED.items():
        monkeypatch.setattr(sys.modules[__name__], name, small)
    monkeypatch.setattr(sys.modules[__name__], "quiet", _vacuumed)
    # the queue's three statements, the job's four and the count of a changed task
    assert len(_statements(writer, owner, clock, migrated_db)) == 8 * PLANNED["CALLS"]


@pytest.mark.timing
def test_every_statement_of_the_count_stays_within_100_ms(
    writer: psycopg.Connection[Any], owner: psycopg.Connection[Any], clock: FixedClock, migrated_db: HubDatabase
) -> None:
    times = _statements(writer, owner, clock, migrated_db)
    over = [f"{call} took {took:.1f} ms" for call, took in times if took > BOUND * 1000]
    assert not over, over  # ADR-1191
