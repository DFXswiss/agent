"""Credential-change notices for devices (`hub.credential_notice`, migration 0003, ADR-035).

After a committed change of an owner's credentials (`PUT`, `DELETE`, CK rotation, primary mark) every device eligible
for the owner's credential key (`agent_hub.credentials.eligibility.holder_ids`: the user's `CK`, or for a company
record the org credential key, ADR-078) - except the device that made the change - gets

- a durable notice `(device, owner, kind, changed_at)` per changed kind, written in the change's transaction
  (`note_change`) and listed by `GET /v1/device/state` as `credentials_changed`
  (`agent_hub.credentials.device_state`), and
- after the commit the content-free hint `credentials {owner_id}` (`hint_devices`; online devices only, the hub never
  queues hints, 03-api.md section 6.2).

An organization's primary record of the second program's subscription kind (`records.ORG_PRIMARY_KINDS`, ADR-1882 as
amended, decision 4) is read only by a valid central executor (`GET /v1/device/credentials/{org}/{kind}` refuses every
other device): its notice and hint go only to the valid central executors among the holders
(`agent_hub.central.store.executors` intersected with `holder_ids`; the writer names such kinds as `central_kinds`), in
its write (login and renewal, `records.put_record`) and in a rotation of the organization's key
(`agent_hub.subscriptions.orgowned.rotate_org`). Any other key holder would keep a notice it can never clear and list
the organization in `credentials_changed` for ever. Every other kind is noticed to every holder as above.

A device's fetch of the owner's record of a kind (`GET /v1/device/credentials/{owner}/{kind}`, also a `404` after a
deletion) clears its notice of that kind (of kind `github` the list of every record of the owner,
`GET /v1/device/github-identities?owner_id=`, does too; the read of one identity record does not, because the notice
may stand for other records of the owner, ADR-078), but only up to the time the fetch read (`clear`): a change
committed after the fetch keeps a newer notice. An owner stays listed until every changed kind was re-read, so a
re-read of one kind never hides the deletion of another. Notices of devices that are no longer eligible are never
listed and are removed by the job `credentials.prune_notices`.
"""

from __future__ import annotations

from collections.abc import Collection, Iterable
from datetime import datetime
from typing import Any
from uuid import UUID

import psycopg

from agent_hub.central import store as central
from agent_hub.credentials.eligibility import holder_ids
from agent_hub.stream.publish import hint

Connection = psycopg.Connection[Any]


def note_change(
    connection: Connection,
    owner_id: UUID,
    kinds: Iterable[str],
    now: datetime,
    *,
    root_key: bytes,
    except_device: UUID | None = None,
    central_kinds: Collection[str] = (),
) -> list[UUID]:
    """Write the notices of a change of the owner's records of `kinds`; returns the noticed devices (sorted). A kind of
    `central_kinds` is noticed only to the valid central executors among the holders (module docstring)."""
    changed = sorted(set(kinds))
    holders = sorted(holder_ids(connection, owner_id, root_key) - {except_device}, key=str) if changed else []
    readers = (
        set(central.executors(connection, root_key))
        if holders and any(kind in central_kinds for kind in changed)
        else set()
    )
    devices: list[UUID] = []
    for device in holders:
        noticed = [kind for kind in changed if kind not in central_kinds or device in readers]
        for kind in noticed:
            connection.execute(
                "INSERT INTO hub.credential_notice (device_id, owner_id, kind, changed_at) VALUES (%s, %s, %s, %s)"
                " ON CONFLICT (device_id, owner_id, kind) DO UPDATE SET changed_at = EXCLUDED.changed_at",
                (device, owner_id, kind, now),
            )
        if noticed:
            devices.append(device)
    return devices


def hint_devices(devices: Iterable[UUID], owner_id: UUID) -> None:
    """The `credentials {owner_id}` hint to every noticed device (after the commit)."""
    for device in devices:
        hint(device, "credentials", {"owner_id": str(owner_id)})


def clear(connection: Connection, device_id: UUID, owner_id: UUID, kind: str, read_at: datetime) -> None:
    """The device has re-read the owner's record of `kind` as of `read_at`."""
    connection.execute(
        "DELETE FROM hub.credential_notice WHERE device_id = %s AND owner_id = %s AND kind = %s AND changed_at <= %s",
        (device_id, owner_id, kind, read_at),
    )


def owners_for(connection: Connection, device_id: UUID, root_key: bytes) -> list[str]:
    """The owners with a notice for the device for whom the device is still eligible, sorted."""
    rows = connection.execute(
        "SELECT DISTINCT owner_id FROM hub.credential_notice WHERE device_id = %s ORDER BY owner_id", (device_id,)
    ).fetchall()
    return [str(owner) for (owner,) in rows if device_id in holder_ids(connection, owner, root_key)]


def prune(connection: Connection, root_key: bytes) -> int:
    """Remove the notices of devices that are no longer eligible for the owner; the number removed."""
    removed = 0
    for device_id, owner_id in connection.execute(
        "SELECT DISTINCT device_id, owner_id FROM hub.credential_notice ORDER BY device_id, owner_id"
    ).fetchall():
        if device_id not in holder_ids(connection, owner_id, root_key):
            removed += connection.execute(
                "DELETE FROM hub.credential_notice WHERE device_id = %s AND owner_id = %s", (device_id, owner_id)
            ).rowcount
    return removed
