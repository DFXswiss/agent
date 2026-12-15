"""New instructions to a device whose runner is below the minimum runner version (KONZEPT E-88, ADR-1299 section 3).

A prompt and an instruction of `subagent.instruct` are work the hub gives (the owner's rule: „keine Aufträge“). For new
instructions the hub treats an online device below the minimum exactly like an offline one, and continues its work the
way a device failure does (ADR-087, `agent_hub.failover.sweep`), never with the moves of ADR-631, which an older runner
does not speak:

- **Not delivered there.** The device state of such a device lists no pending prompt of a session that has started
  (`agent_hub.sessions.device_state`, `withheld`) and no open instruction of a child placed apart from its parent;
  a follow-up prompt to such a main session sends no hint and tells its author that it waits for a device
  (`agent_hub.tasks.service.add_prompt`). A start the hub handed before (still in a start-up state) keeps its first
  instruction: work that was handed is not withdrawn.
- **Moved like a failed device** (`sweep`, after the device-failure sweep of the same job, every 15 s; the due tasks
  are found in one statement without a lock, `DUE`, and only they take the audit lock): each task with a
  session on such a device that rests (`idle`, `suspended`) and holds a pending prompt or an open instruction, while
  none of the task's sessions there is doing something (`QUIET`; running work is never ended, the task is taken once
  it rests). Its main session there: every session of the task on that device ends `stopped` with `device_failed`,
  their operations end, and the successor takes the pending prompts from the newest checkpoint
  (`agent_hub.sessions.failover.successor`) - placed by the scheduler on a device that meets the minimum, or, without
  one, waiting with the scheduler's reason, `device_outdated` when every online device is below the minimum, until the
  rescheduling places it (`agent_hub.scheduler.reschedule`). A child there whose main session runs elsewhere ends like
  a child on a failed device (`end_all`): the main session may ask for a new subagent.
- Every device whose sessions ended gets the hint `reconcile`, so its runner stops them.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any
from uuid import UUID

import psycopg

from agent_hub.audit.chain import AUDIT_LOCK
from agent_hub.db.pool import transaction
from agent_hub.device import runner_version
from agent_hub.failover import sweep as failed
from agent_hub.operations import remote
from agent_hub.scheduler import load
from agent_hub.scheduler.core import DEVICE_OUTDATED, Decision, NoPlacement, choose
from agent_hub.sessions import failover, prompts
from agent_hub.sessions.derive import IDLE, SUSPENDED
from agent_hub.sessions.effects import Effects
from agent_hub.sessions.taskstate import HUB, TaskRow, refresh_task

Connection = psycopg.Connection[Any]
QUIET = frozenset({IDLE, SUSPENDED})
"""Session states in which a session does nothing: only then are a task's sessions on such a device ended."""


def devices(
    connection: Connection, now: datetime, online_seconds: int, *, lock: bool = False
) -> dict[str, failed.Failed]:
    """The online active devices whose runner is below the minimum runner version, by ID (as a failed device of the
    device-failure sweep, `offline_since` the hub's time); `lock` holds their rows `FOR UPDATE SKIP LOCKED`, so a
    device that is connecting - its runner may just have been updated - is not taken in this transaction."""
    found = connection.execute(
        "SELECT d.id, d.kind, d.owner_org FROM hub.device d JOIN hub.device_presence p ON p.device_id = d.id"
        " WHERE d.state = 'active' AND p.disconnected_at IS NULL AND p.last_heartbeat_at > %s"
        f" AND NOT {runner_version.meets_sql('d')}" + (" ORDER BY d.id FOR UPDATE OF d SKIP LOCKED" if lock else ""),
        (load.online_after(now, online_seconds),),
    ).fetchall()
    return {
        str(row[0]): failed.Failed(str(row[0]), row[1], None if row[2] is None else str(row[2]), now) for row in found
    }


def _pending(connection: Connection, task_id: UUID, sessions: list[failed.Live]) -> bool:
    """One of the task's `sessions` holds a pending prompt (a main session) or an open instruction (a child placed
    apart from its parent)."""
    routed = prompts.routing(connection, [task_id])
    if any(item.depth == 0 and routed[str(item.id)].pending for item in sessions if str(item.id) in routed):
        return True
    placed = remote.placed(connection, [str(item.id) for item in sessions if item.depth > 0])
    return any(placed.values())


def decision(
    connection: Connection, task: TaskRow, source: failed.Failed, now: datetime, online_seconds: int
) -> Decision:
    """Where the successor of the task's main session goes: the scheduler's decision among the task's candidates
    without the old device (`load.elsewhere`, which judges the other devices below the minimum not eligible); without
    any candidate `device_outdated`, or the program's reason for a task pinned to a program no other device runs."""
    found = load.elsewhere(
        connection,
        task.wg_id,
        load.Source(source.device_id, source.kind, source.owner_org),
        now,
        task_id=task.id,
        owner=task.owner_id,
        online_seconds=online_seconds,
        model=load.task_model(connection, task.id),
    )
    if not found.candidates:
        return NoPlacement(DEVICE_OUTDATED) if found.runtime is None else load.no_runtime(found.runtime)
    return choose(found.candidates, now=now, preferred=found.preferred)


def handle(connection: Connection, task_id: UUID, now: datetime, online_seconds: int, effects: Effects) -> bool:
    """One task with sessions on devices below the minimum (module docstring); whether its sessions there ended."""
    connection.execute("SELECT pg_advisory_xact_lock(%s)", (AUDIT_LOCK,))
    task = failed._task(connection, task_id)
    if task is None:
        return False
    old = devices(connection, now, online_seconds, lock=True)
    live = failed._live(connection, task_id) or []
    newest = failed._newest_main(connection, task_id)
    ended: list[failed.Live] = []
    derived = False
    for device_id in sorted({str(item.device_id) for item in live if str(item.device_id) in old}):
        there = [item for item in live if str(item.device_id) == device_id]
        if any(item.state not in QUIET for item in there) or not _pending(connection, task.id, there):
            continue
        main = next((item for item in there if item.id == newest), None)
        if task.state == "closed" or main is None:
            failed.end_all(connection, task, there, now, effects)
        else:
            placement = decision(connection, task, old[device_id], now, online_seconds)
            for session in there:
                failed.end(connection, task, session, now, effects)
            failed.end_operations(connection, [session.id for session in there], now, effects)
            found = failover.successor(
                connection,
                task,
                main.id,
                was=main.state,
                triggered_by=main.triggered_by,
                decision=placement,
                now=now,
                effects=effects,
            )
            prompts.carry_over(connection, task, main.id, now, effects, by_device=False, create=found is None)
            # the successor's placement derived the task with the scheduler's reason (`lifecycle.place`)
            derived = found is not None
        ended.extend(there)
        effects.hint(device_id, failed.RECONCILE_HINT, {})
    if ended and not derived:
        refresh_task(connection, task, now, HUB, effects)
    return bool(ended)


DUE = (
    "SELECT DISTINCT s.task_id FROM hub.session s WHERE s.device_id = ANY(%(old)s::uuid[])"
    " AND s.state IN ('idle', 'suspended') AND ((s.depth = 0 AND EXISTS (SELECT 1 FROM hub.event e"
    " WHERE e.task_id = s.task_id AND e.kind = 'prompt' AND e.received_at > COALESCE((SELECT max(t.received_at)"
    " FROM hub.session_transition t WHERE t.session_id = s.id AND t.state = 'working'), '-infinity'::timestamptz)))"
    " OR (s.depth > 0 AND EXISTS (SELECT 1 FROM hub.child_prompt r JOIN hub.operation o ON o.id = r.operation_id"
    f" WHERE r.session_id = s.id AND {remote.OPEN_SQL} AND o.type <> %(stop)s AND o.state IN {remote.LIVE_SQL})))"
    " ORDER BY s.task_id"
)
"""The tasks that may be due, in one statement without a lock (`sweep`): a resting session on such a device whose
task has a prompt received after the session's last `working` (a main session), or that holds an open instruction
(a child placed apart from its parent). A superset of the due tasks - a withdrawn prompt still counts here -, so
`handle` decides each under the audit lock with the exact routing (`_pending`); every other task takes no lock."""


def sweep(context: Any) -> int:
    """One pass (module docstring); the number of tasks whose sessions on such a device ended. The due tasks are read
    in one statement (`DUE`); only those take the audit lock."""
    online = context.config.device_online_seconds
    with transaction(context.pool) as connection:
        now = context.clock()
        old = devices(connection, now, online)
        if not old:
            return 0
        found = connection.execute(DUE, {"old": sorted(old), "stop": remote.STOP}).fetchall()
        affected = [UUID(str(row[0])) for row in found]
    moved = 0
    for task_id in affected:
        effects = Effects()
        with transaction(context.pool) as connection:
            moved += handle(connection, task_id, context.clock(), online, effects)
        effects.flush()
    return moved
