"""The personal rules of a user per workgroup with their workgroup mirror (ADR-478 section 3; 03-api.md section 4.8).

A user's personal rules are `personal_rules` credential records (`agent_hub.credentials.records`, kind
`PERSONAL_RULES`). The **primary** record is the general record of ADR-344 that `/v1/me/credentials/personal_rules`
reads, writes and deletes; every further record is the user's record for one workgroup, whose sealed body names that
workgroup (`wg`). The hub keeps the plaintext mirror `hub.personal_rules_use (credential_id, owner_id, wg_id)` of it,
sent by the owner's client, to keep one record per user and workgroup and to answer a device the record of one
workgroup; the runner acts on the sealed `wg` only.

- `meta(identity, wg)`: the `personal_rules_meta` object (no text).
- `rows_for(connection, user)`: `GET /v1/me/personal-rules` - every record of the user (the general one with `wg`
  null), newest change first (then ID descending).
- `own(connection, record_id, user)`: the caller's record of a workgroup, `404 not_found` for anything else (the
  general record, another person's record: its existence does not leak).
- `answer(identity, wg)`: the body of `GET /v1/personal-rules/{id}`.
- `put(...)`: `PUT /v1/personal-rules/{id}`: `wg` must be a workgroup in which the owner has explicit access now
  (`403 forbidden`), the ID of the general record is `409 id_conflict` and so is a second record of the workgroup (the
  owner holds one record per workgroup); then `records.put_identity` (at most `MAX_PERSONAL_RULES` records,
  `size_exceeded`) and the mirror. The read an org admin inherits is no explicit access. An idempotent repeat of the
  stored record leaves the mirror as it is; under another workgroup it is `409 id_conflict`.
- `delete(...)`: `DELETE /v1/personal-rules/{id}`: the record and, by its foreign key, its mirror.
- `for_device(connection, owner, wg)`: the owner's record of the workgroup for a device
  (`GET /v1/device/personal-rules/{owner}`), None when there is none.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any
from uuid import UUID

import psycopg

from agent_hub.credentials import records
from agent_hub.credentials.records import (
    IDENTITY_COLUMNS,
    PERSONAL_RULES,
    Author,
    Change,
    Identity,
    identity_of,
    record_json,
)
from agent_hub.crypto.encoding import format_time
from agent_hub.errors import HubError

Connection = psycopg.Connection[Any]


def meta(identity: Identity, wg: UUID | None) -> dict[str, Any]:
    """The `personal_rules_meta` object."""
    return {
        "id": str(identity.id),
        "owner_id": str(identity.owner.id),
        "primary": identity.primary,
        "wg": None if wg is None else str(wg),
        "version": identity.version,
        "epoch": identity.epoch,
        "created_at": format_time(identity.created_at),
        "updated_at": format_time(identity.updated_at),
    }


def rows_for(connection: Connection, user: UUID) -> list[dict[str, Any]]:
    """`GET /v1/me/personal-rules` (module docstring)."""
    uses = dict(
        connection.execute(
            "SELECT credential_id, wg_id FROM hub.personal_rules_use WHERE owner_id = %s", (user,)
        ).fetchall()
    )
    rows = connection.execute(
        f"SELECT {IDENTITY_COLUMNS} FROM hub.credential WHERE owner_id = %s AND kind = %s"
        " ORDER BY updated_at DESC, id DESC",
        (user, PERSONAL_RULES),
    ).fetchall()
    return [meta(identity, uses.get(identity.id)) for identity in map(identity_of, rows)]


def _wg_of(connection: Connection, record_id: UUID) -> UUID | None:
    row = connection.execute(
        "SELECT wg_id FROM hub.personal_rules_use WHERE credential_id = %s", (record_id,)
    ).fetchone()
    return None if row is None else row[0]


def own(connection: Connection, record_id: UUID, user: UUID) -> tuple[Identity, UUID]:
    """The caller's record of a workgroup with its workgroup, `404 not_found` otherwise."""
    identity = records.load_identity(connection, record_id, PERSONAL_RULES)
    wg = None if identity is None or identity.owner.id != user else _wg_of(connection, record_id)
    if identity is None or wg is None:
        raise HubError("not_found")
    return identity, wg


def answer(identity: Identity, wg: UUID) -> dict[str, Any]:
    """The body of a read of one record."""
    return {
        "owner_id": str(identity.owner.id),
        "wg": str(wg),
        "record": record_json(identity.header_text, identity.ct, identity.sig),
    }


EXPLICIT_ACCESS = (
    "SELECT 1 FROM hub.wg_access a JOIN hub.wg w ON w.id = a.wg_id"
    " JOIN hub.org_member m ON m.org_id = w.org_id AND m.principal_id = a.user_id AND m.removed_seq IS NULL"
    " WHERE a.wg_id = %s AND a.user_id = %s AND a.revoked_seq IS NULL AND NOT a.inherited"
)


def _explicit_access(connection: Connection, wg: UUID, user: UUID) -> bool:
    """The user holds explicit access to the workgroup (`agent_hub.orgs.rights.wg_access` without the read an org admin
    inherits, as `agent_hub.credentials.eligibility` counts it)."""
    return connection.execute(EXPLICIT_ACCESS, (wg, user)).fetchone() is not None


def _check_slot(connection: Connection, record_id: UUID, user: UUID, wg: UUID) -> None:
    """The ID is no general record and the workgroup has no other record of the user (`409 id_conflict`)."""
    general = connection.execute(
        "SELECT 1 FROM hub.credential WHERE id = %s AND kind = %s AND is_primary", (record_id, PERSONAL_RULES)
    ).fetchone()
    other = connection.execute(
        "SELECT 1 FROM hub.personal_rules_use WHERE owner_id = %s AND wg_id = %s AND credential_id <> %s",
        (user, wg, record_id),
    ).fetchone()
    if general is not None or other is not None:
        raise HubError("id_conflict")


def put(
    connection: Connection,
    *,
    user: UUID,
    record_id: UUID,
    record: dict[str, Any],
    expected_version: int,
    wg: UUID,
    author: Author,
    now: datetime,
    root_key: bytes,
) -> Change:
    """`PUT /v1/personal-rules/{id}` (module docstring)."""
    records.lock_owner(connection, user)
    if not _explicit_access(connection, wg, user):
        raise HubError("forbidden")
    _check_slot(connection, record_id, user, wg)
    stored = connection.execute(
        "SELECT version FROM hub.credential WHERE id = %s AND owner_id = %s AND kind = %s",
        (record_id, user, PERSONAL_RULES),
    ).fetchone()
    change = records.put_identity(
        connection,
        owner=records.Owner(user, records.USER),
        record_id=record_id,
        record=record,
        expected_version=expected_version,
        author=author,
        now=now,
        root_key=root_key,
        kind=PERSONAL_RULES,
        wg=wg,
    )
    if stored is not None and change.version == stored[0]:
        # The repeat of the stored bytes changed nothing; under another workgroup it would move the mirror without an
        # audit and a notice.
        if _wg_of(connection, record_id) != wg:
            raise HubError("id_conflict")
        return change
    connection.execute(
        "INSERT INTO hub.personal_rules_use (credential_id, owner_id, wg_id, set_at) VALUES (%s, %s, %s, %s)"
        " ON CONFLICT (credential_id) DO UPDATE SET wg_id = EXCLUDED.wg_id, set_at = EXCLUDED.set_at",
        (record_id, user, wg, now),
    )
    return change


def delete(connection: Connection, record_id: UUID, user: UUID, *, now: datetime, root_key: bytes) -> Change:
    """`DELETE /v1/personal-rules/{id}` (module docstring)."""
    identity, wg = own(connection, record_id, user)
    actor = Author(id=user, kind="user", sig_public=b"")
    return records.delete_identity(connection, identity, actor=actor, now=now, root_key=root_key, wg=wg)


FOR_DEVICE = (
    f"SELECT {', '.join('c.' + column.strip() for column in IDENTITY_COLUMNS.split(','))}"
    " FROM hub.personal_rules_use u JOIN hub.credential c ON c.id = u.credential_id"
    " WHERE u.owner_id = %s AND u.wg_id = %s"
)


def for_device(connection: Connection, owner: UUID, wg: UUID) -> dict[str, Any] | None:
    """The owner's record of the workgroup (module docstring)."""
    row = connection.execute(FOR_DEVICE, (owner, wg)).fetchone()
    if row is None:
        return None
    identity = identity_of(row)
    return {"id": str(identity.id), **answer(identity, wg)}
