"""The room a device's measured disk gives a new VM (contracts/changes/DISK-MEASURED.md, #1855), and the disk the hub
granted on a device since it measured (ADR-1191: one statement over the devices asked).

The runner measures, the hub decides (rule E-76): the device reports per volume its free space and what its VM disks
may still take (`agent_runner.vm.diskfit`); the hub subtracts what it promised since that measurement (`reservations`)
and compares the room with the need of a new VM. Both the work start (`agent_hub.capacity.disk`, `capacity.starts`) and
the session placement (`agent_hub.scheduler.core.Candidate.fit`, `scheduler.load.candidates`) use it; it imports only
the leaf modules `agent_hub.vm_size`, `agent_hub.images.states`, `scheduler.counters` and `scheduler.occupancy`, so
the scheduler's core and the capacity package both depend on it.

What the disks *may* still take is a worst case: all of them full at once. A device that also reports what its disks
are *expected* to take (contracts/changes/DISK-EXPECTED.md, ADR-2928) is judged by that figure (`by_expected`): the free
space less the expected use, less a reserve that stays free (`reserve_mib`), less what the hub promised since, each new
VM charged with what one really takes (`START_MIB`) and not with the size it could reach. A device that does not report
it is judged by the worst case as before.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta
from enum import Enum
from typing import Any, Final

from agent_hub import vm_size
from agent_hub.images.states import LIVE_SQL as IMAGE_LIVE_SQL
from agent_hub.scheduler import counters, occupancy

CONTAINER_FREE = "disk_container_free_mib"
CONTAINER_GROWTH = "disk_container_growth_mib"
WORK_FREE = "disk_work_free_mib"
WORK_GROWTH = "disk_work_growth_mib"
MEASURED = (CONTAINER_FREE, CONTAINER_GROWTH, WORK_FREE, WORK_GROWTH)
"""The measured disk figures of a heartbeat (contracts/changes/DISK-MEASURED.md, `agent_runner.vm.diskfit`): free space
and the growth the disks may still take, per volume; the hub alone computes a room from them (`binding_room_mib`)."""
CONTAINER_EXPECTED = "disk_container_expected_mib"
WORK_EXPECTED = "disk_work_expected_mib"
EXPECTED = {CONTAINER_GROWTH: CONTAINER_EXPECTED, WORK_GROWTH: WORK_EXPECTED}
"""What the disks of a volume are expected to take, by the name of their growth
(contracts/changes/DISK-EXPECTED.md, `agent_runner.vm.diskfit.Disk.expected_bytes`)."""
CONTAINER_SIZE = "disk_container_size_mib"
START_MIB = 16 * 1024
"""What a new or restarted VM is charged at most until a measurement holds it, on a device judged by the expected use:
the largest session VM measured on 2026-12-26 held 15.8 GiB (`agent_runner.vm.diskfit.START_GIB`)."""
RESERVE_DIVISOR = 10
RESERVE_MIN_MIB = 20 * 1024
"""The reserve of a volume on such a device (`reserve_mib`; `agent_runner.vm.diskfit`): the largest device lost 67.5 GiB
in two hours (measured 2026-12-26), and the runner gives space back before it is used up."""
ROOM = "workvm_disk_room_mib"
RECLAIM = "workvm_disk_reclaim_mib"
POOL = "workvm_disk_pool_mib"
MAX = "workvm_disk_max_mib"
BASE = "workvm_disk_base_mib"
KEYS = (ROOM, RECLAIM, POOL, MAX, BASE)
"""The disk figures of a heartbeat's capacity (contracts/common.json `capacity`), read by the work start's judgement
(`agent_hub.capacity.disk`, which names them from here) and stamped with a measurement (`STAMPED`)."""
HEADROOM_MIB = 0
"""Safety headroom the hub keeps on top of what is measured (owner review of 2026-12-19 on #1855): none. The measured
free space already excludes everything the host holds - macOS, images, stores and the written blocks of every VM - so
the former `HOST_DISK_RESERVE_GIB` of 40 GiB, which stood for exactly those, is not subtracted again; a genuinely
additional headroom is a policy of the hub and is set here, never on a device. A device judged by the expected use of
its disks has the reserve `reserve_mib` instead: the worst case it replaces was itself the margin."""


def by_expected(figures: Mapping[str, Any]) -> bool:
    """The device is judged by what its disks are expected to take (module docstring): it reports that figure for the
    container and, while it has one, for the work volume. The same condition in SQL: `_BY_EXPECTED_SQL`."""
    return CONTAINER_EXPECTED in figures and (WORK_FREE not in figures or WORK_EXPECTED in figures)


def start_mib(figures: Mapping[str, Any], disk_mib: int) -> int:
    """The disk a new or restarted VM of `disk_mib` is charged on the device until a measurement holds it: at most
    `START_MIB` where the expected use is known, else its whole size."""
    return min(disk_mib, START_MIB) if by_expected(figures) else disk_mib


def reserve_mib(size_mib: int = 0) -> int:
    """The space of a volume of `size_mib` that no new VM is placed into: a tenth, at least `RESERVE_MIN_MIB`."""
    return max(size_mib // RESERVE_DIVISOR, RESERVE_MIN_MIB)


def reclaim_mib(figures: Mapping[str, int]) -> int:
    """What a work start takes back by itself (`RECLAIM`), as room: the whole sizes of the VMs that would go. 0 on a
    device judged by the expected use, where a VM that goes gives back only what it really holds: the device frees that
    itself (`agent_runner.workvm.manager.WorkVms.space_pass`) and its next measurement shows it."""
    return 0 if by_expected(figures) else figures.get(RECLAIM, 0)


def pool_mib(figures: Mapping[str, int]) -> int:
    """What the ready agent pool VMs would give back (`POOL`), as room; 0 as for `reclaim_mib`."""
    return 0 if by_expected(figures) else figures.get(POOL, 0)


def binding_room_mib(
    figures: Mapping[str, int], *, work: bool, reserved_container_mib: int = 0, reserved_work_mib: int = 0
) -> int | None:
    """The disk a new VM may still be promised on the device, from its measured figures, the hub's own reservations
    not yet in them and `HEADROOM_MIB`; None for a device that reports none of them (a runner before
    DISK-MEASURED.md).

    Per volume: the container's free space less the growth of every disk - on a device judged by the expected use
    (`by_expected`) less that and the reserve - and every reservation; for a VM on the work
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


def complete(figures: Mapping[str, Any]) -> bool:
    """Measured disk figures a judgement may read a room from: the container's free space with its growth, and no
    volume's pair cut (`incomplete`). The one definition, also of the statement that releases an image build's promise
    (`IMAGE_RESERVED_SQL`, which renders it from the same names, `_COMPLETE_SQL`)."""
    return CONTAINER_FREE in figures and not incomplete(figures)


def volume_rooms(
    figures: Mapping[str, int], *, work: bool, reserved_container_mib: int = 0, reserved_work_mib: int = 0
) -> dict[str, int] | None:
    """The room of every volume a new VM's disk lands on (`binding_room_mib`): `container`, and `work` for a VM on
    the work volume while it has a limit of its own; None without measured figures."""
    if not complete(figures):
        return None
    expected = by_expected(figures)

    def room(free: str, growth: str, reserved: int, size: int = 0) -> int:
        used = figures[EXPECTED[growth] if expected else growth]
        return figures[free] - used - reserved - (reserve_mib(size) if expected else HEADROOM_MIB)

    rooms = {
        "container": room(CONTAINER_FREE, CONTAINER_GROWTH, reserved_container_mib, figures.get(CONTAINER_SIZE, 0))
    }
    if work and WORK_FREE in figures:
        rooms["work"] = room(WORK_FREE, WORK_GROWTH, reserved_work_mib)
    return rooms


@dataclass(frozen=True)
class Reserved:
    """The disk the hub promised on a device that its last measurement does not hold (`reservations`), in MiB: the
    work starts granted there and the live placed test runs placed there (ADR-1776; they land on the work volume and in
    the container) - with the switch `central_images` also the live builds of VM images placed there
    (`IMAGE_RESERVED_SQL`) -, the session VMs created there and
    the session VMs its placed sessions may still need (`pending`: per workgroup the disk of the new session VMs its
    placed sessions need, `pending_vms`; both the container alone)."""

    work_mib: int = 0
    session_mib: int = 0
    pending: tuple[tuple[str, int], ...] = ()
    claims: tuple[tuple[str, int, int], ...] = ()
    """The new session VMs behind `pending`, per workgroup its cores and how many (`pending_vms`): a ready pool VM of
    those cores may serve one of them instead of a clone (`Candidate.new_disk_mib` counts the pool once for all)."""
    restarts: tuple[tuple[str, int], ...] = ()
    """The stopped session VMs an occupying session names, each `(vm_id, disk MiB)`: the measured figures leave a
    stopped VM out, and the session restarts it (review 2 of #1855). Every placement counts them, its own workgroup's
    too (`without` keeps them): a restart of such a VM needs nothing more (`Candidate.restart_disk_mib`)."""
    sessions: tuple[tuple[str, int], ...] = ()
    """Per workgroup the sessions placed on the device whose session VM is not known yet (the `n` behind `pending`):
    each lets expect one work VM (ADR-2020 D-2020-15, ML-22, `Candidate.expected_work_vms`). Not in `container_mib`:
    only a new session's room counts their work VMs, never the free figure or a work start."""
    image_figures: tuple[tuple[str, int], ...] | None = field(default=None, compare=False)
    """The measurement the disk of the live image builds in `work_mib` was judged against (`stamp` of the capacity
    `IMAGE_RESERVED_SQL` read), None while the hub counts no image build: every judgement that consumes the reservation
    (`measured`: a work start, a placed work VM, a placed run, a session placement, the build of an image) admits only
    beside the same figures, so a heartbeat between its read of the device's figures and this read never drops a
    started build's promise beside the older, larger free figure. Not part of the comparison of two reservations."""
    image_mib: int = field(default=0, compare=False)
    """The part of `work_mib` that is the disk of the live image builds (`IMAGE_RESERVED_SQL`), kept apart: above 0 the
    device has an outstanding promise to an image build, which only measured disk figures can account for (`measured`).
    Not part of the comparison of two reservations."""
    image_memory_mib: int = field(default=0, compare=False)
    """The RAM of the live image builds placed on the device that its report does not show yet (`IMAGE_RESERVED_SQL`),
    which every admission of RAM counts beside its bookings (`agent_hub.capacity.room.has_room`); 0 while the hub
    counts no image build (the switch `central_images` off). Not part of the comparison of two reservations."""

    def measured(self, figures: Mapping[str, Any]) -> bool:
        """Whether the reservation may be judged beside the disk figures `figures` (a stored capacity or a candidate's
        optional figures): always while it counts no image build (`image_figures` None, the switch `central_images`
        off: as before, no statement more), else only when they are the figures the image builds' disk was judged
        against (`stamp`) and, while an image build's promise is outstanding (`image_mib`), only when they are measured
        and complete (`complete`): a heartbeat without measured figures would let the legacy
        judgement (`workvm_disk_room_mib`, or none at all) admit without the promise. A device without such a promise
        is judged as before. `capacity.disk.judge` answers `LATER` and `session_room_mib` no room otherwise; the next
        judgement reads both again."""
        if self.image_figures is None:
            return True
        if self.image_figures != stamp(figures):
            return False
        return self.image_mib == 0 or complete(figures)

    @property
    def expected_sessions(self) -> int:
        """The placed sessions of `sessions` (other workgroups' after `without`)."""
        return sum(count for _, count in self.sessions)

    @property
    def container_mib(self) -> int:
        return (
            self.work_mib
            + self.session_mib
            + sum(mib for _, mib in self.pending)
            + sum(mib for _, mib in self.restarts)
        )

    def restarting(self, vm_id: str) -> bool:
        """The restart of the VM `vm_id` is reserved already (`restarts`)."""
        return any(found == vm_id for found, _ in self.restarts)

    def without(self, wg_id: object) -> Reserved:
        """The same less the pending session VMs of the workgroup `wg_id`: its placement counts those itself
        (`Candidate.fit`, the pending sessions' new VMs)."""
        wg = str(wg_id)
        return replace(
            self,
            pending=tuple(item for item in self.pending if item[0] != wg),
            claims=tuple(item for item in self.claims if item[0] != wg),
            sessions=tuple(item for item in self.sessions if item[0] != wg),
        )

    def pool_claims(self, cpus: int) -> tuple[int, int]:
        """The pending new VMs of `cpus` cores (other workgroups' after `without`) and the disk `pending` reserves
        for them in MiB: the VMs a ready pool VM of those cores may serve instead of a clone."""
        vms = mib = 0
        reserved = dict(self.pending)
        for wg, found_cpus, count in self.claims:
            if found_cpus == cpus and count > 0:
                vms += count
                mib += reserved.get(wg, 0)
        return vms, mib


NONE = Reserved()

MEASURED_AT = "disk_measured_s"
SKEW = timedelta(seconds=60)
"""The margin below a device's measurement time (`MEASURED_AT`) after which a grant or a new VM counts as not held by
it: the devices' clocks and the time from a grant to the runner's row of its VM."""
_PENDING = ", ".join(f"'{state}'" for state in occupancy.OCCUPYING)
_SINCE = (
    f"LEAST(d.updated_at, CASE WHEN d.capacity ? '{MEASURED_AT}'"
    f" THEN to_timestamp((d.capacity->>'{MEASURED_AT}')::bigint) - make_interval(secs => %(skew)s)"
    " ELSE d.updated_at END)"
)
_BY_EXPECTED_SQL = (
    f"(d.capacity ? '{CONTAINER_EXPECTED}' AND (NOT d.capacity ? '{WORK_FREE}' OR d.capacity ? '{WORK_EXPECTED}'))"
)
"""`by_expected` of the stored capacity `d.capacity`, rendered from the same names."""


def _charged(disk_mib: str) -> str:
    """`start_mib` of the SQL expression `disk_mib` on the device `d`."""
    return f"CASE WHEN {_BY_EXPECTED_SQL} THEN least({disk_mib}, {START_MIB}) ELSE {disk_mib} END"


_LIVE_RUN = "('placed','accepted','running')"
"""The live states of a placed test run's attempt (`hub.run_placement`, the predicate of `run_placement_target`)."""
RESERVED_SQL = (
    "SELECT d.id::text,"
    f" (SELECT coalesce(sum({_charged('w.disk_mib')}), 0) FROM hub.work_start w WHERE w.caller = d.id"
    f" AND w.granted_at > {_SINCE} AND w.granted_at > %(floor)s)"
    # a placed test run reserves its disk on its target, not on the caller of its ticket (ADR-1776): its live attempts
    # placed there since the measurement (`run_placement_target`, the few live attempts of the device)
    f" + (SELECT coalesce(sum({_charged('r.disk_mib')}), 0) FROM hub.run_placement r WHERE r.target = d.id"
    f" AND r.state IN {_LIVE_RUN}"
    f" AND r.created_at > {_SINCE} AND r.created_at > %(floor)s)"
    # so does a placed work VM (ML-18, `agent_hub.workplace.store.place`, which sets no `granted_at`): its live
    # placements on the device since the measurement (`work_placement_target`)
    f" + (SELECT coalesce(sum({_charged('p.disk_mib')}), 0) FROM hub.work_placement p WHERE p.target = d.id"
    f" AND p.state IN {_LIVE_RUN} AND p.created_at > {_SINCE} AND p.created_at > %(floor)s),"
    # a VM counts from its first report or from when it got its workgroup - a pool VM a session took (#1855)
    f" (SELECT coalesce(sum({_charged('coalesce(v.disk_gib, 0) * 1024')}), 0) FROM hub.vm v WHERE v.device_id = d.id"
    f" AND coalesce(v.taken_at, v.created_at) > {_SINCE} AND coalesce(v.taken_at, v.created_at) > %(floor)s"
    " AND v.state <> 'deleted'),"
    # per workgroup with sessions placed on the device whose VM is not known yet - also beside a live VM of the
    # workgroup, which the runner may find full and then clones another (05-runner.md section 3.3, `VmManager.ensure_vm`
    # step 4; migration 0018_vm_per_workgroup): its cores and how many such sessions (`pending_vms`)
    " (SELECT coalesce(array_agg(p.wg || ':' || p.cpus || ':' || p.n), '{}') FROM (SELECT s.wg_id::text AS wg,"
    " g.session_vm_cpus AS cpus, count(*) AS n FROM hub.session s JOIN hub.wg g ON g.id = s.wg_id"
    f" WHERE s.device_id = d.id AND s.vm_id IS NULL AND s.state IN ({_PENDING})"
    " GROUP BY s.wg_id, g.session_vm_cpus) p),"
    f" {vm_size.class_sql('d')}, (d.capacity->>'sessions_per_vm')::int,"
    # the stopped session VMs an occupying session names - placed onto it or resumed: its restart grows the disk the
    # measured figures leave out (review 2 of #1855); the device's few stopped VMs (`vm_device_stopped`), each probed
    # for an occupying session by its own index (`session_vm_occupying`)
    " (SELECT coalesce(array_agg(v.id || ':' || coalesce(v.disk_gib, 0)), '{}') FROM hub.vm v WHERE v.device_id = d.id"
    " AND v.state = 'stopped' AND EXISTS (SELECT 1 FROM hub.session s WHERE s.vm_id = v.id AND s.vm_id IS NOT NULL"
    f" AND s.state IN ({_PENDING}))), {_BY_EXPECTED_SQL}"
    " FROM hub.device d WHERE d.id = ANY(%(ids)s::uuid[])"
)
"""Per device (each VM charged by `start_mib`; the last column says whether the device is judged by the expected use of
its disks, `by_expected`): the disk of the work starts granted since its capacity last changed
(`hub.work_start.granted_at`, index `work_start_granted_at`; a ticket judged again loses its grant time, a closed one
keeps it), of the live attempts of placed test runs on it placed since then (`hub.run_placement.created_at` by
`run_placement_target`; an attempt that ended frees its VM's disk, ADR-1776), of the live placements of work VMs on it
placed since then (`hub.work_placement.created_at` by `work_placement_target`, ML-18; the ticket of such a placement has
no `granted_at`) and of its session VMs
created or given a workgroup since then with the disk they hold (`hub.vm.disk_gib`; `taken_at`, the time a pool VM was
taken by a session, else `created_at`; index `vm_device_counted` of the live rows): a ready pool VM is in the
measurement as the pool's, so once a session took it the stale `pool_ready` of that measurement still offers it, and
its reservation from the take is what keeps it from a second claim (`Candidate.new_disk_mib`).
A device that says when it measured (`MEASURED_AT`, review 2 of #1855) holds what was granted or created before that
time less `SKEW`; one that does not, what came before the hub received its capacity (`hub.device.updated_at`, which
moves with every changed capacity, `agent_hub.stream.presence.heartbeat`): a heartbeat measured before a grant but
received after it never ends that grant's reservation. A VM is counted here until the first measurement that holds it,
and for at most `SKEW` beside it - on the safe side. Besides, every workgroup with sessions placed on the device whose
VM is not known yet (`vm_id` NULL, index `session_device_pending`) reserves the new session VMs those sessions need by
the placement's own model (`pending_vms`, as `Candidate.fit` counts `pending_new`), each with the disk of the
workgroup's session VM on the device's class, until the runner names their VM: also beside a live VM of the
workgroup, since the hub cannot tell whether that one still has room (the runner measures it and clones another VM
when it has none). A session that then takes a ready pool VM or room on a live VM only overstates it for those
seconds. A grant whose
start never cloned counts until that next change - on the safe side -, but never longer than `WINDOW`: the floor
`%(floor)s` is also what keeps the statement within 100 ms (ADR-1191) - against the correlated bound alone the planner
guessed a thousand grants per device, and at 300 devices the plan's JIT compilation took 93 of 99 ms for some 6 ms of
index probes."""
WINDOW = timedelta(minutes=10)
"""How long a grant or a new session VM counts at most (`RESERVED_SQL`): a device reports every 15 seconds, so a VM's
disk is in its measured growth within a minute; a grant whose VM never came (refused, lapsed) frees its disk then."""
_COMPLETE_SQL = " AND ".join(
    [
        f"d.capacity ? '{CONTAINER_FREE}'",
        *(f"(d.capacity ? '{free}') = (d.capacity ? '{growth}')" for free, growth in VOLUMES),
    ]
)
"""`complete` of the stored capacity `d.capacity`, rendered from the same names."""
_IMAGE_RAM_UNSEEN = (
    "(b.started_at IS NULL OR NOT EXISTS (SELECT 1 FROM hub.device_presence p"
    " WHERE p.device_id = b.device_id AND p.last_heartbeat_at > b.started_at))"
)
"""A live image build `b` whose RAM the device's report does not show yet: its VM has not started, or no heartbeat
came after its start (`hub.device_presence.last_heartbeat_at`, the device's primary key) - the one predicate of
`IMAGE_RESERVED_SQL` and `IMAGE_MEMORY_SQL`."""
IMAGE_RESERVED_SQL = (
    "SELECT d.id::text, (SELECT coalesce(sum(b.disk_mib), 0) FROM hub.vm_image_build b WHERE b.device_id = d.id"
    f" AND b.state IN ({IMAGE_LIVE_SQL}) AND (b.started_at IS NULL"
    f" OR NOT coalesce(d.capacity ? '{MEASURED_AT}' AND {_COMPLETE_SQL}, false)"
    f" OR b.started_at > {_SINCE})), d.capacity,"
    " (SELECT coalesce(sum(b.memory_mib), 0) FROM hub.vm_image_build b WHERE b.device_id = d.id"
    f" AND b.state IN ({IMAGE_LIVE_SQL}) AND {_IMAGE_RAM_UNSEEN})"
    " FROM hub.device d WHERE d.id = ANY(%(ids)s::uuid[])"
)
"""Per device the disk of the live builds of VM images placed on it (ADR-2020 D-2020-8, ML-05,
`agent_hub.images.store.place_pass`, which records the disk it admitted in `hub.vm_image_build.disk_mib`), with the
stored capacity it was judged against (`Reserved.image_figures`): a build whose VM has not started (`started_at` NULL)
whole, however many measurements came since its placement - its VM does not exist, so no measurement holds its disk -
until it starts or its placement ends (it leaves the live states); a started one until the device's measurement after
the start holds it (`started_at` before the measurement's time `MEASURED_AT` less `SKEW`, and before the hub received
it), however long that takes - no floor (`WINDOW`) ends it, since the build VM exists and holds its disk until a
measurement says so. Only a complete measurement that says when it was taken releases a started build (`MEASURED_AT`
beside measured figures that are `complete`, `_COMPLETE_SQL`): a device whose capacity has no `MEASURED_AT` keeps it
whole, since `hub.device.updated_at` moves with every changed capacity - a counter that is no disk figure as well -
and says nothing about what its disk figures hold; so does a heartbeat whose time lies after the start but whose disk
figures are missing (none, or only the legacy room) or cut (a free space without its growth or the other way round),
since no room can hold the build's disk on them. A build VM lands on the work volume
and in the container, as a placed work VM. Read only while the hub counts the image builds
(`agent_hub.scheduler.occupancy.counting_images`, the switch `central_images`), as a statement of its own, so the
statements of the switch off are those of before, byte for byte; one row per asked device, its live builds by the
partial index `vm_image_build_device`, at most `DEVICE_BUILDS` of them per device. Its disk is kept apart as well
(`Reserved.image_mib`): while it is above 0, only measured disk figures admit what consumes the reservation. The last
column is the RAM of the same live builds (`hub.vm_image_build.memory_mib`, `Reserved.image_memory_mib`) that the
device's report does not show yet: a build whose VM has not started, and a started one until a heartbeat after its
start (`hub.device_presence.last_heartbeat_at`, the device's primary key), as a child placed there counts
(`agent_hub.operations.placement.booked_mib`)."""
IMAGE_MEMORY_SQL = (
    "SELECT b.device_id::text, coalesce(sum(b.memory_mib), 0) FROM hub.vm_image_build b"
    f" WHERE b.device_id = ANY(%(ids)s::uuid[]) AND b.state IN ({IMAGE_LIVE_SQL}) AND {_IMAGE_RAM_UNSEEN}"
    " GROUP BY b.device_id"
)
"""The last column of `IMAGE_RESERVED_SQL` alone: per device that has any, the RAM of its live image builds its report
does not show yet, read again under the placement lock by an admission whose candidates were judged before it
(`image_memory`, the moves of `agent_hub.capacity.room.pick` and `agent_hub.capacity.balance.consider`). The live
builds of the asked devices by the partial index `vm_image_build_device` (at most `DEVICE_BUILDS` per device), each
with one probe of the primary key of `hub.device_presence`."""
STAMPED = (*MEASURED, *EXPECTED.values(), CONTAINER_SIZE, *KEYS, MEASURED_AT)
"""The figures of a stored capacity that decide a judgement of disk (`stamp`): the measured disk figures, what
the disks are expected to take, the container's size (its reserve), every other disk figure the judgement reads (`KEYS`:
the clone base, the largest disk, what a start takes back and the pool) and the time of the measurement."""


def stamp(figures: Mapping[str, Any]) -> tuple[tuple[str, int], ...]:
    """The disk figures of `figures` (a stored capacity, or a candidate's optional figures, which `Capacity.of` read
    from it the same way, `counters.count`): its `STAMPED` figures, so a judgement can tell whether two reads saw the
    same figures (`Reserved.image_figures`)."""
    return tuple((key, counters.count(figures[key])) for key in STAMPED if key in figures)


def reservations(
    connection: Any, devices: Iterable[str], now: datetime, *, sessions: bool = False
) -> dict[str, Reserved]:
    """`Reserved` of every device of `devices` at the hub clock `now` (`RESERVED_SQL`, one statement); a device not
    found reserves nothing. `sessions`: also `Reserved.sessions` (the switch `placement_free_figure` on, ML-22); else
    it stays empty, as before."""
    ids = sorted(set(devices))
    if not ids:
        return {}
    params = {"ids": ids, "floor": now - WINDOW, "skew": SKEW.total_seconds()}
    rows = connection.execute(RESERVED_SQL, params).fetchall()
    images: dict[str, tuple[int, tuple[tuple[str, int], ...], int]] = {}
    if occupancy.counting_images():  # the live image builds' disk and RAM (`IMAGE_RESERVED_SQL`), only switched on
        found = connection.execute(IMAGE_RESERVED_SQL, params).fetchall()
        images = {str(row[0]): (int(row[1]), stamp(row[2] or {}), int(row[3])) for row in found}
    return {
        str(row[0]): Reserved(
            int(row[1]) + images.get(str(row[0]), (0, (), 0))[0],
            int(row[2]),
            _pending(row[3], row[4], row[5] or 0, most_mib=START_MIB if row[7] else None),
            _claims(row[3], row[4], row[5] or 0),
            _restarts(row[6], most_mib=START_MIB if row[7] else None),
            _sessions(row[3], row[4]) if sessions else (),
            image_figures=images[str(row[0])][1] if str(row[0]) in images else None,
            image_mib=images.get(str(row[0]), (0, (), 0))[0],
            image_memory_mib=images.get(str(row[0]), (0, (), 0))[2],
        )
        for row in rows
    }


def image_memory(connection: Any, devices: Iterable[str]) -> dict[str, int] | None:
    """The RAM of the live image builds on each of `devices` that its report does not show yet (`IMAGE_MEMORY_SQL`,
    one statement; a device without such a build is absent), for an admission that holds the placement lock and judged
    its candidates by reservations read before it: the image RAM is then read under the lock like every other booking.
    None, without a statement, while the hub counts no image build (`occupancy.counting_images`, the switch
    `central_images` off): `Reserved.image_memory_mib` is 0 then, so the judgement is the one before."""
    ids = sorted(set(devices))
    if not occupancy.counting_images():
        return None
    if not ids:
        return {}
    return {str(row[0]): int(row[1]) for row in connection.execute(IMAGE_MEMORY_SQL, {"ids": ids}).fetchall()}


class Reads:
    """The disk reservations of one call (`reservations`), each device's read at most once (V23 of the hub call
    inventory): for a caller that takes the placement lock (`agent_hub.scheduler.occupancy.lock`) before it makes one,
    the work start's judgement (`agent_hub.capacity.starts`, `agent_hub.workplace.store`), whose reads of the same
    devices in the same transaction otherwise make the statement up to four times per call (V23: four in a main
    session's admission, three on the disk paths, the due poll, a pinned start without a grant and a work VM placed
    anywhere, two for a placed run). Every promise of disk the hub makes - a grant, a placed run, a placed work VM, a
    session placement - is written under that lock, so a read after it already sees each of them, and the read stays
    the deciding one (#1855, ADR-1452); a later read could only add a device's own report, which moves a promise into
    its measurement. Each read asks only the devices not read yet, at the one hub clock `now`, and always with
    `Reserved.sessions` (the same statement), which `of` leaves out where the caller asks without them."""

    def __init__(self, connection: Any, now: datetime) -> None:
        self._connection = connection
        self.now = now
        self._read: set[str] = set()
        self._found: dict[str, Reserved] = {}

    def of(self, devices: Iterable[str], *, sessions: bool = False) -> dict[str, Reserved]:
        """`reservations(connection, devices, now, sessions=sessions)`, reading only the devices not read before."""
        wanted = sorted(set(devices))
        missing = [device for device in wanted if device not in self._read]
        if missing:
            self._found.update(reservations(self._connection, missing, self.now, sessions=True))
            self._read.update(missing)
        return {
            device: found if sessions else replace(found, sessions=())
            for device in wanted
            if (found := self._found.get(device)) is not None
        }

    def placed_image(self, device: str, disk_mib: int, memory_mib: int) -> None:
        """Count a live image build the caller placed on `device` in its own transaction after this read, with the disk
        and the RAM its placement recorded (`agent_hub.images.store.place_pass`, which ranks up to `PLACE_LIMIT` builds
        under one hold of the placement lock with one `Reads`): a read again would find the build not started and so
        count both whole (`IMAGE_RESERVED_SQL`), so the device's reservation is the one a read again would give,
        without the statement. Nothing while the hub counts no image build (`occupancy.counting_images`, as the read)
        or for a device not read."""
        found = self._found.get(device)
        if found is None or not occupancy.counting_images():
            return
        self._found[device] = replace(
            found,
            work_mib=found.work_mib + disk_mib,
            image_mib=found.image_mib + disk_mib,
            image_memory_mib=found.image_memory_mib + memory_mib,
        )


def _sessions(found: Iterable[str], vm_class: object) -> tuple[tuple[str, int], ...]:
    """`Reserved.sessions` from the same `wg:cores:sessions` as `_pending`: per workgroup its placed sessions without a
    session VM; none on a device without a class, which takes no placement (as `_pending`)."""
    if vm_class not in vm_size.CLASSES:
        return ()
    return tuple((wg, int(sessions)) for wg, _cpus, sessions in (item.split(":", 2) for item in found))


def _most(disk_mib: int, most_mib: int | None) -> int:
    return disk_mib if most_mib is None else min(disk_mib, most_mib)


def _restarts(found: Iterable[str], *, most_mib: int | None = None) -> tuple[tuple[str, int], ...]:
    """`Reserved.restarts` from `vm_id:disk_gib` of the statement, in MiB, each at most `most_mib` (`start_mib`)."""
    return tuple((vm, _most(int(gib) * 1024, most_mib)) for vm, gib in (item.rsplit(":", 1) for item in found))


def pending_vms(sessions: int, per_vm: int) -> int:
    """The new session VMs `sessions` placed sessions of one workgroup need on a device, as the placement counts them
    (`agent_hub.scheduler.core.Candidate.fit`, `pending_new`): one for a runner that measures each VM's room
    (`sessions_per_vm` 0: a new VM takes them all), else one per `per_vm` sessions."""
    if sessions <= 0:
        return 0
    return 1 if per_vm <= 0 else -(-sessions // per_vm)


def _pending(
    found: Iterable[str], vm_class: object, per_vm: int, *, most_mib: int | None = None
) -> tuple[tuple[str, int], ...]:
    """`Reserved.pending` from `wg:cores:sessions` of the statement on a device of `vm_class`: per workgroup the disk of
    its new session VMs (`pending_vms`, `vm_size.disk_gib`, each at most `most_mib`, `start_mib`); none on a device
    without a class, which takes no placement."""
    if vm_class not in vm_size.CLASSES:
        return ()
    found_pending: list[tuple[str, int]] = []
    for item in found:
        wg, cpus, sessions = item.split(":", 2)
        vms = pending_vms(int(sessions), per_vm)
        found_pending.append((wg, vms * _most(vm_size.disk_gib(int(cpus), str(vm_class)) * 1024, most_mib)))
    return tuple(found_pending)


def _claims(found: Iterable[str], vm_class: object, per_vm: int) -> tuple[tuple[str, int, int], ...]:
    """`Reserved.claims` from the same `wg:cores:sessions` as `_pending`: per workgroup its cores and new VMs."""
    if vm_class not in vm_size.CLASSES:
        return ()
    found_claims: list[tuple[str, int, int]] = []
    for item in found:
        wg, cpus, sessions = item.split(":", 2)
        found_claims.append((wg, int(cpus), pending_vms(int(sessions), per_vm)))
    return tuple(found_claims)


class Refusal(Enum):
    """The answer of `session_room_mib` that is no room: the figures may not be judged at all. Kept apart from every
    room, also a genuinely negative one - a placement's need may be negative where a ready pool VM serves another
    workgroup's claim (`Candidate.new_disk_mib`), so no number can stand for a refusal."""

    REFUSED = "refused"


REFUSED: Final = Refusal.REFUSED


def session_room_mib(figures: Mapping[str, int], reserved: Reserved = NONE) -> int | Refusal | None:
    """The disk a new session VM may still be promised on the device: the container's room less every reservation - a
    session disk lands in the container alone, and the work image's clone base never applies to it. None without
    measured figures; `REFUSED` for incomplete ones and beside figures the reservation was not judged against
    (`Reserved.measured`: a heartbeat between the two reads, or an image build's promise beside no measured figures,
    which the caller's fallback to the free disk would otherwise admit without): every caller answers it before it
    compares anything, and no need, however small, fits it."""
    if (any(key in figures for key in MEASURED) and incomplete(figures)) or not reserved.measured(figures):
        return REFUSED
    return binding_room_mib(figures, work=False, reserved_container_mib=reserved.container_mib)
