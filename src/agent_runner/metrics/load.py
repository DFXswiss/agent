"""What uses the RAM and the cores of the runner device (DEVICE-LOAD; 08-monitoring.md section 1, the device load page).

Two host commands per round, for all processes together:

- `ps -A -o pid=,user=,rss=,%cpu=,comm=` (every account's processes; `ps` shows them without root): each process
  counts in one category:
  - `workvm`: a Virtualization.framework process (`VZ_PROCESS`) of a work VM - of a slot account (`<prefix>wvmNN`,
    ADR-059 addendum 4; its slot is the account's number) or one whose PID the runner found for a work VM's disk,
    also of the warm pool (`workvm.Survey.pool_pids`);
  - `sessionvm`: a VZ process the runner found for a workgroup VM's disk (`vm.host_values`);
  - `lima`: Lima's helpers (`limactl` hostagents and the like, `LIMA_PROCESSES`);
  - `runner`: every other process of the runner's account or of a slot account (daemon, gateway, tools);
  - `system`: everything else (macOS and its services);
  a VZ process of none of the VMs above is `system` too.
- `vm_stat`: `wired` (wired down pages: the kernel and what it pinned), `cache` (file-backed pages: reclaimable file
  cache), `free` (free and speculative pages).

RAM: the categories' resident sizes (`rss`), `wired`, `cache`, `free`, and `unassigned` = the physical RAM minus all of
them (the compressor, shared and purgeable pages; never below 0). Resident sizes count shared pages once per process, so
the split is a close estimate, not an exact ledger. CPU: the categories' `%cpu` / 100 in cores, `unassigned` = the cores
the device uses (`top`) minus their sum (never below 0), `free` = the device's cores minus what it uses.

A VM's host share is what Virtualization.framework holds for it: a guest never gives memory back, so a VM that once
used its RAM keeps it on the host; whether a VM runs short shows only inside it (`memory.py`, `cpu.py`). Without `ps`,
`vm_stat` or the device's used cores (`top`) the load is None (the device sample carries `device_load` null, never
zeros: an unmeasured `unassigned` or `free` would read as measured).
"""

from __future__ import annotations

import asyncio
import os
import re
from collections.abc import Collection, Mapping
from dataclasses import dataclass, field
from typing import Any

from agent_runner.metrics import parsers
from agent_runner.metrics.parsers import ProbeError
from agent_runner.metrics.probes import PS, VM_STAT, Tools, probe

PS_ARGV = (PS, "-A", "-o", "pid=,user=,rss=,%cpu=,comm=")
VM_STAT_ARGV = (VM_STAT,)
VZ_PROCESS = "com.apple.Virtualization.VirtualMachine"
"""The executable of a Virtualization.framework guest (one process per running VM)."""
LIMA_PROCESSES = frozenset({"limactl", "socket_vmnet", "lima-guestagent"})
"""Executables of Lima's host helpers."""
KIB = 1024
MAX_CORES = 4096.0
"""Cores of one category at most (the contract's bound: a larger sum of `%cpu` is no measurement)."""
CATEGORIES = ("workvm", "sessionvm", "lima", "runner", "system")


@dataclass(frozen=True)
class Process:
    pid: int
    user: str
    rss_bytes: int
    cores: float
    name: str


@dataclass(frozen=True)
class Pages:
    """The `vm_stat` pages of the RAM split, in bytes."""

    wired: int
    cache: int
    free: int


@dataclass(frozen=True)
class DeviceLoad:
    """The split of the device's RAM and cores (module docstring) and the host share of every slot's work VM."""

    ram: dict[str, int]
    cpu: dict[str, float]
    slots: dict[int, tuple[int, float]] = field(default_factory=dict)
    """Slot -> (resident bytes, cores) of the work VM's VZ process of that slot account."""

    def document(self) -> dict[str, Any]:
        """`device_load` of the device sample (`contracts/outbox/objects.json#/$defs/device_load`)."""
        return {"ram": dict(self.ram), "cpu": dict(self.cpu)}


def parse_ps(text: str) -> list[Process]:
    """The processes of `PS_ARGV` (the executable may hold spaces; its last path part is the name)."""
    found: list[Process] = []
    for line in text.splitlines():
        parts = line.split(None, 4)
        if not parts:
            continue
        if len(parts) != 5 or not parts[0].isdigit() or not parts[2].isdigit():
            raise ProbeError("ps")
        try:
            cores = float(parts[3]) / 100
        except ValueError:
            raise ProbeError("ps") from None
        if not 0 <= cores < 1e6:
            raise ProbeError("ps")
        name = parts[4].strip().rsplit("/", 1)[-1]
        found.append(Process(int(parts[0]), parts[1], int(parts[2]) * KIB, cores, name))
    return found


def parse_vm_pages(text: str) -> Pages:
    """`wired`, `cache` and `free` bytes of `vm_stat` (module docstring)."""
    pages = parsers.vm_stat_pages(text)
    size = pages.pop("page size")
    try:
        return Pages(
            pages["Pages wired down"] * size,
            pages["File-backed pages"] * size,
            (pages["Pages free"] + pages.get("Pages speculative", 0)) * size,
        )
    except KeyError:
        raise ProbeError("vm_stat") from None


def slot_of(user: str, prefix: str) -> int | None:
    """The slot of a slot account `<prefix>wvmNN` (`workvm.accounts.slot_accounts`), else None."""
    match = re.fullmatch(re.escape(prefix) + r"wvm(\d{2})", user)
    return int(match.group(1)) if match else None


def category(
    process: Process, *, runner_user: str, prefix: str, session_pids: Collection[int], work_pids: Collection[int]
) -> str:
    """The category of one process (module docstring)."""
    slot = slot_of(process.user, prefix)
    if process.name == VZ_PROCESS:
        if slot is not None or process.pid in work_pids:
            return "workvm"
        return "sessionvm" if process.pid in session_pids else "system"
    if process.name in LIMA_PROCESSES:
        return "lima"
    return "runner" if process.user == runner_user or slot is not None else "system"


def split(
    processes: list[Process],
    pages: Pages,
    *,
    memsize: int,
    ncpu: int,
    used_cores: float,
    runner_user: str,
    prefix: str,
    session_pids: Collection[int] = (),
    work_pids: Collection[int] = (),
) -> DeviceLoad:
    """The device load from the parsed probes (module docstring)."""
    ram = dict.fromkeys(CATEGORIES, 0)
    cores = dict.fromkeys(CATEGORIES, 0.0)
    slots: dict[int, tuple[int, float]] = {}
    for process in processes:
        kind = category(process, runner_user=runner_user, prefix=prefix, session_pids=session_pids, work_pids=work_pids)
        ram[kind] += process.rss_bytes
        cores[kind] += process.cores
        slot = slot_of(process.user, prefix)
        if kind == "workvm" and slot is not None:
            held, cpu = slots.get(slot, (0, 0.0))
            slots[slot] = (held + process.rss_bytes, cpu + process.cores)
    counted = sum(ram.values()) + pages.wired + pages.cache + pages.free
    return DeviceLoad(
        ram={
            "total_bytes": memsize,
            "wired_bytes": pages.wired,
            **{f"{name}_bytes": value for name, value in ram.items()},
            "unassigned_bytes": max(memsize - counted, 0),
            "cache_bytes": pages.cache,
            "free_bytes": pages.free,
        },
        cpu={
            name: round(min(value, MAX_CORES), 3)
            for name, value in {
                "cores": float(ncpu),
                **{f"{name}_cores": value for name, value in cores.items()},
                "unassigned_cores": max(used_cores - sum(cores.values()), 0.0),
                "free_cores": max(ncpu - used_cores, 0.0),
            }.items()
        },
        slots=slots,
    )


async def sample(
    tools: Tools,
    *,
    memsize: int | None,
    ncpu: int | None,
    used_cores: float | None,
    prefix: str,
    session_pids: Collection[int] = (),
    work_pids: Collection[int] = (),
    env: Mapping[str, str] | None = None,
) -> DeviceLoad | None:
    """The device load of this round; None when a probe, the device's size or its used cores are missing (module
    docstring)."""
    if memsize is None or ncpu is None or used_cores is None:
        return None
    processes, pages = await asyncio.gather(probe(tools, PS_ARGV, parse_ps), probe(tools, VM_STAT_ARGV, parse_vm_pages))
    if processes is None or pages is None:
        return None
    user = (env or os.environ).get("USER") or ""
    return split(
        processes,
        pages,
        memsize=memsize,
        ncpu=ncpu,
        used_cores=used_cores,
        runner_user=user,
        prefix=prefix,
        session_pids=session_pids,
        work_pids=work_pids,
    )
