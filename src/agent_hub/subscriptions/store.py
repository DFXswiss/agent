"""The subscriptions of a user with their readings (ADR-090 sections 1 and 4; 03-api.md section 4.8).

A subscription is a `claude_subscription` credential record (`agent_hub.credentials.records`, kind
`SUBSCRIPTION`). The **primary** record is the one the endpoints from before address; it serves the owner's own
sessions. The endpoints of this area read and delete it, and write it with the use its owner chose, which ends its
mark (`carry`). Further records are created without the mark and never get it.

An organization's records of the second program (`openai_subscription`, ADR-1882) are read by the same functions: their
readings are kept with the record (`subscription_quota`), those of its primary one too.

- `subscription_meta(identity)`: the `subscription_meta` object, with the provider family of the record's kind
  (`provider_of`; no statement of its own).
- `answer(identity)`: the body of `GET /v1/subscriptions/{id}` and `GET /v1/device/subscriptions/{id}`.
- `own(connection, record_id, user)`: the caller's record, `404 not_found` for anything else (the existence of
  another person's record does not leak).
- `rows_for(connection, user, now)`: `GET /v1/me/subscriptions` - every record of the user, newest change first (then ID
  descending), each with its newest reading, kept with the record in `subscription_quota` (ADR-1892 section 6g); `null`
  before the first reading. With a reading, `state` names whether the subscription is
  usable now, the window that binds it and the release of an exhausted one - the rule of the summary of `GET
  /v1/orgs/{org}/quotas` (`agent_hub.models.quotas`, ADR-081 section 6), always over the windows the reading shows
  (for the primary record plus its latest observed limit); `null` without a reading. `fable_state` is the same state
  for using Fable only (the 5 hours, the week and
  the week of Fable count, `agent_hub.models.quotas`). `duplicate` marks the primary record whose account is already a
  subscription of one of the user's organizations (`agent_hub.subscriptions.accounts`, HOT-39), false for every other
  record. `need` is what the record needs before it can be measured or used again (`{cause, blocker, since}`,
  `need_of`): the measuring device's (`agent_hub.subscriptions.need`), else a login by its owner while the provider
  refuses it (a `blocked` limit of `agent_hub.models.limits`: a further record's by its ID, the primary record's by
  `limits.own_key`) or for a reading the provider refused and that came without a need (the hub's own cause
  `unreadable`); null when it needs nothing.
  `reading_of(...)`: that reading of one record; `readings_of(...)` those of many records in one read, whoever owns
  them and whether or not they are primary (the lists, the summary of ADR-703, the usage overview of ADR-103).
- `set_use(...)` / `shared_for(...)`: the plaintext mirror of a further subscription's `use` (ADR-090 section 3) and
  the subscriptions a device is told about (`GET /v1/device/state` `subscriptions.shared`), by the one rule of
  `agent_hub.subscriptions.shared.released_in` (ADR-788), each with the organizations it is released for.
- `store_reading(connection, ...)`: the reading of a `quota` item (`agent_hub.usage.outbox`) of either program, a
  person's or an organization's: kept with the record it is about when the owner holds that record of the item's program
  (anything else is dropped without an error: the record may have been deleted meanwhile), the newer `fetched_at` wins.
  `store_limit(connection, ...)`: the limit the item says its device observed, kept with the record likewise.
- `family_reading(...)`: the newest reading of the record an owner's own step means, for the decision
  (`agent_hub.models.access.own_step`). `record_keys(...)`: the limit keys of a named record.
- `family_records(connection, owner)`: the owner's own subscription logins of the further programs' families with
  their newest readings and stored needs in one read, the rows of "My subscriptions" of the second agent program
  (`agent_hub.subscriptions.summary.program_rows`).
"""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any
from uuid import UUID

import psycopg
from psycopg.types.json import Jsonb

from agent_hub.credentials.eligibility import eligible_users, org_key_owners
from agent_hub.credentials.records import (
    IDENTITY_COLUMNS,
    SUBSCRIPTION,
    SUBSCRIPTION_KINDS,
    Identity,
    identity_of,
    load_identity,
    record_json,
)
from agent_hub.crypto.encoding import format_time
from agent_hub.errors import HubError
from agent_hub.events import ordered
from agent_hub.log.platform import PlatformState
from agent_hub.models import limits
from agent_hub.models.quotas import further_state, own_usage, unread
from agent_hub.subscriptions import need, outcomes
from agent_hub.subscriptions.accounts import duplicate_owners
from agent_hub.subscriptions.reported import kind_of
from agent_hub.subscriptions.shared import released_in, walk_kinds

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


FURTHER_READINGS = (
    "SELECT credential_id, windows, unreadable, fetched_at, device_id FROM hub.subscription_quota WHERE {where}"
)


def further_reading(windows: Any, unreadable: bool, fetched_at: datetime, device: UUID) -> dict[str, Any]:
    """A stored reading of a subscription (the columns of `FURTHER_READINGS` after its ID) as every reader
    gets it; also the prepared candidate lists of the access decision, which read the same columns in their statement
    (`agent_hub.models.candidate_rows`)."""
    return {
        "fetched_at": format_time(fetched_at),
        "device_id": str(device),
        "unreadable": unreadable,
        "windows": [] if windows is None else list(windows),
    }


def _further_readings(connection: Connection, where: str, value: UUID | list[UUID]) -> dict[UUID, dict[str, Any]]:
    return {
        row[0]: further_reading(row[1], row[2], row[3], row[4])
        for row in connection.execute(FURTHER_READINGS.format(where=where), (value,)).fetchall()
    }


def reading_of(connection: Connection, record: UUID) -> dict[str, Any] | None:
    """The newest reading of one subscription record, as `rows_for` gives it (ADR-103 section 2)."""
    return _further_readings(connection, "credential_id = %s", record).get(record)


def readings_of(connection: Connection, records: Sequence[UUID]) -> dict[UUID, dict[str, Any]]:
    """The newest readings of subscription records in one read, by record (as `reading_of` gives each; a record without
    one is missing), whoever owns them: the lists of many subscriptions read them at once."""
    if not records:
        return {}
    return _further_readings(connection, "credential_id = ANY(%s::uuid[])", list(records))


PROVIDER_REFUSED, UNREADABLE, MANUAL = "provider_refused", need.UNREADABLE, need.MANUAL
"""The causes the hub derives itself (`need_of`) and their blocker: a login by the owner."""


def need_of(
    stored: dict[str, Any] | None, reading: dict[str, Any] | None, blocked: datetime | None = None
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
    - else, for a reading its provider refused and that came without a need, a login by its owner since the first
      refusal (cause `unreadable`, blocker `manual`): the usage endpoint refused the reading alone (`403`), so the
      record may still work, or an older device reported it, which names no need. It is the hub's own stored need
      (`need.refused`), or derived from the reading for one from before the hub stored it. A need the device reported
      wins, also while the platform's own login runs (blocker null) or after it stopped at a check for humans
      (`human_check`). The hub cannot see whether the sealed record still holds a token, so this need also stands for a
      record whose token its owner removed after such a reading (the browser's former rule asked only when the opened
      record held one): it asks for a login until a device reads the subscription again."""
    if stored is not None and stored["cause"] != UNREADABLE:
        return stored
    if blocked is not None:
        return {"cause": PROVIDER_REFUSED, "blocker": MANUAL, "since": format_time(blocked)}
    if stored is not None:
        return stored
    if reading is None or not reading["unreadable"]:
        return None
    return {"cause": UNREADABLE, "blocker": MANUAL, "since": reading["fetched_at"]}


def blocked_since(found: Sequence[limits.Limit]) -> datetime | None:
    """Since when the provider refuses an access: the time of the first of its `blocked` limits that hold (`found`:
    those of one access key, `limits.active`), None while none holds."""
    return min((limit.at for limit in found if limit.kind == limits.BLOCKED), default=None)


def access_keys(identity: Identity) -> list[str]:
    """The keys the hub keeps the limits of a subscription record under (`agent_hub.models.limits`): the record's ID for
    a further one, `limits.own_key` for a person's primary one, and both for an organization's primary one of the second
    program - its sessions' refusals are kept under the ID, the marks of its readings under the family's key."""
    if not identity.primary:
        return [str(identity.id)]
    if identity.kind == SUBSCRIPTION:
        return [limits.own_key(identity.owner.id)]
    return [str(identity.id), limits.own_key(identity.owner.id, KIND_FAMILIES[identity.kind])]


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
    read = {identity.id: readings.get(identity.id) for identity in records}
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
        wanted = need_of(needs.get(identity.id), reading, blocked)
        found.append({**row, "duplicate": identity.primary and identity.kind in duplicate, "need": wanted})
    return found


UPSERT_READING = (
    "INSERT INTO hub.subscription_quota AS q"
    " (credential_id, owner_id, windows, unreadable, fetched_at, device_id, unreadable_since)"
    " SELECT c.id, c.owner_id, %(windows)s, %(unreadable)s, %(fetched)s, %(device)s,"
    " CASE WHEN %(unreadable)s THEN %(fetched)s::timestamptz END FROM hub.credential c"
    " WHERE c.id = %(id)s AND c.owner_id = %(owner)s AND c.kind = %(kind)s"
    " ON CONFLICT (credential_id) DO UPDATE SET windows = EXCLUDED.windows, unreadable = EXCLUDED.unreadable,"
    " fetched_at = EXCLUDED.fetched_at, device_id = EXCLUDED.device_id,"
    " unreadable_since = CASE WHEN EXCLUDED.unreadable AND q.unreadable THEN COALESCE(q.unreadable_since, q.fetched_at)"
    " ELSE EXCLUDED.unreadable_since END"
    " WHERE q.fetched_at <= EXCLUDED.fetched_at"
)
"""The reading of exactly the owner's record an item is about; the first refusal of a row of them stays its begin."""
UPSERT_LIMIT = (
    "INSERT INTO hub.subscription_limit AS l (credential_id, owner_id, at, until, readable, device_id, fetched_at)"
    " SELECT c.id, c.owner_id, %(at)s, %(until)s::timestamptz, %(readable)s, %(device)s, %(fetched)s"
    " FROM hub.credential c"
    " WHERE c.id = %(id)s AND c.owner_id = %(owner)s AND c.kind = %(kind)s"
    " ON CONFLICT (credential_id) DO UPDATE SET at = EXCLUDED.at, until = EXCLUDED.until, readable = EXCLUDED.readable,"
    " device_id = EXCLUDED.device_id, fetched_at = EXCLUDED.fetched_at WHERE l.at <= EXCLUDED.at"
)
RELEASE_LIMIT = (
    "UPDATE hub.subscription_limit SET until = %(fetched)s WHERE credential_id = %(id)s AND owner_id = %(owner)s"
    " AND at < %(fetched)s AND (until IS NULL OR until > %(fetched)s)"
)


def store_reading(
    connection: Connection,
    *,
    subscription: UUID,
    owner: UUID,
    windows: list[dict[str, Any]] | None,
    fetched_at: datetime,
    device: UUID,
    family: str | None = None,
) -> None:
    """Keep the reading of a subscription (module docstring); `windows` None = unreadable. `family`: what the item
    names (`reported.kind_of`), so a report about a record of another program changes nothing."""
    connection.execute(
        UPSERT_READING,
        {
            "id": subscription,
            "owner": owner,
            "kind": kind_of(family),
            "windows": None if windows is None else Jsonb(json.loads(json.dumps(windows))),
            "unreadable": windows is None,
            "fetched": fetched_at,
            "device": device,
        },
    )


@dataclass(frozen=True)
class Observed:
    """The latest limit a device observed of a subscription: when, until when (None: no known end), and whether its
    reading worked beside it."""

    at: datetime
    until: datetime | None
    readable: bool


def store_limit(
    connection: Connection,
    observed: Observed | None,
    *,
    subscription: UUID,
    owner: UUID,
    fetched_at: datetime,
    device: UUID,
    family: str | None = None,
) -> None:
    """Keep the limit the item of a reading names (a newer observation replaces an older one, never the reverse), or
    without one release the stored one that was observed before the reading: its `until` becomes the time of the reading
    unless it lies earlier, and the time of the limit stays visible."""
    names: dict[str, Any] = {"id": subscription, "owner": owner, "fetched": fetched_at}
    if observed is None:
        connection.execute(RELEASE_LIMIT, names)
        return
    names |= {"at": observed.at, "until": observed.until, "readable": observed.readable}
    connection.execute(UPSERT_LIMIT, {**names, "device": device, "kind": kind_of(family)})


def carry(connection: Connection, record_id: UUID, owner: UUID, kind: str, now: datetime) -> None:
    """A person's record of `kind` is no primary one any more (`records.unmark`): the marks that hold under the owner's
    key hold under the record's from now on (`limits.carry`), so no session is placed on a used-up quota. Its reading,
    its refusal, its observed limit and its need are the record's already and stay as they are."""
    limits.carry(connection, limits.own_key(owner, KIND_FAMILIES.get(kind)), record_id, now)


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


def record_keys(connection: Connection, owner: UUID, family: str, record: UUID) -> list[str]:
    """The keys the limits of the owner's record `record` of `family` are kept under (`access_keys`); none when the
    owner holds no such record of that family."""
    identity = load_identity(connection, record, FAMILY_KINDS[family])
    return [] if identity is None or identity.owner.id != owner else access_keys(identity)


def family_reading(connection: Connection, owner: UUID | str, family: str | None) -> dict[str, Any] | None:
    """The newest reading of the owner's own subscription login of `family` (`windows`, `unreadable`, `fetched_at`) or,
    for None, of the program whose items name no family; None before the first one, without such a record or for a
    family without such a login."""
    kind = kind_of(None) if family is None else FAMILY_KINDS.get(family)
    if kind is None:
        return None
    row = connection.execute(FAMILY_READING, (owner, kind)).fetchone()
    if row is None:
        return None
    return {"windows": [] if row[0] is None else list(row[0]), "unreadable": row[1], "fetched_at": row[2]}


@dataclass(frozen=True)
class FamilyRecord:
    """An own subscription login of the owner of a further program's family (`family_records`): the family, the stored
    record, its newest reading as `rows_for` names a reading (None before the first one) and the stored need of the
    measuring device (`agent_hub.subscriptions.need`, None without one)."""

    family: str
    identity: Identity
    reading: dict[str, Any] | None
    failure: dict[str, Any] | None = None
    """Why its newest measurement gave no reading (`outcomes.beside`)."""
    need: dict[str, Any] | None = None


FAMILY_RECORDS = (
    "SELECT "
    + ", ".join(f"c.{column.strip()}" for column in IDENTITY_COLUMNS.split(","))
    + ", q.windows, q.unreadable, q.fetched_at, q.device_id, x.cause, x.failed_at, n.cause, n.blocker, n.since"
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
        windows, unreadable, fetched, device, failed, failed_at, cause, blocker, since = row[width:]
        reading = (
            None
            if fetched is None
            else {
                "fetched_at": format_time(fetched),
                "device_id": str(device),
                "unreadable": unreadable,
                "windows": [] if windows is None else list(windows),
            }
        )
        named = None if failed is None else {"cause": str(failed), "at": format_time(failed_at)}
        failure = outcomes.beside(named, reading)
        wanted = None if cause is None else need.body(cause, blocker, since)
        family = KIND_FAMILIES[identity.kind]
        found.append(FamilyRecord(family, identity, reading, failure=failure, need=wanted))
    return found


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


def shared_for(
    connection: Connection,
    device: UUID,
    orgs: list[str],
    platform: PlatformState | None,
    *,
    kinds: Sequence[str] | None = None,
    jit_off: bool = False,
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
    of the first program and gets no other, in the former form. `jit_off` as in `shared.released_in`."""
    asked = walk_kinds() if kinds is None else tuple(kinds)
    releases = released_in(connection, orgs, platform, kinds=asked, jit_off=jit_off)
    named = asked != walk_kinds()
    owners = {release.owner for release in releases}
    holding = org_key_owners(connection, device, owners) | eligible_users(connection, device) if owners else set()
    found = [
        {
            "subscription_id": str(release.id),
            "owner_id": str(release.owner),
            "orgs": release.orgs(),
            **({"kind": release.kind} if named else {}),
        }
        for release in releases
        if release.owner in holding
    ]
    return sorted(found, key=lambda row: row["subscription_id"])
