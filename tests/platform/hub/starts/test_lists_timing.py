"""E-87 / ADR-1191 for the lists of sessions (#2892): `GET /v1/tasks/{task}/sessions` (first page of ten and of 200, the
one after it, the sessions one session started) and `GET /v1/orgs/{org}/session-starts` (without parameters, a page
of ten and the one after it) within 100 ms, each single request and each statement, at volume.

The volume, seeded as marked fixture setup (`tests/platform/hub/statement_budget.py`): `OPEN` open and `CLOSED` closed
tasks of the scene's workgroup, a few of them closed within the day, each with `PER_TASK` sessions, `RECORDS` attention
records, `PINS` pins of the reader and one task with `OWN` sessions. The figures go to the job summary and to the log.

Marked `timing`: CI runs it without the coverage tracer (CONTRIBUTING, "Tests marked `timing`")."""

from __future__ import annotations

from collections.abc import Callable
from functools import partial
from typing import Any

import httpx
import pytest

from agent_hub.http import timing
from agent_hub.sessions import of_task
from agent_hub.sessions import starts as read
from tests.platform.hub import statement_budget
from tests.platform.hub.attention.support import Situation
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.operations.test_task_todos_timing import BOUND_MS, V7, Clock
from tests.platform.hub.pulls.timing_links import job_summary
from tests.platform.hub.quiet import quiet
from tests.platform.hub.starts.support import session, task

SESSIONS = "GET /v1/tasks/{task}/sessions"
STARTS = "GET /v1/orgs/{org}/session-starts"
RUNS = 20
OPEN, CLOSED = 10_000, 50_000
PER_TASK = 2
OWN = 12_000
PINS = 30
SEEDED = ("hub.task", "hub.session", "hub.task_attention", "hub.task_pin")
"""The tables the seed fills, quieted before the first timed call (`tests/platform/hub/quiet.py`)."""
_TASKS = (
    "INSERT INTO hub.task (id, org_id, wg_id, owner_id, state, closed_at, created_at, state_at, last_activity_at,"
    f" number) SELECT {V7}, %(org)s, %(wg)s, %(owner)s, CASE WHEN i <= %(open)s THEN 'working' ELSE 'closed' END,"
    " CASE WHEN i > %(open)s THEN %(t0)s::timestamptz - (i - %(open)s) * interval '10 minutes' END,"
    " %(t0)s::timestamptz - i * interval '10 minutes', %(t0)s::timestamptz - i * interval '1 minute',"
    " %(t0)s::timestamptz - i * interval '1 minute',"
    " (SELECT coalesce(max(number), 0) FROM hub.task WHERE org_id = %(org)s) + i"
    " FROM generate_series(1, %(open)s + %(closed)s) i"
)
_MAINS = (
    "INSERT INTO hub.session (id, task_id, org_id, wg_id, owner_id, depth, state, model_id, created_at)"
    f" SELECT {V7}, t.id, t.org_id, t.wg_id, t.owner_id, 0, 'stopped', 'model-' || p, t.created_at"
    " FROM hub.task t CROSS JOIN generate_series(1, %(per)s) p WHERE t.wg_id = %(wg)s AND t.id <> %(task)s"
)
_OWN = (
    "INSERT INTO hub.session (id, task_id, org_id, wg_id, owner_id, parent_session_id, depth, agent_path, state,"
    f" model_id, created_at) SELECT {V7}, %(task)s, %(org)s, %(wg)s, %(owner)s, %(main)s, 1, (i + 1)::text, 'stopped',"
    " 'model-1', %(t0)s::timestamptz + i * interval '1 second' FROM generate_series(1, %(own)s) i"
)
_RECORDS = (
    "INSERT INTO hub.task_attention (task_id, org_id, wg_id, owner_id, category, reason, since, seq, subagents_total,"
    " subagents_active, updated_at) SELECT t.id, t.org_id, t.wg_id, t.owner_id, 'working', 'working', t.created_at, 1,"
    " 0, 0, t.created_at FROM hub.task t WHERE t.wg_id = %(wg)s AND t.state = 'working' AND t.id <> %(task)s"
)
_PINS = (
    "INSERT INTO hub.task_pin (id, user_id, task_id, org_id, pinned_at)"
    f" SELECT {V7}, %(reader)s, t.id, t.org_id, %(t0)s FROM (SELECT id, org_id FROM hub.task"
    " WHERE wg_id = %(wg)s AND id <> %(task)s ORDER BY last_activity_at LIMIT %(pins)s) t"
)


@pytest.fixture
def busy(situation: Situation, migrated_db: HubDatabase) -> tuple[str, str]:
    """The task with `OWN` sessions and its main session, beside the volume of the module docstring."""
    created = task(situation)
    main = session(situation, created)
    # a first child, so the numbering of the further ones goes on from it
    session(situation, created, parent=main)
    values: dict[str, Any] = {
        "org": situation.desk.org,
        "wg": situation.desk.wg,
        "owner": situation.scene.writer.id,
        "reader": situation.scene.reader.id,
        "task": created,
        "main": main,
        "t0": situation.hub.clock(),
        "open": OPEN,
        "closed": CLOSED,
        "per": PER_TASK,
        "own": OWN,
        "pins": PINS,
    }
    with statement_budget.fixture_setup("busy"), situation.hub.pool.connection() as connection:
        with connection.transaction():
            for statement in (_TASKS, _MAINS, _OWN, _RECORDS, _PINS):
                connection.execute(statement, values)
    quiet(migrated_db, *SEEDED)  # the seed's checkpoints and autovacuum before the timed calls
    return created, main


@pytest.mark.timing
def test_the_lists_of_sessions_answer_within_100_ms_at_volume(
    situation: Situation, busy: tuple[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    created, main = busy
    browser = situation.scene.reader.browser
    figures = timing.Timings()
    monkeypatch.setattr(timing, "TIMINGS", figures)
    clock = Clock()

    def get(path: str, **params: str) -> Callable[[], httpx.Response]:
        return partial(browser.get, path, params=params)

    of, tree = f"/v1/tasks/{created}/sessions", f"/v1/orgs/{situation.desk.org}/session-starts"
    for _run in range(RUNS):
        ten = clock(f"{SESSIONS} ten", get(of, limit="10"))
        assert (len(ten["sessions"]), ten["total"]) == (10, of_task.TOTAL_MAX)
        full = clock(f"{SESSIONS} full page", get(of, limit=str(of_task.LIST_MAX)))
        after = clock(f"{SESSIONS} next page", get(of, limit=str(of_task.LIST_MAX), before=full["next_before"]))
        assert len(after["sessions"]) == of_task.LIST_MAX
        started = clock(f"{SESSIONS} of a parent", get(of, limit="10", parent=main))
        assert (len(started["sessions"]), started["total"]) == (10, of_task.TOTAL_MAX)
        whole = clock(f"{STARTS} without parameters", get(tree))
        assert len(whole["tasks"]) == read.TASKS_MAX
        first = clock(f"{STARTS} ten", get(tree, limit="10"))
        assert (len(first["tasks"]), first["total"]) == (10, whole["total"])
        second = clock(f"{STARTS} next ten", get(tree, limit="10", before=first["next_before"]))
        assert [row["task"]["task_id"] for row in first["tasks"] + second["tasks"]] == [
            row["task"]["task_id"] for row in whole["tasks"][:20]
        ]
    assert whole["total"] > OPEN + PINS
    statements = [kept for kept in figures.snapshot().statements if kept.owner in {SESSIONS, STARTS}]
    assert {kept.owner for kept in statements} == {SESSIONS, STARTS}
    lines = [
        f"E-87 {call}: {len(ms)} requests, slowest {max(ms):.1f} ms, median {sorted(ms)[len(ms) // 2]:.1f} ms"
        for call, ms in sorted(clock.ms.items())
    ]
    for owner in (SESSIONS, STARTS):
        longest = max((kept for kept in statements if kept.owner == owner), key=lambda kept: kept.largest)
        lines.append(f"E-87 {owner}: longest statement {longest.largest * 1000:.1f} ms ({longest.shape.text!r})")
    for line in lines:
        print(line)  # `pytest -s`
        job_summary(line)
    over = {call: max(ms) for call, ms in clock.ms.items() if max(ms) > BOUND_MS}
    assert not over, over
    slow = [kept for kept in statements if kept.largest * 1000 > BOUND_MS]
    assert not slow, slow
