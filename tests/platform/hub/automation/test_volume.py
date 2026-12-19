"""U-HUB-automation-volume (rule E-87, ADR-1191; work package WM-14): every route of the automation area, the write of
the fields route a rule's action goes through and a step of the job `automation.rules`, at a volume like production's
- a topic of `TASKS` tasks, `RULES` rules of the organization (the most it keeps, the archived ones included), `RUNS`
runs and `OFFERS` offers -, judged by the hub's own figures of every single request and statement
(`agent_hub.http.timing`) against 100 ms: `WARM` warm requests per route after the first ones, the heap frozen as the
served hub freezes it (`agent_hub.app.freeze_start_heap`), the seeded tables vacuumed and analysed first.

Heavy (it builds hundreds of thousands of rows): it runs only where `-m volume` names it, by hand
(`tests/platform/conftest.py`, `deselect_volume`). Its figures are in `docs/platform/hub-call-inventory.md` (M-entry of
WM-14)."""

from __future__ import annotations

import time
from typing import Any

import pytest

from agent_hub.app import freeze_start_heap
from agent_hub.automation import engine
from agent_hub.http import timing
from tests.platform.hub.automation.support import capture, context, fields, ok, rule, spec
from tests.platform.hub.orgs.support import new_id
from tests.platform.hub.tasks.support import Desk

pytestmark = pytest.mark.volume

TASKS = 100_000
RULES = 2000
LIVE = 200
RUNS = 500_000
OFFERS = 20_000
WARM = 1000
BOUND = timing.BUDGET_SECONDS


def _seed(desk: Desk, topic: str, saved: str) -> list[str]:
    """`TASKS` tasks of one topic, `RULES` rules (`LIVE` of them not archived), `RUNS` runs spread over the rules and
    the tasks, `OFFERS` offers; the IDs of some tasks."""
    scene, now = desk.scene, desk.hub.clock()
    with desk.hub.pool.connection() as connection, connection.transaction():
        connection.execute(
            "INSERT INTO hub.task (id, org_id, wg_id, owner_id, state, created_at, state_at, last_activity_at, topic_id)"
            " SELECT gen_random_uuid(), %s, %s, %s, 'idle', %s, %s, %s, %s FROM generate_series(1, %s)",
            (desk.org, desk.wg, scene.writer.id, now, now, now, topic, TASKS),
        )
        connection.execute(
            "INSERT INTO hub.automation_rule (id, org_id, topic_id, trigger, condition, actions, state, version,"
            " saved_by, saved_at, created_by, created_at, archived_by, archived_at)"
            " SELECT gen_random_uuid(), %s, NULL, 'task_created', '{}'::jsonb, '[{\"kind\": \"offer\"}]'::jsonb,"
            " CASE WHEN g <= %s THEN 'disabled' ELSE 'archived' END, 1, %s, %s, %s, %s,"
            " CASE WHEN g <= %s THEN NULL ELSE %s::uuid END, CASE WHEN g <= %s THEN NULL ELSE %s::timestamptz END"
            " FROM generate_series(1, %s) g",
            (desk.org, LIVE - 2, scene.admin.id, now, scene.admin.id, now, LIVE - 2, scene.admin.id, LIVE - 2, now,
             RULES - 2),
        )  # fmt: skip
        tasks = [row[0] for row in connection.execute(
            "SELECT id FROM hub.task WHERE topic_id = %s ORDER BY id LIMIT 1000", (topic,)
        ).fetchall()]  # fmt: skip
        connection.execute(
            "INSERT INTO hub.automation_run (id, rule_id, rule_version, org_id, wg_id, task_id, trigger, seq, event_key,"
            " chain_id, depth, outcome, acted_as, at)"
            " SELECT r.id, CASE WHEN g % 2 = 0 THEN %s::uuid ELSE gen_random_uuid() END, 1, %s, %s, t.id,"
            " 'task_created', g, 'seq:' || g, r.id, 0, 'done', %s, %s"
            " FROM generate_series(1, %s) g CROSS JOIN LATERAL (SELECT gen_random_uuid() AS id) r"
            " JOIN LATERAL (SELECT (%s::uuid[])[1 + g % 1000] AS id) t ON TRUE",
            (saved, desk.org, desk.wg, scene.admin.id, now, RUNS, tasks),
        )
        connection.execute(
            "INSERT INTO hub.automation_offer (id, rule_id, run_id, org_id, wg_id, task_id, offered_to, created_at,"
            " state, answered_by, answered_at)"
            " SELECT gen_random_uuid(), %s, gen_random_uuid(), %s, %s, (%s::uuid[])[1 + g % 1000], %s, %s,"
            " 'dismissed', %s, %s FROM generate_series(1, %s) g",
            (saved, desk.org, desk.wg, tasks, scene.writer.id, now, scene.writer.id, now, OFFERS),
        )
    with desk.hub.pool.connection() as connection:
        connection.autocommit = True
        for table in ("task", "automation_rule", "automation_run", "automation_offer", "audit"):
            connection.execute(f"VACUUM (ANALYZE) hub.{table}")
    return [str(task) for task in tasks]


def _measure(label: str, send: Any) -> tuple[float, int, list[str]]:
    """`WARM` warm requests after three first ones; the longest request and statement and the number over the bound
    by the hub's figures."""
    for _ in range(3):
        send()
    timing.TIMINGS = timing.Timings()
    started = time.perf_counter()
    for _ in range(WARM):
        send()
    elapsed = time.perf_counter() - started
    found = timing.TIMINGS.snapshot()
    assert found.failures == 0
    over = sum(item.over for item in found.routes) + sum(item.over for item in found.statements)
    longest = max([item.largest for item in found.routes] or [0.0])
    worst = sorted(found.statements, key=lambda item: -item.largest)[:3]
    lines = [f"{item.owner} {item.shape} {item.largest * 1000:.1f} ms" for item in worst]
    print(f"{label}: {WARM} warm requests in {elapsed:.1f} s, longest {longest * 1000:.1f} ms, over {over}")  # noqa: T201
    for line in lines:
        print(f"  statement {line}")  # noqa: T201
    return longest, over, lines


def test_every_call_holds_the_bound_at_volume(desk: Desk) -> None:
    scene = desk.scene
    topic = new_id()
    scene.post(scene.writer, scene.org_event(scene.writer, "topic.profile", ref=topic))
    saved = rule(desk, spec("task_created", {"kind": "field", "field": "urgency", "value": "high"}))
    rule(desk, spec("field_changed", {"kind": "field", "field": "urgency", "value": "high"}, field="points"))
    tasks = _seed(desk, topic, saved)
    task = capture(desk)
    ok(fields(desk, task, {"urgency": "low"}))
    engine.run(context(desk))
    freeze_start_heap()
    reader, admin, writer = scene.reader.browser, scene.admin.browser, scene.writer.browser
    org = desk.org
    offer = new_id()
    calls = {
        "GET rule-catalog": lambda: reader.get(f"/v1/orgs/{org}/rule-catalog"),
        "GET rules": lambda: reader.get(f"/v1/orgs/{org}/rules", params={"limit": "200"}),
        "GET rules archived": lambda: reader.get(f"/v1/orgs/{org}/rules", params={"archived": "true", "limit": "200"}),
        "GET rule": lambda: reader.get(f"/v1/orgs/{org}/rules/{saved}"),
        "GET rule runs": lambda: reader.get(f"/v1/orgs/{org}/rules/{saved}/runs", params={"limit": "200"}),
        "GET task rule-runs": lambda: reader.get(f"/v1/tasks/{tasks[0]}/rule-runs", params={"limit": "200"}),
        "GET task offers": lambda: reader.get(f"/v1/tasks/{tasks[0]}/offers", params={"limit": "200"}),
        "PUT rule": lambda: admin.put(
            f"/v1/orgs/{org}/rules/{saved}",
            json=spec("task_created", {"kind": "field", "field": "urgency", "value": "high"}),
        ),
        "POST archive": lambda: admin.post(f"/v1/orgs/{org}/rules/{saved}/archive", json={}),
        "POST answer": lambda: writer.post(f"/v1/tasks/{task}/offers/{offer}/answer", json={"answer": "taken"}),
        "PUT fields": lambda: writer.put(f"/v1/tasks/{task}/fields", json={"urgency": "urgent"}),
    }
    results = {label: _measure(label, send) for label, send in calls.items()}
    # the job: one run per step on a task of the topic, each run its own transaction
    timing.TIMINGS = timing.Timings()
    for index in range(200):
        ok(fields(desk, tasks[index], {"points": index % 50}))
        with timing.attributed("automation.rules"):
            engine.run(context(desk))
    job = timing.TIMINGS.snapshot()
    job_over = sum(item.over for item in job.statements)
    job_worst = max([item.largest for item in job.statements] or [0.0])
    print(f"job automation.rules: 200 passes, longest statement {job_worst * 1000:.1f} ms, over {job_over}")  # noqa: T201
    assert {label: over for label, (_longest, over, _lines) in results.items() if over} == {}
    assert job_over == 0
