"""The move of a task whose work VM start is stuck in its device's queue - waiting for 600 s, well before the runner's
own time-out of 900 s (ADR-953; owner, 2026-12-11: work never sits in a queue for 30 minutes without the platform
moving or starting it).

The device reports its VM start queue (VM-QUEUE, `hub.device_vm_queue`: each waiting request's task, size, age and
reason) and nothing more is asked of it (E-71: the hub decides, the device reports). Every round of the job
`capacity.rebalance` this rule:

- finds, on every online device with a fresh queue, the work starts (kind `work`, not a hold) that had waited longer
  than `STUCK_QUEUE_SECONDS` (600 s) when the device sampled them, while the request still waits in the queue it
  leaves at the runner's time-out (`stuck_starts`; the runner reports the age of the request's place, so a request
  that timed out and came back through its kept place counts with its first age);
- for the task of each, when its newest main session still runs on that device (`idle`, `suspended` or `working`) and
  has no open mark: when the task moved within `marks.MOVE_COOLDOWN` (`task.moved_at`) it stays - the bound against a
  ping-pong between devices; else it computes the task's room on the other devices (`room.plan`: the scheduler's
  candidates for the task, eligible, capacity warning off, free RAM covering the task's work VMs and its waiting starts
  - the stuck start included - plus everything booked there) and, with a candidate, asks for the release exactly as the
  job of ADR-631 does (`rebalance.consider`: a cut of the turn that waits for the start, or a release between turns;
  the same locks, bookings and bound per device and round);
- on a device that reports RAM its queue waits for (`memory_queued_mib`), from the first sample of an actual waiting
  work request. Without it, on a **full** device (its really free RAM is short, `full`) already from
  `EARLY_QUEUE_SECONDS` (60 s, the runner's alarm bound) instead of 600 s - an early move (`Stuck.early`, ADR-1284
  addendum of 2026-12-15, the owner's rule "always where the device is least loaded"): its candidates are only the
  devices whose RAM is not short that are strictly less strained than the full device by the scheduler's order
  (`early_candidates`, `agent_hub.scheduler.core.strain_key`), so the move never goes to a device about as full and two
  devices never trade a task (with the cooldown); without such a device, while the task moved lately or its last request
  went unanswered, an early start records nothing and is judged again next round, and from 600 s on by the rule below as
  before;
- records the outcome as the audit row `task.queue_wait {device, waited_s, outcome, need_mib, to_device}` of the task
  (`record`): `moving` with every request (its target in `to_device`; the device state lists the request with the
  session, `marks.listing`), and once per task and outcome within
  `marks.MOVE_COOLDOWN` `no_room` (no other device has room: the start keeps waiting, and the task says why),
  `moved_lately` (the task moved within the cooldown) or `held` (the task cannot move now: busy, bound to its device, a
  turn that cannot be cut, the round's bound, or its last request of this rule went unanswered within the cooldown -
  a runner without `queue_move`, `marks.UNANSWERED_QUEUE_SQL`);
- a turn that cannot be cut gets `move_after_turn` (`rebalance._cut`); its `held` row is then written whatever the
  once-per-cooldown bound (`record(force=True)`) and marks the flag as this rule's (`marks.QUEUE_FLAG_SQL`), so the end
  of the turn asks for the release whether the device is short and records it (`after_turn_moving`), or clears the flag
  without room (`rebalance.prepare_after_turn`, `after_turn`). A flag whose wait - the `held` row's `waited_s` plus the
  time since (`flag_waited`) - is still at most `STUCK_QUEUE_SECONDS` at the end of the turn is an early move's: that
  end keeps its candidates (`early_candidates`, between devices of `capacity.move`, `room.for_moves`).

Limit (ADR-953 decision 4 item 7): the hub sees a request only while it waits in the reported queue - it judges it in
every round from `STUCK_QUEUE_SECONDS` until the runner's time-out (`QUEUE_TIMEOUT_SECONDS`), when the request leaves
the queue and enters again, with its first age, only with the session's next request for its kept place
(`agent_runner.workvm.manager`): about 1861 s after the first when the session waits exactly the `retry_after` (961 s,
`ASK_AGAIN_S` above the time-out), and up to about 2761 s while the kept place lasts (`WorkVms._kept_seconds`, 1861 s
from the time-out). Two cases of an implicit start (a tool call without a VM) differ: one whose time-out a waiting
call saw is begun again by the session's next call at once, without the `retry_after` (`WorkVms._implicit`), so it can
come back right after 900 s; one whose time-out no call waited for answers the failure to the next call and keeps the
place another 1861 s from that answer (`WorkVms._renew_place`), so it can come back up to about 4622 s (about 77
minutes) after the first. A `no_room`, `held` or `moved_lately` between 600 s and 900 s with nothing changed before
900 s therefore means the next look comes after about 31 minutes when the session waits the `retry_after`, right after
the time-out at the earliest, and up to about 77 minutes at the latest, also when room appeared meanwhile. A second
look while the request is out of the queue is an open owner decision.

The end of a released session moves the task as every move of ADR-631 does (`prompts.carry_over`: the next session on
the target, `task.moved`, the cooldown). A work VM stays on its session's device while the switch `work_vm_anywhere` is
off, the device lacks `work.placed` or its runner is below `runner_version.KEPT_DISK_VERSION` or unknown,
so the session moves; with all three (ML-18, second part, `agent_hub.workplace.store`) the work VM itself goes to any
device with room and no session moves for it: a stuck start of such a device is placed anew instead (`place_anew`: its
open tickets of the kind `work` are due at once, so the next poll judges every eligible device), and the rule records
nothing and asks no release. The test VM of a `test.run` that stays on its session's device (`starts._held_test_vm`) is
due at once as well, but judged for that device alone.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, replace
from datetime import datetime
from typing import Any, cast
from uuid import UUID

import psycopg

from agent_hub.audit.chain import try_audit_lock
from agent_hub.capacity import marks, rebalance, room
from agent_hub.capacity.steps import Steps
from agent_hub.crypto.encoding import parse_time
from agent_hub.crypto.errors import CryptoError
from agent_hub.db.pool import transaction
from agent_hub.features import Switches
from agent_hub.scheduler.core import Capacity, strain_key
from agent_hub.sessions.effects import Effects
from agent_hub.sessions.taskstate import HUB, ROW_LOCK, TaskRow, audit
from agent_hub.workplace import store as work

Connection = psycopg.Connection[Any]
QUEUE_TIMEOUT_SECONDS = 900
"""The runner's default queue time-out (the hub's `decisions.queue.workvm_s`): at it a request leaves the
reported queue with `timeout` (`retry_after` 961 s) and comes back to its kept place only with the next request."""
STUCK_QUEUE_SECONDS = (
    QUEUE_TIMEOUT_SECONDS - 2 * (marks.RELEASE_TIMEOUT + marks.DELIVERY_WINDOW) - 4 * int(rebalance.INTERVAL_SECONDS)
)
"""A work start that had waited longer than this (600 s) in a device's queue is stuck (Review 2 of f55d826a: a bound of
900 s first saw a request about 31 minutes after it was made, since it leaves the queue at 900 s). Derived from the
time a move needs while the start still waits - a cut needs the waiting start: two request windows (`RELEASE_TIMEOUT`
plus `DELIVERY_WINDOW` each: the first request and its answer, and after a `busy` between turns a second request; a
`busy` to a cut is not asked again in that turn - the task moves at its end instead, `busy_cut`) and four rounds of the
job (`INTERVAL_SECONDS`, which also cover the device's 15 s samples of its queue) before the runner's time-out."""
MOVING, NO_ROOM, MOVED_LATELY, HELD = "moving", "no_room", "moved_lately", "held"
OUTCOMES = (MOVING, NO_ROOM, MOVED_LATELY, HELD)
"""The outcomes of the audit row `task.queue_wait` (`contracts/audit/task.queue_wait.json`)."""
WAITING = ("idle", "suspended", "working")
"""States of a main session the rule may ask to release (between turns, or a turn that waits for the start)."""
EARLY_QUEUE_SECONDS = room.SLOW_QUEUE_SECONDS
"""A work start on a full device (its really free RAM is short, `full`) that had waited longer than this (60
s, the runner's own alarm bound) moves before `STUCK_QUEUE_SECONDS` when another device is clearly less strained
(ADR-1284 addendum; `early_candidates`): a confirmed backlog uses the first fresh sample."""
FLAGGED_HELD_SQL = (
    "SELECT (a.detail->>'waited_s')::bigint, a.at FROM hub.audit a JOIN hub.task t ON t.id = a.task_id"
    f" WHERE a.task_id = %s AND a.session_id = %s AND a.action = '{marks.QUEUE_WAIT}' AND a.detail->>'outcome' = %s"
    " AND a.at = date_trunc('milliseconds', t.move_after_turn) ORDER BY a.seq DESC LIMIT 1"
)
"""The `held` row that marks the flag of a turn (`after_turn_moving`): the session's `task.queue_wait` rows at the
flag's time through `audit_session_action` (migration `20261214164819_routing_indexes`). The action is a literal: as a
parameter a generic plan cannot choose the partial index and read every audit row of the session."""
BUSY_CUT_SQL = (
    f"SELECT {marks.QUEUE_MARK_SQL}, (SELECT (a.detail->>'waited_s')::bigint FROM hub.audit a"
    f" WHERE a.session_id = s.id AND a.action = '{marks.QUEUE_WAIT}' AND a.detail->>'outcome' = %s"
    " ORDER BY a.seq DESC LIMIT 1), s.release_requested_at FROM hub.session s WHERE s.id = %s"
)
"""The mark of the queue rule and the wait of its `moving` row (`busy_cut`, a device's answer `busy` to a cut): the
session's `task.queue_wait` rows through `audit_session_action`, with the action a literal (as `FLAGGED_HELD_SQL`)."""
RECORDED_SQL = (
    f"SELECT EXISTS (SELECT 1 FROM hub.audit WHERE task_id = %s AND action = '{marks.QUEUE_WAIT}'"
    " AND detail->>'outcome' = %s AND at > %s)"
)
"""A row `task.queue_wait` of the task with the outcome within the cooldown (`record`): the task's `task.queue_wait`
rows through `audit_task_action` (migration `20261214164819_routing_indexes`), not every audit row of the task."""


@dataclass(frozen=True)
class Stuck:
    """The longest stuck work start of one task on one device (`stuck_starts`)."""

    device: room.Device
    task_id: str
    waited_s: int
    early: bool = False
    """The start has a confirmed queue or waits on a full device, for at most `STUCK_QUEUE_SECONDS`.
    It moves only to a device that is clearly less strained (`early_candidates`)."""


def full(capacity: Capacity | None) -> bool:
    """The device's really free RAM is short (`Capacity.ram_short`): every start in its queue waits for a VM to end.
    False without a capacity."""
    return capacity is not None and capacity.ram_short


def early_candidates(chosen: room.Plan, source: Capacity) -> room.Plan:
    """The candidates of a plan for an early move (`Stuck.early`, module docstring): only a device whose RAM is not
    short and that is strictly less strained than the full device the start waits on, by the scheduler's order
    of strained devices (`strain_key`; a device that is not strained at all comes first) - so a move never goes to a
    device that is about as full, and two devices never trade a task back and forth (with `marks.MOVE_COOLDOWN`)."""
    before = strain_key(source)
    kept = [
        (placement, item)
        for placement, item in zip(chosen.candidates, chosen.judged, strict=True)
        if (after := strain_key(item.capacity))[0] == 0 and after < before
    ]
    return replace(
        chosen,
        candidates=tuple(placement for placement, _item in kept),
        judged=tuple(item for _placement, item in kept),
    )


def _since(entry: Mapping[str, Any]) -> datetime | None:
    try:
        return parse_time(entry.get("since"))
    except CryptoError:
        return None


def stuck_starts(device: room.Device) -> list[Stuck]:
    """The tasks with a work start eligible for a move in the fresh queue (module docstring),
    the longest wait of each, longest first; a hold, another kind, an entry without a
    task or with an unreadable `since` counts nothing. Never raises."""
    if device.queue is None:
        return []
    sampled, entries = device.queue
    if not isinstance(entries, list):
        return []
    # the first fresh queue report is enough when the heartbeat independently confirms a backlog
    queued = device.capacity is not None and device.capacity.optional.get("memory_queued_mib", 0) > 0
    bound = EARLY_QUEUE_SECONDS if full(device.capacity) else STUCK_QUEUE_SECONDS
    found: dict[str, Stuck] = {}
    for entry in entries:
        if not isinstance(entry, Mapping) or entry.get("kind") != room.WORK or entry.get("hold") is True:
            continue
        task, since = entry.get("task_id"), _since(entry)
        if not isinstance(task, str) or since is None:
            continue
        if since > sampled:
            continue
        waited = int((sampled - since).total_seconds())
        if (queued or waited > bound) and (task not in found or waited > found[task].waited_s):
            found[task] = Stuck(device, task, waited, early=waited <= STUCK_QUEUE_SECONDS)
    return sorted(found.values(), key=lambda item: (-item.waited_s, item.task_id))


def _main(connection: Connection, task_id: str, now: datetime) -> tuple[Any, ...] | None:
    """The task (`TaskRow` columns), its newest main session's ID, device and state, whether its mark is open, the
    task's `moved_at`, whether `move_after_turn` is set, whether a mark of this rule on the session went unanswered
    within `MOVE_COOLDOWN` (`marks.UNANSWERED_QUEUE_SQL`), and whether the flag was set during the session's current
    turn (`marks.QUEUE_FLAG_CURRENT_SQL`); None for an unknown task or one without a main session."""
    return cast(
        tuple[Any, ...] | None,
        connection.execute(
            "SELECT t.id, t.org_id, t.wg_id, t.owner_id, t.state, t.state_reason, s.id, s.device_id, s.state,"
            f" {marks.OPEN_SQL}, t.moved_at, t.move_after_turn IS NOT NULL, {marks.UNANSWERED_QUEUE_SQL},"
            f" COALESCE({marks.QUEUE_FLAG_CURRENT_SQL}, false)"
            " FROM hub.task t JOIN hub.session s ON s.task_id = t.id"
            " WHERE t.id = %(task)s AND s.depth = 0 ORDER BY s.created_at DESC, s.id DESC LIMIT 1",
            {"task": task_id, "since": now - marks.MOVE_COOLDOWN},
        ).fetchone(),
    )


def _flagged(connection: Connection, task_id: UUID) -> bool:
    row = connection.execute("SELECT move_after_turn IS NOT NULL FROM hub.task WHERE id = %s", (task_id,)).fetchone()
    return bool(cast(tuple[bool], row)[0])


def clear_stale(connection: Connection, task_id: UUID) -> bool:
    """Clear a flag `move_after_turn` left from an earlier turn (`consider`) without waiting for a lock (ADR-1191): the
    audit lock first, only tried (`try_audit_lock`, `AuditHeld` while another transaction holds it), then the task row
    `FOR NO KEY UPDATE SKIP LOCKED` - the lock order of `rebalance._locked` and of every task writer
    (`taskstate.lock_tasks`: the audit lock, then the row); a job that only tries the audit lock may hold the row
    (`lock_task(..., audit_tried=True)`), so a plain update could wait behind it. False, with nothing changed, while
    another transaction holds the row."""
    try_audit_lock(connection)
    row = connection.execute(f"SELECT id FROM hub.task WHERE id = %s {ROW_LOCK} SKIP LOCKED", (task_id,)).fetchone()
    if row is None:
        return False
    connection.execute("UPDATE hub.task SET move_after_turn = NULL WHERE id = %s", (task_id,))
    return True


PLACE_ANEW_SQL = (
    "UPDATE hub.work_start w SET retry_at = %s FROM hub.session s WHERE s.id = w.session_id AND s.task_id = %s"
    " AND w.caller = %s AND w.kind = 'work' AND w.closed_at IS NULL AND w.target IS NULL AND w.retry_at > %s"
)
"""The open tickets of the kind `work` of the task on the device become due at once (`place_anew`): over the index of
open tickets of a caller, a handful of rows."""


def place_anew(connection: Connection, item: Stuck, now: datetime) -> None:
    """A stuck start of a device whose work VMs the hub places anywhere (module docstring): no move of the task, its
    open work tickets on the device are judged again at their next poll, on every eligible device (one statement)."""
    connection.execute(PLACE_ANEW_SQL, (now, item.task_id, item.device.device_id, now))


def consider(  # noqa: PLR0911, PLR0912 - each outcome, and a device whose work VMs go anywhere, answers apart
    connection: Connection,
    item: Stuck,
    now: datetime,
    *,
    online: int,
    effects: Effects,
    switches: Switches | None = None,
) -> str | None:
    """The rule for one stuck start (module docstring); the outcome recorded, None when the task is not the device's
    to move (closed, its newest main session elsewhere, ended or starting, or a mark open already - also one another
    hub process asked for after the first read, seen under the audit lock when the request here was not asked), and
    when the device's work VMs are placed anywhere (`place_anew`: no session moves for a work VM)."""
    row = _main(connection, item.task_id, now)
    if row is None or row[4] == "closed" or str(row[7]) != item.device.device_id or row[8] not in WAITING or row[9]:
        return None
    if work.anywhere(connection, switches, UUID(item.device.device_id)):
        place_anew(connection, item, now)
        return None
    task, session_id = TaskRow(*row[:6]), UUID(str(row[6]))
    need: int | None = None
    flagged = False
    if item.early and (rebalance.cooling(row[10], now) or row[12]):
        # an early move (`EARLY_QUEUE_SECONDS`) records no `moved_lately` or `held` of its own: the rule of
        # `STUCK_QUEUE_SECONDS` records them as before once the start waited that long
        return None
    if rebalance.cooling(row[10], now):
        outcome = MOVED_LATELY
    elif row[12]:  # its last request went unanswered (a runner without `queue_move`): no new one within the cooldown
        outcome = HELD
    else:
        stale = row[11] and not row[13]
        chosen = room.plan(connection, task, item.device, now, online)  # the room before any lock (ADR-631 section 1)
        if item.early:  # only a clearly less strained device (`early_candidates`), between devices of `capacity.move`
            chosen = room.for_moves(connection, early_candidates(chosen, item.device.capacity))
        # a flag of an earlier turn never keeps this turn's flag from being the rule's (`_cut`'s COALESCE); the plan
        # reads no flag, so clearing it after the plan changes nothing it computed
        if stale and not clear_stale(connection, task.id):
            return None  # another writer holds the task: the next round judges it
        need = chosen.need_mib
        if not chosen.candidates and item.early:
            return None  # no `no_room` before `STUCK_QUEUE_SECONDS`: the start may still get room here
        if not chosen.candidates:
            outcome = NO_ROOM
        elif rebalance.consider(
            connection, item.device, (task.id, session_id), now, online=online, effects=effects, chosen=chosen
        ):
            outcome = MOVING
        elif marks.mark_of(connection, session_id).open:
            # another hub process asked for the release between the read above and the audit lock
            # (`rebalance._locked` read the open mark under it): not held, and not this round's to record
            return None
        else:
            outcome = HELD
            # a turn it could not cut: the flag `move_after_turn` it set now moves the task right after the turn
            # (`rebalance.prepare_after_turn`, `marks.QUEUE_FLAG_SQL`), so its row is written with the flag
            flagged = (not row[11] or stale) and _flagged(connection, task.id)
    target = marks.mark_of(connection, session_id).target if outcome == MOVING else None
    written = record(
        connection,
        task,
        now,
        device_id=item.device.device_id,
        waited_s=item.waited_s,
        session_id=session_id,
        outcome=outcome,
        need_mib=need,
        target=target,
        force=flagged,
    )
    return outcome if written else None


def busy_cut(connection: Connection, task: TaskRow, session_id: UUID, device_id: str, now: datetime) -> None:
    """The device answered `busy` to a cut (`marks.settle`, which set `move_after_turn` at `now`): when the cut was
    this rule's (`marks.QUEUE_MARK_SQL`), its `held` row at `now` marks the flag as the rule's, so the end of the turn
    moves the task whether the device is short (`rebalance.prepare_after_turn`); the wait is that of the request's
    `moving` row plus the time since."""
    row = connection.execute(BUSY_CUT_SQL, (MOVING, session_id)).fetchone()
    found = cast(tuple[bool, int, datetime], row)
    if not found[0]:
        return
    record(
        connection,
        task,
        now,
        device_id=device_id,
        waited_s=int(found[1]) + max(int((now - found[2]).total_seconds()), 0),
        session_id=session_id,
        outcome=HELD,
        need_mib=None,
        target=None,
        force=True,
    )


def flag_waited(connection: Connection, task_id: UUID | str, session_id: UUID | str, now: datetime) -> int | None:
    """The wait of the start behind a flag of this rule at `now`: the `waited_s` of the `held` row that marks the flag
    (this session, at the flag's time, `marks.QUEUE_FLAG_SQL`) plus the time since; None without such a row. At most
    `STUCK_QUEUE_SECONDS` at the end of the turn: the flag is an early move's (module docstring)."""
    row = connection.execute(FLAGGED_HELD_SQL, (task_id, session_id, HELD)).fetchone()
    if row is None:
        return None
    held = cast(tuple[int, datetime], row)
    return int(held[0]) + max(int((now - held[1]).total_seconds()), 0)


def early_flag(connection: Connection, task_id: UUID | str, session_id: UUID | str, now: datetime) -> bool:
    """The flag of this rule on the task was set by an early move and its start has still waited no longer than
    `STUCK_QUEUE_SECONDS` at `now` (`flag_waited`): the end of its turn moves it only as an early move would."""
    waited = flag_waited(connection, task_id, session_id, now)
    return waited is not None and waited <= STUCK_QUEUE_SECONDS


def after_turn_moving(
    connection: Connection, task: TaskRow, session: Any, now: datetime, *, need_mib: int, target: str
) -> None:
    """The row `moving` of a release the end of a turn asks for a flag of this rule (`rebalance.after_turn`): the wait
    of the flagged turn only - the `held` row that marks the flag (this session, at the flag's time,
    `marks.QUEUE_FLAG_SQL`) plus the time from it to the end of that turn (the flag is honoured only in its own turn,
    `marks.QUEUE_FLAG_CURRENT_SQL`)."""
    record(
        connection,
        task,
        now,
        device_id=str(session.device_id),
        waited_s=cast(int, flag_waited(connection, task.id, session.id, now)),
        session_id=UUID(str(session.id)),
        outcome=MOVING,
        need_mib=need_mib,
        target=target,
    )


def record(
    connection: Connection,
    task: TaskRow,
    now: datetime,
    *,
    device_id: str,
    waited_s: int,
    session_id: UUID,
    outcome: str,
    need_mib: int | None,
    target: str | None,
    force: bool = False,
) -> bool:
    """The audit row `task.queue_wait` (module docstring): every `moving`; any other outcome once per task and outcome
    within `marks.MOVE_COOLDOWN` (read under the audit lock, which every writer of the row holds), except the `held`
    written with a flag `move_after_turn` this rule set (`force`: the row marks the flag, `marks.QUEUE_FLAG_SQL`).
    Whether it was written. That read takes the audit lock without waiting (`try_audit_lock`: `AuditHeld` while another
    transaction holds it, only on the job's path - on that path `moving` and `force` come after `rebalance._locked`,
    which holds it already, and outside it they append as the writer they are)."""
    if outcome != MOVING and not force:
        try_audit_lock(connection)
        found = connection.execute(RECORDED_SQL, (task.id, outcome, now - marks.MOVE_COOLDOWN)).fetchone()
        if bool(cast(tuple[bool], found)[0]):
            return False
    audit(
        connection,
        HUB,
        marks.QUEUE_WAIT,
        task,
        now,
        detail={
            "device": device_id,
            "waited_s": waited_s,
            "outcome": outcome,
            "need_mib": need_mib,
            "to_device": target,
        },
        session_id=session_id,
        device_id=UUID(device_id),
    )
    return True


def run(context: Any, steps: Steps | None = None) -> int:
    """One round of the rule (module docstring), after the job's clearing of overdue marks: each stuck start a step of
    its own (`steps`, a round of its own without it: `Steps`, retried while the audit lock is held, else skipped and
    judged again next round); the number of releases asked."""
    online = context.config.device_online_seconds
    found_steps = steps or Steps.round(context.pool)
    with transaction(context.pool) as connection:
        now = context.clock()
        found = [item for device in room.devices(connection, now, online).values() for item in stuck_starts(device)]
    asked = 0
    for item in found:

        def step(connection: Connection, effects: Effects, item: Stuck = item) -> bool:
            outcome = consider(
                connection, item, context.clock(), online=online, effects=effects, switches=context.config.features
            )
            return outcome == MOVING

        asked += found_steps.run("stuck", step, False)
    return asked
