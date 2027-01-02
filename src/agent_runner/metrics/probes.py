"""Running the probe commands of the metric sampler (08-monitoring.md section 1; legacy injection style, 07-testing.md
section 1).

Every command has a fixed argv (absolute macOS paths, no shell) and `PROBE_TIMEOUT_S`; `Tools` carries the injected
callables (command runner, file reader, `stat`, the CPU tick counters, the thread offloader).
`probe(tools, argv, parse)` returns the parsed value or None: a missing binary (127), a timeout (124), any other
non-zero exit and a `ProbeError` of the parser all mean "probe failed" and never raise.
"""

from __future__ import annotations

import asyncio
import os
import subprocess
import sys
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, field
from typing import Any

from agent_runner import spawner
from agent_runner.metrics.parsers import ProbeError
from agent_runner.vm.hostload import CpuTicks, cpu_reader

PROBE_TIMEOUT_S = 5.0
SYSCTL = "/usr/sbin/sysctl"
TOP = "/usr/bin/top"
VM_STAT = "/usr/bin/vm_stat"
NETSTAT = "/usr/sbin/netstat"
LSOF = "/usr/sbin/lsof"
PS = "/bin/ps"
NETTOP = "/usr/bin/nettop"

ProbeRun = Callable[[Sequence[str], float], "subprocess.CompletedProcess[str]"]


def run_probe(argv: Sequence[str], timeout: float) -> subprocess.CompletedProcess[str]:
    """Run `argv` (list form) with `timeout` through `agent_runner.spawner` (`posix_spawn`); a missing binary answers
    127, a timeout 124 (the child is killed), a start the spawner refused (its process bound) 126: nothing ran. A byte
    that is no UTF-8 - a process may give itself any name - is replaced and fails nothing."""
    try:
        return spawner.run(
            list(argv), capture_output=True, encoding="utf-8", errors="replace", check=False, timeout=timeout
        )
    except FileNotFoundError:
        return subprocess.CompletedProcess(list(argv), 127, "", f"{argv[0]}: not found")
    except subprocess.TimeoutExpired:
        return subprocess.CompletedProcess(list(argv), 124, "", f"{argv[0]}: timed out")
    except spawner.SpawnRefused as refused:
        return subprocess.CompletedProcess(list(argv), 126, "", f"{argv[0]}: {refused}")


def read_text(path: str) -> str | None:
    try:
        with open(path, encoding="utf-8") as handle:
            return handle.read()
    except (OSError, ValueError):
        return None


@dataclass
class Tools:
    run: ProbeRun = run_probe
    read_text: Callable[[str], str | None] = read_text
    stat: Callable[[str], os.stat_result] = os.stat
    blocking: Callable[..., Awaitable[Any]] = asyncio.to_thread
    statvfs: Callable[[str], os.statvfs_result] = os.statvfs
    """The counters of the file system holding a path (#1865: the device's volumes, on macOS and Linux alike)."""
    is_mount: Callable[[str], bool] = os.path.ismount
    cpu_ticks: Callable[[], CpuTicks | None] = field(default_factory=cpu_reader)
    """The host's CPU tick counters, read in this process (`vm.hostload`); None when they cannot be read."""
    cpus: int = os.cpu_count() or 1
    """The host's logical CPUs: the most its processes can use (`metrics.hostcpu.cores`)."""
    mac: bool = sys.platform == "darwin"
    """The host is a Mac: only there its CPU time is split by process (`metrics.hostcpu`)."""


async def probe[T](
    tools: Tools, argv: Sequence[str], parse: Callable[[str], T], accept: frozenset[int] = frozenset({0})
) -> T | None:
    """`parse(stdout)` when the exit code is in `accept`, else None (also for a `ProbeError`)."""
    result: subprocess.CompletedProcess[str] = await tools.blocking(tools.run, list(argv), PROBE_TIMEOUT_S)
    if result.returncode not in accept:
        return None
    try:
        return parse(result.stdout)
    except ProbeError:
        return None
