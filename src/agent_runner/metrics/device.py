"""Host values of the runner device for the hub sample (08-monitoring.md section 1, device column; section 3 last
paragraph: in Prometheus these come from the existing node_exporter, so the textfile does not repeat them).

| Value | Probe |
|---|---|
| CPU (`cpu_ratio`, 1.0 = one core) | busy share of the CPU ticks since the round before (`hostcpu`) times `hw.ncpu` |
| memory used / total | `vm_stat` (anonymous - purgeable + wired + compressor, ADR-953) / `hw.memsize` |
| disk used / total | `statvfs` of the volume holding `$LIMA_HOME` (default `~/.lima`): total less available / total |
| network received / transmitted | `netstat -ib` (counters) |
| uptime | now - `kern.boottime` |

The probes run concurrently; each one that fails leaves its values None and clears `ok` (the device probe is then
reported failed), the others are still used. The CPU has no value in the first round, which is no failure: `ok` asks
only that the tick counters were read.
"""

from __future__ import annotations

import asyncio
import os
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path

from agent_runner.metrics import hostcpu, parsers
from agent_runner.metrics.probes import NETSTAT, SYSCTL, VM_STAT, Tools, probe

SYSCTL_ARGV = (SYSCTL, "-n", "hw.memsize", "hw.ncpu", "kern.boottime")
VM_STAT_ARGV = (VM_STAT,)
NETSTAT_ARGV = (NETSTAT, "-ib")


NO_HOME = "/var/empty/.lima"
"""The Lima home of an environment without `LIMA_HOME` and `HOME`: a path that holds nothing (`lima_home`)."""


def lima_home(env: Mapping[str, str]) -> str:
    """`$LIMA_HOME` of the runner user, else `$HOME/.lima` (Lima's default). Without both - never the daemon, whose
    LaunchDaemon sets `HOME` - it is `NO_HOME`, where nothing is measured, instead of `~` from the account database:
    that lookup ran in the runner's own process without a time limit (2026-12-22, a directory service that answered no
    lookup for 13 hours on a production runner device)."""
    home = env.get("HOME")
    return env.get("LIMA_HOME") or (str(Path(home) / ".lima") if home else NO_HOME)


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
    """The path whose volume the device's disk is read of (`statvfs`, `volume`): the Lima home, else its nearest
    existing parent (#1865): a device without VMs, or before its first one, has no `~/.lima` yet, and the former `df`
    of a missing path failed every time (an org laptop of 2026-12-19 had CPU and memory in all 1,439 samples and its
    disk in none). The parent lies on the volume the Lima home is created on; the root `/` at the latest."""
    found = Path(path)
    while not exists(str(found)) and found != found.parent:
        found = found.parent
    return str(found)


def device_volume(tools: Tools, home: str) -> Volume | None:
    """The volume of the VM storage of the Lima home `home` (`volume_path`); None at `NO_HOME`, where nothing is
    measured (`lima_home`): its parents would name the root volume, which holds no Lima home of the runner."""
    return None if home == NO_HOME else volume(tools, volume_path(home))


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
    cpu_vm_ratio: float | None = None
    """Cores all VM processes of the host used since the round before (`hostcpu`); None when not measured."""
    cpu_platform_ratio: float | None = None
    """Cores the runner and what it runs beside the VMs used since the round before (`hostcpu`)."""


async def sample(
    tools: Tools, env: Mapping[str, str], wall: float, host: hostcpu.Values = hostcpu.UNREAD
) -> DeviceValues:
    """The values of this round; `host` is the CPU since the round before (`hostcpu.HostCpu.measure`)."""
    sysctl, used, disk, net, work = await asyncio.gather(
        probe(tools, SYSCTL_ARGV, parsers.parse_sysctl),
        probe(tools, VM_STAT_ARGV, parsers.parse_vm_stat),
        tools.blocking(device_volume, tools, lima_home(env)),
        probe(tools, NETSTAT_ARGV, parsers.parse_netstat),
        tools.blocking(work_volume, tools),
    )
    memsize = ncpu = uptime = None
    if sysctl is not None:
        memsize, ncpu, boottime = sysctl
        uptime = max(int(wall) - boottime, 0)
    return DeviceValues(
        cpu_ratio=None if host.busy is None or ncpu is None else round(host.busy * ncpu, 4),
        cpu_vm_ratio=host.vms,
        cpu_platform_ratio=host.platform,
        mem_used_bytes=used,
        mem_total_bytes=memsize,
        disk_used_bytes=None if disk is None else disk.used_bytes,
        disk_total_bytes=None if disk is None else disk.total_bytes,
        disk_avail_bytes=None if disk is None else disk.avail_bytes,
        work=None if disk is None or work is None or work.total_bytes >= disk.total_bytes else work,
        net_rx_bytes=None if net is None else net[0],
        net_tx_bytes=None if net is None else net[1],
        uptime_seconds=uptime,
        ok=host.read and None not in (sysctl, used, disk, net),
    )
