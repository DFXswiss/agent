"""U-HUB-analysis (time, V54, ADR-1191): `GET /v1/device/workgroups/{wg}/usage` answers every request within 100 ms with
40,000 sessions of 20,000 tasks and 300,000 operations of one workgroup over the longest period of 92 days: the first
page with the total, a later page, per task and per session. Every request is timed around the client's call, which
includes the hub's whole answer."""

from __future__ import annotations

import time

import pytest

from agent_hub.analysis import figures
from agent_hub.crypto.encoding import format_time
from tests.platform.hub.analysis.support import Reads
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.device.support import Fleet
from tests.platform.hub.orgs.support import World
from tests.platform.hub.quiet import quiet

TASKS = 20_000
SESSIONS = 2 * TASKS
OPERATIONS = 300_000
DAYS = 91
CALLS = 20
BOUND_MS = 100.0
_ID = "overlay(overlay(md5('{kind}-' || {number}) placing '7' from 13 for 1) placing '8' from 17 for 1)::uuid"
_TASKS = f"""
INSERT INTO hub.task (id, org_id, wg_id, owner_id, state, created_at, state_at, last_activity_at)
SELECT {_ID.format(kind="task", number="i")}, %(org)s, %(wg)s, %(owner)s, 'working', x.at, x.at, x.at
FROM (SELECT i, %(now)s - i * %(span)s / %(tasks)s AS at FROM generate_series(1, %(tasks)s) i) x
"""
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


@pytest.mark.timing
def test_every_usage_request_stays_within_100_ms_at_volume(
    world: World, fleet: Fleet, migrated_db: HubDatabase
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
    quiet(migrated_db, "hub.task", "hub.session", "hub.operation", "hub.session_figure_delta")
    steps = []
    with reads.hub.pool.connection() as connection:
        while True:
            started = time.perf_counter()
            folded = figures.fold(connection)
            steps.append((time.perf_counter() - started) * 1000)
            if folded < figures.FOLD_ROWS:
                break
    print(f"\n{len(steps)} steps of the job, slowest {max(steps):.1f} ms")
    quiet(migrated_db, "hub.task", "hub.session", "hub.session_figure", "hub.session_figure_delta")
    since = format_time(reads.ago(days=92))
    first = reads.ok("usage", since=since)
    assert (first["total"]["sessions"], first["total"]["tasks"]) == (SESSIONS, TASKS)
    assert (first["total"]["requests"], first["total"]["runtime_ms"]) == (3 * SESSIONS, SESSIONS * 1_200_000)
    assert (first["total"]["operations"], first["total"]["failed_operations"]) == (OPERATIONS, OPERATIONS // 10)
    calls = {
        "tasks": {},
        "tasks, 200": {"limit": "200"},
        "tasks, a later page": {"limit": "200", "before": first["next_before"]},
        "tasks of a period far back": {"until": format_time(reads.ago(days=60)), "limit": "200"},
        "tasks of a week": {"since": format_time(reads.ago(days=7)), "limit": "200"},
        "sessions": {"by": "session"},
        "sessions, 200": {"by": "session", "limit": "200"},
    }
    slowest: dict[str, float] = {}
    for label, query in calls.items():
        for _ in range(CALLS):
            started = time.perf_counter()
            reads.ok("usage", **{"since": since, **query})
            slowest[label] = max(slowest.get(label, 0.0), (time.perf_counter() - started) * 1000)
    print("slowest request in ms:", {label: round(value, 1) for label, value in slowest.items()})
    assert {label: value for label, value in slowest.items() if value > BOUND_MS} == {}
