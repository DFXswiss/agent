"""One kind of a member's access page by page (`GET /v1/orgs/{org}/access/{user}/entries`, 03-api.md section 4.3).

The items `agent_hub.orgs.access` gives of a member in one piece, one kind per request: `passkey` and `agent` in the
order of their numbers, `session` newest first. The rules are those of that module: only an admin of the organization
reads them, only of a current user member of it, only what is active there (a session of a removed passkey is none), and
nothing of a disabled account. The times are given for the reader's own account alone; for every other member they are
null and `restricted` names `times`.

A session names its passkey by the passkey's `number`, a passkey the number of its sessions; every list has its `total`.

Cursor: a place in the list and nothing else, since the answer must identify no credential and withholds the times. The
places of the sessions count from the oldest one, so a session that starts between two pages moves no other; when one
ends meanwhile, a page may repeat a session, never miss one. When a passkey or an agent goes away between two pages, the
numbers behind it move up and the next page may miss one: the list is then read again.

Every read is bounded by the credentials of the one account and served by the indexes on `user_id`.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime
from typing import Any
from uuid import UUID

import psycopg

from agent_hub.errors import HubError
from agent_hub.events import ordered, paging
from agent_hub.orgs import access

Connection = psycopg.Connection[Any]

PASSKEY, AGENT, SESSION = "passkey", "agent", "session"
KINDS = (PASSKEY, AGENT, SESSION)

_ENABLED = (
    "SELECT p.disabled_at IS NULL FROM hub.org_member m JOIN hub.principal p ON p.id = m.principal_id"
    " WHERE m.org_id = %s AND m.principal_id = %s AND m.kind = 'user' AND m.removed_seq IS NULL"
)
"""Whether the account of a current user member is enabled; no row for anybody else."""

_LIVE = (
    "live AS MATERIALIZED (SELECT credential_id, created_at, last_used_at,"
    " row_number() OVER (ORDER BY created_at, credential_id) AS place"
    " FROM hub.passkey WHERE user_id = %(user)s AND removed_at IS NULL)"
)
"""The active sign-in passkeys with their numbers, as `access` numbers them."""
_VALID = "s.user_id = %(user)s AND s.ended_at IS NULL AND s.expires_at > %(now)s"

_LISTS = {
    PASSKEY: (
        f"WITH {_LIVE}, used AS MATERIALIZED (SELECT s.credential_id, count(*) AS sessions"
        f" FROM hub.browser_session s WHERE {_VALID} GROUP BY s.credential_id),"
        " listed AS (SELECT place, created_at, last_used_at, coalesce(sessions, 0) AS sessions"
        " FROM live LEFT JOIN used USING (credential_id))"
    ),
    AGENT: (
        "WITH listed AS MATERIALIZED (SELECT row_number() OVER (ORDER BY created_at, id) AS place, created_at,"
        " claimed_at, last_used_at, remote, session_id IS NOT NULL AS hosted"
        " FROM hub.agent WHERE user_id = %(user)s AND state = 'active')"
    ),
    SESSION: (
        f"WITH {_LIVE}, listed AS MATERIALIZED (SELECT row_number() OVER (ORDER BY s.created_at, s.key_id DESC)"
        " AS place, s.created_at, s.expires_at, live.place AS passkey"
        f" FROM hub.browser_session s JOIN live USING (credential_id) WHERE {_VALID})"
    ),
}
"""Per kind the statement that names the whole list `listed` with the `place` of each row."""
_COLUMNS = {
    PASSKEY: "place, created_at, last_used_at, sessions",
    AGENT: "place, created_at, claimed_at, last_used_at, remote, hosted",
    SESSION: "place, created_at, expires_at, passkey",
}


def _passkey(row: tuple[Any, ...], own: bool) -> dict[str, Any]:
    number, created, used, sessions = row
    return {
        "number": number,
        "created_at": access.shown_time(created, own),
        "last_used_at": access.shown_time(used, own),
        "sessions": sessions,
    }


def _agent(row: tuple[Any, ...], own: bool) -> dict[str, Any]:
    number, created, claimed, used, remote, hosted = row
    return {
        "number": number,
        "kind": access.agent_kind(remote, hosted),
        "created_at": access.shown_time(created, own),
        "activated_at": access.shown_time(claimed, own),
        "last_used_at": access.shown_time(used, own),
    }


def _session(row: tuple[Any, ...], own: bool) -> dict[str, Any]:
    _place, started, expires, passkey = row
    return {
        "passkey": passkey,
        "started_at": access.shown_time(started, own),
        "expires_at": access.shown_time(expires, own),
    }


_SHOWN: dict[str, Callable[[tuple[Any, ...], bool], dict[str, Any]]] = {
    PASSKEY: _passkey,
    AGENT: _agent,
    SESSION: _session,
}


def kind_of(text: str | None) -> str:
    """The kind a request names; `400 request_invalid` at `/kind` without one or for any other text."""
    if text not in KINDS:
        raise HubError("request_invalid", detail={"pointers": ["/kind"]})
    return text


def place_of(before: str | None) -> int | None:
    """The place a cursor names; `400 request_invalid` for any other text."""
    if before is None:
        return None
    place = int(ordered.parsed(before, (int,))[0])
    if not 0 < place < 2**53:
        raise HubError("request_invalid", detail={"pointers": ["/before"]})
    return place


def _rows(
    connection: Connection, user: UUID, now: datetime, kind: str, *, after: int | None, limit: int
) -> tuple[list[tuple[Any, ...]], int]:
    """At most `limit` + 1 rows of the list behind the place `after`, and the number of all its rows."""
    side, order = ("<", " DESC") if kind == SESSION else (">", "")
    behind = "" if after is None else f" WHERE place {side} %(after)s"
    named = ", ".join(f"r.{column}" for column in _COLUMNS[kind].split(", "))
    found = connection.execute(
        f"{_LISTS[kind]} SELECT c.total, {named} FROM (SELECT count(*) AS total FROM listed) AS c LEFT JOIN"
        f" (SELECT {_COLUMNS[kind]} FROM listed{behind} ORDER BY place{order} LIMIT %(limit)s) AS r ON true"
        f" ORDER BY r.place{order}",
        {"user": user, "now": now, "after": after, "limit": limit + 1},
    ).fetchall()
    # an empty page is the total alone
    return [tuple(row[1:]) for row in found if row[1] is not None], int(found[0][0])


def page(
    connection: Connection,
    org: UUID,
    viewer: UUID,
    user: UUID,
    now: datetime,
    *,
    kind: str,
    after: int | None,
    limit: int,
) -> dict[str, Any]:
    """The answer of `GET /v1/orgs/{org}/access/{user}/entries` (module docstring); the caller checks `org:admin` in
    the same snapshot. `404 not_found` for anybody who is no current user member of the organization."""
    found = connection.execute(_ENABLED, (org, user)).fetchone()
    if found is None:
        raise HubError("not_found")
    own = user == viewer
    rows, total = _rows(connection, user, now, kind, after=after, limit=limit) if found[0] else ([], 0)
    kept, more = paging.cut(rows, limit)
    return {
        "user_id": str(user),
        "kind": kind,
        "restricted": [] if own else [access.RESTRICTED_TIMES],
        "entries": [_SHOWN[kind](row, own) for row in kept],
        "next_before": ordered.cursor((int(kept[-1][0]),)) if more else None,
        "total": total,
    }
