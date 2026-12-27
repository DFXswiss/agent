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
  workgroups that make it eligible and its presence (for an active admin's subscription purpose with `org` the rows of
  that organization are its key holders instead, `HOLDERS`, ADR-1892);
- `GET/PUT /v1/device/credentials/{owner}/{kind}` and `GET/PUT /v1/device/github-identities/{id}`: the device must
  be eligible for the owner;
- the `credentials` hints and notices after a change of the owner's credentials (`agent_hub.credentials.notices`).
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import datetime
from typing import Any
from uuid import UUID

import psycopg

from agent_hub.db import kept
from agent_hub.log.wraps import cred_readers
from agent_hub.orgs import logs
from agent_hub.platformkey.store import platform_held, platform_holders, readable_for_platform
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
_OWN_WORKGROUPS = (
    "WITH u AS MATERIALIZED (SELECT a.wg_id, w.org_id FROM hub.wg_access a"
    " JOIN hub.wg w ON w.id = a.wg_id"
    " JOIN hub.org_member mu ON mu.org_id = w.org_id AND mu.principal_id = a.user_id AND mu.removed_seq IS NULL"
    " AND mu.consented"
    " WHERE a.user_id = %(user)s AND a.revoked_seq IS NULL AND NOT a.inherited"
)
_ELIGIBLE = (
    _OWN_WORKGROUPS + ")"
    " SELECT dv.id, dv.kind, u.org_id, d.wg_id, dv.enrolled_at FROM u"
    " JOIN hub.wg_device d ON d.wg_id = u.wg_id"
    " JOIN hub.org_member md ON md.org_id = u.org_id AND md.principal_id = d.device_id AND md.removed_seq IS NULL"
    " JOIN hub.device dv ON dv.id = d.device_id AND dv.state = 'active'"
    " JOIN hub.principal p ON p.id = dv.id AND p.disabled_at IS NULL"
    " WHERE d.unassigned_seq IS NULL"
)
"""`_RULE` for one user (`eligible_devices`, `is_eligible`, which appends a device): the user's own part - its
explicit accesses and its consented memberships - read once (`u`, a materialized CTE), then the devices assigned to
those workgroups. Written as `_RULE` with the user's condition, PostgreSQL searched the join orders of seven relations
on every call: 1.2 to 1.5 ms of planning for 0.02 ms of execution, once in every `POST /v1/tasks` (V7 of the hub call
inventory)."""
_ELIGIBLE_OWNERS = (
    "SELECT DISTINCT a.user_id" + _RULE + " AND a.user_id = ANY(%(users)s::uuid[]) AND d.device_id = %(device)s"
)
"""The users among some for whom one device is eligible (`eligible_owners`)."""
_ELIGIBLE_USERS = (
    "WITH g AS MATERIALIZED (SELECT d.wg_id, w.org_id FROM hub.wg_device d"
    " JOIN hub.wg w ON w.id = d.wg_id"
    " JOIN hub.org_member md ON md.org_id = w.org_id AND md.principal_id = d.device_id AND md.removed_seq IS NULL"
    " JOIN hub.device dv ON dv.id = d.device_id AND dv.state = 'active'"
    " JOIN hub.principal p ON p.id = dv.id AND p.disabled_at IS NULL"
    " WHERE d.device_id = %(device)s AND d.unassigned_seq IS NULL)"
    " SELECT DISTINCT a.user_id FROM g"
    " JOIN hub.wg_access a ON a.wg_id = g.wg_id AND a.revoked_seq IS NULL AND NOT a.inherited"
    " JOIN hub.org_member mu ON mu.org_id = g.org_id AND mu.principal_id = a.user_id AND mu.removed_seq IS NULL"
    " AND mu.consented"
)
"""Every user for whom one device is eligible (`eligible_users`): `_RULE` with the device's own part read once (`g`), as
`_ELIGIBLE` reads the user's, so PostgreSQL does not search the join orders of seven relations."""


@dataclass(frozen=True)
class EligibleDevice:
    """One eligible device of a user in one org, with the workgroups that make it eligible (sorted)."""

    device_id: UUID
    kind: str
    org_id: UUID
    wg_ids: tuple[UUID, ...]
    enrolled_at: datetime


def _grouped(found: Iterable[tuple[UUID, str, UUID, UUID, datetime]]) -> list[EligibleDevice]:
    """Rows `(device, kind, org, wg, enrolled_at)` as one item per device and org, newest enrolment first (then device
    and org ID descending, 02-data-model.md section 1.5)."""
    grouped: dict[tuple[UUID, UUID], tuple[str, datetime, set[UUID]]] = {}
    for device_id, kind, org_id, wg_id, enrolled_at in found:
        entry = grouped.setdefault((device_id, org_id), (kind, enrolled_at, set()))
        entry[2].add(wg_id)
    items = [
        EligibleDevice(device_id, kind, org_id, tuple(sorted(wgs, key=str)), enrolled_at)
        for (device_id, org_id), (kind, enrolled_at, wgs) in grouped.items()
    ]
    return sorted(items, key=lambda item: (item.enrolled_at, str(item.device_id), str(item.org_id)), reverse=True)


def eligible_devices(connection: Connection, user_id: UUID | str) -> list[EligibleDevice]:
    """The eligible devices of a user, one item per device and org, newest enrolment first (then device and org ID
    descending, 02-data-model.md section 1.5)."""
    return _grouped(connection.execute(_ELIGIBLE, {"user": user_id}))


def eligible_device_ids(connection: Connection, user_id: UUID | str) -> set[UUID]:
    """The IDs of the eligible devices of a user."""
    return {item.device_id for item in eligible_devices(connection, user_id)}


def is_eligible(connection: Connection, device_id: UUID | str, user_id: UUID | str) -> bool:
    """The device is eligible for the user's `CK`."""
    query = _ELIGIBLE + " AND d.device_id = %(device)s LIMIT 1"
    return connection.execute(query, {"user": user_id, "device": device_id}).fetchone() is not None


_HOLDS = (
    "EXISTS (SELECT 1 FROM hub.key_wrap k WHERE k.scope = 'cred' AND k.scope_id = {org}"
    " AND k.recipient_id = {device} AND k.epoch = (SELECT max(e.epoch) FROM hub.scope_epoch e"
    " WHERE e.scope = 'cred' AND e.scope_id = {org}))"
)
ORG_KEY_HOLDER = (
    " FROM hub.wg_device d"
    " JOIN hub.wg w ON w.id = d.wg_id"
    " JOIN hub.org_member md ON md.org_id = w.org_id AND md.principal_id = d.device_id AND md.removed_seq IS NULL"
    " JOIN hub.device dv ON dv.id = d.device_id AND dv.state = 'active'"
    " JOIN hub.principal p ON p.id = dv.id AND p.disabled_at IS NULL"
    " WHERE d.unassigned_seq IS NULL AND " + _HOLDS.format(org="w.org_id", device="d.device_id")
)
"""The rule of the devices that hold an organization's credential key now, over a device assignment `d` of a workgroup
`w` (ADR-1892): an active device, member of the organization and assigned to one of its workgroups (the device
readers of its `cred` scope, KM-35), that holds a wrap of the current epoch - the hub stores a wrap only for a reader
(W3), so a reader the log excludes later keeps it only until the rotation that `orgowned.rotation_due` asks for; until
then it stays a candidate while `holds` refuses it (the deviation of ADR-1892 section 6). The
election of the measuring device (`agent_hub.usage.polling`) and the release of a subscription to a device
(`eligible_owners`) both read this rule; no organization's key is sealed for the platform key."""
_ORG_OWNERS = (
    "SELECT DISTINCT w.org_id" + ORG_KEY_HOLDER + " AND d.device_id = %(device)s AND w.org_id = ANY(%(users)s::uuid[])"
)
"""The organizations among some whose credential key the device holds (`ORG_KEY_HOLDER`, ADR-1892)."""
USER_WORKGROUPS = _OWN_WORKGROUPS + ")"
"""The common table `u` (`wg_id`, `org_id`) of a statement over the devices a user may address: the workgroups that make
a device eligible (`_ELIGIBLE`)."""
USER_ORG_WORKGROUPS = _OWN_WORKGROUPS + " AND w.org_id = %(org)s)"
"""`USER_WORKGROUPS` of one organization alone."""
ORG_WORKGROUPS = "WITH u AS NOT MATERIALIZED (SELECT w.id AS wg_id, w.org_id FROM hub.wg w WHERE w.org_id = %(org)s)"
"""`USER_WORKGROUPS` for the devices of an organization: all of its workgroups, read with the statistics of `hub.wg`
(materialized, 20,000 of them were estimated a hundredfold)."""
_ASSIGNED = (
    ", g AS MATERIALIZED (SELECT DISTINCT d.device_id, u.org_id FROM u"
    " JOIN hub.wg_device d ON d.wg_id = u.wg_id AND d.unassigned_seq IS NULL),"
    " found AS (SELECT dv.id, dv.kind, md.org_id, dv.enrolled_at{more} FROM hub.org_member md"
    " JOIN hub.device dv ON dv.id = md.principal_id AND dv.state = 'active'"
    " JOIN hub.principal p ON p.id = dv.id AND p.disabled_at IS NULL"
    " WHERE md.removed_seq IS NULL AND (md.org_id, md.principal_id) IN (SELECT g.org_id, g.device_id FROM g)"
)
ASSIGNED = _ASSIGNED + ")"
"""After `USER_WORKGROUPS`: the devices of `eligible_devices` as `found` (`id`, `kind`, `org_id`, `enrolled_at` and
`more`, further columns of `dv`), one row per device and org without the workgroups. Each device is judged once, however
many workgroups it is assigned to: with 300 devices in 500 workgroups 23 ms, where the rows of `_ELIGIBLE` took more
than 100 ms (ADR-1191)."""
HOLDERS = _ASSIGNED + " AND " + _HOLDS.format(org="%(org)s", device="dv.id") + ")"
"""After `ORG_WORKGROUPS`: the devices that hold an organization's credential key now (`ORG_KEY_HOLDER`, ADR-1892) as
`ASSIGNED` gives them: the devices of `GET /v1/me/devices` for an active admin's login of the organization's
subscription (`agent_hub.requests.device_list`), whatever the admin's own `CK` eligibility - no consent and no own
workgroup access is needed (ADR-1892, the rule `agent_hub.requests.store` admits such a request by)."""


def eligible_users(connection: Connection, device_id: UUID | str) -> set[UUID]:
    """Every user for whom the device is eligible (`is_eligible` of each user, in one statement): read once per
    snapshot of the device state (`agent_hub.db.kept`), whose sections ask it for the users of their requests, notices
    and subscriptions (ADR-1191: they asked one statement per user)."""
    device = UUID(str(device_id))
    return kept.once(
        connection,
        (_ELIGIBLE_USERS, device),
        lambda: {UUID(str(row[0])) for row in connection.execute(_ELIGIBLE_USERS, {"device": device}).fetchall()},
    )


def eligible_owners(connection: Connection, device_id: UUID | str, users: Iterable[UUID | str]) -> set[UUID]:
    """The owners among `users` whose records the device opens: users for whom the device is eligible (`is_eligible`
    of each, in one statement; a decision over many further subscriptions asks it for each of their owners,
    `agent_hub.models.access`), and organizations whose credential key it holds (`_ORG_OWNERS`, ADR-1892: the
    subscriptions an organization owns)."""
    return eligible_owners_sent(connection, device_id, users)()


def eligible_owners_sent(
    connection: Connection, device_id: UUID | str, users: Iterable[UUID | str]
) -> Callable[[], set[UUID]]:
    """`eligible_owners` in two steps: both statements are sent now, the call of the result reads their answers; within
    a pipeline they wait for the database once together, with what else is sent before the call (ADR-1191)."""
    wanted = sorted({str(user) for user in users})
    if not wanted:
        return set
    values = {"users": wanted, "device": device_id}
    answers = [connection.execute(query, values) for query in (_ELIGIBLE_OWNERS, _ORG_OWNERS)]
    return lambda: {UUID(str(row[0])) for answer in answers for row in answer.fetchall()}


def org_key_owners(connection: Connection, device_id: UUID | str, owners: Iterable[UUID | str]) -> set[UUID]:
    """The organizations among `owners` whose credential key the device holds (`_ORG_OWNERS`, ADR-1892)."""
    wanted = sorted({str(owner) for owner in owners})
    if not wanted:
        return set()
    rows = connection.execute(_ORG_OWNERS, {"users": wanted, "device": device_id}).fetchall()
    return {UUID(str(row[0])) for row in rows}


_OWNERS_OF_DEVICES = (
    "SELECT a.user_id"
    + _RULE
    + " AND a.user_id = ANY(%(users)s::uuid[]) AND d.device_id = ANY(%(devices)s::uuid[])"
    + " UNION SELECT w.org_id"
    + ORG_KEY_HOLDER
    + " AND d.device_id = ANY(%(devices)s::uuid[]) AND w.org_id = ANY(%(users)s::uuid[])"
)
"""The owners among some whose records one of some devices opens: `_ELIGIBLE_OWNERS` and `_ORG_OWNERS` over a set of
devices, in one statement (`eligible_owners_of`)."""


def eligible_owners_of(connection: Connection, devices: Iterable[UUID | str], users: Iterable[UUID | str]) -> set[UUID]:
    """The owners among `users` whose records at least one of `devices` opens - the union of `eligible_owners` over the
    devices, by the same rules (`_RULE`, `ORG_KEY_HOLDER`), in one statement for all of them (rule E-87: the urgency
    figure asks it for the devices of every live main session of an organization, `agent_hub.urgency.rule`)."""
    wanted = sorted({str(user) for user in users})
    on = sorted({str(device) for device in devices})
    if not wanted or not on:
        return set()
    found = connection.execute(_OWNERS_OF_DEVICES, {"users": wanted, "devices": on}).fetchall()
    return {UUID(str(row[0])) for row in found}


_OWNERS_BY_DEVICE = (
    "WITH x AS MATERIALIZED (SELECT d.device_id, d.wg_id, w.org_id"
    " FROM hub.wg_device d"
    " JOIN hub.wg w ON w.id = d.wg_id"
    " JOIN hub.org_member md ON md.org_id = w.org_id AND md.principal_id = d.device_id AND md.removed_seq IS NULL"
    " JOIN hub.device dv ON dv.id = d.device_id AND dv.state = 'active'"
    " JOIN hub.principal p ON p.id = dv.id AND p.disabled_at IS NULL"
    " WHERE d.unassigned_seq IS NULL AND d.device_id = ANY(%(devices)s::uuid[]))"
    " SELECT x.device_id, a.user_id FROM x"
    " JOIN hub.wg_access a ON a.wg_id = x.wg_id AND a.revoked_seq IS NULL AND NOT a.inherited"
    " JOIN hub.org_member mu ON mu.org_id = x.org_id AND mu.principal_id = a.user_id AND mu.removed_seq IS NULL"
    " AND mu.consented"
    " WHERE a.user_id = ANY(%(users)s::uuid[])"
    " UNION SELECT x.device_id, x.org_id FROM x"
    " WHERE x.org_id = ANY(%(users)s::uuid[])"
    " AND EXISTS (SELECT 1 FROM hub.key_wrap k WHERE k.scope = 'cred' AND k.scope_id = x.org_id"
    " AND k.recipient_id = x.device_id AND k.epoch = (SELECT max(e.epoch) FROM hub.scope_epoch e"
    " WHERE e.scope = 'cred' AND e.scope_id = x.org_id))"
)
"""`(device, owner)` for every owner among some whose records one of some devices opens: `_OWNERS_OF_DEVICES` kept
per device, in one statement (`owners_by_device`). The conditions are those of `_RULE` and `ORG_KEY_HOLDER`; their
common part - the asked device's active assignments, its membership, its state and its principal - is read once (`x`,
a materialized CTE) and each rule adds only its own part to it. Written as the two whole rules, the statement joined
seven relations in one arm and five in the other: PostgreSQL searched their join orders on every call, 3.3 to 4.1 ms
of planning for 0.1 ms of execution, once in every `POST /v1/tasks` (`agent_hub.scheduler.reach.lacking`, V7 of the
hub call inventory)."""


def owners_by_device(
    connection: Connection, devices: Iterable[UUID | str], users: Iterable[UUID | str]
) -> dict[str, set[str]]:
    """The owners among `users` whose records each of `devices` opens, by device ID - `eligible_owners` of every device,
    by the same rules (`_RULE`, `ORG_KEY_HOLDER`), in one statement (the placement asks it for every candidate,
    `agent_hub.scheduler.reach`); a device that opens none is left out."""
    wanted = sorted({str(user) for user in users})
    on = sorted({str(device) for device in devices})
    if not wanted or not on:
        return {}
    found: dict[str, set[str]] = {}
    for device, owner in connection.execute(_OWNERS_BY_DEVICE, {"users": wanted, "devices": on}).fetchall():
        found.setdefault(str(device), set()).add(str(owner))
    return found


def is_org(connection: Connection, owner_id: UUID | str) -> bool:
    """The owner is an organization."""
    return connection.execute("SELECT 1 FROM hub.org WHERE id = %s", (owner_id,)).fetchone() is not None


def org_device_ids(connection: Connection, org_id: UUID | str, root_key: bytes, *, share: bool = True) -> set[UUID]:
    """The devices eligible for the org's credential key: exactly the readers of the org's `cred` scope in the hub's
    verified log (`agent_hub.wraps.rules.org_cred_readers`: active devices assigned to a workgroup of it, decertified
    platform devices left out, KM-35); with `share` off the org's row is read without a lock."""
    return {UUID(reader) for reader in org_cred_readers(connection, UUID(str(org_id)), root_key, share=share)}


def holder_ids(connection: Connection, owner_id: UUID | str, root_key: bytes) -> set[UUID]:
    """The devices that hold, or may hold, the credential key of an owner (a user or an organization): for a user also
    every active platform device sharing an organization with the user once the user's `CK` is sealed for the platform
    key (ADR-470), so they get the change notices of the user's records like the eligible devices. An organization's
    key is never sealed for the platform key (ADR-1892): its holders are its devices alone."""
    if is_org(connection, owner_id):
        return org_device_ids(connection, owner_id, root_key)
    return eligible_device_ids(connection, owner_id) | platform_holders(connection, owner_id)


def org_owners_held(
    connection: Connection, device_id: UUID, owners: Iterable[UUID], root_key: bytes
) -> tuple[set[UUID], set[UUID]]:
    """The organizations among `owners`, and those of them whose credential key the device may hold (`org_device_ids`):
    their rows in one statement without a lock - for a read in a repeatable-read snapshot, where a lock fails once an
    append updated the row (`agent_hub.wraps.rules.org_cred_readers`) -, each verified log from the hub's kept ones."""
    rows = logs.org_rows(connection, owners)
    platform = logs.platform_state(connection, root_key) if rows else None
    verified = logs.verified_logs(connection, rows, platform)
    held = set()
    for org in rows:
        log = verified[org.id]
        excluded = frozenset() if platform is None else platform.excluded(log.state)
        if str(device_id) in cred_readers([log.state], str(org.id), excluded):
            held.add(org.id)
    return {org.id for org in rows}, held


def owners_held(connection: Connection, device_id: UUID, owners: Iterable[UUID], root_key: bytes) -> set[UUID]:
    """The owners among `owners` that have the device among their `holder_ids`, whatever their number in at most three
    statements beside the logs (ADR-1191: `GET /v1/device/state` read three per noticed owner). For a read in a
    repeatable-read snapshot: an organization's row is read without a lock (`org_owners_held`)."""
    wanted = set(owners)
    if not wanted:
        return set()
    orgs, held = org_owners_held(connection, device_id, wanted, root_key)
    users = wanted - orgs
    if users:
        held |= users & eligible_users(connection, device_id)
    rest = users - held
    return held | platform_held(connection, device_id, rest) if rest else held


def holds(
    connection: Connection, device_id: UUID | str, owner_id: UUID | str, root_key: bytes, *, share: bool = True
) -> bool:
    """The device may read the records of an owner: eligible for the credential key of a user or an organization, or
    (ADR-470) an active platform device sharing an organization with the user for a user's records, which it opens with
    the user's `CK` sealed for the platform key. An organization's records (its company records and, ADR-1892, its
    subscriptions) only its devices read: no organization's key is sealed for the platform key. Writes keep the
    eligibility rule (`is_eligible`, `writes_for`). With `share` off an organization's row is read without a lock."""
    if is_org(connection, owner_id):
        return UUID(str(device_id)) in org_device_ids(connection, owner_id, root_key, share=share)
    return is_eligible(connection, device_id, owner_id) or readable_for_platform(connection, device_id, owner_id)


def writes_for(
    connection: Connection, device_id: UUID | str, owner_id: UUID | str, root_key: bytes, *, share: bool = True
) -> bool:
    """The device may write a record of the owner: eligible for a user's `CK` (`is_eligible`), or, for an
    organization's subscription (ADR-1892), a device that holds the organization's credential key (`holds`). With
    `share` off an organization's row is read without a lock: only for a check the caller repeats under the
    organization's lock (`PUT /v1/device/credentials/{owner}/{kind}`)."""
    if is_org(connection, owner_id):
        return holds(connection, device_id, owner_id, root_key, share=share)
    return is_eligible(connection, device_id, owner_id)
