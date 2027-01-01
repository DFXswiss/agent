"""U-HUB-task-program-volume (ADR-1191 section 6, rule E-87; E-101): the reads that carry a task row with its stored
agent program and the writes of a combination, at a volume like production's.

**The scene.** `TASKS` tasks of one workgroup and one topic: `EPICS` epics and the others their children, most with
dates, every tenth child with the second program and its combination; beside them `OUTSIDE` tasks of the workgroup
in no topic and `OTHERS` tasks of `ORGS` other organizations. All are copies of tasks the hub created, written in SQL
with the triggers off, as `test_boards_at_volume.py` seeds; then the database is made quiet (`quiet` of
`tests/platform/hub/quiet.py`: the seeded tables vacuumed and analyzed, the autovacuum workers waited for, a checkpoint
written) and the hub's start objects frozen (`freeze_start_heap`, ADR-1300). The scene's device has room for every
session it starts (`ROOM`), so the scheduler's worker places what a creation leaves it, as in production.

**The links** are `blocks` links of every kind the timeline's summary (`agent_hub.dates.timeline.SUMMARY`) has to tell
apart, since it reads the organization's links and `hub.task_link` has no index by the organization:

- `LINKS` from a child to the next one by number, which is due later: in the topic and not late;
- as many from a child to the one before it, which begins earlier: in the topic and late where both have a day;
- one between every two neighbouring epics without a day of their own, whose bars come from their children: the
  summary reads the children's days for both ends, and these are late;
- as many as `LINKS` between two tasks outside the topic and as many from a child to such a task, which the summary
  reads and does not count;
- `FOREIGN_LINKS` between tasks of the other organizations, which it must not read row by row.

The seed counts the late links between the topic's epics and their children the plain way, every member with its bar,
and the answer's summary has to name that number.

**The calls**, each three first requests and then its warm ones, one at a time, by the hub's own figures
(`agent_hub.http.timing`): the timeline of the topic (the first page, the largest page, the children of an epic),
`GET /v1/me/open-steps`, `GET /v1/tasks/{task}`, `GET /v1/workgroups/{wg}/tasks` with the largest page, `POST /v1/tasks`
(the hub chooses the program, the second program named, the first named), `task.capture` of a session
(`POST /v1/device/operations`), and the device's reads `GET /v1/device/workgroups/{wg}/tasks` and
`GET /v1/device/tasks/{task}`. A creation is measured as a caller in production sees it: the test client does not wait
for the scheduler's worker (`scheduler_hold.unwaited`), which places the session beside the caller; ten more creations
with the waiting client show what the worker's pass adds to the client's wait. Where the trigger
`task_combination_program` exists, the statement it adds to a write of a combination is timed alone as well.

A request or a statement over its maximum (`agent_hub.http.maximum`) is reported (`overrun.report`) and fails the test
only in a measuring run (ADR-3753); a call that could not be measured fails it always. Marked `volume`: it runs alone
(`scripts/measure_response_time.py --volume`). `AGENT_HUB_PROGRAM_WARM` and `AGENT_HUB_PROGRAM_WRITES` shorten a local
run; `AGENT_HUB_PROGRAM_FIGURES` names a file that also takes the figures, since a passing run shows no output, and
`AGENT_HUB_PROGRAM_PLANS` adds the plan of the timeline's summary to them.
"""

from __future__ import annotations

import os
import time
import traceback
from collections.abc import Callable
from datetime import date, timedelta
from typing import Any
from uuid import UUID

import psycopg
import psycopg.conninfo
import pytest

from agent_hub.app import freeze_start_heap
from agent_hub.dates import timeline as timeline_code
from agent_hub.http import limits, timing
from tests.platform.hub import scheduler_hold
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.device.support import Fleet
from tests.platform.hub.models.conftest import (
    bill,
    central_images,
    desk,
    fleet,
    fresh_billing,
    fresh_binding,
    fresh_budget,
    fresh_chains,
    fresh_state,
    hub_config,
    keys,
    meter,
    op_signals,
    ops,
    outbox,
    published,
    start_credit,
    world,
)
from tests.platform.hub.models.support import Keys
from tests.platform.hub.models.test_access_candidate_rows_timing import ROOM
from tests.platform.hub.models.test_pinned import _desk
from tests.platform.hub.models.test_program_choice import FIRST, PROGRAM, SECOND, _combination, _new, ready
from tests.platform.hub.models.test_review_child_org import _no_relay
from tests.platform.hub.operations import test_task_capture
from tests.platform.hub.operations.test_task_todos import _repo
from tests.platform.hub.orgs.support import new_id
from tests.platform.hub.quiet import quiet
from tests.platform.hub.volume import overrun
from tests.platform.hub.workflows.support import capture, fields, topic

pytestmark = [pytest.mark.volume, pytest.mark.timeout(3600)]
__all__ = [
    "_no_relay",
    "bill",
    "central_images",
    "desk",
    "fleet",
    "fresh_billing",
    "fresh_binding",
    "fresh_budget",
    "fresh_chains",
    "fresh_state",
    "hub_config",
    "keys",
    "meter",
    "op_signals",
    "ops",
    "outbox",
    "published",
    "ready",
    "start_credit",
    "world",
]

TASKS = 100_000
"""The tasks of the scene's workgroup and topic (the tasks of one organization at the volume of ADR-1191 section 6)."""
EPICS = 2_000
"""The epics among them; every other task is the child of one."""
LINKS = 2_000
"""The `blocks` links of each kind between tasks of the scene's organization (module docstring, "The links")."""
OUTSIDE = 4_000
"""The tasks of the scene's workgroup in no topic: the ends of the links outside the topic."""
FOREIGN_LINKS = 20_000
"""The `blocks` links between tasks of the other organizations."""
SEEDED = ("task", "task_combination", "task_link", "audit")
"""The tables the seed fills, which `quiet` vacuums and analyzes before the first timed call."""
LATE = (
    "WITH epics AS MATERIALIZED (SELECT t.id FROM hub.task t WHERE t.org_id = %(org)s AND t.topic_id = %(topic)s"
    " AND t.issue_type = 'epic'), members AS MATERIALIZED (SELECT t.id,"
    " COALESCE(t.start_date, t.due_date, (SELECT min(COALESCE(c.start_date, c.due_date)) FROM hub.task c"
    " WHERE c.parent_id = t.id)) AS first, COALESCE(t.due_date, t.start_date,"
    " (SELECT max(COALESCE(c.due_date, c.start_date)) FROM hub.task c WHERE c.parent_id = t.id)) AS last"
    " FROM hub.task t WHERE t.id IN (SELECT id FROM epics) OR t.parent_id IN (SELECT id FROM epics))"
    " SELECT count(*), count(*) FILTER (WHERE a.last > b.first) FROM hub.task_link l"
    " JOIN members a ON a.id = l.from_task_id JOIN members b ON b.id = l.to_task_id WHERE l.kind = 'blocks'"
)
"""The `blocks` links between two tasks of the topic's timeline (its epics and their children) and the late ones among
them, counted the plain way: the bar of every member, then every link between two of them. It is the seed's own
figure, read before the database is made quiet, and no statement of the hub."""
OTHERS = 200_000
"""The tasks of the other organizations."""
ORGS = 500
WARM = int(os.environ.get("AGENT_HUB_PROGRAM_WARM", "100"))
"""The warm requests of a read."""
WRITES = int(os.environ.get("AGENT_HUB_PROGRAM_WRITES", "30"))
"""The warm requests of a creation: each leaves a task and a session in the scene."""
PROGRAM_COLUMN = "agent_program"
"""The stored agent program of a task (E-101); a database without it is seeded without."""
OVERRIDDEN = (
    "id",
    "number",
    "rank",
    "topic_id",
    "issue_type",
    "parent_id",
    "start_date",
    "due_date",
    "created_at",
    "last_activity_at",
)
"""The columns of a copy the seed sets itself; every other one is the template's."""
NO_CONTRACT: dict[str, Any] = {"extensions": {"contract": False}}
"""The contract check of the test client is no part of the measured request."""
Send = Callable[[int], Any]


def say(line: str) -> None:
    """A figure of the scene: printed, and appended to the file `AGENT_HUB_PROGRAM_FIGURES` names."""
    print(line, flush=True)
    path = os.environ.get("AGENT_HUB_PROGRAM_FIGURES")
    if path:
        with open(path, "a", encoding="utf-8") as kept:
            kept.write(line + "\n")


def _owner(keys: Keys) -> str:
    """The connection string of the database's owner for the test's database."""
    with keys.hub.pool.connection() as connection:
        [(database,)] = connection.execute("SELECT current_database()").fetchall()
    return psycopg.conninfo.make_conninfo(os.environ["AGENT_HUB_TEST_POSTGRES"], dbname=database)


def _columns(owner: psycopg.Connection[Any], table: str, without: list[str]) -> list[str]:
    return [
        row[0]
        for row in owner.execute(
            "SELECT column_name FROM information_schema.columns WHERE table_schema = 'hub' AND table_name = %s"
            " AND NOT (column_name::text = ANY(%s::text[])) ORDER BY ordinal_position",
            (table, without),
        ).fetchall()
    ]


def _seed(keys: Keys, database: HubDatabase, subject: str, template: str, named: str) -> tuple[bool, int]:
    """Write the scene (module docstring) and make the database quiet; whether the tasks store their program, and the
    late links of the topic's timeline as the seed counts them (`LATE`)."""
    dsn, org = _owner(keys), keys.org
    step = (TASKS - EPICS) // LINKS  # every `step`-th child is an end of a link of each kind
    with psycopg.connect(dsn) as owner, owner.transaction():
        owner.execute(
            "CREATE OR REPLACE FUNCTION public.uuid_v7() RETURNS uuid LANGUAGE sql VOLATILE AS $$ SELECT"
            " (lpad(to_hex((extract(epoch FROM clock_timestamp()) * 1000)::bigint), 12, '0') || '7'"
            " || substr(md5(random()::text), 1, 3) || '8' || substr(md5(random()::text), 1, 15))::uuid $$"
        )
        owner.execute("SET LOCAL session_replication_role = replica")
        [(last, head)] = owner.execute(
            "SELECT last, rank_last FROM hub.task_counter WHERE org_id = %s", (org,)
        ).fetchall()
        stored = PROGRAM_COLUMN in _columns(owner, "task", [])
        set_here = [*OVERRIDDEN, *([PROGRAM_COLUMN] if stored else [])]
        columns = _columns(owner, "task", set_here)
        listed, copied = ", ".join(columns), ", ".join(f"t.{name}" for name in columns)
        head_sql = f"INSERT INTO hub.task ({', '.join(set_here)}, {listed})"
        same = f" t.{PROGRAM_COLUMN}," if stored else ""
        # the epics of the topic
        owner.execute(
            f"{head_sql} SELECT public.uuid_v7(), %s + g, hub.rank_head(%s + g), %s, 'epic', NULL,"
            " CASE WHEN g %% 3 = 0 THEN DATE '2026-12-01' + (g %% 200) END,"
            " CASE WHEN g %% 3 < 2 THEN DATE '2027-01-01' + (g %% 200) END,"
            f" t.created_at - g * interval '1 second', t.last_activity_at - g * interval '1 second',{same}"
            f" {copied} FROM generate_series(1, %s) g, hub.task t WHERE t.id = %s",
            (last, head, subject, EPICS, template),
        )
        epics = [
            row[0]
            for row in owner.execute(
                "SELECT id FROM hub.task WHERE org_id = %s AND topic_id = %s AND issue_type = 'epic' ORDER BY id",
                (org, subject),
            ).fetchall()
        ]
        assert len(epics) == EPICS
        # their children, every tenth of the second program
        second = f" CASE WHEN g %% 10 = 0 THEN %s::text ELSE t.{PROGRAM_COLUMN} END," if stored else ""
        owner.execute(
            f"{head_sql} SELECT public.uuid_v7(), %s + g, hub.rank_head(%s + g), %s, t.issue_type,"
            " (%s::uuid[])[1 + g %% %s],"
            " CASE WHEN g %% 4 = 0 THEN DATE '2026-12-01' + (g %% 300) END,"
            " CASE WHEN g %% 4 < 3 THEN DATE '2027-01-01' + (g %% 300) END,"
            f" t.created_at - g * interval '1 second', t.last_activity_at - g * interval '1 second',{second} {copied}"
            " FROM generate_series(1, %s) g, hub.task t WHERE t.id = %s",
            (
                last + EPICS,
                head + EPICS,
                subject,
                epics,
                EPICS,
                *((PROGRAM[SECOND],) if stored else ()),
                TASKS - EPICS,
                template,
            ),
        )
        # the tasks of the workgroup in no topic
        owner.execute(
            f"{head_sql} SELECT public.uuid_v7(), %s + g, hub.rank_head(%s + g), NULL, t.issue_type, NULL, NULL, NULL,"
            f" t.created_at - g * interval '1 second', t.last_activity_at - g * interval '1 second',{same} {copied}"
            " FROM generate_series(1, %s) g, hub.task t WHERE t.id = %s",
            (last + TASKS, head + TASKS, OUTSIDE, template),
        )
        owner.execute(
            "UPDATE hub.task_counter SET last = last + %s, rank_last = rank_last + %s WHERE org_id = %s",
            (TASKS + OUTSIDE, TASKS + OUTSIDE, org),
        )
        pinned = _columns(owner, "task_combination", ["task_id"])
        owner.execute(
            f"INSERT INTO hub.task_combination (task_id, {', '.join(pinned)})"
            f" SELECT p.id, {', '.join(f'c.{name}' for name in pinned)} FROM hub.task p, hub.task_combination c"
            " WHERE c.task_id = %s AND p.org_id = %s AND p.number > %s AND p.number <= %s"
            " AND (p.number - %s) %% 10 = 0",
            (named, org, last + EPICS, last + TASKS, last + EPICS),
        )
        link_sql = (
            "INSERT INTO hub.task_link (id, org_id, from_task_id, to_task_id, kind, created_by, created_at)"
            " SELECT public.uuid_v7(), a.org_id, a.id, b.id, 'blocks', a.owner_id, a.created_at"
            " FROM hub.task a JOIN hub.task b ON b.org_id = a.org_id AND b.number = "
        )
        children = " WHERE a.org_id = %s AND a.number > %s AND a.number < %s AND (a.number - %s) %% %s = "
        first_child, first_outside = last + EPICS, last + TASKS
        # `blocks` links between children: each from a child to the next one by number, which is due later
        owner.execute(link_sql + "a.number + 1" + children + "0", (org, first_child, last + TASKS, first_child, step))
        # the late ones: each from a child to the one before it by number, which begins earlier
        owner.execute(link_sql + "a.number - 1" + children + "7", (org, first_child, last + TASKS, first_child, step))
        # ends whose bar comes from their children: between two neighbouring epics without a day of their own
        owner.execute(
            link_sql + "a.number + 3 WHERE a.org_id = %s AND a.number > %s AND a.number <= %s"
            " AND (a.number - %s) %% 3 = 2",
            (org, last, last + EPICS - 3, last),
        )
        # outside the topic: between two tasks in no topic, and from a child to such a task
        owner.execute(
            link_sql + "a.number + 1 WHERE a.org_id = %s AND a.number > %s AND a.number < %s"
            " AND (a.number - %s) %% 2 = 1",
            (org, first_outside, first_outside + OUTSIDE, first_outside),
        )
        owner.execute(
            link_sql + "%s + 1 + (a.number - %s) / %s" + children + "11",
            (first_outside, first_child, step, org, first_child, last + TASKS, first_child, step),
        )
        # the tasks of the other organizations
        owner.execute(
            f"{head_sql} SELECT public.uuid_v7(), g, hub.rank_head(g), md5('topic-' || g %% %s)::uuid, t.issue_type,"
            f" NULL, NULL, NULL, t.created_at - g * interval '1 second',"
            f" t.last_activity_at - g * interval '1 second',{same} "
            + ", ".join(
                f"md5('org-' || g %% {ORGS})::uuid"
                if name == "org_id"
                else f"md5('wg-' || g %% {ORGS})::uuid"
                if name == "wg_id"
                else f"t.{name}"
                for name in columns
            )
            + " FROM generate_series(1, %s) g, hub.task t WHERE t.id = %s",
            (ORGS * 20, OTHERS, template),
        )
        # links of the other organizations: each between two of these tasks of one organization
        owner.execute(
            link_sql + "a.number + %s WHERE a.org_id = md5('org-' || a.number %% %s)::uuid AND a.number <= %s",
            (ORGS, ORGS, FOREIGN_LINKS),
        )
    with psycopg.connect(dsn, autocommit=True) as owner:
        [counts] = owner.execute(
            "SELECT (SELECT count(*) FROM hub.task), (SELECT count(*) FROM hub.task WHERE org_id = %s),"
            " (SELECT count(*) FROM hub.task_combination), (SELECT count(*) FROM hub.task_link),"
            " (SELECT count(*) FROM hub.task_link WHERE org_id = %s)",
            (org, org),
        ).fetchall()
        [(between, late)] = owner.execute(LATE, {"org": org, "topic": subject}).fetchall()
    say(
        f"FIGURE scene: tasks {counts[0]}, of the organization {counts[1]}, combinations {counts[2]},"
        f" links {counts[3]}, of the organization {counts[4]}, between tasks of the timeline {between}, late {late};"
        f" the program stored in the task row: {stored}"
    )
    assert counts[3] - counts[4] == FOREIGN_LINKS, counts
    assert counts[4] - between == 2 * LINKS, (counts, between)  # the links with an end outside the topic
    # the late ones between children with a day, and those between epics whose bars come from their children
    assert late >= LINKS // 2, (between, late)
    quiet(database, *(f"hub.{table}" for table in SEEDED))
    return stored, late


def _measure(keys: Keys, label: str, send: Send, warm: int = WARM, route: str | None = None) -> None:
    """Three first requests, then `warm` warm ones; the hub's own figures of every request and statement - of `route`
    alone where one is named (the scene's own device requests between them are not the measured call), with the
    statements of the scheduler's worker beside it."""

    def only(found: timing.Snapshot) -> timing.Snapshot:
        if route is None:
            return found
        routes = tuple(item for item in found.routes if item.route == route)
        owners = {f"{item.method} {item.route}" for item in routes} | {"signal scheduler"}
        statements = tuple(item for item in found.statements if item.owner in owners)
        return timing.Snapshot(routes=routes, statements=statements, failures=found.failures)

    def one(index: int) -> None:
        keys.hub.clock._now += timedelta(milliseconds=200)
        response = send(index)
        if response is not None:
            assert response.status_code == 200, (label, response.status_code, response.text[:300])

    kept = timing.TIMINGS
    try:
        timing.TIMINGS = timing.Timings()
        for index in range(3):
            one(index)
        first = only(timing.TIMINGS.snapshot())
        timing.TIMINGS = timing.Timings()
        started = time.perf_counter()
        for index in range(3, 3 + warm):
            one(index)
        elapsed = time.perf_counter() - started
        found = only(timing.TIMINGS.snapshot())
    finally:
        timing.TIMINGS = kept
    failures = first.failures + found.failures
    assert failures == 0, f"{label}: the hub's measurement failed {failures} times"
    every = (*first.routes, *found.routes)
    statements = (*first.statements, *found.statements)
    count = sum(item.count for item in found.routes)
    assert first.routes, f"{label}: the hub measured none of the first requests"
    assert count >= warm, f"{label}: the hub measured {count} of {warm} warm requests"
    cold = max(item.largest for item in first.routes)
    longest = max(item.largest for item in found.routes)
    mean = sum(item.seconds for item in found.routes) / count
    requests_over = sum(item.over for item in every)
    statements_over = sum(item.over for item in statements)
    worst = sorted(statements, key=lambda item: -item.largest)[:3]
    slowest = worst[0].largest if worst else 0.0
    say(
        f"FIGURE {label}: first three longest {cold * 1000:.1f} ms; {warm} warm ({count} requests) in {elapsed:.1f} s,"
        f" mean {mean * 1000:.1f} ms, longest {longest * 1000:.1f} ms; over the maximum {requests_over};"
        f" slowest statement {slowest * 1000:.1f} ms, statements over the maximum {statements_over}"
    )
    for item in worst:
        say(f"FIGURE   statement {item.owner} {item.largest * 1000:.1f} ms {item.shape.text[:120]!r}")
    over = [f"{requests_over} requests, the slowest {max(cold, longest) * 1000:.1f} ms"] if requests_over else []
    over += [
        f"statement {item.owner} {item.largest * 1000:.1f} ms {item.shape.text[:80]!r}"
        for item in statements
        if item.over
    ]
    overrun.report(label, over)


def test_the_task_program_reads_and_writes_at_volume(  # noqa: PLR0915 - one scene, its calls in their order
    keys: Keys, fleet: Fleet, migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    for kind in limits.PER_MINUTE:
        monkeypatch.setitem(limits.PER_MINUTE, kind, 10_000_000)
    desk_, scene = _desk(keys), keys.bill.scene
    writer = scene.writer
    subject = topic(desk_)
    template = capture(desk_)
    assert fields(desk_, template, {"topic_id": subject}).status_code == 200
    named, _session = _new(keys, **_combination(SECOND))
    stored, late = _seed(keys, migrated_db, subject, template, named)
    freeze_start_heap()
    failed: list[str] = []

    def block(label: str, run: Callable[[], None]) -> None:
        """One call of the scene: a call that cannot be measured is named and the others are still measured."""
        try:
            run()
        except Exception as error:
            failed.append(label)
            say(f"FIGURE {label}: FAILED {type(error).__name__}: {str(error)[:600]}")
            traceback.print_exc()

    def read(path: str, **params: str) -> Send:
        return lambda _index: writer.browser.get(path, params=params, **NO_CONTRACT)

    timeline = f"/v1/orgs/{keys.org}/topics/{subject}/timeline"
    [(epic,)] = keys.rows(
        "SELECT id::text FROM hub.task WHERE org_id = %s AND topic_id = %s AND issue_type = 'epic'"
        " ORDER BY rank LIMIT 1",
        keys.org,
        subject,
    )

    def first_page(index: int) -> Any:
        """The timeline's first page; the scene's very first request of it is a measured one and is checked here, so
        its figure and its statements count among the first three."""
        answer = writer.browser.get(timeline, **NO_CONTRACT)
        if index == 0:
            assert answer.status_code == 200, answer.text[:300]
            body = answer.json()
            say(f"FIGURE timeline answer: total {body['total']}, rows {len(body['rows'])}, summary {body['summary']}")
            assert body["total"] == EPICS
            assert body["summary"]["late_links"] == late, (body["summary"], late)
        return answer

    def timelines() -> None:
        _measure(keys, "GET timeline (the first page)", first_page)
        _measure(keys, "GET timeline (100 rows, the widest window)", read(timeline, limit="100", **WIDEST))
        _measure(keys, "GET timeline (the children of an epic)", read(timeline, parent=epic))

    def plans() -> None:
        """The plan of the timeline's summary over the widest window, as the owner (`AGENT_HUB_PROGRAM_PLANS`)."""
        readable = [UUID(desk_.wg)]
        scope, params = timeline_code._scope(UUID(keys.org), UUID(subject), readable, None)
        days = (date.fromisoformat(WIDEST["from"]), date.fromisoformat(WIDEST["to"]))
        with psycopg.connect(_owner(keys)) as owner:
            owner.execute(timeline_code.NO_JIT)
            plan = owner.execute(
                "EXPLAIN (ANALYZE, COSTS OFF) " + timeline_code.SUMMARY.format(scope=scope),
                [*params, UUID(keys.org), *days, readable, *days],
            ).fetchall()
        for row in plan[:70]:
            say(f"PLAN {row[0][:210]}")

    if os.environ.get("AGENT_HUB_PROGRAM_PLANS"):
        block("plans", plans)
    block("GET timeline", timelines)
    block("GET /v1/me/open-steps", lambda: _measure(keys, "GET /v1/me/open-steps", read("/v1/me/open-steps")))
    block("GET /v1/tasks/{task}", lambda: _measure(keys, "GET /v1/tasks/{task}", read(f"/v1/tasks/{named}")))
    block(
        "GET /v1/workgroups/{wg}/tasks",
        lambda: _measure(
            keys, "GET /v1/workgroups/{wg}/tasks (200 rows)", read(f"/v1/workgroups/{desk_.wg}/tasks", limit="200")
        ),
    )

    def online() -> None:
        desk_.online(keys.device, ROOM)
        desk_.set_capacity(keys.device, ROOM)

    def states(label: str) -> None:
        found = keys.rows(
            "SELECT state, coalesce(state_reason, ''), count(*) FROM hub.session WHERE wg_id = %s GROUP BY 1, 2"
            " ORDER BY 1, 2",
            desk_.wg,
        )
        say(f"FIGURE sessions of the workgroup {label}: {found}")

    def create(request: dict[str, Any], *, waited: bool = False) -> Send:
        def send(index: int) -> Any:
            task = new_id()
            keys.hub.clock.advance(1)
            if index % 10 == 0:
                online()  # the device stays inside the presence window while the clock moves
            body = {"task_id": task, "wg_id": desk_.wg, "events": desk_.task_events(writer, task), **request}
            if waited:
                return writer.browser.post("/v1/tasks", json=body, **NO_CONTRACT)
            with scheduler_hold.unwaited():
                return writer.browser.post("/v1/tasks", json=body, **NO_CONTRACT)

        return send

    def creations() -> None:
        route = "/v1/tasks"
        states("before the creations")
        _measure(keys, "POST /v1/tasks (the hub chooses)", create({}), WRITES, route)
        _measure(keys, "POST /v1/tasks (the second program named)", create(_combination(SECOND)), WRITES, route)
        _measure(keys, "POST /v1/tasks (the first program named)", create(_combination(FIRST)), WRITES, route)
        states("after the creations")
        waited = create(_combination(SECOND), waited=True)
        _measure(keys, "POST /v1/tasks (the second program named, the client waits for the worker)", waited, 10, route)

    block("POST /v1/tasks", creations)

    def captures() -> None:
        ops_ = keys.bill.meter.ops
        _repo(ops_)
        online()
        captured: list[str] = []

        def send(_index: int) -> None:
            """One capture, as `test_program_choice._captured` sends it; the hub answers 200 for a refusal too, so the
            answer has to say that it accepted the capture and made this task."""
            _asking, session = ops_.session()
            keys.hub.clock.advance(1)  # after every reading and placement before it
            _body, task, answer = test_task_capture._capture(ops_, session, f"hub/{new_id()}")
            assert answer == test_task_capture._accepted(test_task_capture._task(task)), answer
            captured.append(task)

        _measure(keys, "task.capture by a session", send, 10)
        program = f" AND {PROGRAM_COLUMN} IS NOT NULL" if stored else ""
        kept = keys.rows(f"SELECT count(*) FROM hub.task WHERE id = ANY(%s::uuid[]){program}", captured)
        assert kept == [(len(captured),)], (kept, len(captured))  # every capture left its task, with its program

    block("task.capture", captures)

    def trigger_alone() -> None:
        """The statement the trigger adds, alone: the insert of a combination of the second program for a task of the
        first, as the owner, rolled back."""
        with psycopg.connect(_owner(keys)) as owner:
            there = owner.execute(
                "SELECT 1 FROM pg_trigger WHERE tgname = 'task_combination_program' AND NOT tgisinternal"
            ).fetchone()
            if not stored or there is None:
                say("FIGURE trigger alone: this database has no trigger task_combination_program")
                return
            [(target,)] = owner.execute(
                f"SELECT t.id FROM hub.task t WHERE t.org_id = %s AND t.{PROGRAM_COLUMN} = %s AND t.topic_id = %s"
                " AND NOT EXISTS (SELECT 1 FROM hub.task_combination c WHERE c.task_id = t.id) LIMIT 1",
                (keys.org, PROGRAM[FIRST], subject),
            ).fetchall()
            pinned = _columns(owner, "task_combination", ["task_id"])
            for turn in range(5):
                plan = owner.execute(
                    "EXPLAIN (ANALYZE, BUFFERS OFF, COSTS OFF, TIMING ON)"
                    f" INSERT INTO hub.task_combination (task_id, {', '.join(pinned)})"
                    f" SELECT %s, {', '.join(f'c.{name}' for name in pinned)} FROM hub.task_combination c"
                    " WHERE c.task_id = %s",
                    (target, named),
                ).fetchall()
                lines = [row[0] for row in plan if "Trigger" in row[0] or "Execution Time" in row[0]]
                say(f"FIGURE trigger alone, insert of a combination, turn {turn}: {' | '.join(lines)}")
                owner.rollback()

    block("trigger alone", trigger_alone)

    def device_reads() -> None:
        with psycopg.connect(_owner(keys), autocommit=True) as owner:
            owner.execute("UPDATE hub.device SET owner_org = %s WHERE id = %s", (keys.org, keys.device.id))
        client = fleet.client(keys.device)
        listed = f"/v1/device/workgroups/{desk_.wg}/tasks"

        def first_list(index: int) -> Any:
            """The device's list; its very first request is a measured one and is checked here (`first_page`)."""
            answer = client.get(listed, **NO_CONTRACT)
            if index == 0:
                assert answer.status_code == 200, answer.text[:300]
                say(f"FIGURE device list answer: rows {len(answer.json().get('tasks', []))}")
            return answer

        _measure(keys, "GET /v1/device/workgroups/{wg}/tasks", first_list)
        _measure(
            keys,
            "GET /v1/device/workgroups/{wg}/tasks (200 rows)",
            lambda _i: client.get(listed, params={"limit": "200"}, **NO_CONTRACT),
        )
        _measure(keys, "GET /v1/device/tasks/{task}", lambda _i: client.get(f"/v1/device/tasks/{named}", **NO_CONTRACT))

    block("device reads", device_reads)
    assert not failed, failed


WIDEST = {"from": "2026-06-01", "to": "2028-05-31"}
"""The widest window a timeline shows (`agent_hub.dates.timeline.WINDOW_MAX`, 731 days): every due day of the scene."""
