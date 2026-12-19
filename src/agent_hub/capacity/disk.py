"""The disk of a work start as the hub judges it (WORK-START, contracts/changes/WORK-DISK.md; ADR-1085 D3).

A work VM of `N` cores gets the disk of its row of the device's class (`agent_hub.vm_size.disk_gib`), and a device of
the class sold never promises more disk than its VM volume holds less the host reserve. The runner measures and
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
runner before these figures, or a device of a class that is not held to the sum: its own physical check decides, as
before), `YIELD` (only with the ready agent pool's disk),
`LATER` (committed disks hold the room now; it may come free when VMs end) or `NEVER` (larger than the most
the device can give one VM: no wait helps). Nothing here reads the database.
"""

from __future__ import annotations

from collections.abc import Mapping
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


CONTAINER_FREE = "disk_container_free_mib"
CONTAINER_GROWTH = "disk_container_growth_mib"
WORK_FREE = "disk_work_free_mib"
WORK_GROWTH = "disk_work_growth_mib"
MEASURED = (CONTAINER_FREE, CONTAINER_GROWTH, WORK_FREE, WORK_GROWTH)
"""The measured disk figures of a heartbeat (contracts/changes/DISK-MEASURED.md, `agent_runner.vm.diskfit`): free space
and the growth the disks may still take, per volume; the hub alone computes a room from them (`binding_room_mib`)."""
HEADROOM_MIB = 0
"""Safety headroom the hub keeps on top of what is measured (owner review of 2026-12-19 on #1855): none. The measured
free space already excludes everything the host holds - macOS, images, stores and the written blocks of every VM - so
the former `HOST_DISK_RESERVE_GIB` of 40 GiB, which stood for exactly those, is not subtracted again; a genuinely
additional headroom is a policy of the hub and is set here, never on a device."""


def binding_room_mib(
    figures: Mapping[str, int], *, work: bool, reserved_container_mib: int = 0, reserved_work_mib: int = 0
) -> int | None:
    """The disk a new VM may still be promised on the device, from its measured figures, the hub's own reservations
    not yet in them and `HEADROOM_MIB`; None for a device that reports none of them (a runner before
    DISK-MEASURED.md).

    Per volume: the container's free space less the growth of every disk and every reservation; for a VM on the work
    volume (`work`) while that volume has a limit of its own, also the work volume's free space less only the growth
    and the reservations that land on it - a session disk outside the work volume is charged to the container alone,
    and no volume is credited with what another one would give back. The smaller of them binds."""
    rooms = volume_rooms(
        figures, work=work, reserved_container_mib=reserved_container_mib, reserved_work_mib=reserved_work_mib
    )
    return None if rooms is None else min(rooms.values())


def incomplete(figures: Mapping[str, int]) -> bool:
    """A volume's free space without its growth or the other way round (a runner that broke the contract, or a cut
    heartbeat): such figures are never read with a growth of 0 - no grant is judged on them."""
    return any((free in figures) != (growth in figures) for free, growth in VOLUMES)


VOLUMES = ((CONTAINER_FREE, CONTAINER_GROWTH), (WORK_FREE, WORK_GROWTH))
"""Each volume's free space and its growth, which come together or not at all."""


def volume_rooms(
    figures: Mapping[str, int], *, work: bool, reserved_container_mib: int = 0, reserved_work_mib: int = 0
) -> dict[str, int] | None:
    """The room of every volume a new VM's disk lands on (`binding_room_mib`): `container`, and `work` for a VM on
    the work volume while it has a limit of its own; None without measured figures."""
    if CONTAINER_FREE not in figures or incomplete(figures):
        return None
    rooms = {"container": figures[CONTAINER_FREE] - figures[CONTAINER_GROWTH] - reserved_container_mib - HEADROOM_MIB}
    if work and WORK_FREE in figures:
        rooms["work"] = figures[WORK_FREE] - figures[WORK_GROWTH] - reserved_work_mib - HEADROOM_MIB
    return rooms


def judge_measured(
    figures: Mapping[str, int],
    need: int,
    *,
    work: bool,
    reserved_container_mib: int = 0,
    reserved_work_mib: int = 0,
) -> Fit | None:
    """`FITS` when the need (MiB, at least the clone base) fits every volume it lands on now; `YIELD` when it fits every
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
    need = max(need, figures.get(BASE, 0))
    if all(need <= room for room in rooms.values()):
        return FITS
    after_yield = {**rooms, "container": rooms["container"] + figures.get(POOL, 0)}
    if all(need <= room for room in after_yield.values()):
        return YIELD
    return LATER


def need_mib(cpus: int, vm_class: str) -> int:
    """The disk of a work VM of `cpus` cores of the class in MiB."""
    return disk_gib(cpus, vm_class) * 1024


def judge(capacity: Capacity, need: int, *, reserved_mib: int = 0) -> Fit:
    """Whether a device with `capacity` holds the disk `need` (MiB) of one work VM (module docstring); a device that
    reports the measured figures is judged by them (`judge_measured`, DISK-MEASURED.md), with `reserved_mib` the
    disk the hub granted on it since they were measured."""
    figures = capacity.optional
    # a clone never has less disk than its base (Lima does not shrink a disk): the runner reserves the larger
    need = max(need, figures.get(BASE, 0))
    if MAX in figures and need > figures[MAX]:
        return NEVER
    measured = judge_measured(
        figures, need, work=True, reserved_container_mib=reserved_mib, reserved_work_mib=reserved_mib
    )
    if measured is not None:
        return measured
    if ROOM not in figures:
        return FITS
    room = figures[ROOM] + figures.get(RECLAIM, 0)
    if need <= room:
        return FITS
    return YIELD if need <= room + figures.get(POOL, 0) else LATER
