"""The safety net of the first start of a child (#4724).

A child session a registration places on a device is decided and announced in the registration's own transaction
(`agent_hub.operations.children.create_child`), as every later placement of a child decides and announces it in the
transaction that places it (`agent_hub.sessions.child_retry.start` and `place`). So no placed child is ever committed
without its access order, and its start waits in no queue.

The job `sessions.first_start` (`agent_hub.sessions.jobs`) looks for a child of which that does not hold: before the hub
serves its first request (`at_start`) and then every `JOB_SECONDS`, with the same function (`run`). It finds

- `queue`: an open row of `hub.access_pending` with the trigger `child`, as the hub before #4724 left one for each child
  on another device than its parent's; nothing else carries such a row out (`agent_hub.models.pending` leaves it here),
  and the state of the child's device leaves the child out while the row is open (`agent_hub.device.state.LIVE_SQL`);
- `missing`: a placed child that is `requested` for longer than `GRACE_SECONDS` without an access order
  (`hub.session_access`).

Each one is started by `agent_hub.sessions.child_retry.begin` in a transaction of its own, which reads under the locks
whether the start is still missing: whoever comes second finds it done and changes nothing. No child holds up another
one: a failure is rolled back, the row of a task is waited for at most `agent_hub.audit.chain.BRIEF_WAIT_MS`, and either
leaves the child to the next pass while this one goes on. The audit lock every start needs is waited for by the passes
in a row that did not get it (`WAITS_MS`), none longer than a statement may take, and from the third pass on behind a
place in the line of its writers (`PLACES_MS`): PostgreSQL grants it in the order of the waits, so under load a pass
that only waited briefly would never start anything. A pass that did not get it ends there,
since no other child of it would.

The pass at the hub's start also binds the configuration an access decision needs (`agent_hub.scheduler.settings.bind`),
before the first registration can ask for one: without it `agent_hub.models.access.decide_placed` decides nothing, and
the registration would commit a placed child without an order.

Every find is a defect of the path that should have started the child, so each writes one line with the session, its age
and the path: `first_start.recovered` once it is started, `first_start.held` when a lock was not free and
`first_start.failed` with the class of the error. Before it starts them, each pass measures how long the oldest of them,
and the oldest main session the scheduler's worker has not judged, was without a decision, for the alarm
(`agent_hub.sessions.start_figures`). A child it started is named with its whole wait until the order was committed, the
wait for the locks of its start included (#5348).
"""

from __future__ import annotations

import logging
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

import psycopg

from agent_hub.audit.chain import BRIEF_WAIT_MS, AuditHeld, brief_audit_lock
from agent_hub.db.pool import transaction
from agent_hub.jobs import turns
from agent_hub.scheduler import settings
from agent_hub.sessions import child_retry, start_figures
from agent_hub.sessions.effects import Effects

Connection = psycopg.Connection[Any]
LOG = logging.getLogger("agent_hub.sessions.first_start")
JOB = "sessions.first_start"
JOB_SECONDS = 5.0
"""The period of the job."""
GRACE_SECONDS = 3.0
"""How long a placed child may be without an order before it counts as missed."""
WAITS_MS = (BRIEF_WAIT_MS, 320, turns.WAITS_MS[-1])
"""The wait for the audit lock by how many passes in a row did not get it, the last one for every further pass."""
PLACES_MS = (0, 0, 2000)
"""The wait for a place in the line of its writers before that (`agent_hub.jobs.turns.in_line`), by the same count."""
QUEUE, MISSING = "queue", "missing"
"""The path that left the child (module docstring)."""

LEFT_SQL = (
    "SELECT a.subject::uuid, a.requested_at FROM hub.access_pending a"
    " WHERE a.decided_at IS NULL AND a.occasion = 'session' AND a.trigger = 'child' ORDER BY a.pos"
)
"""The children whose start an open row holds, oldest first, among the open rows alone (`access_pending_open`)."""
MISSING_SQL = (
    "SELECT s.id, COALESCE(s.placed_at, s.created_at) FROM hub.session s"
    " WHERE s.vm_id IS NULL AND s.state = 'requested' AND s.device_id IS NOT NULL AND s.parent_session_id IS NOT NULL"
    " AND COALESCE(s.placed_at, s.created_at) <= %s"
    " AND NOT EXISTS (SELECT 1 FROM hub.session_access a WHERE a.session_id = s.id) ORDER BY 2, 1"
)
"""The placed children without a VM and without an order, oldest first. A child has no VM until its runner names one, so
the partial indexes `session_vm_awaited` and `session_vm_pending`, which hold only sessions without a VM, serve it. Only
a child that joins the VM of its parent has it from its registration (`agent_hub.operations.children.create_child`);
this read leaves it out, since it would otherwise go through every live session of the hub."""


class Refusals:
    """The passes in a row that did not get the audit lock (the job runs one pass at a time)."""

    def __init__(self) -> None:
        self.count = 0

    def wait_ms(self) -> int:
        return WAITS_MS[min(self.count, len(WAITS_MS) - 1)]

    def place_ms(self) -> int:
        return PLACES_MS[min(self.count, len(PLACES_MS) - 1)]


REFUSALS = Refusals()


def found(connection: Connection, now: datetime) -> dict[UUID, tuple[str, datetime]]:
    """The children whose start is missing, each with its path and the time its start was due (module docstring)."""
    late = connection.execute(MISSING_SQL, (now - timedelta(seconds=GRACE_SECONDS),)).fetchall()
    children = {UUID(str(session)): (MISSING, since) for session, since in late}
    left = connection.execute(LEFT_SQL).fetchall()
    return children | {UUID(str(session)): (QUEUE, since) for session, since in left}


def run(context: Any) -> int:
    """One pass (module docstring); how many children it started."""
    settings.bind(context.config)
    now = context.clock()
    with transaction(context.pool) as connection:
        children = found(connection, now)
        due = {
            start_figures.ORDER: min((since for _path, since in children.values()), default=None),
            start_figures.PLACEMENT: start_figures.unjudged(connection, now),
        }
    start_figures.STATE.keep(now, due)
    started, held = 0, False
    for child, (path, since) in children.items():
        if not held:
            try:
                started += _start(context, child, path, since)
                continue
            except AuditHeld:
                held = True
        _held(context, child, path, since)
    REFUSALS.count = REFUSALS.count + 1 if held else 0
    return started


def _held(context: Any, child: UUID, path: str, since: datetime) -> None:
    age = (context.clock() - since).total_seconds()
    LOG.warning("first_start.held session=%s age_seconds=%.1f path=%s", child, age, path)


def _start(context: Any, child: UUID, path: str, since: datetime) -> bool:
    """Start one child in its own transaction; whether this pass did it. Only `AuditHeld` leaves this function: any
    other failure is logged, and the next pass tries again. The child waits until its order is committed, so its age is
    read then: the wait for the locks, which may take seconds (`WAITS_MS`), is a part of it."""
    effects = Effects()
    try:
        with turns.in_line(REFUSALS.place_ms()), transaction(context.pool) as connection:
            brief_audit_lock(connection, REFUSALS.wait_ms())
            turns.bound(connection, BRIEF_WAIT_MS)  # the locks after it
            started = child_retry.begin(connection, child, context.clock(), effects)
        decided = context.clock()
        effects.flush()
    except AuditHeld:
        raise
    except psycopg.errors.LockNotAvailable:
        _held(context, child, path, since)
        return False
    except Exception as error:
        age = (context.clock() - since).total_seconds()
        LOG.error(
            "first_start.failed session=%s age_seconds=%.1f path=%s error=%s", child, age, path, type(error).__name__
        )
        return False
    if started:
        start_figures.STATE.decided(start_figures.ORDER, since, decided)
        age = (decided - since).total_seconds()
        LOG.warning("first_start.recovered session=%s age_seconds=%.1f path=%s", child, age, path)
    return started
