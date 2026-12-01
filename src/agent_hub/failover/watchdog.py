"""The watchdog of the transitional session states (HOT-51 point 2, ADR-371).

A session passes through states that last seconds to minutes when everything works: the start chain (`requested` on
a device, `vm_assigning`, `vm_ready`, `sandbox_ready`, `agent_starting`, `prompt_delivering`), `resuming` and
`stopping`. On 2026-12-01 a task sat 7.5 hours in `starting` (its session `resuming`, two prompts unanswered) and the
overview counted it as running, until a person stopped it by hand. Each of these states now has a maximum duration
(`MAX_SECONDS`). `run(context)` (job `failover.watchdog`, every `INTERVAL_SECONDS` of `agent_hub.failover.jobs`, in
every hub process) ends a session that stays longer:

- **Age** of the state: the hub time of the session's newest transition; for `requested` the time the scheduler placed
  it on a device (`session.placed_at`, else its creation; a session still waiting for a device is not placed - its
  task is `scheduling` with the scheduler's reason - and is not watched).
- **Not watched:** a local session on its starter's own Mac (ADR-308), a session marked interrupted and a session whose
  device is not online - a device that is away is the device failure's (`agent_hub.failover.sweep`, ADR-087), which
  moves or keeps its sessions.
- **A start, resume or delivery that does not end:** the hub ends the session `failed` with the reason `stalled` (actor
  the hub), sends its device the hint `reconcile` - the runner no longer finds the session in its desired state and
  stops its processes in the VM - and, for a main session, lets `agent_hub.sessions.recovery` start the next attempt
  with the unanswered instruction (HOT-51 point 1, within its limit); only when that does not help either does the task
  count as stuck.
- **A stop that does not end** (`stopping`): the hub ends the session `stopped` with the reason `stalled`; nothing is
  started again (a person or a closing task asked for the stop); the hint `reconcile` goes to its device.

Each session is handled in a transaction of its own, under the lock order of the tasks area with `SKIP LOCKED` (the
audit lock first, then the task row and the session row, as `failover.sweep`): a session another writer holds is taken
at the next run, and its state and age are read again under the lock. The effects go out after each commit. The
function answers the number of sessions ended; each is logged (`session_stalled`).
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, cast
from uuid import UUID

import psycopg

from agent_hub.audit.chain import AUDIT_LOCK
from agent_hub.db.pool import transaction
from agent_hub.scheduler import load
from agent_hub.sessions import recovery
from agent_hub.sessions.derive import FAILED, INTERRUPTED_SQL, STOPPED, STOPPING
from agent_hub.sessions.effects import Effects
from agent_hub.sessions.taskstate import HUB, TaskRow
from agent_hub.sessions.transitions import SessionRow, record

Connection = psycopg.Connection[Any]
LOG = logging.getLogger("agent_hub.failover.watchdog")
MAX_SECONDS = {
    "requested": 1200,
    "vm_assigning": 1200,
    "vm_ready": 600,
    "sandbox_ready": 600,
    "agent_starting": 900,
    "prompt_delivering": 1200,
    "resuming": 1200,
    "stopping": 600,
}
"""The maximum duration of each transitional state in seconds: well above a slow but working start (on 2026-12-01
fourteen starts at once took 5 to 8 minutes, HOT-42), far below the hours a lost one stayed."""
RECONCILE_HINT = "reconcile"
STALLED = recovery.STALLED
SINCE_SQL = (
    "CASE WHEN s.state = 'requested' THEN COALESCE(s.placed_at, s.created_at) ELSE"
    " (SELECT max(t.received_at) FROM hub.session_transition t WHERE t.session_id = s.id) END"
)
"""SQL over `hub.session s`: since when the session is in its current state (module docstring, "Age")."""
_WATCHED = (
    f"SELECT s.id, s.task_id, s.state, {SINCE_SQL} FROM hub.session s WHERE s.state = ANY(%s)"
    f" AND s.device_id IS NOT NULL AND NOT s.local_session AND NOT {INTERRUPTED_SQL}"
    " AND EXISTS (SELECT 1 FROM hub.device_presence p WHERE p.device_id = s.device_id AND p.last_heartbeat_at > %s)"
    " ORDER BY s.created_at, s.id"
)


@dataclass(frozen=True)
class Watched:
    """A watched session, locked: its device, state, since when and its depth."""

    id: UUID
    device_id: UUID
    state: str
    since: datetime
    depth: int


def overdue(state: str, since: datetime, now: datetime) -> bool:
    """The session stayed longer in its transitional state than allowed (`MAX_SECONDS`; any other state: never)."""
    limit = MAX_SECONDS.get(state)
    return limit is not None and since <= now - timedelta(seconds=limit)


def _locked(connection: Connection, task_id: UUID, session_id: UUID) -> tuple[TaskRow, Watched] | None:
    """The task and the session, both locked `SKIP LOCKED`; None when another writer holds one of them."""
    task = connection.execute(
        "SELECT id, org_id, wg_id, owner_id, state, state_reason FROM hub.task WHERE id = %s FOR UPDATE SKIP LOCKED",
        (task_id,),
    ).fetchone()
    if task is None:
        return None
    found = connection.execute(
        f"SELECT s.id, s.device_id, s.state, {SINCE_SQL}, s.depth FROM hub.session s WHERE s.id = %s"
        " FOR UPDATE SKIP LOCKED",
        (session_id,),
    ).fetchone()
    if found is None:
        return None
    return TaskRow(*task), Watched(*cast(tuple[UUID, UUID, str, datetime, int], found))


def handle(connection: Connection, task_id: UUID, session_id: UUID, now: datetime, effects: Effects) -> bool:
    """End one stalled session (module docstring); whether it ended."""
    connection.execute("SELECT pg_advisory_xact_lock(%s)", (AUDIT_LOCK,))
    locked = _locked(connection, task_id, session_id)
    if locked is None or not overdue(locked[1].state, locked[1].since, now):
        return False
    task, found = locked
    row = SessionRow(found.id, task.id, found.device_id, found.state)
    if found.state == STOPPING:
        record(connection, task, row, STOPPED, STALLED, at=now, received_at=now, actor=HUB, effects=effects)
    else:
        plan = None
        if found.depth == 0:
            plan = recovery.planned(connection, task, found.id, STALLED, was=found.state, now=now)
        record(
            connection, task, row, FAILED, STALLED, at=now, received_at=now, actor=HUB, effects=effects, derive=not plan
        )
        if plan is not None:
            recovery.start(connection, task, found.id, plan, now=now, effects=effects)
    effects.hint(found.device_id, RECONCILE_HINT, {})
    LOG.warning("session_stalled session_id=%s state=%s since=%s", found.id, found.state, found.since.isoformat())
    return True


def run(context: Any) -> int:
    """One pass (module docstring); the number of sessions ended."""
    with transaction(context.pool) as connection:
        now = context.clock()
        found = connection.execute(
            _WATCHED, (list(MAX_SECONDS), load.online_after(now, context.config.device_online_seconds))
        ).fetchall()
    ended = 0
    for session_id, task_id, state, since in found:
        if not overdue(state, since, now):
            continue
        effects = Effects()
        with transaction(context.pool) as connection:
            ended += handle(connection, task_id, session_id, context.clock(), effects)
        effects.flush()
    return ended
