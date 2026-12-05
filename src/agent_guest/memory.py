"""Memory of the two guest processes (HOT-55): giving freed heap back to the kernel, and the size of both services.

Both processes are threaded (a thread per connection, per handler, per session watcher). glibc gives each thread
that allocates an arena of its own, up to eight per CPU, and keeps the memory a freed object leaves in its arena:
the resident size of a process therefore stays at the high-water mark of its busiest moment (many sessions, large
model request or hook bodies) long after that moment ended. Two measures keep it near what the process really holds:

* the units set ``MALLOC_ARENA_MAX=2`` (``images/files/etc/systemd/system/agent-guest-*.service``), so freed memory
  of all threads collects in two arenas instead of up to 32;
* ``Trimmer`` calls glibc's ``malloc_trim(0)`` every ``TRIM_SECONDS`` in a thread of its own: it returns the free
  pages of every arena to the kernel. Without glibc (another C library, macOS) it does nothing.

``service_memory(cgroup_root, proc_root)`` measures both services for ``GET /v1/metrics`` (``services``): per unit the
summed ``VmRSS`` and ``Threads`` of the processes in the unit's cgroup (``cgroup.procs``); a unit without a cgroup
(not started, another init system) is left out, a process that ended meanwhile counts nothing.
"""

from __future__ import annotations

import ctypes
import ctypes.util
import sys
import threading
import traceback
from collections.abc import Callable
from typing import Any

TRIM_SECONDS = 60.0
SERVICE_UNITS = {"control": "agent-guest-control.service", "api": "agent-guest-api.service"}
UNIT_SLICE = "system.slice"
MAX_COUNT = 2**53 - 1


def _libc_trim() -> Callable[[], None] | None:
    """``malloc_trim(0)`` of glibc, or None where the C library has none."""
    name = ctypes.util.find_library("c")
    if name is None:
        return None
    try:
        function = ctypes.CDLL(name).malloc_trim
    except (OSError, AttributeError):
        return None
    function.argtypes = [ctypes.c_size_t]
    function.restype = ctypes.c_int

    def trim() -> None:
        function(0)

    return trim


class Trimmer:
    """Calls ``trim`` every ``seconds`` until ``stop()``; started once per process."""

    def __init__(self, trim: Callable[[], None] | None, seconds: float = TRIM_SECONDS) -> None:
        self.trim = trim
        self.seconds = seconds
        self.stopped = threading.Event()
        self.thread: threading.Thread | None = None

    def start(self) -> Trimmer:
        if self.trim is not None and self.thread is None:
            self.thread = threading.Thread(target=self._loop, name="agent-guest-trim", daemon=True)
            self.thread.start()
        return self

    def _loop(self) -> None:
        assert self.trim is not None
        while not self.stopped.wait(self.seconds):
            try:
                self.trim()
            except Exception:
                sys.stderr.write("agent-guest: malloc_trim failed\n")
                traceback.print_exc(file=sys.stderr)
                return

    def stop(self) -> None:
        self.stopped.set()
        if self.thread is not None:
            self.thread.join(5)


def start_trimmer(seconds: float = TRIM_SECONDS) -> Trimmer:
    return Trimmer(_libc_trim(), seconds).start()


def _read(path: str) -> str | None:
    try:
        with open(path, encoding="ascii") as handle:
            return handle.read()
    except (OSError, ValueError):
        return None


def process_memory(proc_root: str, pid: int) -> tuple[int, int] | None:
    """``(rss_bytes, threads)`` of one process from ``/proc/<pid>/status``; None if it is gone or unreadable."""
    text = _read(f"{proc_root}/{pid}/status")
    if text is None:
        return None
    rss = threads = None
    for line in text.splitlines():
        name, _, rest = line.partition(":")
        parts = rest.split()
        if name == "VmRSS" and len(parts) == 2 and parts[0].isdigit() and parts[1] == "kB":
            rss = int(parts[0]) * 1024
        elif name == "Threads" and len(parts) == 1 and parts[0].isdigit():
            threads = int(parts[0])
    if threads is None:
        return None
    # a kernel thread or a zombie has no VmRSS line: it holds no user memory
    return min(rss or 0, MAX_COUNT), min(threads, MAX_COUNT)


def service_memory(cgroup_root: str, proc_root: str) -> dict[str, Any]:
    """``{service: {rss_bytes, threads}}`` of the guest services whose unit cgroup exists (module docstring)."""
    found: dict[str, Any] = {}
    for service, unit in SERVICE_UNITS.items():
        text = _read(f"{cgroup_root}/{UNIT_SLICE}/{unit}/cgroup.procs")
        if text is None:
            continue
        rss = threads = 0
        for line in text.split():
            if not line.isdigit():
                continue
            values = process_memory(proc_root, int(line))
            if values is not None:
                rss, threads = rss + values[0], threads + values[1]
        found[service] = {"rss_bytes": min(rss, MAX_COUNT), "threads": min(threads, MAX_COUNT)}
    return found
