"""The current resident memory of the daemon process (05-runner.md section 1.1, 08-monitoring.md sections 3 and 5).

On 2026-12-04 a runner held 5.8 GiB after 2 h 38 min. Every `fork` of such a process and every full collection of its
garbage stopped the event loop for 1.5 to 2.2 s; operations of sessions stayed pending for a quarter of an hour. The
only figure of the memory before was the peak that `loop-watch` reads with `getrusage` for its growth alert
(`memory_growing`, 256 MiB within 30 s): a slower growth never raised it, and a peak never falls.

`resident_bytes()` reads what the process holds now, without a `fork`, a subprocess or the event loop:

- Linux: the second field of `/proc/self/statm` (resident pages) times the page size;
- macOS: `pti_resident_size` of `proc_pidinfo(PROC_PIDTASKINFO)` (libproc, `threads.task_info`, the call that counts
  the threads);
- None where neither answers (the value is then left out, never reported as 0).

The metrics task exports it as `agent_runner_process_resident_bytes` (alert `agent-runner-memory-high`), and the
daemon's check of itself ends the process for a restart when it stays above `selfcheck.check.RESTART_RESIDENT_BYTES`
(reason `memory`).
"""

from __future__ import annotations

import os
from collections.abc import Callable
from typing import Any

from agent_runner import threads

STATM = "/proc/self/statm"


def statm_bytes(path: str = STATM, page_size: Callable[[], int] = lambda: os.sysconf("SC_PAGE_SIZE")) -> int | None:
    """The resident bytes of `/proc/self/statm`; None where the file is missing or unreadable."""
    try:
        with open(path, encoding="ascii") as handle:
            fields = handle.read().split()
        return int(fields[1]) * page_size()
    except (OSError, ValueError, IndexError):
        return None


def resident_bytes(
    path: str = STATM,
    library: Callable[[], Any] = threads.system_library,
    page_size: Callable[[], int] = lambda: os.sysconf("SC_PAGE_SIZE"),
) -> int | None:
    """The resident memory of this process now (module docstring)."""
    found = statm_bytes(path, page_size)
    if found is not None:
        return found
    info = threads.task_info(library)
    return None if info is None else int(info.pti_resident_size)
