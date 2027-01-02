"""U-HUB-task-rows-volume (rule E-87, ADR-1191 section 6; contracts/changes/TASK-AGENT-PROGRAM.md): the routes whose
task rows name the stored `hub.task.agent_program`, and the creation of a task with a named second agent program, at a
volume like production's, through the hub's HTTP routes, judged by the hub's own figures of every single request and
statement (`agent_hub.http.timing`).

**The calls**, in the order they are measured (`CALLS` of the test):

- `GET /v1/orgs/{org}/boards/{board}/view` and `GET /v1/orgs/{org}/boards/{board}/columns/{column}/cards` of a Kanban
  board over the topic's tasks;
- `GET /v1/orgs/{org}/topics/{topic}/timeline`, the topic's epics and the children of one epic (`parent`);
- `GET /v1/me/open-steps`, the tasks that wait for the caller;
- `GET /v1/device/tasks/{task}` and `GET /v1/device/workgroups/{wg}/tasks` (the default page and the largest one) as a
  device of the workgroup;
- `GET /v1/orgs/{org}/main-agents` of the tasks' owner (`agent_hub.mainagents.read.main_agents`), the default page
  and the largest one;
- `GET /v1/orgs/{org}/session-starts` (`agent_hub.sessions.starts.starts`), its one page of `TASKS_MAX` tasks;
- `GET /v1/orgs/{org}/attention` (`agent_hub.attention.read.list_attention`) of the category with the most records,
  the first page, which also counts the list, at the default size and the largest one;
- the task list pages of `agent_hub.tasks.read`: `GET /v1/workgroups/{wg}/tasks` (`list_tasks`) and
  `GET /v1/orgs/{org}/tasks` (`list_org_tasks`), each with the default page and the largest one, and the
  workgroup's list in each further order (`LIST_ORDERS`); of the organization's list also the page behind the
  first largest one, asked for with its cursor (`behind`): only there a second statement walks from the cursor,
  while a later page of the workgroup's list walks once, with the cursor as a condition of its first page's statement;
  and the workgroup's list in the order of a query (`QUERY_ORDERS`, `agent_hub.tasks.query.ordered_page`);
- `GET /v1/tasks/{task}` of a task of the second program, the read of one row by `rows.tasks_json`;
- `PUT /v1/tasks/{task}/fields`, the urgency of a task of the second program changed in turn;
- `POST /v1/tasks/rank`, `MOVED` tasks moved at once in turn behind and in front of their neighbours (`ranked`), whose
  answer is the read of their rows by `rows.tasks_json`; `MOVED` is the most one request may name
  (`agent_hub.boards.ranks.MOVE_MAX`);
- `POST /v1/tasks` without a named program (the first program, by the column's default) and with the named
  combination of the second program (`tests.platform.hub.tasks.support.CODEX`): the insert of its
  `hub.task_combination` row fires the trigger `task_combination_program` of migration
  `20261231053644_task_agent_program`, which writes the program into the row of the task. The two cells differ by
  that trigger and by the placement of the new session as well: whether the hub finds a device for the session of a
  task depends on its program, and a session that is placed costs other statements than one that waits. The report
  names per cell how many of its new sessions were on a device at the end, so the difference of the two rows is never
  read as the trigger's alone.

**The scene.** One template task built through the hub (`scene.build_template`: `TEMPLATE_SESSIONS` main sessions of
`TEMPLATE_TURNS` turns, every session ended), put into a topic and copied in SQL with every row of its history to
`HISTORY` tasks of one organization and workgroup (`scene.clone`: tasks, sessions, transitions, events, audit rows),
with `PAD_AUDIT` further audit rows; the copies' sessions lie on the workgroup's 42 devices. Then, as the superuser of
the test server with the triggers off (`grow`): further copies of the template's task row alone, older than the others
and behind them by rank, until the topic holds `TASKS` tasks (`BARE`, as `test_boards_at_volume.py` seeds its tasks);
half of all copies `inProgress`, every third one a task of the second program with its combination row, every
`EPIC_EVERY`-th an epic of the topic with `EPIC_CHILDREN` stories that carry dates, and every `STEP_EVERY`-th waiting
for the writer by name. So a count or a walk over the topic or the workgroup meets `TASKS` tasks, and the rows of a
first page, the task read by the device and the task that is changed carry their history. The tables are vacuumed and
analysed, the autovacuum workers waited for and a checkpoint written (`tests/platform/hub/quiet.py`), and the heap
frozen as the served hub freezes it (`agent_hub.app.freeze_start_heap`). The counts the scene reached are printed.

**What the scene is not.** Every task has one owner and one workgroup, so the reads of a workgroup or a topic see all
`TASKS` tasks at once; production spreads fewer tasks over more of both. Only `HISTORY` of them carry sessions, events
and audit rows: the scene has to fit the disk of a test VM (`HISTORY`). The tables of a task row's per-row reads that
the template leaves empty stay empty (`pr_link`, `task_mode`, `monitor`, `task_key`): each is probed by its index for
one task, which costs about what it costs on few rows (`scene.py`, "The copy and how it differs"). The page cache is
as the seed and the vacuum left it and is not warmed: the database is larger than the memory of a test VM, so the
first request of a call may wait for pages from the disk, and its time is reported like any other. No other request
runs beside the measured one.

**The measure.** Each call is sent `FIRST` times and then `WARM` times, one at a time over a pool of production's
size, so each connection runs each statement more often than psycopg's five executions before it prepares one: a
statement whose generic plan is slow shows here. Before each request the process gets fresh figures; after it the test
reads the route's one request and every statement the request owned, also after its answer. The statements of another
owner in that window - the scheduler's worker that places the new session after the answer of `POST /v1/tasks` - are
reported apart (`beside`). The hub's clock moves `STEP_SECONDS` before each request, so no bucket of the rate limit
runs dry.

A time over the bound is reported at the end of the output and fails nothing (ADR-3753, `overrun.py`); in a measuring
run of the response times (`python scripts/measure_response_time.py --volume`) the report fails the scene at its end,
after everything was measured. A wrong answer, a scene that is not as built and a failure of the hub's measurement
fail it in every run.

Heavy (it builds millions of rows): it runs only where `-m volume` names it (`tests/platform/conftest.py`,
`deselect_volume`). `AGENT_HUB_TASK_ROWS_TASKS`, `AGENT_HUB_TASK_ROWS_HISTORY`, `AGENT_HUB_TASK_ROWS_WARM` and
`AGENT_HUB_TASK_ROWS_PAD` change the scene and the cells for a shorter local run. Its figures are in the additions
`<entry>.PR4793.md`, `<entry>.PR4857.md` and `<entry>.PR4992.md` to the entries of its routes in
`docs/platform/hub-call-inventory/`."""

from __future__ import annotations

import json
import os
import statistics
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from datetime import timedelta
from typing import Any

import httpx
import psycopg
import pytest
from psycopg_pool import ConnectionPool

from agent_core.record.connection import parse_connection_string
from agent_hub.app import freeze_start_heap
from agent_hub.attention import read as attention_read
from agent_hub.attention.derive import ASSIGNED
from agent_hub.boards import ranks
from agent_hub.db.pool import open_pool
from agent_hub.device import tasks as device_tasks
from agent_hub.http import limits, maximum, timing
from agent_hub.mainagents import read as main_agents
from agent_hub.sessions import starts as session_starts
from agent_hub.tasks import read as tasks_read
from tests.platform.hub.boards.conftest import discovered
from tests.platform.hub.boards.support import board_of, column, get
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.device.support import Fleet, org_device_scene
from tests.platform.hub.orgs.support import Actor, World, new_id
from tests.platform.hub.quiet import quiet
from tests.platform.hub.tasks.support import CODEX, Desk
from tests.platform.hub.volume import overrun, scene
from tests.platform.hub.workflows.support import fields, topic

LIMIT_SECONDS = 2 * 3600
pytestmark = [pytest.mark.volume, pytest.mark.timeout(LIMIT_SECONDS)]
__all__ = ["discovered"]  # the registries of the task fields, discovered anew as in the boards scene

TASKS = int(os.environ.get("AGENT_HUB_TASK_ROWS_TASKS", "100000"))
"""Tasks of the scene: the template and its copies, all in one topic of one workgroup."""
HISTORY = min(int(os.environ.get("AGENT_HUB_TASK_ROWS_HISTORY", "25000")), TASKS)
"""The tasks among them that carry the template's whole history (the template and its copies by `scene.clone`). All
`TASKS` did not fit: a test VM leaves the server about 5 GiB of disk, a task with its history takes about 60 kB of it,
and the run with 100,000 of them ended with `DiskFull` while they were copied."""
PAD_AUDIT = int(os.environ.get("AGENT_HUB_TASK_ROWS_PAD", "1000000"))
"""Audit rows of other actions besides those of the copies."""
WARM = int(os.environ.get("AGENT_HUB_TASK_ROWS_WARM", "300"))
FIRST = 3
"""Requests of a call before its warm ones."""
TEMPLATE_SESSIONS = 1
TEMPLATE_TURNS = 1
"""The template's history is short on purpose: `HISTORY` tasks carry it, and a task row reads its task's sessions and
events by index, one task at a time."""
EPIC_EVERY = 500
"""Every task of the copies whose number is a multiple of this is an epic of the topic."""
EPIC_CHILDREN = 25
"""The stories of an epic, each with a start and a due date."""
STEP_EVERY = 200
"""Every task of the copies whose number leaves 7 modulo this waits for the writer by name."""
SECOND_EVERY = 3
"""Every task of the copies whose number is a multiple of this runs the second program."""
SECOND = str(CODEX["agent_program"])
FIRST_PROGRAM = "claude-code"
"""The program of a task without a combination: the default of `hub.task.agent_program`."""
PAGE = 50
LIST_ORDERS = ("activity", tasks_read.URGENCY, tasks_read.RANK, "tokens")
"""The orders of the workgroup's task list besides its default, one of each statement of `agent_hub.tasks.read`: a time
column (`rows.task_rows`), the urgency (`_by_urgency`), the rank a person sets (`_by_rank`) and a consumption figure
(`_by_figure`)."""
QUERY_ORDERS = (("created", "desc"), ("due", "asc"))
"""The orders of a query the workgroup's task list is read in (`agent_hub.tasks.query.ordered_page`): by a time, whose
key is the time in the resolution of the API, and by a day a task may lack, whose keys put the tasks with one first."""
QUERY_SHOWN = {"created": "created_at", "due": "due_date"}
"""The field of a task row that shows the value a query orders by."""
MOVED = ranks.MOVE_MAX
"""The tasks one request of `POST /v1/tasks/rank` moves: the most one request may name, so the largest request has its
figure as the largest pages of the lists have theirs."""
STEP_SECONDS = 0.2
BOUND = maximum.DEFAULT_SECONDS
SESSION_REQUESTS = 10_000_000
"""The rate limit of a browser session key in this test (as in `test_hub_calls_at_volume.py`, `SESSION_REQUESTS`)."""
URGENCIES = ("low", "normal", "high", "urgent")

BARE_OWN = ("id", "number", "rank", "created_at")
BARE_NUMBERS = 1_000_000
"""A bare copy `g` holds the template's number + this + `g`, above every copy of `scene.clone`."""
BARE = (
    "INSERT INTO hub.task (id, number, rank, created_at, {listed})"
    " SELECT pg_temp.v7(t.id::text || ':bare:' || g), t.number + %s + g, 'zz' || lpad(g::text, 6, '0') || '1',"
    " t.created_at - g * interval '1 second', {copied} FROM generate_series(1, %s) g, hub.task t WHERE t.id = %s"
)
"""The copies of the template's task row alone (module docstring, "The scene"): an ID of version 7 (`scene.V7`), a
number, a rank behind the ranks of `scene.clone` (`z` and six digits) and a creation before the template's, one second
apart; every other column as the hub and its triggers filled it for the template."""
SHAPE = """
UPDATE hub.task t SET
  topic_id = %(topic)s,
  status = CASE WHEN t.number %% 2 = 0 THEN 'inProgress' ELSE 'todo' END,
  agent_program = CASE WHEN t.number %% %(second_every)s = 0 THEN %(second)s ELSE t.agent_program END,
  issue_type = CASE WHEN t.number %% %(every)s = 0 THEN 'epic'
    WHEN t.number %% %(every)s <= %(children)s THEN 'story' ELSE t.issue_type END,
  parent_id = CASE WHEN t.number %% %(every)s BETWEEN 1 AND %(children)s THEN
    (SELECT e.id FROM hub.task e WHERE e.org_id = t.org_id AND e.number = t.number - t.number %% %(every)s
      AND e.number > %(first)s) END,
  start_date = CASE WHEN t.number %% %(every)s BETWEEN 1 AND %(children)s
    THEN %(day)s::date + (t.number %% 60)::int END,
  due_date = CASE WHEN t.number %% %(every)s BETWEEN 1 AND %(children)s
    THEN %(day)s::date + (t.number %% 60)::int + 14 END
WHERE t.org_id = %(org)s AND t.number > %(first)s
"""
"""The copies' places: the template's topic (`scene.clone` gives every copy an ID of its own for each ID that names no
principal, organization, workgroup or device, so also for the topic), status, program, the epics with their stories and
the stories' dates."""
COMBINED = """
INSERT INTO hub.task_combination (task_id, agent_program, provider_family, access_kind, created_at)
SELECT t.id, %(second)s, %(family)s, %(kind)s, t.created_at FROM hub.task t
WHERE t.org_id = %(org)s AND t.number > %(first)s AND t.number %% %(second_every)s = 0
ON CONFLICT (task_id) DO UPDATE SET agent_program = EXCLUDED.agent_program,
  provider_family = EXCLUDED.provider_family, access_kind = EXCLUDED.access_kind
"""
"""The combination of every copy of the second program, as its creation would have stored it."""
SINCE = "CASE WHEN t.number > %(bare)s THEN %(now)s::timestamptz ELSE t.created_at END"
STEPS = (
    "UPDATE hub.task_attention a SET category = %(category)s, reason = %(reason)s, ref_kind = 'user',"
    f" ref_id = %(user)s, since = {SINCE} FROM hub.task t WHERE t.id = a.task_id AND t.org_id = %(org)s"
    " AND t.number > %(first)s AND t.number %% %(step)s = 7",
    "INSERT INTO hub.task_attention (task_id, org_id, wg_id, owner_id, category, reason, since, seq,"
    " subagents_total, subagents_active, updated_at, ref_kind, ref_id)"
    f" SELECT t.id, t.org_id, t.wg_id, t.owner_id, %(category)s, %(reason)s, {SINCE}, 1, 0, 0, t.created_at,"
    " 'user', %(user)s FROM hub.task t WHERE t.org_id = %(org)s AND t.number > %(first)s"
    " AND t.number %% %(step)s = 7 AND NOT EXISTS (SELECT 1 FROM hub.task_attention a WHERE a.task_id = t.id)",
)
"""The attention record of every copy that waits for the writer by name: changed where the copy has one, else new. A
copy with its history waits since its creation and a bare one since now (`SINCE`), so the first page of the open steps,
the longest waiting first, holds tasks with their history."""
ENDED = (
    "UPDATE hub.session SET state = 'stopped', state_reason = NULL, ended_at = COALESCE(ended_at, created_at)"
    " WHERE state NOT IN ('stopped', 'failed')"
)
"""Every session of the scene that has not ended, ended as migration `0065_local_sessions_without_device` ends one: the
session the hub starts for the template's waiting prompt when its last main session stops, and its copies. No device
holds a session of the scene as running, so the scheduler places a new task as on a fleet with room."""
VACUUMED = ("task", "task_attention", "task_combination", "session", "event")


@dataclass(frozen=True)
class Built:
    """What the calls name in the built scene."""

    topic: str
    board: str
    column: str
    epics: int
    epic: str
    children: int
    steps: int
    todo: int
    second_task: str
    sessions: int
    """The sessions of `second_task`: the template's main sessions and the one of its waiting prompt (`ENDED`)."""
    owner: str
    """The owner of every task of the scene."""
    category: str
    """The attention category with the most records, and how many it holds (`records`)."""
    records: int
    devices: tuple[Actor, ...]
    """Every device of the workgroup: the scene's two and the further ones that carry the copies' sessions."""
    counts: dict[str, int]


@dataclass(frozen=True)
class Call:
    """One call of the test: how to send its request `index` and how to check the answer (unmeasured)."""

    name: str
    method: str
    route: str
    send: Callable[[int], httpx.Response]
    check: Callable[[int, httpx.Response], None]
    ready: Callable[[], None] | None = None
    """What the call needs before each request, unmeasured (the devices online for a new task)."""

    @property
    def label(self) -> str:
        """The route as the hub's timing labels its requests and owns their statements."""
        return f"{self.method} {self.route}"


@dataclass
class Cell:
    """The hub's figures of one call: per request its time, its statements and their time; the longest statement."""

    name: str
    first: list[float] = field(default_factory=list)
    warm: list[float] = field(default_factory=list)
    statements: list[int] = field(default_factory=list)
    database: list[float] = field(default_factory=list)
    longest_statement: float = 0.0
    longest_shape: str = ""
    requests_over: int = 0
    statements_over: int = 0
    beside: float = 0.0
    """The longest statement of another owner while the call's requests ran (module docstring, "The measure")."""
    beside_owner: str = ""
    beside_over: int = 0
    failures: int = 0

    def add(self, call: Call, found: timing.Snapshot, first: bool) -> None:
        self.failures += found.failures
        routes = [r for r in found.routes if (r.method, r.route) == (call.method, call.route)]
        assert [r.count for r in routes] == [1], f"{call.name}: not one request of the route recorded: {found.routes}"
        (self.first if first else self.warm).append(routes[0].largest)
        self.requests_over += routes[0].over
        owned = [s for s in found.statements if s.owner == call.label or s.owner.startswith(f"{call.label} (")]
        self.statements.append(sum(s.count for s in owned))
        self.database.append(sum(s.seconds for s in owned))
        for statement in found.statements:
            if statement in owned:
                self.statements_over += statement.over
                if statement.largest > self.longest_statement:
                    self.longest_statement, self.longest_shape = statement.largest, statement.shape.text[:100]
            else:
                self.beside_over += statement.over
                if statement.largest > self.beside:
                    self.beside, self.beside_owner = statement.largest, statement.owner

    @property
    def over(self) -> bool:
        return bool(self.requests_over or self.statements_over or self.beside_over)

    def document(self) -> dict[str, Any]:
        warm = sorted(self.warm)
        return {
            "call": self.name,
            "requests": len(self.first) + len(self.warm),
            "first_ms": [round(s * 1000, 1) for s in self.first],
            "warm_median_ms": round(statistics.median(warm) * 1000, 1),
            "slowest_ms": round(max(*self.first, *warm) * 1000, 1),
            "requests_over": self.requests_over,
            "statements_median": statistics.median(self.statements),
            "statements_most": max(self.statements),
            "database_ms_median": round(statistics.median(self.database) * 1000, 1),
            "database_ms_most": round(max(self.database) * 1000, 1),
            "longest_statement_ms": round(self.longest_statement * 1000, 1),
            "longest_statement": self.longest_shape,
            "statements_over": self.statements_over,
            "beside_longest_ms": round(self.beside * 1000, 1),
            "beside_owner": self.beside_owner,
            "beside_over": self.beside_over,
        }

    def line(self) -> str:
        found = self.document()
        return (
            f"{self.name}: {found['requests']} requests, first {found['first_ms']} ms, warm median"
            f" {found['warm_median_ms']} ms, slowest {found['slowest_ms']} ms, {self.requests_over} over; statements"
            f" per request {found['statements_median']:g} (median), {found['statements_most']} at most, in the"
            f" database {found['database_ms_median']} ms (median), {found['database_ms_most']} ms at most; longest"
            f" statement {found['longest_statement_ms']} ms ({self.longest_shape}), {self.statements_over} over;"
            f" beside: longest {found['beside_longest_ms']} ms ({self.beside_owner or 'none'}), {self.beside_over} over"
        )


def grow(
    admin: psycopg.Connection[Any], database: HubDatabase, desk: Desk, template: scene.Template, subject: str
) -> int:
    """The copies' places (module docstring, "The scene"), as the superuser with the triggers off, then the quiet
    database (`quiet`); the number above which the copies' numbers lie."""
    ((number,),) = admin.execute("SELECT number FROM hub.task WHERE id = %s", (template.task,)).fetchall()
    first = int(number) + 100000  # `scene.SPECIAL`: a copy `k` holds the template's number + 100000 + k
    params = {
        "org": desk.org,
        "topic": subject,
        "first": first,
        "second": SECOND,
        "family": CODEX["provider_family"],
        "kind": CODEX["access_kind"],
        "second_every": SECOND_EVERY,
        "every": EPIC_EVERY,
        "children": EPIC_CHILDREN,
        "step": STEP_EVERY,
        "day": desk.hub.clock().date(),
        "category": ASSIGNED[0],
        "reason": ASSIGNED[1],
        "user": desk.scene.writer.id,
        "bare": int(number) + BARE_NUMBERS,
        "now": desk.hub.clock(),
    }
    columns = [
        str(row[0])
        for row in admin.execute(
            "SELECT column_name FROM information_schema.columns WHERE table_schema = 'hub' AND table_name = 'task'"
            " AND NOT (column_name = ANY(%s)) ORDER BY ordinal_position",
            (list(BARE_OWN),),
        ).fetchall()
    ]
    listed, copied = ", ".join(columns), ", ".join(f"t.{name}" for name in columns)
    admin.execute("SET session_replication_role = replica")
    admin.execute(BARE.format(listed=listed, copied=copied), (BARE_NUMBERS, TASKS - HISTORY, template.task))
    for statement in (SHAPE, COMBINED, *STEPS, ENDED):
        admin.execute(statement, {name: value for name, value in params.items() if f"%({name})s" in statement})
    admin.execute("SET session_replication_role = origin")
    # the seed is written back before the first measured call, as in the other volume scenes: the vacuum, the wait for
    # the autovacuum workers and the checkpoint (`tests/platform/hub/quiet.py`)
    quiet(database, *(f"hub.{table}" for table in VACUUMED))
    held = admin.execute("SELECT count(*) FROM hub.task WHERE topic_id = %s", (subject,)).fetchall()[0][0]
    assert held == TASKS, f"the topic holds {held} tasks, not {TASKS}"
    return first


def facts(admin: psycopg.Connection[Any], desk: Desk, subject: str, first: int) -> dict[str, Any]:
    """What the built scene holds for the calls' checks."""

    def one(query: str, *params: object) -> Any:
        return admin.execute(query, params or None).fetchall()[0][0]

    epic, children = admin.execute(
        "SELECT parent_id::text, count(*) FROM hub.task WHERE topic_id = %s AND parent_id IS NOT NULL GROUP BY 1"
        " ORDER BY 2 DESC, 1 LIMIT 1",
        (subject,),
    ).fetchall()[0]
    second = (
        "SELECT id::text FROM hub.task WHERE org_id = %s AND number > %s AND agent_program = %s"
        " AND issue_type NOT IN ('epic', 'story') AND number < %s ORDER BY number LIMIT 1 OFFSET %s"
    )
    category, records = admin.execute(
        "SELECT category, count(*) FROM hub.task_attention WHERE org_id = %s GROUP BY 1 ORDER BY 2 DESC, 1 LIMIT 1",
        (desk.org,),
    ).fetchall()[0]
    return {
        "owner": str(one("SELECT DISTINCT owner_id::text FROM hub.task WHERE topic_id = %s", subject)),
        "category": str(category),
        "records": int(records),
        "epics": int(one("SELECT count(*) FROM hub.task WHERE topic_id = %s AND issue_type = 'epic'", subject)),
        "epic": str(epic),
        "children": int(children),
        "steps": int(
            one(
                "SELECT count(*) FROM hub.task_attention WHERE ref_id = %s AND reason = %s",
                desk.scene.writer.id,
                ASSIGNED[1],
            )
        ),
        "todo": int(one("SELECT count(*) FROM hub.task WHERE topic_id = %s AND status = 'todo'", subject)),
        # a task of the second program with its history: a copy of `scene.clone`, below the bare copies' numbers
        "second_task": (task := str(one(second, desk.org, first, SECOND, first + HISTORY, HISTORY // 10))),
        "sessions": int(one("SELECT count(*) FROM hub.session WHERE task_id = %s", task)),
        "combinations": int(one("SELECT count(*) FROM hub.task_combination WHERE agent_program = %s", SECOND)),
    }


def build(desk: Desk, world: World, database: HubDatabase) -> Built:
    """The scene of the module docstring."""
    subject = topic(desk)
    shown = [column(new_id(), "todo"), column(new_id(), "inProgress"), column(new_id(), "completed")]
    board, _stored = board_of(desk, subject, *shown)
    devices = scene.fleet(desk, world)  # while the scene's invites are valid: the template moves the clock by hours
    template = scene.build_template(desk, sessions=TEMPLATE_SESSIONS, turns=TEMPLATE_TURNS)
    desk.walk(template.mains[-1], "stopping", "stopped")  # no copy leaves a session a device holds as running
    response = fields(desk, template.task, {"topic_id": subject})
    assert response.status_code == 200, response.text
    clock = desk.hub.clock
    with database.admin() as admin:
        seconds = scene.clone(
            admin, template, HISTORY, PAD_AUDIT, clock(), devices=tuple(device.id for device in devices)
        )
        # the copies' times reach `HISTORY` seconds past the template: the measurement runs after the last of them
        clock.advance(timedelta(seconds=TASKS, days=1).total_seconds())
        started = time.monotonic()
        first = grow(admin, database, desk, template, subject)
        seconds["grow"] = time.monotonic() - started
        found = facts(admin, desk, subject, first)
        counts = scene.counts(admin, template.device)
    print(f"\nscene: {counts}; built in {sum(seconds.values()):.0f} s ({ {k: round(v) for k, v in seconds.items()} })")
    print(f"scene: {found}")
    assert found["epics"] >= TASKS // EPIC_EVERY - 2, found
    assert found["children"] == EPIC_CHILDREN, found
    assert found["sessions"] >= TEMPLATE_SESSIONS, found
    assert found["steps"] >= TASKS // STEP_EVERY - 2, found
    assert found["combinations"] >= TASKS // SECOND_EVERY - 2, found
    return Built(
        topic=subject,
        board=board,
        column=str(shown[0]["column_id"]),
        epics=found["epics"],
        epic=found["epic"],
        children=found["children"],
        steps=found["steps"],
        todo=found["todo"],
        second_task=found["second_task"],
        sessions=found["sessions"],
        owner=found["owner"],
        category=found["category"],
        records=found["records"],
        devices=(desk.scene.device, desk.scene.other_device, *devices),
        counts={
            **counts,
            "tasks with history": HISTORY,
            **{name: found[name] for name in ("epics", "steps", "combinations")},
            f"attention records of {found['category']}": found["records"],
        },
    )


Check = Callable[[int, httpx.Response], None]


def rows(count: int, key: str = "rows") -> Check:
    """The answer lists `count` rows under `key`, and the task row of each names a program."""

    def check(_index: int, response: httpx.Response) -> None:
        found = response.json()[key]
        assert len(found) == count, f"{len(found)} {key}, not {count}"
        assert all(row.get("task", row).get("agent_program") for row in found), "a task row names no program"

    return check


def agents(count: int) -> Check:
    """A full page of the owner's main agents with more of them behind it."""

    def check(index: int, response: httpx.Response) -> None:
        assert response.json()["next_before"] is not None, "the owner's main agents end with the page"
        rows(count, "items")(index, response)

    return check


def starts(index: int, response: httpx.Response) -> None:
    """The full page of the session starts."""
    assert response.json()["total"] >= session_starts.TASKS_MAX, response.json()["total"]
    rows(session_starts.TASKS_MAX, "tasks")(index, response)


def attention(built: Built, count: int) -> Check:
    """A first page of the category's records with the list's bounded total."""

    def check(index: int, response: httpx.Response) -> None:
        listed_total = response.json()["total"]
        assert listed_total >= min(built.records, attention_read.TOTAL_MAX), f"total {listed_total}"
        rows(min(built.records, count), "items")(index, response)

    return check


def one_task(_index: int, response: httpx.Response) -> None:
    """The task of the second program, read alone (`agent_hub.tasks.read.get_task`, one read of `rows.tasks_json`)."""
    assert response.json()["task"]["agent_program"] == SECOND, response.json()["task"]


def behind(desk: Desk) -> Call:
    """The page behind the first largest page of the organization's task list, asked for with that page's cursor
    (`next_before`). The scene holds more tasks than `tasks_read.ORG_TOTAL_MAX`, so the walk that counts the list ends
    before it holds every task and a second statement walks from the cursor (`agent_hub.tasks.read.list_org_tasks`).
    The first page is read once before the cell's first request, unmeasured (`Call.ready`)."""
    reader, path, limit = desk.scene.reader.browser, f"/v1/orgs/{desk.org}/tasks", str(tasks_read.LIST_MAX)
    first: dict[str, Any] = {}

    def ready() -> None:
        if first:
            return
        response = reader.get(path, params={"limit": limit})
        assert response.status_code == 200, f"the first page: {response.status_code} {response.text[:300]}"
        first.update(response.json())
        assert first["next_before"] is not None, "the organization's tasks end with the first page"
        counted = min(TASKS, tasks_read.ORG_TOTAL_MAX + 1)
        assert first["total"] >= counted, f"total {first['total']}, not {counted}: the first walk holds every task"

    def check(index: int, response: httpx.Response) -> None:
        body = response.json()
        shown = {row["task_id"] for row in first["tasks"]}
        listed = [row["task_id"] for row in body["tasks"]]
        assert len(set(listed)) == len(listed), "the page behind the first names a task twice"
        again = shown.intersection(listed)
        assert not again, f"{len(again)} tasks of the first page stand on the page behind it: {sorted(again)[:3]}"
        assert body["total"] == first["total"], f"total {body['total']}, not {first['total']} as on the first page"
        rows(tasks_read.LIST_MAX, "tasks")(index, response)

    return Call(
        "GET org tasks (page behind the largest page)",
        "GET",
        "/v1/orgs/{org}/tasks",
        lambda _i: reader.get(path, params={"limit": limit, "before": first["next_before"]}),
        check,
        ready,
    )


def queried(desk: Desk, field: str, direction: str) -> Call:
    """The first page of the workgroup's task list in the order of a query (`agent_hub.tasks.query.ordered_page`, the
    statement of `rows.task_rows` with the keys of the query): by one field, and the answer in that order."""
    asked = json.dumps({"order": [{"field": field, "dir": direction}]})
    shown = QUERY_SHOWN[field]

    def check(index: int, response: httpx.Response) -> None:
        values = [row[shown] for row in response.json()["tasks"]]
        assert None not in values, f"a task without {shown} stands before the tasks with one"
        assert values == sorted(values, reverse=direction == "desc"), f"not in the order of {field} {direction}"
        rows(tasks_read.LIST_DEFAULT, "tasks")(index, response)

    return Call(
        f"GET workgroup tasks (query order {field} {direction})",
        "GET",
        "/v1/workgroups/{wg}/tasks",
        lambda _i: desk.scene.writer.browser.get(f"/v1/workgroups/{desk.wg}/tasks", params={"query": asked}),
        check,
    )


def ranked(desk: Desk) -> Call:
    """`POST /v1/tasks/rank` (`agent_hub.boards.ranks.move_many`, whose answer and frames are one read of
    `rows.tasks_json`) of `MOVED` tasks at once: the workgroup's first `MOVED` + 2 tasks by rank, read once before the
    cell's first request, unmeasured (`Call.ready`); those between the first and the last of them go behind the last
    and then in front of the first, in turn, so every request changes the rank of each."""
    writer = desk.scene.writer.browser
    first: list[str] = []

    def ready() -> None:
        if first:
            return
        listed = {"order": tasks_read.RANK, "limit": str(MOVED + 2)}
        response = writer.get(f"/v1/workgroups/{desk.wg}/tasks", params=listed)
        assert response.status_code == 200, f"the first tasks by rank: {response.status_code} {response.text[:300]}"
        first.extend(row["task_id"] for row in response.json()["tasks"])
        assert len(first) == MOVED + 2, f"{len(first)} tasks by rank, not {MOVED + 2}"

    def send(index: int) -> httpx.Response:
        place = {"after_task_id": first[-1]} if index % 2 == 0 else {"before_task_id": first[0]}
        return writer.post("/v1/tasks/rank", json={"task_ids": first[1:-1], **place})

    def check(index: int, response: httpx.Response) -> None:
        moved = [row["task_id"] for row in response.json()["tasks"]]
        assert moved == first[1:-1], "the answer does not hold the moved tasks in the order named"
        rows(MOVED, "tasks")(index, response)

    return Call("POST tasks/rank", "POST", "/v1/tasks/rank", send, check, ready)


def calls(desk: Desk, world: World, built: Built, made: dict[str, list[str]]) -> list[Call]:
    """The calls in the order they are measured: the two creations last, since their tasks enter the workgroup's
    pages."""
    reader, writer = desk.scene.reader.browser, desk.scene.writer.browser
    device = Fleet(world).client(desk.scene.device)
    org, wg = desk.org, desk.wg

    def total(count: int, key: str, most: int) -> Callable[[int, httpx.Response], None]:
        def check(index: int, response: httpx.Response) -> None:
            assert response.json()["total"] == count, f"total {response.json()['total']}, not {count}"
            rows(min(count, most), key)(index, response)

        return check

    def view(_index: int, response: httpx.Response) -> None:
        shown = [card for found in response.json()["columns"] for card in found["cards"]]
        assert shown, "the view shows no card"
        assert all(card.get("agent_program") for card in shown), "a card of the view names no program"
        assert SECOND in {card["agent_program"] for card in shown}, "no card of the view is of the second program"

    def cards(_index: int, response: httpx.Response) -> None:
        body = response.json()
        assert body["total"] == built.todo, f"the column holds {body['total']} cards, not {built.todo}"
        assert body["tasks"], "the column's page holds no card"
        assert all(card.get("agent_program") for card in body["tasks"]), "a card of the column names no program"

    def device_task(_index: int, response: httpx.Response) -> None:
        body = response.json()
        assert body["task"]["agent_program"] == SECOND, body["task"]
        assert len(body["sessions"]) == built.sessions, f"{len(body['sessions'])} sessions of the task"

    def changed(index: int, response: httpx.Response) -> None:
        body = response.json()
        task = body.get("task", body)
        assert (task["urgency"], task["agent_program"]) == (URGENCIES[index % 4], SECOND), task

    def created(program: str) -> Callable[[int, httpx.Response], None]:
        def check(_index: int, response: httpx.Response) -> None:
            body = response.json()
            assert body["session"] is not None, "the new task got no session"
            assert body["task"]["agent_program"] == program, body["task"]
            made[program].append(body["task"]["task_id"])

        return check

    def in_order(order: str) -> Callable[[int], httpx.Response]:
        return lambda _i: writer.get(f"/v1/workgroups/{wg}/tasks", params={"order": order})

    def online() -> None:
        for each in built.devices:
            desk.online(each)

    listed = f"/v1/device/workgroups/{wg}/tasks"
    largest = str(device_tasks.LIST_MAX)
    timeline = f"/v1/orgs/{org}/topics/{built.topic}/timeline"
    writes = f"/v1/tasks/{built.second_task}/fields"
    return [
        Call(
            "GET view",
            "GET",
            "/v1/orgs/{org}/boards/{board}/view",
            lambda _i: get(desk, f"/boards/{built.board}/view"),
            view,
        ),
        Call(
            "GET cards",
            "GET",
            "/v1/orgs/{org}/boards/{board}/columns/{column}/cards",
            lambda _i: get(desk, f"/boards/{built.board}/columns/{built.column}/cards"),
            cards,
        ),
        Call(
            "GET timeline (epics)",
            "GET",
            "/v1/orgs/{org}/topics/{topic}/timeline",
            lambda _i: reader.get(timeline),
            total(built.epics, "rows", PAGE),
        ),
        Call(
            "GET timeline (children of an epic)",
            "GET",
            "/v1/orgs/{org}/topics/{topic}/timeline",
            lambda _i: reader.get(timeline, params={"parent": built.epic}),
            total(built.children, "rows", PAGE),
        ),
        Call(
            "GET open-steps",
            "GET",
            "/v1/me/open-steps",
            lambda _i: writer.get("/v1/me/open-steps", params={"limit": str(PAGE)}),
            total(built.steps, "items", PAGE),
        ),
        Call(
            "GET device task",
            "GET",
            "/v1/device/tasks/{task}",
            lambda _i: device.get(f"/v1/device/tasks/{built.second_task}"),
            device_task,
        ),
        Call(
            "GET device workgroup tasks",
            "GET",
            "/v1/device/workgroups/{wg}/tasks",
            lambda _i: device.get(listed),
            rows(device_tasks.LIST_DEFAULT, "tasks"),
        ),
        Call(
            "GET device workgroup tasks (largest page)",
            "GET",
            "/v1/device/workgroups/{wg}/tasks",
            lambda _i: device.get(listed, params={"limit": largest}),
            rows(device_tasks.LIST_MAX, "tasks"),
        ),
        Call(
            "GET main-agents",
            "GET",
            "/v1/orgs/{org}/main-agents",
            lambda _i: reader.get(f"/v1/orgs/{org}/main-agents", params={"owner": built.owner}),
            agents(main_agents.LIST_DEFAULT),
        ),
        Call(
            "GET main-agents (largest page)",
            "GET",
            "/v1/orgs/{org}/main-agents",
            lambda _i: reader.get(
                f"/v1/orgs/{org}/main-agents", params={"owner": built.owner, "limit": str(main_agents.LIST_MAX)}
            ),
            agents(main_agents.LIST_MAX),
        ),
        Call(
            "GET session-starts",
            "GET",
            "/v1/orgs/{org}/session-starts",
            lambda _i: reader.get(f"/v1/orgs/{org}/session-starts"),
            starts,
        ),
        Call(
            "GET attention",
            "GET",
            "/v1/orgs/{org}/attention",
            lambda _i: reader.get(f"/v1/orgs/{org}/attention", params={"category": built.category}),
            attention(built, attention_read.LIST_DEFAULT),
        ),
        Call(
            "GET attention (largest page)",
            "GET",
            "/v1/orgs/{org}/attention",
            lambda _i: reader.get(
                f"/v1/orgs/{org}/attention",
                params={"category": built.category, "limit": str(attention_read.LIST_MAX)},
            ),
            attention(built, attention_read.LIST_MAX),
        ),
        Call(
            "GET workgroup tasks",
            "GET",
            "/v1/workgroups/{wg}/tasks",
            lambda _i: writer.get(f"/v1/workgroups/{wg}/tasks"),
            rows(tasks_read.LIST_DEFAULT, "tasks"),
        ),
        Call(
            "GET workgroup tasks (largest page)",
            "GET",
            "/v1/workgroups/{wg}/tasks",
            lambda _i: writer.get(f"/v1/workgroups/{wg}/tasks", params={"limit": str(tasks_read.LIST_MAX)}),
            rows(tasks_read.LIST_MAX, "tasks"),
        ),
        *(
            Call(
                f"GET workgroup tasks (order {order})",
                "GET",
                "/v1/workgroups/{wg}/tasks",
                in_order(order),
                rows(tasks_read.LIST_DEFAULT, "tasks"),
            )
            for order in LIST_ORDERS
        ),
        *(queried(desk, field, direction) for field, direction in QUERY_ORDERS),
        Call(
            "GET org tasks",
            "GET",
            "/v1/orgs/{org}/tasks",
            lambda _i: reader.get(f"/v1/orgs/{org}/tasks"),
            rows(tasks_read.LIST_DEFAULT, "tasks"),
        ),
        Call(
            "GET org tasks (largest page)",
            "GET",
            "/v1/orgs/{org}/tasks",
            lambda _i: reader.get(f"/v1/orgs/{org}/tasks", params={"limit": str(tasks_read.LIST_MAX)}),
            rows(tasks_read.LIST_MAX, "tasks"),
        ),
        behind(desk),
        Call(
            "GET task",
            "GET",
            "/v1/tasks/{task}",
            lambda _i: writer.get(f"/v1/tasks/{built.second_task}"),
            one_task,
        ),
        Call(
            "PUT fields",
            "PUT",
            "/v1/tasks/{task}/fields",
            lambda i: writer.put(writes, json={"urgency": URGENCIES[i % 4]}),
            changed,
        ),
        ranked(desk),
        Call(
            "POST tasks (no program named)",
            "POST",
            "/v1/tasks",
            lambda _i: desk.create(desk.scene.writer),
            created(FIRST_PROGRAM),
            online,
        ),
        Call(
            "POST tasks (second program named)",
            "POST",
            "/v1/tasks",
            lambda _i: desk.create(desk.scene.writer, program=CODEX),
            created(SECOND),
            online,
        ),
    ]


def measure(desk: Desk, call: Call, monkeypatch: pytest.MonkeyPatch) -> Cell:
    """`FIRST` and then `WARM` requests of the call, each with figures of its own (module docstring, "The measure")."""
    cell = Cell(call.name)
    for index in range(FIRST + WARM):
        if call.ready is not None:
            call.ready()
        desk.hub.clock.advance(STEP_SECONDS)
        figures = timing.Timings()
        monkeypatch.setattr(timing, "TIMINGS", figures)
        response = call.send(index)
        assert response.status_code == 200, f"{call.name}: {response.status_code} {response.text[:300]}"
        cell.add(call, figures.snapshot(), index < FIRST)
        call.check(index, response)
    return cell


@pytest.fixture
def hub_pool(migrated_db: HubDatabase) -> Iterator[ConnectionPool[Any]]:
    """The hub's pool as the hub opens it (`open_pool`'s sizes: production's 10 connections), not the suite's 4."""
    pool = open_pool(parse_connection_string(migrated_db.writer_url))
    try:
        yield pool
    finally:
        pool.close()


@pytest.fixture
def world(hub: Any) -> World:
    return World(hub)


def test_the_task_rows_and_a_task_of_the_second_program_hold_the_bound(
    world: World, migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setitem(limits.PER_MINUTE, "session", SESSION_REQUESTS)
    desk = Desk(org_device_scene(world))
    built = build(desk, world, migrated_db)
    freeze_start_heap()
    made: dict[str, list[str]] = {FIRST_PROGRAM: [], SECOND: []}
    cells = [measure(desk, call, monkeypatch) for call in calls(desk, world, built, made)]
    with migrated_db.admin() as admin:
        # the trigger's work, read from the rows: every task created with the second program holds it, with its
        # combination; a task created without a named one holds the default (and a combination of the same program
        # where the hub chose one, which the report counts)
        stored = {
            program: tuple(
                admin.execute(
                    "SELECT count(*), count(c.task_id) FROM hub.task t LEFT JOIN hub.task_combination c"
                    " ON c.task_id = t.id AND c.agent_program = t.agent_program"
                    " WHERE t.id = ANY(%s::uuid[]) AND t.agent_program = %s",
                    (tasks, program),
                ).fetchall()[0]
            )
            for program, tasks in made.items()
        }
        # the placement per cell (module docstring, "The calls"): the new sessions of its tasks that are on a device
        placed = {
            program: tuple(
                admin.execute(
                    "SELECT count(*) FILTER (WHERE device_id IS NOT NULL), count(*) FROM hub.session"
                    " WHERE task_id = ANY(%s::uuid[])",
                    (tasks,),
                ).fetchall()[0]
            )
            for program, tasks in made.items()
        }
    each = FIRST + WARM
    assert stored[SECOND] == (each, each), f"tasks of the second program and their combinations: {stored}"
    assert stored[FIRST_PROGRAM][0] == each, f"tasks without a named program that hold the default: {stored}"
    assert sum(cell.failures for cell in cells) == 0, "the hub's measurement failed (Timings.failures)"
    print(
        f"machine: {os.cpu_count()} CPUs; new sessions placed on a device: without a named program"
        f" {placed[FIRST_PROGRAM][0]} of {placed[FIRST_PROGRAM][1]}, with the second program {placed[SECOND][0]} of"
        f" {placed[SECOND][1]}; tasks created without a named program that hold a combination:"
        f" {stored[FIRST_PROGRAM][1]} of {each}"
    )
    for cell in cells:
        print(cell.line(), flush=True)
    document = {
        "tasks": TASKS,
        "first": FIRST,
        "warm": WARM,
        "scene": built.counts,
        "placed": {program: list(found) for program, found in placed.items()},
    }
    print("task-rows-report-json: " + json.dumps({**document, "cells": [cell.document() for cell in cells]}))
    # a time over the bound is reported, never a failure of a test run (ADR-3753, `overrun.py`)
    overrun.report(f"requests or statements over {BOUND * 1000:.0f} ms", (cell.line() for cell in cells if cell.over))
