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
bound at this volume on the machine that ran it, and every listed call is measured and reported every run.

The list stays honest by rule, not by chance: every row names its inventory entry and the run that last showed it
over (date, head, k of n), and `tests/platform/test_volume_known_over.py` (a light consistency test) fails on a row
without them or with an entry the inventory does not have. Removing a row is a person's change after a re-measurement
that shows the call holding; the test never removes one. An open call of ADR-1191 section 5 is no exception: a call
that holds by design (a long poll, a stream kept open) is measured as #1199 records it (a long poll to its answer, a
stream to its start) and, if it is over, belongs in `KNOWN_OVER` with its entry like every other call, until the
owner decides on it.

**Adding a call** is one row of `CALLS`: its inventory entry, the method and route template as the timing labels the
request, and how to send it (with an unmeasured preparation where the call needs one, such as a prompt to withdraw).

Marked `volume`: not collected by the shards or the `timing` parts of the platform suite (`tests/platform/conftest.py`
deselects it unless `-m` names it); it runs alone with `make platform-volume` (CONTRIBUTING, "Heavy test suites").
"""

from __future__ import annotations

import json
import os
import subprocess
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
from agent_hub.http import timing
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
    Call("M6", "GET", "/v1/orgs/{org}/session-starts", Bench.session_starts),
    Call("M7", "GET", "/v1/workgroups/{wg}/tasks", Bench.workgroup_tasks),
    Call("P3", "GET", "/v1/me/host", Bench.host),
)


@dataclass(frozen=True)
class Known:
    """A known violation of this scene (module docstring, "The verdict")."""

    entry: str
    """Its entry in the inventory (`docs/platform/hub-call-inventory.md`), the same as its row of `CALLS`."""
    last_over: str
    """The run that last showed it over the bound: `<date>, <head>, <k> of <n> <cell>` and what it saw."""


KNOWN_OVER: dict[str, Known] = {
    "GET /v1/device/state": Known(
        "V1",
        "2026-12-16, ae7052b, 6 of 370 warm (worst 154.7 ms; one read of context objects stalled 88.7 ms); the run"
        " before on the same head held, 0 of 370",
    ),
    "POST /v1/tasks": Known(
        "V7",
        "2026-12-16, ae7052b, 3 of 370 warm (worst 200.0 ms; one read of credentials and their pool 105.8 ms)",
    ),
}
"""The calls of `CALLS` that break the bound in this scene; checked by `tests/platform/test_volume_known_over.py`."""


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
    cells = {
        (call.name, cold): measure(bench, call, cold, hub_pool, monkeypatch) for call in CALLS for cold in (False, True)
    }
    broken = {call.name for call in CALLS if cells[(call.name, False)].broken or cells[(call.name, True)].broken}
    report = [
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
    document = json.dumps(machine_report(found, cells), sort_keys=True)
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
    """The commit the run measured, for the `last_over` of a row of `KNOWN_OVER`: `GITHUB_SHA` in a workflow, else
    the checkout's `HEAD`; None outside a git checkout."""
    if os.environ.get("GITHUB_SHA"):
        return os.environ["GITHUB_SHA"]
    found = subprocess.run(
        ["git", "rev-parse", "HEAD"], cwd=Path(__file__).parent, capture_output=True, text=True, check=False
    )
    return found.stdout.strip() or None


def machine_report(scene_counts: dict[str, int], cells: dict[tuple[str, bool], Cell]) -> dict[str, Any]:
    """The run as one JSON document (module docstring, "The verdict"): the machine, the scene and every call's cells."""
    return {
        "date": datetime.now(UTC).date().isoformat(),
        "head": head(),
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
