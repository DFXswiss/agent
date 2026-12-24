"""Re-scheduling of waiting sessions (03-api.md section 4.6.2: "the hub re-runs the scheduler when a device of the
workgroup connects or reports capacity"; ADR-075).

A waiting session is a session in state `requested` without a device whose task is not closed and whose `not_before`
(an attempt held back after repeated refusals, ADR-075 section 7) has passed. `reschedule(context, wg_ids)` loads the
scheduler's inputs for each waiting session, oldest first across workgroups, with the
task's chosen device and VM (`hub.task.placement_*`), booking every placement on the chosen candidate (a pending
session there; a new VM it needs takes a slot), so a device that comes back with one free slot
does not get every waiting session - that is room. The order balances the occupancy (ADR-1452): each session's
transaction reads every candidate's work units again after the placement lock (`load.refreshed`), so the sessions
placed before it - in this round or by any other path - count, and a round spreads over the eligible devices instead
of landing on the one with the lowest score: with a device the session is placed (hint `session.start`, task
`starting`);
without one the task keeps waiting and gets the current reason; a session whose reason did not change is left
untouched. A waiting child attempt after a refusal for capacity (`agent_hub.sessions.child_retry`) goes only to a
device the filter of its creation lets through (`child_retry.fitting`: announced `subagent.retry`, not its parent's
device, room for a child, the subagent setting, and for a review child of its own program (ADR-1882) the program's
runtime); without one it waits on and its task is left as it is. Each session
is handled in its own short transaction under the lock order of the tasks area (task row, then session row); a session
that got a device or ended meanwhile is skipped. The effects go out after each commit.

No request runs it (ADR-2431): a request that would place a number of sessions - `PUT /v1/tasks/{task}/placement`, the
attempts after a stored model credential (`agent_hub.sessions.model_retry`), the starts of `POST /v1/device/pr-watch`
(`agent_hub.contexts.watch`) - creates them waiting (`core.AFTER_ANSWER`) or leaves the waiting ones as they are and
records the signal `core.WAITING_SIGNAL` of their workgroup (`core.after_answer`); after its commit the subscriber
queues this function for that workgroup on the scheduler's worker (`agent_hub.scheduler.signals`), which places them
right after the answer, and the job `scheduler.reschedule` places them within 15 s when no context was bound.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import replace
from datetime import datetime
from typing import Any, cast
from uuid import UUID

from agent_hub.db.pool import transaction
from agent_hub.scheduler import health, load, occupancy
from agent_hub.scheduler.core import Candidate, Decision, NoPlacement, Placement
from agent_hub.sessions import child_retry
from agent_hub.sessions.effects import Effects
from agent_hub.sessions.lifecycle import place
from agent_hub.sessions.taskstate import HUB, TaskRow, lock_task
from agent_hub.sessions.transitions import SessionRow, lock_session

_WAITING_FROM = (
    " FROM hub.session s JOIN hub.task t ON t.id = s.task_id WHERE s.device_id IS NULL AND s.state = 'requested'"
    " AND t.state <> 'closed' AND (s.not_before IS NULL OR s.not_before <= %s)"
)
BY_DEVICE = " AND s.wg_id IN (SELECT a.wg_id FROM hub.wg_device a WHERE a.device_id = %s AND a.unassigned_seq IS NULL)"
"""Restriction of `waiting_wgs` to the workgroups of a device."""
BY_ORG = " AND s.org_id = %s"
"""Restriction of `waiting_wgs` to the workgroups of an org."""
BY_WG = " AND s.wg_id = %s"
"""Restriction of `waiting_wgs` to one workgroup (a request that left its sessions for the worker, ADR-2431)."""


def waiting_wgs(connection: Any, now: datetime, where: str = "", params: tuple[Any, ...] = ()) -> list[UUID]:
    """The workgroups with waiting sessions at the hub time `now` (all, or restricted by `BY_DEVICE` / `BY_ORG`)."""
    found = connection.execute("SELECT DISTINCT s.wg_id" + _WAITING_FROM + where + " ORDER BY s.wg_id", (now, *params))
    return [UUID(str(row[0])) for row in found.fetchall()]


def booked(found: list[Candidate], device_id: str) -> list[Candidate]:
    """The candidates after a session of the workgroup was placed on `device_id`: one more pending session there (it
    uses the room of the device's VMs of the workgroup, else a new VM, `agent_hub.scheduler.core`). Nothing is added
    to the device's score or occupancy: the next session's transaction reads the occupancy anew (`load.refreshed`)."""
    return [item if item.device_id != device_id else replace(item, pending=item.pending + 1) for item in found]


def reschedule(context: Any, wg_ids: Iterable[UUID]) -> int:
    """Place the waiting sessions of the workgroups (module docstring); the number of sessions placed."""
    placed = 0
    online_seconds = context.config.device_online_seconds
    groups = sorted(set(wg_ids))
    if not groups:
        return 0
    with transaction(context.pool) as connection:
        waiting = connection.execute(
            "SELECT s.id, s.task_id, s.wg_id"
            + _WAITING_FROM
            + " AND s.wg_id = ANY(%s::uuid[]) ORDER BY s.created_at, s.id",
            (context.clock(), groups),
        ).fetchall()
    for session_id, task_id, wg in waiting:
        effects = Effects()
        with transaction(context.pool) as connection:
            now = context.clock()
            task = cast(TaskRow, lock_task(connection, task_id))
            session = cast(SessionRow, lock_session(connection, session_id))
            if task.state == "closed" or session.device_id is not None or session.state != "requested":
                continue
            # ADR-1452: the occupancy of now, after the placement lock (the task and session rows are held)
            occupancy.lock(connection)
            found = load.candidates(connection, wg, now, online_seconds)
            owned = load.with_owner(connection, load.refreshed(connection, found), task.owner_id)
            # only the devices that run the task's program (ADR-1027, `load.with_runtime`)
            runtime = load.runtime_of(connection, task_id)
            running = load.with_runtime(connection, owned, runtime)
            # a task whose model is chosen goes only to a device that runs it (ADR-641 section 2)
            running = load.with_model(connection, running, load.task_model(connection, task_id))
            # task 01a29cae: both choices below go only where the session can open a subscription it may run on, while
            # a device can (`load.choose_reaching`)
            # a child's attempt after a refusal for capacity: never on its parent's device, only on a device that runs
            # its own program when it has one (a review child of ADR-1882 on a first-program task, whose task's
            # runtime above names none), and only a placement (`agent_hub.sessions.child_retry`); waiting changes
            # nothing of its task
            child = child_retry.candidates(connection, session_id, running, now)
            decision: Decision
            if child is not None:
                decision = (
                    load.choose_reaching(connection, child, wg, task.owner_id, task=task_id, now=now)
                    if child
                    else load.without_device(connection, wg)
                )
                if isinstance(decision, Placement):
                    child_retry.place(connection, task, session_id, UUID(decision.device_id), now=now, effects=effects)
                    placed += 1
            else:
                # ADR-940 section 5: a monitor's session only where its check's key epochs are held, as `load.decide`
                # judges a new main session (ADR-2431: the sessions a request leaves for this worker keep its rule)
                keyed = load.with_monitor_keys(connection, running, wg, task_id)
                pick, preferred = load.pinned(keyed, load.task_pin(connection, task_id))
                # the platform's attempt after a failed start, or after a resume the watchdog ended, avoids the device
                # it failed on (rule E-78 point 6, `health.avoided`)
                avoid = health.avoided(connection, session_id)
                if owned and not running:
                    decision = load.no_runtime(cast(str, runtime))
                elif pick:
                    decision = load.choose_reaching(
                        connection, pick, wg, task.owner_id, task=task_id, now=now, preferred=preferred, avoid=avoid
                    )
                else:
                    decision = load.without_device(connection, wg)
                if isinstance(decision, NoPlacement) and decision.reason == task.state_reason:
                    continue
                place(connection, task, session_id, decision, now, actor=HUB, effects=effects)
                if isinstance(decision, Placement):
                    placed += 1
        effects.flush()
    return placed
