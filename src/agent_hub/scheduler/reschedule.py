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
switch is on or off. While the switch is off such a child is one left from a time it was on: the read of the waiting
sessions leaves every first child out in its SQL (`FIRSTS_OUT`), so it is never placed and no request reads it. Only
the background sweep (the job and the signal thread) reads them, at most `LEFTOVERS_PER_PASS` per call, oldest first
(`child_retry.leftovers`, one bounded statement on the partial index `session_waiting_first`), and ends each
`stopped` - with the reason `child_retry.SWITCHED_OFF` while its request lives; the others wait for its next pass. A
caller inside a request (`sweep` False) reads none (ADR-1191). Each session is handled in its own short transaction
under the lock order of the tasks area (task row, then session row, `_turn`); a session that got a device or ended
meanwhile is skipped. The effects go out after each commit.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from dataclasses import replace
from datetime import datetime
from functools import partial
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
from agent_hub.sessions.transitions import SessionRow, hub_transition, lock_session, record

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
FIRSTS_OUT = " AND (s.parent_session_id IS NULL OR s.retry_of IS NOT NULL)"
"""Restriction of `reschedule` while the switch `child_anywhere` is off: main sessions and attempts after a refusal,
never a first child that waits since its registration - only the switch creates one, so off each is a leftover of a
time it was on, which no request reads and the sweep ends (`child_retry.leftovers`)."""
LEFTOVERS_PER_PASS = sessions_jobs.BATCH
"""The leftovers (`child_retry.leftovers`, the switch `child_anywhere` off) one call of the sweep reads and ends at
most, oldest first, each in a transaction of its own; the others wait for its next pass (15 s job or a signal), never
placed. The bound of the sessions area's own pass (`agent_hub.sessions.jobs.BATCH`, 20)."""

Turn = Callable[[Any, TaskRow, SessionRow, datetime, Effects], int]
"""What `_turn` does with one waiting session whose rows it holds: its connection, task, session, the hub time and
the effects; the number of sessions it placed (0 or 1)."""


def _restriction(*, children: bool, anywhere: bool) -> str:
    """The restriction of the waiting sessions `reschedule` reads: `MAINS` without children, `FIRSTS_OUT` with the
    switch `child_anywhere` off, none with it on."""
    if not children:
        return MAINS
    return "" if anywhere else FIRSTS_OUT


def reschedule(context: Any, wg_ids: Iterable[UUID], *, children: bool = True, sweep: bool = True) -> int:
    """Place the waiting sessions of the workgroups (module docstring); the number of sessions placed. `children` False:
    only main sessions (`MAINS`) - for a caller inside a request (`PUT /v1/tasks/{task}/placement`), whose time must not
    grow with the waiting children of its workgroup, each of which judges every candidate's room (ADR-1191 section 6);
    a device chosen for a task binds no child (rule E-78 point 6), and the 15 s job places them. With the switch
    `child_anywhere` off no call reads a first child among the waiting sessions (`FIRSTS_OUT`); `sweep` True (the
    background sweep) also reads and ends at most `LEFTOVERS_PER_PASS` of them (`child_retry.leftovers`), `sweep` False
    (a caller inside a request) none, so its statements and rows do not grow with their number."""
    groups = sorted(set(wg_ids))
    if not groups:
        return 0
    anywhere = load.child_anywhere()
    with transaction(context.pool) as connection:
        waiting = connection.execute(
            "SELECT s.id, s.task_id, s.wg_id"
            + _WAITING_FROM
            + _restriction(children=children, anywhere=anywhere)
            + " AND s.wg_id = ANY(%s::uuid[]) ORDER BY s.created_at, s.id",
            (context.clock(), groups),
        ).fetchall()
        left: list[tuple[UUID, UUID]] = []
        if sweep and not anywhere:
            left = child_retry.leftovers(connection, groups, LEFTOVERS_PER_PASS)
    for session_id, task_id in left:
        _turn(context, task_id, session_id, _leftover)
    online_seconds = context.config.device_online_seconds
    placed = 0
    for session_id, task_id, wg in waiting:
        act = partial(_waiting, wg=wg, anywhere=anywhere, online_seconds=online_seconds)
        placed += _turn(context, task_id, session_id, act)
    return placed


def _turn(context: Any, task_id: UUID, session_id: UUID, act: Turn) -> int:
    """`act` for one waiting session in its own short transaction, under the lock order of the tasks area (task row,
    then session row); 0 without `act` for a session that got a device or ended meanwhile. The effects go out after
    the commit."""
    effects = Effects()
    with transaction(context.pool) as connection:
        now = context.clock()
        task = cast(TaskRow, lock_task(connection, task_id))
        session = cast(SessionRow, lock_session(connection, session_id))
        if task.state == "closed" or session.device_id is not None or session.state != "requested":
            return 0
        done = act(connection, task, session, now, effects)
    effects.flush()
    return done


def _leftover(connection: Any, task: TaskRow, session: SessionRow, now: datetime, effects: Effects) -> int:
    """End a first child left from a time the switch `child_anywhere` was on (`child_retry.leftovers`), never placed:
    without a reason once its `subagent.request` ended (`Waiting.orphaned`); while it lives with its reason
    (`child_retry.SWITCHED_OFF`), which fails the parent's request - its parent's runner follows it as a child elsewhere
    and starts no child it did not request itself, so it cannot start beside its parent either. 0: nothing placed."""
    child = child_retry.waiting(connection, session.id)
    if child is None or child.orphaned:
        hub_transition(connection, task, session, STOPPED, now, actor=HUB, effects=effects)
    else:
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
    return 0


def _waiting(
    connection: Any,
    task: TaskRow,
    session: SessionRow,
    now: datetime,
    effects: Effects,
    *,
    wg: UUID,
    anywhere: bool,
    online_seconds: int,
) -> int:
    """Place one waiting session (`_one`); 1 when it got a device. While the switch `child_anywhere` is on a waiting
    child (an attempt, or a first child that waits since its registration) is read once (ML-17), and one whose
    `subagent.request` ended meanwhile is ended instead: no device will ever start it, as a waiting child of an ended
    parent (rule E-92, `Waiting.orphaned`). Off nothing is read here, and `_one` judges an attempt by the lookups of
    before the switch (`child_retry.candidates`, whose `fitting` reads the bookings of all candidates at once)."""
    child = child_retry.waiting(connection, session.id) if anywhere else None
    if child is not None and child.orphaned:
        hub_transition(connection, task, session, STOPPED, now, actor=HUB, effects=effects)
        return 0
    return _one(connection, task, (session.id, wg, child), now=now, online_seconds=online_seconds, effects=effects)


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
