# agent-resources: cpus=2 memory=4GiB
"""Every push of `POST /v1/device/outbox` at the interpreter's default switch interval and at the hub's
(`agent_hub.cli.SWITCH_INTERVAL_S`), in one process on one seeded database.

It uses the measurement of `docs/platform/measurements/outbox-push/` without a change: its seed, its two cases (8 and
24 items, with the copy of the larger push) and its three loads - an idle interpreter, bursts, and one permanently busy
thread. With the scripts of 6eb2d075, as run tr-1784e9018b98 used them, the bursts are harder than production at night:
three threads at once and pushes without a pause; the case is corrected since 2ccaead0 (`F-PR2708.md`).
To run, copy that directory's four scripts under their own names and this one as `test_measure_outbox_intervals.py`
into `tests/platform/hub/outbox/`, and run this one alone with `-m timing -n 0 -s`, PostgreSQL started as
`outbox-push.md` says.

The order is default, hub's, hub's, default: what grows warmer or fuller with time adds to both intervals alike. That is
what this script adds to `BENCH_SWITCH_MS` of `measure_outbox_push.py`, with a checkpoint and warm-up pushes at the
turn's own interval before each turn, and the CPU time the permanently busy thread got: it is timed by the clock, so it
may compute less where it yields sooner. The number of the warm-up pushes and their slowest one are named; of the four
turns every push is reported, nothing is averaged and no turn is left out.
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
from tests.platform.hub.outbox.measure_outbox_push import Watch, busy, hub_pool, watch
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
OUT = os.environ.get("BENCH_OUT", "/tmp/outbox-intervals.txt")


class Counted:
    """The switch of the permanently busy thread, which notes the share of the time that thread computed while on."""

    def __init__(self, switch: Callable[[bool], None]) -> None:
        self.shares: list[str] = []
        self._switch, self._since = switch, (0.0, 0.0)
        [thread] = [each for each in threading.enumerate() if each.name == "outbox-busy-interpreter"]
        assert thread.ident is not None
        self._clock = time.pthread_getcpuclockid(thread.ident)
        self._on = False

    def __call__(self, value: bool) -> None:
        if self._on and not value:
            wall, used = time.perf_counter() - self._since[0], time.clock_gettime(self._clock) - self._since[1]
            self.shares.append(f"{100 * used / wall:.0f} % of {wall:.1f} s")
        elif value:
            self._since = time.perf_counter(), time.clock_gettime(self._clock)
        self._on = value
        self._switch(value)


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
    ]
    details: list[str] = []
    wrong: list[str] = []
    counted, kept = Counted(busy), sys.getswitchinterval()
    try:
        for turn, interval in enumerate(TURNS, 1):
            sys.setswitchinterval(interval)
            with migrated_db.admin() as admin:
                admin.execute("CHECKPOINT")
            with real_decisions(outbox.hub.app.state.hub):
                for _ in range(WARM):
                    for _name, case in one.CASES:
                        case(outbox, devices, watch)
            warm = watch.take()
            title = f"==== turn {turn}, switch interval {interval * 1000:g} ms"
            rows, slowest, unlike = one.measured(outbox, devices, watch, counted, server, migrated_db.name)
            assert abs(sys.getswitchinterval() - interval) < 1e-6
            shares, counted.shares = counted.shares, []
            lines += [
                title,
                f"warm-up: {len(warm)} pushes, slowest {warm[0].ms:.1f} ms",
                f"the permanently busy thread computed {', '.join(shares)} (8 items, 24 items)",
                *rows,
            ]
            details += [title, *slowest]
            wrong += [f"turn {turn}: {text}" for text in unlike]
            report = "\n".join([*lines, *(f"WRONG LOAD: {text}" for text in wrong), *details]) + "\n"
            with open(OUT, "w", encoding="utf-8") as sink:  # after each turn, so a stopped run keeps the others
                sink.write(report)
    finally:
        sys.setswitchinterval(kept)
    print("\n" + report, flush=True)
    assert timing.TIMINGS.failures == 0
    assert wrong == [], "the bursts are not the load production showed"
