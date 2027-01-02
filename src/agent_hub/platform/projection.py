"""Projections of the platform log (02-data-model.md sections 1.3, 2.1 and 2.2).

`project(connection, entries, at)` updates the hub tables for entries of the platform log that were received together
(`at` = their receive time), in the transaction that appends them. The same function replays the log in
`projections.rebuild`, so incremental state and rebuilt state agree. What one entry does:

- `device_invite`, `user_invite`: an `invite` row (scope `platform`, kind `device`/`user`, `created_by` NULL for the
  operator) with the entry's `pk_inv` (ADR-043: `register/finish` checks `inv_sig` under it);
- `device_certify`: `principal` and `device` row of kind `platform` in state `active` with `certified_seq` and the
  certified keys (a new row also takes version, OS, architecture and capacity of the entry, the capacity without the
  two former counters of its signed form, contracts/changes/VM-SLOTS.md; an existing row keeps the values its
  heartbeats report), the enrollment's `certified_at`, the device invitation's `used_at`/`used_by`;
- `device_decertify`: device state `decertified` (the gate refuses the device with `key_revoked`, HUB-08);
- a retired device (`retired_at`, ADR-1006, `agent_hub.platform.retire`) is left as it is by both: a later
  `device_certify` or `device_decertify` of it, appended or replayed, never changes its row (it stays `removed`);
- `role_grant` / `role_revoke`: `platform_role` (`granted_seq`, `revoked_seq`);
- `org_platform_access`: `org.platform_access_grant` and `org.platform_access` (a private org keeps `true`, ADR-026);
- `platform_policy` (ADR-079): `platform_policy`; the switch `open_platform_access` derives `org.platform_access` of
  every org again (`private OR COALESCE(platform_access_grant, on)`: an explicit `org_platform_access` wins);
- `org_operator_subscriptions`: nothing (the runner and the clients read it from the verified platform log, ADR-079);
- `root`, `user_certify`, `user_decertify`: nothing (the certifications of users are read from the verified platform
  log, ADR-060).

The entries are not projected one after the other: each table is written once with what they leave behind together, in a
number of statements that does not grow with their number (ADR-1191). Of several entries about the same device, role,
organization or switch the last one counts, as if each had been written on top of the one before it.

`mark_rotation_pending` is an effect of a new decertification, not a projection (rebuild leaves `rotation_pending`
alone): every org in which the device is assigned to a workgroup or a member gets the scopes the device could read
(`wg` per assigned workgroup and the `org` scope) in `org.rotation_pending`; the next admin browser unassigns the device
and rotates them (04-crypto.md section 4.7). `mark_lost_access` is the same effect of an entry that takes platform
access from orgs (ADR-471): their platform devices that joined by themselves are excluded from then on.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from datetime import datetime
from typing import Any, cast

import psycopg
from psycopg.types.json import Jsonb

from agent_hub.crypto.encoding import b64u_decode
from agent_hub.db.arrays import uuid_array
from agent_hub.device.enroll import FORMER_COUNTERS
from agent_hub.log.platform import PlatformState
from agent_hub.log.rotation import as_json
from agent_hub.log.state import ORG, WG, Scope
from agent_hub.platformjoin.sql import self_joined

Connection = psycopg.Connection[Any]
Body = dict[str, object]
Entry = tuple[int, Body]
"""An entry of the log: its `seq` and its body."""
OPEN_ACCESS = "open_platform_access"


def _of(entries: Sequence[Entry], *types: str) -> list[Entry]:
    return [entry for entry in entries if entry[1]["type"] in types]


def _invites(connection: Connection, entries: Sequence[Entry], at: datetime) -> None:
    bodies = [body for _seq, body in _of(entries, "device_invite", "user_invite")]
    if not bodies:
        return
    connection.execute(
        "INSERT INTO hub.invite (id, scope, kind, created_by, created_at, expires_at, pk_inv)"
        " SELECT k.id, 'platform', k.kind, NULL, %s, k.expires::timestamptz, k.pk_inv"
        " FROM unnest(%b::text[], %b::text[], %b::text[], %b::bytea[]) AS k(id, kind, expires, pk_inv)"
        " ON CONFLICT (id) DO NOTHING",
        (
            at,
            [body["invite_id"] for body in bodies],
            ["device" if body["type"] == "device_invite" else "user" for body in bodies],
            [body["expires"] for body in bodies],
            [b64u_decode(cast(str, body["pk_inv"]), 32) for body in bodies],
        ),
    )


_CERTIFIED = (
    "INSERT INTO hub.device (id, kind, kem_pub, sig_pub, owner_org, state, enrolled_at, certified_seq,"
    " agent_version, os, arch, capacity, updated_at)"
    " SELECT k.id, 'platform', k.kem, k.sig, NULL, k.state, %s, k.seq, k.version, k.os, k.arch, k.capacity, %s"
    " FROM unnest(%s::uuid[], %b::bytea[], %b::bytea[], %b::text[], %b::integer[], %b::text[], %b::text[],"
    " %b::text[], %b::jsonb[]) AS k(id, kem, sig, state, seq, version, os, arch, capacity)"
    " ON CONFLICT (id) DO UPDATE SET kem_pub = EXCLUDED.kem_pub, sig_pub = EXCLUDED.sig_pub, state = EXCLUDED.state,"
    " certified_seq = EXCLUDED.certified_seq, updated_at = GREATEST(hub.device.updated_at, EXCLUDED.updated_at)"
    " WHERE hub.device.kind = 'platform' AND hub.device.retired_at IS NULL"
)
"""The devices the entries certify: the keys and the `seq` of each one's last certification and the state its last entry
leaves; a new row describes the device as its first certification does."""


def _devices(connection: Connection, entries: Sequence[Entry], at: datetime) -> None:
    first: dict[str, Body] = {}
    last: dict[str, Entry] = {}
    state: dict[str, str] = {}
    for seq, body in _of(entries, "device_certify", "device_decertify"):
        device = cast(str, body["device"])
        if body["type"] == "device_certify":
            first.setdefault(device, body)
            last[device] = (seq, body)
            state[device] = "active"
        else:
            state[device] = "decertified"
    if last:
        devices = sorted(last)
        ids = uuid_array(devices)
        pubs = [cast(dict[str, str], last[device][1]["pub"]) for device in devices]
        new = [first[device] for device in devices]
        connection.execute(
            "INSERT INTO hub.principal (id, kind, created_at) SELECT id, 'device', %s FROM unnest(%s::uuid[]) AS k(id)"
            " ON CONFLICT (id) DO NOTHING",
            (at, ids),
        )
        connection.execute(
            _CERTIFIED,
            (
                at,
                at,
                ids,
                [b64u_decode(pub["kem"], 32) for pub in pubs],
                [b64u_decode(pub["sig"], 32) for pub in pubs],
                [state[device] for device in devices],
                [last[device][0] for device in devices],
                [body["agent_version"] for body in new],
                [body["os"] for body in new],
                [body["arch"] for body in new],
                [Jsonb(_capacity(body)) for body in new],
            ),
        )
        _used(connection, [body for _seq, body in _of(entries, "device_certify")], at)
    ended = sorted(device for device in state if device not in last)
    if ended:
        connection.execute(
            "UPDATE hub.device SET state = 'decertified', updated_at = GREATEST(updated_at, %s)"
            " WHERE id = ANY(%s::uuid[]) AND kind = 'platform' AND retired_at IS NULL",
            (at, uuid_array(ended)),
        )


def _capacity(body: Body) -> dict[str, int]:
    signed = cast(dict[str, int], body["capacity"])
    return {name: value for name, value in signed.items() if name not in FORMER_COUNTERS}


def _used(connection: Connection, certified: Sequence[Body], at: datetime) -> None:
    """The enrollments and the invitations of the certifications; an invitation certifies one device once."""
    pairs = ([body["invite_id"] for body in certified], uuid_array(cast(str, body["device"]) for body in certified))
    connection.execute(
        "UPDATE hub.device_enrollment e SET certified_at = %s"
        " FROM unnest(%b::text[], %s::uuid[]) AS k(invite, device)"
        " WHERE e.invite_id = k.invite AND e.device_id = k.device",
        (at, *pairs),
    )
    connection.execute(
        "UPDATE hub.invite i SET used_at = COALESCE(i.used_at, %s), used_by = COALESCE(i.used_by, k.device)"
        " FROM unnest(%b::text[], %s::uuid[]) AS k(invite, device) WHERE i.id = k.invite AND i.scope = 'platform'",
        (at, *pairs),
    )


def _roles(connection: Connection, entries: Sequence[Entry]) -> None:
    granted: dict[tuple[str, str], int] = {}
    revoked: dict[tuple[str, str], int | None] = {}
    for seq, body in _of(entries, "role_grant", "role_revoke"):
        key = (cast(str, body["subject"]), cast(str, body["role"]))
        if body["type"] == "role_grant":
            granted[key], revoked[key] = seq, None
        else:
            revoked[key] = seq
    if granted:
        keys = sorted(granted)
        connection.execute(
            "INSERT INTO hub.platform_role (user_id, role, granted_seq, revoked_seq)"
            " SELECT * FROM unnest(%s::uuid[], %b::text[], %b::integer[], %b::integer[])"
            " ON CONFLICT (user_id, role) DO UPDATE SET granted_seq = EXCLUDED.granted_seq,"
            " revoked_seq = EXCLUDED.revoked_seq",
            (
                uuid_array(user for user, _role in keys),
                [role for _user, role in keys],
                [granted[key] for key in keys],
                [revoked[key] for key in keys],
            ),
        )
    ended = sorted(key for key in revoked if key not in granted)
    if ended:
        connection.execute(
            "UPDATE hub.platform_role r SET revoked_seq = k.seq"
            " FROM unnest(%s::uuid[], %b::text[], %b::integer[]) AS k(user_id, role, seq)"
            " WHERE r.user_id = k.user_id AND r.role = k.role",
            (
                uuid_array(user for user, _role in ended),
                [role for _user, role in ended],
                [revoked[key] for key in ended],
            ),
        )


def _access(connection: Connection, entries: Sequence[Entry]) -> None:
    granted = {
        cast(str, body["org"]): cast(bool, body["granted"]) for _seq, body in _of(entries, "org_platform_access")
    }
    if granted:
        orgs = sorted(granted)
        connection.execute(
            "UPDATE hub.org o SET platform_access_grant = k.granted, platform_access = (o.private OR k.granted)"
            " FROM unnest(%s::uuid[], %b::boolean[]) AS k(id, granted) WHERE o.id = k.id",
            (uuid_array(orgs), [granted[org] for org in orgs]),
        )
    policies = {cast(str, body["name"]): (cast(bool, body["on"]), seq) for seq, body in _of(entries, "platform_policy")}
    if policies:
        names = sorted(policies)
        connection.execute(
            'INSERT INTO hub.platform_policy (name, "on", seq)'
            " SELECT * FROM unnest(%b::text[], %b::boolean[], %b::integer[])"
            ' ON CONFLICT (name) DO UPDATE SET "on" = EXCLUDED."on", seq = EXCLUDED.seq',
            (names, [policies[name][0] for name in names], [policies[name][1] for name in names]),
        )
    if OPEN_ACCESS in policies:
        opened = policies[OPEN_ACCESS][0]
        connection.execute(
            "UPDATE hub.org SET platform_access = (private OR COALESCE(platform_access_grant, %s))"
            " WHERE platform_access IS DISTINCT FROM (private OR COALESCE(platform_access_grant, %s))",
            (opened, opened),
        )


def project(connection: Connection, entries: Sequence[Entry], at: datetime) -> None:
    """Project verified entries that were received together at `at` and follow each other in the log (module
    docstring). The invitations come first: a certification uses one of the same batch."""
    _invites(connection, entries, at)
    _devices(connection, entries, at)
    _roles(connection, entries)
    _access(connection, entries)


Affected = dict[str, set[Scope]]
"""Per org (text ID) scopes a platform device can read."""


def affected_scopes(connection: Connection, devices: Iterable[str]) -> dict[str, Affected]:
    """Per platform device and org the scopes the device can read: its assigned workgroups and the org scope."""
    ids = uuid_array(sorted(set(devices)))
    found: dict[str, Affected] = {}
    assigned = connection.execute(
        "SELECT wg_device.device_id, wg.org_id, wg_device.wg_id FROM hub.wg_device"
        " JOIN hub.wg ON wg.id = wg_device.wg_id"
        " WHERE wg_device.device_id = ANY(%s::uuid[]) AND wg_device.unassigned_seq IS NULL",
        (ids,),
    )
    for device, org, wg in assigned:
        scopes = found.setdefault(str(device), {}).setdefault(str(org), set())
        scopes.update({(WG, str(wg)), (ORG, str(org))})
    member = connection.execute(
        "SELECT principal_id, org_id FROM hub.org_member"
        " WHERE principal_id = ANY(%s::uuid[]) AND kind = 'device' AND removed_seq IS NULL",
        (ids,),
    )
    for device, org in member:
        found.setdefault(str(device), {}).setdefault(str(org), set()).add((ORG, str(org)))
    return found


def _owe(connection: Connection, affected: Affected) -> None:
    """Add the scopes to `rotation_pending` of the orgs that exist, their rows locked in the order of their IDs."""
    if not affected:
        return
    rows = connection.execute(
        "SELECT id, rotation_pending FROM hub.org WHERE id = ANY(%s::uuid[]) ORDER BY id FOR UPDATE",
        (uuid_array(sorted(affected)),),
    ).fetchall()
    merged: dict[str, Jsonb] = {}
    for org, pending in rows:
        current = {(str(item["scope"]), str(item["scope_id"])) for item in pending}
        if not affected[str(org)] <= current:
            merged[str(org)] = Jsonb(as_json(frozenset(current | affected[str(org)])))
    if merged:
        connection.execute(
            "UPDATE hub.org o SET rotation_pending = k.pending FROM unnest(%s::uuid[], %b::jsonb[]) AS k(id, pending)"
            " WHERE o.id = k.id",
            (uuid_array(merged), list(merged.values())),
        )


def mark_rotation_pending(connection: Connection, devices: Iterable[str]) -> list[str]:
    """Add the scopes of decertified devices to `rotation_pending` of every affected org; the org IDs."""
    affected: Affected = {}
    for orgs in affected_scopes(connection, devices).values():
        for org, scopes in orgs.items():
            affected.setdefault(org, set()).update(scopes)
    _owe(connection, affected)
    return sorted(affected)


def without_access(before: PlatformState | None, bodies: Iterable[Body]) -> tuple[set[str], bool]:
    """The orgs that had no platform access after one of the entries `org_platform_access` and `platform_policy` of a
    batch, on top of the state `before` it: those its own entries name, and whether the orgs without an entry of their
    own were among them (the switch `open_platform_access` was off). An org that has access again at the end of the
    batch is named as well, as if the entries had been appended one by one. Whether an org is private is not known
    here: a private one always has access."""
    grants: dict[str, bool] = {}
    opened = before is not None and before.policy(OPEN_ACCESS)
    named: set[str] = set()
    others = judged = False
    for body in bodies:
        if body["type"] == "org_platform_access":
            org = cast(str, body["org"])
            earlier = grants.get(org, None if before is None else before.org_access.get(org))
            # without an entry of its own it followed the switch: `others` says whether that was off at an entry before
            if judged and (others if earlier is None else not earlier):
                named.add(org)
            grants[org] = cast(bool, body["granted"])
            if not grants[org]:
                named.add(org)
        elif body["type"] == "platform_policy":
            opened = cast(bool, body["on"]) if body["name"] == OPEN_ACCESS else opened
        else:
            continue
        judged = True
        others = others or not opened
    return named, others


def mark_lost_access(connection: Connection, before: PlatformState | None, bodies: Sequence[Body]) -> list[str]:
    """ADR-471: an org without platform access (after an `org_platform_access` `granted: false` or the switch
    `open_platform_access` turned off) owes the rotation of what a platform device that joined it by itself could read:
    every verifier excludes such a device from then on (`PlatformState.excluded`), and the next admin client unassigns
    it like a decertified device; once the org has platform access again, the device joins it again by itself. Judged
    after every entry of the projected batch `bodies`, on top of the state `before` it (`without_access`), in one pass.
    Nothing without an entry that decides about platform access. The org IDs."""
    if not any(body["type"] in ("org_platform_access", "platform_policy") for body in bodies):
        return []
    named, others = without_access(before, bodies)
    rows = connection.execute(
        "SELECT o.org_id, o.device_id FROM hub.org_device o JOIN hub.org g ON g.id = o.org_id"
        " WHERE o.unassigned_seq IS NULL AND NOT g.private"
        " AND (NOT g.platform_access OR g.id = ANY(%s::uuid[]) OR (%s AND g.platform_access_grant IS NULL))"
        f" AND {self_joined('o.org_id', 'o.device_id')} ORDER BY o.org_id, o.device_id",
        (uuid_array(sorted(named)), others),
    ).fetchall()
    if not rows:
        return []
    readable = affected_scopes(connection, (str(device) for _org, device in rows))
    affected: Affected = {}
    for org, device in rows:
        affected.setdefault(str(org), set()).update(readable.get(str(device), {}).get(str(org), set()))
    _owe(connection, affected)
    return sorted(affected)
