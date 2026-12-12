"""The notices of monitors to their owner's hosted orchestrator (ADR-940 section 7, P3; `hub.monitor_notice`, hub
migration `20261211195311_monitor_notice`).

The owner's hosted orchestrator gets every monitor report as a platform prompt of its session, so the user hears of it
over the orchestrator's Telegram channel (ADR-706) without a second channel. The hub orders one notice per event and
never reads content (ADR-940 section 5): a notice names the task and the event only. A notice is ordered only while
the owner has a hosted orchestrator (`order`); without one, the in-app notification `monitor.alert` and its push are
the owner's only channel, and nothing piles up for an orchestrator that may never come.

- **Brakes, stale, recovered** (`order`): where the monitor writes its in-app notification `monitor.alert`
  (`agent_hub.monitor.store.alert`), one notice with the same event (`degraded`, `stale`, `wake_cap`, `cost_cap`,
  `recovered`) for the task's owner.
- **The end of a turn** (`turn_ended`, on the signal `task.state` with `idle`): a turn of a monitor's main session
  that a monitor wake started (a wake delivered to it) or that the orchestrator's own prompt started (`asked`: a
  prompt the agent of the task owner's own hosted orchestrator session wrote to the task, `hub.monitor.asked_at`;
  another member's orchestrator never counts) orders one notice `turn_end` - once per such start: only when the
  newest of those starts is later than the task's newest `turn_end` notice. The monitor's row is locked first, so two
  ends at once order one notice. A wake's start is the hub's time of the device's report of its delivery, which comes
  after the prompt: a turn that ended before that report is caught by the report itself (`wake_delivered`: the task
  went idle after the wake was ordered and is idle now), through the same check, so the notice is never lost and
  ordered once.
- **Delivery** (`listed`, `delivered`): the section `monitor` of the device state lists, for every owner whose hosted
  orchestrator's newest main session is live on the requesting device (the owners are taken from the hosted
  orchestrator sessions on that device, never from a scan of all notices), the newest undelivered notice of each of
  the owner's tasks, oldest first: a newer event of a task supersedes its older undelivered ones. The device hands
  an owner's listed notices to the session as one platform prompt (one turn of the orchestrator, not one per notice)
  and reports them with one report (`PUT /v1/device/monitor/notices/{notice}`: the newest listed notice in the path,
  all listed ones in the body): each listed notice is delivered together with the older undelivered notices of its
  task that it superseded (`delivered_by` the device, audited `monitor.notice` per listed notice with the number it
  superseded). An owner whose orchestrator session is not live gets nothing yet: the notice waits (it is never
  dropped, rule E-66). A repeat of the report changes nothing. The device finds a notice at its next look at the
  device state; the end of a turn also tells it at once (`devices_of`, `agent_hub.monitorops.signals`).

Every function runs in the caller's transaction.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any, cast
from uuid import UUID

import psycopg

from agent_hub.agents import hosted
from agent_hub.agents.hosted_rows import ROWS
from agent_hub.audit.chain import ACTING_AGENT
from agent_hub.audit.recorder import unchanged
from agent_hub.crypto.ids import uuid7
from agent_hub.errors import HubError
from agent_hub.sessions.derive import IDLE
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


def order(connection: Connection, task: TaskRow, event: str, now: datetime) -> UUID | None:
    """One notice of `event` about the task for its owner while the owner has a hosted orchestrator (module
    docstring); its ID, None without an orchestrator."""
    if connection.execute(f"SELECT 1 FROM {ROWS} h WHERE h.user_id = %s", (task.owner_id,)).fetchone() is None:
        return None
    notice = UUID(uuid7())
    connection.execute(
        "INSERT INTO hub.monitor_notice (id, task_id, owner_id, event, ordered_at) VALUES (%s, %s, %s, %s, %s)",
        (notice, task.id, task.owner_id, event, now),
    )
    return notice


def asked(connection: Connection, task_id: UUID, now: datetime) -> bool:
    """A prompt of the request's acting agent was stored for the task (`agent_hub.tasks.service.add_prompt`): when that
    agent is the agent of a main session of the task owner's own hosted orchestrator and the task is a monitor, its
    time is the monitor's `asked_at` (module docstring); whether it was."""
    agent = ACTING_AGENT.get()
    if agent is None:
        return False
    owned = connection.execute(
        f"SELECT 1 FROM hub.agent a JOIN hub.session s ON s.id = a.session_id JOIN {ROWS} h ON h.task_id = s.task_id"
        " JOIN hub.task t ON t.id = %s WHERE a.id = %s AND s.depth = 0 AND h.user_id = t.owner_id"
        " AND a.user_id = t.owner_id",
        (task_id, agent),
    ).fetchone()
    if owned is None:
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


def wake_delivered(connection: Connection, task_id: UUID, ordered_at: datetime, now: datetime) -> UUID | None:
    """The device reported a wake delivered (`agent_hub.monitor.store.delivered`, its `delivered_at` is `now`). The
    device reports after the prompt, so a short turn - or a late report - can end before it: the end then found no
    start and ordered nothing. When the task went idle after the wake was ordered (a `task_transition` to `idle`) and
    is idle now, that turn has ended: the same check as at an end (`turn_ended`, under the monitor's row lock) orders
    its notice `turn_end` now, once; its ID."""
    ended = connection.execute(
        "SELECT t.state = %s AND EXISTS (SELECT 1 FROM hub.task_transition tt WHERE tt.task_id = t.id"
        " AND tt.state = %s AND tt.at > %s) FROM hub.task t WHERE t.id = %s",
        (IDLE, IDLE, ordered_at, task_id),
    ).fetchone()
    if not cast(tuple[Any], ended)[0]:
        return None
    return turn_ended(connection, task_id, now)


_ON_DEVICE = (
    f"SELECT DISTINCT h.user_id FROM {ROWS} h JOIN hub.session s ON s.task_id = h.task_id"
    " WHERE s.depth = 0 AND s.device_id = %s AND s.state = ANY(%s) ORDER BY h.user_id"
)
"""The owners with a hosted orchestrator's main session live on the device (`listed` then checks it is the newest)."""
_NEWEST_PER_TASK = (
    "SELECT n.id, n.task_id, t.number, n.event FROM (SELECT DISTINCT ON (task_id) id, task_id, event, ordered_at"
    " FROM hub.monitor_notice WHERE owner_id = %s AND delivered_at IS NULL"
    " ORDER BY task_id, ordered_at DESC, id DESC) n JOIN hub.task t ON t.id = n.task_id"
    " ORDER BY n.ordered_at, n.id LIMIT %s"
)
"""The newest undelivered notice of each of the owner's tasks, oldest first (it supersedes the older ones)."""


def listed(connection: Connection, device: UUID) -> list[dict[str, Any]]:
    """The notices this device is to hand to an owner's hosted orchestrator, one prompt per session (module
    docstring)."""
    owners = connection.execute(_ON_DEVICE, (device, list(LIVE))).fetchall()
    found: list[dict[str, Any]] = []
    for (owner,) in owners:
        session = _serving(connection, owner)
        if session is None or session[1] != device:
            continue
        rows = connection.execute(_NEWEST_PER_TASK, (owner, LIST_MAX)).fetchall()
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


def delivered(connection: Connection, key: UUID, listed_ids: list[UUID], device: UUID, now: datetime) -> None:
    """The device that serves the owner's hosted orchestrator delivered the listed notices `listed_ids` of one owner as
    one prompt; `key` is the newest of them (the path of the report). Each one is delivered with the older undelivered
    notices of its task it superseded (module docstring). `404 not_found` for an unknown notice, notices of several
    owners, a key outside the list or another device; a repeat changes nothing; audited `monitor.notice` per listed
    notice."""
    ids = sorted(set(listed_ids))
    found = connection.execute(
        "SELECT n.id, n.owner_id, n.delivered_at, n.event, n.ordered_at, t.id, t.org_id, t.wg_id, t.owner_id, t.state,"
        " t.state_reason FROM hub.monitor_notice n JOIN hub.task t ON t.id = n.task_id WHERE n.id = ANY(%s::uuid[])"
        " ORDER BY n.ordered_at, n.id FOR UPDATE OF n",
        (ids,),
    ).fetchall()
    owners = {row[1] for row in found}
    if key not in ids or len(found) != len(ids) or len(owners) != 1:
        raise HubError("not_found")
    serving = _serving(connection, owners.pop())
    if serving is None or serving[1] != device:
        raise HubError("not_found")
    changed = False
    for notice, owner, delivered_at, event, ordered_at, *task_row in found:
        if delivered_at is not None:
            continue
        superseded = connection.execute(
            "UPDATE hub.monitor_notice SET delivered_at = %s, delivered_by = %s WHERE owner_id = %s AND task_id = %s"
            " AND delivered_at IS NULL AND (ordered_at, id) <= (%s, %s)",
            (now, device, owner, task_row[0], ordered_at, notice),
        ).rowcount
        detail = {"notice_id": str(notice), "event": event, "delivery_id": str(key), "superseded": superseded - 1}
        task = TaskRow(*task_row)
        audit(connection, Actor("device", device), "monitor.notice", task, now, detail=detail, device_id=device)
        changed = True
    if not changed:
        unchanged()
