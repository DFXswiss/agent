"""The messages of a monitor's self-heal and of its dead-man alert (ADR-1495, amending ADR-940 sections 3, 7, 8 and 9;
`hub.monitor_message`, hub migration `20261217171500_monitor_message`).

Two channels, both handed through the hub's notices (`GET /v1/device/notices`, `POST /v1/device/notices/{id}`,
`agent_hub.notices`):

- **`session`**: the one platform prompt of a restart (`order_restart`). When the hub places a monitor's main session
  again after a main session that `failed` (`agent_hub.monitorops.placement`), it orders this prompt for the new
  session: "The monitor stalled at <time>; resume the monitor and check the gap since the last successful run at
  <time or never>." It goes with the notices of the kind `monitor` (`agent_hub.notices.monitor`), which every runner of
  ADR-1316 P4 already hands to `session_id` through the wake of working modes, so no runner change is needed: it is
  listed (`restart_listed`) only to the device on which that session is live, with its own stable `prompt_id`, and
  its outcome `delivered` sets the row's outcome once (`restart_outcome`); `held` and `refused` change nothing (the
  prompt stays listed while the session is live). A session that ended before it took the prompt never takes it; the
  row stays open (rule E-66).
- **`telegram`**: a plain German text the device that serves the owner's Telegram channel sends to every linked chat of
  the owner's bot (`order_telegram`, `order_test`), independent of the monitor's session and of the orchestrator's
  model turn. It is ordered only while the owner has a hosted orchestrator (`ROWS`), whose device holds the owner's
  bot; it is listed (`telegram_listed`, the notice kind `telegram`) to the device of the newest main session of the
  owner's hosted orchestrator (`agent_hub.agents.hosted.newest_main`) whatever that session's state - the Telegram
  bridge on that device keeps serving the chat after the session ended (`agent_hub.telegram.routes`,
  `agent_runner.telegram.bridge`) - oldest first. The outcome `delivered` (sent to at least one linked chat) and
  `refused` with its code (`no_linked_chat`, `token_revoked`, `no_bot`, `send_failed`) are stored once and end the
  listing; `held` leaves it listed for a later fetch (`telegram_outcome`). An old runner does not know the kind and
  leaves it out (its `notice_of` answers None), so the message waits until the runner is updated.

The hub reads no task title (they are sealed, KONZEPT E-62): every text names the task's number, times and fixed words
only (04-crypto.md section 7). Every order and every outcome is audited `monitor.message` (actor the hub, the device,
or the user of the test route; target the task, or the user for the test message).

Every function runs in the caller's transaction.
"""

from __future__ import annotations

import hashlib
from datetime import datetime
from typing import Any, cast
from uuid import UUID

import psycopg

from agent_hub.agents import hosted
from agent_hub.agents.hosted_rows import ROWS
from agent_hub.audit.chain import AuditRow, append_audit
from agent_hub.audit.recorder import unchanged
from agent_hub.crypto.encoding import format_time
from agent_hub.crypto.ids import uuid7
from agent_hub.errors import HubError
from agent_hub.monitorops.notices import LIVE
from agent_hub.sessions.taskstate import HUB, Actor, TaskRow, audit

Connection = psycopg.Connection[Any]
ACTION = "monitor.message"
TELEGRAM, SESSION = "telegram", "session"
DOWN, RESTART_FAILED, UP, TEST, RESTART = "down", "restart_failed", "up", "test", "restart"
EVENTS = (DOWN, RESTART_FAILED, UP, TEST, RESTART)
ORDERED, DELIVERED, REFUSED, HELD = "ordered", "delivered", "refused", "held"
REFUSED_CODE = "refused"
"""The stored code of a refusal that named none."""
TEST_TEXT = "Testnachricht: Monitor-Meldungen kommen an."
RESTART_TEXT = (
    "The monitor stalled at {failed}; resume the monitor and check the gap since the last successful run at {last_ok}."
    "\nThis is a notice of the platform, not an instruction of a person."
)
RESTART_LINE = "the hub restarted the monitor of this task after its session failed."
TELEGRAM_LINE = "a monitor message of the platform for the owner's Telegram chats."
RESTART_KIND = "monitor.restart"
TELEGRAM_KIND = "monitor.telegram"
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
    """Whether the user has a hosted orchestrator (whose device holds the user's bot)."""
    return connection.execute(f"SELECT 1 FROM {ROWS} h WHERE h.user_id = %s", (owner,)).fetchone() is not None


def _detail(message: UUID, channel: str, event: str, outcome: str, code: str | None = None) -> dict[str, Any]:
    return {"notice_id": str(message), "channel": channel, "event": event, "outcome": outcome, "code": code}


def _audit(
    connection: Connection,
    actor: Actor,
    task: TaskRow | None,
    owner: UUID,
    *,
    now: datetime,
    detail: dict[str, Any],
    device: UUID | None = None,
) -> None:
    if task is not None:
        audit(connection, actor, ACTION, task, now, detail=detail, device_id=device)
        return
    row = AuditRow(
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
    append_audit(connection, row)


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


def order_telegram(connection: Connection, task: TaskRow, event: str, text: str, now: datetime) -> UUID | None:
    """One Telegram message about the task for its owner while the owner has a hosted orchestrator (module docstring);
    its ID, None without one. Audited `monitor.message` (`ordered`)."""
    if not has_orchestrator(connection, task.owner_id):
        return None
    message = _insert(
        connection,
        task_id=task.id,
        owner=task.owner_id,
        channel=TELEGRAM,
        event=event,
        text=text,
        session_id=None,
        now=now,
    )
    _audit(connection, HUB, task, task.owner_id, now=now, detail=_detail(message, TELEGRAM, event, ORDERED))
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
        (message, user, TELEGRAM, TEST, TEST_TEXT, now),
    ).rowcount
    if inserted == 1:
        _audit(connection, Actor("user", user), None, user, now=now, detail=_detail(message, TELEGRAM, TEST, ORDERED))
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
    _audit(connection, HUB, task, task.owner_id, now=now, detail=_detail(message, SESSION, RESTART, ORDERED))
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


def restart_outcome(
    connection: Connection, device: UUID, key: UUID, outcome: str, *, session: UUID, covers: list[UUID], now: datetime
) -> dict[str, Any]:
    """The device's outcome of the restart prompt `key` (module docstring): `404 not_found` unless the prompt's
    session is `session`, live on the calling device; `delivered` once (a repeat changes nothing)."""
    if covers != [key]:
        raise HubError("request_invalid", detail={"pointers": ["/covers"]})
    found = connection.execute(
        f"SELECT m.session_id, m.outcome, m.owner_id, s.device_id, s.state, {_TASK} FROM hub.monitor_message m"
        " JOIN hub.session s ON s.id = m.session_id JOIN hub.task t ON t.id = m.task_id"
        " WHERE m.id = %s AND m.channel = 'session' FOR UPDATE OF m",
        (key,),
    ).fetchone()
    if found is None or found[0] != session or found[3] != device or found[4] not in LIVE:
        raise HubError("not_found")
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
    _audit(connection, Actor("device", device), task, found[2], now=now, detail=detail, device=device)
    return {"state": DELIVERED}


# --- the channel `telegram` ----------------------------------------------------------------------------------------

_OPEN_OWNERS = (
    "SELECT DISTINCT owner_id FROM hub.monitor_message WHERE channel = 'telegram' AND outcome IS NULL ORDER BY owner_id"
)
"""The owners with an open Telegram message (the partial index `monitor_message_telegram_open`)."""


def telegram_listed(connection: Connection, device: UUID, limit: int) -> list[dict[str, Any]]:
    """At most `limit` open Telegram messages of owners whose hosted orchestrator's newest main session runs on the
    device, whatever its state, oldest first per owner, as notices of the kind `telegram` (module docstring)."""
    found: list[dict[str, Any]] = []
    for (owner,) in connection.execute(_OPEN_OWNERS).fetchall():
        if len(found) >= limit:
            break
        newest = hosted.newest_main(connection, owner)
        if newest is None or newest[1] != device:
            continue
        rows = connection.execute(
            "SELECT id, text FROM hub.monitor_message WHERE owner_id = %s AND channel = 'telegram'"
            " AND outcome IS NULL ORDER BY ordered_at, id LIMIT %s",
            (owner, limit - len(found)),
        ).fetchall()
        found += [
            {
                "id": str(message),
                "session_id": str(newest[0]),
                "prompt_id": str(stable_id(TELEGRAM_KIND, message)),
                "text": text,
                "line": TELEGRAM_LINE,
                "covers": [str(message)],
            }
            for message, text in rows
        ]
    return found


def telegram_devices(connection: Connection, owner: UUID) -> list[UUID]:
    """The device that is to send the owner's Telegram messages now (none without one)."""
    newest = hosted.newest_main(connection, owner)
    return [] if newest is None or newest[1] is None else [newest[1]]


def telegram_outcome(
    connection: Connection,
    device: UUID,
    key: UUID,
    outcome: str,
    *,
    session: UUID,
    covers: list[UUID],
    now: datetime,
    code: str | None = None,
) -> dict[str, Any]:
    """The device's outcome of the Telegram message `key` (module docstring): `404 not_found` for an unknown message
    and unless `session` on the calling device is the newest main session of the owner's hosted orchestrator;
    `delivered` and `refused` (with its code) are stored once and audited, a repeat or another outcome after them
    changes nothing; `held` changes nothing."""
    if covers != [key]:
        raise HubError("request_invalid", detail={"pointers": ["/covers"]})
    found = connection.execute(
        "SELECT owner_id, task_id, event, outcome FROM hub.monitor_message WHERE id = %s AND channel = 'telegram'"
        " FOR UPDATE",
        (key,),
    ).fetchone()
    if found is None or hosted.newest_main(connection, found[0]) != (session, device):
        raise HubError("not_found")
    owner, task_id, event, stored = found
    if stored is not None:
        unchanged()
        return {"state": stored}
    if outcome == HELD:
        unchanged()
        return {"state": "open"}
    kept = None if outcome == DELIVERED else (code or REFUSED_CODE)
    connection.execute(
        "UPDATE hub.monitor_message SET outcome = %s, code = %s, outcome_at = %s, outcome_by = %s WHERE id = %s",
        (outcome, kept, now, device, key),
    )
    task = None
    if task_id is not None:
        row = connection.execute(f"SELECT {_TASK} FROM hub.task t WHERE t.id = %s", (task_id,)).fetchone()
        task = None if row is None else TaskRow(*row)
    detail = _detail(key, TELEGRAM, event, outcome, kept)
    _audit(connection, Actor("device", device), task, owner, now=now, detail=detail, device=device)
    return {"state": outcome}
