"""U-HUB-operations (timing, ADR-1191 sections 2 and 6): what the first comparisons after a release cost at a volume
(`jobs.settle_lagging`, ADR-4759 section 6), alone and while the hub is in use.

After a release that changes what is derived, every open task differs from its stored state and every working session
from its stored meaning. The comparison corrects them in parts of one to `jobs.BATCH` tasks, each part at once by one
call of `settle_all` in a transaction of its own, and pauses between two parts. A part has as many tasks as fit into
`jobs.HOLD_SECONDS` by the time the part before took, so it holds the audit lock longer when its tasks are slower.
Every process of the hub runs that job. The test measures one pass alone, and then, over as many tasks again:

- the passes of `PROCESSES` hub processes side by side, each with connections of its own, until nothing differs,
- a device that reports for `PUSHES` tasks, one push each, that the command of a test starts
  (`POST /v1/device/outbox`, `test_vm` `running`): the same transaction derives the task, whose state and the meanings
  of whose subagents are still the ones from before the release,
- another writer of the hub that asks for the audit lock again and again.

One pass corrects all it found unless its time to try runs out. It only tries the audit lock, again and again, and
leaves the rest to the next pass, `jobs.INTERVAL_SECONDS` later, when a try finds the lock held and less than one
`jobs.RETRY_PAUSE_SECONDS` is left of the `jobs.RETRY_SECONDS` since the search, the last part or the last look that
found nothing left to correct (`jobs.settle_lagging`). The test waits `PAUSE_S` instead of that interval, so it prints
how many passes a process needed, from which the real duration follows.

The row `WORK taskstate.first_pass` takes the slowest of the pushes at the hub, of the statements of the pushes and of
the passes, and of the waits of the pushes and of the other writer for the audit lock. The duration of a
whole pass is no request and no statement, so it is printed alone, as is the time a part holds the lock. No test
judges the figures (ADR-3753).

The volume beside the measured tasks is the one of `test_task_state_timing.py`, whose rows this file seeds as well,
without triggers."""

from __future__ import annotations

import statistics
import threading
import time
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from threading import local
from types import SimpleNamespace
from typing import Any
from uuid import UUID

import psycopg
import pytest
from psycopg_pool import ConnectionPool

from agent_core.record.connection import parse_connection_string
from agent_hub.audit.chain import AUDIT_LOCK, try_audit_lock, wait_audit_lock
from agent_hub.db.pool import open_pool
from agent_hub.http import timing
from agent_hub.operations import jobs
from agent_hub.sessions.effects import Effects
from tests.platform.hub import statement_budget
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.measured import measured as figure
from tests.platform.hub.operations.support import Ops
from tests.platform.hub.operations.test_task_state_timing import _ENDED, _HISTORY, _TASKS, HISTORY, RESTING, ROWS
from tests.platform.hub.orgs.support import new_id
from tests.platform.hub.quiet import quiet
from tests.platform.hub.scheduler.test_runner_version_timing import HubTime

Pool = ConnectionPool[psycopg.Connection[Any]]
WORK = "taskstate.first_pass"
FIRST = 300
"""The open tasks one pass corrects, as many as have a running operation in `test_task_state_timing.py`; the passes side
by side correct as many others."""
CHILDREN = 3
"""The working subagents of each of those tasks: with the main session, four meanings to store."""
PUSHES = 20
"""The tasks whose test starts while the passes run. Their IDs are the last ones, so the passes reach them last."""
PROCESSES = 2
PAUSE_S = 0.05
"""Between two passes of one process, in place of the job's interval."""
WRITER_PAUSE_S = 0.02
"""Between two turns of the other writer."""
LOOK_S = 0.01
"""Between two looks at who waits for the audit lock."""
END_S = 300
"""After this time the passes give up, and the test fails on what is left."""
OUTBOX = "POST /v1/device/outbox"
JOB = "operations.expire"
SEEDED = ("hub.task", "hub.session", "hub.operation")

_MAINS = (
    "INSERT INTO hub.session (id, task_id, org_id, wg_id, owner_id, device_id, depth, state, created_at, active_at)"
    " SELECT md5('main-' || n)::uuid, md5('task-' || n)::uuid, %(org)s, %(wg)s, %(owner)s, %(device)s, 0, 'working',"
    " %(now)s, %(now)s FROM generate_series(%(low)s::int, %(high)s::int) AS n"
)
_CHILDREN = (
    "INSERT INTO hub.session (id, task_id, org_id, wg_id, owner_id, device_id, parent_session_id, depth, state,"
    " created_at, active_at, agent_path)"
    " SELECT md5('child-' || s.id || n)::uuid, s.task_id, s.org_id, s.wg_id, s.owner_id, s.device_id, s.id, 1,"
    " 'working', s.created_at, s.active_at, n::text FROM hub.session s, generate_series(1, %(children)s::int) AS n"
    " WHERE s.depth = 0 AND s.task_id = ANY(%(tasks)s::uuid[])"
)
_RUNNING = (
    "INSERT INTO hub.operation (id, task_id, session_id, org_id, wg_id, device_id, actor_id, type, state, created_at,"
    " decided_at, started_at) SELECT md5('run-' || n)::uuid, md5('task-' || n)::uuid, md5('main-' || n)::uuid,"
    " %(org)s, %(wg)s, %(device)s, %(owner)s, 'github.comment', 'executing', %(now)s, %(now)s, %(now)s"
    " FROM generate_series(%(low)s::int, %(high)s::int) AS n"
)
_PUSHED = (
    "INSERT INTO hub.task (id, org_id, wg_id, owner_id, state, created_at, state_at, last_activity_at, number,"
    " status_at, rank) SELECT ('ffffffff-0000-7000-8000-' || lpad(n::text, 12, '0'))::uuid, %(org)s, %(wg)s, %(owner)s,"
    " 'idle', %(now)s, %(now)s, %(now)s, %(tasks)s + n, %(now)s, 'b' || lpad(n::text, 8, '0') || 'i'"
    " FROM generate_series(1, %(pushes)s::int) AS n"
)
_PUSHED_MAINS = (
    "INSERT INTO hub.session (id, task_id, org_id, wg_id, owner_id, device_id, depth, state, created_at, active_at)"
    " SELECT md5('pushed-' || id)::uuid, id, org_id, wg_id, owner_id, %(device)s, 0, 'idle', created_at, created_at"
    " FROM hub.task WHERE id = ANY(%(tasks)s::uuid[])"
)
_TESTS = (
    "INSERT INTO hub.operation (id, task_id, session_id, org_id, wg_id, device_id, actor_id, type, state, created_at,"
    " decided_at, started_at, test_vm) SELECT ('fffffffe-0000-7000-8000-' || right(t.id::text, 12))::uuid, t.id,"
    " md5('pushed-' || t.id)::uuid, t.org_id, t.wg_id, %(device)s, t.owner_id, 'test.run', 'executing', t.created_at,"
    " t.created_at, t.created_at, 'waiting' FROM hub.task t WHERE t.id = ANY(%(tasks)s::uuid[])"
)
_BLOCKED = (
    "SELECT l.pid, l.waitstart, extract(epoch FROM clock_timestamp() - l.waitstart)::float8 FROM pg_catalog.pg_locks l"
    " WHERE l.locktype = 'advisory' AND NOT l.granted AND l.waitstart IS NOT NULL"
    " AND l.database = (SELECT d.oid FROM pg_catalog.pg_database d WHERE d.datname = current_database())"
    " AND l.classid = 0 AND l.objid = %s::bigint::oid AND l.objsubid = 1"
)
_UNWRITTEN = "SELECT count(*) FROM hub.session WHERE task_id = %s AND meaning IS NULL AND state = 'working'"


def _values(ops: Ops) -> dict[str, Any]:
    desk = ops.desk
    return {
        "org": desk.org,
        "wg": desk.wg,
        "owner": ops.scene.writer.id,
        "device": ops.device.id,
        "now": ops.hub.clock(),
    }


def _open(admin: psycopg.Connection[Any], values: dict[str, Any], low: int, high: int) -> None:
    """The tasks `low` to `high` as a hub of the release before left them: working by their sessions and an operation,
    stored `idle`, and no meaning stored."""
    chosen = {**values, "low": low, "high": high}
    admin.execute(_MAINS, chosen)
    admin.execute(_RUNNING, chosen)
    rows = admin.execute("SELECT md5('task-' || n)::uuid FROM generate_series(%s::int, %s::int) AS n", (low, high))
    admin.execute(_CHILDREN, {"children": CHILDREN, "tasks": [row[0] for row in rows.fetchall()]})


@pytest.fixture
def seeded(ops: Ops, migrated_db: HubDatabase) -> None:
    """The volume and the tasks of the pass alone, before the test's call as marked fixture setup."""
    tasks = 2 * FIRST + RESTING + 1
    with statement_budget.fixture_setup("seeded"):
        values = _values(ops)
        with migrated_db.admin(autocommit=False) as admin, admin.transaction():
            admin.execute("SET LOCAL session_replication_role = replica")
            # `lagging` covers every task, so each is stored `idle`
            admin.execute(_TASKS, {**values, "lagging": tasks, "running": tasks, "tasks": tasks})
            # the last task holds the history: its main session, its ended sessions and its ended operations
            found = admin.execute("SELECT md5('task-' || %s)::uuid", (tasks,)).fetchone()
            assert found is not None
            past = {**values, "task": found[0], "main": new_id()}
            admin.execute(
                "INSERT INTO hub.session (id, task_id, org_id, wg_id, owner_id, device_id, depth, state, created_at,"
                " active_at) VALUES (%(main)s, %(task)s, %(org)s, %(wg)s, %(owner)s, %(device)s, 0, 'idle', %(now)s,"
                " %(now)s)",
                past,
            )
            admin.execute(_HISTORY, {**past, "history": HISTORY})
            admin.execute(_ENDED, {**past, "rows": ROWS})
            _open(admin, values, 1, FIRST)
    quiet(migrated_db, *SEEDED)


def _second(ops: Ops, database: HubDatabase) -> list[tuple[UUID, UUID]]:
    """The tasks of the passes side by side, and those whose test starts meanwhile: each of these with its operation."""
    values = _values(ops)
    with (
        statement_budget.fixture_setup("second"),
        database.admin(autocommit=False) as admin,
        admin.transaction(),
    ):
        admin.execute("SET LOCAL session_replication_role = replica")
        _open(admin, values, FIRST + 1, 2 * FIRST)
        admin.execute(_PUSHED, {**values, "tasks": 2 * FIRST + RESTING + 1, "pushes": PUSHES})
        rows = admin.execute("SELECT id FROM hub.task WHERE id >= 'ffffffff-0000-7000-8000-000000000000'").fetchall()
        tasks = [row[0] for row in rows]
        admin.execute(_PUSHED_MAINS, {**values, "tasks": tasks})
        admin.execute(_CHILDREN, {"children": CHILDREN, "tasks": tasks})
        admin.execute(_TESTS, {**values, "tasks": tasks})
        found = admin.execute(
            "SELECT task_id, id FROM hub.operation WHERE task_id = ANY(%s::uuid[]) ORDER BY task_id DESC", (tasks,)
        ).fetchall()
    quiet(database, *SEEDED)
    assert len(found) == PUSHES
    return [(row[0], row[1]) for row in found]


@pytest.fixture
def processes(hub_pool: Pool, migrated_db: HubDatabase) -> Iterator[list[Pool]]:
    """The connections of each other hub process, and last those of the other writer."""
    url = parse_connection_string(migrated_db.writer_url)
    pools = [open_pool(url, min_size=1, max_size=2) for _ in range(PROCESSES + 1)]
    yield pools
    for pool in pools:
        pool.close()


def _statements(monkeypatch: pytest.MonkeyPatch) -> list[tuple[float, str, str]]:
    """Every statement from now on as the hub's own measurement takes it: its seconds, its owner and its text."""
    found: list[tuple[float, str, str]] = []
    kept = timing.TIMINGS.statement

    def statement(owner: str, shape: timing.Shape, seconds: float, *limit: float) -> None:
        found.append((seconds, owner, shape.text))
        kept(owner, shape, seconds, *limit)

    monkeypatch.setattr(timing.TIMINGS, "statement", statement)
    return found


def _passes(context: Any) -> list[tuple[float, int]]:
    """The passes of one hub process until nothing differs any more: the seconds of each and what it corrected."""
    found = []
    until = time.monotonic() + END_S
    while time.monotonic() < until:
        started = time.perf_counter()
        corrected = jobs.settle_lagging(context)
        found.append((time.perf_counter() - started, corrected))
        if not jobs._lagging(context, context.clock()):
            break
        time.sleep(PAUSE_S)
    return found


def _waits(pool: Pool, ended: threading.Event, pids: set[int]) -> list[float]:
    """The other writer: how long each of its transactions waited for the audit lock; `pids` takes its connections."""
    found = []
    while not ended.is_set():
        with pool.connection() as connection, connection.transaction():
            pids.add(connection.info.backend_pid)
            started = time.perf_counter()
            wait_audit_lock(connection)
            found.append(time.perf_counter() - started)
        time.sleep(WRITER_PAUSE_S)
    return found


def _blocked(database: HubDatabase, ended: threading.Event) -> dict[tuple[int, Any], float]:
    """Every wait for the audit lock as the server saw it, by its process and start: the longest age a look found, so at
    most about `LOOK_S` too short. A push takes the lock inside a pipeline, whose wait the hub times as a whole."""
    found: dict[tuple[int, Any], float] = {}
    with database.admin() as admin:
        while not ended.is_set():
            for pid, since, seconds in admin.execute(_BLOCKED, (AUDIT_LOCK,)).fetchall():
                found[pid, since] = max(found.get((pid, since), 0.0), seconds)
            time.sleep(LOOK_S)
    return found


def _holds(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    """How long each part of the passes held the audit lock: from the try that took it to the flush of the part's
    effects, which follows its commit at once. Each process is a thread here, so each keeps its own start."""
    found: list[float] = []
    taken = local()

    def tried(connection: psycopg.Connection[Any]) -> None:
        try_audit_lock(connection)  # raises while another transaction holds the lock: no hold
        taken.at = time.perf_counter()

    class Flushed(Effects):
        def flush(self) -> None:
            found.append(time.perf_counter() - taken.at)
            super().flush()

    monkeypatch.setattr(jobs, "try_audit_lock", tried)
    monkeypatch.setattr(jobs, "Effects", Flushed)
    return found


def _slowest(statements: list[tuple[float, str, str]], owner: str) -> tuple[float, str]:
    """The slowest statement of the owner."""
    own = [(seconds, text) for seconds, name, text in statements if name == owner]
    assert own, owner
    return max(own)


def _tell(each: list[list[tuple[float, int]]], whole: float, turns: int, holds: list[float]) -> None:
    """Print what is no request and no statement: the passes of each process and how long their parts held the audit
    lock."""
    for number, found in enumerate(each, start=1):
        seconds = [item[0] for item in found]
        print(
            f"process {number}: {len(found)} passes, {sum(item[1] for item in found)} tasks corrected, longest pass"
            f" {max(seconds) * 1000:.0f} ms, all passes {sum(seconds) * 1000:.0f} ms; with the job's interval between"
            f" them {sum(seconds) + (len(found) - 1) * jobs.INTERVAL_SECONDS:.0f} s"
        )
    print(f"until nothing differed: {whole * 1000:.0f} ms; the other writer took the audit lock {turns} times")
    print(
        f"{len(holds)} parts held the audit lock, ms: median {statistics.median(holds) * 1000:.0f},"
        f" longest {max(holds) * 1000:.0f}"
    )


def _lock_waits(blocked: dict[tuple[int, Any], float], own: set[int], waits: list[float]) -> None:
    """Hand over the longest wait for the audit lock of the pushes and of the other writer, whose connections `own` are.
    The passes only try the lock, so whoever else waited for it was a push."""
    others = [seconds for (pid, _since), seconds in blocked.items() if pid not in own]
    print(f"{len(others)} waits of the pushes for the audit lock seen")
    figure(WORK, max(others, default=0.0), "longest wait of a push for the audit lock, as the server saw it")
    figure(WORK, max(waits), "longest wait of the other writer for the audit lock")


@pytest.mark.timing
@pytest.mark.timeout(1800)
def test_the_first_passes_after_a_release_beside_pushes_and_another_writer_are_measured_at_volume(
    ops: Ops,
    seeded: None,
    processes: list[Pool],
    migrated_db: HubDatabase,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    hub = ops.hub
    contexts = [SimpleNamespace(pool=pool, clock=hub.clock) for pool in processes]
    passes = timing.owned("job", JOB, _passes)
    statements = _statements(monkeypatch)  # of the pass alone as well as of those side by side
    # one pass alone corrects every task
    ((alone, corrected),) = passes(contexts[0])
    assert corrected == FIRST
    print(f"\none pass alone: {alone * 1000:.0f} ms for {corrected} tasks")
    # its statements count in the figure of the job: a page of its search was recorded before any other pass ran
    search = timing.shape_of(jobs.ACTIVE_SQL).text
    assert any((owner, text) == (f"job {JOB}", search) for _seconds, owner, text in statements)
    # the same work again, now of several processes, beside the pushes and another writer
    pushed = _second(ops, migrated_db)
    hub_time = HubTime(hub.app.middleware_stack)
    monkeypatch.setattr(hub.app, "middleware_stack", hub_time)
    holds = _holds(monkeypatch)
    written = beside = 0
    ended = threading.Event()
    own: set[int] = set()
    with ThreadPoolExecutor(PROCESSES + 2) as threads:
        started = time.perf_counter()
        looks = threads.submit(_blocked, migrated_db, ended)
        writer = threads.submit(timing.owned("job", "writer", _waits), processes[-1], ended, own)
        running = [threads.submit(passes, context) for context in contexts[:PROCESSES]]
        try:
            for task, operation in pushed:
                before = ops.desk.rows(_UNWRITTEN, task)
                ((_seq, status, error),) = ops.step(str(operation), "executing", test_vm="running")
                assert (status, error) == ("ok", None)
                assert ops.desk.rows(_UNWRITTEN, task) == [(0,)]
                written += before == [(CHILDREN,)]
                beside += not all(item.done() for item in running)
            each = [item.result(timeout=END_S) for item in running]
            whole = time.perf_counter() - started
        finally:
            ended.set()
        waits = writer.result(timeout=END_S)
        blocked = looks.result(timeout=END_S)
    assert jobs._lagging(contexts[0], hub.clock()) == {}
    rows = ops.desk.rows("SELECT state, count(*) FROM hub.task WHERE state <> 'idle' GROUP BY state")
    assert rows == [("working", 2 * FIRST + PUSHES)]
    # what was measured is what the module docstring says: pushes that stored meanings, while passes still ran
    assert written, "the passes stored every meaning before its push"
    assert beside, "no push ran beside a pass"
    assert waits
    print(f"{beside} of {PUSHES} pushes ran beside a pass, {written} stored the meanings of their task's subagents")
    _tell(each, whole, len(waits), holds)
    requests = hub_time.seconds
    assert len(requests) == PUSHES
    print(f"every push at the hub, ms: {[round(value * 1000, 1) for value in requests]}")
    figure(WORK, max(requests), f"slowest of {PUSHES} pushes at the hub")
    for owner in (OUTBOX, f"job {JOB}"):
        longest, text = _slowest(statements, owner)
        figure(WORK, longest, f"slowest statement of {owner}: {text[:120]}")
    _lock_waits(blocked, own, waits)
