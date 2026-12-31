"""Placing a monitor's main session for its run (ADR-940 section 3, P2, and ADR-1495 section 1; job `monitor.sweep`).

A run is ordered only while the task's main session is live on a device (`agent_hub.monitor.store`). When a run is due
- the monitor should run (`running`, `degraded`, `stale`), its check has a version, its interval passed, no run is
ordered - and the task has no live main session, the hub places the task's main session again through the ordinary
path of a resumed task (`agent_hub.sessions.lifecycle.create_main_session`, the scheduler's decision as for every new
main session): its first transition carries the start reason `monitor` (`REASON`), no prompt and no `triggered_by`
(the hub chooses nobody it acts for). The run waits until that session is live; the next sweep orders it.

**Self-heal** (ADR-1495 section 1, after monitor task #1635 stood still for six hours on 2026-12-17): a session this
placement started that `failed` - with any reason (`stalled`, a VM that did not start, ...) - is placed again with a
backoff and a cap instead of never:

- `n` is the number of main sessions of the task whose first transition reason is `monitor` and that were created
  within the last hour (`WINDOW`), `k` the number of those that `failed`. With `n >= RESTART_CAP` nothing is placed
  (the dead-man alert of `agent_hub.monitorops.deadman` then says "Neustart gescheitert"); the window moves on, so the
  next hour may place again.
- After a monitor placement that ended `failed`, the next one waits until `ended_at + BACKOFF_SECONDS[k - 1]` (30 s,
  120 s, then 600 s; `ended_at` the time of its final transition, `hub.session.ended_at`; its creation when the row has
  none).
- The numbers are those of the hub's automatic next attempt (`agent_hub.sessions.recovery.MAX_ATTEMPTS` and
  `BACKOFF_SECONDS`, ADR-371 section 1); its counting is not: recovery repeats only an unanswered instruction and
  starts no attempt when none is left - which is why monitor #1635 got none -, and counts attempts in a row since the
  last session a person caused, while a monitor's session carries no instruction and has no person. So the placement
  counts its own placements of the last hour (ADR-1495 section 1).
- A placement after a `failed` main session (any one, not only this placement's) is a **restart**: the new session
  gets one platform prompt (`agent_hub.monitorops.messages.order_restart`: when the monitor stalled and the last
  successful run), and the restart is audited `monitor.restart`. A placement after a session that ended normally is
  none of that.

Not placed:

- while the task's newest main session has not ended (`requested`, placed, live or `stopping`: it becomes live or
  ends first);
- after a session a person stopped (audit `session.control` `stop`, `agent_hub.sessions.failover.held`): the monitor
  then goes `stale` and its owner is told;
- at the cap or before the backoff passed (above);
- for a closed task, a task whose mode is off, or a monitor that is paused.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any, cast
from uuid import UUID

import psycopg

from agent_hub.crypto.ids import uuid7
from agent_hub.modes import store as modes
from agent_hub.monitor import rules
from agent_hub.monitor import store as monitors
from agent_hub.monitorops import messages
from agent_hub.scheduler import load
from agent_hub.sessions import failover, rechoice, recovery
from agent_hub.sessions.effects import Effects
from agent_hub.sessions.lifecycle import create_main_session
from agent_hub.sessions.taskstate import HUB, audit, lock_task
from agent_hub.tasks.service import TICK

Connection = psycopg.Connection[Any]
REASON = "monitor"
"""The reason of the first transition (`requested`) of a main session placed for a monitor's run."""
ENDED = ("stopped", "failed")
RESTART_CAP = recovery.MAX_ATTEMPTS
"""At most this many monitor placements within `WINDOW` (3, the limit of the hub's automatic next attempt)."""
BACKOFF_SECONDS = recovery.BACKOFF_SECONDS
"""The wait after the first, second and every further failed monitor placement of the window (30 s, 120 s, 600 s, the
spacing of the hub's automatic next attempt)."""
WINDOW = timedelta(hours=1)
RUNNING, FAILED = "running", "failed"
"""The restart states of the dead-man alert (`restart_state`): a restart can still come, or it cannot."""
_NEWEST = (
    "SELECT s.id, s.state, s.created_at, (SELECT t.reason FROM hub.session_transition t WHERE t.session_id = s.id"
    " AND t.seq = 1), COALESCE(s.ended_at, s.created_at), s.state_reason FROM hub.session s WHERE s.task_id = %s"
    " AND s.depth = 0 ORDER BY s.created_at DESC, s.id DESC LIMIT 1"
)
"""The task's newest main session: ID, state, creation, first transition reason, end (its creation without one) and
the reason of its state."""


def due(monitor: monitors.Monitor, now: datetime) -> bool:
    """Whether the monitor wants a run now (module docstring)."""
    return (
        monitor.state in monitors.SHOULD_RUN
        and monitor.check_version is not None
        and rules.due(monitor.last_started_at, monitor.interval_s, now, resumed_at=monitor.cap_since)
    )


def restarts(connection: Connection, task_id: UUID, now: datetime, *, reason: str = REASON) -> tuple[int, int]:
    """`(n, k)`: the main sessions of the task created within `WINDOW` before `now` whose first transition reason is
    `reason` (the monitor placements by default; the orchestrator placements of `agent_hub.monitorops.orchestrator`
    with theirs), and how many of them `failed` (module docstring)."""
    found = connection.execute(
        "SELECT count(*), count(*) FILTER (WHERE s.state = 'failed') FROM hub.session s WHERE s.task_id = %s"
        " AND s.depth = 0 AND s.created_at > %s AND (SELECT t.reason FROM hub.session_transition t"
        " WHERE t.session_id = s.id AND t.seq = 1) = %s",
        (task_id, now - WINDOW, reason),
    ).fetchone()
    placed, failed = cast(tuple[int, int], found)
    return int(placed), int(failed)


def backoff(failed: int) -> timedelta:
    """The wait after a placement that ended `failed`, with `failed` such placements in the window:
    `BACKOFF_SECONDS[failed - 1]`, the last one for every further failure."""
    return timedelta(seconds=BACKOFF_SECONDS[min(max(failed, 1), len(BACKOFF_SECONDS)) - 1])


Newest = tuple[UUID, str, datetime, str | None, datetime, str | None]
"""A row of `_NEWEST`."""
Main = tuple[str, str | None, UUID | None]
"""A row of `newest_main`."""


def newest_row(connection: Connection, task_id: UUID) -> Newest | None:
    """The task's newest main session (`_NEWEST`), None without one."""
    found = connection.execute(_NEWEST, (task_id,)).fetchone()
    return None if found is None else cast(Newest, found)


def newest_main(connection: Connection, task_id: UUID, *, ended: bool = False) -> Main | None:
    """The state, its reason and the device of the task's newest main session, with `ended` of the newest that ended
    (`stopped`, `failed`): the dead-man alert's reason, which a placement of the same sweep must not hide."""
    found = connection.execute(
        "SELECT state, state_reason, device_id FROM hub.session WHERE task_id = %s AND depth = 0"
        + (" AND state = ANY(%s)" if ended else "")
        + " ORDER BY created_at DESC, id DESC LIMIT 1",
        (task_id, list(ENDED)) if ended else (task_id,),
    ).fetchone()
    return None if found is None else cast(Main, found)


def restart_state(connection: Connection, task_id: UUID, monitor: monitors.Monitor, now: datetime) -> str:
    """`FAILED` when the hub places no further session by itself - the newest main session has ended and the cap of
    the window is reached or a person stopped it, or the monitor is paused (no run is due) -, else `RUNNING`: a placed
    session still runs or a placement can still come (the dead-man alert's "Neustart läuft|gescheitert",
    `agent_hub.monitorops.deadman`)."""
    if monitor.state == monitors.PAUSED:
        return FAILED
    newest = newest_row(connection, task_id)
    if newest is not None and newest[1] not in ENDED:
        return RUNNING
    if newest is not None and failover.held(connection, newest[0])[0]:
        return FAILED
    placed, _failed = restarts(connection, task_id, now)
    return FAILED if placed >= RESTART_CAP else RUNNING


def wanted(connection: Connection, monitor: monitors.Monitor, now: datetime) -> tuple[Newest, int] | None:
    """The ended main session `place` follows with a new one, and the placements of the window so far; None while it
    places nothing (module docstring). Only reads; the caller checked that the monitor may run."""
    task_id = monitor.task_id
    if not due(monitor, now) or monitors.live_main_session(connection, task_id) is not None:
        return None
    newest = newest_row(connection, task_id)
    if monitors.has_ordered(connection, task_id) or newest is None or newest[1] not in ENDED:
        return None
    session, state, _created, reason, ended, _state_reason = newest
    placed, failed = restarts(connection, task_id, now)
    waits = state == "failed" and reason == REASON and now < ended + backoff(failed)
    if waits or placed >= RESTART_CAP or failover.held(connection, session)[0]:
        return None  # the backoff, the cap, or a person stopped it
    return newest, placed


def place(connection: Connection, task_id: UUID, now: datetime, *, online_seconds: int, effects: Effects) -> bool:
    """Place the task's main session for its due run (module docstring); True when a session was created."""
    task = lock_task(connection, task_id)
    monitor = monitors.load(connection, task_id, lock=True)
    if task is None or monitor is None or task.state == "closed" or not modes.is_on(connection, task_id, monitors.MODE):
        return False
    found = wanted(connection, monitor, now)
    if found is None:
        return False
    (session, state, created, _reason, ended, state_reason), placed = found
    restart = state == "failed"
    at = max(now, created + TICK)
    rechoice.after_failure(connection, task, at)  # after a start without a model access, before the placement
    # `task`: only a device that holds the key epochs of the sealed check and state (`load.with_monitor_keys`);
    # `model`: only a device that runs the task's chosen model
    decision = load.decide(
        connection,
        task.wg_id,
        at,
        online_seconds,
        pin=load.task_pin(connection, task_id),
        owner=task.owner_id,
        task=task_id,
        model=load.task_model(connection, task_id),  # KONZEPT E-65, as every other placement of a main session
    )
    created_id = UUID(uuid7(int(at.timestamp() * 1000)))  # as `agent_hub.tasks.service.new_session_id`
    create_main_session(connection, task, created_id, decision, at, actor=HUB, effects=effects, reason=REASON)
    if restart:
        message = messages.order_restart(
            connection, task, created_id, failed_at=ended, last_ok_at=monitor.last_ok_at, now=now
        )
        detail = {
            "session_id": str(created_id),
            "failed_session_id": str(session),
            "failed_reason": state_reason,
            "attempt": placed + 1,
            "notice_id": str(message),
        }
        audit(connection, HUB, "monitor.restart", task, now, detail=detail)
    return True
