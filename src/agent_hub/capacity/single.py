"""Whether a device holds one more VM of a given size now (ADR-2928): the room of a central build
(`agent_hub.centralbuilds.store.ranked_device`) and of a placed CI check (`agent_hub.ciplace.store.eligible`).

The VM fits when its own CPU, RAM and disk fit, each by what the device measured less what the hub promised since; no
number of VMs is asked. The size of the VM is the row of its cores in the device's class (`agent_hub.vm_size`).

`held` are the cores of the VMs of the same kind placed on the device that its measurement does not hold yet
(`unmeasured`): each takes its CPU, its RAM and its disk beside the new one. A VM the measurement holds already is in
the measured figures and counts there alone. A figure a device does not report is not judged and never guessed; without
a measured free RAM the free part of its VM memory budget stands in (`Capacity.free_ram_mib`). Nothing here reads the
database.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import replace
from datetime import UTC, datetime

from agent_hub import vm_size
from agent_hub.capacity import disk
from agent_hub.scheduler import diskroom
from agent_hub.scheduler.core import Candidate

Placed = tuple[int, datetime | None]
"""A VM placed on a device: its cores, and when the device first sampled it running, by the device's own clock; None
while the hub knows of no such sample."""


def unmeasured(figures: Mapping[str, int], placed: Iterable[Placed]) -> list[int]:
    """Of the VMs `placed` on a device the cores of those its measurement does not hold: every VM the device has not
    sampled yet, however long ago it was placed, and a sampled one until a measurement after that sample. Both times
    are the device's own, so no clock is compared with another one. All of them for a device that does not say when it
    measured."""
    measured_s = figures.get(diskroom.MEASURED_AT)
    if measured_s is None:
        return [cores for cores, _seen in placed]
    measured = datetime.fromtimestamp(measured_s, UTC)
    return [cores for cores, seen in placed if seen is None or measured <= seen]


def short(candidate: Candidate, vm_class: str | None, cpus: int, held: Sequence[int] = ()) -> str:
    """What the device `candidate` of `vm_class` lacks for one more VM of `cpus` cores beside `held` (module docstring);
    empty when it fits. `size`: its class offers no VM of these cores."""
    if vm_class is None or vm_class not in vm_size.CLASSES or vm_size.CLASSES[vm_class].size(cpus) is None:
        return "size"
    cpu = candidate.cpu_short(cpus + sum(held))
    if cpu:
        return cpu
    need = sum(vm_size.memory_mib(cores, vm_class) for cores in (cpus, *held))
    free = candidate.capacity.free_ram_mib - candidate.reserved.memory_mib
    if need > free:
        return f"memory need_mib={need} free_mib={free}"
    clones = [disk.clone_mib(candidate.capacity, disk.need_mib(cores, vm_class)) for cores in (cpus, *held)]
    return "" if _disk_fits(candidate, clones[0], clones[1:]) else "disk"


def _disk_fits(candidate: Candidate, need: int, held: Sequence[int]) -> bool:
    """Whether the device holds the disk `need` of the new VM beside the disks `held`, both in MiB. Measured figures are
    judged less every promise, each charged with what a start takes (`disk.judge`). The room of a runner before
    DISK-MEASURED.md (`diskroom.ROOM`) is what it may still promise in whole disks, and `disk.judge` reads it without
    the reservations: the promises that came after the report are taken from it here, once."""
    promised = sum(disk.start_mib(clone) for clone in held)
    reserved = replace(candidate.reserved, work_mib=candidate.reserved.work_mib + promised)
    if disk.judge(candidate.capacity, need, reserved=reserved) != disk.FITS:
        return False
    figures = candidate.capacity.optional
    if diskroom.complete(figures) or diskroom.ROOM not in figures:
        return True
    room = figures[diskroom.ROOM] + figures.get(diskroom.RECLAIM, 0) - candidate.reserved.container_mib
    return need + sum(held) <= room
