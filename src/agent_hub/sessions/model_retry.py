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
  continues. It creates at most `IN_REQUEST` attempts; for a further task it signals `core.RETRY_SIGNAL`, and the
  worker creates the rest right after the answer (`continue_later`, one task per transaction, the same rules; a task
  whose attempt fails is logged and passed over).
- `catch_up(context)`, run by the job `scheduler.reschedule` every 15 s, makes that rest durable: the worker's queue
  lives in memory, so a hub process that ends before it ran, or a task that failed there, would leave the task
  `failed`. The job creates the attempt of every task whose newest main session failed for want of model access before
  the owner's model credential was stored (the credential's `updated_at` is the durable mark, the rule of `planned`),
  at most `CATCH_UP_BATCH` per pass, by the same rules and locks.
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
    "SELECT t.id, s.id FROM hub.task t CROSS JOIN LATERAL (SELECT id, state, state_reason, created_at FROM hub.session"
    " WHERE task_id = t.id AND depth = 0 ORDER BY created_at DESC, id DESC LIMIT 1) s"
    " WHERE t.owner_id = %s AND t.state = 'failed' AND s.state = 'failed' AND s.state_reason = %s"
    " ORDER BY s.created_at, t.id"
)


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
"""The most attempts the credential write itself creates (`after_credential`, ADR-2431): each one, its session, first
transition, audit and the routing of its prompts, took about 5.5 ms on a 1-core work VM, so 20 took about 120 ms even
with every placement after the answer; the write signals the rest (`core.RETRY_SIGNAL`) and the scheduler's worker
creates them right after the answer (`continue_later`)."""


def _continue(connection: Connection, owner: UUID, now: datetime, effects: Effects, bound: int) -> tuple[int, bool]:
    """Create at most `bound` attempts of the owner's tasks waiting for model access, oldest failure first; their
    number and whether a further task waits for one."""
    lock_owner(connection, owner)
    started = 0
    for task_id, session_id in connection.execute(_FAILED, (owner, REASON)).fetchall():
        if started >= bound:
            return started, True
        task = cast(TaskRow, lock_task(connection, task_id))
        due = retry.planned(connection, task, session_id, now)
        if due is None:
            continue
        # ADR-2431: created waiting and placed by the scheduler's worker right after the answer, so a write that
        # continues many tasks makes no placement inside its request (20 attempts took about 250 ms there)
        retry.start(connection, task, due, effects, REASON, later=True)
        started += 1
    return started, False


def after_credential(connection: Connection, owner: UUID, kind: str, now: datetime, effects: Effects) -> int:
    """Create the attempts of the owner's tasks waiting for model access after it stored `kind`, at most `IN_REQUEST`
    of them; the rest by the scheduler's worker right after the answer (`core.RETRY_SIGNAL`, `continue_later`). The
    number created here."""
    if kind not in MODEL_KINDS:
        return 0
    started, more = _continue(connection, owner, now, effects, IN_REQUEST)
    if more:
        effects.signal(RETRY_SIGNAL, owner_id=owner)
    return started


def _attempt(context: Any, owner: UUID, task_id: UUID, session_id: UUID) -> int:
    """The attempt after `session_id` of the task in a transaction of its own under the owner's lock, then the task's
    lock, by the rules of `retry.planned` (still the task's newest main session, not stopped by a person, prompts
    pending), so a task another path continued meanwhile gets none; its effects go out after the commit (its
    `core.WAITING_SIGNAL` queues the placement). 1 when it was created; a failure is logged and gives 0, so one task
    never stops the others (ADR-2431)."""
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
        return 0
    return int(due is not None)


def continue_later(context: Any, owner: UUID) -> int:
    """The attempts a credential write left for the scheduler's worker (`after_credential`): the owner's tasks waiting
    for model access, read once, each continued in a transaction of its own (`_attempt`), so no transaction holds the
    tasks of many attempts and a task whose attempt fails is logged and passed over. Their number. What a process that
    ended before this ran left undone the job's `catch_up` creates."""
    with transaction(context.pool) as connection:
        found = connection.execute(_FAILED, (owner, REASON)).fetchall()
    return sum(_attempt(context, owner, task_id, session_id) for task_id, session_id in found)


CATCH_UP_BATCH = 20
"""The most tasks one pass of `catch_up` reads and continues."""
CATCH_UP_SQL = (
    "SELECT s.task_id, s.id, t.owner_id FROM hub.session s JOIN hub.task t ON t.id = s.task_id"
    " WHERE s.depth = 0 AND s.state = 'failed' AND s.state_reason = 'model_access_unavailable' AND s.task_id > %s"
    " AND t.state = 'failed'"
    " AND NOT EXISTS (SELECT 1 FROM hub.session n WHERE n.task_id = s.task_id AND n.depth = 0"
    " AND (n.created_at, n.id) > (s.created_at, s.id))"
    " AND EXISTS (SELECT 1 FROM hub.credential c WHERE c.owner_id = t.owner_id"
    " AND c.kind IN ('claude_subscription', 'anthropic_api_key') AND c.updated_at > s.created_at)"
    " ORDER BY s.task_id LIMIT %s"
)
"""The next tasks after the cursor whose newest main session failed for want of model access before the owner stored
a model credential, so an attempt is due (`catch_up`). It names the state, the reason and the depth as constants, so
even a prepared statement's generic plan reads the partial index `session_model_access_failed` (hub migration
`20261224090002_session_model_access_failed`) and none of the other sessions; the newer main session and the
credential are probes of `session_task` and `credential_owner_kinds`."""
_FIRST = UUID(int=0)


class _Cursor:
    """The last task of the newest full pass of `catch_up` in this process."""

    last: UUID = _FIRST


def catch_up(context: Any) -> int:
    """The attempts no path created (ADR-2431): a credential write leaves those beyond `IN_REQUEST` to the scheduler's
    worker (`continue_later`), which holds them only in memory - a hub process that ends before it ran (a release), or
    a task whose attempt failed there, leaves its task `failed`. The durable mark is the data itself: a task whose
    newest main session failed `model_access_unavailable` while its owner holds a model credential stored after that
    session was created is due, by the rule of `planned` (a credential stored after the session's creation) - an
    attempt that failed again for the same reason was created after the credential and waits for the next write, as
    before. Each pass reads at most `CATCH_UP_BATCH` such tasks after the cursor, in the order of their IDs (the cursor
    lives in the process; after the last task it begins again, as `sessions.jobs.route_starts_pass`), so a task whose
    attempt the rules refuse (no prompt pending, stopped by a person) never keeps the others waiting, and continues
    each one as `continue_later` does (`_attempt`). Run by the job `scheduler.reschedule` every 15 s. Their number."""
    with transaction(context.pool) as connection:
        found = connection.execute(CATCH_UP_SQL, (_Cursor.last, CATCH_UP_BATCH)).fetchall()
    _Cursor.last = UUID(str(found[-1][0])) if len(found) == CATCH_UP_BATCH else _FIRST
    return sum(_attempt(context, UUID(str(owner)), task_id, session_id) for task_id, session_id, owner in found)
