"""Visibility, usability, defaults and the feature gate of GitHub identities at the hub (ADR-078; 03-api.md 4.8).

An identity is a `github` credential record (`agent_hub.credentials.records`), named by its record ID. The hub never
sees a login or token; it knows owner, owner kind, the primary mark and which record a task, session, default or
operation names.

- **Visible** to a user (`GET /v1/github-identities/{id}`, the list): an own record, or a company record (owner an
  organization) of an organization in which the user is an active member (admin or member). Anything else is
  `404 not_found`, so the existence of another person's record does not leak. A member may read the ciphertext of a
  company record; only the organization's devices hold its key (KM-35).
- **Usable** by a human for an operation of a task in organization O (the hub's lenient form of ADR-078 section 2
  and ADR-113): an own record of the human, or - only while O is no private organization - a company record of an
  organization in which the human is an active member. A **task choice** of a company record (`usable_by` with
  `wg_id`) also needs the record to be of O and enabled for the task's workgroup (`github_enablement`). The runner
  applies the strict rule (own; the task's organization, enabled for the workgroup; the operator's organization; never
  a company record in a private organization) from its verified logs. The list (`list_for`) serves the result per
  workgroup (`choices`: the records a task may choose and the one "Automatic" acts with), so no client computes it.
- **Enablement** (`github_enablement`, ADR-113 section 2): the workgroups of its organization in which a company record
  may be chosen, be the workgroup's default and act through the organization's default. Set as a whole list by an
  active admin of the owning organization (`set_enablement`; `403 forbidden` otherwise, `404 not_found` for a record
  the caller cannot see); a personal record or a record of a private organization is `403 identity_forbidden`, a
  workgroup of another organization or an archived one `404 not_found`. A workgroup taken off the list loses its
  default when that default names the record. Every change appends `github.enablement` (target the record).
- **Defaults** (`github_default`): one per organization or workgroup, always a company record of that very
  organization (`403 identity_forbidden` otherwise), never in a private organization (`403 identity_forbidden`), and
  for a workgroup enabled for it (`403 identity_forbidden`); set by an active admin of the organization or, for a
  workgroup, by a writer of it (`403 forbidden` otherwise; `404 not_found` for an unknown scope). A default goes away
  with its record (foreign key). Every change appends `github.default` (target the organization or workgroup).
- **Feature gate** (ADR-078 section 3, "Old runners"): a non-null task choice, session choice or default is refused
  with `409 peer_outdated` (`detail.devices`) while an active device assigned to a workgroup of the organization has
  not announced `github.identities` (`agent_hub.device.features`); a non-empty enablement likewise while one has not
  announced `github.enablement` (ADR-113); clearing is always allowed.
- **GitHub App** (ADR-681): a record write may name `app {app_id, slug}`, the public part of a GitHub App the sealed
  record holds - only for a company record (`403 identity_forbidden` for a personal record) of an organization that is
  not private (`403 identity_forbidden`), and only while every active device assigned to a workgroup of the
  organization has announced `github.app` (`409 peer_outdated`). A later version without `app` removes it. The
  metadata and the record answer name it (`app`, null for a record without).
- **Installation** (ADR-1759 section 1): an active admin of the owning organization chooses which installation of the
  record's App, on which GitHub account, the hub acts with for the organization (`set_installation`, the columns
  `installation_id` and `account_id` of `hub.github_app`; both or neither). Only a company record of an organization
  that is not private and that holds an App; a version of the record with another App clears it. Every change appends
  `github.installation` (target the record). The hub's provider of the one App verifies the choice against GitHub in
  the background and mints nothing for an organization without it. With the choice, the admin may name further
  installations of the same App on other GitHub accounts (ADR-2842, the column `further_installations`), through which
  the hub acts for the repositories of those accounts.
- **Head read installation** (ADR-1778 section 9, only while the switch `head_read_installation` is on): with the same
  rights an active admin of the owning organization authorizes, on the same record, one more installation of the same
  App on another GitHub account for the central builds' head read alone (`set_head_read_installation`, the columns
  `head_read_installation_id` and `head_read_account_id`; both or neither, never the record's own chosen installation
  or account, `400 request_invalid`). The chosen installation above is not touched. Every change writes
  `github.head_read_installation` (target the record) through `agent_hub.audit.readwait.record`, and the write log's
  rows of the route wait there too (`readwait.ROUTES`), so no request of it waits for a holder of the global audit lock
  (ADR-1191); the provider verifies it in the background.
"""

from __future__ import annotations

from collections.abc import Iterable
from datetime import datetime
from typing import Any, cast
from uuid import UUID

import psycopg
from psycopg.types.json import Jsonb

from agent_hub.audit import readwait
from agent_hub.audit.chain import AuditRow, append_audit
from agent_hub.audit.recorder import deferred, unchanged
from agent_hub.credentials.eligibility import org_device_ids
from agent_hub.credentials.records import (
    IDENTITY_COLUMNS,
    ORG,
    USER,
    GithubApp,
    Identity,
    Owner,
    github_app,
    identity_of,
    load_identity,
    metas,
)
from agent_hub.crypto.encoding import format_time
from agent_hub.db import kept
from agent_hub.db.arrays import uuid_array
from agent_hub.db.kept import Read
from agent_hub.device.features import GITHUB_APP, GITHUB_ENABLEMENT, GITHUB_IDENTITIES, outdated_devices
from agent_hub.errors import HubError
from agent_hub.orgs import rights

Connection = psycopg.Connection[Any]
SCOPES = frozenset({"org", "wg"})
MEMBER_ROLES = frozenset({"admin", "member"})
MAX_DETAIL_DEVICES = 64
MAX_ENABLED = 1000
"""Workgroups one enablement list names at most (`contracts/api/github-enablement-put.request.json`)."""
MAX_FURTHER = 4
"""The further installations a record names at most (`contracts/api/github-installation-put.request.json`, the check of
migration `20261226102800_github_app_further_installations`)."""
_MEMBER_ORGS = (
    "SELECT org_id FROM hub.org_member WHERE principal_id = %s AND removed_seq IS NULL AND role IN ('admin', 'member')"
)


def is_member(connection: Connection, org_id: UUID | str, user: UUID | str) -> bool:
    """The user is an active member (admin or member) of the organization."""
    return rights.org_role(connection, org_id, user) in MEMBER_ROLES


def visible(connection: Connection, identity: Identity, user: UUID) -> bool:
    """An own record or a company record of an organization in which the user is an active member."""
    if identity.owner.kind == USER:
        return identity.owner.id == user
    return is_member(connection, identity.owner.id, user)


def find_visible(connection: Connection, record_id: UUID, user: UUID) -> Identity:
    """The identity if the user may see it, `404 not_found` otherwise."""
    identity = load_identity(connection, record_id)
    if identity is None or not visible(connection, identity, user):
        raise HubError("not_found")
    return identity


def visible_answer(connection: Connection, record_id: UUID, user: UUID) -> dict[str, Any]:
    """`GET /v1/github-identities/{id}`: the record the user may see with its GitHub App (ADR-681, None without)."""
    identity = find_visible(connection, record_id, user)
    app = github_app(connection, identity.id)
    return {**identity.answer(), "app": None if app is None else app.json()}


def require_app(connection: Connection, owner: Owner, app: GithubApp | None, root_key: bytes) -> None:
    """The App of a record write (module docstring): only a company record of an organization that is not private
    (`403 identity_forbidden`), only while every device of the organization announced `github.app`
    (`409 peer_outdated`); a write without App is always allowed."""
    if app is None:
        return
    if owner.kind != ORG or is_private(connection, owner.id):
        raise HubError("identity_forbidden")
    require_feature(connection, owner.id, root_key, GITHUB_APP)


def is_private(connection: Connection, org_id: UUID | str) -> bool:
    """The organization is a private one (an unknown organization counts as private: nothing is shared there)."""
    row = connection.execute("SELECT private FROM hub.org WHERE id = %s", (org_id,)).fetchone()
    return row is None or bool(row[0])


def is_enabled(connection: Connection, identity_id: UUID | str, wg_id: UUID | str) -> bool:
    """The company record is enabled for the workgroup (`github_enablement`)."""
    row = connection.execute(
        "SELECT 1 FROM hub.github_enablement WHERE identity_id = %s AND wg_id = %s", (identity_id, wg_id)
    ).fetchone()
    return row is not None


def usable_by(
    connection: Connection,
    identity_id: UUID | str,
    human: UUID | str,
    *,
    org_id: UUID | str,
    wg_id: UUID | str | None = None,
) -> bool:
    """The lenient hub rule of ADR-078 section 2 and ADR-113 for a task of `org_id` (module docstring); with `wg_id`
    the rule of a task choice."""
    row = connection.execute(
        "SELECT owner_id, owner_kind FROM hub.credential WHERE id = %s AND kind = 'github'", (identity_id,)
    ).fetchone()
    if row is None:
        return False
    if row[1] == USER:
        return str(row[0]) == str(human)
    if is_private(connection, org_id) or not is_member(connection, row[0], human):
        return False
    return wg_id is None or choosable(row[0], org_id, enabled=is_enabled(connection, identity_id, wg_id))


def choosable(owner: UUID | str, org_id: UUID | str, *, enabled: bool) -> bool:
    """A company record of an organization the human is an active member of, in an organization that is not a private
    one, may be chosen for a task of a workgroup of `org_id`: it is a record of that very organization and enabled for
    the workgroup (the task-choice part of `usable_by`, shared with `choices`)."""
    return str(owner) == str(org_id) and enabled


def _choices(connection: Connection, user: UUID, orgs: list[Any], listed: list[Identity]) -> list[dict[str, Any]]:
    """`choices` of `GET /v1/me/github-identities`: for every workgroup the user has access to in one of the
    organizations it is an active member of (sorted by workgroup), the records a task there may choose (`usable_by`
    with `wg_id`: the own records, then the company records, each in list order - what a task the user owns may
    choose), the records a task of another owner there may choose (`usable_others`: the company records alone, because
    `PUT /v1/tasks/{task}/github-identity` also needs the owner to use them, ADR-628) and the record "Automatic" acts
    with (`automatic`: the workgroup's default, else the organization's, each only while enabled for the workgroup;
    null in a private organization or without such a default, then the task owner's own account acts where the owner
    released it to the workgroup, ADR-636)."""
    wgs = connection.execute(
        "SELECT a.wg_id, w.org_id, o.private FROM hub.wg_access a JOIN hub.wg w ON w.id = a.wg_id"
        " JOIN hub.org o ON o.id = w.org_id"
        " WHERE a.user_id = %s AND a.revoked_seq IS NULL AND w.org_id = ANY(%s::uuid[]) ORDER BY a.wg_id",
        (user, orgs),
    ).fetchall()
    own = [str(item.id) for item in listed if item.owner.kind == USER]
    company = [item for item in listed if item.owner.kind == ORG]
    enabled = {
        (str(identity), str(wg))
        for identity, wg in connection.execute(
            "SELECT identity_id, wg_id FROM hub.github_enablement WHERE identity_id = ANY(%s::uuid[])",
            ([item.id for item in company],),
        )
    }
    defaults = {
        (scope, str(scope_id)): str(identity)
        for scope, scope_id, identity in connection.execute(
            "SELECT scope, scope_id, identity_id FROM hub.github_default"
            " WHERE (scope = 'org' AND scope_id = ANY(%s::uuid[])) OR (scope = 'wg' AND scope_id = ANY(%s::uuid[]))",
            (orgs, [wg for wg, _org, _private in wgs]),
        )
    }
    found: list[dict[str, Any]] = []
    for wg_id, org_id, private in wgs:
        wg, org = str(wg_id), str(org_id)
        usable = (
            []
            if private
            else [
                str(item.id) for item in company if choosable(item.owner.id, org, enabled=(str(item.id), wg) in enabled)
            ]
        )
        named = [defaults.get(key) for key in (("wg", wg), ("org", org))]
        automatic = None if private else next((item for item in named if (item, wg) in enabled), None)
        found.append({"wg_id": wg, "usable": own + usable, "usable_others": usable, "automatic": automatic})
    return found


def require_usable(connection: Connection, identity_id: UUID, human: UUID, *, org_id: UUID, wg_id: UUID) -> None:
    """`403 identity_forbidden` unless the human may choose the identity for a task of the workgroup."""
    if not usable_by(connection, identity_id, human, org_id=org_id, wg_id=wg_id):
        raise HubError("identity_forbidden")


def require_choice(connection: Connection, identity_id: UUID, human: UUID, *, wg_id: UUID, root_key: bytes) -> None:
    """A task choice of `POST /v1/tasks` in the workgroup: usable by the human (`require_usable`) and the feature
    gate of the workgroup's organization."""
    org = cast(UUID, rights.wg_org(connection, wg_id))
    require_usable(connection, identity_id, human, org_id=org, wg_id=wg_id)
    require_feature(connection, org, root_key)


def require_feature(
    connection: Connection,
    org_id: UUID | str,
    root_key: bytes,
    feature: str = GITHUB_IDENTITIES,
    *,
    share: bool = True,
) -> None:
    """The feature gate (module docstring): `409 peer_outdated` with the outdated devices; with `share` off the
    organization's row is read without a lock, for a caller that holds it against an append already."""
    devices = [str(device) for device in org_device_ids(connection, org_id, root_key, share=share)]
    outdated = outdated_devices(connection, devices, feature)
    if outdated:
        raise HubError("peer_outdated", detail={"devices": outdated[:MAX_DETAIL_DEVICES]})


def _default_json(row: Iterable[Any]) -> dict[str, Any]:
    scope, scope_id, identity_id, set_by, set_at = row
    return {
        "scope": scope,
        "scope_id": str(scope_id),
        "identity_id": str(identity_id),
        "set_by": str(set_by),
        "set_at": format_time(set_at),
    }


LISTED_WHERE = (
    "kind = 'github' AND ((owner_kind = 'user' AND owner_id = %(user)s::uuid)"
    " OR (owner_kind = 'org' AND owner_id = ANY(%(orgs)s::uuid[])))"
)
"""The records the list shows: the own ones of `user` and the company records of `orgs`, also of the paged list
(`agent_hub.github.listing`). The kind of owner is part of it: a caller names the ID of a new organization, so an
organization the caller is a member of may have the ID of another person, whose records it must never show."""


def list_for(connection: Connection, user: UUID) -> dict[str, Any]:
    """`GET /v1/me/github-identities`: the own records and the company records of the user's organizations (newest
    change first, then ID descending), the defaults of those organizations and of their workgroups the user reads
    (sorted by scope and scope ID; a default naming a company record in a private organization is left out, it never
    acts there, ADR-113), the enablement of those company records for the workgroups the user reads - every
    workgroup of an organization the user administers (sorted by record and workgroup) - and per workgroup the user
    has access to the records a task there may choose and the one "Automatic" acts with (`_choices`, E-58: the web
    client and the agent tool show these and compute neither)."""
    orgs = member_orgs(connection, user)
    rows = connection.execute(
        f"SELECT {IDENTITY_COLUMNS} FROM hub.credential WHERE {LISTED_WHERE} ORDER BY updated_at DESC, id DESC",
        {"user": user, "orgs": orgs},
    ).fetchall()
    listed = [identity_of(row) for row in rows]
    return {
        "identities": metas(connection, listed),
        "defaults": defaults_for(connection, user, orgs),
        "enablement": enablement_for(connection, user, orgs),
        "choices": _choices(connection, user, orgs, listed),
    }


def member_orgs(connection: Connection, user: UUID) -> list[UUID]:
    """The organizations the user is an active member of (admin or member)."""
    return [row[0] for row in connection.execute(_MEMBER_ORGS, (user,))]


_DEFAULTS = (
    " FROM hub.github_default g"
    " WHERE ((g.scope = 'org' AND g.scope_id = ANY(%(orgs)s::uuid[])) OR (g.scope = 'wg' AND g.scope_id IN ("
    " SELECT a.wg_id FROM hub.wg_access a JOIN hub.wg w ON w.id = a.wg_id"
    " WHERE a.user_id = %(user)s AND a.revoked_seq IS NULL AND w.org_id = ANY(%(orgs)s::uuid[]))))"
    " AND NOT EXISTS (SELECT 1 FROM hub.credential c JOIN hub.org o ON o.private"
    " AND o.id = CASE WHEN g.scope = 'org' THEN g.scope_id"
    " ELSE (SELECT w2.org_id FROM hub.wg w2 WHERE w2.id = g.scope_id) END"
    " WHERE c.id = g.identity_id AND c.owner_kind = 'org')"
)
"""The defaults of the organizations `orgs` and of their workgroups the user reads (`list_for`)."""


def defaults_for(
    connection: Connection, user: UUID, orgs: list[UUID], *, named: list[UUID] | None = None
) -> list[dict[str, Any]]:
    """`defaults` of `list_for` over the organizations; with `named` only those that name one of these identities (a
    page of the list, `agent_hub.github.listing`)."""
    only = "" if named is None else " AND g.identity_id = ANY(%(named)s::uuid[])"
    defaults = connection.execute(
        f"SELECT g.scope, g.scope_id, g.identity_id, g.set_by, g.set_at{_DEFAULTS}{only} ORDER BY g.scope, g.scope_id",
        {"orgs": orgs, "user": user, "named": named},
    ).fetchall()
    return [_default_json(row) for row in defaults]


def default_ids(connection: Connection, user: UUID, orgs: list[UUID]) -> dict[str, list[UUID]]:
    """The records `defaults_for` names, per scope (`org`, `wg`), each once."""
    found: dict[str, list[UUID]] = {ORG: [], "wg": []}
    for scope, identity in connection.execute(
        f"SELECT DISTINCT g.scope, g.identity_id{_DEFAULTS}", {"orgs": orgs, "user": user}
    ):
        found[scope].append(identity)
    return found


ENABLEMENT_MAX = 20_000
"""The most entries `enablement` of one answer holds (`maxItems` of the contract `github-identities-list.response`)."""
_ENABLED = (
    " FROM hub.github_enablement e JOIN hub.credential c ON c.id = e.identity_id"
    " WHERE c.owner_kind = 'org' AND c.owner_id = ANY(%(orgs)s::uuid[])"
    " AND (c.owner_id = ANY(%(admin)s::uuid[]) OR e.wg_id IN ("
    " SELECT a.wg_id FROM hub.wg_access a WHERE a.user_id = %(user)s AND a.revoked_seq IS NULL))"
)
"""The enablement of the company records of `orgs` the user sees (`list_for`), `admin` those the user administers."""


def _enabled(connection: Connection, user: UUID, orgs: list[UUID], named: list[UUID] | None) -> dict[str, Any]:
    """The parameters of `_ENABLED`."""
    admin = [org for org in orgs if rights.can(connection, user, rights.ORG_ADMIN, org_id=org)]
    return {"orgs": orgs, "admin": admin, "user": user, "named": named}


def enablement_fit(connection: Connection, user: UUID, listed: list[Identity]) -> int:
    """How many of these identities, from the first one on, one answer holds with their enablement (`ENABLEMENT_MAX`).
    A record is enabled for at most `MAX_ENABLED` workgroups, so only a longer page of company records is counted."""
    company = [item for item in listed if item.owner.kind == ORG]
    if len(company) * MAX_ENABLED <= ENABLEMENT_MAX:
        return len(listed)
    values = _enabled(connection, user, sorted({item.owner.id for item in company}), [item.id for item in company])
    # the entries in the order of the page, record by record, and none behind the first one too many: the record that
    # holds it may be counted in part, and the page ends before it
    counts = dict(
        connection.execute(
            "SELECT f.id, count(*) FROM (SELECT n.id FROM unnest(%(named)s::uuid[]) WITH ORDINALITY AS n(id, place)"
            f" CROSS JOIN LATERAL (SELECT 1{_ENABLED} AND e.identity_id = n.id OFFSET 0) AS x"
            " ORDER BY n.place LIMIT %(most)s) AS f GROUP BY f.id",
            {**values, "most": ENABLEMENT_MAX + 1},
        ).fetchall()
    )
    entries = 0
    for place, item in enumerate(listed):
        entries += counts.get(item.id, 0)
        if entries > ENABLEMENT_MAX:
            return place
    return len(listed)


def enablement_for(
    connection: Connection, user: UUID, orgs: list[UUID], *, named: list[UUID] | None = None
) -> list[dict[str, Any]]:
    """`enablement` of `list_for` over the company records of the organizations; with `named` only of these records."""
    only = "" if named is None else " AND e.identity_id = ANY(%(named)s::uuid[])"
    enabled = connection.execute(
        f"SELECT e.identity_id, e.wg_id{_ENABLED}{only} ORDER BY e.identity_id, e.wg_id",
        _enabled(connection, user, orgs, named),
    ).fetchall()
    return [{"identity_id": str(identity), "wg_id": str(wg)} for identity, wg in enabled]


def _scope_org(connection: Connection, scope: str, scope_id: UUID, user: UUID) -> UUID:
    """The organization of a default's scope if the user may set it (module docstring)."""
    if scope == ORG:
        rights.require(connection, user, rights.ORG_ADMIN, org_id=scope_id, write=True)
        return scope_id
    org = rights.wg_org(connection, scope_id)
    if org is None:
        raise HubError("not_found")
    if not (
        rights.can(connection, user, rights.ORG_ADMIN, org_id=org)
        or rights.can(connection, user, rights.WG_WRITE, wg_id=scope_id)
    ):
        raise HubError("forbidden")
    return org


def set_default(
    connection: Connection,
    *,
    scope: str,
    scope_id: UUID,
    identity_id: UUID | None,
    user: UUID,
    now: datetime,
    root_key: bytes,
) -> UUID | None:
    """`PUT /v1/github-defaults/{scope}/{scope_id}` (module docstring); the organization when something changed,
    None for an unchanged default (an idempotent repeat)."""
    org = _scope_org(connection, scope, scope_id, user)
    if identity_id is not None:
        owner = connection.execute(
            "SELECT owner_id FROM hub.credential WHERE id = %s AND kind = 'github' AND owner_kind = 'org'",
            (identity_id,),
        ).fetchone()
        if (
            owner is None
            or owner[0] != org
            or is_private(connection, org)
            or (scope == "wg" and not is_enabled(connection, identity_id, scope_id))
        ):
            raise HubError("identity_forbidden")
        require_feature(connection, org, root_key)
    current = connection.execute(
        "SELECT identity_id FROM hub.github_default WHERE scope = %s AND scope_id = %s FOR UPDATE", (scope, scope_id)
    ).fetchone()
    if (None if current is None else current[0]) == identity_id:
        unchanged()
        return None
    if identity_id is None:
        connection.execute("DELETE FROM hub.github_default WHERE scope = %s AND scope_id = %s", (scope, scope_id))
    else:
        connection.execute(
            "INSERT INTO hub.github_default (scope, scope_id, identity_id, set_by, set_at) VALUES (%s, %s, %s, %s, %s)"
            " ON CONFLICT (scope, scope_id) DO UPDATE SET identity_id = EXCLUDED.identity_id,"
            " set_by = EXCLUDED.set_by, set_at = EXCLUDED.set_at",
            (scope, scope_id, identity_id, user, now),
        )
    append_audit(
        connection,
        AuditRow(
            at=now,
            actor_kind="user",
            actor_id=user,
            action="github.default",
            result="ok",
            org_id=org,
            wg_id=scope_id if scope == "wg" else None,
            target_kind="org" if scope == ORG else "workgroup",
            target_id=str(scope_id),
            detail={"scope": scope, "identity_id": None if identity_id is None else str(identity_id)},
        ),
    )
    return org


def set_enablement(
    connection: Connection,
    *,
    identity_id: UUID,
    wg_ids: list[UUID],
    user: UUID,
    now: datetime,
    root_key: bytes,
) -> UUID | None:
    """`PUT /v1/github-identities/{id}/workgroups` (module docstring): the organization when something changed, None
    for an unchanged list (an idempotent repeat)."""
    identity = find_visible(connection, identity_id, user)
    if identity.owner.kind != ORG:
        raise HubError("identity_forbidden")
    org = identity.owner.id
    rights.require(connection, user, rights.ORG_ADMIN, org_id=org, write=True)
    if is_private(connection, org):
        raise HubError("identity_forbidden")
    wanted = sorted(set(wg_ids), key=str)
    if wanted:
        known = {
            row[0]
            for row in connection.execute(
                "SELECT id FROM hub.wg WHERE id = ANY(%s::uuid[]) AND org_id = %s AND archived_seq IS NULL",
                (wanted, org),
            )
        }
        if len(known) != len(wanted):
            raise HubError("not_found")
        require_feature(connection, org, root_key, GITHUB_ENABLEMENT)
    current = {
        row[0]
        for row in connection.execute(
            "SELECT wg_id FROM hub.github_enablement WHERE identity_id = %s FOR UPDATE", (identity_id,)
        )
    }
    if current == set(wanted):
        unchanged()
        return None
    removed, added = sorted(current - set(wanted), key=str), sorted(set(wanted) - current, key=str)
    connection.execute(
        "DELETE FROM hub.github_enablement WHERE identity_id = %s AND wg_id = ANY(%s::uuid[])", (identity_id, removed)
    )
    connection.execute(
        "DELETE FROM hub.github_default WHERE scope = 'wg' AND identity_id = %s AND scope_id = ANY(%s::uuid[])",
        (identity_id, removed),
    )
    for wg in added:
        connection.execute(
            "INSERT INTO hub.github_enablement (identity_id, wg_id, set_by, set_at) VALUES (%s, %s, %s, %s)",
            (identity_id, wg, user, now),
        )
    append_audit(
        connection,
        AuditRow(
            at=now,
            actor_kind="user",
            actor_id=user,
            action="github.enablement",
            result="ok",
            org_id=org,
            target_kind="credential",
            target_id=str(identity_id),
            detail={"workgroups": len(wanted), "added": len(added), "removed": len(removed)},
        ),
    )
    return org


def set_installation(
    connection: Connection,
    *,
    identity_id: UUID,
    installation_id: int | None,
    account_id: int | None,
    further: list[dict[str, int]] | None = None,
    user: UUID,
    now: datetime,
) -> dict[str, Any]:
    """`PUT /v1/github-identities/{id}/installation` (module docstring, "Installation"): the organization's choice of
    the installation of its record's GitHub App, `{installation_id, account_id}` (both None clears it), and the whole
    list of its further installations (`further`, None keeps the list, a cleared choice empties it). Only an active
    admin of the owning organization (`403 forbidden`), only for a company record of an organization that is not
    private and that holds an App (`403 identity_forbidden`); a record the caller cannot see is `404 not_found`. The
    hub checks the choice against GitHub in the background (`agent_hub.dfx_app.provider`), never in this request."""
    identity = find_visible(connection, identity_id, user)
    if identity.owner.kind != ORG:
        raise HubError("identity_forbidden")
    org = identity.owner.id
    rights.require(connection, user, rights.ORG_ADMIN, org_id=org, write=True)
    if is_private(connection, org):
        raise HubError("identity_forbidden")
    row = connection.execute(
        "SELECT app_id, installation_id, account_id, further_installations FROM hub.github_app"
        " WHERE identity_id = %s FOR UPDATE",
        (identity_id,),
    ).fetchone()
    if row is None:
        raise HubError("identity_forbidden")
    wanted = _further(installation_id, account_id, row[3] if further is None else further, named=further is not None)
    chosen = {"app_id": int(row[0]), "installation_id": installation_id, "account_id": account_id}
    if (row[1], row[2], row[3]) == (installation_id, account_id, wanted):
        unchanged()
        return {**chosen, "further": wanted}
    connection.execute(
        "UPDATE hub.github_app SET installation_id = %s, account_id = %s, further_installations = %s"
        " WHERE identity_id = %s",
        (installation_id, account_id, Jsonb(wanted), identity_id),
    )
    # the audit detail is flat: the list as `<installation>:<account>`, named when there is or was one
    names = ",".join(f"{item['installation_id']}:{item['account_id']}" for item in wanted)
    detail = {**chosen, "further": names} if wanted or row[3] else chosen
    waiting = readwait.record(
        connection,
        AuditRow(
            at=now,
            actor_kind="user",
            actor_id=user,
            action="github.installation",
            result="ok",
            org_id=org,
            target_kind="credential",
            target_id=str(identity_id),
            detail=detail,
        ),
    )
    if waiting is not None:
        deferred()  # the row is committed with the change and waits for its place (`agent_hub.audit.readwait`)
    return {**chosen, "further": wanted}


def _further(
    installation_id: int | None, account_id: int | None, items: list[dict[str, int]], *, named: bool
) -> list[dict[str, int]]:
    """The further installations as they are stored, sorted; `400 request_invalid` (`/further`) for one named twice, for
    the chosen installation or its account again (they are never a second way to it), and for a list the request itself
    names (`named`) while it clears the choice."""
    if installation_id is None and not named:
        return []
    found = sorted(
        ({"installation_id": item["installation_id"], "account_id": item["account_id"]} for item in items),
        key=lambda item: item["installation_id"],
    )
    for key, own in (("installation_id", installation_id), ("account_id", account_id)):
        values = [item[key] for item in found]
        if own in values or len(set(values)) != len(values) or (own is None and values):
            raise HubError("request_invalid", detail={"pointers": ["/further"]})
    return found


def set_head_read_installation(
    connection: Connection,
    *,
    identity_id: UUID,
    installation_id: int | None,
    account_id: int | None,
    user: UUID,
    now: datetime,
) -> dict[str, Any]:
    """`PUT /v1/github-identities/{id}/head-read-installation` (module docstring, "Head read installation"): the
    organization's authorization of one more installation of its record's App, on another GitHub account, for the
    central builds' head read alone, `{installation_id, account_id}` (both None withdraws it). The same rights as
    `set_installation`; an installation or account equal to the record's own chosen one is `400 request_invalid`.
    The hub checks it against GitHub in the background (`agent_hub.dfx_app.provider.verify_head_read`), never in this
    request."""
    identity = find_visible(connection, identity_id, user)
    if identity.owner.kind != ORG:
        raise HubError("identity_forbidden")
    org = identity.owner.id
    rights.require(connection, user, rights.ORG_ADMIN, org_id=org, write=True)
    if is_private(connection, org):
        raise HubError("identity_forbidden")
    row = connection.execute(
        "SELECT app_id, installation_id, account_id, head_read_installation_id, head_read_account_id"
        " FROM hub.github_app WHERE identity_id = %s FOR UPDATE",
        (identity_id,),
    ).fetchone()
    if row is None:
        raise HubError("identity_forbidden")
    if installation_id is not None and (installation_id == row[1] or account_id == row[2]):
        # never a second way to the record's own chosen installation or account (ADR-1778 section 9)
        raise HubError("request_invalid", detail={"pointers": ["/installation_id", "/account_id"]})
    chosen = {"app_id": int(row[0]), "installation_id": installation_id, "account_id": account_id}
    if (row[3], row[4]) == (installation_id, account_id):
        unchanged()
        return chosen
    connection.execute(
        "UPDATE hub.github_app SET head_read_installation_id = %s, head_read_account_id = %s WHERE identity_id = %s",
        (installation_id, account_id, identity_id),
    )
    waiting = readwait.record(
        connection,
        AuditRow(
            at=now,
            actor_kind="user",
            actor_id=user,
            action="github.head_read_installation",
            result="ok",
            org_id=org,
            target_kind="credential",
            target_id=str(identity_id),
            detail=chosen,
        ),
    )
    if waiting is not None:
        deferred()  # the row is committed with the change and waits for its place (`agent_hub.audit.readwait`)
    return chosen


def enablement_read(assigned: Iterable[tuple[str, str]]) -> Read:
    """The read of `device_enablement`."""
    return Read(
        "SELECT identity_id, wg_id FROM hub.github_enablement WHERE wg_id = ANY(%s::uuid[])"
        " ORDER BY identity_id, wg_id",
        (uuid_array(sorted({wg for _org, wg in assigned})),),
    )


def device_enablement(connection: Connection, assigned: Iterable[tuple[str, str]]) -> list[dict[str, str]]:
    """The enablement of company records for the workgroups of the `(org, wg)` assignments, sorted by record and
    workgroup."""
    rows = kept.rows(connection, enablement_read(assigned))
    return [{"identity_id": str(identity), "wg_id": str(wg)} for identity, wg in rows]


def has_default(connection: Connection, org_id: UUID, wg_id: UUID) -> bool:
    """A default of the workgroup or of its organization exists."""
    row = connection.execute(
        "SELECT 1 FROM hub.github_default WHERE (scope = 'org' AND scope_id = %s) OR (scope = 'wg' AND scope_id = %s)",
        (org_id, wg_id),
    ).fetchone()
    return row is not None


def defaults_read(assigned: Iterable[tuple[str, str]]) -> Read:
    """The read of `device_defaults`."""
    pairs = list(assigned)
    return Read(
        "SELECT scope, scope_id, identity_id FROM hub.github_default"
        " WHERE (scope = 'org' AND scope_id = ANY(%s::uuid[])) OR (scope = 'wg' AND scope_id = ANY(%s::uuid[]))"
        " ORDER BY scope, scope_id",
        (uuid_array(sorted({org for org, _wg in pairs})), uuid_array(sorted({wg for _org, wg in pairs}))),
    )


def device_defaults(connection: Connection, assigned: Iterable[tuple[str, str]]) -> list[dict[str, str]]:
    """The defaults of the organizations and workgroups of the `(org, wg)` assignments, sorted by scope and ID."""
    rows = kept.rows(connection, defaults_read(assigned))
    return [
        {"scope": scope, "scope_id": str(scope_id), "identity_id": str(identity)} for scope, scope_id, identity in rows
    ]
