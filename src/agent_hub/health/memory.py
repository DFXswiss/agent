"""The hub gives the memory its requests freed back to the system (task 01a28f8b, `health.memory_release`).

**Why.** The hub serves its requests and jobs on many worker threads (`agent_hub.http.timing.TimedExecutor`: two lanes
of Python's default size). glibc's allocator gives each thread an arena of its own, up to eight per core. A request
that builds a large answer allocates its transient objects in its thread's arena; when they are freed, glibc keeps
the pages in the arena for reuse and gives back only free memory at the top of a heap. A few objects that outlive the
request in between are enough to keep the rest. So the resident memory of the process climbs to its base plus the
largest transient working set its threads ever had together, and stays there: free, but never returned.

Measured off production on a DFX work VM with 4 cores (the hub with the volume data set of KOR-35 and eight threads
of signed device reads, 10 minutes each): without a release the process stayed at 298 MiB, of which glibc held about
100 MiB free (`mallinfo2().fordblks`) while the Python objects in use stayed flat; `malloc_trim(0)` every 30 seconds
brought it back to about 210 MiB after every pass, each pass taking a few milliseconds. With larger answers the
retained part grows with them, and nothing gave it back before the process was killed at its memory limit. The line
`hub.memory` tells the cases apart in production: a resident memory that grows with the memory glibc holds in use is
live data; one that `released_mib` brings down again on every pass is retention. `fordblks` still counts the free
chunks whose pages a pass gave back, so the resident memory, not the free figure, shows the effect.

The guest's two processes do the same for the same reason (`agent_guest.memory.Trimmer`, HOT-55); the hub may not
import the guest's packages (`tests/platform/test_import_boundaries.py`), so it has this module of its own.

**What.** `release` asks glibc to give every free page of every arena back to the system (`malloc_trim(0)`) and
measures it: the resident memory before and after, the memory glibc holds in use and free (`mallinfo2`), and the time
the call took. The job `health.memory_release` runs it every `RELEASE_SECONDS` in a worker thread of the hub and
writes the line `hub.memory`; nothing about a request, a user or a value reaches it. `malloc_trim` runs without the
Python lock (a `ctypes` call releases it), and holds one arena at a time, so a request thread that allocates from the
same arena waits at most that pass. Where the C library is no glibc (macOS, musl), `release` does nothing and answers
None: the job writes nothing.

The release frees no object the hub still uses and changes no limit; what it returns was free already.
"""

from __future__ import annotations

import ctypes
import logging
import os
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Protocol

LOGGER = "agent_hub.memory"
"""The logger of the line `hub.memory`; the served hub writes it at INFO on stderr (`agent_hub.cli.log_config`)."""
LOG = logging.getLogger(LOGGER)
RELEASE_SECONDS = 30.0
"""How often the job gives the free memory back: often enough that a burst of large answers does not stay resident for
long, rarely enough that its passes (a few milliseconds each) cost nothing measurable."""
MIB = 1 << 20


class _MallInfo2(ctypes.Structure):
    """`struct mallinfo2` of glibc 2.33 and later (every field a `size_t`)."""

    _fields_ = [
        (name, ctypes.c_size_t)
        for name in (
            "arena",
            "ordblks",
            "smblks",
            "hblks",
            "hblkhd",
            "usmblks",
            "fsmblks",
            "uordblks",
            "fordblks",
            "keepcost",
        )
    ]


class Allocator(Protocol):
    """What `release` needs of the C library (glibc; a test gives a double)."""

    def trim(self) -> None: ...

    def figures(self) -> tuple[int, int]:
        """The bytes glibc holds in use and free in its arenas (`uordblks`, `fordblks`)."""
        ...


class _Glibc:
    """glibc's `malloc_trim` and `mallinfo2`."""

    def __init__(self, library: Any) -> None:
        self._trim = library.malloc_trim
        self._trim.argtypes = [ctypes.c_size_t]
        self._trim.restype = ctypes.c_int
        self._info = library.mallinfo2
        self._info.argtypes = []
        self._info.restype = _MallInfo2

    def trim(self) -> None:
        self._trim(0)

    def figures(self) -> tuple[int, int]:
        found = self._info()
        return int(found.uordblks), int(found.fordblks)


def glibc(load: Callable[[None], Any] = ctypes.CDLL) -> Allocator | None:
    """The C library of the process (`load(None)`, the symbols the process already has) when it is glibc with
    `malloc_trim` and `mallinfo2`, else None."""
    try:
        library = load(None)
    except OSError:
        return None
    return _Glibc(library) if hasattr(library, "malloc_trim") and hasattr(library, "mallinfo2") else None


STATM = "/proc/self/statm"
"""Linux's sizes of the process in pages; its second field is the resident set."""


def resident_bytes(path: str = STATM) -> int | None:
    """The resident memory of the process (`STATM`), None where there is no such file or it does not read as one."""
    try:
        with open(path, encoding="ascii") as found:
            return int(found.read().split()[1]) * os.sysconf("SC_PAGE_SIZE")
    except (OSError, ValueError, IndexError):
        return None


@dataclass(frozen=True)
class Released:
    """One pass of `release`: the resident memory before and after, what glibc then holds in use and free, the time."""

    resident_before: int | None
    resident_after: int | None
    in_use: int
    free: int
    seconds: float

    @property
    def released(self) -> int | None:
        """The bytes the pass gave back (None without a resident figure)."""
        if self.resident_before is None or self.resident_after is None:
            return None
        return max(0, self.resident_before - self.resident_after)


_ALLOCATOR: list[Allocator | None] = []


def _allocator() -> Allocator | None:
    if not _ALLOCATOR:
        _ALLOCATOR.append(glibc())
    return _ALLOCATOR[0]


def release(
    allocator: Allocator | None = None,
    *,
    resident: Callable[[], int | None] | None = None,
    clock: Callable[[], float] = time.perf_counter,
) -> Released | None:
    """Give every free page of the allocator back to the system and measure it (module docstring); None where the C
    library is no glibc. Without `resident` the process's own figure (`resident_bytes`)."""
    found = allocator if allocator is not None else _allocator()
    if found is None:
        return None
    if resident is None:
        resident = resident_bytes
    before = resident()
    begun = clock()
    found.trim()
    seconds = clock() - begun
    in_use, free = found.figures()
    return Released(before, resident(), in_use, free, seconds)


SMAPS_ROLLUP = "/proc/self/smaps_rollup"
"""Linux's sums of the process's mappings (kB): `Rss` and its `Anonymous` part."""
STATUS = "/proc/self/status"
"""Linux's status of the process; its line `Threads` counts every thread, also those Python did not start."""


def anon_file_bytes(path: str = SMAPS_ROLLUP) -> tuple[int, int] | None:
    """The resident memory of the process split into its anonymous part (glibc's heaps and arenas, Python's own
    small-object arenas, every large allocation glibc maps by itself, the threads' stacks) and the rest (mapped files:
    the interpreter, the libraries); None where the file is missing or does not read as one."""
    found: dict[str, int] = {}
    try:
        with open(path, encoding="ascii") as rollup:
            for line in rollup:
                name, _, rest = line.partition(":")
                if name in ("Rss", "Anonymous"):
                    found[name] = int(rest.split()[0]) * 1024
    except (OSError, ValueError, IndexError):
        return None
    if len(found) != 2:
        return None
    return found["Anonymous"], max(0, found["Rss"] - found["Anonymous"])


def thread_count(path: str = STATUS) -> int | None:
    """The threads of the process (`Threads` of `STATUS`), None where it does not read."""
    try:
        with open(path, encoding="ascii") as status:
            for line in status:
                if line.startswith("Threads:"):
                    return int(line.split()[1])
    except (OSError, ValueError, IndexError):
        return None
    return None


def kept_answers() -> tuple[int, int]:
    """The addresses and bytes the ETag caches of the hub's GitHub clients keep now (`github_app.kept_totals`): the
    holder that grew until the container's limit in production (2026-12-19 to 2026-12-22), bounded since."""
    from agent_hub.pulls.github_app import kept_totals  # noqa: PLC0415 - the reader's client, loaded by its own jobs

    return kept_totals()


def read_windows(context: Any) -> tuple[int, int] | None:
    """The read log's open windows and the ended ones that wait for their repeat rows (`ReadLog.sizes`), None for a
    context without a read log."""
    found = getattr(context, "read_log", None)
    return None if found is None else found.sizes()


def _mib(value: int | None) -> str:
    return "-" if value is None else f"{value / MIB:.1f}"


def release_pass(context: Any) -> bool:
    """One pass of the job `health.memory_release`: `release`, then its line `hub.memory`; False where nothing ran.
    Besides the figures of the release the line names where the resident memory lies (`anon_file_bytes`), the threads
    (`thread_count`), what the ETag caches of the GitHub clients keep (`kept_answers`) and the read log's windows
    (`read_windows`): figures only, read from the process's own files and counters."""
    found = release()
    if found is None:
        return False
    split = anon_file_bytes()
    answers, kept_bytes = kept_answers()
    threads = thread_count()
    windows = read_windows(context)
    LOG.info(
        "hub.memory resident_mib=%s released_mib=%s malloc_in_use_mib=%s malloc_free_mib=%s ms=%.1f anon_mib=%s"
        " file_mib=%s threads=%s etag_answers=%d etag_mib=%s read_windows=%s read_ended=%s",
        _mib(found.resident_after),
        _mib(found.released),
        _mib(found.in_use),
        _mib(found.free),
        found.seconds * 1000,
        _mib(None if split is None else split[0]),
        _mib(None if split is None else split[1]),
        "-" if threads is None else threads,
        answers,
        _mib(kept_bytes),
        "-" if windows is None else windows[0],
        "-" if windows is None else windows[1],
    )
    return True
