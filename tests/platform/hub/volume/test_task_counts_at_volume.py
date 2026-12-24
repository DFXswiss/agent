"""U-HUB-task-counts-volume (ADR-1191, rule E-87; ADR-108 section 1b; inventory M-PR2196 and V67): the task counters
the kept counts serve answer within 100 ms at the volume of `TASKS` tasks in one workgroup, and so does every statement
behind them, and `GET /v1/orgs/{org}/tasks/counts/status` as well.

**The scene.** One workgroup seeded by `tests/platform/hub/tasks/query_cost_scene.seed` (every state, status, urgency
and situation, 40 topics, 25 people, one task of eleven without an attention record), one main session per task, a
pull request link for every third task and a task key for every task with a topic - the side tables the counters' and
the lists' statements are planned with -, then the whole database vacuumed and analyzed (`quiet_whole`). The job
`tasks.counts` counts the workgroup in the test process (`kept.run` until the workgroup is `ready`), timed per pass.

**The served hub** is the one of `test_fields_subtasks_at_volume.py` (`served`): uvicorn on a loopback port, started as
production starts it, its jobs not running; every request signed and sent over real HTTP, one at a time, measured by
the hub's own figures (`agent_hub.http.timing`). With the jobs of the served hub running, a request also waits for a
worker thread while a burst of jobs holds them all (inventory M-PR2196: 155.6 ms of a 170.5 ms request); that wait is
the job runner's, not the counters', and not part of this test.

**The cells**, each `FIRST` requests on the fresh hub and then `WARM` warm ones, asserted: the counters without a
filter, with `work_state=done`, with `state=closed&urgency=high`, with `tz=Europe/Zurich`, `GET /v1/me/tasks/counts`,
and the status route. Then the known limit of a long transaction (`_pinned`): the status route and the drift check
while `PINNED` tasks stay marked, asserted the same way. No cell reads every task: `people=1`, the present read and a
counter request past `READ_PENDING_MAX` marked tasks are the violation V67, which the statement budget of the suite
counts in every test (`tests/platform/hub/statement_budget.py`); their figures are in inventory M-PR2196.

Marked `volume`: it runs alone, by hand (`-m volume`, CONTRIBUTING "Heavy test suites"); `AGENT_HUB_COUNTS_TASKS` and
`AGENT_HUB_COUNTS_WARM` change the scene and the cells for a shorter local run.
"""

from __future__ import annotations

import os
import time
from typing import Any, cast
from uuid import UUID

import httpx
import psycopg
import pytest

from agent_hub.http import limits, timing
from agent_hub.tasks import kept
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.tasks import query_cost_scene as large
from tests.platform.hub.tasks.conftest import desk, fresh_state, published, world
from tests.platform.hub.tasks.support import Desk
from tests.platform.hub.volume.test_fields_subtasks_at_volume import FIRST, SESSION_REQUESTS, Cell, quiet_whole, served

__all__ = ["desk", "fresh_state", "published", "world"]

LIMIT_SECONDS = 6 * 3600
pytestmark = [pytest.mark.volume, pytest.mark.timeout(LIMIT_SECONDS)]

TASKS = int(os.environ.get("AGENT_HUB_COUNTS_TASKS", "100000"))
WARM = int(os.environ.get("AGENT_HUB_COUNTS_WARM", "1000"))
WARM_FIGURES = max(1, WARM // 5)
"""The warm requests of the cell of a long transaction."""
COUNTS = "/v1/orgs/{org}/tasks/counts"
STATUS = "/v1/orgs/{org}/tasks/counts/status"
ME = "/v1/me/tasks/counts"


def _side_tables(database: HubDatabase, source_task: str) -> None:
    """A main session per seeded task (a copy of the source task's), a link for every third task and a key for every
    task with a topic, written as the superuser (the seed is no statement of the hub)."""
    with database.admin() as admin:
        found = admin.execute(
            "SELECT id FROM hub.session WHERE task_id = %s ORDER BY created_at LIMIT 1", (source_task,)
        ).fetchone()
        assert found is not None, "the source task has no session"
        columns = [
            row[0]
            for row in admin.execute(
                "SELECT column_name FROM information_schema.columns WHERE table_schema = 'hub'"
                " AND table_name = 'session' AND is_generated = 'NEVER' ORDER BY ordinal_position"
            ).fetchall()
        ]
        special = {
            "id": "('0193b004-0000-7000-8000-' || lpad(to_hex(t.number), 12, '0'))::uuid",
            "task_id": "t.id",
            "created_at": "t.created_at",
            "active_at": "t.created_at",
            "ended_at": "CASE WHEN t.state = 'closed' THEN t.closed_at END",
            "state": "CASE WHEN t.state = 'closed' THEN 'stopped' ELSE s.state END",
        }
        values = [special.get(column, f"s.{column}") for column in columns]
        admin.execute(
            f"INSERT INTO hub.session ({', '.join(columns)}) SELECT {', '.join(values)} FROM hub.session s, hub.task t"
            " WHERE s.id = %s AND t.number > %s",
            (found[0], large.FIRST_NUMBER),
        )
        admin.execute(
            "INSERT INTO hub.pr_link (wg_id, epoch, tag, task_id, session_id, created_at, sealed, linked_by, outcome,"
            " outcome_at, outcome_seen_at) SELECT t.wg_id, 1, md5(t.id::text), t.id, NULL, t.created_at,"
            " rpad(md5(t.id::text), 378, 'x') || 'A', t.owner_id, CASE WHEN t.state = 'closed' THEN 'merged' END,"
            " CASE WHEN t.state = 'closed' THEN t.closed_at END, CASE WHEN t.state = 'closed' THEN t.closed_at END"
            " FROM hub.task t WHERE t.number > %s AND t.number %% 3 = 0",
            (large.FIRST_NUMBER,),
        )
        admin.execute(
            "INSERT INTO hub.task_key (topic_id, number, task_id, org_id, assigned_at, ended_at)"
            " SELECT t.topic_id, row_number() OVER (PARTITION BY t.topic_id ORDER BY t.number), t.id, t.org_id,"
            " t.created_at, NULL FROM hub.task t WHERE t.number > %s AND t.topic_id IS NOT NULL",
            (large.FIRST_NUMBER,),
        )


class _Seed:
    """The `execute` of `query_cost_scene.seed` on a connection of its own: the seed is no statement of the hub."""

    def __init__(self, connection: psycopg.Connection[Any]) -> None:
        self.connection = connection

    def execute(self, query: str, *params: object) -> None:
        self.connection.execute(query, params)


def _count(desk: Desk) -> None:
    """The job `tasks.counts` until the workgroup is `ready` and nothing is marked, each pass timed."""
    context = desk.hub.app.state.hub
    passes: list[float] = []
    for _ in range(10_000):
        began = time.perf_counter()
        kept.run(context)
        passes.append((time.perf_counter() - began) * 1000)
        with context.pool.connection() as connection:
            state = kept.status(connection, [UUID(desk.wg)])
        if state["job"]["marked"] == 0 and all(row["state"] == kept.READY for row in state["workgroups"]):
            print(f"counted: {len(passes)} passes, slowest {max(passes):.1f} ms, {sum(passes):.0f} ms in all")
            return
    raise AssertionError("the job did not count the workgroup")


def _measure(client: httpx.Client, path: str, route: str, *, warm: int, monkeypatch: Any, name: str) -> Cell:
    cell = Cell(name, TASKS, 200, "GET", route)
    for index in range(FIRST + warm):
        figures = timing.Timings()
        monkeypatch.setattr(timing, "TIMINGS", figures)
        response = client.get(path)
        assert response.status_code == 200, f"{name}: {response.status_code} {response.text[:300]}"
        cell.add(figures.snapshot(), index < FIRST)
    return cell


PINNED = int(os.environ.get("AGENT_HUB_COUNTS_PINNED", "20000"))
"""The tasks written while a long transaction holds the watermark back (`_pinned`)."""


def _pinned(desk: Desk, database: HubDatabase, client: httpx.Client, monkeypatch: Any) -> Cell:
    """The known limit of a long transaction (ADR-108 section 1b): while one runs anywhere in the cluster the job's
    round cannot end past it, so the tasks written meanwhile stay marked. With more than `READ_PENDING_MAX` of them a
    counter request takes the present read, after reading the marks (the violation V67, not measured here); the status
    route counts them up to its bound; the drift check of a due workgroup gives up and is tried again on the next pass.
    The status route's cell, asserted with the others."""
    context = desk.hub.app.state.hub
    with psycopg.connect(database.writer_url) as holder:
        holder.execute("SELECT pg_current_xact_id()")  # a transaction with a number, left open
        with psycopg.connect(database.writer_url, autocommit=True) as writer:
            writer.execute(
                "UPDATE hub.task SET urgency = CASE urgency WHEN 'urgent' THEN 'low' ELSE 'urgent' END"
                " WHERE id IN (SELECT id FROM hub.task WHERE number > %s ORDER BY number LIMIT %s)",
                (large.FIRST_NUMBER, PINNED),
            )
        for _ in range(3):
            kept.run(context)
        desk.execute("UPDATE hub.task_count_wg SET checked_at = NULL WHERE wg_id = %s", desk.wg)
        began = time.perf_counter()
        kept.check(context)
        print(f"pinned: {PINNED} marked, a drift check that gives up {(time.perf_counter() - began) * 1000:.1f} ms")
        cell = _measure(
            client,
            STATUS.replace("{org}", desk.org),
            STATUS,
            warm=WARM_FIGURES,
            monkeypatch=monkeypatch,
            name=f"pinned {PINNED} status",
        )
        holder.rollback()
    return cell


def test_the_kept_counters_answer_within_100_ms(
    desk: Desk, migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setitem(limits.PER_MINUTE, "session", SESSION_REQUESTS)
    response = desk.create(desk.scene.writer)
    assert response.status_code == 200, response.text
    source = response.json()["task"]["task_id"]
    began = time.perf_counter()
    with psycopg.connect(migrated_db.writer_url, autocommit=True) as connection:
        large.seed(cast(Desk, _Seed(connection)), source, TASKS)
    _side_tables(migrated_db, source)
    print(f"\nscene: {TASKS} tasks with sessions, links and keys, {time.perf_counter() - began:.0f} s")
    quiet_whole(migrated_db)
    with psycopg.connect(migrated_db.writer_url) as connection:
        version = connection.execute("SHOW server_version").fetchone()
    print(f"PostgreSQL {version[0] if version else '?'}; {os.cpu_count()} CPUs")
    _count(desk)
    org = COUNTS.replace("{org}", desk.org)
    asserted = (
        ("counts", org, COUNTS),
        ("counts work_state=done", f"{org}?work_state=done", COUNTS),
        ("counts state=closed&urgency=high", f"{org}?state=closed&urgency=high", COUNTS),
        ("counts tz=Europe/Zurich", f"{org}?tz=Europe/Zurich", COUNTS),
        ("me counts", ME, ME),
        ("status", STATUS.replace("{org}", desk.org), STATUS),
    )
    auth = desk.scene.reader.browser.auth
    found: list[Cell] = []
    with served(desk.hub, migrated_db) as origin, httpx.Client(base_url=origin, auth=auth, timeout=60) as client:
        for name, path, route in asserted:
            cell = _measure(client, path, route, warm=WARM, monkeypatch=monkeypatch, name=name)
            print(cell.line(), flush=True)
            found.append(cell)
        pinned = _pinned(desk, migrated_db, client, monkeypatch)
        print(pinned.line(), flush=True)
        found.append(pinned)
    broken = [cell.line() for cell in found if cell.broken]
    assert not broken, "requests or statements over 100 ms:\n" + "\n".join(broken)
