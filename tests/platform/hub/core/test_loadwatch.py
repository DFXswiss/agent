"""The watch of the served hub (`agent_hub.http.loadwatch`): the stall of the event loop, the snapshot of the load and
the heartbeat, with a clock and a loop the test drives, and once with a real loop and thread."""

from __future__ import annotations

import asyncio
import logging
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from typing import Any

import pytest
from psycopg_pool import ConnectionPool

from agent_core.record.connection import parse_connection_string
from agent_hub.db.pool import open_pool
from agent_hub.http import loadwatch, timing
from tests.platform.hub.conftest import HubDatabase


class Loop:
    """A loop that keeps the callbacks the watch hands it until the test runs them."""

    def __init__(self) -> None:
        self.calls: list[tuple[Callable[..., Any], tuple[Any, ...]]] = []
        self.closed = False

    def call_soon_threadsafe(self, callback: Callable[..., Any], *args: Any) -> None:
        if self.closed:
            raise RuntimeError("Event loop is closed")
        self.calls.append((callback, args))

    def run(self) -> None:
        calls, self.calls = self.calls, []
        for callback, args in calls:
            callback(*args)


class Clock:
    def __init__(self) -> None:
        self.now = 100.0

    def __call__(self) -> float:
        return self.now


class FakePool:
    """A pool with the statistics and the connection the test gives it."""

    def __init__(self, stats: dict[str, int], *, row: Any = None, error: Exception | None = None) -> None:
        self.stats = stats
        self.row = row
        self.error = error
        self.closed = False

    def get_stats(self) -> dict[str, int]:
        return dict(self.stats)

    @contextmanager
    def connection(self, timeout: float | None = None) -> Iterator[Any]:
        del timeout
        if self.error is not None:
            raise self.error
        yield self

    def execute(self, query: str) -> Any:
        del query
        return self

    def fetchone(self) -> Any:
        return self.row


@pytest.fixture
def figures(monkeypatch: pytest.MonkeyPatch) -> timing.Timings:
    found = timing.Timings()
    monkeypatch.setattr(timing, "TIMINGS", found)
    return found


@pytest.fixture
def lines(caplog: pytest.LogCaptureFixture) -> pytest.LogCaptureFixture:
    caplog.set_level(logging.INFO, logger=timing.LOGGER)
    return caplog


def written(caplog: pytest.LogCaptureFixture, prefix: str) -> list[tuple[int, str]]:
    return [(item.levelno, item.getMessage()) for item in caplog.records if item.getMessage().startswith(prefix + " ")]


def fields(line: str) -> dict[str, str]:
    """The `name=value` fields of a line; a quoted value may hold spaces."""
    found: dict[str, str] = {}
    for part in line.split(" ")[1:]:
        if "=" in part:
            name, value = part.split("=", 1)
            found[name] = value
        else:
            found[list(found)[-1]] += " " + part
    return found


def watch(loop: Loop, clock: Clock, **options: Any) -> loadwatch.LoadWatch:
    return loadwatch.LoadWatch(
        loop,  # type: ignore[arg-type]
        loop_thread=threading.get_ident(),
        slow_seconds=1.0,
        clock=clock,
        **options,
    )


def test_a_quiet_hub_writes_its_heartbeat_at_the_start_and_then_every_five_minutes(
    figures: timing.Timings, lines: pytest.LogCaptureFixture
) -> None:
    loop, clock = Loop(), Clock()
    watched = watch(loop, clock)
    watched.tick()
    [(level, line)] = written(lines, "hub.load")
    assert level == logging.INFO
    assert line == (
        'hub.load reason=heartbeat in_flight=0 oldest_ms=0.0 oldest="" threads_busy=0 threads_queued=0 threads=0'
        " device_threads_busy=0 device_threads_queued=0 report_threads_busy=0 report_threads_queued=0"
        " start_threads_busy=0 start_threads_queued=0"
        " pool=none http_connections=none loop_lag_ms=0.0"
    )
    loop.run()
    for now in (100.5, 110.0, 110.5, 399.0, 400.5):  # snapshots at 110 and 399, no heartbeat due
        clock.now = now
        watched.tick()
        loop.run()
    assert len(written(lines, "hub.load")) == 1
    clock.now = 409.0  # the next snapshot, the heartbeat due
    watched.tick()
    assert len(written(lines, "hub.load")) == 2
    assert written(lines, "hub.stall") == []
    assert figures.failures == 0


def test_a_blocked_loop_writes_its_stall_with_where_the_loop_is(
    figures: timing.Timings, lines: pytest.LogCaptureFixture
) -> None:
    """The loop's thread is this test's: the stall names this function. The stall repeats every snapshot interval and
    ends with one line once the loop answers; the snapshot meanwhile counts the open question as the loop's lag."""
    loop, clock = Loop(), Clock()
    watched = watch(loop, clock)
    watched.tick()  # asks; the loop does not answer
    request = timing.begin({"type": "http", "method": "GET"}, 99.0)
    timing.route_found("/v1/test/{item}", "plain")
    try:
        clock.now = 100.9
        watched.tick()
        assert written(lines, "hub.stall") == []
        clock.now = 101.5
        watched.tick()
        clock.now = 102.0
        watched.tick()
        [(level, line)] = written(lines, "hub.stall")
        assert level == logging.WARNING
        found = fields(line)
        assert (found["waited_ms"], found["in_flight"], found["oldest_ms"]) == ("1500.0", "1", "2500.0")
        assert found["oldest"] == '"GET /v1/test/{item}"'
        assert "test_loadwatch.test_a_blocked_loop_writes_its_stall_with_where_the_loop_is:" in found["stack"]
        clock.now = 110.0
        watched.tick()  # the snapshot: the open question is the loop's lag
        [(_, load)] = [item for item in written(lines, "hub.load") if "heartbeat" not in item[1]]
        assert fields(load)["reason"] == "slow_request,loop_lag"
        assert fields(load)["loop_lag_ms"] == "10000.0"
        assert fields(load)["db"] == "none"
        clock.now = 111.6
        watched.tick()
        assert len(written(lines, "hub.stall")) == 2
        assert len(loop.calls) == 1  # one open question, never a second one
        clock.now = 112.0
        loop.run()
    finally:
        request.finish()
    assert written(lines, "hub.stall_end") == [(logging.WARNING, "hub.stall_end ms=12000.0")]
    clock.now = 112.5
    watched.tick()
    loop.run()  # an answer after no stall writes nothing
    assert len(written(lines, "hub.stall_end")) == 1
    assert figures.failures == 0


def test_a_stall_soon_after_another_is_written_too(figures: timing.Timings, lines: pytest.LogCaptureFixture) -> None:
    """A second stall that starts within the repeat interval of the first one's line still writes its own lines."""
    loop, clock = Loop(), Clock()
    watched = watch(loop, clock)
    watched.tick()  # asks at 100
    clock.now = 101.5
    watched.tick()
    clock.now = 102.0
    loop.run()  # the first stall ends
    clock.now = 102.5
    watched.tick()  # asks again; the loop blocks
    clock.now = 104.0
    watched.tick()
    clock.now = 108.0
    loop.run()
    assert [fields(line)["waited_ms"] for _, line in written(lines, "hub.stall")] == ["1500.0", "1500.0"]
    ends = [line for _, line in written(lines, "hub.stall_end")]
    assert ends == ["hub.stall_end ms=2000.0", "hub.stall_end ms=5500.0"]


def test_the_reasons_of_a_high_load() -> None:
    quiet = loadwatch.Load(timing.InFlight(3, 0.5, "GET /v1/x"), 2, 0, 8, {"requests_waiting": 0}, 4, 0.01)
    assert loadwatch.reasons(quiet, 1.0) == []
    high = loadwatch.Load(timing.InFlight(3, 1.5, "GET /v1/x"), 8, 4, 8, {"requests_waiting": 2}, 4, 0.6)
    assert loadwatch.reasons(high, 1.0) == ["pool_waiting", "threads_queued", "slow_request", "loop_lag"]
    assert loadwatch.reasons(loadwatch.Load(timing.InFlight(0, 0.0, ""), 0, 0, 0, None, None, 0.0), 1.0) == []


def test_a_high_load_names_the_pool_the_threads_and_the_databases_activity(
    figures: timing.Timings, lines: pytest.LogCaptureFixture
) -> None:
    loop, clock = Loop(), Clock()
    executor = timing.TimedExecutor(4)
    executor.busy, executor.queued = 4, 9
    executor.device_busy, executor.device_queued = 3, 7
    executor.report_busy, executor.report_queued = 1, 2
    executor.start_busy, executor.start_queued = 2, 5
    pool = FakePool({"pool_size": 10, "pool_available": 0, "requests_waiting": 7, "pool_max": 10}, row=(10, 1, 6, 2.81))
    watched = watch(loop, clock, executor=executor, pool=lambda: pool, connections=lambda: 63)
    watched.tick()
    executor.shutdown()
    [(level, line)] = written(lines, "hub.load")
    assert level == logging.WARNING
    assert line == (
        'hub.load reason=pool_waiting,threads_queued in_flight=0 oldest_ms=0.0 oldest="" threads_busy=4'
        " threads_queued=9 threads=14 device_threads_busy=3 device_threads_queued=7"
        " report_threads_busy=1 report_threads_queued=2 start_threads_busy=2 start_threads_queued=5"
        " pool_size=10 pool_available=0 pool_waiting=7 pool_max=10 http_connections=63"
        " loop_lag_ms=0.0 db_active=10 db_idle_in_transaction=1 db_lock_waits=6 db_oldest_transaction_ms=2810.0"
    )


def test_a_high_load_names_the_general_pool(figures: timing.Timings, lines: pytest.LogCaptureFixture) -> None:
    """The served hub's general pool (`agent_hub.db.pool.HubPool.general`) is named apart; a borrower waiting for it is
    a high load as well."""
    loop, clock = Loop(), Clock()
    pool = FakePool({"pool_size": 10, "pool_available": 4, "requests_waiting": 0, "pool_max": 10}, row=(1, 0, 0, 0.0))
    pool.general = FakePool({"pool_size": 3, "pool_available": 0, "requests_waiting": 2, "pool_max": 10})  # type: ignore[attr-defined]
    watched = watch(loop, clock, pool=lambda: pool, connections=lambda: 5)
    watched.tick()
    [(level, line)] = written(lines, "hub.load")
    assert level == logging.WARNING
    assert line.startswith("hub.load reason=pool_waiting ")
    assert (
        " pool_size=10 pool_available=4 pool_waiting=0 pool_max=10"
        " general_pool_size=3 general_pool_available=0 general_pool_waiting=2 general_pool_max=10 "
    ) in line


def test_the_databases_activity_in_every_state(
    figures: timing.Timings, migrated_db: HubDatabase, hub_pool: ConnectionPool[Any]
) -> None:
    """Read from the real database: counts and times only; a pool that is missing, closed, full or failing is named."""
    found = fields("hub.load " + loadwatch.activity(hub_pool))
    assert set(found) == {"db_active", "db_idle_in_transaction", "db_lock_waits", "db_oldest_transaction_ms"}
    assert int(found["db_lock_waits"]) == 0
    shape = timing.shape_of(loadwatch.ACTIVITY)
    owners = {item.owner for item in figures.snapshot().statements if item.shape == shape}
    assert owners == {f"thread {loadwatch.OWNER}"}
    assert loadwatch.activity(None) == "db=none"
    full = open_pool(parse_connection_string(migrated_db.writer_url), min_size=1, max_size=1)
    try:
        with full.connection():
            assert loadwatch.activity(full) == "db=pool_exhausted"
    finally:
        full.close()
    assert loadwatch.activity(full) == "db=closed"
    assert figures.failures == 0
    failing = FakePool({}, error=OSError("gone"))
    assert loadwatch.activity(failing) == "db=unreadable"  # type: ignore[arg-type]
    assert figures.failures == 1
    empty = FakePool({}, row=None)
    assert loadwatch.activity(empty) == (  # type: ignore[arg-type]
        "db_active=0 db_idle_in_transaction=0 db_lock_waits=0 db_oldest_transaction_ms=0.0"
    )


def test_the_place_of_a_thread() -> None:
    here = loadwatch.stack(threading.get_ident())
    assert here.startswith("agent_hub.http.loadwatch.stack:")
    assert "test_loadwatch.test_the_place_of_a_thread:" in here
    assert len(loadwatch.stack(threading.get_ident(), frames=2).split(" < ")) == 2
    assert loadwatch.stack(-1) == "unknown"


def test_a_failing_watch_is_counted_and_a_closed_loop_is_left_alone(
    figures: timing.Timings, lines: pytest.LogCaptureFixture
) -> None:
    loop, clock = Loop(), Clock()
    loop.closed = True
    watched = watch(loop, clock)
    watched.tick()  # the loop is closed: no question stays open, nothing fails
    assert loop.calls == []
    assert figures.failures == 0

    def broken() -> float:
        raise RuntimeError("clock bug")

    watch(Loop(), broken).tick()  # type: ignore[arg-type]
    assert figures.failures == 1


def test_the_watch_runs_in_its_own_thread_beside_a_real_loop(
    figures: timing.Timings, lines: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A real loop blocked for longer than the bound: the watch writes the stall from its own thread, then its end."""
    monkeypatch.setattr(loadwatch, "TICK_SECONDS", 0.02)
    loop = asyncio.new_event_loop()
    ready = threading.Event()
    blocked = threading.Event()

    def serve() -> None:
        asyncio.set_event_loop(loop)
        loop.call_soon(ready.set)
        loop.run_forever()

    server = threading.Thread(target=serve, daemon=True)
    server.start()
    assert ready.wait(5)
    watched = loadwatch.LoadWatch(loop, loop_thread=server.ident or 0, slow_seconds=0.1)
    watched.start()

    def block() -> None:
        time.sleep(0.4)
        blocked.set()

    try:
        loop.call_soon_threadsafe(block)
        assert blocked.wait(5)
        deadline = time.monotonic() + 5
        while not written(lines, "hub.stall_end") and time.monotonic() < deadline:
            time.sleep(0.01)
    finally:
        watched.stop()
        loop.call_soon_threadsafe(loop.stop)
        server.join(5)
        loop.close()
    [(_, stall), *_] = written(lines, "hub.stall")
    assert "test_loadwatch." in fields(stall)["stack"]
    assert written(lines, "hub.stall_end")
    assert written(lines, "hub.load")[0][1].startswith("hub.load reason=heartbeat ")
    assert figures.failures == 0
    watched.stop()  # a second stop does nothing
    loadwatch.LoadWatch(loop, loop_thread=0, slow_seconds=1.0).stop()  # nor a stop of a watch never started
