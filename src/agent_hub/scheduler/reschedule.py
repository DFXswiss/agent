"""Re-scheduling of waiting sessions (03-api.md section 4.6.2: "the hub re-runs the scheduler when a device of the
workgroup connects or reports capacity"; ADR-075).

A waiting session is a session in state `requested` without a device whose task is not closed and whose `not_before`
(an attempt held back after repeated refusals, ADR-075 section 7) has passed. `reschedule(context, wg_ids)` loads the
scheduler's inputs for each waiting session, by the urgency of its task first and then the oldest first (`ORDER`,
ADR-2928), the workgroups of one urgency in turn so that none stands behind the whole queue of another (`in_turn`),
with the task's chosen device and VM (`hub.task.placement_*`), booking every placement on the chosen candidate (a pending
session there; a new VM it needs takes RAM, CPU and disk), so a device that comes back with room for one
does not get every waiting session - that is room. The order balances the occupancy (ADR-1452): each session's
transaction reads every candidate's work units again after the placement lock (`load.refreshed`), so the sessions
placed before it - in this round or by any other path - count, and a round spreads over the eligible devices instead
of landing on the one with the lowest score: with a device the session is placed (hint `session.start`, task
`starting`);
without one the task keeps waiting and gets the current reason; a session whose reason did not change is left
untouched. A waiting child attempt after a refusal for capacity (`agent_hub.sessions.child_retry`) goes only to a
device the filter of its creation lets through (`child_retry.fitting`: announced `subagent.retry`, its parent's device
with `subagent.beside`, room for a child, the subagent setting, and for a review child of its own program (ADR-1882)
the program's runtime); without one it waits on and its task is left as it is. The child itself names why it waits
(`child_retry.keep_reason`): the reason of the pass that judged it last, and none once a pass had to leave it unjudged
for a lock another transaction holds (`_unjudged`) - being put off is not want of capacity. So does a first child that
waits since its registration (rule E-92, `agent_hub.operations.placement.Waits`, only while the switch `child_anywhere`
is on; its device needs `capacity.move` instead of `subagent.retry`) - and once its `subagent.request` ended, no device
will start it, so the hub ends it `stopped` (`child_retry.Waiting.orphaned`), which also releases its parent's task,
whether the switch is on or off.

**Locks** (ADR-2964, `agent_hub.scheduler.occupancy`, "Lock order"). A placement never waits for the global audit lock:
its transaction runs inside `audit.chain.without_audit_lock` and takes that lock nowhere. It takes the placement lock
first (`occupancy.lock_alone`), then the task row and the session row, each only tried (`NOWAIT`, `_locked`). For a
first child it then holds the row of its `subagent.request` in share mode (`_request_held`), also only tried: every
writer of an operation's state locks that row for its change (`agent_hub.outbox.handlers_operation`,
`agent_hub.operations.jobs`, `agent_hub.failover.sweep`), so no expiry or transition falls between the read of the
request and the placement it decides. An ending writes audit rows and belongs under the audit lock: the placement's
transaction is rolled back before its first write (`AuditNeeded`) and the session gets a second transaction that takes
the audit lock first and waits in its queue for at most `audit.chain.BRIEF_WAIT_MS` (`_turn` with `audited`).

A session whose turn met a lock another transaction holds is not dropped: its transaction is rolled back and the pass
comes back to it in the next of its `ROUNDS`, after the other sessions and a pause of `ROUND_PAUSE_SECONDS`. After the
last round the log names it with the lock that was held (`reschedule.held session=... lock=placement|row|audit`), and
the next pass takes it again. A session whose turn fails with any other error is rolled back, logged with its
traceback (`reschedule.failed session=... task=...`) and not taken up again in this pass, so the sessions behind it are
still placed in it; the next pass takes it again. A first child that has waited `child_retry.OVERDUE` is ended with the
reason `child_retry.REASON`, never placed - by every pass that holds its rows (`_waiting`) and by the job's own batch of
the oldest (`end_leftovers`), with one ending (`_end_first`) -, before its parent's runner drops the request's
parameters (`agent_runner.subagents.remote.KEEP_PARAMS`). While the switch is off such a child is one left from a time
it was on: the reads of the waiting sessions and of their workgroups leave every first child out in their SQL
(`FIRSTS_OUT`), so it is never placed and no request reads it. Only the background job ends them (`end_leftovers`):
at most `LEFTOVERS_PER_PASS` per pass, from where its last pass stopped (`child_retry.leftovers`, one statement on the
partial index `session_waiting_first` that reads at most that many entries), each `stopped` - with the reason
`child_retry.REASON` while its request lives. A leftover whose transaction fails is logged and passed over, and the next
pass goes on after it, so none holds up the others or the waiting sessions; one left for the lock ends the pass, and the
next pass begins with it again. Its task and session rows are only tried as well (`_locked`): a leftover whose row
another transaction holds is rolled back, logged `reschedule.leftover_held` and passed over like a failed one, so the
pass never waits for a row and the placement of the waiting sessions behind it runs; the pass after the batch comes back
to the oldest takes it again. While the switch is off, every pass's read of the waiting sessions reads a partial index
that holds no first child that waits (`FIRSTS_OUT`: `session_waiting_ordinary`), so a backlog of such children adds no
row to the rows it examines (ADR-1191). Each session is handled in its own short transaction under the lock order of the
tasks area (task row, then session row, `_turn`); a session that got a device or ended meanwhile is skipped. The effects
go out after each commit. A main session is judged as `load.decide` judges a new one: among the devices that run its
program and model, a monitor's session only where its check's key epochs are held (`load.with_monitor_keys`, ADR-940
section 5), then its task's pin (`load.pinned`).

No request runs it, whether the switch `child_anywhere` is on or off (ADR-2431; with the switch on rule E-92 asks the
same, Review 2 of #2046 at 0420519e, finding 4): a request that would place a number of sessions -
`PUT /v1/tasks/{task}/placement`, the attempts after a stored model credential (`agent_hub.sessions.model_retry`), the
starts of `POST /v1/device/pr-watch` (`agent_hub.contexts.watch`) - and, since ADR-2431 decision 9 was amended, a
request that creates one main session - `POST /v1/tasks` and a follow-up prompt (`agent_hub.tasks.service`) - creates
them waiting (`core.AFTER_ANSWER`) or leaves the waiting ones as they are and records the signal `core.WAITING_SIGNAL`
of their workgroup (`core.after_answer`); after its commit the subscriber queues this function for that workgroup on the
scheduler's worker (`agent_hub.scheduler.signals.on_waiting`, which hands it to `on_workgroup`), which places them right
after the answer, and the job `scheduler.reschedule` places them within 15 s when no context was bound or the hub
process ended before the worker ran (its queue lives in memory; the waiting session is the durable mark). The callers
are that worker (`agent_hub.scheduler.signals`) and the job (`agent_hub.scheduler.jobs`). A main session is preferred,
without a chosen device, on the device of the workgroup's booked Mac, as `load.decide` prefers it
(`load.mac_preference`, ADR-1106). A main session that this pass leaves waiting for a device tells the author of each
follow-up prompt it received since its creation, once per prompt, as the requests of those prompts did before
(`_told_waiting`).
"""

from __future__ import annotations

import logging
import time
from collections import Counter
from collections.abc import Callable, Generator, Iterable, Sequence
from contextlib import nullcontext
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from functools import partial
from typing import Any, cast
from uuid import UUID

import psycopg

from agent_hub.audit.chain import (
    AuditHeld,
    AuditNeeded,
    brief_audit_lock,
    need_audit_lock,
    without_audit_lock,
)
from agent_hub.db.pool import transaction
from agent_hub.scheduler import health, load, occupancy
from agent_hub.scheduler.core import CATEGORIES, WAITING_FOR_DEVICE, Candidate, Decision, NoPlacement, Placement
from agent_hub.sessions import child_retry, start_figures
from agent_hub.sessions import jobs as sessions_jobs
from agent_hub.sessions.derive import STOPPED
from agent_hub.sessions.effects import Effects
from agent_hub.sessions.lifecycle import place
from agent_hub.sessions.taskstate import HUB, TaskRow, try_lock_task
from agent_hub.sessions.transitions import SessionRow, hub_transition, record, try_lock_session
from agent_hub.urgency.rule import URGENCIES

LOG = logging.getLogger("agent_hub.scheduler")
_WAITING_FROM = (
    " FROM hub.session s JOIN hub.task t ON t.id = s.task_id WHERE s.device_id IS NULL AND s.state = 'requested'"
    " AND t.state <> 'closed' AND (s.not_before IS NULL OR s.not_before <= %s)"
)
BY_DEVICE = " AND s.wg_id IN (SELECT a.wg_id FROM hub.wg_device a WHERE a.device_id = %s AND a.unassigned_seq IS NULL)"
"""Restriction of `waiting_wgs` to the workgroups of a device."""
BY_ORG = " AND s.org_id = %s"
"""Restriction of `waiting_wgs` to the workgroups of an org."""
BY_WG = " AND s.wg_id = %s"
"""Restriction of `waiting_wgs` to one workgroup (`agent_hub.scheduler.signals.on_workgroup`: a request that left its
sessions for the worker, ADR-2431)."""
FIRSTS_OUT = " AND (s.parent_session_id IS NULL OR s.retry_of IS NOT NULL)"
"""Restriction of `reschedule` and `waiting_wgs` while the switch `child_anywhere` is off: main sessions and attempts
after a refusal, never a first child that waits since its registration - only the switch creates one, so off each is a
leftover of a time it was on, which no request reads and the job ends (`end_leftovers`). Read through the partial index
`session_waiting_ordinary` (hub migration `20261223230756_session_waiting_ordinary`), which holds exactly the waiting
sessions this restriction lets through."""
ROUNDS = 3
"""How often one pass takes up a session whose turn met a lock another transaction holds (module docstring)."""
ROUND_PAUSE_SECONDS = 0.05
"""The pause before each further round, in which the pass holds no lock and no connection."""

ORDER = (
    " ORDER BY CASE t.urgency"
    + "".join(f" WHEN '{name}' THEN {rank}" for rank, name in enumerate(reversed(URGENCIES)))
    + " END, s.created_at, s.id"
)
"""The order in which `reschedule` places the waiting sessions (ADR-2928): the most urgent task first
(`hub.task.urgency`, `agent_hub.urgency.rule.URGENCIES`), then the oldest session. It sorts the waiting sessions the
statement read anyway - through the partial index `session_waiting_ordinary` or `session_waiting_first`, each task by
its primary key - and reads no further row, so it needs no index of its own (ADR-1191). Within one urgency the
workgroups take turns (`in_turn`)."""
type Row = tuple[UUID, UUID, UUID, bool, str]
"""One waiting session as `steps` reads it: session, task, workgroup, whether it has a parent, and its task's urgency."""


def wgs_sql(where: str) -> str:
    """The statement of `waiting_wgs` with the restriction `where`: while the switch `child_anywhere` is off without the
    first children (`FIRSTS_OUT`), which no pass places then (`end_leftovers` ends them apart); on, every waiting
    session, each of which a pass places (the read of `develop`)."""
    first = "" if load.child_anywhere() else FIRSTS_OUT
    return "SELECT DISTINCT s.wg_id" + _WAITING_FROM + first + where + " ORDER BY s.wg_id"


def waiting_wgs(connection: Any, now: datetime, where: str = "", params: tuple[Any, ...] = ()) -> list[UUID]:
    """The workgroups with waiting sessions at the hub time `now` (all, or restricted by `BY_DEVICE` / `BY_ORG` /
    `BY_WG`), as `wgs_sql` reads them."""
    found = connection.execute(wgs_sql(where), (now, *params))
    return [UUID(str(row[0])) for row in found.fetchall()]


def next_due(connection: Any, after: datetime) -> datetime | None:
    """When the next waiting session may be placed whose time (`not_before`) had not come at `after`, None without one
    (`agent_hub.scheduler.jobs.sweep`): among the waiting sessions alone, through the partial index the sweep reads
    them by (`FIRSTS_OUT`)."""
    first = "" if load.child_anywhere() else FIRSTS_OUT
    row = connection.execute(
        "SELECT min(s.not_before) FROM hub.session s WHERE s.device_id IS NULL AND s.state = 'requested'"
        " AND s.not_before > %s" + first,
        (after,),
    ).fetchone()
    return None if row is None else row[0]


def booked(found: list[Candidate], device_id: str) -> list[Candidate]:
    """The candidates after a session of the workgroup was placed on `device_id`: one more pending session there (it
    uses the room of the device's VMs of the workgroup, else a new VM, `agent_hub.scheduler.core`). Nothing is added
    to the device's score or occupancy: the next session's transaction reads the occupancy anew (`load.refreshed`)."""
    return [item if item.device_id != device_id else replace(item, pending=item.pending + 1) for item in found]


LEFTOVERS_PER_PASS = sessions_jobs.BATCH
"""The leftovers (`child_retry.leftovers`, the switch `child_anywhere` off; on, the children older than
`child_retry.OVERDUE`) one pass of the job reads and ends at most,
each in a transaction of its own (`end_leftovers`); the others wait for its next pass (15 s), never placed. The bound
of the sessions area's own pass (`agent_hub.sessions.jobs.BATCH`, 20)."""
_AFTER: dict[str, tuple[Any, datetime, UUID]] = {}
"""Where the next pass of `end_leftovers` goes on: the pool of the hub it ran for and the position (`created_at`, `id`)
of the last leftover it handled; without one (or of another pool) from the oldest."""

Turn = Callable[[Any, TaskRow, SessionRow, datetime, Effects], int]
"""What `_turn` does with one waiting session whose rows it holds: its connection, task, session, the hub time and
the effects; the number of sessions it placed (0 or 1)."""


def in_turn(waiting: Sequence[Row]) -> list[Row]:
    """The waiting sessions in the order of `ORDER`, the workgroups of one urgency in turn: the first of each
    workgroup, then the second of each, so none stands behind the whole queue of another workgroup."""
    ranks: dict[str, int] = {}
    seen: Counter[tuple[str, UUID]] = Counter()
    keyed: list[tuple[int, int, Row]] = []
    for row in waiting:
        _session, _task, wg, _of_parent, urgency = row
        keyed.append((ranks.setdefault(urgency, len(ranks)), seen[urgency, wg], row))
        seen[urgency, wg] += 1
    return [row for _rank, _number, row in sorted(keyed, key=lambda item: item[:2])]


def reschedule(context: Any, wg_ids: Iterable[UUID]) -> int:
    """Place the waiting sessions of the workgroups (`steps`) in one go; the number of sessions placed. No request calls
    it, with the switch `child_anywhere` on or off (ADR-2431, module docstring): only the signal thread and the job
    do."""
    found = steps(context, wg_ids)
    while True:
        try:
            pause = next(found)
        except StopIteration as ended:
            return int(ended.value)
        if pause:
            time.sleep(pause)


def steps(context: Any, wg_ids: Iterable[UUID]) -> Generator[float, None, int]:
    """Place the waiting sessions of the workgroups (module docstring) one turn at a time; the number of sessions placed.
    It stops after every turn and names the seconds to wait before the next one (0, or the pause before a further
    round). It holds no lock and no connection then, so the caller may give another pass its turn
    (`agent_hub.scheduler.signals`). With the switch `child_anywhere` off no call reads a first child among the waiting
    sessions (`FIRSTS_OUT`): the job ends those apart (`end_leftovers`), so neither the statements nor the rows examined
    here grow with their number."""
    groups = sorted(set(wg_ids))
    if not groups:
        return 0
    anywhere = load.child_anywhere()
    with transaction(context.pool) as connection:
        rows = connection.execute(
            "SELECT s.id, s.task_id, s.wg_id, s.parent_session_id IS NOT NULL, t.urgency"
            + _WAITING_FROM
            + ("" if anywhere else FIRSTS_OUT)
            + " AND s.wg_id = ANY(%s::uuid[])"
            + ORDER,
            (context.clock(), groups),
        ).fetchall()
    waiting = [row[:4] for row in in_turn(cast(list[Row], rows))]
    online_seconds = context.config.device_online_seconds
    placed = 0
    held: dict[UUID, str] = {}
    for number in range(ROUNDS):
        if number:
            yield ROUND_PAUSE_SECONDS
        held = {}
        for session_id, task_id, wg, of_parent in waiting:
            read, main = anywhere and bool(of_parent), not of_parent
            act = partial(_waiting, wg=wg, read=read, main=main, online_seconds=online_seconds)
            try:
                placed += _placed(context, task_id, session_id, act, ending="audit" not in held.values())
            except occupancy.PlacementHeld:
                held[session_id] = "placement"
            except AuditHeld:
                held[session_id] = "audit"
            except psycopg.errors.LockNotAvailable:
                held[session_id] = "row"
            except Exception:
                # any other error of this one session: rolled back, logged with its traceback and left out of the
                # further rounds of this pass (it is not `held`), so the sessions behind it are placed now
                LOG.exception("reschedule.failed session=%s task=%s", session_id, task_id)
            yield 0.0
        waiting = [row for row in waiting if row[0] in held]
        if not waiting:
            break
    for session_id, lock in held.items():
        LOG.info("reschedule.held session=%s lock=%s", session_id, lock)  # rolled back, left for the next pass
    for session_id, _task, _wg, of_parent in waiting:
        if of_parent and session_id in held:
            _unjudged(context, session_id)
    return placed


def _placed(context: Any, task_id: UUID, session_id: UUID, act: Turn, *, ending: bool) -> int:
    """One waiting session's turn without the audit lock, and when it has to end the session (`AuditNeeded`) a second
    one under that lock; with `ending` false `AuditHeld` instead of the second: the round found the lock held already,
    so its other endings wait for the next round and none delays the placements behind it."""
    try:
        return _turn(context, task_id, session_id, act)
    except AuditNeeded:
        if not ending:
            raise AuditHeld from None
    return _turn(context, task_id, session_id, act, audited=True)


JUDGED_FOR = timedelta(minutes=1)
"""How long the reason a waiting child was judged with stays named while passes leave it unjudged (`_unjudged`): the
job judges every 15 s, so an older one is no longer known to be true."""
_JUDGED: dict[UUID, datetime] = {}
"""Per waiting child the time this process judged it last (`_one`); entries older than `JUDGED_FOR` go with the next."""


def _unjudged(context: Any, session_id: UUID) -> None:
    """A pass left the waiting child for a lock another transaction holds: it keeps the reason of its last judgment for
    `JUDGED_FOR`, then names none until it is judged again (`child_retry.unjudged`), in a short transaction that waits
    for no lock. A main session names no reason of its own: its task keeps the one of its last judgment."""
    judged = _JUDGED.get(session_id)
    if judged is not None and context.clock() - judged < JUDGED_FOR:
        return
    effects = Effects()
    with transaction(context.pool) as connection:
        child_retry.unjudged(connection, session_id, effects)
    effects.flush()


def _position(context: Any) -> tuple[datetime, UUID]:
    """Where this pass of `end_leftovers` begins (`_AFTER`)."""
    kept = _AFTER.get("last")
    if kept is None or kept[0] is not context.pool:
        return child_retry.BEGINNING
    return kept[1], kept[2]


def end_leftovers(context: Any) -> int:
    """End the first children left waiting without a device from a time the switch `child_anywhere` was on (module
    docstring): the next `LEFTOVERS_PER_PASS` after where the last pass stopped (`child_retry.leftovers`), each in its
    own transaction (`_turn` with `audited`, `_leftover`); the number handled. A leftover whose transaction
    fails, or whose task or session row another transaction holds (`psycopg.errors.LockNotAvailable`), is logged and
    passed over: the position moves past it, and once a pass reads fewer than the batch the next one begins with the
    oldest again, so a leftover that fails every time or whose row stays held holds up no later one. A leftover whose
    transaction waits in vain for the audit lock
    (`AuditHeld`) is rolled back and ends the pass before the position moves past it, so the next pass begins with
    it again. While the switch is on a waiting first child is a waiting session that `reschedule` places, and this pass
    ends only one that waits longer than `child_retry.OVERDUE` (Review 2 of #2046 at 76f27565, finding 2) the same way,
    with the reason `child_retry.REASON`: the same statement and batch, and the first younger child ends the pass (the
    rest are younger still), so the next pass begins with the oldest again. An overdue child beyond this batch is never
    placed meanwhile: every pass that holds its rows ends it the same way (`_waiting`,
    `child_retry.Waiting.overdue`)."""
    anywhere = load.child_anywhere()
    cutoff = context.clock() - child_retry.OVERDUE if anywhere else None
    act: Turn = _leftover
    with transaction(context.pool) as connection:
        left = child_retry.leftovers(connection, _position(context), LEFTOVERS_PER_PASS)
    handled = 0
    for session_id, task_id, created_at in left:
        if cutoff is not None and created_at > cutoff:
            _AFTER.pop("last", None)
            return handled
        try:
            _turn(context, task_id, session_id, act, audited=True)
        except AuditHeld:
            LOG.info("reschedule.held session=%s lock=audit", session_id)  # rolled back; the next pass begins with it
            return handled
        except psycopg.errors.LockNotAvailable:
            # another transaction holds its task or session row: rolled back and passed over, never waited for; the
            # position moves past it, and the pass after the batch comes back to the oldest takes it again
            LOG.info("reschedule.leftover_held session=%s", session_id)
        except Exception:
            LOG.error("reschedule.leftover_failed session=%s", session_id, exc_info=True)
        else:
            handled += 1
        _AFTER["last"] = (context.pool, created_at, session_id)
    if len(left) < LEFTOVERS_PER_PASS:
        _AFTER.pop("last", None)
    return handled


def _turn(context: Any, task_id: UUID, session_id: UUID, act: Turn, *, audited: bool = False) -> int:
    """`act` for one waiting session in its own short transaction (module docstring, "Locks"): the placement lock first
    and the audit lock nowhere, or with `audited` the audit lock first, each waited for briefly
    (`occupancy.PlacementHeld`, `AuditHeld`); then the task row and the session row, only tried (`_locked`,
    `psycopg.errors.LockNotAvailable`). Each of these, and `AuditNeeded` from a turn without the audit lock that has to
    end the session, rolls the transaction back. 0 without `act` for a session that got a device or ended meanwhile or
    does not exist. The effects go out after the commit."""
    effects = Effects()
    with transaction(context.pool) as connection, nullcontext() if audited else without_audit_lock(connection):
        if audited:
            brief_audit_lock(connection)
        else:
            occupancy.lock_alone(connection)
        now = context.clock()
        locked = _locked(connection, task_id, session_id)
        if locked is None:
            return 0
        task, session = locked
        if task.state == "closed" or session.device_id is not None or session.state != "requested":
            return 0
        done = act(connection, task, session, now, effects)
    effects.flush()
    return done


def _locked(connection: Any, task_id: UUID, session_id: UUID) -> tuple[TaskRow, SessionRow] | None:
    """The task row, then the session row, only tried (`try_lock_task`, `try_lock_session`:
    `psycopg.errors.LockNotAvailable` while another transaction holds either, ADR-1191); None for a task or session
    that does not exist."""
    task = try_lock_task(connection, task_id)
    session = None if task is None else try_lock_session(connection, session_id)
    return None if task is None or session is None else (task, session)


REQUEST_SQL = (
    "SELECT o.id FROM hub.session c JOIN hub.operation o ON o.id = c.origin_operation_id"
    " WHERE c.id = %s AND c.retry_of IS NULL FOR SHARE OF o NOWAIT"
)
"""The `subagent.request` of a first child, held in share mode to the commit (`_request_held`)."""


def _request_held(connection: Any, session_id: UUID) -> None:
    """Hold the `subagent.request` of a first child as it is until the commit: `psycopg.errors.LockNotAvailable` while a
    writer of its state holds the row, and such a writer waits (or passes over it) while this transaction does. Nothing
    for an attempt, whose request its parent's device completed on purpose (`child_retry.Waiting.orphaned`)."""
    connection.execute(REQUEST_SQL, (session_id,))


def _leftover(connection: Any, task: TaskRow, session: SessionRow, now: datetime, effects: Effects) -> int:
    """End a first child left from a time the switch `child_anywhere` was on (`child_retry.leftovers`), never placed:
    without a reason once its `subagent.request` ended (`Waiting.orphaned`); while it lives with the reason
    `child_retry.REASON`, which fails the parent's request - its parent's runner follows it as a child elsewhere and
    starts no child it did not request itself, so it cannot start beside its parent either. With the switch on the same
    for a first child that waited longer than `child_retry.OVERDUE` (`end_leftovers`). Whether the request lives is read
    under the global audit lock, which `_turn` took first (`audited`). 0: nothing placed."""
    child = child_retry.waiting(connection, session.id)
    return _end_first(connection, task, session, child, reason=child_retry.REASON, now=now, effects=effects)


def _end_first(
    connection: Any,
    task: TaskRow,
    session: SessionRow,
    child: child_retry.Waiting | None,
    *,
    reason: str,
    now: datetime,
    effects: Effects,
) -> int:
    """The one ending of a first child that is never placed, whose rows and the global audit lock the caller holds and
    which it read under them (`child`): `stopped` without a reason once its `subagent.request` ended
    (`Waiting.orphaned`, or no child at all), else `stopped` with `reason` (`child_retry.REASON`, for a leftover while
    the switch `child_anywhere` is off and for one that waited `child_retry.OVERDUE`), which fails its parent's request.
    Called by `_leftover` and by `_waiting` for an overdue child. 0: nothing placed."""
    if child is None or child.orphaned:
        hub_transition(connection, task, session, STOPPED, now, actor=HUB, effects=effects)
    else:
        record(connection, task, session, STOPPED, reason, at=now, received_at=now, actor=HUB, effects=effects)
    return 0


def _waiting(
    connection: Any,
    task: TaskRow,
    session: SessionRow,
    now: datetime,
    effects: Effects,
    *,
    wg: UUID,
    read: bool,
    main: bool,
    online_seconds: int,
) -> int:
    """Place one waiting session (`_one`); 1 when it got a device. `read`: a waiting child (an attempt, or a first child
    that waits since its registration) while the switch `child_anywhere` is on, which is read once (ML-17), and one
    whose `subagent.request` ended meanwhile is ended instead: no device will ever start it, as a waiting child of an
    ended parent (rule E-92, `Waiting.orphaned`). A first child that has waited `child_retry.OVERDUE` is ended as well,
    never placed (`Waiting.overdue`, `_end_first` with `child_retry.REASON`, the ending of `end_leftovers`): its wait is
    a condition of the placement decision under its rows, whichever pass comes to it first - the job or the signal
    thread (no request runs a pass, ADR-2431), and one that comes after a batch of `end_leftovers` left it (Review 2 of
    #2046 at 0420519e, finding 2). The child's request is held first (`_request_held`), so it keeps the state read here
    until the commit. Either ending belongs under the audit lock (`need_audit_lock`: `AuditNeeded` in a turn without it,
    which `_placed` repeats with it). A main session, and every session while the switch is off, is read nothing here:
    `_one` places it, an attempt by the lookups of before the switch (`child_retry.candidates`, whose `fitting`
    reads the bookings of all candidates at once). `main`: it is a main session, as `_one` takes it."""
    child: child_retry.Waiting | None = None
    if read:
        _request_held(connection, session.id)
        child = child_retry.waiting(connection, session.id)
    if child is not None and (child.orphaned or child.overdue(now)):
        need_audit_lock(connection)
        return _end_first(connection, task, session, child, reason=child_retry.REASON, now=now, effects=effects)
    waiting = (session.id, wg, child)
    return _one(connection, task, waiting, main=main, now=now, online_seconds=online_seconds, effects=effects)


def _one(
    connection: Any,
    task: TaskRow,
    waiting: tuple[UUID, UUID, child_retry.Waiting | None],
    *,
    main: bool,
    now: datetime,
    online_seconds: int,
    effects: Effects,
) -> int:
    """Place one waiting session whose task and session rows the caller holds (module docstring): `waiting` is its
    ID, its workgroup and, for a child while the switch `child_anywhere` is on, what `child_retry.waiting` read of it;
    1 when it got a device. `main`: a main session (it has no parent), whose type its device must run (`_able`); a
    child is none with the switch on or off."""
    session_id, wg, waiting_child = waiting
    # ADR-1452: the occupancy of now, after the placement lock, which `_turn` took first, so this waits for nothing (a
    # turn under the audit lock takes it here)
    occupancy.lock(connection)
    # the disk reservations are read once, after the lock (`load.refreshed`): the read of `candidates` was always
    # replaced unread (V7 of the hub call inventory, as `load.decide`)
    found = load.refreshed(connection, load.candidates(connection, wg, now, online_seconds, reserved_now=False))
    able = _able(connection, task, found, now, online_seconds, session_id=session_id, main=main)
    running = able.running
    # a child's attempt after a refusal for capacity, or a first child that waits since its registration: only on a
    # device that takes one placed later and runs its own program when it has one (a review child of ADR-1882 on a
    # first-program task, or a subagent whose program the hub chose), and only a placement
    # (`agent_hub.sessions.child_retry`); waiting changes nothing of its task. Task 01a29cae: both choices below go only
    # where the session can open a subscription it may run on, while a device can (`load.choose_reaching`), judged by
    # the session's own combination when it has one
    child: list[Candidate] | None
    if waiting_child is not None:
        child = child_retry.waiting_candidates(connection, waiting_child, running, now)
    elif load.child_anywhere():
        child = None  # a main session (`_waiting` reads only a child), or no child `child_retry.waiting` found
    else:
        child = child_retry.candidates(connection, session_id, running, now)  # an attempt, as before the switch
    decision: Decision
    if child is not None:
        parent = None if waiting_child is None else waiting_child.parent_device  # read under the lock (`waiting`)
        if child:
            avoid = health.avoided_child(connection, session_id)
            decision = load.choose_reaching(
                connection, child, wg, task.owner_id, task=task.id, now=now, avoid=avoid, session=session_id
            )
        else:
            # an attempt while the switch is off is read here, a statement by primary keys
            read = waiting_child or cast(child_retry.Waiting, child_retry.waiting(connection, session_id))
            decision = NoPlacement(child_retry.unplaced(connection, wg, read, running, now))
        if isinstance(decision, Placement):
            device = UUID(decision.device_id)
            child_retry.place(connection, task, session_id, device, parent=parent, now=now, effects=effects)
            return 1
        _judged(connection, task, session_id, decision, now, parent=parent, effects=effects)
        return 0
    # the platform's attempt after a failed start, or after a resume the watchdog ended, avoids the device it failed on
    # (rule E-78 point 6, `health.avoided`)
    avoid = health.avoided(connection, session_id)
    decision = _main(connection, task, wg, able, now, avoid=avoid, session=session_id)
    if task.state_reason in {None, start_figures.ATTEMPT}:  # its first decision: how late it is, for the alarm (#5159)
        start_figures.judged(connection, session_id, now)
    if isinstance(decision, NoPlacement) and decision.reason == task.state_reason:
        # the task waits for this reason already (a follow-up to a task whose former session never got a device): the
        # follow-up's new session still tells its author, once per prompt (`_told_waiting`)
        _told_waiting(connection, session_id, decision, now, effects)
        _log_waiting(session_id, decision, now)
        return 0
    place(connection, task, session_id, decision, now, actor=HUB, effects=effects)
    if isinstance(decision, NoPlacement):
        _told_waiting(connection, session_id, decision, now, effects)
    return 1 if isinstance(decision, Placement) else 0


@dataclass(frozen=True)
class _Able:
    """The candidates of a task's session (`_able`)."""

    running: list[Candidate]
    missing: str | None
    """The feature that left none of the candidates the task may go to (`load.with_type`), None otherwise."""


def _able(
    connection: Any,
    task: TaskRow,
    found: list[Candidate],
    now: datetime,
    online_seconds: int,
    *,
    main: bool,
    session_id: UUID | None = None,
) -> _Able:
    """The candidates of `found` for a session of the task, judged for its owner, its program, its model and, for a
    main session (`main`), its type. `session_id`: that session, whose own combination names its program before the
    task's (`load.runtime_of`)."""
    owned = load.with_owner(connection, found, task.owner_id)
    # a canary task goes only to the device its rollout named (ADR-1821 section 13, `load.held`)
    owned = load.held(connection, owned, task.id, now, online_seconds)
    # only the devices that run the session's program - a subagent's own, else the task's (ADR-1027) - and, for a main
    # session, its type (`load.with_type`)
    runtime = load.runtime_of(connection, task.id, session_id)
    running, missing = load.with_type(connection, owned, runtime, task.id if main else None)
    # a task whose model is chosen goes only to a device that runs it (ADR-641 section 2)
    return _Able(load.with_model(connection, running, load.task_model(connection, task.id)), missing)


def _main(
    connection: Any,
    task: TaskRow,
    wg: UUID,
    able: _Able,
    now: datetime,
    *,
    avoid: str | None,
    session: UUID | None = None,
) -> Decision:
    """The decision for a main session of the task among its candidates (module docstring); `session` is the
    stored one that is placed, None for an attempt that does not exist yet (`elsewhere`)."""
    # ADR-940 section 5: a monitor's session only where its check's key epochs are held, as `load.decide` judges a new
    # main session (ADR-2431: the sessions a request leaves for this worker keep its rule)
    keyed = load.with_monitor_keys(connection, able.running, wg, task.id)
    pin = load.preference(connection, task.id, load.task_pin(connection, task.id), task.owner_id, now)
    # without a chosen device the device of the workgroup's booked Mac, as `load.decide` prefers it (ADR-1106)
    pick, preferred = load.pinned(keyed, load.mac_preference(connection, wg, pin, now))
    if able.missing is not None:
        return load.no_runtime(able.missing)
    if not pick:
        return load.without_device(connection, wg)
    return load.choose_reaching(
        connection, pick, wg, task.owner_id, task=task.id, now=now, preferred=preferred, avoid=avoid, session=session
    )


def elsewhere(connection: Any, task: TaskRow, device: UUID, now: datetime, online_seconds: int) -> bool:
    """Whether a main session of the task that got no VM on `device` would be placed on another device now
    (`agent_hub.failover.watchdog`): the decision of its next attempt (`_main` with the device avoided), over candidates
    read without the placement lock, so it only says whether ending the start is worth it."""
    found = load.candidates(connection, task.wg_id, now, online_seconds)
    able = _able(connection, task, found, now, online_seconds, main=True)
    decision = _main(connection, task, task.wg_id, able, now, avoid=str(device))
    return isinstance(decision, Placement) and decision.device_id != str(device)


def _judged(
    connection: Any,
    task: TaskRow,
    session_id: UUID,
    decision: NoPlacement,
    now: datetime,
    *,
    parent: str | None,
    effects: Effects,
) -> None:
    """A waiting child judged and left waiting: it names the reason of this judgment (`child_retry.keep_reason`)."""
    child_retry.keep_reason(connection, session_id, decision.reason, org_id=task.org_id, parent=parent, effects=effects)
    for old in [key for key, at in list(_JUDGED.items()) if now - at >= JUDGED_FOR]:
        _JUDGED.pop(old, None)
    _JUDGED[session_id] = now
    _log_waiting(session_id, decision, now)


LOG_EVERY = timedelta(minutes=5)
"""How often the log names why one session still waits (`_log_waiting`); a changed reason at once."""
_LOGGED: dict[UUID, tuple[str, datetime]] = {}
"""Per waiting session the reason and the time of its last line `scheduler.waiting`; entries older than `LOG_EVERY` go
with the next line."""


def _log_waiting(session_id: UUID, decision: NoPlacement, now: datetime) -> None:
    """The log line of a session this worker leaves waiting (ADR-2928): the reason and, per device, the point it failed
    on with what was short (`core.judge`), at a change of the reason and every `LOG_EVERY`."""
    last = _LOGGED.get(session_id)
    if last is not None and last[0] == decision.reason and now - last[1] < LOG_EVERY:
        return
    for old in [key for key, (_, at) in list(_LOGGED.items()) if now - at >= LOG_EVERY]:
        _LOGGED.pop(old, None)
    _LOGGED[session_id] = (decision.reason, now)
    LOG.info("scheduler.waiting session=%s reason=%s %s", session_id, decision.reason, decision.detail)


UNTOLD_SQL = (
    "SELECT s.created_at, t.created_at FROM hub.session s JOIN hub.task t ON t.id = s.task_id"
    " WHERE s.id = %s AND s.depth = 0 AND EXISTS (SELECT 1 FROM hub.event e WHERE e.task_id = s.task_id"
    " AND e.kind = 'prompt' AND e.scope_id = t.wg_id AND e.received_at >= s.created_at"
    " AND e.received_at <> t.created_at AND NOT EXISTS (SELECT 1 FROM hub.notification n WHERE n.kind = %s"
    " AND n.ref = e.id::text))"
)
"""The creation times of a waiting main session and of its task, when the task holds a follow-up prompt that the
session may have received and that no `prompt.waiting_for_device` names yet (`_told_waiting`); no row otherwise. A
follow-up prompt is every prompt but the one of `POST /v1/tasks`, which is stored in the transaction that creates the
task, with exactly the task's time (`agent_hub.tasks.service.create_task`); a prompt of
`POST /v1/tasks/{task}/prompts` gets the time of its own request (`tasks.service._prompt_time`), also the first prompt
of a captured task, which had no main session before it (ADR-107). Read through `event_task_prompt_route` and
`notification_kind_ref`; a later pass of the job, after every such prompt was told, ends here without reading the
routing."""


def _told_waiting(connection: Any, session_id: UUID, decision: NoPlacement, now: datetime, effects: Effects) -> None:
    """The notice the requests of follow-up prompts gave before ADR-2431 decision 9 was amended: a main session that
    this worker leaves waiting for a device (a reason of the category `waiting_for_device`, also one its task already
    waited for) tells the author of each follow-up prompt it received since its creation and holds undelivered
    (`UNTOLD_SQL`; `prompt.waiting_for_device`, `notifications.rules.waiting_rule`, KOR-46). That is the prompt that
    created it - a follow-up after the end of a session, or the first prompt of a captured task - and every later prompt
    that reached it before this worker decided: such a request found no waiting reason on the task yet and told nobody
    (`tasks.service._to_live`). Whichever route created the session (a follow-up, the next session at the end of one,
    an attempt of the hub) does not matter: only its own follow-up prompts are told. A prompt it took over from the
    session before it was received before it and is not told again (its own request decided that); the prompt of a new
    task (`POST /v1/tasks`) notifies nobody, as before (its creator sees the reason with the task). `waiting_rule`
    writes one row per prompt and author at most, so a later pass of the job writes nothing; the rows go out after the
    commit through the notification worker (`rules.WRITTEN`). A session with another reason is told nothing."""
    from agent_hub.notifications import rules  # noqa: PLC0415 - the notifications area reads the sessions modules
    from agent_hub.sessions import prompts  # noqa: PLC0415 - the routing imports the scheduler

    if CATEGORIES.get(decision.reason) != WAITING_FOR_DEVICE:
        return
    found = connection.execute(UNTOLD_SQL, (session_id, rules.WAITING_FOR_DEVICE)).fetchone()
    if found is None:
        return
    created, task_created = found
    pending = prompts.routing_of(connection, [session_id])[str(session_id)].pending
    own = [p.event_id for p in pending if p.received_at >= created and p.received_at != task_created]
    for row in rules.waiting_rule(connection, own, now):
        effects.signal(rules.WRITTEN, notification_id=row.id)
