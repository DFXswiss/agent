# agent-resources: cpus=2 memory=4GiB
"""ADR-1191 sections 2 and 6: where the time of every single push of `POST /v1/device/outbox` goes, at a volume like
production's (`outbox_push_seed.py`).

Copied as `test_measure_outbox_push.py`, with the files `outbox_push_*.py`, into `tests/platform/hub/outbox/` to run (it needs the fixtures of that suite, and `tests/platform/timing_guard.py` takes a
test marked `timing` only from a file named `test_*.py`) and run alone with `-m timing -n 0 -s`; volume, cases, reading
and commands: `docs/platform/measurements/outbox-push.md`.

The hub records every request and statement itself (`agent_hub.http.timing`); this script keeps each of them with its
begin and end under the request that owns it, so a push is split without a remainder: its statements, and the gaps
before, between and after them, which are the hub's own process. It works on a push whose statements go through a
pipeline as well (`PIPELINE WAIT`). Every push is reported, slowest first; nothing is averaged and nothing left out.

Every case runs under three loads (`LOADS`): an idle interpreter, bursts as measured in production at night
(`outbox_push_bursts.py`, which also proves that the load is what it claims to be), and the permanently busy
interpreter, the hard limit. `BENCH_SWITCH_MS` names the interpreter's switch intervals to measure, in ms, for example
`5,0.2`; without it the interval stays the one the process has.
"""

# ruff: noqa: T201
# (a measurement script, outside the linted paths of the Makefile like `review-claim/`)

from __future__ import annotations

import asyncio
import gc
import os
import re
import shutil
import sys
import threading
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from typing import Any

import psycopg
import pytest
from psycopg_pool import ConnectionPool

from agent_core.record.connection import parse_connection_string
from agent_hub.db.pool import open_served_pool
from agent_hub.http import timing
from agent_hub.outbox import process, routes
from tests.platform.hub.conftest import HubDatabase, admin_params, real_decisions
from tests.platform.hub.events.support import Json
from tests.platform.hub.outbox import outbox_push_bursts as bursts
from tests.platform.hub.outbox import outbox_push_plans as plans
from tests.platform.hub.outbox import outbox_push_seed as volume
from tests.platform.hub.outbox.support import Outbox
from tests.platform.hub.outbox.test_early_items import Device, Runtime, busy
from tests.platform.hub.quiet import quiet

__all__ = ["busy"]
pytestmark = [pytest.mark.timing, pytest.mark.timeout(4800)]

ROUTE = "/v1/device/outbox"
ROUNDS = int(os.environ.get("BENCH_ROUNDS", "20"))
"""Rounds per case; a round is two pushes: of two devices at once, or of one device and its copy."""
BURST_SECONDS = float(os.environ.get("BENCH_BURST_SECONDS", str(bursts.SECONDS)))
"""How long a case runs beside the bursts at least, so that its pushes meet many of them; and the load's own check."""
INTERVALS = [float(ms) / 1000 for ms in os.environ.get("BENCH_SWITCH_MS", "").split(",") if ms.strip()]
"""The switch intervals to measure one after another (s); empty: the one the process has."""
IDLE, BURSTS, BUSY = (
    "idle interpreter",
    "bursts as measured in production at night",
    "permanently busy interpreter (hard limit)",
)
LOADS = (IDLE, BUSY, BURSTS)
"""The bursts come last, so the two other loads run as they did before there were three."""
RUNTIMES = 16
"""The `runtime` items of the larger push beside the runner's mix, as `test_copies_in_flight.py` has them."""
OUT = os.environ.get("BENCH_OUT", "/tmp/outbox-push.txt")
SIZES = (4, 2, 1)
"""The plans are taken at the seeded events divided by each of these; the pushes are measured at the last one."""
RECEIPTS = "INSERT INTO hub.outbox_receipt"
_VALUE = re.compile(r"%\(\w+\)[sbt]|%[sbt]|\$\d+|\?")
_SPACE = re.compile(r"\s+")


@dataclass
class Step:
    """One statement of a push: when the hub began it and had its answer."""

    begun: float
    ended: float
    text: str

    @property
    def ms(self) -> float:
        return (self.ended - self.begun) * 1000


@dataclass
class Push:
    """One request of the route as the hub timed it."""

    begun: float = 0.0
    ended: float = 0.0
    steps: list[Step] = field(default_factory=list)
    pool_ms: float = 0.0
    thread_ms: float = 0.0
    gc_ms: float = 0.0

    @property
    def ms(self) -> float:
        return (self.ended - self.begun) * 1000

    @property
    def database_ms(self) -> float:
        return sum(step.ms for step in self.steps)

    @property
    def copy(self) -> bool:
        """A copy writes no receipt: it is answered from the committed ones. The insert stands inside a `WITH`."""
        return not any(RECEIPTS in step.text for step in self.steps)

    def gaps(self) -> list[float]:
        """The time in the hub's process before each statement, then after the last one (ms)."""
        found, last = [], self.begun
        for step in self.steps:
            found.append((step.begun - last) * 1000)
            last = max(last, step.ended)
        return [*found, (self.ended - last) * 1000]


def shaped(text: str) -> str:
    """A statement's text without its values, equal for the hub's text and for `pg_stat_statements`'."""
    command = timing.command_shape(text).text
    if command != timing.OTHER_COMMAND:
        return command
    return _SPACE.sub(" ", _VALUE.sub("~", timing._LITERALS.sub("~", text)).replace("%%", "%")).strip()


class Watch:
    """Every request of the route with its statements, kept by the owner the hub's timing gives them."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.pushes: list[Push] = []
        self.running = threading.Event()
        self._open: dict[int, tuple[timing.Owner, list[Step]]] = {}
        self._mutex = threading.Lock()
        self._collections: list[tuple[float, float]] = []
        self._collecting = 0.0
        done, record, original = timing.statement_done, timing.TIMINGS.request, process.process

        def measured_done(query: Any, seconds: float, **options: Any) -> None:
            ended = time.perf_counter()
            done(query, seconds, **options)
            owner = timing.CURRENT.get()
            if owner is None or owner.route != ROUTE and owner.route != timing.UNMATCHED:
                return
            fixed = options.get("fixed")
            text = fixed.text if fixed is not None else timing.query_text(query)
            if options.get("command"):
                text = timing.command_shape(query).text
            with self._mutex:
                self._open.setdefault(id(owner), (owner, []))[1].append(Step(ended - seconds, ended, text))

        def measured_request(method: str, route: str, kind: str, seconds: float) -> None:
            ended = time.perf_counter()
            record(method, route, kind, seconds)
            owner = timing.CURRENT.get()
            if route != ROUTE or owner is None:
                return
            with self._mutex:
                _owner, steps = self._open.pop(id(owner), (owner, []))
                self.pushes.append(
                    Push(
                        ended - seconds,
                        ended,
                        sorted(steps, key=lambda step: step.begun),
                        owner.pool_wait_seconds * 1000,
                        owner.thread_wait_seconds * 1000,
                    )
                )

        def measured_process(*args: Any, **kwargs: Any) -> Any:
            self.running.set()
            return original(*args, **kwargs)

        monkeypatch.setattr(timing, "statement_done", measured_done)
        monkeypatch.setattr(timing.TIMINGS, "request", measured_request)
        monkeypatch.setattr(routes, "process", measured_process)

    def collected(self, phase: str, _info: dict[str, int]) -> None:
        """A pause of the garbage collector (`gc.callbacks`)."""
        if phase == "start":
            self._collecting = time.perf_counter()
        else:
            self._collections.append((self._collecting, time.perf_counter()))

    def take(self) -> list[Push]:
        """The pushes since the last call, slowest first, each with the collector's pauses inside it."""
        with self._mutex:
            found, self.pushes = self.pushes, []
        for push in found:
            push.gc_ms = 1000 * sum(
                max(0.0, min(push.ended, ended) - max(push.begun, begun)) for begun, ended in self._collections
            )
        return sorted(found, key=lambda push: push.ms, reverse=True)


@pytest.fixture
def hub_pool(migrated_db: HubDatabase) -> Iterator[ConnectionPool[Any]]:
    """The pools of the served hub: both lanes, every connection open and warmed before the hub serves."""
    pool = open_served_pool(parse_connection_string(migrated_db.writer_url))
    try:
        yield pool
    finally:
        pool.close()


@pytest.fixture
def watch(monkeypatch: pytest.MonkeyPatch) -> Iterator[Watch]:
    found = Watch(monkeypatch)
    gc.callbacks.append(found.collected)
    yield found
    gc.callbacks.remove(found.collected)


class Server:
    """PostgreSQL's own time per statement (`pg_stat_statements`), when the server has loaded it: the largest single
    execution and planning of each shape since `reset`. The flush of a commit is not in it."""

    def __init__(self) -> None:
        self.connection = psycopg.connect(**admin_params(), autocommit=True)
        try:
            self.connection.execute("CREATE EXTENSION IF NOT EXISTS pg_stat_statements")
            self.connection.execute("SELECT count(*) FROM pg_stat_statements")
            self.on = True
        except psycopg.Error:
            self.on = False

    def reset(self) -> None:
        if self.on:
            self.connection.execute("SELECT pg_stat_statements_reset()")

    def largest(self, database: str) -> dict[str, float]:
        if not self.on:
            return {}
        found: dict[str, float] = {}
        for query, ms in self.connection.execute(
            "SELECT s.query, s.max_exec_time + s.max_plan_time FROM pg_stat_statements s"
            " JOIN pg_database d ON d.oid = s.dbid WHERE d.datname = %s",
            (database,),
        ).fetchall():
            shape = shaped(str(query))
            found[shape] = max(found.get(shape, 0.0), float(ms))
        return found


def larger(device: Device) -> list[Json]:
    """The runner's mix and `RUNTIMES` further `runtime` items: 24 items."""
    pushed, runtime = device.mix(), Runtime(device.outbox)
    pushed += [
        runtime(device.seq + number, device.session, vm_id=f"vm-0000e2{number:02d}")
        for number in range(1, RUNTIMES + 1)
    ]
    device.seq += RUNTIMES
    return pushed


def send(sends: list[tuple[Callable[[], None], Device, list[Json], str]]) -> None:
    """Send the pushes, each on its thread; the first item of each is what it waits for before it sends."""
    errors: list[BaseException] = []

    def one(ready: Callable[[], None], device: Device, items: list[Json], status: str) -> None:
        try:
            ready()
            answer = device.outbox.fleet.client(device.actor).post(ROUTE, json={"items": items})
            assert answer.status_code == 200, answer.text
            assert {result["status"] for result in answer.json()["results"]} == {status}, answer.text
        except BaseException as error:  # reported by the round
            errors.append(error)

    threads = [threading.Thread(target=one, args=each) for each in sends]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(120)
    assert errors == []


def two_devices(outbox: Outbox, devices: list[Device], _watch: Watch) -> None:
    """The push `scripts/measure_response_time.py` measures: 8 items, two devices at once."""
    outbox.hub.clock.advance(0.3)
    barrier = threading.Barrier(len(devices), timeout=30)
    send([(lambda: barrier.wait() and None, device, device.mix(), "ok") for device in devices])


def with_copy(outbox: Outbox, devices: list[Device], watch: Watch) -> None:
    """24 items of one device, and their copy as soon as the first request's transaction runs."""
    outbox.hub.clock.advance(0.3)
    items = larger(devices[0])
    watch.running.clear()

    def begun() -> None:
        assert watch.running.wait(30)

    send([(lambda: None, devices[0], items, "ok"), (begun, devices[0], items, "replayed")])


CASES = (("8 items, two devices at once", two_devices), ("24 items and their copy", with_copy))


def row(push: Push) -> str:
    """ms total/statements/outside, waits for pool and thread, collector, largest statement, count of statements."""
    outside = push.ms - push.database_ms
    largest = max((step.ms for step in push.steps), default=0.0)
    return (
        f"{push.ms:.1f}/{push.database_ms:.1f}/{outside:.1f} {push.pool_ms:.1f} {push.thread_ms:.1f}"
        f" {push.gc_ms:.1f} {largest:.1f} {len(push.steps)}"
    )


def detail(push: Push, pushes: list[Push], server: dict[str, float]) -> list[str]:
    """The statements of one push in their order: the gap before it, its time, the largest time of its shape in the
    case, the largest PostgreSQL itself took for that shape, its text."""
    largest: dict[str, float] = {}
    for step in (step for each in pushes for step in each.steps):
        shape = shaped(step.text)
        largest[shape] = max(largest.get(shape, 0.0), step.ms)
    gaps, lines = push.gaps(), []
    for gap, step in zip(gaps, push.steps, strict=False):
        shape = shaped(step.text)
        own = f"{server[shape]:.2f}" if shape in server else "-"
        lines.append(f"{gap:.1f} {step.ms:.1f} {largest[shape]:.1f} {own} {shape[:64]}")
    return [*lines, f"{gaps[-1]:.1f} after the last statement"]


def reported(title: str, some: list[Push], met: int | None) -> list[str]:
    """The pushes of one case and kind, slowest first: the slowest in full, of a long case the others by their ms."""
    over = sum(push.ms > timing.BUDGET_SECONDS * 1000 for push in some)
    slow = sum(step.ms > timing.BUDGET_SECONDS * 1000 for push in some for step in push.steps)
    beside = "" if met is None else f", {met} of them beside a burst"
    whole, others = some[: 2 * ROUNDS], some[2 * ROUNDS :]
    lines = [f"== {title}: {len(some)} pushes{beside}, {over} over 100 ms, {slow} statements over 100 ms"]
    lines += [row(push) for push in whole]
    if others:
        lines.append("the others, ms: " + " ".join(f"{push.ms:.0f}" for push in others))
    return lines


def measured(
    outbox: Outbox,
    devices: list[Device],
    watch: Watch,
    busy: Callable[[bool], None],
    server: Server,
    database: str,
) -> tuple[list[str], list[str], list[str]]:
    """Every case under every load at the interval now set: the pushes, the details, what is wrong with the bursts."""
    lines, details, wrong = [], [], []
    checked = bursts.alone(BURST_SECONDS)
    lines += ["== the load of the bursts alone, no push running", *checked.lines]
    wrong += checked.wrong
    for load in ((IDLE, BUSY), (BURSTS,)):
        for name, case in CASES:
            for kind_of_load in load:
                server.reset()
                burst: bursts.Bursts | None = None
                # what a push leaves for the notification worker runs there, beside the next pushes, as in production
                with real_decisions(outbox.hub.app.state.hub):
                    if kind_of_load == BURSTS:
                        with bursts.Bursts() as burst, bursts.Windows() as windows:
                            until, rounds = time.monotonic() + BURST_SECONDS, 0
                            while rounds < ROUNDS or time.monotonic() < until:
                                case(outbox, devices, watch)
                                rounds += 1
                        beside = bursts.summary(burst, windows.found, alone=False)
                        lines += [f"== the load of the bursts beside the pushes: {name}", *beside.lines]
                        wrong += beside.wrong
                    else:
                        busy(kind_of_load == BUSY)
                        try:
                            for _ in range(ROUNDS):
                                case(outbox, devices, watch)
                        finally:
                            busy(False)
                pushes, own = watch.take(), server.largest(database)
                for kind, some in (
                    ("original", [push for push in pushes if not push.copy]),
                    ("copy", [push for push in pushes if push.copy]),
                ):
                    if not some:
                        continue
                    title = f"{name}, {kind_of_load}, {kind}"
                    met = None if burst is None else sum(burst.met(push.begun, push.ended) for push in some)
                    lines += reported(title, some, met)
                    if kind == "original":
                        details.append(f"== the slowest: {title}, {some[0].ms:.1f} ms")
                        details += detail(some[0], some, own)
    return lines, details, wrong


def test_every_push_at_volume(
    outbox: Outbox,
    migrated_db: HubDatabase,
    busy: Callable[[bool], None],  # noqa: F811
    watch: Watch,
) -> None:
    begun = time.monotonic()
    devices = [Device(outbox, outbox.device, "vm-0000e101"), Device(outbox, outbox.scene.other_device, "vm-0000e102")]
    # the served hub's executor (two lanes, the wait for a thread counted), in place of the event loop's own
    portal = outbox.hub.base.portal
    assert portal is not None

    async def served() -> None:
        asyncio.get_running_loop().set_default_executor(timing.TimedExecutor(timing.default_workers()))

    portal.call(served)
    now, events, first = outbox.hub.clock(), volume.COUNTS["event"], 1
    taken: list[tuple[int, list[plans.Ran]]] = []
    levels: list[str] = []
    with migrated_db.admin() as admin:
        volume.seed(admin, now=now)
        quiet(migrated_db, *(f"hub.{table}" for table, _statement in volume.STEPS))
        for part in SIZES:
            last = events // part
            volume.seed_events(admin, first, last, now=now, org=outbox.scene.org, wg=outbox.scene.wg)
            first = last + 1
            quiet(migrated_db, "hub.event", "hub.scope_head")
            for _ in range(2):  # warm: the hub's caches and the pages of the new rows
                for _name, case in CASES:
                    case(outbox, devices, watch)
            with plans.recorded(ROUTE) as ran:
                for _name, case in CASES:
                    case(outbox, devices, watch)
            taken.append((last, ran))
            levels.append(f"{last} rows, pages/levels of each index: {plans.heights(admin)}")
        side_by_side = plans.compared(admin, taken, volume.FULL_EVENTS)
        counts = volume.counts(admin)
        [(share,)] = admin.execute(
            "SELECT 100.0 * count(*) FILTER (WHERE scope_id = %s) / count(*) FROM hub.event", (outbox.scene.wg,)
        ).fetchall()
        [(size,)] = admin.execute("SELECT pg_database_size(current_database())").fetchall()
        names = ("server_version", "shared_buffers", "fsync", "synchronous_commit", "max_wal_size")
        settings = {name: admin.execute("SELECT current_setting(%s)", (name,)).fetchone()[0] for name in names}
        admin.execute("CHECKPOINT")
    server = Server()
    for _ in range(3):  # warm after the plans, which the measured pushes are not part of
        for _name, case in CASES:
            case(outbox, devices, watch)
    watch.take()
    memory = os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES") / 2**30
    lines = [
        f"machine {os.cpu_count()} CPUs {memory:.1f} GiB, Python {sys.version.split()[0]}, {settings}",
        f"events seeded {events} of production's {volume.FULL_EVENTS}, {share:.1f} % in one scope",
        f"rows {counts}, database {size / 1e9:.1f} GB, disk free {shutil.disk_usage('/tmp').free / 1e9:.1f} GB",
        f"seeded in {time.monotonic() - begun:.0f} s; PostgreSQL's own times: {server.on}",
        "push: ms total/statements/outside, pool wait, thread wait, collector, largest statement, statements",
        "statement: gap before, ms, largest ms of the shape in the case, largest ms in PostgreSQL itself, text",
    ]
    details: list[str] = []
    wrong: list[str] = []
    before = sys.getswitchinterval()
    try:
        for interval in INTERVALS or [before]:
            sys.setswitchinterval(interval)
            title = f"==== switch interval {sys.getswitchinterval() * 1000:g} ms"
            rows, slowest, unlike = measured(outbox, devices, watch, busy, server, migrated_db.name)
            lines += [title, *rows]
            details += [title, *slowest]
            wrong += unlike
    finally:
        sys.setswitchinterval(before)
    lines += [f"WRONG LOAD: {text}" for text in wrong]
    lines += ["== plans on hub.event", *levels, *side_by_side]
    report = "\n".join([*lines, *details]) + "\n"
    with open(OUT, "w", encoding="utf-8") as sink:
        sink.write(report)
    print("\n" + report, flush=True)
    assert timing.TIMINGS.failures == 0
    assert wrong == [], "the bursts are not the load production showed"
