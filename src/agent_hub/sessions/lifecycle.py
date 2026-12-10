"""Creating main sessions and placing them on a device (03-api.md sections 4.6.1-4.6.3, ADR-002, ADR-021).

`create_main_session` inserts a session of depth 0 in state `requested` (agent `claude-code` by default, or the
task-pinned `codex-app-server`; `triggered_by` = the author of the prompt it is created for, ADR-083 section 2) with its
first transition and the audit row `session.requested` - a session that continues another one with its marks
(`Continues`: `failover_of`, `restore_object`, `moved_from`), which the decision of its model access reads -, then
`place` applies the scheduler's decision: with a device it sets `device_id`, `estimate_ms` and `placed_at` (the hub time
of the placement, from which the watchdog measures a placed `requested` session, `agent_hub.failover.watchdog`), records
the hint `session.start {session_id}` for that device and writes the placement log line `scheduler.placed session=
device=` with the scores of all candidates (`Placement.detail`, ADR-819 section 11), and the hub decides the model
access of the placed session in the same transaction (`agent_hub.models.access.decide_placed`, ADR-818 section 1: the
access order, the decision log and the log line `access.chosen`); without one the session waits (`device_id` NULL) and
the task stays `scheduling` with the scheduler's reason - when that reason becomes `load_unknown` the line
`scheduler.waiting session= reason=load_unknown not_eligible=` names the devices without a measurement, once per change
of the reason. Both end with the `session` frame and the task derivation. The frame of a newly created main session also
carries the task's `task_usage` (`agent_hub.consumption.totals.usage_totals`): the context share is the newest main
session's, unknown until its first usage item, so the chat's usage strip drops the former main session's share at once.
Callers hold the task row (`lock_task`) or have just created it."""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import datetime
from typing import Any
from uuid import UUID

import psycopg

from agent_hub.consumption.totals import usage_totals
from agent_hub.device.features import CODEX_APP_SERVER
from agent_hub.models import access
from agent_hub.scheduler.core import LOAD_UNKNOWN, Decision, Placement
from agent_hub.sessions import rows
from agent_hub.sessions.effects import Effects
from agent_hub.sessions.taskstate import Actor, TaskRow, audit, refresh_task

Connection = psycopg.Connection[Any]
LOG = logging.getLogger("agent_hub.scheduler")
DEFAULT_AGENT_KIND = "claude-code"
AGENT_KIND = DEFAULT_AGENT_KIND
CODEX_AGENT_KIND = access.CODEX_AGENT_KIND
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
    created: bool = False,
) -> TaskRow:
    """Apply the scheduler's decision to a waiting session (module docstring); the task after the derivation
    (`reopen`: a follow-up prompt reopens a closed task; `created`: the session was just created, so the frame also
    carries the task's `task_usage`)."""
    reason = None
    if isinstance(decision, Placement):
        connection.execute(
            "UPDATE hub.session SET device_id = %s, estimate_ms = %s, placed_at = %s WHERE id = %s",
            (decision.device_id, decision.estimate_ms, now, session_id),
        )
        effects.hint(decision.device_id, START_HINT, {"session_id": str(session_id)})
        LOG.info("scheduler.placed session=%s device=%s %s", session_id, decision.device_id, decision.detail)
        # the hub decides the model access of the session it places (ADR-818 section 1)
        access.decide_placed(connection, session_id, now, trigger=access.START)
    else:
        reason = decision.reason
        if reason == LOAD_UNKNOWN and task.state_reason != reason:
            # once per change of the reason: the devices without a load measurement are named (ADR-819 section 11)
            LOG.info("scheduler.waiting session=%s reason=%s %s", session_id, reason, decision.detail)
    frame = rows.session_frame(connection, session_id)
    if created:
        # a new main session: its context share is not known yet, so the strip must not keep the former one's
        frame["task_usage"] = usage_totals(connection, task.id)
    effects.org_frame(task.org_id, "session", frame)
    return refresh_task(connection, task, now, actor, effects, scheduling_reason=reason, reopen=reopen)


@dataclass(frozen=True)
class Continues:
    """The marks of a new main session that continues another one, set with its row (`create_main_session`): the
    decision of its model access in `place` reads `failover_of` - the successor takes the binding of the session it
    continues and stays in that provider family (ADR-791 section 2, `agent_hub.models.access.BOUND_FAMILY`) -, so a
    mark written after the placement would come too late."""

    failover_of: UUID | None = None
    """The session it continues after a device failure, a failed attempt or a cut turn (ADR-087 section 3)."""
    restore_object: UUID | None = None
    """The checkpoint pinned for it (`agent_hub.sessions.failover`)."""
    moved_from: UUID | None = None
    """The session a move released, whose end created it (ADR-631 section 3 step 4)."""


NOTHING = Continues()
"""A main session that continues no other one."""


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
    continues: Continues = NOTHING,
    agent_kind: str | None = None,
) -> TaskRow:
    """A new main session of the task, placed by `decision` (module docstring); `reason` is the reason of its first
    transition (`capacity_exhausted` for the hub's attempt after a refusal, `agent_hub.sessions.retry`),
    `triggered_by` the author of the first prompt it is created for, `continues` the marks of the session it
    continues (`Continues`), stored with its row and so before `place` decides its model access; `agent_kind` selects
    the task's runtime."""
    inherited = connection.execute(
        "SELECT 1 FROM hub.session WHERE task_id = %s AND depth = 0 LIMIT 1", (task.id,)
    ).fetchone()
    pinned = task_agent_kind(connection, task.id)
    chosen = pinned if agent_kind is None else agent_kind
    if chosen not in AGENT_KINDS or (inherited is not None and chosen != pinned):
        raise ValueError("agent kind differs from the task's pinned runtime")
    connection.execute(
        "INSERT INTO hub.session (id, task_id, org_id, wg_id, owner_id, depth, state, agent_kind, created_at,"
        " triggered_by, failover_of, restore_object, moved_from)"
        " VALUES (%s, %s, %s, %s, %s, 0, 'requested', %s, %s, %s, %s, %s, %s)",
        (
            session_id,
            task.id,
            task.org_id,
            task.wg_id,
            task.owner_id,
            chosen,
            now,
            triggered_by,
            continues.failover_of,
            continues.restore_object,
            continues.moved_from,
        ),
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
    return place(connection, task, session_id, decision, now, actor=actor, effects=effects, reopen=reopen, created=True)
