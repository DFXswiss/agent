"""Placing a monitor's main session for its run (ADR-940 section 3, P2; job `monitor.sweep`).

A run is ordered only while the task's main session is live on a device (`agent_hub.monitor.store`). When a run is due
- the monitor should run (`running`, `degraded`, `stale`), its check has a version, its interval passed, no run is
ordered - and the task has no live main session, the hub places the task's main session again through the ordinary
path of a resumed task (`agent_hub.sessions.lifecycle.create_main_session`, the scheduler's decision as for every new
main session): its first transition carries the start reason `monitor` (`REASON`), no prompt and no `triggered_by`
(the hub chooses nobody it acts for). The run waits until that session is live; the next sweep orders it.

Not placed:

- while the task's newest main session has not ended (`requested`, placed, live or `stopping`: it becomes live or
  ends first);
- after a session a person stopped (audit `session.control` `stop`, `agent_hub.sessions.failover.held`): the monitor
  then goes `stale` and its owner is told;
- after a session this placement started that `failed` (at most one start per failure, no loop);
- for a closed task, a task whose mode is off, or a monitor that is paused.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any, cast
from uuid import UUID

import psycopg

from agent_hub.crypto.ids import uuid7
from agent_hub.modes import store as modes
from agent_hub.monitor import rules
from agent_hub.monitor import store as monitors
from agent_hub.scheduler import load
from agent_hub.sessions import failover
from agent_hub.sessions.effects import Effects
from agent_hub.sessions.lifecycle import create_main_session
from agent_hub.sessions.taskstate import HUB, lock_task
from agent_hub.tasks.service import TICK

Connection = psycopg.Connection[Any]
REASON = "monitor"
"""The reason of the first transition (`requested`) of a main session placed for a monitor's run."""
ENDED = ("stopped", "failed")


def due(monitor: monitors.Monitor, now: datetime) -> bool:
    """Whether the monitor wants a run now (module docstring)."""
    return (
        monitor.state in monitors.SHOULD_RUN
        and monitor.check_version is not None
        and rules.due(monitor.last_started_at, monitor.interval_s, now, resumed_at=monitor.cap_since)
    )


def place(connection: Connection, task_id: UUID, now: datetime, *, online_seconds: int, effects: Effects) -> bool:
    """Place the task's main session for its due run (module docstring); True when a session was created."""
    task = lock_task(connection, task_id)
    monitor = monitors.load(connection, task_id, lock=True)
    if task is None or monitor is None or task.state == "closed" or not modes.is_on(connection, task_id, monitors.MODE):
        return False
    if not due(monitor, now) or monitors.live_main_session(connection, task_id) is not None:
        return False
    ordered = connection.execute(
        "SELECT 1 FROM hub.monitor_run WHERE task_id = %s AND state = 'ordered'", (task_id,)
    ).fetchone()
    newest = connection.execute(
        "SELECT s.id, s.state, s.created_at, (SELECT t.reason FROM hub.session_transition t WHERE t.session_id = s.id"
        " AND t.seq = 1) FROM hub.session s WHERE s.task_id = %s AND s.depth = 0 ORDER BY s.created_at DESC, s.id DESC"
        " LIMIT 1",
        (task_id,),
    ).fetchone()
    if ordered is not None or newest is None or newest[1] not in ENDED:
        return False
    session, state, created, reason = cast(tuple[UUID, str, datetime, str | None], newest)
    stopped, _interrupted = failover.held(connection, session)
    if stopped or (reason == REASON and state == "failed"):
        return False
    at = max(now, created + TICK)
    decision = load.decide(
        connection, task.wg_id, at, online_seconds, pin=load.task_pin(connection, task_id), owner=task.owner_id
    )
    created_id = UUID(uuid7(int(at.timestamp() * 1000)))  # as `agent_hub.tasks.service.new_session_id`
    create_main_session(connection, task, created_id, decision, at, actor=HUB, effects=effects, reason=REASON)
    return True
