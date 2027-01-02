"""Merge grants (ADR-1660 section 1): deny by default.

A grant of a workgroup lets exactly one person request merges of pull requests of exactly one repository into exactly
one base until its optional end. No membership, GitHub permission, wildcard or other grant grants it. A release
base (`staging`, `main`) needs `release` true, and `release` true names only a release base. An admin or a live merge
manager of the organization sets and revokes a grant (`managers`, owner decisions of 2026-12-18 and 2026-12-29;
everybody else is refused `403 forbidden` with the reason `not_merge_manager`), never a session (`403
mode_needs_instruction`); a grant is revoked, never deleted (rule E-66), and both steps are audited (`AUDIT_SET`,
`AUDIT_REVOKE`). A grant stays valid when its setter stops being a manager.

An active admin of the organization needs no grant for their own request into a base that is no release branch
(`admin_merges`, ADR-1660, amendment of 2026-12-29): an admin could always give themself every grant, so the grant
added two steps and no protection. For the same reason they need no `wg:write` of their own in the workgroup
(`may_ask`). A session acting for an admin keeps asking under a grant (`requests.for_task`).
"""

from __future__ import annotations

from datetime import datetime
from typing import Any, cast
from uuid import UUID

import psycopg

from agent_hub import repo_names
from agent_hub.audit.chain import AuditRow, append_audit
from agent_hub.audit.recorder import unchanged
from agent_hub.crypto.encoding import format_time
from agent_hub.crypto.ids import uuid7
from agent_hub.errors import HubError
from agent_hub.merging import ENDED_SHOWN, is_release, managers, pages
from agent_hub.orgs import rights
from agent_hub.workflowruns import releasebranches

Connection = psycopg.Connection[Any]
AUDIT_SET, AUDIT_REVOKE = "workgroup.merge_grant", "workgroup.merge_grant_revoke"
MAX_OPEN = 200
"""At most this many open grants per workgroup (`request_invalid` beyond)."""
_COLUMNS = "id, person_id, repo, base, release, until, set_by, set_at, revoked_by, revoked_at"
_LIST = (
    f"(SELECT {_COLUMNS} FROM hub.merge_grant WHERE wg_id = %(wg)s AND revoked_at IS NULL)"
    f" UNION ALL (SELECT {_COLUMNS} FROM hub.merge_grant WHERE wg_id = %(wg)s AND revoked_at IS NOT NULL"
    " ORDER BY set_at DESC, id DESC LIMIT %(ended)s) ORDER BY set_at DESC, id DESC"
)
STATES = ("open", "revoked")
"""The values of `state`: the open grants, also those whose end passed, and the revoked ones."""
KIND = pages.Kind(
    "hub.merge_grant", _COLUMNS, "wg_id = %(scope)s", "set_at", "revoked_at IS NULL", "revoked_at IS NOT NULL", few=True
)
_ONLY_PERSON = " AND person_id = %(person)s"
"""Only the grants of one person; the open ones by the index `merge_grant_open`."""
_ONE = f"SELECT {_COLUMNS} FROM hub.merge_grant WHERE id = %s AND wg_id = %s"
"""One grant of a workgroup; `revoke` reads it, then locks it `FOR UPDATE` (a module constant, so the row-lock scan of
`tests/platform/hub/contexts/test_row_locks.py` sees the table it locks)."""
COVERING = (
    "SELECT id FROM hub.merge_grant WHERE wg_id = %(wg)s AND person_id = %(person)s AND repo = %(repo)s"
    " AND base = %(base)s AND revoked_at IS NULL AND (until IS NULL OR until > %(now)s) ORDER BY set_at, id LIMIT 1"
)
"""The oldest open grant that covers a person's request into a repository and base at a time."""
STILL_COVERS = (
    "SELECT 1 FROM hub.merge_grant WHERE id = %(grant)s AND wg_id = %(wg)s AND person_id = %(person)s"
    " AND repo = %(repo)s AND base = %(base)s AND revoked_at IS NULL AND (until IS NULL OR until > %(now)s)"
)


def _view(row: tuple[Any, ...]) -> dict[str, Any]:
    ident, person, repo, base, release, until, set_by, set_at, revoked_by, revoked_at = row
    return {
        "id": str(ident),
        "person_id": str(person),
        "repo": repo,
        "base": base,
        "release": bool(release),
        "until": None if until is None else format_time(until),
        "set_by": str(set_by),
        "set_at": format_time(set_at),
        "revoked_by": None if revoked_by is None else str(revoked_by),
        "revoked_at": None if revoked_at is None else format_time(revoked_at),
    }


def only_person(person: UUID) -> tuple[str, dict[str, Any]]:
    """The condition of `pages.Asked.only` for the grants of one person, and its parameters."""
    return _ONLY_PERSON, {"person": person}


def list_grants(connection: Connection, user: UUID, wg: UUID, page: pages.Asked | None = None) -> dict[str, Any]:
    """`GET /v1/workgroups/{wg}/merge-grants` (`wg:read`): every open grant and the newest revoked ones, or with `page`
    one page of the grants it asks for (`pages`); `can_manage` says whether the caller manages the merges of the
    workgroup's organization (`managers.manages`)."""
    rights.require(connection, user, rights.WG_READ, wg_id=wg)
    can_manage = managers.manages(connection, wg, user)
    if page is not None:
        found, extra = pages.read(connection, KIND, wg, page)
        return {"grants": [_view(row) for row in found], "can_manage": can_manage, **extra}
    rows = connection.execute(_LIST, {"wg": wg, "ended": ENDED_SHOWN + 1}).fetchall()
    ended = [row for row in rows if row[-1] is not None]
    cut = len(ended) > ENDED_SHOWN
    dropped = ended[-1] if cut else None
    return {"grants": [_view(row) for row in rows if row is not dropped], "cut": cut, "can_manage": can_manage}


def manager_of(connection: Connection, user: UUID, wg: UUID, *, session: bool) -> UUID:
    """The organization of the workgroup after the checks every change of a grant passes: an active member of it, a
    person and no session, an admin or a live merge manager of it (`managers.require`), a workgroup that is not
    archived."""
    org = rights.wg_org(connection, wg)
    if org is None:
        raise HubError("not_found")
    managers.require(connection, user, org, session=session)
    if rights.wg_archived(connection, wg):
        raise HubError("forbidden")
    return org


def _member(connection: Connection, org: UUID, person: UUID) -> bool:
    row = connection.execute(
        "SELECT 1 FROM hub.org_member WHERE org_id = %s AND principal_id = %s AND kind = 'user'"
        " AND removed_seq IS NULL",
        (org, person),
    ).fetchone()
    return row is not None


def _audit(
    connection: Connection, action: str, grant: dict[str, Any], *, user: UUID, org: UUID, wg: UUID, now: datetime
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
            wg_id=wg,
            target_kind="merge_grant",
            target_id=grant["id"],
            # no repository or branch name in the audit (02-data-model.md section 2.9): the grant's record names them
            detail={"person_id": grant["person_id"], "release": grant["release"], "until": grant["until"]},
        ),
    )


def create(
    connection: Connection,
    user: UUID,
    wg: UUID,
    *,
    person: UUID,
    repo: str,
    base: str,
    release: bool,
    until: datetime | None,
    now: datetime,
    session: bool = False,
) -> dict[str, Any]:
    """`POST /v1/workgroups/{wg}/merge-grants` (module docstring); the same open grant again changes nothing."""
    org = manager_of(connection, user, wg, session=session)
    name = repo_names.present(repo)  # its form the route's model has checked (`models.GrantRequest`, `Repo`)
    if release != is_release(base):
        raise HubError("request_invalid", detail={"pointers": ["/release"]})
    if until is not None and until <= now:
        raise HubError("request_invalid", detail={"pointers": ["/until"]})
    if not _member(connection, org, person):
        raise HubError("request_invalid", detail={"pointers": ["/person_id"]})
    connection.execute("SELECT pg_catalog.pg_advisory_xact_lock(hashtextextended(%s::text, 1660))", (str(wg),))
    same = connection.execute(
        f"SELECT {_COLUMNS} FROM hub.merge_grant WHERE wg_id = %s AND person_id = %s AND repo = %s AND base = %s"
        " AND until IS NOT DISTINCT FROM %s AND revoked_at IS NULL",
        (wg, person, name, base, until),
    ).fetchone()
    if same is not None:
        unchanged()
        return _view(same)
    [count] = cast(
        tuple[int],
        connection.execute(
            "SELECT count(*) FROM hub.merge_grant WHERE wg_id = %s AND revoked_at IS NULL", (wg,)
        ).fetchone(),
    )
    if count >= MAX_OPEN:
        raise HubError("request_invalid", detail={"pointers": [""]})
    row = connection.execute(
        "INSERT INTO hub.merge_grant (id, org_id, wg_id, person_id, repo, base, release, until, set_by, set_at)"
        f" VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s) RETURNING {_COLUMNS}",
        (UUID(uuid7(int(now.timestamp() * 1000))), org, wg, person, name, base, release, until, user, now),
    ).fetchone()
    grant = _view(cast(tuple[Any, ...], row))
    _audit(connection, AUDIT_SET, grant, user=user, org=org, wg=wg, now=now)
    return grant


def revoke(
    connection: Connection, user: UUID, wg: UUID, grant_id: UUID, *, now: datetime, session: bool = False
) -> dict[str, Any]:
    """`POST /v1/workgroups/{wg}/merge-grants/{grant}/revoke`: a revoked grant stays revoked. A queued request it
    covered is refused by the executor before its write (`grant_revoked`, ADR-1660 section 4).

    A grant the read finds revoked is answered from that read without a row lock: the lock made the repetition a write
    transaction with a durable commit of its own that changed nothing (ADR-1191 section 4). Only a grant to revoke is
    locked and read again, so one revoked between the two reads stays as it is."""
    org = manager_of(connection, user, wg, session=session)
    row = connection.execute(_ONE, (grant_id, wg)).fetchone()
    if row is None:
        raise HubError("not_found")
    if row[-1] is not None:
        unchanged()
        return _view(row)
    row = cast(tuple[Any, ...], connection.execute(f"{_ONE} FOR UPDATE", (grant_id, wg)).fetchone())  # never deleted
    if row[-1] is not None:
        unchanged()  # revoked between the read and the lock
        return _view(row)
    revoked = connection.execute(
        f"UPDATE hub.merge_grant SET revoked_by = %s, revoked_at = %s WHERE id = %s RETURNING {_COLUMNS}",
        (user, now, grant_id),
    ).fetchone()
    grant = _view(cast(tuple[Any, ...], revoked))
    _audit(connection, AUDIT_REVOKE, grant, user=user, org=org, wg=wg, now=now)
    return grant


def admin_merges(connection: Connection, org: UUID, person: UUID, base: str) -> bool:
    """`person` asks for a merge into `base` without a grant: an active admin of `org`, and a base that is neither a
    release base (`is_release`) nor one of the organization's release branches (`releasebranches.held`, which holds
    every branch without the setting). At most two rows by their primary keys; the executor asks it again right before
    the write."""
    if is_release(base) or not rights.can(connection, person, rights.ORG_ADMIN, org_id=org):
        return False
    return not releasebranches.held(connection, org, base)


def may_ask(connection: Connection, wg: UUID, person: UUID) -> bool:
    """`person` asks for and cancels merges in the workgroup and sets auto-merge and auto-fix of its linked pull
    requests (`agent_hub.automerge.store.set_link`, `agent_hub.autofix.setting.set_setting`): `wg:write`, or an active
    admin of its organization while the workgroup is not archived (ADR-1660, amendment of 2026-12-29). An admin can
    give themself write access at any time, so the role gains no power here. At most four probes by
    primary keys beside those of `wg:write`; the executor asks it again right before the write of a merge."""
    if rights.can(connection, person, rights.WG_WRITE, wg_id=wg):
        return True
    org = rights.wg_org(connection, wg)
    if org is None or not rights.can(connection, person, rights.ORG_ADMIN, org_id=org):
        return False
    return not rights.wg_archived(connection, wg)


def require_ask(connection: Connection, wg: UUID, person: UUID) -> None:
    """`may_ask`, else the refusal of a write on the workgroup: `403 forbidden`, `404 not_found` for an unknown one."""
    if not may_ask(connection, wg, person):
        raise HubError("not_found" if rights.wg_org(connection, wg) is None else "forbidden")


def covering(connection: Connection, wg: UUID, *, person: UUID, repo: str, base: str, now: datetime) -> UUID | None:
    """The grant that covers `person`'s request into `repo` and `base` at `now`, None when none does."""
    row = connection.execute(COVERING, {"wg": wg, "person": person, "repo": repo, "base": base, "now": now}).fetchone()
    return None if row is None else UUID(str(row[0]))


def still_covers(
    connection: Connection, grant: UUID, *, wg: UUID, person: UUID, repo: str, base: str, now: datetime
) -> bool:
    """The grant a request was pinned to still covers it at `now` (not revoked, not ended, same scope)."""
    params = {"grant": grant, "wg": wg, "person": person, "repo": repo, "base": base, "now": now}
    return connection.execute(STILL_COVERS, params).fetchone() is not None
