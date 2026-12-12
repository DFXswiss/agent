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
   holds the send in the one hold of both stages (`agent_hub.vault.hold`, subject `vault_item`, keyed by operation and
   item, so an operation that asks for another item is held there anew and only that item's confirming user decides
   it) until `CONFIRM_SECONDS` later and answers `held_until` with `retry_after_seconds` (`ASK_AGAIN_SECONDS`): the
   device sends nothing and asks again after that long - the hub, not the device, sets the schedule (rule E-76).
   Confirmed: the device sends. Declined: `declined`. Not decided in time: `unconfirmed`.
Every send asked about gets its row (the rate bound counts them); a `telegram.find` needs neither.

**Settings** (`set_send`, `PUT /v1/vault/items/{id}/send`): a writer of a `telegram_account` item switches the
confirmation on (`send_confirm_by` = the caller: every later send waits for that user) or off; another kind is
`409 conflict` (`kind`), a revoked item `409 conflict` (`revoked`). Audited as `vault.send`.

**Confirmation**: the confirming user lists and decides the held sends with the hold's `confirmations_for` and `confirm`
(`GET /v1/me/vault-confirmations`, `PUT /v1/vault/items/{id}/confirmations/{operation}`, `agent_hub.vault.hold`),
together with the held `mail.send` of stage S2a; a decision on a vault item is audited as `vault.decision`.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, cast
from uuid import UUID

import psycopg

from agent_hub.audit.chain import AuditRow, append_audit
from agent_hub.audit.recorder import unchanged
from agent_hub.errors import HubError
from agent_hub.vault import hold
from agent_hub.vault.hold import OPEN_STATES

Connection = psycopg.Connection[Any]
TOOL = "telegram"
KIND = "telegram_account"
TYPES = ("telegram.find", "telegram.send")
"""The operation types that use the tool."""
SEND = "telegram.send"
CONFIRM_SECONDS = hold.CONFIRM_SECONDS
ASK_AGAIN_SECONDS = hold.ASK_AGAIN_SECONDS
"""The times of the one hold of a send (`agent_hub.vault.hold`), named here for the tool `telegram` as well."""
MAX_SENDS_PER_MINUTE = 10
"""The sends with one item the hub lets start in one minute (reason `rate`): more than a person types, so a session
that repeats itself in a loop cannot message people as the owner without end; Telegram's own flood limits come on
top."""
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

    def held(self) -> hold.Operation:
        return hold.Operation(self.id, self.org_id, self.wg_id, self.task_id, self.session_id)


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
    row = hold.held(connection, op.id, item_id)
    if row is None:
        if _recent(connection, item_id, now) >= MAX_SENDS_PER_MINUTE:
            return "rate", None, True
        return None, hold.hold(connection, op.held(), hold.VAULT_ITEM, item_id, confirm_by=confirm_by, now=now), True
    return hold.asked_again(row, now)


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
