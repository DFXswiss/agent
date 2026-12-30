"""The placement of the VMs of the measuring runs (ADR-2852), the job `measuring.place`.

One pass, outside of any request:

1. `_watch` ends the placements nobody waits for any longer (`rules.silent`): a VM its device never started waits for
   another device, one whose device went offline or that stayed silent is lost.
2. `store.give_up` ends the jobs no device had room for, and `store.settle` moves the runs on whose jobs have ended.
3. `_place` puts the waiting jobs on devices, each in a transaction of its own under the placement lock, which it only
   tries, the global audit lock before it (`occupancy.tried`), so no statement waits for another transaction. A held
   lock leaves the rest to the next pass.

A device is chosen as for every VM without a session (`agent_hub.centralbuilds.store.ranked_device`) among the
platform's runner devices that serve the workgroup of the organization's task (`agent_hub.measuring.settings`), never
one of the organization's own devices, and under these rules:

- **People first:** the share `free_percent` of the device's VM memory stays free; the memory the hub promised there
  since the device's last report (`agent_hub.scheduler.diskroom.Reserved`) counts as used. A VM that gets the whole
  memory of its device (`vm_size.takes_budget`) can leave no share: it goes only to a device that holds no VM at all,
  and at most one such device is taken at a time.
- **Bounds** (`settings.Bounds`): only so many measuring VMs with only so many cores are placed at the same time, on one
  device (`_joins`) and in all for the organization (`_reached`), whatever their kind and by day as by night. A VM with
  more cores than one device may give is still measured: alone among the measuring VMs of its device, on at most one
  device of the platform at a time, and counted in full in all. One with more cores than the organization may use in all
  goes only while it has no other VM.
- **CI checks and test runs first** (`agent_hub.measuring.precedence`): no measuring VM goes to a device that could run
  a CI check or a test run that waits.
- **Undistorted times:** a VM that measures endpoints goes to a device with a low load and without another measuring VM,
  and no other measuring VM joins it there. People's work may still arrive beside it, so the VM checks itself for a
  disturbance and reports a disturbed row as not finished.
"""

from __future__ import annotations

import time
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

from agent_hub import vm_size
from agent_hub.audit.chain import AuditHeld
from agent_hub.centralbuilds.store import owners, ranked_device, refusal_hold
from agent_hub.ciplace.store import SAMPLED_SQL, offline_since
from agent_hub.db.pool import transaction
from agent_hub.measuring import precedence, rules, settings, store
from agent_hub.scheduler import diskroom, occupancy
from agent_hub.stream.publish import hint

FEATURE = "ci.measuring"
"""Announced by a runner that hosts the VMs of the measuring runs."""
QUIET_SCORE = 50
"""The highest load score of a device that gets a VM that measures endpoints; one without a stored load gets none."""
PER_PASS = 20
"""The most jobs one pass places: each takes the placement lock and reads the devices."""
RETRY_SECONDS = 0.5
PAUSE_SECONDS = 0.010


@dataclass(frozen=True)
class Hosted:
    """The measuring VMs of a device: their kinds and cores, the cores of those its capacity does not show yet, and the
    organization of each."""

    kinds: tuple[str, ...]
    cores: tuple[int, ...]
    fresh: tuple[int, ...]
    orgs: tuple[UUID, ...] = ()


def _hosted(connection: store.Connection) -> dict[str, Hosted]:
    rows = connection.execute(
        "SELECT p.device_id::text, array_agg(p.kind), array_agg(p.cores),"
        " coalesce(array_agg(p.cores) FILTER (WHERE p.fresh), '{}'), array_agg(p.org_id)"
        " FROM (SELECT j.device_id, j.org_id, j.kind, j.cores,"
        f" j.started_at IS NULL OR j.started_at > {SAMPLED_SQL} AS fresh"
        " FROM hub.measuring_job j JOIN hub.device d ON d.id = j.device_id WHERE j.state = 'placed') p"
        " GROUP BY p.device_id",
        {"skew": diskroom.SKEW.total_seconds()},
    ).fetchall()
    return {row[0]: Hosted(tuple(row[1]), tuple(row[2]), tuple(row[3]), tuple(row[4])) for row in rows}


def _reached(job: store.Job, bounds: settings.Bounds, hosted: Mapping[str, Hosted]) -> bool:
    """Whether the organization of the job uses in all what its bounds allow, so that the job has to wait."""
    own = [
        cores
        for there in hosted.values()
        for org, cores in zip(there.orgs, there.cores, strict=True)
        if org == job.org_id
    ]
    return bool(own) and (len(own) >= bounds.total_vms or sum(own) + job.cores > bounds.total_cores)


def _joins(job: store.Job, bounds: settings.Bounds, there: Hosted, *, large: bool) -> bool:
    """Whether the bounds of one device leave room for the job beside the measuring VMs that are there. `large` says
    that some device runs a VM with more cores than one device may give (module docstring, "Bounds")."""
    if job.cores > bounds.device_cores:
        return not large and not there.cores
    return len(there.cores) < bounds.device_vms and sum(there.cores) + job.cores <= bounds.device_cores


def _classes(connection: store.Connection, cores: int) -> tuple[dict[str, str], set[str]]:
    """The class of every device that hosts measuring VMs, and the devices left out: those whose class offers no VM of
    `cores`, and those without a class."""
    offered = vm_size.offered_sql("d", "%s::integer")
    rows = connection.execute(
        f"SELECT d.id::text, d.vm_class, {offered} IS TRUE FROM hub.device d WHERE %s = ANY(d.features)",
        (cores, FEATURE),
    ).fetchall()
    return {row[0]: row[1] for row in rows if row[1] in vm_size.CLASSES}, {row[0] for row in rows if not row[2]}


def _admits(job: store.Job, setting: settings.Setting, hosted: Mapping[str, Hosted], classes: Mapping[str, str]) -> Any:
    """The rules of the module docstring over the candidates with room."""
    large = any(cores > setting.bounds.device_cores for there in hosted.values() for cores in there.cores)
    taken = any(
        vm_size.takes_budget(cores, classes[device])
        for device, there in hosted.items()
        if device in classes
        for cores in there.cores
    )

    def admitted(candidate: Any) -> bool:
        vm_class = classes.get(candidate.device_id)
        if vm_class is None:  # it hosts no measuring VMs
            return False
        there = hosted.get(candidate.device_id, Hosted((), (), ()))
        if not _joins(job, setting.bounds, there, large=large):
            return False
        if job.kind == rules.TIME:
            if there.kinds or candidate.load is None or candidate.load.score > QUIET_SCORE:
                return False
        elif rules.TIME in there.kinds:
            return False
        capacity = candidate.capacity
        used = capacity.vm_memory_used_mib + candidate.reserved.memory_mib
        if vm_size.takes_budget(job.cores, vm_class):
            return not taken and not there.kinds and used == 0
        budget = capacity.vm_memory_budget_mib
        held = sum(vm_size.memory_mib(cores, vm_class, budget) for cores in (*there.fresh, job.cores))
        return bool((budget - used - held) * 100 >= budget * setting.free_percent)

    return lambda found, _classes: [candidate for candidate in found if admitted(candidate)]


def _held_out(job: store.Job, now: datetime) -> frozenset[str]:
    """The devices that refused the job a short time ago (`refusal_hold`)."""
    if job.refused_at is None or now - job.refused_at >= timedelta(seconds=refusal_hold()):
        return frozenset()
    return frozenset(str(device) for device in job.refused)


def _place(connection: store.Connection, job: store.Job, now: datetime, online_seconds: int) -> store.Placement | None:
    """Place one waiting job; None while no device takes it. `AuditHeld` while the audit lock or the placement
    lock is held."""
    setting = settings.read(connection, job.org_id)
    owner = None if setting is None else owners(connection, [str(setting.task_id)]).get(str(setting.task_id))
    if setting is None or owner is None:
        return None
    occupancy.tried(connection)
    hosted = _hosted(connection)
    if _reached(job, setting.bounds, hosted):
        return None
    awaited = precedence.held(connection, FEATURE, now)
    classes, left_out = _classes(connection, job.cores)
    device = ranked_device(
        connection,
        owner["wg_id"],
        job.cores,
        FEATURE,
        now=now,
        online_seconds=online_seconds,
        # `fresh` are the VMs the capacity does not show yet (`_hosted`): placed `now` for the ranking, so each counts
        placed={ident: [(cores, now) for cores in there.fresh] for ident, there in hosted.items()},
        refused=_held_out(job, now) | left_out | awaited,
        admits=_admits(job, setting, hosted, classes),
    )
    return None if device is None else store.place(connection, job.id, UUID(device), now, UUID(owner["session_id"]))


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
                ended = store.lost(connection, item.placement, reason, now)
        if ended:
            told.add(device)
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


def place_waiting(context: Any) -> int:
    """One pass of the job `measuring.place` (module docstring); the number of VMs it placed."""
    now, online_seconds = context.clock(), context.config.device_online_seconds
    _tell(_watch(context.pool, now, online_seconds))
    with transaction(context.pool) as connection:
        store.give_up(connection, now)
        store.settle(connection, now)
        jobs = store.waiting(connection, PER_PASS, now - timedelta(seconds=refusal_hold()))
    count = 0
    full: set[tuple[Any, ...]] = set()
    until = time.monotonic() + RETRY_SECONDS
    for job in jobs:
        # what found no device once finds none in this pass for the next job of the same kind and size that the same
        # devices refused
        shape = (job.org_id, job.kind, job.cores, _held_out(job, now))
        if count == PER_PASS:
            break
        if shape in full:
            continue
        try:
            placement = _step(context, job, until)
        except AuditHeld:
            break
        if placement is None:
            full.add(shape)
            continue
        count += 1
        _tell([placement.device_id])
    return count
