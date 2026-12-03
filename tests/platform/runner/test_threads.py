"""U-RUN threads (2026-12-02): the daemon counts its own threads, exports them and alarms long before the system's
limit; a failure to start a thread is named wherever a failure is logged."""

from __future__ import annotations

import asyncio
import ctypes
import io
import os
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any

import pytest

from agent_runner import bulkio, threads
from agent_runner.metrics import tasks


class Library:
    """The C library of macOS as far as `libproc_threads` uses it: `proc_pidinfo` fills `struct proc_taskinfo`."""

    def __init__(self, threadnum: int, answer: int | None = None) -> None:
        self.calls: list[tuple[int, int, int, int]] = []

        def proc_pidinfo(pid: int, flavor: int, arg: int, buffer: Any, size: int) -> int:
            self.calls.append((pid, flavor, arg, size))
            buffer._obj.pti_threadnum = threadnum
            return size if answer is None else answer

        self.proc_pidinfo = proc_pidinfo

    def __call__(self) -> Library:
        return self


def test_the_threads_of_the_process_are_counted_as_the_system_counts_them() -> None:
    """Linux: the entries of `/proc/self/task`; macOS (the runner's CI runs there too): `proc_pidinfo` of the real
    libproc. The interpreter's threads are a part of them, a new thread is counted at once, and an ended one is no
    longer counted once the system has removed it (`join` returns a moment before that, review 2 of this change).
    Other threads of the process (an idle `bulkio` thread of an earlier test) may end meanwhile, so no two reads are
    compared exactly."""
    bulkio.shutdown()
    done = threading.Event()
    extra = 50

    if sys.platform == "darwin":
        assert threads.libproc_threads() is not None  # the real libproc answers (the count comes from it)
    else:
        assert threads.libproc_threads() is None  # the C library of Linux has no `proc_pidinfo`
    assert threads.count() >= threading.active_count()
    workers = [threading.Thread(target=done.wait, args=(10,)) for _ in range(extra)]
    for worker in workers:
        worker.start()  # returns once the thread runs
    during = threads.count()
    assert during >= threading.active_count() >= extra
    if sys.platform != "darwin":
        assert {str(worker.native_id) for worker in workers} <= set(os.listdir(threads.TASK_DIR))
    done.set()
    for worker in workers:
        worker.join()
    deadline = time.monotonic() + 10
    after = threads.count()
    while during - after < extra - 8 and time.monotonic() < deadline:  # the system removes ended threads shortly
        time.sleep(0.02)
        after = threads.count()
    assert during - after >= extra - 8  # the fifty are no longer counted


def test_without_proc_the_count_comes_from_libproc(tmp_path: Path) -> None:
    """macOS has no `/proc`: `proc_pidinfo(getpid(), PROC_PIDTASKINFO)` answers with the whole structure."""
    library = Library(threadnum=16365)
    assert threads.count(str(tmp_path / "missing"), library) == 16365
    assert library.calls == [(os.getpid(), threads.PROC_PIDTASKINFO, 0, ctypes.sizeof(threads.TaskInfo))]
    assert ctypes.sizeof(threads.TaskInfo) == 96  # PROC_PIDTASKINFO_SIZE of <sys/proc_info.h>


def test_without_proc_and_libproc_the_interpreter_counts(tmp_path: Path) -> None:
    missing = str(tmp_path / "missing")
    short = Library(threadnum=5, answer=0)  # a refused or short answer is no count
    assert threads.count(missing, short) == threading.active_count()

    def absent() -> Any:
        raise OSError("no such library")

    assert threads.libproc_threads(absent) is None
    assert threads.count(missing, absent) == threading.active_count()


def test_a_failure_to_start_a_thread_is_found_in_the_error_or_its_causes() -> None:
    refused = RuntimeError("can't start new thread")
    assert threads.exhausted(refused)
    assert not threads.exhausted(RuntimeError("cannot schedule new futures after shutdown"))
    assert not threads.exhausted(ValueError("can't start new thread"))
    outer = OSError("the call failed")
    outer.__context__ = refused
    assert threads.exhausted(outer)
    deep: BaseException = RuntimeError("can't start new thread")
    for _ in range(10):
        wrapper = ValueError("layer")
        wrapper.__cause__ = deep
        deep = wrapper
    assert not threads.exhausted(deep)  # deeper than eight links is not searched


REFUSED = """
import resource, threading
from agent_runner import bulkio, threads
pool = bulkio.GrowingPool("refused", idle_s=1.0)
threading.stack_size(1 << 30)  # every new thread asks for a stack of 1 GiB ...
resource.setrlimit(resource.RLIMIT_AS, (512 << 20, resource.RLIM_INFINITY))  # ... which the system refuses
try:
    pool.submit(int, "1")
except RuntimeError as exc:
    print(threads.exhausted(exc), len(pool.threads), pool.idle)
"""


@pytest.mark.skipif(sys.platform != "linux", reason="RLIMIT_AS bounds a thread's stack on Linux only")
def test_a_thread_the_system_refuses_fails_the_pool_submit_and_is_named_exhausted() -> None:
    """A real refusal of the system (no stand-in): the interpreter's own error reaches the caller of the pool's
    `submit` and is recognised as a thread exhaustion."""
    done = subprocess.run([sys.executable, "-c", REFUSED], capture_output=True, text=True, timeout=60, check=True)
    assert done.stdout.split() == ["True", "0", "0"]


def test_the_alert_line_names_the_task_and_the_count() -> None:
    assert threads.alert_line("workvm", lambda: 16384) == "runner.alert threads_exhausted task=workvm threads=16384"
    assert threads.alert_line("workvm").startswith("runner.alert threads_exhausted task=workvm threads=")


def test_the_watch_warns_once_above_the_threshold_and_again_after_falling_below_the_rearm() -> None:
    high, rearm = threads.ALERT_THREADS, threads.REARM_THREADS
    counts = iter([300, high, high + 1, 16000, rearm, rearm - 1, high + 1])
    log = io.StringIO()
    watch = threads.Watch(log, counted=lambda: next(counts))
    for _ in range(7):
        watch.check()
    assert log.getvalue().splitlines() == [
        f"runner.alert threads_high threads={high + 1} threshold={high}",
        f"runner.threads settled threads={rearm - 1}",
        f"runner.alert threads_high threads={high + 1} threshold={high}",
    ]
    assert high <= 16384 // 8  # far below macOS's limit of threads per process


class Context:
    def __init__(self) -> None:
        self.log = io.StringIO()
        self.stopping = asyncio.Event()


def test_the_task_threads_watch_checks_until_the_daemon_stops() -> None:
    context = Context()
    seen: list[int] = []

    def counted() -> int:
        seen.append(1)
        if len(seen) == 2:
            context.stopping.set()
        return 1

    asyncio.run(threads.watch(context, check_s=0.0, counted=counted))
    assert len(seen) == 2
    assert ("threads-watch", threads.run) in [(spec.name, spec.run) for spec in tasks.TASKS]
    context = Context()
    context.stopping.set()
    asyncio.run(threads.run(context))  # stops at once
