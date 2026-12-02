"""How many connections and handlers the API process takes: measured on the VM, no fixed count (HOT-42).

Owner, 2026-12-01: "wir haben genug speicher und rechenkapazität, es gibt keine knappheit, wenn es irgendwo zu
überlastungen kommt dann ist es ein bug". The API process is shared by all sessions of a VM; a fixed number of
handlers (64 until HOT-42) let the reads of the VM's sessions, each waiting up to 33 s for the runner, take every
handler, and a starting agent's `initialize`/`tools/list` waited minutes at a load of 40 %. The bounds that remain
protect the VM's memory and its open files, not a number of calls:

- `connections(memory_mib, open_files)`: one connection per `MIB_PER_CONNECTION` of the VM's memory, at most half its
  open files (each connection holds its socket and, while it waits, one to the control process), at least
  `CONNECTION_FLOOR` (a VM of 8 GiB: 1024 connections, a thread each - a few hundred KiB resident);
- handlers: twice the connections - a connection runs one handler at a time, and a handler whose answer was given up
  (`HANDLER_TIMEOUT`) still ends within the wait of its call;
- model requests (`gateway`): half the handlers.

`raise_open_files()` raises the process's soft limit of open files to its hard limit first (a systemd service starts
with a soft limit of 1024).
"""

from __future__ import annotations

import os
import resource

MIB = 1024 * 1024
MIB_PER_CONNECTION = 8
CONNECTION_FLOOR = 256
"""The least the process takes on a VM of any size (the bound before HOT-42)."""


def memory_mib() -> int:
    """The VM's memory in MiB (0 when the system does not say)."""
    try:
        return int(os.sysconf("SC_PHYS_PAGES") * os.sysconf("SC_PAGE_SIZE") // MIB)
    except (OSError, ValueError):
        return 0


def raise_open_files() -> int:
    """Raise the soft limit of open files to the hard limit; the soft limit in effect afterwards."""
    soft, hard = resource.getrlimit(resource.RLIMIT_NOFILE)
    wanted = hard if hard != resource.RLIM_INFINITY else max(soft, 1 << 20)
    if wanted > soft:
        try:
            resource.setrlimit(resource.RLIMIT_NOFILE, (wanted, hard))
            soft = wanted
        except (OSError, ValueError):
            pass
    return int(soft)


def connections(memory: int, open_files: int) -> int:
    """Connections the API process takes on a VM of `memory` MiB with `open_files` files (module docstring)."""
    return max(CONNECTION_FLOOR, min(memory // MIB_PER_CONNECTION, open_files // 2))


def handlers(connection_count: int) -> int:
    return 2 * connection_count


def model_requests(handler_count: int) -> int:
    return handler_count // 2


def measured() -> int:
    """The connections of this VM (raises the open files limit as a side effect)."""
    return connections(memory_mib(), raise_open_files())
