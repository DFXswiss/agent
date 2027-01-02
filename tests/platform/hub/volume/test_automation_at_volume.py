"""U-HUB-automation-volume (rule E-87, ADR-1191; work package WM-14): every route of the automation area, the write of
the fields route a rule's action goes through and a step of the job `automation.rules`, at a volume like production's
- a topic of `TASKS` tasks, `RULES` rules of the organization (the most it keeps, the archived ones included), `RUNS`
runs and `OFFERS` offers -, judged by the hub's own figures of every single request and statement
(`agent_hub.http.timing`) against the maximum: `WARM` warm requests per route after the first ones, the heap frozen as
the served hub freezes it (`agent_hub.app.freeze_start_heap`), the seeded tables vacuumed and analysed first. A time
over the bound is reported and fails nothing (ADR-3753, `overrun.py`); a failure of the hub's measurement and every
check of what the software does still fail the test.

Heavy (it builds hundreds of thousands of rows): it runs only where `-m volume` names it, by hand with the other
volume tests (`make platform-volume`; `tests/platform/conftest.py`, `deselect_volume`). Its figures are in
`docs/platform/hub-call-inventory/M-PR1837.md`."""

from __future__ import annotations

import os
import threading
import time
from datetime import timedelta
from typing import Any

import psycopg
import psycopg.conninfo
import pytest

from agent_hub.app import freeze_start_heap
from agent_hub.automation import engine
from agent_hub.http import maximum, timing
from tests.platform.hub.automation.conftest import desk, discovered, fresh_state, published, world
from tests.platform.hub.automation.support import capture, context, fields, ok, rule, spec
from tests.platform.hub.orgs.support import new_id
from tests.platform.hub.tasks.support import Desk
from tests.platform.hub.volume import overrun

pytestmark = [pytest.mark.volume, pytest.mark.timeout(3600)]
__all__ = ["desk", "discovered", "fresh_state", "published", "world"]  # the fixtures of the automation suites

TASKS = 100_000
RULES = 2000
LIVE = 200
RUNS = 500_000
OFFERS = 20_000
WARM = 1000
BOUND = maximum.DEFAULT_SECONDS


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
            " saved_by, saved_at, created_by, created_at, archived_by, archived_at, since_seq)"
            " SELECT public.uuid_v7(), %s, NULL, 'task_created', '{}'::jsonb, '[{\"kind\": \"offer\"}]'::jsonb,"
            " CASE WHEN g <= %s THEN 'disabled' ELSE 'archived' END, 1, %s, %s, %s, %s,"
            " CASE WHEN g <= %s THEN NULL ELSE %s::uuid END, CASE WHEN g <= %s THEN NULL ELSE %s::timestamptz END, 0"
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


def _over(results: dict[str, tuple[float, int, list[str]]], more: list[str] | None = None) -> None:
    """Report the calls of `results` with a request or statement over the bound, and the lines `more`; never fail
    (ADR-3753, `overrun.py`)."""
    lines = [
        f"{label}: {over} over, longest {longest * 1000:.1f} ms"
        for label, (longest, over, _lines) in results.items()
        if over
    ]
    overrun.report("requests or statements over the maximum", [*lines, *(more or [])])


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
        "GET task rule-runs, the oldest first": (
            lambda _i: reader.get(f"/v1/tasks/{tasks[0]}/rule-runs", params={"limit": "200", "sort": "oldest"}),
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
    _over(results, [f"job automation.rules: {job_over} statements over"] if job_over else [])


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
    _over(results)


WATCHERS = 200
SUBTASKS = 49
FIRES = 200
OTHER_WRITES = 1000


def _watchers(desk: Desk, task: str, count: int) -> list[str]:
    """`count` further people of the organization who read the scene's workgroup as the reader does and watch `task`
    (copies of the reader's membership rows, as the superuser with the triggers off)."""
    with desk.hub.pool.connection() as connection:
        database = connection.execute("SELECT current_database()").fetchone()[0]
    dsn = psycopg.conninfo.make_conninfo(os.environ["AGENT_HUB_TEST_POSTGRES"], dbname=database)
    people = [new_id() for _ in range(count)]
    reader = desk.scene.reader.id
    with psycopg.connect(dsn) as owner, owner.transaction():
        owner.execute("SET LOCAL session_replication_role = replica")
        owner.execute(
            "INSERT INTO hub.org_member (org_id, principal_id, kind, role, joined_seq, removed_seq) SELECT org_id, p,"
            " kind, role, joined_seq, NULL FROM hub.org_member, unnest(%s::uuid[]) p WHERE org_id = %s AND"
            " principal_id = %s",
            (people, desk.org, reader),
        )
        owner.execute(
            "INSERT INTO hub.wg_access (wg_id, user_id, access, granted_seq, revoked_seq) SELECT wg_id, p, access,"
            " granted_seq, NULL FROM hub.wg_access, unnest(%s::uuid[]) p WHERE wg_id = %s AND user_id = %s",
            (people, desk.wg, reader),
        )
        owner.execute(
            "INSERT INTO hub.task_watcher (id, task_id, org_id, user_id, since, source) SELECT gen_random_uuid(), t.id,"
            " t.org_id, p, now(), 'manual' FROM hub.task t, unnest(%s::uuid[]) p WHERE t.id = %s",
            (people, task),
        )
    return people


def _ten(sprint: str | None, person: str, urgency: str, points: int, watcher: str) -> list[dict[str, Any]]:
    """Ten distinct actions, the catalog's most: a sprint (the story's sub-tasks follow it), three fields, an
    assignment, a watch, three notices (the assignee, the reporter, every watcher) and an offer."""
    return [
        {"kind": "field", "field": "sprint_id", "value": sprint},
        {"kind": "field", "field": "urgency", "value": urgency},
        {"kind": "field", "field": "points", "value": points},
        {"kind": "field", "field": "estimate_seconds", "value": points * 3600},
        {"kind": "assign", "to": person},
        {"kind": "watch", "who": watcher},
        {"kind": "notify", "to": "assignee"},
        {"kind": "notify", "to": "reporter"},
        {"kind": "notify", "to": "watchers"},
        {"kind": "offer"},
    ]


def _maxima(desk: Desk) -> tuple[str, str]:
    """`(story, other)`: a story in a Scrum topic with `SUBTASKS` sub-tasks and `WATCHERS` more watchers, two rules of
    ten actions on it that fire in turn on its start and its due day, and another member's task."""
    from tests.platform.hub.sprints.support import scrum, sprint_of, task_of  # noqa: PLC0415

    scene = desk.scene
    board, topic_id = scrum(desk)
    sprint = sprint_of(desk, board)
    story = task_of(desk, "story")
    ok(fields(desk, story, {"topic_id": topic_id}))
    for _ in range(SUBTASKS):
        task_of(desk, "subtask", story)
    other = capture(desk, scene.admin)
    _watchers(desk, story, WATCHERS)
    rule(desk, spec("field_changed", *_ten(sprint, scene.admin.id, "high", 3, scene.reader.id), field="start_date"))
    rule(desk, spec("field_changed", *_ten(None, scene.writer.id, "low", 5, scene.admin.id), field="due_date"))
    return story, other


def test_a_run_at_the_catalogs_maxima_holds_the_locks_briefly(desk: Desk, monkeypatch: pytest.MonkeyPatch) -> None:
    """Two rules of ten actions each fire in turn on a story with `SUBTASKS` sub-tasks (the most a sprint takes along
    with its parent) and `WATCHERS` watchers who all read it: each run moves the story and its sub-tasks into a sprint
    or out of it, sets three fields, assigns, adds a watch, tells every watcher, the assignee and the reporter, and
    offers an agent. Meanwhile another member changes another task `OTHER_WRITES` times. Measured: each run's
    transaction, the time it holds the audit lock and the task's row lock (from the end of its reads, `engine._plan`,
    before its first write, to its commit, an upper bound), and the other member's requests - each over the maximum is
    reported, never a failure (ADR-3753)."""
    scene = desk.scene
    story, other = _maxima(desk)
    freeze_start_heap()
    holds: list[float] = []
    totals: list[float] = []
    planned: dict[str, float] = {}
    original_plan, original_try = engine._plan, engine._try

    def plan(*args: Any) -> Any:
        found = original_plan(*args)
        planned["at"] = time.perf_counter()
        return found

    def attempt(*args: Any, **kwargs: Any) -> Any:
        planned.clear()
        started = time.perf_counter()
        found = original_try(*args, **kwargs)
        ended = time.perf_counter()
        totals.append(ended - started)
        if "at" in planned:
            holds.append(ended - planned["at"])
        return found

    monkeypatch.setattr(engine, "_plan", plan)
    monkeypatch.setattr(engine, "_try", attempt)
    others: list[float] = []
    failures: list[BaseException] = []

    def write_other() -> None:
        try:
            for index in range(OTHER_WRITES):
                desk.hub.clock._now += timedelta(milliseconds=100)
                started = time.perf_counter()
                response = scene.admin.browser.put(f"/v1/tasks/{other}/fields", json={"points": index % 50})
                others.append(time.perf_counter() - started)
                assert response.status_code == 200, response.text
        except BaseException as error:
            failures.append(error)

    timing.TIMINGS = timing.Timings()
    thread = threading.Thread(target=write_other)
    thread.start()
    days = {"start_date": ("2026-12-01", "2026-12-02"), "due_date": ("2026-12-10", "2026-12-11")}
    fired = 0
    while thread.is_alive() or fired < FIRES:
        desk.hub.clock._now += timedelta(milliseconds=100)
        name = ("start_date", "due_date")[fired % 2]
        ok(fields(desk, story, {name: days[name][(fired // 2) % 2]}))
        engine.run(context(desk))
        fired += 1
    thread.join(600)
    assert failures == []
    done = _report(desk, story, fired, (totals, holds, others))
    assert done >= FIRES - 1


CHILD_HISTORY = 100
MOVERS = engine.WINDOW
MOVER_HISTORY = 200
OTHER_ROWS = 200_000
_ROWS = (
    "INSERT INTO hub.audit (seq, at, actor_kind, action, result, org_id, wg_id, task_id, target_kind, target_id,"
    " detail, prev_hash, hash)"
    " SELECT top.seq + g, date_trunc('milliseconds', %(at)s::timestamptz), 'hub', 'task.fields', 'ok', %(org)s,"
    " %(wg)s, (%(tasks)s::uuid[])[1 + (g - 1) %% cardinality(%(tasks)s::uuid[])], 'task',"
    " (%(tasks)s::uuid[])[1 + (g - 1) %% cardinality(%(tasks)s::uuid[])]::text, {detail},"
    " md5((top.seq + g - 1)::text) || md5((-(top.seq + g - 1))::text),"
    " md5((top.seq + g)::text) || md5((-(top.seq + g))::text)"
    " FROM generate_series(1, %(rows)s) g CROSS JOIN (SELECT max(seq) AS seq FROM hub.audit) top"
)
"""`rows` audit rows `task.fields` of `tasks` in turn after the newest row, each with `detail` (an SQL expression of
`g`, the row's number)."""
HISTORY = (
    "CASE WHEN g <= cardinality(%(tasks)s::uuid[]) THEN jsonb_build_object('parent_id', %(first)s::text)"
    " ELSE jsonb_build_object('urgency', 'high') END"
)
"""A history: the first row of each task names `first` as its parent, every later one another field - its newest move
lies far back (the most the first form read per moved task)."""
MOVES = "jsonb_build_object('parent_id', %(to)s::text, 'from_parent_id', %(first)s::text)"
"""Moves from `first` to `to`."""
FIRST_FORM = (
    "SELECT count(*), bool_or(a.action = 'task.fields' AND a.detail ? 'parent_id'"
    "  AND (SELECT b.detail ->> 'parent_id' FROM hub.audit b WHERE b.task_id = a.task_id"
    "  AND b.seq <= %(seq)s AND b.action = 'task.fields'"
    "  AND b.detail ? 'parent_id' ORDER BY b.seq DESC LIMIT 1) = %(parent)s::text)"
    " FROM (SELECT task_id, action, detail FROM hub.audit WHERE org_id = %(org)s AND seq > %(seq)s"
    "  ORDER BY seq LIMIT %(cap)s) a"
)
"""The first form of `engine.MOVED_AWAY_SQL` (head 3ab1a0c), measured for comparison only: the parent as of the
completion of every moved task, read from its history."""


def _dsn(desk: Desk) -> str:
    """The superuser's connection string of the test's database."""
    with desk.hub.pool.connection() as connection:
        database = connection.execute("SELECT current_database()").fetchone()[0]
    return psycopg.conninfo.make_conninfo(os.environ["AGENT_HUB_TEST_POSTGRES"], dbname=database)


def _copies(owner: Any, desk: Desk, template: str, *, count: int, parent: str) -> list[str]:
    """`count` copies of the task `template` (every column its triggers filled, its status and state too), each a child
    of `parent`, with a number and a rank of their own; their IDs."""
    last, head = owner.execute(
        "SELECT last, rank_last FROM hub.task_counter WHERE org_id = %s", (desk.org,)
    ).fetchone()  # fmt: skip
    columns = [row[0] for row in owner.execute(
        "SELECT column_name FROM information_schema.columns WHERE table_schema = 'hub' AND table_name = 'task'"
        " AND column_name NOT IN ('id', 'number', 'rank', 'parent_id') ORDER BY ordinal_position"
    ).fetchall()]  # fmt: skip
    listed = ", ".join(columns)
    found = [str(row[0]) for row in owner.execute(
        f"INSERT INTO hub.task (id, number, rank, parent_id, {listed}) SELECT public.uuid_v7(), %s + g,"
        f" hub.rank_head(%s + g), %s, {', '.join(f't.{name}' for name in columns)}"
        " FROM generate_series(1, %s) g, hub.task t WHERE t.id = %s RETURNING id",
        (last, head, parent, count, template),
    ).fetchall()]  # fmt: skip
    owner.execute(
        "UPDATE hub.task_counter SET last = last + %s, rank_last = rank_last + %s WHERE org_id = %s",
        (count, count, desk.org),
    )
    return found


def _rows(desk: Desk, detail: str, values: dict[str, Any]) -> None:
    """Audit rows of `_ROWS` as the superuser with the triggers off (as the volume scene copies its rows)."""
    with psycopg.connect(_dsn(desk)) as owner, owner.transaction():
        owner.execute("SET LOCAL session_replication_role = replica")
        owner.execute(_ROWS.format(detail=detail), {"at": desk.hub.clock(), "org": desk.org, "wg": desk.wg, **values})


def _family(desk: Desk, done: str, parent: str, mover: str, before: str) -> list[str]:
    """`CHILDREN_MAX` - 2 more completed children of `parent` (copies of `done`) and `MOVERS` children of `before`
    (copies of `mover`), each with its history; the movers' IDs."""
    from agent_hub.workitems.task_fields import CHILDREN_MAX  # noqa: PLC0415

    with psycopg.connect(_dsn(desk)) as owner, owner.transaction():
        owner.execute(
            "CREATE OR REPLACE FUNCTION public.uuid_v7() RETURNS uuid LANGUAGE sql VOLATILE AS $$ SELECT"
            " (lpad(to_hex((extract(epoch FROM clock_timestamp()) * 1000)::bigint), 12, '0') || '7'"
            " || substr(md5(random()::text), 1, 3) || '8' || substr(md5(random()::text), 1, 15))::uuid $$"
        )
        owner.execute("SET LOCAL session_replication_role = replica")
        children = _copies(owner, desk, done, count=CHILDREN_MAX - 2, parent=parent)
        movers = _copies(owner, desk, mover, count=MOVERS, parent=before)
    _rows(desk, HISTORY, {"tasks": children, "first": parent, "rows": len(children) * CHILD_HISTORY})
    _rows(desk, HISTORY, {"tasks": movers, "first": before, "rows": len(movers) * MOVER_HISTORY})
    return movers


def _alone(desk: Desk, last: str, completed: int) -> tuple[list[float], list[Any]]:
    """`engine._children` on the completion, three times on one connection: the times and the events."""
    row = {"task_id": last, "seq": completed, "org_id": desk.org}
    base = {"seq": completed, "task": last, "org": desk.org, "person": None, "cause": None}
    times: list[float] = []
    with desk.hub.pool.connection() as connection:
        for _ in range(3):
            started = time.perf_counter()
            found = engine._children(connection, row, base)
            times.append(time.perf_counter() - started)
    return times, found


def _plans(desk: Desk, parent: str, completed: int) -> float:
    """Print the plan of `engine.MOVED_AWAY_SQL`; the time of the first form, on a connection outside the hub's pool
    (printed, never judged by the hub's guard of statements)."""
    values = {"org": desk.org, "orgs": [desk.org], "parent": parent, "seq": completed, "cap": engine.WINDOW + 1}
    with desk.hub.pool.connection() as connection:
        plan = [row[0] for row in connection.execute(f"EXPLAIN (ANALYZE, BUFFERS) {engine.MOVED_AWAY_SQL}", values)]
        # the organization's own range of `audit_org`, never the primary key's range of every organization
        assert any("using audit_org" in line for line in plan), plan
        assert not any("audit_pkey" in line for line in plan), plan
    with psycopg.connect(_dsn(desk)) as connection:
        started = time.perf_counter()
        connection.execute(FIRST_FORM, values).fetchone()
        first_form = time.perf_counter() - started
    print("\n".join(plan))
    print(f"the first form of the read, the parent as of the completion per moved task: {first_form * 1000:.1f} ms")
    return first_form


def test_the_reads_of_children_done_hold_the_bound_at_the_most_children(desk: Desk) -> None:
    """`children_done` at its most (`engine._children`, `engine._moved_away`): the last open of a parent's
    `CHILDREN_MAX` children is completed, every child with `CHILD_HISTORY` audit rows before; then `WINDOW` - 1 moves
    of `MOVERS` other sub-tasks follow in the organization before the job reads the completion, each moved task with
    `MOVER_HISTORY` rows whose newest move lies far back, and `OTHER_ROWS` rows of another organization. The job's
    statements by the hub's own figures, and the reads timed alone - each over the maximum is reported, never a failure
    (ADR-3753); the parent fires once."""
    from tests.platform.hub.workitems.support import task_of  # noqa: PLC0415

    parent, elsewhere, before = task_of(desk, "story"), task_of(desk, "story"), task_of(desk, "story")
    last, done = task_of(desk, "subtask", parent), task_of(desk, "subtask", parent)
    ok(fields(desk, done, {"status": "completed"}))
    movers = _family(desk, done, parent, task_of(desk, "subtask", before), before)
    # no rule is enabled yet: the job moves its cursor past the seeded history at once
    engine.run(context(desk))
    saved = rule(desk, spec("children_done", {"kind": "notify", "to": "reporter"}))
    ok(fields(desk, last, {"status": "completed"}))
    (completed,) = desk.rows("SELECT max(seq) FROM hub.audit WHERE task_id = %s", last)[0]
    _rows(desk, MOVES, {"tasks": movers[: engine.WINDOW - 1], "to": elsewhere, "first": before,
                        "rows": engine.WINDOW - 1})  # fmt: skip
    # and the rows of another organization after them: the read takes the organization's own range of `audit_org`
    _rows(desk, HISTORY, {"org": new_id(), "tasks": [new_id()], "first": new_id(), "rows": OTHER_ROWS})
    with psycopg.connect(_dsn(desk), autocommit=True) as owner:
        for table in ("task", "audit"):
            owner.execute(f"VACUUM (ANALYZE) hub.{table}")
    freeze_start_heap()
    alone, found = _alone(desk, last, completed)
    assert [str(event.task) for event in found] == [parent]
    _plans(desk, parent, completed)
    timing.TIMINGS = timing.Timings()
    with timing.attributed("automation.rules"):
        while engine.run(context(desk)):
            pass
    job = timing.TIMINGS.snapshot()
    over = sum(item.over for item in job.statements)
    worst = sorted(job.statements, key=lambda item: -item.largest)[:3]
    print(
        f"children_done: the reads alone {', '.join(f'{value * 1000:.1f}' for value in alone)} ms; the job's longest"
        " statements "
        + "; ".join(f"{item.shape.text[:90]} {item.largest * 1000:.1f} ms" for item in worst)
        + f"; over the maximum {over}"
    )
    assert desk.rows("SELECT rule_id::text, outcome FROM hub.automation_run WHERE task_id = %s", parent) == [
        (saved, "done")
    ]
    slow = [f"the reads alone: longest {max(alone) * 1000:.1f} ms"] if max(alone) >= BOUND else []
    if over:
        slow.append(f"the job's statements over the maximum: {over}")
    overrun.report("children_done", slow)


Figures = tuple[list[float], list[float], list[float]]


def _report(desk: Desk, story: str, fired: int, figures: Figures) -> int:
    """Print the figures of the maxima's measurement and report each time over the bound, never a failure (ADR-3753,
    `overrun.py`): the longest run transaction, lock hold and other member's request, and the requests and statements
    over the maximum by the hub's own figures; the runs that acted."""
    totals, holds, others = (sorted(times) for times in figures)
    found = timing.TIMINGS.snapshot()
    over = sum(item.over for item in found.routes) + sum(item.over for item in found.statements)
    longest_statement = max(item.largest for item in found.statements)
    done = desk.rows("SELECT count(*) FROM hub.automation_run WHERE task_id = %s AND outcome = 'done'", story)[0][0]
    told = desk.rows("SELECT count(*) FROM hub.notification WHERE task_id = %s AND kind = 'automation.notice'", story)
    print(
        f"maxima: {fired} fires, {done} runs done, {told[0][0]} notices; run transaction longest"
        f" {totals[-1] * 1000:.1f} ms, locks held longest {holds[-1] * 1000:.1f} ms (median"
        f" {holds[len(holds) // 2] * 1000:.1f}); other member's PUT fields {len(others)}: median"
        f" {others[len(others) // 2] * 1000:.1f}, p99 {others[int(len(others) * 0.99) - 1] * 1000:.1f}, slowest"
        f" {others[-1] * 1000:.1f} ms; hub longest statement {longest_statement * 1000:.1f} ms, over the maximum {over}"
    )
    names = ("run transaction", "locks held", "other member's PUT fields")
    slow = [
        f"{name}: longest {times[-1] * 1000:.1f} ms"
        for name, times in zip(names, (totals, holds, others), strict=True)
        if times[-1] >= BOUND
    ]
    if over:
        slow.append(f"requests and statements over the maximum by the hub's figures: {over}")
    overrun.report("maxima", slow)
    return int(done)
