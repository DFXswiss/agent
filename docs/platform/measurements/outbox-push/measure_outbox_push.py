# agent-resources: cpus=2 memory=4GiB
"""ADR-1191 sections 2 and 6: where the time of every single push of `POST /v1/device/outbox` goes, at a volume like
production's (`outbox_push_seed.py`).

Copied as `test_measure_outbox_push.py`, with the files `outbox_push_*.py`, into `tests/platform/hub/outbox/` to run (it
needs the fixtures of that suite, and `tests/platform/timing_guard.py` takes a test marked `timing` only from a file
named `test_*.py`) and run alone with `-m timing -n 0 -s`; volume, cases, reading
and commands: `docs/platform/measurements/outbox-push.md`.

The hub records every request and statement itself (`agent_hub.http.timing`); this script keeps each of them with its
begin and end under the request that owns it, so a push is split without a remainder: its statements, and the gaps
before, between and after them, which are the hub's own process. It works on a push whose statements go through a
pipeline as well (`PIPELINE WAIT`). Every push is reported, slowest first; nothing is averaged and nothing left out.

Every case runs under three loads: an idle interpreter, bursts as measured in production at night
(`outbox_push_bursts.py`, which also proves that the load is what it claims to be), and the permanently busy
interpreter, the hard limit. The bursts come last, so the two others run as before there were three.
`BENCH_SWITCH_MS` names the interpreter's switch intervals to measure, in ms, for example `5,0.2`; without it the
interval stays the one the process has. An interval may stand there twice (`5,0.2,0.2,5`); every turn is reported.

The last lines name the summary, every statement of the hub over the maximum, why the run is red, and the proof of what the
insert of the scope heads waits for (`outbox_push_waits.py`), read from the server's log that `BENCH_PG_LOG` names.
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
from agent_hub.http import maximum, timing
from agent_hub.outbox import process, routes
from tests.platform.hub.conftest import HubDatabase, admin_params, real_decisions
from tests.platform.hub.events.support import Json
from tests.platform.hub.outbox import outbox_push_bursts as bursts
from tests.platform.hub.outbox import outbox_push_plans as plans
from tests.platform.hub.outbox import outbox_push_seed as volume
from tests.platform.hub.outbox import outbox_push_waits as waits
from tests.platform.hub.outbox.support import Outbox
from tests.platform.hub.outbox.test_early_items import Device, Runtime, busy
from tests.platform.hub.quiet import quiet

__all__ = ["busy"]
pytestmark = [pytest.mark.timing, pytest.mark.timeout(4800)]

ROUTE = "/v1/device/outbox"
ROUNDS = int(os.environ.get("BENCH_ROUNDS", "20"))
"""Rounds per case; a round is two pushes: of two devices at once, or of one device and its copy."""
BURST_SECONDS = float(os.environ.get("BENCH_BURST_SECONDS", "90"))
"""How long a case runs beside the bursts at least, so that its pushes meet many of them."""
PACED_SECONDS = 20.0
"""How long the same pushes run at the same pace without a burst, to see how many windows they fill themselves."""
INTERVALS = [float(ms) / 1000 for ms in os.environ.get("BENCH_SWITCH_MS", "").split(",") if ms.strip()]
"""The switch intervals to measure one after another (s); empty: the one the process has."""
IDLE, BURSTS, BUSY = (
    "idle interpreter",
    "bursts as measured in production at night",
    "permanently busy interpreter (hard limit)",
)
PACED = "idle interpreter, at the pace of the bursts' case"
"""The pushes before the bursts of each case, which show how many windows the pushes fill themselves."""
RUNTIMES = 16
"""The `runtime` items of the larger push beside the runner's mix, as `test_copies_in_flight.py` has them."""
OUT = os.environ.get("BENCH_OUT", "/tmp/outbox-push.txt")
REPEATS = int(os.environ.get("BENCH_REPEATS", "8"))
"""How many invalid turns beside the bursts are run once more in all, for a run with little time."""
SERVER_LOG = os.environ.get("BENCH_PG_LOG")
"""The log of the measured PostgreSQL on this machine; without it the waits stay unproven, and the report says so."""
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
        self._sent: set[int] = set()
        """The pushes that sent the statement of their scope heads in a pipeline and have no answer yet."""
        self._collections: list[tuple[float, float]] = []
        self._collecting = 0.0
        self.known = waits.Pushes([], [], [])
        """What the proof of the waits lays beside the server's log (`outbox_push_waits.py`)."""
        self.where = "before the first turn"
        self.over: list[tuple[float, str]] = []
        """Every statement of the hub over the budget, of any owner: its ms and its line."""
        self.load: bursts.Bursts | None = None
        """The load that waits for the pushes of its rounds."""
        done, record = timing.statement_done, timing.TIMINGS.request
        begin = timing.begin

        def measured_begin(scope: Any, begun: float) -> timing.RequestClock:
            if self.load is not None and scope["path"] == ROUTE:
                self.load.push_began()
            return begin(scope, begun)

        def measured_done(query: Any, seconds: float, **options: Any) -> None:
            ended = time.perf_counter()
            done(query, seconds, **options)
            owner = timing.CURRENT.get()
            if seconds > maximum.DEFAULT_SECONDS:
                fixed = options.get("fixed")
                name = owner.name if owner is not None else timing.UNATTRIBUTED
                shape = shaped(fixed.text if fixed is not None else timing.query_text(query))
                self.over.append((seconds * 1000, f"{seconds * 1000:.1f} ms, {self.where}, {name}: {shape[:90]}"))
            if owner is None or owner.route != ROUTE and owner.route != timing.UNMATCHED:
                return
            fixed = options.get("fixed")
            text = fixed.text if fixed is not None else timing.query_text(query)
            if options.get("command"):
                text = timing.command_shape(query).text
            if text.startswith(waits.HEAD[1]):  # its answer comes with the wait of its pipeline
                self._sent.add(id(owner))
            elif text.startswith(waits.HEAD[0]) or (text == timing.PIPELINE_WAIT and id(owner) in self._sent):
                self._sent.discard(id(owner))
                self.known.heads.append((time.time(), seconds * 1000))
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

        def measured_transaction(original: Any) -> Any:
            def measured(connection: Any, device: Any, *args: Any, **kwargs: Any) -> Any:
                self.running.set()
                self.known.begun.append((time.time(), connection.info.backend_pid, str(device)))
                return original(connection, device, *args, **kwargs)

            return measured

        monkeypatch.setattr(timing, "begin", measured_begin)
        monkeypatch.setattr(timing, "statement_done", measured_done)
        monkeypatch.setattr(timing.TIMINGS, "request", measured_request)
        # once for each part of a push (`agent_hub.outbox.process`, rule 2)
        monkeypatch.setattr(routes, "process", measured_transaction(process.process))

    @property
    def where(self) -> str:
        """The turn, load and case that run now, for `over` and for the waits."""
        return self.known.where[-1][1]

    @where.setter
    def where(self, name: str) -> None:
        self.known.where.append((time.time(), name))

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
    over = sum(push.ms > maximum.DEFAULT_SECONDS * 1000 for push in some)
    slow = sum(step.ms > maximum.DEFAULT_SECONDS * 1000 for push in some for step in push.steps)
    beside = "" if met is None else f", {met} of them beside a burst"
    whole, others = some[: 2 * ROUNDS], some[2 * ROUNDS :]
    lines = [f"== {title}: {len(some)} pushes{beside}, {over} over the maximum, {slow} statements over the maximum"]
    lines += [row(push) for push in whole]
    if others:
        lines.append("the others, ms: " + " ".join(f"{push.ms:.1f}" for push in others))
    return lines


@dataclass
class Found:
    """What the turns gave: the lines of the report, one line of the summary per case and kind, what is wrong."""

    lines: list[str] = field(default_factory=list)
    details: list[str] = field(default_factory=list)
    table: list[str] = field(default_factory=list)
    wrong: list[str] = field(default_factory=list)
    invalid: list[str] = field(default_factory=list)
    """The burst turns whose load missed production's figures; their pushes are not used."""
    repeated: int = 0


def paced(load: bursts.Bursts, seconds: float, least: int, one: Callable[[], None]) -> None:
    """The rounds of pushes the load names, for `seconds` and at least `least` of them."""
    until, rounds = time.perf_counter() + seconds, 0
    for moment in load.rounds():
        if rounds >= least and moment > until:
            return
        time.sleep(max(0.0, moment - time.perf_counter()))
        one()
        rounds += 1


def measured(
    outbox: Outbox,
    devices: list[Device],
    watch: Watch,
    busy: Callable[[bool], None],
    server: Server,
    database: str,
    turn: str,
    found: Found,
) -> None:
    """Every case under every load at the interval now set."""

    def closed(name: str, load: str, burst: bursts.Bursts | None = None, beside: str = "") -> None:
        pushes, own = watch.take(), server.largest(database)
        for kind, some in (
            ("original", [push for push in pushes if not push.copy]),
            ("copy", [push for push in pushes if push.copy]),
        ):
            if not some:
                continue
            title = f"{name}, {load}, {kind}"
            met = None if burst is None else sum(burst.met(push.begun, push.ended) for push in some)
            found.lines += reported(title, some, met)
            over = sum(push.ms > maximum.DEFAULT_SECONDS * 1000 for push in some)
            count = f"{over} of {len(some)}" + ("" if met is None else f", met {met}, {beside}")
            found.table.append(f"{turn} | {load} | {name}, {kind} | {some[0].ms:.1f} | {count}")
            if kind == "original":
                found.details.append(f"== the slowest: {title}, {some[0].ms:.1f} ms")
                found.details += detail(some[0], some, own)

    # what a push leaves for the notification worker runs there, beside the next pushes, as in production; it is done
    # before the next case begins (`real_decisions`)
    context = outbox.hub.app.state.hub
    for name, case in CASES:
        for load in (IDLE, BUSY):
            watch.where = f"{turn}, {load}, {name}"
            server.reset()
            with real_decisions(context):
                busy(load == BUSY)
                try:
                    for _ in range(ROUNDS):
                        case(outbox, devices, watch)
                finally:
                    busy(False)
            closed(name, load)
    for name, case in CASES:

        def one(case: Callable[[Outbox, list[Device], Watch], None] = case) -> None:
            case(outbox, devices, watch)

        watch.where = f"{turn}, {PACED}, {name}"
        server.reset()
        with real_decisions(context), bursts.Bursts(computing=False, pushed=True) as pace, bursts.Windows() as windows:
            watch.load = pace
            paced(pace, PACED_SECONDS, 1, one)
        own = sum(window.full() for window in windows.found) / len(windows.found)
        every = bursts.group_every(own)
        closed(name, PACED)
        found.lines.append(
            f"== {name}, the pushes alone at their pace: {100 * own:.1f} % of the windows over 80 % of a core,"
            f" so a group comes about every {every:.2f} s"
        )
        # a turn whose load is not production's is invalid and stays in the report as such; it is run once more, for
        # its load alone, whatever its pushes took
        for attempt in (1, 2):
            watch.where = f"{turn}, {BURSTS}, {name}"
            server.reset()
            with real_decisions(context), bursts.Bursts(every, pushed=True) as burst, bursts.Windows() as windows:
                watch.load = burst
                paced(burst, BURST_SECONDS, ROUNDS, one)
            watch.load = None
            beside = bursts.summary(burst, windows.found, alone=False)
            found.lines += [f"== the bursts and the pushes together: {name}, attempt {attempt}", *beside.lines]
            closed(name, BURSTS, burst, f"busy {100 * beside.busy:.1f} %{' INVALID' if beside.wrong else ''}")
            if not beside.wrong:
                break
            found.invalid += [f"{turn}, {name}, attempt {attempt}: {text}" for text in beside.wrong]
            if attempt == 2 or found.repeated >= REPEATS:
                found.wrong.append(f"{turn}, {name}: no valid turn beside the bursts")
                break
            found.repeated += 1
            every *= 1.15 if beside.busy > bursts.TARGET else 1 / 1.15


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
    checked = bursts.alone()
    lines += ["== the load of the bursts alone, no push running", *checked.lines]
    found = Found(wrong=[f"the load alone: {text}" for text in checked.wrong])
    before = sys.getswitchinterval()
    witness = waits.Waits(admin_params(), SERVER_LOG)
    try:
        with witness:
            for number, interval in enumerate(INTERVALS or [before], start=1):
                sys.setswitchinterval(interval)
                turn = f"turn {number}, {sys.getswitchinterval() * 1000:g} ms"
                watch.where = f"{turn}, warm-up"
                with migrated_db.admin() as admin:
                    admin.execute("CHECKPOINT")
                for _ in range(3):  # no turn starts on cold pages or on the state of the other interval
                    for _name, case in CASES:
                        case(outbox, devices, watch)
                title = f"==== {turn}; the slowest of the warm-up {watch.take()[0].ms:.1f} ms"
                found.lines.append(title)
                found.details.append(title)
                measured(outbox, devices, watch, busy, server, migrated_db.name, turn, found)
                with open(OUT, "w", encoding="utf-8") as sink:  # what is there when the run is ended from outside
                    part = [*lines, *found.lines, "== summary: the turns so far", *found.table, *found.invalid]
                    sink.write("\n".join(part) + "\n")
    finally:
        sys.setswitchinterval(before)
    found.lines += waits.every(witness.found, watch.known)
    over = [line for _ms, line in sorted(watch.over, reverse=True)]
    causes = [f"WRONG LOAD: {text}" for text in found.wrong]
    if over:
        causes.append(f"{len(over)} statements of the hub took over the maximum (tests/platform/statement_budget.py)")
    if timing.TIMINGS.failures:
        causes.append(f"the hub's timing failed {timing.TIMINGS.failures} times")
    last = [
        "== summary: turn | load | case | slowest ms | pushes over the maximum",
        *found.table,
        f"== statements of the hub over the maximum: {len(over)}",
        *over,
        f"== invalid turns beside the bursts, not used: {len(found.invalid)}",
        *found.invalid,
        "== why this run is red",
        *(causes or ["it is not"]),
        *waits.proof(witness.found, watch.known, missing=witness.missing),
    ]
    report = "\n".join(
        [*lines, *found.lines, "== plans on hub.event", *levels, *side_by_side, *found.details, *last]
    )
    with open(OUT, "w", encoding="utf-8") as sink:
        sink.write(report + "\n")
    print("\n" + report, flush=True)
    assert timing.TIMINGS.failures == 0
    assert found.wrong == [], "the bursts are not the load production showed"
