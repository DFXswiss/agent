"""The memory the daemon process costs its device now (05-runner.md section 1.1, 08-monitoring.md sections 3 and 5).

On 2026-12-04 a runner held 5.8 GiB after 2 h 38 min. Every `fork` of such a process and every full collection of its
garbage stopped the event loop for 1.5 to 2.2 s; operations of sessions stayed pending for a quarter of an hour. The
only figure of the memory before was the peak that `loop-watch` reads with `getrusage` for its growth alert
(`memory_growing`, 256 MiB within 30 s): a slower growth never raised it, and a peak never falls.

`memory_bytes()` reads what the process holds now, without a `fork`, a subprocess or the event loop:

- macOS: the physical footprint, `ri_phys_footprint` of `proc_pid_rusage(RUSAGE_INFO_V0)` (libproc, the call of the
  C library `threads.system_library` loads): what the process really costs, compressed memory included - the resident
  size leaves that out and falls under memory pressure while the process does not shrink (the same reason the VMs
  are measured by their footprint, `metrics.vm`);
- Linux: the resident pages of `/proc/self/statm` times the page size (Linux has no footprint; the resident size is
  what it costs there);
- None where neither answers (the value is then left out, never reported as 0).

The metrics task exports it as `agent_runner_process_memory_bytes` (alert `agent-runner-memory-high`), and the daemon's
check of itself ends the process for a restart when it stays above `selfcheck.check.RESTART_MEMORY_BYTES` (reason
`memory`).
"""

from __future__ import annotations

import ctypes
import os
from collections.abc import Callable
from typing import Any

from agent_runner import threads

STATM = "/proc/self/statm"
RUSAGE_INFO_V0 = 0


class RusageInfo(ctypes.Structure):
    """`struct rusage_info_v0` of macOS's `<sys/resource.h>`."""

    _fields_ = [
        ("ri_uuid", ctypes.c_uint8 * 16),
        ("ri_user_time", ctypes.c_uint64),
        ("ri_system_time", ctypes.c_uint64),
        ("ri_pkg_idle_wkups", ctypes.c_uint64),
        ("ri_interrupt_wkups", ctypes.c_uint64),
        ("ri_pageins", ctypes.c_uint64),
        ("ri_wired_size", ctypes.c_uint64),
        ("ri_resident_size", ctypes.c_uint64),
        ("ri_phys_footprint", ctypes.c_uint64),
        ("ri_proc_start_abstime", ctypes.c_uint64),
        ("ri_proc_exit_abstime", ctypes.c_uint64),
    ]


def footprint_bytes(library: Callable[[], Any] = threads.system_library) -> int | None:
    """The physical footprint of this process from `proc_pid_rusage`; None where the system has no such call or it
    fails."""
    try:
        call = library().proc_pid_rusage
    except (OSError, AttributeError):  # not macOS: no libproc in the C library
        return None
    # int proc_pid_rusage(int pid, int flavor, rusage_info_t *buffer)
    call.argtypes = [ctypes.c_int, ctypes.c_int, ctypes.c_void_p]
    call.restype = ctypes.c_int
    info = RusageInfo()
    if call(os.getpid(), RUSAGE_INFO_V0, ctypes.byref(info)) != 0:
        return None
    return int(info.ri_phys_footprint)


def statm_bytes(path: str = STATM, page_size: Callable[[], int] = lambda: os.sysconf("SC_PAGE_SIZE")) -> int | None:
    """The resident bytes of `/proc/self/statm`; None where the file is missing or unreadable."""
    try:
        with open(path, encoding="ascii") as handle:
            fields = handle.read().split()
        return int(fields[1]) * page_size()
    except (OSError, ValueError, IndexError):
        return None


def memory_bytes(
    library: Callable[[], Any] = threads.system_library,
    path: str = STATM,
    page_size: Callable[[], int] = lambda: os.sysconf("SC_PAGE_SIZE"),
) -> int | None:
    """The memory this process costs its device now (module docstring). `/proc` first: only a system without it
    (macOS) loads the C library, whose lookup on Linux would start `ldconfig` in a subprocess."""
    found = statm_bytes(path, page_size)
    return footprint_bytes(library) if found is None else found
