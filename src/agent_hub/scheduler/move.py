"""A session waiting on a full device moves to a device of its workgroup with room (ADR-075 section 7, ADR-049).

The scheduler places a session on a device; until the runner starts it there, it waits in that device's queue. On
2026-12-04 a device of the DFX workgroup had 0 of 28 VM slots free and 101 sessions, while another device of the same
workgroup had 36 of 59 free: the sessions placed on the full device waited there, and nothing moved them before the
watchdog ended them after 20 minutes (`agent_hub.failover.watchdog`). `run(context)` (job `scheduler.move`, every
`INTERVAL_SECONDS`) moves such a session when all of this holds:

- it is the newest main session of an open task, in state `requested` (placed on a device) or `vm_assigning`, has no
  VM yet (`vm_id` NULL), never worked, is not interrupted, holds an undelivered prompt (the next attempt takes it; a
  start without a first prompt stays), and has waited there for `MOVE_SECONDS` or more (since the scheduler placed it,
  `placed_at`, else since its creation);
- its task has no chosen device (`hub.task.placement_device_id`: a person's choice is kept, it waits there), no other
  live session (a subagent works with it) and no work VM that reported in the last `WORK_VM_SECONDS` (a `workvm`
  sample of any session of the task, `hub.metric_sample`): work in a VM is never moved;
- its device is online and **full** (`agent_hub.scheduler.core.Fit.full`: the capacity warning and no free slot);
- another device of the workgroup takes it now: the scheduler's choice over the candidates without that device
  (`agent_hub.scheduler.load.inputs`, with the task's owner) is a device that is not full.

Then the hub ends the session `failed` with `capacity_exhausted` on the device's behalf (actor the hub; the audit row
`session.failed` names the device), the same step as the runner's refusal of a start (`agent_hub.sessions.retry`): the
next attempt takes the session's undelivered prompts and the scheduler places it, while the device that gave it up
counts as full until its next heartbeat (`agent_hub.scheduler.load`). The device gets the hint `reconcile`, so its
runner drops the session. Without such a device the session stays where it waits (it keeps its place in that device's
queue) and the hub logs once, when the wait first passes `MOVE_SECONDS`, which device holds it and why
(`placement_waiting ... reason=device_full`).

Each session is handled in a transaction of its own under the lock order of `agent_hub.failover.watchdog` (the audit
lock, then the task row and the session row, `SKIP LOCKED`): a session another writer holds is taken at the next run,
and every condition is read again under the locks. The effects go out after each commit. The function answers the
number of sessions moved.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

import psycopg

from agent_hub.audit.chain import AUDIT_LOCK
from agent_hub.db.pool import transaction
from agent_hub.scheduler import load
from agent_hub.scheduler.core import CAPACITY_EXHAUSTED, Placement, choose
from agent_hub.sessions import prompts
from agent_hub.sessions.derive import FAILED, INTERRUPTED_SQL
from agent_hub.sessions.effects import Effects
from agent_hub.sessions.transitions import apply

Connection = psycopg.Connection[Any]
LOG = logging.getLogger("agent_hub.scheduler.move")
MOVE_SECONDS = 180
"""How long a session waits on a full device before it moves (module docstring): longer than a busy but working start
queue takes for its next start, far below the watchdog's 20 minutes."""
WORK_VM_SECONDS = 300
"""A work VM of the task that reported within this time counts as running (its samples come every 60 s)."""
INTERVAL_SECONDS = 15.0
"""The interval of the job `scheduler.move` (`agent_hub.scheduler.jobs`): also the window of the one log line."""
STATES = ("requested", "vm_assigning")
"""The states of a session that waits on its device without holding anything there."""
RECONCILE_HINT = "reconcile"
WAITING_SQL = (
    "SELECT s.id, s.task_id, s.device_id, COALESCE(s.placed_at, s.created_at) FROM hub.session s"
    " JOIN hub.task t ON t.id = s.task_id"
    " WHERE s.depth = 0 AND s.state = ANY(%s) AND s.device_id IS NOT NULL AND s.vm_id IS NULL"
    " AND s.first_working_at IS NULL AND COALESCE(s.placed_at, s.created_at) <= %s"
    f" AND NOT {INTERRUPTED_SQL}"
    " AND t.state <> 'closed' AND t.placement_device_id IS NULL"
    " AND s.id = (SELECT n.id FROM hub.session n WHERE n.task_id = s.task_id AND n.depth = 0"
    " ORDER BY n.created_at DESC, n.id DESC LIMIT 1)"
    " AND NOT EXISTS (SELECT 1 FROM hub.session o WHERE o.task_id = s.task_id AND o.id <> s.id"
    " AND o.state NOT IN ('stopped', 'failed'))"
    " AND NOT EXISTS (SELECT 1 FROM hub.metric_sample m WHERE m.entity_kind = 'workvm' AND m.ts > %s"
    " AND m.session_id IN (SELECT w.id FROM hub.session w WHERE w.task_id = s.task_id))"
    " AND EXISTS (SELECT 1 FROM hub.device_presence p WHERE p.device_id = s.device_id AND p.last_heartbeat_at > %s)"
)
"""The sessions that may move (module docstring, every condition but the devices' capacity)."""


@dataclass(frozen=True)
class Waiting:
    """A session that waits on its device: its task, device and since when."""

    session_id: UUID
    task_id: UUID
    device_id: str
    since: datetime


def waiting(
    connection: Connection, now: datetime, online_seconds: int, *, session_id: UUID | None = None
) -> list[Waiting]:
    """The sessions that may move at the hub time `now` (all, or only `session_id`, locked `SKIP LOCKED`)."""
    params: list[Any] = [
        list(STATES),
        now - timedelta(seconds=MOVE_SECONDS),
        now - timedelta(seconds=WORK_VM_SECONDS),
        load.online_after(now, online_seconds),
    ]
    sql = WAITING_SQL
    if session_id is not None:
        sql += " AND s.id = %s FOR UPDATE OF s SKIP LOCKED"
        params.append(session_id)
    else:
        sql += " ORDER BY s.created_at, s.id"
    return [
        Waiting(UUID(str(row[0])), UUID(str(row[1])), str(row[2]), row[3])
        for row in connection.execute(sql, params).fetchall()
    ]


@dataclass(frozen=True)
class Outcome:
    """What `handle` did: `moved` to a device, or why the session stays (`STAYS_*`)."""

    reason: str
    device_id: str | None = None
    effects: Effects | None = None


MOVED = "moved"
STAYS_SKIPPED = "skipped"
"""Another writer holds the task or the session, it no longer waits (it started, ended or got a VM), or it holds no
prompt for the next attempt."""
STAYS_NOT_FULL = "not_full"
"""Its device is not full: it waits in an ordinary queue."""
STAYS_NO_DEVICE = "no_device"
"""Its device is full, but no other device of the workgroup takes it now without being full itself."""


def target(
    connection: Connection, wg_id: UUID, owner: UUID, device_id: str, now: datetime, online: int
) -> tuple[str, str | None]:
    """`(MOVED, device)` the session moves to, or `(STAYS_NOT_FULL, None)` / `(STAYS_NO_DEVICE, None)` (module
    docstring)."""
    found = load.inputs(connection, wg_id, now, online, owner=owner).candidates
    own = next((item for item in found if item.device_id == device_id), None)
    if own is None or not own.fit().full:
        return STAYS_NOT_FULL, None
    others = [item for item in found if item.device_id != device_id]
    decision = choose(others)
    if not isinstance(decision, Placement):
        return STAYS_NO_DEVICE, None
    chosen = next(item for item in others if item.device_id == decision.device_id)
    if chosen.fit().full:
        return STAYS_NO_DEVICE, None
    return MOVED, decision.device_id


def handle(connection: Connection, session_id: UUID, now: datetime, online: int) -> Outcome:
    """Move one waiting session if it may move and another device takes it (module docstring)."""
    connection.execute("SELECT pg_advisory_xact_lock(%s)", (AUDIT_LOCK,))
    head = connection.execute(
        "SELECT t.id, t.wg_id, t.owner_id FROM hub.session s JOIN hub.task t ON t.id = s.task_id WHERE s.id = %s",
        (session_id,),
    ).fetchone()
    if head is None:
        return Outcome(STAYS_SKIPPED)
    locked = connection.execute("SELECT id FROM hub.task WHERE id = %s FOR UPDATE SKIP LOCKED", (head[0],)).fetchone()
    if locked is None:
        return Outcome(STAYS_SKIPPED)
    found = waiting(connection, now, online, session_id=session_id)
    if not found:
        return Outcome(STAYS_SKIPPED)
    item = found[0]
    if not prompts.routing(connection, [item.task_id])[str(session_id)].pending:
        # nothing for the next attempt to take (a start without a first prompt): ending it would fail the task
        return Outcome(STAYS_SKIPPED)
    reason, device = target(connection, UUID(str(head[1])), UUID(str(head[2])), item.device_id, now, online)
    if device is None:
        return Outcome(reason)
    applied = apply(connection, session_id, FAILED, CAPACITY_EXHAUSTED, now, received_at=now, reported_by=None)
    applied.effects.hint(UUID(item.device_id), RECONCILE_HINT, {})
    LOG.warning(
        "placement_moved session_id=%s task_id=%s from_device=%s to_device=%s reason=device_full",
        session_id,
        item.task_id,
        item.device_id,
        device,
    )
    return Outcome(MOVED, device, applied.effects)


def run(context: Any) -> int:
    """One pass (module docstring); the number of sessions moved."""
    online = context.config.device_online_seconds
    with transaction(context.pool) as connection:
        now = context.clock()
        found = waiting(connection, now, online)
    moved = 0
    first_pass = now - timedelta(seconds=MOVE_SECONDS + INTERVAL_SECONDS)
    for item in found:
        with transaction(context.pool) as connection:
            outcome = handle(connection, item.session_id, context.clock(), online)
        if outcome.effects is not None:
            moved += 1
            outcome.effects.flush()
        elif outcome.reason == STAYS_NO_DEVICE and item.since > first_pass:
            # once, when the wait first passes `MOVE_SECONDS` (module docstring)
            LOG.warning(
                "placement_waiting session_id=%s task_id=%s device_id=%s reason=device_full",
                item.session_id,
                item.task_id,
                item.device_id,
            )
    return moved
