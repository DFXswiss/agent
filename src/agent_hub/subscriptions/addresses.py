"""The addresses of subscriptions sealed for the members of an organization (ADR-1892 section 6c as amended on
2026-12-23; 04-crypto.md section 4.4d; `hub.subscription_address`, migration `20261223200000_subscription_address`).

A subscription record carries its e-mail address sealed for exactly the people who may see a row of it: one sealed
address per record and organization, sealed with that organization's member-readable scope key; the owner reads the
address in the record itself. The hub holds no key: it stores the sealed text, checks its length and gives it back.

- **Targets.** The organizations an address of a record is due in (`targets`): for a record an organization owns (its
  `claude_subscription` records and its subscription login of a further program) that organization; for a person's
  record every organization the person is an active member of, because a member of such an organization may see a
  row of it (a release, the operator's pool, a session of the owner that the record served).
- **Writers** (`PUT /v1/subscriptions/{id}/addresses`, `write`): the owner's client for a person's record, an active
  admin's client for a record of an organization; both opened the record. A write names the current epoch of each
  organization's scope key and only target organizations. Renewals, re-seals and the unattended login keep the stored
  addresses unchanged: they never touch this table.
  A write also names the record it opened: the version of its signed header and its signature (`sig`); a stored
  record other than that one - another version, or the same version of a record deleted and created again under the
  same ID - is `409 version_conflict`, and the writer loads again.
  It is serialised with a login's write of the record and with the organizations' log (membership, rights, epochs).
- **Deleted**: the deletion of a subscription record clears its addresses in its transaction (`clear_for_login`), so a
  record created again under the same ID never shows the former record's address.
- **Ended** (`write` with `sealed` None): the writer opened a verified version that names no address, so the stored
  one ends with a cleared row; a record that did not open is never written.
- **Limit 1** (`clear_for_login`): a person's login with a new account (`claude.login` with `request_id`) runs on a
  platform device that holds no member key, so the device cannot seal the new address. The hub clears the current
  addresses of the record in the same transaction (a row without `sealed`, `reason` `login`), and the owner's client -
  for an organization's record an admin's client - writes new ones with its next visit of "My subscriptions", one
  request for every organization. Until then the row names the reason (`admins_login`, `owner_login`).
  The owner's own upload of the primary record (`PUT /v1/me/credentials/claude_subscription`) clears the same way when
  it names another account or none.
  The owner's upload of a new version of the second program's record (`PUT /v1/me/credentials/openai_subscription`),
  which names no account, clears them every time.
- **Limit 2**: the operator's pool reaches organizations the operator is no member of; no writer of such an
  organization exists, so its rows stay without an address and name the reason (`outside`).
- **Reads** (`annotate`, `own_addresses`): one statement each for every row of an answer (`CURRENT`, `MEMBERS`,
  `EPOCHS`), each an index probe per record (`subscription_address_current`, the primary keys of `hub.org_member` and
  `hub.scope_epoch`), never a request per row (ADR-1191).

The missing reasons the hub names (`MISSING`): `admins` - an organization's record no admin stored an address of yet;
`owner` - a person's record its owner stored none of yet in the row's organization; `admins_login`, `owner_login` - the
same after a login with a new account cleared it (Limit 1); `outside` - a record of the operator's pool whose owner is
no member of the row's organization (Limit 2). A client adds the reasons it finds itself (an address that does not
open, records it has not loaded).
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any
from uuid import UUID

import psycopg

from agent_hub.crypto.errors import CryptoError
from agent_hub.crypto.subaddress import check_sealed
from agent_hub.errors import HubError
from agent_hub.orgs import rights
from agent_hub.orgs.logs import member_orgs

Connection = psycopg.Connection[Any]
KINDS = ("claude_subscription", "openai_subscription")
"""The kinds of subscription records an address is sealed for (`hub.credential.kind`)."""
MISSING = ("admins", "owner", "admins_login", "owner_login", "outside")
"""The missing reasons the hub names (module docstring)."""
MAX_WRITE = 50
"""The most addresses one write names: one per organization of the owner (the contracts' bound of the organizations of
a use, `UseBody.orgs`)."""
CURRENT = (
    "SELECT DISTINCT ON (record_id, org_id) record_id, org_id, epoch, sealed FROM hub.subscription_address"
    " WHERE record_id = ANY(%(records)s::uuid[]) AND org_id = ANY(%(orgs)s::uuid[])"
    " ORDER BY record_id, org_id, id DESC"
)
"""The current address of each asked record in each asked organization, sealed or cleared (`sealed` null): the row
with the highest `id` of a pair, read from the index `subscription_address_current` (`record_id`, `org_id`, `id`
DESC), whose order is the statement's, so no sort runs."""
MEMBERS = (
    "SELECT org_id, principal_id FROM hub.org_member WHERE org_id = ANY(%(orgs)s::uuid[])"
    " AND principal_id = ANY(%(owners)s::uuid[]) AND removed_seq IS NULL"
)
"""Which asked owners are active members of which asked organizations: probes of the primary key (`org_id`,
`principal_id`)."""
EPOCHS = (
    "SELECT scope_id, max(epoch) FROM hub.scope_epoch WHERE scope = 'org' AND scope_id = ANY(%(orgs)s::uuid[])"
    " GROUP BY scope_id"
)
"""The current epoch of each asked organization's scope key: probes of the primary key (`scope`, `scope_id`,
`epoch`)."""
OWN_RECORDS = (
    "SELECT id, kind, version FROM hub.credential WHERE owner_id = %(owner)s AND kind = ANY(%(kinds)s::text[])"
)
"""The subscription records of one owner with their versions, by the index (`owner_id`, `kind`)."""
LOCK_ORGS = "SELECT id FROM hub.org WHERE id = ANY(%(orgs)s::uuid[]) ORDER BY id FOR SHARE"
"""The rows of the organizations a write names, in one order (`write`): an append to an organization's log - a member
who leaves, an admin who loses the right, a new epoch of its scope key - holds the row `FOR UPDATE`
(`agent_hub.orgs.logs.org_row`), so it waits for the write or the write waits for it and then sees it."""
RECORD = (
    "SELECT owner_id, owner_kind, version, sig FROM hub.credential"
    " WHERE id = %(id)s AND kind = ANY(%(kinds)s::text[])"
)
"""The owner, the stored version and its signature of the record a write names (a probe of the primary key)."""
LOCK_RECORD = RECORD + " FOR SHARE"
"""`RECORD` held until the write commits (`write`): a login's write of the record holds it `FOR UPDATE`
(`agent_hub.credentials.records.put_record`, `put_identity`), so the two never interleave."""
INSERT = (
    "INSERT INTO hub.subscription_address (record_id, org_id, epoch, sealed, reason, author_id, written_at)"
    " SELECT %(record)s, w.org_id, w.epoch, w.sealed, CASE WHEN w.sealed IS NULL THEN 'login' ELSE 'written' END,"
    " CASE WHEN w.sealed IS NULL THEN NULL ELSE %(author)s::uuid END, %(now)s"
    " FROM unnest(%(orgs)s::uuid[], %(epochs)s::integer[], %(sealed)s::text[]) AS w(org_id, epoch, sealed)"
)
"""A write of one record's addresses, every organization in one statement: a sealed address (`written`), or a cleared
row (no epoch, no author) where the opened version names no address - the one form of a cleared row of the table."""
CLEAR = (
    "INSERT INTO hub.subscription_address (record_id, org_id, reason, written_at)"
    " SELECT c.record_id, c.org_id, 'login', %(now)s FROM (SELECT DISTINCT ON (record_id, org_id) record_id, org_id,"
    " sealed FROM hub.subscription_address WHERE record_id = %(record)s ORDER BY record_id, org_id, id DESC) c"
    " WHERE c.sealed IS NOT NULL"
)
"""Limit 1 (module docstring): a cleared row for every organization whose current address of the record is sealed, in
one statement over the record's rows of `subscription_address_current`."""
PRIMARY_RECORD = (
    "SELECT id FROM hub.credential WHERE owner_id = %(owner)s AND kind = %(kind)s"
    " AND owner_kind = 'user' AND is_primary"
)
"""The user's primary record of a kind (`clear_primary`), by the index (`owner_id`, `kind`)."""


@dataclass(frozen=True)
class Current:
    """The current address of a record in an organization: `sealed` and `epoch` None when a login cleared it."""

    org_id: str
    epoch: int | None
    sealed: str | None

    def body(self) -> dict[str, Any]:
        return {"org_id": self.org_id, "epoch": self.epoch, "sealed": self.sealed}


def _uuids(values: Iterable[UUID | str]) -> list[str]:
    return sorted({str(value) for value in values})


def current(
    connection: Connection, records: Iterable[UUID | str], orgs: Iterable[UUID | str]
) -> dict[str, dict[str, Current]]:
    """`record ID -> organization ID -> Current` of the asked records in the asked organizations (`CURRENT`)."""
    asked, within = _uuids(records), _uuids(orgs)
    if not asked or not within:
        return {}
    found: dict[str, dict[str, Current]] = {}
    for record, org, epoch, sealed in connection.execute(CURRENT, {"records": asked, "orgs": within}).fetchall():
        found.setdefault(str(record), {})[str(org)] = Current(str(org), epoch, sealed)
    return found


def _members(connection: Connection, owners: Iterable[UUID | str], orgs: Iterable[UUID | str]) -> set[tuple[str, str]]:
    asked, within = _uuids(owners), _uuids(orgs)
    if not asked or not within:
        return set()
    rows = connection.execute(MEMBERS, {"orgs": within, "owners": asked}).fetchall()
    return {(str(org), str(owner)) for org, owner in rows}


@dataclass(frozen=True)
class Wanted:
    """A row a reader sees: the record, its owner (a person or an organization) and the reader's organizations through
    which the reader sees it, sorted."""

    record: UUID | str
    owner: UUID | str
    orgs: Sequence[str]


def annotate(connection: Connection, wanted: Sequence[Wanted]) -> list[dict[str, Any]]:
    """The object `address` of each row (module docstring): `sealed` the current address sealed for the first of the
    row's organizations that holds one, else `missing` the reason. Three statements for every row at once."""
    orgs = {org for item in wanted for org in item.orgs}
    held = current(connection, (item.record for item in wanted), orgs)
    members = _members(connection, (item.owner for item in wanted), orgs)
    found: list[dict[str, Any]] = []
    for item in wanted:
        stored = held.get(str(item.record), {})
        sealed = next((stored[org] for org in item.orgs if org in stored and stored[org].sealed is not None), None)
        if sealed is not None:
            found.append({"sealed": sealed.body(), "missing": None})
            continue
        cleared = any(org in stored for org in item.orgs)
        if str(item.owner) in item.orgs:
            reason = "admins_login" if cleared else "admins"
        elif any((org, str(item.owner)) in members for org in item.orgs):
            reason = "owner_login" if cleared else "owner"
        else:
            reason = "outside"
        found.append({"sealed": None, "missing": reason})
    return found


def _epochs(connection: Connection, orgs: Iterable[str]) -> dict[str, int]:
    asked = _uuids(orgs)
    if not asked:
        return {}
    return {str(org): int(epoch) for org, epoch in connection.execute(EPOCHS, {"orgs": asked}).fetchall()}


def addresses_of(
    connection: Connection, records: Sequence[tuple[str, str, int]], orgs: Sequence[str]
) -> list[dict[str, Any]]:
    """The writer's view of its records `(ID, kind, version)` in their target organizations `orgs`: per record the
    version the hub observed when it read the row (`version`, for information only: the records of the same answer are
    read in another statement and may be older, so a write names the version in the signed header of the record its
    writer opened, never this one), the current sealed addresses (`sealed`, which the writer opens and compares with
    the record) and the organizations whose address is missing, cleared or sealed under an older epoch than the
    organization's current one (`due`)."""
    held = current(connection, (record for record, _kind, _version in records), orgs)
    epochs = _epochs(connection, orgs)
    found = []
    for record, kind, version in records:
        stored = held.get(record, {})
        sealed = [stored[org].body() for org in sorted(orgs) if org in stored and stored[org].sealed is not None]
        due = [org for org in sorted(orgs) if org in epochs and (org not in stored or stored[org].epoch != epochs[org])]
        found.append({"id": record, "kind": kind, "version": version, "sealed": sealed, "due": due})
    return found


def _records(connection: Connection, owner: UUID) -> list[tuple[str, str, int]]:
    rows = connection.execute(OWN_RECORDS, {"owner": owner, "kinds": list(KINDS)}).fetchall()
    return sorted((str(record), str(kind), int(version)) for record, kind, version in rows)


def own_addresses(connection: Connection, user: UUID) -> list[dict[str, Any]]:
    """`own_addresses` of `GET /v1/me/subscriptions`: the caller's subscription records, also the primary one and the
    login of a further program, in every organization the caller is an active member of (`addresses_of`)."""
    orgs = [str(org.id) for org in member_orgs(connection, user)]
    if not orgs:
        return []
    return addresses_of(connection, _records(connection, user), orgs)


def org_addresses(connection: Connection, org: UUID) -> list[dict[str, Any]]:
    """`addresses` of `GET /v1/orgs/{org}/subscriptions?records=sealed`: the organization's records, also its login of
    a further program (named by its `kind`), in the organization (`addresses_of`)."""
    return addresses_of(connection, _records(connection, org), [str(org)])


def _targets(connection: Connection, row: tuple[Any, ...] | None, user: UUID) -> list[str]:
    """The organizations the caller may write an address of the record `row` (`RECORD`) in."""
    if row is None:
        raise HubError("not_found")
    owner, kind = row[0], row[1]
    if kind == "org":
        if not rights.can(connection, user, rights.ORG_ADMIN, org_id=owner):
            raise HubError("not_found")
        return [str(owner)]
    if owner != user:
        raise HubError("not_found")
    return [str(org.id) for org in member_orgs(connection, user)]


def targets(connection: Connection, record: UUID, user: UUID) -> list[str]:
    """The organizations the caller may write an address of `record` in (module docstring): the organization of its
    record while the caller is an active admin of it, the caller's organizations for the caller's own record;
    `404 not_found` for any other record, as a read of it."""
    row = connection.execute(RECORD, {"id": record, "kinds": list(KINDS)}).fetchone()
    return _targets(connection, row, user)


@dataclass(frozen=True)
class Opened:
    """The exact record a writer opened (`write`): the version of its signed header and its signature (`sig`). The
    pair of ID and version restarts when a record is deleted and created again under the same ID; the signature of
    that other record differs, so a delayed write of the former one never reaches it."""

    version: int
    sig: bytes


def _locked(connection: Connection, record: UUID, user: UUID, opened: Opened, orgs: Iterable[str]) -> list[str]:
    """Hold the rows of the named organizations (`LOCK_ORGS`) and of the record (`LOCK_RECORD`) and read the targets
    again under them; `409 version_conflict` with the stored version (`expected`) when the stored record is not the
    one the writer opened (another version, or the same version of a record created again)."""
    connection.execute(LOCK_ORGS, {"orgs": _uuids(orgs)})
    row = connection.execute(LOCK_RECORD, {"id": record, "kinds": list(KINDS)}).fetchone()
    if row is None:
        raise HubError("not_found")
    allowed = _targets(connection, row, user)
    if int(row[2]) != opened.version or bytes(row[3]) != opened.sig:
        raise HubError("version_conflict", detail={"expected": int(row[2])})
    return allowed


def _sealed_valid(sealed: str | None) -> bool:
    """A sealed text of the sealed length, or None (an ended address)."""
    if sealed is None:
        return True
    try:
        check_sealed(sealed)
    except CryptoError:
        return False
    return True


def _check(connection: Connection, allowed: list[str], addresses: Sequence[tuple[str, int, str | None]]) -> None:
    """Every organization a target, named once, under its current epoch, every sealed text of the sealed length; else
    `request_invalid` naming the first wrong item."""
    epochs = _epochs(connection, allowed)
    seen: set[str] = set()
    for index, (org, epoch, sealed) in enumerate(addresses):
        pointer = f"/addresses/{index}"
        if org not in allowed or org in seen:
            raise HubError("request_invalid", detail={"pointers": [pointer + "/org_id"]})
        if epochs.get(org) != epoch:
            raise HubError("request_invalid", detail={"pointers": [pointer + "/epoch"]})
        if not _sealed_valid(sealed):
            raise HubError("request_invalid", detail={"pointers": [pointer + "/sealed"]})
        seen.add(org)


def write(
    connection: Connection,
    record: UUID,
    user: UUID,
    opened: Opened,
    addresses: Sequence[tuple[str, int, str | None]],
    *,
    now: datetime,
) -> int:
    """Store the addresses `(organization, epoch, sealed)` of the record `opened` of `record` that the caller opened
    and sealed (module docstring); `sealed` None ends the stored address because that record names none.

    The caller's right is checked first; then the rows of the named organizations and of the record are held and the
    right and the targets read again under them (`_locked`), so a login, a deletion, a member who leaves, an admin who
    loses the right or a new epoch either committed before and is seen, or waits for this write. A stored record other
    than the opened one is `409 version_conflict`: the writer loads it again. The items are checked under the locks
    (`_check`). Returns how many it stored."""
    targets(connection, record, user)
    allowed = _locked(connection, record, user, opened, (org for org, _epoch, _sealed in addresses))
    _check(connection, allowed, addresses)
    connection.execute(
        INSERT,
        {
            "record": record,
            "author": user,
            "now": now,
            "orgs": [org for org, _epoch, _sealed in addresses],
            "epochs": [None if sealed is None else epoch for _org, epoch, sealed in addresses],
            "sealed": [sealed for _org, _epoch, sealed in addresses],
        },
    )
    return len(addresses)


def clear_for_login(connection: Connection, record: UUID, now: datetime) -> None:
    """Limit 1 (module docstring): clear the record's current addresses in the login's transaction (`CLEAR`)."""
    connection.execute(CLEAR, {"record": record, "now": now})


def clear_primary(connection: Connection, owner: UUID, kind: str, now: datetime) -> None:
    """Deleted (module docstring): clear the addresses of the user's primary record of a subscription kind in the
    transaction that deletes it (`DELETE /v1/me/credentials/{kind}`), before the deletion (`PRIMARY_RECORD`)."""
    if kind not in KINDS:
        return
    row = connection.execute(PRIMARY_RECORD, {"owner": owner, "kind": kind}).fetchone()
    if row is not None:
        clear_for_login(connection, UUID(str(row[0])), now)
