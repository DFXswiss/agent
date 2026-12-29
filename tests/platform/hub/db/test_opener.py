"""The thread that opens the connections of the served hub's pools (`agent_hub.db.opener`, ADR-2721 decision 9): after
a restart of the database under a running hub it finds the broken connections itself and opens new ones, never more than
before. A restart shows itself to the hub as here: the server ends every connection of the writer and refuses new ones
until it is up again."""

from __future__ import annotations

import socket
import threading
import time
import tomllib
from collections.abc import Callable, Iterator
from importlib.metadata import version
from itertools import pairwise
from pathlib import Path
from types import SimpleNamespace
from typing import Any, LiteralString, cast

import psycopg
import pytest
from psycopg import sql
from psycopg_pool import ConnectionPool

from agent_core.record.connection import parse_connection_string
from agent_hub.db import opener as opener_module
from agent_hub.db import pool as pool_module
from agent_hub.db.opener import Lane, Opener, Stopped
from agent_hub.db.pool import DEVICE_POOL_MAX, GENERAL_POOL_MAX, HubPool
from agent_hub.http import timing
from tests.platform.hub.conftest import HubDatabase

ALL = DEVICE_POOL_MAX + GENERAL_POOL_MAX
LANES = (timing.Owner("GET", "/v1/me"), timing.Owner("GET", "/v1/device/state"))


def _until(met: Callable[[], bool], seconds: float = 10.0) -> None:
    end = time.monotonic() + seconds
    while not met():
        assert time.monotonic() < end, "not within the time"
        time.sleep(0.005)


class _Server:
    """The database as the hub sees it, and the highest number of its connections seen meanwhile."""

    def __init__(self, database: HubDatabase, admin: psycopg.Connection[Any]) -> None:
        self.role = database.writer_role
        self.admin = admin
        self.most = 0

    def pids(self) -> set[int]:
        rows = self.admin.execute("SELECT pid FROM pg_stat_activity WHERE usename = %s", (self.role,)).fetchall()
        self.most = max(self.most, len(rows))
        return {row[0] for row in rows}

    def _login(self, allowed: LiteralString) -> None:
        self.admin.execute(sql.SQL("ALTER ROLE {} {}").format(sql.Identifier(self.role), sql.SQL(allowed)))

    def stop(self) -> None:
        self._login("NOLOGIN")
        self.end_all()

    def end_all(self) -> None:
        self.admin.execute(
            "SELECT pg_terminate_backend(pid, 10000) FROM pg_stat_activity WHERE usename = %s", (self.role,)
        )

    def start(self) -> None:
        self._login("LOGIN")


@pytest.fixture
def server(migrated_db: HubDatabase) -> Iterator[_Server]:
    with migrated_db.admin() as admin:
        found = _Server(migrated_db, admin)
        yield found
        found.start()


@pytest.fixture
def served(migrated_db: HubDatabase, server: _Server) -> Iterator[HubPool]:
    del server  # lets the writer sign in again only after the pool closed
    pool = pool_module.open_served_pool(parse_connection_string(migrated_db.writer_url), timeout=10)
    assert isinstance(pool, HubPool)
    try:
        yield pool
    finally:
        pool.close()


def _borrow(pool: HubPool, owner: timing.Owner) -> float:
    """The seconds a request of `owner` waited for a connection that works."""
    token = timing.CURRENT.set(owner)
    try:
        begun = time.perf_counter()
        with pool.connection() as connection:
            took = time.perf_counter() - begun
            assert connection.execute("SELECT 1").fetchone() == (1,)
            assert connection.execute("SHOW search_path").fetchone() == ("pg_catalog, hub, pg_temp",)
        return took
    finally:
        timing.CURRENT.reset(token)


def _available(pool: HubPool) -> int:
    assert pool.general is not None
    return sum(lane.get_stats()["pool_available"] for lane in (pool, pool.general))


def test_broken_connections_are_replaced_before_a_borrower_meets_one(
    served: HubPool, server: _Server, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A restart of the database only: nobody borrows, and both lanes are full again with new connections, none of them
    warmed beyond the small reads of `COLD_READS`; the hub never holds more than its twenty."""
    sent: list[str] = []
    real = pool_module._session

    def recorded(connection: psycopg.Connection[Any], query: Any) -> None:
        sent.append(str(query))
        real(connection, query)

    before = server.pids()
    assert len(before) == ALL
    monkeypatch.setattr(pool_module, "_session", recorded)
    server.end_all()
    _until(lambda: len(server.pids() - before) == ALL and _available(served) == ALL)
    assert sent == [pool_module.SESSION, *pool_module.COLD_READS] * ALL
    assert server.most <= ALL
    for owner in LANES:
        assert _borrow(served, owner) < 1


def test_the_first_borrower_after_a_downtime_waits_for_no_pause_of_the_library(
    served: HubPool, server: _Server, caplog: pytest.LogCaptureFixture
) -> None:
    """Three and a half seconds down: psycopg_pool would try again one, three and seven seconds after the first
    attempt that failed, so its next one would come more than three seconds after the start."""
    server.stop()
    waited: list[float] = []
    job = threading.Thread(target=lambda: waited.append(_borrow(served, LANES[0])))  # asks while it is down
    job.start()
    time.sleep(3.5)
    assert waited == []
    begun = time.perf_counter()
    server.start()
    for owner in LANES:
        assert _borrow(served, owner) < 1
    job.join(10)
    assert time.perf_counter() - begun < 2
    assert len(waited) == 1
    _until(lambda: _available(served) == ALL)
    assert len(server.pids()) == ALL
    assert server.most <= ALL
    assert caplog.text.count("the database does not answer") == 1


def test_a_second_outage_during_the_recovery_is_recovered_as_well(served: HubPool, server: _Server) -> None:
    server.stop()
    time.sleep(0.2)
    server.start()
    _until(lambda: 1 <= _available(served) < ALL)
    server.stop()
    time.sleep(1.5)
    assert _available(served) == 0
    begun = time.perf_counter()
    server.start()
    for owner in LANES:
        assert _borrow(served, owner) < 1
    assert time.perf_counter() - begun < 2
    _until(lambda: len(server.pids()) == ALL and _available(served) == ALL)
    assert server.most <= ALL


def test_a_connection_that_broke_while_it_was_lent_is_replaced(served: HubPool, server: _Server) -> None:
    before = server.pids()
    lent = served.getconn()
    server.end_all()
    with pytest.raises(psycopg.OperationalError):
        lent.execute("SELECT 1")
    served.putconn(lent)
    _until(lambda: len(server.pids() - before) == ALL and _available(served) == ALL)
    assert server.most <= ALL


def test_a_connection_that_reached_its_age_is_replaced_by_a_warmed_one(
    served: HubPool, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Nothing broke and nobody waits: the pool closes the connection and gets a prepared one, as at the start."""
    warmed: list[int] = []
    assert served.opener is not None

    def warm(connection: psycopg.Connection[Any]) -> None:
        warmed.append(1)
        pool_module.configure(connection)

    monkeypatch.setattr(served.opener, "warm", warm)
    connection = served.getconn()
    connection.close()
    served.putconn(connection)
    _until(lambda: _available(served) == ALL)
    assert warmed == [1]


def test_close_ends_the_opener_while_the_database_is_down(served: HubPool, server: _Server) -> None:
    opener = served.opener
    assert opener is not None
    server.stop()
    _until(lambda: opener.down_since is not None)
    begun = time.monotonic()
    served.close()
    assert time.monotonic() - begun < 3
    assert not opener.thread.is_alive()
    with pytest.raises(Stopped):
        opener.ask(opener.lanes[0], lambda: pytest.fail("opened after the close"))


# --- the opener alone ------------------------------------------------------------------------------------------------


class _Connection:
    """What the opener reads of a connection."""

    def __init__(self) -> None:
        self.here, self.there = socket.socketpair()
        self.closed = self.broken = False

    def fileno(self) -> int:
        if self.closed:
            raise psycopg.OperationalError("the connection is closed")
        return self.here.fileno()

    def close(self) -> None:
        self.closed = True
        self.here.close()
        self.there.close()


class _Pool:
    def __init__(self) -> None:
        self.stats = {"requests_waiting": 0, "pool_available": 0}
        self.checks = 0
        self.max_size = 10

    def get_stats(self) -> dict[str, int]:
        return self.stats

    def check(self) -> None:
        self.checks += 1


Alone = SimpleNamespace


@pytest.fixture
def alone() -> Iterator[Alone]:
    """An opener that serves, with two lanes of pools that only count."""
    used: list[str] = []
    opener = Opener(
        warm=lambda _: used.append("warm"),
        cold=lambda _, wanted: used.append("cold, a borrower waits" if wanted() else "cold"),
    )
    pools = [_Pool(), _Pool()]
    for pool in pools:
        opener.lane().pool = cast(ConnectionPool[Any], pool)
    opener.start()
    opener.serve()
    yield Alone(opener=opener, lanes=opener.lanes, pools=pools, used=used)
    opener.stop()


def _ask(alone: Alone, lane: Lane, connect: Callable[[], Any]) -> tuple[threading.Thread, list[Any]]:
    got: list[Any] = []

    def ask() -> None:
        try:
            got.append(alone.opener.ask(lane, connect))
        except Exception as error:
            got.append(error)

    thread = threading.Thread(target=ask)
    thread.start()
    return thread, got


def _times(alone: Alone, count: int) -> list[float]:
    """When each of `count` connections asked for at once was opened."""
    opened: list[float] = []

    def connect() -> Any:
        opened.append(time.perf_counter())
        return _Connection()

    for thread, _ in [_ask(alone, alone.lanes[0], connect) for _ in range(count)]:
        thread.join(10)
    return opened


def test_the_openings_leave_a_pause_unless_a_borrower_waits(alone: Alone) -> None:
    times = _times(alone, 4)
    assert min(later - earlier for earlier, later in pairwise(times)) >= opener_module.PAUSE_SECONDS
    assert alone.used == ["warm"] * 4
    alone.used.clear()
    time.sleep(opener_module.PAUSE_SECONDS)
    alone.pools[0].stats["requests_waiting"] = 1
    times = _times(alone, 8)
    assert times[-1] - times[0] < 7 * opener_module.PAUSE_SECONDS
    assert alone.used == ["cold, a borrower waits"] * 8  # it is not kept by the warm-up


def test_the_catalogs_are_read_beside_the_first_connection_of_a_borrower_that_waits(alone: Alone) -> None:
    """The borrower gets its connection meanwhile; the pools' last one is opened once that of the reads is closed, so
    there are never more connections than the pools hold. With a connection open, or nobody waiting, none is read."""
    begun, go = threading.Event(), threading.Event()
    reading: list[_Connection] = []

    def beside(connection: Any) -> None:
        reading.append(connection)
        begun.set()
        go.wait(10)

    alone.opener.beside = beside
    for pool in alone.pools:
        pool.max_size = 1
    alone.pools[0].stats["requests_waiting"] = 1
    thread, first = _ask(alone, alone.lanes[0], _Connection)
    thread.join(10)
    assert isinstance(first[0], _Connection)
    assert begun.wait(10)
    assert reading[0] is not first[0]
    alone.pools[1].stats["requests_waiting"] = 1
    thread, second = _ask(alone, alone.lanes[1], _Connection)
    time.sleep(0.1)
    assert second == []
    go.set()
    thread.join(10)
    assert isinstance(second[0], _Connection)
    assert reading[0].closed
    assert len(reading) == 1


def test_an_error_of_the_reads_beside_reaches_no_borrower(alone: Alone, caplog: pytest.LogCaptureFixture) -> None:
    def fail(connection: Any) -> None:
        del connection
        raise psycopg.OperationalError("the connection broke")

    alone.opener.beside = fail
    caplog.set_level("INFO", logger="agent_hub.db")
    thread, got = _ask(alone, alone.lanes[0], _Connection)  # nobody waits: warmed, nothing beside it
    thread.join(10)
    assert alone.opener._helper is None
    got[0].there.close()
    _until(lambda: alone.pools[0].checks == 1)
    alone.pools[0].stats["requests_waiting"] = 1
    thread, got = _ask(alone, alone.lanes[0], _Connection)
    thread.join(10)
    assert isinstance(got[0], _Connection)
    _until(lambda: "reading the catalogs beside the first connection ended" in caplog.text)


def test_the_next_connection_goes_where_a_borrower_waits_then_where_the_fewest_are_idle(alone: Alone) -> None:
    alone.opener.stop()
    device, general = alone.lanes
    assert alone.opener._next() is None
    device.asked.append(cast(Any, None))
    assert alone.opener._next() is device
    general.asked.append(cast(Any, None))
    assert alone.opener._next() is general
    alone.pools[1].stats["pool_available"] = 1
    assert alone.opener._next() is device
    alone.pools[1].stats["requests_waiting"] = 1
    assert alone.opener._next() is general
    device.asked.clear()
    general.asked.clear()


def test_an_ended_connection_has_its_own_pool_checked_once(alone: Alone) -> None:
    connection = _Connection()
    _ask(alone, alone.lanes[1], lambda: connection)[0].join(10)
    connection.there.sendall(b"an answer nobody read yet")
    time.sleep(0.05)
    assert [pool.checks for pool in alone.pools] == [0, 0]
    connection.there.close()
    _until(lambda: alone.pools[1].checks == 1)
    time.sleep(0.05)
    assert [pool.checks for pool in alone.pools] == [0, 1]
    assert alone.lanes[1].broken == 1
    _ask(alone, alone.lanes[1], _Connection)[0].join(10)
    assert alone.used == ["warm", "cold"]
    assert alone.lanes[1].broken == 0
    connection.close()


def test_an_error_that_is_no_outage_reaches_the_pool(alone: Alone) -> None:
    """The pool logs it and asks again after its own pause; the opener goes on with the next one. An outage never
    reaches the pool: the opener tries again until the database answers."""

    def wrong() -> Any:
        raise ValueError("not a connection string")

    thread, got = _ask(alone, alone.lanes[0], wrong)
    thread.join(10)
    assert isinstance(got[0], ValueError)
    tries: list[float] = []

    def down() -> Any:
        tries.append(time.perf_counter())
        if len(tries) < 4:
            raise psycopg.OperationalError("connection refused")
        return _Connection()

    thread, got = _ask(alone, alone.lanes[0], down)
    thread.join(10)
    assert isinstance(got[0], _Connection)
    pauses = [later - earlier for earlier, later in pairwise(tries)]
    assert min(pauses) >= opener_module.RETRY_SECONDS
    assert max(pauses) < 0.5


def test_a_connection_that_breaks_while_it_is_set_up_is_opened_again(alone: Alone) -> None:
    opened: list[_Connection] = []

    def connect() -> Any:
        opened.append(_Connection())
        return opened[-1]

    def warm(connection: Any) -> None:
        if len(opened) == 1:
            connection.close()
            raise ValueError("the reads found the connection closed")

    alone.opener.warm = warm
    thread, got = _ask(alone, alone.lanes[0], connect)
    thread.join(10)
    assert got == [opened[1]]


def test_a_connection_opened_after_the_stop_is_closed(alone: Alone) -> None:
    begun, go = threading.Event(), threading.Event()
    connection = _Connection()

    def slow() -> Any:
        begun.set()
        go.wait(10)
        return connection

    thread, got = _ask(alone, alone.lanes[0], slow)
    begun.wait(10)
    alone.opener.stop(timeout=0.01)
    thread.join(10)  # the pool's worker waits no longer
    assert isinstance(got[0], Stopped)
    go.set()
    alone.opener.thread.join(10)
    assert connection.closed


def test_an_error_of_the_thread_itself_does_not_end_it(
    alone: Alone, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    real = alone.opener._next
    failed: list[int] = []

    def fail_once() -> Any:
        if not failed:
            failed.append(1)
            raise RuntimeError("unexpected")
        return real()

    monkeypatch.setattr(alone.opener, "_next", fail_once)
    thread, got = _ask(alone, alone.lanes[0], _Connection)
    thread.join(10)
    assert isinstance(got[0], _Connection)
    assert "opening the hub's connections failed" in caplog.text


# --- what the hub relies on in psycopg_pool --------------------------------------------------------------------------


def test_the_pinned_version_of_the_library_is_the_one_these_tests_run_with() -> None:
    """The extra `hub` pins psycopg_pool and `platform-test` names the same version. An update changes both, and with
    them runs every test of this file, `test_pool.py`, `test_pool_check.py` and
    `test_timing.test_the_pool_owns_the_return_of_a_connection`; read the library's changes to `ConnectionPool.check`,
    `_connect`, `_add_connection`, `_return_connection` and the field `_pool` of a connection with it."""
    project = tomllib.loads((Path(__file__).parents[4] / "pyproject.toml").read_text(encoding="utf-8"))
    extras = project["project"]["optional-dependencies"]
    pin = f"psycopg-pool=={version('psycopg-pool')}"
    assert pin in extras["hub"]
    assert pin in extras["platform-test"]


def test_a_worker_that_waits_in_connect_holds_up_neither_the_pool_nor_its_count(migrated_db: HubDatabase) -> None:
    """The library asks once per missing connection, waits in `connect` as long as it takes, and takes connections back
    meanwhile."""
    asked: list[int] = []
    go = threading.Event()

    class Slow(psycopg.Connection[Any]):
        @classmethod
        def connect(cls, conninfo: str = "", **kwargs: Any) -> Any:
            asked.append(1)
            if len(asked) > 2:
                go.wait(30)
            return super().connect(conninfo, **kwargs)

    pool = ConnectionPool(
        migrated_db.writer_url, connection_class=Slow, min_size=2, max_size=2, num_workers=5, open=False
    )
    try:
        pool.open(wait=True)
        lost = pool.getconn()
        lost.close()
        pool.putconn(lost)
        _until(lambda: len(asked) == 3)
        for _ in range(3):
            with pool.connection(timeout=5) as connection:
                assert connection.execute("SELECT 1").fetchone() == (1,)
        assert pool.get_stats()["pool_size"] == 2
        assert len(asked) == 3
        go.set()
        _until(lambda: pool.get_stats()["pool_available"] == 2)
        assert len(asked) == 3
    finally:
        go.set()
        pool.close()
