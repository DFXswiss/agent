"""The wake of a task whose newest main session ended while its order waits (ADR-1088 section 6a, decision 5).

An order `ordered` (never handed, or ordered again after `lost`) of an open task whose newest main session ended
(`failed`, `stopped`; not `stopping`) starts a new main session like a person's prompt would start it, also after a
person's stop and after a failure HOT-51 would not retry: `contexts.watch._start` with the reason
`prompts.CONFLICT_FIX_REASON`, which takes over the prompts its predecessor did not deliver. At most once per pull
request and head (`hub.pr_fix.started_session_id`): when a session was started for an order of the same pull request and
head already, the order ends `blocked/wake_failed` and a person is told once, so a failing task never loops. A closed
task is never woken. An order of a pull request no longer in effect (the setting `off`, or the feature off;
`store.in_effect`) is not woken: it ends `outdated` (section 7), also when a device reports a handed one `lost` after
`off`. The task's prompt lock and its row are only tried (`_prompt_lock`, `contexts.watch._task_free`),
never waited for; when another writer holds one of them, the next pass wakes it. The sweep (`detect.sweep_pass`) is the
only caller: a device's `lost` re-opens the order and the next pass wakes the task (ADR-1191 section 4). The sweep
decides the new session's placement before it takes the task's row (`watch.placement`, Review 1 of #2562), so it holds
no task row while the placement reads. The placement counts the devices' work under the global audit lock
(`load.decide` -> `scheduler.occupancy.counts`, whose `LOCK` is the audit lock and which waits for it), and the sweep
holds the pull request's rows (`detect._held`), so the sweep tries the audit lock right before the placement
(`audit.chain.try_audit_lock`) and gives the step up when another transaction holds it (`AuditHeld`): it never waits
for it, and holds it from there to its commit.
"""

from __future__ import annotations

from typing import cast

from agent_hub.audit import chain
from agent_hub.sessions.derive import ENDING, STOPPING
from agent_hub.sessions.prompts import CONFLICT_FIX_REASON
from agent_hub.sessions.taskstate import TaskRow, lock_task, read_task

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
    if order.state == store.ORDERED and not store.in_effect(connection, decision.switches, order.pull_id):
        # switched off (or the feature is off): the order ends instead of waking a session (ADR-1088 section 7)
        store.end(decision, [order], (store.ORDERED,), store.OUTDATED)
        return
    newest = store.newest_session(connection, order.task)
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
    decided, before = None, None
    if decision.try_lock:
        # the sweep decides the placement before it takes the task's row, so it holds no row while the placement reads
        # (Review 1 of #2562); the row is taken right after and the decision kept only for the same workgroup and owner
        before = read_task(connection, order.task)
        if before is None or before.state == "closed":
            return
        # the placement counts under the global audit lock (`scheduler.occupancy.counts`, which waits for it): the sweep
        # holds the pull request's rows, so it tries the lock first and gives the step up when another transaction
        # holds it (`audit.chain.AuditHeld`); the placement then takes it again without waiting
        chain.try_audit_lock(connection)
        decided = watch.placement(connection, before, decision.now, online_seconds)
    else:
        # a step that waits for the audit lock takes it before the task's row (`sessions.taskstate`, module docstring)
        connection.execute(chain.WAIT_AUDIT_LOCK, (chain.AUDIT_LOCK,))
    if not _prompt_lock(connection, order.task) or not watch._task_free(
        connection, order.task, write=True, audit_tried=decision.try_lock
    ):
        return  # a person's prompt or another writer holds the task: the next pass wakes it
    # the sweep holds the audit lock it tried above: a try never waits, and the task's row is only tried as well
    # (`_task_free`), so the rows it holds close no cycle
    task = cast(TaskRow, lock_task(connection, order.task, audit_tried=decision.try_lock))
    # closed meanwhile, or moved or handed over since the placement was decided: the next pass decides it again
    moved = before is not None and (task.wg_id, task.owner_id) != (before.wg_id, before.owner_id)
    if task.state == "closed" or moved:
        return
    watch._start(
        connection,
        task,
        now=decision.now,
        online_seconds=online_seconds,
        effects=decision.effects,
        reason=CONFLICT_FIX_REASON,
        # the session's own audit rows are appended as it is created: the sweep holds the audit lock it tried before the
        # placement, so this try takes it again at once
        placed=(lambda: chain.try_audit_lock(connection)) if decision.try_lock else None,
        decided=decided,
    )
    session = cast(tuple[object, str, object], store.newest_session(connection, order.task))
    decision.audit(store.set_row(connection, order, started_session_id=session[0]), "started")
