"""The disk of a work start as the hub judges it (WORK-START, contracts/changes/WORK-DISK.md; KONZEPT E-84 point 1,
ADR-2928).

A work VM of `N` cores gets the disk of its row of the device's class (`agent_hub.vm_size.disk_gib`). The runner
measures and reports, the hub alone decides (rule E-76), by the one rule of every device
(`agent_hub.scheduler.diskroom`): the measured free space of every volume the VM lands on, less its reserve and what the
hub promised since, holds what a VM takes at its start (`start_mib`). Beside the measured figures of DISK-MEASURED.md
the judgement reads:

- `workvm_disk_base_mib`: the disk of the current work image's clone base; no clone gets less, so the need of a size is
  at least that (`judge`);
- `workvm_disk_max_mib`: the largest disk one work VM can ever get there.

A runner before DISK-MEASURED.md is judged by its former figures: `workvm_disk_room_mib` (the disk a new work VM may
still be promised), `workvm_disk_reclaim_mib` (what a start takes back by itself: the warm pool and the stopped work
VMs) and `workvm_disk_pool_mib` (what its ready agent pool VMs would add, given only on the hub's order).

`judge` answers for one device and one need: `FITS` (it fits now, or the device reports no figure: its own physical
check decides, as before), `YIELD` (only with the ready agent pool's disk of such an older runner), `LATER` (the room is
taken now; it may come free when VMs end or the device gives space back) or `NEVER` (larger than the most the device can
give one VM: no wait helps). Nothing here reads the database.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Literal

from agent_hub.scheduler.core import Capacity
from agent_hub.scheduler.diskroom import (
    BASE,
    CONTAINER_FREE,
    CONTAINER_GROWTH,
    KEYS,
    MAX,
    MEASURED,
    NONE,
    POOL,
    RECLAIM,
    ROOM,
    WORK_FREE,
    WORK_GROWTH,
    Reads,
    Reserved,
    binding_room_mib,
    incomplete,
    reservations,
    start_mib,
    volume_rooms,
)
from agent_hub.vm_size import disk_gib

__all__ = [
    "BASE",
    "CONTAINER_FREE",
    "CONTAINER_GROWTH",
    "FITS",
    "KEYS",
    "LATER",
    "MAX",
    "MEASURED",
    "NEVER",
    "NONE",
    "POOL",
    "RECLAIM",
    "ROOM",
    "WORK_FREE",
    "WORK_GROWTH",
    "YIELD",
    "Fit",
    "Reads",
    "Reserved",
    "binding_room_mib",
    "clone_mib",
    "incomplete",
    "judge",
    "judge_measured",
    "need_mib",
    "never",
    "reservations",
    "start_mib",
    "volume_rooms",
    "weighed_mib",
]

Fit = Literal["fits", "yield", "later", "never"]
FITS: Fit = "fits"
YIELD: Fit = "yield"
"""It fits only once the device's ready agent pool VMs give their disk back (`POOL`, a runner before
DISK-MEASURED.md): the hub grants it with that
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
    whole: bool = False,
) -> Fit | None:
    """`FITS` when the need (MiB, at least the clone base for a work VM) fits every volume it lands on now, else
    `LATER`; `LATER` as well for incomplete figures (`incomplete`). None for a device that reports none of the measured
    figures (`judge` then decides as before). The need is what a VM is charged at its start (`start_mib`), not the size
    it could reach - `whole`: that size all the same, for a VM that fills its disk (the build of an image). Nothing
    counts as given back before the device gave it back and measured it (ADR-2928). Never `NEVER` from these figures
    alone: what ends on a device frees its disk, so only `MAX` can say that a size never fits."""
    if incomplete(figures):
        return LATER
    rooms = volume_rooms(
        figures, work=work, reserved_container_mib=reserved_container_mib, reserved_work_mib=reserved_work_mib
    )
    if rooms is None:
        return None
    if work:  # the work image's clone base never binds a session VM
        need = max(need, figures.get(BASE, 0))
    if not whole:
        need = start_mib(need)
    return FITS if all(need <= room for room in rooms.values()) else LATER


def need_mib(cpus: int, vm_class: str) -> int:
    """The disk of a work VM of `cpus` cores of the class in MiB."""
    return disk_gib(cpus, vm_class) * 1024


def clone_mib(capacity: Capacity, need: int) -> int:
    """The disk in MiB a work VM of the class disk `need` takes on a device with `capacity`: a clone never has less
    disk than the work image's clone base (`BASE`; Lima does not shrink a disk, the runner's `_clone_gib`), so it is
    the larger of both. `judge` admits it and a grant reserves it (`starts.dispatch`, `hub.work_start.disk_mib`), so
    the disk a grant holds before the next measurement is the disk it was admitted on (release review of #1895)."""
    return max(need, capacity.optional.get(BASE, 0))


def weighed_mib(capacity: Capacity, need: int) -> int:
    """The disk in MiB `judge` weighs a work VM of the class disk `need` with on a device with `capacity`: what its
    clone (`clone_mib`) is charged at the start (`start_mib`), or the whole clone where that decides: the device can
    never hold it (`never`), or is judged by the room of a runner before DISK-MEASURED.md. The messages of a wait and
    of its refusal name it (`held.held_back`, `starts.waited`)."""
    clone = clone_mib(capacity, need)
    figures = capacity.optional
    legacy = ROOM in figures and not any(key in figures for key in MEASURED)
    return clone if legacy or never(capacity, need) else start_mib(clone)


def never(capacity: Capacity, need: int) -> bool:
    """Whether the clone (`clone_mib`) of a work VM of the class disk `need` is larger than the most the device gives
    one VM (`MAX`): `judge` answers `NEVER`, whatever is free, once its reservations fit the figures."""
    most = capacity.optional.get(MAX)
    return most is not None and clone_mib(capacity, need) > most


def judge(capacity: Capacity, need: int, *, reserved: Reserved = NONE, whole: bool = False) -> Fit:
    """Whether a device with `capacity` holds the disk `need` (MiB) of one work VM (module docstring); a device that
    reports the measured figures is judged by them (`judge_measured`, DISK-MEASURED.md), less `reserved`: what the hub
    granted on it since they were measured (`reservations`; a session VM's disk in the container alone). `LATER` while
    `reserved` was judged against other figures than `capacity` (`Reserved.measured`: a heartbeat between the reads of
    the figures and of the reservations, with the switch `central_images`), and while `reserved` holds an image build's
    promise (`Reserved.image_mib`) beside a capacity without measured disk figures, so neither the legacy room nor its
    absence admits without that promise: the next judgement reads both again. `whole` as for `judge_measured`; whether
    a size could ever fit (`NEVER`) is always asked for the whole size."""
    figures = capacity.optional
    if not reserved.measured(figures):
        return LATER
    if never(capacity, need):
        return NEVER
    need = clone_mib(capacity, need)
    measured = judge_measured(
        figures,
        need,
        work=True,
        reserved_container_mib=reserved.container_mib,
        reserved_work_mib=reserved.work_mib,
        whole=whole,
    )
    if measured is not None:
        return measured
    if ROOM not in figures:
        return FITS
    room = figures[ROOM] + figures.get(RECLAIM, 0)
    if need <= room:
        return FITS
    return YIELD if need <= room + figures.get(POOL, 0) else LATER
