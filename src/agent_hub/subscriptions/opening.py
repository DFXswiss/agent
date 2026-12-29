"""Which devices open an access, and where an own login gives way to an organization's subscription of the same account
(HOT-39, ADR-081 section 8, ADR-1882 amendment of 2026-12-27).

- **What opens an access** (`Opening`): the credential key of its owner (`credentials.eligibility.owners_by_device`, the
  rule of the access decision, `eligible_owners`), the feature its record needs of the runner (`shared.Release.needs`)
  and, for a record the operator's pool alone releases, a platform device (`shared.Release.only_pooled`). A caller that
  judged the record per kind of device names the kinds it verifies on (`verdict.where`). `places` says
  which of some devices open which access, and `serving` which of them a new child on some accesses may go to
  (`agent_hub.agents.combinations.Combination.devices`) - an empty set where no device takes one: the access serves
  nobody then, it is never "every device".
- **A duplicate own login** (`agent_hub.subscriptions.accounts`) is skipped only for another record of its account that
  serves in its place (`substitutes`): one the hub's verdict verifies, on a device that opens it, released for the
  organization of the session - or for one that organization, an admin's private one, is served for on that device
  (ADR-1907, `shared.admin_orgs_by_device`: the device acts there and its runner announced `model.admin_private`). A
  record of another organization of the owner serves no session of this one. On every other device
  the own login stays, since skipped for a record nobody can open there it would leave its owner's session without any
  access. Both agent programs follow this rule, and everybody who asks it asks it here:
  - on given devices (`yields_on`): the access decision (`agent_hub.models.access`), the choice of a program
    (`agent_hub.agents.choice`) and the placement (`agent_hub.scheduler.reach`);
  - in an organization, for a question without a device (`yields_in`): the model picker (`agent_hub.models.choice`), the
    request of a Review 2 reviewer (`agent_hub.agents.review_child`) and the view of the release. The own login is gone
    there only when every device of the organization that opens it opens a substitute as well.

An own login without a substitute, the ordinary case, costs one statement.
"""

from __future__ import annotations

from collections.abc import Callable, Collection, Iterable, Sequence
from dataclasses import dataclass, replace
from typing import Any
from uuid import UUID

import psycopg

from agent_hub.agents.combinations import RUNTIME_FEATURES
from agent_hub.credentials.eligibility import owners_by_device
from agent_hub.db import kept
from agent_hub.device.features import PROGRAM_PERSONAL, PROGRAM_RECORDS
from agent_hub.log.platform import PlatformState
from agent_hub.subscription_kinds import BY_FAMILY
from agent_hub.subscriptions import accounts, shared, verdict

Connection = psycopg.Connection[Any]
Platform = Callable[[], PlatformState | None]
"""Reads the verified platform state the verdict is asked with, only once there is a record to judge."""


@dataclass(frozen=True)
class Opening:
    """What a device needs to open one access (module docstring)."""

    owner: str
    needs: str | None = None
    pooled: bool = False
    where: verdict.Where = verdict.ANYWHERE
    """The kinds of devices its record verifies on, everywhere for a caller that judged it once."""
    orgs: frozenset[str] | None = None
    """The organizations whose sessions the record serves, one of which the session has to be served for on the device
    (`Machine.serves`); None for an own access, which serves its owner's sessions everywhere."""

    @classmethod
    def of(cls, release: shared.Release) -> frozenset[Opening]:
        """What opens a released record: on every device for the organizations its use names, on a platform device
        alone for those that have it through the operator's pool."""
        ways = ((release.named, False), (release.pooled, True))
        return frozenset(
            cls(str(release.owner), release.needs(), pooled, orgs=frozenset(orgs)) for orgs, pooled in ways if orgs
        )


@dataclass(frozen=True)
class Machine:
    """A device as far as it decides what it opens: those of `shared.OPENS` it announced and whether it is a platform
    device."""

    id: str
    opens: frozenset[str]
    platform: bool
    serves: frozenset[str] = frozenset()
    """The organizations whose subscriptions serve the session on it (`served`)."""

    def takes(self, access: Opening) -> bool:
        """Its runner takes the kind of record, and the record serves the session there; whether it holds the owner's
        key is `places`' to ask."""
        if access.orgs is not None and access.orgs.isdisjoint(self.serves):
            return False
        opens = access.needs is None or access.needs in self.opens
        return opens and (self.platform or not access.pooled) and access.where.on(self.platform)


_MACHINE = (
    "SELECT dv.id::text, ARRAY(SELECT f FROM unnest(dv.features) f WHERE f = ANY(%(opens)s::text[])),"
    " dv.kind = 'platform' FROM hub.device dv"
)
NAMED = _MACHINE + " WHERE dv.id = ANY(%(devices)s::uuid[])"
"""Some devices, by the primary key of `hub.device` (`named`)."""
OF_ORG = (
    _MACHINE + " JOIN hub.org_member fd ON fd.principal_id = dv.id AND fd.org_id = %(org)s AND fd.kind = 'device'"
    " AND fd.removed_seq IS NULL"
    " WHERE dv.state = 'active' AND (%(runtime)s::text IS NULL OR %(runtime)s::text = ANY(dv.features))"
    + shared.RUNS_SESSIONS
    + shared.ASSIGNED_IN.format(w="fw", g="fg", org="fd.org_id")
)
"""The devices of an organization that run sessions there (`of_org`): the conditions of `shared.TAKES_FURTHER`."""


def _machines(rows: Iterable[Sequence[Any]]) -> list[Machine]:
    return [Machine(str(row[0]), frozenset(row[1]), bool(row[2])) for row in rows]


def named(connection: Connection, devices: Iterable[UUID | str]) -> list[Machine]:
    """The given devices."""
    asked = {"devices": sorted({str(device) for device in devices}), "opens": list(shared.OPENS)}
    return _machines(connection.execute(NAMED, asked).fetchall())


def of_org(connection: Connection, org: UUID | str, family: str | None) -> list[Machine]:
    """The devices of the organization a session of the provider `family` can run on (None: of the first program, which
    every device runs)."""
    runtime = None if family is None else RUNTIME_FEATURES.get(BY_FAMILY[family].program)
    asked = {"org": org, "runtime": runtime, "opens": list(shared.OPENS)}
    return _machines(connection.execute(OF_ORG, asked).fetchall())


def places(
    connection: Connection, devices: Sequence[Machine], accesses: Collection[Opening]
) -> dict[Opening, frozenset[str]]:
    """Per access of `accesses` those of `devices` that open it; at most one statement."""
    taking = {access: {device.id for device in devices if device.takes(access)} for access in accesses}
    asked = {device for found in taking.values() for device in found}
    opened = owners_by_device(connection, asked, {access.owner for access in taking})
    return {
        access: frozenset(device for device in found if access.owner in opened.get(device, ()))
        for access, found in taking.items()
    }


@dataclass(frozen=True)
class Reach:
    """The devices a new session may go to for some accesses (`reach`), put together over several of them."""

    opening: frozenset[str] = frozenset()
    """Those that open one."""
    taking: frozenset[str] = frozenset()
    """Those whose runner takes one of the records, with the key of its owner or without."""

    def __or__(self, other: Reach) -> Reach:
        return Reach(self.opening | other.opening, self.taking | other.taking)

    def on(self, devices: frozenset[str]) -> Reach:
        """The part of it on `devices`."""
        return Reach(self.opening & devices, self.taking & devices)

    def devices(self) -> frozenset[str]:
        """Where the session goes: a device that opens an access. While none holds the key of an owner, one whose
        runner takes a record - the key may still come, and the access decision judges it on the device. Empty: no
        device, so none of the accesses serves the session."""
        return self.opening or self.taking


def reach(connection: Connection, devices: Sequence[Machine], accesses: Collection[Opening]) -> Reach:
    """Where a new session on one of `accesses` may go among `devices`; at most one statement."""
    opening = frozenset(device for on in places(connection, devices, accesses).values() for device in on)
    return Reach(opening, frozenset(item.id for item in devices if any(item.takes(access) for access in accesses)))


def serving(connection: Connection, devices: Sequence[Machine], accesses: Collection[Opening]) -> frozenset[str]:
    """`Reach.devices` of `accesses` among `devices`: empty where no device takes one, never "no condition"."""
    return reach(connection, devices, accesses).devices()


def substitutes(connection: Connection, owner: UUID, family: str | None, platform: Platform) -> tuple[Opening, ...]:
    """What opens each verified record that serves in the place of the owner's own login of `family` (None: of the first
    program), because it is an organization's subscription of the same account for the owner (`accounts.substitutes`),
    with the organizations it serves (`Opening.orgs`): none for a login that is no duplicate, after one statement."""
    kind = accounts.FIRST if family is None else BY_FAMILY[family].kind
    rows = kept.rows(connection, accounts.substitutes(owner, kind))
    if not rows:
        return ()
    judged = verdict.of_records(connection, [(row[0], row[1]) for row in rows], platform(), kinds=(kind,))
    return tuple(
        dict.fromkeys(
            Opening(str(holder), _needs(kind, str(held_by), primary=bool(primary)), orgs=frozenset(map(str, orgs)))
            for record, holder, held_by, primary, orgs in rows
            if judged[record] == verdict.VERIFIED
        )
    )


def _needs(kind: str, held_by: str, *, primary: bool) -> str | None:
    """The device feature of such a record (`shared.Release.needs`): it is named by an organization of its owner, so
    never by the operator's pool alone."""
    if kind in shared.walk_kinds():
        return None
    if held_by != "org":
        return PROGRAM_PERSONAL
    return None if primary else PROGRAM_RECORDS


def foreign(accesses: Iterable[Opening], org: UUID | str) -> bool:
    """One of `accesses` serves no session of `org` by itself, only those an admin's private organization is served
    for."""
    return any(access.orgs is not None and str(org) not in access.orgs for access in accesses)


def served(
    connection: Connection,
    devices: Sequence[Machine],
    accesses: Iterable[Opening],
    *,
    owner: UUID,
    org: UUID | str,
    private: bool,
) -> list[Machine]:
    """`devices` with the organizations whose subscriptions serve a session of `owner` in `org` on each
    (`Machine.serves`): `org` and, with the switch of an admin's private organization (`private`), those it is served
    for on the device. These are read only for a record `org` itself does not have."""
    ids = [device.id for device in devices]
    asked = private and foreign(accesses, org)
    admin = shared.admin_orgs_by_device(connection, org, owner, ids, on=True) if asked else {}
    return [replace(device, serves=frozenset({str(org), *admin.get(device.id, ())})) for device in devices]


def yields_on(
    connection: Connection,
    owner: UUID,
    family: str | None,
    devices: Iterable[UUID | str],
    platform: Platform,
    *,
    org: UUID | str,
    private: bool,
) -> frozenset[str]:
    """Those of `devices` on which the owner's own login of `family` gives way for a session in `org` (module
    docstring). `private`: the switch `admin_private_accesses`."""
    found = substitutes(connection, owner, family, platform)
    return opened_on(connection, devices, found, owner=owner, org=org, private=private) if found else frozenset()


def opened_on(
    connection: Connection,
    devices: Iterable[UUID | str],
    accesses: Collection[Opening],
    *,
    owner: UUID,
    org: UUID | str,
    private: bool,
) -> frozenset[str]:
    """Those of `devices` that open one of `accesses` for a session of `owner` in `org`."""
    machines = served(connection, named(connection, devices), accesses, owner=owner, org=org, private=private)
    return frozenset(device for found in places(connection, machines, accesses).values() for device in found)


@dataclass(frozen=True)
class Yields:
    """Where an own login gives way among the devices of an organization."""

    devices: frozenset[str] = frozenset()
    everywhere: bool = False
    """On every one of them that opens it, so no session of the organization runs on it."""


def yields_in(
    connection: Connection, owner: UUID, family: str | None, org: UUID | str, platform: Platform, *, private: bool
) -> Yields:
    """Where the owner's own login of `family` gives way in the organization `org` (module docstring). `private`: the
    switch `admin_private_accesses`."""
    found = substitutes(connection, owner, family, platform)
    if not found:
        return Yields()
    own = Opening(str(owner))
    machines = served(connection, of_org(connection, org, family), found, owner=owner, org=org, private=private)
    on = places(connection, machines, {*found, own})
    devices = frozenset(device for access in found for device in on[access])
    return Yields(devices, everywhere=bool(devices) and on[own] <= devices)
