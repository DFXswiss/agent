"""What a slow statement waited for (`tests/platform/hub/server_waits.py`): the cause of a sample, the parts of a span,
the machine's figures, and the sampler against the real test server. The statements here run on connections of the test
itself, so the statement guard counts none of them."""

from __future__ import annotations

import os
import re
import signal
import threading
import time
import tracemalloc
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import psycopg
import pytest

from tests.platform.hub import server_waits
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.io_figures import TEST_POSTGRES
from tests.platform.hub.server_waits import Machine, Process, Sample, Sampler, Syncs, Watch, cause_of

NOTHING = Machine({}, {})
DISKSTATS = """\
   7       0 loop0 5 0 10 1 5 0 10 1 0 1 1 0 0 0 0 9 9
 253       0 vda 100 0 800 20 {writes} 0 {sectors} {write_ms} 1 30 40 0 0 0 0 {flushes} {flush_ms}
 253       1 vda1 90 0 700 20 9 0 9 9 0 30 40 0 0 0 0 0 0
 252       0 dm-0 90 0 700 20 9 0 9 9 0 30 40 0 0 0 0 0 0
 253      16 vdb 1 0 8 1 1 0 8 1 0 1 1 0 0 0 0 1 1
"""


def test_a_sample_names_the_cause_of_a_wait() -> None:
    writer = {7: Process("IO/WALSync")}
    assert cause_of({}, 1) == ("idle", "client")
    assert cause_of({1: Process("Client/ClientRead")}, 1) == ("Client/ClientRead", "client")
    assert cause_of({1: Process(None)}, 1) == ("none", "cpu")
    assert cause_of({1: Process("IO/DataFileRead")}, 1) == ("IO/DataFileRead", "disk")
    assert cause_of({1: Process("Timeout/PgSleep")}, 1) == ("Timeout/PgSleep", "sleep")
    assert cause_of({1: Process("IPC/ParallelFinish")}, 1) == ("IPC/ParallelFinish", "ipc")
    # the write of the log: whoever writes it holds the lock
    assert cause_of({1: Process("LWLock/WALWrite"), **writer}, 1) == ("LWLock/WALWrite<IO/WALSync", "disk")
    assert cause_of({1: Process("LWLock/WALWrite")}, 1) == ("LWLock/WALWrite", "lock")
    # any other lock inside the server: a process that waits for the disk beside it, marked as not known as the holder
    assert cause_of({1: Process("LWLock/XactBuffer"), **writer}, 1) == (
        "LWLock/XactBuffer~IO/WALSync",
        "lock~disk",
    )
    reader = {7: Process("IO/DataFileRead")}
    assert cause_of({1: Process("LWLock/WALWrite"), **reader}, 1) == (
        "LWLock/WALWrite~IO/DataFileRead",
        "lock~disk",
    )
    # a read of the log says nothing about the lock on its write, and PostgreSQL 17 spells the names anew
    assert cause_of({1: Process("LWLock/WALWrite"), 7: Process("IO/WALRead")}, 1) == (
        "LWLock/WALWrite~IO/WALRead",
        "lock~disk",
    )
    assert cause_of({1: Process("LWLock/WALWrite"), 7: Process("IO/WalSync")}, 1) == (
        "LWLock/WALWrite<IO/WalSync",
        "disk",
    )
    behind = {1: Process("Lock/tuple", (2,)), 2: Process("LWLock/XactBuffer"), **writer}
    assert cause_of(behind, 1) == ("Lock/tuple<LWLock/XactBuffer~IO/WALSync", "lock~disk")
    assert cause_of({1: Process("LWLock/XactBuffer"), 7: Process(None)}, 1) == ("LWLock/XactBuffer", "lock")


def test_a_lock_is_the_disk_only_when_its_holder_waits_for_the_disk() -> None:
    queue = {1: Process("Lock/object", (2,)), 2: Process("Lock/object", (3,))}
    assert cause_of({**queue, 3: Process("IO/WALSync")}, 1) == ("Lock/object<Lock/object<IO/WALSync", "disk")
    assert cause_of({**queue, 3: Process("Client/ClientRead")}, 1) == (
        "Lock/object<Lock/object<Client/ClientRead",
        "lock",
    )
    assert cause_of(queue, 1) == ("Lock/object<Lock/object<idle", "lock")
    assert cause_of({1: Process("Lock/tuple")}, 1) == ("Lock/tuple", "lock")
    circle = {1: Process("Lock/tuple", (2,)), 2: Process("Lock/tuple", (1,))}
    assert cause_of(circle, 1) == ("Lock/tuple<Lock/tuple", "lock")


def _sample(at: float, wait: str | None, wal: int = 0, machine: Machine = NOTHING) -> Sample:
    return Sample(at, {1: Process(wait)}, wal, machine)


def test_the_parts_of_a_statement_add_up_to_its_time() -> None:
    samples = [_sample(0.99, "IO/WALWrite"), _sample(1.02, None), _sample(1.04, "IO/WALSync")]
    samples += [_sample(1.18, "IO/WALSync"), _sample(1.30, None)]
    causes, waits, count, longest = server_waits.parts(samples, 1, 1.0, 1.2)
    assert causes == pytest.approx({"cpu": 0.02, "disk": 0.02 + 0.06 + 0.02, "unsampled": 0.08})
    assert sum(causes.values()) == pytest.approx(0.2)
    assert waits == pytest.approx({"none": 0.02, "IO/WALSync": 0.1})
    assert count == 3
    assert longest == pytest.approx(0.14)
    assert server_waits.parts([], 1, 1.0, 1.5) == ({"unsampled": 0.5}, {}, 0, 0.5)


@pytest.fixture
def still(monkeypatch: pytest.MonkeyPatch) -> Iterator[Sampler]:
    """A sampler whose thread takes no sample."""
    monkeypatch.setattr(Sampler, "_run", lambda self: None)
    sampler = Sampler("")
    yield sampler
    sampler.stop()


def _proc(root: Path, *, io: int, steal: int, **disk: int) -> Machine:
    (root / "pressure").mkdir(exist_ok=True)
    (root / "pressure" / "io").write_text(f"some avg10=0 total={io}\nfull avg10=0 total={io - 1000}\n", "ascii")
    (root / "pressure" / "cpu").write_text("some avg10=0 total=5000\n", "ascii")
    (root / "stat").write_text(f"cpu  1 2 3 4 5 6 7 {steal} 0 0\ncpu0 1 2 3 4 5 6 7 8 0 0\n", "ascii")
    (root / "diskstats").write_text(DISKSTATS.format(**disk), "ascii")
    return server_waits.machine(root)


def test_the_line_names_the_cause_the_log_and_the_disk(still: Sampler, tmp_path: Path) -> None:
    before = _proc(tmp_path, io=1_000_000, steal=0, writes=10, sectors=100, write_ms=5, flushes=3, flush_ms=4)
    after = _proc(tmp_path, io=1_180_000, steal=0, writes=12, sectors=148, write_ms=185, flushes=4, flush_ms=182)
    assert list(after.disks) == ["vda", "vdb"]
    still.syncs.extend([Syncs(0.5, 10, 20.0), Syncs(1.9, 12, 205.5), Syncs(2.3, 13, 206.0)])
    samples = (_sample(0.99, None, 4096, before), *(_sample(1 + n / 50, "IO/WALSync", 7168) for n in range(1, 10)))
    waits = server_waits.Waits(still, 1, 1.0, 1.19, samples, after)
    assert waits.text() == (
        "cause=disk 190ms of 190ms [IO/WALSync=190ms; 9 samples, longest gap 20ms]; wal 3kB syncs=2/185.5ms;"
        " stalls io_some=180ms io_full=180ms cpu_some=0ms steal=0ms;"
        " disk vda writes=2/24kB/180ms flushes=1/178ms in_flight=1"
    )
    unseen = server_waits.Waits(still, 1, 1.0, 1.19, (), after)
    assert unseen.text() == "cause=unsampled 190ms of 190ms [none seen; 0 samples, longest gap 190ms]"
    still.failure = "ValueError"
    assert unseen.text().endswith("longest gap 190ms]; the sampler's last failure: ValueError")
    assert "failure" not in waits.text()  # sampled throughout: an older failure explains nothing
    still.syncs.clear()
    assert still.synced(1.0, 1.1) == "syncs=n/a"
    still.syncs.extend([Syncs(0.5, 10, None), Syncs(1.05, 12, None)])
    assert still.synced(1.0, 1.1) == "syncs=2/n/a"  # a server that does not time its syncs


def test_what_cannot_be_read_of_the_machine_is_left_out(tmp_path: Path) -> None:
    assert server_waits.machine(tmp_path) == NOTHING
    assert server_waits._machine_text(NOTHING, NOTHING) == "stalls n/a"


def test_the_sampler_names_a_lock_and_the_connection_behind_it(hub_db: HubDatabase) -> None:
    """A statement that waits for an advisory lock of a session that does nothing: `lock`, never the disk."""
    with hub_db.admin() as holder, hub_db.admin() as waiter:
        holder.execute("SELECT pg_advisory_lock(1)")
        release = threading.Timer(0.4, holder.execute, ("SELECT pg_advisory_unlock(1)",))
        release.start()
        begun = time.perf_counter()
        waiter.execute("SELECT pg_advisory_lock(1)")
        ended = time.perf_counter()
        release.join()
        found = server_waits.of(waiter, ended - begun, ended)
        assert found is not None
        assert re.match(r"cause=lock \d+ms of \d+ms \[Lock/advisory<idle=", found.text()), found.text()
    assert server_waits.of(waiter, ended - begun, ended) is None  # closed: nothing names its process any more


def test_the_sampler_opens_a_broken_connection_again(monkeypatch: pytest.MonkeyPatch, hub_db: HubDatabase) -> None:
    monkeypatch.setattr(server_waits, "RETRY_SECONDS", 0.05)
    name = f"own_{hub_db.name}"  # the server shows the sessions of every test beside this one
    own = Sampler(psycopg.conninfo.make_conninfo(**{**hub_db.admin_params, "application_name": name}))
    try:
        with hub_db.admin() as admin:
            for _ in range(2):
                deadline = time.monotonic() + 10
                own.samples.clear()
                while not own.samples and time.monotonic() < deadline:
                    time.sleep(0.01)
                assert own.samples
                ended = admin.execute(
                    "SELECT pg_terminate_backend(pid, 5000) FROM pg_stat_activity WHERE application_name = %s", (name,)
                ).fetchall()
                assert ended == [(True,)]
    finally:
        own.stop()
    assert not own.thread.is_alive()


def _sampled(sampler: Sampler, more: int) -> bool:
    """Whether `sampler` takes `more` new samples within ten seconds."""
    sampler.samples.clear()
    deadline = time.monotonic() + 10
    while len(sampler.samples) < more and time.monotonic() < deadline:
        time.sleep(0.01)
    return len(sampler.samples) >= more


def _spied(seen: list[int], real: Callable[..., Any]) -> Callable[..., Any]:
    def spy(*args: Any, **kwargs: Any) -> Any:
        seen.append(threading.get_ident())
        return real(*args, **kwargs)

    return spy


def _slept(connection: psycopg.Connection[Any], watch: Watch) -> str:
    """What `watch` says about a statement of `connection` that sleeps for 0.3 s."""
    begun = time.perf_counter()
    connection.execute("SELECT pg_sleep(0.3)")
    ended = time.perf_counter()
    marked = watch.mark(connection, ended - begun, ended)
    assert marked is not None
    return marked.text()


def test_the_process_of_the_tests_sees_none_of_the_sampler(
    monkeypatch: pytest.MonkeyPatch, hub_db: HubDatabase
) -> None:
    """Tests replace psycopg's methods for the whole process and compare exact counts, and others bound the memory of
    the process: while the sampler looks at the server, neither sees it."""
    seen: list[int] = []
    for owner, name in ((psycopg.Connection, "execute"), (psycopg.Cursor, "execute")):
        monkeypatch.setattr(owner, name, _spied(seen, getattr(owner, name)))
    (watch,) = server_waits._RUNNING
    with hub_db.admin() as admin:
        seen.clear()
        threads = threading.active_count()
        tracemalloc.start()
        try:
            time.sleep(0.5)
            peak = tracemalloc.get_traced_memory()[1]
        finally:
            tracemalloc.stop()
        assert seen == []
        assert threading.active_count() <= threads
        assert peak < 16 * 1024
        assert "server-waits" not in {thread.name for thread in threading.enumerate()}
        assert _slept(admin, watch).startswith("cause=sleep ")  # it looked at the server all the time
        assert seen  # the spy sees the statements of others


def test_a_sampler_that_is_gone_is_named_and_fails_nothing(hub_db: HubDatabase) -> None:
    own = Watch(psycopg.conninfo.make_conninfo(**hub_db.admin_params))
    try:
        with hub_db.admin() as admin:
            assert _slept(admin, own).startswith("cause=sleep ")
            own.process.kill()
            own.process.wait()
            assert _slept(admin, own) == "cause=unsampled [the sampler ended with -9]"
    finally:
        own.stop()


def test_a_sampler_without_an_answer_is_ended(monkeypatch: pytest.MonkeyPatch, hub_db: HubDatabase) -> None:
    own = Watch(psycopg.conninfo.make_conninfo(**hub_db.admin_params))
    monkeypatch.setattr(server_waits, "ANSWER_SECONDS", 0.2)
    try:
        assert own._answer() == ""  # nothing was asked, so nothing comes
        assert own.process.poll() == -9
    finally:
        own.stop()


def test_a_stopped_sampler_holds_no_test(monkeypatch: pytest.MonkeyPatch, hub_db: HubDatabase) -> None:
    """It takes no request any more: once the pipe is full, the next one ends it after the bound."""
    own = Watch(psycopg.conninfo.make_conninfo(**hub_db.admin_params))
    monkeypatch.setattr(server_waits, "ANSWER_SECONDS", 0.3)
    try:
        with hub_db.admin() as admin:
            os.kill(own.process.pid, signal.SIGSTOP)
            begun = time.perf_counter()
            for _ in range(5_000):  # far more than a pipe holds
                marked = own.mark(admin, 0.2, time.perf_counter())
            assert time.perf_counter() - begun < 5
            assert own.process.returncode == -9
            assert marked is not None
            assert marked.text() == "cause=unsampled [the sampler ended with -9]"
    finally:
        own.stop()


def test_half_an_answer_ends_the_sampler(monkeypatch: pytest.MonkeyPatch) -> None:
    half = "import sys, time; print('ready', flush=True); sys.stdin.readline(); print('half', end='', flush=True)"
    monkeypatch.setattr(server_waits, "PROGRAM", f"{half}; time.sleep(60)")
    own = Watch("")
    monkeypatch.setattr(server_waits, "ANSWER_SECONDS", 0.3)
    try:
        assert own.read(1) == "cause=unsampled [the sampler ended with -9]"
    finally:
        own.stop()


@pytest.mark.filterwarnings("ignore:.*use of fork.*:DeprecationWarning")
def test_a_fork_of_the_tests_marks_nothing(hub_db: HubDatabase) -> None:
    """It holds the same pipes: a request of its own would mix with those of the tests' process."""
    (watch,) = server_waits._RUNNING
    with hub_db.admin() as admin:
        child = os.fork()
        if child == 0:
            code = 1
            try:
                code = 0 if watch.mark(admin, 0.2, time.perf_counter()) is None else 2
            finally:
                os._exit(code)  # nothing of the tests' process runs on here, the connection's end least of all
        assert os.waitstatus_to_exitcode(os.waitpid(child, 0)[1]) == 0
        assert _slept(admin, watch).startswith("cause=sleep ")  # the tests' own process still marks


def test_a_stopped_sampler_touches_no_file_that_took_its_numbers(tmp_path: Path, hub_db: HubDatabase) -> None:
    own = Watch(psycopg.conninfo.make_conninfo(**hub_db.admin_params))
    numbers = (own._requests, own._answers)
    with hub_db.admin() as admin:
        marked = own.mark(admin, 0.2, time.perf_counter())
        assert marked is not None
        own.stop()
        other = tmp_path / "other"
        other.write_text("a line of another file\n", "ascii")
        opened = os.open(other, os.O_RDWR)
        try:
            for number in numbers:
                if number != opened:
                    os.dup2(opened, number)
            assert marked.text() == "cause=unsampled [the sampler ended with 0]"
            later = own.mark(admin, 0.2, time.perf_counter())
            assert later is not None
            assert later.text() == "cause=unsampled [the sampler ended with 0]"
        finally:
            for number in {opened, *numbers}:
                os.close(number)
    assert other.read_text("ascii") == "a line of another file\n"


def test_a_statement_dropped_for_later_ones_says_so(hub_db: HubDatabase) -> None:
    own = Watch(psycopg.conninfo.make_conninfo(**hub_db.admin_params))
    try:
        with hub_db.admin() as admin:
            marked = [own.mark(admin, 0.01, time.perf_counter()) for _ in range(server_waits.MARKS + 1)]
        assert marked[0] is not None
        assert marked[0].text() == "cause=unsampled [dropped for 1000 later statements]"
        assert marked[1] is not None
        assert "dropped" not in marked[1].text()
    finally:
        own.stop()


def test_the_syncs_are_read_where_the_version_of_the_server_counts_them() -> None:
    assert "pg_stat_get_wal()" in server_waits.look_at(160_000)
    assert "pg_stat_get_wal()" in server_waits.look_at(170_006)
    assert "pg_stat_get_wal()" not in server_waits.look_at(180_000)
    assert "pg_stat_get_io()" in server_waits.look_at(180_000)


def test_a_server_the_sampler_does_not_look_at_is_not_explained(hub_db: HubDatabase) -> None:
    own = Watch("host=127.0.0.1 port=1 user=nobody")
    try:
        with hub_db.admin() as admin:
            assert _slept(admin, own) == "cause=unsampled [no sample of its server; OperationalError]"
    finally:
        own.stop()
    assert own.process.returncode == 0  # it ends by itself once its pipe is closed


def test_a_sample_that_fails_ends_no_sampler(monkeypatch: pytest.MonkeyPatch, hub_db: HubDatabase) -> None:
    monkeypatch.setattr(server_waits, "RETRY_SECONDS", 0.05)
    own = Sampler(psycopg.conninfo.make_conninfo(**hub_db.admin_params))
    try:
        with monkeypatch.context() as broken:
            broken.setattr(server_waits, "look_at", lambda _version: "SELECT 1")
            deadline = time.monotonic() + 10
            while own.failure is None and time.monotonic() < deadline:
                time.sleep(0.01)
        assert own.failure == "ValueError"
        assert _sampled(own, 2)
    finally:
        own.stop()


def test_without_a_test_server_nothing_is_sampled(monkeypatch: pytest.MonkeyPatch, hub_db: HubDatabase) -> None:
    monkeypatch.setattr(server_waits, "_RUNNING", [])
    monkeypatch.delenv(TEST_POSTGRES)
    server_waits.start()
    assert server_waits._RUNNING == []
    with hub_db.admin() as connection:
        assert server_waits.of(connection, 0.2, time.perf_counter()) is None
    server_waits.stop()
