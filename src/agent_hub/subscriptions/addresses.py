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
- **With the record** (`with_record`, ADR-1892 section 6e): a write that creates a record, stores a login or moves a
  record brings the addresses, and the hub stores them in the record's transaction. A new account (`replace`) ends
  every address of the former one first, so no organization ever reads the address of another account; an organization
  the write brings none for does not see the row until one is stored. `required` names the organizations the write is
  refused without: the owning one, and those a use newly names.
- **Deleted**: the deletion of a subscription record clears the addresses of the ID it removed in its transaction,
  after it holds the record's row (`clear`), so a publication that held the record first is ended with it.
  The creation of a record under an ID that has addresses clears them in its transaction as well
  (`agent_hub.credentials.records`), so a record created under a retired ID never shows the former record's address.
- **The owner's own address** is part of the record (`hub.credential.address`, `agent_hub.credentials.given`). A write
  of addresses may bring it too: for a record from before that has none, or one sealed under an older epoch of the
  owner's credential key (`owner_due`).
- **The platform writes them itself** (`PUT /v1/device/subscriptions/{id}/addresses`, `write_measured`): the device
  that measures the owner's subscriptions opened each record to read its quota and, as an assigned device of an
  organization, holds its scope key (`agent_runner.quota.addresses`). With every round it asks for what is due
  (`measured_addresses`): a member who joined another organization, a new epoch, a record from before.
  Its targets are those above and, for a person's record in the operator's pool, every organization the pool reaches
  (`reach`), and of all of these only the ones it is an active, assigned device of (`held_by`): of another
  organization it neither reads an address nor writes one.
- **Limit**: the measuring device seals only for an organization whose scope key it holds. An organization with devices
  of its own keeps the platform out (ADR-538), so there a client of the owner or of an admin stores the address.
- **Reads** (ADR-1191): each statement runs once for all rows of an answer together, never one per row, and no client
  sends a request per row. The numbers stand here alone; every other text refers to this place.
  - `annotate` (the shared rows of a list, the served entries of a session): at most one, `CURRENT`; none without a
    row, or while no row names an organization.
  - `org_addresses` (`addresses` of an organization's list): at most three, `OWN_RECORDS`, `CURRENT` and `EPOCHS`;
    `CURRENT` is left out when there is no record to look up.
  - `own_addresses` (the caller's own records): at most the same three, after the read of the caller's organizations;
    `OWN_RECORDS` alone for a caller without an organization, and `CURRENT` is left out when there is no record to look
    up.

  `OWN_RECORDS` reads the index (`owner_id`, `kind`) of `hub.credential`; the others probe a primary key: of
  `hub.subscription_address_head`, which the history's insert trigger keeps, and of `hub.scope_epoch`.

**A row without its address is no row** (`shown`, `annotate`): the subscription of another owner is listed, counted and
named in an organization only once its address is stored there, so no reader ever meets a row without one and no answer
names a reason for a missing one. The choice of a subscription for a session does not wait for it.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from datetime import datetime
from functools import partial
from typing import Any
from uuid import UUID

import psycopg

from agent_hub.credentials.given import KINDS, MAX_ADDRESSES, refusal
from agent_hub.errors import HubError
from agent_hub.log.platform import PlatformState
from agent_hub.orgs import rights
from agent_hub.orgs.logs import member_orgs
from agent_hub.wraps.rules import cred_epoch

Connection = psycopg.Connection[Any]
MAX_WRITE = MAX_ADDRESSES
"""The most addresses one write names: one per organization of the owner (the contracts' bound of the organizations of
a use, `UseBody.orgs`). A writer with more due organizations writes them in batches of at most this many."""
CURRENT = (
    "SELECT record_id, org_id, epoch, sealed, record_version FROM hub.subscription_address_head"
    " WHERE record_id = ANY(%(records)s::uuid[]) AND org_id = ANY(%(orgs)s::uuid[])"
)
"""The current address of each asked record in each asked organization, sealed or ended (`sealed` null): the row of
the pair in `hub.subscription_address_head` (migration `20261224090137_subscription_address_head`), probes of its
primary key (`record_id`, `org_id`), one row per pair however long the history grew."""
EPOCHS = (
    "SELECT scope_id, max(epoch) FROM hub.scope_epoch WHERE scope = 'org' AND scope_id = ANY(%(orgs)s::uuid[])"
    " GROUP BY scope_id"
)
"""The current epoch of each asked organization's scope key: probes of the primary key (`scope`, `scope_id`,
`epoch`)."""
OWN_RECORDS = (
    "SELECT c.id, c.kind, c.version, c.owner_kind, COALESCE(u.pool, false), c.address_epoch, c.address, c.epoch"
    " FROM hub.credential c"
    " LEFT JOIN hub.subscription_use u ON u.credential_id = c.id"
    " WHERE c.owner_id = %(owner)s AND c.kind = ANY(%(kinds)s::text[])"
)
"""The subscription records of one owner with their versions, the owner's kind, whether the operator's pool uses them,
the owner's own address and the record's epoch, by the index (`owner_id`, `kind`) and the primary key of the uses."""
POOLED = "SELECT pool FROM hub.subscription_use WHERE credential_id = %s"
HELD = (
    "SELECT m.org_id FROM hub.org_member m WHERE m.org_id = ANY(%(orgs)s::uuid[]) AND m.principal_id = %(device)s"
    " AND m.removed_seq IS NULL AND EXISTS (SELECT 1 FROM hub.wg_device w JOIN hub.wg g ON g.id = w.wg_id"
    " WHERE w.device_id = m.principal_id AND w.unassigned_seq IS NULL AND g.org_id = m.org_id)"
)
"""In which asked organizations the device is an active member assigned to a workgroup, so that it holds the scope key:
probes of the primary key (`org_id`, `principal_id`) and of the index `wg_device_device`."""
OPERATOR = "operator"
"""The platform role whose holders' records the operator's pool uses (`agent_hub.subscriptions.shared.OPERATOR`)."""
LOCK_ORGS = "SELECT id FROM hub.org WHERE id = ANY(%(orgs)s::uuid[]) ORDER BY id FOR SHARE"
"""The rows of the organizations a write names, in one order (`write`): an append to an organization's log - a member
who leaves, an admin who loses the right, a new epoch of its scope key - holds the row `FOR UPDATE`
(`agent_hub.orgs.logs.org_row`), so it waits for the write or the write waits for it and then sees it."""
RECORD = (
    "SELECT owner_id, owner_kind, version, sig FROM hub.credential WHERE id = %(id)s AND kind = ANY(%(kinds)s::text[])"
)
"""The owner, the stored version and its signature of the record a write names (a probe of the primary key)."""
OWNER_ADDRESS = (
    "UPDATE hub.credential SET address_epoch = %(epoch)s, address = %(sealed)s WHERE id = %(id)s"
    " AND (address_epoch, address) IS DISTINCT FROM (%(epoch)s, %(sealed)s)"
)
"""The owner's own address of a stored record; a record from before loses its mark with it (trigger
`credential_address`)."""
LOCK_RECORD = RECORD + " FOR UPDATE"
"""`RECORD` held until the write commits (`write`), as a login's write of the record holds it
(`agent_hub.credentials.records.put_record`, `put_identity`), so the two never interleave."""
INSERT = (
    "INSERT INTO hub.subscription_address"
    " (record_id, org_id, epoch, sealed, reason, author_id, written_at, record_version)"
    " SELECT %(record)s, w.org_id, w.epoch, w.sealed, 'written', %(author)s::uuid, %(now)s, %(version)s"
    " FROM unnest(%(orgs)s::uuid[], %(epochs)s::integer[], %(sealed)s::text[]) AS w(org_id, epoch, sealed)"
    " ORDER BY w.org_id"
)
"""A write of one record's addresses, every organization in one statement.
The rows are inserted by organization (`ORDER BY`, and `write` passes them sorted): the trigger of each row updates the
pair's row of `hub.subscription_address_head` in that order, so two writes of the same record that hold it only for
share and name the same organizations in another order lock those rows in one order and never deadlock."""
CLEAR = (
    "INSERT INTO hub.subscription_address (record_id, org_id, reason, written_at)"
    " SELECT record_id, org_id, 'login', %(now)s FROM hub.subscription_address_head"
    " WHERE record_id = %(record)s AND reason <> 'login' ORDER BY org_id"
)
"""A new account or a removed record (module docstring): a row without address for every organization that holds one,
in one statement over the record's rows of `hub.subscription_address_head` (a range of its primary key), by
organization as `INSERT`, so its trigger locks the rows of the head in the same order as a write.
A row that is cleared already is left, so a repeated clear appends nothing."""


@dataclass(frozen=True)
class Current:
    """The current address of a record in an organization: `sealed` and `epoch` None when it ended; `version` the record
    version it was written for (None for an ended one and for the rows of before migration
    `20261224090137_subscription_address_head`)."""

    org_id: str
    epoch: int | None
    sealed: str | None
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
    for record, org, epoch, sealed, version in rows:
        found.setdefault(str(record), {})[str(org)] = Current(str(org), epoch, sealed, version)
    return found


@dataclass(frozen=True)
class Wanted:
    """A row a reader sees: the record and the reader's organizations through which the reader sees it, sorted."""

    record: UUID | str
    orgs: Sequence[str]


def annotate(connection: Connection, wanted: Sequence[Wanted]) -> list[dict[str, Any] | None]:
    """The object `address` of each row (module docstring): the current address sealed for the first of the row's
    organizations that holds one; None: the caller shows no such row. Its statements: module
    docstring, "Reads"."""
    held = current(connection, (item.record for item in wanted), {org for item in wanted for org in item.orgs})
    found: list[dict[str, Any] | None] = []
    for item in wanted:
        stored = held.get(str(item.record), {})
        sealed = next((stored[org] for org in item.orgs if org in stored and stored[org].sealed is not None), None)
        found.append(None if sealed is None else {"sealed": sealed.body()})
    return found


def shown(connection: Connection, wanted: Sequence[Wanted]) -> set[str]:
    """The IDs of the records among `wanted` whose address one of the row's organizations holds (module docstring)."""
    return {
        str(item.record)
        for item, address in zip(wanted, annotate(connection, wanted), strict=True)
        if address is not None
    }


def _epochs(connection: Connection, orgs: Iterable[str]) -> dict[str, int]:
    asked = _uuids(orgs)
    if not asked:
        return {}
    return {str(org): int(epoch) for org, epoch in connection.execute(EPOCHS, {"orgs": asked}).fetchall()}


@dataclass(frozen=True)
class Held:
    """A subscription record of a writer: its kind and version, the owner's own address (None for a record from before)
    and the epoch of the credential key the record is sealed under."""

    id: str
    kind: str
    version: int
    address_epoch: int | None
    address: str | None
    epoch: int

    def owner(self) -> dict[str, Any]:
        """`address` and `owner_due` of `own_subscription_address`: due while the record has none, and while it is
        sealed under an older epoch than the record itself."""
        sealed = None if self.address is None else {"epoch": self.address_epoch, "sealed": self.address}
        return {"address": sealed, "owner_due": self.address_epoch is None or self.address_epoch < self.epoch}


def _held(row: Sequence[Any]) -> Held:
    """A row of `OWN_RECORDS`."""
    return Held(str(row[0]), str(row[1]), int(row[2]), row[5], row[6], int(row[7]))


def addresses_of(connection: Connection, records: Sequence[Held], orgs: Sequence[str]) -> list[dict[str, Any]]:
    """The writer's view of its records in their target organizations `orgs`: per record the version the hub observed
    when it read the row (`version`, for information only: the records of the same answer are read in another statement
    and may be older, so a write names the version in the signed header of the record its writer opened, never this
    one), the owner's own address (`Held.owner`), the current sealed addresses (`sealed`, which the writer opens and
    compares with the record) and the organizations whose address is due: none stored, or sealed under an older
    epoch."""
    held = current(connection, (record.id for record in records), orgs)
    epochs = _epochs(connection, orgs)
    found = []
    for record in records:
        stored = held.get(record.id, {})
        sealed = [stored[org].body() for org in sorted(orgs) if org in stored and stored[org].sealed is not None]
        current_epoch = {org: item.epoch for org, item in stored.items() if item.sealed is not None}
        due = [org for org in sorted(orgs) if org in epochs and current_epoch.get(org) != epochs[org]]
        found.append(
            {
                "id": record.id,
                "kind": record.kind,
                "version": record.version,
                "sealed": sealed,
                "due": due,
                **record.owner(),
            }
        )
    return found


def _records(connection: Connection, owner: UUID, only: Iterable[str] | None = None) -> list[Held]:
    """The owner's records; `only`: those of these IDs (the rows of a page)."""
    rows = connection.execute(OWN_RECORDS, {"owner": owner, "kinds": list(KINDS)}).fetchall()
    found = sorted((_held(row) for row in rows), key=lambda item: item.id)
    if only is None:
        return found
    kept = set(only)
    return [record for record in found if record.id in kept]


def own_addresses(connection: Connection, user: UUID, only: Iterable[str] | None = None) -> list[dict[str, Any]]:
    """`own_addresses` of `GET /v1/me/subscriptions`: the caller's subscription records, also the primary one and the
    login of a further program, in every organization the caller is an active member of (`addresses_of`); `only`: the
    records of these IDs."""
    orgs = [str(org.id) for org in member_orgs(connection, user)]
    return addresses_of(connection, _records(connection, user, only), orgs)


def org_addresses(connection: Connection, org: UUID, only: Iterable[str] | None = None) -> list[dict[str, Any]]:
    """`addresses` of `GET /v1/orgs/{org}/subscriptions?records=sealed`: the organization's records, also its login of
    a further program (named by its `kind`), in the organization (`addresses_of`); `only`: the records
    of these IDs."""
    return addresses_of(connection, _records(connection, org, only), [str(org)])


def reach(connection: Connection, owner: UUID, *, org: bool, pooled: bool, platform: PlatformState | None) -> list[str]:
    """The organizations whose members may see a row of a record of `owner` (module docstring): the owning organization;
    for a person the organizations the person is an active member of and, for a record in the operator's pool (`pooled`)
    of a person who holds the platform role, every organization the verified platform log grants the pool."""
    if org:
        return [str(owner)]
    found = {str(item.id) for item in member_orgs(connection, owner)}
    if pooled and platform is not None and platform.has_role(str(owner), OPERATOR):
        found |= {granted for granted, on in platform.operator_subscriptions.items() if on}
    return sorted(found)


def held_by(connection: Connection, device: UUID, orgs: Sequence[str]) -> list[str]:
    """Those of `orgs` the measuring device acts in (`HELD`). It neither learns of nor writes for another organization
    of the owner: that one's own devices or clients store its addresses."""
    if not orgs:
        return []
    rows = connection.execute(HELD, {"orgs": list(orgs), "device": device}).fetchall()
    return sorted(str(row[0]) for row in rows)


def reached(
    connection: Connection,
    owner: UUID,
    device: UUID,
    *,
    org: bool,
    platform: PlatformState | None,
    pooled: bool = False,
) -> list[str]:
    """The targets of a device's write for a record of `owner`: those of `reach` the device acts in (`held_by`)."""
    return held_by(connection, device, reach(connection, owner, org=org, pooled=pooled, platform=platform))


def pooled(connection: Connection, record: UUID) -> bool:
    """The operator's pool uses the record."""
    used = connection.execute(POOLED, (record,)).fetchone()
    return used is not None and bool(used[0])


def measured_addresses(
    connection: Connection, owner: UUID, device: UUID, platform: PlatformState | None
) -> list[dict[str, Any]]:
    """The measuring device's view of the owner's records (`addresses_of`), each in the organizations of `reach` the
    device acts in (`held_by`)."""
    rows = connection.execute(OWN_RECORDS, {"owner": owner, "kinds": list(KINDS)}).fetchall()
    found: list[dict[str, Any]] = []
    for in_pool in (False, True):
        records = sorted((_held(row) for row in rows if bool(row[4]) is in_pool), key=lambda item: item.id)
        if records:
            orgs = reached(connection, owner, device, org=rows[0][3] == "org", platform=platform, pooled=in_pool)
            found += addresses_of(connection, records, orgs)
    return sorted(found, key=lambda item: str(item["id"]))


Rights = Callable[[tuple[Any, ...] | None], list[str]]
"""The organizations a writer may write an address of the record `row` (`RECORD`) in; `HubError` for no right."""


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
    """The outcome of a write: how many addresses it stored, the owner's own one included, and how many it left because
    the hub already holds the same sealed text of the same record version under the same epoch (`unchanged`)."""

    written: int
    unchanged: int

    def body(self) -> dict[str, int]:
        return {"written": self.written, "unchanged": self.unchanged}


def _locked(connection: Connection, record: UUID, rights_of: Rights, opened: Opened, orgs: Iterable[str]) -> list[str]:
    """Hold the rows of the named organizations (`LOCK_ORGS`) and of the record (`LOCK_RECORD`) and read the targets
    again under them; `409 version_conflict` with the stored version (`expected`) when the stored record is not the
    one the writer opened (another version, or the same version of a record created again)."""
    connection.execute(LOCK_ORGS, {"orgs": _uuids(orgs)})
    row = connection.execute(LOCK_RECORD, {"id": record, "kinds": list(KINDS)}).fetchone()
    if row is None:
        raise HubError("not_found")
    allowed = rights_of(row)
    if int(row[2]) != opened.version or bytes(row[3]) != opened.sig:
        raise HubError("version_conflict", detail={"expected": int(row[2])})
    return allowed


Item = tuple[str, int, str]
"""An address of one organization: the organization, the epoch of its scope key and the sealed text."""
Own = tuple[int, str]
"""The owner's own address: the epoch of the owner's credential key and the sealed text."""


def _check(connection: Connection, allowed: list[str], addresses: Sequence[Item]) -> None:
    """Every organization a target, named once, under its current epoch; else `request_invalid` naming the first wrong
    item. The form of the sealed text is the request's (`agent_hub.credentials.given.Sealed`)."""
    epochs = _epochs(connection, allowed)
    seen: set[str] = set()
    for index, (org, epoch, _sealed) in enumerate(addresses):
        pointer = f"/addresses/{index}"
        if org not in allowed or org in seen:
            raise HubError("request_invalid", detail={"pointers": [pointer + "/org_id"]})
        if epochs.get(org) != epoch:
            raise HubError("request_invalid", detail={"pointers": [pointer + "/epoch"]})
        seen.add(org)


def _same(stored: Current | None, version: int, epoch: int, sealed: str) -> bool:
    """A write of the organization would repeat its current row: the same record version and the same sealed text under
    the same epoch.
    A different sealed text of the same version and epoch is no repeat: it repairs a stored text that does not open or
    names another address, which the hub cannot read."""
    return stored is not None and (stored.version, stored.epoch, stored.sealed) == (version, epoch, sealed)


@dataclass(frozen=True)
class Record:
    """The record version a write just stored, and who wrote it (`with_record`)."""

    id: UUID
    version: int
    author: UUID
    at: datetime


def _insert(connection: Connection, stored: Record, addresses: Iterable[Item]) -> None:
    """Append the addresses in one statement, sorted by organization (`INSERT`)."""
    fresh = sorted(addresses, key=lambda item: UUID(item[0]))
    if not fresh:
        return
    names = {"record": stored.id, "author": stored.author, "now": stored.at, "version": stored.version}
    orgs, epochs, sealed = ([item[place] for item in fresh] for place in range(3))
    connection.execute(INSERT, {**names, "orgs": orgs, "epochs": epochs, "sealed": sealed})


def with_record(
    connection: Connection,
    stored: Record,
    addresses: Sequence[Item],
    *,
    allowed: Callable[[], list[str]],
    replace: bool,
    required: Iterable[UUID | str] = (),
) -> None:
    """Store the addresses a write of a record brought, in the record's transaction, whose row the write holds (module
    docstring). `replace`: the write may name another account, so every stored address ends first. `allowed` names the
    writer's targets, read once the named organizations are held; an address for any other organization is left out,
    since nobody there sees the record. An address under an older epoch is stored and due at once (`addresses_of`): a
    member who left the organization since must not cost the login. `required`: the organizations that must hold an
    address afterwards, else `400 request_invalid` with the reason `address_required`."""
    named = [org for org, _epoch, _sealed in addresses]
    if len(set(named)) != len(named):
        raise HubError("request_invalid", detail={"pointers": ["/addresses"]})
    if replace:
        clear(connection, stored.id, stored.at)
    if named:
        connection.execute(LOCK_ORGS, {"orgs": _uuids(named)})
        targets = set(allowed())
        epochs = _epochs(connection, targets & set(named))
        for index, (org, epoch, _sealed) in enumerate(addresses):
            if org in epochs and epoch > epochs[org]:
                raise HubError("request_invalid", detail={"pointers": [f"/addresses/{index}/epoch"]})
        kept = [item for item in addresses if item[0] in epochs]
        _insert(connection, stored, kept)
    asked = _uuids(required)
    held = current(connection, [stored.id], asked).get(str(stored.id), {})
    if any(org not in held or held[org].sealed is None for org in asked):
        raise refusal("/addresses")


def newly_used(connection: Connection, record: UUID, user: UUID, orgs: Iterable[str]) -> list[str]:
    """Those of `orgs` a new use of the user's record names and the stored one does not, while the user is a member of
    them: the release counts only there (`agent_hub.subscriptions.shared`)."""
    row = connection.execute("SELECT orgs FROM hub.subscription_use WHERE credential_id = %s", (record,)).fetchone()
    before = set() if row is None else {str(org) for org in row[0]}
    fresh = {str(org) for org in orgs} - before
    return sorted(fresh & {str(org.id) for org in member_orgs(connection, user)}) if fresh else []


def write(
    connection: Connection,
    record: UUID,
    user: UUID,
    opened: Opened,
    addresses: Sequence[Item],
    *,
    now: datetime,
    own: Own | None = None,
) -> Written:
    """Store the addresses `(organization, epoch, sealed)` of the record `opened` of `record` that the caller opened
    and sealed (module docstring), and `own`, the owner's own address of it.

    The caller's right is checked first; then the rows of the named organizations and of the record are held and the
    right and the targets read again under them (`_locked`), so a login, a deletion, a member who leaves, an admin who
    loses the right or a new epoch either committed before and is seen, or waits for this write. A stored record other
    than the opened one is `409 version_conflict`: the writer loads it again. The items are checked under the locks
    (`_check`, in the order of the request, whose pointers name its items). An item that repeats the organization's
    current row (`_same`) is left; the others are appended in one statement, sorted by organization (`INSERT`), so two
    writes of the record that name the same organizations in another order never deadlock."""
    rights = partial(_targets, connection, user=user)
    return _write(connection, record, rights, opened, addresses, own=own, author=user, now=now)


def write_measured(
    connection: Connection,
    record: UUID,
    device: UUID,
    opened: Opened,
    addresses: Sequence[Item],
    *,
    now: datetime,
    platform: PlatformState | None,
    measures: Callable[[UUID], bool],
    own: Own | None = None,
) -> Written:
    """`write` by the device that measures the record's owner (`measures`; any other device `403 forbidden`), in the
    organizations of `reach` it acts in (`held_by`, module docstring)."""

    def rights_of(row: tuple[Any, ...] | None) -> list[str]:
        if row is None:
            raise HubError("not_found")
        if not measures(row[0]):
            raise HubError("forbidden")
        used = pooled(connection, record)
        return reached(connection, row[0], device, org=row[1] == "org", platform=platform, pooled=used)

    return _write(connection, record, rights_of, opened, addresses, own=own, author=device, now=now)


def _write(
    connection: Connection,
    record: UUID,
    rights_of: Rights,
    opened: Opened,
    addresses: Sequence[Item],
    *,
    own: Own | None,
    author: UUID,
    now: datetime,
) -> Written:
    """The one write (`write`, `write_measured`): `rights_of` is asked before the locks and again under them."""
    if own is None and not addresses:
        raise HubError("request_invalid", detail={"pointers": ["/addresses"]})
    row = connection.execute(RECORD, {"id": record, "kinds": list(KINDS)}).fetchone()
    rights_of(row)
    allowed = _locked(connection, record, rights_of, opened, (org for org, _epoch, _sealed in addresses))
    _check(connection, allowed, addresses)
    stored = 0
    if own is not None:
        assert row is not None  # `rights_of` refuses an unknown record
        if own[0] != cred_epoch(connection, str(row[0])):
            raise HubError("request_invalid", detail={"pointers": ["/address/epoch"]})
        stored = connection.execute(OWNER_ADDRESS, {"id": record, "epoch": own[0], "sealed": own[1]}).rowcount
    held = current(connection, [record], (org for org, _epoch, _sealed in addresses)).get(str(record), {})
    fresh = [item for item in addresses if not _same(held.get(item[0]), opened.version, item[1], item[2])]
    _insert(connection, Record(record, opened.version, author, now), fresh)
    named = len(addresses) + (own is not None)
    return Written(len(fresh) + stored, named - len(fresh) - stored)


def clear(connection: Connection, record: UUID, now: datetime) -> None:
    """End every stored address of the record in the transaction of its write or removal (`CLEAR`)."""
    connection.execute(CLEAR, {"record": record, "now": now})
