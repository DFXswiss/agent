"""Who owns the tasks the hub creates to repair a red branch of a repository (`hub.core_branch_repair_owner`, ADR-4983,
point 4).

The work runs on the accounts of the owner, so an admin names only themself, with a workgroup they may write in, or
takes the setting back. Without it the owner of the task behind a pull request owns the task (`orders`). The setting and
the repairs follow one rule: a listed repository the hub coordinates (`store.DUE`).
"""

from __future__ import annotations

from datetime import datetime
from typing import Any, LiteralString, cast
from uuid import UUID

from agent_hub import repo_names
from agent_hub.audit.chain import AuditRow, append_audit
from agent_hub.audit.recorder import unchanged
from agent_hub.errors import HubError
from agent_hub.orgs import rights
from agent_hub.redrepair.case import Connection

AUDIT = "org.repair_owner"
_REPO: LiteralString = (
    "SELECT id, full_name FROM hub.core_repo WHERE org_id = %s AND lower(full_name) = lower(%s)"
    " AND unlisted_at IS NULL AND coordinated"
)
_OWNER: LiteralString = "SELECT owner_id, wg_id FROM hub.core_branch_repair_owner WHERE repo_id = %s"
_PUT: LiteralString = (
    "INSERT INTO hub.core_branch_repair_owner (repo_id, org_id, owner_id, wg_id, set_by, set_at)"
    " VALUES (%s, %s, %s, %s, %s, %s) ON CONFLICT (repo_id) DO UPDATE SET owner_id = EXCLUDED.owner_id,"
    " wg_id = EXCLUDED.wg_id, set_by = EXCLUDED.set_by, set_at = EXCLUDED.set_at"
)


def owner_of(connection: Connection, repo_id: UUID) -> tuple[UUID, UUID] | None:
    """The owner and the workgroup set for the repository."""
    row = connection.execute(_OWNER, (repo_id,)).fetchone()
    return None if row is None or row[0] is None else cast(tuple[UUID, UUID], row)


def put(
    connection: Connection, org: UUID, user: UUID, repo: str, wg_id: UUID | None, *, now: datetime
) -> dict[str, Any]:
    """Name `user` with the workgroup `wg_id`, or nobody without one; the caller checked that `user` is an admin of the
    organization. An unchanged setting writes nothing."""
    found = connection.execute(_REPO, (org, repo_names.present(repo))).fetchone()
    if found is None:
        raise HubError("not_found")
    if wg_id is not None:
        if rights.wg_org(connection, wg_id) != org:
            raise HubError("not_found")
        rights.require(connection, user, rights.WG_WRITE, wg_id=wg_id, write=True)
    owner = None if wg_id is None else user
    answer = {
        "repo": str(found[1]),
        "owner_id": None if owner is None else str(owner),
        "wg_id": None if wg_id is None else str(wg_id),
    }
    before = connection.execute(_OWNER + " FOR UPDATE", (found[0],)).fetchone() or (None, None)
    if tuple(before) == (owner, wg_id):
        unchanged()
        return answer
    connection.execute(_PUT, (found[0], org, owner, wg_id, user, now))
    append_audit(
        connection,
        AuditRow(
            at=now,
            actor_kind="user",
            actor_id=user,
            action=AUDIT,
            result="ok",
            org_id=org,
            wg_id=wg_id,
            target_kind="core_repo",
            target_id=str(found[0]),
            detail={"step": "cleared" if owner is None else "set"},
        ),
    )
    return answer
