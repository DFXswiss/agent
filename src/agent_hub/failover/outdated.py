"""New instructions to a device whose runner is below the minimum runner version (KONZEPT E-89, ADR-1299 section 3).

A prompt and an instruction of `subagent.instruct` are work the hub gives (the owner's rule: „keine Aufträge“). For new
instructions the hub treats an online device below the minimum exactly like an offline one, and continues its work the
way a device failure does (ADR-087, `agent_hub.failover.sweep`), never with the moves of ADR-631, which an older runner
does not speak:

- **Not delivered there.** The device state of such a device lists no pending prompt of a session that has started
  (`agent_hub.sessions.device_state`, `withheld`) and no open instruction of a child placed apart from its parent;
  a follow-up prompt to such a main session sends no hint and tells its author that it waits for a device
  (`agent_hub.tasks.service.add_prompt`). A start the hub handed before (still in a start-up state) keeps its first
  instruction: work that was handed is not withdrawn.
- **Resumed in place during a release** (`GRACE`): a hub release that expects a newer runner, or a runner rollout,
  leaves the devices below the minimum for a while although nothing failed (the incident of 2026-12-21: the hub
  expected version 7 for more than an hour, and eight resting sessions on four online devices ended `device_failed`
  and were rebuilt elsewhere). So a resting session on such a device stays there while the device has been below the
  minimum for less than `GRACE` (`devices` with `moving`, counted from `device.runner_below_since`, the first connection
  judged below, so a reconnect with the same old runner does not restart it): its new instructions wait, withheld, and
  its runner takes them in place as soon as it reports the minimum (`agent_hub.sessions.device_state` lists them again).
  Nothing is stopped and nothing replaced.
- **Monitor work never waits** (Review 2 at 31769a0): the grace is for instructions a person sent, which may wait
  for the update; a monitor's wake or due run and a notice or open message to the owner's hosted orchestrator
  (`monitor_work`) do not - the device gets none of them, and two hours without them would raise the monitor's
  dead-man alert in every release. A resting session with monitor work moves at once, as before this rule, with
  `runner_not_updated` (`due` with `monitors` for the devices still in the grace, `handle`).
- **Moved after the grace** (`sweep`, after the device-failure sweep of the same job, every 15 s; the due tasks
  are found without a lock, `due`, with the hub's own prompt routing for all of them at once, and only they take the
  audit lock): each task with a
  session on such a device below the minimum for `GRACE` or longer that rests (`idle`, `suspended`) and holds a
  pending prompt or an open instruction, while
  none of the task's sessions there is doing something (`QUIET`; running work is never ended, the task is taken once
  it rests). Its main session there: every session of the task on that device ends `stopped` with `runner_not_updated`
  (`REASON`: the device did not fail, it is online and only below the minimum), their operations end, and the
  successor - first transition `requested` with `runner_not_updated` - takes the pending prompts from the newest
  checkpoint (`agent_hub.sessions.failover.successor`) - placed by the scheduler on a device that meets the minimum,
  or, without one, waiting with the scheduler's reason, `device_outdated` when every online device is below the
  minimum, until the rescheduling places it (`agent_hub.scheduler.reschedule`). The successor's row says how it
  continues (`runner_not_updated`, `agent_hub.sessions.rows`), and the device state lists a failover for it only when it
  repeats the last instruction of a session with open work (`agent_hub.failover.device_state`, ADR-4685): else the
  session it continues rested and accepted no instruction to hand over. The checkpoint the successor pins is the one of
  that session's last turn: the move waits until it is complete, at most `CHECKPOINT_WAIT` after the session began to
  rest (`checkpointed`). A child there whose main session runs elsewhere ends like a child on a failed device
  (`end_all`, with `runner_not_updated`): the main session may ask for a new subagent.
- Every device whose sessions ended gets the hint `reconcile`, so its runner stops them.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

import psycopg

from agent_hub.agents.hosted_rows import ROWS as HOSTED_ROWS
from agent_hub.audit.chain import AUDIT_LOCK
from agent_hub.contexts import store as contexts
from agent_hub.crypto.ids import uuid7
from agent_hub.db.pool import transaction
from agent_hub.device import runner_version
from agent_hub.failover import sweep as failed
from agent_hub.monitor import rules
from agent_hub.monitor import store as monitors
from agent_hub.operations import remote
from agent_hub.scheduler import load
from agent_hub.scheduler.core import DEVICE_OUTDATED, Decision, NoPlacement, choose
from agent_hub.sessions import failover, prompts
from agent_hub.sessions.derive import DEVICE_FAILED, IDLE, RUNNER_NOT_UPDATED, SUSPENDED
from agent_hub.sessions.effects import Effects
from agent_hub.sessions.lifecycle import Continues, create_main_session
from agent_hub.sessions.taskstate import HUB, TaskRow, refresh_task

Connection = psycopg.Connection[Any]
QUIET = frozenset({IDLE, SUSPENDED})
"""Session states in which a session does nothing: only then are a task's sessions on such a device ended."""
GRACE = timedelta(hours=2)
"""How long a resting session stays on a device below the minimum, counted from the first connection judged below
(`device.runner_below_since`, kept across reconnects, `runner_version.record`): long enough for a hub release and the
runner rollout that follows it, so the session is resumed in place (module docstring). The incident of 2026-12-21 lasted
more than an hour."""
REASON = RUNNER_NOT_UPDATED
"""The end reason of the sessions moved off such a device after `GRACE` and the reason of the successor's first
transition: the device did not fail (`device_failed` stays for a device that is gone, `agent_hub.failover.sweep`)."""
CHECKPOINT_WAIT = timedelta(minutes=10)
"""How long a move after `GRACE` waits for the checkpoint of the main session's last turn (`checkpointed`): the online
device takes it once the session rests and uploads it; the successor pins the task's newest complete checkpoint
(`agent_hub.sessions.failover.successor`), so a move before it would continue without the last turn. A session that
rests longer than this without one moves with the newest checkpoint there is."""
CHECKPOINTED = (
    "SELECT COALESCE((SELECT max(c.completed_at) FROM hub.context_object c WHERE c.task_id = %(task)s"
    " AND c.session_id = %(session)s AND c.state = 'complete') >= r.at, false) OR r.at IS NULL OR r.at <= %(oldest)s"
    " FROM (SELECT max(t.received_at) AS at FROM hub.session_transition t WHERE t.session_id = %(session)s"
    " AND t.state IN ('idle', 'suspended')) r"
)
"""`checkpointed`: the session's newest complete checkpoint is from its newest rest or later, or that rest began
`CHECKPOINT_WAIT` ago (indexed reads: `context_object_task`, the primary key of `hub.session_transition`)."""


def checkpointed(connection: Connection, task: UUID, session: UUID, now: datetime) -> bool:
    """The resting main `session` of `task` may move (`CHECKPOINT_WAIT`): the checkpoint of its last turn is complete,
    or it has rested for `CHECKPOINT_WAIT` without one."""
    params = {"task": task, "session": session, "oldest": now - CHECKPOINT_WAIT}
    row = connection.execute(CHECKPOINTED, params).fetchone()
    return bool(row is not None and row[0])


def devices(
    connection: Connection, now: datetime, online_seconds: int, *, lock: bool = False, moving: bool = False
) -> dict[str, failed.Failed]:
    """The online active devices whose runner is below the minimum runner version, by ID (as a failed device of the
    device-failure sweep, `offline_since` the hub's time); `lock` holds their rows `FOR NO KEY UPDATE SKIP LOCKED`
    (`failed.failed_devices`: never `FOR UPDATE`, which a foreign key's share blocks), so a
    device that is connecting - its runner may just have been updated - is not taken in this transaction. Only a
    connection whose version the live channel of this release judged counts (`device_presence.runner_reported`): a
    presence row from before the migration names a version nobody reported yet, so its sessions are not ended for it.
    `moving`: only those below the minimum for `GRACE` or longer (`device.runner_below_since`, the first connection
    judged below, kept across reconnects), whose resting sessions the sweep moves; one below for a shorter time waits
    for its runner's update (module docstring)."""
    grace = " AND d.runner_below_since <= %s" if moving else ""
    found = connection.execute(
        "SELECT d.id, d.kind, d.owner_org FROM hub.device d JOIN hub.device_presence p ON p.device_id = d.id"
        " WHERE d.state = 'active' AND p.disconnected_at IS NULL AND p.last_heartbeat_at > %s AND p.runner_reported"
        f" AND NOT {runner_version.meets_sql('d')}{grace}"
        + (" ORDER BY d.id FOR NO KEY UPDATE OF d SKIP LOCKED" if lock else ""),
        (load.online_after(now, online_seconds), *((now - GRACE,) if moving else ())),
    ).fetchall()
    return {
        str(row[0]): failed.Failed(str(row[0]), row[1], None if row[2] is None else str(row[2]), now) for row in found
    }


NOTICES = (
    f"SELECT DISTINCT h.task_id FROM {HOSTED_ROWS} h WHERE h.task_id = ANY(%s::uuid[]) AND (EXISTS"
    " (SELECT 1 FROM hub.monitor_notice n WHERE n.owner_id = h.user_id AND n.delivered_at IS NULL)"
    " OR EXISTS (SELECT 1 FROM hub.monitor_message m WHERE m.owner_id = h.user_id AND m.channel = 'orchestrator'"
    " AND m.outcome IS NULL)"
    " OR EXISTS (SELECT 1 FROM hub.orchestrator_passes p WHERE p.user_id = h.user_id AND p.pass_id IS NOT NULL))"
)
"""The tasks of hosted orchestrators whose owner has a notice not yet delivered, an open orchestrator message of
ADR-1495 or an open pass (`monitor_work`; the indexes `monitor_notice_open` and `monitor_message_orchestrator_open`,
the primary key of `hub.orchestrator_passes`)."""


def monitor_work(connection: Connection, task_ids: Sequence[UUID], now: datetime) -> set[UUID]:
    """Those of `task_ids` whose monitor holds work for the task's main session (ADR-940): a wake not yet delivered,
    or a run that is due (`agent_hub.monitorops.placement.due`), only while the monitor's mode is on and the task
    open; or, for the task of an owner's hosted orchestrator, a notice of the owner's monitors not yet delivered or an
    open orchestrator message (`agent_hub.monitorops.notices.listed`, `NOTICES`). A device below the minimum gets
    none of them (`agent_hub.monitor.store`, `agent_hub.monitor.device_state`, `agent_hub.notices.routes`), so such
    work counts like a pending prompt."""
    if not task_ids:
        return set()
    wanted = [str(task) for task in task_ids]
    found = {
        UUID(str(row[0]))
        for row in connection.execute(
            "SELECT DISTINCT w.task_id FROM hub.monitor_wake w JOIN hub.task t ON t.id = w.task_id"
            " WHERE w.task_id = ANY(%s::uuid[]) AND w.delivered_at IS NULL AND w.cancelled_at IS NULL"
            f" AND {monitors.ACTIVE}",
            (wanted,),
        ).fetchall()
    }
    found |= {UUID(str(row[0])) for row in connection.execute(NOTICES, (wanted,)).fetchall()}
    for (task,) in connection.execute(
        f"SELECT m.task_id FROM hub.monitor m JOIN hub.task t ON t.id = m.task_id WHERE m.task_id = ANY(%s::uuid[])"
        f" AND {monitors.ACTIVE}",
        (wanted,),
    ).fetchall():
        monitor = monitors.load(connection, task)
        if monitor is not None and (
            monitor.state in monitors.SHOULD_RUN
            and monitor.check_version is not None
            and rules.due(monitor.last_started_at, monitor.interval_s, now, resumed_at=monitor.cap_since)
        ):
            found.add(UUID(str(task)))
    return found


def _pending(connection: Connection, task_id: UUID, sessions: list[failed.Live], now: datetime) -> bool:
    """One of the task's `sessions` holds a pending prompt or monitor work (a main session, `monitor_work`) or an open
    instruction (a child placed apart from its parent)."""
    routed = prompts.routing(connection, [task_id])
    mains = [item for item in sessions if item.depth == 0]
    if any(str(item.id) in routed and routed[str(item.id)].pending for item in mains):
        return True
    if mains and monitor_work(connection, [task_id], now):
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
    return choose(load.refreshed(connection, found.candidates), now=now, preferred=found.preferred)


def _monitor_successor(
    connection: Connection,
    task: TaskRow,
    lost: UUID,
    placement: Decision,
    *,
    now: datetime,
    effects: Effects,
    reason: str = DEVICE_FAILED,
) -> UUID:
    """The successor of a resting monitor session that holds no prompt (`failover.successor` creates none for it): a
    main session that continues it from the newest checkpoint, first transition `requested` with `reason` (`REASON`
    here, `device_failed` for the move of `agent_hub.failover.keyless`), so its device delivers the wake or the notices
    or runs the due run (`agent_hub.monitor.store` orders it once the session is live)."""
    pinned = contexts.newest(connection, str(task.id))
    created = now + prompts.TICK
    session_id = UUID(uuid7(int(created.timestamp() * 1000)))
    create_main_session(
        connection,
        task,
        session_id,
        placement,
        created,
        actor=HUB,
        effects=effects,
        reason=reason,
        continues=Continues(failover_of=lost, restore_object=None if pinned is None else pinned["object_id"]),
    )
    return session_id


def handle(connection: Connection, task_id: UUID, now: datetime, online_seconds: int, effects: Effects) -> bool:
    """One task with sessions on devices below the minimum (module docstring); whether its sessions there ended."""
    connection.execute("SELECT pg_advisory_xact_lock(%s)", (AUDIT_LOCK,))
    task = failed._task(connection, task_id)
    if task is None:
        return False
    old = devices(connection, now, online_seconds, lock=True)
    # a device below the minimum for less than `GRACE` (since its first connection judged below) is being updated: its
    # resting sessions are resumed in place, except for monitor work, which never waits for it (module docstring)
    past = set(devices(connection, now, online_seconds, moving=True))
    live = failed._live(connection, task_id) or []
    newest = failed._newest_main(connection, task_id)
    ended: list[failed.Live] = []
    derived = False
    for device_id in sorted({str(item.device_id) for item in live if str(item.device_id) in old}):
        there = [item for item in live if str(item.device_id) == device_id]
        if any(item.state not in QUIET for item in there) or not _pending(connection, task.id, there, now):
            continue
        if device_id not in past and not monitor_work(connection, [task.id], now):
            continue
        main = next((item for item in there if item.id == newest), None)
        if task.state == "closed" or main is None:
            failed.end_all(connection, task, there, now, effects, reason=REASON)
        elif not checkpointed(connection, task.id, main.id, now):
            # the checkpoint of its last turn is not complete yet: the successor pins the task's newest checkpoint,
            # so the move waits for it (`CHECKPOINT_WAIT`)
            continue
        else:
            placement = decision(connection, task, old[device_id], now, online_seconds)
            for session in there:
                failed.end(connection, task, session, now, effects, reason=REASON)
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
                reason=REASON,
            )
            if found is None and monitor_work(connection, [task.id], now):
                # a resting monitor or hosted orchestrator session without a prompt: its wake, notices or due run are
                # taken by a successor all the same
                found = _monitor_successor(
                    connection, task, main.id, placement, now=now, effects=effects, reason=REASON
                )
            prompts.carry_over(connection, task, main.id, now, effects, by_device=False, create=found is None)
            # the successor's placement derived the task with the scheduler's reason (`lifecycle.place`)
            derived = found is not None
        ended.extend(there)
        effects.hint(device_id, failed.RECONCILE_HINT, {})
    if ended and not derived:
        refresh_task(connection, task, now, HUB, effects)
    return bool(ended)


RESTING = (
    "SELECT s.id, s.task_id, s.depth FROM hub.session s WHERE s.device_id = ANY(%s::uuid[])"
    " AND s.state IN ('idle', 'suspended') ORDER BY s.task_id, s.id"
)
"""The resting sessions on the devices below the minimum (`due`)."""


def due(connection: Connection, old: set[str] | list[str], now: datetime, *, monitors: bool = False) -> list[UUID]:
    """The tasks due on the devices `old` (module docstring), read without a lock (`sweep`): a resting main session
    there with a pending prompt - the hub's own routing (`prompts.routing` with its count of delivery steps,
    `delivered_count`, and the prompts carried over from earlier main sessions), run once for all such tasks - or with
    monitor work (`monitor_work`), or a resting child there with an open instruction (`remote.placed`, once for all).
    `monitors`: only the tasks with monitor work (the devices still in `GRACE`, whose other work waits). The same rules
    `handle` checks again under the audit lock (`_pending`); only these tasks take it."""
    rows = connection.execute(RESTING, (sorted(old),)).fetchall()
    mains = [(str(row[0]), UUID(str(row[1]))) for row in rows if row[2] == 0]
    children = [(str(row[0]), UUID(str(row[1]))) for row in rows if row[2] > 0]
    if monitors:
        return sorted(monitor_work(connection, sorted({task for _session, task in mains}), now))
    routed = prompts.routing(connection, sorted({str(task) for _session, task in mains}))
    found = {task for session, task in mains if session in routed and routed[session].pending}
    found |= monitor_work(connection, sorted({task for _session, task in mains}), now)
    placed = remote.placed(connection, [session for session, _task in children])
    found |= {task for session, task in children if placed.get(session)}
    return sorted(found)


def sweep(context: Any) -> int:
    """One pass (module docstring); the number of tasks whose sessions on such a device ended. The due tasks are read
    without a lock (`due`); only those take the audit lock."""
    online = context.config.device_online_seconds
    with transaction(context.pool) as connection:
        now = context.clock()
        old = devices(connection, now, online)
        if not old:
            return 0
        past = set(devices(connection, now, online, moving=True))
        # past the grace every due task; within it only monitor work, which never waits for an update
        affected = sorted({*due(connection, past, now), *due(connection, set(old) - past, now, monitors=True)})
    moved = 0
    for task_id in affected:
        effects = Effects()
        with transaction(context.pool) as connection:
            moved += handle(connection, task_id, context.clock(), online, effects)
        effects.flush()
    return moved
