"""U-HUB-fields-subtasks-volume (ADR-1191, rule E-87; inventory V39): `PUT /v1/tasks/{task}/fields` on a parent whose
sub-tasks follow it answers within the maximum, and so does every statement behind it, at every number of sub-tasks up
to the most a parent holds (`agent_hub.workitems.task_fields.CHILDREN_MAX`); a move to another topic leaves the
sub-tasks to the job `workitems.follow` (owner decision of 2026-12-22), whose state `GET /v1/tasks/{task}/follow` reads
and whose steps hold no lock a request waits for beyond the bound.

**The scene.** One topic `A` with `TASKS` tasks (copies of a captured task, grown in SQL; the triggers number and rank
each), a second topic `B`, keys started in both (a move ends the keys of the old topic and gives keys of the new one,
`task_key_assign`), a Scrum board of `A` with a planned sprint, two epics of `A`, and per count of `COUNTS` a story of
the first epic with that many sub-tasks, built through the hub. Then the whole database is vacuumed and analyzed as the
superuser of the test server, the test waits until no autovacuum worker runs and writes a checkpoint.

**The served hub.** Each cell runs on a hub served by uvicorn on a loopback port (`agent_hub.cli.HubServer`, the app
built as `build_server` builds it, so its start ends with `freeze_start_heap`, ADR-1300) on its own pool of the
production size (`open_pool`), started anew for the cell; its jobs do not run. The requests go over real HTTP, one at
a time, signed as in production by the scene's writer.

**The measure** is the hub's own (`agent_hub.http.timing`, ADR-1191 section 2): before each request the test gives the
process fresh figures, after it reads the route's request and every statement the request owned (also after its
answer). Every single request and statement is measured, and every one over the maximum is reported at the end of the
output and in the JSON report - no percentile, no retry. No time over the bound fails the test (ADR-3753, `overrun.py`):
the measurement of the response times judges the rule of the maximum response times; a failure of the hub's measurement
(`Timings.failures`) fails it.

**The cells**, each `FIRST` requests on the fresh hub and then `WARM` warm ones, for each count of `COUNTS`:

- `topic`: the story to topic `B` and back (the request records the follow of its sub-tasks; the served hub runs no
  job, so this is the request alone);
- `topic-job`: the same while the job runs beside it without a pause on the test's own pool, so every request may wait
  for a step's lock of the trees (the steps move the sub-tasks to the story's topic as it is then);
- `follow`: `GET /v1/tasks/{task}/follow`, the state of the follow;
- `parent`: the story to the second epic and back (every sub-task's epic changes: the request records that their
  frames are owed, the job sends them);
- `parent-job`: the same while the job runs beside it (it sends the frames, without a lock of the trees);
- `status`: the story completed and reopened (`todo`);
- `sprint`: the story into the sprint and back, its sub-tasks following (`agent_hub.workplan.task_fields`); from
  `CAPACITY` tasks on the unit does not fit and the request is refused (`413`), which is the measured request then.
- `topic-sprint` (only where the unit fits a sprint, at most 49 sub-tasks): the story, planned in the sprint, to topic
  `B` - it leaves the sprint, and its sub-tasks leave it with it inside the request - and back to `A` and into the
  sprint, its sub-tasks following into it.

Besides, per count the job's steps: the story moved once, then every step of `agent_hub.workitems.follow.step` until
the follow is done, each step's time and the statements it owned (`STEP_ROUNDS` moves).

Marked `volume`: it runs alone, by hand (`make platform-volume` or `-m volume`, CONTRIBUTING "Heavy test suites").
`AGENT_HUB_V39_TASKS`, `AGENT_HUB_V39_WARM` and `AGENT_HUB_V39_COUNTS` change the scene and the cells for a shorter
local run; `AGENT_HUB_V39_REPORT` names a file for the JSON report."""

from __future__ import annotations

import contextlib
import json
import os
import statistics
import threading
import time
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass, field
from typing import Any

import httpx
import psycopg
import pytest
import uvicorn

from agent_core.record.connection import parse_connection_string
from agent_hub import signals
from agent_hub.app import create_app
from agent_hub.cli import HubServer
from agent_hub.config import load_config
from agent_hub.db.pool import open_pool, transaction
from agent_hub.http import limits, maximum, timing
from agent_hub.sessions.effects import Effects
from agent_hub.stream.publish import LIVE
from agent_hub.stream.service import service_of
from agent_hub.workitems import follow
from agent_hub.workitems.task_fields import CHILDREN_MAX
from agent_hub.workplan.store import CAPACITY
from tests.platform.hub.conftest import HubDatabase, HubHarness, hub_environ
from tests.platform.hub.sprints.support import scrum, sprint_of
from tests.platform.hub.tasks.conftest import desk, fresh_state, published, world
from tests.platform.hub.tasks.support import Desk
from tests.platform.hub.volume import overrun
from tests.platform.hub.workitems.support import capture, fields, start, task_of, topic, typed
from tests.platform.tool.realhub.support import loopback_sockets

__all__ = ["desk", "fresh_state", "published", "world"]

LIMIT_SECONDS = 6 * 3600
pytestmark = [pytest.mark.volume, pytest.mark.timeout(LIMIT_SECONDS)]

TASKS = int(os.environ.get("AGENT_HUB_V39_TASKS", "100000"))
"""Tasks of topic `A` besides the scene's own (module docstring)."""
WARM = int(os.environ.get("AGENT_HUB_V39_WARM", "1000"))
FIRST = 3
"""Requests of a cell on its freshly started hub, before the warm ones."""
COUNTS = tuple(int(count) for count in os.environ.get("AGENT_HUB_V39_COUNTS", f"1,49,99,{CHILDREN_MAX}").split(","))
"""The numbers of sub-tasks of the measured stories; the default ends with the most a parent holds."""
ROUTE = "/v1/tasks/{task}/fields"
BOUND = maximum.DEFAULT_SECONDS
SESSION_REQUESTS = 10_000_000
"""The rate limit of a browser session key in this test: the hub's clock of the tests stands still, so its token bucket
never refills (as in `test_hub_calls_at_volume.py`, `SESSION_REQUESTS`)."""
SERVED_POOL = 10
"""The connections of the served hub's pool (`open_pool`'s default, production's)."""
FIRST_NUMBER = 10_000_000
"""The workgroup's task numbers of the copies start above every number the scene's own tasks hold."""


@dataclass
class Scene:
    """The objects of the scene the cells write."""

    topic_a: str
    topic_b: str
    sprint: str
    epics: tuple[str, str]
    stories: dict[int, str]


@dataclass
class Cell:
    """The figures of one cell: per request its time, its statements, their time and the longest of them."""

    name: str
    count: int
    status: int
    method: str = "PUT"
    route: str = ROUTE
    first: list[float] = field(default_factory=list)
    warm: list[float] = field(default_factory=list)
    statements: list[int] = field(default_factory=list)
    statement_ms: list[float] = field(default_factory=list)
    longest_statement: float = 0.0
    longest_shape: str = ""
    requests_over: int = 0
    statements_over: int = 0
    failures: int = 0

    def add(self, found: timing.Snapshot, first: bool) -> None:
        self.failures += found.failures
        routes = [r for r in found.routes if (r.method, r.route) == (self.method, self.route)]
        assert [r.count for r in routes] == [1], f"{self.name}: not one request of the route recorded: {routes}"
        seconds = routes[0].largest
        (self.first if first else self.warm).append(seconds)
        self.requests_over += routes[0].over
        named = f"{self.method} {self.route}"
        owned = [s for s in found.statements if s.owner in (named, f"{named} (late)")]
        self.statements.append(sum(s.count for s in owned))
        self.statement_ms.append(sum(s.seconds for s in owned) * 1000)
        for statement in owned:
            self.statements_over += statement.over
            if statement.largest > self.longest_statement:
                self.longest_statement, self.longest_shape = statement.largest, statement.shape.text[:120]

    def line(self) -> str:
        warm = sorted(self.warm)
        p99 = warm[min(len(warm) - 1, int(len(warm) * 0.99))] if warm else 0.0
        first = ", ".join(f"{s * 1000:.1f}" for s in self.first)
        return (
            f"{self.name} with {self.count} sub-tasks ({self.status}): first {first} ms; warm median"
            f" {statistics.median(warm) * 1000:.1f}, p99 {p99 * 1000:.1f}, slowest {max(warm) * 1000:.1f} ms"
            f"; {self.requests_over} of {len(self.first) + len(self.warm)} requests over the maximum;"
            " statements per request"
            f" {statistics.median(self.statements):.0f} (median), {statistics.median(self.statement_ms):.1f} ms;"
            f" longest statement {self.longest_statement * 1000:.1f} ms ({self.longest_shape}), {self.statements_over}"
            " over the maximum"
        )

    def document(self) -> dict[str, Any]:
        warm = sorted(self.warm)
        return {
            "cell": self.name,
            "subtasks": self.count,
            "status": self.status,
            "first_ms": [round(s * 1000, 1) for s in self.first],
            "warm_median_ms": round(statistics.median(warm) * 1000, 1),
            "warm_p99_ms": round(warm[min(len(warm) - 1, int(len(warm) * 0.99))] * 1000, 1),
            "warm_slowest_ms": round(max(warm) * 1000, 1),
            "requests": len(self.first) + len(self.warm),
            "requests_over": self.requests_over,
            "statements_median": statistics.median(self.statements),
            "statement_ms_median": round(statistics.median(self.statement_ms), 1),
            "longest_statement_ms": round(self.longest_statement * 1000, 1),
            "longest_statement": self.longest_shape,
            "statements_over": self.statements_over,
        }

    @property
    def over(self) -> bool:
        """A request or statement over the maximum: reported, never a failure (ADR-3753, `judge`)."""
        return bool(self.requests_over or self.statements_over)

    @property
    def broken(self) -> bool:
        """The hub's measurement failed (`Timings.failures`): this fails the test (`judge`)."""
        return bool(self.failures)


def judge(cells: Iterable[Cell], over: Iterable[str] = ()) -> None:
    """Report every cell with a request or statement over the maximum, and the further lines `over`, at the end of the
    output (`overrun.report`), and fail only when the hub's measurement failed in a cell (`Timings.failures`): no time
    over a bound fails a test (ADR-3753)."""
    found = list(cells)
    overrun.report(
        "requests, job steps or statements over the maximum", [*(cell.line() for cell in found if cell.over), *over]
    )
    failed = [f"{cell.line()}; {cell.failures} failures" for cell in found if cell.broken]
    assert not failed, "the hub's measurement failed (Timings.failures):\n" + "\n".join(failed)


def build(desk: Desk, database: HubDatabase) -> Scene:
    """The scene of the module docstring, built through the hub, then grown in SQL on a connection of its own (the
    seed is no statement of the hub)."""
    a, b = topic(desk), topic(desk)
    for each in (a, b):
        assert start(desk, each).status_code == 200
    board, _topic = scrum(desk, a)
    sprint = sprint_of(desk, board)
    epics = (task_of(desk, "epic", topic_id=a), task_of(desk, "epic", topic_id=a))
    stories: dict[int, str] = {}
    for count in COUNTS:
        story = task_of(desk, "story", epics[0], topic_id=a)
        for _ in range(count):
            response = typed(desk, capture(desk), "subtask", story)
            assert response.status_code == 200, response.text
        stories[count] = story
    template = capture(desk)
    assert fields(desk, template, {"topic_id": a}).status_code == 200
    with psycopg.connect(database.writer_url, autocommit=True) as seed:
        seed.execute(
            "INSERT INTO hub.task (id, org_id, wg_id, owner_id, state, state_reason, created_at, state_at,"
            " last_activity_at, closed_at, number, status, urgency, assignee_id, topic_id, model_consent)"
            " SELECT gen_random_uuid(), s.org_id, s.wg_id, s.owner_id, s.state, s.state_reason,"
            " s.created_at - g * interval '1 minute', s.state_at, s.last_activity_at - g * interval '1 minute', NULL,"
            " %s + g, (ARRAY['todo', 'inProgress'])[1 + g %% 2], s.urgency, s.assignee_id, s.topic_id,"
            " s.model_consent FROM hub.task s, generate_series(1, %s) g WHERE s.id = %s",
            (FIRST_NUMBER, TASKS, template),
        )
    held = desk.rows("SELECT count(*) FROM hub.task WHERE topic_id = %s", a)[0][0]
    assert held >= TASKS + sum(COUNTS), held
    return Scene(a, b, sprint, epics, stories)


def quiet_whole(database: HubDatabase) -> None:
    """`VACUUM (ANALYZE)` of the whole database as the superuser, a wait until no autovacuum worker runs in it, and a
    checkpoint (`tests/platform/hub/quiet.py` does the same per table)."""
    started = time.perf_counter()
    with database.admin() as admin:
        admin.execute("VACUUM (ANALYZE, PARALLEL 0)")
        deadline = time.perf_counter() + 600
        while admin.execute(
            "SELECT 1 FROM pg_catalog.pg_stat_activity WHERE datname = pg_catalog.current_database()"
            " AND backend_type = 'autovacuum worker'"
        ).fetchall():
            assert time.perf_counter() < deadline, "autovacuum still runs"
            time.sleep(0.2)
        admin.execute("CHECKPOINT")
    took = time.perf_counter() - started
    print(f"\nquiet: VACUUM (ANALYZE) of the database, autovacuum wait and CHECKPOINT {took:.1f} s")


@contextlib.contextmanager
def served(harness: HubHarness, database: HubDatabase) -> Iterator[str]:
    """A hub served on a loopback port next to the harness, on the same database, keys and clock, started as the
    production hub starts (`freeze_heap`); its origin."""
    sockets = loopback_sockets()
    origin = f"http://localhost:{int(sockets[0].getsockname()[1])}"
    config = load_config(hub_environ(database, AGENT_HUB_PUBLIC_URL=origin))
    pool = open_pool(parse_connection_string(database.writer_url), max_size=SERVED_POOL)
    try:
        harness_service = service_of(harness.app)
        if harness_service is not None:
            LIVE.detach(harness_service)
        subscribers = dict(signals.subscribers())
        app = create_app(
            config, pool=pool, clock=harness.clock, resolvers=harness.keys.resolvers(), run_jobs=False, freeze_heap=True
        )
        signals.configure(subscribers)
        server = HubServer(uvicorn.Config(app, lifespan="on", log_level="warning", ws_ping_interval=None), app)
        thread = threading.Thread(target=lambda: server.run(sockets=sockets), daemon=True)
        thread.start()
        deadline = time.monotonic() + 60
        while not server.started and time.monotonic() < deadline and thread.is_alive():
            time.sleep(0.02)
        assert server.started, "the served hub did not start"
        try:
            yield origin
        finally:
            server.should_exit = True
            thread.join(60)
    finally:
        for item in sockets:
            item.close()
        pool.close()


FOLLOW_ROUTE = "/v1/tasks/{task}/follow"
STEP_ROUNDS = int(os.environ.get("AGENT_HUB_V39_STEP_ROUNDS", "5"))
"""The moves of a story whose job steps are measured, per count."""


def cells(scene: Scene, count: int) -> list[tuple[str, int, list[dict[str, Any]] | None]]:
    """`(name, status, bodies)` of the cells of one story: the bodies are sent in turn (None: the read of the
    follow)."""
    there = {"sprint_id": scene.sprint}
    fits = count + 1 <= CAPACITY
    moves = [{"topic_id": scene.topic_b}, {"topic_id": scene.topic_a}]
    parents = [{"parent_id": scene.epics[1]}, {"parent_id": scene.epics[0]}]
    found: list[tuple[str, int, list[dict[str, Any]] | None]] = [
        ("topic", 200, moves),
        ("topic-job", 200, moves),
        ("follow", 200, None),
        ("parent", 200, parents),
        ("parent-job", 200, parents),
        ("status", 200, [{"status": "completed"}, {"status": "todo"}]),
        ("sprint", 200, [there, {"sprint_id": None}]) if fits else ("sprint", 413, [there]),
    ]
    if fits:
        # the story planned in the sprint (`SPRINT_START`, not measured) moves to another topic: it leaves the sprint,
        # and its sub-tasks leave it with it inside the request (`agent_hub.workplan.task_fields._follow`, at most
        # `CAPACITY` - 1 of them); then back into the topic and the sprint, its sub-tasks following into it
        found.append(("topic-sprint", 200, [{"topic_id": scene.topic_b}, {"topic_id": scene.topic_a, **there}]))
    return found


SPRINT_START = "topic-sprint"
"""The cell that starts with the story planned in the sprint and ends by taking it out again (`run_cells`)."""


def measure(
    client: httpx.Client,
    story: str,
    *,
    name: str,
    count: int,
    status: int,
    bodies: list[dict[str, Any]] | None,
    monkeypatch: Any,
) -> Cell:
    cell = Cell(name, count, status) if bodies is not None else Cell(name, count, status, "GET", FOLLOW_ROUTE)
    for index in range(FIRST + WARM):
        figures = timing.Timings()
        monkeypatch.setattr(timing, "TIMINGS", figures)
        if bodies is None:
            response = client.get(f"/v1/tasks/{story}/follow")
        else:
            response = client.put(f"/v1/tasks/{story}/fields", json=bodies[index % len(bodies)])
        assert response.status_code == status, f"{name}/{count}: {response.status_code} {response.text[:300]}"
        cell.add(figures.snapshot(), index < FIRST)
    # the story back where the cell found it, for the next cell (not measured; a read changes nothing)
    sent = bodies or []
    for index in range(FIRST + WARM, -(-(FIRST + WARM) // max(len(sent), 1)) * len(sent)):
        assert client.put(f"/v1/tasks/{story}/fields", json=sent[index % len(sent)]).status_code == status
    return cell


@contextlib.contextmanager
def job_beside(database: HubDatabase, clock: Any) -> Iterator[list[int]]:
    """The job `workitems.follow` without a pause on a pool of its own while the block runs; the counts it moved."""
    pool = open_pool(parse_connection_string(database.writer_url), max_size=2)
    context = type("Context", (), {"pool": pool, "clock": staticmethod(clock)})()
    moved: list[int] = []
    stop = threading.Event()

    def run() -> None:
        with timing.attributed("workitems.follow"):
            while not stop.is_set():
                moved.append(follow.run(context))

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    try:
        yield moved
    finally:
        stop.set()
        thread.join(60)
        pool.close()


@dataclass
class Steps:
    """The figures of the job's steps for one count: per step its time, its statements and the longest of them."""

    count: int
    seconds: list[float] = field(default_factory=list)
    statements: list[int] = field(default_factory=list)
    longest_statement: float = 0.0
    statements_over: int = 0

    def line(self) -> str:
        ordered = sorted(self.seconds)
        if not ordered:
            return f"job steps with {self.count} sub-tasks: none (a move of the story leaves nothing to the job)"
        p99 = ordered[min(len(ordered) - 1, int(len(ordered) * 0.99))]
        return (
            f"job steps with {self.count} sub-tasks: {len(ordered)} steps, median"
            f" {statistics.median(ordered) * 1000:.1f}, p99 {p99 * 1000:.1f}, slowest {max(ordered) * 1000:.1f} ms;"
            f" {sum(1 for s in ordered if s > BOUND)} over the maximum; statements per step"
            f" {statistics.median(self.statements):.0f} (median); longest statement"
            f" {self.longest_statement * 1000:.1f} ms, {self.statements_over} over the maximum"
        )

    def document(self) -> dict[str, Any]:
        ordered = sorted(self.seconds)
        if not ordered:
            return {"subtasks": self.count, "steps": 0}
        return {
            "subtasks": self.count,
            "steps": len(ordered),
            "median_ms": round(statistics.median(ordered) * 1000, 1),
            "p99_ms": round(ordered[min(len(ordered) - 1, int(len(ordered) * 0.99))] * 1000, 1),
            "slowest_ms": round(max(ordered) * 1000, 1),
            "steps_over": sum(1 for s in ordered if s > BOUND),
            "statements_median": statistics.median(self.statements),
            "longest_statement_ms": round(self.longest_statement * 1000, 1),
            "statements_over": self.statements_over,
        }

    @property
    def over(self) -> bool:
        """A step or statement over the maximum, also a step whose statements all stayed within it: reported, never a
        failure (ADR-3753, `judge`)."""
        return bool(self.statements_over or any(s > BOUND for s in self.seconds))


def measure_steps(
    client: httpx.Client, database: HubDatabase, scene: Scene, *, count: int, clock: Any, monkeypatch: Any
) -> Steps:
    """The story moved `STEP_ROUNDS` times, each time followed by every step of the job until the follow is done."""
    found = Steps(count)
    story = scene.stories[count]
    pool = open_pool(parse_connection_string(database.writer_url), max_size=1)
    context = type("Context", (), {"pool": pool, "clock": staticmethod(clock)})()
    try:
        for index in range(STEP_ROUNDS):
            target = scene.topic_b if index % 2 == 0 else scene.topic_a
            assert client.put(f"/v1/tasks/{story}/fields", json={"topic_id": target}).status_code == 200
            while True:
                figures = timing.Timings()
                monkeypatch.setattr(timing, "TIMINGS", figures)
                with pool.connection() as connection:
                    due = follow.due(connection, clock())
                if due is None:
                    break
                started = time.perf_counter()
                with timing.attributed("workitems.follow"):
                    with transaction(pool) as connection:
                        moved = follow.step(connection, due, clock(), Effects())
                    if moved == 0:
                        follow.frame(context, due)
                found.seconds.append(time.perf_counter() - started)
                owned = [s for s in figures.snapshot().statements if s.owner.endswith("workitems.follow")]
                found.statements.append(sum(s.count for s in owned))
                for statement in owned:
                    found.statements_over += statement.over
                    found.longest_statement = max(found.longest_statement, statement.largest)
                if not moved:
                    break
    finally:
        pool.close()
    return found


def run_cells(
    desk: Desk, database: HubDatabase, scene: Scene, monkeypatch: Any, report: Callable[[Any], None]
) -> tuple[list[Cell], list[Steps]]:
    found = []
    steps = []
    auth = desk.scene.writer.browser.auth
    for count in COUNTS:
        for name, status, bodies in cells(scene, count):
            with served(desk.hub, database) as origin, httpx.Client(base_url=origin, auth=auth, timeout=60) as client:
                if name == SPRINT_START:
                    planned = {"sprint_id": scene.sprint}
                    assert client.put(f"/v1/tasks/{scene.stories[count]}/fields", json=planned).status_code == 200
                beside: contextlib.AbstractContextManager[list[int]] = (
                    job_beside(database, desk.hub.clock) if name.endswith("-job") else contextlib.nullcontext([])
                )
                with beside as moved:
                    cell = measure(
                        client,
                        scene.stories[count],
                        name=name,
                        count=count,
                        status=status,
                        bodies=bodies,
                        monkeypatch=monkeypatch,
                    )
                if name.endswith("-job"):
                    print(f"{name} with {count} sub-tasks: the job moved {sum(moved)} sub-tasks meanwhile")
                if name == SPRINT_START:
                    unplanned = {"sprint_id": None}
                    assert client.put(f"/v1/tasks/{scene.stories[count]}/fields", json=unplanned).status_code == 200
            report(cell)
            found.append(cell)
        with served(desk.hub, database) as origin, httpx.Client(base_url=origin, auth=auth, timeout=60) as client:
            measured = measure_steps(
                client, database, scene, count=count, clock=desk.hub.clock, monkeypatch=monkeypatch
            )
        report(measured)
        steps.append(measured)
    return found, steps


def test_a_parent_with_its_sub_tasks_answers_within_the_maximum(
    desk: Desk, migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert max(COUNTS) <= CHILDREN_MAX
    monkeypatch.setitem(limits.PER_MINUTE, "session", SESSION_REQUESTS)
    began = time.perf_counter()
    scene = build(desk, migrated_db)
    took = time.perf_counter() - began
    print(f"\nscene: {TASKS} copies in topic A, stories with {list(COUNTS)} sub-tasks, {took:.0f} s")
    quiet_whole(migrated_db)
    with psycopg.connect(migrated_db.writer_url) as connection:
        version = connection.execute("SHOW server_version").fetchone()
    print(f"PostgreSQL {version[0] if version else '?'}; {os.cpu_count()} CPUs")
    found, steps = run_cells(desk, migrated_db, scene, monkeypatch, lambda cell: print(cell.line(), flush=True))
    document = {
        "tasks": TASKS,
        "first": FIRST,
        "warm": WARM,
        "cells": [cell.document() for cell in found],
        "steps": [each.document() for each in steps],
    }
    print("v39-report-json: " + json.dumps(document))
    target = os.environ.get("AGENT_HUB_V39_REPORT")
    if target:
        with open(target, "w", encoding="utf-8") as handle:
            json.dump(document, handle, indent=1)
    judge(found, [each.line() for each in steps if each.over])
