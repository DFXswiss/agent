"""The device resolver of the signature gate and the device rights `device:any` / `device` (03-api.md sections 1, 3).

A device signs every request with its Ed25519 identity under the key ID `device.<32 hex>` (the device UUID without
dashes). `resolve_device` finds the `hub.device` row of that ID (registered as `RESOLVERS["device."]`, ADR-027
section 4) and answers

- an unknown device: None (the gate answers `401 key_unknown`);
- a decertified or removed device, a disabled principal and an org device that is no longer an active member of its
  org (removed by a `remove` entry): `401 key_revoked`;
- otherwise the principal (kind `device`, `attributes["state"]` = `active` or `pending_certification`, and
  `attributes["kind"]` the device's kind, `platform` or `org`, read in the same statement) with the
  verifier of its registered signing key.

The gate admits a pending device everywhere a device key is accepted; the routes ask for the right themselves:
`AnyDevice` (`device:any`, only `GET /v1/device/state`) and `ActiveDevice` (`device`, every other device route,
also those of later packages): a pending device gets `403 forbidden` there.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime
from functools import partial
from types import MappingProxyType
from typing import Annotated, Any, cast
from uuid import UUID

from fastapi import Depends

from agent_hub.auth.keys import DEVICE_PREFIX, KeyContext, KeyResolver, Principal, ResolvedKey, ed25519_verifier
from agent_hub.db.pool import single
from agent_hub.device import signals
from agent_hub.errors import HubError
from agent_hub.http import nonces
from agent_hub.http.context import CurrentPrincipal

ACTIVE = "active"
PENDING = "pending_certification"
REVOKED_STATES = frozenset({"decertified", "removed"})


_COLUMNS = (
    "d.state, d.sig_pub, p.disabled_at IS NOT NULL, d.kind,"
    " d.kind = 'org' AND NOT EXISTS (SELECT 1 FROM hub.org_member m WHERE m.org_id = d.owner_org"
    " AND m.principal_id = d.id AND m.removed_seq IS NULL)"
)
_DEVICE = " FROM hub.device d JOIN hub.principal p ON p.id = d.id WHERE d.id = %s"
RESOLVE = f"SELECT {_COLUMNS}{_DEVICE}"
"""The one statement of the key lookup of every device request (`resolve_device`); `d.kind` is read in it for
the device state's section `guest_links` (ML-06), so that section needs no statement of its own."""
RESOLVE_AND_RECORD = (
    f"WITH device (state, sig_pub, disabled, kind, left_org) AS (SELECT {_COLUMNS}{_DEVICE} AND d.sig_pub = %s),"
    f" recorded AS ({nonces.INSERT_FOR_DEVICE}) SELECT device.state, device.sig_pub, device.disabled, device.kind,"
    " device.left_org, EXISTS (SELECT 1 FROM recorded) FROM device"
)
"""`RESOLVE` and the nonce in one statement, for a request whose signature the gate verified with the key it knows
(`_again`); the last column is whether the nonce was new. It answers and records nothing unless the device still has
that key, so only a signature that counts now uses up a nonce, as with the checks one by one."""


def key_id_of(device_id: UUID | str) -> str:
    """The key ID of a device: `device.` and the UUID without dashes."""
    return DEVICE_PREFIX + UUID(str(device_id)).hex


def resolve_device(context: KeyContext, key_id: str) -> ResolvedKey | None:
    """The principal and verifier of a device key (module docstring).

    `RESOLVE` runs on its own (autocommit), without a `BEGIN` and a `COMMIT` around it (ADR-1191): that `COMMIT` ended
    a transaction that only read, and yet every signed device request waited for it. The replay protection never rested
    on it: the nonce is recorded after the signature check in a transaction of its own (`http.nonces.insert_nonce`)."""
    device_id = UUID(hex=key_id[len(DEVICE_PREFIX) :])
    signals.bind(context)
    with single(context.pool) as connection:
        row = connection.execute(RESOLVE, (device_id,)).fetchone()
    return None if row is None else _resolved(key_id, device_id, row)


def _again(
    key_id: str, sig_pub: bytes, context: KeyContext, nonce: str, now: datetime
) -> tuple[ResolvedKey, bool] | None:
    """`ResolvedKey.again` of a device: its row as it is now, so a revoked device is refused at once, and the nonce, in
    one round trip on one connection in place of two (ADR-1191). None, and no nonce recorded, when the device is gone
    or was certified anew with another key than `sig_pub`, with which the gate verified."""
    device_id = UUID(hex=key_id[len(DEVICE_PREFIX) :])
    signals.bind(context)
    with single(context.pool) as connection:
        given = (device_id, sig_pub, *nonces.parameters(key_id, nonce, now))
        row = connection.execute(RESOLVE_AND_RECORD, given).fetchone()
    return None if row is None else (_resolved(key_id, device_id, row[:-1]), row[-1])


def _resolved(key_id: str, device_id: UUID, row: tuple[Any, ...]) -> ResolvedKey:
    """The principal and verifier of the device `row` of `RESOLVE`."""
    state, found, disabled, kind, left_org = row
    sig_pub = bytes(found)
    revoked = state in REVOKED_STATES or disabled or left_org
    principal = Principal(
        kind="device",
        key_id=key_id,
        principal_id=device_id,
        actor_kind="device",
        attributes=MappingProxyType({"state": state, "kind": kind}),
    )
    return ResolvedKey(
        principal=principal,
        verify=ed25519_verifier(sig_pub),
        refusal="key_revoked" if revoked else None,
        again=partial(_again, key_id, sig_pub),
    )


def any_device(principal: CurrentPrincipal) -> Principal:
    """`device:any`: an active or a pending device (the pipeline admits only device keys to device routes)."""
    if principal.kind != "device" or principal.attributes.get("state") not in (ACTIVE, PENDING):
        raise HubError("forbidden")
    return principal


def active_device(principal: CurrentPrincipal) -> Principal:
    """`device`: an active device; a device waiting for its certification is refused (`403 forbidden`)."""
    if principal.kind != "device" or principal.attributes.get("state") != ACTIVE:
        raise HubError("forbidden")
    return principal


def device_id(principal: Principal) -> UUID:
    """The device ID of a device principal (`active_device`/`any_device` passed)."""
    return cast(UUID, principal.principal_id)


async def admits_any(principal: CurrentPrincipal) -> Principal:
    """`any_device` as the dependency of a route, on the event loop: it reads memory only, and FastAPI hands a
    dependency that is no coroutine to a worker thread (ADR-1191)."""
    return any_device(principal)


async def admits_active(principal: CurrentPrincipal) -> Principal:
    """`active_device` as the dependency of a route, as `admits_any`."""
    return active_device(principal)


AnyDevice = Annotated[Principal, Depends(admits_any)]
ActiveDevice = Annotated[Principal, Depends(admits_active)]

RESOLVERS: Mapping[str, KeyResolver] = {DEVICE_PREFIX: resolve_device}
