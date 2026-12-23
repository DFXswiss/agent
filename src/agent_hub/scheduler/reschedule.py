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
runtime); without one it waits on and its task is left as it is. So does a first child that waits since its
registration (rule E-92, `agent_hub.operations.placement.Waits`, only while the switch `child_anywhere` is on; its
device needs `capacity.move` instead of `subagent.retry`) - and once its `subagent.request` ended, no device will start
it, so the hub ends it `stopped` (`child_retry.Waiting.orphaned`), which also releases its parent's task, whether the
switch is on or off. While the switch is off such a child is one left from a time it was on (`child_retry.leftovers`,
the one statement the sweep adds while it is off): it is never placed, and one whose request lives ends `stopped`
with the reason `child_retry.SWITCHED_OFF`. Only the background sweep (the job and the signal thread) ends leftovers,
at most `LEFTOVERS_PER_PASS` per call; the others wait for its next pass. A caller inside a request (`sweep` False)
skips every leftover without a transaction (ADR-1191). Each session is handled in its own short transaction under the
lock order of the tasks area (task row, then session row); a session that got a device or ended meanwhile is skipped.
The effects go out after each commit.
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
from agent_hub.sessions import jobs as sessions_jobs
from agent_hub.sessions.derive import STOPPED
from agent_hub.sessions.effects import Effects
from agent_hub.sessions.lifecycle import place
from agent_hub.sessions.taskstate import HUB, TaskRow, lock_task
from agent_hub.sessions.transitions import SessionRow, allowed, hub_transition, lock_session, record

_WAITING_FROM = (
    " FROM hub.session s JOIN hub.task t ON t.id = s.task_id WHERE s.device_id IS NULL AND s.state = 'requested'"
    " AND t.state <> 'closed' AND (s.not_before IS NULL OR s.not_before <= %s)"
)
BY_DEVICE = " AND s.wg_id IN (SELECT a.wg_id FROM hub.wg_device a WHERE a.device_id = %s AND a.unassigned_seq IS NULL)"
"""Restriction of `waiting_wgs` to the workgroups of a device."""
BY_ORG = " AND s.org_id = %s"
"""Restriction of `waiting_wgs` to the workgroups of an org."""


def waiting_wgs(connection: Any, now: datetime, where: str = "", params: tuple[Any, ...] = ()) -> list[UUID]:
    """The workgroups with waiting sessions at the hub time `now` (all, or restricted by `BY_DEVICE` / `BY_ORG`)."""
    found = connection.execute("SELECT DISTINCT s.wg_id" + _WAITING_FROM + where + " ORDER BY s.wg_id", (now, *params))
    return [UUID(str(row[0])) for row in found.fetchall()]


def booked(found: list[Candidate], device_id: str) -> list[Candidate]:
    """The candidates after a session of the workgroup was placed on `device_id`: one more pending session there (it
    uses the room of the device's VMs of the workgroup, else a new VM, `agent_hub.scheduler.core`). Nothing is added
    to the device's score or occupancy: the next session's transaction reads the occupancy anew (`load.refreshed`)."""
    return [item if item.device_id != device_id else replace(item, pending=item.pending + 1) for item in found]


MAINS = " AND s.parent_session_id IS NULL"
"""Restriction of `reschedule` to main sessions (`children` False): the waiting children - attempts after a refusal
and first children that wait since their registration - are left to the job and the signal thread."""
LEFTOVERS_PER_PASS = sessions_jobs.BATCH
"""The leftovers (`child_retry.leftovers`, the switch `child_anywhere` off) one call of the sweep ends at most, each in
a transaction of its own; the others wait for its next pass (15 s job or a signal), never placed. The bound of the
sessions area's own pass (`agent_hub.sessions.jobs.BATCH`, 20)."""


def _skipped(waiting: list[Any], left: set[UUID], *, sweep: bool) -> set[UUID]:
    """The leftovers of `left` this call leaves as they are, without a transaction: every one inside a request (`sweep`
    False), else those after the first `LEFTOVERS_PER_PASS` in the order of `waiting`."""
    if not sweep:
        return set(left)
    ordered = [UUID(str(row[0])) for row in waiting if UUID(str(row[0])) in left]
    return set(ordered[LEFTOVERS_PER_PASS:])


def reschedule(context: Any, wg_ids: Iterable[UUID], *, children: bool = True, sweep: bool = True) -> int:
    """Place the waiting sessions of the workgroups (module docstring); the number of sessions placed. `children` False:
    only main sessions (`MAINS`) - for a caller inside a request (`PUT /v1/tasks/{task}/placement`), whose time must not
    grow with the waiting children of its workgroup, each of which judges every candidate's room (ADR-1191 section 6);
    a device chosen for a task binds no child (rule E-78 point 6), and the 15 s job places them. `sweep` False: a caller
    inside a request, which neither places nor ends a leftover of the switch `child_anywhere` off (`_skipped`): its
    statements do not grow with their number, and the background sweep ends them (`LEFTOVERS_PER_PASS` per call)."""
    placed = 0
    online_seconds = context.config.device_online_seconds
    groups = sorted(set(wg_ids))
    if not groups:
        return 0
    with transaction(context.pool) as connection:
        waiting = connection.execute(
            "SELECT s.id, s.task_id, s.wg_id"
            + _WAITING_FROM
            + ("" if children else MAINS)
            + " AND s.wg_id = ANY(%s::uuid[]) ORDER BY s.created_at, s.id",
            (context.clock(), groups),
        ).fetchall()
        anywhere = load.child_anywhere()
        # off: the first children left without a device from a time the switch was on, one statement by primary keys
        # over the IDs just read (`child_retry.LEFTOVER_SQL`); it finds none unless the switch was on
        ids = [UUID(str(row[0])) for row in waiting]
        left: set[UUID] = set() if anywhere else child_retry.leftovers(connection, ids)
    skipped = _skipped(waiting, left, sweep=sweep)
    for session_id, task_id, wg in waiting:
        if UUID(str(session_id)) in skipped:
            continue  # a leftover the background sweep ends (`_skipped`), without a transaction here
        effects = Effects()
        with transaction(context.pool) as connection:
            now = context.clock()
            task = cast(TaskRow, lock_task(connection, task_id))
            session = cast(SessionRow, lock_session(connection, session_id))
            if task.state == "closed" or session.device_id is not None or session.state != "requested":
                continue
            # a waiting child (an attempt, or a first child that waits since its registration), read once: for every
            # waiting session while the switch `child_anywhere` is on (ML-17), and while it is off only for a leftover
            # (above); for every other session off, nothing is read here and `_one` judges it by the lookups of before
            # the switch (`child_retry.candidates`, whose `fitting` reads the bookings of all candidates at once)
            child = child_retry.waiting(connection, session_id) if anywhere or session_id in left else None
            if child is not None and child.orphaned:
                # a first child whose `subagent.request` ended meanwhile, the switch on or off: no device will ever
                # start it, so the hub ends it, as a waiting child of an ended parent (rule E-92, `Waiting.orphaned`)
                hub_transition(connection, task, session, STOPPED, now, actor=HUB, effects=effects)
            elif child is not None and not anywhere:
                # a leftover whose request lives, the switch off: never placed by the rules of a main session; its
                # parent's runner follows it as a child elsewhere and starts no child it did not request itself, so it
                # cannot start beside its parent either - it ends with its reason (`child_retry.SWITCHED_OFF`), which
                # fails the parent's `subagent.request`
                if allowed(session, STOPPED):
                    record(
                        connection,
                        task,
                        session,
                        STOPPED,
                        child_retry.SWITCHED_OFF,
                        at=now,
                        received_at=now,
                        actor=HUB,
                        effects=effects,
                    )
            else:
                placed += _one(
                    connection, task, (session_id, wg, child), now=now, online_seconds=online_seconds, effects=effects
                )
        effects.flush()
    return placed


def _one(
    connection: Any,
    task: TaskRow,
    waiting: tuple[UUID, UUID, child_retry.Waiting | None],
    *,
    now: datetime,
    online_seconds: int,
    effects: Effects,
) -> int:
    """Place one waiting session whose task and session rows the caller holds (module docstring): `waiting` is its
    ID, its workgroup and, for a child while the switch `child_anywhere` is on, what `child_retry.waiting` read of it;
    1 when it got a device."""
    session_id, wg, waiting_child = waiting
    task_id = task.id
    # ADR-1452: the occupancy of now, after the placement lock (the task and session rows are held)
    occupancy.lock(connection)
    found = load.candidates(connection, wg, now, online_seconds)
    owned = load.with_owner(connection, load.refreshed(connection, found), task.owner_id)
    # only the devices that run the task's program (ADR-1027, `load.with_runtime`)
    runtime = load.runtime_of(connection, task_id)
    running = load.with_runtime(connection, owned, runtime)
    # a task whose model is chosen goes only to a device that runs it (ADR-641 section 2)
    running = load.with_model(connection, running, load.task_model(connection, task_id))
    # a child's attempt after a refusal for capacity, or a first child that waits since its registration: never on its
    # parent's device, only on a device that runs its own program when it has one (a review child of ADR-1882 on a
    # first-program task, whose task's runtime above names none), and only a placement
    # (`agent_hub.sessions.child_retry`); waiting changes nothing of its task. Task 01a29cae: both choices below go only
    # where the session can open a subscription it may run on, while a device can (`load.choose_reaching`)
    child: list[Candidate] | None
    if waiting_child is not None:
        child = child_retry.waiting_candidates(connection, waiting_child, running, now)
    elif load.child_anywhere():
        child = None  # `child_retry.waiting` found no child: a main session
    else:
        child = child_retry.candidates(connection, session_id, running, now)  # an attempt, as before the switch
    decision: Decision
    if child is not None:
        decision = (
            load.choose_reaching(connection, child, wg, task.owner_id, task=task_id, now=now)
            if child
            else load.without_device(connection, wg)
        )
        if isinstance(decision, Placement):
            child_retry.place(connection, task, session_id, UUID(decision.device_id), now=now, effects=effects)
            return 1
        return 0
    pick, preferred = load.pinned(running, load.task_pin(connection, task_id))
    # the platform's attempt after a failed start, or after a resume the watchdog ended, avoids the device it failed on
    # (rule E-78 point 6, `health.avoided`)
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
        return 0
    place(connection, task, session_id, decision, now, actor=HUB, effects=effects)
    return 1 if isinstance(decision, Placement) else 0
