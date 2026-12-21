"""Host values of the runner device for the hub sample (08-monitoring.md section 1, device column; section 3 last
paragraph: in Prometheus these come from the existing node_exporter, so the textfile does not repeat them).

| Value | Probe |
|---|---|
| CPU (`cpu_ratio`, 1.0 = one core) | `top -l 2 -n 0 -s 1`: busy `(100 - idle) / 100` of sample 2, times `hw.ncpu` |
| memory used / total | `vm_stat` (anonymous - purgeable + wired + compressor, ADR-953) / `hw.memsize` |
| disk used / total | `statvfs` of the volume holding `$LIMA_HOME` (default `~/.lima`): total less available / total |
| network received / transmitted | `netstat -ib` (counters) |
| uptime | now - `kern.boottime` |

The probes run concurrently; each one that fails leaves its values None and clears `ok` (the device probe is then
reported failed), the others are still used.
"""

from __future__ import annotations

import asyncio
import os
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path

from agent_runner.metrics import parsers
from agent_runner.metrics.probes import NETSTAT, SYSCTL, TOP, VM_STAT, Tools, probe

SYSCTL_ARGV = (SYSCTL, "-n", "hw.memsize", "hw.ncpu", "kern.boottime")
TOP_ARGV = (TOP, "-l", "2", "-n", "0", "-s", "1")
VM_STAT_ARGV = (VM_STAT,)
NETSTAT_ARGV = (NETSTAT, "-ib")


def lima_home(env: Mapping[str, str]) -> str:
    """`$LIMA_HOME` of the runner user, else `~/.lima` (Lima's default)."""
    return env.get("LIMA_HOME") or str(Path(env.get("HOME") or os.path.expanduser("~")) / ".lima")


WORK_VOLUME = "/var/agent-workvm"
"""Where the volume of the slot homes hangs (`agent_runner.workvm.accounts.HOME_ROOT`)."""


@dataclass(frozen=True)
class Volume:
    """The counters of one file system, in bytes (`statvfs`)."""

    total_bytes: int
    used_bytes: int
    avail_bytes: int


def volume(tools: Tools, path: str) -> Volume | None:
    """The file system holding `path` (#1865): total, used and what can still be written by a process without root's
    reserve (`f_bavail`); None when it cannot be read. Used is the total less that available space, never the total
    less the free blocks (df's column `Used`, #1909): on APFS the free blocks count one volume, while the available
    space is the whole container's, which the volume shares with the system and other volumes - total less available
    is what really limits the device, so used and free fit together (never below zero). On macOS an APFS volume reports
    its container's size and free space (or its quota), on Linux the file system's own."""
    try:
        found = tools.statvfs(path)
    except OSError:
        return None
    size = found.f_frsize or found.f_bsize
    total, avail = found.f_blocks * size, found.f_bavail * size
    return Volume(total, max(total - avail, 0), avail)


def work_volume(tools: Tools) -> Volume | None:
    """The work VMs' volume when it is mounted (`WORK_VOLUME`), else None."""
    return volume(tools, WORK_VOLUME) if tools.is_mount(WORK_VOLUME) else None


def volume_path(path: str, exists: Callable[[str], bool] = os.path.isdir) -> str:
    """The path whose volume the device's disk is read of (`df -k`): the Lima home, else its nearest existing parent
    (#1865): a device without VMs, or before its first one, has no `~/.lima` yet, and `df` of a missing path failed
    every time (an org laptop of 2026-12-19 had CPU and memory in all 1,439 samples and its disk in none). The parent
    lies on the volume the Lima home is created on; the root `/` at the latest."""
    found = Path(path)
    while not exists(str(found)) and found != found.parent:
        found = found.parent
    return str(found)


@dataclass(frozen=True)
class DeviceValues:
    cpu_ratio: float | None
    mem_used_bytes: int | None
    mem_total_bytes: int | None
    disk_used_bytes: int | None
    disk_total_bytes: int | None
    net_rx_bytes: int | None
    net_tx_bytes: int | None
    uptime_seconds: int | None
    ok: bool
    disk_avail_bytes: int | None = None
    """What can still be written on the volume of the VM storage (`f_bavail`, #1865), beside used and total."""
    work: Volume | None = None
    """The work VMs' volume while it has a limit of its own (a legacy APFS quota: its size is below the container's),
    reported apart and never added to the container's figures; None once it has none or there is none."""


async def sample(tools: Tools, env: Mapping[str, str], wall: float) -> DeviceValues:
    sysctl, idle, used, disk, net, work = await asyncio.gather(
        probe(tools, SYSCTL_ARGV, parsers.parse_sysctl),
        probe(tools, TOP_ARGV, parsers.parse_top_idle),
        probe(tools, VM_STAT_ARGV, parsers.parse_vm_stat),
        tools.blocking(volume, tools, volume_path(lima_home(env))),
        probe(tools, NETSTAT_ARGV, parsers.parse_netstat),
        tools.blocking(work_volume, tools),
    )
    memsize = ncpu = uptime = None
    if sysctl is not None:
        memsize, ncpu, boottime = sysctl
        uptime = max(int(wall) - boottime, 0)
    cpu = None if idle is None or ncpu is None else round((100.0 - idle) / 100.0 * ncpu, 4)
    return DeviceValues(
        cpu_ratio=cpu,
        mem_used_bytes=used,
        mem_total_bytes=memsize,
        disk_used_bytes=None if disk is None else disk.used_bytes,
        disk_total_bytes=None if disk is None else disk.total_bytes,
        disk_avail_bytes=None if disk is None else disk.avail_bytes,
        work=None if disk is None or work is None or work.total_bytes >= disk.total_bytes else work,
        net_rx_bytes=None if net is None else net[0],
        net_tx_bytes=None if net is None else net[1],
        uptime_seconds=uptime,
        ok=None not in (sysctl, idle, used, disk, net),
    )
