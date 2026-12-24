"""The next attempt after the owner connected model access (ADR-079 section 4, rule E-05).

A main session whose start finds no model access fails at once with `model_access_unavailable` (05-runner.md section
10.1): the missing precondition is detected immediately. The task's chat shows its owner a card that starts the
connection of the Claude subscription. Once the owner stores a model credential (`claude_subscription` or
`anthropic_api_key`, `PUT /v1/me/credentials/{kind}`), the hub creates the next attempt of every open task of that
owner whose newest main session failed for this reason with prompts pending: a new main session whose first
transition `requested` carries `model_access_unavailable` and takes over the undelivered prompts
(`agent_hub.sessions.prompts`), exactly as the attempt after a refusal for lack of capacity (`agent_hub.sessions.retry`,
whose rules decide: newest main session of an open task, not stopped by the user, prompts pending). The task continues
by itself; nobody repeats the instruction.

- `after_credential(connection, owner, now, effects)` runs in the transaction that stores the credential (the
  credential row is no lock of the tasks area; the tasks are locked one by one, oldest failure first). It creates each
  attempt waiting, its task `scheduling` without a reason, and leaves its placement to the scheduler's worker right
  after the answer (`agent_hub.scheduler.core.after_answer`, ADR-2431): the worker places it by the rule of every
  waiting session (`agent_hub.scheduler.reschedule`), so the request makes no placement however many tasks it
  continues. It reads and locks at most `IN_REQUEST` tasks, so the request's cost does not grow with the owner's
  failed tasks. When a further task waits, it marks the write in its own transaction (`hub.model_retry_due`, hub
  migration `20261224160512_model_retry_due`: the owner, the write's time) and signals `core.RETRY_SIGNAL`; the
  worker creates the rest right after the answer (`continue_later`, one task per transaction, the same rules; a task
  whose attempt fails is logged and passed over), at most `RETRY_BATCH` tasks per pass from the mark's cursor and the
  owner queued again while more remain. A write that leaves nothing marks an open row of the owner done.
- `catch_up(context)`, run by the job `scheduler.reschedule` every 15 s, makes that rest durable: the worker's queue
  lives in memory, so a hub process that ends before it ran, or a task that failed there, would leave the task
  `failed`. The job reads at most `CATCH_UP_BATCH` open marks and continues each owner as the worker does. Only a
  credential write that left tasks writes a mark: a key rotation, an org-owned subscription moving to a user or the
  re-seal of an org's key moves the credential's `updated_at` but writes none, so none of them starts an attempt.
- The worker and the job mark a row done once no task remains after its cursor, no pass of it raised and no write
  came during their pass (`writes`); the row is never deleted (KONZEPT E-66).
- All take the advisory lock of the owner (`lock_owner`) before any task lock, so a credential written in the same
  moment as the failure is seen by one of them.
- `planned(connection, task, session_id, now)` runs in the transaction that stores the failure: a model credential
  stored after the failed session was created (it arrived while the start ran) gets its attempt at once; otherwise
  the next credential write creates it. So every stored credential leads to at most one attempt per task: an attempt
  that fails again for the same reason (the device could not open the credential yet) waits for the next write.
"""

from __future__ import annotations

import logging
from datetime import datetime
from typing import Any, cast
from uuid import UUID

import psycopg

from agent_hub.db.pool import transaction
from agent_hub.scheduler.core import RETRY_SIGNAL
from agent_hub.sessions import prompts, retry
from agent_hub.sessions.effects import Effects
from agent_hub.sessions.taskstate import TaskRow, lock_task

Connection = psycopg.Connection[Any]
LOG = logging.getLogger("agent_hub.sessions.model_retry")
REASON = prompts.MODEL_RETRY_REASON
MODEL_KINDS = ("claude_subscription", "anthropic_api_key")
"""Credential kinds that give a session model access (05-runner.md section 10.1)."""

_FAILED = (
    " FROM hub.task t CROSS JOIN LATERAL (SELECT id, state, state_reason, created_at FROM hub.session"
    " WHERE task_id = t.id AND depth = 0 ORDER BY created_at DESC, id DESC LIMIT 1) s"
    " WHERE t.owner_id = %s AND t.state = 'failed' AND t.state_reason = 'model_access_unavailable'"
    " AND s.state = 'failed' AND s.state_reason = 'model_access_unavailable'"
)
FAILED_SQL = "SELECT t.id, s.id" + _FAILED + " ORDER BY t.state_at, t.id LIMIT %s"
"""The owner's tasks whose newest main session failed for want of model access, oldest failure first, at most the
limit: the credential write reads `IN_REQUEST + 1` of them. It names the state and the reason as constants, so even a
prepared statement's generic plan takes them in order from the partial index `task_model_access_failed` (hub migration
`20261224160513_task_model_access_failed`) and stops at the limit, whatever the owner's other tasks."""
DUE_SQL = (
    "SELECT t.id, s.id, t.state_at, s.created_at" + _FAILED + " AND (t.state_at, t.id) >"
    " ((SELECT m.after_at FROM hub.model_retry_due m WHERE m.owner_id = %s),"
    " (SELECT m.after_id FROM hub.model_retry_due m WHERE m.owner_id = %s)) ORDER BY t.state_at, t.id LIMIT %s"
)
"""The owner's tasks waiting for model access after the cursor of the owner's mark (`after_at`, `after_id`: the last
task a pass of the mark handled; the start until then), oldest failure first, at most the limit (`RETRY_BATCH + 1`),
from the same index: the cursor is read by the statement itself (its start, `-infinity`, is no Python time) and the
row comparison is the index's own order, so the read starts at the cursor and stops at the limit, however many tasks of
the owner wait or were refused before it. Each row names its newest main session's creation time: a session created
after the marked write (`written_at`) is an attempt that failed again for the same reason and waits for the next write;
the pass passes over it (`continue_later`) instead of the read filtering it, so no read goes through more rows than
its limit."""


OWNER_LOCK = 742180110
"""Namespace of the advisory lock per owner (next to the hub's locks 742180100-742180102)."""


def lock_owner(connection: Connection, owner: UUID) -> None:
    """Serialise a credential write and a model-access failure of one owner (taken before any task lock), so that one
    of the two always sees the other committed: no attempt is lost when both happen at the same moment."""
    connection.execute(
        "SELECT pg_catalog.pg_advisory_xact_lock(%s, pg_catalog.hashtext(%s::text))", (OWNER_LOCK, str(owner))
    )


def _credential_after(connection: Connection, owner: UUID, after: datetime) -> bool:
    found = connection.execute(
        "SELECT 1 FROM hub.credential WHERE owner_id = %s AND kind = ANY(%s) AND updated_at > %s",
        (owner, list(MODEL_KINDS), after),
    ).fetchone()
    return found is not None


def planned(connection: Connection, task: TaskRow, session_id: UUID, now: datetime) -> retry.Attempt | None:
    """The attempt (its creation time and the author of the first prompt it takes over) after `session_id` of the
    locked task failed for want of model access, None when no model credential arrived after the session was created
    or the capacity rules give none."""
    created = cast(
        tuple[datetime],
        connection.execute("SELECT created_at FROM hub.session WHERE id = %s", (session_id,)).fetchone(),
    )[0]
    if not _credential_after(connection, task.owner_id, created):
        return None
    return retry.planned(connection, task, session_id, now)


IN_REQUEST = 5
"""The most tasks the credential write itself reads, locks and continues (`after_credential`, ADR-2431): each attempt,
its session, first transition, audit and the routing of its prompts, is created in the request, so the write's cost
grew with the owner's failed tasks even with every placement after the answer; the write marks the rest
(`hub.model_retry_due`), signals it (`core.RETRY_SIGNAL`) and the scheduler's worker creates them right after the
answer (`continue_later`)."""

MARK_SQL = (
    "INSERT INTO hub.model_retry_due (owner_id, written_at) VALUES (%s, %s) ON CONFLICT (owner_id) DO UPDATE"
    " SET written_at = GREATEST(hub.model_retry_due.written_at, EXCLUDED.written_at), done_at = NULL,"
    " writes = hub.model_retry_due.writes + 1, after_at = DEFAULT, after_id = DEFAULT, raised = DEFAULT"
)
"""The mark of a credential write that left tasks (`after_credential`): the newest write's time, open, one more
write, its cursor at the start and nothing raised."""
DONE_SQL = "UPDATE hub.model_retry_due SET done_at = %s WHERE owner_id = %s AND done_at IS NULL"
"""A credential write that left nothing continued every task an open mark of its owner named."""
OPEN_SQL = "SELECT written_at, writes FROM hub.model_retry_due WHERE owner_id = %s AND done_at IS NULL"
ADVANCE_SQL = (
    "UPDATE hub.model_retry_due SET after_at = %s, after_id = %s, raised = raised OR %s"
    " WHERE owner_id = %s AND done_at IS NULL AND writes = %s"
)
"""A pass handled `RETRY_BATCH` tasks and more remain: the cursor moves past the last one, and a task whose attempt
raised keeps the mark open; nothing changes when a write came during the pass (it reset the cursor itself)."""
DRAINED_SQL = (
    "UPDATE hub.model_retry_due SET done_at = CASE WHEN raised OR %s THEN NULL ELSE %s END, after_at = DEFAULT,"
    " after_id = DEFAULT, raised = DEFAULT WHERE owner_id = %s AND done_at IS NULL AND writes = %s"
)
"""A pass found no task after its cursor, and no write came during it: the mark is done when no pass of it raised;
otherwise it stays open with its cursor at the start, so the job's next pass continues the tasks that raised."""
RETRY_BATCH = 20
"""The most tasks one pass of the worker or the job continues for an owner (`continue_later`), as `CATCH_UP_BATCH` and
`agent_hub.sessions.jobs.BATCH`: a pass reads at most `RETRY_BATCH + 1` of the owner's due tasks from the mark's
cursor, so neither its read nor its statements grow with the owner's due or refused tasks, and the scheduler's one
thread runs the placements and other work queued meanwhile before the owner's next pass."""


def _continue(connection: Connection, owner: UUID, now: datetime, effects: Effects, bound: int) -> tuple[int, bool]:
    """Read and lock at most `bound` of the owner's tasks waiting for model access, oldest failure first, and create
    their attempts; their number and whether a further task waits."""
    lock_owner(connection, owner)
    started = 0
    found = connection.execute(FAILED_SQL, (owner, bound + 1)).fetchall()
    for task_id, session_id in found[:bound]:
        task = cast(TaskRow, lock_task(connection, task_id))
        due = retry.planned(connection, task, session_id, now)
        if due is None:
            continue
        # ADR-2431: created waiting and placed by the scheduler's worker right after the answer, so a write that
        # continues many tasks makes no placement inside its request (20 attempts took about 250 ms there, #2397)
        retry.start(connection, task, due, effects, REASON, later=True)
        started += 1
    return started, len(found) > bound


def after_credential(connection: Connection, owner: UUID, kind: str, now: datetime, effects: Effects) -> int:
    """Create the attempts of the owner's tasks waiting for model access after it stored `kind`, of at most
    `IN_REQUEST` tasks; when a further task waits, mark the write (`hub.model_retry_due`) in this transaction and leave
    the rest to the scheduler's worker right after the answer (`core.RETRY_SIGNAL`, `continue_later`), otherwise mark
    an open row of the owner done. The number created here."""
    if kind not in MODEL_KINDS:
        return 0
    started, more = _continue(connection, owner, now, effects, IN_REQUEST)
    if more:
        connection.execute(MARK_SQL, (owner, now))
        effects.signal(RETRY_SIGNAL, owner_id=owner)
    else:
        connection.execute(DONE_SQL, (now, owner))
    return started


def _attempt(context: Any, owner: UUID, task_id: UUID, session_id: UUID) -> int | None:
    """The attempt after `session_id` of the task in a transaction of its own under the owner's lock, then the task's
    lock, by the rules of `retry.planned` (still the task's newest main session, not stopped by a person, prompts
    pending), so a task another path continued meanwhile gets none; its effects go out after the commit (its
    `core.WAITING_SIGNAL` queues the placement). 1 when it was created, 0 when the rules refuse it; a failure is logged
    and gives None, so one task never stops the others (ADR-2431)."""
    effects = Effects()
    try:
        with transaction(context.pool) as connection:
            lock_owner(connection, owner)
            task = cast(TaskRow, lock_task(connection, task_id))
            due = retry.planned(connection, task, session_id, context.clock())
            if due is not None:
                retry.start(connection, task, due, effects, REASON, later=True)
        effects.flush()
    except Exception:
        LOG.error("model_retry_failed owner_id=%s task_id=%s", owner, task_id, exc_info=True)
        return None
    return int(due is not None)


def continue_later(context: Any, owner: UUID) -> int:
    """One bounded pass over the attempts a credential write left for after its answer (`after_credential`): when the
    owner's mark is open, at most `RETRY_BATCH` of the owner's tasks waiting for model access after the mark's cursor
    (`DUE_SQL`), each whose newest main session failed before the marked write continued in a transaction of its own
    (`_attempt`), so no transaction holds the tasks of many attempts and a task whose attempt fails is logged and passed
    over. Under the owner's lock, and only while no write came meanwhile (`writes`): when more remain, the cursor moves
    past the last task read and the owner is signalled again (`core.RETRY_SIGNAL`), so the scheduler's worker runs the
    next pass after the work queued meanwhile; otherwise the mark is done unless a pass of it raised, which leaves it
    open from the start for the job's `catch_up`, as does a hub process that ended before this ran. The number
    created."""
    with transaction(context.pool) as connection:
        mark = connection.execute(OPEN_SQL, (owner,)).fetchone()
        found = [] if mark is None else connection.execute(DUE_SQL, (owner, owner, owner, RETRY_BATCH + 1)).fetchall()
    if mark is None:
        return 0
    written, writes = mark
    batch = found[:RETRY_BATCH]
    # an attempt created after the marked write that failed again waits for the next write (module docstring)
    results = [_attempt(context, owner, task, session) for task, session, _at, created in batch if created < written]
    raised = None in results
    more = len(found) > RETRY_BATCH
    with transaction(context.pool) as connection:
        lock_owner(connection, owner)
        if more:
            last, _session, last_at, _created = batch[-1]
            connection.execute(ADVANCE_SQL, (last_at, last, raised, owner, writes))
        else:
            connection.execute(DRAINED_SQL, (raised, context.clock(), owner, writes))
    if more:
        effects = Effects()
        effects.signal(RETRY_SIGNAL, owner_id=owner)
        effects.flush()
    return sum(result or 0 for result in results)


CATCH_UP_BATCH = 20
"""The most open marks one pass of `catch_up` reads, so its read is bounded by the batch, not by the history."""
CATCH_UP_SQL = (
    "SELECT owner_id FROM hub.model_retry_due WHERE done_at IS NULL AND owner_id > %s ORDER BY owner_id LIMIT %s"
)
"""The next open marks after the cursor (`catch_up`), from the partial index `model_retry_due_open` (hub migration
`20261224160512_model_retry_due`): done marks are not in it, so the read does not grow with the platform's history."""
_FIRST = UUID(int=0)


class _Cursor:
    """The last owner of the newest full pass of `catch_up` in this process."""

    last: UUID = _FIRST


def catch_up(context: Any) -> int:
    """The attempts no path created (ADR-2431): a credential write leaves the tasks beyond `IN_REQUEST` to the
    scheduler's worker (`continue_later`), which holds them only in memory - a hub process that ends before it ran (a
    release), or a task whose attempt failed there, leaves its task `failed`. The write's mark (`hub.model_retry_due`)
    keeps them: each pass reads at most `CATCH_UP_BATCH` open marks after the cursor, in the order of their owners (the
    cursor lives in the process; after the last mark it begins again, as `sessions.jobs.route_starts_pass`), so an
    owner whose task keeps failing never keeps the others waiting, and runs one pass of each owner as the worker does
    (`continue_later`: at most `RETRY_BATCH` tasks from the mark's cursor; while more remain it queues the owner on the
    worker, and the job's next run continues it as well). Nothing else starts an attempt here: a credential whose
    `updated_at` moved without a write that left tasks (a key rotation, an org-owned subscription moving to a user, the
    re-seal of an org's key) wrote no mark. Run by the job `scheduler.reschedule` every 15 s. The number created."""
    with transaction(context.pool) as connection:
        found = connection.execute(CATCH_UP_SQL, (_Cursor.last, CATCH_UP_BATCH)).fetchall()
    _Cursor.last = UUID(str(found[-1][0])) if len(found) == CATCH_UP_BATCH else _FIRST
    return sum(continue_later(context, UUID(str(owner))) for (owner,) in found)
