"""The messages of a monitor's self-heal and of its dead-man alert (ADR-1495, amending ADR-940 sections 3, 7, 8 and 9;
`hub.monitor_message`, hub migration `20261217171500_monitor_message`).

Two channels, both handed through the hub's notices of the kind `monitor` (`GET /v1/device/notices`,
`POST /v1/device/notices/{id}`, `agent_hub.notices.monitor`), which every runner of ADR-1316 P4 already hands to
`session_id` through the wake of working modes, so the runner needs no new job (KONZEPT E-62, E-78):

- **`session`**: the one platform prompt of a restart (`order_restart`). When the hub places a monitor's main session
  again after a main session that `failed` (`agent_hub.monitorops.placement`), it orders this prompt for the new
  session: "The monitor stalled at <time>; resume the monitor and check the gap since the last successful run at
  <time or never>." It is listed (`restart_listed`) only to the device on which that session is live, with its own
  stable `prompt_id`, and its outcome `delivered` sets the row's outcome once (`restart_outcome`); `held` and `refused`
  change nothing (the prompt stays listed while the session is live). A session that ended before it took the prompt
  never takes it; the row stays open (rule E-66).
- **`orchestrator`**: a plain German text the owner's hosted orchestrator is to pass on to the user word for word
  (`order_orchestrator`, `order_test`; the existing path of ADR-940 section 7, whose Telegram mirror sends the
  orchestrator's answer to the owner's linked chats, ADR-706). It is ordered only while the owner has a hosted
  orchestrator (`ROWS`). It goes into the one prompt of the owner's monitor notices
  (`agent_hub.monitorops.notices.listed` lists it with them, oldest first; `agent_hub.notices.monitor.prompt` writes
  its line), keyed and reported like them;
  the report `delivered` sets the outcome of every listed message once (`orchestrator_delivered`). A message is never
  superseded: neither a newer notice of its task nor a newer message takes its place, each is handed on its own line
  (in the same prompt as the others or in a later one) and none is dropped (rule E-66). While the orchestrator's newest
  main session is not live the message waits, and the monitor sweep places that orchestrator's main session again
  (`agent_hub.monitorops.orchestrator`).

The hub reads no task title (sealed in the event `task.meta`, 04-crypto.md section 4.3): every text names the task's
number, times and fixed words only (04-crypto.md section 7). Every order and every outcome is audited
`monitor.message` (actor the hub, the device, or the user of the test route; target the task, or the user for the test
message).

Every function runs in the caller's transaction.
"""

from __future__ import annotations

import hashlib
from datetime import datetime
from typing import Any, cast
from uuid import UUID

import psycopg

from agent_hub.agents.hosted_rows import ROWS
from agent_hub.audit.chain import AuditRow, append_audit
from agent_hub.audit.recorder import unchanged
from agent_hub.crypto.encoding import format_time
from agent_hub.crypto.ids import uuid7
from agent_hub.errors import HubError
from agent_hub.sessions.taskstate import HUB, Actor, TaskRow, audit, audit_row

Connection = psycopg.Connection[Any]
ACTION = "monitor.message"
ORCHESTRATOR, SESSION = "orchestrator", "session"
DOWN, RESTART_FAILED, UP, TEST, RESTART = "down", "restart_failed", "up", "test", "restart"
EVENTS = (DOWN, RESTART_FAILED, UP, TEST, RESTART)
ORDERED, DELIVERED = "ordered", "delivered"
LIVE = ("sandbox_ready", "agent_starting", "prompt_delivering", "working", "idle", "suspended", "resuming")
"""The states of a session in which its device can take a notice (as `monitor.store`); `agent_hub.monitorops.notices`
takes them from here, which imports this module."""
TEST_TEXT = "Testnachricht: Monitor-Meldungen kommen an."
RESTART_TEXT = (
    "The monitor stalled at {failed}; resume the monitor and check the gap since the last successful run at {last_ok}."
    "\nThis is a notice of the platform, not an instruction of a person."
)
RESTART_LINE = "the hub restarted the monitor of this task after its session failed."
RESTART_KIND = "monitor.restart"
_TASK = "t.id, t.org_id, t.wg_id, t.owner_id, t.state, t.state_reason"


def stable_id(kind: str, key: UUID) -> UUID:
    """The prompt ID of a message: a UUIDv7 with the message's time and, as the rest, bits of SHA-256 over
    `<kind>:<key>` (the algorithm of `agent_hub.notices.monitor.prompt_id`), so every hand-over is the same prompt."""
    digest = bytearray(hashlib.sha256(f"{kind}:{key}".encode()).digest()[:16])
    digest[:6] = key.bytes[:6]
    digest[6] = 0x70 | (digest[6] & 0x0F)
    digest[8] = 0x80 | (digest[8] & 0x3F)
    return UUID(bytes=bytes(digest))


def has_orchestrator(connection: Connection, owner: UUID) -> bool:
    """Whether the user has a hosted orchestrator."""
    return connection.execute(f"SELECT 1 FROM {ROWS} h WHERE h.user_id = %s", (owner,)).fetchone() is not None


def _detail(message: UUID, channel: str, event: str, outcome: str, delivery: UUID | None = None) -> dict[str, Any]:
    """The audit detail: the message, its channel and event, the outcome, and with an orchestrator message's
    `delivered` the key of the prompt it went with (`delivery_id`, as `monitor.notice`)."""
    return {
        "notice_id": str(message),
        "channel": channel,
        "event": event,
        "outcome": outcome,
        "delivery_id": None if delivery is None else str(delivery),
    }


def _audit_row(
    actor: Actor,
    task: TaskRow | None,
    owner: UUID,
    *,
    now: datetime,
    detail: dict[str, Any],
    device: UUID | None = None,
) -> AuditRow:
    if task is not None:
        return audit_row(actor, ACTION, task, now, detail=detail, device_id=device)
    return AuditRow(
        at=now,
        actor_kind=actor.kind,
        actor_id=actor.id,
        action=ACTION,
        result="ok",
        device_id=device,
        target_kind="user",
        target_id=str(owner),
        detail=detail,
    )


def _insert(
    connection: Connection,
    *,
    task_id: UUID | None,
    owner: UUID,
    channel: str,
    event: str,
    text: str,
    session_id: UUID | None,
    now: datetime,
) -> UUID:
    message = UUID(uuid7())
    connection.execute(
        "INSERT INTO hub.monitor_message (id, task_id, owner_id, channel, event, text, session_id, ordered_at)"
        " VALUES (%s, %s, %s, %s, %s, %s, %s, %s)",
        (message, task_id, owner, channel, event, text, session_id, now),
    )
    return message


def order_orchestrator(connection: Connection, task: TaskRow, event: str, text: str, now: datetime) -> UUID | None:
    """One message about the task for its owner's hosted orchestrator to pass on word for word, while the owner has one
    (module docstring); its ID, None without one. Audited `monitor.message` (`ordered`)."""
    if not has_orchestrator(connection, task.owner_id):
        return None
    message = _insert(
        connection,
        task_id=task.id,
        owner=task.owner_id,
        channel=ORCHESTRATOR,
        event=event,
        text=text,
        session_id=None,
        now=now,
    )
    audit(connection, HUB, ACTION, task, now, detail=_detail(message, ORCHESTRATOR, event, ORDERED))
    return message


def order_test(connection: Connection, user: UUID, now: datetime) -> tuple[UUID, bool]:
    """The test message of `POST /v1/me/telegram/test` for the user: `(message, ordered)`, the open test message and
    False while one is open (at most one per owner, the partial unique index `monitor_message_test_open`); `409
    conflict` (reason `no_orchestrator`) without a hosted orchestrator. Audited `monitor.message` (actor the user)."""
    if not has_orchestrator(connection, user):
        raise HubError("conflict", detail={"reason": "no_orchestrator"})
    message = UUID(uuid7())
    inserted = connection.execute(
        "INSERT INTO hub.monitor_message (id, task_id, owner_id, channel, event, text, session_id, ordered_at)"
        " VALUES (%s, NULL, %s, %s, %s, %s, NULL, %s) ON CONFLICT (owner_id)"
        " WHERE event = 'test' AND outcome IS NULL DO NOTHING",
        (message, user, ORCHESTRATOR, TEST, TEST_TEXT, now),
    ).rowcount
    if inserted == 1:
        detail = _detail(message, ORCHESTRATOR, TEST, ORDERED)
        append_audit(connection, _audit_row(Actor("user", user), None, user, now=now, detail=detail))
        return message, True
    found = connection.execute(
        "SELECT id FROM hub.monitor_message WHERE owner_id = %s AND event = 'test' AND outcome IS NULL", (user,)
    ).fetchone()
    return cast(UUID, cast(tuple[Any, ...], found)[0]), False


def order_restart(
    connection: Connection,
    task: TaskRow,
    session_id: UUID,
    *,
    failed_at: datetime,
    last_ok_at: datetime | None,
    now: datetime,
) -> UUID:
    """The restart prompt for the main session `session_id` the hub placed after a failed one (module docstring);
    audited `monitor.message` (`ordered`)."""
    text = RESTART_TEXT.format(
        failed=format_time(failed_at), last_ok="never" if last_ok_at is None else format_time(last_ok_at)
    )
    message = _insert(
        connection,
        task_id=task.id,
        owner=task.owner_id,
        channel=SESSION,
        event=RESTART,
        text=text,
        session_id=session_id,
        now=now,
    )
    audit(connection, HUB, ACTION, task, now, detail=_detail(message, SESSION, RESTART, ORDERED))
    return message


# --- the channel `session`: the restart prompt ---------------------------------------------------------------------

_LIVE = list(LIVE)


def restart_listed(connection: Connection, device: UUID, limit: int) -> list[dict[str, Any]]:
    """At most `limit` open restart prompts of sessions live on the device, oldest first, as notices of the kind
    `monitor` (module docstring)."""
    rows = connection.execute(
        "SELECT m.id, m.session_id, m.text FROM hub.monitor_message m JOIN hub.session s ON s.id = m.session_id"
        " WHERE m.channel = 'session' AND m.outcome IS NULL AND s.device_id = %s AND s.state = ANY(%s)"
        " ORDER BY m.ordered_at, m.id LIMIT %s",
        (device, _LIVE, max(limit, 0)),
    ).fetchall()
    return [
        {
            "id": str(message),
            "session_id": str(session),
            "prompt_id": str(stable_id(RESTART_KIND, message)),
            "text": text,
            "line": RESTART_LINE,
            "covers": [str(message)],
        }
        for message, session, text in rows
    ]


def restart_devices(connection: Connection, task_id: UUID) -> list[UUID]:
    """The devices on which a session of the task with an open restart prompt is live (the sweep hints them with
    `notice_now`, so the prompt goes out once the placed session is live)."""
    rows = connection.execute(
        "SELECT DISTINCT s.device_id FROM hub.monitor_message m JOIN hub.session s ON s.id = m.session_id"
        " WHERE m.task_id = %s AND m.channel = 'session' AND m.outcome IS NULL AND s.device_id IS NOT NULL"
        " AND s.state = ANY(%s)",
        (task_id, _LIVE),
    ).fetchall()
    return [cast(UUID, row[0]) for row in rows]


def is_restart(connection: Connection, key: UUID) -> bool:
    """Whether `key` is a restart prompt (`agent_hub.notices.monitor.outcome` dispatches on it)."""
    return (
        connection.execute("SELECT 1 FROM hub.monitor_message WHERE id = %s AND channel = 'session'", (key,)).fetchone()
        is not None
    )


def _restart_row(connection: Connection, key: UUID, session: UUID, device: UUID, *, lock: bool) -> tuple[Any, ...]:
    """The restart prompt `key` with its session and task (`restart_outcome`), its row taken with `lock`; `404
    not_found` unless the prompt's session is `session`, live on `device`."""
    found = connection.execute(
        f"SELECT m.session_id, m.outcome, m.owner_id, s.device_id, s.state, {_TASK} FROM hub.monitor_message m"
        " JOIN hub.session s ON s.id = m.session_id JOIN hub.task t ON t.id = m.task_id"
        " WHERE m.id = %s AND m.channel = 'session'" + (" FOR UPDATE OF m" if lock else ""),
        (key,),
    ).fetchone()
    if found is None or found[0] != session or found[3] != device or found[4] not in LIVE:
        raise HubError("not_found")
    return cast(tuple[Any, ...], found)


def restart_outcome(
    connection: Connection, device: UUID, key: UUID, outcome: str, *, session: UUID, covers: list[UUID], now: datetime
) -> dict[str, Any]:
    """The device's outcome of the restart prompt `key` (module docstring): `404 not_found` unless the prompt's
    session is `session`, live on the calling device; `delivered` once (a repeat changes nothing).

    The prompt is read without a lock first: `held`, `refused` and a repeated `delivered` take no row lock, so their
    transaction gets no transaction ID and their commit waits for no flush of the write-ahead log (ADR-1191); a
    delivered prompt never becomes open again. The first `delivered` reads it again locked before it writes: a second
    report waits for the first and then finds it delivered."""
    if covers != [key]:
        raise HubError("request_invalid", detail={"pointers": ["/covers"]})
    found = _restart_row(connection, key, session, device, lock=False)
    if found[1] is None and outcome == DELIVERED:
        found = _restart_row(connection, key, session, device, lock=True)
    if found[1] is not None:
        unchanged()
        return {"state": DELIVERED}
    if outcome != DELIVERED:
        unchanged()
        return {"state": "open"}
    connection.execute(
        "UPDATE hub.monitor_message SET outcome = 'delivered', outcome_at = %s, outcome_by = %s WHERE id = %s",
        (now, device, key),
    )
    task = TaskRow(*found[5:])
    detail = _detail(key, SESSION, RESTART, DELIVERED)
    append_audit(connection, _audit_row(Actor("device", device), task, found[2], now=now, detail=detail, device=device))
    return {"state": DELIVERED}


# --- the channel `orchestrator`: handed with the owner's monitor notices --------------------------------------------

OPEN_OWNERS = "SELECT owner_id FROM hub.monitor_message WHERE channel = 'orchestrator' AND outcome IS NULL"
"""The owners with an open orchestrator message (the partial index `monitor_message_orchestrator_open`)."""


def orchestrator_open(connection: Connection, owner: UUID, limit: int) -> list[tuple[Any, ...]]:
    """At most `limit` open orchestrator messages of the owner, oldest first: `(id, task_id, task number, event, text,
    ordered_at)` (the task's number None for the test message)."""
    return connection.execute(
        "SELECT m.id, m.task_id, t.number, m.event, m.text, m.ordered_at FROM hub.monitor_message m"
        " LEFT JOIN hub.task t ON t.id = m.task_id WHERE m.owner_id = %s AND m.channel = 'orchestrator'"
        " AND m.outcome IS NULL ORDER BY m.ordered_at, m.id LIMIT %s",
        (owner, max(limit, 0)),
    ).fetchall()


def orchestrator_owner(connection: Connection, key: UUID) -> UUID | None:
    """The owner of the orchestrator message `key`, None for any other ID."""
    found = connection.execute(
        "SELECT owner_id FROM hub.monitor_message WHERE id = %s AND channel = 'orchestrator'", (key,)
    ).fetchone()
    return None if found is None else cast(UUID, found[0])


def orchestrator_rows(connection: Connection, ids: list[UUID], *, lock: bool = True) -> list[tuple[Any, ...]]:
    """The orchestrator messages among `ids`, locked unless `lock` is false: `(id, owner_id, outcome)`."""
    return connection.execute(
        "SELECT id, owner_id, outcome FROM hub.monitor_message WHERE id = ANY(%s::uuid[]) AND channel = 'orchestrator'"
        " ORDER BY ordered_at, id" + (" FOR UPDATE" if lock else ""),
        (ids,),
    ).fetchall()


def orchestrator_delivered(
    connection: Connection, ids: list[UUID], device: UUID, key: UUID, now: datetime
) -> list[AuditRow]:
    """The device handed the open orchestrator messages `ids` (one owner's, locked by `orchestrator_rows`) in the
    prompt keyed `key`: each one's outcome `delivered` once; the audit rows `monitor.message` to append."""
    rows = connection.execute(
        "UPDATE hub.monitor_message m SET outcome = 'delivered', outcome_at = %s, outcome_by = %s"
        " WHERE m.id = ANY(%s::uuid[]) AND m.outcome IS NULL RETURNING m.id, m.owner_id, m.event, m.task_id",
        (now, device, ids),
    ).fetchall()
    tasks = _tasks(connection, [row[3] for row in rows if row[3] is not None])
    actor = Actor("device", device)
    found = []
    for message, owner, event, task_id in sorted(rows, key=lambda row: str(row[0])):
        detail = _detail(message, ORCHESTRATOR, event, DELIVERED, key)
        task = None if task_id is None else tasks.get(task_id)
        found.append(_audit_row(actor, task, owner, now=now, detail=detail, device=device))
    return found


def _tasks(connection: Connection, ids: list[UUID]) -> dict[UUID, TaskRow]:
    if not ids:
        return {}
    rows = connection.execute(f"SELECT {_TASK} FROM hub.task t WHERE t.id = ANY(%s::uuid[])", (ids,)).fetchall()
    return {row[0]: TaskRow(*row) for row in rows}
