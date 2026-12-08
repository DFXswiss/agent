"""The plaintext mirror of a user's `telegram_bot` record and the status of its bot (03-api.md sections 4.8 and 6.1).

A user holds at most one `telegram_bot` credential record (`agent_hub.credentials.records`, sealed under the user's
`CK` like every record). Its writer sends the bot's numeric ID (`bot_id`, the prefix of the sealed token) in plaintext
next to the record, and the hub keeps it in `hub.telegram_bot_use (id, credential_id, owner_id, bot_id, ..., claimed,
removed_at)` so that two users never use the same bot (one bot answers one `getUpdates` poller only). The hub sees no
token and no text, so it cannot tell who owns a bot, and a bot's ID is no secret: a user's claim on a bot holds only
once the serving device confirmed the user's token (`claimed`, set by a report `ok` that names the bot its `getMe`
confirmed, which must be the row's `bot_id`: a report that names another bot stores the state `mismatch` and releases
the claim). An unconfirmed row blocks nobody, and a report `token_revoked` (`401`) or `mismatch` releases the claim -
so a `bot_id` named without its token never keeps the bot from its owner:

- `mirror(connection, record_id, owner, bot_id, now)`: in the transaction of the record's write - a new record inserts
  its row, a new version with the same record and `bot_id` sets its state `unchecked` with `state_at` (a new token or
  a link: the device checks it again; the claim stays with the bot), another `bot_id` (or another record of the
  owner) marks the old row `removed_at` and unclaimed and inserts a new row (`unchecked`, counters 0, no time, no
  device, not claimed): the status of the old bot stays with its row. A `bot_id` that another owner's row claims is
  `409 id_conflict` with `detail.reason` `bot_in_use` at once; the partial unique index `telegram_bot_use_bot_id_key`
  (`bot_id` of the claimed rows not removed) decides between two claims (`report`).
- `stored_bot(connection, record_id)`: the `bot_id` of a record, None without a row.
- `require_stored(connection, owner, bot_id)`: a device write (answering `telegram.link`) names the stored `bot_id`
  unchanged, else `400 request_invalid` (pointer `/bot_id`).
- `report(...)`: `PUT /v1/device/telegram/{owner}` - `state`, `state_at` (when the state was last set), the counters,
  the reporting device and the claim (`CLAIMING`, `RELEASING`); an `Outcome` that says whether the row changed (an
  unchanged report writes nothing), whether it is audited and whether the report named another bot (stored as
  `mismatch`). Audited is a change of the state, the claim or the device, a lower counter of the same device (a reset
  of its local store), and higher counters of the same device alone once per `COUNTER_WINDOW` (the first such report
  after a window without a `telegram.status` row of that device; the reports inside the window are stored without a
  row, so a stranger who writes to the bot adds at most one row per window). Every audited report that replaces the
  counters or the device after the row's first report carries the device and counters the row held before
  (`previous_*`), so the values the counters had are kept at the granularity of the window (E-66). Every report names
  the record (`record_id`, `record_version`) its device checked: another record or an older version than the stored
  one (`hub.credential.version` of the row's `credential_id`) is `409 version_conflict` (`record_outdated`), so a
  stale report never overwrites the state of a newer record; a report `ok` while another owner's row claims the bot
  is `409 id_conflict` (`bot_in_use`); both write nothing.
- `status(connection, owner)`: `GET /v1/me/telegram` - `{bot_id, state, state_at, refused, blocked}` or None.
- `claimed(connection, owner)`: whether the owner's row holds the claim (the `telegram.status` audit detail,
  `audit_detail`).
- `remove(connection, record_id, now)`: the record was deleted - its row stays, marked `removed_at` and unclaimed;
  `remove_owner(connection, owner, now)` the same for the owner's row when all records of a released orphaned
  registration go (`auth.jobs`).

The hub never deletes a row and never overwrites a row's bot (E-66): every read and write here sees only the rows
without `removed_at`, a row replaced by another bot or record keeps what it held, a later record of the user gets a
row of its own (also under the record ID of a removed row), and the row stays through a `CK` rotation (same record ID,
same bot).
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, Literal, cast, get_args
from uuid import UUID

import psycopg
import psycopg.errors
from psycopg import sql

from agent_hub.crypto.encoding import format_time
from agent_hub.crypto.ids import uuid7
from agent_hub.errors import HubError
from agent_hub.http.readlog import READ_WINDOW_SECONDS

Connection = psycopg.Connection[Any]
COUNTER_MAX = 2**31 - 1
"""The highest value of `refused` and `blocked` (the `integer` columns; `common.json#/$defs/telegram_counter`, the
runner's `agent_runner.telegram.store.COUNTER_MAX`, which stops counting there)."""
COUNTER_WINDOW = timedelta(seconds=READ_WINDOW_SECONDS)
"""The window of the counters' history: higher counters of the same device alone write a `telegram.status` row only
when that device wrote none of the owner in the window before (the audit window of repeats, ADR-063: 300 s), so a
stranger who writes to the bot adds at most one row per window (module docstring, `report`)."""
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


def mirror(connection: Connection, record_id: UUID, owner: UUID, bot_id: int, now: datetime) -> bool:
    """Write the mirror of a stored `telegram_bot` record (module docstring); True when a new version of the same bot
    set the row's state back to `unchecked` (a state change, audited by the caller as `telegram.status`)."""
    taken = connection.execute(
        "SELECT 1 FROM hub.telegram_bot_use WHERE bot_id = %s AND claimed AND removed_at IS NULL AND owner_id <> %s",
        (bot_id, owner),
    ).fetchone()
    if taken is not None:
        raise _in_use()
    current = connection.execute(
        "SELECT credential_id, bot_id, state FROM hub.telegram_bot_use"
        " WHERE owner_id = %s AND removed_at IS NULL FOR UPDATE",
        (owner,),
    ).fetchone()
    if current is not None and (current[0], int(current[1])) == (record_id, bot_id):
        if current[2] == "unchecked":
            return False
        # a new version of the same bot (a new token, a link): its state is unknown until the device checks it again
        connection.execute(
            "UPDATE hub.telegram_bot_use SET state = 'unchecked', state_at = %s"
            " WHERE owner_id = %s AND removed_at IS NULL",
            (now, owner),
        )
        return True
    if current is not None:  # another bot or another record: the old row stays as it was, removed (E-66)
        _remove_where(connection, "owner_id", owner, now)
    connection.execute(
        "INSERT INTO hub.telegram_bot_use (id, credential_id, owner_id, bot_id) VALUES (%s, %s, %s, %s)",
        (uuid7(), record_id, owner, bot_id),
    )
    return False


def audit_detail(connection: Connection, owner: UUID, previous: Mapping[str, Any] | None = None) -> dict[str, Any]:
    """The detail of a `telegram.status` audit row: the state and counters of the owner's row and its claim, and when
    a report replaced the device or the counters what the row held before (`Outcome.previous`)."""
    stored = status(connection, owner)
    assert stored is not None  # only after a write of the owner's row
    return {
        "state": stored["state"],
        "refused": stored["refused"],
        "blocked": stored["blocked"],
        "claimed": claimed(connection, owner),
        **(previous or {}),
    }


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
    """A status report of the bridge: the state of the bot, the counters of refused and blocked updates, the record
    (`record_id`, `record_version`) whose token the device checked, and with `ok` the `bot_id` its `getMe` confirmed."""

    state: str
    refused: int
    blocked: int
    record: tuple[UUID, int]
    bot_id: int | None = None


@dataclass(frozen=True)
class Outcome:
    """What `report` did: `changed` whether the row changed (an unchanged report writes nothing and is not audited),
    `mismatch` whether the report named another `bot_id` than the row's (the report is refused afterwards), `audited`
    whether the report gets a `telegram.status` row: the state, the claim or the reporting device changed, a counter of
    the same device went down (a reset of its local store; its counters otherwise only grow), or higher counters of
    the same device alone are the first ones after a `COUNTER_WINDOW` without a row of that device (inside the window
    they are stored without a row: a stranger who writes to the bot raises `refused` on every pass); `previous` the
    device of the row's last report and the counters the row held (`previous_device_id`, `previous_refused`,
    `previous_blocked`) when an audited report replaces them - another device reports (it counts afresh), or the same
    device reports other counters - so the audit row keeps what the report replaced (E-66: the counters' values at the
    granularity of the window); None for the row's first report (no device, no count before it) and for a report of
    the same device with the same counters."""

    changed: bool
    mismatch: bool = False
    audited: bool = False
    previous: Mapping[str, Any] | None = None


def report(connection: Connection, owner: UUID, device: UUID, found: Report, now: datetime) -> Outcome | None:
    """Store a report of the owner's bot (module docstring); None without a `telegram_bot` record. A report (of any
    state) checked with another record or an older version of it than the stored one (`found.record`: a new token, a
    link, a `CK` rotation or a record connected again came after the device's check) is `409 version_conflict` with
    reason `record_outdated` and the stored version as `expected`, and writes nothing. A report whose confirmed
    `bot_id` is not the row's - the device confirmed another bot than the one the owner's write named, so the plaintext
    `bot_id` is not the sealed token's - is stored as the state `mismatch` (the claim released, the counters kept) and
    answered `mismatch`. `state_at` moves only with a new (or the first) state; the claim follows the state
    (`CLAIMING`, `RELEASING`, else unchanged); a report that changes nothing writes nothing."""
    row = connection.execute(
        "SELECT u.state, u.refused, u.blocked, u.state_at, u.device_id, u.claimed, u.bot_id, u.credential_id, c.version"
        " FROM hub.telegram_bot_use u JOIN hub.credential c ON c.id = u.credential_id"
        " WHERE u.owner_id = %s AND u.removed_at IS NULL FOR UPDATE OF u",
        (owner,),
    ).fetchone()
    if row is None:
        return None
    state, refused, blocked, state_at, reporter, claimed, bot_id, record_id, version = row
    if found.record[0] != record_id or found.record[1] < version:
        raise HubError("version_conflict", detail={"expected": version, "reason": "record_outdated"})
    mismatch = found.bot_id is not None and found.bot_id != bot_id
    new_state, new_refused, new_blocked = (
        ("mismatch", refused, blocked) if mismatch else (found.state, found.refused, found.blocked)
    )
    moved = state_at is None or state != new_state
    claim = new_state in CLAIMING or (bool(claimed) and new_state not in RELEASING)
    counted = (new_refused, new_blocked) != (refused, blocked)
    # unchanged only with the same claim too: a correct `ok` after a released claim (a mismatch) claims again
    if not moved and not counted and (reporter, claim) == (device, bool(claimed)):
        return Outcome(changed=False, mismatch=mismatch)
    try:
        with connection.transaction():
            connection.execute(
                "UPDATE hub.telegram_bot_use SET state = %s, refused = %s, blocked = %s, state_at = %s, device_id = %s,"
                " claimed = %s WHERE owner_id = %s AND removed_at IS NULL",
                (new_state, new_refused, new_blocked, now if moved else state_at, device, claim, owner),
            )
    except psycopg.errors.UniqueViolation as error:  # the update changes no key: `BOT_CONSTRAINT` is the bot's claim
        if error.diag.constraint_name != BOT_CONSTRAINT:
            raise
        raise _in_use() from None
    # the same device's counters only grow; a lower one is a reset of its local store and replaces the stored count
    reset = reporter == device and (new_refused < refused or new_blocked < blocked)
    audited = moved or reset or (reporter, bool(claimed)) != (device, claim)
    if not audited:  # higher counters of the same device alone: one row per window (`COUNTER_WINDOW`)
        audited = not _counted_since(connection, owner, device, now - COUNTER_WINDOW)
    if not audited:
        return Outcome(changed=True, mismatch=mismatch)
    # before the row's first report there is no device and no count; the same device's same counters replace nothing
    if reporter is None or (reporter == device and not counted):
        return Outcome(changed=True, mismatch=mismatch, audited=True)
    previous = {"previous_device_id": str(reporter), "previous_refused": refused, "previous_blocked": blocked}
    return Outcome(changed=True, mismatch=mismatch, audited=True, previous=previous)


def _counted_since(connection: Connection, owner: UUID, device: UUID, since: datetime) -> bool:
    """Whether `device` wrote a `telegram.status` row of the owner after `since` (the start of the current counter
    window). Such rows carry no organization, so the index `audit_actor_at` finds the device's rows of the window."""
    row = connection.execute(
        "SELECT 1 FROM hub.audit WHERE actor_id = %s AND org_id IS NULL AND at > %s AND action = 'telegram.status'"
        " AND target_kind = 'user' AND target_id = %s LIMIT 1",
        (device, since, str(owner)),
    ).fetchone()
    return row is not None


def claimed(connection: Connection, owner: UUID) -> bool:
    """Whether the owner's row (not removed) claims its bot."""
    row = connection.execute(
        "SELECT claimed FROM hub.telegram_bot_use WHERE owner_id = %s AND removed_at IS NULL", (owner,)
    ).fetchone()
    return row is not None and bool(row[0])


def remove(connection: Connection, record_id: UUID, now: datetime) -> None:
    """The record was deleted: its row stays (the hub never deletes, E-66) with `removed_at` and without its claim, so
    the bot is free for another user and the owner's next record gets a row of its own."""
    _remove_where(connection, "credential_id", record_id, now)


def remove_owner(connection: Connection, owner: UUID, now: datetime) -> None:
    """Every record of the owner is deleted at once (an orphaned registration is released, `auth.jobs`): the owner's
    row stays as `remove` leaves it, `removed_at` and unclaimed."""
    _remove_where(connection, "owner_id", owner, now)


def _remove_where(
    connection: Connection, column: Literal["credential_id", "owner_id"], key: UUID, now: datetime
) -> None:
    query = "UPDATE hub.telegram_bot_use SET claimed = false, removed_at = %s WHERE {} = %s AND removed_at IS NULL"
    connection.execute(sql.SQL(query).format(sql.Identifier(column)), (now, key))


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
