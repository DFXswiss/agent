"""The room the hub keeps for the guaranteed share of the measuring VMs (ADR-2852 point 12).

The share (`settings.Bounds.guaranteed`) lets a VM go to a device although a CI check or a test run waits
(`agent_hub.measuring.place`), but what waits needs no free share and is tried more often, so it took every room that
came free first. `kept` names the devices whose memory the hub holds back from new CI checks and new test VMs, and how
much has to stay free there: the free share of the setting and the next measuring VM. Everything else starts as before:
sessions, work VMs, image builds, and what runs already stays.

**The bound**, so that no check and no test run is starved:

- only while a VM of a run the hub started itself waits, one of a night or of a renewal;
- at most as many devices as the share has VMs, and at most half of those that could host one, rounded down: with one
  device alone the turn of `place` stays the only rule;
- the devices that host a VM of the organization are the first of them, so the next VM follows without a new wait. There
  only the free share stays free, because the VM leaves its own room;
- the others are those nearest to having the room, as many as the share lacks: first those whose disk holds the next VM
  now, then those with the least memory to come free;
- on a kept device a check or a test VM still starts while it leaves that memory free;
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
from agent_hub.capacity import disk
from agent_hub.measuring import settings
from agent_hub.scheduler import load
from agent_hub.scheduler.core import Capacity
from agent_hub.scheduler.diskroom import Reserved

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
class _Device:
    id: str
    vm_class: str
    capacity: Capacity

    def need(self, cores: int) -> int | None:
        """The memory of a VM of `cores`; None where the class has none, or only one that takes the whole device."""
        if vm_size.CLASSES[self.vm_class].size(cores) is None or vm_size.takes_budget(cores, self.vm_class):
            return None
        return vm_size.memory_mib(cores, self.vm_class, self.capacity.vm_memory_budget_mib)

    def disk_short(self, cores: int) -> bool:
        """Whether its disk, as last reported, does not hold a VM of `cores` now."""
        need = disk.clone_mib(self.capacity, disk.need_mib(cores, self.vm_class))
        return disk.judge(self.capacity, need) != disk.FITS

    def share(self, percent: int) -> int:
        """The free share in MiB, rounded up as `place` judges it."""
        return -(-self.capacity.vm_memory_budget_mib * percent // 100)


def _devices(connection: Connection, wg_id: UUID, now: datetime, online_seconds: int) -> list[_Device]:
    """The online devices of the platform that serve the workgroup and host measuring VMs."""
    rows = connection.execute(
        "SELECT d.id::text, d.vm_class, d.capacity"
        + load.ASSIGNED
        + " JOIN hub.device_presence p ON p.device_id = d.id"
        " WHERE a.wg_id = %(wg)s AND a.unassigned_seq IS NULL AND d.kind = 'platform' AND %(feature)s = ANY(d.features)"
        " AND p.disconnected_at IS NULL AND p.last_heartbeat_at > %(after)s AND d.placement_paused_at IS NULL"
        + load.structural_sql(),
        {"wg": wg_id, "feature": FEATURE, "after": load.online_after(now, online_seconds)},
    ).fetchall()
    return [_Device(row[0], row[1], Capacity.of(row[2])) for row in rows if row[1] in vm_size.CLASSES]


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
    most: int,
) -> dict[str, int]:
    """The kept devices of one organization and the memory that stays free on each. `hosts` are the devices with a VM of
    it and the memory of those their report may not show; `need` the cores of the next VM, `missing` how many VMs the
    share lacks, `most` the most devices in all."""
    hosting = sorted((device for device in devices if device.id in hosts), key=lambda item: item.id)
    found = {device.id: device.share(percent) + hosts[device.id] for device in hosting[:most]}
    nearest = []
    for device in devices:
        memory = device.need(need)
        if device.id in hosts or memory is None:
            continue
        least, budget = device.share(percent) + memory, device.capacity.vm_memory_budget_mib
        if least <= budget:  # else it never has the room, however empty it is
            lacks = device.capacity.vm_memory_used_mib + least - budget
            nearest.append((device.disk_short(need), lacks, device.id, least))
    for _short, _lacks, ident, least in sorted(nearest)[: max(min(missing, most - len(found)), 0)]:
        found[ident] = least
    return found


def kept(
    connection: Connection, now: datetime, online_seconds: int, *, since: datetime | None = None
) -> dict[str, int]:
    """The devices kept for the guaranteed share now, each with the memory in MiB that a new check or test VM has to
    leave free there (module docstring); none for one that waits since `since` for longer than `WAITED`. One statement
    while no measuring VM waits, else one more and one per organization whose VMs wait."""
    if since is not None and now - since >= WAITED:
        return {}
    waiting = [row for row in connection.execute(_WAITING).fetchall() if row[-1]]
    if not waiting:
        return {}
    placed = connection.execute(_PLACED).fetchall()
    found: dict[str, int] = {}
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
        most = min(bounds.guaranteed, len(devices) // 2)
        chosen = _chosen(devices, hosts, need=need, percent=percent, missing=missing, most=most)
        for ident, least in chosen.items():
            found[ident] = max(found.get(ident, 0), least)
    return found


def leaves(
    spare: Mapping[str, int], device_id: str, capacity: Capacity, reserved: Reserved, need_mib: int, *, booked: int = 0
) -> bool:
    """Whether a new VM of `need_mib` leaves free what `spare` (`kept`) keeps on the device, beside the memory the hub
    promised there: `reserved` and, where the caller read them, the bookings (`agent_hub.capacity.room.covers`)."""
    least = spare.get(device_id)
    if least is None:
        return True
    promised = max(booked, reserved.work_memory_mib) + reserved.unbooked_memory_mib
    return capacity.vm_memory_budget_mib - capacity.vm_memory_used_mib - promised - need_mib >= least
