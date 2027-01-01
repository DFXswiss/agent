"""Placing the owner's hosted orchestrator again for its monitor notices (ADR-1495 section 3, amending ADR-940
section 7; job `monitor.sweep`).

The notices of monitors and the dead-man messages (`agent_hub.monitorops.notices`, `agent_hub.monitorops.messages`,
channel `orchestrator`) are listed only while the newest main session of the owner's hosted orchestrator is live; when
that session has ended nothing placed it again, and the messages waited unseen (monitor task #1635 on 2026-12-17: the
last notice was delivered the day before). So the sweep places that session again, through the ordinary path of a
resumed task (`agent_hub.sessions.lifecycle.create_main_session`, the scheduler's decision as for every new main
session, as `agent_hub.monitorops.placement` does for a monitor), with the start reason `monitor_notice` (`REASON`), no
prompt and no `triggered_by`. Once the session is live, the existing listing hands it the waiting notices and messages.

An open pass of the orchestrator (`agent_hub.orchestration.passes`) waits for a live session in the same way.

For an owner with an undelivered notice, an open orchestrator message or an open pass (`waiting`) whose hosted
orchestrator (the one `GET /v1/me/orchestrator` names, `agent_hub.agents.hosted.THE_ONE_ORDER`) has a newest main
session that ended (`stopped` or `failed`), `place` creates a new main session, except:

- for a closed orchestrator task (a person closed it; its next prompt reopens it);
- after a session a person stopped (audit `session.control` `stop`, `agent_hub.sessions.failover.held`);
- at the cap: `RESTART_CAP` (3) placements with this reason within the last hour (`WINDOW`);
- before the backoff after such a placement that ended `failed`: its end plus 30 s, 120 s, then 600 s for the first,
  second and every further failed one of the window (`agent_hub.monitorops.placement.backoff`, the rule of the
  monitor's own placement, with the numbers of `agent_hub.sessions.recovery`; recovery itself does not fit, because
  the orchestrator's session is placed without an instruction to repeat, ADR-1495 section 3).

Each placement is audited `monitor.orchestrator` (the new and the ended session, the ended one's state and reason, the
attempt within the hour; actor the hub, target the orchestrator's task). The hosted orchestrator is no monitor: its
mode, its sessions' other starts and its Telegram bridge are not touched.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any, cast
from uuid import UUID

import psycopg

from agent_hub.agents import orchestrator as agent_orchestrator
from agent_hub.agents.hosted import THE_ONE_ORDER
from agent_hub.agents.hosted_rows import ROWS
from agent_hub.crypto.ids import uuid7
from agent_hub.monitorops import messages, placement
from agent_hub.scheduler import load
from agent_hub.sessions import failover, rechoice
from agent_hub.sessions.effects import Effects
from agent_hub.sessions.lifecycle import create_main_session
from agent_hub.sessions.taskstate import HUB, audit, lock_task
from agent_hub.tasks.service import TICK

Connection = psycopg.Connection[Any]
REASON = "monitor_notice"
"""The reason of the first transition (`requested`) of an orchestrator's main session the sweep placed."""
ACTION = "monitor.orchestrator"
_WAITING = (
    f"SELECT owner_id FROM hub.monitor_notice WHERE delivered_at IS NULL UNION {messages.OPEN_OWNERS}"
    " UNION SELECT user_id FROM hub.orchestrator_passes WHERE pass_id IS NOT NULL"
)
"""The owners with an undelivered notice, an open orchestrator message or an open pass (the partial indexes
`monitor_notice_open`, `monitor_message_orchestrator_open` and `orchestrator_passes_open`)."""
_ENDED = (
    "SELECT w.owner_id, o.task_id FROM ({owners}) w CROSS JOIN LATERAL (SELECT h.task_id FROM {rows} h"
    " JOIN hub.task t ON t.id = h.task_id WHERE h.user_id = w.owner_id ORDER BY {order} LIMIT 1) o"
    " JOIN hub.task t ON t.id = o.task_id AND t.state <> 'closed' CROSS JOIN LATERAL (SELECT s.state FROM hub.session s"
    " WHERE s.task_id = o.task_id AND s.depth = 0 ORDER BY s.created_at DESC, s.id DESC LIMIT 1) s"
    " WHERE s.state IN ('stopped', 'failed') ORDER BY w.owner_id"
)
"""The owners of `{owners}` whose hosted orchestrator's task is open and whose newest main session ended, with that
task."""
_ALL = _ENDED.format(owners=_WAITING, rows=ROWS, order=THE_ONE_ORDER)
_ONE = _ENDED.format(owners="SELECT %s::uuid AS owner_id", rows=ROWS, order=THE_ONE_ORDER)
_WAITS = (
    "SELECT EXISTS (SELECT 1 FROM hub.monitor_notice WHERE owner_id = %(owner)s AND delivered_at IS NULL)"
    " OR EXISTS (SELECT 1 FROM hub.monitor_message WHERE owner_id = %(owner)s AND channel = 'orchestrator'"
    " AND outcome IS NULL)"
    " OR EXISTS (SELECT 1 FROM hub.orchestrator_passes WHERE user_id = %(owner)s AND pass_id IS NOT NULL)"
)


def candidates(connection: Connection) -> list[tuple[UUID, UUID]]:
    """`(owner, orchestrator task)` of the owners `place` may place a session for (module docstring); `place` checks
    every rule again under the task's lock."""
    return [cast(tuple[UUID, UUID], tuple(row)) for row in connection.execute(_ALL).fetchall()]


def candidates_of(connection: Connection, owner: UUID) -> list[tuple[UUID, UUID]]:
    """`candidates` of the one owner (the test message of `POST /v1/me/telegram/test`)."""
    return [cast(tuple[UUID, UUID], tuple(row)) for row in connection.execute(_ONE, (owner,)).fetchall()]


def waiting(connection: Connection, owner: UUID) -> bool:
    """Whether the owner has an undelivered notice, an open orchestrator message or an open pass."""
    found = connection.execute(_WAITS, {"owner": owner}).fetchone()
    return found is not None and bool(found[0])


def wanted(connection: Connection, task_id: UUID, now: datetime) -> tuple[placement.Newest, int] | None:
    """The ended main session `place` follows with a new one, and the placements of the window so far; None while a
    session starts, runs or stops (the listing hands it the notices once it is live), after a person's stop, at the cap
    and before the backoff passed (module docstring). Only reads, so the job looks before it takes a lock (ADR-4716
    section 7)."""
    newest = placement.newest_row(connection, task_id)
    if newest is None or newest[1] not in placement.ENDED:
        return None
    session, state, _created, reason, ended, _state_reason = newest
    if failover.held(connection, session)[0]:
        return None
    placed, failed = placement.restarts(connection, task_id, now, reason=REASON)
    waits = state == "failed" and reason == REASON and now < ended + placement.backoff(failed)
    return None if waits or placed >= placement.RESTART_CAP else (newest, placed)


def place(
    connection: Connection, owner: UUID, task_id: UUID, now: datetime, *, online_seconds: int, effects: Effects
) -> UUID | None:
    """Place a new main session of the owner's hosted orchestrator `task_id` for its waiting notices (module
    docstring), the task locked; the new session's ID, None when nothing was placed."""
    task = lock_task(connection, task_id)
    if task is None or task.state == "closed" or task.owner_id != owner or not waiting(connection, owner):
        return None
    found = wanted(connection, task_id, now)
    if found is None:
        return None
    (session, state, created, _reason, _ended, state_reason), placed = found
    at = max(now, created + TICK)
    pin = load.task_pin(connection, task_id)
    kept = None if pin is not None else agent_orchestrator.parked_device(connection, task_id, owner, now)
    if kept is not None:
        # the device that keeps the parked orchestrator's state is preferred (never the only candidate, E-78 point 6),
        # so the new session takes it over without a new browser approval (ADR-940 section 7, 2026-12-22)
        pin = load.Pin(str(kept), None)
    rechoice.after_failure(connection, task, at)  # after a start without a model access, before the placement
    # `task`: only a device that runs the program of the orchestrator and opens a subscription that serves it there
    decision = load.decide(
        connection,
        task.wg_id,
        at,
        online_seconds,
        pin=pin,
        owner=task.owner_id,
        task=task_id,
        model=load.task_model(connection, task_id),
    )
    created_id = UUID(uuid7(int(at.timestamp() * 1000)))  # as `agent_hub.tasks.service.new_session_id`
    create_main_session(connection, task, created_id, decision, at, actor=HUB, effects=effects, reason=REASON)
    detail = {
        "session_id": str(created_id),
        "ended_session_id": str(session),
        "ended_state": state,
        "ended_reason": state_reason,
        "attempt": placed + 1,
    }
    audit(connection, HUB, ACTION, task, now, detail=detail)
    return created_id
