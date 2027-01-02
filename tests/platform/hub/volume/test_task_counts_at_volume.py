"""U-HUB-task-counts-volume (ADR-1191, rule E-87; ADR-108 section 1b; inventory M-PR2196 and V67): the task counters
the kept counts serve answer within the maximum at the volume of `TASKS` tasks in one workgroup, and so does every
statement behind them, and `GET /v1/orgs/{org}/tasks/counts/status` as well.

**The scene.** One workgroup seeded by `tests/platform/hub/tasks/query_cost_scene.seed` (every state, status, urgency
and situation, 40 topics, one task of eleven without an attention record), its tasks spread over `PEOPLE` persons
(`_people`, with the reader's share for `mine=1`), one main session per task, a pull request link for every third task
and a task key for every task with a topic - the side tables the counters' and the lists' statements are planned with
-, the stored state of every link as a live hub holds it (`_link_states`), then the whole database vacuumed and
analyzed (`quiet_whole`). The job `tasks.counts` counts the workgroup in the
test process (`kept.run` until the workgroup is `ready`), timed per pass and per step, with task writes and reads of the
kept counts beside it (`_Waits`); then `FOLDED` tasks change their person, topic and owner at once and the job folds
them, each step timed, and the drift check runs; then the job starts the counts again with every kept table filled
and counts the workgroup anew (`_rebuild`, Review 1 of #2239), each step timed. Every step over `STEP_MS` is
reported, and no time fails the test (ADR-3753, `judge` of `test_fields_subtasks_at_volume.py`): one step is one
transaction, so this is also the longest time the job holds its row locks; no request statement waits for them (the
kept counts are read without a lock, and only the job writes them), which `_Waits` shows as the longest lock wait.

**The served hub** is the one of `test_fields_subtasks_at_volume.py` (`served`): uvicorn on a loopback port, started as
production starts it, its jobs not running; every request signed and sent over real HTTP, one at a time, measured by
the hub's own figures (`agent_hub.http.timing`). With the jobs of the served hub running, a request also waits for a
worker thread while a burst of jobs holds them all (inventory M-PR2196: 155.6 ms of a 170.5 ms request); that wait is
the job runner's, not the counters', and not part of this test.

**The cells**, each `FIRST` requests on the fresh hub and then `WARM` warm ones, every request and statement over
the maximum reported (a failure of the hub's measurement fails the test): the counters without a
filter, with `work_state=done`, with `state=closed&urgency=high`, with `tz=Europe/Zurich`, `GET /v1/me/tasks/counts`,
the status route, and (part 2, inventory V67) with `assignee=<person>`, `assignee=none`, `topic=<topic>`,
`mine=1`, `people=1`, `people=1&status=todo`, `people=1` with the `members` of a page of a table, and
`GET /v1/me/tasks/counts` with `mine=1` and with `people=1`. Then
the known limit of a long transaction (`_pinned`): the status route and the drift check while `PINNED` tasks stay
marked, measured the same way. No cell reads every task: the present read (a query, a group, two of `assignee`,
`topic`, `mine` and `people`) is the violation V67 (a counter request past `READ_PENDING_MAX` marked tasks answers
`counting` instead, the third test), which
the statement budget of the suite counts in every test (`tests/platform/hub/statement_budget.py`); their figures are
in inventories M-PR2196 and V67.

**Many workgroups** (Review 2 of #2239 at 7204770, finding 3): the second test spreads the seeded tasks of even number
over new workgroups until the reader reads `kept.WORKGROUPS_MAX` (`_spread`), counts them all, then lets the scene's
workgroup count again while its tasks are written before every step, until rounds of its catch-up ended without
`ready` (`_catching`), and asserts the status route of the reader and of the writer through the served hub.

**While the kept counts cannot answer** (Review 2 of #2239 at b4948d6, findings 1 and 3): the third test measures the
requests the kept counts serve before the job's first pass and while a long transaction keeps more tasks marked than
`READ_PENDING_MAX`; each answers `counting` without reading a task. Then `mine=1` of a reader with 1,000 agents.

Marked `volume`: it runs alone, by hand (`-m volume`, CONTRIBUTING "Heavy test suites"); `AGENT_HUB_COUNTS_TASKS` and
`AGENT_HUB_COUNTS_WARM` change the scene and the cells for a shorter local run.
"""

from __future__ import annotations

import os
import threading
import time
from types import SimpleNamespace
from typing import Any, cast
from uuid import UUID

import httpx
import psycopg
import pytest

from agent_core.record.connection import parse_connection_string
from agent_hub.attention.read import READABLE
from agent_hub.contexts import linkstates
from agent_hub.db.pool import open_pool, transaction
from agent_hub.events.chosen import CHOSEN_MAX
from agent_hub.http import limits, maximum, timing
from agent_hub.tasks import kept
from tests.platform.hub.agents.support import stored_agent
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.orgs.support import new_id
from tests.platform.hub.tasks import query_cost_scene as large
from tests.platform.hub.tasks.conftest import desk, fresh_state, published, world
from tests.platform.hub.tasks.support import Desk
from tests.platform.hub.volume.test_fields_subtasks_at_volume import (
    FIRST,
    SESSION_REQUESTS,
    Cell,
    judge,
    quiet_whole,
    served,
)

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


PEOPLE = int(os.environ.get("AGENT_HUB_COUNTS_PEOPLE", "1000"))
"""The persons the seeded tasks are spread over (`_people`)."""
PERSON = large.person_id(7)
TOPIC = large.topic_id(5)
MEMBERS = ",".join(large.person_id(index) for index in range(CHOSEN_MAX))
"""The people a page of the members table shows."""


def _people(database: HubDatabase, desk: Desk) -> None:
    """The seeded tasks spread over `PEOPLE` persons, as a workgroup of that many members holds them: every seventh
    task owned by one of them, three of four assigned to one; and the reader's own share - one task in 97 assigned to
    the reader, one in 89 owned by an agent of the reader - for `mine=1`. Written as the superuser before the
    analyze."""
    agent = stored_agent(desk.hub, UUID(desk.scene.reader.id)).agent_id
    person = "('0193b002-0000-7000-8000-' || lpad(to_hex({index}), 12, '0'))::uuid"
    with database.admin() as admin:
        admin.execute(
            "UPDATE hub.task SET owner_id = CASE WHEN number %% 89 = 2 THEN %s WHEN number %% 7 = 0 THEN "
            + person.format(index=f"number %% {PEOPLE}")
            + " ELSE owner_id END, assignee_id = CASE WHEN number %% 97 = 1 THEN %s WHEN number %% 4 = 0 THEN NULL"
            " ELSE " + person.format(index=f"(number * 7) %% {PEOPLE}") + " END WHERE number > %s",
            (agent, desk.scene.reader.id, large.FIRST_NUMBER),
        )
        admin.execute(
            "UPDATE hub.task_attention a SET owner_id = t.owner_id FROM hub.task t WHERE t.id = a.task_id"
            " AND a.owner_id IS DISTINCT FROM t.owner_id"
        )


STEP_MS = maximum.DEFAULT_MS
"""The maximum of one step of the job (one transaction, so also the longest time it holds its row locks): a step has no
figure of its own, so it is the default maximum of a piece of work (`agent_hub.http.maximum`). The report names the
steps over it; it fails nothing (ADR-3753)."""
FOLDED = 1000
"""The tasks written at once for the timed fold steps (`_fold`)."""


def _timed_steps(monkeypatch: Any) -> list[float]:
    """Every step of the job (`kept.step`, one transaction each) from now on, in ms."""
    steps: list[float] = []
    original = kept.step

    def step(connection: Any, now: Any, **options: Any) -> Any:
        began = time.perf_counter()
        try:
            return original(connection, now, **options)
        finally:
            steps.append((time.perf_counter() - began) * 1000)

    monkeypatch.setattr(kept, "step", step)
    return steps


class _Waits:
    """Writes of tasks and reads of the counts beside the job, on connections of their own: how long each took, and
    the longest wait for a lock any backend showed meanwhile (`pg_stat_activity`, sampled every 5 ms)."""

    def __init__(self, database: HubDatabase) -> None:
        self.database = database
        self.stop = threading.Event()
        self.writes: list[float] = []
        self.reads: list[float] = []
        self.longest_lock_ms = 0.0
        self.threads = [threading.Thread(target=self._write), threading.Thread(target=self._sample)]

    def start(self) -> _Waits:
        for thread in self.threads:
            thread.start()
        return self

    def finish(self) -> None:
        self.stop.set()
        for thread in self.threads:
            if thread.is_alive():
                thread.join(60)

    def _write(self) -> None:
        with psycopg.connect(self.database.writer_url, autocommit=True) as connection:
            number = large.FIRST_NUMBER
            while not self.stop.is_set():
                number = large.FIRST_NUMBER + 1 + (number * 7919) % TASKS
                began = time.perf_counter()
                connection.execute(
                    "UPDATE hub.task SET assignee_id = CASE WHEN assignee_id IS NULL THEN %s::uuid END"
                    " WHERE number = %s",
                    (PERSON, number),
                )
                self.writes.append((time.perf_counter() - began) * 1000)
                began = time.perf_counter()
                connection.execute("SELECT sum(tasks) FROM hub.task_count_by WHERE dim = 'subject'").fetchone()
                self.reads.append((time.perf_counter() - began) * 1000)
                time.sleep(0.01)

    def _sample(self) -> None:
        with self.database.admin() as connection:
            while not self.stop.is_set():
                found = connection.execute(
                    "SELECT max(extract(epoch FROM clock_timestamp() - state_change)) * 1000 FROM pg_stat_activity"
                    " WHERE wait_event_type = 'Lock'"
                ).fetchone()
                if found and found[0] is not None:
                    self.longest_lock_ms = max(self.longest_lock_ms, float(found[0]))
                time.sleep(0.005)

    def line(self, name: str) -> str:
        writes, reads = sorted(self.writes), sorted(self.reads)
        return (
            f"{name}: beside it {len(writes)} task writes median {writes[len(writes) // 2]:.2f} ms slowest"
            f" {writes[-1]:.1f} ms, {len(reads)} reads of the kept counts slowest {reads[-1]:.1f} ms;"
            f" longest lock wait of any backend {self.longest_lock_ms:.1f} ms"
        )


def _steps_line(name: str, steps: list[float]) -> str:
    ordered = sorted(steps)
    return (
        f"{name}: {len(ordered)} steps, median {ordered[len(ordered) // 2]:.1f} ms, slowest {ordered[-1]:.1f} ms,"
        f" {sum(ordered):.0f} ms in all, {sum(1 for value in ordered if value > STEP_MS)} over {STEP_MS:.0f} ms"
    )


def _count(desk: Desk, steps: list[float], waits: _Waits) -> None:
    """The job `tasks.counts` until the workgroup is `ready` and nothing is marked, each pass timed; the writes of
    `waits` beside it until the workgroup is `ready`."""
    context = desk.hub.app.state.hub
    passes: list[float] = []
    for _ in range(10_000):
        began = time.perf_counter()
        kept.run(context)
        passes.append((time.perf_counter() - began) * 1000)
        with context.pool.connection() as connection:
            state = kept.status(connection, [UUID(desk.wg)])
        ready = all(row["state"] == kept.READY for row in state["workgroups"])
        if ready and not waits.stop.is_set():
            waits.finish()
            print(waits.line("backfill"), flush=True)
        if state["job"]["marked"] == 0 and ready:
            print(f"counted: {len(passes)} passes, slowest {max(passes):.1f} ms, {sum(passes):.0f} ms in all")
            print(_steps_line("backfill", steps), flush=True)
            return
    raise AssertionError("the job did not count the workgroup")


def _fold(desk: Desk, database: HubDatabase, steps: list[float]) -> None:
    """`FOLDED` tasks change their person, topic and owner at once; the job folds them, each step timed, and the drift
    check of the workgroup runs, timed in all (its statements are bounded by the suite's statement budget)."""
    context = desk.hub.app.state.hub
    with psycopg.connect(database.writer_url, autocommit=True) as writer:
        writer.execute(
            "UPDATE hub.task SET assignee_id = %s, topic_id = %s, owner_id = %s WHERE id IN"
            " (SELECT id FROM hub.task WHERE number > %s ORDER BY number DESC LIMIT %s)",
            (PERSON, TOPIC, PERSON, large.FIRST_NUMBER, FOLDED),
        )
    steps.clear()
    waits = _Waits(database).start()
    try:
        kept.run(context)
    finally:
        waits.finish()
    for _ in range(1000):
        with context.pool.connection() as connection:
            if kept.status(connection, [UUID(desk.wg)])["job"]["marked"] == 0:
                break
        kept.run(context)
    print(_steps_line(f"fold of {FOLDED} written tasks", steps), flush=True)
    print(waits.line("fold"), flush=True)
    desk.execute("UPDATE hub.task_count_wg SET checked_at = NULL WHERE wg_id = %s", desk.wg)
    began = time.perf_counter()
    assert kept.check(context) == UUID(desk.wg)
    print(f"drift check: {(time.perf_counter() - began) * 1000:.1f} ms in all", flush=True)
    drifts = desk.rows("SELECT drifts, state FROM hub.task_count_wg WHERE wg_id = %s", desk.wg)
    assert drifts == [(0, kept.READY)], f"the drift check found a drift: {drifts}"


def _rebuild(desk: Desk, database: HubDatabase, steps: list[float]) -> None:
    """A new generation of the counted workgroup with every kept table filled (Review 1 of #2239, C1): the job starts
    the counts again (`kept.restart`, as after another writer, another cluster or a drift) and counts the workgroup
    until it is `ready`, each step timed - the steps that set its rows to zero first, then the backfill and its
    catch-up - with task writes beside it."""
    context = desk.hub.app.state.hub
    filled = desk.rows(
        "SELECT (SELECT count(*) FROM hub.task_count_by WHERE wg_id = %s),"
        " (SELECT count(*) FROM hub.task_count_by_closed WHERE wg_id = %s)",
        desk.wg,
        desk.wg,
    )[0]
    with psycopg.connect(database.writer_url) as connection:
        kept.restart(connection, context.clock(), reason="writer")
    steps.clear()
    waits = _Waits(database).start()
    try:
        for _ in range(10_000):
            kept.run(context)
            with context.pool.connection() as connection:
                ready = kept.status(connection, [UUID(desk.wg)])["workgroups"][0]["state"] == kept.READY
            if ready:
                break
        else:
            raise AssertionError("the job did not count the workgroup again")
    finally:
        waits.finish()
    print(_steps_line(f"rebuild over {filled[0]} + {filled[1]} kept rows per dimension", steps), flush=True)
    print(waits.line("rebuild"), flush=True)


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
    counter request answers `counting`, not the present read (the third test measures it); the status
    route counts them up to its bound; the drift check of a due workgroup gives up and is tried again on the next pass.
    The status route's cell, reported with the others."""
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


def _link_states(desk: Desk, database: HubDatabase) -> None:
    """The stored state of every seeded link (`hub.pr_link_state`), worked out by the hub's own job
    `contexts.link_states_fill` in the test process. A live hub holds it for each of its links: a pass works it out
    when a link is made, and the fill did it once for the links of before the migration. The seed writes the links in
    SQL without it, so every served hub of a test would do at its start, before its first request, what a live hub
    did once - for all links of the scene, which takes longer than `served` waits for a start. On a pool of its own:
    the seed is no statement of the hub under test."""
    began = time.perf_counter()
    pool = open_pool(parse_connection_string(database.writer_url), max_size=2)
    try:
        context = SimpleNamespace(pool=pool, clock=desk.hub.clock, config=desk.hub.config)
        filled = linkstates.fill(context)
        took = time.perf_counter() - began
        assert linkstates.fill(context) == 0, "links stayed without a state"
    finally:
        pool.close()
    each = took * 1000 / filled if filled else 0.0
    print(f"link states: {filled} links worked out in {took:.1f} s, {each:.2f} ms per link", flush=True)


def _scene(desk: Desk, database: HubDatabase, *, spread: bool = False) -> None:
    """The scene of the module docstring; with `spread` its seeded tasks of even number moved into `_spread`'s
    workgroups before the analyze."""
    response = desk.create(desk.scene.writer)
    assert response.status_code == 200, response.text
    source = response.json()["task"]["task_id"]
    began = time.perf_counter()
    with psycopg.connect(database.writer_url, autocommit=True) as connection:
        large.seed(cast(Desk, _Seed(connection)), source, TASKS)
    _side_tables(database, source)
    _people(database, desk)
    print(
        f"\nscene: {TASKS} tasks of {PEOPLE} people with sessions, links and keys, {time.perf_counter() - began:.0f} s"
    )
    if spread:
        _spread(database, desk)
    _link_states(desk, database)
    quiet_whole(database)
    with psycopg.connect(database.writer_url) as connection:
        version = connection.execute("SHOW server_version").fetchone()
    print(f"PostgreSQL {version[0] if version else '?'}; {os.cpu_count()} CPUs")


def test_the_kept_counters_answer_within_the_maximum(
    desk: Desk, migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setitem(limits.PER_MINUTE, "session", SESSION_REQUESTS)
    _scene(desk, migrated_db)
    steps = _timed_steps(monkeypatch)
    waits = _Waits(migrated_db).start()
    try:
        _count(desk, steps, waits)
    finally:
        waits.finish()
    slow_steps = [value for value in steps if value > STEP_MS]
    _fold(desk, migrated_db, steps)
    slow_steps += [value for value in steps if value > STEP_MS]
    _rebuild(desk, migrated_db, steps)
    slow_steps += [value for value in steps if value > STEP_MS]
    org = COUNTS.replace("{org}", desk.org)
    asserted = (
        ("counts", org, COUNTS),
        ("counts work_state=done", f"{org}?work_state=done", COUNTS),
        ("counts state=closed&urgency=high", f"{org}?state=closed&urgency=high", COUNTS),
        ("counts tz=Europe/Zurich", f"{org}?tz=Europe/Zurich", COUNTS),
        ("me counts", ME, ME),
        ("status", STATUS.replace("{org}", desk.org), STATUS),
        ("counts assignee=person", f"{org}?assignee={PERSON}", COUNTS),
        ("counts assignee=none", f"{org}?assignee=none", COUNTS),
        ("counts topic=topic", f"{org}?topic={TOPIC}", COUNTS),
        ("counts mine=1", f"{org}?mine=1", COUNTS),
        ("counts people=1", f"{org}?people=1", COUNTS),
        ("counts people=1&status=todo", f"{org}?people=1&status=todo", COUNTS),
        ("counts people=1&members", f"{org}?people=1&members={MEMBERS}", COUNTS),
        ("me counts mine=1", f"{ME}?mine=1", ME),
        ("me counts people=1", f"{ME}?people=1", ME),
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
    judge(found, [f"steps of the job over {STEP_MS:.0f} ms: {slow_steps}"] if slow_steps else [])


COUNTING_CELLS = (
    ("counts", "", COUNTS),
    ("counts assignee=person", f"?assignee={PERSON}", COUNTS),
    ("counts mine=1", "?mine=1", COUNTS),
    ("counts people=1", "?people=1", COUNTS),
    ("counts people=1&members", f"?people=1&members={MEMBERS}", COUNTS),
    ("me counts", "", ME),
    ("me counts people=1", "?people=1", ME),
)
"""The requests the kept counts serve, measured while they cannot answer exactly (`_counting_cells`)."""
MARKED = 3000
"""The tasks written while a long transaction holds the watermark back, more than `kept.READ_PENDING_MAX`."""
AGENTS = 1000
"""The agents of the reader in the cell of a caller with many (Review 2 of #2239 at b4948d6, finding 3)."""


def _counting_cells(desk: Desk, client: httpx.Client, monkeypatch: Any, reason: str) -> list[Cell]:
    """Each of `COUNTING_CELLS` answers `counting` with `reason` and no figure; its cell of `FIRST` and `WARM_FIGURES`
    requests."""
    found: list[Cell] = []
    for name, query, route in COUNTING_CELLS:
        path = route.replace("{org}", desk.org) + query
        answer = client.get(path).json()
        assert answer == {"counting": {"reason": reason}}, f"{name}: {answer}"
        cell = _measure(client, path, route, warm=WARM_FIGURES, monkeypatch=monkeypatch, name=f"{reason}: {name}")
        print(cell.line(), flush=True)
        found.append(cell)
    return found


def _many_agents(database: HubDatabase, desk: Desk) -> None:
    """`AGENTS` agents of the reader in all, copies of its first one (`_people`), written as the superuser."""
    reader = desk.scene.reader.id
    with database.admin() as admin:
        admin.execute(
            "INSERT INTO hub.agent (id, user_id, kem_pub, sig_pub, state, bundle_ct, label_ct, claim_hash, created_at,"
            " expires_at, confirmed_at, claimed_at, revoked_at) SELECT gen_random_uuid(), a.user_id,"
            " sha256(('k' || n)::bytea || uuid_send(gen_random_uuid())), sha256(('s' || n)::bytea"
            " || uuid_send(gen_random_uuid())), a.state, a.bundle_ct, a.label_ct, a.claim_hash, a.created_at,"
            " a.expires_at, a.confirmed_at, a.claimed_at, a.revoked_at FROM hub.agent a, generate_series(1, %s) n"
            " WHERE a.id = (SELECT id FROM hub.agent WHERE user_id = %s ORDER BY id LIMIT 1)",
            (AGENTS - 1, reader),
        )
        found = admin.execute("SELECT count(*) FROM hub.agent WHERE user_id = %s", (reader,)).fetchone()
    assert found is not None
    assert found[0] >= AGENTS, found


def test_the_counters_answer_counting_within_the_maximum_while_the_kept_counts_cannot_answer(
    desk: Desk, migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 2 of #2239 at b4948d6, finding 1: the requests the kept counts serve, through the served hub, while the
    kept counts cannot answer them exactly - before the job's first pass (`building`), and while a long transaction
    holds the watermark back and `MARKED` tasks stay marked (`marked`). Each answers `counting` and no figure, and
    reads no task (the present read of the scene took up to 185.1 ms, V67). Then, the job having folded them, the
    finding 3 cell: `mine=1` of a reader with `AGENTS` agents. Every request and statement over the maximum is reported,
    never a failure (ADR-3753)."""
    monkeypatch.setitem(limits.PER_MINUTE, "session", SESSION_REQUESTS)
    _scene(desk, migrated_db)
    context = desk.hub.app.state.hub
    auth = desk.scene.reader.browser.auth
    found: list[Cell] = []
    with served(desk.hub, migrated_db) as origin, httpx.Client(base_url=origin, auth=auth, timeout=60) as client:
        found += _counting_cells(desk, client, monkeypatch, "building")
        for _ in range(10_000):
            kept.run(context)
            if desk.rows("SELECT state FROM hub.task_count_wg WHERE wg_id = %s", desk.wg) == [(kept.READY,)]:
                break
        else:
            raise AssertionError("the job did not count the workgroup")
        with psycopg.connect(migrated_db.writer_url) as holder:
            holder.execute("SELECT pg_current_xact_id()")  # a transaction with a number, left open
            with psycopg.connect(migrated_db.writer_url, autocommit=True) as writer:
                writer.execute(
                    "UPDATE hub.task SET urgency = CASE urgency WHEN 'urgent' THEN 'low' ELSE 'urgent' END"
                    " WHERE id IN (SELECT id FROM hub.task WHERE number > %s ORDER BY number LIMIT %s)",
                    (large.FIRST_NUMBER, MARKED),
                )
            for _ in range(3):
                kept.run(context)
            found += _counting_cells(desk, client, monkeypatch, "marked")
            holder.rollback()
        org = COUNTS.replace("{org}", desk.org)
        for _ in range(1000):
            kept.run(context)
            if "by_status" in client.get(org).json():
                break
        else:
            raise AssertionError("the job did not fold the marked tasks")
        _many_agents(migrated_db, desk)
        for name, path, route in (
            ("many agents: counts mine=1", f"{org}?mine=1", COUNTS),
            ("many agents: me counts mine=1", f"{ME}?mine=1", ME),
        ):
            # served from the kept counts: the present read would answer `counting` over these tasks
            assert "by_status" in client.get(path).json(), name
            cell = _measure(client, path, route, warm=WARM_FIGURES, monkeypatch=monkeypatch, name=name)
            print(cell.line(), flush=True)
            found.append(cell)
    judge(found)


def _spread(database: HubDatabase, desk: Desk) -> list[str]:
    """New workgroups of the organization until the reader reads `kept.WORKGROUPS_MAX` (the most the status route
    answers), and the seeded tasks of even number moved into them with their attention records - the rows the job and
    the status route read; the scene's other rows (sessions, links, keys) keep their workgroup, which neither reads.
    Written as the superuser with the triggers off, before the job's first pass (nothing is counted or marked yet).
    The new workgroups."""
    reader = desk.scene.reader.id
    with database.admin() as admin:
        readable = len(admin.execute(READABLE, (desk.org, reader)).fetchall())
        made = [str(new_id()) for _ in range(kept.WORKGROUPS_MAX - readable)]
        admin.execute("SET session_replication_role = replica")
        with admin.cursor() as cursor:
            cursor.executemany(
                "INSERT INTO hub.wg (id, org_id, is_default, created_seq) VALUES (%s, %s, false, 0)",
                [(wg, desk.org) for wg in made],
            )
            cursor.executemany(
                "INSERT INTO hub.wg_access (wg_id, user_id, access, granted_seq) VALUES (%s, %s, 'read', 0)",
                [(wg, reader) for wg in made],
            )
        admin.execute(
            "UPDATE hub.task SET wg_id = (%s::uuid[])[1 + (number / 2) %% %s] WHERE number > %s AND number %% 2 = 0",
            (made, len(made), large.FIRST_NUMBER),
        )
        admin.execute(
            "UPDATE hub.task_attention a SET wg_id = t.wg_id FROM hub.task t WHERE t.id = a.task_id"
            " AND a.wg_id IS DISTINCT FROM t.wg_id"
        )
        admin.execute("SET session_replication_role = origin")
        tasks = admin.execute("SELECT count(*) FROM hub.task WHERE wg_id = %s", (desk.wg,)).fetchone()
    print(f"spread: {len(made)} new workgroups, the reader reads {readable + len(made)}; the scene's workgroup keeps")
    print(f"  {tasks[0] if tasks else '?'} tasks", flush=True)
    return made


CATCH_WINDOW = 2000
"""The tasks of the scene's workgroup that `_catching` writes, in turns (its seeded tasks of odd number, the first)."""
CATCH_WRITES = 200
"""The tasks of that window written before every step of the job while the workgroup counts again (`_catching`)."""
CATCH_ROUNDS = 3
"""The catch-up rounds that ended without `ready` before the status route is measured (`_catching`)."""
CATCH_MARKED = 2000
"""The tasks of the scene's workgroup written once more right before the status route is measured: more marks than
the route counts (`READ_PENDING_MAX + 1`), so its statement reads to its bound."""


def _catching(desk: Desk, database: HubDatabase, steps: list[float], monkeypatch: Any) -> None:
    """The scene's workgroup starts again under its next generation, as after a drift (`kept.check`), while every other
    workgroup stays `ready`; `CATCH_WRITES` of its tasks are written before every step of the job, so its backfill
    and catch-up go on beside a fold that always has work (the turns of `kept.step`), until `CATCH_ROUNDS` rounds of
    its catch-up ended without `ready` (`catch_rounds`); then `CATCH_MARKED` more of its tasks are written."""
    context = desk.hub.app.state.hub
    with transaction(context.pool) as connection:
        connection.execute(kept.WRITER_SQL)
        connection.execute(
            f"UPDATE hub.task_count_wg SET {kept._NEW_GENERATION} WHERE wg_id = %s",
            (kept.BUILDING, context.clock(), desk.wg),
        )
    timed = kept.step
    turns = iter(range(10**9))
    first = large.FIRST_NUMBER + 1
    window = "WHERE wg_id = %s AND number >= %s AND number < %s AND number %% 2 = 1"
    flip = "UPDATE hub.task SET urgency = CASE urgency WHEN 'urgent' THEN 'low' ELSE 'urgent' END "
    with psycopg.connect(database.writer_url, autocommit=True) as writer:

        def step(connection: Any, now: Any, **options: Any) -> Any:
            start = first + (next(turns) * 2 * CATCH_WRITES) % (2 * CATCH_WINDOW)
            writer.execute(flip + window, (desk.wg, start, start + 2 * CATCH_WRITES))
            return timed(connection, now, **options)

        monkeypatch.setattr(kept, "step", step)
        steps.clear()
        state: list[tuple[Any, ...]] = []
        try:
            for _ in range(1000):
                kept.run(context)
                state = desk.rows("SELECT state, catch_rounds FROM hub.task_count_wg WHERE wg_id = %s", desk.wg)
                if state[0][0] == kept.READY or state[0][1] >= CATCH_ROUNDS:
                    break
        finally:
            monkeypatch.setattr(kept, "step", timed)
        assert state, "the workgroup has no row of its counts"
        assert state[0][0] == kept.BUILDING, f"the workgroup is no longer building: {state}"
        assert state[0][1] >= CATCH_ROUNDS, f"fewer than {CATCH_ROUNDS} rounds of its catch-up: {state}"
        writer.execute(flip + window, (desk.wg, first, first + 2 * CATCH_MARKED))
    print(_steps_line(f"counting again, {CATCH_WRITES} tasks written before every step", steps), flush=True)


def test_the_status_route_answers_within_the_maximum_over_many_workgroups(
    desk: Desk, migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 2 of #2239 at 7204770, finding 3: the status route as part 2 answers it - each workgroup's
    `catch_rounds` among its columns - measured through the served hub for a reader of `kept.WORKGROUPS_MAX`
    workgroups (`_spread`), while the scene's workgroup counts again and has ended `CATCH_ROUNDS` rounds of its
    catch-up without `ready` and more of its tasks are marked than the route counts (`_catching`); and for the writer
    of the scene's workgroups. The answer is that state, asserted; every request and statement over the maximum is
    reported, never a failure (ADR-3753)."""
    monkeypatch.setitem(limits.PER_MINUTE, "session", SESSION_REQUESTS)
    _scene(desk, migrated_db, spread=True)
    steps = _timed_steps(monkeypatch)
    context = desk.hub.app.state.hub
    began = time.perf_counter()
    for _ in range(10_000):
        kept.run(context)
        rows = desk.rows("SELECT count(*) FILTER (WHERE state = 'ready'), count(*) FROM hub.task_count_wg")
        if rows[0][0] == rows[0][1] >= kept.WORKGROUPS_MAX:
            break
    else:
        raise AssertionError(f"the job did not count the workgroups: {rows}")
    print(f"counted: {rows[0][1]} workgroups in {time.perf_counter() - began:.0f} s", flush=True)
    print(_steps_line("backfill of every workgroup", steps), flush=True)
    _catching(desk, migrated_db, steps, monkeypatch)
    path = STATUS.replace("{org}", desk.org)
    found: list[Cell] = []
    with served(desk.hub, migrated_db) as origin:
        for name, user, answered in (
            ("status, reader of every workgroup", desk.scene.reader, kept.WORKGROUPS_MAX),
            ("status, writer of the scene's workgroups", desk.scene.writer, None),
        ):
            with httpx.Client(base_url=origin, auth=user.browser.auth, timeout=60) as client:
                answer = client.get(path).json()
                mine = [row for row in answer["workgroups"] if row["wg_id"] == desk.wg]
                print(f"{name}: {len(answer['workgroups'])} workgroups, marked {answer['job']['marked']}, {mine}")
                if answered is not None:
                    assert len(answer["workgroups"]) == answered
                assert answer["job"]["marked"] == kept.READ_PENDING_MAX + 1
                assert len(mine) == 1
                assert mine[0]["state"] == kept.BUILDING
                assert mine[0]["catch_rounds"] >= CATCH_ROUNDS
                cell = _measure(client, path, STATUS, warm=WARM, monkeypatch=monkeypatch, name=name)
            print(cell.line(), flush=True)
            found.append(cell)
    judge(found)
