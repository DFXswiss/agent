"""VM values: host side of every running Lima instance and the guest's `GET /v1/metrics` (08-monitoring.md section 1,
VM column; Spike A `vm-metrics.sh`).

Host side, four commands for all instances together (so the cost does not grow with the number of VMs):

- `lsof -F pn <dir>/disk ...`: the processes holding each instance's disk file; the VZ process is the holder that is
  not the hostagent (`<dir>/ha.pid`). `lsof` exits 1 when one of the files has no holder; its output still counts.
- `ps -o pid=,%cpu=,rss=,etime= -p <VZ and hostagent PIDs>`: `cpu_ratio` = VZ `%cpu` / 100 (1.0 = one core),
  `uptime_seconds` = VZ elapsed time. `ps` exits 1 when one PID is gone; the others still count. On a Mac the sampler
  hands in the round's table of all processes (`agent_runner.metrics.hostcpu`) and this `ps` does not run.
- `top -l 1 -stats pid,mem -pid <VZ PID> -pid <hostagent PID> ...`: `memory_bytes` = physical footprint of the VZ
  process + that of the hostagent (`phys_footprint`, what the VM really costs the device). Not the resident set size:
  the RSS of a VZ process keeps every guest page it touched once and showed a VM of 8 GiB at 15.3 GiB while its
  footprint was 8.2 GiB (`agent_runner.metrics.parsers`). Without a footprint of the VZ process the value is None (never
  the RSS); a missing hostagent footprint counts 0.
- `nettop -P -L 1 -x -J bytes_in,bytes_out`: bytes of the hostagent process (usernet runs inside it) as the VM's
  network counters.

`disk_used_bytes` are the allocated blocks of `<dir>/disk` (`stat`; a clone shares blocks with its golden, which
cannot be separated, Spike A).

Guest: `GET /v1/metrics` over the control socket with a 2 s limit (`GUEST_TIMEOUT_S`); every failure (no token, socket,
timeout, refusal, an answer outside the contract) is None and the VM's probe counts as failed.
"""

from __future__ import annotations

import asyncio
import os
from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from agent_runner.errors import RunnerError
from agent_runner.guestlink.errors import GuestError
from agent_runner.metrics import guestdisk, parsers
from agent_runner.metrics.parsers import GuestMetrics, ProbeError, Process, ProcessStat
from agent_runner.metrics.probes import LSOF, NETTOP, PS, TOP, Tools, probe
from agent_runner.vm.lifecycle import VmManager
from agent_runner.vm.lima import Instance
from agent_runner.vm.records import VmRow

GUEST_TIMEOUT_S = 2.0
NETTOP_ARGV = (NETTOP, "-P", "-L", "1", "-x", "-J", "bytes_in,bytes_out")
PS_FORMAT = "pid=,%cpu=,rss=,etime="
BLOCK = 512
ANY_EXIT_0_1 = frozenset({0, 1})


@dataclass(frozen=True)
class HostVm:
    vz_pid: int | None
    hostagent_pid: int | None
    cpu_ratio: float | None
    memory_bytes: int | None
    uptime_seconds: int | None
    disk_used_bytes: int | None
    net_rx_bytes: int | None
    net_tx_bytes: int | None
    disk_host_probe: str = guestdisk.HOST_OK
    """The status of the read of `disk_used_bytes` (`guestdisk.HOST_*`)."""


def top_argv(pids: Sequence[int]) -> tuple[str, ...]:
    """`top` in logging mode, one sample, PID and footprint of each of `pids` (each once, ascending)."""
    selected: list[str] = []
    for pid in sorted(set(pids)):
        selected += ["-pid", str(pid)]
    return (TOP, "-l", "1", "-stats", "pid,mem", *selected)


def _pid(text: str | None) -> int | None:
    value = (text or "").strip()
    return int(value) if value.isdigit() and int(value) > 0 else None


def _disk(instance: Instance) -> str:
    return os.path.join(instance.dir, "disk")


def _allocated(tools: Tools, path: str) -> tuple[int | None, str]:
    """The allocated blocks of a VM's disk file and the status of the read (`guestdisk.HOST_*`): `no_permission` when
    the file lies where the runner may not look (#1865: a work VM in its slot account's home of mode 0700; its guest's
    figures are read instead, `metrics.workvm.guest_probe`, and the host's stay this gap until the launcher of ADR-2020
    reads them with `fstatat`), `failed` for any other error."""
    try:
        return tools.stat(path).st_blocks * BLOCK, guestdisk.HOST_OK
    except PermissionError:
        return None, guestdisk.HOST_NO_PERMISSION
    except OSError:
        return None, guestdisk.HOST_FAILED


async def host_values(
    tools: Tools, instances: Sequence[Instance], table: Mapping[int, Process] | None = None
) -> dict[str, HostVm]:
    """Host-side values of the `instances`, by Lima name: of a running one every value, of one that does not run only
    its disk file (#1865: a stopped VM keeps its disk, which the device still holds; no process value is made up for
    it). With the round's process `table` (`hostcpu.PS_ARGV`) no `ps` of its own runs."""
    stopped = {
        instance.name: _stopped(await tools.blocking(_allocated, tools, _disk(instance)))
        for instance in instances
        if not instance.running
    }
    running = [instance for instance in instances if instance.running]
    if not running:
        return stopped
    agents = {instance.name: _pid(tools.read_text(os.path.join(instance.dir, "ha.pid"))) for instance in running}
    holders = await probe(tools, (LSOF, "-F", "pn", *(_disk(i) for i in running)), parsers.parse_lsof, ANY_EXIT_0_1)
    vz: dict[str, int | None] = {}
    for instance in running:
        pids = [pid for pid in (holders or {}).get(_disk(instance), []) if pid != agents[instance.name]]
        vz[instance.name] = pids[0] if pids else None
    wanted = [pid for pid in [*vz.values(), *agents.values()] if pid is not None]
    stats: Mapping[int, ProcessStat] = {}
    if table is not None:
        stats = {pid: stat for pid in wanted if pid in table and (stat := table[pid].stat) is not None}
    elif wanted:
        argv = (PS, "-o", PS_FORMAT, "-p", parsers.pids_text(wanted))
        stats = await probe(tools, argv, parsers.parse_ps, ANY_EXIT_0_1) or {}
    footprints = (await probe(tools, top_argv(wanted), parsers.parse_top_mem) if wanted else None) or {}
    traffic = (await probe(tools, NETTOP_ARGV, parsers.parse_nettop) if any(agents.values()) else None) or {}
    found: dict[str, HostVm] = {}
    for instance in running:
        agent, process = agents[instance.name], vz[instance.name]
        own = stats.get(process) if process is not None else None
        footprint = footprints.get(process) if process is not None else None
        helper = footprints.get(agent, 0) if agent is not None else 0
        net = traffic.get(agent) if agent is not None else None
        disk = await tools.blocking(_allocated, tools, _disk(instance))
        found[instance.name] = HostVm(
            vz_pid=process,
            hostagent_pid=agent,
            cpu_ratio=None if own is None else round(own.cpu_percent / 100.0, 4),
            memory_bytes=None if footprint is None else footprint + helper,
            uptime_seconds=None if own is None else own.etime_seconds,
            disk_used_bytes=disk[0],
            disk_host_probe=disk[1],
            net_rx_bytes=None if net is None else net[0],
            net_tx_bytes=None if net is None else net[1],
        )
    return {**stopped, **found}


def _stopped(disk: tuple[int | None, str]) -> HostVm:
    """The host values of a VM that does not run: its disk file alone, with the status of its read."""
    return HostVm(None, None, None, None, None, disk[0], None, None, disk[1])


async def guest_metrics(manager: VmManager, row: VmRow) -> GuestMetrics | None:
    """`GET /v1/metrics` of the VM's guest (2 s), checked against the contract; None on any failure."""
    try:
        client = await manager.env.client(row)
    except (RunnerError, OSError):
        return None
    try:
        data = await asyncio.wait_for(client.metrics(), GUEST_TIMEOUT_S)
        return parsers.parse_guest_metrics(data)
    except (GuestError, TimeoutError, ProbeError):
        return None
    finally:
        await client.aclose()
