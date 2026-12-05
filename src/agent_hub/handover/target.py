"""Where a handed test run or CI check runs (ADR-631 sections 1 and 8).

- The source device is **short** (`short`) while its capacity warning `Capacity.low` is on (the CPU load over the
  admission's bound, or less than 10 % of the RAM above the reserve free) and its VM start queue (VM-QUEUE,
  `agent_hub.monitoring.vm_queue`, not stale) holds a work start (kind `work`) that waits longer than
  `SLOW_QUEUE_SECONDS`.
- A device **has room** for a run that needs `need_mib` (the RAM of the run's VM the runner named) when it is one of the
  scheduler's candidates for the task without the source device (`agent_hub.scheduler.load.elsewhere`: the pin, the
  keys of the task's workgroup scope, the owner's credential key, the credit, an organization's own devices only for a
  task of such a device; each candidate is tested, in scheduler order), its capacity warning is off and its free RAM
  (`Capacity.host_free_mib`, which already subtracts the work VMs waiting in its queue) covers `need_mib` plus what is
  **booked** on it (`booked_mib`): every test run handed to it that has not started (`hub.operation.handed_to`, state
  `accepted`) and every CI check handed to it that has not started (`hub.ci_handover`, state `booked`).

`plan` computes the candidates with room before any booking and needs no lock; `pick` re-reads the bookings and takes
the first candidate that still has room. The caller of `pick` holds the global audit lock (`AUDIT_LOCK`) and writes the
booking in the same transaction, so no hub process books the same room twice (ADR-631 section 1).

These are today's terms of ADR-631 section 1 (`Capacity.low`, the free RAM); the same two tests are the hub's
`capacity.room` of implementation step 3 (#672), which also books the moved tasks there. Once both are merged, this
module asks that one for `short` and the room and adds its two bookings to its `booked_mib`.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, cast
from uuid import UUID

import psycopg

from agent_hub.crypto.encoding import parse_time
from agent_hub.monitoring.vm_queue import queues
from agent_hub.scheduler import load
from agent_hub.scheduler.core import Capacity, ranked
from agent_hub.sessions.taskstate import TaskRow

Connection = psycopg.Connection[Any]
SLOW_QUEUE_SECONDS = 60
"""A work start that waits this long makes its device short (the runner's alarm `workvm_start_wait`)."""
WORK = "work"
CI_KINDS = frozenset({WORK, "ci"})
"""The VM starts a CI check waits behind (VM-QUEUE kinds; a test run waits behind `work` only)."""
HINT_MIB = 8192
"""The free RAM of a device with room for the hint `handover_room` (a CI VM of size `standard`)."""


@dataclass(frozen=True)
class Plan:
    """The candidates with room for a run before any booking, in scheduler order, with their capacity."""

    need_mib: int
    candidates: tuple[tuple[UUID, Capacity], ...]


def short(
    connection: Connection, device_id: UUID | str, now: datetime, *, kinds: frozenset[str] = frozenset({WORK})
) -> bool:
    """The device is short (module docstring); a device without a fresh queue is not. `kinds` are the starts that
    count: a test run waits behind work starts only; a CI check waits behind work and CI starts, since the admission
    admits both kinds from one budget (`CI_KINDS`)."""
    row = connection.execute("SELECT capacity FROM hub.device WHERE id = %s", (device_id,)).fetchone()
    if row is None or not Capacity.of(row[0]).low:
        return False
    key = UUID(str(device_id))
    queue = queues(connection, [key], now).get(key)
    if queue is None or queue["stale"]:
        return False
    limit = now - timedelta(seconds=SLOW_QUEUE_SECONDS)
    return any(entry["kind"] in kinds and parse_time(entry["since"]) < limit for entry in queue["entries"])


def room_hint(connection: Connection, device_id: UUID, now: datetime, online_seconds: int) -> bool:
    """`handover_room` of the device state: the device is short for a CI check (`CI_KINDS`) and another active
    online device is not over its bound and has `HINT_MIB` free. A hint only: `checks.hand` still decides with the
    owner's candidates and the bookings, and a refusal leaves the check queued at its controller."""
    if not short(connection, device_id, now, kinds=CI_KINDS):
        return False
    rows = connection.execute(
        "SELECT d.capacity FROM hub.device d JOIN hub.device_presence p ON p.device_id = d.id WHERE d.id <> %s"
        " AND d.state = 'active' AND p.last_heartbeat_at > %s",
        (device_id, now - timedelta(seconds=online_seconds)),
    ).fetchall()
    return any(not Capacity.of(row[0]).low and Capacity.of(row[0]).host_free_mib >= HINT_MIB for row in rows)


def booked_mib(connection: Connection, device_id: UUID | str) -> int:
    """The RAM of the runs and checks handed to the device that have not started (module docstring)."""
    row = connection.execute(
        "SELECT (SELECT COALESCE(SUM(handed_mib), 0) FROM hub.operation WHERE handed_to = %s AND state = 'accepted')"
        " + (SELECT COALESCE(SUM(memory_mib), 0) FROM hub.ci_handover WHERE target_id = %s AND state = 'booked')",
        (device_id, device_id),
    ).fetchone()
    return int(cast(tuple[int], row)[0])


def plan(
    connection: Connection,
    task: TaskRow,
    source: UUID,
    *,
    need_mib: int,
    now: datetime,
    online_seconds: int,
    kinds: frozenset[str] = frozenset({WORK}),
) -> Plan | None:
    """The candidates with room for the run before any booking (no lock); None when the source is not short."""
    if not short(connection, source, now, kinds=kinds):
        return None
    row = cast(
        tuple[str, UUID | None],
        connection.execute("SELECT kind, owner_org FROM hub.device WHERE id = %s", (source,)).fetchone(),
    )
    found = load.elsewhere(
        connection,
        task.wg_id,
        load.Source(str(source), row[0], None if row[1] is None else str(row[1])),
        now,
        task_id=task.id,
        owner=task.owner_id,
        online_seconds=online_seconds,
    )
    fits = [
        (UUID(item.device_id), item.capacity)
        for item, _fit in ranked(found.candidates)
        if not item.capacity.low and item.capacity.host_free_mib >= need_mib
    ]
    return Plan(need_mib, tuple(fits))


def pick(connection: Connection, chosen: Plan | None) -> UUID | None:
    """The first candidate that still has room with the bookings read now (the caller holds `AUDIT_LOCK`)."""
    if chosen is None:
        return None
    for device_id, capacity in chosen.candidates:
        if capacity.host_free_mib >= chosen.need_mib + booked_mib(connection, device_id):
            return device_id
    return None
