"""The room a device's measured disk gives a new VM (contracts/changes/DISK-MEASURED.md, #1855), and the disk the hub
granted on a device since it measured (ADR-1191: one statement over the devices asked).

The runner measures, the hub decides (rule E-76): the device reports per volume its free space and what its VM disks
may still take (`agent_runner.vm.diskfit`); the hub subtracts what it promised since that measurement (`reservations`)
and compares the room with the need of a new VM. Both the work start (`agent_hub.capacity.disk`, `capacity.starts`) and
the session placement (`agent_hub.scheduler.core.Candidate.fit`, `scheduler.load.candidates`) use it; nothing here
imports another module of the hub, so the scheduler's core and the capacity package both depend on it.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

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


@dataclass(frozen=True)
class Reserved:
    """The disk the hub granted on a device since its capacity last changed (`reservations`), in MiB: the work starts
    granted there (they land on the work volume and in the container) and the session VMs created there (the
    container alone)."""

    work_mib: int = 0
    session_mib: int = 0

    @property
    def container_mib(self) -> int:
        return self.work_mib + self.session_mib


NONE = Reserved()

RESERVED_SQL = (
    "SELECT d.id::text,"
    " (SELECT coalesce(sum(w.disk_mib), 0) FROM hub.work_start w WHERE w.caller = d.id"
    " AND w.granted_at > d.updated_at AND w.granted_at > %(floor)s),"
    " (SELECT coalesce(sum(coalesce(v.disk_gib, 0)), 0) * 1024 FROM hub.vm v WHERE v.device_id = d.id"
    " AND v.created_at > d.updated_at AND v.created_at > %(floor)s AND v.state <> 'deleted')"
    " FROM hub.device d WHERE d.id = ANY(%(ids)s::uuid[])"
)
"""Per device: the disk of the work starts granted since its capacity last changed (`hub.work_start.granted_at`, index
`work_start_granted_at`; a ticket judged again loses its grant time, a closed one keeps it) and of its session VMs
created since then with the disk they hold (`hub.vm.disk_gib`, index `vm_device_created` of the live rows).
`hub.device.updated_at` moves with every changed capacity (`agent_hub.stream.presence.heartbeat`), and every new VM
changes the measured growth: a VM is counted here until the first measurement that holds it, never twice. A grant whose
start never cloned counts until that next change - on the safe side -, but never longer than `WINDOW`: the floor
`%(floor)s` is also what keeps the statement within 100 ms (ADR-1191) - against the correlated bound alone the planner
guessed a thousand grants per device, and at 300 devices the plan's JIT compilation took 93 of 99 ms for some 6 ms of
index probes."""
WINDOW = timedelta(minutes=10)
"""How long a grant or a new session VM counts at most (`RESERVED_SQL`): a device reports every 15 seconds, so a VM's
disk is in its measured growth within a minute; a grant whose VM never came (refused, lapsed) frees its disk then."""


def reservations(connection: Any, devices: Iterable[str], now: datetime) -> dict[str, Reserved]:
    """`Reserved` of every device of `devices` at the hub clock `now` (`RESERVED_SQL`, one statement); a device not
    found reserves nothing."""
    ids = sorted(set(devices))
    if not ids:
        return {}
    rows = connection.execute(RESERVED_SQL, {"ids": ids, "floor": now - WINDOW}).fetchall()
    return {str(row[0]): Reserved(int(row[1]), int(row[2])) for row in rows}


def session_room_mib(figures: Mapping[str, int], reserved: Reserved = NONE) -> int | None:
    """The disk a new session VM may still be promised on the device: the container's room less every reservation - a
    session disk lands in the container alone, and the work image's clone base never applies to it. None without
    measured figures; -1 for incomplete ones (never read as room)."""
    if any(key in figures for key in MEASURED) and incomplete(figures):
        return -1
    return binding_room_mib(figures, work=False, reserved_container_mib=reserved.container_mib)
