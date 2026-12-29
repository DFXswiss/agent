"""The quotas of a user's own subscriptions, one entry per registered kind (ADR-3383): `providers` of
`GET /v1/me/quotas` and of `own` in `GET /v1/orgs/{org}/quotas`.

`own_quotas(connection, user, now)` names for every entry of `agent_hub.subscription_kinds`, in its order,
`{provider, windows, unreadable, limited}` of the user's primary record of that kind: its quota windows, the newest
fetch first and then by name, since when the provider refuses the reading, and the limit that holds now. An entry
without a record or before the first reading has no window and two nulls.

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
    " JOIN hub.subscription_quota q ON q.credential_id = c.id"
    " WHERE c.owner_id = %s AND c.kind = ANY(%s) AND c.is_primary"
)
"""The newest readings of the primary records whose reading is kept with the record, each with the start of its
refusal: of a row last refused before the column `unreadable_since` was there the time of that reading."""


def quota_rows(connection: Connection, user_id: UUID) -> list[dict[str, Any]]:
    """The quota windows of the user that are kept with their owner, in the caller's connection."""
    rows = connection.execute(
        'SELECT "window", used_percent, resets_at, severity, fetched_at, device_id FROM hub.quota_snapshot'
        ' WHERE owner_id = %s ORDER BY fetched_at DESC, "window"',
        (user_id,),
    ).fetchall()
    return [
        {
            "window": window,
            "used_percent": used,
            "resets_at": None if resets is None else format_time(resets),
            "severity": severity,
            "fetched_at": format_time(fetched),
            "device_id": str(device),
        }
        for window, used, resets, severity, fetched, device in rows
    ]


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


def own_quotas(connection: Connection, user: UUID, now: datetime) -> list[dict[str, Any]]:
    """`providers` (module docstring)."""
    recorded = [entry.kind for entry in SUBSCRIPTIONS if not by_owner(entry.kind, True)]
    read = {row[0]: row[1:] for row in connection.execute(RECORD_READINGS, (user, recorded)).fetchall()}
    keys = {entry.kind: _limit_key(entry, user) for entry in SUBSCRIPTIONS}
    held = limits.states(connection, keys.values(), now)
    found = []
    for entry in SUBSCRIPTIONS:
        limited = None
        if entry.kind not in recorded:
            windows, refused = quota_rows(connection, user), unreadable_since(connection, user)
            limited = reported_limit(connection, user, now)
        elif entry.kind in read:
            listed, unreadable, fetched, device, since = read[entry.kind]
            at = {"fetched_at": format_time(fetched), "device_id": str(device)}
            rows = sorted(listed or [], key=lambda item: str(item["window"]))
            windows = [{**{name: item[name] for name in WINDOW}, **at} for item in rows]
            refused = {"since": format_time(since)} if unreadable else None
        else:
            windows, refused = [], None
        limit = held.get(keys[entry.kind])
        if limited is None and limit is not None:
            limited = _limited(limit.at, limit.until, refused is None)
        found.append({"provider": entry.family, "windows": windows, "unreadable": refused, "limited": limited})
    return found


def kept_with_owner(providers: list[dict[str, Any]]) -> dict[str, Any]:
    """The entry of `own_quotas` whose reading is kept with its owner: what an answer names beside `providers` for
    older clients, which know no other kind."""
    kept = {entry.family for entry in SUBSCRIPTIONS if by_owner(entry.kind, True)}
    return next(item for item in providers if item["provider"] in kept)
