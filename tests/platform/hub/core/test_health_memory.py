"""The job `health.memory_release` (`agent_hub.health.memory`, task 01a28f8b): the hub gives the memory its threads
freed back to the system, measures each pass and writes its line `hub.memory`; the resident memory of a process
whose threads built and freed large transient data comes back near its base."""

from __future__ import annotations

import json
import logging
import os
import subprocess
import sys
import textwrap
from collections.abc import Callable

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
    # one pass stays far below a request's budget of 100 ms (ADR-1191): a thread waits at most for one arena's trim
    assert found["seconds"] < 0.1, found
