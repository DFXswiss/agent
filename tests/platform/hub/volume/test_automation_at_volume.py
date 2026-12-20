"""U-HUB-automation-volume (rule E-87, ADR-1191; work package WM-14): every route of the automation area, the write of
the fields route a rule's action goes through and a step of the job `automation.rules`, at a volume like production's
- a topic of `TASKS` tasks, `RULES` rules of the organization (the most it keeps, the archived ones included), `RUNS`
runs and `OFFERS` offers -, judged by the hub's own figures of every single request and statement
(`agent_hub.http.timing`) against 100 ms: `WARM` warm requests per route after the first ones, the heap frozen as the
served hub freezes it (`agent_hub.app.freeze_start_heap`), the seeded tables vacuumed and analysed first.

Heavy (it builds hundreds of thousands of rows): it runs only where `-m volume` names it, by hand with the other
volume tests (`make platform-volume`; `tests/platform/conftest.py`, `deselect_volume`). Its figures are in
`docs/platform/hub-call-inventory.md` (M61)."""

from __future__ import annotations

import os
import time
from datetime import timedelta
from typing import Any

import psycopg
import psycopg.conninfo
import pytest

from agent_hub.app import freeze_start_heap
from agent_hub.automation import engine
from agent_hub.http import timing
from tests.platform.hub.automation.conftest import desk, discovered, fresh_state, published, world
from tests.platform.hub.automation.support import capture, context, fields, ok, rule, spec
from tests.platform.hub.orgs.support import new_id
from tests.platform.hub.tasks.support import Desk

pytestmark = [pytest.mark.volume, pytest.mark.timeout(3600)]
__all__ = ["desk", "discovered", "fresh_state", "published", "world"]  # the fixtures of the automation suites

TASKS = 100_000
RULES = 2000
LIVE = 200
RUNS = 500_000
OFFERS = 20_000
WARM = 1000
BOUND = timing.BUDGET_SECONDS


def _seed(desk: Desk, topic: str, saved: str, template: str) -> list[str]:
    """`TASKS` tasks of one topic, `RULES` rules (`LIVE` of them not archived), `RUNS` runs spread over the rules and
    the tasks, `OFFERS` offers; the IDs of some tasks."""
    scene, now = desk.scene, desk.hub.clock()
    with desk.hub.pool.connection() as connection:
        database = connection.execute("SELECT current_database()").fetchone()[0]
    # as the superuser of the test server, which owns the tables, with the triggers off (as the volume scene copies its
    # rows, `tests/platform/hub/volume/scene.py`): each task gets the number and the rank its triggers would give it,
    # and the organization's counters move past them, so every later task is numbered and ranked after them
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
        # copies of a task the hub created (every column its triggers filled), with an ID, number and rank of their own
        columns = [
            row[0]
            for row in owner.execute(
                "SELECT column_name FROM information_schema.columns WHERE table_schema = 'hub' AND table_name = 'task'"
                " AND column_name NOT IN ('id', 'number', 'rank', 'topic_id') ORDER BY ordinal_position"
            ).fetchall()
        ]
        listed = ", ".join(columns)
        owner.execute(
            f"INSERT INTO hub.task (id, number, rank, topic_id, {listed}) SELECT public.uuid_v7(), %s + g,"
            f" hub.rank_head(%s + g), %s, {', '.join(f't.{name}' for name in columns)}"
            " FROM generate_series(1, %s) g, hub.task t WHERE t.id = %s",
            (last, head, topic, TASKS, template),
        )
        owner.execute(
            "UPDATE hub.task_counter SET last = last + %s, rank_last = rank_last + %s WHERE org_id = %s",
            (TASKS, TASKS, desk.org),
        )
    with psycopg.connect(dsn) as connection, connection.transaction():
        connection.execute(
            "INSERT INTO hub.automation_rule (id, org_id, topic_id, trigger, condition, actions, state, version,"
            " saved_by, saved_at, created_by, created_at, archived_by, archived_at)"
            " SELECT public.uuid_v7(), %s, NULL, 'task_created', '{}'::jsonb, '[{\"kind\": \"offer\"}]'::jsonb,"
            " CASE WHEN g <= %s THEN 'disabled' ELSE 'archived' END, 1, %s, %s, %s, %s,"
            " CASE WHEN g <= %s THEN NULL ELSE %s::uuid END, CASE WHEN g <= %s THEN NULL ELSE %s::timestamptz END"
            " FROM generate_series(1, %s) g",
            (desk.org, LIVE - 2, scene.admin.id, now, scene.admin.id, now, LIVE - 2, scene.admin.id, LIVE - 2, now,
             RULES - 2),
        )  # fmt: skip
        tasks = [row[0] for row in connection.execute(
            "SELECT id FROM hub.task WHERE topic_id = %s ORDER BY id LIMIT 1100", (topic,)
        ).fetchall()]  # fmt: skip
        connection.execute(
            "INSERT INTO hub.automation_run (id, rule_id, rule_version, org_id, wg_id, task_id, trigger, seq,"
            " event_key, chain_id, depth, outcome, acted_as, at)"
            " SELECT public.uuid_v7(), CASE WHEN g %% 2 = 0 THEN %s::uuid ELSE public.uuid_v7() END, 1, %s, %s,"
            " (%s::uuid[])[1 + g %% 1000], 'task_created', g, 'seq:' || g, public.uuid_v7(), 0, 'done', %s, %s"
            " FROM generate_series(1, %s) g",
            (saved, desk.org, desk.wg, tasks, scene.admin.id, now, RUNS),
        )
        connection.execute(
            "INSERT INTO hub.automation_offer (id, rule_id, run_id, org_id, wg_id, task_id, offered_to, created_at,"
            " state, answered_by, answered_at)"
            " SELECT public.uuid_v7(), %s, public.uuid_v7(), %s, %s, (%s::uuid[])[1 + g %% 1000], %s, %s,"
            " 'dismissed', %s, %s FROM generate_series(1, %s) g",
            (saved, desk.org, desk.wg, tasks, scene.writer.id, now, scene.writer.id, now, OFFERS),
        )
    with psycopg.connect(dsn, autocommit=True) as owner:
        for table in ("task", "automation_rule", "automation_run", "automation_offer", "audit"):
            owner.execute(f"VACUUM (ANALYZE) hub.{table}")
    return [str(task) for task in tasks]


def _offers(desk: Desk, saved: str, tasks: list[str]) -> list[tuple[str, str]]:
    """An open offer on each of `WARM` + 3 tasks of the seed, as the job records one; `(task, offer)`."""
    found = [(task, new_id()) for task in tasks[: WARM + 3]]
    now = desk.hub.clock()
    with desk.hub.pool.connection() as connection, connection.transaction():
        connection.execute(
            "INSERT INTO hub.automation_offer (id, rule_id, run_id, org_id, wg_id, task_id, offered_to, created_at,"
            " state) SELECT o, %s, public.uuid_v7(), %s, %s, t, %s, %s, 'open'"
            " FROM unnest(%s::uuid[], %s::uuid[]) AS x(t, o)",
            (saved, desk.org, desk.wg, desk.scene.writer.id, now, [t for t, _ in found], [o for _, o in found]),
        )
    return found


def _measure(desk: Desk, label: str, send: Any, status: int, count: int = WARM) -> tuple[float, int, list[str]]:
    """Three first requests, then `WARM` warm ones, each answered `status` (the hub's clock moves 200 ms before each,
    so no bucket of the rate limit runs dry); the longest request and statement and the number over the bound by the
    hub's figures."""

    def one(index: int) -> None:
        desk.hub.clock._now += timedelta(milliseconds=200)
        response = send(index)
        assert response.status_code == status, (label, response.status_code, response.text[:200])

    timing.TIMINGS = timing.Timings()
    for index in range(3):
        one(index)
    first = timing.TIMINGS.snapshot()
    cold = max([item.largest for item in first.routes] or [0.0])
    cold_over = sum(item.over for item in first.routes) + sum(item.over for item in first.statements)
    timing.TIMINGS = timing.Timings()
    started = time.perf_counter()
    for index in range(3, 3 + count):
        one(index)
    elapsed = time.perf_counter() - started
    print(f"{label}: first three requests, longest {cold * 1000:.1f} ms, over {cold_over}")
    found = timing.TIMINGS.snapshot()
    assert found.failures == first.failures == 0
    over = cold_over + sum(item.over for item in found.routes) + sum(item.over for item in found.statements)
    longest = max([item.largest for item in found.routes] or [0.0])
    worst = sorted(found.statements, key=lambda item: -item.largest)[:3]
    lines = [f"{item.owner} {item.shape} {item.largest * 1000:.1f} ms" for item in worst]
    print(f"{label}: {count} warm requests in {elapsed:.1f} s, longest {longest * 1000:.1f} ms, over {over}")
    for line in lines:
        print(f"  statement {line}")
    return longest, over, lines


def test_every_call_holds_the_bound_at_volume(desk: Desk) -> None:
    scene = desk.scene
    topic = new_id()
    scene.post(scene.writer, scene.org_event(scene.writer, "topic.profile", ref=topic))
    saved = rule(desk, spec("task_created", {"kind": "field", "field": "urgency", "value": "high"}))
    rule(desk, spec("field_changed", {"kind": "field", "field": "urgency", "value": "high"}, field="points"))
    task = capture(desk)  # the organization's counters exist before the seed moves them
    tasks = _seed(desk, topic, saved, task)
    ok(fields(desk, task, {"urgency": "low"}))
    engine.run(context(desk))
    freeze_start_heap()
    reader, admin, writer = scene.reader.browser, scene.admin.browser, scene.writer.browser
    org = desk.org
    urgencies = ("low", "normal", "high", "urgent")
    # an open offer on each of the first tasks, each answered once by the warm requests of the answer
    offers = _offers(desk, saved, tasks)
    calls: dict[str, tuple[Any, int]] = {
        "GET rule-catalog": (lambda _i: reader.get(f"/v1/orgs/{org}/rule-catalog"), 200),
        "GET rules": (lambda _i: reader.get(f"/v1/orgs/{org}/rules", params={"limit": "200"}), 200),
        "GET rules archived": (
            lambda _i: reader.get(f"/v1/orgs/{org}/rules", params={"archived": "true", "limit": "200"}),
            200,
        ),
        "GET rule": (lambda _i: reader.get(f"/v1/orgs/{org}/rules/{saved}"), 200),
        "GET rule runs": (
            lambda _i: reader.get(f"/v1/orgs/{org}/rules/{saved}/runs", params={"workgroup": desk.wg, "limit": "200"}),
            200,
        ),
        "GET task rule-runs": (
            lambda _i: reader.get(f"/v1/tasks/{tasks[0]}/rule-runs", params={"limit": "200"}),
            200,
        ),
        "GET task offers": (lambda _i: reader.get(f"/v1/tasks/{tasks[0]}/offers", params={"limit": "200"}), 200),
        # a real save each time: the urgency of its action alternates, so every request writes a version
        "PUT rule": (
            lambda i: admin.put(
                f"/v1/orgs/{org}/rules/{saved}",
                json=spec("task_created", {"kind": "field", "field": "urgency", "value": urgencies[i % 4]}),
            ),
            200,
        ),
        "POST answer": (
            lambda i: writer.post(f"/v1/tasks/{offers[i][0]}/offers/{offers[i][1]}/answer", json={"answer": "taken"}),
            200,
        ),
        # the write a rule's action goes through, a real change each time
        "PUT fields": (lambda i: writer.put(f"/v1/tasks/{task}/fields", json={"urgency": urgencies[i % 4]}), 200),
    }
    results = {label: _measure(desk, label, send, status) for label, (send, status) in calls.items()}
    # a real archive each time, of the disabled rules of the seed (all the organization keeps besides the two above)
    live = [row[0] for row in desk.rows("SELECT id::text FROM hub.automation_rule WHERE state = 'disabled'")]
    results["POST archive"] = _measure(
        desk,
        "POST archive",
        lambda i: admin.post(f"/v1/orgs/{org}/rules/{live[i]}/archive", json={}),
        200,
        count=len(live) - 3,
    )
    # the job: one run per step on a task of the topic, each run its own transaction
    timing.TIMINGS = timing.Timings()
    for index in range(200):
        desk.hub.clock._now += timedelta(milliseconds=200)
        ok(fields(desk, tasks[index], {"points": index % 50}))
        with timing.attributed("automation.rules"):
            engine.run(context(desk))
    job = timing.TIMINGS.snapshot()
    job_over = sum(item.over for item in job.statements)
    job_worst = max([item.largest for item in job.statements] or [0.0])
    print(f"job automation.rules: 200 passes, longest statement {job_worst * 1000:.1f} ms, over {job_over}")
    assert {label: over for label, (_longest, over, _lines) in results.items() if over} == {}
    assert job_over == 0


IDLE_RUNS = 500_000


def test_the_throttle_reads_at_most_its_bound_however_many_runs_did_not_act(desk: Desk) -> None:
    """The throttle's count (`engine.THROTTLE_SQL`) over a rule with `IDLE_RUNS` runs `not_matched` and 2 x `THROTTLE`
    runs that acted, all within the last hour in one workgroup: the plan reads the partial index `automation_run_recent`
    and at most `THROTTLE` of its entries, not the runs that did not act."""
    saved = rule(desk, spec("task_created", {"kind": "field", "field": "urgency", "value": "high"}))
    task = capture(desk)
    now = desk.hub.clock()
    with desk.hub.pool.connection() as connection:
        database = connection.execute("SELECT current_database()").fetchone()[0]
    dsn = psycopg.conninfo.make_conninfo(os.environ["AGENT_HUB_TEST_POSTGRES"], dbname=database)
    with psycopg.connect(dsn) as owner, owner.transaction():
        owner.execute("SET LOCAL session_replication_role = replica")
        owner.execute(
            "INSERT INTO hub.automation_run (id, rule_id, rule_version, org_id, wg_id, task_id, trigger, seq,"
            " event_key, chain_id, depth, outcome, acted_as, at)"
            " SELECT gen_random_uuid(), %s, 1, %s, %s, %s, 'task_created', g, 'seq:' || g, gen_random_uuid(), 0,"
            " CASE WHEN g <= %s THEN 'done' ELSE 'not_matched' END, %s, %s - (g || ' ms')::interval"
            " FROM generate_series(1, %s) g",
            (
                saved,
                desk.org,
                desk.wg,
                task,
                2 * engine.THROTTLE,
                desk.scene.admin.id,
                now,
                IDLE_RUNS + 2 * engine.THROTTLE,
            ),
        )
    with psycopg.connect(dsn, autocommit=True) as owner:
        owner.execute("VACUUM (ANALYZE) hub.automation_run")
    values = (saved, desk.wg, now - engine.THROTTLE_WINDOW, engine.THROTTLE)
    with desk.hub.pool.connection() as connection:
        plan = connection.execute(f"EXPLAIN (ANALYZE, BUFFERS, FORMAT JSON) {engine.THROTTLE_SQL}", values).fetchone()
        text = connection.execute(f"EXPLAIN (ANALYZE, BUFFERS) {engine.THROTTLE_SQL}", values).fetchall()
        (count,) = connection.execute(engine.THROTTLE_SQL, values).fetchone() or (None,)
    print("\n".join(row[0] for row in text))
    scans: list[dict[str, Any]] = []

    def walk(node: dict[str, Any]) -> None:
        if "Index Name" in node:
            scans.append(node)
        for child in node.get("Plans", []):
            walk(child)

    root = plan[0][0]["Plan"]
    walk(root)
    assert count == engine.THROTTLE
    assert [(scan["Index Name"], scan["Actual Rows"]) for scan in scans] == [("automation_run_recent", engine.THROTTLE)]
    assert root["Shared Hit Blocks"] + root.get("Shared Read Blocks", 0) < 50


SPREAD_RUNS = 200_000


def _workgroups(desk: Desk, count: int, saved: str) -> list[str]:
    """`count` - 1 further workgroups of the organization the scene's people read as they read the scene's own, copies
    of its rows; `SPREAD_RUNS` runs of the rule spread over all of them in turn, and one workgroup more without a run;
    the workgroups with runs, the one without last."""
    with desk.hub.pool.connection() as connection:
        database = connection.execute("SELECT current_database()").fetchone()[0]
    dsn = psycopg.conninfo.make_conninfo(os.environ["AGENT_HUB_TEST_POSTGRES"], dbname=database)
    with psycopg.connect(dsn) as owner, owner.transaction():
        owner.execute(
            "CREATE OR REPLACE FUNCTION public.uuid_v7() RETURNS uuid LANGUAGE sql VOLATILE AS $$ SELECT"
            " (lpad(to_hex((extract(epoch FROM clock_timestamp()) * 1000)::bigint), 12, '0') || '7'"
            " || substr(md5(random()::text), 1, 3) || '8' || substr(md5(random()::text), 1, 15))::uuid $$"
        )
        owner.execute("SET LOCAL session_replication_role = replica")
        added = [row[0] for row in owner.execute(
            "INSERT INTO hub.wg (id, org_id, is_default, created_seq, archived_seq) SELECT public.uuid_v7(), org_id,"
            " FALSE, created_seq, NULL FROM hub.wg, generate_series(1, %s) WHERE id = %s RETURNING id::text",
            (count, desk.wg),
        ).fetchall()]  # fmt: skip
        owner.execute(
            "INSERT INTO hub.wg_access (wg_id, user_id, access, granted_seq, revoked_seq) SELECT w, a.user_id,"
            " a.access, a.granted_seq, a.revoked_seq FROM hub.wg_access a, unnest(%s::uuid[]) w WHERE a.wg_id = %s",
            (added, desk.wg),
        )
        spread = [desk.wg, *added[: count - 1]]
        (task,) = owner.execute("SELECT id FROM hub.task WHERE wg_id = %s LIMIT 1", (desk.wg,)).fetchone() or (None,)
        owner.execute(
            "INSERT INTO hub.automation_run (id, rule_id, rule_version, org_id, wg_id, task_id, trigger, seq,"
            " event_key, chain_id, depth, outcome, acted_as, at)"
            " SELECT public.uuid_v7(), %s, 1, %s, (%s::uuid[])[1 + g %% %s], %s, 'task_created', g, 'seq:' || g,"
            " public.uuid_v7(), 0, 'done', %s, %s FROM generate_series(1, %s) g",
            (saved, desk.org, spread, count, task, desk.scene.admin.id, desk.hub.clock(), SPREAD_RUNS),
        )
    with psycopg.connect(dsn, autocommit=True) as owner:
        for table in ("wg", "wg_access", "automation_run"):
            owner.execute(f"VACUUM (ANALYZE) hub.{table}")
    return [*spread, added[-1]]


@pytest.mark.parametrize("count", [1, 100, 400, 1000])
def test_the_runs_of_a_rule_hold_the_bound_over_many_workgroups(desk: Desk, count: int) -> None:
    """`GET /v1/orgs/{org}/rules/{rule}/runs?workgroup`: one statement whatever the organization holds - with 1, 100,
    400 and 1,000 workgroups the reader reads, `SPREAD_RUNS` runs of the rule over them, a page of the scene's own
    workgroup, of the busiest other one and of one without a run."""
    saved = rule(desk, spec("task_created", {"kind": "field", "field": "urgency", "value": "high"}))
    capture(desk)
    named = _workgroups(desk, count, saved)
    freeze_start_heap()
    reader, path = desk.scene.reader.browser, f"/v1/orgs/{desk.org}/rules/{saved}/runs"
    cases = {"own": named[0], "other": named[-2], "empty": named[-1]}
    results = {}
    for label, wg in cases.items():
        results[label] = _measure(
            desk,
            f"GET rule runs, {count} workgroups, {label}",
            lambda _i, wg=wg: reader.get(path, params={"workgroup": wg, "limit": "200"}),
            200,
            count=200,
        )
    assert {label: over for label, (_longest, over, _lines) in results.items() if over} == {}
