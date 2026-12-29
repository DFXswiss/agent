"""Which devices open an access, and where an own login gives way to an organization's subscription of the same account
(HOT-39, ADR-081 section 8, ADR-1882 amendment of 2026-12-27).

- **What opens an access** (`Opening`): the credential key of its owner (`credentials.eligibility.owners_by_device`, the
  rule of the access decision, `eligible_owners`), the feature its record needs of the runner (`shared.Release.needs`)
  and, for a record the operator's pool alone releases, a platform device (`shared.Release.only_pooled`). A caller that
  judged the record per kind of device names the kinds it verifies on (`verdict.where`). `places` says
  which of some devices open which access, and `serving` which of them a new child on some accesses may go to
  (`agent_hub.agents.combinations.Combination.devices`).
- **A duplicate own login** (`agent_hub.subscriptions.accounts`) is skipped only for another record of its account that
  serves in its place (`substitutes`): one the hub's verdict verifies, on a device that opens it. On every other device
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
from dataclasses import dataclass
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

    @classmethod
    def of(cls, release: shared.Release) -> Opening:
        return cls(str(release.owner), release.needs(), release.only_pooled())


@dataclass(frozen=True)
class Machine:
    """A device as far as it decides what it opens: those of `shared.OPENS` it announced and whether it is a platform
    device."""

    id: str
    opens: frozenset[str]
    platform: bool

    def takes(self, access: Opening) -> bool:
        """Its runner takes the kind of record; whether it holds the owner's key is `places`' to ask."""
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


def serving(connection: Connection, devices: Sequence[Machine], accesses: Collection[Opening]) -> frozenset[str] | None:
    """Those of `devices` a new session on one of `accesses` may go to: the ones that open one. While none holds the key
    of an owner, the ones whose runner takes one of the records - the key may still come, and the access decision judges
    it on the device -; None, no condition, while there is none of these either."""
    found = frozenset(device for on in places(connection, devices, accesses).values() for device in on)
    taking = frozenset(device.id for device in devices if any(device.takes(access) for access in accesses))
    return found or taking or None


def substitutes(connection: Connection, owner: UUID, family: str | None, platform: Platform) -> tuple[Opening, ...]:
    """What opens each verified record that serves in the place of the owner's own login of `family` (None: of the first
    program), because it is an organization's subscription of the same account for the owner (`accounts.substitutes`):
    none for a login that is no duplicate, after one statement."""
    kind = accounts.FIRST if family is None else BY_FAMILY[family].kind
    rows = kept.rows(connection, accounts.substitutes(owner, kind))
    if not rows:
        return ()
    judged = verdict.of_records(connection, [(row[0], row[1]) for row in rows], platform(), kinds=(kind,))
    return tuple(
        dict.fromkeys(
            Opening(str(holder), _needs(kind, str(held_by), primary=bool(primary)))
            for record, holder, held_by, primary in rows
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


def yields_on(
    connection: Connection, owner: UUID, family: str | None, devices: Iterable[UUID | str], platform: Platform
) -> frozenset[str]:
    """Those of `devices` on which the owner's own login of `family` gives way (module docstring)."""
    found = substitutes(connection, owner, family, platform)
    return opened_on(connection, devices, found) if found else frozenset()


def opened_on(connection: Connection, devices: Iterable[UUID | str], accesses: Collection[Opening]) -> frozenset[str]:
    """Those of `devices` that open one of `accesses`."""
    on = places(connection, named(connection, devices), accesses)
    return frozenset(device for found in on.values() for device in found)


@dataclass(frozen=True)
class Yields:
    """Where an own login gives way among the devices of an organization."""

    devices: frozenset[str] = frozenset()
    everywhere: bool = False
    """On every one of them that opens it, so no session of the organization runs on it."""


def yields_in(connection: Connection, owner: UUID, family: str | None, org: UUID | str, platform: Platform) -> Yields:
    """Where the owner's own login of `family` gives way in the organization `org` (module docstring)."""
    found = substitutes(connection, owner, family, platform)
    if not found:
        return Yields()
    own = Opening(str(owner))
    on = places(connection, of_org(connection, org, family), {*found, own})
    devices = frozenset(device for access in found for device in on[access])
    return Yields(devices, everywhere=bool(devices) and on[own] <= devices)
