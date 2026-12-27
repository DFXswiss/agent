"""Who asks a device to release a main session (ADR-631 sections 2, 4 and 6 step 5).

- **The job `capacity.rebalance`** (`run`, every `INTERVAL_SECONDS` in every hub process): it clears the marks nobody
  answered (`marks.expire`), runs the queue rule of ADR-953 (`agent_hub.capacity.stuck`), then takes the newest main
  sessions of the open tasks on every short device (`room.is_short`) in turn - never asked first, then asked longest
  ago, then longest unused (the hub time of their newest transition; `candidates`) -, and asks at most
  `REBALANCE_PER_ROUND` of them per device and round (`consider`; the marks requested for the device within the last
  `INTERVAL_SECONDS` are counted under the placement lock, so the bound holds across hub processes,
  `requested_lately`):
  - an `idle` or `suspended` one between its turns, unless its task moved within `marks.MOVE_COOLDOWN` (a move only,
    `task.moved_at`; never after `busy` or a timeout; a task with `move_after_turn` does not wait for it), is bound to
    its device or is busy (`marks.bound_to_device`, `marks.busy`); one that answered `busy` is asked again
    `marks.BUSY_WAIT` after that answer at the earliest (a task with `move_after_turn` at once; `marks.RESTS_SQL`, read
    again under the locks);
  - a `working` one whose task has a work start that had waited longer than `room.SLOW_QUEUE_SECONDS` in
    the device's queue when it was sampled (`room.waiting_work`),
    with a cut (section 6) when the bound holds (`marks.cut_prompt`) - the cut does not wait for the cooldown -;
    otherwise its task gets the mark `move_after_turn`. A turn whose cut the device refused (`busy`, which sets
    `move_after_turn`) is not asked again (`refused_cut`): it moves after its end, and the round neither holds its
    prompts nor refuses its operations nor counts it against `REBALANCE_PER_ROUND`.
  Both compute the candidates and their room first, without a lock (`room.plan`), then take the audit lock, after it
  the placement lock (`agent_hub.scheduler.occupancy`, "Lock order": whoever writes audit rows takes them in this
  order) and the task and session rows `FOR NO KEY UPDATE SKIP LOCKED` (`taskstate.ROW_LOCK`; as `failover.sweep`: the
  job never waits on a row), check the task's model and read load and bookings again (`room.pick`). A task's need counts
  only the fresh samples of its work VMs on its own device (`room.need_mib`, `room.FRESH_SAMPLE`), so a long unused
  task is not held back, and blocks no other move, by work VMs torn down long ago or by CI VMs of another device.
- **Balancing moves** (ADR-1452, `agent_hub.capacity.balance`): after the steps above, each round asks at most one
  idle main session per device to move where that makes the occupancy clearly more even, with the same locks, the
  same cooldown and the same protocol; never a running turn, a live work VM, a bound or operator-chosen task.
- **The prompt path** (`prepare` before `append_events`, `on_prompt` after `lock_task`, called by
  `agent_hub.tasks.service.add_prompt`): a prompt to an `idle` or `suspended` main session on a short device asks for
  the release right away, without the cooldown, and is held back with the session's other prompts; the room is computed
  at the start of the transaction, before the audit lock, and under the placement lock after it `room.pick` checks the
  task's model and reads the load and the bookings of the candidates again.
- **After a turn** (`prepare_after_turn` in the outbox handler before the transition takes a lock, `after_turn` in
  `agent_hub.sessions.transitions.apply` when the newest main session of a task with `move_after_turn` becomes
  `idle`): the release is asked at once, without the cooldown, while the device is still short (else the mark
  `move_after_turn` is dropped). A flag of the queue rule of ADR-953 moves whether the device is short; when an early
  move set it (`agent_hub.capacity.stuck.early_flag`: its start has waited at most 600 s at the end of the turn), the
  end of the turn keeps the early move's candidates (`stuck.early_candidates`, `room.for_moves`).
- **The room before the locks on every path** (section 1): the job, the prompt and the end of a turn above, and the
  placement of a moved task's next session - at the end of the released session (the device's end, the sweep, the
  watchdog) and at the next follow-up (`agent_hub.sessions.prompts.move_plan`, `task_move_plan`) - compute the
  candidates and their room without a lock (`room.plan`); under the placement lock, which these writers of the audit
  chain take after the audit lock, `room.pick` checks that the task's model is still the one the plan was judged for
  (else it takes no candidate) and reads the load of the candidates, their live image builds included, and their
  bookings again; which devices are candidates, their capacity and the task's need stay those of the plan.
- **No gate** (ADR-1284, the owner's rule of 2026-12-15 that a bug fix never sits behind a switch): every path above
  always runs; the former hub switch `AGENT_HUB_CAPACITY_MOVE` is gone. Protocol compatibility instead (ADR-1284
  decision 6): a move of ADR-631 goes only from and to devices whose runner announced `capacity.move`
  (`room.for_moves`); a device without it is never asked to release by this module, as before.
- **No wait for the audit lock** (ADR-1191, rule E-87; ML-14 of ADR-2020): every step of the job takes the global
  audit lock only with a try that answers at once (`audit.chain.try_audit_lock`) - `_locked` (the releases of
  ADR-631, ADR-953 and the balancing moves; it books, so it tries the placement lock after it, `occupancy.tried`),
  `marks.expire`, the clearing of a stale flag (`stuck.clear_stale`) and the
  once-per-cooldown read of `stuck.record` - and every task and session row `SKIP LOCKED` after it. Every audited write
  of the hub holds that lock until its commit, so a waiting take lasted as long as the slowest holder (150 ms to 2.1 s
  in production on 2026-12-22). While another transaction holds it, the step is rolled back (`AuditHeld`) and tried
  again in a new transaction within the round's retry time, else skipped and counted; the round goes on with the next
  item (`agent_hub.capacity.steps`). The prompt path and the end of a turn are unchanged: they hold the lock as writers
  of the chain anyway.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, cast
from uuid import UUID

import psycopg

from agent_hub.capacity import marks, room
from agent_hub.capacity.steps import Steps
from agent_hub.db.pool import transaction
from agent_hub.scheduler import occupancy
from agent_hub.sessions.effects import Effects
from agent_hub.sessions.taskstate import ROW_LOCK, TaskRow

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


def candidates(connection: Connection, device_id: str, now: datetime) -> list[tuple[UUID, UUID]]:
    """`(task, session)` of the newest main sessions of the open tasks on the device that are between their turns or
    working, without an open mark, in turn: never asked first, then asked longest ago (`release_requested_at`), then
    longest unused. A session that answered `busy` or did not answer keeps its request time, so it goes to the end of
    the order and the round asks the device's other sessions first (no session that keeps answering `busy` takes the
    round's releases every time). Between its turns a session that answered `busy` within `marks.BUSY_WAIT` is left out,
    unless its task waits for its move after a turn (`move_after_turn`)."""
    return [
        (UUID(str(row[0])), UUID(str(row[1])))
        for row in connection.execute(
            "SELECT s.task_id, s.id FROM hub.session s JOIN hub.task t ON t.id = s.task_id WHERE s.device_id = %s"
            f" AND s.depth = 0 AND s.state IN ('idle', 'suspended', 'working') AND t.state <> 'closed' AND {_NEWEST}"
            f" AND NOT {marks.OPEN_SQL} AND NOT (s.state <> 'working' AND t.move_after_turn IS NULL"
            f" AND {marks.RESTS_SQL})"
            " ORDER BY s.release_requested_at ASC NULLS FIRST,"
            " (SELECT max(x.received_at) FROM hub.session_transition x WHERE x.session_id = s.id), s.id",
            (device_id, now - marks.BUSY_WAIT),
        ).fetchall()
    ]


def _locked(connection: Connection, device: room.Device, pair: tuple[UUID, UUID], now: datetime) -> str | None:
    """Under the audit lock and, taken after it, the placement lock (`occupancy.tried`): the state of the main session
    when the task and the session are free (`SKIP LOCKED`), the task is open, the session still runs on the device
    without a mark, and - between turns - it did not move within the cooldown, unless it waits for its move after a
    turn (`move_after_turn`: the end of that turn asks without the cooldown, and so does the round that finds it
    between turns - but not a flag the queue rule of ADR-953 set, `marks.QUEUE_FLAG_SQL`: its own after-turn path moves
    it); None otherwise. Both locks are taken without waiting: `AuditHeld` while another transaction holds one of them
    (module docstring, "No wait for the audit lock"). The move a work start asks for (`starts._move`, by `consider`)
    comes here with the placement lock alone, which its judgement holds already: it takes no audit lock
    (`audit.chain.without_audit_lock`)."""
    task_id, session_id = pair
    occupancy.tried(connection)
    task = connection.execute(_TASK + f" {ROW_LOCK} SKIP LOCKED", (task_id,)).fetchone()
    session = connection.execute(
        f"SELECT s.state, s.device_id, {marks.OPEN_SQL}, t.moved_at, t.move_after_turn, {marks.QUEUE_FLAG_SQL}"
        " FROM hub.session s JOIN hub.task t ON t.id = s.task_id WHERE s.id = %s FOR NO KEY UPDATE OF s SKIP LOCKED",
        (session_id,),
    ).fetchone()
    if task is None or session is None or task[4] == "closed" or str(session[1]) != device.device_id or session[2]:
        return None
    cools = (session[4] is None or bool(session[5])) and cooling(session[3], now)
    if session[0] in WAITING and cools:
        return None
    return str(session[0])


def _rests(connection: Connection, session_id: UUID, now: datetime) -> bool:
    """Under the locks: the session answered `busy` within `marks.BUSY_WAIT` and its task does not wait for its move
    after a turn - the rule of `candidates` again, for an answer that arrived after the round listed it."""
    row = connection.execute(
        f"SELECT t.move_after_turn IS NULL AND {marks.RESTS_SQL} FROM hub.session s"
        " JOIN hub.task t ON t.id = s.task_id WHERE s.id = %s",
        (now - marks.BUSY_WAIT, session_id),
    ).fetchone()
    return bool(cast(tuple[bool], row)[0])


def _cut(
    connection: Connection, device: room.Device, pair: tuple[UUID, UUID], now: datetime, *, queued: bool
) -> str | None:
    """The prompt of a working main session's turn to cut (section 6), None when there is no waiting start of the
    task, when the task waits for its move after this turn already (`refused_cut`), or when the bound does not hold -
    then the task gets `move_after_turn`."""
    task_id, session_id = pair
    if not queued and str(task_id) not in room.waiting_work(device.queue):
        return None
    if refused_cut(connection, task_id, session_id):
        return None
    prompt = marks.cut_prompt(connection, task_id, session_id)
    if prompt is None:
        connection.execute(
            "UPDATE hub.task SET move_after_turn = COALESCE(move_after_turn, %s) WHERE id = %s", (now, task_id)
        )
    return prompt


def refused_cut(connection: Connection, task_id: UUID | str, session_id: UUID | str) -> bool:
    """The device answered `busy` to a cut of the main session's current turn (a cut requested since the hub recorded
    the turn's newest `working`) and the task waits for its move after that turn (`move_after_turn`, set by that
    answer, `marks.settle`): the job does not ask for the cut again - each ask would hold the turn's prompts, refuse its
    operations with 503 and use one of `REBALANCE_PER_ROUND`, and a new request would clear `move_after_turn`. A cut the
    hub's pre-filter did not ask for is no refusal: the round tries the next one again."""
    row = connection.execute(
        "SELECT EXISTS (SELECT 1 FROM hub.session s JOIN hub.task t ON t.id = s.task_id WHERE s.id = %s AND t.id = %s"
        " AND t.move_after_turn IS NOT NULL AND s.release_cut AND s.release_outcome = 'busy'"
        " AND s.release_requested_at >= (SELECT max(x.received_at) FROM hub.session_transition x"
        " WHERE x.session_id = s.id AND x.state = 'working'))",
        (session_id, task_id),
    ).fetchone()
    return bool(cast(tuple[bool], row)[0])


def requested_lately(connection: Connection, device_id: str, now: datetime) -> int:
    """The release marks requested for main sessions on the device within the last `INTERVAL_SECONDS`, by any hub
    process and on any path: `REBALANCE_PER_ROUND` counts per short device and round across hub processes, not per
    process. Read under the placement lock (`agent_hub.scheduler.occupancy`), which every writer of a mark holds: the
    judgement of a work start alone, every other one after the audit lock."""
    row = connection.execute(
        "SELECT count(*) FROM hub.session WHERE device_id = %s AND release_requested_at > %s",
        (device_id, now - timedelta(seconds=INTERVAL_SECONDS)),
    ).fetchone()
    return int(cast(tuple[int], row)[0])


def consider(
    connection: Connection,
    device: room.Device,
    pair: tuple[UUID, UUID],
    now: datetime,
    *,
    online: int,
    effects: Effects,
    chosen: room.Plan | None = None,
) -> bool:
    """Ask the device to release the main session of `pair` (task, session) (module docstring, the job); whether it
    was asked. `chosen` is the room the caller computed already (the queue rule of ADR-953, `stuck`)."""
    task_id, session_id = pair
    queued = chosen is not None  # stuck.consider verified a live work start of this task
    if chosen is None:  # a move of ADR-631: only between devices that announced `capacity.move` (`room.for_moves`)
        chosen = room.for_moves(connection, room.plan(connection, _task(connection, task_id), device, now, online))
    state = _locked(connection, device, pair, now) if chosen.candidates else None
    if state is not None and requested_lately(connection, device.device_id, now) >= REBALANCE_PER_ROUND:
        return False
    prompt = None
    if state == "working" and marks.bound_to_device(connection, task_id, session_id) is not None:
        return False
    if state == "working":
        prompt = _cut(connection, device, pair, now, queued=queued)
        due = prompt is not None
    else:
        rests = not queued and state in WAITING and _rests(connection, session_id, now)
        due = state in WAITING and not rests and _movable(connection, task_id, session_id)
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
        need_mib=chosen.need_mib,
        prompt_event_id=prompt,
    )
    return True


def expire_overdue(context: Any, steps: Steps | None = None) -> None:
    """The first step of every round: clear the marks nobody answered in time (`marks.overdue`, `marks.expire`), each
    a step of its own (`steps`, a round of its own without it: `Steps`, retried while the audit lock is held)."""
    found = steps or Steps.round(context.pool)
    with transaction(context.pool) as connection:
        stale = marks.overdue(connection, context.clock())
    for session_id in stale:

        def expire(connection: Connection, effects: Effects, session_id: UUID = session_id) -> bool:
            return marks.expire(connection, session_id, context.clock(), effects)

        found.run("expire", expire, False)


def _ask_short(context: Any, steps: Steps, short: list[room.Device], listed: dict[str, list[tuple[UUID, UUID]]]) -> int:
    """The releases of ADR-631 on the short devices (module docstring, the job), each a step of its own (`Steps`: a
    step skipped while the audit lock is held asks nothing, and the next one is tried); the number asked."""
    online = context.config.device_online_seconds
    asked = 0
    for device in short:
        count = 0
        for pair in listed[device.device_id]:
            if count >= REBALANCE_PER_ROUND:
                break

            def release(
                connection: Connection,
                effects: Effects,
                device: room.Device = device,
                pair: tuple[UUID, UUID] = pair,
            ) -> bool:
                return consider(connection, device, pair, context.clock(), online=online, effects=effects)

            count += steps.run("release", release, False)
        asked += count
    return asked


def run(context: Any) -> int:
    """One round of the job (module docstring); the number of releases asked: the marks nobody answered are cleared,
    the queue rule of ADR-953 (`stuck.run`) runs first, then the short devices are asked. Every step shares the round's
    retry time (`Steps`, module docstring "No wait for the audit lock")."""
    online = context.config.device_online_seconds
    steps = Steps.round(context.pool)
    expire_overdue(context, steps)
    # ADR-953, ADR-1284: a work VM start that is stuck moves its task
    from agent_hub.capacity import stuck  # noqa: PLC0415 - stuck builds on this module's `consider`

    moved = stuck.run(context, steps)
    with transaction(context.pool) as connection:
        now = context.clock()
        short = [item for item in room.devices(connection, now, online).values() if room.is_short(item)]
        listed = {item.device_id: candidates(connection, item.device_id, now) for item in short}
    asked = _ask_short(context, steps, short, listed)
    # ADR-1452: then the balancing moves of idle work, after every move for room (`agent_hub.capacity.balance`)
    from agent_hub.capacity import balance  # noqa: PLC0415 - balance builds on this module's locks and checks

    return moved + asked + balance.run(context, steps)


@dataclass(frozen=True)
class Early:
    """The room of a task whose main session waits on a short device, computed before the audit lock (`prepare`)."""

    session_id: str
    plan: room.Plan
    now: datetime
    """The hub time of the prompt."""


def prepare(connection: Connection, config: Any, task_id: UUID, now: datetime) -> Early | None:
    """At the start of a prompt's transaction, without a lock: the room of the task when its newest main session waits
    (`idle`, `suspended`) on a short device and another device has room; None otherwise."""
    row = connection.execute(
        "SELECT id, device_id, state FROM hub.session WHERE task_id = %s AND depth = 0"
        " ORDER BY created_at DESC, id DESC LIMIT 1",
        (task_id,),
    ).fetchone()
    if row is None or row[1] is None or row[2] not in WAITING:
        return None
    source = room.device(connection, row[1], now)
    if not room.is_short(source):
        return None
    chosen = room.for_moves(
        connection, room.plan(connection, _task(connection, task_id), source, now, config.device_online_seconds)
    )
    return Early(str(row[0]), chosen, now) if chosen.candidates else None


def _movable(connection: Connection, task_id: UUID, session_id: UUID) -> bool:
    """Neither busy nor bound to its device (`marks.busy`, `marks.bound_to_device`), read in this order: the judgement
    of a work start asks without the audit lock, so an operation may end between the two statements. A `mac.request`
    in progress is busy and a succeeded one binds, so the later read finds what ended after the first one; the other
    way round both would miss it."""
    return marks.busy(connection, task_id) is None and marks.bound_to_device(connection, task_id, session_id) is None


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
        need_mib=early.plan.need_mib,
    )
    return True


@dataclass(frozen=True)
class AfterTurn:
    """The room of a task with `move_after_turn` whose main session reports `idle`, computed by the outbox handler
    before the transition takes any lock (`prepare_after_turn`); `plan` None: its device is not short any more."""

    plan: room.Plan | None
    now: datetime
    queue: bool = False
    """The flag was set by the queue rule of ADR-953 during this turn (`marks.QUEUE_FLAG_SQL`,
    `QUEUE_FLAG_CURRENT_SQL`): the move goes whether the device is short, it is recorded (`task.queue_wait`), and
    without a target the flag is cleared."""


def prepare_after_turn(
    connection: Connection, session_id: UUID | str, now: datetime, *, online: int
) -> AfterTurn | None:
    """Without a lock, before an `idle` of a main session is applied: the room of its task when it carries
    `move_after_turn` (module docstring, "After a turn"); `AfterTurn` without a plan - the flag is cleared and nothing
    moves - for a flag of the queue rule of ADR-953 left from an earlier turn (`marks.QUEUE_FLAG_CURRENT_SQL`) or, for
    a flag of ADR-631, a device that is not short any more; None otherwise."""
    row = connection.execute(
        f"SELECT s.device_id, {marks.QUEUE_FLAG_SQL}, {marks.QUEUE_FLAG_CURRENT_SQL}, t.id, t.org_id, t.wg_id,"
        " t.owner_id, t.state, t.state_reason FROM hub.session s JOIN hub.task t ON t.id = s.task_id"
        " WHERE s.id = %s AND s.depth = 0 AND t.move_after_turn IS NOT NULL",
        (session_id,),
    ).fetchone()
    if row is None:
        return None
    queue = bool(row[1])
    if queue and not row[2]:  # a leftover flag of the queue rule: never a move at a later turn's end
        return AfterTurn(None, now)
    source = room.device(connection, row[0], now)
    if not queue and not room.is_short(source):
        return AfterTurn(None, now)
    chosen = room.plan(connection, TaskRow(*row[3:]), source, now, online)
    if not queue:  # a flag of ADR-631 moves only between devices that announced `capacity.move`
        return AfterTurn(room.for_moves(connection, chosen), now)
    from agent_hub.capacity import stuck  # noqa: PLC0415 - stuck builds on this module's `consider`

    if stuck.early_flag(connection, row[3], session_id, now):
        # the flag of an early move (its start has waited at most 600 s): only a clearly less strained device with a
        # free slot, between devices of `capacity.move`, as the early move itself (`stuck.consider`)
        chosen = room.for_moves(connection, stuck.early_candidates(chosen, source.capacity))
    return AfterTurn(chosen, now, queue)  # one of ADR-953 after 600 s as before


def after_turn(
    connection: Connection, task: TaskRow, session: Any, prepared: AfterTurn | None, effects: Effects
) -> bool:
    """The main session `session` (`SessionRow`) of a task with `move_after_turn` became `idle` (module docstring);
    under the transition's locks `room.pick` checks the task's model and reads the load and the bookings again, for the
    plan `prepared` computed before them. Nothing happens without `prepared` (no move was due); whether the release was
    asked. A flag of the queue rule (`AfterTurn.queue`) is cleared when no target has room, and its request is recorded
    as `task.queue_wait` `moving`."""
    if prepared is None:
        return False
    row = connection.execute(
        f"SELECT t.move_after_turn IS NOT NULL, EXISTS (SELECT 1 FROM hub.session s WHERE s.id = %s AND {_NEWEST})"
        " FROM hub.task t WHERE t.id = %s",
        (session.id, task.id),
    ).fetchone()
    if not cast(tuple[bool, bool], row)[0] or not cast(tuple[bool, bool], row)[1]:
        return False
    if prepared.plan is None:
        connection.execute("UPDATE hub.task SET move_after_turn = NULL WHERE id = %s", (task.id,))
        return False
    now = prepared.now
    target = room.pick(connection, prepared.plan, now) if _movable(connection, task.id, session.id) else None
    if target is None:
        if prepared.queue:  # a flag of the queue rule never stays behind (ADR-953 decision 4)
            connection.execute("UPDATE hub.task SET move_after_turn = NULL WHERE id = %s", (task.id,))
        return False
    if prepared.queue:
        from agent_hub.capacity import stuck  # noqa: PLC0415 - stuck builds on this module's `consider`

        stuck.after_turn_moving(
            connection, task, session, now, need_mib=prepared.plan.need_mib, target=target.device_id
        )
    marks.request(
        connection,
        target.device_id,
        now,
        effects,
        session_id=session.id,
        device_id=session.device_id,
        task_id=task.id,
        need_mib=prepared.plan.need_mib,
    )
    return True
