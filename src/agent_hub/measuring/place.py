"""The placement of the VMs of the measuring runs (ADR-2852), the job `measuring.place`.

One pass, outside of any request:

1. `_watch` ends the placements nobody waits for any longer (`rules.silent`): a VM its device never started waits for
   another device, one whose device went offline or that stayed silent is lost.
2. `store.settle` moves the runs on whose jobs have ended, then `store.give_up` ends the jobs no device had room for and
   those of a run past its last limit: also the ones `settle` just made, so none of such a run is placed. The next pass
   moves on a run whose last jobs it ended.
3. `_place` puts the waiting jobs on devices, each in a transaction of its own under the placement lock, which it only
   tries, the global audit lock before it (`occupancy.tried`), so no statement waits for another transaction. A held
   lock leaves the rest to the next pass. The placement itself asks for the last limit of the run once more, at the time
   of its own transaction (`store.place`): one that passed since step 2 leaves the job to the next pass, which ends it.

A device is chosen as for every VM without a session (`agent_hub.centralbuilds.store.ranked_device`) among the
platform's runner devices that serve the workgroup of the organization's task (`agent_hub.measuring.settings`), never
one of the organization's own devices, and under these rules:

- **People first:** the share `free_percent` of the device's VM memory stays free; the memory the hub promised there
  since the device's last report (`agent_hub.scheduler.diskroom.Reserved`) counts as used. A VM that gets the whole
  memory of its device (`vm_size.takes_budget`) can leave no share: it goes only to a device that holds no VM at all.
- **Bounds** (`settings.Bounds`): only so many measuring VMs with only so many cores are placed at the same time, on one
  device (`_joins`) and in all for the organization (`_reached`), whatever their kind and by day as by night. A device
  that hosts VMs of several organizations gives what the strictest of their settings and of the one that comes allows.
  A VM with more cores than one device may give by the setting of its own organization, a large one, is still measured:
  alone among the measuring VMs of its device, on at most `LARGE_DEVICES` devices of the platform at a time, and counted
  in full in all, which no setting has below the largest VM (`settings.LEAST_TOTAL_CORES`).
- **A device stays for the CI** (`stays` of `_admits`): a VM of the largest size of its device's class takes the whole
  device (`_whole`), at most one at a time. Such a VM, and a large one beside another large one, is placed only while a
  further online device of the workgroup that runs CI checks and test runs (`serving`) hosts no large measuring VM.
- **A VM the hub gave up counts until it has ended** (`_hosted`): after a stop, and when its device went offline, the
  device ends the VM once it reads its orders again and then writes the `ended` row of the VM (`ci.job`). Until the hub
  holds that row the VM counts as a placed one, at most `rules.SILENT` after its start: no VM lives longer.
- **CI checks and test runs first** (`agent_hub.measuring.precedence`): no measuring VM goes to a device that could run
  a CI check or a test run that waits.
- **A run always gets its turn** (`_turns`): a VM of the guaranteed share of its organization (`Bounds.guaranteed`)
  goes to such a device all the same when no other one takes it, but only while no measuring VM of any organization is
  there and none ended there within `FREED`. So those that are there leave it together, and what waits has that time to
  take it before the next one comes. Every other rule holds for it too.
- **An urgent renewal goes before test runs** (`_preferred`): the VMs that renew a row which is soon too old
  (`renewal.urgent`) come first in a pass (`store.waiting`). While no free device takes one, it goes to a device that
  test runs alone wait for, without the pause and beyond the guaranteed share, on one device per run, and so per
  repository, at a time. A CI check keeps its turn but for the guaranteed share, which an urgent VM has like every
  other, every other rule holds for it too, and nothing ends for it: it waits until the device has room. Whether it is
  still urgent is asked again under the placement lock (`renewal.still_urgent`): one whose row somebody renewed since
  the pass read what waits is left to the next pass. The run of the night has no such VM.
- **The repositories take turns** (`_in_turn`): after the urgent VMs and those that enter results, each repository gets
  one VM after the other, however long its VMs take or how many it has: the one that had its turn longest ago comes
  first (`store.waiting`), also over the passes. Within a repository the VM whose row is oldest comes first. A
  repository none of whose VMs finds a device leaves its turn to the next one and keeps its place for the next pass.
- **Undistorted times:** a VM that measures endpoints goes to a device with a low load and without another measuring VM,
  and no other measuring VM joins it there. People's work may still arrive beside it, so the VM checks itself for a
  disturbance and reports a disturbed row as not finished.
"""

from __future__ import annotations

import time
from collections import deque
from collections.abc import Callable, Iterable, Iterator, Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

from agent_hub import signals, vm_size
from agent_hub.audit.chain import AuditHeld
from agent_hub.centralbuilds.store import owners, ranked_device, refusal_hold
from agent_hub.ciplace.store import FEATURE as CI_CHECKS
from agent_hub.ciplace.store import SAMPLED_SQL, offline_since
from agent_hub.db.pool import transaction
from agent_hub.device.features import RUN_PLACED
from agent_hub.measuring import precedence, renewal, rules, settings, store
from agent_hub.scheduler import diskroom, load, occupancy
from agent_hub.sessions.effects import Effects
from agent_hub.stream.publish import hint

FEATURE = "ci.measuring"
"""Announced by a runner that hosts the VMs of the measuring runs."""
QUIET_SCORE = 50
"""The highest load score of a device that gets a VM that measures endpoints; one without a stored load gets none."""
LARGE_DEVICES = 2
"""The most devices of the platform that run a measuring VM with more cores than one device may give (ADR-2852, point
12): with one alone the large VMs of all repositories would take most of a day, one after the other."""
PER_PASS = 20
"""The most jobs one pass places: each takes the placement lock and reads the devices."""
FREED = timedelta(seconds=60)
"""How long a device a CI check or a test run waits for gets no measuring VM after one ended there: the time what waits
has to take it. The hub tries a waiting start again every 3 s (`agent_hub.capacity.starts.RETRY`), a CI controller asks
for room every few seconds and the job `ciplace.place` runs every 2 s, so each has several tries."""
RETRY_SECONDS = 0.5
PAUSE_SECONDS = 0.010
_ENDED = (
    "(SELECT true FROM hub.audit a WHERE a.org_id = j.org_id AND a.action = 'ci.job' AND a.detail->>'stage' = 'ended'"
    " AND a.target_id = 'ci:' || left(encode(sha256(convert_to(j.id::text, 'UTF8')), 'hex'), 24)"
    " || ':' || lpad(to_hex(g.placement), 8, '0') LIMIT 1)"
)
"""Whether the device wrote the end of the VM `g` the hub gave up, after it deleted the VM
(`agent_runner.ci.measuring`; the target of the row is that of `agent_runner.ci.central_build.target`). A scalar,
so that its plan stays the index `audit_org_target_action_newest`."""


class Gone(Exception):
    """The job does not wait any more as the pass read it: it is not urgent now, or a device would take it but a pass
    beside this one placed it, a stop holds it or its run is past its last limit (`store.place`). The next pass has its
    new place among those that wait."""


@dataclass(frozen=True)
class Hosted:
    """The measuring VMs of a device: their kinds and cores, the cores of those its capacity does not show yet, the
    organization of each with the bounds it has now, and its run, None for a VM the hub gave up."""

    kinds: tuple[str, ...] = ()
    cores: tuple[int, ...] = ()
    fresh: tuple[int, ...] = ()
    orgs: tuple[UUID, ...] = ()
    bounds: tuple[settings.Bounds, ...] = ()
    runs: tuple[UUID | None, ...] = ()

    @property
    def large(self) -> bool:
        """Whether one of them has more cores than a device may give by the setting of its own organization."""
        return any(cores > own.device_cores for cores, own in zip(self.cores, self.bounds, strict=True))


def _hosted(connection: store.Connection, now: datetime) -> dict[str, Hosted]:
    """The measuring VMs of every device that has one; an organization without a setting counts with the defaults."""
    rows = connection.execute(
        "SELECT p.device_id::text, array_agg(p.kind), array_agg(p.cores),"
        " coalesce(array_agg(p.cores) FILTER (WHERE p.fresh), '{}'), array_agg(p.org_id),"
        " array_agg(p.run_id) FROM (SELECT j.device_id, j.org_id, j.run_id, j.kind, j.cores,"
        f" j.started_at IS NULL OR j.started_at > {SAMPLED_SQL} AS fresh"
        " FROM hub.measuring_job j JOIN hub.device d ON d.id = j.device_id WHERE j.state = 'placed'"
        # every VM the hub gave up (`store._LEFT`); the first start in a job's list is its newest: the index holds it
        f" UNION ALL SELECT g.device_id, j.org_id, NULL::uuid, j.kind, j.cores, g.started_at > {SAMPLED_SQL}"
        " FROM hub.measuring_job j CROSS JOIN LATERAL unnest(j.left_devices, j.left_placements, j.left_starts)"
        " AS g (device_id, placement, started_at) JOIN hub.device d ON d.id = g.device_id"
        f" WHERE j.left_starts[1] > %(alive)s AND g.started_at > %(alive)s AND {_ENDED} IS NULL) p"
        " GROUP BY p.device_id",
        {"skew": diskroom.SKEW.total_seconds(), "alive": now - rules.SILENT},
    ).fetchall()
    kept = settings.bounds(connection, {org for row in rows for org in row[4]})
    return {
        device: Hosted(
            tuple(kinds),
            tuple(cores),
            tuple(fresh),
            tuple(orgs),
            tuple(kept.get(org, settings.Bounds()) for org in orgs),
            tuple(runs),
        )
        for device, kinds, cores, fresh, orgs, runs in rows
    }


def _own(org_id: UUID, hosted: Mapping[str, Hosted]) -> list[int]:
    """The cores of each measuring VM the organization has on all devices."""
    return [
        cores for there in hosted.values() for org, cores in zip(there.orgs, there.cores, strict=True) if org == org_id
    ]


def _reached(job: store.Job, bounds: settings.Bounds, hosted: Mapping[str, Hosted]) -> bool:
    """Whether the organization of the job uses in all what its bounds allow, so that the job has to wait."""
    own = _own(job.org_id, hosted)
    return len(own) >= bounds.total_vms or sum(own) + job.cores > bounds.total_cores


def _vacated(connection: store.Connection, now: datetime) -> set[str]:
    """The devices where a measuring VM ended within `FREED`. A VM lives at most `rules.SILENT`, so the starts of that
    time and of `FREED` before it hold every such end, and the index `measuring_job_begun` finds them.

    In two cases what waits has less than `FREED`. The first loss of a job with open rows, whoever reports it
    (`store.lost`), is no end of it: the job waits again without a device, so none is here. A VM the hub gives up while
    it may still run, by a stop or a second loss, counts from then, not from its own end, until which it is hosted
    (`_hosted`). Both are bounded: a job is repeated once at most, and a run is stopped once."""
    rows = connection.execute(
        "SELECT DISTINCT j.device_id::text FROM hub.measuring_setting m JOIN hub.measuring_job j ON j.org_id = m.org_id"
        " WHERE j.started_at > %s AND j.ended_at > %s AND j.device_id IS NOT NULL",
        (now - rules.SILENT - FREED, now - FREED),
    ).fetchall()
    return {row[0] for row in rows}


def _preferred(job: store.Job, hosted: Mapping[str, Hosted], awaited: precedence.Held) -> frozenset[str]:
    """The devices an urgent renewal takes before the test runs that wait for them, never before a CI check: any one
    while its run has no placed VM, the one all of them are on, and none beside two; no other VM has one."""
    if job.due_at is None:
        return frozenset()
    hosts = {device for device, there in hosted.items() if job.run_id in there.runs}
    if not hosts:
        return awaited.runs
    return awaited.runs & hosts if len(hosts) == 1 else frozenset()


def _turns(admits: Any, awaited: frozenset[str], *open_to: frozenset[str]) -> Any:
    """`admits` after the CI checks and test runs that wait for the devices `awaited`: the VM takes one of these only
    when no other device admits it, and only one of `open_to`, the first of these groups that has one: those an urgent
    renewal takes before the test runs, then those open to it as a VM of the guaranteed share. Any other VM has none."""

    def admitted(found: Any, classes: Any) -> Any:
        fitting = admits(found, classes)
        free = [candidate for candidate in fitting if candidate.device_id not in awaited]
        groups = ([candidate for candidate in fitting if candidate.device_id in devices] for devices in open_to)
        return free or next(filter(None, groups), [])

    return admitted


def _joins(job: store.Job, bounds: settings.Bounds, there: Hosted, *, large: int) -> bool:
    """Whether the bounds of one device leave room for the job beside the measuring VMs that are there. `bounds` are
    those of its own organization, `large` is how many devices run a VM with more cores than one device may give
    (module docstring, "Bounds")."""
    if job.cores > bounds.device_cores:
        return large < LARGE_DEVICES and not there.cores
    strict = (bounds, *there.bounds)
    return (
        not there.large
        and len(there.cores) < min(each.device_vms for each in strict)
        and sum(there.cores) + job.cores <= min(each.device_cores for each in strict)
    )


def _whole(cores: int, vm_class: str) -> bool:
    """Whether a VM of `cores` leaves nothing of a device of this class to others: it is of the class's largest size."""
    return cores >= vm_size.CLASSES[vm_class].cpus[-1]


def serving(
    connection: store.Connection, found: Iterable[Any], features: tuple[str, ...] = (CI_CHECKS, RUN_PLACED)
) -> frozenset[str]:
    """The online devices among the workgroup's (`found`) that announced all of `features`; without them those that take
    the CI checks and the test runs the hub places."""
    online = [
        candidate.device_id
        for candidate in found
        if candidate.online and not candidate.below_minimum and not candidate.unpaid and not candidate.refused
    ]
    rows = connection.execute(
        "SELECT id::text FROM hub.device WHERE id = ANY(%s::uuid[]) AND features @> %s::text[]",
        (online, list(features)),
    ).fetchall()
    return frozenset(row[0] for row in rows)


def _classes(connection: store.Connection, cores: int) -> tuple[dict[str, str], set[str]]:
    """The class of every device that hosts measuring VMs, and the devices left out: those whose class offers no VM of
    `cores`, and those without a class."""
    offered = vm_size.offered_sql("d", "%s::integer")
    rows = connection.execute(
        f"SELECT d.id::text, d.vm_class, {offered} IS TRUE FROM hub.device d WHERE %s = ANY(d.features)",
        (cores, FEATURE),
    ).fetchall()
    return {row[0]: row[1] for row in rows if row[1] in vm_size.CLASSES}, {row[0] for row in rows if not row[2]}


def _admits(
    job: store.Job,
    setting: settings.Setting,
    hosted: Mapping[str, Hosted],
    classes: Mapping[str, str],
    stay: frozenset[str],
) -> Any:
    """The rules of the module docstring over the candidates with room; `stay` are the devices of `serving`."""
    large = {device for device, there in hosted.items() if there.large}
    taken = any(
        _whole(cores, classes[device]) for device, there in hosted.items() if device in classes for cores in there.cores
    )

    def stays(device: str, vm_class: str) -> bool:
        """Whether a device stays for CI checks and test runs beside the job on this one."""
        whole = _whole(job.cores, vm_class)
        alone = not whole and (job.cores <= setting.bounds.device_cores or not large)
        return not (whole and taken) and (alone or bool(stay - large - {device}))

    def admitted(candidate: Any) -> bool:
        vm_class = classes.get(candidate.device_id)
        if vm_class is None:  # it hosts no measuring VMs
            return False
        there = hosted.get(candidate.device_id, Hosted())
        return (
            _joins(job, setting.bounds, there, large=len(large))
            and stays(candidate.device_id, vm_class)
            and _undistorted(job, there, candidate)
            and _leaves(job, there, candidate, vm_class, setting.free_percent)
        )

    return lambda found, _classes: [candidate for candidate in found if admitted(candidate)]


def _undistorted(job: store.Job, there: Hosted, candidate: Any) -> bool:
    """The module docstring's "Undistorted times" for the job on the candidate."""
    if job.kind == rules.TIME:
        return not there.kinds and candidate.load is not None and bool(candidate.load.score <= QUIET_SCORE)
    return rules.TIME not in there.kinds


def _leaves(job: store.Job, there: Hosted, candidate: Any, vm_class: str, free_percent: int) -> bool:
    """The module docstring's "People first" for the job on the candidate."""
    capacity = candidate.capacity
    used = capacity.vm_memory_used_mib + candidate.reserved.memory_mib
    if vm_size.takes_budget(job.cores, vm_class):
        return not there.kinds and bool(used == 0)
    budget = capacity.vm_memory_budget_mib
    held = sum(vm_size.memory_mib(cores, vm_class, budget) for cores in (*there.fresh, job.cores))
    return bool((budget - used - held) * 100 >= budget * free_percent)


def _held_out(job: store.Job, now: datetime) -> frozenset[str]:
    """The devices that refused the job a short time ago (`refusal_hold`)."""
    if job.refused_at is None or now - job.refused_at >= timedelta(seconds=refusal_hold()):
        return frozenset()
    return frozenset(str(device) for device in job.refused)


def _place(connection: store.Connection, job: store.Job, now: datetime, online_seconds: int) -> store.Placement | None:
    """Place one waiting job; None while no device takes it, `Gone` when it does not wait any more as the pass read it.
    `AuditHeld` while the audit lock or the placement lock is held. The setting and whether the job is still urgent are
    read under these locks: a wait for them would leave an older answer behind."""
    occupancy.tried(connection)
    if job.due_at is not None and not renewal.still_urgent(connection, job.id, now):
        raise Gone
    setting = settings.read(connection, job.org_id)
    owner = None if setting is None else owners(connection, [str(setting.task_id)]).get(str(setting.task_id))
    if setting is None or owner is None:
        return None
    hosted = _hosted(connection, now)
    if _reached(job, setting.bounds, hosted):
        return None
    awaited = precedence.held(connection, FEATURE, now)
    shared: frozenset[str] = frozenset()
    if awaited.devices and len(_own(job.org_id, hosted)) < setting.bounds.guaranteed:
        shared = awaited.devices.difference(hosted, _vacated(connection, now))
    classes, left_out = _classes(connection, job.cores)
    found: list[Any] | None = None
    stay: frozenset[str] = frozenset()
    if job.cores > setting.bounds.device_cores:  # only such a VM may take a whole device
        # `ranked_device` takes this read over and reads the reservations itself
        found = load.candidates(connection, owner["wg_id"], now, online_seconds, reserved_now=False)
        stay = serving(connection, found)
    device = ranked_device(
        connection,
        owner["wg_id"],
        job.cores,
        FEATURE,
        now=now,
        online_seconds=online_seconds,
        # `fresh` are the VMs the capacity does not show yet (`_hosted`): placed `now` for the ranking, so each counts
        placed={ident: [(cores, now) for cores in there.fresh] for ident, there in hosted.items()},
        refused=_held_out(job, now) | left_out,
        admits=_turns(
            _admits(job, setting, hosted, classes, stay), awaited.devices, _preferred(job, hosted, awaited), shared
        ),
        found=found,
    )
    if device is None:
        return None
    placement = store.place(connection, job.id, UUID(device), now, UUID(owner["session_id"]))
    if placement is None:
        raise Gone
    return placement


def _watch(pool: Any, now: datetime, online_seconds: int) -> set[UUID]:
    """Step 1 of the module docstring, each end in a transaction of its own, so that none holds two jobs; the devices
    whose orders changed."""
    with transaction(pool) as connection:
        placed = store.watched(connection)
        offline = offline_since(connection, {str(item.placement.device_id) for item in placed}, now, online_seconds)
    told = set()
    for item in placed:
        device = item.placement.device_id
        reason = rules.silent(
            now,
            placed_at=item.placed_at,
            started_at=item.started_at,
            offline=offline.get(str(device), item.placed_at),  # a device without a presence never connected
        )
        if reason is None:
            continue
        with transaction(pool) as connection:
            if item.started_at is None:  # unless the device started it after `watched` read it
                ended = store.refused(connection, item.placement, reason, now, unstarted=True)
            else:
                ended = store.lost(connection, item.placement, reason, now, left=True)
        if ended:
            told.add(device)
            if item.started_at is not None:
                signals.emit(rules.MOVED, job_id=item.placement.job_id)
    return told


def _tell(devices: Iterable[UUID]) -> None:
    for device in devices:
        hint(device, "reconcile")


def _step(context: Any, job: store.Job, until: float) -> store.Placement | None:
    """`_place` in a transaction of its own, again while the placement lock is held, until `until`."""
    while True:
        try:
            with transaction(context.pool) as connection:
                return _place(connection, job, context.clock(), context.config.device_online_seconds)
        except AuditHeld:
            if time.monotonic() + PAUSE_SECONDS > until:
                raise
            time.sleep(PAUSE_SECONDS)


def _in_turn(jobs: Iterable[store.Job], out: Callable[[store.Job], bool]) -> Iterator[store.Job]:
    """The jobs of `store.waiting` with those of the runs in turn (module docstring): one of each run, the first that is
    not `out`, then the next one of each. A job that is `out` after the caller tried it found no device, so its run
    still has its turn. The urgent jobs and those that enter results come before, in their order."""
    runs: dict[UUID, deque[store.Job]] = {}
    for job in jobs:
        if job.due_at is not None or job.kind == rules.ENTER:
            yield job
        else:
            runs.setdefault(job.run_id, deque()).append(job)
    turns = deque(runs.values())
    while turns:
        own = turns.popleft()
        while own:
            job = own.popleft()
            if out(job):
                continue
            yield job
            if not out(job):
                turns.append(own)
                break


def place_waiting(context: Any) -> int:
    """One pass of the job `measuring.place` (module docstring); the number of VMs it placed."""
    _tell(_watch(context.pool, context.clock(), context.config.device_online_seconds))
    effects = Effects()
    with transaction(context.pool) as connection:
        now = context.clock()
        settled = store.settle(connection, now)
        given_up = store.give_up(connection, now)  # also a job `settle` made for a run past its last limit
        for org_id in store.ended(connection, now) if settled or given_up else ():
            renewal.keep(connection, org_id, now, effects=effects)
        jobs = store.waiting(connection, PER_PASS, now - timedelta(seconds=refusal_hold()), renewal.urgent(now))
    effects.flush()
    for run in settled:
        signals.emit(rules.MOVED, run_id=run)
    count = 0
    full: set[tuple[Any, ...]] = set()
    until = time.monotonic() + RETRY_SECONDS

    def shaped(job: store.Job) -> tuple[Any, ...]:
        # what found no device once finds none in this pass for the next job of the same kind and size that the same
        # devices refused; an urgent one may find one where others, also of another run, do not (`_preferred`)
        urgent = job.due_at is not None
        return job.org_id, job.kind, job.cores, _held_out(job, now), job.run_id if urgent else None

    for job in _in_turn(jobs, lambda job: shaped(job) in full):
        shape = shaped(job)
        if count == PER_PASS:
            break
        if shape in full:
            continue
        try:
            placement = _step(context, job, until)
        except AuditHeld:
            break
        except Gone:  # it says nothing of the room for the next one
            continue
        if placement is None:
            full.add(shape)
            continue
        count += 1
        _tell([placement.device_id])
    return count
