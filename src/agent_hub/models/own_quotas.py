"""The quotas of a user's own subscriptions, one entry per registered kind (ADR-3383): `providers` of
`GET /v1/me/quotas` and of `own` in `GET /v1/orgs/{org}/quotas`.

`own_quotas(connection, user, now)` names in its first value for every entry of `agent_hub.subscription_kinds`, in
its order, `{provider, windows, unreadable, limited}` of the user's primary record of that kind: its quota windows, the
newest fetch first and then by name, since when the provider refuses the reading, and the limit that holds now. An
entry before the first reading has no window and no refusal; one without a current record has no limit either, whatever
is left of a deleted one. The second value (`older`) goes on naming what is kept with the owner, record or not.

Where a reading is kept is a value of the registry's reports (`agent_hub.subscriptions.reported`): with its owner
(`hub.quota_snapshot`, `hub.quota_unreadable`) or with its record (`hub.subscription_quota`). The limit is the one an
older runner reported of the owner's subscription (`hub.quota_limit`), else the one the hub keeps centrally for the own
subscription of that kind (`agent_hub.models.limits`); of either source only one that still holds: without an end, or
with one after `now`.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any
from uuid import UUID

import psycopg

from agent_hub.crypto.encoding import format_time
from agent_hub.models import limits
from agent_hub.subscription_kinds import SUBSCRIPTIONS, SubscriptionKind
from agent_hub.subscriptions.reported import by_owner

Connection = psycopg.Connection[Any]
WINDOW = ("window", "used_percent", "resets_at", "severity")
RECORD_READINGS = (
    "SELECT c.kind, q.windows, q.unreadable, q.fetched_at, q.device_id, COALESCE(q.unreadable_since, q.fetched_at)"
    " FROM hub.credential c"
    " LEFT JOIN hub.subscription_quota q ON q.credential_id = c.id"
    " WHERE c.owner_id = %s AND c.kind = ANY(%s) AND c.is_primary"
)
"""The user's primary records, each with the newest reading kept with the record (null without one) and the start of its
refusal: of a row whose refusal names none (`agent_hub.subscriptions.store`) the time of that reading."""


def quota_rows(connection: Connection, user_id: UUID) -> list[dict[str, Any]]:
    """The quota windows of the user that are kept with their owner, in the caller's connection."""
    return kept_rows(connection, user_id)[0]


def kept_rows(connection: Connection, user_id: UUID) -> tuple[list[dict[str, Any]], datetime | None]:
    """`quota_rows`, and the time of the newest complete reading or refusal (`agent_hub.subscriptions.order`), None
    where none is known: no window yet, only partial readings, or the rows of a hub before the column."""
    rows = connection.execute(
        'SELECT "window", used_percent, resets_at, severity, fetched_at, device_id, whole_at FROM hub.quota_snapshot'
        ' WHERE owner_id = %s ORDER BY fetched_at DESC, "window"',
        (user_id,),
    ).fetchall()
    found = [
        {
            "window": window,
            "used_percent": used,
            "resets_at": None if resets is None else format_time(resets),
            "severity": severity,
            "fetched_at": format_time(fetched),
            "device_id": str(device),
        }
        for window, used, resets, severity, fetched, device, _whole in rows
    ]
    return found, max((row[6] for row in rows if row[6] is not None), default=None)


def unreadable_since(connection: Connection, user: UUID) -> dict[str, str] | None:
    """Since when the provider refuses the reading that is kept with its owner (KOR-40), None if it does not."""
    row = connection.execute("SELECT since FROM hub.quota_unreadable WHERE owner_id = %s", (user,)).fetchone()
    return None if row is None else {"since": format_time(row[0])}


def reported_limit(connection: Connection, user: UUID, now: datetime | None = None) -> dict[str, Any] | None:
    """The latest limit an older runner reported of the owner's subscription (`hub.quota_limit`); with `now` only one
    that still holds then."""
    row = connection.execute("SELECT at, until, readable FROM hub.quota_limit WHERE owner_id = %s", (user,)).fetchone()
    if row is None or (now is not None and row[1] is not None and row[1] <= now):
        return None
    return _limited(row[0], row[1], row[2])


def _limited(at: datetime, until: datetime | None, readable: bool) -> dict[str, Any]:
    return {"at": format_time(at), "until": None if until is None else format_time(until), "readable": readable}


def _limit_key(entry: SubscriptionKind, user: UUID) -> str:
    """The key of the central limits of the user's own subscription of a kind (`limits.own_key`)."""
    return limits.own_key(user, None if by_owner(entry.kind, True) else entry.family)


def own_quotas(connection: Connection, user: UUID, now: datetime) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """`(providers, older)`: `providers` (module docstring), and the windows and the refusal kept with the owner, which
    an answer names beside them for older clients, which know no other kind."""
    kinds = [entry.kind for entry in SUBSCRIPTIONS]
    read = {row[0]: row[1:] for row in connection.execute(RECORD_READINGS, (user, kinds)).fetchall()}
    keys = {entry.kind: _limit_key(entry, user) for entry in SUBSCRIPTIONS}
    held = limits.states(connection, keys.values(), now)
    older = {"windows": quota_rows(connection, user), "unreadable": unreadable_since(connection, user)}
    found = []
    for entry in SUBSCRIPTIONS:
        named: dict[str, Any] = {"windows": [], "unreadable": None, "limited": None}
        if entry.kind in read:  # nothing is named for a record its owner deleted, wherever its reading was kept
            if by_owner(entry.kind, True):
                named |= older
                named["limited"] = reported_limit(connection, user, now)
            else:
                named |= _record_reading(*read[entry.kind])
            limit = held.get(keys[entry.kind])
            if named["limited"] is None and limit is not None:
                named["limited"] = _limited(limit.at, limit.until, named["unreadable"] is None)
        found.append({"provider": entry.family, **named})
    return found, older


def _record_reading(
    windows: list[dict[str, Any]] | None,
    unreadable: bool | None,
    fetched: datetime | None,
    device: UUID | None,
    since: datetime | None,
) -> dict[str, Any]:
    """The windows and the refusal of a reading kept with its record; all null before the first one."""
    if fetched is None or since is None:
        return {}
    at = {"fetched_at": format_time(fetched), "device_id": str(device)}
    rows = sorted(windows or [], key=lambda item: str(item["window"]))
    return {
        "windows": [{**{name: item[name] for name in WINDOW}, **at} for item in rows],
        "unreadable": {"since": format_time(since)} if unreadable else None,
    }
