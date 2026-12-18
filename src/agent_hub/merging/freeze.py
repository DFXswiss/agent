"""The merge freeze of an organization (ADR-1660 section 6): the emergency stop of every merge at once.

While frozen the executor claims nothing, a new merge request is refused `409 conflict` with the reason `frozen`, and
queued requests wait; a running request checks the freeze right before its write. An admin of the organization freezes
and thaws, never a session (`403 mode_needs_instruction`); both are audited (`AUDIT`). The row is updated, never
deleted (rule E-66).
"""

from __future__ import annotations

from datetime import datetime
from typing import Any
from uuid import UUID

import psycopg

from agent_hub.audit.chain import AuditRow, append_audit
from agent_hub.audit.recorder import unchanged
from agent_hub.crypto.encoding import format_time
from agent_hub.errors import HubError
from agent_hub.orgs import rights

Connection = psycopg.Connection[Any]
AUDIT = "org.merge_freeze"
_COLUMNS = "frozen, reason, set_by, set_at"


def _view(row: tuple[Any, ...] | None) -> dict[str, Any]:
    if row is None:
        return {"frozen": False, "reason": None, "set_by": None, "set_at": None}
    frozen_, reason, set_by, set_at = row
    return {"frozen": bool(frozen_), "reason": reason, "set_by": str(set_by), "set_at": format_time(set_at)}


def frozen(connection: Connection, org: UUID) -> bool:
    """The organization's merges are frozen."""
    row = connection.execute("SELECT frozen FROM hub.merge_freeze WHERE org_id = %s", (org,)).fetchone()
    return row is not None and bool(row[0])


def get(connection: Connection, user: UUID, org: UUID) -> dict[str, Any]:
    """`GET /v1/orgs/{org}/merge-freeze` (`org:member`)."""
    rights.require(connection, user, rights.ORG_MEMBER, org_id=org)
    row = connection.execute(f"SELECT {_COLUMNS} FROM hub.merge_freeze WHERE org_id = %s", (org,)).fetchone()
    return _view(row)


def put(
    connection: Connection,
    user: UUID,
    org: UUID,
    *,
    frozen_: bool,
    reason: str | None,
    now: datetime,
    session: bool = False,
) -> dict[str, Any]:
    """`PUT /v1/orgs/{org}/merge-freeze` (`org:admin`, never a session); the same state again changes nothing."""
    rights.require(connection, user, rights.ORG_ADMIN, org_id=org, write=True)
    if session:
        raise HubError("mode_needs_instruction")
    row = connection.execute(f"SELECT {_COLUMNS} FROM hub.merge_freeze WHERE org_id = %s FOR UPDATE", (org,)).fetchone()
    if (row is None and not frozen_) or (row is not None and bool(row[0]) == frozen_ and row[1] == reason):
        unchanged()
        return _view(row)
    written = connection.execute(
        "INSERT INTO hub.merge_freeze (org_id, frozen, reason, set_by, set_at) VALUES (%s, %s, %s, %s, %s)"
        " ON CONFLICT (org_id) DO UPDATE SET frozen = EXCLUDED.frozen, reason = EXCLUDED.reason,"
        f" set_by = EXCLUDED.set_by, set_at = EXCLUDED.set_at RETURNING {_COLUMNS}",
        (org, frozen_, reason, user, now),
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
