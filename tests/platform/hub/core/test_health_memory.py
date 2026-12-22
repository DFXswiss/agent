"""The job `health.memory_release` (`agent_hub.health.memory`, task 01a28f8b): the hub gives the memory its threads
freed back to the system, measures each pass and writes its line `hub.memory`; the resident memory of a process
whose threads built and freed large transient data comes back near its base."""

from __future__ import annotations

import gc
import json
import logging
import os
import subprocess
import sys
import textwrap
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace

import pytest

from agent_hub import cli
from agent_hub.health import jobs as health_jobs
from agent_hub.health import memory
from agent_hub.registry import JOBS, discover

MIB = 1 << 20


class FakeAllocator:
    """A double of glibc: counts the trims and answers fixed figures."""

    def __init__(self, in_use: int = 40 * MIB, free: int = 3 * MIB) -> None:
        self.trims = 0
        self.in_use = in_use
        self.free = free

    def trim(self) -> None:
        self.trims += 1

    def figures(self) -> tuple[int, int]:
        return self.in_use, self.free


def sequence[T](*values: T) -> Callable[[], T]:
    """A function that answers `values` one after the other (the resident memory, the clock)."""
    items = iter(values)
    return lambda: next(items)


@pytest.fixture
def allocator(monkeypatch: pytest.MonkeyPatch) -> FakeAllocator:
    """The process's allocator replaced by the double for the job's own calls."""
    fake = FakeAllocator()
    monkeypatch.setattr(memory, "_ALLOCATOR", [fake])
    return fake


def test_job_is_registered() -> None:
    """The health area's job, discovered by the runner, every 30 s, not `at_start`: a release can never stop a start."""
    assert dict(discover(JOBS))["health"] == health_jobs.JOBS
    found = {job.name: job for job in health_jobs.JOBS}["health.memory_release"]
    assert (found.interval_seconds, found.initial_delay_seconds, found.at_start) == (30.0, 0.0, False)
    assert found.run is memory.release_pass
    assert memory.RELEASE_SECONDS == 30.0


def test_release_trims_once_and_measures_the_pass() -> None:
    """One trim per pass; the resident memory before and after, what the allocator holds, and the pass's time."""
    fake = FakeAllocator(in_use=52 * MIB, free=4 * MIB)
    found = memory.release(fake, resident=sequence(290 * MIB, 205 * MIB), clock=sequence(10.0, 10.004))
    assert fake.trims == 1
    assert found is not None
    assert (found.resident_before, found.resident_after, found.in_use, found.free) == (
        290 * MIB,
        205 * MIB,
        52 * MIB,
        4 * MIB,
    )
    assert found.released == 85 * MIB
    assert found.seconds == pytest.approx(0.004)


def test_release_never_reports_a_negative_release() -> None:
    """Memory another thread took during the pass is no negative release; a missing figure is no release at all."""
    grew = memory.release(FakeAllocator(), resident=sequence(100 * MIB, 101 * MIB), clock=sequence(0.0, 0.001))
    assert grew is not None
    assert grew.released == 0
    unknown = memory.release(FakeAllocator(), resident=sequence(None, None), clock=sequence(0.0, 0.001))
    assert unknown is not None
    assert unknown.released is None


def test_without_glibc_nothing_runs(monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
    """Where the C library is no glibc (macOS, musl) the job does nothing and writes no line."""
    monkeypatch.setattr(memory, "_ALLOCATOR", [None])
    caplog.set_level(logging.INFO, logger="agent_hub.memory")
    assert memory.release() is None
    assert memory.release_pass(None) is False
    assert caplog.records == []


def test_pass_writes_one_line_of_figures(allocator: FakeAllocator, caplog: pytest.LogCaptureFixture) -> None:
    """The line `hub.memory` carries the figures of the pass and nothing else."""
    caplog.set_level(logging.INFO, logger="agent_hub.memory")
    assert memory.release_pass(None) is True
    assert allocator.trims == 1
    [line] = [record.getMessage() for record in caplog.records]
    assert line.startswith("hub.memory resident_mib=")
    for field in ("released_mib=", "malloc_in_use_mib=40.0", "malloc_free_mib=3.0", "ms="):
        assert field in line


def test_the_line_names_where_the_memory_lies(
    allocator: FakeAllocator, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """Task 01a29f27: the line also names the anonymous and the file-backed part of the resident memory, the threads
    and what the ETag caches of the GitHub clients keep, so production tells their growth from glibc's figures."""
    monkeypatch.setattr(memory, "anon_file_bytes", lambda: (700 * MIB, 60 * MIB))
    monkeypatch.setattr(memory, "thread_count", lambda: 41)
    monkeypatch.setattr(memory, "kept_answers", lambda: (4096, 512 * MIB))
    caplog.set_level(logging.INFO, logger="agent_hub.memory")
    assert memory.release_pass(None) is True
    [line] = [record.getMessage() for record in caplog.records]
    assert line.endswith(
        " anon_mib=700.0 file_mib=60.0 threads=41 etag_answers=4096 etag_mib=512.0 read_windows=- read_ended=-"
    )
    monkeypatch.setattr(memory, "anon_file_bytes", lambda: None)
    monkeypatch.setattr(memory, "thread_count", lambda: None)
    caplog.clear()
    read_log = SimpleNamespace(sizes=lambda: (50_000, 12))
    assert memory.release_pass(SimpleNamespace(read_log=read_log)) is True
    [line] = [record.getMessage() for record in caplog.records]
    assert " anon_mib=- file_mib=- threads=- etag_answers=4096 " in line
    assert line.endswith(" read_windows=50000 read_ended=12")


def test_the_split_and_the_threads_read_from_proc(tmp_path: Path) -> None:
    """`smaps_rollup` gives the anonymous part and the rest of `Rss`; `status` its line `Threads`; a missing file, a
    missing line or a field that is no number gives no figure."""
    rollup = tmp_path / "smaps_rollup"
    rollup.write_text(
        "55d0-7ffd ---p 00000000 00:00 0 [rollup]\nRss:  800000 kB\nPss:  790000 kB\nAnonymous:  700000 kB\n",
        encoding="ascii",
    )
    assert memory.anon_file_bytes(str(rollup)) == (700000 * 1024, 100000 * 1024)
    rollup.write_text("Rss:  800000 kB\n", encoding="ascii")
    assert memory.anon_file_bytes(str(rollup)) is None
    rollup.write_text("Rss:  many kB\nAnonymous: 1 kB\n", encoding="ascii")
    assert memory.anon_file_bytes(str(rollup)) is None
    assert memory.anon_file_bytes(str(tmp_path / "missing")) is None
    status = tmp_path / "status"
    status.write_text("Name:\tpython\nThreads:\t23\nVmRSS:\t1 kB\n", encoding="ascii")
    assert memory.thread_count(str(status)) == 23
    status.write_text("Name:\tpython\n", encoding="ascii")
    assert memory.thread_count(str(status)) is None
    status.write_text("Threads:\tmany\n", encoding="ascii")
    assert memory.thread_count(str(status)) is None
    assert memory.thread_count(str(tmp_path / "missing")) is None


def test_the_kept_answers_are_those_of_every_client() -> None:
    """`kept_answers` is the sum of the ETag caches of the process (`github_app.kept_totals`)."""
    from agent_hub.pulls import github_app  # noqa: PLC0415

    cache = github_app.KeptAnswers()
    gc.collect()  # the caches of earlier tests' clients that are gone leave the count now, not between the two reads
    before = memory.kept_answers()
    cache.keep(("/repos/o/r", ()), ('"e"', {"a": 1}, ""), 1000, 10, 10_000)
    assert memory.kept_answers() == (before[0] + 1, before[1] + 1000)


def test_a_pass_without_a_resident_figure_writes_dashes(
    allocator: FakeAllocator, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """Where the process has no resident figure (no `/proc`), the pass still trims and its line names no figure."""
    monkeypatch.setattr(memory, "resident_bytes", lambda: None)
    caplog.set_level(logging.INFO, logger="agent_hub.memory")
    assert memory.release_pass(None) is True
    assert allocator.trims == 1
    [line] = [record.getMessage() for record in caplog.records]
    assert "resident_mib=- released_mib=- " in line


def test_the_first_pass_finds_the_allocator_once(monkeypatch: pytest.MonkeyPatch) -> None:
    """The process's C library is looked up at the first pass and kept for every later one."""
    fake = FakeAllocator()
    looked: list[object] = []

    def found() -> FakeAllocator:
        looked.append(fake)
        return fake

    monkeypatch.setattr(memory, "_ALLOCATOR", [])
    monkeypatch.setattr(memory, "glibc", found)
    assert memory.release(resident=lambda: 0) is not None
    assert memory.release(resident=lambda: 0) is not None
    assert looked == [fake]
    assert fake.trims == 2


def test_no_glibc_without_its_symbols_or_a_library() -> None:
    """A C library without `malloc_trim` or `mallinfo2` (musl, macOS), or one that cannot be loaded, is no glibc."""

    class Musl:
        malloc_trim = None

    def refused(_name: None) -> object:
        raise OSError("no library")

    assert memory.glibc(lambda _name: object()) is None
    assert memory.glibc(lambda _name: Musl()) is None
    assert memory.glibc(refused) is None


@pytest.mark.parametrize("content", [None, "", "12", "12 many 3"])
def test_no_resident_figure_without_a_readable_statm(tmp_path: Path, content: str | None) -> None:
    """A missing file, an empty one, one without a second field and one whose field is no number give no figure."""
    path = tmp_path / "statm"
    if content is not None:
        path.write_text(content, encoding="ascii")
    assert memory.resident_bytes(str(path)) is None


def test_the_resident_figure_is_pages_times_the_page_size(tmp_path: Path) -> None:
    """The second field of `statm` counts pages."""
    path = tmp_path / "statm"
    path.write_text("9000 300 20 1 0 400 0\n", encoding="ascii")
    assert memory.resident_bytes(str(path)) == 300 * os.sysconf("SC_PAGE_SIZE")


def test_the_served_hub_writes_the_line() -> None:
    """The served hub's log configuration writes `hub.memory` at INFO on standard error, like the timing lines: without
    it the line of every pass would be dropped (the root logger answers only WARNING)."""
    settings = cli.log_config()
    assert memory.LOGGER == "agent_hub.memory"
    assert settings["loggers"][memory.LOGGER] == {"handlers": ["default"], "level": "INFO", "propagate": False}
    assert settings["handlers"]["default"]["stream"] == "ext://sys.stderr"


def glibc_process() -> bool:
    return sys.platform.startswith("linux") and os.path.exists("/proc/self/statm") and memory.glibc() is not None


@pytest.mark.skipif(not glibc_process(), reason="glibc's arenas exist only on Linux with glibc")
def test_glibc_binding_reads_the_allocator() -> None:
    """On glibc the binding finds `malloc_trim` and `mallinfo2`, and a real pass measures the process."""
    found = memory.release(memory.glibc())
    assert found is not None
    assert found.resident_after is not None
    assert found.resident_after > 0
    assert found.in_use > 0
    split = memory.anon_file_bytes()
    assert split is not None
    assert split[0] > 0
    assert split[1] > 0
    threads = memory.thread_count()
    assert threads is not None
    assert threads >= 1


RETAINED = textwrap.dedent(
    """
    import gc, json, sys, threading
    from agent_hub.health import memory

    def resident():
        return memory.resident_bytes() >> 20

    base = resident()
    kept, lock = [], threading.Lock()

    def answer():
        # what a request does that builds a large answer: tens of MiB of objects from its thread's arena, freed when
        # it ends, with a few that outlive it (a cache entry, a log window) in between
        for _ in range(3):
            built = [bytes(1500) for _ in range(20000)]
            with lock:
                kept.extend(built[::200])
            del built

    threads = [threading.Thread(target=answer) for _ in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    gc.collect()
    retained = resident()
    found = memory.release(memory.glibc())
    print(json.dumps({"base": base, "retained": retained, "after": resident(), "seconds": found.seconds,
                      "kept_mib": len(kept) * 1500 >> 20}))
    """
)


@pytest.mark.skipif(not glibc_process(), reason="glibc's arenas exist only on Linux with glibc")
def test_freed_memory_of_many_threads_returns_to_the_system() -> None:
    """Regression of task 01a28f8b: eight threads build and free about 90 MiB with a few survivors in between; glibc
    keeps that memory resident (the defect: it stays until the process is killed), and one release brings the process
    back near its base plus what is really kept. Run in a fresh process, so no other test's allocations count."""
    done = subprocess.run(
        [sys.executable, "-c", RETAINED], capture_output=True, text=True, check=True, timeout=120, env=dict(os.environ)
    )
    found = json.loads(done.stdout.strip().splitlines()[-1])
    assert found["kept_mib"] < 5
    # the defect is present in this environment: the freed memory stayed resident before the release
    assert found["retained"] - found["base"] >= 40, found
    # bounded: after one release the process holds its base, the kept objects and the allocator's own overhead
    assert found["after"] - found["base"] <= 30, found
