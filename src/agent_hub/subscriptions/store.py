"""The subscriptions of a user with their readings (ADR-090 sections 1 and 4; 03-api.md section 4.8).

A subscription is a credential record of a kind of `agent_hub.credentials.records.SUBSCRIPTION_KINDS`, one per agent
program. Every record is equal and named by its own ID, whoever owns it (the owner decision of 2026-12-27, ADR-1882);
what it serves is a use of it: its owner's own sessions (`own_use`, `agent_hub.subscriptions.ownuse`), the operator's
pool and organizations (`use`, ADR-090 section 3). The field `primary` of the metadata names the one record a form
without an ID means, for clients and runners from before.

- `subscription_meta(identity)`: the `subscription_meta` object, with the provider family of the record's kind
  (`provider_of`; no statement of its own).
- `answer(identity)`: the body of `GET /v1/subscriptions/{id}` and `GET /v1/device/subscriptions/{id}`.
- `own(connection, record_id, user)`: the caller's record, `404 not_found` for anything else (the existence of
  another person's record does not leak).
- `rows_for(connection, user, now)`: `GET /v1/me/subscriptions` - every record of the user, newest change first (then ID
  descending), each with its newest reading from `subscription_quota`; `null` before the first one. With a reading,
  `state` names whether the subscription is usable now, the window that binds it and the release of an exhausted one -
  the rule of the summary of `GET /v1/orgs/{org}/quotas` (`agent_hub.models.quotas`, ADR-081 section 6) over the windows
  the reading shows, with the limit its measuring device observed last (`subscription_limit`) and those the hub keeps;
  `null` without a reading. `fable_state` is the same state for using Fable only (the 5 hours, the week and
  the week of Fable count, `agent_hub.models.quotas`). `duplicate` marks an own subscription whose account is already a
  subscription of one of the user's organizations (`agent_hub.subscriptions.accounts`, HOT-39), false for every other
  record. `need` is what the record needs before it can be measured or used again (`{cause, blocker, since}`,
  `need_of`): the measuring device's (`agent_hub.subscriptions.need`), else a login by its owner while the provider
  refuses it (a `blocked` limit of `agent_hub.models.limits`) or for a reading the provider refused and that came
  without a need (the hub's own cause `unreadable`); null when it needs nothing.
  `reading_of(...)`: that reading of one record (also of another owner's record, for the usage overview of ADR-103);
  `readings_of(...)` those of many records in one read.
- `set_use(...)` / `shared_for(...)`: the plaintext mirror of a subscription's `use` (ADR-090 section 3) and
  the subscriptions a device is told about (`GET /v1/device/state` `subscriptions.shared`), by the one rule of
  `agent_hub.subscriptions.shared.released_in` (ADR-788), each with the organizations it is released for.
- `store_reading(connection, ...)`: the windows of a `quota` item (`agent_hub.usage.outbox`), kept when the record is a
  subscription of the owner (anything else is dropped without an error: the record may have been deleted or moved
  meanwhile), the newer `fetched_at` wins. `store_limit(connection, ...)`: the limit of such an item (`Observed`), or
  its release.
- `store_family_reading(connection, ...)`: the `quota` item with `family` (a subscription login of the second agent
  program, owner decision of 2026-12-14), kept in `subscription_quota` with the record it names - without a named one
  (an older runner) with the one record that runner reads -, where the decision of the family's own step reads it
  (`agent_hub.models.access.own_step`, `readings_of`). `record_keys(...)`: the limit keys of a named record.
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
    SUBSCRIPTION,
    SUBSCRIPTION_COLUMNS,
    SUBSCRIPTION_KINDS,
    SUBSCRIPTION_NAMES,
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
from agent_hub.models.quotas import Known, observed_limits, own_usage, unread
from agent_hub.subscriptions import need, outcomes
from agent_hub.subscriptions.accounts import duplicate_records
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
    """The `subscription_meta` object, also the item of a device's list (`GET /v1/device/subscriptions`), which has no
    `own_use`: a device learns which record serves its owner's sessions from the orders alone."""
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
        f"SELECT {SUBSCRIPTION_COLUMNS} FROM hub.credential WHERE owner_id = %s AND kind = %s"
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
    """The newest readings of subscription records in one read, by record (as `reading_of` gives each; a
    record without one is missing): the lists of many subscriptions of other owners read them at once."""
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
    """The key the hub keeps the limits of a subscription record under (`agent_hub.models.limits`): its ID, of either
    program and whoever owns it."""
    return [str(identity.id)]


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
    (`orgowned.org_records`), in the same statements, each judged by its own limits and its own reading, as the access
    decision reads them (`agent_hub.models.access`). `held`: the limits that hold for the keys of
    every record (`access_keys`), when the caller read them already (`limits.active`).
    Nothing is read for no record."""
    if identities is not None and not identities:
        return []
    readings = _further_readings(connection, "owner_id = %s", user)
    needs = need.of_owner(connection, user)
    records = owner_records(connection, user) if identities is None else identities
    # one read per program the user holds a record of
    kinds = sorted({identity.kind for identity in records})
    duplicates = {record for kind in kinds for record in duplicate_records(connection, [user], kind)}
    # the limits the hub keeps centrally (ADR-818 section 6), by record
    keys = {identity.id: access_keys(identity) for identity in records}
    asked = [key for found in keys.values() for key in found]
    active = limits.active(connection, asked, now) if held is None else held
    observed = observed_limits(connection, [identity.id for identity in records])
    # a record is listed only with an outcome of its measurement (ADR-1892 section 6d): its reading, its failure or both
    # and only as a finished one with an address (`outcomes.LISTED`, section 6e)
    failed = outcomes.failures(connection, keys)
    unlisted = outcomes.pending(connection, keys)
    found = []
    for identity in records:
        reading = readings.get(identity.id)
        if identity.id in unlisted:
            continue
        its = [limit for key in keys[identity.id] for limit in active.get(key, [])]
        blocked = blocked_since(its)
        # the state everybody reads: with the limit its device observed last and those the hub keeps (ADR-818 section 6)
        known = Known(identity.id, reading, its, observed)
        seen = reading is not None or bool(its) or identity.id in observed
        state, fable = (own_usage(known, now, fable=f) if seen else None for f in (False, True))
        row = {**subscription_meta(identity), "own_use": identity.own_use, "reading": reading}
        row = {**row, "state": unread(state, reading), "fable_state": unread(fable, reading)}
        row["failure"] = outcomes.beside(failed.get(identity.id), reading)
        wanted = need_of(needs.get(identity.id), reading, blocked)
        found.append({**row, "duplicate": identity.id in duplicates, "need": wanted})
    return found


_MEASURED = " WHERE c.id = %(id)s AND c.owner_id = %(owner)s AND c.kind = 'claude_subscription'"
"""The record of an item without a family (`agent_hub.usage.outbox`)."""
UPSERT_READING = (
    "INSERT INTO hub.subscription_quota (credential_id, owner_id, windows, unreadable, fetched_at, device_id)"
    " SELECT c.id, c.owner_id, %(windows)s, %(unreadable)s, %(fetched)s, %(device)s FROM hub.credential c"
    + _MEASURED
    + " ON CONFLICT (credential_id) DO UPDATE SET windows = EXCLUDED.windows, unreadable = EXCLUDED.unreadable,"
    " fetched_at = EXCLUDED.fetched_at, device_id = EXCLUDED.device_id"
    " WHERE hub.subscription_quota.fetched_at <= EXCLUDED.fetched_at"
)


def store_reading(
    connection: Connection,
    *,
    subscription: UUID,
    owner: UUID,
    windows: list[dict[str, Any]] | None,
    fetched_at: datetime,
    device: UUID,
) -> None:
    """Keep the reading of a subscription of the first program (module docstring); `windows` None = unreadable."""
    connection.execute(
        UPSERT_READING,
        {
            "id": subscription,
            "owner": owner,
            "windows": None if windows is None else Jsonb(json.loads(json.dumps(windows))),
            "unreadable": windows is None,
            "fetched": fetched_at,
            "device": device,
        },
    )


@dataclass(frozen=True)
class Observed:
    """A limit the measuring device observed of a subscription (`quota.limited`, KOR-50): when, its end (None: no known
    end) and whether that end was readable."""

    at: datetime
    until: datetime | None
    readable: bool


UPSERT_BLOCKED = (
    "INSERT INTO hub.subscription_limit (credential_id, owner_id, at, until, readable, device_id, fetched_at)"
    " SELECT c.id, c.owner_id, %(at)s, %(until)s, %(readable)s, %(device)s, %(fetched)s FROM hub.credential c"
    + _MEASURED
    + " ON CONFLICT (credential_id) DO UPDATE SET at = EXCLUDED.at, until = EXCLUDED.until,"
    " readable = EXCLUDED.readable, device_id = EXCLUDED.device_id, fetched_at = EXCLUDED.fetched_at"
    " WHERE hub.subscription_limit.at <= EXCLUDED.at"
)
RELEASE_LIMIT = (
    "UPDATE hub.subscription_limit SET until = %(fetched)s WHERE credential_id = %(id)s AND owner_id = %(owner)s"
    " AND at < %(fetched)s AND (until IS NULL OR until > %(fetched)s)"
)
"""A report without a limit fetched after the stored one was observed: the limit ended by then."""


def store_limit(
    connection: Connection,
    *,
    subscription: UUID,
    owner: UUID,
    observed: Observed | None,
    fetched_at: datetime,
    device: UUID,
) -> None:
    """Keep the limit a report of the record names, or release the stored one with a later report that names none."""
    values: dict[str, Any] = {"id": subscription, "owner": owner, "fetched": fetched_at}
    if observed is None:
        connection.execute(RELEASE_LIMIT, values)
        return
    limit = {"at": observed.at, "until": observed.until, "readable": observed.readable, "device": device}
    connection.execute(UPSERT_BLOCKED, {**values, **limit})


_UPSERT_PROGRAM_READING = (
    "INSERT INTO hub.subscription_quota (credential_id, owner_id, windows, unreadable, fetched_at, device_id)"
    " SELECT c.id, c.owner_id, %(windows)s, %(unreadable)s, %(fetched)s, %(device)s FROM hub.credential c"
    " WHERE c.owner_id = %(owner)s AND c.kind = %(kind)s AND "
)
_NEWER_READING = (
    " ON CONFLICT (credential_id) DO UPDATE SET windows = EXCLUDED.windows, unreadable = EXCLUDED.unreadable,"
    " fetched_at = EXCLUDED.fetched_at, device_id = EXCLUDED.device_id"
    " WHERE hub.subscription_quota.fetched_at <= EXCLUDED.fetched_at"
)
UPSERT_RECORD_READING = _UPSERT_PROGRAM_READING + "c.id = %(id)s" + _NEWER_READING
"""The reading of exactly the owner's record of a further program an item names (`subscription_id` with `family`)."""
UPSERT_FAMILY_READING = (
    _UPSERT_PROGRAM_READING + "c.id = hub.subscription_unnamed(%(owner)s, %(kind)s)" + _NEWER_READING
)
"""The reading of the record of a further program's family an item without an ID means (`store_family_reading`,
`agent_hub.subscriptions.ownuse`): kept with that record, like every reading; it goes with the record (`ON DELETE
CASCADE`)."""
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
    record: UUID | None = None,
) -> None:
    """Keep the reading of a subscription login of `family` of the owner: of exactly `record` (`UPSERT_RECORD_READING`),
    or without one - an item of an older runner - of the one record it reads (`UPSERT_FAMILY_READING`); `windows` None =
    unreadable. Dropped without an error while the owner holds no such record (it may have been deleted meanwhile);
    the newer `fetched_at` wins."""
    connection.execute(
        UPSERT_FAMILY_READING if record is None else UPSERT_RECORD_READING,
        {
            "id": record,
            "owner": owner,
            "kind": FAMILY_KINDS[family],
            "windows": None if windows is None else Jsonb(json.loads(json.dumps(windows))),
            "unreadable": windows is None,
            "fetched": fetched_at,
            "device": device,
        },
    )


def record_keys(connection: Connection, owner: UUID, kind: str, record: UUID) -> list[str]:
    """The keys the limits of the owner's record `record` of `kind` are kept under (`access_keys`); none when the owner
    holds no such record of that kind."""
    identity = load_identity(connection, record, kind)
    return [] if identity is None or identity.owner.id != owner else access_keys(identity)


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
    f"SELECT {', '.join('c.' + column for column in SUBSCRIPTION_NAMES.split(', '))}"
    ", q.windows, q.unreadable, q.fetched_at, q.device_id, x.cause, x.failed_at, n.cause, n.blocker, n.since"
    f" FROM (SELECT {SUBSCRIPTION_COLUMNS}, address_legacy FROM hub.credential"
    " WHERE owner_id = %s AND kind = ANY(%s)) c"
    " LEFT JOIN hub.subscription_own_use o ON o.credential_id = c.id"
    " LEFT JOIN hub.subscription_quota q ON q.credential_id = c.id"
    " LEFT JOIN hub.subscription_failure x ON x.credential_id = c.id"
    " LEFT JOIN hub.subscription_need n ON n.credential_id = c.id AND n.cause <> ALL(%s::text[])"
    f" WHERE {outcomes.LISTED} ORDER BY c.kind, o.since, c.id"
)
"""Every own subscription login of a further program's family of the owner with its newest reading and its stored need,
in one read (`family_records`), by the index `credential_owner_kinds`: of each kind those that serve the owner's own
sessions first, in the order of the rule (`agent_hub.subscriptions.ownuse`; the others have no `since`), then the
others by ID. A need of a record in no list (`outcomes.UNSHOWN`) is none (`need.of_owner`)."""


def family_records(connection: Connection, owner: UUID) -> list[FamilyRecord]:
    """The listed own subscription logins (`outcomes.LISTED`) of the further programs' families (`FAMILY_KINDS`),
    whatever their uses, by kind, each with its newest reading in the form of `rows_for` (`fetched_at` as text,
    `device_id`, `unreadable`, `windows`) and its stored need: the rows of "My subscriptions" of the second agent
    program (`agent_hub.subscriptions.summary.program_rows`)."""
    found = []
    for row in connection.execute(FAMILY_RECORDS, (owner, list(KIND_FAMILIES), list(outcomes.UNSHOWN))).fetchall():
        identity = identity_of(row[:-9])
        windows, unreadable, fetched, device, failed, failed_at, cause, blocker, since = row[-9:]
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
    """The mirror of a subscription's sealed `use` (ADR-090 section 3): replaced, or removed when it allows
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
    """The released subscriptions the device may be asked to use (ADR-788): the rule of `shared.released_in` over the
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
