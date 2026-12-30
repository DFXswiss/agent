"""The io figures of a timing test (`tests/platform/hub/io_figures.py`, the hook in `tests/platform/hub/conftest.py`)
against the real test server: a backend that stays open, as the hub's pool keeps its backends, adds the counters of
commits made within a second of its last flush only once it was idle for 10 s; the report of a failed call waits for
that and counts them, the report of a passed call reads at once, and the wait is bounded per test, per process and by
the time left before the test's hard limit (pytest-timeout), whose signal must never fire inside the report hook.

The counters are the whole server's, and other tests write beside these. So a test asserts only what such a neighbour
cannot change: a lower limit of the figures and of a wait, and never that the figures stood still on their own. No test
asserts that something was quick (ADR-3753); that a report waited for nothing is told by its number of readings.
"""

from __future__ import annotations

import os
import re
import threading
import time
from types import SimpleNamespace
from typing import Any, Literal

import pluggy
import psycopg
import pytest
from psycopg.conninfo import make_conninfo

from tests.platform.hub import conftest as hub_conftest
from tests.platform.hub import io_figures
from tests.platform.hub.conftest import HubDatabase

UNREACHABLE = "postgresql://postgres:postgres@127.0.0.1:1/postgres?connect_timeout=2"
FLUSH = "SELECT pg_catalog.pg_stat_force_next_flush()"
"""Makes the backend add its counters to the shared statistics before it answers (PostgreSQL 15 and later)."""


def records(found: str | None) -> int:
    """The WAL records of a report (a group shows only the values that changed: 0 when absent)."""
    assert found is not None
    match = re.search(r"wal: records (\d+)", found)
    return int(match.group(1)) if match else 0


def seconds_waited(found: str | None) -> float:
    """After how many seconds the wait of a report ended without the flush; its last line says when the end was
    taken."""
    assert found is not None
    note, taken = found.splitlines()[-2:]
    match = re.match(r"  not flushed: the wait ended after (\d+\.\d) s ", note)
    assert match is not None, found
    assert taken.startswith("  end taken "), found
    return float(match.group(1))


@pytest.fixture
def readings(monkeypatch: pytest.MonkeyPatch) -> list[io_figures.Snapshot | None]:
    """Each reading of the server's counters: a report that waits for nothing takes one, one that waits at least two."""
    taken: list[io_figures.Snapshot | None] = []
    snapshot = io_figures.snapshot

    def read() -> io_figures.Snapshot | None:
        taken.append(snapshot())
        return taken[-1]

    monkeypatch.setattr(io_figures, "snapshot", read)
    return taken


@pytest.fixture(autouse=True)
def no_wait_yet(monkeypatch: pytest.MonkeyPatch) -> None:
    """Each test starts with the whole budget of the process."""
    monkeypatch.setattr(io_figures, "_waited", [0.0])


class Inserts:
    """Which inserts of the backend `writer` into its table `figures` the shared statistics hold, read through the
    connection `watcher`. Only `writer` inserts into the table, and a backend adds the counters of its tables and of its
    WAL in the same flush, so this tells its flush from the writes of every other test."""

    def __init__(self, writer: psycopg.Connection[Any], watcher: psycopg.Connection[Any]) -> None:
        self.writer, self.watcher = writer, watcher
        ((self.table,),) = writer.execute("SELECT 'figures'::regclass::oid").fetchall()

    def flushed(self) -> int:
        statement = "SELECT pg_catalog.pg_stat_get_tuples_inserted(%s::oid)"
        ((found,),) = self.watcher.execute(statement, (self.table,)).fetchall()
        return int(found)

    def all_flushed(self, inserted: int) -> bool:
        """Whether the flush that added them is over: it adds the WAL counters after those of the tables, and only
        then does the backend wait for its client again."""
        if self.flushed() != inserted:
            return False
        statement = "SELECT wait_event FROM pg_catalog.pg_stat_activity WHERE pid = %s"
        return self.watcher.execute(statement, (self.writer.info.backend_pid,)).fetchall() == [("ClientRead",)]


def test_a_failed_call_counts_the_commits_its_idle_backend_flushes_later(
    hub_db: HubDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The scene is repeated when a stall of the machine spoiled it: when the backend flushed before the report of the
    passed call was read (over a second after its last flush the next command does), when the first reading of the wait
    can hold the idle flush already (the report then rightly names no later change), or when the wait ended without a
    reading after that flush. A report that never waits long enough spoils every scene, and the test fails."""
    snapshot = io_figures.snapshot
    # when each reading began, whether the inserts were flushed before it, and whether any were right after it: the
    # tables' counters are added before those of the WAL, so a reading with none after it holds nothing of the flush
    looks: list[tuple[float, bool, bool]] = []
    missed: list[str | None] = []
    inserted = 0
    with hub_db.admin() as writer, hub_db.admin() as watcher:
        writer.execute("CREATE TABLE figures (n integer)")
        inserts = Inserts(writer, watcher)

        def look() -> io_figures.Snapshot | None:
            began, before = time.monotonic(), inserts.all_flushed(inserted)
            taken = snapshot()
            looks.append((began, before, inserts.flushed() > inserted - 5))
            return taken

        monkeypatch.setattr(io_figures, "snapshot", look)
        while True:  # a hang ends at the test's hard limit
            io_figures._waited[0] = 0.0
            writer.execute(FLUSH)  # the backend flushes now: its commits of the next second wait for its idle flush
            assert inserts.flushed() == inserted
            started = io_figures.begin()
            sent = time.monotonic()
            for n in range(5):
                writer.execute("INSERT INTO figures VALUES (%s)", (n,))
            inserted += 5
            at_once = io_figures.report(started)
            assert io_figures._waited == [0.0]
            if at_once is None or inserts.flushed() != inserted - 5:
                continue
            looks.clear()
            waited_began = time.monotonic()
            flushed = io_figures.report(started, failed=True)
            waited_took = time.monotonic() - waited_began
            if flushed is not None and not looks[0][2] and looks[-1][1]:
                break
            missed.append(flushed)
            assert len(missed) < 5, missed
        assert writer.execute("SELECT count(*) FROM figures").fetchone() == (inserted,)
    assert waited_took >= io_figures.SETTLE_SECONDS
    assert io_figures._waited[0] >= io_figures.SETTLE_SECONDS
    # the inserts with their commits (two records each) reached the shared statistics only during the wait: not before
    # the first report was read, and before the last reading of the second one
    assert records(flushed) >= 10, flushed
    assert records(flushed) >= records(at_once) + 10, (at_once, flushed)
    assert flushed.startswith("io figures since the measurement began (WAL fsync mean ")
    # whether the figures then stayed the same for 11 s within the limit depends on the server's own background work
    # (the WAL of the fixture's CREATE DATABASE, autovacuum, checkpoints) and on other tests; the idle flush of the
    # writer came either way, 10 s after it went idle, and the section says when its end was taken: at the flush or
    # later, so 10 s after the inserts less what passed between them and the wait (0.1 s for the rounding)
    taken = re.search(r"\n  end taken (\d+\.\d) s after the call, the last change of the figures; ", flushed)
    assert taken is not None, flushed
    assert float(taken.group(1)) >= 10.0 - (looks[0][0] - sent) - 0.1
    assert "end taken" not in at_once  # a passed call reads at once and says nothing of a wait


def test_the_report_counts_from_the_mark_of_quiet(hub_db: HubDatabase) -> None:
    io_figures.mark()
    with hub_db.admin() as writer:
        writer.execute("CREATE TABLE figures (n integer)")
        writer.execute(FLUSH)
        found = io_figures.report(None)
    assert records(found) > 0
    assert io_figures._since == []
    assert io_figures.report(None) is None  # the mark is used once; without a beginning there is no report


def test_the_wait_of_one_test_ends_at_its_limit_with_a_note(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(io_figures, "SETTLE_LIMIT_SECONDS", 1.0)
    began = time.monotonic()
    found = io_figures.report(io_figures.begin(), failed=True)
    took = time.monotonic() - began
    assert took >= 1.0
    assert seconds_waited(found) >= 1.0
    assert found is not None
    assert (
        "(at most 1 s per test, 90 s per test process, and within the test's hard limit) before the figures stayed"
        " the same for 11 s, so up to the last second of each backend is missing"
    ) in found
    assert io_figures._waited[0] >= 1.0


def test_the_wait_ends_within_the_time_left_before_the_hard_limit(
    readings: list[io_figures.Snapshot | None],
) -> None:
    began = time.monotonic()
    found = io_figures.report(io_figures.begin(), failed=True, within=1.0)
    took = time.monotonic() - began
    assert took >= 1.0
    assert seconds_waited(found) >= 1.0
    started = io_figures.begin()
    readings.clear()
    seconds_waited(io_figures.report(started, failed=True, within=-5.0))  # the limit is (nearly) reached already
    assert len(readings) == 1


def test_a_process_that_used_its_budget_waits_no_more(readings: list[io_figures.Snapshot | None]) -> None:
    io_figures._waited[0] = io_figures.WAIT_BUDGET_SECONDS
    started = io_figures.begin()
    readings.clear()
    seconds_waited(io_figures.report(started, failed=True))
    assert len(readings) == 1


def test_a_server_that_stops_answering_during_the_wait_leaves_no_report(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    url = os.environ[io_figures.TEST_POSTGRES]
    monkeypatch.setenv(io_figures.TEST_POSTGRES, url)  # restored also when an assertion fails
    started = io_figures.begin()
    capsys.readouterr()
    timer = threading.Timer(1.0, os.environ.__setitem__, (io_figures.TEST_POSTGRES, UNREACHABLE))
    timer.start()
    found = io_figures.report(started, failed=True)
    timer.join()
    assert found is None
    # one line: the first reading that failed ended the wait
    assert capsys.readouterr().out == "io figures: not read (OperationalError)\n"


def test_a_query_that_does_not_answer_ends_at_its_timeout(
    hub_db: HubDatabase, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    # a lock of a view holds in its database alone, so in the test's own one it stops no other test
    url = make_conninfo(os.environ[io_figures.TEST_POSTGRES], dbname=hub_db.name)
    monkeypatch.setenv(io_figures.TEST_POSTGRES, url)
    with psycopg.connect(url) as locker, monkeypatch.context() as short:
        short.setattr(io_figures, "QUERY_TIMEOUT_MS", 500)
        # the view `snapshot` reads first waits for this lock: the server accepts the connection and does not answer
        locker.execute("LOCK TABLE pg_catalog.pg_stat_wal IN ACCESS EXCLUSIVE MODE")
        began = time.monotonic()
        assert io_figures.snapshot() is None
        took = time.monotonic() - began
        locker.rollback()
    assert took >= 0.5
    assert capsys.readouterr().out == "io figures: not read (QueryCanceled)\n"
    assert io_figures.snapshot() is not None  # the lock is gone: the server answers again


def test_without_a_test_server_there_is_no_report(monkeypatch: pytest.MonkeyPatch) -> None:
    started = io_figures.begin()
    monkeypatch.delenv(io_figures.TEST_POSTGRES)
    assert io_figures.report(started, failed=True) is None
    assert io_figures.report(started) is None


def loaded_conftest(config: pytest.Config) -> Any:
    """The hub's conftest as pytest loaded it, with the stash key of its fixture (the module
    `tests.platform.hub.conftest` is a second copy of the same file)."""
    (found,) = (
        plugin
        for plugin in config.pluginmanager.get_plugins()
        if getattr(plugin, "__file__", None) == hub_conftest.__file__
    )
    return found


def timing_item(request: pytest.FixtureRequest, *marks: pytest.MarkDecorator) -> pytest.Function:
    """An item that never runs, with `marks`: the hooks read the marks of the item they get, and a test that is marked
    `timing` itself is skipped outside a measuring run."""
    found = pytest.Function.from_parent(request.node.parent, name="measured", callobj=lambda: None)
    for mark in marks:
        found.add_marker(mark)
    return found


def measured_item(request: pytest.FixtureRequest) -> Any:
    """An item marked `timing` with a hard limit of 60 s, as the hub's conftest leaves it when its call begins: with the
    end of that limit and the counters at its start."""
    item = timing_item(request, pytest.mark.timing, pytest.mark.timeout(60))
    assert protocol_deadline(item) is not None
    conftest = loaded_conftest(item.config)
    conftest.io_figures_of_a_timing_test.__wrapped__(SimpleNamespace(node=item))
    assert conftest._IO_STARTED in item.stash
    return item


def makereport(item: pytest.Item, when: Literal["setup", "call"], *, fails: bool) -> pytest.TestReport:
    """The report pytest builds for `item` with the hook of the hub's conftest around it."""

    def run() -> None:
        if fails:
            raise AssertionError("over the maximum")

    call = pytest.CallInfo.from_call(run, when)
    report = pytest.TestReport.from_item_and_call(item, call)
    hook = loaded_conftest(item.config).pytest_runtest_makereport(item, call)
    next(hook)
    with pytest.raises(StopIteration):
        hook.send(pluggy.Result.from_call(lambda: report))
    return report


def test_the_hook_waits_for_the_flush_only_after_a_failed_call(
    request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(io_figures, "SETTLE_SECONDS", 0.5)
    item = measured_item(request)
    # counters that stand still, as those of the server do only while no other test writes
    figures = io_figures.snapshot()
    assert figures is not None
    monkeypatch.setattr(io_figures, "snapshot", lambda: figures)
    passed = makereport(item, "call", fails=False)
    assert passed.passed
    assert [name for name, _ in passed.sections] == ["io figures"]
    assert io_figures._waited == [0.0]
    failed = makereport(item, "call", fails=True)
    assert failed.failed
    assert [name for name, _ in failed.sections] == ["io figures"]
    assert failed.sections[0][1].startswith("io figures since the measurement began")
    assert "not flushed" not in failed.sections[0][1]  # unchanged for 0.5 s within the 30 s of the limit
    assert failed.sections[0][1].splitlines()[-1].startswith("  end taken ")
    assert io_figures._waited[0] >= 0.5
    del item.stash[loaded_conftest(item.config)._IO_DEADLINE]  # a run without a hard limit (`--timeout=0`)
    unlimited = makereport(item, "call", fails=True)
    assert unlimited.sections[0][1].startswith("io figures since the measurement began")
    assert "not flushed" not in unlimited.sections[0][1]
    assert makereport(item, "setup", fails=True).sections == []
    del item.stash[loaded_conftest(item.config)._IO_STARTED]
    assert makereport(item, "call", fails=True).sections == []


def test_the_hook_ends_the_wait_before_the_hard_limit_of_the_test(request: pytest.FixtureRequest) -> None:
    item = measured_item(request)
    began = time.monotonic()
    item.stash[loaded_conftest(item.config)._IO_DEADLINE] = time.monotonic() + 1.0
    failed = makereport(item, "call", fails=True)  # no signal of the hard limit, no exception out of the hook
    assert time.monotonic() - began >= 1.0
    seconds_waited(failed.sections[0][1])


def protocol_deadline(item: pytest.Item) -> float | None:
    """The deadline the hub conftest's `pytest_runtest_protocol` keeps for `item` when its protocol starts."""
    hook = loaded_conftest(item.config).pytest_runtest_protocol(item)
    next(hook)
    deadline: float | None = item.stash.get(loaded_conftest(item.config)._IO_DEADLINE, None)
    with pytest.raises(StopIteration):
        next(hook)
    return deadline


def test_the_protocol_keeps_the_hard_limit_of_a_timing_test_less_its_teardown(request: pytest.FixtureRequest) -> None:
    # the margin holds the longest the wait runs past its end - one sleep and one snapshot against a server that does
    # not answer (connection 3 s, three queries of 2 s) - and 10 s of teardown
    margin = loaded_conftest(request.config).IO_TEARDOWN_SECONDS
    assert io_figures.SNAPSHOT_SECONDS == 3 + 3 * 2
    assert margin == io_figures.POLL_SECONDS + io_figures.SNAPSHOT_SECONDS + 10 == 19.5
    began = time.monotonic()
    deadline = protocol_deadline(timing_item(request, pytest.mark.timing, pytest.mark.timeout(60)))
    assert deadline is not None
    assert began + 60 - margin <= deadline <= time.monotonic() + 60 - margin
    unlimited = timing_item(request, pytest.mark.timing, pytest.mark.timeout(0))
    assert protocol_deadline(unlimited) is None  # no hard limit
    assert protocol_deadline(timing_item(request, pytest.mark.timeout(60))) is None  # not a timing test
