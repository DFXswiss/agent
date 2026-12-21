"""Which devices may hold a user's credential key `CK` (04-crypto.md sections 2 and 6.3, 03-api.md 4.1 and 4.10).

A device is **eligible** for a user when it is an active device (`device.state = active`, principal not disabled) that
is an active member of an org and currently assigned to a workgroup of that org in which the user has explicit access
(read or write; every member has write on the default workgroup; the inherited read of an admin does not count,
ADR-058) while the user is an active member of that org that joined by its own entry (`org_member.consented`; an org
that admitted the user without its consent gets no `CK`, ADR-060). This is the
`cred` reader rule W2 of `agent_hub.log.wraps.cred_readers`, answered from the projections of the membership logs,
which are written in the same transaction as the log entries (`agent_hub.orgs.rights`).

For the `cred` scope of an **organization** (its company credentials, KM-35, ADR-078) the eligible devices are its
active devices that are active members of it and currently assigned to one of its workgroups (`org_device_ids`,
`holds_org`); no user is eligible. `holder_ids` / `holds` answer for either kind of owner.

**Platform devices (ADR-470, rule E-50).** Every active platform device may also *read* the records of every user it
shares an organization with (`holds`; with ADR-471 every organization with platform access): it opens them with the
user's `CK` sealed for the platform key, whatever its workgroup assignments and whether or not the user consented in an
org (ADR-060's consent rule stays for devices of organizations). Writes, device requests and the device list of a user
keep the eligibility rule above.

The same set serves

- `GET /v1/me/devices`: the devices a user may address with device requests, one row per device and org with the
  workgroups that make it eligible and its presence;
- `GET/PUT /v1/device/credentials/{owner}/{kind}` and `GET/PUT /v1/device/github-identities/{id}`: the device must
  be eligible for the owner;
- the `credentials` hints and notices after a change of the owner's credentials (`agent_hub.credentials.notices`).
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime
from typing import Any
from uuid import UUID

import psycopg

from agent_hub.platformkey.store import platform_holders, readable_for_platform
from agent_hub.wraps.rules import org_cred_readers

Connection = psycopg.Connection[Any]

_RULE = (
    " FROM hub.wg_device d"
    " JOIN hub.wg w ON w.id = d.wg_id"
    " JOIN hub.org_member md ON md.org_id = w.org_id AND md.principal_id = d.device_id AND md.removed_seq IS NULL"
    " JOIN hub.wg_access a ON a.wg_id = d.wg_id AND a.revoked_seq IS NULL AND NOT a.inherited"
    " JOIN hub.org_member mu ON mu.org_id = w.org_id AND mu.principal_id = a.user_id AND mu.removed_seq IS NULL"
    " AND mu.consented"
    " JOIN hub.device dv ON dv.id = d.device_id AND dv.state = 'active'"
    " JOIN hub.principal p ON p.id = dv.id AND p.disabled_at IS NULL"
    " WHERE d.unassigned_seq IS NULL"
)
"""The rule of the module docstring over a device assignment `d` and a user's workgroup access `a`."""
_ELIGIBLE = "SELECT dv.id, dv.kind, w.org_id, d.wg_id, dv.enrolled_at" + _RULE + " AND a.user_id = %(user)s"
_ELIGIBLE_OWNERS = (
    "SELECT DISTINCT a.user_id" + _RULE + " AND a.user_id = ANY(%(users)s::uuid[]) AND d.device_id = %(device)s"
)
"""The users among some for whom one device is eligible (`eligible_owners`)."""


@dataclass(frozen=True)
class EligibleDevice:
    """One eligible device of a user in one org, with the workgroups that make it eligible (sorted)."""

    device_id: UUID
    kind: str
    org_id: UUID
    wg_ids: tuple[UUID, ...]
    enrolled_at: datetime


def eligible_devices(connection: Connection, user_id: UUID | str) -> list[EligibleDevice]:
    """The eligible devices of a user, one item per device and org, newest enrolment first (then device and org ID
    descending, 02-data-model.md section 1.5)."""
    grouped: dict[tuple[UUID, UUID], tuple[str, datetime, set[UUID]]] = {}
    for device_id, kind, org_id, wg_id, enrolled_at in connection.execute(_ELIGIBLE, {"user": user_id}):
        found = grouped.setdefault((device_id, org_id), (kind, enrolled_at, set()))
        found[2].add(wg_id)
    items = [
        EligibleDevice(device_id, kind, org_id, tuple(sorted(wgs, key=str)), enrolled_at)
        for (device_id, org_id), (kind, enrolled_at, wgs) in grouped.items()
    ]
    return sorted(items, key=lambda item: (item.enrolled_at, str(item.device_id), str(item.org_id)), reverse=True)


def eligible_device_ids(connection: Connection, user_id: UUID | str) -> set[UUID]:
    """The IDs of the eligible devices of a user."""
    return {item.device_id for item in eligible_devices(connection, user_id)}


def is_eligible(connection: Connection, device_id: UUID | str, user_id: UUID | str) -> bool:
    """The device is eligible for the user's `CK`."""
    query = _ELIGIBLE + " AND d.device_id = %(device)s LIMIT 1"
    return connection.execute(query, {"user": user_id, "device": device_id}).fetchone() is not None


_ORG_OWNERS = (
    "SELECT DISTINCT w.org_id FROM hub.wg_device d"
    " JOIN hub.wg w ON w.id = d.wg_id"
    " JOIN hub.org_member md ON md.org_id = w.org_id AND md.principal_id = d.device_id AND md.removed_seq IS NULL"
    " JOIN hub.device dv ON dv.id = d.device_id AND dv.state = 'active'"
    " JOIN hub.principal p ON p.id = dv.id AND p.disabled_at IS NULL"
    " WHERE d.unassigned_seq IS NULL AND d.device_id = %(device)s AND w.org_id = ANY(%(users)s::uuid[])"
    " UNION SELECT m.org_id FROM hub.org_member m"
    " JOIN hub.device dv ON dv.id = m.principal_id AND dv.kind = 'platform' AND dv.state = 'active'"
    " JOIN hub.principal p ON p.id = dv.id AND p.disabled_at IS NULL"
    " WHERE m.principal_id = %(device)s AND m.removed_seq IS NULL AND m.org_id = ANY(%(users)s::uuid[])"
    " AND EXISTS (SELECT 1 FROM hub.platform_cred_wrap c WHERE c.user_id = m.org_id)"
)
"""The organizations among some whose credential key the device holds (ADR-1892): a device assigned to one of the
organization's workgroups (the device readers of its `cred` scope, KM-35), or a platform device of the organization
once the organization's key is sealed for the platform key (`holds`)."""


def eligible_owners(connection: Connection, device_id: UUID | str, users: Iterable[UUID | str]) -> set[UUID]:
    """The owners among `users` whose records the device opens: users for whom the device is eligible (`is_eligible`
    of each, in one statement; a decision over many further subscriptions asks it for each of their owners,
    `agent_hub.models.access`), and organizations whose credential key it holds (`_ORG_OWNERS`, ADR-1892: the
    subscriptions an organization owns)."""
    wanted = sorted({str(user) for user in users})
    if not wanted:
        return set()
    found = connection.execute(_ELIGIBLE_OWNERS, {"users": wanted, "device": device_id}).fetchall()
    orgs = connection.execute(_ORG_OWNERS, {"users": wanted, "device": device_id}).fetchall()
    return {UUID(str(row[0])) for row in [*found, *orgs]}


def is_org(connection: Connection, owner_id: UUID | str) -> bool:
    """The owner is an organization."""
    return connection.execute("SELECT 1 FROM hub.org WHERE id = %s", (owner_id,)).fetchone() is not None


def org_device_ids(connection: Connection, org_id: UUID | str, root_key: bytes) -> set[UUID]:
    """The devices eligible for the org's credential key: exactly the readers of the org's `cred` scope in the hub's
    verified log (`agent_hub.wraps.rules.org_cred_readers`: active devices assigned to a workgroup of it, decertified
    platform devices left out, KM-35)."""
    return {UUID(reader) for reader in org_cred_readers(connection, UUID(str(org_id)), root_key)}


def holder_ids(connection: Connection, owner_id: UUID | str, root_key: bytes) -> set[UUID]:
    """The devices that hold, or may hold, the credential key of an owner (a user or an organization): for a user also
    every active platform device sharing an organization with the user once the user's `CK` is sealed for the platform
    key (ADR-470), so they get the change notices of the user's records like the eligible devices."""
    if is_org(connection, owner_id):
        return org_device_ids(connection, owner_id, root_key) | platform_holders(connection, owner_id, org=True)
    return eligible_device_ids(connection, owner_id) | platform_holders(connection, owner_id)


def holds(connection: Connection, device_id: UUID | str, owner_id: UUID | str, root_key: bytes) -> bool:
    """The device may read the records of an owner: eligible for the credential key of a user or an organization, or
    (ADR-470) an active platform device sharing an organization with the user for a user's records, which it opens with
    the user's `CK` sealed for the platform key - for an organization's records (ADR-1892) an active platform device
    that is a member of the organization, once the organization's key is sealed for the platform key. Writes keep the
    eligibility rule (`is_eligible`, `writes_for`)."""
    if is_org(connection, owner_id):
        return UUID(str(device_id)) in org_device_ids(connection, owner_id, root_key) or readable_for_platform(
            connection, device_id, owner_id, org=True
        )
    return is_eligible(connection, device_id, owner_id) or readable_for_platform(connection, device_id, owner_id)


def writes_for(connection: Connection, device_id: UUID | str, owner_id: UUID | str, root_key: bytes) -> bool:
    """The device may write a record of the owner: eligible for a user's `CK` (`is_eligible`), or, for an
    organization's subscription (ADR-1892), a device that holds the organization's credential key (`holds`) - the
    platform device that renews it opens and seals it with the key sealed for the platform key."""
    if is_org(connection, owner_id):
        return holds(connection, device_id, owner_id, root_key)
    return is_eligible(connection, device_id, owner_id)
