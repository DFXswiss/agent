"""The room the hub keeps for the guaranteed share of the measuring VMs (ADR-2852 point 12).

The share (`settings.Bounds.guaranteed`) lets a VM go to a device although a CI check or a test run waits
(`agent_hub.measuring.place`), but what waits needs no free share and is tried more often, so it took every room that
came free first. `kept` names the devices whose room the hub holds back from new CI checks and new test VMs, and what
has to stay free there: the free share of the setting and the next measuring VM, with its memory, its CPU and its disk,
so the room counts on whatever binds the device. Everything else starts as before: sessions, work VMs, image builds, and
what runs already stays.

**The bound**, so that no check and no test run is starved:

- only while a VM of a run the hub started itself waits, one of a night or of a renewal, whose organization has a VM
  placed at all: its task has a main session and its credit is not used up;
- for one organization at most as many devices as its share has VMs, and at most half of those that count for it,
  rounded down: with one device alone the turn of `place` stays the only rule;
- for all organizations together at most half of the devices that count for any of them (`_joined`): they take turns,
  the one with the smallest part of its share first;
- a device counts when it hosts a VM of the organization, or when its class and memory can hold the next one beside the
  free share, its disk does now and the placement would not refuse that VM there for the times it measures
  (`undisturbed`: one that measures endpoints needs a low load and no other measuring VM). A start is charged at most
  `diskroom.START_MIB` of disk whatever its size, so one too full for the next VM has hardly room for a check either and
  is none of the other half. A paused or an offline device and one below the minimum runner version never count;
- the devices that host a VM of the organization are the first of them, so the next VM follows without a new wait. There
  only the free share stays free, because the VM leaves its own room;
- the others are those nearest to having the room, as many as the share lacks: by what is scarcest there, the CPU or the
  memory, counted in VMs that have to end, then by the memory;
- on a kept device a check or a test VM still starts while it leaves that room free;
- one that has waited for `WAITED` starts wherever it fits. A test VM waits from its request. A check waits at the CI
  controller of its device, which asks the hub for room again and again, so the hub keeps since when
  (`hub.ci_wait_since`, `agent_hub.ciplace.store.room`): one time per controller, workgroup and size of the VM. Of
  several such checks at one controller one passes after that time, and the wait of the next one begins anew.

The kept devices themselves are not stored: every judgement derives them from the rows as they are, so the hold ends
with its reason. Not judged are what lasts for a moment only, a refusal of the device until its next report or of the
VM, and the VMs the hub gave up that may still run (`place._hosted`): that read asks the audit trail, and this one is
part of every question for room.

A start of kind `ci` on a device (`agent_hub.capacity.starts`) is never held back: the measuring VMs and the checks the
hub has placed ask for their own VM by it, and the hub cannot tell them from a check of the device's own controller.
"""

from __future__ import annotations

from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from itertools import zip_longest
from typing import Any
from uuid import UUID

import psycopg

from agent_hub import vm_size
from agent_hub.billing import credit
from agent_hub.capacity import disk, single
from agent_hub.device import runner_version
from agent_hub.measuring import rules, settings
from agent_hub.scheduler import diskroom, load, occupancy
from agent_hub.scheduler.core import Candidate, Capacity

Connection = psycopg.Connection[Any]

FEATURE = "ci.measuring"
"""Announced by a runner that hosts the VMs of the measuring runs."""
QUIET_SCORE = 50
"""The highest load score of a device that gets a VM that measures endpoints; one without a stored load gets none."""
WAITED = timedelta(minutes=10)
"""How long a check or a test run is held back at most (module docstring, "The bound"): below the 15 minutes a runner
waits for the VM of a test run, so that the hold alone never ends one."""
_WAITING = (
    "SELECT s.org_id, t.org_id, t.wg_id, s.free_percent, s.device_vms, s.device_cores, s.total_vms, s.total_cores,"
    " w.kinds, w.cores FROM hub.measuring_setting s JOIN hub.task t ON t.id = s.task_id CROSS JOIN LATERAL"
    " (SELECT array_agg(x.kind) AS kinds, array_agg(x.cores) AS cores FROM (SELECT DISTINCT j.kind, j.cores"
    " FROM hub.measuring_job j JOIN hub.measuring_run r ON r.id = j.run_id"
    " WHERE j.state = 'waiting' AND j.org_id = s.org_id AND r.started_by IS NULL) x) w"
    " WHERE w.cores IS NOT NULL AND EXISTS (SELECT 1 FROM hub.session m WHERE m.task_id = t.id AND m.depth = 0)"
    " ORDER BY s.org_id"
)
"""Every setting whose VMs wait and whose task has a main session (`centralbuilds.store.owners`), with the organization
and the workgroup of the task and the kinds and sizes of these VMs (index `measuring_job_waiting`)."""
_PLACED = (
    "SELECT j.device_id::text, j.org_id, j.kind, j.cores,"
    f" j.started_at IS NULL OR j.started_at > {diskroom.SAMPLED_SQL}"
    " FROM hub.measuring_job j JOIN hub.device d ON d.id = j.device_id WHERE j.state = 'placed'"
)
"""The placed measuring VMs, and whether the capacity of the device does not show one yet, as `place._hosted` says."""


@dataclass(frozen=True)
class Room:
    """What stays free on a kept device of `vm_class`: `memory_mib` of its VM memory budget, and the CPU, the memory and
    the disk of a VM of `cores`; 0 cores where a measuring VM runs, which leaves its own."""

    memory_mib: int
    vm_class: str
    cores: int = 0


@dataclass(frozen=True)
class Shape:
    """What decides where a VM may go: its kind (`rules`) and its cores."""

    kind: str
    cores: int


@dataclass(frozen=True)
class _Device:
    id: str
    vm_class: str
    capacity: Capacity
    cores: int
    cpu_use_pct: int | None
    score: int | None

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


@dataclass(frozen=True)
class _Wish:
    """What one organization has the hub keep: the devices that count for it, those to keep, the most wanted first, and
    the part of its share it has."""

    counting: frozenset[str]
    rooms: Mapping[str, Room]
    part: float


def undisturbed(kind: str, there: Collection[str], score: int | None) -> bool:
    """Whether a VM of this kind may go to a device with the measuring VMs of the kinds `there` and this load score: the
    docstring of `place`, "Undistorted times"."""
    if kind == rules.TIME:
        return not there and score is not None and score <= QUIET_SCORE
    return rules.TIME not in there


def _devices(connection: Connection, wg_id: UUID, now: datetime, online_seconds: int) -> list[_Device]:
    """The online devices of the platform that serve the workgroup, host measuring VMs and meet the minimum runner
    version."""
    rows = connection.execute(
        # the CPU use of the newest measurement and its score, as `load.candidates` reads them
        "SELECT d.id::text, d.vm_class, d.capacity, (SELECT l.cpu_use_pct FROM hub.device_load l"
        " WHERE l.device_id = d.id AND l.measured_at = d.load_measured_at),"
        " CASE WHEN d.load_measured_at IS NOT NULL THEN d.load_score END"
        + load.ASSIGNED
        + " JOIN hub.device_presence p ON p.device_id = d.id"
        " WHERE a.wg_id = %(wg)s AND a.unassigned_seq IS NULL AND d.kind = 'platform' AND %(feature)s = ANY(d.features)"
        " AND p.disconnected_at IS NULL AND p.last_heartbeat_at > %(after)s AND d.placement_paused_at IS NULL"
        f" AND {runner_version.meets_sql('d')}" + load.structural_sql(),
        {"wg": wg_id, "feature": FEATURE, "after": load.online_after(now, online_seconds)},
    ).fetchall()
    return [
        _Device(row[0], row[1], Capacity.of(row[2]), occupancy.cores(row[2]), row[3], row[4])
        for row in rows
        if row[1] in vm_size.CLASSES
    ]


def _next(shapes: Sequence[Shape], device_cores: int, there: Collection[str], score: int | None) -> int | None:
    """The size the room of a device is kept for, among the VMs that may go there beside the measuring VMs `there`: the
    largest one within what one device may give, so that the smaller ones fit too; the smallest of the larger ones when
    no other waits; None when none may."""
    cores = [shape.cores for shape in shapes if undisturbed(shape.kind, there, score)]
    return max((size for size in cores if size <= device_cores), default=min(cores, default=None))


def _chosen(
    devices: Sequence[_Device],
    hosts: Mapping[str, int],
    nexts: Mapping[str, int | None],
    *,
    percent: int,
    missing: int,
    guaranteed: int,
) -> tuple[frozenset[str], dict[str, Room]]:
    """The devices that count for one organization, and those to keep with the room that stays free on each. `hosts` are
    the devices with a VM of it and the memory of those their report may not show; `nexts` the cores of the next VM of
    every device (`_next`), `missing` how many VMs the share lacks, `guaranteed` the VMs of the share."""
    hosting = sorted((device for device in devices if device.id in hosts), key=lambda item: item.id)
    others = [
        (device.lacks(room), device.id, room)
        for device in devices
        if device.id not in hosts
        and (cores := nexts[device.id]) is not None
        and (room := device.room(cores, percent)) is not None
    ]
    counting = frozenset((*(device.id for device in hosting), *(ident for _lacks, ident, _room in others)))
    most = min(guaranteed, len(counting) // 2)
    found = {device.id: Room(device.share(percent) + hosts[device.id], device.vm_class) for device in hosting[:most]}
    others.sort(key=lambda item: item[:2])
    for _lacks, ident, room in others[: max(min(missing, most - len(found)), 0)]:
        found[ident] = room
    return counting, found


def _joined(wishes: Sequence[_Wish]) -> dict[str, Room]:
    """What is kept for all organizations together (module docstring, "The bound"): each names one device in turn until
    half of those that count are kept. One that is kept already is the same device for both, with the larger room."""
    most = len(frozenset().union(*(wish.counting for wish in wishes))) // 2
    found: dict[str, Room] = {}
    ordered = sorted(wishes, key=lambda wish: wish.part)
    for turn in zip_longest(*(wish.rooms.items() for wish in ordered)):
        for ident, room in filter(None, turn):
            other = found.get(ident)
            if other is not None:
                memory = max(other.memory_mib, room.memory_mib)
                found[ident] = Room(memory, room.vm_class, max(other.cores, room.cores))
            elif len(found) < most:
                found[ident] = room
    return found


def kept(
    connection: Connection, now: datetime, online_seconds: int, *, since: datetime | None = None
) -> dict[str, Room]:
    """The devices kept for the guaranteed share now, each with the room that a new check or test VM has to leave free
    there (module docstring); none for one that waits since `since` for longer than `WAITED`. One statement while no
    measuring VM waits, else those of the credit, one more and one per organization whose VMs wait."""
    if since is not None and now - since >= WAITED:
        return {}
    waiting = connection.execute(_WAITING).fetchall()
    if not waiting:
        return {}
    unpaid = credit.exhausted_orgs(connection, sorted({row[1] for row in waiting}), now)
    waiting = [row for row in waiting if not unpaid.get(str(row[1]), False)]
    if not waiting:
        return {}
    placed = connection.execute(_PLACED, {"skew": diskroom.SKEW.total_seconds()}).fetchall()
    there: dict[str, list[str]] = {}
    for ident, _org, kind, _size, _fresh in placed:
        there.setdefault(ident, []).append(kind)
    wishes = []
    for org_id, _task_org, wg_id, percent, *numbers, kinds, sizes in waiting:
        bounds = settings.Bounds(*numbers)
        own = [row for row in placed if row[1] == org_id]
        every = [Shape(*shape) for shape in zip(kinds, sizes, strict=True)]
        # of those that wait, the ones the cores in all leave room for; without one the setting places none now
        fitting = [shape for shape in every if sum(row[3] for row in own) + shape.cores <= bounds.total_cores]
        devices = _devices(connection, wg_id, now, online_seconds)
        classes = {device.id: device for device in devices}
        hosts: dict[str, int] = {}
        for ident, _org, _kind, size, fresh in own:
            if ident in classes:
                memory = (classes[ident].need(size) or 0) if fresh else 0
                hosts[ident] = hosts.get(ident, 0) + memory
        counting, rooms = _chosen(
            devices,
            hosts,
            {
                device.id: _next(fitting or every, bounds.device_cores, there.get(device.id, ()), device.score)
                for device in devices
            },
            percent=percent,
            missing=bounds.guaranteed - len(own) if fitting else 0,
            guaranteed=bounds.guaranteed,
        )
        wishes.append(_Wish(counting, rooms, len(own) / bounds.guaranteed))
    return _joined(wishes)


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
