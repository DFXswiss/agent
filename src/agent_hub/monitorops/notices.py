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
- **The end of a turn** (`watched`, `turn_reported`; hub migration `20261212065926_monitor_turn_end`): the turn a
  monitor wake's prompt started, and the turn the orchestrator's own prompt started (`asked`: the newest prompt the
  agent of the task owner's own hosted orchestrator session wrote to the task, `hub.monitor.asked_event`; another
  member's orchestrator never counts), each orders one notice `turn_end` at its own end. The hub never sees which
  prompt a turn of the guest started - a prompt can wait behind another one, whose turn ends first - so the device
  that serves the task's main session tells it: the section `monitor` lists the watched turns of its tasks
  (`turns`: a delivered wake whose turn end is not reported, the newest asked prompt whose turn end is not
  reported), and the device reports the end of exactly the turn that prompt started
  (`PUT /v1/device/tasks/{task}/monitor/turns/{ref}`, `ref` the wake or the prompt). The first report sets
  `turn_ended_at` or `asked_ended_at` under the monitor's row lock and orders the notice (audited `monitor.turn`); a
  repeat changes nothing.
  Until the report the turn stays listed, so its notice is never lost.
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
  device state; the report of a turn's end also tells it at once (`devices_of`).

Every function runs in the caller's transaction.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any
from uuid import UUID

import psycopg

from agent_hub.agents import hosted
from agent_hub.agents.hosted_rows import ROWS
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


def asked(connection: Connection, task_id: UUID, prompt_id: UUID, now: datetime) -> bool:
    """A prompt of the request's acting agent was stored for the task (`agent_hub.tasks.service.add_prompt`, `prompt_id`
    its event): when that agent is the agent of a main session of the task owner's own hosted orchestrator and the
    task is a monitor, it is the monitor's `asked_event` with its time `asked_at`, its turn not ended yet (module
    docstring); whether it was."""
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
        "UPDATE hub.monitor m SET asked_at = %s, asked_event = %s, asked_ended_at = NULL FROM hub.task t"
        f" WHERE m.task_id = %s AND t.id = m.task_id AND {ACTIVE}",
        (now, prompt_id, task_id),
    ).rowcount
    return changed == 1


_SERVED = (
    "(SELECT s.device_id FROM hub.session s WHERE s.task_id = t.id AND s.depth = 0 AND s.device_id IS NOT NULL"
    " AND s.state = ANY(%s) ORDER BY s.created_at DESC, s.id DESC LIMIT 1) = %s"
)
"""The task's newest live main session is on the device (as the wakes of the section)."""
_WATCHED = (
    "SELECT task_id, kind, ref FROM (SELECT w.task_id, 'wake' AS kind, w.id AS ref, w.delivered_at AS since"
    " FROM hub.monitor_wake w JOIN hub.task t ON t.id = w.task_id WHERE w.delivered_at IS NOT NULL"
    f" AND w.cancelled_at IS NULL AND w.turn_ended_at IS NULL AND t.wg_id = ANY(%s::uuid[]) AND {ACTIVE}"
    f" AND {_SERVED} UNION ALL SELECT m.task_id, 'asked', m.asked_event, m.asked_at FROM hub.monitor m"
    " JOIN hub.task t ON t.id = m.task_id WHERE m.asked_event IS NOT NULL AND m.asked_ended_at IS NULL"
    f" AND t.wg_id = ANY(%s::uuid[]) AND {ACTIVE} AND {_SERVED}) w ORDER BY since, ref LIMIT %s"
)


def watched(connection: Connection, device: UUID, wgs: list[str], live: list[str]) -> list[dict[str, Any]]:
    """The turns whose end the device is to report, oldest first (module docstring): `{task_id, kind, ref}`, `kind`
    `wake` (`ref` the wake) or `asked` (`ref` the orchestrator's prompt), for tasks of the workgroups `wgs` whose newest
    main session in a state of `live` is on the device."""
    rows = connection.execute(_WATCHED, (wgs, live, device, wgs, live, device, LIST_MAX)).fetchall()
    return [{"task_id": str(task), "kind": kind, "ref": str(ref)} for task, kind, ref in rows]


def turn_reported(connection: Connection, task: TaskRow, ref: UUID, device: UUID, now: datetime) -> UUID | None:
    """The device reported the end of the turn the wake or the orchestrator's prompt `ref` started (module docstring):
    the notice `turn_end` once, its ID (None for a repeat, or without an orchestrator), audited `monitor.turn`;
    `404 not_found` for a task that is no active monitor and for a `ref` that is neither a delivered wake of the task
    nor its newest asked prompt."""
    found = connection.execute(
        "SELECT m.asked_event, m.asked_ended_at FROM hub.monitor m JOIN hub.task t ON t.id = m.task_id"
        f" WHERE m.task_id = %s AND {ACTIVE} FOR UPDATE OF m",
        (task.id,),
    ).fetchone()
    if found is None:
        raise HubError("not_found")
    wake = connection.execute(
        "SELECT turn_ended_at FROM hub.monitor_wake WHERE id = %s AND task_id = %s AND delivered_at IS NOT NULL"
        " AND cancelled_at IS NULL FOR UPDATE",
        (ref, task.id),
    ).fetchone()
    if wake is None and found[0] != ref:
        raise HubError("not_found")
    if (found[1] if wake is None else wake[0]) is not None:
        unchanged()
        return None
    if wake is None:
        connection.execute("UPDATE hub.monitor SET asked_ended_at = %s WHERE task_id = %s", (now, task.id))
    else:
        connection.execute("UPDATE hub.monitor_wake SET turn_ended_at = %s WHERE id = %s", (now, ref))
    notice = order(connection, task, TURN_END, now)
    detail = {
        "kind": "asked" if wake is None else "wake",
        "ref": str(ref),
        "notice_id": None if notice is None else str(notice),
    }
    audit(connection, Actor("device", device), "monitor.turn", task, now, detail=detail, device_id=device)
    return notice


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
