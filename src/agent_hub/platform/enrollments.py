"""Pending platform-device enrollments for the operator (`GET /v1/platform/enrollments`, 03-api.md section 4.3,
04-crypto.md section 5.9).

A platform device enrolls with an invitation code (`POST /v1/device/enroll`, HUB-08): the hub stores the request in
`hub.device_enrollment` and the device waits in `pending_certification`. This module lists the enrollments that are
not certified yet **and verify**: the invitation is an uncertified `device_invite` of the verified platform log, the
device ID is not certified, and both `enroll_sig` (device identity) and `inv_sig` (`pk_inv` of that invitation) are
valid over the enrollment text (04-crypto.md section 3). Anything else is left out, so the operator never certifies a
forged request. The response also carries the platform log (contract change HUB-04): the operator CLI verifies it
against its own root key and builds the next entries from it.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any, cast

import psycopg

from agent_hub.crypto import enroll
from agent_hub.crypto.encoding import b64u_decode, format_time, is_b64u
from agent_hub.crypto.errors import CryptoError
from agent_hub.log.platform import CERTIFIED, PlatformState

MAX_ENROLLMENTS = 1000
SIGNED_FIELDS = ("device_id", "kind", "invite_id", "pub", "agent_version", "os", "arch", "capacity")


def _verified(request: object, state: PlatformState, invite_id: str, device_id: str) -> dict[str, object] | None:
    if not isinstance(request, dict) or set(request) != {*SIGNED_FIELDS, "enroll_sig", "inv_sig"}:
        return None
    invite = state.invites.get(invite_id)
    if (
        request["kind"] != "platform"
        or request["invite_id"] != invite_id
        or request["device_id"] != device_id
        or invite is None
        or invite.kind != "device"
        or invite.certified_seq is not None
        or state.status(device_id) == CERTIFIED
    ):
        return None
    try:
        enroll.verify_enrollment(request, b64u_decode(invite.pk_inv))
    except CryptoError:
        return None
    return cast(dict[str, object], request)


def _certified_invite(entry: object) -> str | None:
    """The invitation ID of an entry that claims to be a `device_certify`; the entry is not checked yet."""
    body = entry.get("body") if isinstance(entry, dict) else None
    if not isinstance(body, dict) or body.get("type") != "device_certify":
        return None
    invite_id = body.get("invite_id")
    return invite_id if isinstance(invite_id, str) and is_b64u(invite_id) else None


def verified_before(connection: psycopg.Connection[Any], entries: Sequence[object]) -> dict[str, object]:
    """Per invitation the stored enrollment of the devices `entries` certify. The hub stored each of a platform device
    only after both its signatures verified under the key of that invitation in the verified platform log
    (`agent_hub.device.enroll.enroll_platform`), and an ID of an invitation is used once in the log: so a certification
    that repeats one exactly needs no second check of them (`agent_hub.log.platform.apply_batch`). They are two of the
    three signatures of each certification, the longest part of a batch of them (ADR-1191)."""
    invites = sorted({found for found in map(_certified_invite, entries) if found is not None})
    if not invites:
        return {}
    rows = connection.execute(
        "SELECT invite_id, request FROM hub.device_enrollment WHERE invite_id = ANY(%b::text[])", (invites,)
    )
    return {str(invite_id): request for invite_id, request in rows}


def pending(connection: psycopg.Connection[Any], state: PlatformState | None) -> list[dict[str, object]]:
    """The verified pending enrollments, oldest first (the order the operator certifies them in)."""
    if state is None:
        return []
    rows = connection.execute(
        "SELECT invite_id, device_id, request, created_at FROM hub.device_enrollment"
        " WHERE certified_at IS NULL ORDER BY created_at, invite_id LIMIT %s",
        (MAX_ENROLLMENTS,),
    ).fetchall()
    found: list[dict[str, object]] = []
    for invite_id, device_id, request, created_at in rows:
        verified = _verified(request, state, str(invite_id), str(device_id))
        if verified is None:
            continue
        found.append(
            {
                "invite_id": verified["invite_id"],
                "device_id": verified["device_id"],
                "pub": verified["pub"],
                "enroll_sig": verified["enroll_sig"],
                "inv_sig": verified["inv_sig"],
                "agent_version": verified["agent_version"],
                "os": verified["os"],
                "arch": verified["arch"],
                "capacity": verified["capacity"],
                "created_at": format_time(created_at),
            }
        )
    return found
