"""Routes of the support area (03-api.md section 4.14, ADR-096).

- `GET /v1/support/releases` (browser, `user`): the active releases for an active support person - `{releases:
  [{org_id, wg_id, access, granted_seq, granted_at}], truncated}`, the newest `RELEASES_MAX` first (`truncated` when
  more exist, ADR-086 section 2); with `before` and/or `limit` one page of them (`agent_hub.events.paging`) with
  `next_before` and the `total`; `404 not_found` for anybody else (a user learns nothing about releases it may not
  read);
- `GET /v1/orgs/{org}/support` (browser, `org:member`): the organization's active releases and the current support
  persons with their display names (the release dialog names them) - `{releases: [{wg_id, access, granted_seq,
  granted_at}], people: [{user_id, name}]}`; with `limit` at most that many of each with `releases_total` and
  `people_total`, with `part` (`releases`, `people`), `before` and `limit` one page of that list with `next_before` and
  `total`, everything of an answer from one snapshot;
- `PUT /v1/platform/support/{user}` (root): `{name}` sets the display name of a person of the roster (`404 not_found`
  for a user that never held the role); audited as `support.name` without the name.

Releasing and revoking go through the membership log (`POST /v1/orgs/{org}/log`, entries `support_grant` and
`support_revoke` with their wraps and the `support.info` event); a support person reads and writes through the
ordinary workgroup and task routes (`agent_hub.orgs.rights`).
"""

from __future__ import annotations

import asyncio
from typing import Any, cast
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, StrictStr

from agent_hub.audit.chain import AuditRow, append_audit
from agent_hub.crypto.encoding import format_time
from agent_hub.db import snapshot
from agent_hub.db.pool import transaction
from agent_hub.errors import HubError
from agent_hub.events import ordered, paging
from agent_hub.http.context import Context, CurrentPrincipal, HubContext
from agent_hub.http.routing import HubRouter
from agent_hub.orgs import rights
from agent_hub.support import store

router = HubRouter()
RELEASES_MAX = 1000
RELEASES_TOTAL_MAX = 10_000
"""How many releases `total` counts: `RELEASES_TOTAL_MAX` + 1 says "more than `RELEASES_TOTAL_MAX`"."""


class NameRequest(BaseModel):
    """Body of `PUT /v1/platform/support/{user}`."""

    model_config = ConfigDict(extra="forbid", strict=True)
    name: StrictStr = Field(min_length=1, max_length=64, pattern=r"^[^\x00-\x1f\x7f]+$")


def _uuid(text: str) -> UUID:
    try:
        value = UUID(text)
    except ValueError:
        raise HubError("not_found") from None
    if str(value) != text:
        raise HubError("not_found")
    return value


def releases(connection: Any, user: UUID, window: paging.Window) -> dict[str, Any]:
    """The body of `GET /v1/support/releases` (module docstring). The page and its total come from one statement, the
    total counted over at most `RELEASES_TOTAL_MAX` + 1 rows (ADR-1191)."""
    if not store.is_person(connection, user):
        raise HubError("not_found")
    later = ""
    values: dict[str, Any] = {}
    if window.before is not None:
        later = " WHERE granted_at <= %(at)s AND (granted_at < %(at)s OR wg_id > %(wg)s)"
        values = {"at": window.before[0], "wg": window.before[1]}
    found = connection.execute(
        "SELECT r.org_id, r.wg_id, r.access, r.granted_seq, r.granted_at, c.total FROM (SELECT count(*) AS total FROM"
        " (SELECT 1 FROM hub.support_release LIMIT %(bound)s) AS x) AS c LEFT JOIN LATERAL"
        " (SELECT org_id, wg_id, access, granted_seq, granted_at FROM hub.support_release"
        f"{later} ORDER BY granted_at DESC, wg_id LIMIT %(limit)s) AS r ON true ORDER BY r.granted_at DESC, r.wg_id",
        {**values, "bound": RELEASES_TOTAL_MAX + 1, "limit": window.limit + 1},
    ).fetchall()
    # an empty page is the total alone
    rows, more = paging.cut([row for row in found if row[1] is not None], window.limit)
    paged: dict[str, Any] = {}
    if window.paged:
        paged = {"total": found[0][5], **window.extra((rows[-1][4], str(rows[-1][1])) if more else None)}
    return {
        **paged,
        "truncated": more,
        "releases": [
            {
                "org_id": str(org),
                "wg_id": str(wg),
                "access": access,
                "granted_seq": seq,
                "granted_at": format_time(at),
            }
            for org, wg, access, seq, at, _total in rows
        ],
    }


RELEASES, PEOPLE = "releases", "people"
_PARTS = {
    RELEASES: ("wg_id, access, granted_seq, granted_at", "hub.support_release WHERE org_id = %(org)s"),
    PEOPLE: ("user_id, name", "hub.support_person WHERE active"),
}
"""The two lists of `GET /v1/orgs/{org}/support`: their columns, the first of them the ID that orders the list, and
where their rows come from."""


def _release(row: Any) -> dict[str, Any]:
    wg, access, seq, at = row
    return {"wg_id": str(wg), "access": access, "granted_seq": seq, "granted_at": format_time(at)}


def _person(row: Any) -> dict[str, Any]:
    return {"user_id": str(row[0]), "name": row[1]}


_SHOWN = {RELEASES: _release, PEOPLE: _person}


def _part(
    connection: Any, org: UUID, part: str, limit: int, after: UUID | None
) -> tuple[list[dict[str, Any]], str | None, int]:
    """At most `limit` rows of the list `part` after the ID `after`, the cursor of the next page and the total: one
    statement, the total counted over at most `RELEASES_TOTAL_MAX` + 1 rows (ADR-1191)."""
    columns, source = _PARTS[part]
    names = columns.split(", ")
    behind = "" if after is None else f" AND {names[0]} > %(after)s"
    found = connection.execute(
        f"SELECT c.total, {', '.join(f'r.{name}' for name in names)}"
        f" FROM (SELECT count(*) AS total FROM (SELECT 1 FROM {source} LIMIT %(bound)s) AS x) AS c"
        f" LEFT JOIN LATERAL (SELECT {columns} FROM {source}{behind} ORDER BY {names[0]} LIMIT %(limit)s) AS r"
        f" ON true ORDER BY r.{names[0]}",
        {"org": org, "after": after, "bound": RELEASES_TOTAL_MAX + 1, "limit": limit + 1},
    ).fetchall()
    # an empty page is the total alone
    rows, more = paging.cut([row[1:] for row in found if row[1] is not None], limit)
    return [_SHOWN[part](row) for row in rows], ordered.cursor((str(rows[-1][0]),)) if more else None, int(found[0][0])


def _after(before: str | None) -> UUID | None:
    """The ID a cursor of `_part` names; `400 request_invalid` for any other text."""
    if before is None:
        return None
    try:
        return UUID(str(ordered.parsed(before, (str,))[0]))
    except ValueError:
        raise HubError("request_invalid", detail={"pointers": ["/before"]}) from None


def org_support_page(
    connection: Any, org: UUID, user: UUID, wanted: ordered.Wanted, after: UUID | None
) -> dict[str, Any]:
    """The body of `GET /v1/orgs/{org}/support` with `limit` or `part`: at most `limit` rows of each list with its
    number, or one page of the list `part`. The caller reads it in one snapshot (`agent_hub.db.snapshot`)."""
    rights.require(connection, user, rights.ORG_MEMBER, org_id=org)
    if wanted.part is not None:
        rows, following, total = _part(connection, org, wanted.part, wanted.limit, after)
        return {"part": wanted.part, wanted.part: rows, "next_before": following, "total": total}
    answer: dict[str, Any] = {}
    for part in _PARTS:
        rows, _, total = _part(connection, org, part, wanted.limit, None)
        answer |= {part: rows, f"{part}_total": total}
    return answer


def org_support(connection: Any, org: UUID, user: UUID) -> dict[str, Any]:
    """The body of `GET /v1/orgs/{org}/support` without a parameter: both lists whole."""
    rights.require(connection, user, rights.ORG_MEMBER, org_id=org)
    rows = connection.execute(
        "SELECT wg_id, access, granted_seq, granted_at FROM hub.support_release WHERE org_id = %s ORDER BY wg_id",
        (org,),
    ).fetchall()
    people = connection.execute("SELECT user_id, name FROM hub.support_person WHERE active ORDER BY user_id").fetchall()
    return {
        "releases": [_release(row) for row in rows],
        "people": [_person(row) for row in people],
    }


def set_name(connection: Any, user: UUID, name: str, at: Any) -> dict[str, Any]:
    """The body of `PUT /v1/platform/support/{user}`."""
    found = connection.execute(
        "UPDATE hub.support_person SET name = %s WHERE user_id = %s RETURNING active", (name, user)
    ).fetchone()
    if found is None:
        raise HubError("not_found")
    append_audit(
        connection,
        AuditRow(
            at=at,
            actor_kind="operator",
            action="support.name",
            result="ok",
            target_kind="user",
            target_id=str(user),
        ),
    )
    return {"user_id": str(user), "name": name, "active": bool(found[0])}


def _run(context: HubContext, work: Any) -> dict[str, Any]:
    with transaction(context.pool) as connection:
        return cast(dict[str, Any], work(connection))


@router.get("/v1/support/releases", auth="browser", right="user", read_resource="support.releases")
async def get_releases(
    context: Context, principal: CurrentPrincipal, before: str | None = None, limit: str | None = None
) -> dict[str, Any]:
    user = cast(UUID, principal.principal_id)
    window = paging.bounded_window(before, limit, RELEASES_MAX, UUID)
    return await asyncio.to_thread(_run, context, lambda connection: releases(connection, user, window))


@router.get("/v1/orgs/{org}/support", auth="browser", right="org:member", read_resource="org.support")
async def get_org_support(
    context: Context,
    principal: CurrentPrincipal,
    org: str,
    *,
    part: str | None = None,
    before: str | None = None,
    limit: str | None = None,
) -> dict[str, Any]:
    org_id, user = _uuid(org), cast(UUID, principal.principal_id)
    wanted = ordered.asked(tuple(_PARTS), part=part, before=before, limit=limit)
    if wanted is not None:
        after = _after(wanted.before)
        return await asyncio.to_thread(
            snapshot.read, context.pool, lambda connection: org_support_page(connection, org_id, user, wanted, after)
        )
    return await asyncio.to_thread(_run, context, lambda connection: org_support(connection, org_id, user))


@router.put("/v1/platform/support/{user}", auth="root", right="root")
async def put_name(context: Context, user: str, body: NameRequest) -> dict[str, Any]:
    person, now = _uuid(user), context.clock()
    return await asyncio.to_thread(_run, context, lambda connection: set_name(connection, person, body.name, now))
