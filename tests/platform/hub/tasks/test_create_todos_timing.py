"""E-87 / ADR-1191 for the to-dos of origin `order` a task's creation carries (docs/platform/pull-request-records.md,
"How the to-do list is built"; switch `task_todos`; inventory entry of the call docs/platform/hub-call-inventory/V7.md):
`POST /v1/tasks` with the most to-dos a creation takes (`lists.MAX_ORDER_TODOS`) answers within the maximum, each single
request, and so does each of its statements, at a volume beyond production's (where the list is new and holds nothing
yet); and so does its repetition, which reads the stored to-dos back (`records.store.ORDER_TODOS`).

The volume, seeded as marked fixture setup (`tests/platform/hub/statement_budget.py`): `TASKS` further tasks of the
scene's workgroup with `PER_TASK` to-dos of origin `order` each (`TASKS * PER_TASK` rows in `hub.task_todo_item`), their
kept counts matching their rows. Each call is measured at the hub (`HubTime`, ADR-1191 section 2), from the request
handed to the application to the last byte of its answer, every single one held to the bound - no percentile, no second
round -, and the hub's own figures of every statement of those requests (`agent_hub.http.timing`) are held to it as
well. The time at the test client is printed beside it and not held to the bound: the client waits for the scheduler's
worker, which places the new main session after the answer (ADR-2431 decision 9 as amended,
`tests/platform/hub/conftest.placed_after_the_answer`), and checks the answer's contract. The figures go to the job
summary of the GitHub Actions run and are printed for `pytest -s`, for the pull request and the inventory; a failure
names each request over the bound.

Not measured here: the cost of the creation that does not depend on the to-dos (the placement and model access of the
new main session, measured by the timing tests V7 names), and the
append of the audit chain at a production-sized `hub.audit`.

Marked `timing`: it runs only in a measuring run (CONTRIBUTING, "Tests marked `timing`")."""

from __future__ import annotations

import time
from collections import defaultdict
from collections.abc import Callable
from functools import partial
from typing import Any

import httpx
import pytest

from agent_hub.http import maximum, timing
from agent_hub.records import lists
from tests.platform.hub import statement_budget
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.orgs.support import new_id
from tests.platform.hub.pulls.timing_links import job_summary
from tests.platform.hub.quiet import quiet
from tests.platform.hub.scheduler.test_runner_version_timing import HubTime
from tests.platform.hub.tasks.support import Desk

BOUND_MS = maximum.of_ms("POST /v1/tasks")
"""ADR-1191 section 1: every call and every statement within the maximum, each single one."""
RUNS = 20
TASKS = 20_000
PER_TASK = 20
SEEDED = ("hub.task", "hub.task_todo_item")
"""The tables the seed fills, quieted before the first timed call (`tests/platform/hub/quiet.py`)."""
V7 = (
    "(substr(md5(random()::text), 1, 12) || '7' || substr(md5(random()::text), 1, 3) || '8'"
    " || substr(md5(random()::text), 1, 15))::uuid"
)
"""A random UUIDv7-shaped ID per row."""
CREATE = "POST /v1/tasks"
REPEATED = "POST /v1/tasks repeated"
OWNERS = frozenset({CREATE})
"""The owners of the statements held to the bound: the route of the measured requests."""

_TASKS = (
    "INSERT INTO hub.task (id, org_id, wg_id, owner_id, state, created_at, state_at, last_activity_at, number,"
    f" open_todos) SELECT {V7}, %(org)s, %(wg)s, %(owner)s, 'idle', %(t0)s, %(t0)s, %(t0)s,"
    " (SELECT coalesce(max(number), 0) FROM hub.task WHERE org_id = %(org)s) + i, %(per)s"
    " FROM generate_series(1, %(count)s) i"
)
_TODOS = (
    "INSERT INTO hub.task_todo_item (id, org_id, wg_id, task_id, position, origin, created_by, created_at, state,"
    f" state_at) SELECT {V7}, t.org_id, t.wg_id, t.id, p, 'order', %(owner)s, %(t0)s, 'open', %(t0)s"
    " FROM (SELECT id, org_id, wg_id FROM hub.task WHERE wg_id = %(wg)s) t CROSS JOIN generate_series(1, %(per)s) p"
)


@pytest.fixture
def seeded(desk: Desk) -> Desk:
    """The scene with the volume of the module docstring: the bulk statements run as marked fixture setup, the test's
    own SQL, not hub work."""
    values = {
        "org": desk.org,
        "wg": desk.wg,
        "owner": desk.scene.writer.id,
        "t0": desk.hub.clock(),
        "count": TASKS,
        "per": PER_TASK,
    }
    with statement_budget.fixture_setup("seeded"):
        with desk.hub.pool.connection() as connection, connection.transaction():
            connection.execute(_TASKS, values)
            connection.execute(_TODOS, values)
        with desk.hub.pool.connection() as connection:
            connection.execute("ANALYZE hub.task, hub.task_todo_item")
            counted = connection.execute("SELECT count(*) FROM hub.task_todo_item").fetchone()
    assert counted is not None
    assert counted[0] >= TASKS * PER_TASK
    return desk


class Clock:
    """The time of each request of a call, in ms, by the call's name: at the hub (`ms`) and at the client."""

    def __init__(self, hub_time: HubTime) -> None:
        self.hub_time = hub_time
        self.ms: dict[str, list[float]] = defaultdict(list)
        self.client_ms: dict[str, list[float]] = defaultdict(list)

    def __call__(self, name: str, call: Callable[[], httpx.Response]) -> dict[str, Any]:
        before = len(self.hub_time.seconds)
        started = time.perf_counter()
        response = call()
        self.client_ms[name].append((time.perf_counter() - started) * 1000)
        assert response.status_code == 200, f"{name}: {response.text}"
        assert len(self.hub_time.seconds) == before + 1, "a measured call makes exactly one request"
        self.ms[name].append(self.hub_time.seconds[-1] * 1000)
        return dict(response.json())


def _body(desk: Desk, task: str) -> dict[str, Any]:
    """A creation of `task` with its first prompt and `MAX_ORDER_TODOS` sealed to-dos."""
    writer = desk.scene.writer
    todos = [desk.scene.wg_event(writer, "task.todo", task=task, ref=new_id()) for _ in range(lists.MAX_ORDER_TODOS)]
    return {"task_id": task, "wg_id": desk.wg, "events": desk.task_events(writer, task), "todos": todos}


@pytest.mark.timing
def test_a_creation_with_its_todos_answers_within_the_maximum_at_volume(
    seeded: Desk, migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    desk = seeded
    quiet(migrated_db, *SEEDED)  # the seed's checkpoints and autovacuum before the first timed call
    writer = desk.scene.writer.browser
    warm = _body(desk, new_id())  # the warm-up, not measured
    assert writer.post("/v1/tasks", json=warm).status_code == 200
    figures = timing.Timings()
    monkeypatch.setattr(timing, "TIMINGS", figures)
    stack = desk.hub.app.middleware_stack
    assert stack is not None
    hub_time = HubTime(stack)
    monkeypatch.setattr(desk.hub.app, "middleware_stack", hub_time)
    clock = Clock(hub_time)
    for _ in range(RUNS):
        body = _body(desk, new_id())
        post = partial(writer.post, "/v1/tasks", json=body)
        created = clock(CREATE, post)
        assert len(created["todos"]) == lists.MAX_ORDER_TODOS
        again = clock(REPEATED, post)
        assert again["replayed"] is True
    _report(clock, figures)


def _report(clock: Clock, figures: timing.Timings) -> None:
    """The figures to the job summary of the run and to the log, then every request and every statement of the
    measured route held to the bound."""
    statements = [kept for kept in figures.snapshot().statements if kept.owner in OWNERS]
    assert {kept.owner for kept in statements} == OWNERS
    longest = max(statements, key=lambda kept: kept.largest)
    lines = [
        f"E-87 {call} at the {where}: {len(ms)} requests, slowest {max(ms):.1f} ms,"
        f" median {sorted(ms)[len(ms) // 2]:.1f} ms"
        for where, taken in (("hub", clock.ms), ("client, with the placement after the answer", clock.client_ms))
        for call, ms in sorted(taken.items())
    ]
    lines.append(
        f"E-87 order to-dos: {sum(kept.count for kept in statements)} statements, the longest"
        f" {longest.largest * 1000:.1f} ms ({longest.owner}: {longest.shape.text!r})"
    )
    for line in lines:
        print(line)  # `pytest -s` locally
        job_summary(line)  # the job summary of the GitHub Actions run, where a passing test's output is never shown
    over = [
        f"{call}: request {index + 1} of {len(ms)} took {took:.1f} ms"
        for call, ms in sorted(clock.ms.items())
        for index, took in enumerate(ms)
        if took > BOUND_MS
    ]
    assert not over, ", ".join(over)
    assert longest.largest * 1000 <= BOUND_MS, f"a statement over {BOUND_MS} ms: {longest}"
