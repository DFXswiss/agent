"""Creating main sessions and placing them on a device (03-api.md sections 4.6.1-4.6.3, ADR-002, ADR-021).

`create_main_session` inserts a session of depth 0 in state `requested` (agent `claude-code` by default, or the
task-pinned `codex-app-server`; `triggered_by` = the author of the prompt it is created for, ADR-083 section 2) with
its first transition and the audit row `session.requested`, then `place` applies the scheduler's
decision: with a device it sets `device_id`, `estimate_ms` and `placed_at` (the hub time of the placement, from which
the watchdog measures a placed `requested` session, `agent_hub.failover.watchdog`) and records the hint
`session.start {session_id}` for
that device; without one the session waits (`device_id` NULL) and the task stays `scheduling` with the scheduler's
reason. Both end with the `session` frame and the task derivation. Callers hold the task row (`lock_task`) or have
just created it.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any
from uuid import UUID

import psycopg

from agent_hub.device.features import CODEX_APP_SERVER
from agent_hub.scheduler.core import Decision, Placement
from agent_hub.sessions import rows
from agent_hub.sessions.effects import Effects
from agent_hub.sessions.taskstate import Actor, TaskRow, audit, refresh_task

Connection = psycopg.Connection[Any]
DEFAULT_AGENT_KIND = "claude-code"
AGENT_KIND = DEFAULT_AGENT_KIND
CODEX_AGENT_KIND = "codex-app-server"
AGENT_KINDS = frozenset({DEFAULT_AGENT_KIND, CODEX_AGENT_KIND})
START_HINT = "session.start"


def task_agent_kind(connection: Connection, task_id: UUID) -> str:
    """The immutable runtime of a task, or the legacy default before its first session."""
    row = connection.execute(
        "SELECT agent_kind FROM hub.session WHERE task_id = %s AND depth = 0 ORDER BY created_at, id LIMIT 1",
        (task_id,),
    ).fetchone()
    return DEFAULT_AGENT_KIND if row is None else str(row[0])


def task_agent_feature(connection: Connection, task_id: UUID) -> str | None:
    """The scheduler capability required by the task's pinned runtime."""
    return CODEX_APP_SERVER if task_agent_kind(connection, task_id) == CODEX_AGENT_KIND else None


def place(
    connection: Connection,
    task: TaskRow,
    session_id: UUID,
    decision: Decision,
    now: datetime,
    *,
    actor: Actor,
    effects: Effects,
    reopen: bool = False,
) -> TaskRow:
    """Apply the scheduler's decision to a waiting session (module docstring); the task after the derivation
    (`reopen`: a follow-up prompt reopens a closed task)."""
    reason = None
    if isinstance(decision, Placement):
        connection.execute(
            "UPDATE hub.session SET device_id = %s, estimate_ms = %s, placed_at = %s WHERE id = %s",
            (decision.device_id, decision.estimate_ms, now, session_id),
        )
        effects.hint(decision.device_id, START_HINT, {"session_id": str(session_id)})
    else:
        reason = decision.reason
    effects.org_frame(task.org_id, "session", rows.session_frame(connection, session_id))
    return refresh_task(connection, task, now, actor, effects, scheduling_reason=reason, reopen=reopen)


def create_main_session(
    connection: Connection,
    task: TaskRow,
    session_id: UUID,
    decision: Decision,
    now: datetime,
    *,
    actor: Actor,
    effects: Effects,
    reopen: bool = False,
    reason: str | None = None,
    triggered_by: UUID | None = None,
    local: bool = False,
    agent_kind: str | None = None,
) -> TaskRow:
    """A new main session of the task, placed by `decision` (module docstring); `reason` is the reason of its first
    transition (`capacity_exhausted` for the hub's attempt after a refusal, `agent_hub.sessions.retry`),
    `triggered_by` the author of the first prompt it is created for, `local` a local session on its starter's own Mac
    (ADR-308, placed on that Mac without the scheduler)."""
    inherited = connection.execute(
        "SELECT 1 FROM hub.session WHERE task_id = %s AND depth = 0 LIMIT 1", (task.id,)
    ).fetchone()
    pinned = task_agent_kind(connection, task.id)
    chosen = pinned if agent_kind is None else agent_kind
    if chosen not in AGENT_KINDS or (inherited is not None and chosen != pinned):
        raise ValueError("agent kind differs from the task's pinned runtime")
    connection.execute(
        "INSERT INTO hub.session (id, task_id, org_id, wg_id, owner_id, depth, state, agent_kind, created_at,"
        " triggered_by, local_session) VALUES (%s, %s, %s, %s, %s, 0, 'requested', %s, %s, %s, %s)",
        (session_id, task.id, task.org_id, task.wg_id, task.owner_id, chosen, now, triggered_by, local),
    )
    connection.execute(
        "INSERT INTO hub.session_transition (session_id, seq, state, reason, at, received_at, reported_by)"
        " VALUES (%s, 1, 'requested', %s, %s, %s, NULL)",
        (session_id, reason, now, now),
    )
    audit(
        connection,
        actor,
        "session.requested",
        task,
        now,
        detail={"reason": reason, "model_access": None, "model_id": None},
        session_id=session_id,
        target=("session", session_id),
    )
    return place(connection, task, session_id, decision, now, actor=actor, effects=effects, reopen=reopen)
