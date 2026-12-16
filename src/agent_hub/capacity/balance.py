"""Balancing moves of idle work between devices (ADR-1452 section 6, KONZEPT E-71 as changed on 2026-12-16).

The placement order (`agent_hub.scheduler.core.order`) keeps new work symmetric; work placed before the change, or
before a device joined, may still be distributed unevenly. The job `capacity.rebalance` therefore runs one more step
after the moves of ADR-631 and ADR-953 (`run`): it asks a device to release an **idle** main session where that makes
the distribution clearly more even, through the existing release protocol of ADR-631 (`marks.request`): the device
ends the session at a safe point between its turns, and its next session starts on the target from the newest
checkpoint. Nothing is forced: the device may answer `busy`, and an unanswered request expires (`marks.expire`). An
idle session without an undelivered prompt gets no next session at the end of its release (ADR-631): its task rests
and starts its next session at its next prompt, on the stored target within the cooldown and by the occupancy order
after it; while it rests it counts on no device.

**What may move** (every point must hold, checked again under the audit lock and the row locks, `_movable`):

1. the newest main session of an open task, `idle` or `suspended`, on an online device, without an open mark;
2. idle for at least `IDLE_SECONDS` (its newest transition), so a session between two prompts of a person stays;
3. its task did not move within `marks.MOVE_COOLDOWN` (`task.moved_at`, any move) and waits for no move after a turn;
4. not bound to its device (`marks.bound_to_device`: a dedicated Mac, an orchestrator), not chosen onto a device by
   a platform operator (`load.task_pin`), and not busy (`marks.busy`: a subagent's turn, a remote child, an operation
   `accepted` or `executing`, an open mark);
5. no live work VM of the task (`live_work_vms`: a fresh `workvm` sample in a live state on its device) - a work VM
   is never interrupted for balance;
6. both devices announced `capacity.move` (`room.for_moves`), the target is one of the scheduler's eligible
   candidates for the task (organization, keys, credit, model, program, minimum runner version, fresh load score,
   no strain point of its own: `room.plan`) and has room for the task beside everything booked there (`room.pick`'s
   test, `room.has_room` with `room.booked_mib`).

**When it moves - never oscillating** (`improves`): only when the target's share once it takes the session is
strictly smaller than the source's share now (`occupancy.after(target) < source / weight`). For equal devices that is
a difference of at least two units; after the move the reverse move does not hold, so a session never moves back and
forth. Every move lowers the sum of the squared shares, so the moves end once the devices are within one unit of each
other (convergence). The shares count the moves in flight (`inflight`): an open mark counts on its target and no longer
on its source.

**How fast**: at most `BALANCE_PER_ROUND` request per source device and round, never while a release was requested on
the device within the round's interval (`rebalance.requested_lately`, any path), and at most `TRIES_PER_DEVICE`
sessions judged per device and round.

**What stays in place**: every running turn (`working`, `resuming`, and every other state but `idle` and
`suspended`), a session with live work VMs, a subagent (a child is never moved by this step), a task bound to its device
or chosen onto it by an operator, a task that moved within the cooldown, every session on a device without
`capacity.move`, and every session where no eligible target improves the distribution.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from fractions import Fraction
from typing import Any, cast
from uuid import UUID

import psycopg

from agent_hub.capacity import marks, rebalance, room
from agent_hub.db.pool import transaction
from agent_hub.scheduler import load, occupancy
from agent_hub.sessions.effects import Effects

Connection = psycopg.Connection[Any]
BALANCE_PER_ROUND = 1
"""Balancing releases per source device and round."""
TRIES_PER_DEVICE = 5
"""Idle sessions judged per source device and round."""
IDLE_SECONDS = 600
"""How long a main session must have been idle before it may move for balance."""
IDLE_SQL = (
    "SELECT s.task_id, s.id FROM hub.session s JOIN hub.task t ON t.id = s.task_id WHERE s.device_id = %(device)s"
    " AND s.depth = 0 AND s.state IN ('idle', 'suspended') AND t.state <> 'closed' AND t.move_after_turn IS NULL"
    " AND (t.moved_at IS NULL OR t.moved_at <= %(cooled)s)"
    " AND s.id = (SELECT n.id FROM hub.session n WHERE n.task_id = s.task_id AND n.depth = 0"
    " ORDER BY n.created_at DESC, n.id DESC LIMIT 1)"
    f" AND NOT {marks.OPEN_SQL}"
    " AND COALESCE((SELECT max(x.received_at) FROM hub.session_transition x WHERE x.session_id = s.id), s.created_at)"
    " <= %(idle)s"
    " ORDER BY COALESCE((SELECT max(x.received_at) FROM hub.session_transition x WHERE x.session_id = s.id),"
    " s.created_at), s.id LIMIT %(limit)s"
)
"""The idle main sessions of a device that may be judged (module docstring, points 1-3), longest unused first."""
INFLIGHT_SQL = (
    "SELECT s.device_id::text, s.release_target::text FROM hub.session s"
    f" WHERE {marks.OPEN_SQL} AND s.state NOT IN ('stopped', 'failed')"
    " AND (s.device_id = ANY(%(devices)s::uuid[]) OR s.release_target = ANY(%(devices)s::uuid[]))"
)
LIVE_WORK_VMS_SQL = (
    "SELECT EXISTS (SELECT 1 FROM (SELECT DISTINCT ON (m.entity_id) m.state FROM hub.metric_sample m"
    " JOIN hub.session s ON s.id = m.session_id AND m.device_id = s.device_id WHERE s.task_id = %(task)s"
    " AND s.state NOT IN ('stopped', 'failed') AND m.entity_kind = 'workvm' AND m.ts > %(now)s - %(fresh)s"
    " ORDER BY m.entity_id, m.ts DESC) w WHERE w.state IS NULL OR w.state = ANY(%(live)s))"
)
"""A live work VM of the task (`room.need_mib` reads the same samples for their sizes)."""


def idle(connection: Connection, device_id: str, now: datetime) -> list[tuple[UUID, UUID]]:
    """`(task, session)` of the device's idle main sessions that may be judged (module docstring)."""
    rows = connection.execute(
        IDLE_SQL,
        {
            "device": device_id,
            "cooled": now - marks.MOVE_COOLDOWN,
            "idle": now - timedelta(seconds=IDLE_SECONDS),
            "limit": TRIES_PER_DEVICE,
        },
    ).fetchall()
    return [(UUID(str(row[0])), UUID(str(row[1]))) for row in rows]


def inflight(connection: Connection, device_ids: list[str]) -> dict[str, int]:
    """The change of each device's units by the moves in flight: -1 on the source and +1 on the target of every open
    mark that has not ended (module docstring)."""
    found = dict.fromkeys(device_ids, 0)
    for source, target in connection.execute(INFLIGHT_SQL, {"devices": device_ids}).fetchall():
        if source in found:
            found[source] -= 1
        if target in found:
            found[target] += 1
    return found


def shares(connection: Connection, devices: dict[str, room.Device], *, locked: bool) -> dict[str, Fraction]:
    """The share of every device: its units with the moves in flight, per weight (`occupancy.weights`)."""
    ids = sorted(devices)
    units = occupancy.counts(connection, ids, locked=locked)
    moving = inflight(connection, ids)
    weights = occupancy.weights({key: occupancy.cores(item.capacity.optional) for key, item in devices.items()})
    return {key: Fraction(max(units.get(key, 0) + moving[key], 0), max(weights[key], 1)) for key in ids}


def improves(source: Fraction, target_units: int, target_weight: int) -> bool:
    """The move makes the distribution clearly more even (module docstring): the target's share once it takes the
    session is strictly smaller than the source's share now."""
    return occupancy.after(target_units, target_weight) < source


def live_work_vms(connection: Connection, task_id: UUID | str, now: datetime) -> bool:
    """The task has a live work VM (module docstring, point 5)."""
    row = connection.execute(
        LIVE_WORK_VMS_SQL,
        {"task": task_id, "now": now, "fresh": room.FRESH_SAMPLE, "live": list(room.LIVE_VM)},
    ).fetchone()
    return bool(cast(tuple[bool], row)[0])


def _movable(connection: Connection, task_id: UUID, session_id: UUID, now: datetime) -> bool:
    """Points 4 and 5 of the module docstring (under the locks)."""
    return (
        marks.bound_to_device(connection, task_id, session_id) is None
        and load.task_pin(connection, task_id) is None
        and marks.busy(connection, task_id) is None
        and not live_work_vms(connection, task_id, now)
    )


def consider(
    connection: Connection,
    devices: dict[str, room.Device],
    source: room.Device,
    pair: tuple[UUID, UUID],
    now: datetime,
    *,
    online: int,
    effects: Effects,
) -> bool:
    """Ask `source` to release the idle main session of `pair` for balance (module docstring); whether it was asked."""
    task_id, session_id = pair
    task = rebalance._task(connection, task_id)
    chosen = room.for_moves(connection, room.plan(connection, task, source, now, online))
    if not chosen.candidates:
        return False
    state = rebalance._locked(connection, source, pair, now)
    if state not in rebalance.WAITING or rebalance.requested_lately(connection, source.device_id, now):
        return False
    if not _movable(connection, task_id, session_id, now):
        return False
    current = shares(connection, devices, locked=True)
    weights = occupancy.weights({key: occupancy.cores(item.capacity.optional) for key, item in devices.items()})
    pairs = [
        (placement, item)
        for placement, item in zip(chosen.candidates, chosen.judged, strict=True)
        if placement.device_id in current
    ]
    pairs.sort(key=lambda pair: (current[pair[0].device_id], pair[0].device_id))
    for placement, item in pairs:
        target = placement.device_id
        units = int(current[target] * weights[target])
        if not improves(current[source.device_id], units, weights[target]):
            return False  # the targets are in the order of their shares: none further improves either
        booked = room.booked_mib(connection, target, now, without=task_id)
        if room.has_room(item, chosen.need_mib, booked):
            marks.request(
                connection,
                target,
                now,
                effects,
                session_id=session_id,
                device_id=source.device_id,
                task_id=task_id,
                need_mib=chosen.need_mib,
            )
            return True
    return False


def run(context: Any) -> int:
    """One balancing step of the job `capacity.rebalance` (module docstring); the number of releases asked. The most
    occupied devices are judged first."""
    online = context.config.device_online_seconds
    with transaction(context.pool) as connection:
        now = context.clock()
        devices = room.devices(connection, now, online)
        if len(devices) < 2:
            return 0
        current = shares(connection, devices, locked=False)
        ordered = sorted(devices.values(), key=lambda item: (-current[item.device_id], item.device_id))
        lowest = min(current.values())
        # only a device above the least occupied one can give work away; `consider` judges each target exactly
        listed = {
            item.device_id: idle(connection, item.device_id, now)
            for item in ordered
            if current[item.device_id] > lowest
        }
    asked = 0
    for source in ordered:
        count = 0
        for pair in listed.get(source.device_id, []):
            if count >= BALANCE_PER_ROUND:
                break
            effects = Effects()
            with transaction(context.pool) as connection:
                count += consider(connection, devices, source, pair, context.clock(), online=online, effects=effects)
            effects.flush()
        asked += count
    return asked
