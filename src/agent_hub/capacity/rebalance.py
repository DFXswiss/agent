"""Who asks a device to release a main session (ADR-631 sections 2, 4 and 6 step 5).

- **The job `capacity.rebalance`** (`run`, every `INTERVAL_SECONDS` in every hub process, only behind the gate
  `AGENT_HUB_CAPACITY_MOVE`): it clears the marks nobody answered (`marks.expire`), then takes the newest main sessions
  of the open tasks on every short device (`room.is_short`), longest unused first (the hub time of their newest
  transition), and asks at most `REBALANCE_PER_ROUND` of them per device and round (`consider`):
  - an `idle` or `suspended` one between its turns, unless its task moved within `marks.MOVE_COOLDOWN` (a move only,
    `task.moved_at`; never after `busy` or a timeout), is bound to its device or is busy (`marks.bound_to_device`,
    `marks.busy`);
  - a `working` one whose task has a work start waiting longer than `room.SLOW_QUEUE_SECONDS` in the device's queue,
    with a cut (section 6) when the bound holds (`marks.cut_prompt`) - the cut does not wait for the cooldown -;
    otherwise its task gets the mark `move_after_turn`.
  Both compute the candidates and their room first, without a lock (`room.plan`), then take the audit lock and the
  task and session rows `FOR UPDATE SKIP LOCKED` (as `failover.sweep`: the job never waits on a row) and only re-read
  the bookings (`room.pick`).
- **The prompt path** (`prepare` before `append_events`, `on_prompt` after `lock_task`, called by
  `agent_hub.tasks.service.add_prompt`): a prompt to an `idle` or `suspended` main session on a short device asks for
  the release right away, without the cooldown, and is held back with the session's other prompts; the room is computed
  at the start of the transaction, before the audit lock, and only the bookings are read again under it.
- **After a turn** (`after_turn`, called by `agent_hub.sessions.transitions.apply` when the newest main session of a
  task with `move_after_turn` becomes `idle`): the release is asked at once, without the cooldown, while the device is
  still short (else the mark `move_after_turn` is dropped). This runs in the transition's transaction, which already
  holds the audit lock: the one place where the room is computed under it.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any, cast
from uuid import UUID

import psycopg

from agent_hub.audit.chain import AUDIT_LOCK
from agent_hub.capacity import marks, room
from agent_hub.db.pool import transaction
from agent_hub.sessions.effects import Effects
from agent_hub.sessions.taskstate import TaskRow
from agent_hub.usage import binding

Connection = psycopg.Connection[Any]
INTERVAL_SECONDS = 15.0
REBALANCE_PER_ROUND = 2
"""Releases per short device and round (section 4): the targets get the checkpoints and starts one after another."""
WAITING = ("idle", "suspended")
"""States of a main session between its turns."""
_TASK = "SELECT id, org_id, wg_id, owner_id, state, state_reason FROM hub.task WHERE id = %s"
_NEWEST = (
    "s.id = (SELECT n.id FROM hub.session n WHERE n.task_id = s.task_id AND n.depth = 0"
    " ORDER BY n.created_at DESC, n.id DESC LIMIT 1)"
)
"""SQL over `hub.session s`: the newest main session of its task."""


def _task(connection: Connection, task_id: UUID | str) -> TaskRow:
    return TaskRow(*cast(tuple[Any, ...], connection.execute(_TASK, (task_id,)).fetchone()))


def cooling(moved_at: datetime | None, now: datetime) -> bool:
    """The task moved within `marks.MOVE_COOLDOWN` (the job's cooldown between turns, section 2)."""
    return moved_at is not None and moved_at > now - marks.MOVE_COOLDOWN


def candidates(connection: Connection, device_id: str) -> list[tuple[UUID, UUID]]:
    """`(task, session)` of the newest main sessions of the open tasks on the device that are between their turns or
    working, without an open mark, longest unused first."""
    return [
        (UUID(str(row[0])), UUID(str(row[1])))
        for row in connection.execute(
            "SELECT s.task_id, s.id FROM hub.session s JOIN hub.task t ON t.id = s.task_id WHERE s.device_id = %s"
            f" AND s.depth = 0 AND s.state IN ('idle', 'suspended', 'working') AND t.state <> 'closed' AND {_NEWEST}"
            f" AND NOT {marks.OPEN_SQL} ORDER BY (SELECT max(x.received_at) FROM hub.session_transition x"
            " WHERE x.session_id = s.id), s.id",
            (device_id,),
        ).fetchall()
    ]


def _locked(connection: Connection, device: room.Device, pair: tuple[UUID, UUID], now: datetime) -> str | None:
    """Under the audit lock: the state of the main session when the task and the session are free (`SKIP LOCKED`),
    the task is open, the session still runs on the device without a mark, the task is not bound to its device, and -
    between turns - it did not move within the cooldown; None otherwise."""
    task_id, session_id = pair
    connection.execute("SELECT pg_advisory_xact_lock(%s)", (AUDIT_LOCK,))
    task = connection.execute(_TASK + " FOR UPDATE SKIP LOCKED", (task_id,)).fetchone()
    session = connection.execute(
        f"SELECT s.state, s.device_id, {marks.OPEN_SQL}, t.moved_at FROM hub.session s"
        " JOIN hub.task t ON t.id = s.task_id WHERE s.id = %s FOR UPDATE OF s SKIP LOCKED",
        (session_id,),
    ).fetchone()
    if task is None or session is None or task[4] == "closed" or str(session[1]) != device.device_id or session[2]:
        return None
    if (session[0] in WAITING and cooling(session[3], now)) or marks.bound_to_device(
        connection, task_id, session_id
    ) is not None:
        return None
    return str(session[0])


def _cut(connection: Connection, device: room.Device, pair: tuple[UUID, UUID], now: datetime) -> str | None:
    """The prompt of a working main session's turn to cut (section 6), None when there is no waiting start of the
    task or the bound does not hold - then the task gets `move_after_turn`."""
    task_id, session_id = pair
    if str(task_id) not in room.waiting_work(device.queue, now):
        return None
    prompt = marks.cut_prompt(connection, task_id, session_id)
    if prompt is None:
        connection.execute(
            "UPDATE hub.task SET move_after_turn = COALESCE(move_after_turn, %s) WHERE id = %s", (now, task_id)
        )
    return prompt


def consider(
    connection: Connection,
    device: room.Device,
    pair: tuple[UUID, UUID],
    now: datetime,
    *,
    online: int,
    effects: Effects,
) -> bool:
    """Ask the device to release the main session of `pair` (task, session) (module docstring, the job); whether it
    was asked."""
    task_id, session_id = pair
    chosen = room.plan(connection, _task(connection, task_id), device, now, online)
    state = _locked(connection, device, pair, now) if chosen.candidates else None
    prompt = None
    if state == "working":
        prompt = _cut(connection, device, pair, now)
        due = prompt is not None
    else:
        due = state in WAITING and marks.busy(connection, task_id) is None
    target = room.pick(connection, chosen, now) if due else None
    if target is None:
        return False
    marks.request(
        connection,
        target.device_id,
        now,
        effects,
        session_id=session_id,
        device_id=device.device_id,
        task_id=task_id,
        prompt_event_id=prompt,
    )
    return True


def run(context: Any) -> int:
    """One round of the job (module docstring); the number of releases asked."""
    if not context.config.capacity_move:
        return 0
    online = context.config.device_online_seconds
    with transaction(context.pool) as connection:
        now = context.clock()
        stale = marks.overdue(connection, now)
        short = [item for item in room.devices(connection, now, online).values() if room.is_short(item, now)]
        listed = {item.device_id: candidates(connection, item.device_id) for item in short}
    for session_id in stale:
        effects = Effects()
        with transaction(context.pool) as connection:
            marks.expire(connection, session_id, context.clock(), effects)
        effects.flush()
    asked = 0
    for device in short:
        count = 0
        for pair in listed[device.device_id]:
            if count >= REBALANCE_PER_ROUND:
                break
            effects = Effects()
            with transaction(context.pool) as connection:
                count += consider(connection, device, pair, context.clock(), online=online, effects=effects)
            effects.flush()
        asked += count
    return asked


@dataclass(frozen=True)
class Early:
    """The room of a task whose main session waits on a short device, computed before the audit lock (`prepare`)."""

    session_id: str
    plan: room.Plan
    now: datetime
    """The hub time of the prompt."""


def prepare(connection: Connection, config: Any, task_id: UUID, now: datetime) -> Early | None:
    """At the start of a prompt's transaction, without a lock: the room of the task when the gate is on and its newest
    main session waits (`idle`, `suspended`) on a short device and another device has room; None otherwise."""
    if not config.capacity_move:
        return None
    row = connection.execute(
        "SELECT id, device_id, state FROM hub.session WHERE task_id = %s AND depth = 0"
        " ORDER BY created_at DESC, id DESC LIMIT 1",
        (task_id,),
    ).fetchone()
    if row is None or row[1] is None or row[2] not in WAITING:
        return None
    source = room.device(connection, row[1], now)
    if not room.is_short(source, now):
        return None
    chosen = room.plan(connection, _task(connection, task_id), source, now, config.device_online_seconds)
    return Early(str(row[0]), chosen, now) if chosen.candidates else None


def _movable(connection: Connection, task_id: UUID, session_id: UUID) -> bool:
    """Neither bound to its device nor busy (`marks.bound_to_device`, `marks.busy`)."""
    return marks.bound_to_device(connection, task_id, session_id) is None and marks.busy(connection, task_id) is None


def on_prompt(connection: Connection, early: Early | None, task: TaskRow, session: Any, *, effects: Effects) -> bool:
    """After `lock_task` of a prompt to the task's live main session `session` (`SessionRow`): whether the hub holds
    the prompt back - the session is held already, or the prompt asks for its release now (module docstring)."""
    if marks.held(connection, [str(session.id)]):
        return True
    if early is None or early.session_id != str(session.id) or session.state not in WAITING:
        return False
    now = early.now
    target = room.pick(connection, early.plan, now) if _movable(connection, task.id, session.id) else None
    if target is None:
        return False
    marks.request(
        connection,
        target.device_id,
        now,
        effects,
        session_id=session.id,
        device_id=session.device_id,
        task_id=task.id,
    )
    return True


def after_turn(connection: Connection, task: TaskRow, session: Any, now: datetime, effects: Effects) -> bool:
    """The main session `session` (`SessionRow`) of a task with `move_after_turn` became `idle` (module docstring);
    whether the release was asked."""
    row = connection.execute(
        f"SELECT t.move_after_turn IS NOT NULL, EXISTS (SELECT 1 FROM hub.session s WHERE s.id = %s AND {_NEWEST})"
        " FROM hub.task t WHERE t.id = %s",
        (session.id, task.id),
    ).fetchone()
    if not cast(tuple[bool, bool], row)[0] or not cast(tuple[bool, bool], row)[1]:
        return False
    source = room.device(connection, session.device_id, now)
    if not room.is_short(source, now):
        connection.execute("UPDATE hub.task SET move_after_turn = NULL WHERE id = %s", (task.id,))
        return False
    chosen = room.plan(connection, task, source, now, binding.online_window())
    target = room.pick(connection, chosen, now) if _movable(connection, task.id, session.id) else None
    if target is None:
        return False
    marks.request(
        connection,
        target.device_id,
        now,
        effects,
        session_id=session.id,
        device_id=session.device_id,
        task_id=task.id,
    )
    return True
