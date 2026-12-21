"""The platform key at the hub (ADR-470, 04-crypto.md section 4.15, 03-api.md section 4.16).

The hub keeps the root-signed certificates of the epochs, the wraps of each epoch for the platform devices and the
users' credential keys sealed for the platform key. It never holds a key: it checks signatures with public keys and the
rules below; the recipients check everything again with the platform log they verified themselves.

**Platform devices** here are the rows `hub.device` of kind `platform` in state `active` whose principal is not
disabled: the hub moves a device to `decertified` in the same transaction as the root-signed `device_decertify`
(`agent_hub.platform.log`). Devices of an organization are never recipients and never wrappers.

Root (`POST /v1/platform/key`, `put_root`):

- a certificate verifies under the configured root key and names an epoch above every stored one (or repeats a stored
  epoch with the same bytes: idempotent) and a `seq` not beyond the stored platform-log head (`params_invalid`
  otherwise). Epochs may leave gaps: the operator derives the epoch from the device decertifications of the log;
- every wrap names a stored epoch and a platform device and is signed by the root (`wrapped_by` empty).

A device (`POST /v1/device/platform-key/wraps`, `put_device`) and `GET /v1/device/platform-key` (`device_view`) are
answered only for a validly certified platform device: `agent_hub.platformjoin.store.certified_seq` (ADR-471), which
checks the device's certification against the verified platform log; everything else is `403 forbidden` or
`404 not_found`. For a wrap:

- `key_wraps`: the device holds the epoch (a wrap of it for the device is stored), the recipient is another platform
  device, the signature verifies under the sending device's key;
- `cred_wraps`: the user exists and `cred_epoch` is not beyond the user's current `CK` epoch, `platform_epoch` is
  stored, the signature verifies under the sending device's key. Who holds `CK` is not visible to the hub; the
  recipients accept such a wrap only from a platform device their platform log certifies (ADR-470 section 3). The
  owner may also be an organization (ADR-1892, its subscriptions): then only a platform device that is an active
  member of it seals its key, and only such a device is handed the seal (`_cred_page`) - never every platform device.

A request is all or nothing (`400 wrap_unauthorized` for a rule, `401 signature_invalid` for a signature); a slot that
holds a wrap already is ignored and counted in `ignored` - except a credential key whose stored wrapper is no active
platform device any more (decertified): the new wrap replaces it, so such a row never blocks the slot.

`device_view` answers `GET /v1/device/platform-key`: the certificates, the device's own wraps, the platform devices
without a wrap of the newest epoch (`missing`, which the device may wrap for) and one page of the credential wraps of
the epochs the device holds, ordered by `(user_id, cred_epoch, platform_epoch)` after `after`.

`readable_for_platform` and `platform_holders` serve the credential routes (`agent_hub.credentials.eligibility`): an
active platform device reads the records of every user it shares an organization with (whether or not the user
consented there), and gets their change notices once the user's `CK` is sealed for the platform key.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime
from typing import Any, cast
from uuid import UUID

import psycopg

from agent_hub.audit import recorder
from agent_hub.audit.chain import AuditRow, append_audit
from agent_hub.crypto import platformkey as crypto
from agent_hub.crypto.encoding import b64u_decode, b64u_encode
from agent_hub.crypto.errors import CryptoError
from agent_hub.errors import HubError
from agent_hub.platform import log as platform_log
from agent_hub.platformjoin.store import certified_seq

Connection = psycopg.Connection[Any]
CredSlot = tuple[UUID, int, int]
PAGE = 500
NIL = "00000000-0000-0000-0000-000000000000"

_PLATFORM_DEVICES = (
    "SELECT d.id, d.kem_pub, d.sig_pub FROM hub.device d JOIN hub.principal p ON p.id = d.id"
    " WHERE d.kind = 'platform' AND d.state = 'active' AND p.disabled_at IS NULL"
)


def platform_devices(connection: Connection) -> dict[UUID, tuple[bytes, bytes]]:
    """`device -> (kem_pub, sig_pub)` of every active platform device."""
    return {UUID(str(row[0])): (bytes(row[1]), bytes(row[2])) for row in connection.execute(_PLATFORM_DEVICES)}


def certificates(connection: Connection) -> list[dict[str, object]]:
    """Every stored certificate, oldest epoch first (the API form)."""
    rows = connection.execute("SELECT epoch, kem, seq, sig FROM hub.platform_key ORDER BY epoch").fetchall()
    return [
        {
            "cert": {"epoch": int(epoch), "kem": b64u_encode(bytes(kem)), "seq": int(seq), "v": crypto.VERSION},
            "sig": b64u_encode(bytes(sig)),
        }
        for epoch, kem, seq, sig in rows
    ]


def _epochs(connection: Connection) -> set[int]:
    return {int(row[0]) for row in connection.execute("SELECT epoch FROM hub.platform_key")}


def _store_certificate(connection: Connection, root: bytes, certificate: dict[str, Any], now: datetime) -> bool:
    try:
        body = crypto.verify_certificate(root, certificate)
    except CryptoError as error:
        raise HubError(error.code) from None
    epoch, seq = cast(int, body["epoch"]), cast(int, body["seq"])
    kem, sig = b64u_decode(body["kem"], 32), b64u_decode(certificate["sig"], 64)
    found = connection.execute("SELECT kem, seq, sig FROM hub.platform_key WHERE epoch = %s", (epoch,)).fetchone()
    if found is not None:
        if (bytes(found[0]), int(found[1]), bytes(found[2])) != (kem, seq, sig):
            raise HubError("params_invalid")
        return False
    head = platform_log.stored_head(connection)
    if epoch <= max(_epochs(connection), default=0) or head is None or seq > head.seq:
        raise HubError("params_invalid")
    connection.execute(
        "INSERT INTO hub.platform_key (epoch, kem, seq, sig, created_at) VALUES (%s, %s, %s, %s, %s)",
        (epoch, kem, seq, sig, now),
    )
    return True


def _check_key_wrap(
    item: dict[str, Any], signer: bytes, epochs: set[int], devices: dict[UUID, tuple[bytes, bytes]]
) -> tuple[int, UUID]:
    epoch, device = int(item["epoch"]), UUID(str(item["device_id"]))
    if epoch not in epochs or device not in devices:
        raise HubError("wrap_unauthorized")
    try:
        crypto.verify_platform_wrap(
            signer, epoch=epoch, recipient=str(device), wrap=str(item["wrap"]), signature=str(item["sig"])
        )
    except CryptoError as error:
        raise HubError(error.code) from None
    return epoch, device


def _insert_key_wrap(connection: Connection, item: dict[str, Any], *, wrapped_by: UUID | None, now: datetime) -> bool:
    cur = connection.execute(
        "INSERT INTO hub.platform_key_wrap (epoch, device_id, wrap, wrapped_by, sig, created_at)"
        " VALUES (%s, %s, %s, %s, %s, %s) ON CONFLICT (epoch, device_id) DO NOTHING",
        (item["epoch"], item["device_id"], b64u_decode(item["wrap"]), wrapped_by, b64u_decode(item["sig"], 64), now),
    )
    return cur.rowcount == 1


def put_root(
    connection: Connection,
    *,
    root: bytes,
    certificate: dict[str, Any] | None,
    wraps: Sequence[dict[str, Any]],
    now: datetime,
) -> dict[str, int]:
    """`POST /v1/platform/key` (module docstring)."""
    created = certificate is not None and _store_certificate(connection, root, certificate, now)
    epochs, devices = _epochs(connection), platform_devices(connection)
    for item in wraps:
        _check_key_wrap(item, root, epochs, devices)
    stored = sum(_insert_key_wrap(connection, item, wrapped_by=None, now=now) for item in wraps)
    if created or stored:
        made = [int(cast(dict[str, Any], certificate)["cert"]["epoch"])] if created else []
        detail = {"epoch": max(made + [int(item["epoch"]) for item in wraps]), "wraps": stored}
        append_audit(
            connection, AuditRow(at=now, actor_kind="operator", action="platform_key.put", result="ok", detail=detail)
        )
    else:
        recorder.unchanged()
    return {"stored": stored, "ignored": len(wraps) - stored}


def _held(connection: Connection, device: UUID) -> set[int]:
    rows = connection.execute("SELECT epoch FROM hub.platform_key_wrap WHERE device_id = %s", (device,))
    return {int(row[0]) for row in rows}


_MEMBER = (
    "EXISTS (SELECT 1 FROM hub.org_member m WHERE m.org_id = {owner} AND m.principal_id = %(device)s::uuid"
    " AND m.removed_seq IS NULL)"
)
"""The platform device is an active member of the organization `{owner}`: the one condition under which it seals an
organization's credential key for the platform key or is handed such a seal (ADR-1892)."""


def _check_cred_wrap(
    connection: Connection, item: dict[str, Any], signer: bytes, epochs: set[int], device: UUID
) -> CredSlot:
    user, cred_epoch, platform_epoch = UUID(str(item["user_id"])), int(item["cred_epoch"]), int(item["platform_epoch"])
    # the owner is a user or (ADR-1892) an organization the sending platform device is a member of: the newest epoch
    # of its `cred` scope
    current = connection.execute(
        "SELECT max(e.epoch) FROM hub.scope_epoch e WHERE e.scope = 'cred' AND e.scope_id = %(owner)s"
        " AND (EXISTS (SELECT 1 FROM hub.user_identity u WHERE u.user_id = %(owner)s) OR "
        + _MEMBER.format(owner="%(owner)s")
        + ")",
        {"owner": user, "device": device},
    ).fetchone()
    newest = None if current is None or current[0] is None else int(current[0])
    if platform_epoch not in epochs or newest is None or cred_epoch > newest:
        raise HubError("wrap_unauthorized")
    try:
        crypto.verify_cred_wrap(
            signer,
            user=str(user),
            cred_epoch=cred_epoch,
            platform_epoch=platform_epoch,
            wrap=str(item["wrap"]),
            signature=str(item["sig"]),
        )
    except CryptoError as error:
        raise HubError(error.code) from None
    return user, cred_epoch, platform_epoch


def _insert_cred_wrap(connection: Connection, item: dict[str, Any], *, wrapped_by: UUID, now: datetime) -> bool:
    cur = connection.execute(
        "INSERT INTO hub.platform_cred_wrap (user_id, cred_epoch, platform_epoch, wrap, wrapped_by, sig, created_at)"
        " VALUES (%s, %s, %s, %s, %s, %s, %s) ON CONFLICT (user_id, cred_epoch, platform_epoch) DO UPDATE"
        " SET wrap = EXCLUDED.wrap, wrapped_by = EXCLUDED.wrapped_by, sig = EXCLUDED.sig,"
        " created_at = EXCLUDED.created_at"
        f" WHERE hub.platform_cred_wrap.wrapped_by NOT IN (SELECT id FROM ({_PLATFORM_DEVICES}) AS active)",
        (
            item["user_id"],
            item["cred_epoch"],
            item["platform_epoch"],
            b64u_decode(item["wrap"]),
            wrapped_by,
            b64u_decode(item["sig"], 64),
            now,
        ),
    )
    return cur.rowcount == 1


def put_device(
    connection: Connection,
    *,
    device: UUID,
    key_wraps: Sequence[dict[str, Any]],
    cred_wraps: Sequence[dict[str, Any]],
    now: datetime,
    root_key: bytes,
) -> dict[str, int]:
    """`POST /v1/device/platform-key/wraps` (module docstring)."""
    devices = platform_devices(connection)
    if certified_seq(connection, device, root_key) is None or device not in devices:
        raise HubError("forbidden")
    signer, held, epochs = devices[device][1], _held(connection, device), _epochs(connection)
    for item in key_wraps:
        _check_key_wrap(item, signer, held, devices)
    for item in cred_wraps:
        _check_cred_wrap(connection, item, signer, epochs, device)
    stored = sum(_insert_key_wrap(connection, item, wrapped_by=device, now=now) for item in key_wraps)
    stored += sum(_insert_cred_wrap(connection, item, wrapped_by=device, now=now) for item in cred_wraps)
    ignored = len(key_wraps) + len(cred_wraps) - stored
    if stored:
        append_audit(
            connection,
            AuditRow(
                at=now,
                actor_kind="device",
                actor_id=device,
                device_id=device,
                action="platform_key.wraps",
                result="ok",
                detail={"stored": stored, "ignored": ignored},
            ),
        )
    else:
        recorder.unchanged()
    return {"stored": stored, "ignored": ignored}


def root_view(connection: Connection) -> dict[str, object]:
    """`GET /v1/platform/key`: the certificates and which device holds a wrap of which epoch."""
    rows = connection.execute("SELECT epoch, device_id FROM hub.platform_key_wrap ORDER BY epoch, device_id")
    return {
        "keys": certificates(connection),
        "wraps": [{"epoch": int(epoch), "device_id": str(device)} for epoch, device in rows],
    }


def _after(text: str | None) -> tuple[str, int, int]:
    if text is None:
        return (NIL, 0, 0)
    user, cred_epoch, platform_epoch = text.split(":")
    return (user, int(cred_epoch), int(platform_epoch))


def _cred_page(
    connection: Connection, device: UUID, held: list[int], after: str | None
) -> tuple[list[dict[str, object]], str | None]:
    """One page of the credential keys sealed for the platform key that the device is handed: every user's, and an
    organization's only for a platform device that is an active member of it (ADR-1892, `_MEMBER`)."""
    user, cred_epoch, platform_epoch = _after(after)
    rows = connection.execute(
        "SELECT c.user_id, c.cred_epoch, c.platform_epoch, c.wrap, c.wrapped_by, c.sig FROM hub.platform_cred_wrap c"
        " WHERE c.platform_epoch = ANY(%(held)s)"
        " AND (c.user_id, c.cred_epoch, c.platform_epoch) > (%(user)s::uuid, %(cred)s, %(platform)s)"
        " AND (NOT EXISTS (SELECT 1 FROM hub.org o WHERE o.id = c.user_id) OR "
        + _MEMBER.format(owner="c.user_id")
        + ") ORDER BY c.user_id, c.cred_epoch, c.platform_epoch LIMIT %(limit)s",
        {
            "held": held,
            "user": user,
            "cred": cred_epoch,
            "platform": platform_epoch,
            "device": device,
            "limit": PAGE + 1,
        },
    ).fetchall()
    page = [
        {
            "user_id": str(user),
            "cred_epoch": int(cred_epoch),
            "platform_epoch": int(platform_epoch),
            "wrap": b64u_encode(bytes(wrap)),
            "wrapped_by": str(by),
            "sig": b64u_encode(bytes(sig)),
        }
        for user, cred_epoch, platform_epoch, wrap, by, sig in rows[:PAGE]
    ]
    last = page[-1] if len(rows) > PAGE else None
    return page, None if last is None else f"{last['user_id']}:{last['cred_epoch']}:{last['platform_epoch']}"


def device_view(connection: Connection, device: UUID, after: str | None, root_key: bytes) -> dict[str, object]:
    """`GET /v1/device/platform-key` (module docstring); `404 not_found` for anything but a certified platform
    device."""
    devices = platform_devices(connection)
    if certified_seq(connection, device, root_key) is None or device not in devices:
        raise HubError("not_found")
    own = connection.execute(
        "SELECT epoch, wrap, wrapped_by, sig FROM hub.platform_key_wrap WHERE device_id = %s ORDER BY epoch", (device,)
    ).fetchall()
    newest = max(_epochs(connection), default=0)
    wrapped = {
        UUID(str(row[0]))
        for row in connection.execute("SELECT device_id FROM hub.platform_key_wrap WHERE epoch = %s", (newest,))
    }
    cred_wraps, next_after = _cred_page(connection, device, [int(row[0]) for row in own], after)
    return {
        "keys": certificates(connection),
        "wraps": [
            {
                "epoch": int(epoch),
                "wrap": b64u_encode(bytes(wrap)),
                "wrapped_by": None if by is None else str(by),
                "sig": b64u_encode(bytes(sig)),
            }
            for epoch, wrap, by, sig in own
        ],
        "missing": sorted(str(found) for found in devices if found not in wrapped) if newest else [],
        "cred_wraps": cred_wraps,
        "next_after": next_after,
    }


_SHARING = (
    "SELECT DISTINCT d.principal_id FROM hub.org_member d"
    " JOIN hub.org_member u ON u.org_id = d.org_id AND u.principal_id = %s AND u.kind = 'user'"
    " AND u.removed_seq IS NULL WHERE d.kind = 'device' AND d.removed_seq IS NULL"
)


def sharing(connection: Connection, owner: UUID | str) -> set[UUID]:
    """The active platform devices that are members of an organization in which the user is an active member: the
    devices that run the user's tasks and therefore read the user's records (a runner verifies a record only for a
    user of its own organizations)."""
    members = {UUID(str(row[0])) for row in connection.execute(_SHARING, (str(owner),))}
    return members & set(platform_devices(connection))


_ORG_DEVICES = "SELECT principal_id FROM hub.org_member WHERE org_id = %s AND kind = 'device' AND removed_seq IS NULL"


def org_members(connection: Connection, org: UUID | str) -> set[UUID]:
    """The active platform devices that are members of the organization (ADR-1892): they run its tasks and read its
    subscriptions once its credential key is sealed for the platform key."""
    members = {UUID(str(row[0])) for row in connection.execute(_ORG_DEVICES, (str(org),))}
    return members & set(platform_devices(connection))


def platform_holders(connection: Connection, owner: UUID | str, *, org: bool = False) -> set[UUID]:
    """The platform devices sharing an organization with the user (`org`: the platform devices of the organization
    `owner`, ADR-1892), once the owner's credential key is sealed for the platform key at all (else none): they get
    the owner's change notices."""
    sealed = connection.execute("SELECT 1 FROM hub.platform_cred_wrap WHERE user_id = %s LIMIT 1", (str(owner),))
    if sealed.fetchone() is None:
        return set()
    return org_members(connection, owner) if org else sharing(connection, owner)


def readable_for_platform(connection: Connection, device: UUID | str, owner: UUID | str, *, org: bool = False) -> bool:
    """ADR-470: an active platform device may read the credential records of every user it shares an organization
    with, whether or not the user consented there (it opens them with `CK` sealed for the platform key; the hub hands
    out ciphertext only). An organization's records (`org`, ADR-1892) only a platform device that is a member of that
    organization, once the organization's key is sealed for the platform key."""
    if org:
        return UUID(str(device)) in platform_holders(connection, owner, org=True)
    return UUID(str(device)) in sharing(connection, owner)
