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


def unmeasured(figures: Mapping[str, int], placed: Iterable[tuple[int, datetime]]) -> list[int]:
    """Of the VMs `placed` on a device, each `(cores, time of its placement)`, the cores of those the device's
    measurement does not hold: placed after its time less `diskroom.SKEW`, as the disk reservations count
    (`diskroom.RESERVED_SQL`). All of them for a device that does not say when it measured."""
    measured_s = figures.get(diskroom.MEASURED_AT)
    if measured_s is None:
        return [cores for cores, _at in placed]
    since = datetime.fromtimestamp(measured_s, UTC) - diskroom.SKEW
    return [cores for cores, at in placed if at > since]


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

    def clone(cores: int) -> int:
        return disk.clone_mib(candidate.capacity, disk.need_mib(cores, vm_class))

    promised = sum(disk.start_mib(clone(cores)) for cores in held)
    reserved = replace(candidate.reserved, work_mib=candidate.reserved.work_mib + promised)
    return "" if disk.judge(candidate.capacity, clone(cpus), reserved=reserved) == disk.FITS else "disk"
