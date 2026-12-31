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
  that serves the session the prompt went to tells it. A watch belongs to that one session (`turn_session` of the
  wake, set with its delivery; `asked_session` of the asked prompt, set by `asked_to` when the prompt is routed): the
  section `monitor` lists a watched turn (`turns`: a delivered wake, the newest asked prompt, each whose end is not
  told) only to the device of that session and only while that session is live, and the device reports the end of
  exactly the turn that prompt started (`PUT /v1/device/tasks/{task}/monitor/turns/{ref}`, `ref` the wake or the
  prompt). The first report sets `turn_ended_at` or `asked_ended_at` (reason `reported`) under the monitor's row lock
  and orders the notice (audited `monitor.turn`); a repeat changes nothing. A session that has ended (`stopped` or
  `failed`; never one that starts, resumes or stops) without a report can never report: the sweep of the monitor
  (`close_ended`, under the task's and the monitor's lock) moves the orchestrator's prompt's watch to the session that
  took the task over (the next session of a move, `moved_from`, or of a failover, `failover_of`, which get the task's
  prompts), and ends every other watch of it with the reason `session_ended` and still orders the notice - told rather
  than lost; the orchestrator reads the task's last answer. A wake's prompt is that session's own and never goes
  along. So the list holds only watches of live sessions, and no watch is ever lost or keeps another task's place.
- **Delivery** (`listed`, `delivered`): the hub's notices of `agent_hub.notices` (ADR-1316 P4; `GET /v1/device/notices`,
  which also writes their text) list, for every owner whose hosted orchestrator's newest main session is live on the
  requesting device (the owners are taken from the hosted
  orchestrator sessions on that device, never from a scan of all notices), the newest undelivered notice of each of
  the owner's tasks, oldest first: a newer event of a task supersedes its older undelivered ones. The device hands
  an owner's listed notices to the session as one platform prompt (one turn of the orchestrator, not one per notice)
  and reports them with one report (`POST /v1/device/notices/{notice}`: the newest listed notice in the path, all
  listed ones in `covers`): each listed notice is delivered together with the older undelivered notices of its
  task that it superseded (`delivered_by` the device, audited `monitor.notice` per listed notice with the number it
  superseded). An owner whose orchestrator session is not live gets nothing yet: the notice waits (it is never
  dropped, rule E-66). A `turn_end` also waits while the live session does not serve the orchestrator's tools
  (`hosted.connected`: no active agent of the owner, or its claim missing in the VM - a session the monitor sweep
  placed runs so until the owner's browser approves its agent, ADR-320 section 2): its line asks the orchestrator to
  read the task's answer with `task show`, which such a session cannot, and before 2026-12-22 it answered "the tools
  are missing" over Telegram and the notice was delivered and gone. The other events and the dead-man messages need
  no read and are listed as before; a newer event of the task supersedes a waiting `turn_end` as any older notice. A
  repeat of the report changes nothing. The device finds a notice at its next fetch; the
  report of a turn's end and the sweep also tell it at once (`devices_of`, the hint `notice_now`).
- **The dead-man messages** (ADR-1495 section 2; `agent_hub.monitorops.messages`, channel `orchestrator`): the owner's
  open messages are listed with the owner's notices, in the same order by their time, and reported with them (their
  IDs in `covers`; the key of the prompt is the newest listed item, notice or message). They live in their own table:
  a notice never supersedes a message and a message never supersedes a notice, so a `turn_end` never swallows a
  `down` and the reverse; every listed message is set `delivered` with the report (`delivered`). While the owner's
  orchestrator session is not live, the monitor sweep places it again (`agent_hub.monitorops.orchestrator`).

Every function runs in the caller's transaction.
"""

from __future__ import annotations

from collections import Counter
from datetime import datetime
from typing import Any
from uuid import UUID

import psycopg

from agent_hub.agents import hosted
from agent_hub.agents.hosted_rows import ROWS
from agent_hub.audit.chain import ACTING_AGENT, append_audits
from agent_hub.audit.recorder import unchanged
from agent_hub.crypto.ids import uuid7
from agent_hub.db.kept import Read
from agent_hub.errors import HubError
from agent_hub.monitorops import messages
from agent_hub.sessions.derive import FINAL
from agent_hub.sessions.taskstate import Actor, TaskRow, audit, audit_row

Connection = psycopg.Connection[Any]
TURN_END = "turn_end"
EVENTS = ("degraded", "stale", "wake_cap", "cost_cap", "recovered", TURN_END)
LIVE = messages.LIVE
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
        "UPDATE hub.monitor m SET asked_at = %s, asked_event = %s, asked_session = NULL, asked_ended_at = NULL,"
        f" asked_end_reason = NULL FROM hub.task t WHERE m.task_id = %s AND t.id = m.task_id AND {ACTIVE}",
        (now, prompt_id, task_id),
    ).rowcount
    return changed == 1


def asked_to(connection: Connection, task_id: UUID, prompt_id: UUID, session_id: UUID) -> None:
    """The stored prompt `prompt_id` goes to the main session `session_id` (`agent_hub.tasks.service.add_prompt`): when
    it is the monitor's asked prompt, its turn is watched in that session (module docstring)."""
    connection.execute(
        "UPDATE hub.monitor SET asked_session = %s WHERE task_id = %s AND asked_event = %s AND asked_session IS NULL",
        (session_id, task_id, prompt_id),
    )


_LIVE_HERE = "EXISTS (SELECT 1 FROM hub.session s WHERE s.id = {column} AND s.device_id = %s AND s.state = ANY(%s))"
"""The session of a watch is live on the device."""
_WATCHED = (
    "SELECT task_id, kind, ref FROM (SELECT w.task_id, 'wake' AS kind, w.id AS ref, w.delivered_at AS since"
    " FROM hub.monitor_wake w JOIN hub.task t ON t.id = w.task_id WHERE w.delivered_at IS NOT NULL"
    f" AND w.cancelled_at IS NULL AND w.turn_ended_at IS NULL AND t.wg_id = ANY(%s::uuid[]) AND {ACTIVE}"
    f" AND {_LIVE_HERE.format(column='w.turn_session')}"
    " UNION ALL SELECT m.task_id, 'asked', m.asked_event, m.asked_at FROM hub.monitor m"
    " JOIN hub.task t ON t.id = m.task_id WHERE m.asked_event IS NOT NULL AND m.asked_ended_at IS NULL"
    f" AND t.wg_id = ANY(%s::uuid[]) AND {ACTIVE} AND {_LIVE_HERE.format(column='m.asked_session')})"
    " w ORDER BY since, ref LIMIT %s"
)


def watched_read(device: UUID, wgs: list[str], live: list[str]) -> Read:
    """The read of `watched`."""
    return Read(_WATCHED, (wgs, device, live, wgs, device, live, LIST_MAX))


def watched(rows: list[Any]) -> list[dict[str, Any]]:
    """The turns whose end the device is to report, oldest first (module docstring): `{task_id, kind, ref}`, `kind`
    `wake` (`ref` the wake) or `asked` (`ref` the orchestrator's prompt), of tasks of the workgroups `wgs`, each only
    while the session it went to is in a state of `live` on the device (a watch of a session that ended is closed by
    `close_ended`, so it never holds a place of the list)."""
    return [{"task_id": str(task), "kind": kind, "ref": str(ref)} for task, kind, ref in rows]


def _ended(
    connection: Connection, task: TaskRow, watch: tuple[str, UUID], *, reason: str, actor: Actor, now: datetime
) -> UUID | None:
    """End the watch `(kind, ref)` with `reason`: the notice `turn_end`, audited `monitor.turn`; its ID."""
    kind, ref = watch
    if kind == "asked":
        connection.execute(
            "UPDATE hub.monitor SET asked_ended_at = %s, asked_end_reason = %s WHERE task_id = %s",
            (now, reason, task.id),
        )
    else:
        connection.execute(
            "UPDATE hub.monitor_wake SET turn_ended_at = %s, turn_end_reason = %s WHERE id = %s", (now, reason, ref)
        )
    notice = order(connection, task, TURN_END, now)
    detail = {"kind": kind, "ref": str(ref), "reason": reason, "notice_id": None if notice is None else str(notice)}
    device = actor.id if actor.kind == "device" else None
    audit(connection, actor, "monitor.turn", task, now, detail=detail, device_id=device)
    return notice


def turn_reported(connection: Connection, task: TaskRow, ref: UUID, device: UUID, now: datetime) -> UUID | None:
    """The device reported the end of the turn the wake or the orchestrator's prompt `ref` started (module docstring):
    the notice `turn_end` once, its ID (None for a repeat, or without an orchestrator), audited `monitor.turn`;
    `404 not_found` for a task that is no active monitor and for a `ref` that is neither a delivered wake of the task
    nor its newest asked prompt, and from a device other than the one of the session the watch belongs to."""
    found = connection.execute(
        "SELECT m.asked_event, m.asked_ended_at, m.asked_session FROM hub.monitor m JOIN hub.task t ON t.id = m.task_id"
        f" WHERE m.task_id = %s AND {ACTIVE} FOR UPDATE OF m",
        (task.id,),
    ).fetchone()
    if found is None:
        raise HubError("not_found")
    wake = connection.execute(
        "SELECT turn_ended_at, turn_session FROM hub.monitor_wake WHERE id = %s AND task_id = %s"
        " AND delivered_at IS NOT NULL AND cancelled_at IS NULL FOR UPDATE",
        (ref, task.id),
    ).fetchone()
    if wake is None and found[0] != ref:
        raise HubError("not_found")
    session = found[2] if wake is None else wake[1]
    served = connection.execute("SELECT device_id FROM hub.session WHERE id = %s", (session,)).fetchone()
    if served is None or served[0] != device:
        raise HubError("not_found")
    if (found[1] if wake is None else wake[0]) is not None:
        unchanged()
        return None
    kind = "asked" if wake is None else "wake"
    return _ended(connection, task, (kind, ref), reason=REPORTED, actor=Actor("device", device), now=now)


REPORTED = "reported"
SESSION_ENDED = "session_ended"
_FINAL = sorted(FINAL)
_SESSION_ENDED = "EXISTS (SELECT 1 FROM hub.session s WHERE s.id = {column} AND s.state = ANY(%s))"
"""The session of a watch has ended (`stopped` or `failed`, the hub's final states) - never one that starts, resumes or
stops."""
_SUCCESSOR = (
    "SELECT s.id, s.state = ANY(%s) FROM hub.session s WHERE s.depth = 0 AND (s.moved_from = %s OR s.failover_of = %s)"
    " ORDER BY s.created_at DESC, s.id DESC LIMIT 1"
)
"""The main session that took over an ended one: the next session of a move (`moved_from`) or of a failover
(`failover_of`), and whether it ended as well."""


def _taker(connection: Connection, session: UUID) -> tuple[UUID, bool] | None:
    """The newest session that took over the ended `session`, following each takeover, and whether it ended too; None
    when none took it over."""
    found: tuple[UUID, bool] | None = None
    while (row := connection.execute(_SUCCESSOR, (_FINAL, session, session)).fetchone()) is not None:
        found, session = (row[0], bool(row[1])), row[0]
        if not found[1]:
            break  # a taker created later than the one it took over: the chain only goes forward
    return found


def has_ended(connection: Connection, task_id: UUID) -> bool:
    """Whether a watch of the task's monitor waits for `close_ended`: its conditions, read without a lock (ADR-4716
    section 7)."""
    found = connection.execute(
        "SELECT EXISTS (SELECT 1 FROM hub.monitor_wake WHERE task_id = %s AND delivered_at IS NOT NULL"
        f" AND cancelled_at IS NULL AND turn_ended_at IS NULL AND {_SESSION_ENDED.format(column='turn_session')})"
        " OR EXISTS (SELECT 1 FROM hub.monitor WHERE task_id = %s AND asked_event IS NOT NULL"
        f" AND asked_ended_at IS NULL AND {_SESSION_ENDED.format(column='asked_session')})",
        (task_id, _FINAL, task_id, _FINAL),
    ).fetchone()
    return found is not None and bool(found[0])


def close_ended(connection: Connection, task: TaskRow, now: datetime) -> list[UUID]:
    """The sweep of the task's monitor (`agent_hub.monitor.store.sweep`, the task and the monitor locked): close every
    watch whose session has ended (`stopped` or `failed`) without a report - no device can report it any more - with
    the reason `session_ended`, and still order its notice `turn_end` (module docstring); a session that starts,
    resumes or stops is never ended here. The orchestrator's prompt goes with its task to the session that took the
    ended one over (the next session of a move or a failover, which the hub hands the task's prompts): its watch moves
    there (`asked_session`) and is closed only when no such session is left; a wake's prompt is one session's own and
    never goes along. The notices ordered."""
    wakes = connection.execute(
        "SELECT id FROM hub.monitor_wake WHERE task_id = %s AND delivered_at IS NOT NULL AND cancelled_at IS NULL"
        f" AND turn_ended_at IS NULL AND {_SESSION_ENDED.format(column='turn_session')} ORDER BY delivered_at, id"
        " FOR UPDATE",
        (task.id, _FINAL),
    ).fetchall()
    watches = [("wake", row[0]) for row in wakes]
    asked_row = connection.execute(
        "SELECT asked_event, asked_session FROM hub.monitor WHERE task_id = %s AND asked_event IS NOT NULL"
        f" AND asked_ended_at IS NULL AND {_SESSION_ENDED.format(column='asked_session')}",
        (task.id, _FINAL),
    ).fetchone()
    taker = None if asked_row is None else _taker(connection, asked_row[1])
    if taker is not None and not taker[1]:
        connection.execute("UPDATE hub.monitor SET asked_session = %s WHERE task_id = %s", (taker[0], task.id))
    elif asked_row is not None:
        watches.append(("asked", asked_row[0]))
    ordered = [_ended(connection, task, watch, reason=SESSION_ENDED, actor=Actor("hub"), now=now) for watch in watches]
    return [notice for notice in ordered if notice is not None]


_LIVE_LIST = ", ".join(f"'{state}'" for state in LIVE)
_ON_DEVICE = (
    f"SELECT DISTINCT h.user_id FROM {ROWS} h JOIN hub.session s ON s.task_id = h.task_id"
    f" WHERE s.depth = 0 AND s.device_id = %s AND s.state IN ({_LIVE_LIST}) ORDER BY h.user_id"
)
"""The owners with a hosted orchestrator's main session live on the device (`listed` then checks it is the newest);
the states as a literal list, so the read probes the partial index `session_device_live` (hub migration
`20261215221915_session_device_live`) instead of every session the device ever ran."""
_NEWEST_PER_TASK = (
    "SELECT n.id, n.task_id, t.number, n.event, n.ordered_at FROM (SELECT DISTINCT ON (task_id) id, task_id, event,"
    " ordered_at FROM hub.monitor_notice WHERE owner_id = %s AND delivered_at IS NULL"
    " ORDER BY task_id, ordered_at DESC, id DESC) n JOIN hub.task t ON t.id = n.task_id"
    " ORDER BY n.ordered_at, n.id LIMIT %s"
)
"""The newest undelivered notice of each of the owner's tasks, oldest first (it supersedes the older ones)."""


def _item(session: UUID, row: tuple[Any, ...], text: str | None = None) -> tuple[Any, ...]:
    """`(ordered_at, id, item)` of a listed notice or, with its `text`, a listed dead-man message."""
    key, task, number, event, ordered_at = row
    item = {
        "notice_id": str(key),
        "task_id": None if task is None else str(task),
        "task_number": number,
        "event": event,
        "session_id": str(session),
    }
    return ordered_at, key, item if text is None else {**item, "text": text}


def listed(connection: Connection, device: UUID) -> list[dict[str, Any]]:
    """The notices and dead-man messages this device is to hand to an owner's hosted orchestrator, one prompt per
    session, oldest first (module docstring)."""
    owners = connection.execute(_ON_DEVICE, (device,)).fetchall()
    found: list[dict[str, Any]] = []
    for (owner,) in owners:
        session = serving_owner(connection, owner)
        if session is None or session[1] != device:
            continue
        rows = connection.execute(_NEWEST_PER_TASK, (owner, LIST_MAX)).fetchall()
        if not hosted.connected(connection, session[0], owner):
            # without its agent tool the session cannot read the task's answer: the `turn_end` waits (rule E-66)
            rows = [row for row in rows if row[3] != TURN_END]
        items = [_item(session[0], row) for row in rows]
        for message, task, number, event, text, ordered_at in messages.orchestrator_open(connection, owner, LIST_MAX):
            items.append(_item(session[0], (message, task, number, event, ordered_at), text))
        found += [item for _at, _key, item in sorted(items, key=lambda entry: (entry[0], entry[1]))[:LIST_MAX]]
    return found[:LIST_MAX]


def serving_of(connection: Connection, notice: UUID) -> tuple[UUID, UUID] | None:
    """The hosted orchestrator's live main session and its device that are to take the notice or dead-man message now
    (None while the owner's orchestrator is not live, or for an unknown ID)."""
    found = connection.execute("SELECT owner_id FROM hub.monitor_notice WHERE id = %s", (notice,)).fetchone()
    owner = found[0] if found is not None else messages.orchestrator_owner(connection, notice)
    return None if owner is None else serving_owner(connection, owner)


def owner_devices(connection: Connection, owner: UUID) -> list[UUID]:
    """The device that is to hand the owner's notices and dead-man messages now (none while the owner's orchestrator
    is not live)."""
    serving = serving_owner(connection, owner)
    return [] if serving is None else [serving[1]]


def devices_of(connection: Connection, notice: UUID) -> list[UUID]:
    """The device that is to deliver the notice now (none while the owner's orchestrator is not live)."""
    serving = serving_of(connection, notice)
    return [] if serving is None else [serving[1]]


def serving_owner(connection: Connection, owner: UUID) -> tuple[UUID, UUID] | None:
    """The owner's hosted orchestrator's newest main session and its device while it is live."""
    newest = hosted.newest_main(connection, owner)
    if newest is None or newest[1] is None:
        return None
    state = connection.execute("SELECT state FROM hub.session WHERE id = %s", (newest[0],)).fetchone()
    if state is None or state[0] not in LIVE:
        return None
    return newest[0], newest[1]


def delivered(connection: Connection, key: UUID, listed_ids: list[UUID], device: UUID, now: datetime) -> None:
    """The device that serves the owner's hosted orchestrator delivered the listed notices and dead-man messages
    `listed_ids` of one owner as one prompt; `key` is the newest of them (the path of the report). Each notice is
    delivered with the older undelivered notices of its task it superseded, each message on its own (module
    docstring). The caller checked that the key's owner's live orchestrator session is the device's
    (`agent_hub.notices.monitor.outcome`, `serving_of`). `404 not_found` for an unknown ID, items of several owners or a
    key outside the list; a repeat changes nothing; audited `monitor.notice` per listed notice and `monitor.message`
    per listed message.

    The items are read without a lock first (`_listed_rows`): a repeat, whose items are all delivered, takes no row
    lock, so its transaction gets no transaction ID and its commit waits for no flush of the write-ahead log
    (ADR-1191). A delivered notice or message never becomes open again, so that answer holds. Only a report with an
    open item reads them again locked before it writes: a second report of the same items waits for the first and then
    finds them delivered."""
    ids = sorted(set(listed_ids))
    listed, open_messages = _listed_rows(connection, key, ids, lock=False)
    if listed or open_messages:
        listed, open_messages = _listed_rows(connection, key, ids, lock=True)
    if not listed and not open_messages:
        unchanged()
        return
    rows = []
    if listed:
        values = ([row[0] for row in listed], [row[5] for row in listed], [row[4] for row in listed], listed[0][1])
        taken = Counter(row[0] for row in connection.execute(_DELIVER, (*values, now, device)).fetchall())
        actor = Actor("device", device)
        for notice, _owner, _delivered_at, event, _ordered_at, *task_row in listed:
            superseded = taken[notice] - 1
            detail = {"notice_id": str(notice), "event": event, "delivery_id": str(key), "superseded": superseded}
            rows.append(audit_row(actor, "monitor.notice", TaskRow(*task_row), now, detail=detail, device_id=device))
    if open_messages:
        rows += messages.orchestrator_delivered(connection, open_messages, device, key, now)
    append_audits(connection, rows)  # one lock and one insert for every row (ADR-1191, ADR-1316 P4)


def _listed_rows(
    connection: Connection, key: UUID, ids: list[UUID], *, lock: bool
) -> tuple[list[tuple[Any, ...]], list[UUID]]:
    """The undelivered notices among `ids` with their task's row, and the IDs of the open orchestrator messages among
    them; with `lock` the notices' and messages' rows are taken (`delivered`). `404 not_found` for an unknown ID, items
    of several owners or a key outside the list."""
    found = connection.execute(_LISTED + (" FOR UPDATE OF n" if lock else ""), (ids,)).fetchall()
    held = messages.orchestrator_rows(connection, ids, lock=lock)
    owners = {row[1] for row in found} | {row[1] for row in held}
    if key not in ids or len(found) + len(held) != len(ids) or len(owners) != 1:
        raise HubError("not_found")
    return [row for row in found if row[2] is None], [row[0] for row in held if row[2] is None]


_LISTED = (
    "SELECT n.id, n.owner_id, n.delivered_at, n.event, n.ordered_at, t.id, t.org_id, t.wg_id, t.owner_id, t.state,"
    " t.state_reason FROM hub.monitor_notice n JOIN hub.task t ON t.id = n.task_id WHERE n.id = ANY(%s::uuid[])"
    " ORDER BY n.ordered_at, n.id"
)
"""The listed notices of a report with their task's row (`_listed_rows`)."""

_DELIVER = (
    "WITH l (notice, task, ordered) AS (SELECT * FROM unnest(%s::uuid[], %s::uuid[], %s::timestamptz[])),"
    " target AS (SELECT m.id, (SELECT l.notice FROM l WHERE l.task = m.task_id"
    " AND (m.ordered_at, m.id) <= (l.ordered, l.notice) ORDER BY l.ordered, l.notice LIMIT 1) AS notice"
    " FROM hub.monitor_notice m WHERE m.owner_id = %s AND m.task_id IN (SELECT task FROM l) AND m.delivered_at IS NULL)"
    " UPDATE hub.monitor_notice m SET delivered_at = %s, delivered_by = %s FROM target t"
    " WHERE m.id = t.id AND t.notice IS NOT NULL RETURNING t.notice"
)
"""Every undelivered notice of the owner's listed tasks up to a listed one, in one statement: each is taken by the
oldest listed notice of its task at or after it - the listed notice itself and the older ones it supersedes."""
