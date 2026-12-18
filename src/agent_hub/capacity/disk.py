"""The disk of a work start as the hub judges it (WORK-START, contracts/changes/WORK-DISK.md; ADR-1085 D3).

A work VM of `N` cores gets the disk of its row of the device's class (`agent_hub.vm_size.disk_gib`), and a device of
the class sold never promises more disk than its VM volume holds less the host reserve. The runner measures and
reports three figures in its heartbeat's capacity; the hub alone decides with them (rule E-76):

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
runner before these figures, or a device of a class that is not held to the sum: its own physical check decides, as
before), `YIELD` (only with the ready agent pool's disk),
`LATER` (committed disks hold the room now; it may come free when VMs end) or `NEVER` (larger than the most
the device can give one VM: no wait helps). Nothing here reads the database.
"""

from __future__ import annotations

from typing import Literal

from agent_hub.scheduler.core import Capacity
from agent_hub.vm_size import disk_gib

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


def need_mib(cpus: int, vm_class: str) -> int:
    """The disk of a work VM of `cpus` cores of the class in MiB."""
    return disk_gib(cpus, vm_class) * 1024


def judge(capacity: Capacity, need: int) -> Fit:
    """Whether a device with `capacity` holds the disk `need` (MiB) of one work VM (module docstring)."""
    figures = capacity.optional
    # a clone never has less disk than its base (Lima does not shrink a disk): the runner reserves the larger
    need = max(need, figures.get(BASE, 0))
    if MAX in figures and need > figures[MAX]:
        return NEVER
    if ROOM not in figures:
        return FITS
    room = figures[ROOM] + figures.get(RECLAIM, 0)
    if need <= room:
        return FITS
    return YIELD if need <= room + figures.get(POOL, 0) else LATER
