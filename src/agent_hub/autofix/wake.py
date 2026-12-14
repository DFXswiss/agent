"""The wake of a task whose newest main session ended while its order waits (ADR-1088 section 6a, decision 5).

An order `ordered` (never handed, or ordered again after `lost`) of an open task whose newest main session ended
(`failed`, `stopped`; not `stopping`) starts a new main session like a person's prompt would start it, also after a
person's stop and after a failure HOT-51 would not retry: `contexts.watch._start` with the reason
`prompts.CONFLICT_FIX_REASON`, which takes over the prompts its predecessor did not deliver. At most once per pull
request and head (`hub.pr_fix.started_session_id`): when a session was started for an order of the same pull request and
head already, the order ends `blocked/wake_failed` and a person is told once, so a failing task never loops. A closed
task is never woken. The task's prompt lock and its row are only tried (`_prompt_lock`, `contexts.watch._task_free`),
never waited for; when another writer holds one of them, the next pass wakes it.
"""

from __future__ import annotations

from typing import cast

from agent_hub.sessions.derive import ENDING, STOPPING
from agent_hub.sessions.prompts import CONFLICT_FIX_REASON
from agent_hub.sessions.taskstate import TaskRow, lock_task

from . import store


def _prompt_lock(connection: store.Connection, task_id: object) -> bool:
    """The task's prompt lock (`tasks.service.PROMPT_LOCK`), tried and never waited for: a person's follow-up written at
    the same moment is received after the new session, and a wake never waits for one."""
    from agent_hub.tasks.service import PROMPT_LOCK  # noqa: PLC0415 - the tasks area imports the contexts area

    row = connection.execute("SELECT pg_try_advisory_xact_lock(%s, hashtext(%s))", (PROMPT_LOCK, str(task_id)))
    return bool(cast(tuple[bool], row.fetchone())[0])


def wake(decision: store.Decision, order: store.Order, *, online_seconds: int) -> None:
    """Wake the task of an `ordered` order whose newest main session ended (module docstring)."""
    from agent_hub.contexts import watch  # noqa: PLC0415 - the watch imports this package for its assignment

    connection = decision.connection
    newest = store.newest_session(connection, order.task_id)
    if order.state != store.ORDERED or newest is None or newest[1] not in ENDING or newest[1] == STOPPING:
        return
    started = connection.execute(
        "SELECT 1 FROM hub.pr_fix WHERE pull_id = %s AND head_sha = %s AND started_session_id IS NOT NULL",
        (order.pull_id, order.head_sha),
    ).fetchone()
    if started is not None:
        blocked = store.set_row(connection, order, state=store.BLOCKED, reason=store.WAKE_FAILED, ended_at=decision.now)
        decision.audit(blocked, store.BLOCKED)
        store.notify(decision, blocked)
        return
    if not _prompt_lock(connection, order.task_id) or not watch._task_free(connection, order.task_id, "UPDATE"):
        return  # a person's prompt or another writer holds the task: the next pass wakes it
    task = cast(TaskRow, lock_task(connection, order.task_id))
    if task.state == "closed":
        return
    watch._start(
        connection,
        task,
        now=decision.now,
        online_seconds=online_seconds,
        effects=decision.effects,
        reason=CONFLICT_FIX_REASON,
    )
    session = cast(tuple[object, str, object], store.newest_session(connection, order.task_id))
    decision.audit(store.set_row(connection, order, started_session_id=session[0]), "started")
