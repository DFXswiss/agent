"""Threads of the daemon (05-runner.md section 1.1, 08-monitoring.md sections 3 and 5).

On 2026-12-02 the daemon reached macOS's limit of threads per process (`kern.num_taskthreads`, 16 384) two hours
after its start: its thread pool for file work (`bulkio`) kept every thread it ever started and started new ones
although idle ones waited. From then on every new thread failed (`RuntimeError: can't start new thread`) - every
subprocess of asyncio (its child watcher starts a thread per process), so every `limactl` call and every work VM. No
figure of the monitoring showed the count; the first sign was the outage.

- `count()` is the number of threads of this process as the system counts them: the entries of `/proc/self/task`
  on Linux, `pti_threadnum` of `proc_pidinfo(PROC_PIDTASKINFO)` on macOS (libproc, no `fork`, no subprocess - at the
  limit the daemon could start none), else the interpreter's own threads (`threading.active_count`). The metrics
  task exports it as `agent_runner_process_threads` (alert `agent-runner-threads-high`).
- The task `threads-watch` counts every `files.CHECK_S` (the period of `files-watch`) and writes `runner.alert
  threads_high threads=<n> threshold=<ALERT_THREADS>` once when the count passes `ALERT_THREADS` (an eighth of the
  macOS limit: a steady daemon holds a few hundred - the default executor, one waiting thread per running
  subprocess, the `bulkio` threads of the steps that run at once), again only after it fell below `REARM_THREADS`.
- `exhausted(exc)`: the exception (or what caused it) is a failure to start a thread. `failplace.describe` names it
  (`reason=threads_exhausted`) in every `task_failed`, `pass_failed`, `pass_failing` and `step_failed` line, and the
  supervisor writes `runner.alert threads_exhausted task=<name> threads=<n>` on every failure of a task with it
  (`alert_line`): such a failure is never a silent restart loop.
"""

from __future__ import annotations

import asyncio
import ctypes
import ctypes.util
import os
import threading
from collections.abc import Callable
from typing import Any

from agent_runner import files

TASK_DIR = "/proc/self/task"
ALERT_THREADS = 2048
"""The count that raises `threads_high`: an eighth of macOS's 16 384 threads per process, far above a steady daemon."""
REARM_THREADS = 1536
PROC_PIDTASKINFO = 4
EXHAUSTED_TEXT = "can't start new thread"
"""The message of CPython's `RuntimeError` when the system refuses a thread (`threading.Thread.start`)."""


class TaskInfo(ctypes.Structure):
    """`struct proc_taskinfo` of macOS's `<sys/proc_info.h>`."""

    _fields_ = [
        ("pti_virtual_size", ctypes.c_uint64),
        ("pti_resident_size", ctypes.c_uint64),
        ("pti_total_user", ctypes.c_uint64),
        ("pti_total_system", ctypes.c_uint64),
        ("pti_threads_user", ctypes.c_uint64),
        ("pti_threads_system", ctypes.c_uint64),
        ("pti_policy", ctypes.c_int32),
        ("pti_faults", ctypes.c_int32),
        ("pti_pageins", ctypes.c_int32),
        ("pti_cow_faults", ctypes.c_int32),
        ("pti_messages_sent", ctypes.c_int32),
        ("pti_messages_received", ctypes.c_int32),
        ("pti_syscalls_mach", ctypes.c_int32),
        ("pti_syscalls_unix", ctypes.c_int32),
        ("pti_csw", ctypes.c_int32),
        ("pti_threadnum", ctypes.c_int32),
        ("pti_numrunning", ctypes.c_int32),
        ("pti_priority", ctypes.c_int32),
    ]


def system_library() -> Any:
    """The C library of this system (on macOS it carries libproc's `proc_pidinfo`)."""
    return ctypes.CDLL(ctypes.util.find_library("c"))


def task_info(library: Callable[[], Any] = system_library) -> TaskInfo | None:
    """`struct proc_taskinfo` of this process from `proc_pidinfo`; None where the system has no such call or it fails.
    It also carries the process's current resident memory (`resident.resident_bytes`)."""
    try:
        call = library().proc_pidinfo
    except (OSError, AttributeError):  # not macOS: no libproc in the C library
        return None
    # int proc_pidinfo(int pid, int flavor, uint64_t arg, void *buffer, int buffersize)
    call.argtypes = [ctypes.c_int, ctypes.c_int, ctypes.c_uint64, ctypes.c_void_p, ctypes.c_int]
    call.restype = ctypes.c_int
    info = TaskInfo()
    size = call(os.getpid(), PROC_PIDTASKINFO, 0, ctypes.byref(info), ctypes.sizeof(info))
    if size != ctypes.sizeof(info):
        return None
    return info


def libproc_threads(library: Callable[[], Any] = system_library) -> int | None:
    """`pti_threadnum` of this process from `proc_pidinfo`; None where the system has no such call or it fails."""
    info = task_info(library)
    return None if info is None else int(info.pti_threadnum)


def count(task_dir: str = TASK_DIR, library: Callable[[], Any] = system_library) -> int:
    """The threads of this process (module docstring)."""
    try:
        return len(os.listdir(task_dir))
    except OSError:
        pass
    found = libproc_threads(library)
    return threading.active_count() if found is None else found


def exhausted(exc: BaseException) -> bool:
    """True when `exc` (or what caused it) is a failure to start a thread."""
    seen: BaseException | None = exc
    for _ in range(8):
        if seen is None:
            return False
        if isinstance(seen, RuntimeError) and EXHAUSTED_TEXT in str(seen):
            return True
        seen = seen.__cause__ or seen.__context__
    return False


def alert_line(task: str, counted: Callable[[], int] = count) -> str:
    """The alarm of a daemon task that failed for want of a thread, with the count of the process."""
    return f"runner.alert threads_exhausted task={task} threads={counted()}"


class Watch:
    """The alarm above `ALERT_THREADS` (module docstring); `check()` is one look."""

    def __init__(self, log: Any, counted: Callable[[], int] = count) -> None:
        self.log = log
        self.counted = counted
        self.alerted = False

    def check(self) -> None:
        found = self.counted()
        if not self.alerted and found > ALERT_THREADS:
            self.alerted = True
            self.log.write(f"runner.alert threads_high threads={found} threshold={ALERT_THREADS}\n")
            self.log.flush()
        elif self.alerted and found < REARM_THREADS:
            self.alerted = False
            self.log.write(f"runner.threads settled threads={found}\n")
            self.log.flush()


async def watch(context: Any, *, check_s: float = files.CHECK_S, **options: Any) -> None:
    """Look every `check_s` (the period of `files-watch`) until the daemon stops."""
    found = Watch(context.log, **options)
    while not context.stopping.is_set():
        found.check()
        await asyncio.sleep(check_s)


async def run(context: Any) -> None:
    await watch(context)
