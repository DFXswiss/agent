"""The hub's decisions on the owner's Telegram account (ADR-904 stage S2b, rows 2d and 2e, decisions 8 and 13; rule
E-76; 03-api.md sections 4.8 and 6.1).

`telegram.find` and `telegram.send` act as the owner's Telegram account, an agent vault item of kind
`telegram_account`. The device that executes one - for a session on a platform device the central executor (rule E-62) -
opens the item and speaks to Telegram, but it decides nothing (rule E-76): it asks the hub for the item with the tool
`telegram` and the operation (`store.use`), and the hub answers from what it stores. `store.use` checks what every use
of an item needs (the session and the asking device, the collection's key, revoked, expired, the policy's workgroups,
tasks and tools, a personal item only in its owner's own tasks where the owner alone writes - decision 13 -, and the
kind: the tool `telegram` takes only a `telegram_account`, reason `kind`); this module adds what is the tool's own:

**The operation** (`operation`): the use names a `telegram.find` or `telegram.send` of that session, `accepted` or
`executing`, executed by the asking device (its routed `executor_id`, else the device it was registered on) -
`404 not_found` otherwise, an unknown and a foreign operation look alike (the form of `loki.service`).

**A send** (`decide`, `telegram.send` only), in this order:
1. `rate`: at most `MAX_SENDS_PER_MINUTE` sends with the item were first asked about in the minute before - a further
   new one is refused (an operation asked about before is never counted against itself, so its own repetitions pass);
2. the owner's confirmation per message (decision 8, `set_send`; optional, off by default, E-11): with it on, the hub
   holds the send (`hub.vault_send`, keyed by operation and item, so an operation that asks for another item is held
   there anew and only that item's confirming user decides it) until `CONFIRM_SECONDS` later and answers `held_until`
   with `retry_after_seconds` (`ASK_AGAIN_SECONDS`): the device sends nothing and asks again after that long - the
   hub, not the device, sets the schedule (rule E-76). Confirmed: the device sends. Declined: `declined`. Not decided in
   time: `unconfirmed`.
Every send asked about gets its row (the rate bound counts them); a `telegram.find` needs neither.

**Settings** (`set_send`, `PUT /v1/vault/items/{id}/send`): a writer of a `telegram_account` item switches the
confirmation on (`send_confirm_by` = the caller: every later send waits for that user) or off; another kind is
`409 conflict` (`kind`), a revoked item `409 conflict` (`revoked`). Audited as `vault.send`.

**Confirmation** (`confirmations_for`, `confirm`): the confirming user lists the sends held for them while their
operation is still open and confirms or declines one (`PUT /v1/vault/items/{id}/confirmations/{operation}`); the chat
and the text are in the operation's sealed parameters, which the user opens as a member of the workgroup (the agent tool
shows them, `vault held`). A decided one is not decided again (`409 conflict`, `decided`; the same decision repeated
changes nothing), one that ran out neither (`expired`); a send held for another user, or no such send, is
`404 not_found`. Audited as `vault.decision`.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, cast
from uuid import UUID

import psycopg

from agent_hub.audit.chain import AuditRow, append_audit
from agent_hub.audit.recorder import unchanged
from agent_hub.crypto.encoding import format_time
from agent_hub.errors import HubError

Connection = psycopg.Connection[Any]
TOOL = "telegram"
KIND = "telegram_account"
TYPES = ("telegram.find", "telegram.send")
"""The operation types that use the tool."""
SEND = "telegram.send"
OPEN_STATES = ("accepted", "executing")
CONFIRM_SECONDS = 900
"""How long the hub holds a `telegram.send` for the owner's confirmation (decision 8): the 15 minutes of a held
`mail.send` (ADR-904 stage S2a) and of an operation that waits for the task owner's GitHub connection (KOR-25)."""
ASK_AGAIN_SECONDS = 5
"""How long the executing device waits before it asks again about a held send (`retry_after_seconds`, at most the
contract's 60): a few seconds, so a confirmation is carried out at once, at one small request per held send."""
MAX_SENDS_PER_MINUTE = 10
"""The sends with one item the hub lets start in one minute (reason `rate`): more than a person types, so a session
that repeats itself in a loop cannot message people as the owner without end; Telegram's own flood limits come on
top."""
MAX_CONFIRMATIONS = 100
"""At most this many held sends answered at once (the contract's bound; each waits at most `CONFIRM_SECONDS`)."""
REASONS = ("rate", "declined", "unconfirmed")


@dataclass(frozen=True)
class Operation:
    """A `telegram.find` or `telegram.send` of a session (module docstring)."""

    id: UUID
    type: str
    org_id: UUID
    wg_id: UUID
    task_id: UUID
    session_id: UUID


OPERATION = (
    "SELECT id, type, org_id, wg_id, task_id, session_id FROM hub.operation WHERE id = %s AND session_id = %s"
    " AND type = ANY(%s) AND state = ANY(%s) AND COALESCE(executor_id, device_id) = %s"
)


def operation(connection: Connection, device: UUID, session_id: str, operation_id: str) -> Operation:
    """The operation of the use (module docstring), `404 not_found` otherwise."""
    row = connection.execute(OPERATION, (operation_id, session_id, list(TYPES), list(OPEN_STATES), device)).fetchone()
    if row is None:
        raise HubError("not_found")
    return Operation(*row)


def _recent(connection: Connection, item_id: UUID, now: datetime) -> int:
    row = cast(
        tuple[int],
        connection.execute(
            "SELECT count(*) FROM hub.vault_send WHERE item_id = %s AND asked_at > %s",
            (item_id, now - timedelta(minutes=1)),
        ).fetchone(),
    )
    return row[0]


def decide(
    connection: Connection, item_id: UUID, confirm_by: UUID | None, op: Operation, now: datetime
) -> tuple[str | None, datetime | None, bool]:
    """The hub's decision on one use for `op` (module docstring): the reason of a refusal or None, the time the hub
    holds a send until (None: act now), and whether this answer is new (False: a held send asked about again)."""
    if op.type != SEND:
        return None, None, True
    connection.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))", (f"vault_send:{item_id}",))
    row = connection.execute(
        "SELECT confirm_by, until, allow FROM hub.vault_send WHERE operation_id = %s AND item_id = %s FOR UPDATE",
        (op.id, item_id),
    ).fetchone()
    if row is None:
        if _recent(connection, item_id, now) >= MAX_SENDS_PER_MINUTE:
            return "rate", None, True
        until = None if confirm_by is None else now + timedelta(seconds=CONFIRM_SECONDS)
        connection.execute(
            "INSERT INTO hub.vault_send (operation_id, item_id, org_id, wg_id, task_id, session_id, asked_at,"
            " confirm_by, until) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)",
            (op.id, item_id, op.org_id, op.wg_id, op.task_id, op.session_id, now, confirm_by, until),
        )
        return None, until, True
    return _asked_again(row, now)


def _asked_again(row: tuple[Any, ...], now: datetime) -> tuple[str | None, datetime | None, bool]:
    """A send asked about before: allowed (no confirmation, or confirmed), declined, run out or still held."""
    held_by, until, allow = row
    if held_by is None or allow is True:
        return None, None, True
    if allow is False:
        return "declined", None, True
    if until <= now:
        return "unconfirmed", None, True
    unchanged()  # still waiting: asked again, nothing new to record
    return None, until, False


# --- the owner's setting ---


def set_send(connection: Connection, item: Any, confirm: bool, *, user: UUID, now: datetime) -> UUID | None:
    """Switch the confirmation per message of a writable item on (for `user`) or off (module docstring); the user every
    send now waits for (None: off)."""
    if item.revoked_at is not None:
        raise HubError("conflict", detail={"reason": "revoked"})
    if item.kind != KIND:
        raise HubError("conflict", detail={"reason": "kind"})
    wanted = user if confirm else None
    if item.send_confirm_by == wanted:
        unchanged()
        return wanted
    connection.execute("UPDATE hub.vault_item SET send_confirm_by = %s WHERE id = %s", (wanted, item.id))
    append_audit(
        connection,
        AuditRow(
            at=now,
            actor_kind="user",
            actor_id=user,
            action="vault.send",
            result="ok",
            org_id=item.collection.org_id,
            wg_id=item.collection.scope_id if item.collection.scope == "wg" else None,
            target_kind="vault_item",
            target_id=str(item.id),
            detail={"confirm": confirm},
        ),
    )
    return wanted


# --- the confirmation ---

COLUMNS = "operation_id, item_id, task_id, session_id, org_id, wg_id, asked_at, until, allow, decided_at"


def _confirmation(row: tuple[Any, ...]) -> dict[str, Any]:
    return {
        "operation_id": str(row[0]),
        "item_id": str(row[1]),
        "task_id": str(row[2]),
        "session_id": str(row[3]),
        "org_id": str(row[4]),
        "wg_id": str(row[5]),
        "asked_at": format_time(row[6]),
        "until": format_time(row[7]),
        "allow": row[8],
        "decided_at": None if row[9] is None else format_time(row[9]),
    }


def confirmations_for(connection: Connection, user: UUID, now: datetime) -> list[dict[str, Any]]:
    """`GET /v1/me/vault-confirmations`: the sends held for the user now, newest first - only while their operation is
    still `accepted` or `executing` (an ended send needs no decision)."""
    columns = ", ".join(f"s.{name.strip()}" for name in COLUMNS.split(","))
    rows = connection.execute(
        f"SELECT {columns} FROM hub.vault_send s JOIN hub.operation o ON o.id = s.operation_id"
        " WHERE s.confirm_by = %s AND s.decided_at IS NULL AND s.until > %s AND o.state = ANY(%s)"
        " ORDER BY s.asked_at DESC, s.operation_id DESC, s.item_id DESC LIMIT %s",
        (user, now, list(OPEN_STATES), MAX_CONFIRMATIONS),
    ).fetchall()
    return [_confirmation(row) for row in rows]


def confirm(
    connection: Connection, item_id: UUID, operation_id: UUID, *, user: UUID, allow: bool, now: datetime
) -> dict[str, Any]:
    """The confirming user's decision on one held send of a writable item (module docstring)."""
    row = connection.execute(
        f"SELECT {COLUMNS}, confirm_by FROM hub.vault_send WHERE operation_id = %s AND item_id = %s FOR UPDATE",
        (operation_id, item_id),
    ).fetchone()
    if row is None or row[10] != user:
        raise HubError("not_found")
    if row[8] is not None:
        if row[8] is not allow:
            raise HubError("conflict", detail={"reason": "decided"})
        unchanged()
        return _confirmation(row)
    if row[7] <= now:
        raise HubError("conflict", detail={"reason": "expired"})
    connection.execute(
        "UPDATE hub.vault_send SET allow = %s, decided_at = %s WHERE operation_id = %s AND item_id = %s",
        (allow, now, operation_id, item_id),
    )
    append_audit(
        connection,
        AuditRow(
            at=now,
            actor_kind="user",
            actor_id=user,
            action="vault.decision",
            result="ok",
            org_id=row[4],
            wg_id=row[5],
            task_id=row[2],
            session_id=row[3],
            target_kind="vault_item",
            target_id=str(item_id),
            detail={"operation_id": str(operation_id), "allow": allow},
        ),
    )
    return _confirmation((*row[:8], allow, now))
