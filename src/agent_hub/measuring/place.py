"""The placement of the VMs of the measuring runs (ADR-2852), the job `measuring.place`.

One pass, outside of any request:

1. `_watch` ends the placements nobody waits for any longer (`rules.silent`): a VM its device never started waits for
   another device, one whose device went offline or that stayed silent is lost.
2. `store.give_up` ends the jobs no device had room for, and `store.settle` moves the runs on whose jobs have ended.
3. `_place` puts the waiting jobs on devices, each in a transaction of its own under the placement lock, which it only
   tries (`audit.chain.try_audit_lock`), so no statement waits for another transaction. A held lock leaves the rest to
   the next pass.

A device is chosen as for every VM without a session (`agent_hub.centralbuilds.store.ranked_device`) among the
platform's runner devices that serve the workgroup of the organization's task (`agent_hub.measuring.settings`), never
one of the organization's own devices, and `_admits` keeps two more rules:

- **People first:** the share `free_percent` of the device's VM memory stays free.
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

from agent_hub.audit.chain import AuditHeld, try_audit_lock
from agent_hub.centralbuilds.store import MIB_PER_CORE, owners, ranked_device, refusal_hold
from agent_hub.ciplace.store import SAMPLED_SQL, offline_since
from agent_hub.db.pool import transaction
from agent_hub.measuring import rules, settings, store
from agent_hub.scheduler import diskroom
from agent_hub.stream.publish import hint
from agent_hub.vm_size import offered_sql

FEATURE = "ci.measuring"
"""Announced by a runner that hosts the VMs of the measuring runs."""
QUIET_SCORE = 50
"""The highest load score of a device that gets a VM that measures endpoints; one without a stored load gets none."""
PER_PASS = 20
"""The most jobs one pass places: each takes the placement lock and reads the devices."""
MAX_WAITING = 2000
RETRY_SECONDS = 0.5
PAUSE_SECONDS = 0.010


@dataclass(frozen=True)
class Hosted:
    """The measuring VMs of a device: their kinds, and the number and cores of those its capacity does not show yet."""

    kinds: tuple[str, ...]
    fresh: int
    fresh_cores: int


def _hosted(connection: store.Connection) -> dict[str, Hosted]:
    rows = connection.execute(
        "SELECT p.device_id::text, array_agg(p.kind), count(*) FILTER (WHERE p.fresh),"
        " coalesce(sum(p.cores) FILTER (WHERE p.fresh), 0) FROM (SELECT j.device_id, j.kind, j.cores,"
        f" j.started_at IS NULL OR j.started_at > {SAMPLED_SQL} AS fresh"
        " FROM hub.measuring_job j JOIN hub.device d ON d.id = j.device_id WHERE j.state = 'placed') p"
        " GROUP BY p.device_id",
        {"skew": diskroom.SKEW.total_seconds()},
    ).fetchall()
    return {row[0]: Hosted(tuple(row[1]), int(row[2]), int(row[3])) for row in rows}


def _too_small(connection: store.Connection, cores: int) -> set[str]:
    """The devices whose class offers no VM of `cores`, and those without a class."""
    offered = offered_sql("d", "%s::integer")
    rows = connection.execute(
        f"SELECT d.id::text FROM hub.device d WHERE %s = ANY(d.features) AND {offered} IS NOT TRUE",
        (FEATURE, cores),
    ).fetchall()
    return {row[0] for row in rows}


def _admits(job: store.Job, free_percent: int, hosted: Mapping[str, Hosted]) -> Any:
    """The rules of the module docstring over the candidates with room."""

    def admitted(candidate: Any) -> bool:
        there = hosted.get(candidate.device_id, Hosted((), 0, 0))
        capacity = candidate.capacity
        used = capacity.vm_memory_used_mib + (there.fresh_cores + job.cores) * MIB_PER_CORE
        if (capacity.vm_memory_budget_mib - used) * 100 < capacity.vm_memory_budget_mib * free_percent:
            return False
        if job.kind != rules.TIME:
            return rules.TIME not in there.kinds
        return not there.kinds and candidate.load is not None and candidate.load.score <= QUIET_SCORE

    return lambda found, _classes: [candidate for candidate in found if admitted(candidate)]


def _place(connection: store.Connection, job: store.Job, now: datetime, online_seconds: int) -> store.Placement | None:
    """Place one waiting job; None while no device takes it. `AuditHeld` while the placement lock is held."""
    setting = settings.read(connection, job.org_id)
    owner = None if setting is None else owners(connection, [str(setting.task_id)]).get(str(setting.task_id))
    if setting is None or owner is None:
        return None
    try_audit_lock(connection)
    hosted = _hosted(connection)
    left_out = _too_small(connection, job.cores)
    if job.refused_at is not None and now - job.refused_at < timedelta(seconds=refusal_hold()):
        left_out |= {str(device) for device in job.refused}
    device = ranked_device(
        connection,
        owner["wg_id"],
        job.cores,
        FEATURE,
        now=now,
        online_seconds=online_seconds,
        placed={ident: (there.fresh, there.fresh_cores) for ident, there in hosted.items()},
        refused=frozenset(left_out),
        admits=_admits(job, setting.free_percent, hosted),
    )
    return None if device is None else store.place(connection, job.id, UUID(device), now)


def _watch(connection: store.Connection, now: datetime, online_seconds: int) -> set[UUID]:
    """Step 1 of the module docstring; the devices whose orders changed."""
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
        end = store.refused if item.started_at is None else store.lost
        if end(connection, item.placement, reason, now):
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
    with transaction(context.pool) as connection:
        told = _watch(connection, now, online_seconds)
    _tell(told)
    with transaction(context.pool) as connection:
        store.give_up(connection, now)
        store.settle(connection, now)
        jobs = store.waiting(connection, MAX_WAITING)
    count, full = 0, set()
    until = time.monotonic() + RETRY_SECONDS
    for job in jobs:
        # what found no device once finds none for the next job of the same kind and size in this pass
        shape = (job.org_id, job.kind, job.cores)
        if count == PER_PASS:
            break
        if shape in full:
            continue
        try:
            placement = _step(context, job, until)
        except AuditHeld:
            break
        if placement is None:
            if not job.refused:
                full.add(shape)
            continue
        count += 1
        _tell([placement.device_id])
    return count
