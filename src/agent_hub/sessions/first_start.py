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
one: a lock another transaction holds is waited for at most `agent_hub.audit.chain.BRIEF_WAIT_MS`, a failure is rolled
back, and either leaves the child to the next pass while this one goes on. A try alone would not do for the audit lock:
under load it is held nearly every time.

The pass at the hub's start also binds the configuration an access decision needs (`agent_hub.scheduler.settings.bind`),
before the first registration can ask for one: without it `agent_hub.models.access.decide_placed` decides nothing, and
the registration would commit a placed child without an order.

Every find is a defect of the path that should have started the child, so each writes one line with the session, its age
and the path: `first_start.recovered` once it is started, `first_start.held` when a lock was not free and
`first_start.failed` with the class of the error. Before it starts them, each pass measures how long the oldest of them,
and the oldest main session the scheduler's worker has not judged, was without a decision, for the alarm
(`agent_hub.sessions.start_figures`).
"""

from __future__ import annotations

import logging
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

import psycopg

from agent_hub.audit.chain import AuditHeld, brief_audit_lock
from agent_hub.db.pool import transaction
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
"""The placed children without an order, oldest first. A placed child has no VM until its runner names one, so the
partial index `session_device_awaited`, which holds only sessions on their way to a VM, serves the read."""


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
    return sum(_start(context, child, path, since) for child, (path, since) in children.items())


def _start(context: Any, child: UUID, path: str, since: datetime) -> bool:
    """Start one child in its own transaction; whether this pass did it. Nothing leaves this function: a failure is
    logged, and the next pass tries again."""
    now, effects = context.clock(), Effects()
    age = (now - since).total_seconds()
    try:
        with transaction(context.pool) as connection:
            brief_audit_lock(connection)
            started = child_retry.begin(connection, child, now, effects)
        effects.flush()
    except (AuditHeld, psycopg.errors.LockNotAvailable):
        LOG.warning("first_start.held session=%s age_seconds=%.1f path=%s", child, age, path)
        return False
    except Exception as error:
        LOG.error(
            "first_start.failed session=%s age_seconds=%.1f path=%s error=%s", child, age, path, type(error).__name__
        )
        return False
    if started:
        LOG.warning("first_start.recovered session=%s age_seconds=%.1f path=%s", child, age, path)
    return started
