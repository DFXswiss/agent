"""The memory a device has left for the browsers of its automatic sign-ins (05-runner.md section 11.3).

No login reads it any more: a login runs in an ordinary work VM, whose queue alone decides about room (rule E-110,
ADR-538 section 2a). Only `login.slots`, which no login uses either, still does; both go with the login container.

- **Linux**: `MemAvailable` of `/proc/meminfo`. The containers of the sign-ins belong to the account of the runner, so a
  memory limit on that account's slice bounds them as well: where it has one, its room counts when it is smaller - the
  limit less what the slice uses, without the file cache the kernel gives back first.
- **macOS**: the installed memory less what the newest `vm_stat` probe names as used (`vm.capacity.fresh_used_mib`).

`low` was the bound of the login container (less than `LAST_MIB` free: no start); nothing calls it since no login starts a
container.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

from agent_runner.vm import capacity
from agent_runner.vm.hostload import PROC_MEMINFO, read_text

MIB = 1024 * 1024
SLICES = Path("/sys/fs/cgroup/user.slice")
LAST_MIB = 512


def _number(text: str | None) -> int | None:
    value = "" if text is None else text.strip()
    return int(value) if value.isdigit() else None


def _field(text: str | None, name: str, separator: str) -> int | None:
    """The number of the line `<name><separator><number>...`."""
    for line in (text or "").splitlines():
        found, _, rest = line.partition(separator)
        if found == name and rest.split():
            return _number(rest.split()[0])
    return None


def slice_room(folder: Path) -> int | None:
    """The bytes the slice may still use, None without a limit or a reading."""
    limit, used = _number(read_text(folder / "memory.max")), _number(read_text(folder / "memory.current"))
    if limit is None or used is None:
        return None
    cache = _field(read_text(folder / "memory.stat"), "inactive_file", " ") or 0
    return max(0, limit - max(0, used - cache))


def linux_mib(meminfo: Path = PROC_MEMINFO, slices: Path = SLICES, uid: int | None = None) -> int | None:
    """The reading of Linux (module docstring)."""
    available = _field(read_text(meminfo), "MemAvailable", ":")
    if available is None:
        return None
    room = slice_room(slices / f"user-{os.getuid() if uid is None else uid}.slice")
    free = available // 1024
    return free if room is None else min(free, room // MIB)


def mac_mib() -> int | None:
    """The reading of macOS (module docstring)."""
    physical = capacity.physical_memory_mib()
    used = capacity.plausible_used_mib(capacity.fresh_used_mib(), physical)
    return None if used is None else physical - used


def available_mib(platform: str = sys.platform) -> int | None:
    """The free memory of the device in MiB, None when it cannot be measured."""
    return mac_mib() if platform == "darwin" else linux_mib()


def low() -> bool:
    """Too little memory for one more browser container (module docstring); an unknown reading refuses nothing."""
    free = available_mib()
    return free is not None and free < LAST_MIB
