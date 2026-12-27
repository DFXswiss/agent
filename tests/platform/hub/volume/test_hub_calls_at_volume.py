"""A test that meets the requirement of ADR-1191 section 7 in part: it fails when a single request of a route of its
table, or a statement behind it, takes longer than 100 ms, measured as section 2 says, at a volume like production's
(rule E-87). Missing for the whole requirement: a workflow that runs it in CI, on a dedicated runner (CONTRIBUTING);
the other routes (it measures a subset of the inventory's route rows); a failure for the listed calls (`KNOWN_OVER`
decides no verdict); cold cells with an empty page cache; and the tables its scene leaves empty ("The scene of a call").

**The scene** (`scene.py`): one template task built through the hub's own helpers and copied in SQL to `TASKS` tasks,
with `PAD_AUDIT` further audit rows, at the counts of production that `scene.PRODUCTION` names with their sources. The
counts it reached are part of the report.

**The measure.** The hub records every request and statement itself (`agent_hub.http.timing`, #1199): the request from
the hub's outermost middleware to the last body message of its answer, each statement on the pool's connections with
its owner, the request. The test reads that recording, not a clock of its own: before each request it gives the
process fresh figures (`timing.TIMINGS`), after it reads the route's longest request and count over the bound, and the
longest statement and count over the bound of every statement the request owned (also after its answer, `(late)`).
So the client's own time (the test client, its contract checks) is no part of the figure, and the request time and the
database time are reported apart.

**Cells.** Every call of `CALLS` is sent `WARM` times on the pool's warm connections (`LISTED_WARM` times for a call
of `KNOWN_OVER`) and `COLD` times each on a connection that ran no statement before (the pool's idle connections closed
and replaced before the request): the plans and the catalog of that connection are cold, as after a hub start or a
pool's renewal. The cold page cache of the operating system is not produced here (the test cannot restart PostgreSQL
or drop the caches of a runner); `uncertain` in the report says so.

**The verdict.** A call that is not in `KNOWN_OVER` with one request or one statement over 100 ms in any cell fails the
test: strict, no skip, no retry, no threshold above 100 ms, no percentile. A call of `KNOWN_OVER` - a known violation
of this scene with its entry of the inventory (`docs/platform/hub-call-inventory.md`, ADR-1191 section 7) - never
decides the verdict: it is measured every run with `LISTED_WARM` warm requests and reported at the end of the output
(section "known violations", one line each: over in this run, k of n, worst request and that request's statement
profile; or held in this run, 0 of n) and as one JSON line (`volume-report-json:`, also written to the file named by
`AGENT_HUB_VOLUME_REPORT` when set). Why: a listed call breaks the bound in rare single requests (each row's evidence
names how rare); on the same head ae7052b one run saw V1 hold (0 of 370) and the next saw it over (6 of 370), so a
verdict that depended on a listed call would depend on chance and prove nothing. What the test proves: no unlisted
measured call breaks the bound at this volume on the machine that ran it, with the tables the scene leaves empty read
on no rows ("The scene of a call"), and every listed call is measured and reported every run. A call is listed when
the inventory names it a violation and a run of this test, on the path the call's row measures, showed it over; the
inventory says for each what is not known (the code or the machine). Which calls are listed, and so which ones the
strict verdict judges, is in `KNOWN_OVER` and the inventory, not here. A failure of the hub's measurement itself
(`Timings.failures`) fails the test in every cell and in the baseline (`measured_whole`).

**The scene of a call.** What each call writes, what it reads and at which scope (from the statement list of one
request each, `agent_hub.http.timing`, probed on 2026-12-16), in the order the calls are measured ("all" = every call):

| Call | Writes (its own objects) | Reads | Declared state, asserted before each request |
|---|---|---|---|
| V1 | - | the measured device's batch | `assert_batch`: unchanged |
| V2 | transitions of `Own.v2_session` (copy `V2_COPY`, `other_device`) | that session | - |
| V3 | - | the template task's queue | `assert_template_queue`: no new prompt |
| V4 | - | `live` (a copy on the measured device) | `assert_live`: no new transition |
| V6 | prompts of `Own.v6_task` (a template, `other_device`) | that task | - |
| V8 | prompts of `Own.v8_task` (a template, `other_device`), withdrawn | that task's queue | - |
| V12 | - | as `reader`: `wg`'s tasks by newest activity | `restore_activity`, page |
| V16 | - | `wg`'s newest tasks (`WG_PAGE`) | `assert_created_page`: copies with histories |
| V27 | - | the writer's host bridge | - |
| V33 (2) | operations of `page_session` (`other_device`, made after V16) | `hub.core_repo` (`PAGE_REPOS`) | - |
| V7 | tasks and sessions in `wg` (`LAST`) | `wg` and its devices | - |
| all | the presence of every device (`online`) | - | `assert_online` |

The scope of what each call reads beyond its own objects (its statements), and what it reads on no rows: tables the
scene leaves empty, where production has rows whose number is not known here (per call with each table and the kind
of read in `scene.py`, "The copy and how it differs"):

- V1: the measured device - its sessions, their transitions and the prompts of their tasks; on no rows 29 tables, per
  task or session, per device, per workgroup and whole tables (`central_certificate`, `subscription_use`, ...).
- V2: its session and task; the device only by point lookups (its row, its stream position, the receipt of the
  pushed `origin_seq`); `wg` for the task's attention; on no rows per-task probes of 7 tables, `org_device` per
  organization and a range over the device's VMs (`vm`).
- V3: its objects only; no table it reads is empty.
- V4: its session; on no rows `usage_counter` and `subscription_usage` per session, the newest `platform_entry`.
- V6: its task and sessions; the device only by point lookups (its row, its presence); `wg` for the writer's
  rights; on no rows per-task probes of 7 tables, the device's VM start queue in a time window and a range over the
  workgroup's open pull request links (`pr_link` with `pr_link_watch`, `pr_involvement`, `auto_merge_state`).
- V8: its task's queue and sessions; `wg` for the writer's rights; on no rows one point lookup (`agent`).
- V12 and V16: `wg`'s tasks (their pages); on no rows per-task probes for each listed task (`pr_link`, `task_key`,
  `task_mode`, `monitor`, `work_log`; V12 also `task_pin`, and point lookups of `operation` and `agent`).
- V27: its user; on no rows `host_bridge` and `host_release` per user.
- V33 (#2279, two rows, `Call.case`): the registration of a `github.create_pull_request` and of a
  `github.update_pull_request` that changes the text, each naming `pull_page` with the switch `pull_page_link` on (the
  tests' hub has every feature on): its task and session, and one probe of `hub.core_repo` (`pullpage.COORDINATED`)
  among `PAGE_REPOS` rows; the task and session are made on `other_device` when the first of these rows is prepared,
  after V12 and V16 read their pages, so no page they assert changes.
- V7: `wg` - every device of it (42: the scene's two and the 40 of `scene.fleet`, which carry every session of the
  scene, asserted) with its sessions, its failed starts and the workgroup's VMs (the scheduler,
  `agent_hub.scheduler.load.decide`), the writer's rights; on no rows 20 tables, among them ranges over the
  workgroup's VMs and the devices' failed starts and a whole-table read of `subscription_use`.

So the scene is production-like for the tables the copy fills (`scene.CLONED`, the padded audit) and for the
workgroup, the devices and the pages above; the empty tables are a limit of every figure here: a per-task probe or
point lookup on them costs about what it costs on few rows, a range or whole-table read on them is not measured at
all (V1, V2, V6, V7; `scene.py`).

No call writes an object an earlier or a later call reads, with two exceptions. The tasks of V2, V6 and V8 are tasks
of `wg`, and their writes move their tasks' activity, which orders V12's page: `restore_activity` puts it back before
each V12 request and asserts the page's tasks. V7 writes into `wg` itself, as a new task in production does - its
scheduler reads and rights checks need the production-like workgroup (a workgroup of V7's own tasks would be a small
database, no proof: ADR-1191 section 6) - and its tasks enter V1's batch (when placed on the measured device), V12's
and V16's pages: **the order** - V7 is the last row of `CALLS` (`LAST`), and `measured_in_order` asserts that it is and
that nothing is measured after its cells; its own later requests see its earlier tasks, as in production. Small
without being a proof's object: `other_device` carries only the sessions of V2, V6 and V8, and their statements read
it by point lookups alone (above), so its size is no part of their figures; the device's tables they read on no rows
(V2 its VMs, V6 its VM start queue) are empty for every device of the scene (above). Every writing call appends to
the global tables (the audit chain, the events of its scope), which no call reads as a page. So what the assertions
enforce is this: before each measured request every device is online, V1's batch, V3's queue and V4's session are as
built, V12's and V16's pages are the built pages (V16's of copies with the template's history), and V7 runs last.
Until #1382's sixth round V7 created its tasks in `wg` before V8, V12 and V16 were measured, so V16's page was V7's new
tasks and V12's page led with them; V2's transitions went to `live`, which V4 then read; V6's follow-ups went to the
template task, whose queue V8 then used. In the sixth round V7 created its tasks in a second workgroup of its own,
whose scheduler reads saw one device without sessions: no proof (#1382's seventh round).
The hub's clock moves where the test moves it (each outbox push by 0.3 s), so `online` also keeps every device inside
the presence window (run 5 on 2633a82 measured V6 with the device offline). A follow-up to an offline device is no row
of `CALLS`: it is a path of its own that needs a scene of its own (a recipient's notifications as production has them).

**The verdict holds for the machine the run was on.** The strict rule judges every single request as it was measured,
so a slow machine can make an unlisted call red that a quiet one keeps green: on head 8286b60, run 1 ran every
statement slower (the 30 reads of context objects of V1's slowest request took 84.3 ms in all, against 7.4 ms in
run 2) and failed four unlisted calls (V2, V3, M6, M7), and run 2 passed. A red run therefore names either the code or
the machine. **The machine baseline** (`baseline`) lets a reader tell: in the same run, before the calls, it sends a
fixed trivial statement (`BASELINE_TRIVIAL`) and a fixed small indexed read (`BASELINE_READ`) `BASELINE_N` times each
through the hub's own pool and records their median and worst, with the CPU count, the memory and the PostgreSQL
settings `BASELINE_SETTINGS`; the report prints it first and the JSON document carries it. It relaxes and skips
nothing: the verdict is the same with any baseline. A run whose verdict means the code alone needs a dedicated
machine (CONTRIBUTING).

The list stays honest by rule, not by chance: every row names its inventory entry and the evidence of a run that
showed it over (date, head, k of n) - evidence, not the newest run, since a field that had to name the last run would
need a new head after every run - and `tests/platform/test_volume_known_over.py` (a light consistency test) fails on a
row whose entry is no violation entry `Vn.md` of the inventory, whose route its route file does not mark
`violation Vn`, or whose evidence names a head that entry does not name, and on any assignment or change of
`KNOWN_OVER` other than its one literal; this test runs the same check on its rows before it measures
(`known_rows_hold`). Removing a row is a person's change after a
re-measurement that shows the call holding; the test never removes one. An open call of ADR-1191 section 5 is no
exception: a call that holds by design (a long poll, a stream kept open) is measured as #1199 records it (a long poll
to its answer, a stream to its start) and, if it is over, belongs in `KNOWN_OVER` with its entry like every other call,
until the owner decides on it.

**Adding a call** is one row of `CALLS`: its inventory entry, the method and route template as the timing labels the
request, and how to send it (with an unmeasured preparation where the call needs one, such as a prompt to withdraw).
Two rows of one route name their case (`Call.case`), which only names the row; the hub's figures are the route's.

Marked `volume`: not collected by the shards or the `timing` parts of the platform suite (`tests/platform/conftest.py`
deselects it unless `-m` names it); it runs alone with `make platform-volume` (CONTRIBUTING, "Heavy test suites").
"""

from __future__ import annotations

import json
import os
import statistics
import subprocess
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest
from psycopg_pool import ConnectionPool

from agent_core.record.connection import parse_connection_string
from agent_hub.db.pool import open_pool
from agent_hub.http import limits, timing
from agent_hub.sessions import starts
from agent_hub.stream import presence
from tests.platform import hub_call_inventory as inventory
from tests.platform import test_volume_known_over as known_check
from tests.platform.hub.conftest import HubDatabase, SignedClient
from tests.platform.hub.device.support import Fleet, org_device_scene
from tests.platform.hub.operations.support import Ops
from tests.platform.hub.orgs.support import Actor, World
from tests.platform.hub.outbox.support import Outbox
from tests.platform.hub.quiet import quiet
from tests.platform.hub.tasks.support import Desk
from tests.platform.hub.volume import scene

LIMIT_SECONDS = 3 * 3600
"""The hard limit of the test (pytest-timeout): the build of the scene and every call, with room (the report names the
seconds the build took)."""
pytestmark = [pytest.mark.volume, pytest.mark.timeout(LIMIT_SECONDS)]

TASKS = 1625
"""Tasks of the scene: the template's 3,300 session transitions copied to 5.4 million (`scene.PRODUCTION`)."""
PAD_AUDIT = 4_000_000
"""Audit rows of other actions besides those of the copies, so the audit reaches production's 12 million."""
WARM = 20
LISTED_WARM = 370
"""Warm requests of a call in `KNOWN_OVER`. Its violations are sporadic (measured 2026-12-16: V1 about 1 request in 20,
V7 about 1 in 50 to 80), so 20 requests would often miss one and the call would read as holding. A call that still
violates at rate p is seen in n requests with probability 1 - (1 - p)^n; 0.99 needs n >= ln(0.01) / ln(1 - p):
for p = 1/20 n >= 4.605 / 0.0513 = 90, for p = 1/80 n >= 4.605 / 0.01258 = 367. So 370 for every listed call (the
rarest measured rate). A listed call decides no verdict; the sample makes its report line say what it does
(module docstring, "The verdict")."""
COLD = 5
REPORT_VARIABLE = "AGENT_HUB_VOLUME_REPORT"
"""Names a file for the run's JSON document (for a workflow to keep as an artifact); unset: printed only."""
PROFILED = 6
"""Statement shapes the report names for the slowest warm request of each call."""
BOUND = timing.BUDGET_SECONDS
NOT_CONTRACT = {"contract": False}
V2_COPY = 100
"""The copy (by its number in the scene, `scene.SPECIAL`) whose live session is V2's own object: a copy of another
device (at least `scene.DEVICE_TASKS`), older than both read pages (`declare` asserts it)."""
OWNED_TEMPLATES = 2
"""The templates built for V6 and V8 on `other_device`, besides the measured one: tasks of the scene, not copied."""
STARTS_TASKS = starts.TASKS_MAX
"""The tasks V12's page lists (`agent_hub.sessions.starts.TASKS_MAX`)."""
WG_PAGE = 50
"""The tasks V16 asks for (`limit`)."""
PAGE_REPO = "invented-org/invented-core"
"""The listed, coordinated repository of the organization the two rows of #2279 name (`pull_page`)."""
PAGE_REPOS = 54_001
"""The rows of `hub.core_repo` among which the two rows of #2279 probe one (F-PR2279 of the inventory): 2,000 listed
and 2,000 unlisted repositories of the organization, 50,000 of 50 other organizations and `PAGE_REPO`."""
PAGE_SEED = (
    "INSERT INTO hub.core_repo (id, org_id, full_name, listed_at, unlisted_at, reader, reconcile_seconds, private,"
    " coordinated) SELECT gen_random_uuid(), CASE WHEN n <= 4000 THEN %(org)s::uuid ELSE o.id END,"
    " CASE WHEN n <= 4000 THEN 'invented-org/repo-' || n ELSE 'other-org/repo-' || n END, %(now)s,"
    " CASE WHEN n > 2000 AND n <= 4000 THEN %(now)s ELSE NULL END, 'ok', 60, false, true"
    " FROM generate_series(1, 54000) AS n"
    " JOIN (SELECT k, gen_random_uuid() AS id FROM generate_series(0, 49) AS k) AS o ON o.k = n %% 50",
    "INSERT INTO hub.core_repo (id, org_id, full_name, listed_at, reader, reconcile_seconds, private, coordinated)"
    " VALUES (gen_random_uuid(), %(org)s::uuid, %(repo)s, %(now)s, 'ok', 60, false, true)",
    "ANALYZE hub.core_repo",
)
"""`PAGE_REPOS` rows of `hub.core_repo`, written once before the first request of the two rows of #2279."""
BASELINE_N = 200
"""Statements of each kind of the machine baseline (module docstring, "The machine baseline")."""
BASELINE_TRIVIAL = "SELECT 1"
BASELINE_READ = "SELECT id, state FROM hub.task WHERE id = %s"
"""The small indexed read of the baseline: one task by its primary key (the template task)."""
BASELINE_SETTINGS = ("shared_buffers", "fsync", "synchronous_commit")
SESSION_REQUESTS = 1_000_000
"""The rate limit of a browser session key in this test (`agent_hub.http.limits.PER_MINUTE["session"]`, 600 in the
hub). The limiter's token bucket refills with the hub's clock, and the clock of this test stands still (it moves only
where the test moves it), so the bucket never refills: the writer's requests of six listed calls of `LISTED_WARM`
each exceed 600 in one test, and a request beyond answers 429 (run 4 on bc562fb: `POST /v1/tasks` refused). A
client in production spreads its requests over time. The limit is a lookup per request, no work the test measures."""


@dataclass
class Own:
    """The objects of the calls that write, each a call's own (module docstring, the table)."""

    v2_session: str
    """V2's session: the live main session of copy `V2_COPY`, moved to `other_device`."""
    v6_task: str
    """V6's task: a template of its own, built on `other_device` before the measured template and kept out of the tail
    (a copy of another device lost its waiting prompt to the tail: `scene.py`, module docstring)."""
    v6_session: str
    """The live main session of V6's task: every follow-up of V6 is routed to it (`Bench.check_follow_up`)."""
    v8_task: str
    """V8's task: another template of its own on `other_device`, its live session with one waiting prompt."""
    origin_seq: int
    """The outbox position of `other_device`."""


@dataclass(frozen=True)
class Declared:
    """The state the reading calls assert before each request (`Bench.assert_*`, `Bench.restore_activity`)."""

    batch: tuple[int, int, int]
    template_prompts: int
    live_transitions: int
    activity: dict[str, Any]
    """The writing calls' own tasks with the activity they had when the scene was built (V12's order)."""
    activity_page: list[str]
    created_page: list[str]
    task_transitions: int
    """The template task's transitions: the history every task of V16's page has."""
    state_sessions: int
    """The sessions V1's answer lists for the built batch (`Bench.check_state`)."""
    queue_prompts: int
    """The prompts V3's answer lists for the template's queue (`Bench.check_queue`)."""


def isolate(
    desk: Desk,
    template: scene.Template,
    owned: tuple[scene.Template, scene.Template],
    *,
    outbox: Outbox,
    database: HubDatabase,
) -> Own:
    """Give every call that writes objects of its own (module docstring, the table), unmeasured, before the calls.
    V6 and V8 get the templates `owned` built for them on `other_device`; V2 gets copy `V2_COPY`, which moves to
    `other_device` as part of the scene's history, like the copy itself (the database's superuser,
    `session_replication_role = replica`). V7 writes into `wg` and is measured last (`LAST`)."""
    number = desk.rows("SELECT number FROM hub.task WHERE id = %s", template.task)[0][0]
    copy = str(desk.rows("SELECT id FROM hub.task WHERE number = %s", number + 100000 + V2_COPY)[0][0])
    other = desk.scene.other_device.id
    tasks = [copy]
    with database.admin() as admin:
        admin.execute("SET session_replication_role = replica")
        admin.execute(
            "UPDATE hub.access_decision SET device_id = %s WHERE device_id IS NOT NULL AND session_id IN"
            " (SELECT id FROM hub.session WHERE task_id = ANY(%s::uuid[]))",
            (other, tasks),
        )
        admin.execute("UPDATE hub.session SET device_id = %s WHERE task_id = ANY(%s::uuid[])", (other, tasks))
        admin.execute("SET session_replication_role = origin")
    (session,) = desk.rows(
        "SELECT id FROM hub.session WHERE task_id = %s AND depth = 0 AND state = 'idle' ORDER BY created_at DESC"
        " LIMIT 1",
        copy,
    )[0]
    return Own(
        v2_session=str(session),
        v6_task=owned[0].task,
        v6_session=owned[0].mains[-1],
        v8_task=owned[1].task,
        origin_seq=outbox.position(desk.scene.other_device),
    )


def declare(bench: Bench) -> Declared:
    """The built scene's state of the reading calls' objects; the writing calls' own tasks are on neither page."""
    own_tasks = [
        bench.own.v6_task,
        bench.own.v8_task,
        bench.one("SELECT task_id FROM hub.session WHERE id = %s", bench.own.v2_session),
    ]
    activity = {str(task): bench.one("SELECT last_activity_at FROM hub.task WHERE id = %s", task) for task in own_tasks}
    activity_page, created_page = bench.activity_page(), bench.created_page()
    assert not set(activity) & (set(activity_page) | set(created_page)), "a writing call's task is on a read page"
    # the answers of the built scene, read once, unmeasured: the checks compare every measured answer with them
    state_sessions = len(bench.device_state(None).json()["sessions"])
    queue_prompts = len(bench.queue(None).json()["prompts"])
    assert state_sessions > 0, "V1's answer lists no session of the built batch"
    assert queue_prompts > 0, "V3's answer lists no prompt of the template's queue"
    return Declared(
        state_sessions=state_sessions,
        queue_prompts=queue_prompts,
        batch=bench.batch(),
        template_prompts=bench.template_prompts(),
        live_transitions=bench.live_transitions(),
        activity=activity,
        activity_page=activity_page,
        created_page=created_page,
        task_transitions=int(
            bench.one("SELECT count(*) FROM hub.task_transition WHERE task_id = %s", bench.template.task)
        ),
    )


@dataclass
class Bench:
    """The scene's clients and the IDs the calls name."""

    desk: Desk
    outbox: Outbox
    template: scene.Template
    live: str
    """V4's session: the live main session of a copied task of the measured device's batch (no call writes it)."""
    own: Own
    """The objects of the calls that write (module docstring, "The scene of a call")."""
    fleet: tuple[Actor, ...]
    """The workgroup's further devices, which carry the copies from the `scene.DEVICE_TASKS`-th on (`scene.fleet`)."""
    database: HubDatabase
    """The test's database: its own statements about the scene run on a connection of their own (`facts`)."""
    declared: Declared | None = None
    """The state the reading calls assert before each request, taken after the scene was built (`declare`)."""
    states: Iterator[str] = field(default_factory=lambda: iter(["working", "idle"] * 1000))
    page_session: str | None = None
    """The session of the two rows of #2279 (V33): made on `other_device` when the first of them is prepared."""

    @property
    def expect(self) -> Declared:
        assert self.declared is not None, "the scene's declared state was not taken"
        return self.declared

    @property
    def writer(self) -> SignedClient:
        return self.desk.scene.writer.browser

    def devices(self) -> tuple[Actor, ...]:
        return (self.desk.scene.device, self.desk.scene.other_device, *self.fleet)

    def online(self) -> None:
        """The state every call's row assumes (module docstring, "The scene of a call"): every device of the scene
        online, its heartbeat at the hub's clock, as a device that sends heartbeats is. Unmeasured: it runs before the
        request's fresh figures and before the fresh connections of a cold request."""
        for device in self.devices():
            self.desk.online(device, load=None)

    def assert_online(self) -> None:
        """The precondition of every measured request: the hub sees every device of the scene online now."""
        hub = self.desk.hub
        with hub.pool.connection() as connection:
            offline = [
                device.id
                for device in self.devices()
                if not presence.is_online(connection, device.id, hub.clock(), hub.config.device_online_seconds)
            ]
        assert offline == [], f"devices offline before a measured request (module docstring): {offline}"

    def facts(self, query: str, *params: object) -> list[tuple[Any, ...]]:
        """The rows of a statement of the test itself about its scene, as the database's superuser like the copy
        (`isolate`): no work of the hub, so it takes no connection of the hub's pool, whose statements the budget counts
        (`tests/platform/hub/statement_budget.py`)."""
        with self.database.admin() as admin:
            return admin.execute(query, params or None).fetchall()

    def one(self, query: str, *params: object) -> Any:
        return self.facts(query, *params)[0][0]

    # --- the declared state of the reading calls, asserted before each of their requests (unmeasured) ---

    def batch(self) -> tuple[int, int, int]:
        """V1's object: the measured device's sessions, their transitions and the prompt events of their tasks."""
        device = self.desk.scene.device.id
        row = self.facts(
            "SELECT (SELECT count(*) FROM hub.session WHERE device_id = %s),"
            " (SELECT count(*) FROM hub.session_transition x JOIN hub.session s ON s.id = x.session_id"
            "  WHERE s.device_id = %s),"
            " (SELECT count(*) FROM hub.event e WHERE e.kind = 'prompt' AND e.task_id IN"
            "  (SELECT task_id FROM hub.session WHERE device_id = %s))",
            device,
            device,
            device,
        )[0]
        return int(row[0]), int(row[1]), int(row[2])

    def assert_batch(self) -> None:
        assert self.batch() == self.expect.batch, "V1's device batch changed (module docstring, the table)"

    def template_prompts(self) -> int:
        return int(
            self.one("SELECT count(*) FROM hub.event WHERE kind = 'prompt' AND task_id = %s", self.template.task)
        )

    def assert_template_queue(self) -> None:
        assert self.template_prompts() == self.expect.template_prompts, "V3's task got prompts of another call"

    def live_transitions(self) -> int:
        return int(self.one("SELECT count(*) FROM hub.session_transition WHERE session_id = %s", self.live))

    def assert_live(self) -> None:
        assert self.live_transitions() == self.expect.live_transitions, "V4's session got transitions of a call"

    def activity_page(self) -> list[str]:
        """The tasks V12's page is ordered from: the workgroup's tasks by their newest activity, as many as it lists."""
        return [
            str(row[0])
            for row in self.facts(
                "SELECT id FROM hub.task WHERE wg_id = %s ORDER BY last_activity_at DESC, id DESC LIMIT %s",
                self.desk.wg,
                STARTS_TASKS,
            )
        ]

    def restore_activity(self) -> None:
        """V12's declared state: the writing calls' own tasks are copies in V12's workgroup, so their activity moves
        them in V12's page; put back the activity they had when the scene was built, then assert the page's tasks."""
        for task, at in self.expect.activity.items():
            self.desk.execute("UPDATE hub.task SET last_activity_at = %s WHERE id = %s", at, task)
        assert self.activity_page() == self.expect.activity_page, "V12's page differs from the built scene's"

    def created_page(self) -> list[str]:
        return [
            str(row[0])
            for row in self.facts(
                "SELECT id FROM hub.task WHERE wg_id = %s ORDER BY created_at DESC, id DESC LIMIT %s",
                self.desk.wg,
                WG_PAGE,
            )
        ]

    def assert_created_page(self) -> None:
        """V16's declared state: its page is the newest copied tasks, each with the template's task history."""
        page = self.created_page()
        assert page == self.expect.created_page, "V16's page differs from the built scene's"
        short = self.one(
            "SELECT count(*) FROM (SELECT t.id FROM hub.task t LEFT JOIN hub.task_transition x ON x.task_id = t.id"
            " WHERE t.id = ANY(%s::uuid[]) GROUP BY t.id HAVING count(x.task_id) < %s) s",
            page,
            self.expect.task_transitions,
        )
        assert short == 0, f"{short} tasks of V16's page lack the template's history"

    # --- the calls ---

    def device_state(self, _prepared: Any) -> httpx.Response:
        return self.outbox.fleet.client(self.desk.scene.device).get("/v1/device/state", extensions=NOT_CONTRACT)

    def transition(self, _prepared: Any) -> httpx.Response:
        """One transition of V2's own session through the outbox of its device (inventory V2: one small item)."""
        self.own.origin_seq += 1
        device = self.desk.scene.other_device
        item = self.outbox.transition(self.own.origin_seq, self.own.v2_session, next(self.states))
        return self.outbox.push(item, device=device)

    @property
    def ops(self) -> Ops:
        return Ops(self.outbox, self.outbox.fleet)

    def page_request(self, op_type: str) -> Any:
        """The registration of a pull request write that names `pull_page` (#2279), built unmeasured; the first one
        writes `PAGE_SEED` and makes the rows' own task and session on `other_device` (module docstring, the table)."""
        if self.page_session is None:
            values = {"org": self.desk.org, "now": self.desk.hub.clock(), "repo": PAGE_REPO}
            with self.database.admin() as admin:
                for statement in PAGE_SEED:
                    admin.execute(statement, values if "%(" in statement else None)
            assert self.one("SELECT count(*) FROM hub.core_repo") >= PAGE_REPOS, "the repositories were not written"
            _task, self.page_session = self.ops.session(self.desk.scene.other_device)
        return self.ops.request(
            self.page_session, op_type, device=self.desk.scene.other_device, pull_page={"repo": PAGE_REPO}
        )

    def page_create(self) -> Any:
        return self.page_request("github.create_pull_request")

    def page_update(self) -> Any:
        return self.page_request("github.update_pull_request")

    def register_page(self, prepared: Any) -> httpx.Response:
        return self.ops.register(prepared, device=self.desk.scene.other_device)

    def queue(self, _prepared: Any) -> httpx.Response:
        return self.writer.get(f"/v1/tasks/{self.template.task}/queue")

    def session(self, _prepared: Any) -> httpx.Response:
        return self.writer.get(f"/v1/sessions/{self.live}")

    def follow_up(self, _prepared: Any) -> httpx.Response:
        return self.desk.prompt(self.desk.scene.writer, self.own.v6_task)

    def new_task(self, _prepared: Any) -> httpx.Response:
        """A task of `wg`, the production-like workgroup: its scheduler reads every device of `wg` (the scene's two and
        the 40 of `fleet`) with each device's sessions, which together are every session of the scene. Its tasks enter
        V1's batch, V12's and V16's pages, so V7 is measured last (`LAST`)."""
        return self.desk.create(self.desk.scene.writer)

    def waiting_prompt(self) -> str:
        """A prompt that waits in V8's own task's queue (its live session has one waiting, as the template's has)."""
        response = self.desk.prompt(self.desk.scene.writer, self.own.v8_task)
        assert response.status_code == 200, response.text
        prompts = self.writer.get(f"/v1/tasks/{self.own.v8_task}/queue").json()["prompts"]
        return str(prompts[-1]["event_id"])

    def withdraw(self, event: Any) -> httpx.Response:
        return self.writer.post(f"/v1/tasks/{self.own.v8_task}/prompts/{event}/withdraw", json={})

    def session_starts(self, _prepared: Any) -> httpx.Response:
        return self.desk.scene.reader.browser.get(f"/v1/orgs/{self.desk.org}/session-starts")

    def workgroup_tasks(self, _prepared: Any) -> httpx.Response:
        return self.writer.get(f"/v1/workgroups/{self.desk.wg}/tasks", params={"limit": str(WG_PAGE)})

    def host(self, _prepared: Any) -> httpx.Response:
        return self.writer.get("/v1/me/host")

    # --- the answers: a 200 that carries a refusal or a short answer means the measured path was not taken ---

    def check_state(self, _prepared: Any, response: httpx.Response) -> None:
        found = len(response.json()["sessions"])
        assert found == self.expect.state_sessions, f"V1 listed {found} sessions, not the batch's"
        # #2279: measured with the switch `pull_page_link` on (the tests' hub has every feature on)
        assert response.json()["limits"]["pull_page_link"] is True, "V1 was measured with the page line's switch off"

    def check_page(self, _prepared: Any, response: httpx.Response) -> None:
        answer = response.json()
        assert answer["state"] == "accepted", f"V33 (#2279) was not accepted: {answer}"
        found = answer.get("pull_page", {}).get("prefix", "")
        assert found.endswith(f"/github/{PAGE_REPO}/pull/"), f"V33 (#2279) named no page address: {answer}"

    def check_outbox(self, _prepared: Any, response: httpx.Response) -> None:
        answers = [(item["status"], item.get("error")) for item in response.json()["results"]]
        assert answers == [("ok", None)], f"V2's transition was not applied: {answers}"

    def check_queue(self, _prepared: Any, response: httpx.Response) -> None:
        found = len(response.json()["prompts"])
        assert found == self.expect.queue_prompts, f"V3 listed {found} prompts, not the template's queue"

    def check_session(self, _prepared: Any, response: httpx.Response) -> None:
        assert self.live in response.text, "V4's answer does not name its session"

    def check_follow_up(self, _prepared: Any, response: httpx.Response) -> None:
        body = response.json()
        assert "replayed" not in body, "V6's prompt was a replay"
        assert body["session_id"] == self.own.v6_session, f"V6's prompt went to {body['session_id']}, not the live one"

    def check_withdraw(self, event: Any, response: httpx.Response) -> None:
        assert response.json()["state"] == "withdrawing", f"V8 did not withdraw from the device: {response.text}"
        found = self.one("SELECT count(*) FROM hub.prompt_withdrawal WHERE event_id = %s", event)
        assert found == 1, f"V8 stored {found} withdrawals of its prompt"

    def check_starts(self, _prepared: Any, response: httpx.Response) -> None:
        found = len(response.json()["tasks"])
        assert found == STARTS_TASKS, f"V12 listed {found} tasks, not {STARTS_TASKS}"

    def check_tasks(self, _prepared: Any, response: httpx.Response) -> None:
        found = len(response.json()["tasks"])
        assert found == WG_PAGE, f"V16 listed {found} tasks, not {WG_PAGE}"

    def check_host(self, _prepared: Any, response: httpx.Response) -> None:
        assert isinstance(response.json(), dict), "V27's answer is no object"

    def check_new_task(self, _prepared: Any, response: httpx.Response) -> None:
        body = response.json()
        assert body["session"] is not None, "V7's task got no session: the scheduler placed nothing"
        assert self.desk.wg in json.dumps(body["task"]), "V7's task is not in `wg`"


@dataclass(frozen=True)
class Call:
    """One call of the test (module docstring, "Adding a call")."""

    entry: str
    """Its entry in the inventory (`docs/platform/hub-call-inventory.md`)."""
    method: str
    route: str
    send: Callable[[Bench, Any], httpx.Response]
    prepare: Callable[[Bench], Any] | None = None
    ready: Callable[[Bench], None] | None = None
    """The declared state of the call's object, restored where a shared object needs it and asserted, before each
    request, unmeasured (module docstring, the table)."""
    check: Callable[[Bench, Any, httpx.Response], None] | None = None
    """The answer of each request, checked after its figures are taken (unmeasured): the call took the path its row
    measures, not a refusal or a shorter answer inside a 200 (module docstring, "The measure")."""
    case: str = ""
    """The case of a route measured in more than one row (module docstring, "Adding a call"): it names the row only."""

    @property
    def label(self) -> str:
        """The route as the hub's timing labels its requests and owns their statements."""
        return f"{self.method} {self.route}"

    @property
    def name(self) -> str:
        return f"{self.label} ({self.case})" if self.case else self.label


CALLS = (
    Call("V1", "GET", "/v1/device/state", Bench.device_state, ready=Bench.assert_batch, check=Bench.check_state),
    Call("V2", "POST", "/v1/device/outbox", Bench.transition, check=Bench.check_outbox),
    Call(
        "V3", "GET", "/v1/tasks/{task}/queue", Bench.queue, ready=Bench.assert_template_queue, check=Bench.check_queue
    ),
    Call("V4", "GET", "/v1/sessions/{session}", Bench.session, ready=Bench.assert_live, check=Bench.check_session),
    Call("V6", "POST", "/v1/tasks/{task}/prompts", Bench.follow_up, check=Bench.check_follow_up),
    Call(
        "V8",
        "POST",
        "/v1/tasks/{task}/prompts/{event}/withdraw",
        Bench.withdraw,
        Bench.waiting_prompt,
        check=Bench.check_withdraw,
    ),
    Call(
        "V12",
        "GET",
        "/v1/orgs/{org}/session-starts",
        Bench.session_starts,
        ready=Bench.restore_activity,
        check=Bench.check_starts,
    ),
    Call(
        "V16",
        "GET",
        "/v1/workgroups/{wg}/tasks",
        Bench.workgroup_tasks,
        ready=Bench.assert_created_page,
        check=Bench.check_tasks,
    ),
    Call("V27", "GET", "/v1/me/host", Bench.host, check=Bench.check_host),
    Call(
        "V33",
        "POST",
        "/v1/device/operations",
        Bench.register_page,
        Bench.page_create,
        check=Bench.check_page,
        case="creation with pull_page",
    ),
    Call(
        "V33",
        "POST",
        "/v1/device/operations",
        Bench.register_page,
        Bench.page_update,
        check=Bench.check_page,
        case="change of the text with pull_page",
    ),
    Call("V7", "POST", "/v1/tasks", Bench.new_task, check=Bench.check_new_task),
)
"""The calls in the order they are measured (`measured_in_order`); V7 is the last row (`LAST`)."""
LAST = "V7"
"""The call measured last: its tasks enter `wg`, so they enter V1's batch, V12's and V16's pages and the scheduler's
reads of every later call (module docstring, "The order"); nothing is measured after it (asserted)."""


@dataclass(frozen=True)
class Known:
    """A known violation of this scene (module docstring, "The verdict")."""

    entry: str
    """Its entry in the inventory (`docs/platform/hub-call-inventory.md`), the same as its row of `CALLS`."""
    evidence: str
    """A run that showed it over the bound: `<date>, <head>, <k> of <n> <cell>` and what it saw (not necessarily the
    newest run: module docstring)."""


KNOWN_OVER: dict[str, Known] = {
    "GET /v1/device/state": Known(
        "V1",
        "2026-12-16, 8286b60, 5 of 370 warm (run 2, worst 148.7 ms, 100 statements 62.3 ms in all; 0 of 5 on fresh"
        " connections); run 1 on the same head, a machine slow overall: 32 of 370 warm (worst 252.2 ms), 5 of 5 fresh",
    ),
    "GET /v1/tasks/{task}/queue": Known(
        "V3",
        "2026-12-16, 8286b60, 1 of 20 warm (run 1, a machine slow overall, worst 100.3 ms); run 2 on the same head"
        " held, 0 of 20",
    ),
    "POST /v1/tasks": Known(
        "V7",
        "2026-12-16, 55c30f5, 1 of 370 warm (run 6, tasks in the scene's workgroup, worst 112.8 ms); run 7 on the same"
        " head 1 of 370 (worst 101.5 ms, one statement 63.1 ms)",
    ),
    "GET /v1/orgs/{org}/session-starts": Known(
        "V12",
        "2026-12-16, 65aabb8, 2 of 20 warm (run 9, the declared page, worst 170.9 ms, one read of the listed tasks"
        " 62.3 ms); run 8 on the same head held, 0 of 20",
    ),
}
"""The calls of `CALLS` that break the bound in this scene; checked by `tests/platform/test_volume_known_over.py`."""


def known_rows_hold() -> None:
    """The rows of `KNOWN_OVER` as this process holds them pass the light check's row check (`row_problems`): a row
    added or changed at run time (after the literal the light check reads) cannot decide what the verdict skips."""
    table = {call.name: call.entry for call in CALLS}
    listed = inventory.load()
    problems = [
        problem
        for name, row in KNOWN_OVER.items()
        for problem in known_check.row_problems(name, row.entry, row.evidence, table, listed)
    ]
    assert problems == [], f"rows of KNOWN_OVER that stand for no known violation: {problems}"


def measured_whole(found: timing.Snapshot, what: str) -> None:
    """Fail when the hub's measurement itself failed while `what` ran: `agent_hub.http.timing` catches its own
    exceptions and only counts them (`Timings.failures`), so a request or statement could otherwise go unmeasured and
    read as fast."""
    assert found.failures == 0, f"{what}: the hub's measurement failed {found.failures} times (Timings.failures)"


@dataclass
class Cell:
    """The recorded figures of one call in one cell: requests, those over the bound, the longest request, the
    statements, those over the bound, the longest statement and the shapes over the bound."""

    requests: int = 0
    over: int = 0
    longest: float = 0.0
    statements: int = 0
    statements_over: int = 0
    longest_statement: float = 0.0
    shapes_over: set[str] = field(default_factory=set)
    profile: list[str] = field(default_factory=list)
    """The statements of the slowest request by shape: count, total and longest time, the costliest first."""

    def add(self, call: Call, found: timing.Snapshot) -> None:
        measured_whole(found, call.name)
        routes = [r for r in found.routes if (r.method, r.route) == (call.method, call.route)]
        assert routes, f"{call.name}: the hub recorded no request of the route ({[r.route for r in found.routes]})"
        slowest = max(figures.largest for figures in routes)
        for figures in routes:
            self.requests += figures.count
            self.over += figures.over
        owned = [s for s in found.statements if s.owner == call.label or s.owner.startswith(f"{call.label} (")]
        for statement in owned:
            self.statements += statement.count
            self.statements_over += statement.over
            self.longest_statement = max(self.longest_statement, statement.largest)
            if statement.over:
                self.shapes_over.add(f"{statement.shape.digest} {statement.shape.text}")
        if slowest >= self.longest:
            self.longest = slowest
            self.profile = [
                f"{s.count} x {s.shape.text[:70]}: {s.seconds * 1000:.1f} ms, longest {s.largest * 1000:.1f} ms"
                for s in sorted(owned, key=lambda s: s.seconds, reverse=True)[:PROFILED]
            ]
            total = sum(s.seconds for s in owned)
            self.profile.insert(0, f"{sum(s.count for s in owned)} statements, {total * 1000:.1f} ms in all")

    @property
    def broken(self) -> bool:
        return bool(self.over or self.statements_over)

    def line(self) -> str:
        return (
            f"{self.requests} requests, {self.over} over, longest {self.longest * 1000:.1f} ms; {self.statements}"
            f" statements, {self.statements_over} over, longest {self.longest_statement * 1000:.1f} ms"
            + (f"; over: {sorted(self.shapes_over)}" if self.shapes_over else "")
        )


def fresh_connections(pool: ConnectionPool[Any]) -> None:
    """Close every idle connection of the hub's pool and let the pool open new ones: the next request runs on a
    connection that ran no statement before (module docstring, "Cells"). A closed connection given back is discarded
    and replaced by the pool (psycopg_pool); the live bus's own connection is not the pool's and stays."""
    taken = [pool.getconn() for _ in range(pool.get_stats().get("pool_available", 0))]
    for connection in taken:
        connection.close()
        pool.putconn(connection)
    pool.wait(timeout=30)


def measure(bench: Bench, call: Call, cold: bool, pool: ConnectionPool[Any], monkeypatch: Any) -> Cell:
    """`COLD` or `WARM` requests of the call, each recorded on its own (module docstring, "The measure")."""
    cell = Cell()
    for _ in range(COLD if cold else LISTED_WARM if call.name in KNOWN_OVER else WARM):
        prepared = call.prepare(bench) if call.prepare else None
        bench.online()
        bench.assert_online()
        if call.ready:
            call.ready(bench)
        if cold:
            fresh_connections(pool)
        figures = timing.Timings()
        monkeypatch.setattr(timing, "TIMINGS", figures)
        response = call.send(bench, prepared)
        assert response.status_code == 200, f"{call.name}: {response.status_code} {response.text[:300]}"
        cell.add(call, figures.snapshot())
        if call.check:
            call.check(bench, prepared, response)
    return cell


def measured_in_order(bench: Bench, pool: ConnectionPool[Any], monkeypatch: Any) -> dict[tuple[str, bool], Cell]:
    """Every call of `CALLS` in its order, its warm cell then its fresh one (module docstring, "The order"): `LAST` is
    the last row, and no request is measured after its cells (asserted)."""
    assert [call.entry for call in CALLS].count(LAST) == 1, f"{LAST} is not one row of CALLS"
    assert CALLS[-1].entry == LAST, f"{LAST} writes into `wg` and must be measured last, not {CALLS[-1].entry}"
    cells: dict[tuple[str, bool], Cell] = {}
    order: list[str] = []
    for call in CALLS:
        for cold in (False, True):
            cells[(call.name, cold)] = measure(bench, call, cold, pool, monkeypatch)
            order.append(call.entry)
    assert order[-2:] == [LAST, LAST], f"a call was measured after {LAST}: {order}"
    assert order.count(LAST) == 2, f"{LAST} was measured in other cells than its own two: {order}"
    return cells


def machine() -> str:
    """The machine the figures were taken on: they are judged against the bound as they are (module docstring)."""
    memory = os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES") / 2**30
    return f"{os.cpu_count()} CPUs, {memory:.1f} GiB"


def baseline(pool: ConnectionPool[Any], task: Any) -> dict[str, Any]:
    """The machine baseline of the run (module docstring, "The machine baseline"): `BASELINE_N` times the trivial
    statement and the small indexed read on one connection of the hub's pool, each timed from its send to its last row
    in this process, as median and worst in ms; the CPU count, the memory and the PostgreSQL settings. It informs the
    reader of a red run; nothing reads it for the verdict."""
    series: dict[str, dict[str, float]] = {}
    with pool.connection() as connection:
        settings: dict[str, str] = {}
        for name in BASELINE_SETTINGS:
            row = connection.execute("SELECT current_setting(%s)", (name,)).fetchone()
            settings[name] = str(row[0]) if row else "?"
        for kind, statement, params in (("trivial", BASELINE_TRIVIAL, None), ("indexed_read", BASELINE_READ, (task,))):
            seconds = []
            for _ in range(BASELINE_N):
                start = time.perf_counter()
                connection.execute(statement, params).fetchall()
                seconds.append(time.perf_counter() - start)
            series[kind] = {
                "median_ms": round(statistics.median(seconds) * 1000, 2),
                "worst_ms": round(max(seconds) * 1000, 2),
            }
    memory = os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES") / 2**30
    return {
        "cpus": os.cpu_count(),
        "memory_gib": round(memory, 1),
        "statements_each": BASELINE_N,
        **series,
        "settings": settings,
    }


def baseline_line(found: dict[str, Any]) -> str:
    """The baseline as the first line of the report."""
    return (
        f"machine baseline ({found['statements_each']} each, informs, decides nothing): {found['cpus']} CPUs,"
        f" {found['memory_gib']} GiB; {BASELINE_TRIVIAL}: median {found['trivial']['median_ms']} ms, worst"
        f" {found['trivial']['worst_ms']} ms; indexed read: median {found['indexed_read']['median_ms']} ms, worst"
        f" {found['indexed_read']['worst_ms']} ms; PostgreSQL {found['settings']}"
    )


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


def test_every_call_holds_100_ms_at_production_volume(
    world: World, migrated_db: HubDatabase, hub_pool: ConnectionPool[Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    known_rows_hold()
    monkeypatch.setitem(limits.PER_MINUTE, "session", SESSION_REQUESTS)
    desk = Desk(org_device_scene(world))
    outbox = Outbox(desk, Fleet(world))
    # the workgroup's further devices, made while the scene's invites are valid (`scene.fleet`)
    devices = scene.fleet(desk, world)
    # V6's and V8's own tasks first, so they are older than the measured template and every copy (module docstring)
    owned = (
        scene.build_template(desk, desk.scene.other_device),
        scene.build_template(desk, desk.scene.other_device),
    )
    template = scene.build_template(desk)
    clock = desk.hub.clock
    tasks = TASKS + OWNED_TEMPLATES
    with migrated_db.admin() as admin:
        built = scene.clone(
            admin,
            template,
            TASKS,
            PAD_AUDIT,
            clock(),
            devices=tuple(device.id for device in devices),
            keep=tuple(t.task for t in owned),
        )
        # the starts of the prompt routing as production's history got them (scene module docstring)
        copied = scene.starts(admin)
        backfilled = admin.execute(scene.BACKFILL).rowcount
        # the hub's own statements run from here on, each under the bound: the seed is written back before them
        # (CONTRIBUTING). Only the table the backfill filled is vacuumed: the tail of `scene.clone` stays as it is
        quiet(migrated_db, "hub.prompt_route_start")
        recorded = scene.route_starts(hub_pool, clock())
        routed = scene.starts(admin)
        assert routed == (tasks, tasks, 1), (
            f"tasks, tasks whose newest start holds, positions of those starts: {routed}, not ({tasks}, {tasks}, 1)"
        )
        found = scene.counts(admin, template.device)
        (live,) = admin.execute(
            "SELECT id FROM hub.session WHERE device_id = %s AND depth = 0 AND state = 'idle' AND task_id <> %s"
            " ORDER BY created_at DESC LIMIT 1",
            (template.device, template.task),
        ).fetchone() or (None,)
    assert live is not None, "the copies left no live main session on the measured device"
    # the copies' times reach `TASKS` seconds past the template: the measurement runs a day later, the device online
    clock.advance(timedelta(days=1).total_seconds())
    own = isolate(desk, template, owned, outbox=outbox, database=migrated_db)
    bench = Bench(desk, outbox, template, str(live), own, devices, migrated_db)
    # a runner of this release announces the withdrawal of a waiting prompt on its live channel (`device.features`)
    for device in bench.devices():
        desk.execute("UPDATE hub.device SET features = %s WHERE id = %s", ["prompt.withdraw"], device.id)
    # every session of the scene is on a device of `wg`, so the scheduler's reads of the workgroup (V7) see them all
    placed = bench.one(
        "SELECT count(*) FROM hub.session WHERE device_id IS NULL OR device_id <> ALL(%s::uuid[])",
        [device.id for device in bench.devices()],
    )
    assert placed == 0, f"{placed} sessions of the scene are on no device of the workgroup"
    bench.online()
    bench.declared = declare(bench)
    monkeypatch.setattr(timing, "TIMINGS", timing.Timings())
    measured_baseline = baseline(hub_pool, template.task)
    measured_whole(timing.TIMINGS.snapshot(), "the machine baseline")
    cells = measured_in_order(bench, hub_pool, monkeypatch)
    broken = {call.name for call in CALLS if cells[(call.name, False)].broken or cells[(call.name, True)].broken}
    report = [
        baseline_line(measured_baseline),
        f"machine: {machine()}; scene: {found} (production: {scene.PRODUCTION}); built in"
        f" {sum(built.values()):.0f} s ({ {k: round(v) for k, v in built.items()} })",
        f"starts of the prompt routing: valid for {copied[1]} of {copied[0]} tasks after the copy; the migration's"
        f" backfill stored {backfilled}, the job {recorded}; then valid for {routed[1]} of {routed[0]} tasks",
        "uncertain: the page cache of the operating system was warm (no cell restarts PostgreSQL), PostgreSQL ran"
        " with this machine's configuration, not production's, and no other request ran beside the measured one",
        *(
            f"{call.entry} {call.name} {'cold' if cold else 'warm'}: {cells[(call.name, cold)].line()}"
            for call in CALLS
            for cold in (False, True)
        ),
        *(
            f"profile {call.entry} (slowest warm request): {line}"
            for call in CALLS
            for line in cells[(call.name, False)].profile
        ),
        "=== known violations (KNOWN_OVER: measured and reported every run, they decide no verdict) ===",
        *(line for call in CALLS if call.name in KNOWN_OVER for line in known_lines(call, cells)),
    ]
    print("\n".join(report))
    document = json.dumps(machine_report(found, cells, measured_baseline), sort_keys=True)
    print(f"volume-report-json: {document}")
    target = os.environ.get(REPORT_VARIABLE)
    if target:
        Path(target).write_text(document + "\n", encoding="utf-8")
    assert set(KNOWN_OVER) <= {call.name for call in CALLS}
    known_rows_hold()  # again right before the verdict: the rows that decide what it skips, as the process holds them
    unexpected = sorted(broken - set(KNOWN_OVER))
    assert not unexpected, f"over the bound and not in KNOWN_OVER: {unexpected}\n" + "\n".join(report)


def known_lines(call: Call, cells: dict[tuple[str, bool], Cell]) -> list[str]:
    """The report of a listed call: over in this run (k of n, worst, the statement profile of the worst request, per
    cell) or held in this run (0 of n)."""
    found: list[str] = []
    for cold in (False, True):
        cell = cells[(call.name, cold)]
        where = "fresh connections" if cold else "warm"
        if cell.broken:
            found.append(
                f"{call.entry} {call.name} {where}: over in this run: {cell.over} of {cell.requests}, worst"
                f" {cell.longest * 1000:.1f} ms, statements over {cell.statements_over}"
            )
            found += [
                f"{call.entry} {call.name} {where}: profile of the worst request: {line}" for line in cell.profile
            ]
        else:
            found.append(f"{call.entry} {call.name} {where}: held in this run: 0 of {cell.requests}")
    return found


def head() -> str | None:
    """The commit the run measured, for the evidence of a row of `KNOWN_OVER`: `GITHUB_SHA` in a workflow, else
    the checkout's `HEAD`; None outside a git checkout."""
    if os.environ.get("GITHUB_SHA"):
        return os.environ["GITHUB_SHA"]
    found = subprocess.run(
        ["git", "rev-parse", "HEAD"], cwd=Path(__file__).parent, capture_output=True, text=True, check=False
    )
    return found.stdout.strip() or None


def machine_report(
    scene_counts: dict[str, int], cells: dict[tuple[str, bool], Cell], measured_baseline: dict[str, Any]
) -> dict[str, Any]:
    """The run as one JSON document (module docstring, "The verdict"): the machine, its baseline, the scene and every
    call's cells."""
    return {
        "date": datetime.now(UTC).date().isoformat(),
        "head": head(),
        "baseline": measured_baseline,
        "machine": machine(),
        "scene": scene_counts,
        "calls": [
            {
                "entry": call.entry,
                "call": call.name,
                "cell": "fresh" if cold else "warm",
                "listed": call.name in KNOWN_OVER,
                "requests": cells[(call.name, cold)].requests,
                "over": cells[(call.name, cold)].over,
                "worst_ms": round(cells[(call.name, cold)].longest * 1000, 1),
                "statements_over": cells[(call.name, cold)].statements_over,
                "worst_statement_ms": round(cells[(call.name, cold)].longest_statement * 1000, 1),
            }
            for call in CALLS
            for cold in (False, True)
        ],
    }
