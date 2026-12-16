"""The test ADR-1191 section 7 requires: it fails when a single request of a route, or a statement behind it, takes
longer than 100 ms, measured as section 2 says, at a volume like production's (rule E-87).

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
`AGENT_HUB_VOLUME_REPORT` when set). Why: V1 and V7 break the bound in single stalls of one statement; on the same
head ae7052b one run saw V1 hold (0 of 370) and the next saw it over (6 of 370), so a verdict that depended on a
listed call would depend on chance and prove nothing. What the test proves: no unlisted measured call breaks the
bound at this volume on the machine that ran it, and every listed call is measured and reported every run. A call is
listed when the inventory names it a violation and a run of this test, on the path the call's row measures, showed it
over; some of them went over only on a machine that was slow overall (run 1), and the inventory says for each what is
not known (the code or the machine). Which calls are listed, and so which ones the strict verdict judges, is in
`KNOWN_OVER` and the inventory, not here. A failure of the hub's measurement itself (`Timings.failures`) fails the test
in every cell and in the baseline (`measured_whole`).

**The scene of a call does not depend on the list or the order.** Before each measured request the test puts the
state every call's row assumes: the measured device online, its heartbeat at the hub's clock (`online`, unmeasured,
before the fresh connections of a cold request), and it asserts that state (`assert_online`). The hub's clock moves
where the test moves it - each outbox push of V2 by 0.3 s - so without this a call measured after many pushes ran with
the device offline (run 5 on 2633a82: V6 measured the follow-up to an offline device, which writes a notification and
counts the recipient's unread ones, a path no other run measured). A follow-up to an offline device is no row of
`CALLS`: it is a path of its own that needs a scene of its own (a recipient's notifications as production has them).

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
row whose entry is no `### Vn` of the inventory's section "Violations", whose route the section "Routes" does not mark
`violation Vn`, or whose evidence names a head that entry does not name, and on any assignment or change of
`KNOWN_OVER` other than its one literal; this test runs the same check on its rows before it measures
(`known_rows_hold`). Removing a row is a person's change after a
re-measurement that shows the call holding; the test never removes one. An open call of ADR-1191 section 5 is no
exception: a call that holds by design (a long poll, a stream kept open) is measured as #1199 records it (a long poll
to its answer, a stream to its start) and, if it is over, belongs in `KNOWN_OVER` with its entry like every other call,
until the owner decides on it.

**Adding a call** is one row of `CALLS`: its inventory entry, the method and route template as the timing labels the
request, and how to send it (with an unmeasured preparation where the call needs one, such as a prompt to withdraw).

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
from agent_hub.stream import presence
from tests.platform import test_volume_known_over as known_check
from tests.platform.hub.conftest import HubDatabase, SignedClient
from tests.platform.hub.device.support import Fleet, org_device_scene
from tests.platform.hub.orgs.support import World
from tests.platform.hub.outbox.support import Outbox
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
class Bench:
    """The scene's clients and the IDs the calls name."""

    desk: Desk
    outbox: Outbox
    template: scene.Template
    live: str
    """A live main session of the measured device's batch, of a copied task."""
    origin_seq: int = 0
    states: Iterator[str] = field(default_factory=lambda: iter(["working", "idle"] * 1000))

    @property
    def writer(self) -> SignedClient:
        return self.desk.scene.writer.browser

    def online(self) -> None:
        """The state every call's row assumes (module docstring, "The scene of a call"): the measured device online,
        its heartbeat at the hub's clock, as a device that sends heartbeats is. Unmeasured: it runs before the request's
        fresh figures and before the fresh connections of a cold request."""
        self.desk.online(self.desk.scene.device, load=None)

    def assert_online(self) -> None:
        """The precondition of every measured request: the hub sees the measured device online now."""
        hub = self.desk.hub
        with hub.pool.connection() as connection:
            online = presence.is_online(
                connection, self.desk.scene.device.id, hub.clock(), hub.config.device_online_seconds
            )
        assert online, "the measured device is offline before a measured request (module docstring)"

    def device_state(self, _prepared: Any) -> httpx.Response:
        return self.outbox.fleet.client(self.desk.scene.device).get("/v1/device/state", extensions=NOT_CONTRACT)

    def transition(self, _prepared: Any) -> httpx.Response:
        """One transition of the live session through the outbox (inventory V2: one small item)."""
        self.origin_seq += 1
        return self.outbox.push(self.outbox.transition(self.origin_seq, self.live, next(self.states)))

    def queue(self, _prepared: Any) -> httpx.Response:
        return self.writer.get(f"/v1/tasks/{self.template.task}/queue")

    def session(self, _prepared: Any) -> httpx.Response:
        return self.writer.get(f"/v1/sessions/{self.live}")

    def follow_up(self, _prepared: Any) -> httpx.Response:
        return self.desk.prompt(self.desk.scene.writer, self.template.task)

    def new_task(self, _prepared: Any) -> httpx.Response:
        return self.desk.create(self.desk.scene.writer)

    def waiting_prompt(self) -> str:
        """A prompt that waits in the template task's queue (its live session has one waiting already)."""
        response = self.desk.prompt(self.desk.scene.writer, self.template.task)
        assert response.status_code == 200, response.text
        prompts = self.queue(None).json()["prompts"]
        return str(prompts[-1]["event_id"])

    def withdraw(self, event: Any) -> httpx.Response:
        return self.writer.post(f"/v1/tasks/{self.template.task}/prompts/{event}/withdraw", json={})

    def session_starts(self, _prepared: Any) -> httpx.Response:
        return self.desk.scene.admin.browser.get(f"/v1/orgs/{self.desk.org}/session-starts")

    def workgroup_tasks(self, _prepared: Any) -> httpx.Response:
        return self.writer.get(f"/v1/workgroups/{self.desk.wg}/tasks", params={"limit": "50"})

    def host(self, _prepared: Any) -> httpx.Response:
        return self.writer.get("/v1/me/host")


@dataclass(frozen=True)
class Call:
    """One call of the test (module docstring, "Adding a call")."""

    entry: str
    """Its entry in the inventory (`docs/platform/hub-call-inventory.md`)."""
    method: str
    route: str
    send: Callable[[Bench, Any], httpx.Response]
    prepare: Callable[[Bench], Any] | None = None

    @property
    def name(self) -> str:
        return f"{self.method} {self.route}"


CALLS = (
    Call("V1", "GET", "/v1/device/state", Bench.device_state),
    Call("V2", "POST", "/v1/device/outbox", Bench.transition),
    Call("V3", "GET", "/v1/tasks/{task}/queue", Bench.queue),
    Call("V4", "GET", "/v1/sessions/{session}", Bench.session),
    Call("V6", "POST", "/v1/tasks/{task}/prompts", Bench.follow_up),
    Call("V7", "POST", "/v1/tasks", Bench.new_task),
    Call("V8", "POST", "/v1/tasks/{task}/prompts/{event}/withdraw", Bench.withdraw, Bench.waiting_prompt),
    Call("V12", "GET", "/v1/orgs/{org}/session-starts", Bench.session_starts),
    Call("V13", "GET", "/v1/workgroups/{wg}/tasks", Bench.workgroup_tasks),
    Call("M8", "GET", "/v1/me/host", Bench.host),
)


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
    "POST /v1/tasks": Known(
        "V7",
        "2026-12-16, 8286b60, 4 of 370 warm (run 2, worst 123.5 ms, 124 statements 104.7 ms in all; 0 of 5 on fresh"
        " connections); run 1 on the same head, a machine slow overall: 51 of 370 warm (worst 267.5 ms), 5 of 5 fresh",
    ),
    "POST /v1/device/outbox": Known(
        "V2",
        "2026-12-16, 8286b60, 1 of 20 warm (run 1, a machine slow overall, worst 121.0 ms) and 3 of 5 on fresh"
        " connections (worst 126.8 ms); run 2 on the same head held, 0 of 20 and 0 of 5",
    ),
    "GET /v1/tasks/{task}/queue": Known(
        "V3",
        "2026-12-16, 8286b60, 1 of 20 warm (run 1, a machine slow overall, worst 100.3 ms); run 2 on the same head"
        " held, 0 of 20",
    ),
    "GET /v1/orgs/{org}/session-starts": Known(
        "V12",
        "2026-12-16, 8286b60, 1 of 20 warm (run 1, a machine slow overall, worst 101.3 ms); run 2 on the same head"
        " held, 0 of 20",
    ),
    "GET /v1/workgroups/{wg}/tasks": Known(
        "V13",
        "2026-12-16, 8286b60, 1 of 20 warm (run 1, a machine slow overall, worst 144.4 ms with a COMMIT of 121.2 ms);"
        " run 2 on the same head held, 0 of 20",
    ),
}
"""The calls of `CALLS` that break the bound in this scene; checked by `tests/platform/test_volume_known_over.py`."""


def known_rows_hold() -> None:
    """The rows of `KNOWN_OVER` as this process holds them pass the light check's row check (`row_problems`): a row
    added or changed at run time (after the literal the light check reads) cannot decide what the verdict skips."""
    table = {call.name: call.entry for call in CALLS}
    text = known_check.INVENTORY.read_text(encoding="utf-8")
    problems = [
        problem
        for name, row in KNOWN_OVER.items()
        for problem in known_check.row_problems(name, row.entry, row.evidence, table, text)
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
        owned = [s for s in found.statements if s.owner == call.name or s.owner.startswith(f"{call.name} (")]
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
        if cold:
            fresh_connections(pool)
        figures = timing.Timings()
        monkeypatch.setattr(timing, "TIMINGS", figures)
        response = call.send(bench, prepared)
        assert response.status_code == 200, f"{call.name}: {response.status_code} {response.text[:300]}"
        cell.add(call, figures.snapshot())
    return cell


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
    fleet = Fleet(world)
    outbox = Outbox(desk, fleet)
    template = scene.build_template(desk)
    clock = desk.hub.clock
    with migrated_db.admin() as admin:
        built = scene.clone(admin, template, TASKS, PAD_AUDIT, clock())
        # the starts of the prompt routing as production's history got them (scene module docstring)
        copied = scene.starts(admin)
        backfilled = admin.execute(scene.BACKFILL).rowcount
        recorded = scene.route_starts(hub_pool, clock())
        starts = scene.starts(admin)
        assert starts == (TASKS, TASKS, 1), (
            f"tasks, tasks whose newest start holds, positions of those starts: {starts}, not ({TASKS}, {TASKS}, 1)"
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
    desk.online(desk.scene.device)
    # a runner of this release announces the withdrawal of a waiting prompt on its live channel (`device.features`)
    desk.execute("UPDATE hub.device SET features = %s WHERE id = %s", ["prompt.withdraw"], desk.scene.device.id)
    bench = Bench(desk, outbox, template, str(live), origin_seq=outbox.position())
    monkeypatch.setattr(timing, "TIMINGS", timing.Timings())
    measured_baseline = baseline(hub_pool, template.task)
    measured_whole(timing.TIMINGS.snapshot(), "the machine baseline")
    cells = {
        (call.name, cold): measure(bench, call, cold, hub_pool, monkeypatch) for call in CALLS for cold in (False, True)
    }
    broken = {call.name for call in CALLS if cells[(call.name, False)].broken or cells[(call.name, True)].broken}
    report = [
        baseline_line(measured_baseline),
        f"machine: {machine()}; scene: {found} (production: {scene.PRODUCTION}); built in"
        f" {sum(built.values()):.0f} s ({ {k: round(v) for k, v in built.items()} })",
        f"starts of the prompt routing: valid for {copied[1]} of {copied[0]} tasks after the copy; the migration's"
        f" backfill stored {backfilled}, the job {recorded}; then valid for {starts[1]} of {starts[0]} tasks",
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
