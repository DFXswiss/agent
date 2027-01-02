"""The room a device gives a new VM, and what the hub promised on a device since it measured (ADR-2928,
contracts/changes/DISK-FREE.md, #1855; ADR-1191: one statement over the devices asked).

The runner measures, the hub decides (rule E-76), by one rule for every device (KONZEPT E-84 point 1, the owner's
decision of 2026-12-26): what is really free now, less a fixed reserve, less what the hub promised since the
measurement. Nothing here is a worst case and nothing is a count: what the disks could still grow to decides nothing,
and neither does a number of slots, sessions or VMs.

- **Disk**: the measured free space of a volume less its reserve (`reserve_mib`) less the promises (`reservations`). A
  new VM is charged with what one really takes at its start (`start_mib`), not with the size it could reach; the runner
  gives space back before the reserve is used up, and its next measurement shows it.
- **RAM**: the promises since the measurement (`Reserved.memory_mib`), which `agent_hub.scheduler.core` subtracts from
  the measured free RAM. Every promised VM costs its memory plus its share of the host (`VM_HOST_MIB`), as the device
  counts it.
- **What the device starts** (ADR-5880 section 4): the RAM of the VMs it was creating at its report is out of its free
  RAM already; the disk they are charged it reports beside the free space (`CONTAINER_STARTING`), and a new session VM
  counts it (`session_room_mib`), so the device refuses only when it changed after its last report.

Both the work start (`agent_hub.capacity.disk`, `capacity.starts`) and the session placement
(`agent_hub.scheduler.core.Candidate.fit`, `scheduler.load.candidates`) use it; it imports only the leaf modules
`agent_hub.vm_size`, `agent_hub.agents.combinations`, `agent_hub.images.states`, `scheduler.counters`,
`scheduler.occupancy` and `scheduler.sessionroom`, so the scheduler's core and the capacity package both
depend on it. The runner's last physical check computes the same room with the same constants
(`agent_runner.vm.diskfit`).
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from enum import Enum
from typing import Any, Final

from agent_hub import vm_size
from agent_hub.agents.combinations import CLAUDE_CODE
from agent_hub.images.states import LIVE_SQL as IMAGE_LIVE_SQL
from agent_hub.scheduler import counters, occupancy, sessionroom

CONTAINER_FREE = "disk_container_free_mib"
CONTAINER_GROWTH = "disk_container_growth_mib"
WORK_FREE = "disk_work_free_mib"
WORK_GROWTH = "disk_work_growth_mib"
MEASURED = (CONTAINER_FREE, CONTAINER_GROWTH, WORK_FREE, WORK_GROWTH)
"""The measured disk figures of a heartbeat (contracts/changes/DISK-MEASURED.md, `agent_runner.vm.diskfit`): free space
and the growth the disks may still take, per volume. The growth is shown and decides nothing (ADR-2928); the hub alone
computes a room from the free space (`binding_room_mib`)."""
CONTAINER_SIZE = "disk_container_size_mib"
CONTAINER_STARTING = "disk_container_starting_mib"
"""What the VMs the device was starting at its measurement are charged in the container (each by `start_mib`): the free
space does not show them yet (contracts/changes/VM-REFUSAL.md); absent from an older runner."""
VM_HOST_MIB = 208
"""The host share of every VM beside its memory (the runner's constant is the same,
`agent_runner.vm.capacity.VM_HOST_MIB`): the device admits a VM only with it."""
START_MIB = 16 * 1024
"""What a new or restarted VM is charged at most until a measurement holds it: the largest session VM measured on
2026-12-26 held 15.8 GiB (the runner's constant is the same)."""
RESERVE_DIVISOR = 10
RESERVE_MIN_MIB = 20 * 1024
"""The reserve of a volume (`reserve_mib`; the runner's constants are the same): the largest device lost 67.5 GiB in
two hours (measured 2026-12-26), and the runner gives space back before it is used up."""
ROOM = "workvm_disk_room_mib"
RECLAIM = "workvm_disk_reclaim_mib"
POOL = "workvm_disk_pool_mib"
MAX = "workvm_disk_max_mib"
BASE = "workvm_disk_base_mib"
KEYS = (ROOM, RECLAIM, POOL, MAX, BASE)
"""The disk figures of a heartbeat's capacity (contracts/common.json `capacity`), read by the work start's judgement
(`agent_hub.capacity.disk`, which names them from here) and stamped with a measurement (`STAMPED`). The room, what a
start takes back and the pool count only for a runner before DISK-MEASURED.md: space a VM would give back is free once
the device gave it back and measured it."""


def footprint_mib(memory_mib: int) -> int:
    """The RAM one VM of `memory_mib` takes on its device: its memory and its host share (`VM_HOST_MIB`), what the
    device's own check asks for (`agent_runner.vm.capacity.vm_footprint_mib`)."""
    return memory_mib + VM_HOST_MIB


def start_mib(disk_mib: int) -> int:
    """The disk a new or restarted VM of `disk_mib` is charged until a measurement holds it: at most `START_MIB`."""
    return min(disk_mib, START_MIB)


def reserve_mib(size_mib: int = 0) -> int:
    """The space of a volume of `size_mib` that no new VM is placed into: a tenth, at least `RESERVE_MIN_MIB` (also
    for a volume of unknown size)."""
    return max(size_mib // RESERVE_DIVISOR, RESERVE_MIN_MIB)


def binding_room_mib(
    figures: Mapping[str, int], *, work: bool, reserved_container_mib: int = 0, reserved_work_mib: int = 0
) -> int | None:
    """The disk a new VM may still be promised on the device, from its measured figures, the reserve and the hub's own
    reservations not yet in them; None for a device that reports none of them (a runner before DISK-MEASURED.md).

    Per volume: the free space less the reserve and every reservation; for a VM on the work volume (`work`) while that
    volume has a limit of its own, also the work volume's free space less its reserve and the reservations that land on
    it - a session disk outside the work volume is charged to the container alone. The smaller of them binds."""
    rooms = volume_rooms(
        figures, work=work, reserved_container_mib=reserved_container_mib, reserved_work_mib=reserved_work_mib
    )
    return None if rooms is None else min(rooms.values())


def complete(figures: Mapping[str, Any]) -> bool:
    """Measured disk figures a judgement may read a room from: they hold the container's free space. The one
    definition, also of the statement that releases an image build's promise (`IMAGE_RESERVED_SQL`, `_COMPLETE_SQL`)."""
    return CONTAINER_FREE in figures


def incomplete(figures: Mapping[str, Any]) -> bool:
    """Measured figures without the container's free space (a runner that broke the contract, or a cut heartbeat): no
    room is read from them, and none is guessed."""
    return any(key in figures for key in MEASURED) and not complete(figures)


def volume_rooms(
    figures: Mapping[str, int], *, work: bool, reserved_container_mib: int = 0, reserved_work_mib: int = 0
) -> dict[str, int] | None:
    """The room of every volume a new VM's disk lands on (`binding_room_mib`): `container`, and `work` for a VM on
    the work volume while it has a limit of its own; None without measured figures."""
    if not complete(figures):
        return None
    reserve = reserve_mib(figures.get(CONTAINER_SIZE, 0))
    rooms = {"container": figures[CONTAINER_FREE] - reserve - reserved_container_mib}
    if work and WORK_FREE in figures:
        rooms["work"] = figures[WORK_FREE] - reserve_mib() - reserved_work_mib
    return rooms


@dataclass(frozen=True)
class Reserved:
    """What the hub promised on a device that its last measurement does not hold (`reservations`), in MiB of disk and
    of RAM: the work starts granted there and the live placed test runs and work VMs placed there (ADR-1776; they land
    on the work volume and in the container) - with the switch `central_images` also the disk of the live builds of VM
    images placed there (`IMAGE_RESERVED_SQL`) -, the session VMs created there and the session VMs its placed sessions
    still wait for (both the container alone). Every placement counts all of it, whatever its workgroup."""

    work_mib: int = 0
    session_mib: int = 0
    pending: tuple[tuple[str, int, int], ...] = ()
    """Per workgroup and program with sessions placed on the device that need a new session VM and whose VM is not known
    yet, for at most `PENDING` after their placement: the disk and the RAM of the VMs they wait for together
    (`sessionroom.vms_for`), `(wg_id, disk, RAM)`. A session that joins a running VM (`hub.session.join_vm_id`) is
    charged nothing (ADR-3028)."""
    booked_memory_mib: int = 0
    """The part of the RAM of `pending` that the bookings hold as well: the VMs its children wait for, which
    `agent_hub.operations.placement.booked_mib` books by the same rule."""
    restarts: tuple[tuple[str, int, int], ...] = ()
    """The stopped session VMs a session just placed or resumed names, each `(vm_id, disk, RAM)`, for at most `PENDING`:
    their restart takes room no measurement holds yet (review 2 of #1855)."""
    work_memory_mib: int = 0
    """The RAM of the work starts, runs and work VMs behind `work_mib` (without the image builds)."""
    session_memory_mib: int = 0
    """The RAM of the session VMs behind `session_mib`."""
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
    image_cpus: int = field(default=0, compare=False)
    """The cores of the same live image builds, which every judgement of CPU counts beside the measured use
    (`agent_hub.scheduler.core.Candidate.cpu_short`); 0 while the hub counts no image build. Not part of the comparison
    of two reservations."""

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
    def container_mib(self) -> int:
        """The disk of every promise: all of them land in the container."""
        return (
            self.work_mib
            + self.session_mib
            + sum(disk for _, disk, _ in self.pending)
            + sum(disk for _, disk, _ in self.restarts)
        )

    @property
    def unbooked_memory_mib(self) -> int:
        """The RAM of the promises no booking holds (`agent_hub.capacity.room.booked_many`, which counts the open grants
        and the children itself): the session VMs created, awaited and restarted, and the image builds."""
        return (
            self.session_memory_mib
            + sum(ram for _, _, ram in self.pending)
            - self.booked_memory_mib
            + sum(ram for _, _, ram in self.restarts)
            + self.image_memory_mib
        )

    @property
    def memory_mib(self) -> int:
        """The RAM of every promise."""
        return self.work_memory_mib + self.unbooked_memory_mib + self.booked_memory_mib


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
_LIVE_RUN = "('placed','accepted','running')"
"""The live states of a placed test run's attempt (`hub.run_placement`, the predicate of `run_placement_target`)."""


def _sums(alias: str) -> str:
    """The charged disk (`start_mib`) and the RAM (`footprint_mib`) of the rows `alias` of a promise, summed."""
    return (
        f"coalesce(sum(least(coalesce({alias}.disk_mib, 0), {START_MIB})), 0) AS disk,"
        f" coalesce(sum({alias}.memory_mib + {VM_HOST_MIB}), 0) AS ram"
    )


RESERVED_SQL = (
    # the sessions placed on a device within `PENDING` that need a new VM not known yet, per device by the index
    # `session_vm_awaited` alone (`OFFSET 0`: over many devices the planner walked every live session instead)
    "WITH awaited AS MATERIALIZED (SELECT s.* FROM unnest(%(ids)s::uuid[]) i (id) CROSS JOIN LATERAL (SELECT s.id,"
    " s.device_id, s.wg_id, s.task_id, s.state, s.parent_session_id FROM hub.session s"
    f" WHERE s.device_id = i.id AND s.vm_id IS NULL AND s.state IN ({_PENDING})"
    " AND coalesce(s.placed_at, s.created_at) > %(pending)s AND s.join_vm_id IS NULL OFFSET 0) s),"
    # their workgroups and programs, and how many of them are children, whose RAM the bookings hold: joined and grouped
    # once for all devices
    " waiting AS MATERIALIZED (SELECT s.device_id, s.wg_id, count(*) AS waiting,"
    " count(*) FILTER (WHERE s.parent_session_id IS NOT NULL AND s.state <> 'stopping') AS booked FROM awaited s"
    " LEFT JOIN hub.session_combination sc ON sc.session_id = s.id"
    " LEFT JOIN hub.task_combination tc ON tc.task_id = s.task_id"
    f" GROUP BY s.device_id, s.wg_id, coalesce(sc.agent_program, tc.agent_program, '{CLAUDE_CODE}')),"
    " named AS (SELECT q.device_id,"
    " array_agg(q.wg_id::text || ':' || g.session_vm_cpus || ':' || q.waiting || ':' || q.booked) AS list"
    " FROM waiting q JOIN hub.wg g ON g.id = q.wg_id GROUP BY q.device_id)"
    " SELECT d.id::text, w.disk + r.disk + p.disk, w.ram + r.ram + p.ram, v.disk, v.ram, coalesce(n.list, '{}'),"
    f" {vm_size.class_sql('d')}, (d.capacity->>'vm_memory_budget_mib')::bigint,"
    # the stopped session VMs a session placed or resumed within `PENDING` names: the device's few stopped VMs
    # (`vm_device_stopped`), each probed for such a session by its own index (`session_vm_occupying`)
    " (SELECT coalesce(array_agg(o.id || ':' || coalesce(o.disk_gib, 0) || ':' || coalesce(o.memory_mib, 0)), '{}')"
    " FROM hub.vm o WHERE o.device_id = d.id AND o.state = 'stopped' AND EXISTS (SELECT 1 FROM hub.session s"
    f" WHERE s.vm_id = o.id AND s.vm_id IS NOT NULL AND s.state IN ({_PENDING})"
    " AND (coalesce(s.placed_at, s.created_at) > %(pending)s OR (SELECT t.received_at FROM hub.session_transition t"
    " WHERE t.session_id = s.id ORDER BY t.seq DESC LIMIT 1) > %(pending)s)))"
    " FROM hub.device d"
    f" CROSS JOIN LATERAL (SELECT {_sums('x')} FROM hub.work_start x WHERE x.caller = d.id"
    f" AND x.granted_at > {_SINCE} AND x.granted_at > %(floor)s) w"
    # a placed test run reserves on its target, not on the caller of its ticket (ADR-1776): its live attempts placed
    # there since the measurement (`run_placement_target`, the few live attempts of the device)
    f" CROSS JOIN LATERAL (SELECT {_sums('x')} FROM hub.run_placement x WHERE x.target = d.id"
    f" AND x.state IN {_LIVE_RUN} AND x.created_at > {_SINCE} AND x.created_at > %(floor)s) r"
    # so does a placed work VM (ML-18, `agent_hub.workplace.store.place`, which sets no `granted_at`): its live
    # placements on the device since the measurement (`work_placement_target`); one whose VM is stopped keeps its disk
    # and holds no RAM, and one that is resumed counts from its resume
    " CROSS JOIN LATERAL (SELECT"
    f" coalesce(sum(least(coalesce(x.disk_mib, 0), {START_MIB})), 0) AS disk,"
    f" coalesce(sum(x.memory_mib + {VM_HOST_MIB}) FILTER (WHERE x.state <> 'stopped'), 0) AS ram"
    " FROM hub.work_placement x WHERE x.target = d.id AND x.state IN ('placed','accepted','running','stopped')"
    f" AND coalesce(x.resumed_at, x.created_at) > {_SINCE} AND coalesce(x.resumed_at, x.created_at) > %(floor)s) p"
    # a VM counts from its first report or from when it got its workgroup - a pool VM a session took (#1855)
    f" CROSS JOIN LATERAL (SELECT coalesce(sum(least(coalesce(x.disk_gib, 0) * 1024, {START_MIB})), 0) AS disk,"
    f" coalesce(sum(x.memory_mib + {VM_HOST_MIB}), 0) AS ram FROM hub.vm x WHERE x.device_id = d.id"
    f" AND coalesce(x.taken_at, x.created_at) > {_SINCE} AND coalesce(x.taken_at, x.created_at) > %(floor)s"
    " AND x.state <> 'deleted') v"
    " LEFT JOIN named n ON n.device_id = d.id WHERE d.id = ANY(%(ids)s::uuid[])"
)
"""Per device the disk (each VM charged by `start_mib`) and the RAM (each by `footprint_mib`): of the work starts
granted since its capacity last changed (`hub.work_start.granted_at`, index `work_start_granted_at`; a ticket judged
again loses its grant time, a closed one keeps it), of the live attempts of placed test runs on it placed since then
(`hub.run_placement.created_at` by `run_placement_target`; an attempt that ended frees its VM's room, ADR-1776),
of the live placements of work VMs on it placed or resumed since then (`hub.work_placement.created_at` and
`resumed_at` by `work_placement_target`, ML-18; the ticket of such a placement has no `granted_at`; a stopped VM counts
its disk without its RAM) and of its session VMs created or given a workgroup since then (`taken_at`, the time a pool VM
was taken by a session, else `created_at`; index `vm_device_counted` of the live rows). A device that says when it measured (`MEASURED_AT`, review 2 of #1855) holds what
was granted or created before that time less `SKEW`; one that does not, what came before the hub received its capacity
(`hub.device.updated_at`, which moves with every changed capacity, `agent_hub.stream.presence.heartbeat`): a heartbeat
measured before a grant but received after it never ends that grant's reservation. A VM is counted here until the first
measurement that holds it, and for at most `SKEW` beside it - on the safe side. Besides, every workgroup with sessions
of a program placed on the device that need a new VM not known yet (`vm_id` and `join_vm_id` NULL, index
`session_vm_awaited`) reserves the session VMs of its size on the device's class that hold them, and every stopped VM a
session just placed or resumed names reserves its restart - each for at most `PENDING`: a session that hangs without a
VM longer holds no room (ADR-2928), and the hub places it elsewhere. A grant whose start never cloned counts until that
next change - on the safe side -, but never longer than `WINDOW`: the floor `%(floor)s` is also what kept the statement
within 100 ms (ADR-1191) - against the correlated bound alone the planner guessed a thousand grants per device, and at
300 devices the plan's JIT compilation took 93 of 99 ms for some 6 ms of index probes."""
WINDOW = timedelta(minutes=10)
"""How long a grant or a new session VM counts at most (`RESERVED_SQL`): a device reports every 15 seconds, so a VM's
room is in its measurement within a minute; a grant whose VM never came (refused, lapsed) frees its room then."""
CHILD_VM_MIB = 8192
"""The RAM of a session VM of unknown size (`agent_hub.operations.placement.CHILD_MIB`, the same number)."""
PENDING_SECONDS = 120
PENDING = timedelta(seconds=PENDING_SECONDS)
"""How long a placed session without a VM, or a stopped VM it restarts, reserves room at most (`RESERVED_SQL`), from its
placement: the time after which the hub's watchdog takes a placed session that did not start off the device
(`agent_hub.failover.watchdog.PLACE_SECONDS`, `requested`)."""
_COMPLETE_SQL = f"d.capacity ? '{CONTAINER_FREE}'"
"""`complete` of the stored capacity `d.capacity`, rendered from the same name."""
_IMAGE_RAM_UNSEEN = (
    "(b.started_at IS NULL OR NOT EXISTS (SELECT 1 FROM hub.device_presence p"
    " WHERE p.device_id = b.device_id AND p.last_heartbeat_at > b.started_at))"
)
"""A live image build `b` whose RAM and CPU the device's report does not show yet: its VM has not started, or no
heartbeat came after its start (`hub.device_presence.last_heartbeat_at`, the device's primary key).
`IMAGE_RESERVED_SQL` asks the same (`_IMAGE_UNSEEN_JOINED`) of the device's one presence row it joins, so it probes that
row once per device and not once per build."""
_IMAGE_UNSEEN_JOINED = "(b.started_at IS NULL OR (p.last_heartbeat_at > b.started_at) IS NOT TRUE)"
IMAGE_RESERVED_SQL = (
    "SELECT d.id::text, i.disk, d.capacity, i.ram, i.cpus FROM hub.device d"
    " LEFT JOIN hub.device_presence p ON p.device_id = d.id CROSS JOIN LATERAL"
    " (SELECT coalesce(sum(b.disk_mib) FILTER (WHERE b.started_at IS NULL"
    f" OR NOT coalesce(d.capacity ? '{MEASURED_AT}' AND {_COMPLETE_SQL}, false)"
    f" OR b.started_at > {_SINCE}), 0) AS disk,"
    f" coalesce(sum(b.memory_mib) FILTER (WHERE {_IMAGE_UNSEEN_JOINED}), 0) AS ram,"
    f" coalesce(sum(b.cpus) FILTER (WHERE {_IMAGE_UNSEEN_JOINED}), 0) AS cpus"
    f" FROM hub.vm_image_build b WHERE b.device_id = d.id AND b.state IN ({IMAGE_LIVE_SQL})) i"
    " WHERE d.id = ANY(%(ids)s::uuid[])"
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
figures lack the container's free space (none, or only the legacy room), since no room can hold the build's disk on
them. A build VM lands on the work volume
and in the container, as a placed work VM. Read only while the hub counts the image builds
(`agent_hub.scheduler.occupancy.counting_images`, the switch `central_images`), as a statement of its own, so the
statements of the switch off are those of before, byte for byte; one row per asked device, its live builds read once
for all three sums by the partial index `vm_image_build_device`, as many as the device's CPU, RAM and disk took - read
once per sum instead, 250 builds on one of 300 devices took 107 ms (ADR-1191). Its disk is kept apart as well
(`Reserved.image_mib`): while it is above 0, only measured disk figures admit what consumes the reservation. The last
two columns are the RAM (`hub.vm_image_build.memory_mib`, `Reserved.image_memory_mib`) and the cores
(`hub.vm_image_build.cpus`, `Reserved.image_cpus`) of the same live builds that the device's report does not show yet: a
build whose VM has not started, and a started one until a heartbeat after its start
(`hub.device_presence.last_heartbeat_at`, the device's primary key), as a child placed there counts
(`agent_hub.operations.placement.booked_mib`)."""
IMAGE_MEMORY_SQL = (
    "SELECT b.device_id::text, coalesce(sum(b.memory_mib), 0), sum(b.cpus) FROM hub.vm_image_build b"
    f" WHERE b.device_id = ANY(%(ids)s::uuid[]) AND b.state IN ({IMAGE_LIVE_SQL}) AND {_IMAGE_RAM_UNSEEN}"
    " GROUP BY b.device_id"
)
"""The RAM and the cores of `IMAGE_RESERVED_SQL` alone: per device that has any, those of its live image builds its
report does not show yet, read again under the placement lock by an admission whose candidates were judged before it
(`image_memory`, the moves of `agent_hub.capacity.room.pick` and `agent_hub.capacity.balance.consider`). The live
builds of the asked devices by the partial index `vm_image_build_device`, each with one probe of the primary key of
`hub.device_presence`."""
STAMPED = (CONTAINER_FREE, CONTAINER_SIZE, CONTAINER_STARTING, WORK_FREE, *KEYS, MEASURED_AT)
"""The figures of a stored capacity that decide a judgement of disk (`stamp`): the free space of the volumes, the
container's size (its reserve), the disk of the VMs being started, every other disk figure the judgement reads (`KEYS`:
the clone base, the largest disk, what a start takes back and the pool) and the time of the measurement."""


def stamp(figures: Mapping[str, Any]) -> tuple[tuple[str, int], ...]:
    """The disk figures of `figures` (a stored capacity, or a candidate's optional figures, which `Capacity.of` read
    from it the same way, `counters.count`): its `STAMPED` figures, so a judgement can tell whether two reads saw the
    same figures (`Reserved.image_figures`)."""
    return tuple((key, counters.count(figures[key])) for key in STAMPED if key in figures)


def reservations(connection: Any, devices: Iterable[str], now: datetime) -> dict[str, Reserved]:
    """`Reserved` of every device of `devices` at the hub clock `now` (`RESERVED_SQL`, one statement); a device not
    found reserves nothing."""
    ids = sorted(set(devices))
    if not ids:
        return {}
    params = {"ids": ids, "floor": now - WINDOW, "pending": now - PENDING, "skew": SKEW.total_seconds()}
    # both go out before the first answer is read: in a pipeline (`agent_hub.operations.register`) one wait for the two
    reserved = connection.execute(RESERVED_SQL, params)
    images: dict[str, tuple[int, tuple[tuple[str, int], ...], int, int]] = {}
    none = (0, (), 0, 0)
    if occupancy.counting_images():  # the live image builds' disk, RAM and CPU, only switched on
        found = connection.execute(IMAGE_RESERVED_SQL, params).fetchall()
        images = {str(row[0]): (int(row[1]), stamp(row[2] or {}), int(row[3]), int(row[4])) for row in found}
    rows = reserved.fetchall()
    return {
        str(row[0]): Reserved(
            work_mib=int(row[1]) + images.get(str(row[0]), none)[0],
            session_mib=int(row[3]),
            pending=_pending(row[5], row[6], row[7]),
            booked_memory_mib=_booked(row[5], row[6], row[7]),
            restarts=_restarts(row[8]),
            work_memory_mib=int(row[2]),
            session_memory_mib=int(row[4]),
            image_figures=images[str(row[0])][1] if str(row[0]) in images else None,
            image_mib=images.get(str(row[0]), none)[0],
            image_memory_mib=images.get(str(row[0]), none)[2],
            image_cpus=images.get(str(row[0]), none)[3],
        )
        for row in rows
    }


def image_memory(connection: Any, devices: Iterable[str]) -> dict[str, tuple[int, int]] | None:
    """The RAM and the cores of the live image builds on each of `devices` that its report does not show yet
    (`IMAGE_MEMORY_SQL`, one statement; a device without such a build is absent), for an admission that holds the
    placement lock and judged its candidates by reservations read before it: both are then read under the lock like
    every other booking. None, without a statement, while the hub counts no image build (`occupancy.counting_images`,
    the switch `central_images` off): `Reserved.image_memory_mib` and `Reserved.image_cpus` are 0 then, so the
    judgement is the one before."""
    ids = sorted(set(devices))
    if not occupancy.counting_images():
        return None
    if not ids:
        return {}
    rows = connection.execute(IMAGE_MEMORY_SQL, {"ids": ids}).fetchall()
    return {str(device): (int(memory), int(cpus)) for device, memory, cpus in rows}


class Reads:
    """The disk reservations of one call (`reservations`), each device's read at most once (V23 of the hub call
    inventory): for a caller that takes the placement lock (`agent_hub.scheduler.occupancy.lock`) before it makes one,
    the work start's judgement (`agent_hub.capacity.starts`, `agent_hub.workplace.store`), whose reads of the same
    devices in the same transaction otherwise make the statement up to four times per call (V23: four in a main
    session's admission, three on the disk paths, the due poll, a pinned start without a grant and a work VM placed
    anywhere, two for a placed run). Every promise of disk the hub makes - a grant, a placed run, a placed work VM, a
    session placement - is written under that lock, so a read after it already sees each of them, and the read stays
    the deciding one (#1855, ADR-1452). The one exception is the resume of a stopped placed work VM
    (`agent_hub.workplace.store.RESUME_SQL`), which chooses no device and takes no placement lock: its disk is on the
    target already, and the target's physical check decides about the room. A later read could only add a device's own
    report, which moves a promise into its measurement. Each read asks only the devices not read yet, at the one hub
    clock `now`."""

    def __init__(self, connection: Any, now: datetime) -> None:
        self._connection = connection
        self.now = now
        self._read: set[str] = set()
        self._found: dict[str, Reserved] = {}

    def of(self, devices: Iterable[str]) -> dict[str, Reserved]:
        """`reservations(connection, devices, now)`, reading only the devices not read before."""
        wanted = sorted(set(devices))
        missing = [device for device in wanted if device not in self._read]
        if missing:
            self._found.update(reservations(self._connection, missing, self.now))
            self._read.update(missing)
        return {device: self._found[device] for device in wanted if device in self._found}


def _restarts(found: Iterable[str]) -> tuple[tuple[str, int, int], ...]:
    """`Reserved.restarts` from `vm_id:disk_gib:memory_mib` of the statement, in MiB (`start_mib`, `footprint_mib`)."""
    return tuple(
        (vm, start_mib(int(gib) * 1024), footprint_mib(int(ram)))
        for vm, gib, ram in (item.rsplit(":", 2) for item in found)
    )


def _pending(found: Iterable[str], vm_class: object, budget_mib: int | None) -> tuple[tuple[str, int, int], ...]:
    """`Reserved.pending` from `wg:cores:waiting:booked` of the statement on a device of `vm_class` with the VM memory
    budget `budget_mib`: per workgroup and program the disk (`vm_size.disk_gib`, `start_mib`) and the RAM
    (`vm_size.memory_mib`, `footprint_mib`) of the session VMs its sessions wait for; none on a device without a class,
    which takes no placement."""
    if vm_class not in vm_size.CLASSES:
        return ()
    name = str(vm_class)
    rows = []
    for wg, cpus, waiting, _booked_too in (item.split(":") for item in sorted(found)):
        memory = vm_size.memory_mib(int(cpus), name, budget_mib)
        vms = sessionroom.vms_for(int(waiting), int(cpus), memory)
        disk = start_mib(vm_size.disk_gib(int(cpus), name) * 1024)
        rows.append((wg, vms * disk, vms * footprint_mib(memory)))
    return tuple(rows)


def _booked(found: Iterable[str], vm_class: object, budget_mib: int | None) -> int:
    """`Reserved.booked_memory_mib` from the same rows as `_pending`: per workgroup and program the RAM of the session
    VMs its waiting children need, which the bookings hold."""
    if vm_class not in vm_size.CLASSES:
        return 0
    rows = [item.split(":") for item in found]
    return sum(new_vms_mib(int(children), int(cpus), vm_class, budget_mib) for _wg, cpus, _all, children in rows)


def new_vms_mib(sessions: int, cpus: int, vm_class: object, budget_mib: int | None) -> int:
    """The RAM of the new session VMs of `cpus` cores that `sessions` sessions of one workgroup and program wait for on
    a device of `vm_class` with the VM memory budget `budget_mib` (`sessionroom.vms_for`), each with its host share
    (`footprint_mib`); `CHILD_VM_MIB` of memory per VM on a device without a class."""
    memory = vm_size.memory_mib(cpus, str(vm_class), budget_mib) if vm_class in vm_size.CLASSES else CHILD_VM_MIB
    return sessionroom.vms_for(sessions, cpus, memory) * footprint_mib(memory)


class Refusal(Enum):
    """The answer of `session_room_mib` that is no room: the figures may not be judged at all. Kept apart from every
    room, also a negative one, so no number can stand for a refusal."""

    REFUSED = "refused"


REFUSED: Final = Refusal.REFUSED


def session_room_mib(figures: Mapping[str, int], reserved: Reserved = NONE) -> int | Refusal | None:
    """The disk a new session VM may still be promised on the device: the container's room less every reservation and
    less the VMs the device was starting at its measurement (`CONTAINER_STARTING`, which the device's own check
    subtracts, `agent_runner.vm.diskfit.Figures.room_mib`) - a session disk lands in the container alone, and the work
    image's clone base never applies to it. A VM the hub promised a moment ago and the device starts already counts in
    both until the promise leaves the window (`SKEW`): on the safe side, as for the RAM. None without
    measured figures; `REFUSED` for incomplete ones and beside figures the reservation was not judged against
    (`Reserved.measured`: a heartbeat between the two reads, or an image build's promise beside no measured figures,
    which the caller's fallback to the free disk would otherwise admit without)."""
    if incomplete(figures) or not reserved.measured(figures):
        return REFUSED
    taken = reserved.container_mib + figures.get(CONTAINER_STARTING, 0)
    return binding_room_mib(figures, work=False, reserved_container_mib=taken)
