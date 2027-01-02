"""The subscriptions of a user with their readings (ADR-090 sections 1 and 4; 03-api.md section 4.8).

A subscription is a `claude_subscription` credential record (`agent_hub.credentials.records`, kind
`SUBSCRIPTION`). The **primary** record is the one the endpoints from before address; it serves the owner's own
sessions. The endpoints of this area read and delete it, and write it with the use its owner chose, which ends its
mark (`carry`). Further records are created without the mark and never get it.

An organization's records of the second program (`openai_subscription`, ADR-1882) are read by the same functions: their
readings are kept with the record (`subscription_quota`), those of its primary one too.

- `subscription_meta(identity)`: the `subscription_meta` object, with the provider family of the record's kind
  (`provider_of`; no statement of its own).
- `device_row(identity)`: that object with the record's signature, a row of `GET /v1/device/subscriptions`.
- `answer(identity)`: the body of `GET /v1/subscriptions/{id}` and `GET /v1/device/subscriptions/{id}`.
- `own(connection, record_id, user)`: the caller's record, `404 not_found` for anything else (the existence of
  another person's record does not leak).
- `rows_for(connection, user, now)`: `GET /v1/me/subscriptions` - every record of the user, newest change first (then ID
  descending), each with its newest reading: the primary record's from what is kept with its owner (the newest
  reading and its device, every window that stands, `order.of_owner`); a further record's from
  `subscription_quota`; `null` before the first reading. With a reading, `state` names whether the subscription is
  usable now, the window that binds it and the release of an exhausted one - the rule of the summary of `GET
  /v1/orgs/{org}/quotas` (`agent_hub.models.quotas`, ADR-081 section 6), always over the windows the reading shows (for
  the primary record plus its latest limit); `null` without a reading. `fable_state` is the same state for using Fable
  only (the 5 hours, the week and the week of Fable count, `agent_hub.models.quotas`). `duplicate` marks the primary
  record whose account is already a subscription of one of the user's organizations (`agent_hub.subscriptions.accounts`,
  HOT-39), false for every other record. `need` is what the record needs before it can be measured or used again
  (`{cause, blocker, since}`, `need_of`): the measuring device's (`agent_hub.subscriptions.need`), else a login by its
  owner while the provider refuses it (a `blocked` limit of `agent_hub.models.limits`: a further record's by its ID, the
  primary record's by `limits.own_key`) or for a reading the provider refused and that came without a need (the hub's
  own cause `unreadable`); null when it needs nothing. `login_ends_at` is the end of the login the device read in the
  record (`records.keep_end`), null when it names none or no device said so yet.
  `reading_of(...)`: that reading of one record (also of another owner's record, for the usage overview of ADR-103);
  `readings_of(...)` those of many further records in one read (the subscriptions of other owners of the list and the
  summary, ADR-703); `readings_for(...)` those of any records, primary ones too (the usage overview).
- `set_use(...)` / `shared_for(...)`: the plaintext mirror of a further subscription's `use` (ADR-090 section 3) and
  the subscriptions a device is told about (`GET /v1/device/state` `subscriptions.shared`), by the one rule of
  `agent_hub.subscriptions.shared.released_in` (ADR-788), each with the organizations it is released for.
- `store_reading(connection, ...)`: the `quota` item of a further subscription (`agent_hub.usage.outbox`): kept when
  the record is a non-primary subscription of the owner (anything else is dropped without an error: the record may
  have been deleted or marked meanwhile), by the rule of `agent_hub.subscriptions.order`.
- `store_family_reading(connection, ...)` / `family_reading(...)`: the `quota` item with `family` (a subscription login
  of the second agent program, owner decision of 2026-12-14), kept in `subscription_quota` with the record it names -
  without a named one (an older runner) with the one record that runner reads -, and read back for the decision of the
  family's own step (`agent_hub.models.access.own_step`). `record_keys(...)`: the limit keys of a named record.
- `family_records(connection, owner)`: the owner's own subscription logins of the further programs' families with
  their newest readings and stored needs in one read, the rows of "My subscriptions" of the second agent program
  (`agent_hub.subscriptions.summary.program_rows`).
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import datetime
from typing import Any
from uuid import UUID

import psycopg
from psycopg.types.json import Jsonb

from agent_hub.credentials.eligibility import ELIGIBLE_USERS, eligible_users, org_key_owners
from agent_hub.credentials.records import (
    IDENTITY_COLUMNS,
    SUBSCRIPTION,
    SUBSCRIPTION_KINDS,
    Identity,
    identity_of,
    load_identity,
    record_json,
)
from agent_hub.crypto.encoding import b64u_encode, format_time
from agent_hub.db import kept
from agent_hub.errors import HubError
from agent_hub.events import ordered
from agent_hub.log.platform import PlatformState
from agent_hub.models import limits
from agent_hub.models.quotas import further_state, own_usage, unread
from agent_hub.subscriptions import need, order, outcomes
from agent_hub.subscriptions.accounts import duplicate_owners
from agent_hub.subscriptions.reported import by_owner, kind_of
from agent_hub.subscriptions.shared import SERVES_OWNER, Release, released_in, walk_kinds

Connection = psycopg.Connection[Any]
IS_SUBSCRIPTION = "c.kind IN (" + ", ".join(f"'{kind}'" for kind in sorted(SUBSCRIPTION_KINDS)) + ")"
"""SQL over the record `c`: it is a subscription. A row that keeps the ID of a subscription without a foreign key (a
decision, a transfer's item, a tier) joins the record with it: the ID of a deleted one may be another record's now."""


def provider_of(kind: str) -> str:
    """The provider family of a subscription record by its kind (`SUBSCRIPTION_KINDS`), as every list names it
    (`provider`)."""
    return PROVIDER if kind == SUBSCRIPTION else KIND_FAMILIES[kind]


def subscription_meta(identity: Identity) -> dict[str, Any]:
    """The `subscription_meta` object."""
    return {
        "id": str(identity.id),
        "provider": provider_of(identity.kind),
        "owner_id": str(identity.owner.id),
        "primary": identity.primary,
        "version": identity.version,
        "epoch": identity.epoch,
        "created_at": format_time(identity.created_at),
        "updated_at": format_time(identity.updated_at),
    }


def device_row(identity: Identity) -> dict[str, Any]:
    """A row of a device's list: the `subscription_meta` object with the record's signature, which tells the device
    that it holds exactly this login, also one stored again at the same version, without reading the record."""
    return {**subscription_meta(identity), "sig": b64u_encode(identity.sig)}


def answer(identity: Identity) -> dict[str, Any]:
    """The body of a read of one record."""
    return {
        "owner_id": str(identity.owner.id),
        "primary": identity.primary,
        "record": record_json(identity.header_text, identity.ct, identity.sig),
    }


def own(connection: Connection, record_id: UUID, user: UUID) -> Identity:
    """The caller's subscription record, `404 not_found` otherwise."""
    identity = load_identity(connection, record_id, SUBSCRIPTION)
    if identity is None or identity.owner.id != user:
        raise HubError("not_found")
    return identity


def owner_records(connection: Connection, owner: UUID, kind: str = SUBSCRIPTION) -> list[Identity]:
    """Every subscription record of the owner of `kind`, newest change first (then ID descending)."""
    rows = connection.execute(
        f"SELECT {IDENTITY_COLUMNS} FROM hub.credential WHERE owner_id = %s AND kind = %s"
        " ORDER BY updated_at DESC, id DESC",
        (owner, kind),
    ).fetchall()
    return [identity_of(row) for row in rows]


def listed(connection: Connection, identities: Sequence[Identity]) -> list[Identity]:
    """Those of `identities` a list shows (`outcomes.LISTED`), in their order: what a page is cut from and counts."""
    unlisted = outcomes.pending(connection, [identity.id for identity in identities])
    return [identity for identity in identities if identity.id not in unlisted]


def place(identity: Identity) -> tuple[int, int]:
    """The place of a record in the order of `owner_records` (`agent_hub.events.ordered`)."""
    return ordered.newest(identity.updated_at, identity.id)


def placed(identity: Identity) -> tuple[int, int, int]:
    """`place` in the form of a chosen list (`agent_hub.subscriptions.choice.PLACE`)."""
    return (0, *place(identity))


PLACE = (int, int)
"""The types of `place`, for the cursor of a page."""


class Reading(dict[str, Any]):
    """The newest reading of a record, with the fields every answer shows. `since` is the start of its refusal (None for
    one that worked): no answer shows it as a field, `need_of` takes it."""

    def __init__(self, shown: dict[str, Any], since: datetime | None = None) -> None:
        super().__init__(shown)
        self.since = None if since is None else format_time(since)


def _shown(windows: Sequence[order.Window]) -> list[dict[str, Any]]:
    """Windows that stand as every reading names them and as a record keeps them."""
    return [
        {
            "window": window.name,
            "used_percent": window.used,
            "resets_at": None if window.resets is None else format_time(window.resets),
            "severity": window.severity,
        }
        for window in windows
    ]


def _primary_reading(connection: Connection, user: UUID) -> Reading | None:
    kept = order.of_owner(connection, user)
    if kept is None:
        return None
    refused = kept.since is not None
    return further_reading(None if refused else _shown(kept.windows), refused, kept.at, kept.device, kept.since)


FURTHER_READINGS = (
    "SELECT credential_id, windows, unreadable, fetched_at, device_id, unreadable_since"
    " FROM hub.subscription_quota WHERE {where}"
)


def further_reading(
    windows: Any, unreadable: bool, fetched_at: datetime, device: UUID, since: datetime | None = None
) -> Reading:
    """A stored reading of a further subscription (the columns of `FURTHER_READINGS` after its ID) as every reader
    gets it; also the prepared candidate lists of the access decision, which read the same columns but the last in their
    statement (`agent_hub.models.candidate_rows`). `since`: the start of a refusal, that of `fetched_at` without one."""
    shown = {
        "fetched_at": format_time(fetched_at),
        "device_id": str(device),
        "unreadable": unreadable,
        "windows": order.windows_of(windows),
    }
    return Reading(shown, (since or fetched_at) if unreadable else None)


def _further_readings(connection: Connection, where: str, value: UUID | list[UUID]) -> dict[UUID, Reading]:
    return {
        row[0]: further_reading(row[1], row[2], row[3], row[4], row[5])
        for row in connection.execute(FURTHER_READINGS.format(where=where), (value,)).fetchall()
    }


def reading_of(connection: Connection, record: UUID, owner: UUID, primary: bool) -> Reading | None:
    """The newest reading of one subscription record, as `rows_for` gives it (ADR-103 section 2)."""
    if primary:
        return _primary_reading(connection, owner)
    return _further_readings(connection, "credential_id = %s", record).get(record)


def readings_of(connection: Connection, records: Sequence[UUID]) -> dict[UUID, Reading]:
    """The newest readings of further subscription records in one read, by record (as `reading_of` gives each; a
    record without one is missing): the lists of many subscriptions of other owners read them at once."""
    if not records:
        return {}
    return _further_readings(connection, "credential_id = ANY(%s::uuid[])", list(records))


def readings_for(connection: Connection, records: Sequence[tuple[UUID, UUID, str, bool]]) -> dict[UUID, Reading]:
    """The newest readings of any subscription records, by record (as `reading_of` gives each; a record without one is
    missing), each given with its owner, its kind and whether it is the primary one. Where a reading is kept is
    decided here alone: that of the first program's primary record with its owner (`_primary_reading`), that of every
    other record of either program with the record, read at once. An owner has one primary record and it serves its
    owner's sessions alone, so a list holds the caller's and, rarely, one of another owner: each is read on its own."""
    with_owner = {record: owner for record, owner, kind, primary in records if primary and kind == SUBSCRIPTION}
    found = readings_of(connection, [record for record, *_ in records if record not in with_owner])
    for record, owner in with_owner.items():
        reading = _primary_reading(connection, owner)
        if reading is not None:
            found[record] = reading
    return found


PROVIDER_REFUSED, UNREADABLE, MANUAL = "provider_refused", need.UNREADABLE, need.MANUAL
"""The causes the hub derives itself (`need_of`) and their blocker: a login by the owner."""


def need_of(
    stored: dict[str, Any] | None, reading: Reading | None, blocked: datetime | None = None
) -> dict[str, Any] | None:
    """What a record needs (module docstring), derived by the hub once for every client (owner rule 2026-12-10: no
    client infers a state); None when nothing:

    - the stored need of the measuring device (`agent_hub.subscriptions.need`), the more specific word;
    - else, while the provider refuses the record (`blocked`: the time of the first `blocked` limit that holds for it,
      `agent_hub.models.limits`, a `401`/`403`), a login by its owner since that block (cause `provider_refused`,
      blocker `manual`): a new version of the record ends such a block, and for a further record also a reading or
      an answered request that shows its current version works after the block - unless the block is confirmed
      (`agent_hub.models.limits`, "A record that works again") -, never a reset. It is never stored, so it ends with
      the block;
    - else, for a reading its provider refused and that came without a need, a login by its owner since the start of the
      refusal (`Reading.since`; cause `unreadable`, blocker `manual`): the usage endpoint refused the reading alone
      (`403`), so the record may still work, or an older device reported it, which names no need. It is the hub's own
      stored need
      (`need.refused`), or derived from the reading for one from before the hub stored it. A need the device reported
      wins, also while the platform's own login runs (blocker null) or after it stopped at a check for humans
      (`human_check`). The hub cannot see whether the sealed record still holds a token, so this need also stands for a
      record whose token its owner removed after such a reading (the browser's former rule asked only when the opened
      record held one): it asks for a login until a device reads the subscription again;
    - last a stored `login_ending` (ADR-092 section 2), which says that the login works: every other cause proves
      more."""
    ending = stored is not None and stored["cause"] == need.LOGIN_ENDING
    if stored is not None and not ending and stored["cause"] != UNREADABLE:
        return stored
    if blocked is not None:
        return {"cause": PROVIDER_REFUSED, "blocker": MANUAL, "since": format_time(blocked)}
    if stored is not None and not ending:
        return stored
    if reading is None or not reading["unreadable"]:
        return stored
    return {"cause": UNREADABLE, "blocker": MANUAL, "since": reading.since}


def blocked_since(found: Sequence[limits.Limit]) -> datetime | None:
    """Since when the provider refuses an access: the time of the first of its `blocked` limits that hold (`found`:
    those of one access key, `limits.active`), None while none holds."""
    return min((limit.at for limit in found if limit.kind == limits.BLOCKED), default=None)


def access_keys(identity: Identity) -> list[str]:
    """The keys the hub keeps the limits of a subscription record under (`agent_hub.models.limits`): the record's ID for
    a further one, `limits.own_key` for a person's primary one, and both for an organization's primary one of the second
    program - its sessions' refusals are kept under the ID, the marks of its readings under the family's key."""
    return _keys(identity.id, identity.owner.id, identity.primary, identity.kind)


def _keys(record: UUID, owner: UUID, primary: bool, kind: str) -> list[str]:
    if not primary:
        return [str(record)]
    if kind == SUBSCRIPTION:
        return [limits.own_key(owner)]
    return [str(record), limits.own_key(owner, KIND_FAMILIES[kind])]


KEYS_OF = "SELECT c.id, c.owner_id, c.is_primary, c.kind FROM hub.credential c WHERE c.id = ANY(%s::uuid[]) AND "
"""The facts `access_keys` reads of some subscription records, by their primary keys (`keys_of`; `IS_SUBSCRIPTION`
follows)."""


def keys_of(connection: Connection, records: Sequence[UUID]) -> set[str]:
    """The keys the limits of the subscription records `records` are kept under (`access_keys`), of those that exist:
    a report that names a record by its ID - what it needs above all - concerns every row that read one of them, also
    the owner's, which reads the primary record under the own key. One read by primary keys."""
    rows = connection.execute(KEYS_OF + IS_SUBSCRIPTION, (list(records),)).fetchall()
    return {key for record, owner, primary, kind in rows for key in _keys(record, owner, primary, kind)}


def rows_for(
    connection: Connection,
    user: UUID,
    now: datetime,
    identities: list[Identity] | None = None,
    *,
    held: Mapping[str, list[limits.Limit]] | None = None,
) -> list[dict[str, Any]]:
    """`GET /v1/me/subscriptions` (module docstring); `identities`: the user's records when the caller read them
    already (`owner_records`), so they are read once. Also the rows of an organization's records of both programs
    (`orgowned.org_records`), in the same statements: a record of the second program is judged as a further one, and the
    limits of its primary one are those under its ID and under the family's key of the organization, as the access
    decision reads them (`agent_hub.models.access._program_reads`). `held`: the limits that hold for the keys of
    every record (`access_keys`) and for the owner's own one, when the caller read them already (`limits.active`).
    Nothing is read for no record."""
    if identities is not None and not identities:
        return []
    records = owner_records(connection, user) if identities is None else identities
    # before the readings: a reading ends the failure in its transaction, so a record without a failure here has its
    # reading below (ADR-1892 section 6d)
    failed = outcomes.failures(connection, [identity.id for identity in records])
    readings = _further_readings(connection, "owner_id = %s", user)
    needs = need.of_owner(connection, user)
    # one read per program the user holds a primary record of (a primary one alone is a duplicate, `accounts`)
    held_primary = sorted({identity.kind for identity in records if identity.primary})
    duplicate = {kind for kind in held_primary if duplicate_owners(connection, [user], kind)}
    # the limits the hub keeps centrally (ADR-818 section 6): a further record's by its ID, the primary record's by the
    # owner's key (`limits.own_key`, ended by `limits.renewed`)
    own = limits.own_key(user)
    keys = {identity.id: access_keys(identity) for identity in records}
    asked = [own, *(key for found in keys.values() for key in found)]
    active = limits.active(connection, asked, now) if held is None else held
    owned = {identity.id for identity in records if by_owner(identity.kind, identity.primary)}
    own_reading = _primary_reading(connection, user) if owned else None
    read = {i.id: own_reading if i.id in owned else readings.get(i.id) for i in records}
    # a record is listed only with an outcome of its measurement (ADR-1892 section 6d): its reading, its failure or both
    # and only as a finished one with an address (`outcomes.LISTED`, section 6e)
    unlisted = outcomes.pending(connection, read)
    found = []
    for identity in records:
        reading = read[identity.id]
        failure = outcomes.beside(failed.get(identity.id), reading)
        if identity.id in unlisted or (reading is None and failure is None):
            continue
        its = [limit for key in keys[identity.id] for limit in active.get(key, [])]
        blocked = blocked_since(its)
        if identity.primary and identity.kind == SUBSCRIPTION:
            state, fable = (
                None if reading is None else own_usage(connection, user, reading["windows"], now, fable=f, held=its)
                for f in (False, True)
            )
        else:
            # the state everybody reads, with the limit the hub keeps centrally (ADR-818 section 6)
            windows, limit = None if reading is None else reading["windows"], limits.state(its)
            state = further_state(windows, now, limit)
            fable = further_state(windows, now, limit, fable=True)
        state, fable = unread(state, reading), unread(fable, reading)
        row = {**subscription_meta(identity), "reading": reading, "state": state, "fable_state": fable}
        row["failure"] = failure
        row["login_ends_at"] = None if identity.login_ends_at is None else format_time(identity.login_ends_at)
        wanted = need_of(needs.get(identity.id), reading, blocked)
        found.append({**row, "duplicate": identity.primary and identity.kind in duplicate, "need": wanted})
    return found


_KEPT = (
    "SELECT windows, unreadable, fetched_at, device_id, unreadable_since, whole_at, windows_at, mark, shown_at"
    " FROM hub.subscription_quota WHERE credential_id = "
)
_KEPT_RECORD = _KEPT + "%(id)s FOR UPDATE"
_KEPT_FAMILY = (
    _KEPT + "(SELECT c.id FROM hub.credential c WHERE c.owner_id = %(owner)s AND c.kind = %(kind)s AND c.is_primary)"
    " FOR UPDATE"
)
"""What is kept with a record, locked: a second reading of it waits for the first one and then reads what that kept. The
first two readings of a record wait for each other at the record itself (`outcomes.of_former`)."""
_UPSERT = (
    "INSERT INTO hub.subscription_quota (credential_id, owner_id, windows, unreadable, fetched_at, device_id,"
    " unreadable_since, whole_at, windows_at, mark, shown_at) SELECT c.id, c.owner_id, %(windows)s::jsonb,"
    " %(unreadable)s, %(fetched)s, %(device)s, %(since)s::timestamptz, %(whole_at)s::timestamptz,"
    " %(windows_at)s::jsonb, %(mark)s::text, %(shown)s::timestamptz FROM hub.credential c"
    " WHERE c.owner_id = %(owner)s AND c.kind = %(kind)s AND {which}"
    " ON CONFLICT (credential_id) DO UPDATE SET "
    + ", ".join(
        f"{name} = EXCLUDED.{name}"
        for name in (
            *("windows", "unreadable", "fetched_at", "device_id"),
            *("unreadable_since", "whole_at", "windows_at", "mark", "shown_at"),
        )
    )
)
"""Keep a state (`order.Kept`) with a record, in the place of the one before."""
UPSERT_READING = _UPSERT.format(which="c.id = %(id)s AND NOT c.is_primary")


def _kept(connection: Connection, query: str, names: Mapping[str, Any]) -> order.Kept | None:
    """The state that is kept with a record (`_KEPT_RECORD`, `_KEPT_FAMILY`), None before the first reading. The start
    of a refusal is null in a row of the hub before the column (migration
    `20261229030002_subscription_quota_unreadable_since`), which starts with the reading it holds. That hub writes no
    start: after a rollback the column stays as this hub left it, so where a good reading and a new refusal came under
    that hub, the refusal counts from the older start until the next good reading."""
    row = connection.execute(query, names).fetchone()
    if row is None:
        return None
    windows, unreadable, at, device, since, whole, times, mark, shown = row
    if unreadable:
        return order.Kept(at, device, at, since=since or at)
    observed = {name: datetime.fromisoformat(time) for name, time in (times or {}).items()}
    found = [
        order.Window(name, used, resets, severity, observed.get(name, at), device)
        for name, used, resets, severity in _named(windows)
    ]
    kept = replace(order.kept_of(found, whole=whole, at=at, device=device), shown=shown)
    # this hub writes the time of the newest window as that of the reading (`order.kept_of`); a later one is another
    # hub's, which stored the same windows again and left their times and the mark as they were
    if kept.at == at and mark == order.mark_of(kept):
        return kept
    # the windows of another hub: all of them are of the reading the row names, whatever times it still holds
    one = tuple(replace(window, at=at) for window in kept.windows)
    return order.whole_reading(order.Kept(at, device, None, one, shown=shown))


def _named(windows: Sequence[Mapping[str, Any]]) -> tuple[order.Named, ...]:
    """The windows of a report, or of a record, as the rule takes them."""

    def time(text: str | None) -> datetime | None:
        return None if text is None else datetime.fromisoformat(text)

    return tuple(
        (str(item["window"]), item["used_percent"], time(item.get("resets_at")), item.get("severity"))
        for item in windows
    )


def _values(kept: order.Kept) -> dict[str, Any]:
    """The columns of a state that is kept with a record."""
    refused = kept.since is not None
    return {
        "windows": None if refused else Jsonb(_shown(kept.windows)),
        "unreadable": refused,
        "fetched": kept.at,
        "device": kept.device,
        "since": kept.since,
        "whole_at": kept.whole,
        "windows_at": None if refused else Jsonb({window.name: window.at.isoformat() for window in kept.windows}),
        "mark": None if refused else order.mark_of(kept),
        "shown": kept.shown,
    }


def _reported(connection: Connection, read: str, write: str, names: Mapping[str, Any], report: order.Report) -> None:
    """One more report of a subscription whose reading is kept with its record."""
    kept = _kept(connection, read, names)
    found = order.after(kept, report)
    if found is not kept:
        connection.execute(write, {**names, **_values(found)})


def store_reading(
    connection: Connection,
    *,
    subscription: UUID,
    owner: UUID,
    windows: list[dict[str, Any]] | None,
    fetched_at: datetime,
    device: UUID,
    whole_at: datetime | None,
    received: datetime | None = None,
) -> None:
    """Keep the reading of a further subscription (module docstring); `windows` None = unreadable; `whole_at` is
    `fetched_at` for a complete one, None for a partial one (`order.complete`); `received`: when the hub received it."""
    named = None if windows is None else _named(windows)
    _reported(
        connection,
        _KEPT_RECORD,
        UPSERT_READING,
        {"id": subscription, "owner": owner, "kind": kind_of(None)},
        order.Report(fetched_at, device, named, whole_at is not None, received),
    )


def carry(
    connection: Connection, record_id: UUID, owner: UUID, kind: str, now: datetime, *, holder: UUID | None = None
) -> None:
    """A person's record of `kind` is no primary one any more (`records.unmark`), or left its owner in a transfer for
    `holder`, who owns it now: what is kept by its owner is kept with
    the record from now on, so its lists show the same figures and no session is placed on a used-up quota: the marks
    that hold and what its blocks prove of its login (`limits.carry`) and, where the owner keeps the reading
    (`by_owner`), the newest reading and the limit an older runner reported of it (`limits.carry_reported`), which ends
    with the owner."""
    limits.carry(connection, limits.own_key(owner, KIND_FAMILIES.get(kind)), record_id, now)
    if by_owner(kind, True):
        limits.carry_reported(connection, owner, record_id, now, org=holder)
        limits.end_reported(connection, owner, now)
    kept = order.of_owner(connection, owner) if by_owner(kind, True) else None
    if kept is not None:
        # in the place of what the record still holds from before it was the primary one: its owner had that reading
        # from `carry_back` on, so whatever of it stands is among the owner's, and a window or a refusal that ended
        # meanwhile is not. The replaced reading stays in the history.
        names = {"id": record_id, "owner": holder or owner, "kind": kind}
        connection.execute(UPSERT_READING, {**names, **_values(kept)})


def carry_back(connection: Connection, record_id: UUID, owner: UUID, kind: str, now: datetime) -> None:
    """The other way of `carry`: a record of `kind` came back to the person `owner` as the primary one. The marks of a
    used-up quota that hold, what its blocks prove of its login (`limits.carry_back`) and, where the owner keeps the
    reading (`by_owner`), the newest reading of the record take the place of what an earlier primary record left with
    the owner, the limit an older runner reported of that one among them (`limits.end_reported`)."""
    limits.carry_back(connection, record_id, limits.own_key(owner, KIND_FAMILIES.get(kind)), now)
    if by_owner(kind, True):
        limits.end_reported(connection, owner, now)
        outcomes.forget(connection, owner=owner, kind=kind)
        kept = _kept(connection, _KEPT_RECORD, {"id": record_id})
        if kept is not None:
            order.keep_with_owner(connection, owner, kept)


UPSERT_RECORD_READING = _UPSERT.format(which="c.id = %(id)s")
"""The reading of exactly the owner's record of a further program an item names (`subscription_id` with `family`)."""
UPSERT_FAMILY_READING = _UPSERT.format(which="c.is_primary")
"""The reading of an owner's own subscription login of a further program's family (`store_family_reading`): kept with
that record (the one record of its kind and owner, `credential_owner_primary`), as the reading of a further
subscription is kept with its record; it goes with the record (`ON DELETE CASCADE`)."""
FAMILY_READING = (
    "SELECT q.windows, q.unreadable, q.fetched_at FROM hub.credential c"
    " JOIN hub.subscription_quota q ON q.credential_id = c.id"
    " WHERE c.owner_id = %s AND c.kind = %s AND c.is_primary"
)
FAMILY_KINDS = {"openai": "openai_subscription"}
"""A further program's family -> the kind of its owner's subscription login (`QuotaBody.family`)."""
KIND_FAMILIES = {kind: family for family, kind in FAMILY_KINDS.items()}
PROVIDER = "claude"
"""The provider family of the first program's records (`SUBSCRIPTION`)."""


def store_family_reading(
    connection: Connection,
    *,
    owner: UUID,
    family: str,
    windows: list[dict[str, Any]] | None,
    fetched_at: datetime,
    device: UUID,
    whole: bool,
    record: UUID | None = None,
    received: datetime | None = None,
) -> None:
    """Keep the reading of a subscription login of `family` of the owner: of exactly `record` (`UPSERT_RECORD_READING`),
    or without one - an item of an older runner - of the one record it reads (`UPSERT_FAMILY_READING`); `windows` None =
    unreadable, `whole`: a complete reading (`order.complete`), `received`: when the hub received it. Dropped
    without an error while the owner holds no such record (it may have been deleted meanwhile); kept by the rule of
    `agent_hub.subscriptions.order`."""
    named = None if windows is None else _named(windows)
    _reported(
        connection,
        _KEPT_FAMILY if record is None else _KEPT_RECORD,
        UPSERT_FAMILY_READING if record is None else UPSERT_RECORD_READING,
        {"id": record, "owner": owner, "kind": FAMILY_KINDS[family]},
        order.Report(fetched_at, device, named, whole, received),
    )


def record_keys(connection: Connection, owner: UUID, family: str, record: UUID) -> list[str]:
    """The keys the limits of the owner's record `record` of `family` are kept under (`access_keys`); none when the
    owner holds no such record of that family."""
    identity = load_identity(connection, record, FAMILY_KINDS[family])
    return [] if identity is None or identity.owner.id != owner else access_keys(identity)


def family_reading(connection: Connection, owner: UUID | str, family: str) -> dict[str, Any] | None:
    """The newest reading of the owner's own subscription login of `family` (`windows`, `unreadable`, `fetched_at`),
    None before the first one, without such a record or for a family without such a login."""
    kind = FAMILY_KINDS.get(family)
    if kind is None:
        return None
    row = connection.execute(FAMILY_READING, (owner, kind)).fetchone()
    if row is None:
        return None
    return {"windows": order.windows_of(row[0]), "unreadable": row[1], "fetched_at": row[2]}


@dataclass(frozen=True)
class FamilyRecord:
    """An own subscription login of the owner of a further program's family (`family_records`): the family, the stored
    record, its newest reading as `rows_for` names a reading (None before the first one) and the stored need of the
    measuring device (`agent_hub.subscriptions.need`, None without one)."""

    family: str
    identity: Identity
    reading: Reading | None
    failure: dict[str, Any] | None = None
    """Why its newest measurement gave no reading (`outcomes.beside`)."""
    need: dict[str, Any] | None = None


FAMILY_RECORDS = (
    "SELECT "
    + ", ".join(f"c.{column.strip()}" for column in IDENTITY_COLUMNS.split(","))
    + ", q.windows, q.unreadable, q.fetched_at, q.device_id, q.unreadable_since, x.cause, x.failed_at, n.cause,"
    " n.blocker, n.since"
    " FROM hub.credential c"
    " LEFT JOIN hub.subscription_quota q ON q.credential_id = c.id"
    " LEFT JOIN hub.subscription_failure x ON x.credential_id = c.id"
    " LEFT JOIN hub.subscription_need n ON n.credential_id = c.id AND n.cause <> ALL(%s::text[])"
    f" WHERE c.owner_id = %s AND c.kind = ANY(%s) AND {outcomes.LISTED}"
    " ORDER BY c.kind, c.is_primary DESC, c.id"
)
"""Every own subscription login of a further program's family of the owner with its newest reading and its stored
need, in one read (`family_records`), of each kind the primary one first, by the index `credential_owner_kinds`. A need
of a record in no list (`outcomes.UNSHOWN`) is none (`need.of_owner`)."""


def family_records(connection: Connection, owner: UUID) -> list[FamilyRecord]:
    """The listed own subscription logins (`outcomes.LISTED`) of the further programs' families (`FAMILY_KINDS`), the
    primary one and the further ones, by kind, each with its newest reading in the form of `rows_for` (`fetched_at` as
    text, `device_id`, `unreadable`, `windows`) and its stored need: the rows of "My subscriptions" of the second agent
    program (`agent_hub.subscriptions.summary.program_rows`)."""
    width = len(IDENTITY_COLUMNS.split(","))
    found = []
    for row in connection.execute(FAMILY_RECORDS, (list(outcomes.UNSHOWN), owner, list(KIND_FAMILIES))).fetchall():
        identity = identity_of(row[:width])
        windows, unreadable, fetched, device, start, failed, failed_at, cause, blocker, since = row[width:]
        reading = None if fetched is None else further_reading(windows, unreadable, fetched, device, start)
        named = None if failed is None else {"cause": str(failed), "at": format_time(failed_at)}
        failure = outcomes.beside(named, reading)
        wanted = None if cause is None else need.body(cause, blocker, since)
        family = KIND_FAMILIES[identity.kind]
        found.append(FamilyRecord(family, identity, reading, failure=failure, need=wanted))
    return found


POOL = "pool"
"""The operator's pool among those a record serves (`serves`); every other one is an ID."""
_SERVES = (
    "SELECT COALESCE(u.pool, false), COALESCE(u.orgs, '[]'::jsonb),"
    " CASE WHEN c.is_primary AND c.owner_kind = 'user' THEN c.owner_id::text END FROM hub.credential c"
    " LEFT JOIN hub.subscription_use u ON u.credential_id = c.id WHERE c.id = %s"
)


def serves(connection: Connection, record_id: UUID) -> frozenset[str]:
    """Whom a stored subscription of either program serves: the organizations and the person its mirrored use names, the
    pool (`POOL`), and its person while it is that person's primary record. Nobody for a record that is not there."""
    row = connection.execute(_SERVES, (record_id,)).fetchone()
    if row is None:
        return frozenset()
    pool, orgs, person = row
    return frozenset([*map(str, orgs), *([POOL] if pool else []), *([person] if person else [])])


def releases_further(connection: Connection, found: Identity, *, pool: bool, orgs: Sequence[str]) -> bool:
    """Whether a use releases the record `found` to someone it does not serve yet (`serves`): the pool, an organization
    or the person. Read before `set_use` replaces the mirror."""
    return not serves(connection, found.id).issuperset([*orgs, *([POOL] if pool else [])])


def set_use(
    connection: Connection, record_id: UUID, owner: UUID, *, pool: bool, orgs: list[str], now: datetime
) -> None:
    """The mirror of a further subscription's sealed `use` (ADR-090 section 3): replaced, or removed when it allows
    nothing (measure only). Every write of the record sends the mirror again: the same values change nothing, so
    `set_at` stays the time they were set (rule E-66, task 01a2699c)."""
    if not pool and not orgs:
        connection.execute("DELETE FROM hub.subscription_use WHERE credential_id = %s", (record_id,))
        return
    connection.execute(
        "INSERT INTO hub.subscription_use (credential_id, owner_id, pool, orgs, set_at) VALUES (%s, %s, %s, %s, %s)"
        " ON CONFLICT (credential_id) DO UPDATE SET pool = EXCLUDED.pool, orgs = EXCLUDED.orgs,"
        " set_at = EXCLUDED.set_at"
        " WHERE (hub.subscription_use.pool, hub.subscription_use.orgs) IS DISTINCT FROM (EXCLUDED.pool, EXCLUDED.orgs)",
        (record_id, owner, pool, Jsonb(sorted(set(orgs))), now),
    )


OWN_ON_DEVICE = (
    "SELECT c.id, c.owner_id, c.kind FROM hub.credential c WHERE c.owner_id IN (" + ELIGIBLE_USERS + ")"
    " AND c.kind = ANY(%(kinds)s::text[]) AND c.owner_kind = 'user' AND NOT c.is_primary"
    " AND " + SERVES_OWNER.format(c="c") + " ORDER BY c.id"
)
"""The records persons use for their own sessions besides the marked one (`shared.own_used`), of every person whose
`CK` a device holds (`eligibility.eligible_users`)."""


def own_read(device: UUID | str, kinds: Sequence[str]) -> kept.Read:
    """The read of `OWN_ON_DEVICE` for `device` and `kinds`: one statement on its own, so the device state counts it
    with its other lists (`agent_hub.db.kept.foresee`)."""
    return kept.Read(OWN_ON_DEVICE, {"device": UUID(str(device)), "kinds": sorted(kinds)})


def shared_for(
    connection: Connection,
    device: UUID,
    orgs: list[str],
    platform: PlatformState | None,
    *,
    kinds: Sequence[str] | None = None,
    jit_off: bool = False,
    own: bool = False,
) -> list[dict[str, Any]]:
    """The further subscriptions the device may be asked to use (ADR-788): the rule of `shared.released_in` over the
    organizations the device serves - the operator's pool only with `platform`, the verified platform state, which the
    caller gives for a platform device only - each with `orgs`, the organizations among them whose sessions may use it,
    and only those whose owner's credential key the device holds (a user's `CK`, or an organization's key for a
    subscription the organization owns, ADR-1892; the rule of `eligibility.eligible_owners` for every owner at once);
    ordered by record ID. The runner uses one for a session only when `orgs` names the session's organization and the
    sealed `use` allows it as well. `kinds`: the programs whose releases the device reads (None:
    `shared.walk_kinds`) - with those of the second one (a device that announced `model.program_personal`) each row
    names its `kind`, so the runner opens it as a record of that program; an older runner takes every row for one
    of the first program and gets no other, in the former form. `jit_off` as in `shared.released_in`.

    `own`: the device takes the records persons use for their own sessions (`shared.takes_own`): each of a person whose
    `CK` it holds is listed as well, with that person's own ID among `orgs` - the record serves the sessions of its
    owner, whatever organization they are in (`shared.own_used`). A device without it gets the rows as before."""
    asked = walk_kinds() if kinds is None else tuple(kinds)
    releases = released_in(connection, orgs, platform, kinds=asked, jit_off=jit_off)
    named = asked != walk_kinds()
    owners = {release.owner for release in releases}
    holding = org_key_owners(connection, device, owners) | eligible_users(connection, device) if owners else set()
    serving = {release.id: release.orgs() for release in releases}
    listed = {release.id: release for release in releases}
    for record, owner, kind in kept.rows(connection, own_read(device, asked)) if own else ():
        serving[record] = sorted({*serving.get(record, []), str(owner)})
        listed.setdefault(record, Release(record, owner, str(kind), (str(owner),), ()))
        holding.add(owner)  # the statement gives the records of persons whose key the device holds
    found = [
        {
            "subscription_id": str(release.id),
            "owner_id": str(release.owner),
            "orgs": serving[release.id],
            **({"kind": release.kind} if named else {}),
        }
        for release in listed.values()
        if release.owner in holding
    ]
    return sorted(found, key=lambda row: row["subscription_id"])
