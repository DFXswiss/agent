"""Creating main sessions and placing them on a device (03-api.md sections 4.6.1-4.6.3, ADR-002, ADR-021).

`create_main_session` inserts a session of depth 0 in state `requested` (agent `claude-code`, the only agent software
of v1, `triggered_by` = the author of the prompt it is created for, ADR-083 section 2) with its first transition and
the audit row `session.requested` - a session that continues another one with its marks (`Continues`: `failover_of`,
`restore_object`, `moved_from`), which the decision of its model access reads -, then `place` applies the scheduler's
decision: with a device it sets `device_id`, `join_vm_id` (the running session VM it joins there,
`agent_hub.scheduler.sessionvms`, ADR-3028), `estimate_ms` and `placed_at` (the hub time of the placement, from which
the watchdog measures a placed `requested` session, `agent_hub.failover.watchdog`), records the hint
`session.start {session_id}` for that device and writes the placement log line `scheduler.placed session= device=`
with the scores of all candidates (`Placement.detail`, ADR-819 section 11), and the hub decides the model access of the
placed session in the same transaction (`agent_hub.models.access.decide_placed`, ADR-818 section 1: the access order,
the decision log and the log line `access.chosen`); without one the session waits (`device_id` NULL) and the task
stays `scheduling` with the scheduler's reason (none for a session a request leaves for the scheduler's worker right
after its answer, `agent_hub.scheduler.core.AFTER_ANSWER`, ADR-2431) - when that reason becomes `load_unknown` or
`capacity_exhausted` the line `scheduler.waiting session= reason= not_eligible=` names each device with the point it
failed on, once per change of the reason. Both end with the `session` frame and the task derivation.
The frame of a newly created main session also carries the task's `task_usage`
(`agent_hub.consumption.totals.usage_totals`): the context share is the newest main session's, unknown until its
first usage item, so the chat's usage strip drops the former main session's share at once. Callers hold the task row
(`lock_task`) or have just created it.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import datetime
from typing import Any
from uuid import UUID

import psycopg

from agent_hub.consumption.totals import usage_totals
from agent_hub.models import access
from agent_hub.scheduler import sessionvms
from agent_hub.scheduler.core import CAPACITY_EXHAUSTED, LOAD_UNKNOWN, Decision, Placement
from agent_hub.sessions import compaction_kept, rows
from agent_hub.sessions.effects import Effects
from agent_hub.sessions.taskstate import Actor, TaskRow, audit, refresh_task

Connection = psycopg.Connection[Any]
LOG = logging.getLogger("agent_hub.scheduler")
AGENT_KIND = "claude-code"
START_HINT = "session.start"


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
        # the running session VM of its workgroup and program it joins there, None for a new one (ADR-3028)
        program = sessionvms.program_of(connection, task.id, session_id)
        joins = sessionvms.join(connection, task.wg_id, decision.device_id, program, now)
        connection.execute(
            "UPDATE hub.session SET device_id = %s, estimate_ms = %s, placed_at = %s, join_vm_id = %s WHERE id = %s",
            (decision.device_id, decision.estimate_ms, now, joins, session_id),
        )
        effects.hint(decision.device_id, START_HINT, {"session_id": str(session_id)})
        LOG.info("scheduler.placed session=%s device=%s %s", session_id, decision.device_id, decision.detail)
        # the hub decides the model access of the session it places (ADR-818 section 1); a first wait on an access
        # that refuses the session's model writes its event on the task locked here (`access._first_wait`)
        access.decide_placed(connection, session_id, now, trigger=access.START, effects=effects, placing=task)
    else:
        # a session left for the scheduler's worker waits without a reason until the worker decides (`AFTER_ANSWER`)
        reason = decision.reason or None
        if reason in (LOAD_UNKNOWN, CAPACITY_EXHAUSTED) and task.state_reason != reason:
            # once per change of the reason: each device is named with the point it failed on (ADR-819 section 11), a
            # full one with what is short (ADR-2928)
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
) -> TaskRow:
    """A new main session of the task, placed by `decision` (module docstring); `reason` is the reason of its first
    transition (`capacity_exhausted` for the hub's attempt after a refusal, `agent_hub.sessions.retry`),
    `triggered_by` the author of the first prompt it is created for, `continues` the marks of the session it
    continues (`Continues`), stored with its row and so before `place` decides its model access."""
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
            AGENT_KIND,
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
    # what the task shows of the earlier compaction is the new session's from now on (ADR-5798); the decision of its
    # model access in `place` stores it again once it binds the session to a model
    compaction_kept.keep(connection, [task.id])
    # the new session may be a start of the routing: its predecessor ended and hands it nothing (ADR-1191)
    from agent_hub.sessions import prompts  # noqa: PLC0415 - the routing creates main sessions with this function

    prompts.record_starts(connection, [task.id], now)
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
    # the ends of steps no earlier main session of the task was told of (ADR-4685)
    from agent_hub.notifications import steps  # noqa: PLC0415 - the notifications area reads sessions

    steps.carry(connection, (task.org_id, task.wg_id, task.id), session_id, now)
    return place(connection, task, session_id, decision, now, actor=actor, effects=effects, reopen=reopen, created=True)
