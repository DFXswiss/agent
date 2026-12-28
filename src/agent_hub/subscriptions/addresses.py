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
- **Deleted**: the deletion of a subscription record clears the addresses of the ID it removed in its transaction,
  after it holds the record's row (`clear_for_login`), so a publication that held the record first is ended with it.
  The creation of a record under an ID that has addresses clears them in its transaction as well
  (`agent_hub.credentials.records`), so a record created under a retired ID never shows the former record's address.
  Both clear an `absent` row too, so the new record's address is due again (`CLEAR`).
- **Ended** (`write` with `sealed` None): the writer opened a verified version that names no address, so the stored
  one ends with a cleared row; a record that did not open is never written.
  That row names the reason `absent` and the version it ends; a repeat of an item that equals the current row of the
  pair stores nothing (`_same`, `unchanged` of the answer).
  A sealed item equals the current row only with the same sealed text; a new sealing of the same version and epoch
  (the repair of a stored text that does not open or names another address) is written.
- **Limit 1** (`clear_for_login`): a person's login with a new account (`claude.login` with `request_id`) runs on a
  platform device that holds no member key, so the device cannot seal the new address. The hub clears the current
  addresses of the record in the same transaction (a row without `sealed`, `reason` `login`), and the owner's client -
  for an organization's record an admin's client - writes new ones with its next visit of "All subscriptions" (an
  admin's of `/subscriptions/orgs`), one request for every organization. Until then the row names the reason
  (`admins_login`, `owner_login`).
  Only a login that stored a new version clears; an idempotent repeat of stored bytes clears nothing.
  The owner's own upload of the primary record (`PUT /v1/me/credentials/claude_subscription`) clears the same way when
  it names another account or none.
  The owner's upload of a new version of the second program's record (`PUT /v1/me/credentials/openai_subscription`),
  which names no account, clears them every time.
- **Limit 2**: the operator's pool reaches organizations the operator is no member of; no writer of such an
  organization exists, so its rows stay without an address and name the reason (`outside`).
- **Reads** (ADR-1191): each statement runs once for all rows of an answer together, never one per row, and no client
  sends a request per row. The numbers stand here alone; every other text refers to this place.
  - `annotate` (the shared rows of a list, the served entries of a session): at most two, `CURRENT` and `MEMBERS`; none
    without a row, or while no row names an organization.
  - `org_addresses` (`addresses` of an organization's list): at most three, `OWN_RECORDS`, `CURRENT` and `EPOCHS`;
    `CURRENT` is left out when there is no record to look up.
  - `own_addresses` (the caller's own records): at most the same three, after the read of the caller's organizations;
    none of them for a caller without an organization, and `CURRENT` is left out when there is no record to look up.

  `OWN_RECORDS` reads the index (`owner_id`, `kind`) of `hub.credential`; the others probe a primary key: of
  `hub.subscription_address_head`, which the history's insert trigger keeps, of `hub.org_member` and of
  `hub.scope_epoch`.

The missing reasons the hub names (`MISSING`): `admins` - an organization's record no admin stored an address of yet;
`owner` - a person's record its owner stored none of yet in the row's organization; `admins_login`, `owner_login` - the
same after a login with a new account cleared it (Limit 1); `outside` - a record of the operator's pool whose owner is
no member of the row's organization (Limit 2), also when the owner left after storing one: only that owner can store
it; the same for a record that served a session and went to another organization or to a person outside since;
`absent` - the writer's verified record names no address (a setup token). A client adds the reasons it finds itself (an
address that does not open, records it has not loaded).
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
MISSING = ("admins", "owner", "admins_login", "owner_login", "outside", "absent")
"""The missing reasons the hub names (module docstring)."""
MAX_WRITE = 50
"""The most addresses one write names: one per organization of the owner (the contracts' bound of the organizations of
a use, `UseBody.orgs`). A writer with more due organizations writes them in batches of at most this many."""
CURRENT = (
    "SELECT record_id, org_id, epoch, sealed, reason, record_version FROM hub.subscription_address_head"
    " WHERE record_id = ANY(%(records)s::uuid[]) AND org_id = ANY(%(orgs)s::uuid[])"
)
"""The current address of each asked record in each asked organization, sealed or cleared (`sealed` null): the row of
the pair in `hub.subscription_address_head` (migration `20261224090137_subscription_address_head`), probes of its
primary key (`record_id`, `org_id`), one row per pair however long the history grew."""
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
    "SELECT owner_id, owner_kind, version, sig FROM hub.credential WHERE id = %(id)s AND kind = ANY(%(kinds)s::text[])"
)
"""The owner, the stored version and its signature of the record a write names (a probe of the primary key)."""
LOCK_RECORD = RECORD + " FOR SHARE"
"""`RECORD` held until the write commits (`write`): a login's write of the record holds it `FOR UPDATE`
(`agent_hub.credentials.records.put_record`, `put_identity`), so the two never interleave."""
INSERT = (
    "INSERT INTO hub.subscription_address"
    " (record_id, org_id, epoch, sealed, reason, author_id, written_at, record_version)"
    " SELECT %(record)s, w.org_id, w.epoch, w.sealed, CASE WHEN w.sealed IS NULL THEN 'absent' ELSE 'written' END,"
    " CASE WHEN w.sealed IS NULL THEN NULL ELSE %(author)s::uuid END, %(now)s, %(version)s"
    " FROM unnest(%(orgs)s::uuid[], %(epochs)s::integer[], %(sealed)s::text[]) AS w(org_id, epoch, sealed)"
    " ORDER BY w.org_id"
)
"""A write of one record's addresses, every organization in one statement: a sealed address (`written`), or the end of
the stored one because the opened version names none (`absent`, no epoch, no author).
The rows are inserted by organization (`ORDER BY`, and `write` passes them sorted): the trigger of each row updates the
pair's row of `hub.subscription_address_head` in that order, so two writes of the same record that hold it only for
share and name the same organizations in another order lock those rows in one order and never deadlock."""
CLEAR = (
    "INSERT INTO hub.subscription_address (record_id, org_id, reason, written_at)"
    " SELECT record_id, org_id, 'login', %(now)s FROM hub.subscription_address_head"
    " WHERE record_id = %(record)s AND reason <> 'login' ORDER BY org_id"
)
"""Limit 1 (module docstring): a cleared row for every organization whose current address of the record is sealed or
ended as `absent`, in one statement over the record's rows of `hub.subscription_address_head` (a range of its primary
key), by organization as `INSERT`, so its trigger locks the rows of the head in the same order as a write.
A row a login already cleared is left, so a repeated clear appends nothing.
An `absent` row is cleared as well: it ended the address of a version of the former record, and under the same ID and
version a record created again would otherwise find it not due and show `absent` for an account that may name one."""


@dataclass(frozen=True)
class Current:
    """The current address of a record in an organization: `sealed` and `epoch` None when a login cleared it (`reason`
    `login`) or the writer's opened version named none (`absent`); `version` the record version it was written for
    (None for a login's clear and for the rows of before migration `20261224090137_subscription_address_head`)."""

    org_id: str
    epoch: int | None
    sealed: str | None
    reason: str = "written"
    version: int | None = None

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
    rows = connection.execute(CURRENT, {"records": asked, "orgs": within}).fetchall()
    for record, org, epoch, sealed, reason, version in rows:
        found.setdefault(str(record), {})[str(org)] = Current(str(org), epoch, sealed, str(reason), version)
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
    which the reader sees it, sorted. `holder` is the present owner where `owner` is the one at a use, which a transfer
    keeps (the served subscriptions of a session); None: `owner` holds the record."""

    record: UUID | str
    owner: UUID | str
    orgs: Sequence[str]
    holder: UUID | str | None = None


def annotate(connection: Connection, wanted: Sequence[Wanted]) -> list[dict[str, Any]]:
    """The object `address` of each row (module docstring): `sealed` the current address sealed for the first of the
    row's organizations that holds one and where its writer still is - the owning organization itself, or one the owning
    person is an active member of -, else `missing` the reason. An address stored while a pool's owner was a member of
    an organization the owner left is never shown: nobody there could replace it. A record that changed hands since the
    use of the row (`Wanted.holder`) keeps the address its former owner stored, which the row's readers saw before and a
    login with a new account clears; the reason goes by the present holder alone, who is the one to store an address,
    and is `outside` when that one stores none in the row's organizations, without saying who it is. Its statements:
    module docstring, "Reads"."""
    orgs = {org for item in wanted for org in item.orgs}
    held = current(connection, (item.record for item in wanted), orgs)
    owners = {str(owner) for item in wanted for owner in (item.owner, item.holder) if owner is not None}
    members = _members(connection, owners, orgs)
    found: list[dict[str, Any]] = []
    for item in wanted:
        former, owner = str(item.owner), str(item.owner if item.holder is None else item.holder)
        # the organizations of the row whose address the record's writer can keep current
        writable = [org for org in item.orgs if org == owner or (org, owner) in members]
        stored = held.get(str(item.record), {})
        readable = [org for org in item.orgs if org in writable or org == former or (org, former) in members]
        sealed = next((stored[org] for org in readable if org in stored and stored[org].sealed is not None), None)
        if sealed is not None:
            found.append({"sealed": sealed.body(), "missing": None})
            continue
        ended = next((stored[org] for org in writable if org in stored), None)
        if not writable:
            reason = "outside"
        elif ended is not None and ended.reason == "absent":
            reason = "absent"
        elif owner in writable:
            reason = "admins_login" if ended is not None else "admins"
        else:
            reason = "owner_login" if ended is not None else "owner"
        found.append({"sealed": None, "missing": reason})
    return found


def _epochs(connection: Connection, orgs: Iterable[str]) -> dict[str, int]:
    asked = _uuids(orgs)
    if not asked:
        return {}
    return {str(org): int(epoch) for org, epoch in connection.execute(EPOCHS, {"orgs": asked}).fetchall()}


def _due(stored: Current | None, epoch: int, version: int) -> bool:
    """Whether a writer has to write the address of a record of `version` in an organization of the current `epoch`:
    none stored, a login cleared it, sealed under an older epoch, or ended as `absent` for another version of the
    record (a later version may name one again)."""
    if stored is None or stored.reason == "login":
        return True
    if stored.reason == "absent":
        return stored.version != version
    return stored.epoch != epoch


def addresses_of(
    connection: Connection, records: Sequence[tuple[str, str, int]], orgs: Sequence[str]
) -> list[dict[str, Any]]:
    """The writer's view of its records `(ID, kind, version)` in their target organizations `orgs`: per record the
    version the hub observed when it read the row (`version`, for information only: the records of the same answer are
    read in another statement and may be older, so a write names the version in the signed header of the record its
    writer opened, never this one), the current sealed addresses (`sealed`, which the writer opens and compares with
    the record) and the organizations whose address is due (`_due`)."""
    held = current(connection, (record for record, _kind, _version in records), orgs)
    epochs = _epochs(connection, orgs)
    found = []
    for record, kind, version in records:
        stored = held.get(record, {})
        sealed = [stored[org].body() for org in sorted(orgs) if org in stored and stored[org].sealed is not None]
        due = [org for org in sorted(orgs) if org in epochs and _due(stored.get(org), epochs[org], version)]
        found.append({"id": record, "kind": kind, "version": version, "sealed": sealed, "due": due})
    return found


def _records(connection: Connection, owner: UUID, only: Iterable[str] | None = None) -> list[tuple[str, str, int]]:
    """The owner's records; `only`: those of these IDs (the rows of a page)."""
    rows = connection.execute(OWN_RECORDS, {"owner": owner, "kinds": list(KINDS)}).fetchall()
    found = sorted((str(record), str(kind), int(version)) for record, kind, version in rows)
    if only is None:
        return found
    kept = set(only)
    return [record for record in found if record[0] in kept]


def own_addresses(connection: Connection, user: UUID, only: Iterable[str] | None = None) -> list[dict[str, Any]]:
    """`own_addresses` of `GET /v1/me/subscriptions`: the caller's subscription records, also the primary one and the
    login of a further program, in every organization the caller is an active member of (`addresses_of`); `only`: the
    records of these IDs."""
    orgs = [str(org.id) for org in member_orgs(connection, user)]
    if not orgs:
        return []
    return addresses_of(connection, _records(connection, user, only), orgs)


def org_addresses(connection: Connection, org: UUID, only: Iterable[str] | None = None) -> list[dict[str, Any]]:
    """`addresses` of `GET /v1/orgs/{org}/subscriptions?records=sealed`: the organization's records, also its login of
    a further program (named by its `kind`), in the organization (`addresses_of`); `only`: the records
    of these IDs."""
    return addresses_of(connection, _records(connection, org, only), [str(org)])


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


@dataclass(frozen=True)
class Written:
    """The outcome of a write: how many addresses it stored, and how many it left because the same organization already
    holds the same sealed text of the same record version under the current epoch, or the end of that version
    (`unchanged`)."""

    written: int
    unchanged: int

    def body(self) -> dict[str, int]:
        return {"written": self.written, "unchanged": self.unchanged}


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


def _same(stored: Current | None, version: int, epoch: int, sealed: str | None) -> bool:
    """A write of the organization would repeat its current row: the same record version and the same sealed text under
    the same epoch, or ended as `absent` for the same version.
    A different sealed text of the same version and epoch is no repeat: it repairs a stored text that does not open or
    names another address, which the hub cannot read."""
    if stored is None or stored.version != version:
        return False
    if sealed is None:
        return stored.reason == "absent"
    return stored.reason == "written" and stored.epoch == epoch and stored.sealed == sealed


def write(
    connection: Connection,
    record: UUID,
    user: UUID,
    opened: Opened,
    addresses: Sequence[tuple[str, int, str | None]],
    *,
    now: datetime,
) -> Written:
    """Store the addresses `(organization, epoch, sealed)` of the record `opened` of `record` that the caller opened
    and sealed (module docstring); `sealed` None ends the stored address because that record names none (`absent`).

    The caller's right is checked first; then the rows of the named organizations and of the record are held and the
    right and the targets read again under them (`_locked`), so a login, a deletion, a member who leaves, an admin who
    loses the right or a new epoch either committed before and is seen, or waits for this write. A stored record other
    than the opened one is `409 version_conflict`: the writer loads it again. The items are checked under the locks
    (`_check`, in the order of the request, whose pointers name its items). An item that repeats the organization's
    current row (`_same`) is left; the others are appended in one statement, sorted by organization (`INSERT`), so two
    writes of the record that name the same organizations in another order never deadlock."""
    targets(connection, record, user)
    allowed = _locked(connection, record, user, opened, (org for org, _epoch, _sealed in addresses))
    _check(connection, allowed, addresses)
    held = current(connection, [record], (org for org, _epoch, _sealed in addresses)).get(str(record), {})
    fresh = sorted(
        (item for item in addresses if not _same(held.get(item[0]), opened.version, item[1], item[2])),
        key=lambda item: UUID(item[0]),
    )
    if fresh:
        connection.execute(
            INSERT,
            {
                "record": record,
                "author": user,
                "now": now,
                "version": opened.version,
                "orgs": [org for org, _epoch, _sealed in fresh],
                "epochs": [None if sealed is None else epoch for _org, epoch, sealed in fresh],
                "sealed": [sealed for _org, _epoch, sealed in fresh],
            },
        )
    return Written(len(fresh), len(addresses) - len(fresh))


def clear_for_login(connection: Connection, record: UUID, now: datetime) -> None:
    """Limit 1 (module docstring): clear the record's current addresses in the login's transaction (`CLEAR`)."""
    connection.execute(CLEAR, {"record": record, "now": now})
