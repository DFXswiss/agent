"""A session waiting on a full device moves to a device of its workgroup with room (ADR-075 addendum 11, ADR-049).

The scheduler places a session on a device; until the runner starts it there, it waits in that device's queue. On
2026-12-04 a device of the DFX workgroup had 0 of 28 VM slots free and 101 sessions, while another device of the same
workgroup had 36 of 59 free: the sessions placed on the full device waited there, and nothing moved them before the
watchdog ended them after 20 minutes (`agent_hub.failover.watchdog`). `run(context)` (job `scheduler.move`, every
`INTERVAL_SECONDS`) moves such a session when all of this holds:

- it is the newest main session of an open task, still `requested` on its device (the runner has not begun its start:
  a session in `vm_assigning` or later may be starting its VM and is left to the watchdog), has no VM (`vm_id` NULL),
  never worked, is not interrupted, holds an undelivered prompt (the next attempt takes it; a start without a first
  prompt stays), and has waited there for `MOVE_SECONDS` or more since the scheduler placed it (`placed_at`, else its
  creation - the age the watchdog uses for `requested`, `watchdog.SINCE_SQL`);
- its task has no chosen device (`hub.task.placement_device_id`: a person's choice is kept, it waits there), no other
  live session (a subagent works with it) and no work VM that reported in the last `WORK_VM_SECONDS` (a `workvm`
  sample of any session of the task, `hub.metric_sample`): work in a VM is never moved;
- its device is online and **full** without it (`agent_hub.scheduler.core.Fit.full`: the capacity warning and no free
  slot, the session itself not counted as one of the device's pending sessions);
- another device of the workgroup takes it now at a level of its own: the scheduler's order over the candidates without
  that device (`agent_hub.scheduler.load.inputs`, with the task's owner) starts with a device that is neither full nor
  `LAST_RESORT` (a device that refused the workgroup is no place to move to).

Then the hub ends the session `failed` with `capacity_exhausted` on the device's behalf (actor the hub; the audit row
`session.failed` names the device), the same step as the runner's refusal of a start (`agent_hub.sessions.retry`): the
next attempt takes the session's undelivered prompts and the scheduler places it, while the device that gave it up
counts as full until its next heartbeat (`agent_hub.scheduler.load`) - for every workgroup, as after a refusal of the
runner, so another workgroup may miss that device's last slot for up to one heartbeat. Like such a refusal, the move
counts towards `AGENT_HUB_CAPACITY_REFUSALS`: a session that keeps being given up waits
`AGENT_HUB_REFUSAL_HOLD_SECONDS` before its next attempt (`agent_hub.sessions.retry`). The device gets the hint `reconcile`, so its runner drops the
session. Without such a device the session stays where it waits (it keeps its place in that device's queue) and the
hub logs which device holds it and why (`placement_waiting ... reason=device_full`) in the run in which its wait passes
`MOVE_SECONDS` (one line per hub process as a rule; a run that starts late may skip it).

Each run reads the candidates of every workgroup once without locks and decides which sessions would move; only those
are handled, each in a transaction of its own under the lock order of `agent_hub.failover.watchdog` (the audit lock,
then the task row and the session row, `SKIP LOCKED`): a session another writer holds is taken at the next run, and
every condition is read again under the locks. The effects go out after each commit. The function answers the number
of sessions moved.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

import psycopg

from agent_hub.audit.chain import AUDIT_LOCK
from agent_hub.db.pool import transaction
from agent_hub.failover import watchdog
from agent_hub.scheduler import load
from agent_hub.scheduler.core import CAPACITY_EXHAUSTED, LAST_RESORT, Candidate, ranked
from agent_hub.sessions import prompts
from agent_hub.sessions.derive import FAILED, INTERRUPTED_SQL
from agent_hub.sessions.effects import Effects
from agent_hub.sessions.transitions import apply

Connection = psycopg.Connection[Any]
LOG = logging.getLogger("agent_hub.scheduler.move")
MOVE_SECONDS = 180
"""How long a session waits on a full device before it moves (module docstring). Not the watchdog's `MAX_SECONDS`
(20 minutes for `requested`): that bound ends a start that hangs on any device; this one only hands a session that
has not begun to start to a device with room, which is cheap and safe much earlier."""
WORK_VM_SECONDS = 300
"""A work VM of the task that reported within this time counts as running: five of its 60 s samples. Not the 15
minutes of `SESSION_GRACE` (`agent_hub.monitoring.read`), which keeps an ended session visible in the overview; here
a short liveness window is wanted, after which a work VM that stopped reporting no longer ties the session."""
INTERVAL_SECONDS = 15.0
"""The interval of the job `scheduler.move` (`agent_hub.scheduler.jobs`): also the window of the log line."""
RECONCILE_HINT = watchdog.RECONCILE_HINT
WAITING_SQL = (
    "SELECT s.id, s.task_id, s.device_id, COALESCE(s.placed_at, s.created_at), t.wg_id, t.owner_id FROM hub.session s"
    " JOIN hub.task t ON t.id = s.task_id"
    " WHERE s.depth = 0 AND s.state = 'requested' AND s.device_id IS NOT NULL AND s.vm_id IS NULL"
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
"""The sessions that may move (module docstring, every condition but the prompt and the devices' capacity)."""
MOVED = "moved"
STAYS_SKIPPED = "skipped"
"""Another writer holds the task or the session, it no longer waits (it started, ended or got a VM), or it holds no
prompt for the next attempt."""
STAYS_NOT_FULL = "not_full"
"""Its device is not full: it waits in an ordinary queue."""
STAYS_NO_DEVICE = "no_device"
"""Its device is full, but no other device of the workgroup takes it now at a level of its own."""


@dataclass(frozen=True)
class Waiting:
    """A session that waits on its device: its task, device, since when, and its task's workgroup and owner."""

    session_id: UUID
    task_id: UUID
    device_id: str
    since: datetime
    wg_id: UUID
    owner_id: UUID


@dataclass(frozen=True)
class Outcome:
    """What `handle` did: `MOVED` to a device, or why the session stays (`STAYS_*`)."""

    reason: str
    device_id: str | None = None
    effects: Effects | None = None


def waiting(
    connection: Connection, now: datetime, online_seconds: int, *, session_id: UUID | None = None
) -> list[Waiting]:
    """The sessions that may move at the hub time `now` (all, or only `session_id`, locked `SKIP LOCKED`)."""
    params: list[Any] = [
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
        Waiting(UUID(str(row[0])), UUID(str(row[1])), str(row[2]), row[3], UUID(str(row[4])), UUID(str(row[5])))
        for row in connection.execute(sql, params).fetchall()
    ]


def decide(found: list[Candidate], device_id: str) -> tuple[str, str | None]:
    """`(MOVED, device)` for a session waiting on `device_id`, given the candidates of its task (with its owner), or
    `(STAYS_NOT_FULL, None)` / `(STAYS_NO_DEVICE, None)` (module docstring)."""
    own = next((item for item in found if item.device_id == device_id), None)
    # the waiting session is one of the device's pending sessions: whether the device is full without it
    if own is None or not replace(own, pending=max(own.pending - 1, 0)).fit().full:
        return STAYS_NOT_FULL, None
    order = ranked(item for item in found if item.device_id != device_id)
    if not order or order[0][1].level == LAST_RESORT:  # a full device is never more than `LAST_RESORT`
        return STAYS_NO_DEVICE, None
    return MOVED, order[0][0].device_id


def target(
    connection: Connection, wg_id: UUID, owner: UUID, device_id: str, *, now: datetime, online: int
) -> tuple[str, str | None]:
    """`decide` on the scheduler's inputs read now (module docstring)."""
    return decide(load.inputs(connection, wg_id, now, online, owner=owner).candidates, device_id)


def handle(connection: Connection, session_id: UUID, now: datetime, online: int) -> Outcome:
    """Move one waiting session if it may move and another device takes it (module docstring)."""
    connection.execute("SELECT pg_advisory_xact_lock(%s)", (AUDIT_LOCK,))
    head = connection.execute("SELECT task_id FROM hub.session WHERE id = %s", (session_id,)).fetchone()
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
    reason, device = target(connection, item.wg_id, item.owner_id, item.device_id, now=now, online=online)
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


def _planned(connection: Connection, found: list[Waiting], now: datetime, online: int) -> dict[UUID, str]:
    """Without locks: what `decide` answers for each waiting session that holds a prompt (the candidates read once per
    workgroup, the owner's credential wraps once per owner and workgroup)."""
    per_wg: dict[UUID, list[Candidate]] = {}
    per_owner: dict[tuple[UUID, UUID], list[Candidate]] = {}
    answers: dict[UUID, str] = {}
    pending = prompts.routing(connection, sorted({str(item.task_id) for item in found})) if found else {}
    for item in found:
        if not pending[str(item.session_id)].pending:
            answers[item.session_id] = STAYS_SKIPPED  # nothing for the next attempt to take (`handle`)
            continue
        if item.wg_id not in per_wg:
            per_wg[item.wg_id] = load.candidates(connection, item.wg_id, now, online)
        key = (item.wg_id, item.owner_id)
        if key not in per_owner:
            per_owner[key] = load.with_owner(connection, per_wg[item.wg_id], item.owner_id)
        answers[item.session_id] = decide(per_owner[key], item.device_id)[0]
    return answers


def run(context: Any) -> int:
    """One pass (module docstring); the number of sessions moved."""
    online = context.config.device_online_seconds
    with transaction(context.pool) as connection:
        now = context.clock()
        found = waiting(connection, now, online)
        planned = _planned(connection, found, now, online)
    moved = 0
    first_pass = now - timedelta(seconds=MOVE_SECONDS + INTERVAL_SECONDS)
    for item in found:
        reason = planned[item.session_id]
        if reason == MOVED:
            with transaction(context.pool) as connection:
                outcome = handle(connection, item.session_id, context.clock(), online)
            reason = outcome.reason
            if outcome.effects is not None:
                moved += 1
                outcome.effects.flush()
        if reason == STAYS_NO_DEVICE and item.since > first_pass:
            LOG.warning(
                "placement_waiting session_id=%s task_id=%s device_id=%s reason=device_full",
                item.session_id,
                item.task_id,
                item.device_id,
            )
    return moved
