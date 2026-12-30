"""The active sign-in passkeys of the caller, page by page (contracts/changes/LISTS-ADMIN.md).

- `GET /v1/me/passkeys?before=&limit=&sort=`: a page of them, the newest first, or with `sort=oldest` the other way
  round (`agent_hub.events.views`), with `next_before` and `total`.
- `GET /v1/me?passkeys=<n>`: the newest n beside `passkeys_total` (`agent_hub.me.routes.load_me`).

A credential ID has up to 1,023 bytes, more than a cursor holds, so passkeys of the same moment are ordered by the MD5
digest of their ID, which the cursor names. The total is counted in the statement of the rows and is exact, without the
bound of the other lists (`tally.TOTAL_MAX`): the settings show it as the number of the passkeys, and an account holds
as many as its person registered one by one, all of which `GET /v1/me` lists as well, so there is no long list to bound.
"""

from __future__ import annotations

import re
from typing import Any
from uuid import UUID

import psycopg

from agent_core.signing import b64url_encode
from agent_hub.crypto.encoding import format_time
from agent_hub.events import paging, tally, views

_DIGEST = re.compile(r"[0-9a-f]{32}")
_ACTIVE = "FROM hub.passkey WHERE user_id = %(user)s AND removed_at IS NULL"
_COLUMNS = "credential_id, created_at, last_used_at, prf_seen, digest"


def digest(text: str) -> str:
    """The digest a cursor names (`ValueError` for any other text)."""
    if _DIGEST.fullmatch(text) is None:
        raise ValueError("not a digest")
    return text


def shown(row: tuple[Any, ...]) -> dict[str, Any]:
    """A passkey `(credential_id, created_at, last_used_at, prf_seen, ...)` as the answers name it."""
    return {
        "credential_id": b64url_encode(bytes(row[0])),
        "created_at": format_time(row[1]),
        "last_used_at": format_time(row[2]),
        "prf_seen": row[3],
    }


def page(
    connection: psycopg.Connection[Any], user: UUID, window: paging.Window, asked: views.View = views.PLAIN
) -> dict[str, Any]:
    """The body of `GET /v1/me/passkeys` (module docstring) for a paged `window` of the order `asked`."""
    way, behind = ("DESC", "<") if asked.sort == views.NEWEST else ("ASC", ">")
    after = "" if window.before is None else f" AND (created_at, md5(credential_id)) {behind} (%(at)s, %(digest)s)"
    params: dict[str, Any] = {"user": user}
    if window.before is not None:
        params |= {"at": window.before[0], "digest": window.before[1]}
    statement = tally.joined(
        count=f"SELECT 1 {_ACTIVE}",
        rows=(
            f"SELECT credential_id, created_at, last_used_at, prf_seen, md5(credential_id) AS digest {_ACTIVE}"
            f"{after} ORDER BY created_at {way}, digest {way} LIMIT %(limit)s"
        ),
        columns=_COLUMNS,
        order=f"r.created_at {way}, r.digest {way}",
    )
    values = {**params, "limit": window.limit + 1}
    total, listed = tally.split(connection.execute(statement, values).fetchall())
    kept, more = paging.cut(listed, window.limit)
    last = kept[-1] if more else None
    return {
        "passkeys": [shown(row) for row in kept],
        **window.extra(None if last is None else (last[1], asked.mark + last[4])),
        "total": total,
    }
