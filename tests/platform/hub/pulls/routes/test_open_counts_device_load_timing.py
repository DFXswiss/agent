"""U-HUB-open-counts-device-load (timing, ADR-1191, rule E-87): `GET /v1/orgs/{org}/pulls/open-counts` while device
calls hold every worker thread and every connection they can get, as on 2026-12-18 in production (`hub.load`
`threads_busy=8 threads_queued=23 pool_available=0 pool_waiting=7`: the outbox pushes, pulls and GitHub event polls
held the hub's 8 threads and 10 connections, and the counts of a member answered in 533 ms with 34 ms of statements).

The hub runs as served: its loop's default executor is the hub's `TimedExecutor` with the 8 threads of a 4-core host
(`default_workers`), and its pool is the served hub's (`open_pool` with the general pool where the code has one,
`agent_hub.db.pool.GENERAL_POOL_MAX`). Device work - each piece a device request's work on its own connection for
`HOLD_SECONDS`, `DEVICE_WORK` pieces, so the device threads are busy and more device work waits - runs throughout,
handed over in a device request's context as `asyncio.to_thread` hands it over. Meanwhile a member reads the counts
`CALLS` times through the hub app (signature, rights, read log, statement, encoding) at the volume of
`test_pull_overview_timing.py`; every single request is measured and must answer within 100 ms."""

from __future__ import annotations

import asyncio
import contextvars
import statistics
import threading
import time
from concurrent.futures import Future
from dataclasses import replace
from typing import Any

import psycopg
import pytest

from agent_core.record.connection import parse_connection_string
from agent_hub.db import pool as pool_module
from agent_hub.http import limits, timing
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.credentials.support import Desk
from tests.platform.hub.pulls.routes.test_pull_overview_timing import PULLS, REPOS, SEED, SEEDED, SETTING
from tests.platform.hub.pulls.timing_links import job_summary
from tests.platform.hub.quiet import quiet

CALLS = 100
BOUND_SECONDS = 0.100
THREADS = 8
"""The worker threads of the served hub on a 4-core host (`timing.default_workers`), as in production."""
DEVICE_WORK = 3 * THREADS
"""Device work handed over at a time: every device thread busy and as much again waiting (`threads_queued`)."""
HOLD_SECONDS = 0.5
"""How long a piece of device work holds its connection: an outbox push that waits for a lock (`db_lock_waits`)."""
DEVICE_SECONDS = 3.0
"""How long the device work's own rate is measured before the reads."""
DEVICE = timing.Owner("POST", "/v1/device/outbox")


def served_pool(database: HubDatabase) -> Any:
    """The pool of the served hub: 10 connections, and the general pool where this code has one."""
    general = getattr(pool_module, "GENERAL_POOL_MAX", 0)
    options: dict[str, Any] = {"general_size": general} if general else {}
    return pool_module.open_pool(parse_connection_string(database.writer_url), max_size=10, **options)


class DeviceLoad:
    """Device work that keeps the device threads busy and waiting until `stop`."""

    def __init__(self, executor: timing.TimedExecutor, pool: Any) -> None:
        self.executor, self.pool = executor, pool
        self.running = threading.Event()
        self.held = 0
        self.done = 0
        self._futures: list[Future[None]] = []

    def _work(self) -> None:
        with self.pool.connection() as connection:
            self.held += 1
            connection.execute("SELECT pg_catalog.pg_sleep(%s)", (HOLD_SECONDS,))
        self.done += 1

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
    assert {row["open"] for row in desk.scene.reader.browser.get(counts).json()["repos"]} == {PULLS - PULLS // 10}
    assert len(SETTING) == REPOS
    return counts


def report(durations: list[float], saturated: int, alone: float, beside: float) -> None:
    """Print the figures of ADR-1191 section 6 and hold the bounds: every request within 100 ms, the device threads
    full, the device work no slower beside the reads."""
    p50 = statistics.median(durations) * 1000
    p95 = statistics.quantiles(durations, n=100)[94] * 1000
    slowest = max(durations) * 1000
    over = sum(value > BOUND_SECONDS for value in durations)
    figures = f"open-counts under device load: median {p50:.1f} ms, p95 {p95:.1f} ms, slowest {slowest:.1f} ms"
    print(f"{figures}, {over} of {CALLS} over 100 ms; device threads full during {saturated} of {CALLS} reads")
    print(f"device work per second: {alone:.1f} alone, {beside:.1f} beside the reads (bound {THREADS / HOLD_SECONDS})")
    job_summary(f"`routes/test_open_counts_device_load_timing.py`: {figures}, {over} of {CALLS} over 100 ms")
    assert saturated >= CALLS * 0.9, f"the device load held its threads during {saturated} of {CALLS} reads only"
    assert beside >= 0.9 * alone, f"the reads slowed the device work: {beside:.1f} of {alone:.1f} per second"
    assert over == 0, figures


@pytest.mark.timing
def test_the_counts_answer_within_100_ms_while_device_calls_hold_their_threads_and_connections(
    desk: Desk, owner: psycopg.Connection[Any], migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setitem(limits.PER_MINUTE, "session", CALLS * 10)
    counts = seeded(desk, owner, migrated_db)
    reader = desk.scene.reader.browser
    executor = timing.TimedExecutor(THREADS)
    pool = served_pool(migrated_db)
    state = desk.hub.app.state
    original = state.hub

    async def serve_with(found: timing.TimedExecutor) -> None:
        asyncio.get_running_loop().set_default_executor(found)

    desk.hub.base.portal.call(serve_with, executor)  # type: ignore[union-attr]
    state.hub = replace(original, pool=pool)
    load = DeviceLoad(executor, pool)
    load.running.set()
    keeper = threading.Thread(target=load.keep, name="device-load")
    keeper.start()
    durations: list[float] = []
    try:
        deadline = time.monotonic() + 10
        while load.held < 10 and time.monotonic() < deadline:  # the device work holds the connections it can get
            time.sleep(0.01)
        assert load.held >= 10, "the device load never held its connections"
        saturated = 0
        # the device calls are no slower: the device work that ends in a fixed time without and with the reads
        done, began = load.done, time.perf_counter()
        time.sleep(DEVICE_SECONDS)
        alone = (load.done - done) / (time.perf_counter() - began)
        done, began = load.done, time.perf_counter()
        for _ in range(CALLS):
            # every thread the device work can use is busy and more device work waits (the device lane where the
            # executor has one, else its one lane)
            busy = getattr(executor, "device_busy", executor.busy)
            waiting = getattr(executor, "device_queued", executor.queued)
            saturated += busy >= THREADS and waiting > 0
            started = time.perf_counter()
            response = reader.get(counts)
            durations.append(time.perf_counter() - started)
            assert response.status_code == 200, response.text
        beside = (load.done - done) / (time.perf_counter() - began)
    finally:
        load.running.clear()
        keeper.join(60)
        state.hub = original
        pool.close()
    report(durations, saturated, alone, beside)
