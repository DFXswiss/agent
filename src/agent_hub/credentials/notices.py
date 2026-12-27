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
amended on 2026-12-23) is read by every device that holds the organization's key, as its first-program subscriptions
(`GET /v1/device/credentials/{org}/{kind}`), so it is noticed to every holder like every other kind.

A device's fetch of the owner's record of a kind (`GET /v1/device/credentials/{owner}/{kind}`, also a `404` after a
deletion) clears its notice of that kind (of kind `github` the list of every record of the owner,
`GET /v1/device/github-identities?owner_id=`, does too; the read of one identity record does not, because the notice
may stand for other records of the owner, ADR-078), but only up to the time the fetch read (`clear`): a change
committed after the fetch keeps a newer notice. An owner stays listed until every changed kind was re-read, so a
re-read of one kind never hides the deletion of another. Notices of devices that are no longer eligible are never
listed and are removed by the job `credentials.prune_notices`.
"""

from __future__ import annotations

from collections.abc import Iterable
from datetime import datetime
from typing import Any
from uuid import UUID

import psycopg

from agent_hub.credentials.eligibility import holder_ids, owners_held
from agent_hub.crypto.credential import ORCHESTRATOR_KINDS
from agent_hub.db import kept
from agent_hub.db.kept import Read
from agent_hub.stream.publish import hint

Connection = psycopg.Connection[Any]

NOTE = (
    "INSERT INTO hub.credential_notice (device_id, owner_id, kind, changed_at)"
    " SELECT d.device, %s, k.kind, %s FROM unnest(%s::uuid[]) WITH ORDINALITY AS d(device, n)"
    " CROSS JOIN unnest(%s::text[]) WITH ORDINALITY AS k(kind, m) ORDER BY d.n, k.m"
    " ON CONFLICT (device_id, owner_id, kind) DO UPDATE SET changed_at = EXCLUDED.changed_at"
)
"""Every notice of one change in one statement: one row per noticed device and changed kind, written in the order of
the devices, then of the kinds, as one statement per row wrote them before (ADR-1191 section 4: in the login scenes of
`tests/platform/hub/credentials/occupancy_logins.py` a write noticed about 300 holders of the owner's key with one
statement each, about 24 ms of the request)."""


def note_change(
    connection: Connection,
    owner_id: UUID,
    kinds: Iterable[str],
    now: datetime,
    *,
    root_key: bytes,
    except_device: UUID | None = None,
) -> list[UUID]:
    """Write the notices of a change of the owner's records of `kinds` (`NOTE`); returns the noticed devices
    (sorted). The documents of the mission of the owner's orchestrators (`ORCHESTRATOR_KINDS`) are noticed to no
    device, since no device reads them."""
    changed = sorted(set(kinds) - ORCHESTRATOR_KINDS)
    holders = sorted(holder_ids(connection, owner_id, root_key) - {except_device}, key=str) if changed else []
    if holders:
        connection.execute(NOTE, (owner_id, now, holders, changed))
    return holders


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


def owners_read(device_id: UUID) -> Read:
    """The read of the owners with a notice for the device (`owners_for`)."""
    return Read(
        "SELECT DISTINCT owner_id FROM hub.credential_notice WHERE device_id = %s ORDER BY owner_id", (device_id,)
    )


def owners_for(connection: Connection, device_id: UUID, root_key: bytes) -> list[str]:
    """The owners with a notice for the device for whom the device is still eligible (`holder_ids`, for all of them at
    once: `owners_held`), sorted; read in the device state's repeatable-read snapshot."""
    rows = kept.rows(connection, owners_read(device_id))
    held = owners_held(connection, device_id, [owner for (owner,) in rows], root_key)
    return [str(owner) for (owner,) in rows if owner in held]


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
