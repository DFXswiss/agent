"""U-HUB-monitoring (#2752): the recording of a slow statement (`server_watch`) names what its process waited for, takes
the statement budget's records without keeping one back, and is never a failure of its own."""

from __future__ import annotations

import logging
import time
from collections.abc import Iterator

import pytest

from agent_hub.http import timing
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.monitoring.server_watch import FLUSH, ServerWatch, difference, used


@pytest.fixture
def server(migrated_db: HubDatabase) -> Iterator[ServerWatch]:
    watch = ServerWatch({**migrated_db.admin_params, "dbname": migrated_db.name})
    yield watch
    if watch in timing.LOG.filters:
        watch.close()


def test_a_line_names_the_waits_of_the_statement_and_the_machine(server: ServerWatch, migrated_db: HubDatabase) -> None:
    with migrated_db.admin() as connection:
        pid = connection.info.backend_pid
        server.sample()
        before = used(pid)
        begun = time.perf_counter()
        connection.execute("SELECT pg_sleep(0.2)")
        ended = time.perf_counter()
        line = server.line("the sleep", begun, ended, (pid, before, used(pid)))
    assert line.startswith("the sleep 2")
    assert "waits Timeout/PgSleep" in line
    for part in ("other server processes: ", " cores busy ", "garbage collection ", " pytest processes, ", "load1="):
        assert part in line, line


def test_a_record_of_the_statement_budget_gets_its_line_and_passes(server: ServerWatch) -> None:
    server.sample()
    time.sleep(0.05)
    message = "hub.statement owner=%s ms=%.1f statement=%s sql=%s"
    args = ('"(unattributed)"', 40.0, "0a1b", '"DELETE FROM x"')
    record = logging.LogRecord(timing.LOGGER, logging.WARNING, __file__, 0, message, args, None)
    assert server.filter(record) is True
    until = time.monotonic() + 10
    while not server.lines and time.monotonic() < until:
        time.sleep(0.01)
    (line,) = server.lines
    assert line.startswith('guard: "DELETE FROM x" 40.0 ms; ')
    assert server.filter(logging.LogRecord(timing.LOGGER, logging.INFO, __file__, 0, "hub.request", (), None)) is True
    assert len(server.lines) == 1


def test_a_watch_that_cannot_look_says_so_and_raises_nothing(server: ServerWatch) -> None:
    server.close()
    assert server not in timing.LOG.filters
    assert "not recorded (" in server.line("late", time.perf_counter() - 0.1, time.perf_counter())


def test_a_write_shows_its_wal_in_the_totals_once_the_flush_is_committed(
    server: ServerWatch, migrated_db: HubDatabase
) -> None:
    """`TOTALS` are of the whole server, where other tests write at the same time, so they only have a lower bound here.
    When the connection's counters arrive is told by the rows of its own table, which are added together with them."""
    counted = "SELECT n_tup_ins FROM pg_catalog.pg_stat_user_tables WHERE relname = 'written'"
    with migrated_db.admin(autocommit=False) as connection, migrated_db.admin() as beside:
        connection.execute("CREATE TABLE public.written (n integer)")
        connection.commit()
        before = server.totals()
        connection.execute("INSERT INTO public.written SELECT generate_series(1, 20000)")
        connection.execute(FLUSH)
        still_open = beside.execute(counted).fetchall()
        connection.commit()
        committed = beside.execute(counted).fetchall()
        after = server.totals()
    assert (still_open, committed) == ([(0,)], [(20_000,)])
    assert after["WAL KiB"][0] - before["WAL KiB"][0] > 1_000  # the 20,000 rows take 1,152 KiB
    assert "WAL KiB " in difference(before, after)


def test_the_difference_names_only_what_changed() -> None:
    before = {"WAL syncs": (3.0, 1.0), "WAL writes": (5.0, 2.0)}
    after = {"WAL syncs": (4.0, 13.5), "WAL writes": (5.0, 2.0)}
    assert difference(before, after) == "WAL syncs 1 in 12.5 ms"
    assert difference(after, after) == "nothing"
