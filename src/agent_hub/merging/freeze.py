"""The merge freeze of an organization (ADR-1660 section 6): the emergency stop of every merge at once.

While frozen the executor claims nothing, a new merge request is refused `409 conflict` with the reason `frozen`, and
queued requests wait; a running request checks the freeze right before its write. An admin or a live merge manager of
the organization freezes and thaws (`managers`, owner decisions of 2026-12-18 and 2026-12-29; everybody else is refused
`403 forbidden` with the reason `not_merge_manager`), never a session (`403 mode_needs_instruction`); both are audited
(`AUDIT`). The row is updated, never
deleted (rule E-66). It holds no text: why it was frozen is said where people talk, not in a plaintext column.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any
from uuid import UUID

import psycopg

from agent_hub.audit.chain import AuditRow, append_audit
from agent_hub.audit.recorder import unchanged
from agent_hub.crypto.encoding import format_time
from agent_hub.merging import managers
from agent_hub.orgs import rights

Connection = psycopg.Connection[Any]
AUDIT = "org.merge_freeze"
_COLUMNS = "frozen, set_by, set_at"
_ONE = f"SELECT {_COLUMNS} FROM hub.merge_freeze WHERE org_id = %s"
"""The organization's freeze row; `put` reads it, then locks it `FOR UPDATE` (a module constant, so the row-lock scan of
`tests/platform/hub/contexts/test_row_locks.py` sees the table it locks)."""


def _view(row: tuple[Any, ...] | None) -> dict[str, Any]:
    if row is None:
        return {"frozen": False, "set_by": None, "set_at": None}
    frozen_, set_by, set_at = row
    return {"frozen": bool(frozen_), "set_by": str(set_by), "set_at": format_time(set_at)}


def frozen(connection: Connection, org: UUID) -> bool:
    """The organization's merges are frozen."""
    row = connection.execute("SELECT frozen FROM hub.merge_freeze WHERE org_id = %s", (org,)).fetchone()
    return row is not None and bool(row[0])


def get(connection: Connection, user: UUID, org: UUID) -> dict[str, Any]:
    """`GET /v1/orgs/{org}/merge-freeze` (`org:member`); `can_manage` says whether the caller manages the merges
    of the organization (`managers.is_manager`)."""
    rights.require(connection, user, rights.ORG_MEMBER, org_id=org)
    row = connection.execute(f"SELECT {_COLUMNS} FROM hub.merge_freeze WHERE org_id = %s", (org,)).fetchone()
    return {**_view(row), "can_manage": managers.is_manager(connection, org, user)}


def _same(row: tuple[Any, ...] | None, frozen_: bool) -> bool:
    """The organization's freeze `row` (None: never set, so not frozen) has the state `frozen_` already."""
    return (row is None and not frozen_) or (row is not None and bool(row[0]) == frozen_)


def put(
    connection: Connection, user: UUID, org: UUID, *, frozen_: bool, now: datetime, session: bool = False
) -> dict[str, Any]:
    """`PUT /v1/orgs/{org}/merge-freeze` (an active admin or a live merge manager, `managers.require`; never a
    session); the same state again changes nothing.

    The same state is answered from a read without a row lock: the lock made the repetition a write transaction with a
    durable commit of its own that changed nothing (ADR-1191 section 4). Only a change is locked and read again, so a
    state another request set between the two reads stays as it is.

    An organization without a row has nothing to lock: its first freeze inserts the row only if no other request
    inserted it meanwhile (`ON CONFLICT DO NOTHING`, which waits for that request's commit as the lock would). If one
    did, the row is locked and read again like any other, so two first freezes at the same time write once and audit
    once, and the later one is answered unchanged with the row the first one wrote (Review 2 of #1729)."""
    managers.require(connection, user, org, session=session)
    row = connection.execute(_ONE, (org,)).fetchone()
    if _same(row, frozen_):
        unchanged()
        return _view(row)
    row = connection.execute(f"{_ONE} FOR UPDATE", (org,)).fetchone()
    written = None
    if row is None:  # the first freeze of the organization, unless another one inserts its row now
        written = connection.execute(
            "INSERT INTO hub.merge_freeze (org_id, frozen, set_by, set_at) VALUES (%s, %s, %s, %s)"
            f" ON CONFLICT (org_id) DO NOTHING RETURNING {_COLUMNS}",
            (org, frozen_, user, now),
        ).fetchone()
        if written is None:  # another first freeze committed its row: lock and read it
            row = connection.execute(f"{_ONE} FOR UPDATE", (org,)).fetchone()
    if written is None:
        if _same(row, frozen_):
            unchanged()  # set between the read and the lock
            return _view(row)
        written = connection.execute(
            f"UPDATE hub.merge_freeze SET frozen = %s, set_by = %s, set_at = %s WHERE org_id = %s RETURNING {_COLUMNS}",
            (frozen_, user, now, org),
        ).fetchone()
    append_audit(
        connection,
        AuditRow(
            at=now,
            actor_kind="user",
            actor_id=user,
            action=AUDIT,
            result="ok",
            org_id=org,
            target_kind="org",
            target_id=str(org),
            detail={"frozen": frozen_},
        ),
    )
    return _view(written)
