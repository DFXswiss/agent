"""Durable, content-free session pings (03-api.md sections 4.9, 6.1, 6.2; 02-data-model.md section 2.6; ADR-020).

A new whiteboard entry sent with `notify:true` pings the active sessions in its scope - org level: every session of the
org; workgroup level: of the workgroup; task level: of the task. "Active" means not `stopping`, `stopped` or `failed`:
a stopping session ends without a further turn and would never deliver the notice. `create_whiteboard_pings` writes one
`session_ping` row per session (kind `whiteboard.entry`, the level, `ref` = the entry) in the storing transaction; a
session that has no device yet keeps its row and gets it with its device's state once it is placed.

After the commit `ping_hints` names, for every device that runs one of those sessions, the hint `ping {org_id, wg_id?,
task_id?, level, entry_id}` (one per device; the runner pings its own sessions in scope, 05-runner.md section 9). The
hub never queues hints: an offline device finds the rows in the `pings` section of `GET /v1/device/state`
(`undelivered`) and the runner marks each delivered ping with the outbox audit item `ping.delivered` (outbox area).
"""

from __future__ import annotations

from datetime import datetime
from typing import Any
from uuid import UUID

import psycopg

from agent_hub.crypto.encoding import format_time
from agent_hub.crypto.ids import uuid7
from agent_hub.db import kept
from agent_hub.db.kept import Read
from agent_hub.whiteboards.projection import ENTRY, ORG, TASK, BoardEvent

Connection = psycopg.Connection[Any]
INACTIVE = ("stopping", "stopped", "failed")
"""Session states that are not pinged."""
FINAL = ("stopped", "failed")
"""Session states whose undelivered pings are no longer listed."""
STATE_LIMIT = 1000
"""At most this many undelivered pings in one device state (chosen by `undelivered_read`)."""
TURNING_SHARE = 4
"""One part in this many of a full page goes through the pings the rest of the page leaves out (`undelivered_read`)."""
TURN_SECONDS = 90
"""How long that part shows the same pings. A runner reads 30 seconds after the end of its last run
(`agent_runner.reconcile.engine.PERIOD_S`, a test compares them), so with runs of up to a minute it reads in every turn,
whatever the distance between its reads is."""


def _scope_clause(level: str) -> str:
    if level == ORG:
        return "org_id = %s"
    return "wg_id = %s AND task_id = %s" if level == TASK else "wg_id = %s"


def _scope_ids(event: BoardEvent) -> tuple[UUID | None, ...]:
    if event.level == ORG:
        return (event.org_id,)
    return (event.wg_id, event.task_id) if event.level == TASK else (event.wg_id,)


def create_whiteboard_pings(connection: Connection, event: BoardEvent) -> int:
    """One `session_ping` row per active session in the scope of the entry; the number of rows."""
    sessions = connection.execute(
        f"SELECT id FROM hub.session WHERE {_scope_clause(event.level)} AND state <> ALL(%s) ORDER BY id",
        (*_scope_ids(event), list(INACTIVE)),
    ).fetchall()
    millis = int(event.received_at.timestamp() * 1000)
    for (session,) in sessions:
        connection.execute(
            "INSERT INTO hub.session_ping (id, session_id, kind, level, ref, created_at)"
            " VALUES (%s, %s, %s, %s, %s, %s)",
            (uuid7(millis), session, ENTRY, event.level, str(event.ref), event.received_at),
        )
    return len(sessions)


def hint_body(level: str, org_id: UUID, wg_id: UUID | None, task_id: UUID | None, entry_id: UUID) -> dict[str, Any]:
    """The body of the `ping` hint (`wg_id` below the org level, `task_id` on the task level)."""
    body: dict[str, Any] = {"org_id": str(org_id), "level": level, "entry_id": str(entry_id)}
    if level != ORG:
        body["wg_id"] = str(wg_id)
    if level == TASK:
        body["task_id"] = str(task_id)
    return body


def ping_hints(connection: Connection, entry_id: UUID) -> list[tuple[UUID, dict[str, Any]]]:
    """`(device, hint body)` for every device with an undelivered ping of the entry, sorted by device."""
    rows = connection.execute(
        "SELECT DISTINCT s.device_id, w.level, w.org_id, w.wg_id, w.task_id FROM hub.session_ping p"
        " JOIN hub.session s ON s.id = p.session_id JOIN hub.whiteboard_entry w ON w.id = %s"
        " WHERE p.kind = %s AND p.ref = %s AND p.delivered_at IS NULL AND s.device_id IS NOT NULL"
        " AND s.state <> ALL(%s) ORDER BY s.device_id",
        (entry_id, ENTRY, str(entry_id), list(INACTIVE)),
    ).fetchall()
    return [(device, hint_body(level, org, wg, task, entry_id)) for device, level, org, wg, task in rows]


def asker_hints(connection: Connection, ref: str) -> list[tuple[UUID, dict[str, Any]]]:
    """`(device, hint body)` for the undelivered pings of `ref` of sessions outside the entry's own task - the session
    that captured the task with `person.request` (ADR-351): the hint names the session's own task, so its runner finds
    the session in scope and fetches the durable ping. Sorted by device."""
    rows = connection.execute(
        "SELECT DISTINCT s.device_id, s.org_id, s.wg_id, s.task_id FROM hub.session_ping p"
        " JOIN hub.session s ON s.id = p.session_id WHERE p.kind = %s AND p.level = %s AND p.ref = %s"
        " AND p.delivered_at IS NULL AND s.device_id IS NOT NULL AND s.state <> ALL(%s)"
        " AND NOT EXISTS (SELECT 1 FROM hub.whiteboard_entry w WHERE w.id::text = p.ref AND w.task_id = s.task_id)"
        " ORDER BY s.device_id",
        (ENTRY, TASK, ref, list(INACTIVE)),
    ).fetchall()
    return [(device, hint_body(TASK, org, wg, task, UUID(ref))) for device, org, wg, task in rows]


def undelivered_read(device_id: UUID, now: datetime) -> Read:
    """The read of `undelivered`. A ping the hub only keeps, since the device told its working session itself (attempt
    0, `agent_hub.notifications.steps`), is not listed: the device has it already. Once the hub gave it up it is listed
    like every other one: its device stayed away before the hub asked once, so perhaps no device ever had it, and one
    that has it takes the same ID for the same ping.

    A full page is shared, so that no kind of ping and no session hides another one for good (ADR-4685, section 4):

    - Last (`later`) come the wakes the hub gave up and every ping of a session that holds its prompts on purpose
      (`steps.holds_sql`). Neither has an end of its own, and nobody takes them now. When the hold ends, the job asks
      for the wake and the ping is among the first.
    - Before and among these, wakes and whiteboard pings take turns (`place`), so each has half of a full page and the
      room the other one leaves. The ping that an open step of the session was closed counts as a wake, as it does for
      the runner (`agent_runner.pings.wake`): its kind is the whiteboard's, its `ref` the task and no entry
      (`agent_hub.notifications.rules.ping_asker`).
    - Of each kind every session has its turn (`turn`): the second ping of one comes after the first of every other. A
      resting session reads a whiteboard ping only with its next prompt, so in the same turn the others go first.
    - Then the newest first: the device stores a ping it was sent once, so the newest is the one it may not know yet.

    That order alone would list the same page for ever while nobody acknowledges it: the sessions may rest or find no
    room. So it fills only the front of a full page, and the last part (`TURNING_SHARE`) goes through all the pings the
    front leaves out, whatever their kind, the oldest first: every `TURN_SECONDS` the next ones. A round has as many
    turns as they need and shows each of them, so a device that reads at least once per turn gets each within two rounds
    while the pings left out stay the same. Each round starts at another place, taken from the hash of its number: a
    device that reads less often, even once per round, does not meet the same turn for ever, but has no such bound. One
    listing is enough, since the device keeps what it was sent. Which ones it shows follows from the time alone: nothing
    is written for it, and every hub process, also after a restart, goes on with the same round.

    The page itself is sorted as before: the wakes the hub still tries, the whiteboard pings, the wakes it gave up, each
    oldest first."""
    from agent_hub.failover import watchdog  # noqa: PLC0415 - as in `steps.holds_sql`
    from agent_hub.notifications import steps  # noqa: PLC0415 - it imports this module

    turning = STATE_LIMIT // TURNING_SHARE
    return Read(
        "SELECT f.id, f.session_id, f.kind, f.level, f.ref, f.created_at FROM (SELECT r.*, GREATEST(r.total"
        " - %(front)s, 1) AS waiting, row_number() OVER (PARTITION BY r.nth > %(front)s ORDER BY r.created_at, r.id)"
        " - 1 AS waits FROM (SELECT o.*, row_number() OVER (ORDER BY o.later, o.place, o.entry) AS nth,"
        " count(*) OVER () AS total FROM (SELECT t.*, row_number() OVER"
        " (PARTITION BY t.later, t.entry ORDER BY t.turn, t.entry AND t.rests, t.created_at DESC, t.id DESC) AS place"
        " FROM (SELECT p.id, p.session_id, p.kind, p.level, p.ref, p.created_at, e.entry,"
        " s.state = ANY(%(rests)s) AS rests, p.gave_up_at IS NOT NULL AS gave_up,"
        f" p.gave_up_at IS NOT NULL OR {steps.holds_sql()} AS later,"
        " row_number() OVER (PARTITION BY p.session_id, e.entry, p.gave_up_at IS NOT NULL"
        " ORDER BY p.created_at DESC, p.id DESC) AS turn"
        " FROM hub.session_ping p JOIN hub.session s ON s.id = p.session_id"
        " CROSS JOIN LATERAL (SELECT p.kind = %(entry)s AND NOT EXISTS (SELECT 1 FROM hub.task c WHERE c.id ="
        " CASE WHEN p.kind = %(entry)s AND p.level = 'task' THEN p.ref::uuid END) AS entry OFFSET 0) e"
        " WHERE s.device_id = %(device)s"
        " AND p.delivered_at IS NULL AND (p.attempts IS DISTINCT FROM 0 OR p.gave_up_at IS NOT NULL)"
        " AND s.state <> ALL(%(final)s)) t) o) r) f"
        # a round has the turns that all that wait need, `turning` of them at each, and starts at a hashed place
        " CROSS JOIN LATERAL (SELECT (f.waiting - 1) / GREATEST(%(turning)s, 1) + 1 AS turns) n"
        " CROSS JOIN LATERAL (SELECT mod(%(now_turn)s::bigint"
        " + (hashint8(%(now_turn)s::bigint / n.turns)::bigint & 2147483647), n.turns) AS place) w"
        " WHERE f.nth <= %(front)s"
        " OR mod(f.waits + f.waiting - %(turning)s * w.place, f.waiting) < %(turning)s"
        " ORDER BY f.gave_up, f.entry, f.created_at, f.id",
        {
            "device": device_id,
            "now": now,
            "final": list(FINAL),
            "rests": list(steps.RESTS),
            "holding": list(watchdog.HOLDING_REASONS),
            "entry": ENTRY,
            "front": STATE_LIMIT - turning,
            "turning": turning,
            "now_turn": int(now.timestamp()) // TURN_SECONDS,
        },
    )


def undelivered(connection: Connection, device_id: UUID, now: datetime) -> list[dict[str, Any]]:
    """The undelivered pings of the sessions on the device that have not ended, at most `STATE_LIMIT`, chosen and
    sorted as `undelivered_read` says."""
    rows = kept.rows(connection, undelivered_read(device_id, now))
    return [
        {
            "ping_id": str(ping),
            "session_id": str(session),
            "kind": kind,
            "level": level,
            "ref": ref,
            "created_at": format_time(created_at),
        }
        for ping, session, kind, level, ref, created_at in rows
    ]
