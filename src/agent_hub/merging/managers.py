"""Who manages the merges of an organization (ADR-1660, owner decisions of 2026-12-18 and 2026-12-29): the right to set
and revoke merge grants and to freeze and thaw.

Every active admin of the organization has it by the role, so no admin can do what another cannot (amendment of
2026-12-29), and so has a live merge manager who is an active member (`is_manager`); everybody else is refused
`403 forbidden` with the reason `not_merge_manager` (`require`), a session `403 mode_needs_instruction`. The appointment
gives the right to a member who is no admin: an admin of the organization appoints and ends a manager, never a session;
the person must be an active member. A manager is ended, never deleted (rule E-66), and both steps are audited
(`AUDIT_SET`, `AUDIT_END`). Ending a manager ends no grant the manager set: the executor's checks of a queued request do
not ask who set its grant (ADR-1660 section 4).
"""

from __future__ import annotations

from datetime import datetime
from typing import Any, cast
from uuid import UUID

import psycopg

from agent_hub.audit.chain import AuditRow, append_audit
from agent_hub.audit.recorder import unchanged
from agent_hub.crypto.encoding import format_time
from agent_hub.crypto.ids import uuid7
from agent_hub.errors import HubError
from agent_hub.merging import ENDED_SHOWN, pages
from agent_hub.orgs import rights

Connection = psycopg.Connection[Any]
AUDIT_SET, AUDIT_END = "org.merge_manager", "org.merge_manager_end"
MAX_LIVE = 100
"""At most this many live merge managers per organization (`request_invalid` beyond)."""
NOT_MANAGER = {"reason": "not_merge_manager"}
"""The detail of the refusal of a grant or freeze change by a person who is neither an admin nor a merge manager."""
_COLUMNS = "id, person_id, set_by, set_at, ended_by, ended_at"
_LIST = (
    f"(SELECT {_COLUMNS} FROM hub.merge_manager WHERE org_id = %(org)s AND ended_at IS NULL)"
    f" UNION ALL (SELECT {_COLUMNS} FROM hub.merge_manager WHERE org_id = %(org)s AND ended_at IS NOT NULL"
    " ORDER BY set_at DESC, id DESC LIMIT %(ended)s) ORDER BY set_at DESC, id DESC"
)
STATES = ("live", "ended")
"""The values of `state`: the live managers and the ended ones."""
KIND = pages.Kind(
    "hub.merge_manager", _COLUMNS, "org_id = %(scope)s", "set_at", "ended_at IS NULL", "ended_at IS NOT NULL", few=True
)
_RIGHT = (
    " AND m.kind = 'user' AND m.removed_seq IS NULL AND (m.role = 'admin' OR EXISTS (SELECT 1 FROM hub.merge_manager g"
    " WHERE g.org_id = m.org_id AND g.person_id = m.principal_id AND g.ended_at IS NULL))"
)
"""The active member `m` is an admin or a live merge manager: the membership by its key, then one probe of the unique
index of the live managers."""
IS_MANAGER = f"SELECT 1 FROM hub.org_member m WHERE m.org_id = %s AND m.principal_id = %s{_RIGHT}"
"""The person manages the merges of the organization (module docstring)."""
MANAGES = (
    "SELECT EXISTS (SELECT 1 FROM hub.org_member m WHERE m.org_id = w.org_id AND m.principal_id = %s"
    f"{_RIGHT}) FROM hub.wg w WHERE w.id = %s"
)
"""`IS_MANAGER` for the organization of a workgroup, in one statement."""


def _view(row: tuple[Any, ...]) -> dict[str, Any]:
    ident, person, set_by, set_at, ended_by, ended_at = row
    return {
        "id": str(ident),
        "person_id": str(person),
        "set_by": str(set_by),
        "set_at": format_time(set_at),
        "ended_by": None if ended_by is None else str(ended_by),
        "ended_at": None if ended_at is None else format_time(ended_at),
    }


def is_manager(connection: Connection, org: UUID, person: UUID) -> bool:
    """`person` manages the merges of `org`: an active admin, or a live merge manager and active member
    (`can_manage`)."""
    return connection.execute(IS_MANAGER, (org, person)).fetchone() is not None


def manages(connection: Connection, wg: UUID, person: UUID) -> bool:
    """`is_manager` for the organization of the workgroup `wg`; False for an unknown workgroup."""
    row = connection.execute(MANAGES, (person, wg)).fetchone()
    return row is not None and bool(row[0])


def require(connection: Connection, user: UUID, org: UUID, *, session: bool) -> None:
    """The checks every change of a grant or of the freeze passes: an active member of the organization (`403` or
    `404` as `rights.require` answers a write), a person and no session (`403 mode_needs_instruction`), and an admin or
    a live merge manager (`403 forbidden` with the reason `not_merge_manager`)."""
    rights.require(connection, user, rights.ORG_MEMBER, org_id=org, write=True)
    if session:
        raise HubError("mode_needs_instruction")
    if not is_manager(connection, org, user):
        raise HubError("forbidden", detail=dict(NOT_MANAGER))


def list_managers(connection: Connection, user: UUID, org: UUID, page: pages.Asked | None = None) -> dict[str, Any]:
    """`GET /v1/orgs/{org}/merge-managers` (`org:member`): every live manager and the newest ended ones, newest first,
    or with `page` one page of the managers it asks for (`pages`); `can_manage` says whether the caller manages merges
    (`is_manager`), also as an admin the list does not name."""
    rights.require(connection, user, rights.ORG_MEMBER, org_id=org)
    if page is not None:
        found, extra = pages.read(connection, KIND, org, page)
        return {"managers": [_view(row) for row in found], "can_manage": is_manager(connection, org, user), **extra}
    rows = connection.execute(_LIST, {"org": org, "ended": ENDED_SHOWN + 1}).fetchall()
    ended = [row for row in rows if row[-1] is not None]
    cut = len(ended) > ENDED_SHOWN
    dropped = ended[-1] if cut else None
    return {
        "managers": [_view(row) for row in rows if row is not dropped],
        "cut": cut,
        "can_manage": is_manager(connection, org, user),
    }


def _admin(connection: Connection, user: UUID, org: UUID, *, session: bool) -> None:
    rights.require(connection, user, rights.ORG_ADMIN, org_id=org, write=True)
    if session:
        raise HubError("mode_needs_instruction")


def _member(connection: Connection, org: UUID, person: UUID) -> bool:
    row = connection.execute(
        "SELECT 1 FROM hub.org_member WHERE org_id = %s AND principal_id = %s AND kind = 'user'"
        " AND removed_seq IS NULL",
        (org, person),
    ).fetchone()
    return row is not None


def _audit(
    connection: Connection, action: str, manager: dict[str, Any], *, user: UUID, org: UUID, now: datetime
) -> None:
    append_audit(
        connection,
        AuditRow(
            at=now,
            actor_kind="user",
            actor_id=user,
            action=action,
            result="ok",
            org_id=org,
            target_kind="merge_manager",
            target_id=manager["id"],
            detail={"person_id": manager["person_id"]},
        ),
    )


def appoint(
    connection: Connection, user: UUID, org: UUID, *, person: UUID, now: datetime, session: bool = False
) -> dict[str, Any]:
    """`POST /v1/orgs/{org}/merge-managers` (`org:admin`, never a session): the person, an active member, becomes a
    live merge manager; the same live manager again changes nothing."""
    _admin(connection, user, org, session=session)
    if not _member(connection, org, person):
        raise HubError("request_invalid", detail={"pointers": ["/person_id"]})
    live = f"SELECT {_COLUMNS} FROM hub.merge_manager WHERE org_id = %s AND person_id = %s AND ended_at IS NULL"
    # the same live manager again is answered before the organization's lock, so a repeat never waits for another
    # appointment's commit (#1762); a new one takes the lock and reads again
    same = connection.execute(live, (org, person)).fetchone()
    if same is None:
        connection.execute("SELECT pg_catalog.pg_advisory_xact_lock(hashtextextended(%s::text, 16601))", (str(org),))
        same = connection.execute(live, (org, person)).fetchone()
    if same is not None:
        unchanged()
        return _view(same)
    [count] = cast(
        tuple[int],
        connection.execute(
            "SELECT count(*) FROM hub.merge_manager WHERE org_id = %s AND ended_at IS NULL", (org,)
        ).fetchone(),
    )
    if count >= MAX_LIVE:
        raise HubError("request_invalid", detail={"pointers": [""]})
    row = connection.execute(
        "INSERT INTO hub.merge_manager (id, org_id, person_id, set_by, set_at) VALUES (%s, %s, %s, %s, %s)"
        f" RETURNING {_COLUMNS}",
        (UUID(uuid7(int(now.timestamp() * 1000))), org, person, user, now),
    ).fetchone()
    manager = _view(cast(tuple[Any, ...], row))
    _audit(connection, AUDIT_SET, manager, user=user, org=org, now=now)
    return manager


def end(
    connection: Connection, user: UUID, org: UUID, manager_id: UUID, *, now: datetime, session: bool = False
) -> dict[str, Any]:
    """`POST /v1/orgs/{org}/merge-managers/{manager}/end` (`org:admin`, never a session): the manager loses the right at
    once, unless the person has it as an admin; an ended manager stays ended, and the grants the manager set stay as
    they are."""
    _admin(connection, user, org, session=session)
    found = f"SELECT {_COLUMNS} FROM hub.merge_manager WHERE id = %s AND org_id = %s"
    # an ended manager is answered from an unlocked read: no row lock, so the transaction gets no ID and its commit
    # waits for no flush of the write-ahead log (#1762, as #1748); only a live one is read again locked before the end
    row = connection.execute(found, (manager_id, org)).fetchone()
    if row is None:
        raise HubError("not_found")
    if row[-1] is None:
        row = connection.execute(found + " FOR UPDATE", (manager_id, org)).fetchone()
    if row is not None and row[-1] is not None:  # ended before, or by a request that committed while this one waited
        unchanged()
        return _view(row)
    ended = connection.execute(
        f"UPDATE hub.merge_manager SET ended_by = %s, ended_at = %s WHERE id = %s RETURNING {_COLUMNS}",
        (user, now, manager_id),
    ).fetchone()
    manager = _view(cast(tuple[Any, ...], ended))
    _audit(connection, AUDIT_END, manager, user=user, org=org, now=now)
    return manager
