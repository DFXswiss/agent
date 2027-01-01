"""U-HUB-open-counts-device-load (timing, ADR-1191, rule E-87): `GET /v1/orgs/{org}/pulls/open-counts` while device
calls hold every worker thread and every connection they can get, as on 2026-12-18 in production (inventory V47: in
three minutes 475 slow outbox pushes, 223 pulls and 220 GitHub event polls, and the counts of a member answered in
533 ms with 34 ms of statements).

The hub runs as served: its loop's default executor is the hub's `TimedExecutor` with the 8 threads of a 4-core host
(`default_workers`), and its pool and read log are the served hub's (`open_pool` with the general pool where the code
has one, `agent_hub.db.pool.GENERAL_POOL_MAX`; the read log on that pool). Device work runs throughout: `DEVICE_WORK`
pieces, each a device request's work holding its own connection in an open transaction for `HOLD_SECONDS` (idle in
Python, so no statement of the test's own runs over the budget), handed over in a device request's context as
`asyncio.to_thread` hands it over, so every thread it can use is busy and more waits; and `HOLDERS` more
device borrowers outside the worker threads (as a device request's late work), so the connections the device work can
use are all held and more device work waits for one (`pool_available=0`, `pool_waiting` above 0). Meanwhile a member
reads the counts `CALLS` times through the hub app (signature, rights, read log, statement, encoding) at the volume of
`test_pull_overview_timing.py`; every single request is measured and must answer within the maximum.

The test of every run (ADR-3753) judges no time: its device work ends only after the read was answered, so a read that
needed a thread or a connection of the device calls would get no answer."""

from __future__ import annotations

import asyncio
import contextvars
import statistics
import threading
import time
from collections.abc import Callable, Iterator
from concurrent.futures import Future
from contextlib import contextmanager
from dataclasses import replace
from typing import Any

import psycopg
import pytest

from agent_core.record.connection import parse_connection_string
from agent_hub.db import pool as pool_module
from agent_hub.http import limits, maximum, timing
from agent_hub.http.readlog import ReadLog
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.credentials.support import Desk
from tests.platform.hub.pulls.routes.support import Seed
from tests.platform.hub.pulls.routes.test_pull_overview import counts_path, get, put
from tests.platform.hub.pulls.routes.test_pull_overview_timing import (
    PULLS,
    REPOS,
    SEED,
    SEEDED,
    SETTING,
    counted,
)
from tests.platform.hub.pulls.timing_links import job_summary
from tests.platform.hub.quiet import quiet

CALLS = 100
BOUND_SECONDS = maximum.of_seconds("GET /v1/orgs/{org}/pulls/open-counts")
THREADS = 8
"""The worker threads of the served hub on a 4-core host (`timing.default_workers`), as in production."""
DEVICE_WORK = 3 * THREADS
"""Device work handed over at a time: every device thread busy and twice as many pieces waiting (`threads_queued`)."""
HOLD_SECONDS = 1.5 * maximum.DEFAULT_SECONDS
"""How long a piece of device work holds its connection: an outbox push that waits for a lock (`db_lock_waits`),
over the maximum, so a read that waits for one is seen."""
HELD_SECONDS = 30.0
"""How long the device work of the test of every run holds at most when no read was answered: the test fails then."""
HOLDERS = 4
"""Device borrowers outside the worker threads: with the 8 device threads more than the 10 connections of a pool."""
POOL = 10
"""The connections of the served hub's pool (`open_pool`'s default), of the device calls' pool where the code has
lanes."""
DEVICE_SECONDS = 3.0
"""How long the device work's own rate is measured before the reads."""
DEVICE = timing.Owner("GET", "/v1/device/state")
"""A device call of the device lane; the outbox push and the work start have lanes of their own (`timing.report_work`,
`timing.start_work`)."""


def served_pool(database: HubDatabase) -> Any:
    """The pool of the served hub: 10 connections, and the general pool where this code has one."""
    general = getattr(pool_module, "GENERAL_POOL_MAX", 0)
    options: dict[str, Any] = {"general_size": general} if general else {}
    return pool_module.open_pool(parse_connection_string(database.writer_url), max_size=POOL, **options)


def held() -> None:
    """One piece of the measured device work: idle in Python with its connection."""
    time.sleep(HOLD_SECONDS)


class DeviceLoad:
    """Device work that keeps the device threads and connections busy and waiting until `running` is cleared; each piece
    holds its connection as long as `hold` takes."""

    def __init__(self, executor: timing.TimedExecutor, pool: Any, hold: Callable[[], object] = held) -> None:
        self.executor, self.pool, self.hold = executor, pool, hold
        self.running = threading.Event()
        self.holding = 0
        """The connections the device work holds now."""
        self.done = 0
        self._count = threading.Lock()
        self._futures: list[Future[None]] = []
        self._holders: list[threading.Thread] = []

    def _work(self) -> None:
        with self.pool.connection() as connection:
            with self._count:
                self.holding += 1
            try:
                # the transaction begins, then the connection is held idle in Python: a `pg_sleep` here was this test's
                # own statement over the budget on the hub's connection, which the statement guard rightly fails
                # (`tests/platform/hub/statement_budget.py`; as `boards/test_sequence.py` holds its transaction)
                connection.execute("SELECT 1")
                self.hold()
            finally:
                with self._count:
                    self.holding -= 1
        with self._count:
            self.done += 1

    def _hold(self) -> None:
        """A device borrower outside the worker threads: device work again and again in a device request's context."""
        token = timing.CURRENT.set(DEVICE)
        try:
            while self.running.is_set():
                self._work()
        finally:
            timing.CURRENT.reset(token)

    def start(self) -> threading.Thread:
        self.running.set()
        self._holders = [threading.Thread(target=self._hold, name=f"device-holder-{n}") for n in range(HOLDERS)]
        for holder in self._holders:
            holder.start()
        keeper = threading.Thread(target=self.keep, name="device-load")
        keeper.start()
        return keeper

    def stop(self, keeper: threading.Thread) -> None:
        self.running.clear()
        keeper.join(60)
        for holder in self._holders:
            holder.join(60)

    def _hand_over(self) -> Future[None]:
        token = timing.CURRENT.set(DEVICE)
        try:  # as `asyncio.to_thread` does: submitted in the request's context, run in a copy of it
            return self.executor.submit(contextvars.copy_context().run, self._work)
        finally:
            timing.CURRENT.reset(token)

    def keep(self) -> None:
        """Hand over device work until stopped, so `DEVICE_WORK` pieces are always busy or waiting."""
        while self.running.is_set():
            self._futures = [future for future in self._futures if not future.done()]
            while len(self._futures) < DEVICE_WORK:
                self._futures.append(self._hand_over())
            time.sleep(0.01)
        for future in self._futures:
            future.result(30)


def seeded(desk: Desk, owner: psycopg.Connection[Any], database: HubDatabase) -> str:
    """The volume of `test_pull_overview_timing.py` and the organization's setting; the path of the counts."""
    now = desk.hub.clock()
    for statement in SEED.split(";"):
        if statement.strip():
            owner.execute(statement, {"org": desk.scene.org, "now": now})
    quiet(database, *SEEDED)
    org = desk.scene.org
    counts = f"/v1/orgs/{org}/pulls/open-counts"
    assert desk.scene.admin.browser.put(f"/v1/orgs/{org}/pull-overview", json={"repos": SETTING}).status_code == 200
    counted(owner, database, org, now)
    assert {row["open"] for row in desk.scene.reader.browser.get(counts).json()["repos"]} == {PULLS - PULLS // 10}
    assert len(SETTING) == REPOS
    return counts


def report(durations: list[float], saturated: int, alone: float, beside: float) -> None:
    """Print the figures of ADR-1191 section 6 and hold the bounds: every request within the maximum, the device threads
    full, the device work no slower beside the reads."""
    p50 = statistics.median(durations) * 1000
    p95 = statistics.quantiles(durations, n=100)[94] * 1000
    slowest = max(durations) * 1000
    over, reads = sum(value > BOUND_SECONDS for value in durations), len(durations)
    figures = f"open-counts under device load: median {p50:.1f} ms, p95 {p95:.1f} ms, slowest {slowest:.1f} ms"
    full = f"device threads and connections full during {saturated} reads"
    print(f"{figures}, {over} of {reads} over the maximum; {full}")
    print(f"device work per second: {alone:.1f} alone, {beside:.1f} beside the reads (bound {POOL / HOLD_SECONDS})")
    job_summary(f"`routes/test_open_counts_device_load_timing.py`: {figures}, {over} of {reads} over the maximum")
    assert saturated >= reads * 0.9, f"the device load held the hub during {saturated} of {reads} reads only"
    assert beside >= 0.9 * alone, f"the reads slowed the device work: {beside:.1f} of {alone:.1f} per second"
    assert over == 0, figures


@contextmanager
def served(desk: Desk, database: HubDatabase) -> Iterator[tuple[timing.TimedExecutor, Any]]:
    """The test hub with the threads and the pool of the served hub (module docstring)."""
    executor = timing.TimedExecutor(THREADS)
    pool = served_pool(database)
    state = desk.hub.app.state
    original = state.hub

    async def serve_with(found: timing.TimedExecutor) -> None:
        asyncio.get_running_loop().set_default_executor(found)

    desk.hub.base.portal.call(serve_with, executor)  # type: ignore[union-attr]
    state.hub = replace(original, pool=pool, read_log=ReadLog(pool, clock=original.clock))
    try:
        yield executor, pool
    finally:
        state.hub = original
        pool.close()


def fill(executor: timing.TimedExecutor, pool: Any, load: DeviceLoad) -> None:
    """Wait until the device work holds every thread and connection it can get."""
    deadline = time.monotonic() + 10
    while not full(executor, pool, load) and time.monotonic() < deadline:
        time.sleep(0.01)
    assert full(executor, pool, load), "the device load never held the hub's threads and connections"


def test_the_counts_are_answered_while_device_calls_hold_all_their_threads_and_connections(
    desk: Desk, migrated_db: HubDatabase
) -> None:
    seed = Seed(desk.hub.pool, desk.scene.org, desk.hub.clock())
    seed.pull(seed.repo("example-org/app", read_at=seed.now, reconciled_at=seed.now), 1)
    put(desk, ["example-org/app"])
    free = get(desk, counts_path(desk))
    assert free["total"] == 1
    answered = threading.Event()
    with served(desk, migrated_db) as (executor, pool):
        load = DeviceLoad(executor, pool, lambda: answered.wait(HELD_SECONDS))
        keeper = load.start()
        try:
            fill(executor, pool, load)
            assert get(desk, counts_path(desk)) == free
            # no piece of the device work ended meanwhile: the read had a thread and a connection of its own
            assert load.done == 0
            assert full(executor, pool, load)
        finally:
            answered.set()
            load.stop(keeper)


@pytest.mark.timing
def test_the_counts_answer_within_the_maximum_while_device_calls_hold_their_threads_and_connections(
    desk: Desk, owner: psycopg.Connection[Any], migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setitem(limits.PER_MINUTE, "session", CALLS * 10)
    counts = seeded(desk, owner, migrated_db)
    reader = desk.scene.reader.browser
    durations: list[float] = []
    with served(desk, migrated_db) as (executor, pool):
        load = DeviceLoad(executor, pool)
        keeper = load.start()
        try:
            fill(executor, pool, load)
            saturated = 0
            # the device calls are no slower: the device work that ends in a fixed time without and with the reads
            done, began = load.done, time.perf_counter()
            time.sleep(DEVICE_SECONDS)
            alone = (load.done - done) / (time.perf_counter() - began)
            done, began = load.done, time.perf_counter()
            # at least `CALLS` reads, and reads for as long as the device rate was measured alone
            while len(durations) < CALLS or time.perf_counter() - began < DEVICE_SECONDS:
                saturated += full(executor, pool, load)
                started = time.perf_counter()
                response = reader.get(counts)
                durations.append(time.perf_counter() - started)
                assert response.status_code == 200, response.text
            beside = (load.done - done) / (time.perf_counter() - began)
        finally:
            load.stop(keeper)
    report(durations, saturated, alone, beside)


def full(executor: timing.TimedExecutor, pool: Any, load: DeviceLoad) -> bool:
    """Every thread the device work can use is busy and more waits (the device lane where the executor has one, else
    its one lane), and the device work holds every connection of the pool it borrows from while more of it waits."""
    busy = getattr(executor, "device_busy", executor.busy)
    waiting = getattr(executor, "device_queued", executor.queued)
    lent = load.holding >= POOL and pool.get_stats().get("requests_waiting", 0) > 0
    return busy >= THREADS and waiting > 0 and lent
