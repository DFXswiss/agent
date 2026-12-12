"""Pending renewals a runner device hands to the central executor (rule E-62, ADR-538 section 6, step P2; 03-api.md
section 4.16a, 04-crypto.md section 4.15b).

A renewal of a further subscription holds the provider's new refresh token until the hub confirmed the record's next
version (ADR-092 section 2); the device that asked the provider keeps it in `runner.subscription_renewal` until then.
Once the measurement of the owner is central (`agent_hub.usage.polling.central_for`), the hub accepts that write only
from the measuring device (`agent_hub.subscriptions.routes`), which is a central executor. So the runner device hands
every such row over: sealed to the device key of each central executor ("sealed to the central executor" of ADR-538
section 1 before step P5) and signed with its own device key. The hub stores ciphertext and metadata only and never
holds a key; it checks the signature with the sender's public key.

- **Hand over** (`hand_over`, `POST /v1/device/renewal-handovers`, any active platform device that may read the
  owner's records): `{subscription_id, owner_id, base_version, items: [{device, sealed, sig}]}` -> `{handed,
  confirmed, outcome}`. `handed` false: the measurement of this owner is not central (no central executor that takes the
  measurement is eligible for the owner), or the record is gone, primary or another owner's - nothing is stored and
  the device writes the renewal itself, as before. Otherwise every item for a central executor of the owner whose
  signature verifies is stored once per sender, record, replaced version and executor (the same again changes
  nothing; an item for any other device is passed over); a request without any such item is `400 params_invalid`
  (the sender reads the central certificates again). `confirmed` (`_settled`): a central executor confirmed this
  renewal with `written`, `gone` or `superseded` (that `outcome`), or every stored copy is refused (`refused`); null
  until then, also while one copy is refused and another still open - the sender deletes its row only when
  confirmed. Audit `renewal_handover.put {subscription, base_version, executors}` for a request that stored a copy.
- **For the executor** (`listed`, the field `central.renewals` of `GET /v1/device/state`): the hand-overs addressed to
  it that nobody confirmed, oldest first, at most `PAGE`.
- **Confirm** (`confirm`, `POST /v1/device/renewal-handovers/confirm`, the executor a hand-over is addressed to):
  `{handover_id, outcome}` with `written` (the hub holds the renewed version), `gone` (the record no longer exists),
  `superseded` (a newer login replaced the renewal) or `refused` (the hand-over does not verify or open on the
  executor at the hub's platform-log head: its sender is decertified, the signature or the seal fails, or the sealed
  records are not the ones the fields name). `written`, `gone` and `superseded` confirm every open hand-over of the
  same sender, record and replaced version, so no other executor writes it again; `refused` confirms only the
  executor's own copy, so one executor whose copy does not open never closes a copy another one can still write. The
  sender is told to reconcile. Audit `renewal_handover.confirm {subscription,
  base_version, sender, outcome}`; a confirmation again changes nothing.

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
from agent_hub.credentials.eligibility import holds, is_eligible
from agent_hub.crypto import central as crypto
from agent_hub.crypto.encoding import b64u_decode, b64u_encode
from agent_hub.crypto.errors import CryptoError
from agent_hub.crypto.ids import uuid7
from agent_hub.errors import HubError

Connection = psycopg.Connection[Any]
KIND = records.SUBSCRIPTION
PAGE = 8
MAX_ITEMS = 8
REFUSED = "refused"
OUTCOMES = ("written", "gone", "superseded", REFUSED)
NOT_CENTRAL: dict[str, bool | str | None] = {"handed": False, "confirmed": False, "outcome": None}


def _recipients(connection: Connection, device: UUID, owner: UUID, root_key: bytes) -> list[UUID]:
    """The central executors that take the measurement and are eligible for the owner, without the sender."""
    return [
        found
        for found in store.measuring(connection, root_key)
        if found != device and is_eligible(connection, found, owner)
    ]


def hand_over(
    connection: Connection,
    *,
    device: UUID,
    root_key: bytes,
    subscription: UUID,
    owner: UUID,
    base_version: int,
    items: Sequence[Mapping[str, str]],
    now: datetime,
) -> dict[str, bool | str | None]:
    """`POST /v1/device/renewal-handovers` (module docstring)."""
    if not store.is_platform_device(connection, device) or not holds(connection, device, owner, root_key):
        raise HubError("forbidden")
    found = records.load_identity(connection, subscription, KIND)
    recipients = _recipients(connection, device, owner, root_key)
    if found is None or found.owner.id != owner or found.primary or not recipients:
        recorder.unchanged()
        return dict(NOT_CENTRAL)
    sender_key = records.device_key(connection, device)
    taken = added = 0
    for item in items:
        recipient = UUID(item["device"])
        if recipient not in recipients:
            continue
        try:
            fields = crypto.renewal_fields(
                sender=str(device),
                recipient=str(recipient),
                subscription=str(subscription),
                owner=str(owner),
                base_version=base_version,
            )
            crypto.verify_renewal(sender_key, fields, sealed=item["sealed"], sig=item["sig"])
        except CryptoError as error:
            raise HubError(error.code) from None
        inserted = connection.execute(
            "INSERT INTO hub.renewal_handover (id, device_id, executor_id, subscription_id, owner_id, base_version,"
            " sealed, sig, created_at) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)"
            " ON CONFLICT (device_id, subscription_id, base_version, executor_id) DO NOTHING RETURNING id",
            (
                uuid7(),
                device,
                recipient,
                subscription,
                owner,
                base_version,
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
        _audit(
            connection,
            now,
            device,
            "renewal_handover.put",
            subscription=str(subscription),
            base_version=base_version,
            executors=added,
        )
    else:
        recorder.unchanged()
    return {"handed": True, **_settled(connection, device, subscription, base_version)}


def _settled(
    connection: Connection, device: UUID, subscription: UUID, base_version: int
) -> dict[str, bool | str | None]:
    """How the copies of one hand-over ended (module docstring): the first outcome that ended the renewal, else
    `refused` once every copy is refused, else not confirmed - a copy one executor refused while another is open is
    no answer for the sender, which then keeps its row."""
    rows = connection.execute(
        "SELECT outcome FROM hub.renewal_handover WHERE device_id = %s AND subscription_id = %s AND base_version = %s"
        " ORDER BY confirmed_at NULLS LAST, id",
        (device, subscription, base_version),
    ).fetchall()
    outcomes = [row[0] for row in rows]
    ended = next((outcome for outcome in outcomes if outcome not in (None, REFUSED)), None)
    if ended is None and outcomes and all(outcome == REFUSED for outcome in outcomes):
        ended = REFUSED
    return {"confirmed": ended is not None, "outcome": ended}


def _audit(connection: Connection, now: datetime, device: UUID, action: str, **detail: str | int) -> None:
    row = AuditRow(
        at=now, actor_kind="device", actor_id=device, device_id=device, action=action, result="ok", detail=detail
    )
    append_audit(connection, row)


def listed(connection: Connection, executor: UUID) -> list[dict[str, object]]:
    """The hand-overs addressed to `executor` that nobody confirmed, oldest first, at most `PAGE` (module
    docstring)."""
    rows = connection.execute(
        "SELECT id, device_id, subscription_id, owner_id, base_version, sealed, sig FROM hub.renewal_handover"
        " WHERE executor_id = %s AND confirmed_at IS NULL ORDER BY created_at, id LIMIT %s",
        (executor, PAGE),
    ).fetchall()
    return [
        {
            "handover_id": str(row[0]),
            "device_id": str(row[1]),
            "subscription_id": str(row[2]),
            "owner_id": str(row[3]),
            "base_version": int(row[4]),
            "sealed": b64u_encode(bytes(row[5])),
            "sig": b64u_encode(bytes(row[6])),
        }
        for row in rows
    ]


def confirm(connection: Connection, *, executor: UUID, handover: UUID, outcome: str, now: datetime) -> UUID:
    """`POST /v1/device/renewal-handovers/confirm` (module docstring): the device that handed the renewal over;
    `404 not_found` for a hand-over that is not addressed to `executor`."""
    row = connection.execute(
        "SELECT device_id, subscription_id, base_version FROM hub.renewal_handover WHERE id = %s AND executor_id = %s",
        (handover, executor),
    ).fetchone()
    if row is None:
        raise HubError("not_found")
    sender, subscription, base_version = cast(tuple[UUID, UUID, int], row)
    if outcome == REFUSED:
        # a refusal closes only the executor's own copy: another executor's copy may still open (module docstring)
        changed = connection.execute(
            "UPDATE hub.renewal_handover SET confirmed_at = %s, confirmed_by = %s, outcome = %s"
            " WHERE id = %s AND confirmed_at IS NULL",
            (now, executor, outcome, handover),
        ).rowcount
    else:
        changed = connection.execute(
            "UPDATE hub.renewal_handover SET confirmed_at = %s, confirmed_by = %s, outcome = %s"
            " WHERE device_id = %s AND subscription_id = %s AND base_version = %s AND confirmed_at IS NULL",
            (now, executor, outcome, sender, subscription, base_version),
        ).rowcount
    if changed:
        _audit(
            connection,
            now,
            executor,
            "renewal_handover.confirm",
            subscription=str(subscription),
            base_version=base_version,
            sender=str(sender),
            outcome=outcome,
        )
    else:
        recorder.unchanged()
    return sender
