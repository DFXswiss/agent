"""U-HUB-analysis (time, V54, ADR-1191): `GET /v1/device/workgroups/{wg}/usage` answers every request within the maximum
with 40,000 sessions of 20,000 tasks and 300,000 operations of one workgroup over the longest period of 92 days: the
first page with the total, a later page, per task and per session. Every request, the first one after the seed as well,
is timed at the hub, from the request to the last byte of its answer (`Reads.timed`).

The kept figures (`agent_hub.analysis.figures`) are measured with it, each single statement within the same bound: every
step of the job's fold, and the writes that change a figure: an update of a counter or of an operation's state and
the insert of a charge, spread over `WRITTEN` sessions, the updates of a counter also all on one session, and the
insert of `WRITTEN` new sessions. Every kind but the first run on one session is written while requests run beside
it, the updates first, then the inserts, each writer as fast as it can. The steps of the job run alone,
before and after the writes. A second test times them with long queues of changes, also
beside sessions another transaction holds."""

from __future__ import annotations

import threading
import time
from collections.abc import Callable, Iterator
from functools import partial
from itertools import islice
from typing import Any

import psycopg
import pytest

from agent_hub.analysis import figures
from agent_hub.analysis.reads import tasks_statement
from agent_hub.crypto.encoding import format_time
from agent_hub.http import maximum
from tests.platform.hub.analysis.support import Reads, pages_read
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.device.support import Fleet
from tests.platform.hub.orgs.support import World
from tests.platform.hub.quiet import quiet

TASKS = 20_000
SESSIONS = 2 * TASKS
OPERATIONS = 300_000
DAYS = 91
CALLS = 20
BOUND_MS = maximum.of_ms("GET /v1/device/workgroups/{wg}/usage")
WRITTEN = 2_000
"""The writes of each kind: as many as 200 a second between two passes of the job, each to another session or all to
one."""
_ID = "overlay(overlay(md5('{kind}-' || {number}) placing '7' from 13 for 1) placing '8' from 17 for 1)::uuid"
_TASKS = f"""
INSERT INTO hub.task (id, org_id, wg_id, owner_id, state, created_at, state_at, last_activity_at)
SELECT {_ID.format(kind="task", number="i")}, %(org)s, %(wg)s, %(owner)s, 'working', x.at, x.at, x.at
FROM (SELECT i, %(now)s - i * %(span)s / %(tasks)s AS at FROM generate_series(1, %(tasks)s) i) x
"""
_OTHER_TASKS = _TASKS.replace("'task-'", "'other-'")
"""As many tasks of another workgroup and the same owner: a page of this workgroup reads none of them."""
PAGES = {"newest": 300, "60 days back": 2_000}
"""The pages of tables and indexes the choice of 51 tasks may touch: a few for each task on the page and, for a period
that ends in the past, for the tasks of the one day after it (`tasks_statement`)."""
_SESSIONS = f"""
INSERT INTO hub.session (id, task_id, org_id, wg_id, owner_id, device_id, depth, state, created_at, ended_at)
SELECT {_ID.format(kind="session", number="i")}, {_ID.format(kind="task", number="(i + 1) / 2")}, %(org)s, %(wg)s,
  %(owner)s, %(device)s, 0, 'stopped', x.at, x.at + interval '20 minutes'
FROM (SELECT i, %(now)s - ((i + 1) / 2) * %(span)s / %(tasks)s + (i %% 2) * interval '30 seconds' AS at
  FROM generate_series(1, %(sessions)s) i) x
"""
_USAGE = """
INSERT INTO hub.usage_counter (session_id, requests, input_tokens, cost_micro_usd, cost_basis, updated_at)
SELECT id, 3, 1000, 50, 'provider', %(now)s FROM hub.session WHERE wg_id = %(wg)s
"""
_OPERATIONS = f"""
INSERT INTO hub.operation (id, org_id, wg_id, task_id, session_id, device_id, actor_id, type, state, created_at)
SELECT {_ID.format(kind="op", number="i")}, s.org_id, s.wg_id, s.task_id, s.id, s.device_id, s.owner_id, 'github.push',
  CASE WHEN i %% 10 = 0 THEN 'failed' ELSE 'succeeded' END, s.created_at + interval '1 minute'
FROM generate_series(1, %(operations)s) i
JOIN hub.session s ON s.id = {_ID.format(kind="session", number="(1 + mod(i, %(sessions)s))")}
"""

_HELD = 300
_FREE = 20_000
_FIGURES = f"""
INSERT INTO hub.session_figure (session_id, wg_id, task_id, started_at)
SELECT {_ID.format(kind="held", number="i")}, %(wg)s, {_ID.format(kind="task", number="i")}, %(now)s
FROM generate_series(1, %(held)s + %(free)s) i
"""
_WAITING = f"""
INSERT INTO hub.session_figure_delta (session_id, requests)
SELECT {_ID.format(kind="held", number="%(first)s + mod(i, %(sessions)s)")}, 1 FROM generate_series(1, %(changes)s) i
"""
_OTHERS = (_HELD + 1, _FREE)
"""The sessions no other transaction holds: the first one's number and how many."""
_QUEUES = {
    "held between the others": ([(999, *_OTHERS), (_HELD, 1, _HELD), (18_000, 1, _HELD), (_FREE, *_OTHERS)], 20_999),
    "more held than a step looks at": ([(100_000, 1, _HELD), (_FREE, *_OTHERS)], None),
    "a million without a held one": ([(1_000_000, _HELD + 1, 5_000)], 100_000),
}
"""The waiting changes in their order, each part with its number of changes, first session and number of sessions; and
the changes `_MANY` steps take."""
_MANY = 100
_HOLD = f"""
SELECT FROM hub.session_figure WHERE session_id IN (
  SELECT {_ID.format(kind="held", number="i")} FROM generate_series(1, %(held)s) i) FOR UPDATE
"""
_COUNT = "UPDATE hub.usage_counter SET requests = requests + 1, input_tokens = input_tokens + 5 WHERE session_id = %s"
_SWITCH = "UPDATE hub.operation SET state = CASE state WHEN 'failed' THEN 'succeeded' ELSE 'failed' END WHERE id = %s"
_CHARGE = """
INSERT INTO hub.charge (id, org_id, wg_id, task_id, session_id, device_id, origin_seq, kind, at, amount_micro_usd,
  price_version, quantity)
SELECT overlay(overlay(md5('charge-' || id) placing '7' from 13 for 1) placing '8' from 17 for 1)::uuid, org_id, wg_id,
  task_id, id, device_id, ('x' || left(md5(id::text), 13))::bit(52)::bigint, 'tokens', ended_at, 7, 1, '{}'
FROM hub.session WHERE id = %s
"""
_START = """
INSERT INTO hub.session (id, task_id, org_id, wg_id, owner_id, device_id, depth, state, created_at, ended_at)
SELECT overlay(overlay(md5('new-' || id) placing '7' from 13 for 1) placing '8' from 17 for 1)::uuid, task_id, org_id,
  wg_id, owner_id, device_id, 0, 'stopped', created_at, ended_at
FROM hub.session WHERE id = %s
"""


def _page(connection: Any, params: dict[str, Any]) -> None:
    assert len(connection.execute(tasks_statement(""), params, prepare=False).fetchall()) == params["limit"]


def _ms(call: Callable[[], Any]) -> float:
    started = time.perf_counter()
    call()
    return (time.perf_counter() - started) * 1000


def _steps(connection: psycopg.Connection[Any]) -> Iterator[float]:
    """The steps of a pass of the job, each in ms."""
    while True:
        started = time.perf_counter()
        folded = figures.fold(connection)
        yield (time.perf_counter() - started) * 1000
        if folded < figures.FOLD_ROWS:
            return


class _Writer(threading.Thread):
    """Writes counters and operations as the hub does, one transaction each, until `rows` are written; the slowest
    write in ms."""

    def __init__(self, database: HubDatabase, rows: list[tuple[str, Any]]) -> None:
        super().__init__(daemon=True)
        self.database = database
        self.rows = rows
        self.slowest = 0.0
        self.written = 0

    def run(self) -> None:
        with self.database.connect(self.database.writer_role, autocommit=True) as connection:
            for statement, value in self.rows:
                self.slowest = max(self.slowest, _ms(partial(connection.execute, statement, (value,))))
                self.written += 1


@pytest.mark.timing
def test_every_usage_request_stays_within_the_maximum_at_volume(
    world: World, fleet: Fleet, migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    reads = Reads.build(world, fleet)
    params = {
        "org": reads.scene.org,
        "wg": reads.wg,
        "owner": reads.scene.writer.id,
        "device": reads.scene.device.id,
        "now": reads.now(),
        "span": reads.now() - reads.ago(days=DAYS),
        "tasks": TASKS,
        "sessions": SESSIONS,
        "operations": OPERATIONS,
    }
    with migrated_db.admin() as admin:
        for statement in (_TASKS, _SESSIONS, _USAGE, _OPERATIONS):
            admin.execute(statement, params)
        admin.execute(_OTHER_TASKS, {**params, "wg": reads.other_wg})
    quiet(migrated_db, "hub.task", "hub.session", "hub.operation", "hub.session_figure_delta")
    slowest: dict[str, float] = {}
    with reads.hub.pool.connection() as connection:
        steps = list(_steps(connection))
    print(f"\n{len(steps)} steps of the job, slowest {max(steps):.1f} ms")
    slowest["a step of the job"] = max(steps)
    quiet(migrated_db, "hub.task", "hub.session", "hub.session_figure", "hub.session_figure_delta")
    since = format_time(reads.ago(days=92))
    timed = reads.timed(monkeypatch)
    # the first request before anything else: it alone meets the database as the seed left it
    slowest["the first request"], first = timed("usage", since=since)
    assert (first["total"]["sessions"], first["total"]["tasks"]) == (SESSIONS, TASKS)
    assert (first["total"]["requests"], first["total"]["runtime_ms"]) == (3 * SESSIONS, SESSIONS * 1_200_000)
    assert (first["total"]["operations"], first["total"]["failed_operations"]) == (OPERATIONS, OPERATIONS // 10)
    page = {"wg": reads.wg, "since": reads.ago(days=92), "limit": 51}
    with reads.hub.pool.connection() as connection:
        touched = {
            label: pages_read(connection, partial(_page, params={**page, "until": reads.ago(days=back)}))
            for label, back in {"newest": 0, "60 days back": 60}.items()
        }
    print(f"\npages of a page of tasks: {touched}")
    assert {label: count for label, count in touched.items() if count > PAGES[label]} == {}
    calls = {
        "tasks": {},
        "tasks, 200": {"limit": "200"},
        "tasks, a later page": {"limit": "200", "before": first["next_before"]},
        "tasks of a period far back": {"until": format_time(reads.ago(days=60)), "limit": "200"},
        "tasks of a week": {"since": format_time(reads.ago(days=7)), "limit": "200"},
        "sessions": {"by": "session"},
        "sessions, 200": {"by": "session", "limit": "200"},
    }

    def ask(note: str = "") -> None:
        for label, query in calls.items():
            slowest[label + note] = max(timed("usage", **{"since": since, **query})[0] for _ in range(CALLS))

    ask()
    _beside_writers(reads, migrated_db, slowest, ask)
    print("slowest request in ms:", {label: round(value, 1) for label, value in slowest.items()})
    assert {label: value for label, value in slowest.items() if value > BOUND_MS} == {}


@pytest.mark.timing
@pytest.mark.parametrize("queue", _QUEUES)
def test_every_step_beside_held_sessions_stays_within_the_maximum(
    world: World, fleet: Fleet, migrated_db: HubDatabase, queue: str
) -> None:
    """However many changes wait and whichever of them are of sessions another transaction holds, every step on one
    connection stays within the bound, also those after PostgreSQL reuses its plans, and takes the others alone."""
    reads = Reads.build(world, fleet)
    parts, expected = _QUEUES[queue]
    params = {"wg": reads.wg, "now": reads.now(), "held": _HELD, "free": _FREE}
    with migrated_db.admin() as admin:
        admin.execute(_FIGURES, params)
        for changes, first, sessions in parts:
            admin.execute(_WAITING, {"changes": changes, "first": first, "sessions": sessions})
    quiet(migrated_db, "hub.session_figure", "hub.session_figure_delta")
    with migrated_db.admin() as admin, admin.transaction():
        admin.execute(_HOLD, params)
        with reads.hub.pool.connection() as connection:
            steps = list(islice(_steps(connection), _MANY))
    print(f"\n{len(steps)} steps, {queue}: slowest {max(steps):.1f} ms")
    with migrated_db.admin() as admin:
        waiting = admin.execute("SELECT count(*) FROM hub.session_figure_delta").fetchone()
        taken = admin.execute("SELECT nullif(sum(requests), 0) FROM hub.session_figure").fetchone()
    assert (waiting, taken) == ((sum(part[0] for part in parts) - (expected or 0),), (expected,))
    assert max(steps) <= BOUND_MS


def _beside_writers(reads: Reads, database: HubDatabase, slowest: dict[str, float], ask: Callable[[str], None]) -> None:
    """The requests with changes waiting, first concentrated on one session, then beside writers and steps of the
    job; the figures hold at the end."""
    with reads.hub.pool.connection() as connection:
        sessions = [
            row[0]
            for row in connection.execute("SELECT id FROM hub.session ORDER BY id LIMIT %s", (WRITTEN,)).fetchall()
        ]
        operations = [
            row[0]
            for row in connection.execute("SELECT id FROM hub.operation ORDER BY id LIMIT %s", (WRITTEN,)).fetchall()
        ]
    one = _Writer(database, [(_COUNT, sessions[0])] * WRITTEN)
    one.run()
    slowest["a write to one session"] = one.slowest
    ask(", changes of one session waiting")
    rounds = {
        ", beside writers": [
            _Writer(database, [(_COUNT, session) for session in sessions]),
            _Writer(database, [(_SWITCH, operation) for operation in operations]),
            _Writer(database, [(_COUNT, sessions[1])] * WRITTEN),
        ],
        ", beside charges and new sessions": [
            _Writer(database, [(_CHARGE, session) for session in sessions]),
            _Writer(database, [(_START, session) for session in sessions]),
        ],
    }
    for note, writers in rounds.items():
        for writer in writers:
            writer.start()
        ask(note)
        for writer in writers:
            writer.join(120)
        assert [writer.written for writer in writers] == [WRITTEN] * len(writers)
        slowest[f"a write{note}"] = max(writer.slowest for writer in writers)
    ask(", changes of many sessions waiting")
    with reads.hub.pool.connection() as connection:
        slowest["a step of the job over many sessions"] = max(_steps(connection))
    total = reads.ok("usage", since=format_time(reads.ago(days=92)))["total"]
    assert total["requests"] == 3 * SESSIONS + 3 * WRITTEN
    assert total["sessions"] == SESSIONS + WRITTEN
    assert total["operations"] == OPERATIONS
