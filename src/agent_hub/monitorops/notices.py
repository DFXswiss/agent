"""The notices of monitors to their owner's hosted orchestrator (ADR-940 section 7, P3; `hub.monitor_notice`, hub
migration `20261211195311_monitor_notice`).

The owner's hosted orchestrator gets every monitor report as a platform prompt of its session, so the user hears of it
over the orchestrator's Telegram channel (ADR-706) without a second channel. The hub orders one notice per event and
never reads content (ADR-940 section 5): a notice names the task and the event only.

- **Brakes, stale, recovered** (`order`): where the monitor writes its in-app notification `monitor.alert`
  (`agent_hub.monitor.store.alert`), one notice with the same event (`degraded`, `stale`, `wake_cap`, `cost_cap`,
  `recovered`) for the task's owner.
- **The end of a turn** (`turn_ended`, on the signal `task.state` with `idle`): a turn of a monitor's main session
  that a monitor wake started (a wake delivered to it) or that the orchestrator's own prompt started (`asked`: a
  prompt the agent of the owner's hosted orchestrator session wrote to the task, `hub.monitor.asked_at`) orders one
  notice `turn_end` - once per such start: only when the newest of those starts is later than the task's newest
  `turn_end` notice. The monitor's row is locked first, so two ends at once order one notice.
- **Delivery** (`listed`, `delivered`): the section `monitor` of the device state lists the undelivered notices of
  every owner whose hosted orchestrator's newest main session is live on the requesting device, oldest first; that
  device hands it to the session and reports it delivered (`PUT /v1/device/monitor/notices/{notice}`, audited
  `monitor.notice`). An owner without a hosted orchestrator, or whose orchestrator session is not live, gets nothing
  yet: the notice waits (it is never dropped, rule E-66). A repeat of the report changes nothing. The device finds a
  notice at its next look at the device state; the end of a turn also tells it at once (`devices_of`,
  `agent_hub.monitorops.signals`).

Every function runs in the caller's transaction.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any, cast
from uuid import UUID

import psycopg

from agent_hub.agents import hosted
from agent_hub.audit.chain import ACTING_AGENT
from agent_hub.audit.recorder import unchanged
from agent_hub.crypto.ids import uuid7
from agent_hub.errors import HubError
from agent_hub.sessions.taskstate import Actor, TaskRow, audit

Connection = psycopg.Connection[Any]
TURN_END = "turn_end"
EVENTS = ("degraded", "stale", "wake_cap", "cost_cap", "recovered", TURN_END)
LIVE = ("sandbox_ready", "agent_starting", "prompt_delivering", "working", "idle", "suspended", "resuming")
"""The states of the orchestrator's main session in which its device can take a notice (as `monitor.store`)."""
LIST_MAX = 100
ACTIVE = (
    "t.state <> 'closed' AND EXISTS (SELECT 1 FROM hub.task_mode tm WHERE tm.task_id = t.id AND tm.mode = 'monitor'"
    " AND tm.state = 'on')"
)


def order(connection: Connection, task: TaskRow, event: str, now: datetime) -> UUID:
    """One notice of `event` about the task for its owner (module docstring)."""
    notice = UUID(uuid7())
    connection.execute(
        "INSERT INTO hub.monitor_notice (id, task_id, owner_id, event, ordered_at) VALUES (%s, %s, %s, %s, %s)",
        (notice, task.id, task.owner_id, event, now),
    )
    return notice


def asked(connection: Connection, task_id: UUID, now: datetime) -> bool:
    """A prompt of the request's acting agent was stored for the task (`agent_hub.tasks.service.add_prompt`): when that
    agent is the agent of a hosted orchestrator's session and the task is a monitor, its time is the monitor's
    `asked_at` (module docstring); whether it was."""
    agent = ACTING_AGENT.get()
    if agent is None:
        return False
    found = connection.execute("SELECT session_id FROM hub.agent WHERE id = %s", (agent,)).fetchone()
    if found is None or found[0] is None or not hosted.is_hosted_session(connection, found[0]):
        return False
    changed = connection.execute(
        "UPDATE hub.monitor m SET asked_at = %s FROM hub.task t WHERE m.task_id = %s AND t.id = m.task_id"
        f" AND {ACTIVE}",
        (now, task_id),
    ).rowcount
    return changed == 1


def turn_ended(connection: Connection, task_id: UUID, now: datetime) -> UUID | None:
    """A turn of the task's main session ended: the notice `turn_end` when a wake or the orchestrator started it and it
    was not told yet (module docstring); its ID."""
    found = connection.execute(
        "SELECT t.id, t.org_id, t.wg_id, t.owner_id, t.state, t.state_reason, m.asked_at FROM hub.monitor m"
        f" JOIN hub.task t ON t.id = m.task_id WHERE m.task_id = %s AND {ACTIVE} FOR UPDATE OF m",
        (task_id,),
    ).fetchone()
    if found is None:
        return None
    task, asked_at = TaskRow(*found[:6]), cast(datetime | None, found[6])
    woke = connection.execute(
        "SELECT max(delivered_at) FROM hub.monitor_wake WHERE task_id = %s AND delivered_at <= %s", (task_id, now)
    ).fetchone()
    told = connection.execute(
        "SELECT max(ordered_at) FROM hub.monitor_notice WHERE task_id = %s AND event = %s", (task_id, TURN_END)
    ).fetchone()
    starts = [time for time in (cast(tuple[Any], woke)[0], asked_at) if time is not None]
    last = cast(tuple[Any], told)[0]
    if not starts or (last is not None and last >= max(starts)):
        return None
    return order(connection, task, TURN_END, now)


def listed(connection: Connection, device: UUID) -> list[dict[str, Any]]:
    """The undelivered notices this device is to hand to an owner's hosted orchestrator (module docstring)."""
    owners = connection.execute(
        "SELECT DISTINCT owner_id FROM hub.monitor_notice WHERE delivered_at IS NULL ORDER BY owner_id"
    ).fetchall()
    found: list[dict[str, Any]] = []
    for (owner,) in owners:
        session = _serving(connection, owner)
        if session is None or session[1] != device:
            continue
        rows = connection.execute(
            "SELECT n.id, n.task_id, t.number, n.event FROM hub.monitor_notice n JOIN hub.task t ON t.id = n.task_id"
            " WHERE n.owner_id = %s AND n.delivered_at IS NULL ORDER BY n.ordered_at, n.id LIMIT %s",
            (owner, LIST_MAX),
        ).fetchall()
        found += [
            {
                "notice_id": str(notice),
                "task_id": str(task),
                "task_number": number,
                "event": event,
                "session_id": str(session[0]),
            }
            for notice, task, number, event in rows
        ]
    return found[:LIST_MAX]


def devices_of(connection: Connection, notice: UUID) -> list[UUID]:
    """The device that is to deliver the notice now (none while the owner's orchestrator is not live)."""
    found = connection.execute("SELECT owner_id FROM hub.monitor_notice WHERE id = %s", (notice,)).fetchone()
    serving = None if found is None else _serving(connection, found[0])
    return [] if serving is None else [serving[1]]


def _serving(connection: Connection, owner: UUID) -> tuple[UUID, UUID] | None:
    """The owner's hosted orchestrator's newest main session and its device while it is live."""
    newest = hosted.newest_main(connection, owner)
    if newest is None or newest[1] is None:
        return None
    state = connection.execute("SELECT state FROM hub.session WHERE id = %s", (newest[0],)).fetchone()
    if state is None or state[0] not in LIVE:
        return None
    return newest[0], newest[1]


def delivered(connection: Connection, notice: UUID, device: UUID, now: datetime) -> None:
    """The device that serves the owner's hosted orchestrator delivered the notice (`404 not_found` for an unknown
    notice or another device); a repeat changes nothing; audited `monitor.notice`."""
    found = connection.execute(
        "SELECT n.owner_id, n.delivered_at, n.event, t.id, t.org_id, t.wg_id, t.owner_id, t.state, t.state_reason"
        " FROM hub.monitor_notice n JOIN hub.task t ON t.id = n.task_id WHERE n.id = %s FOR UPDATE OF n",
        (notice,),
    ).fetchone()
    if found is None:
        raise HubError("not_found")
    serving = _serving(connection, found[0])
    if serving is None or serving[1] != device:
        raise HubError("not_found")
    if found[1] is not None:
        unchanged()
        return
    connection.execute(
        "UPDATE hub.monitor_notice SET delivered_at = %s, delivered_by = %s WHERE id = %s", (now, device, notice)
    )
    task = TaskRow(*found[3:])
    detail = {"notice_id": str(notice), "event": found[2]}
    audit(connection, Actor("device", device), "monitor.notice", task, now, detail=detail, device_id=device)
