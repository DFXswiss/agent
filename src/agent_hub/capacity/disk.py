"""The disk of a work start as the hub judges it (WORK-START, contracts/changes/WORK-DISK.md; ADR-1085 D3).

A work VM of `N` cores gets the disk of its row of the device's class (`agent_hub.vm_size.disk_gib`); the VM of a CI
check gets the class's `run_disk_gib` whatever its cores, a real cap of its disk (`need_mib`, ADR-1085 addendum of
2026-12-22), and a device of every class never promises more disk than it measured free (ADR-1085 addendum of
2026-12-19: no class exception of M5). The runner measures and
reports five figures in its heartbeat's capacity; the hub alone decides with them (rule E-76):

- `workvm_disk_room_mib`: the disk a new work VM may still be promised now - the VM volume less the host reserve less
  the disks of every VM of the device that is not deleted (also stopped VMs and warm pools), and, where the device
  bounds the work VMs by a quota, at most what that quota leaves;
- `workvm_disk_reclaim_mib`: the part of the promised disk a work start takes back by itself - the ready entries of the
  work VMs' warm pool and the stopped work VMs, which a start short of disk drops first
  (`agent_runner.workvm.manager.WorkVms._drop_one_pooled`, `_drop_one_stopped`, 13-work-vm.md);
- `workvm_disk_base_mib`: the disk of the current work image's clone base; no clone gets less, so the need of a size is
  at least that (`judge`);
- `workvm_disk_pool_mib`: the room the device's ready agent pool VMs would add (unassigned warm VMs of the sessions,
  state `pool`), at most what a work VM quota leaves; the runner gives it only on the hub's order;
- `workvm_disk_max_mib`: the largest disk one work VM can ever get there - the VM volume less the host reserve, at most
  the quota.

`judge` answers for one device and one need: `FITS` (room plus reclaim cover it, or the device reports no figure - a
runner before these figures: its own physical check decides, as before), `YIELD` (only with the ready agent pool's
disk), `LATER` (committed disks hold the room now; it may come free when VMs end) or `NEVER` (larger than the most
the device can give one VM: no wait helps). Nothing here reads the database.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Literal

from agent_hub.scheduler.core import Capacity
from agent_hub.scheduler.diskroom import (
    CONTAINER_FREE,
    CONTAINER_GROWTH,
    HEADROOM_MIB,
    MEASURED,
    NONE,
    VOLUMES,
    WORK_FREE,
    WORK_GROWTH,
    Reserved,
    binding_room_mib,
    incomplete,
    reservations,
    volume_rooms,
)
from agent_hub.vm_size import work_disk_gib

WORK = "work"
"""The purpose of an ordinary work VM (ADR-1836): the disk of its cores."""

__all__ = [
    "BASE",
    "CONTAINER_FREE",
    "CONTAINER_GROWTH",
    "FITS",
    "HEADROOM_MIB",
    "KEYS",
    "LATER",
    "MAX",
    "MEASURED",
    "NEVER",
    "NONE",
    "POOL",
    "RECLAIM",
    "ROOM",
    "VOLUMES",
    "WORK_FREE",
    "WORK_GROWTH",
    "YIELD",
    "Fit",
    "Reserved",
    "binding_room_mib",
    "clone_mib",
    "incomplete",
    "judge",
    "judge_measured",
    "need_mib",
    "reservations",
    "volume_rooms",
]

ROOM = "workvm_disk_room_mib"
RECLAIM = "workvm_disk_reclaim_mib"
POOL = "workvm_disk_pool_mib"
MAX = "workvm_disk_max_mib"
BASE = "workvm_disk_base_mib"
KEYS = (ROOM, RECLAIM, POOL, MAX, BASE)
"""The disk figures of a heartbeat's capacity (contracts/common.json `capacity`)."""
Fit = Literal["fits", "yield", "later", "never"]
FITS: Fit = "fits"
YIELD: Fit = "yield"
"""It fits only once the device's ready agent pool VMs give their disk back (`POOL`): the hub grants it with that
order (`agent_hub.capacity.starts`); never a target of a move, which goes to headroom instead."""
LATER: Fit = "later"
NEVER: Fit = "never"


def judge_measured(
    figures: Mapping[str, int],
    need: int,
    *,
    work: bool,
    reserved_container_mib: int = 0,
    reserved_work_mib: int = 0,
) -> Fit | None:
    """`FITS` when the need (MiB, at least the clone base) fits every volume it lands on now - a work start with what
    it takes back by itself (`RECLAIM`: the ready pool entries and the stopped work VMs, which the runner drops first,
    review 2 of #1855); `YIELD` when it fits every
    one of them only once the device's ready agent pool VMs give back what they hold in the container (`POOL`, the
    hub's order of a `grant_yield`): they lie in the container, never on a legacy work volume, so that volume must hold
    the need without them - a tie of both rooms below the need (10 and 10 GiB, a pool of 15, a need of 15) waits; else
    `LATER`. `LATER` as well for incomplete figures (`incomplete`: a missing growth is never read as 0). None for a
    device that reports none of the measured figures (`judge` then decides as before). Never `NEVER` from these figures
    alone: what ends on a device frees its disk, so only `MAX` can say that a size never fits."""
    if any(key in figures for key in MEASURED) and (CONTAINER_FREE not in figures or incomplete(figures)):
        return LATER
    rooms = volume_rooms(
        figures, work=work, reserved_container_mib=reserved_container_mib, reserved_work_mib=reserved_work_mib
    )
    if rooms is None:
        return None
    if (
        work
    ):  # what the start takes back by itself - a ready pool entry, a stopped work VM - lies on every volume it uses
        reclaim = figures.get(RECLAIM, 0)
        rooms = {volume: room + reclaim for volume, room in rooms.items()}
    if work:  # the work image's clone base never binds a session VM
        need = max(need, figures.get(BASE, 0))
    if all(need <= room for room in rooms.values()):
        return FITS
    after_yield = {**rooms, "container": rooms["container"] + figures.get(POOL, 0)}
    if all(need <= room for room in after_yield.values()):
        return YIELD
    return LATER


def need_mib(cpus: int, vm_class: str, purpose: str = WORK) -> int:
    """The disk of a work VM of `cpus` cores of the class for `purpose` in MiB (`agent_hub.vm_size.work_disk_gib`): the
    VM of a CI check gets the class's `run_disk_gib` whatever its cores, the cap its clone gets on the device (ADR-1085
    addendum of 2026-12-22), every other - also a test run - the disk of its cores, so the hub's need and the runner's
    clone agree."""
    return work_disk_gib(cpus, vm_class, purpose) * 1024


def clone_mib(capacity: Capacity, need: int) -> int:
    """The disk in MiB a work VM of the class disk `need` takes on a device with `capacity`: a clone never has less
    disk than the work image's clone base (`BASE`; Lima does not shrink a disk, the runner's `_clone_gib`), so it is
    the larger of both. `judge` admits it and a grant reserves it (`starts.dispatch`, `hub.work_start.disk_mib`), so
    the disk a grant holds before the next measurement is the disk it was admitted on (release review of #1895)."""
    return max(need, capacity.optional.get(BASE, 0))


def judge(capacity: Capacity, need: int, *, reserved: Reserved = NONE) -> Fit:
    """Whether a device with `capacity` holds the disk `need` (MiB) of one work VM (module docstring); a device that
    reports the measured figures is judged by them (`judge_measured`, DISK-MEASURED.md), less `reserved`: what the hub
    granted on it since they were measured (`reservations`; a session VM's disk in the container alone)."""
    figures = capacity.optional
    need = clone_mib(capacity, need)
    if MAX in figures and need > figures[MAX]:
        return NEVER
    measured = judge_measured(
        figures,
        need,
        work=True,
        reserved_container_mib=reserved.container_mib,
        reserved_work_mib=reserved.work_mib,
    )
    if measured is not None:
        return measured
    if ROOM not in figures:
        return FITS
    room = figures[ROOM] + figures.get(RECLAIM, 0)
    if need <= room:
        return FITS
    return YIELD if need <= room + figures.get(POOL, 0) else LATER
