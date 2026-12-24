"""Storing and listing key wraps (04-crypto.md sections 4.2 and 6.3, 03-api.md section 4.3).

`store_wraps` applies W3 to every wrap with the hub's own verified log state: for an `org`/`wg` scope the log of the
scope's org (`agent_hub.log.wraps.check_wrap`), for the `cred` scope of a user the logs of every org in which that
user or the wrapper is an active member and the user's current CK epoch (`check_cred_wrap`), for the `cred` scope of
an organization (its company credentials, KM-35) the log of that org and its current `cred` epoch; the wrapper must
be an active principal and the decertified platform devices are no recipients. A request is all or nothing: one wrap
that violates W1/W2 refuses the whole request (`400 wrap_unauthorized`). A wrap for a slot that already holds a wrap
is ignored (wraps are insert-only, 02-data-model.md section 2.2) and counted in `ignored`.

`wraps_for` lists the wraps stored for one recipient (`GET /v1/wraps`, `GET /v1/device/wraps`).
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any, cast
from uuid import UUID

import psycopg

from agent_hub.crypto.encoding import b64u_decode, b64u_encode, format_time, require_keys
from agent_hub.crypto.errors import CryptoError, fail
from agent_hub.crypto.ids import is_uuid7
from agent_hub.errors import HubError
from agent_hub.log.platform import PlatformState
from agent_hub.log.state import DEVICE, ORG, WG
from agent_hub.log.verify import VerifiedLog
from agent_hub.log.wraps import CRED, WRAP_KEYS, WrapSlot, check_cred_wrap, check_wrap, cred_readers
from agent_hub.orgs import logs
from agent_hub.support import store as support

Connection = psycopg.Connection[Any]


@dataclass(frozen=True)
class Stored:
    """The outcome of `store_wraps`: counts and the recipients of the newly stored wraps."""

    stored: int
    ignored: int
    recipients: frozenset[str]


def scope_org(connection: Connection, scope: str, scope_id: str) -> UUID | None:
    """The org of an `org`/`wg` scope, None if unknown."""
    if scope == ORG:
        row = connection.execute("SELECT id FROM hub.org WHERE id = %s", (scope_id,)).fetchone()
    else:
        row = connection.execute("SELECT org_id FROM hub.wg WHERE id = %s", (scope_id,)).fetchone()
    return None if row is None else UUID(str(row[0]))


def cred_epoch(connection: Connection, owner: str) -> int | None:
    """The current CK epoch of a user, None before the first one."""
    row = connection.execute(
        "SELECT max(epoch) FROM hub.scope_epoch WHERE scope = 'cred' AND scope_id = %s", (owner,)
    ).fetchone()
    return None if row is None or row[0] is None else int(row[0])


class _Logs:
    """Verified logs loaded once per request; an org's row is read `FOR SHARE` (a writer of data that depends on the
    log waits for a running append), or with `share` off without a lock: for a check that is repeated under a lock, or
    for a read in a `REPEATABLE READ` snapshot that writes nothing (a lock there fails once an append updated the row
    after the snapshot began)."""

    def __init__(
        self, connection: Connection, root_key: bytes, known: Mapping[UUID, VerifiedLog], *, share: bool = True
    ) -> None:
        self.connection = connection
        self.platform: PlatformState | None = logs.platform_state(connection, root_key)
        self._logs: dict[UUID, VerifiedLog] = dict(known)
        self._share = share

    def of(self, org_id: UUID) -> VerifiedLog:
        found = self._logs.get(org_id)
        if found is None:
            org = cast(logs.OrgRow, logs.org_row(self.connection, org_id, share=self._share))
            found = logs.verified_log(self.connection, org, self.platform)
            self._logs[org_id] = found
        return found

    def excluded(self, log: VerifiedLog) -> frozenset[str]:
        return frozenset() if self.platform is None else self.platform.excluded(log.state)

    def of_members(self, *principals: str) -> list[VerifiedLog]:
        ids = sorted({org.id for principal in principals for org in logs.member_orgs(self.connection, principal)})
        return [self.of(org_id) for org_id in ids]


def _scope_fields(wrap: object) -> tuple[str, str]:
    data = require_keys(wrap, WRAP_KEYS)
    scope, scope_id = data["scope"], data["scope_id"]
    if scope not in (ORG, WG, CRED) or not is_uuid7(scope_id):
        fail("header_invalid")
    return str(scope), str(scope_id)


def check_one(connection: Connection, loaded: _Logs, wrap: object, wrapper: str) -> WrapSlot:
    """W3 for one wrap (refusals as `CryptoError`)."""
    scope, scope_id = _scope_fields(wrap)
    if scope == CRED:
        epoch = cred_epoch(connection, scope_id)
        if epoch is None:
            fail("wrap_unauthorized")
        owner_org = scope_org(connection, ORG, scope_id)
        org_logs = [loaded.of(owner_org)] if owner_org is not None else loaded.of_members(scope_id, wrapper)
        excluded = frozenset().union(*(loaded.excluded(log) for log in org_logs))
        return check_cred_wrap(wrap, wrapper, org_logs, epoch, excluded, require_active=True)
    org_id = scope_org(connection, scope, scope_id)
    if org_id is None:
        fail("wrap_unauthorized")
    log = loaded.of(org_id)
    roster = support.roster(loaded.platform)  # support persons of a released workgroup (ADR-096)
    return check_wrap(wrap, wrapper, log, loaded.excluded(log), require_active=True, roster=roster)


def org_cred_readers(
    connection: Connection, org_id: UUID, root_key: bytes, *, admins: bool = False, share: bool = True
) -> frozenset[str]:
    """The readers of the org's own `cred` scope in the hub's verified log: its active devices assigned to a
    workgroup of it, decertified platform devices left out (KM-35), and - with `admins` (ADR-1892) - also its active
    admins and their agents that are not revoked; without `admins` the devices alone. The switch `org_subscriptions`
    is not read here: like the wraps of admins (`store_wraps`), the readers are the same whatever the switch. With
    `share` off the org's row is read without a lock (`_Logs`): only for a check repeated under the org's lock, or for
    a read in a `REPEATABLE READ` snapshot that writes nothing (`orgowned.rotation_due`)."""
    devices, persons = org_cred_reader_sets(connection, org_id, root_key, share=share)
    return devices | persons if admins else devices


def org_cred_reader_sets(
    connection: Connection, org_id: UUID, root_key: bytes, *, share: bool = True
) -> tuple[frozenset[str], frozenset[str]]:
    """The readers of `org_cred_readers` from one read of the verified log, split: `(devices, persons)` - the org's
    reader devices, and its active admins and their agents that are not revoked (ADR-1892); `share` as there."""
    loaded = _Logs(connection, root_key, {}, share=share)
    log = loaded.of(org_id)
    readers = cred_readers([log.state], str(org_id), loaded.excluded(log))
    devices = frozenset(reader for reader in readers if _is_device(log, reader))
    return devices, readers - devices


def _is_device(log: VerifiedLog, principal: str) -> bool:
    found = log.state.principals.get(principal)
    return found is not None and found.kind == DEVICE


def store_wraps(
    connection: Connection,
    wraps: Sequence[object],
    *,
    wrapper: str,
    now: datetime,
    root_key: bytes,
    known: Mapping[UUID, VerifiedLog] | None = None,
) -> Stored:
    """Check every wrap (W3) and store the new ones; refusals as `HubError`. `known` maps an org to its verified log
    appended in the same transaction (used instead of the stored log, which is not cached before the commit). A wrap of
    an org's `cred` scope for an active admin or an admin's agent is stored like one for a device (KM-35 as amended by
    ADR-1892), whatever the switch `org_subscriptions`: `ignored` counts only wraps that exist already, so a runner that
    takes it for done never misses a wrap the hub dropped."""
    loaded = _Logs(connection, root_key, known or {})
    try:
        slots = [check_one(connection, loaded, wrap, wrapper) for wrap in wraps]
    except CryptoError as error:
        code = error.code
        raise HubError(code if code in ("header_invalid", "signature_invalid") else "wrap_unauthorized") from None
    stored, recipients = 0, set()
    for slot, wrap in zip(slots, wraps, strict=True):
        data = cast(dict[str, Any], wrap)
        inserted = connection.execute(
            "INSERT INTO hub.key_wrap (scope, scope_id, epoch, recipient_id, wrap, wrapped_by, sig, created_at)"
            " VALUES (%s, %s, %s, %s, %s, %s, %s, %s) ON CONFLICT DO NOTHING RETURNING 1",
            (
                slot.scope,
                slot.scope_id,
                slot.epoch,
                slot.recipient,
                b64u_decode(data["wrap"]),
                wrapper,
                b64u_decode(data["sig"]),
                now,
            ),
        ).fetchone()
        if inserted is not None:
            stored += 1
            recipients.add(slot.recipient)
    return Stored(stored=stored, ignored=len(wraps) - stored, recipients=frozenset(recipients))


def wraps_for(
    connection: Connection,
    recipient: UUID | str,
    *,
    scope: str | None = None,
    scope_id: str | None = None,
    epoch: int | None = None,
) -> list[dict[str, Any]]:
    """The stored wraps of a recipient (optionally of one scope / scope ID / epoch), ordered by slot."""
    rows = connection.execute(
        "SELECT scope, scope_id, epoch, recipient_id, wrap, sig, wrapped_by, created_at FROM hub.key_wrap"
        " WHERE recipient_id = %s AND (%s::text IS NULL OR scope = %s) AND (%s::uuid IS NULL OR scope_id = %s)"
        " AND (%s::integer IS NULL OR epoch = %s) ORDER BY scope, scope_id, epoch",
        (recipient, scope, scope, scope_id, scope_id, epoch, epoch),
    )
    return [
        {
            "scope": row[0],
            "scope_id": str(row[1]),
            "epoch": row[2],
            "recipient_id": str(row[3]),
            "wrap": b64u_encode(bytes(row[4])),
            "sig": b64u_encode(bytes(row[5])),
            "wrapped_by": str(row[6]),
            "created_at": format_time(row[7]),
        }
        for row in rows
    ]
