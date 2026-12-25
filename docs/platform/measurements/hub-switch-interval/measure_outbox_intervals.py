# agent-resources: cpus=2 memory=4GiB
"""Every push of `POST /v1/device/outbox` at the interpreter's default switch interval and at the hub's
(`agent_hub.cli.SWITCH_INTERVAL_S`), in one process on one seeded database.

It uses the measurement of `docs/platform/measurements/outbox-push/` (seed, cases, split of a push) without a change.
To run, copy that directory's three scripts under their own names and this one as `test_measure_outbox_intervals.py`
into `tests/platform/hub/outbox/`, and run this one alone with `-m timing -n 0 -s`, PostgreSQL started as
`outbox-push.md` says.

The order is default, hub's, hub's, default: what grows warmer or fuller with time adds to both intervals alike. Each
turn begins with a checkpoint and unreported warm-up pushes at its own interval, whose count and slowest one are named.
All four turns are reported, every push of them, slowest first; nothing is averaged and no turn is left out.
The test sets the interval itself, because its hub is not started by `agent_hub.cli.serve`; it holds for the whole
process, so for the client's threads as well.
"""

# ruff: noqa: T201
# (a measurement script, outside the linted paths of the Makefile)

from __future__ import annotations

import asyncio
import os
import shutil
import sys
import threading
import time
from collections.abc import Callable

import pytest

from agent_hub import cli
from agent_hub.http import timing
from tests.platform.hub.conftest import HubDatabase, real_decisions
from tests.platform.hub.outbox import measure_outbox_push as one
from tests.platform.hub.outbox import outbox_push_seed as volume
from tests.platform.hub.outbox.measure_outbox_push import Push, Watch, busy, hub_pool, watch
from tests.platform.hub.outbox.support import Outbox
from tests.platform.hub.outbox.test_early_items import Device
from tests.platform.hub.quiet import quiet

__all__ = ["busy", "hub_pool", "watch"]
pytestmark = [pytest.mark.timing, pytest.mark.timeout(4800)]

DEFAULT_S = 0.005
"""CPython's own switch interval."""
TURNS = (DEFAULT_S, cli.SWITCH_INTERVAL_S, cli.SWITCH_INTERVAL_S, DEFAULT_S)
WARM = 3
"""Warm-up rounds of each case before a turn."""
DETAILS = int(os.environ.get("BENCH_DETAILS", "1"))
"""The slowest originals of a case beside the busy interpreter that are listed statement by statement, per turn."""
OUT = os.environ.get("BENCH_OUT", "/tmp/outbox-intervals.txt")
BANDS = (1.0, 4.0, 8.0, 11.0)
"""Bounds (ms) of the counts of statements and gaps; the busy thread holds the interpreter for 8.5 ms at a time."""


def bands(values: list[float]) -> str:
    """How many values lie below each bound of `BANDS`, and above the last."""
    counts = [0] * (len(BANDS) + 1)
    for value in values:
        counts[sum(value >= bound for bound in BANDS)] += 1
    return " ".join(str(count) for count in counts)


def busy_clock() -> int:
    """The clock of the CPU time the busy thread used."""
    [thread] = [each for each in threading.enumerate() if each.name == "outbox-busy-interpreter"]
    assert thread.ident is not None
    return time.pthread_getcpuclockid(thread.ident)


def reported(title: str, some: list[Push], server: dict[str, float], details: int) -> tuple[list[str], list[str]]:
    """The lines of one kind of push in one case: all pushes, then the slowest `details` with their statements."""
    limit = timing.BUDGET_SECONDS * 1000
    over = sum(push.ms > limit for push in some)
    slow = sum(step.ms > limit for push in some for step in push.steps)
    lines = [
        f"== {title}: {len(some)} pushes, {over} over 100 ms, {slow} statements over 100 ms",
        f"statements by ms: {bands([step.ms for push in some for step in push.steps])};"
        f" gaps by ms: {bands([gap for push in some for gap in push.gaps()])}",
        *(one.row(push) for push in some),
    ]
    found: list[str] = []
    for number, push in enumerate(some[:details], 1):
        found.append(f"== slowest {number}: {title}, {push.ms:.1f} ms")
        found += one.detail(push, some, server)
    return lines, found


def test_every_push_at_both_intervals(
    outbox: Outbox,
    migrated_db: HubDatabase,
    busy: Callable[[bool], None],  # noqa: F811
    watch: Watch,  # noqa: F811
) -> None:
    begun = time.monotonic()
    devices = [Device(outbox, outbox.device, "vm-0000e101"), Device(outbox, outbox.scene.other_device, "vm-0000e102")]
    # the served hub's executor (two lanes, the wait for a thread counted), in place of the event loop's own
    portal = outbox.hub.base.portal
    assert portal is not None

    async def served() -> None:
        asyncio.get_running_loop().set_default_executor(timing.TimedExecutor(timing.default_workers()))

    portal.call(served)
    now, events = outbox.hub.clock(), volume.COUNTS["event"]
    with migrated_db.admin() as admin:
        volume.seed(admin, now=now)
        volume.seed_events(admin, 1, events, now=now, org=outbox.scene.org, wg=outbox.scene.wg)
        quiet(migrated_db, *(f"hub.{table}" for table in volume.TABLES))
        counts = volume.counts(admin)
        [(size,)] = admin.execute("SELECT pg_database_size(current_database())").fetchall()
        names = ("server_version", "shared_buffers", "fsync", "synchronous_commit", "max_wal_size")
        settings = {name: admin.execute("SELECT current_setting(%s)", (name,)).fetchone()[0] for name in names}
    server = one.Server()
    memory = os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES") / 2**30
    lines = [
        f"machine {os.cpu_count()} CPUs {memory:.1f} GiB, Python {sys.version.split()[0]}, {settings}",
        f"events seeded {events} of production's {volume.FULL_EVENTS}",
        f"rows {counts}, database {size / 1e9:.1f} GB, disk free {shutil.disk_usage('/tmp').free / 1e9:.1f} GB",
        f"seeded in {time.monotonic() - begun:.0f} s; PostgreSQL's own times: {server.on}",
        "push: ms total/statements/outside, pool wait, thread wait, collector, largest statement, statements",
        "statement: gap before, ms, largest ms of the shape in the case, largest ms in PostgreSQL itself, text",
        f"by ms: how many lie below {', '.join(f'{bound:g}' for bound in BANDS)} ms, and above",
    ]
    details: list[str] = []
    clock, kept = busy_clock(), sys.getswitchinterval()
    try:
        with real_decisions(outbox.hub.app.state.hub):
            for turn, interval in enumerate(TURNS, 1):
                sys.setswitchinterval(interval)
                with migrated_db.admin() as admin:
                    admin.execute("CHECKPOINT")
                for _ in range(WARM):
                    for _name, case in one.CASES:
                        case(outbox, devices, watch)
                warm = watch.take()
                head = f"turn {turn}, {interval * 1000:g} ms"
                lines.append(f"== {head}: warm-up {len(warm)} pushes, slowest {warm[0].ms:.1f} ms")
                for name, case in one.CASES:
                    for loaded in (False, True):
                        server.reset()
                        wall, used = time.perf_counter(), time.clock_gettime(clock)
                        busy(loaded)
                        try:
                            for _ in range(one.ROUNDS):
                                case(outbox, devices, watch)
                        finally:
                            busy(False)
                        wall, used = time.perf_counter() - wall, time.clock_gettime(clock) - used
                        assert abs(sys.getswitchinterval() - interval) < 1e-6
                        pushes, own = watch.take(), server.largest(migrated_db.name)
                        title = f"{head}, {name}, {'busy' if loaded else 'idle'}"
                        lines.append(f"{title}: {wall:.1f} s, the busy thread computed {100 * used / wall:.0f} % of it")
                        for kind, some in (
                            ("original", [push for push in pushes if not push.copy]),
                            ("copy", [push for push in pushes if push.copy]),
                        ):
                            if some:
                                listed = DETAILS if loaded and kind == "original" else 0
                                rows, slowest = reported(f"{title}, {kind}", some, own, listed)
                                lines += rows
                                details += slowest
                with open(OUT, "w", encoding="utf-8") as sink:  # after each turn, so a stopped run keeps the others
                    sink.write("\n".join([*lines, *details]) + "\n")
    finally:
        sys.setswitchinterval(kept)
    print("\n" + "\n".join([*lines, *details]), flush=True)
    assert timing.TIMINGS.failures == 0
