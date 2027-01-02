"""The room the hub keeps for the guaranteed share of the measuring VMs (ADR-2852 point 12).

The share (`settings.Bounds.guaranteed`) lets a VM go to a device although a CI check or a test run waits
(`agent_hub.measuring.place`), but what waits needs no free share and is tried more often, so it took every room that
came free first. `kept` names the devices whose room the hub holds back from new CI checks and new test VMs, and what
has to stay free there: the free share of the setting and the next measuring VM, with its memory, its CPU and its disk,
so the room counts on whatever binds the device. Everything else starts as before: sessions, work VMs, image builds, and
what runs already stays.

**The bound**, so that no check and no test run is starved:

- only while a VM of a run the hub started itself waits, one of a night or of a renewal;
- at most as many devices as the share has VMs, and at most half of those that count, rounded down: with one device
  alone the turn of `place` stays the only rule;
- a device counts when it hosts a VM of the organization, or when its class and memory can hold the next one beside the
  free share and its disk does now. A start is charged at most `diskroom.START_MIB` of disk whatever its size, so one
  too full for the next VM has hardly room for a check either and is none of the other half. A paused or an offline
  device never counts;
- the devices that host a VM of the organization are the first of them, so the next VM follows without a new wait. There
  only the free share stays free, because the VM leaves its own room;
- the others are those nearest to having the room, as many as the share lacks: by what is scarcest there, the CPU or the
  memory, counted in VMs that have to end, then by the memory;
- on a kept device a check or a test VM still starts while it leaves that room free;
- one that has waited for `WAITED` starts wherever it fits: the hold delays it once by that time at most.

Nothing is stored: every judgement derives the devices from the rows as they are, so the hold ends with its reason.

A start of kind `ci` on a device (`agent_hub.capacity.starts`) is never held back: the measuring VMs and the checks the
hub has placed ask for their own VM by it, and the hub cannot tell them from a check of the device's own controller.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

import psycopg

from agent_hub import vm_size
from agent_hub.capacity import disk, single
from agent_hub.measuring import settings
from agent_hub.scheduler import load, occupancy
from agent_hub.scheduler.core import Candidate, Capacity

Connection = psycopg.Connection[Any]

FEATURE = "ci.measuring"
"""Announced by a runner that hosts the VMs of the measuring runs."""
WAITED = timedelta(minutes=10)
"""How long a check or a test run is held back at most, from its request: below the 15 minutes a runner waits for the VM
of a test run, so that the hold alone never ends one."""
_WAITING = (
    "SELECT s.org_id, t.wg_id, s.free_percent, s.device_vms, s.device_cores, s.total_vms, s.total_cores,"
    " ARRAY(SELECT DISTINCT j.cores FROM hub.measuring_job j JOIN hub.measuring_run r ON r.id = j.run_id"
    " WHERE j.state = 'waiting' AND j.org_id = s.org_id AND r.started_by IS NULL)"
    " FROM hub.measuring_setting s JOIN hub.task t ON t.id = s.task_id ORDER BY s.org_id"
)
"""Every setting with the workgroup of its task and the sizes of the VMs that wait (index `measuring_job_waiting`)."""
_PLACED = (
    "SELECT j.device_id::text, j.org_id, j.cores, j.started_at IS NULL OR j.started_at > d.updated_at"
    " FROM hub.measuring_job j JOIN hub.device d ON d.id = j.device_id WHERE j.state = 'placed'"
)
"""The placed measuring VMs, and whether the device's last report may not show one yet."""


@dataclass(frozen=True)
class Room:
    """What stays free on a kept device of `vm_class`: `memory_mib` of its VM memory budget, and the CPU, the memory and
    the disk of a VM of `cores`; 0 cores where a measuring VM runs, which leaves its own."""

    memory_mib: int
    vm_class: str
    cores: int = 0


@dataclass(frozen=True)
class _Device:
    id: str
    vm_class: str
    capacity: Capacity
    cores: int
    cpu_use_pct: int | None

    def need(self, cores: int) -> int | None:
        """The memory of a VM of `cores`; None where the class has none, or only one that takes the whole device."""
        if vm_size.CLASSES[self.vm_class].size(cores) is None or vm_size.takes_budget(cores, self.vm_class):
            return None
        return vm_size.memory_mib(cores, self.vm_class, self.capacity.vm_memory_budget_mib)

    def share(self, percent: int) -> int:
        """The free share in MiB, rounded up as `place` judges it."""
        return -(-self.capacity.vm_memory_budget_mib * percent // 100)

    def room(self, cores: int, percent: int) -> Room | None:
        """The room of a VM of `cores` beside the free share; None where the device never has it, however empty it is,
        or its disk, as last reported, does not hold the VM now."""
        memory = self.need(cores)
        if memory is None or self.share(percent) + memory > self.capacity.vm_memory_budget_mib:
            return None
        clone = disk.clone_mib(self.capacity, disk.need_mib(cores, self.vm_class))
        if disk.judge(self.capacity, clone) != disk.FITS:
            return None
        return Room(self.share(percent) + memory, self.vm_class, cores)

    def lacks(self, room: Room) -> tuple[int, int]:
        """How far the device is from `room`: the VMs of its size that have to end for the scarcer of CPU and memory, 0
        while both are there, then the memory in MiB. A CPU the device does not report is not judged."""
        need = self.need(room.cores) or 1
        memory = self.capacity.vm_memory_used_mib + room.memory_mib - self.capacity.vm_memory_budget_mib
        memory = max(memory, need - self.capacity.free_ram_mib)
        cpu = 0
        if self.cores > 0 and self.cpu_use_pct is not None:
            cpu = room.cores * 100 - self.cores * max(100 - self.cpu_use_pct, 0)
        return max(-(-memory // need), -(-cpu // (room.cores * 100)), 0), memory


def _devices(connection: Connection, wg_id: UUID, now: datetime, online_seconds: int) -> list[_Device]:
    """The online devices of the platform that serve the workgroup and host measuring VMs."""
    rows = connection.execute(
        # the CPU use of the newest measurement, as `load.candidates` reads it
        "SELECT d.id::text, d.vm_class, d.capacity, (SELECT l.cpu_use_pct FROM hub.device_load l"
        " WHERE l.device_id = d.id AND l.measured_at = d.load_measured_at)"
        + load.ASSIGNED
        + " JOIN hub.device_presence p ON p.device_id = d.id"
        " WHERE a.wg_id = %(wg)s AND a.unassigned_seq IS NULL AND d.kind = 'platform' AND %(feature)s = ANY(d.features)"
        " AND p.disconnected_at IS NULL AND p.last_heartbeat_at > %(after)s AND d.placement_paused_at IS NULL"
        + load.structural_sql(),
        {"wg": wg_id, "feature": FEATURE, "after": load.online_after(now, online_seconds)},
    ).fetchall()
    return [
        _Device(row[0], row[1], Capacity.of(row[2]), occupancy.cores(row[2]), row[3])
        for row in rows
        if row[1] in vm_size.CLASSES
    ]


def _next(cores: Sequence[int], device_cores: int) -> int:
    """The size the room is kept for: the largest one that waits within what one device may give, so that the smaller
    ones fit too; the smallest of the larger ones when no other waits."""
    return max((size for size in cores if size <= device_cores), default=min(cores))


def _chosen(
    devices: Sequence[_Device],
    hosts: Mapping[str, int],
    *,
    need: int,
    percent: int,
    missing: int,
    guaranteed: int,
) -> dict[str, Room]:
    """The kept devices of one organization and the room that stays free on each. `hosts` are the devices with a VM of
    it and the memory of those their report may not show; `need` the cores of the next VM, `missing` how many VMs the
    share lacks, `guaranteed` the VMs of the share."""
    hosting = sorted((device for device in devices if device.id in hosts), key=lambda item: item.id)
    others = [
        (device.lacks(room), device.id, room)
        for device in devices
        if device.id not in hosts and (room := device.room(need, percent)) is not None
    ]
    most = min(guaranteed, (len(hosting) + len(others)) // 2)
    found = {device.id: Room(device.share(percent) + hosts[device.id], device.vm_class) for device in hosting[:most]}
    others.sort(key=lambda item: item[:2])
    for _lacks, ident, room in others[: max(min(missing, most - len(found)), 0)]:
        found[ident] = room
    return found


def kept(
    connection: Connection, now: datetime, online_seconds: int, *, since: datetime | None = None
) -> dict[str, Room]:
    """The devices kept for the guaranteed share now, each with the room that a new check or test VM has to leave free
    there (module docstring); none for one that waits since `since` for longer than `WAITED`. One statement while no
    measuring VM waits, else one more and one per organization whose VMs wait."""
    if since is not None and now - since >= WAITED:
        return {}
    waiting = [row for row in connection.execute(_WAITING).fetchall() if row[-1]]
    if not waiting:
        return {}
    placed = connection.execute(_PLACED).fetchall()
    found: dict[str, Room] = {}
    for org_id, wg_id, percent, *numbers, cores in waiting:
        bounds = settings.Bounds(*numbers)
        need = _next(cores, bounds.device_cores)
        own = [row for row in placed if row[1] == org_id]
        devices = _devices(connection, wg_id, now, online_seconds)
        classes = {device.id: device for device in devices}
        hosts: dict[str, int] = {}
        for ident, _org, size, fresh in own:
            if ident in classes:
                memory = (classes[ident].need(size) or 0) if fresh else 0
                hosts[ident] = hosts.get(ident, 0) + memory
        missing = bounds.guaranteed - len(own)
        if sum(row[2] for row in own) + need > bounds.total_cores:
            missing = 0  # the setting places none now, whatever room there is
        chosen = _chosen(devices, hosts, need=need, percent=percent, missing=missing, guaranteed=bounds.guaranteed)
        for ident, room in chosen.items():
            other = found.get(ident, room)
            most = max(other.memory_mib, room.memory_mib)
            found[ident] = Room(most, room.vm_class, max(other.cores, room.cores))
    return found


def lacks(
    spare: Mapping[str, Room], item: Candidate, cpus: int, need_mib: int, *, held: Sequence[int] = (), booked: int = 0
) -> str:
    """What of the room `spare` (`kept`) keeps on the device `item` a new VM of `cpus` cores and `need_mib` would take,
    `memory`, `cpu` or `disk`; empty when it leaves all of it. It counts beside what the hub promised there: the
    reservations of `item`, the cores `held` of VMs its report does not show, whose memory `need_mib` holds as well,
    and, where the caller read them, the bookings (`agent_hub.capacity.room.covers`). The next measuring VM is judged as
    its placement judges it (`agent_hub.capacity.single.short`)."""
    room = spare.get(item.device_id)
    if room is None:
        return ""
    capacity, reserved = item.capacity, item.reserved
    promised = max(booked, reserved.work_memory_mib) + reserved.unbooked_memory_mib
    if capacity.vm_memory_budget_mib - capacity.vm_memory_used_mib - promised - need_mib < room.memory_mib:
        return "memory"
    return single.short(item, room.vm_class, room.cores, (*held, cpus)).partition(" ")[0] if room.cores else ""
