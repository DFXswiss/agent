"""The task row as a function of its sessions (02-data-model.md sections 2.4, 2.4.1).

Every change of a session ends with `refresh_task`: it derives the task state (`agent_hub.sessions.derive`), writes
the new state with a `task_transition` row when it changed, keeps `last_activity_at` current and records the `task`
frame and the signal `task.state` (`task_id`, `state`) in the caller's `Effects` (sent after the commit; HUB-15
subscribes). A closed task is never changed here; `close_task` closes it and `refresh_task(..., reopen=True)` takes it
back to the derivation (a follow-up prompt after closing).

Lock order of the tasks area (every writer keeps it, so no two writers deadlock): a follow-up prompt first takes the
per-task prompt lock (`agent_hub.tasks.service.add_prompt`, an advisory lock only the writers of a task's prompts
take, each before any other lock: also the withdrawal of a prompt and the conflict watch's report); a writer of a
user's agents takes the user's pairing lock (`agent_hub.agents.store.lock_user`; also the creation of a hosted
orchestrator, before its events) at the same place, before events and the audit lock; then events
(`append_events`: org rows, the global audit lock `AUDIT_LOCK`, scope heads; nobody waits for the audit lock while it
holds a scope head), then, for a writer without events, the audit lock, then the task rows in the order
of their IDs (`lock_task`, `lock_tasks`, which take the audit lock themselves right before the rows), then their
session rows, then audit rows. The audit lock comes before the task rows - the order of every writer of `hub.task`
that the migration `20261214231556_core_pull_claimed` names and of a registration (`agent_hub.operations.register`) -,
so no transaction ever waits for the audit lock while it holds a task row: until 2026-12-24 a session's transition held
the row and waited for the audit lock while a registration held the audit lock and waited for the row
(`DeadlockDetected`, `503` on `POST /v1/device/pr-watch` and `POST /v1/device/work-start`,
`tests/platform/hub/contexts/test_row_locks.py`). Three exceptions hold a row without that order, and none closes a
cycle: the marking of decided tasks (`agent_hub.sessions.compaction_kept._mark`), which never takes the audit lock and
only tries the rows (`SKIP LOCKED`); a job that only tries the audit lock (`agent_hub.audit.chain.try_audit_lock`,
`lock_task(..., audit_tried=True)`), since a try never waits; and a work start (`agent_hub.capacity.starts`), which
never takes the audit lock: its judgement takes the placement lock alone (`agent_hub.scheduler.occupancy`, "Lock
order"), and it only tries the rows of the task and the session (`SKIP LOCKED`).
Every row lock of a task or a session is `FOR NO KEY UPDATE` (`ROW_LOCK`), never `FOR UPDATE`: no writer changes a
key of these rows but a write of a task's `rank` - a board move (`agent_hub.boards.ranks`) and
`PUT /v1/tasks/{task}/fields` with `rank`, which take `KEY_LOCK` (`FOR UPDATE`) without waiting, as their update does
anyway -, and the weaker lock never blocks the `FOR KEY SHARE` of a foreign key's check. An insert that names
a task or a session (an event, an operation, an involvement row) holds that share until its commit and takes the audit
lock after it, so with `FOR UPDATE` a writer that held the audit lock first and then waited for the row waited for the
insert while the insert waited for it (`tests/platform/hub/contexts/test_row_locks.py` keeps the rule).
Both `refresh_task` and `close_task` end with the refresh of the task's attention record (`agent_hub.attention.store`,
ADR-076), which takes the audit lock before the attention row. A task that `refresh_task` leaves `idle` is then booked
as done when its agent reported so in the turn that ended (`agent_hub.tasks.completion.agent_done`, HOT-53); only the
refresh of that turn's own end transition (`turns_ended`) books it without the device's proof that the close loses
nothing, every other refresh asks for it (ADR-4681 section 8). That close locks the task's session rows after the
attention refresh took the audit lock, like a person's close and the system's (`complete_if_done`): the global audit
lock serialises these writers, so the order adds no deadlock.
"""

from __future__ import annotations

from collections.abc import Callable, Collection, Sequence
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

import psycopg
from psycopg.types.json import Jsonb

from agent_hub.attention import store as attention
from agent_hub.audit.chain import AuditRow, append_audit, try_audit_lock, wait_audit_lock
from agent_hub.sessions import rows
from agent_hub.sessions.derive import (
    CLOSED,
    FAILED,
    FINAL,
    IDLE,
    RESTS,
    SCHEDULING,
    MainSession,
    TaskState,
    derivation_sql,
    task_state,
)
from agent_hub.sessions.effects import Effects
from agent_hub.sessions.work import Meaning, changed_meanings, live_sql, parts, stored

Connection = psycopg.Connection[Any]
SIGNAL = "task.state"
LINKS_SIGNAL = "task.links"
"""A task changed in what the stored rows of its pull request links are worked out from (`agent_hub.contexts.signals`,
`task_id`): it closed or opened again (`_write_states`), another person is responsible for it
(`agent_hub.tasks.fields.update`), an obligation of it opened or moved on (`agent_hub.tasks.completion.report`), or a
device's replay of its link marked links same (`agent_hub.contexts.store.link_pr`)."""
RULE_RUN: ContextVar[tuple[UUID, UUID] | None] = ContextVar("taskstate_rule_run", default=None)
"""The rule and the run whose actions the job `automation.rules` carries out (`agent_hub.automation.engine`), None
outside them."""
RULE_ACTIONS = frozenset({"task.fields", "task.close", "task.watch", "task.offer"})
"""The audit actions of the changes a rule's actions make on a task (ADR-906 section 8): each names the rule and the
run while one acts (`audit_row`); their detail schemas take `rule_id` and `run_id`."""


@dataclass(frozen=True)
class Actor:
    """Who causes a change: a user, a device, an agent (a session, ADR-095) or the hub itself (audit `actor_kind`,
    transition `by_id`)."""

    kind: str
    id: UUID | None = None


HUB = Actor("hub")
COMPLETED_BY = {"user": "user", "operator": "user", "session": "agent", "main_agent": "agent", "subagent": "agent"}
"""Who booked a closed task as completed (`task.completed_by`, HOT-53) by the kind of the closing actor; the hub and a
device are the system."""


def completed_by(actor: Actor) -> str:
    """`user`, `agent` or `system` for the actor that closes a task (`COMPLETED_BY`)."""
    return COMPLETED_BY.get(actor.kind, "system")


@dataclass(frozen=True)
class TaskRow:
    """The fields of a task the writers need."""

    id: UUID
    org_id: UUID
    wg_id: UUID
    owner_id: UUID
    state: str
    state_reason: str | None


_COLUMNS = "id, org_id, wg_id, owner_id, state, state_reason"
ROW_LOCK = "FOR NO KEY UPDATE"
"""The row lock of every writer of a task or a session (module docstring): it excludes the other writers of the row,
never a foreign key's `FOR KEY SHARE`."""
KEY_LOCK = "FOR UPDATE"
"""The row lock of a writer that changes a key of the task (`rank`, `task_rank_unique`: a move on a board,
`agent_hub.boards.ranks`, or `PUT /v1/tasks/{task}/fields` with `rank`): its update takes the row `FOR UPDATE` anyway,
so it takes that lock first (`lock_task(..., key=True)`; a spread's neighbours:
`agent_hub.boards.ranks.lock_neighbours`), after the audit lock like every task row, and without waiting (`KEY_ROWS`).
Upgrading a held `ROW_LOCK` would wait for the key share of an insert that names the task while holding a lock a
writer under the audit lock waits for; waiting for the key share under the audit lock would wait for an insert that
waits for the audit lock itself."""
KEY_ROWS = f"{KEY_LOCK} NOWAIT"
"""`KEY_LOCK` as a key writer takes it, under the audit lock: without waiting. The only holder it can meet there is an
insert that names the task (its `FOR KEY SHARE`, which waits for the audit lock next) or a job that only tries the
audit lock: `psycopg.errors.LockNotAvailable`, which a move answers `409 conflict` with `detail.reason` `rank`
(`agent_hub.boards.ranks.concurrent`) and which the web client sends again by itself, at most twice (`withRankResend` of
`web/src/core/work/dnd.ts`) - a wait there would be a deadlock."""


def _task(row: tuple[Any, ...]) -> TaskRow:
    return TaskRow(*row)


def lock_task(
    connection: Connection, task_id: UUID | str, *, key: bool = False, audit_tried: bool = False
) -> TaskRow | None:
    """The task held `FOR NO KEY UPDATE` (`key`: `KEY_ROWS`, for a write of its rank) after the global audit lock, None
    for an unknown task (`lock_tasks` of the one task)."""
    task = UUID(str(task_id))
    return lock_tasks(connection, [task], key=key, audit_tried=audit_tried).get(task)


def read_task(connection: Connection, task_id: UUID | str) -> TaskRow | None:
    """The task as it is now, read without a lock (None for an unknown task): for the reads a writer does before it
    takes the row (`agent_hub.autofix.wake`), never to write from."""
    row = connection.execute(f"SELECT {_COLUMNS} FROM hub.task WHERE id = %s", (UUID(str(task_id)),)).fetchone()
    return None if row is None else _task(row)


def read_tasks(connection: Connection, task_ids: Collection[UUID]) -> dict[UUID, TaskRow]:
    """`read_task` of several tasks in one statement, by ID; an unknown task is left out."""
    found = connection.execute(f"SELECT {_COLUMNS} FROM hub.task WHERE id = ANY(%b::uuid[])", (list(task_ids),))
    return {row[0]: _task(row) for row in found.fetchall()}


def try_lock_task(connection: Connection, task_id: UUID | str) -> TaskRow | None:
    """`lock_task` without waiting, for a job that waits for no lock another transaction holds (ADR-1191): the global
    audit lock only tried first (`agent_hub.audit.chain.try_audit_lock`: `AuditHeld` while another transaction holds
    it), then the row `ROW_LOCK NOWAIT`. None for an unknown task; `psycopg.errors.LockNotAvailable` while another
    transaction holds the row. Either aborts the caller's step (the caller rolls it back and leaves the task for a later
    pass); the audit lock first keeps the one lock order (module docstring), also for a step that appends its audit rows
    later."""
    try_audit_lock(connection)
    row = connection.execute(
        f"SELECT {_COLUMNS} FROM hub.task WHERE id = %s {ROW_LOCK} NOWAIT", (UUID(str(task_id)),)
    ).fetchone()
    return None if row is None else _task(row)


def lock_tasks(
    connection: Connection, task_ids: Sequence[UUID], *, key: bool = False, audit_tried: bool = False
) -> dict[UUID, TaskRow]:
    """The tasks held `FOR NO KEY UPDATE` in one statement, locked in the order of their IDs (the lock order of a
    request that changes several tasks, `agent_hub.tasks.completion.report`), by ID, after the global audit lock
    (`lock_tasks_sent`); an unknown task is left out. `key`: `FOR UPDATE` without waiting (`KEY_ROWS`), only for a
    writer that changes a key of the tasks.

    `FOR NO KEY UPDATE`, never `FOR UPDATE` (`ROW_LOCK`): the writers of a task exclude each other all the same, but the
    lock never conflicts with the `FOR KEY SHARE` a foreign key's check takes on the row - every insert of a row that
    names the task (an event, an involvement row, a link) holds that share and then waits for the audit lock, so a
    writer that holds the audit lock and waited for the share closed a cycle (the deadlocks of 2026-12-17)."""
    return lock_tasks_sent(connection, task_ids, key=key, audit_tried=audit_tried)()


def lock_tasks_sent(
    connection: Connection, task_ids: Sequence[UUID], *, key: bool = False, audit_tried: bool = False
) -> Callable[[], dict[UUID, TaskRow]]:
    """`lock_tasks` with its statements sent now and its answer read by the returned function: first the global audit
    lock (`WAIT_AUDIT_LOCK`), then the rows - the one lock order of the module docstring, so the transaction never waits
    for the audit lock while it holds a task's row. The server runs the statements of a pipeline in the order they were
    sent, so a read sent after this one runs with the rows locked: in the pipeline of a report
    (`agent_hub.tasks.completion.report`) the locks and the reads under them cost one wait.

    `audit_tried`: the caller's transaction never waits for the audit lock - it only tries it, after the rows
    (`agent_hub.audit.chain.try_audit_lock`, the sweep of `agent_hub.autofix.wake`) - so the rows are locked without it:
    a try never waits, so it closes no cycle, and the job keeps its short hold of the audit lock (ADR-1191).

    No task: nothing is locked and nothing is sent - an empty list never takes the global audit lock (Review 1 of
    #2562), so a caller whose request changes no task never holds it for nothing."""
    if not task_ids:
        return lambda: {}
    if not audit_tried:
        wait_audit_lock(connection)
    sent = connection.execute(
        f"SELECT {_COLUMNS} FROM hub.task WHERE id = ANY(%b::uuid[]) ORDER BY id {KEY_ROWS if key else ROW_LOCK}",
        (list(task_ids),),
    )
    return lambda: {row[0]: _task(row) for row in sent.fetchall()}


def audit(
    connection: Connection,
    actor: Actor,
    action: str,
    task: TaskRow,
    now: datetime,
    *,
    detail: dict[str, Any],
    session_id: UUID | None = None,
    device_id: UUID | None = None,
    target: tuple[str, UUID] | None = None,
    on_behalf_of: UUID | None = None,
) -> None:
    """One audit row of the tasks area (metadata only; `on_behalf_of` for an agent actor, ADR-095 section 4)."""
    append_audit(
        connection,
        audit_row(
            actor,
            action,
            task,
            now,
            detail=detail,
            session_id=session_id,
            device_id=device_id,
            target=target,
            on_behalf_of=on_behalf_of,
        ),
    )


def audit_row(
    actor: Actor,
    action: str,
    task: TaskRow,
    now: datetime,
    *,
    detail: dict[str, Any],
    session_id: UUID | None = None,
    device_id: UUID | None = None,
    target: tuple[str, UUID] | None = None,
    on_behalf_of: UUID | None = None,
) -> AuditRow:
    """The row `audit` appends, for a writer that appends several rows together (`append_audits`). While a rule's run
    acts (`RULE_RUN`), a row of the changes a rule makes (`RULE_ACTIONS`) names the rule and the run in its detail
    (ADR-906 section 8): the record that the change was the rule's, and the link of a chain of rules."""
    kind, target_id = target or ("task", task.id)
    running = RULE_RUN.get()
    if running is not None and action in RULE_ACTIONS:
        detail = {**detail, "rule_id": str(running[0]), "run_id": str(running[1])}
    return AuditRow(
        at=now,
        actor_kind=actor.kind,
        actor_id=actor.id,
        action=action,
        result="ok",
        org_id=task.org_id,
        wg_id=task.wg_id,
        task_id=task.id,
        session_id=session_id,
        device_id=device_id,
        target_kind=kind,
        target_id=str(target_id),
        detail=detail,
        on_behalf_of=on_behalf_of,
    )


def _write_state(
    connection: Connection,
    task: TaskRow,
    state: str,
    reason: str | None,
    now: datetime,
    *,
    actor: Actor,
    effects: Effects,
    since: datetime | None = None,
) -> TaskRow:
    return _write_states(connection, [task], state, reason, now, actor=actor, effects=effects, since=since)[0]


def _write_states(
    connection: Connection,
    tasks: Sequence[TaskRow],
    state: str,
    reason: str | None,
    now: datetime,
    *,
    actor: Actor,
    effects: Effects,
    activity: bool = False,
    since: datetime | None = None,
) -> list[TaskRow]:
    """Write one state of several locked tasks (each once) with their transitions, in one statement each (ADR-1191),
    and record the signal `task.state` of each in their order, with `LINKS_SIGNAL` for one that closes or opens again
    (never for a change between two open states, which no link depends on). `activity` also sets their
    `last_activity_at` to `now` in the same statement (`close_tasks`): a second update of the same rows would run the
    triggers of `hub.task` (its row history) once more for every task. `since` is the `state_at` of a state that began
    before this write (`derive.TaskState.since`); the transition keeps `now`. The waits are emptied: `refresh_task`
    stores those of the new state next, and a closed task has none."""
    closed = state == CLOSED
    ids = [task.id for task in tasks]
    touched = ", last_activity_at = %s" if activity else ""
    connection.execute(
        "UPDATE hub.task SET state = %s, state_reason = %s, state_at = %s, closed_at = %s, completed_by = %s,"
        f" waits = '[]'{touched} WHERE id = ANY(%b::uuid[])",
        (
            state,
            reason,
            now if since is None else min(since, now),
            now if closed else None,
            completed_by(actor) if closed else None,
            *((now,) if activity else ()),
            ids,
        ),
    )
    connection.execute(
        "INSERT INTO hub.task_transition (task_id, seq, state, reason, at, by_id) SELECT k.id,"
        " (SELECT COALESCE(MAX(t.seq), 0) + 1 FROM hub.task_transition t WHERE t.task_id = k.id), %s, %s, %s, %s"
        " FROM unnest(%b::uuid[]) WITH ORDINALITY AS k(id, n) ORDER BY k.n",
        (state, reason, now, actor.id, ids),
    )
    opened = [] if closed else [task.id for task in tasks if task.state == CLOSED]
    if opened:
        # what a closed task shows of the earlier compaction is frozen; from now on it says what applies (ADR-5798),
        # before the caller reads the task's frame
        from agent_hub.sessions import compaction_kept  # noqa: PLC0415 - its job locks tasks with this module

        compaction_kept.keep(connection, opened)
    for task in tasks:
        effects.signal(SIGNAL, task_id=task.id, state=state)
        if (task.state == CLOSED) != closed:
            effects.signal(LINKS_SIGNAL, task_id=task.id)
    return [TaskRow(task.id, task.org_id, task.wg_id, task.owner_id, state, reason) for task in tasks]


write_state = _write_state
"""Write a task state with its transition (a captured task reopened by its status, ADR-107 section 5)."""


def _main_session(connection: Connection, task_id: UUID, row: Sequence[Any] | None) -> MainSession | None:
    """The main session of the first column of `derive.derivation_sql`."""
    if row is None:
        return None
    state, reason = row[0], row[1]
    return MainSession(
        state=state,
        state_reason=reason,
        placed=bool(row[2]),
        interrupted=bool(row[3]),
        rests=state == FAILED and reason in RESTING_FAILURES and _rests(connection, task_id, UUID(row[4])),
    )


@dataclass(frozen=True)
class Derived:
    """What a task is now: its state, the parts of it that wait or are unknown (`hub.task.waits`), and its sessions
    whose stored meaning (`hub.session.meaning`) is another one now, by ID."""

    state: TaskState
    waits: list[dict[str, Any]]
    sessions: dict[str, Meaning]


def _derived(
    connection: Connection, task: TaskRow, row: Sequence[Any], now: datetime, scheduling_reason: str | None = None
) -> Derived:
    """The derivation of `task` from the four columns of `derive.derivation_sql` and the one of `work.live_sql`. Without
    a `scheduling_reason` a task that stays `scheduling` keeps its reason."""
    main_row, sessions, operations, stop_row, live = row
    if scheduling_reason is None and task.state == SCHEDULING:
        scheduling_reason = task.state_reason
    main = _main_session(connection, task.id, main_row)
    stop = None if stop_row is None else (stop_row[0], datetime.fromisoformat(stop_row[1]))
    found = parts(
        sessions,
        operations,
        now,
        main_interrupted=main is not None and main.interrupted and main.state not in FINAL,
        stop=stop,
        stopped=None if stop_row is None else UUID(stop_row[3] or stop_row[2]),
        subagent_login=stop_row is not None and stop_row[3] is not None,
    )
    state = task_state(closed=False, parts=found, main=main, scheduling_reason=scheduling_reason, model_stop=stop)
    return Derived(state, stored(found), changed_meanings(live, found))


RESTING_FAILURES = (RESTS, "stalled")
"""Failure reasons of a main session that may only rest (`agent_hub.sessions.recovery.rests`): its agent exited after
its turn (`agent_exited`), or the hub's watchdog ended a resume that began after its turn (`stalled`,
`recovery.resume_stalled`)."""


def _rests(connection: Connection, task_id: UUID, session_id: UUID) -> bool:
    """`agent_hub.sessions.recovery.rests`, read only for a main session that failed with a reason of
    `RESTING_FAILURES`."""
    from agent_hub.sessions import recovery  # noqa: PLC0415 - recovery builds on this module

    return recovery.rests(connection, task_id, session_id)


def refresh_task(
    connection: Connection,
    task: TaskRow,
    now: datetime,
    actor: Actor,
    effects: Effects,
    *,
    scheduling_reason: str | None = None,
    reopen: bool = False,
    turns_ended: Collection[UUID] = (),
) -> TaskRow:
    """Derive and store the task state with its waits and the meaning of its sessions, touch `last_activity_at`, record
    the `task` frame (module docstring).

    `scheduling_reason` is the scheduler's reason while the main session waits for a device; without it a task that
    stays `scheduling` keeps its reason. A closed task is left alone unless `reopen` (a follow-up prompt).
    `turns_ended`: the sessions whose turn ends with the very transition this refresh follows
    (`agent_hub.sessions.transitions.record_all` alone names them here, a push to `settle_all`).
    """
    if task.state == CLOSED and not reopen:
        attention.refresh(connection, task.id, now, effects)
        return task
    row = connection.execute(_DERIVE, {"task": task.id}).fetchone()
    assert row is not None  # scalar subqueries: always one row
    derived = _derived(connection, task, row, now, scheduling_reason)
    task, meant = _store_sent(connection, task, derived, now, actor=actor, effects=effects)
    _session_frames(connection, task, meant(), effects)
    effects.org_frame(task.org_id, "task", rows.task_json(connection, task.id) or {})
    attention.refresh(connection, task.id, now, effects)
    return _booked(connection, task, now, effects, turns_ended)


def _store_sent(
    connection: Connection, task: TaskRow, derived: Derived, now: datetime, *, actor: Actor, effects: Effects
) -> tuple[TaskRow, Callable[[], dict[str, Meaning]]]:
    """Write a derivation of the locked task: its state with a transition when it changed, its waits, its last activity
    and the meaning of its sessions. The task as it is now, and the sessions whose meaning was written, whose answer
    the returned call reads: in a pipeline the writes of several tasks cost one wait."""
    found = derived.state
    # a wait, a silent device and a stop by the model provider began before this write; while the state and its reason
    # stay, the oldest one may still have ended, and the task names the time of the one that holds now
    since = None if found.since is None else min(found.since, now)
    if (found.state, found.reason) != (task.state, task.state_reason):
        task = _write_state(connection, task, found.state, found.reason, now, actor=actor, effects=effects, since=since)
    values = (now, Jsonb(derived.waits), since, task.id)
    if not derived.sessions:
        connection.execute(_KEEP, values)
        return task, dict
    written = connection.execute(_KEEP_ALL, (Jsonb(derived.sessions), list(derived.sessions), *values))
    return task, lambda: {str(row[0]): row[1] for row in written.fetchall()}


def _booked(
    connection: Connection, task: TaskRow, now: datetime, effects: Effects, turns_ended: Collection[UUID]
) -> TaskRow:
    """The last step of a derivation, after the attention record: an `idle` task rests, and its agent may have booked
    it as done in its last turn (HOT-53, `agent_hub.tasks.completion`); `turns_ended` as in `refresh_task`."""
    if task.state != IDLE:
        return task
    from agent_hub.tasks.completion import agent_done  # noqa: PLC0415 - the tasks area builds on this module

    return agent_done(connection, task, now, effects, turns_ended=turns_ended) or task


def _session_frames(
    connection: Connection,
    task: TaskRow,
    changed: dict[str, Meaning],
    effects: Effects,
    recorded: Sequence[Effects] = (),
) -> None:
    """The `session` frames of the sessions whose stored meaning changed: a frame the caller recorded before, in
    `effects` or `recorded` (a transition records it ahead of the derivation), takes the new meaning; only a session
    without one is read."""
    rest = dict(changed)
    for _audience, frame, data, _wg in [found for each in (*recorded, effects) for found in each.frames]:
        row = data.get("session") if frame == "session" else None
        if row is not None and row["session_id"] in changed:
            row["meaning"] = changed[row["session_id"]]
            rest.pop(row["session_id"], None)
    if rest:
        for data in rows.session_frames(connection, [UUID(session) for session in rest]).values():
            effects.org_frame(task.org_id, "session", data)


_KEEP = (
    "UPDATE hub.task SET last_activity_at = GREATEST(last_activity_at, %s), waits = %s,"
    " state_at = COALESCE(%s, state_at) WHERE id = %s"
)
_KEEP_ALL = (
    "WITH meant AS (UPDATE hub.session s SET meaning = k.value FROM jsonb_each(%s::jsonb) k JOIN (SELECT id"
    f" FROM hub.session WHERE id = ANY(%s::uuid[]) ORDER BY id {ROW_LOCK} SKIP LOCKED) h ON h.id = k.key::uuid"
    f" WHERE s.id = h.id RETURNING s.id, s.meaning), kept AS ({_KEEP}) SELECT id, meaning FROM meant"
)
"""What `refresh_task` keeps of a derivation, one statement: the waits of the task, and with them the meaning of the
sessions where it changed, by their primary key. A session another transaction holds is left out instead of waited for,
so the lock order stays as it is. Its row then still holds the outdated meaning, or the wait nobody derived, which keeps
its task in the comparison of the operations' job, whatever the state of the task, until the meaning is written
(`agent_hub.sessions.work.UNSETTLED_SQL`, `outdated`)."""
_DERIVE = f"SELECT {derivation_sql('%(task)s')}, {live_sql('%(task)s')}"
"""What the state of a task and the meaning of its sessions are derived from
(`agent_hub.sessions.derive.derivation_sql`, `agent_hub.sessions.work.live_sql`), in one statement however many
sessions the task has."""
_COMPARE = (
    f"SELECT {_COLUMNS}, state_at, waits, {derivation_sql('hub.task.id')}, {live_sql('hub.task.id')} FROM hub.task"
)
_SETTLE = f"{_COMPARE} WHERE id = ANY(%b::uuid[]) ORDER BY id {ROW_LOCK}"
"""The task rows `settle_all` holds, each with what its state is derived from: the lock and the read in one
statement."""


def _outdated(
    connection: Connection, row: Sequence[Any], now: datetime, at: datetime | None = None
) -> tuple[TaskRow, Derived | None]:
    """The task of a row of `_COMPARE`, with its derivation when the stored state, reason, beginning, waits or the
    meaning of a session differ from it. A closed task and a task without a main session (a captured one) are never
    outdated: a person set their state. `at`: the time the derivation compares the ends of waits with, else `now`."""
    task = _task(tuple(row[:6]))
    if task.state == CLOSED or row[8] is None:
        return task, None
    derived = _derived(connection, task, row[8:], at or now)
    return task, None if _stored(row, task, derived, now) and not derived.sessions else derived


def _stored(row: Sequence[Any], task: TaskRow, derived: Derived, now: datetime) -> bool:
    """Whether the task row of a row of `_COMPARE` already holds the state, reason, beginning and waits of `derived`;
    the meanings of the sessions stand in their own rows."""
    found = derived.state
    return (
        (found.state, found.reason) == (task.state, task.state_reason)
        and (found.since is None or row[6] == min(found.since, now))
        and bool(row[7] == derived.waits)
    )


def outdated(connection: Connection, task_ids: Sequence[UUID], now: datetime) -> dict[UUID, bool]:
    """The tasks of `task_ids` whose stored state differs from the derivation, read without a lock, in the order of
    their IDs: True where the end of a stored wait passed (`until`: no writer runs at that time) and explains the whole
    difference - the same rows give what is stored for the moment before that end -, False where a writer should have
    stored a change (`agent_hub.operations.jobs.settle_lagging`), also beside such an end."""
    found = {}
    for row in connection.execute(f"{_COMPARE} WHERE id = ANY(%b::uuid[]) ORDER BY id", (list(task_ids),)).fetchall():
        task, derived = _outdated(connection, row, now)
        if derived is not None:
            ends = [datetime.fromisoformat(wait["until"]) for wait in row[7] if wait["until"] is not None]
            passed = [end for end in ends if end <= now]
            before = min(passed) - timedelta(milliseconds=1) if passed else None  # the stored ends name milliseconds
            found[task.id] = before is not None and _outdated(connection, row, now, before)[1] is None
    return found


def settle(connection: Connection, task_id: UUID | str, now: datetime, actor: Actor, effects: Effects) -> None:
    """`settle_all` of one task."""
    settle_all(connection, [UUID(str(task_id))], now, actor, effects)


def settle_all(
    connection: Connection,
    task_ids: Sequence[UUID],
    now: datetime,
    actor: Actor,
    effects: Effects,
    *,
    touched: Collection[UUID] = (),
    recorded: Sequence[Effects] = (),
    turns_ended: Collection[UUID] = (),
) -> list[UUID]:
    """After something a task's state is derived from changed - an operation of each task began or ended, a test took
    or lost its place, a device went away -: the task state follows, then the attention record (ADR-4759). The tasks
    whose stored state, beginning or waits disagreed, or of which the meaning of a session was written, in the order of
    their IDs: what a caller that compares names as corrected (`agent_hub.operations.jobs.settle_lagging`), read under
    the lock of the rows. A task of which only the meaning of a session another transaction holds is outdated
    (`_KEEP_ALL`) is not among them: it is corrected once that meaning is written.

    The caller holds the global audit lock (a registration, a reported step and the expiry job, which tried it), so
    the task rows are taken without asking for it again, in the order of their IDs and after the operation rows, as a
    push that reports a step and then a session's wait takes them. One statement locks the rows and reads what each
    state is derived from; only a task whose stored state, beginning or waits disagree is written, as `refresh_task`
    writes it, and the records of all of them are refreshed together: a push waits a few times for all its tasks, not
    for each of them, while the whole hub waits for the audit lock (ADR-1191).

    `touched`: those of the tasks of which a session made a transition (`agent_hub.sessions.transitions.apply`,
    `later`): such a task is written in any case, since its last activity and its `task` frame follow every transition.
    `recorded`: what these transitions have to send, whose `session` frames take the new meanings. `turns_ended`: the
    sessions whose turn ended with the last of these transitions of their task (as in `refresh_task`)."""
    tasks = sorted(set(task_ids))
    if not tasks:
        return []
    found: list[tuple[TaskRow, Derived | None]] = []
    corrected: set[UUID] = set()
    for row in connection.execute(_SETTLE, (tasks,)).fetchall():
        task, derived = _outdated(connection, row, now)
        if derived is not None and not _stored(row, task, derived, now):
            corrected.add(task.id)
        if derived is None and task.id in touched and task.state != CLOSED:
            derived = _derived(connection, task, row[8:], now)
        found.append((task, derived))
    if not found:  # only unknown tasks
        return []
    with connection.pipeline():
        sent = [
            _store_sent(connection, task, derived, now, actor=actor, effects=effects)
            for task, derived in found
            if derived is not None
        ]
        frames = rows.tasks_json(connection, [task.id for task, _meant in sent]) if sent else {}
        for task, meant in sent:
            written = meant()
            if written:
                corrected.add(task.id)
            _session_frames(connection, task, written, effects, recorded)
            effects.org_frame(task.org_id, "task", frames.get(task.id, {}))
        attention.refresh_all(connection, [task.id for task, _derived_now in found], now, effects)
    for task, _meant in sent:
        _booked(connection, task, now, effects, turns_ended)
    return sorted(corrected)


def close_task(connection: Connection, task: TaskRow, now: datetime, actor: Actor, effects: Effects) -> TaskRow:
    """Close the task (user action; the caller stops its sessions; `close_tasks` of the one task)."""
    return close_tasks(connection, [task], now, actor, effects)[0]


def close_tasks(
    connection: Connection,
    tasks: Sequence[TaskRow],
    now: datetime,
    actor: Actor,
    effects: Effects,
    *,
    refresh: bool = True,
    deferred: list[Callable[[], None]] | None = None,
) -> list[TaskRow]:
    """Close several locked tasks (each once) as `close_task` closes one, each statement once for all of them
    (ADR-1191: the tasks one report of their pull requests completes, `agent_hub.tasks.completion.complete_all`); the
    caller stops their sessions. `refresh` False leaves their attention records to the caller, which refreshes them
    once after it stopped their sessions (`completion._close_all`), instead of once here and again after the stop.
    `deferred` takes the revocation of the tasks' parked orchestrators, whose read is sent here, for the caller to run
    after a read it waits for anyway, so in a pipeline that read costs no wait of its own (`completion._close_all`);
    without it the revocation runs here."""
    closed = _write_states(connection, tasks, CLOSED, None, now, actor=actor, effects=effects, activity=True)
    # a closed task ends the parked orchestrator of its ended main session as well: a reopen never takes it over
    # (ADR-940 section 7, the owner's decision of 2026-12-22)
    from agent_hub.agents import orchestrator  # noqa: PLC0415 - the agents modules import the session modules
    from agent_hub.agents.keys import key_id_of  # noqa: PLC0415 - as above

    revoked = orchestrator.drop_parked_of_tasks_sent(connection, [task.id for task in tasks], now)
    # ADR-1106: a closed task's sessions hold no booked Mac any more; the booking goes on without a holder
    from agent_hub.macbooking import store as mac_store  # noqa: PLC0415 - the booking modules read session rows

    mac_store.end_holds(connection, tasks=[task.id for task in tasks], reason=mac_store.TASK_CLOSED, at=now)

    def close_keys() -> None:
        for user, agent in revoked():
            effects.close_keys(user, [key_id_of(agent)])

    if deferred is None:
        close_keys()
    else:
        deferred.append(close_keys)
    if refresh:
        attention.refresh_all(connection, [task.id for task in tasks], now, effects)
    return closed
