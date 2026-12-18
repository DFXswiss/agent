"""A monitor session on a device without the key epochs of its check (ADR-940 section 2, `agent_hub.monitor.keys`).

The scheduler places a monitor's session only on a device that holds the workgroup key epochs its sealed check and
newest state name (`agent_hub.scheduler.load.with_monitor_keys`). A session that is live on such a device already -
placed before that rule, or a check published later under an epoch the device lacks - stays there: it never fails, so
nothing places it again, and every run ends `key_missing` (monitor #1635 on 2026-12-18 for more than 15 hours).

`sweep` (after the device-failure sweep and the outdated-runner pass of the same job, every 15 s) moves such a session
the way `agent_hub.failover.outdated` moves one off a device below the minimum runner version:

- only a monitor task that is open and whose monitor holds work (`outdated.monitor_work`: a due run or a wake);
- only while its newest main session rests (`idle`, `suspended`) on a device that lacks one of the epochs and no run
  is ordered (a run in flight is never cut);
- only while another device the scheduler can choose holds them (`load.monitor_holder`, checked by `due` before any
  lock, so a monitor that cannot move takes no lock and no scheduler turn), and only when the scheduler then chooses a
  device that holds them (`outdated.decision`, the candidates without the old device, each judged with
  `with_monitor_keys`): without one the session stays, its runs keep naming `key_missing`, and the session can still
  publish its check again under an epoch the device holds;
- every session of the task there ends `stopped` with `device_failed`, their operations end, and the successor
  continues from the newest checkpoint on the chosen device (`agent_hub.sessions.failover.successor`, or
  `outdated._monitor_successor` for a session that holds no prompt); the old device gets the hint `reconcile`.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any, cast
from uuid import UUID

import psycopg

from agent_hub.audit.chain import AUDIT_LOCK
from agent_hub.db.pool import transaction
from agent_hub.failover import outdated
from agent_hub.failover import sweep as failed
from agent_hub.monitor import keys
from agent_hub.monitor import store as monitors
from agent_hub.scheduler import load
from agent_hub.scheduler.core import Placement
from agent_hub.sessions import failover, prompts
from agent_hub.sessions.effects import Effects
from agent_hub.sessions.taskstate import TaskRow

Connection = psycopg.Connection[Any]

RESTING_MONITORS = (
    "SELECT s.task_id, s.device_id, m.wg_id, t.owner_id, d.kind, d.owner_org FROM hub.monitor m"
    " JOIN hub.task t ON t.id = m.task_id"
    " JOIN LATERAL (SELECT x.task_id, x.device_id, x.state FROM hub.session x WHERE x.task_id = m.task_id"
    " AND x.depth = 0 ORDER BY x.created_at DESC, x.id DESC LIMIT 1) s ON true"
    " JOIN hub.device d ON d.id = s.device_id"
    f" WHERE {monitors.ACTIVE} AND m.check_version IS NOT NULL AND s.device_id IS NOT NULL"
    " AND s.state IN ('idle', 'suspended')"
    " AND NOT EXISTS (SELECT 1 FROM hub.monitor_run r WHERE r.task_id = m.task_id AND r.state = 'ordered')"
    " ORDER BY s.task_id"
)
"""The open monitor tasks with a check whose newest main session rests on a device and that have no run in flight."""


def due(connection: Connection, now: datetime, online_seconds: int) -> list[UUID]:
    """The tasks of `RESTING_MONITORS` whose session's device lacks an epoch of the check or state, whose monitor
    holds work (`outdated.monitor_work`) and for which another usable device holds the epochs
    (`load.monitor_holder`), read without a lock; `handle` checks them again under it. A monitor that cannot move
    takes no lock and no scheduler turn."""
    found: list[UUID] = []
    for task_id, device_id, wg_id, owner, kind, owner_org in connection.execute(RESTING_MONITORS).fetchall():
        task = UUID(str(task_id))
        if not keys.lacking(connection, wg_id, [str(device_id)], keys.needed(connection, task)):
            continue
        if not outdated.monitor_work(connection, [task], now):
            continue
        source = load.Source(str(device_id), kind, None if owner_org is None else str(owner_org))
        if load.monitor_holder(connection, load.MonitorTask(task, wg_id, owner), source, now, online_seconds):
            found.append(task)
    return found


def _source(connection: Connection, device_id: str, now: datetime) -> failed.Failed:
    """The device the session leaves, as `load.elsewhere` takes it (a session's device row always exists)."""
    row = cast(
        tuple[Any, str, Any],
        connection.execute("SELECT id, kind, owner_org FROM hub.device WHERE id = %s", (device_id,)).fetchone(),
    )
    return failed.Failed(str(row[0]), row[1], None if row[2] is None else str(row[2]), now)


def _main(connection: Connection, task: TaskRow, live: list[failed.Live]) -> failed.Live | None:
    """The task's newest main session when it rests on a device (module docstring), else None."""
    newest = failed._newest_main(connection, task.id)
    main = next((item for item in live if item.id == newest), None)
    if main is None or main.device_id is None or main.state not in outdated.QUIET:
        return None
    return main


@dataclass(frozen=True)
class _Movable:
    task: TaskRow
    main: failed.Live
    device_id: str
    there: list[failed.Live]
    """Every live session of the task on that device (all of them rest)."""
    epochs: frozenset[int]
    """The epochs the monitor needs (`keys.needed`)."""


def _movable(connection: Connection, task_id: UUID, now: datetime) -> _Movable | None:
    """The task's resting monitor session on a device without the key epochs, with its sessions there, when the
    module docstring's conditions hold (the rows locked by `failed._task` and `failed._live`); else None."""
    task = failed._task(connection, task_id)
    live = None if task is None or task.state == "closed" else failed._live(connection, task_id)
    main = None if task is None or live is None else _main(connection, task, live)
    if task is None or live is None or main is None or main.device_id is None:
        return None
    epochs = keys.needed(connection, task_id)
    if not keys.lacking(connection, task.wg_id, [main.device_id], epochs):
        return None
    ordered = connection.execute(
        "SELECT 1 FROM hub.monitor_run WHERE task_id = %s AND state = 'ordered'", (task_id,)
    ).fetchone()
    there = [item for item in live if item.device_id == main.device_id]
    if ordered is not None or any(item.state not in outdated.QUIET for item in there):
        return None
    if not outdated.monitor_work(connection, [task_id], now):
        return None
    return _Movable(task, main, main.device_id, there, epochs)


def handle(connection: Connection, task_id: UUID, now: datetime, online_seconds: int, effects: Effects) -> bool:
    """Move the task's resting monitor session off a device without its key epochs (module docstring); whether it
    moved."""
    connection.execute("SELECT pg_advisory_xact_lock(%s)", (AUDIT_LOCK,))
    found = _movable(connection, task_id, now)
    if found is None:
        return False
    task, main, there = found.task, found.main, found.there
    source = _source(connection, found.device_id, now)
    placement = outdated.decision(connection, task, source, now, online_seconds)
    # without an online device that holds the epochs the scheduler judges every candidate as before: such a choice
    # would not help, so the session stays (module docstring)
    if not isinstance(placement, Placement):
        return False
    if keys.lacking(connection, task.wg_id, [placement.device_id], found.epochs):
        return False
    for session in there:
        failed.end(connection, task, session, now, effects)
    failed.end_operations(connection, [session.id for session in there], now, effects)
    successor = failover.successor(
        connection,
        task,
        main.id,
        was=main.state,
        triggered_by=main.triggered_by,
        decision=placement,
        now=now,
        effects=effects,
    )
    if successor is None:
        successor = outdated._monitor_successor(connection, task, main.id, placement, now=now, effects=effects)
    prompts.carry_over(connection, task, main.id, now, effects, by_device=False, create=successor is None)
    effects.hint(source.device_id, failed.RECONCILE_HINT, {})
    return True


def sweep(context: Any) -> int:
    """One pass (module docstring); the number of monitor sessions moved. The due tasks are read without a lock
    (`due`); only those take the audit lock."""
    online = context.config.device_online_seconds
    with transaction(context.pool) as connection:
        affected = due(connection, context.clock(), online)
    moved = 0
    for task_id in affected:
        effects = Effects()
        with transaction(context.pool) as connection:
            moved += handle(connection, task_id, context.clock(), online, effects)
        effects.flush()
    return moved
