"""U-HUB-starts (volume, E-02): 1 000 open tasks in 10 workgroups, each with a main session, three subagents and a
child of each subagent and an attention record, plus 2 000 tasks closed long ago - the start tree of the readable half
comes in one request within a generous time bound: the newest 200 tasks with their records and all 1 400 of their
sessions, the rest counted, nothing of the other half and nothing closed long ago; an uncut read of one of its tasks
carries the figures per creator (ADR-715)."""

from __future__ import annotations

import time
from datetime import timedelta
from typing import Any

import pytest

from agent_hub.sessions import starts as read
from tests.platform.hub import statement_budget
from tests.platform.hub.attention.support import Situation
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.orgs.support import new_id
from tests.platform.hub.quiet import quiet

OPEN, CLOSED = 1000, 2000
WORKGROUPS = 10
SECONDS = 5.0
"""Generous: the work device runs other suites in parallel; the read takes milliseconds on an idle machine."""
SEEDED = ("hub.task", "hub.session", "hub.task_attention")
"""The tables the test's seed fills, quieted before the timed read (`tests/platform/hub/quiet.py`, CONTRIBUTING)."""

V7 = "overlay(gen_random_uuid()::text placing '7' from 15 for 1)::uuid"
"""A random UUID with the version digit of a UUIDv7 (the contracts accept only those IDs)."""
_TASKS = """
INSERT INTO hub.task (id, org_id, wg_id, owner_id, state, created_at, state_at, last_activity_at, closed_at)
SELECT {V7}, %(org)s, (%(wgs)s::uuid[])[1 + i %% %(groups)s], %(owner)s,
  CASE WHEN i < %(open)s THEN 'working' ELSE 'closed' END,
  %(now)s - i * interval '1 second', %(now)s - i * interval '1 second', %(now)s - i * interval '1 second',
  CASE WHEN i >= %(open)s THEN %(now)s - interval '3 days' END
FROM generate_series(0, %(last)s) i
""".replace("{V7}", V7)
_MAIN = """
INSERT INTO hub.session (id, task_id, org_id, wg_id, owner_id, depth, state, model_id, created_at)
SELECT {V7}, t.id, t.org_id, t.wg_id, t.owner_id, 0, 'working', 'claude-fable-5-2', t.created_at
FROM hub.task t WHERE t.org_id = %(org)s
""".replace("{V7}", V7)
_CHILDREN = """
INSERT INTO hub.session (id, task_id, org_id, wg_id, owner_id, parent_session_id, depth, state, model_id, created_at)
SELECT {V7}, p.task_id, p.org_id, p.wg_id, p.owner_id, p.id, p.depth + 1, 'working', 'claude-opus-5-5',
  p.created_at + c * interval '1 millisecond'
FROM hub.session p CROSS JOIN generate_series(1, %(count)s) c WHERE p.org_id = %(org)s AND p.depth = %(depth)s
""".replace("{V7}", V7)
_RECORDS = """
INSERT INTO hub.task_attention (task_id, org_id, wg_id, owner_id, category, reason, since, seq, subagents_total,
  subagents_active, updated_at)
SELECT t.id, t.org_id, t.wg_id, t.owner_id, 'working', 'working', t.created_at, 1, 3, 3, t.created_at
FROM hub.task t WHERE t.org_id = %(org)s AND t.state = 'working'
"""
"""An attention record of every open task (the read hands each listed task's record on)."""


@pytest.fixture
def workgroups(situation: Situation, migrated_db: HubDatabase) -> list[str]:
    """The workgroups and their tasks and sessions (module docstring), seeded before the test's call as marked fixture
    setup (`tests/platform/hub/statement_budget.py`): the bulk inserts are the test's own SQL, reported with the test,
    not hub work."""
    with statement_budget.fixture_setup("workgroups"):
        wgs = _seed(situation)
    quiet(migrated_db, *SEEDED)  # the seed's checkpoints and autovacuum before the first timed call
    return wgs


def _seed(situation: Situation) -> list[str]:
    scene, desk = situation.scene, situation.desk
    wgs = [new_id() for _ in range(WORKGROUPS)]
    with situation.hub.pool.connection() as connection, connection.transaction():
        for index, wg in enumerate(wgs):
            connection.execute(
                "INSERT INTO hub.wg (id, org_id, is_default, created_seq) VALUES (%s, %s, false, 0)", (wg, desk.org)
            )
            if index % 2 == 0:
                connection.execute(
                    "INSERT INTO hub.wg_access (wg_id, user_id, access, granted_seq) VALUES (%s, %s, 'read', 0)",
                    (wg, scene.reader.id),
                )
        values: dict[str, Any] = {
            "org": desk.org,
            "wgs": wgs,
            "groups": WORKGROUPS,
            "owner": scene.writer.id,
            "open": OPEN,
            "now": situation.hub.clock() - timedelta(seconds=1),
            "last": OPEN + CLOSED - 1,
        }
        connection.execute(_TASKS, values)
        connection.execute(_MAIN, values)
        connection.execute(_CHILDREN, {**values, "count": 3, "depth": 0})
        connection.execute(_CHILDREN, {**values, "count": 1, "depth": 1})
        connection.execute(_RECORDS, values)
        connection.execute("ANALYZE hub.task, hub.session, hub.event, hub.task_attention")  # as autovacuum after a load
    return wgs


@pytest.mark.timing
def test_hundreds_of_sessions_in_one_request(situation: Situation, workgroups: list[str]) -> None:
    scene, desk, wgs = situation.scene, situation.desk, workgroups
    readable = set(wgs[::2])
    started = time.monotonic()
    response = scene.reader.browser.get(f"/v1/orgs/{desk.org}/session-starts")
    assert time.monotonic() - started < SECONDS
    assert response.status_code == 200, response.text
    body = response.json()
    assert len(body["tasks"]) == read.TASKS_MAX
    assert body["more"] == OPEN // 2 - read.TASKS_MAX  # the open tasks of the readable half; none closed long ago
    assert {row["task"]["wg_id"] for row in body["tasks"]} <= readable
    activity = [(row["task"]["last_activity_at"], row["task"]["task_id"]) for row in body["tasks"]]
    assert activity == sorted(activity, reverse=True)
    listed = {row["task"]["task_id"] for row in body["tasks"]}
    assert {row["task_id"] for row in body["sessions"]} == listed
    assert len(body["sessions"]) == read.TASKS_MAX * 7  # main, three subagents, three grandchildren
    assert body["sessions_cut"] is False
    # every row carries its attention record from the same read (one read for the answer, never one per task)
    assert all(row["task"]["attention"]["task_id"] == row["task"]["task_id"] for row in body["tasks"])
    assert {row["task"]["attention"]["work_state"] for row in body["tasks"]} == {"working"}
    assert {row["group"] for row in body["tasks"]} == {"running"}
    # the read is cut (`more`): no figure per creator
    assert body["creators"] is None
    # an uncut read of the same scene (one listed task): the figures per creator are filled, counted by the hub
    task = body["tasks"][0]["task"]["task_id"]
    one = scene.reader.browser.get(f"/v1/orgs/{desk.org}/session-starts", params={"task": task}).json()
    assert (len(one["tasks"]), one["more"], one["sessions_cut"]) == (1, 0, False)
    creator = one["tasks"][0]["creator"]
    groups = {"waiting": 0, "running": 1, "noagent": 0, "finished": 0}
    named = {**groups, "pending": 0, "unknown": 0}
    assert one["creators"] == [{"creator": creator, "tasks": 1, "groups": groups, "state_groups": named}]
