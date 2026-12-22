"""Minted GitHub tokens a runner device hands to the central executor (rule E-62, ADR-538 section 6 and section 7
item 5, step P4; 03-api.md section 4.16a, 04-crypto.md section 4.15h).

A runner device keeps the owner and the SHA-256 of every GitHub token it minted through the device flow
(`runner.github_minted`), so that "GitHub trennen" revokes the token at GitHub (`agent_runner.github.revoke`). The strip
of step P6 empties that table, so once a valid central executor takes the function `revocation`
(`agent_hub.central.store`) the runner device hands every row over: the token's hash sealed to the device key of each
central executor and signed with its own device key, named at the hub by a reference the hash yields (`ref`). The hub
stores ciphertext and metadata only and never holds a key; it checks the signature with the sender's public key.

- **Hand over** (`hand_over`, `POST /v1/device/minted-handovers`, any active platform device that may read the owner's
  records): `{owner_id, ref, items: [{device, seq, sealed, sig}]}` -> `{handed, confirmed, outcome}`, `seq` the
  certification of the executor whose keys the sender sealed to. `handed` false: no central executor that takes the
  revocation is eligible for the owner - nothing is stored and the device keeps its row and revokes the token itself,
  as before. Otherwise every item for such an executor whose `seq` is that executor's valid certification and whose
  signature verifies is stored once per sender, owner, reference, executor and certification (the same again changes
  nothing; an item for any other device or an older certification is passed over); a request without any such item is
  `400 params_invalid`. `confirmed` (`_settled`) with `outcome: kept`: one executor kept the hash, and the sender
  deletes its row - only then. `outcome: refused` with `confirmed` false: the newest copy of every executor is refused;
  the sender keeps its row and revokes the token itself until the strip, which waits for that row. Audit
  `minted_handover.put {owner, executors}` for a request that stored a copy.
- **For the executor** (`listed`, the field `central.minted` of `GET /v1/device/state`): the hand-overs addressed to it
  and sealed to its valid certification that it did not confirm, oldest first, at most `PAGE`.
- **Confirm** (`confirm`, `POST /v1/device/minted-handovers/confirm`, the executor that holds the copy - addressed to it
  and sealed to its valid certification, else `404 not_found`): `{handover_id, outcome}` with `kept` (the executor took
  the hash into its own store and revokes the token on a disconnect) or `refused` (the hand-over does not verify or
  open on the executor at the hub's platform-log head). Each closes only the executor's own copy: every executor of
  the owner keeps the hash it can open, so any of them revokes the token. The sender is told to reconcile. Audit
  `minted_handover.confirm {owner, sender, outcome}`; a confirmation again changes nothing.

Nothing is ever deleted (E-66): a confirmed hand-over keeps its row; the hub inserts a row and sets its confirmation
once, nothing else, and the writer has no DELETE.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import datetime
from typing import Any, cast
from uuid import UUID

import psycopg

from agent_hub.audit import recorder
from agent_hub.audit.chain import AuditRow, append_audit
from agent_hub.central import store
from agent_hub.credentials import records
from agent_hub.credentials.eligibility import holds, writes_for
from agent_hub.crypto import central as crypto
from agent_hub.crypto.encoding import b64u_decode, b64u_encode
from agent_hub.crypto.errors import CryptoError
from agent_hub.crypto.ids import uuid7
from agent_hub.errors import HubError
from agent_hub.platformjoin.store import certified_seq

Connection = psycopg.Connection[Any]
PAGE = 8
MAX_ITEMS = 8
KEPT, REFUSED = "kept", "refused"
OUTCOMES = (KEPT, REFUSED)
NOT_CENTRAL: dict[str, bool | str | None] = {"handed": False, "confirmed": False, "outcome": None}


def _recipients(connection: Connection, device: UUID, owner: UUID, root_key: bytes) -> list[UUID]:
    """The central executors that take the revocation and are eligible for the owner (a user's `CK`, or an
    organization's key for the subscriptions it owns, ADR-1892: `writes_for`), without the sender."""
    return [
        found
        for found in store.serving(connection, root_key, store.REVOCATION)
        if found != device and writes_for(connection, found, owner, root_key)
    ]


def hand_over(
    connection: Connection,
    *,
    device: UUID,
    root_key: bytes,
    owner: UUID,
    ref: str,
    items: Sequence[Mapping[str, Any]],
    now: datetime,
) -> dict[str, bool | str | None]:
    """`POST /v1/device/minted-handovers` (module docstring)."""
    if not store.is_platform_device(connection, device) or not holds(connection, device, owner, root_key):
        raise HubError("forbidden")
    recipients = _recipients(connection, device, owner, root_key)
    if not recipients:
        recorder.unchanged()
        return dict(NOT_CENTRAL)
    sender_key = records.device_key(connection, device)
    taken = added = 0
    for item in items:
        recipient = UUID(item["device"])
        seq = certified_seq(connection, recipient, root_key) if recipient in recipients else None
        if seq is None or item["seq"] != seq:
            continue  # another device, or sealed to another certification of this executor than its valid one
        try:
            fields = crypto.minted_fields(sender=str(device), recipient=str(recipient), owner=str(owner), ref=ref)
            crypto.verify_minted(sender_key, fields, sealed=item["sealed"], sig=item["sig"])
        except CryptoError as error:
            raise HubError(error.code) from None
        inserted = connection.execute(
            "INSERT INTO hub.minted_handover (id, device_id, executor_id, executor_seq, owner_id, ref, sealed, sig,"
            " created_at) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)"
            " ON CONFLICT (device_id, owner_id, ref, executor_id, executor_seq) DO NOTHING RETURNING id",
            (
                uuid7(),
                device,
                recipient,
                seq,
                owner,
                ref,
                b64u_decode(item["sealed"]),
                b64u_decode(item["sig"], 64),
                now,
            ),
        ).fetchone()
        taken += 1
        added += inserted is not None
    if not taken:
        raise HubError("params_invalid")
    if added:
        _audit(connection, now, device, "minted_handover.put", owner=str(owner), executors=added)
    else:
        recorder.unchanged()
    return {"handed": True, **_settled(connection, device, owner, ref)}


def _settled(connection: Connection, device: UUID, owner: UUID, ref: str) -> dict[str, bool | str | None]:
    """How the copies of one hand-over ended (module docstring): confirmed `kept` once one executor kept the hash - the
    only answer on which the sender deletes its row; else the outcome `refused`, not confirmed, once the newest copy of
    every executor (its highest certification `executor_seq`) is refused - the sender keeps its row and revokes the
    token itself; else nothing yet."""
    rows = connection.execute(
        "SELECT executor_id, outcome FROM hub.minted_handover"
        " WHERE device_id = %s AND owner_id = %s AND ref = %s ORDER BY executor_seq, created_at, id",
        (device, owner, ref),
    ).fetchall()
    newest = {row[0]: row[1] for row in rows}  # the last row of an executor is its newest copy
    if any(row[1] == KEPT for row in rows):
        ended: str | None = KEPT
    elif newest and all(outcome == REFUSED for outcome in newest.values()):
        ended = REFUSED
    else:
        ended = None
    return {"confirmed": ended == KEPT, "outcome": ended}


def _audit(connection: Connection, now: datetime, device: UUID, action: str, **detail: str | int) -> None:
    row = AuditRow(
        at=now, actor_kind="device", actor_id=device, device_id=device, action=action, result="ok", detail=detail
    )
    append_audit(connection, row)


def listed(connection: Connection, executor: UUID, root_key: bytes) -> list[dict[str, object]]:
    """The hand-overs addressed to `executor` and sealed to its valid certification that it did not confirm, oldest
    first, at most `PAGE` (module docstring)."""
    seq = certified_seq(connection, executor, root_key)
    rows = connection.execute(
        "SELECT id, device_id, owner_id, ref, sealed, sig FROM hub.minted_handover"
        " WHERE executor_id = %s AND executor_seq = %s AND confirmed_at IS NULL ORDER BY created_at, id LIMIT %s",
        (executor, seq, PAGE),
    ).fetchall()
    return [
        {
            "handover_id": str(row[0]),
            "device_id": str(row[1]),
            "owner_id": str(row[2]),
            "ref": str(row[3]),
            "sealed": b64u_encode(bytes(row[4])),
            "sig": b64u_encode(bytes(row[5])),
        }
        for row in rows
    ]


def confirm(
    connection: Connection, *, executor: UUID, root_key: bytes, handover: UUID, outcome: str, now: datetime
) -> UUID:
    """`POST /v1/device/minted-handovers/confirm` (module docstring): the device that handed the token over; `404
    not_found` for a copy the confirming executor does not hold."""
    row = connection.execute(
        "SELECT device_id, owner_id FROM hub.minted_handover WHERE id = %s AND executor_id = %s AND executor_seq = %s",
        (handover, executor, certified_seq(connection, executor, root_key)),
    ).fetchone()
    if row is None:
        raise HubError("not_found")
    sender, owner = cast(tuple[UUID, UUID], row)
    changed = connection.execute(
        "UPDATE hub.minted_handover SET confirmed_at = %s, confirmed_by = %s, outcome = %s"
        " WHERE id = %s AND confirmed_at IS NULL",
        (now, executor, outcome, handover),
    ).rowcount
    if changed:
        _audit(
            connection, now, executor, "minted_handover.confirm", owner=str(owner), sender=str(sender), outcome=outcome
        )
    else:
        recorder.unchanged()
    return sender
