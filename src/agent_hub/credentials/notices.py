"""Credential-change notices for devices (`hub.credential_notice`, migration 0003, ADR-035).

After a committed change of an owner's credentials (`PUT`, `DELETE`, CK rotation, primary mark) every device eligible
for the owner's credential key (`agent_hub.credentials.eligibility.holder_ids`: the user's `CK`, or for a company
record the org credential key, ADR-078) - except the device that made the change - gets

- a durable notice `(device, owner, kind, changed_at)` per changed kind, written in the change's transaction
  (`note_change`) and listed by `GET /v1/device/state` as `credentials_changed`
  (`agent_hub.credentials.device_state`), and
- after the commit the content-free hint `credentials {owner_id}` (`hint_devices`; online devices only, the hub never
  queues hints, 03-api.md section 6.2).

A device's fetch of the owner's record of a kind (`GET /v1/device/credentials/{owner}/{kind}`, also a `404` after a
deletion) clears its notice of that kind (of kind `github` the list of every record of the owner,
`GET /v1/device/github-identities?owner_id=`, does too; the read of one identity record does not, because the notice
may stand for other records of the owner, ADR-078), but only up to the time the fetch read (`clear`): a change
committed after the fetch keeps a newer notice. An owner stays listed until every changed kind was re-read, so a
re-read of one kind never hides the deletion of another. Notices of devices that are no longer eligible are never
listed and are removed by the job `credentials.prune_notices`. An `openai_api_key` notice additionally requires the
device feature `credential.openai`; a downgrade hides and prunes a stale notice without widening the notice schema.
"""

from __future__ import annotations

from collections.abc import Iterable
from datetime import datetime
from typing import Any
from uuid import UUID

import psycopg

from agent_hub.credentials.eligibility import holder_ids
from agent_hub.device.features import CREDENTIAL_OPENAI, outdated_devices
from agent_hub.stream.publish import hint

Connection = psycopg.Connection[Any]
OPENAI_API_KEY = "openai_api_key"


def note_change(
    connection: Connection,
    owner_id: UUID,
    kinds: Iterable[str],
    now: datetime,
    *,
    root_key: bytes,
    except_device: UUID | None = None,
) -> list[UUID]:
    """Write the notices of a change of the owner's records of `kinds`; returns the noticed devices (sorted)."""
    changed = sorted(set(kinds))
    eligible = holder_ids(connection, owner_id, root_key) - {except_device} if changed else set()
    devices = sorted(eligible, key=str)
    outdated = set(outdated_devices(connection, (str(device) for device in devices), CREDENTIAL_OPENAI))
    noticed: set[UUID] = set()
    for device in devices:
        for kind in changed:
            if kind == OPENAI_API_KEY and str(device) in outdated:
                continue
            connection.execute(
                "INSERT INTO hub.credential_notice (device_id, owner_id, kind, changed_at) VALUES (%s, %s, %s, %s)"
                " ON CONFLICT (device_id, owner_id, kind) DO UPDATE SET changed_at = EXCLUDED.changed_at",
                (device, owner_id, kind, now),
            )
            noticed.add(device)
    return sorted(noticed, key=str)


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
        "SELECT owner_id, array_agg(kind ORDER BY kind) FROM hub.credential_notice"
        " WHERE device_id = %s GROUP BY owner_id ORDER BY owner_id",
        (device_id,),
    ).fetchall()
    openai_supported = not outdated_devices(connection, [str(device_id)], CREDENTIAL_OPENAI)
    return [
        str(owner)
        for owner, kinds in rows
        if device_id in holder_ids(connection, owner, root_key)
        and (openai_supported or any(kind != OPENAI_API_KEY for kind in kinds))
    ]


def prune(connection: Connection, root_key: bytes) -> int:
    """Remove ineligible notices and OpenAI notices of devices without its feature; the number removed."""
    removed = 0
    openai_devices = [
        str(row[0])
        for row in connection.execute(
            "SELECT DISTINCT device_id FROM hub.credential_notice WHERE kind = %s ORDER BY device_id",
            (OPENAI_API_KEY,),
        ).fetchall()
    ]
    outdated = outdated_devices(connection, openai_devices, CREDENTIAL_OPENAI)
    if outdated:
        removed += connection.execute(
            "DELETE FROM hub.credential_notice WHERE kind = %s AND device_id = ANY(%s::uuid[])",
            (OPENAI_API_KEY, outdated),
        ).rowcount
    for device_id, owner_id in connection.execute(
        "SELECT DISTINCT device_id, owner_id FROM hub.credential_notice ORDER BY device_id, owner_id"
    ).fetchall():
        if device_id not in holder_ids(connection, owner_id, root_key):
            removed += connection.execute(
                "DELETE FROM hub.credential_notice WHERE device_id = %s AND owner_id = %s", (device_id, owner_id)
            ).rowcount
    return removed
