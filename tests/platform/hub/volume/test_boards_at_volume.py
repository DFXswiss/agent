"""U-HUB-boards-volume (rule E-87, ADR-1191; ADR-906 sections 1 and 3, pull request 2332): the routes of a Kanban board
over a topic of `TASKS` tasks - its view, the cards of a column and their next page, its lanes - and the change of the
topic's workflow that archives a status and takes it back, through the hub's HTTP routes, judged by the hub's own
figures of every single request and statement (`agent_hub.http.timing`) against the maximum.

The scene: the topic's `TASKS` tasks in one organization and workgroup over the 29 statuses of the topic's workflow
(those of its three category defaults hold no status ID, as the trigger `task_workflow_status` keeps them), a third of
them completed, points on most; a Kanban board of six columns over those statuses with the swimlane `urgency`; `SHARED`
tasks of another organization's topic with the same ref (ADR-906 section 1, "A topic's identity"); and `OTHERS` tasks of
`ORGS` other organizations with `TOPICS` topics each, which also hold a row of `hub.topic_workflow` per topic. The
seeded tables are vacuumed and analysed first, and the heap frozen as the served hub freezes it
(`agent_hub.app.freeze_start_heap`). Each call runs three first requests, then `WARM` warm ones, one at a time over the
hub's pool, so each of its connections runs each statement more often than psycopg's threshold of five executions before
it prepares one: a statement whose generic plan is slow shows here. A time over the bound is reported at the end of the
output and fails nothing (ADR-3753, `overrun.py`); a failure of the hub's measurement and a wrong answer still fail.

Heavy (it builds hundreds of thousands of rows): it runs only where `-m volume` names it, by hand with the other volume
tests (`make platform-volume`; `tests/platform/conftest.py`, `deselect_volume`). Its figures are in
`docs/platform/hub-call-inventory/M-PR2332.md`."""

from __future__ import annotations

import os
import time
from datetime import timedelta
from typing import Any

import psycopg
import psycopg.conninfo
import pytest

from agent_hub.app import freeze_start_heap
from agent_hub.http import timing
from tests.platform.hub.boards.conftest import desk, discovered, fresh_state, published, world
from tests.platform.hub.boards.support import board_of, column, get, ok
from tests.platform.hub.orgs.support import new_id
from tests.platform.hub.tasks.support import Desk
from tests.platform.hub.volume import overrun
from tests.platform.hub.workflows.support import Flow, assign, capture, fields, status, topic

pytestmark = [pytest.mark.volume, pytest.mark.timeout(3600)]
__all__ = ["desk", "discovered", "fresh_state", "published", "world"]  # the fixtures of the boards suites

TASKS = 100_000
SHARED = 20_000
ORGS, TOPICS, OTHERS = 500, 20, 200_000
WARM = 300
CATEGORIES = ("todo", "inProgress", "completed")
SHOWN = 29
"""The statuses the board shows: the workflow's three category defaults and 26 own ones; its thirtieth live status is
the one the change of the workflow archives and takes back, which holds no task."""
OVERRIDDEN = (
    "id",
    "org_id",
    "wg_id",
    "number",
    "rank",
    "topic_id",
    "status",
    "status_id",
    "state",
    "closed_at",
    "points",
)


def _seed(desk: Desk, subject: str, statuses: list[str | None], template: str) -> None:
    """The tasks of the scene (module docstring), as copies of a task the hub created with every column its triggers
    filled and an ID, number, rank, topic and status of their own, written as the superuser of the test server with
    the triggers off (as `tests/platform/hub/volume/test_automation_at_volume.py` seeds); the organization's counters
    move past the numbers and ranks of its copies."""
    with desk.hub.pool.connection() as connection:
        database = connection.execute("SELECT current_database()").fetchone()[0]
    dsn = psycopg.conninfo.make_conninfo(os.environ["AGENT_HUB_TEST_POSTGRES"], dbname=database)
    with psycopg.connect(dsn) as owner, owner.transaction():
        # UUIDv7 of the seed's rows (the IDs every answer carries are of version 7, `common.json` `uuid`)
        owner.execute(
            "CREATE OR REPLACE FUNCTION public.uuid_v7() RETURNS uuid LANGUAGE sql VOLATILE AS $$ SELECT"
            " (lpad(to_hex((extract(epoch FROM clock_timestamp()) * 1000)::bigint), 12, '0') || '7'"
            " || substr(md5(random()::text), 1, 3) || '8' || substr(md5(random()::text), 1, 15))::uuid $$"
        )
        owner.execute("SET LOCAL session_replication_role = replica")
        last, head = owner.execute(
            "SELECT last, rank_last FROM hub.task_counter WHERE org_id = %s", (desk.org,)
        ).fetchone()  # type: ignore[misc]
        columns = [
            row[0]
            for row in owner.execute(
                "SELECT column_name FROM information_schema.columns WHERE table_schema = 'hub' AND table_name = 'task'"
                " AND NOT (column_name = ANY(%s)) ORDER BY ordinal_position",
                (list(OVERRIDDEN),),
            ).fetchall()
        ]
        listed, copied = ", ".join(columns), ", ".join(f"t.{name}" for name in columns)
        # the topic's tasks: status `g % 29` of the board's statuses, its category, completed ones closed
        owner.execute(
            f"INSERT INTO hub.task ({', '.join(OVERRIDDEN)}, {listed})"
            " SELECT public.uuid_v7(), t.org_id, t.wg_id, %s + g, hub.rank_head(%s + g), %s,"
            " (%s::text[])[1 + g %% 29 %% 3], (%s::uuid[])[1 + g %% 29],"
            " CASE WHEN g %% 29 %% 3 = 2 THEN 'closed' ELSE t.state END,"
            f" CASE WHEN g %% 29 %% 3 = 2 THEN t.created_at END, CASE WHEN g %% 10 < 7 THEN g %% 13 END, {copied}"
            " FROM generate_series(1, %s) g, hub.task t WHERE t.id = %s",
            (last, head, subject, list(CATEGORIES), statuses, TASKS, template),
        )
        owner.execute(
            "UPDATE hub.task_counter SET last = last + %s, rank_last = rank_last + %s WHERE org_id = %s",
            (TASKS, TASKS, desk.org),
        )
        # another organization's topic with the same ref, and the topics of the other organizations
        owner.execute(
            f"INSERT INTO hub.task ({', '.join(OVERRIDDEN)}, {listed})"
            " SELECT public.uuid_v7(), md5('shared-org')::uuid, md5('shared-wg')::uuid, g, hub.rank_head(g), %s,"
            f" 'todo', NULL, t.state, NULL, NULL, {copied} FROM generate_series(1, %s) g, hub.task t WHERE t.id = %s",
            (subject, SHARED, template),
        )
        owner.execute(
            f"INSERT INTO hub.task ({', '.join(OVERRIDDEN)}, {listed})"
            " SELECT public.uuid_v7(), md5('org-' || g %% %s)::uuid, md5('wg-' || g %% %s)::uuid, g, hub.rank_head(g),"
            f" md5('topic-' || g %% %s)::uuid, 'todo', NULL, t.state, NULL, NULL, {copied}"
            " FROM generate_series(1, %s) g, hub.task t WHERE t.id = %s",
            (ORGS, ORGS, ORGS * TOPICS, OTHERS, template),
        )
        owner.execute(
            "INSERT INTO hub.topic_workflow (topic_id, org_id, workflow_id, mapping, updated_by, updated_at)"
            " SELECT md5('topic-' || g)::uuid, md5('org-' || g %% %s)::uuid, NULL, '{}', t.owner_id, t.created_at"
            " FROM generate_series(0, %s - 1) g, hub.task t WHERE t.id = %s",
            (ORGS, ORGS * TOPICS, template),
        )
    with psycopg.connect(dsn, autocommit=True) as owner:
        for table in ("task", "topic_workflow", "workflow_status", "board_column_status", "audit"):
            owner.execute(f"VACUUM (ANALYZE) hub.{table}")


def _measure(desk: Desk, label: str, send: Any) -> tuple[int, float, list[str]]:
    """Three first requests, then `WARM` warm ones, each answered 200 (the hub's clock moves 200 ms before each, so no
    bucket of the rate limit runs dry); the number of requests and statements over the bound, the longest request and
    the three longest statements by the hub's figures."""

    def one(index: int) -> None:
        desk.hub.clock._now += timedelta(milliseconds=200)
        response = send(index)
        assert response.status_code == 200, (label, response.status_code, response.text[:200])

    timing.TIMINGS = timing.Timings()
    for index in range(3):
        one(index)
    first = timing.TIMINGS.snapshot()
    cold = max([item.largest for item in first.routes] or [0.0])
    timing.TIMINGS = timing.Timings()
    started = time.perf_counter()
    for index in range(3, 3 + WARM):
        one(index)
    elapsed = time.perf_counter() - started
    found = timing.TIMINGS.snapshot()
    assert found.failures == first.failures == 0
    over = sum(item.over for item in (*first.routes, *found.routes))
    over += sum(item.over for item in (*first.statements, *found.statements))
    longest = max([item.largest for item in found.routes] or [0.0])
    mean = sum(item.seconds for item in found.routes) / max(1, sum(item.count for item in found.routes))
    worst = sorted((*first.statements, *found.statements), key=lambda item: -item.largest)[:3]
    lines = [f"{item.owner} {item.shape} {item.largest * 1000:.1f} ms" for item in worst]
    print(
        f"{label}: first three longest {cold * 1000:.1f} ms; {WARM} warm in {elapsed:.1f} s, mean {mean * 1000:.1f} ms,"
        f" longest {longest * 1000:.1f} ms; over the maximum {over}"
    )
    for line in lines:
        print(f"  statement {line}")
    return over, longest, lines


def test_a_board_of_a_large_topic_and_its_workflow_hold_the_bound(desk: Desk) -> None:
    subject = topic(desk)
    spare = new_id()
    own = [status(new_id(), CATEGORIES[n % 3]) for n in range(3, SHOWN)]
    flow = Flow(desk, statuses=[*own, status(spare, "inProgress")]).saved()
    assert assign(desk, subject, flow.id).status_code == 200
    keys = [*CATEGORIES, *(entry["status_id"] for entry in own)]
    # the task the copies are made of, in the topic, and the board of six columns over the 29 statuses
    template = capture(desk)
    assert fields(desk, template, {"topic_id": subject}).status_code == 200
    columns = [column(new_id(), *keys[start : start + 5]) for start in range(0, SHOWN, 5)]
    board, _stored = board_of(desk, subject, *columns, swimlane="urgency")
    held: list[str | None] = [None, None, None, *(entry["status_id"] for entry in own)]
    assert len(held) == SHOWN
    _seed(desk, subject, held, template)
    freeze_start_heap()
    reader = desk.scene.reader
    first_page = ok(get(desk, f"/boards/{board}/columns/{columns[2]['column_id']}/cards", limit="50"))
    cursor = first_page["next_cursor"]
    assert first_page["total"] == sum(1 for g in range(1, TASKS + 1) if 10 <= g % 29 < 15)
    calls: dict[str, Any] = {
        "GET view": lambda _i: get(desk, f"/boards/{board}/view", reader),
        # the first column shows the three category defaults, whose tasks hold no status ID
        "GET cards (defaults)": lambda _i: get(desk, f"/boards/{board}/columns/{columns[0]['column_id']}/cards"),
        "GET cards (own statuses)": lambda _i: get(desk, f"/boards/{board}/columns/{columns[2]['column_id']}/cards"),
        "GET cards (next page)": lambda _i: get(
            desk, f"/boards/{board}/columns/{columns[2]['column_id']}/cards", cursor=cursor, limit="50"
        ),
        "GET lanes": lambda _i: get(desk, f"/boards/{board}/lanes"),
    }
    results = {label: _measure(desk, label, send) for label, send in calls.items()}

    # the change of the workflow: the status without tasks archived and taken back in turn (`put_workflow`: the
    # archive moves the tasks of the topics that use the workflow and repoints the mappings, `_move_tasks` and
    # `_repoint`; taking it back checks that no task waits for its move, `_waiting`)
    def change(index: int) -> Any:
        flow.statuses[-1] = status(spare, "inProgress", archived=index % 2 == 0, move_to=flow.doing)
        if index % 2:
            flow.statuses[-1] = status(spare, "inProgress")
        return flow.put()

    results["PUT workflow"] = _measure(desk, "PUT workflow", change)
    # a time over the bound is reported, never a failure (ADR-3753, `overrun.py`)
    overrun.report("requests or statements over the maximum", (f"{k}: {v}" for k, v in results.items() if v[0]))
