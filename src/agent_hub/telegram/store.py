"""The plaintext mirror of a user's `telegram_bot` record and the status of its bot (03-api.md sections 4.8 and 6.1).

A user holds at most one `telegram_bot` credential record (`agent_hub.credentials.records`, sealed under the user's
`CK` like every record). Its writer sends the bot's numeric ID (`bot_id`, the prefix of the sealed token) in plaintext
next to the record, and the hub keeps it in `hub.telegram_bot_use (credential_id, owner_id, bot_id, ..., claimed)` so
that two users never use the same bot (one bot answers one `getUpdates` poller only). The hub sees no token and no text,
so it cannot tell who owns a bot, and a bot's ID is no secret: a user's claim on a bot holds only once the serving
device confirmed the user's token (`claimed`, set by a report `ok` that names the bot its `getMe` confirmed, which must
be the row's `bot_id`: a write whose plaintext `bot_id` is not the sealed token's bot is refused there and its claim
released). An unconfirmed row blocks nobody, and a report `token_revoked` (`401`) or `mismatch` (another bot) releases
the claim - so a `bot_id` named without its token never keeps the bot from its owner:

- `mirror(connection, record_id, owner, bot_id)`: in the transaction of the record's write - a new record inserts its
  row, an update with the same `bot_id` leaves it unchanged, another `bot_id` replaces it (the status of the old bot
  does not apply to the new one: back to `unchecked`, counters 0, no time, no device, not claimed). A `bot_id` that
  another owner's row claims is `409 id_conflict` with `detail.reason` `bot_in_use` at once; the partial unique index
  `telegram_bot_use_bot_id_key` (`bot_id` of the claimed rows) decides between two claims (`report`).
- `stored_bot(connection, record_id)`: the `bot_id` of a record, None without a row.
- `require_stored(connection, owner, bot_id)`: a device write (answering `telegram.link`) names the stored `bot_id`
  unchanged, else `400 request_invalid` (pointer `/bot_id`).
- `report(...)`: `PUT /v1/device/telegram/{owner}` - `state`, `state_at` (when the state was last set), the counters,
  the reporting device and the claim (`CLAIMING`, `RELEASING`); True when something changed (an unchanged report
  writes nothing). A report `ok` while another owner's row claims the bot is `409 id_conflict` (`bot_in_use`) and
  writes nothing; a report whose confirmed `bot_id` is not the row's releases the claim and writes nothing else
  (`MISMATCH`).
- `status(connection, owner)`: `GET /v1/me/telegram` - `{bot_id, state, state_at, refused, blocked}` or None.
- `claimed(connection, owner)`: whether the owner's row holds the claim (the `telegram.status` audit detail).
- `remove(connection, record_id, now)`: the record was deleted - its row stays, marked `removed_at` and unclaimed.

The hub never deletes a row (E-66): every read and write here sees only the rows without `removed_at`, a later record
of the user gets a row of its own (a removed row of the same record ID is taken back with a fresh state), and the row
stays through a `CK` rotation (same record ID).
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
"""The partial unique index of `bot_id` over the claimed rows (module docstring)."""
CLAIMING = frozenset({"ok"})
"""Reported states that claim the bot: the device's `getMe` named the record's bot with the record's token."""
RELEASING = frozenset({"token_revoked", "mismatch"})
"""Reported states that release the claim: Telegram refused the token, or it belongs to another bot."""


def _in_use() -> HubError:
    return HubError("id_conflict", detail={"reason": "bot_in_use"})


def mirror(connection: Connection, record_id: UUID, owner: UUID, bot_id: int) -> None:
    """Write the mirror of a stored `telegram_bot` record (module docstring)."""
    taken = connection.execute(
        "SELECT 1 FROM hub.telegram_bot_use WHERE bot_id = %s AND claimed AND removed_at IS NULL AND owner_id <> %s",
        (bot_id, owner),
    ).fetchone()
    if taken is not None:
        raise _in_use()
    connection.execute(
        "INSERT INTO hub.telegram_bot_use (credential_id, owner_id, bot_id) VALUES (%s, %s, %s)"
        " ON CONFLICT (credential_id) DO UPDATE SET bot_id = EXCLUDED.bot_id, state = 'unchecked', refused = 0,"
        " blocked = 0, state_at = NULL, device_id = NULL, claimed = false, removed_at = NULL"
        " WHERE hub.telegram_bot_use.bot_id <> EXCLUDED.bot_id OR hub.telegram_bot_use.removed_at IS NOT NULL",
        (record_id, owner, bot_id),
    )


def stored_bot(connection: Connection, record_id: UUID) -> int | None:
    """The mirrored `bot_id` of a record, None without a row."""
    row = connection.execute(
        "SELECT bot_id FROM hub.telegram_bot_use WHERE credential_id = %s AND removed_at IS NULL", (record_id,)
    ).fetchone()
    return None if row is None else int(row[0])


def require_stored(connection: Connection, owner: UUID, bot_id: int | None) -> None:
    """A device write of the owner's record names the stored `bot_id` (`request_invalid` `/bot_id` otherwise, also
    without a stored record: a device never creates one)."""
    row = connection.execute(
        "SELECT bot_id FROM hub.telegram_bot_use WHERE owner_id = %s AND removed_at IS NULL", (owner,)
    ).fetchone()
    if row is None or int(row[0]) != bot_id:
        raise HubError("request_invalid", detail={"pointers": ["/bot_id"]})


@dataclass(frozen=True)
class Report:
    """A status report of the bridge: the state of the bot, the counters of refused and blocked updates and the
    `bot_id` the device's `getMe` confirmed (required with `ok`)."""

    state: str
    refused: int
    blocked: int
    bot_id: int | None = None


MISMATCH: Literal["bot_mismatch"] = "bot_mismatch"
"""`report`'s outcome for a confirmed `bot_id` that is not the row's: the claim is released, the report refused."""


def report(
    connection: Connection, owner: UUID, device: UUID, found: Report, now: datetime
) -> bool | Literal["bot_mismatch"] | None:
    """Store a report of the owner's bot (module docstring); None without a `telegram_bot` record, `MISMATCH` (the
    claim released, nothing else written) when the report names another `bot_id` than the row's - the device confirmed
    another bot than the one the owner's write named, so the plaintext `bot_id` is not the sealed token's -, else
    whether the row changed. `state_at` moves only with a new (or the first) state; the claim follows the state
    (`CLAIMING`, `RELEASING`, else unchanged)."""
    row = connection.execute(
        "SELECT state, refused, blocked, state_at, device_id, claimed, bot_id FROM hub.telegram_bot_use"
        " WHERE owner_id = %s AND removed_at IS NULL FOR UPDATE",
        (owner,),
    ).fetchone()
    if row is None:
        return None
    state, refused, blocked, state_at, reporter, claimed, bot_id = row
    if found.bot_id is not None and found.bot_id != bot_id:
        connection.execute(
            "UPDATE hub.telegram_bot_use SET claimed = false WHERE owner_id = %s AND removed_at IS NULL", (owner,)
        )
        return MISMATCH
    moved = state_at is None or state != found.state
    claim = found.state in CLAIMING or (bool(claimed) and found.state not in RELEASING)
    # unchanged only with the same claim too: a correct `ok` after a released claim (a mismatch) claims again
    if not moved and (refused, blocked, reporter, claim) == (found.refused, found.blocked, device, bool(claimed)):
        return False
    try:
        with connection.transaction():
            connection.execute(
                "UPDATE hub.telegram_bot_use SET state = %s, refused = %s, blocked = %s, state_at = %s, device_id = %s,"
                " claimed = %s WHERE owner_id = %s AND removed_at IS NULL",
                (found.state, found.refused, found.blocked, now if moved else state_at, device, claim, owner),
            )
    except psycopg.errors.UniqueViolation:  # the update changes no key: only `BOT_CONSTRAINT` can refuse it
        raise _in_use() from None
    return True


def claimed(connection: Connection, owner: UUID) -> bool:
    """Whether the owner's row (not removed) claims its bot."""
    row = connection.execute(
        "SELECT claimed FROM hub.telegram_bot_use WHERE owner_id = %s AND removed_at IS NULL", (owner,)
    ).fetchone()
    return row is not None and bool(row[0])


def remove(connection: Connection, record_id: UUID, now: datetime) -> None:
    """The record was deleted: its row stays (the hub never deletes, E-66) with `removed_at` and without its claim, so
    the bot is free for another user and the owner's next record gets a row of its own."""
    connection.execute(
        "UPDATE hub.telegram_bot_use SET claimed = false, removed_at = %s"
        " WHERE credential_id = %s AND removed_at IS NULL",
        (now, record_id),
    )


def status(connection: Connection, owner: UUID) -> dict[str, Any] | None:
    """The status of the owner's bot (`GET /v1/me/telegram`), None without a `telegram_bot` record."""
    row = connection.execute(
        "SELECT bot_id, state, state_at, refused, blocked FROM hub.telegram_bot_use"
        " WHERE owner_id = %s AND removed_at IS NULL",
        (owner,),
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
