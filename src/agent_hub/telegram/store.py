"""The plaintext mirror of a user's `telegram_bot` record and the status of its bot (03-api.md sections 4.8 and 6.1).

A user holds at most one `telegram_bot` credential record (`agent_hub.credentials.records`, sealed under the user's
`CK` like every record). Its writer sends the bot's numeric ID (`bot_id`, the prefix of the sealed token) in plaintext
next to the record, and the hub keeps it in `hub.telegram_bot_use (credential_id, owner_id, bot_id, ...)` so that two
users never use the same bot (one bot answers one `getUpdates` poller only). The hub sees no token and no text:

- `mirror(connection, record_id, owner, bot_id)`: in the transaction of the record's write - a new record inserts its
  row, an update with the same `bot_id` leaves it unchanged, another `bot_id` replaces it (the status of the old bot
  does not apply to the new one: back to `unchecked`, counters 0, no time, no device). Another owner's row with that
  `bot_id` is `409 id_conflict` with `detail.reason` `bot_in_use`, decided by the unique constraint (no racy
  pre-check: of two concurrent writes of one `bot_id` the second waits for the first and is refused).
- `stored_bot(connection, record_id)`: the `bot_id` of a record, None without a row.
- `require_stored(connection, owner, bot_id)`: a device write (answering `telegram.link`) names the stored `bot_id`
  unchanged, else `400 request_invalid` (pointer `/bot_id`).
- `report(...)`: `PUT /v1/device/telegram/{owner}` - `state`, `state_at` (when the state was last set), the counters and
  the reporting device; True when something changed (an unchanged report writes nothing).
- `status(connection, owner)`: `GET /v1/me/telegram` - `{bot_id, state, state_at, refused, blocked}` or None.

The row goes with its record (foreign key `ON DELETE CASCADE`) and stays through a `CK` rotation (same record ID).
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any, Literal, cast, get_args
from uuid import UUID

import psycopg
import psycopg.errors

from agent_hub.crypto.encoding import format_time
from agent_hub.errors import HubError

Connection = psycopg.Connection[Any]
State = Literal["unchecked", "ok", "token_revoked", "conflict", "unreachable", "mismatch"]
"""The states of `hub.telegram_bot_use.state` (its check constraint); `unchecked` is the hub's own state until a device
reports."""
STATES: tuple[str, ...] = get_args(State)
Reported = Literal["ok", "token_revoked", "conflict", "unreachable", "mismatch"]
"""The states a device reports (`contracts/api/device-telegram-put.request.json`): every state but `unchecked`."""
REPORTED: tuple[str, ...] = get_args(Reported)
BOT_CONSTRAINT = "telegram_bot_use_bot_id_key"
"""The unique constraint of `bot_id` (PostgreSQL's name of the column's `UNIQUE`)."""


def mirror(connection: Connection, record_id: UUID, owner: UUID, bot_id: int) -> None:
    """Write the mirror of a stored `telegram_bot` record (module docstring)."""
    try:
        with connection.transaction():
            connection.execute(
                "INSERT INTO hub.telegram_bot_use (credential_id, owner_id, bot_id) VALUES (%s, %s, %s)"
                " ON CONFLICT (credential_id) DO UPDATE SET bot_id = EXCLUDED.bot_id, state = 'unchecked', refused = 0,"
                " blocked = 0, state_at = NULL, device_id = NULL WHERE hub.telegram_bot_use.bot_id <> EXCLUDED.bot_id",
                (record_id, owner, bot_id),
            )
    except psycopg.errors.UniqueViolation as error:
        if error.diag.constraint_name != BOT_CONSTRAINT:
            raise
        raise HubError("id_conflict", detail={"reason": "bot_in_use"}) from None


def stored_bot(connection: Connection, record_id: UUID) -> int | None:
    """The mirrored `bot_id` of a record, None without a row."""
    row = connection.execute(
        "SELECT bot_id FROM hub.telegram_bot_use WHERE credential_id = %s", (record_id,)
    ).fetchone()
    return None if row is None else int(row[0])


def require_stored(connection: Connection, owner: UUID, bot_id: int | None) -> None:
    """A device write of the owner's record names the stored `bot_id` (`request_invalid` `/bot_id` otherwise, also
    without a stored record: a device never creates one)."""
    row = connection.execute("SELECT bot_id FROM hub.telegram_bot_use WHERE owner_id = %s", (owner,)).fetchone()
    if row is None or int(row[0]) != bot_id:
        raise HubError("request_invalid", detail={"pointers": ["/bot_id"]})


@dataclass(frozen=True)
class Report:
    """A status report of the bridge: the state of the bot and the counters of refused and blocked updates."""

    state: str
    refused: int
    blocked: int


def report(connection: Connection, owner: UUID, device: UUID, found: Report, now: datetime) -> bool | None:
    """Store a report of the owner's bot (module docstring); None without a `telegram_bot` record, else whether the
    row changed. `state_at` moves only with a new (or the first) state."""
    row = connection.execute(
        "SELECT state, refused, blocked, state_at, device_id FROM hub.telegram_bot_use WHERE owner_id = %s FOR UPDATE",
        (owner,),
    ).fetchone()
    if row is None:
        return None
    state, refused, blocked, state_at, reporter = row
    moved = state_at is None or state != found.state
    if not moved and (refused, blocked, reporter) == (found.refused, found.blocked, device):
        return False
    connection.execute(
        "UPDATE hub.telegram_bot_use SET state = %s, refused = %s, blocked = %s, state_at = %s, device_id = %s"
        " WHERE owner_id = %s",
        (found.state, found.refused, found.blocked, now if moved else state_at, device, owner),
    )
    return True


def status(connection: Connection, owner: UUID) -> dict[str, Any] | None:
    """The status of the owner's bot (`GET /v1/me/telegram`), None without a `telegram_bot` record."""
    row = connection.execute(
        "SELECT bot_id, state, state_at, refused, blocked FROM hub.telegram_bot_use WHERE owner_id = %s", (owner,)
    ).fetchone()
    if row is None:
        return None
    bot_id, state, state_at, refused, blocked = row
    return {
        "bot_id": int(bot_id),
        "state": state,
        "state_at": None if state_at is None else format_time(cast(datetime, state_at)),
        "refused": refused,
        "blocked": blocked,
    }
