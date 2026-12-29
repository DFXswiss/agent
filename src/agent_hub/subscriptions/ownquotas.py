"""The quotas of every own subscription of a person, by its record ID (ADR-1892 section 6i): the list `subscriptions` of
`GET /v1/me/quotas` and of the `own` part of `GET /v1/orgs/{org}/quotas`.

`own_quotas(connection, owner, kinds)` gives one entry per listed record of the owner of `kinds`, of every provider in
the same form: `subscription_id`, `provider`, and - as the fields of before name them for the one record a form without
an ID means - `windows`, `unreadable` and `limited`. A figure is read by the ID of its record alone, so no entry shows one of
another record or of one that is gone: the readings and the limits are removed with their record.

A record is in the list when "My subscriptions" lists it (`outcomes.LISTED`). One whose measurement failed before its
first reading has no windows and is not `unreadable`: nothing is estimated. The order is by the ID, the oldest record
first, whichever of them is the primary one.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime
from typing import Any
from uuid import UUID

import psycopg

from agent_hub.crypto.encoding import format_time
from agent_hub.subscription_kinds import BY_KIND
from agent_hub.subscriptions import outcomes

Connection = psycopg.Connection[Any]
WINDOW = ("window", "used_percent", "resets_at", "severity")
OWN_QUOTAS = (
    "SELECT c.id, c.kind, q.windows, q.unreadable, COALESCE(q.unreadable_since, q.fetched_at), q.fetched_at,"
    " q.device_id, l.at, l.until, l.readable FROM hub.credential c"
    " LEFT JOIN hub.subscription_quota q ON q.credential_id = c.id"
    " LEFT JOIN hub.subscription_limit l ON l.credential_id = c.id"
    f" WHERE c.owner_id = %s AND c.kind = ANY(%s::text[]) AND {outcomes.LISTED} ORDER BY c.id"
)
"""Every listed subscription of an owner with its newest reading and its latest observed limit in one read: the records
by the index `credential_owner_kinds`, the rest by the primary keys."""


def windows_of(windows: Sequence[dict[str, Any]], fetched: datetime, device: UUID) -> list[dict[str, Any]]:
    """The windows of a reading by their name, each with the fetch and the device of the reading."""
    read = {"fetched_at": format_time(fetched), "device_id": str(device)}
    ordered = sorted(windows, key=lambda item: str(item["window"]))
    return [{**{key: item.get(key) for key in WINDOW}, **read} for item in ordered]


def limited_of(at: datetime, until: datetime | None, readable: bool) -> dict[str, Any]:
    """The latest observed limit of a subscription."""
    return {"at": format_time(at), "until": None if until is None else format_time(until), "readable": readable}


def own_quotas(connection: Connection, owner: UUID, kinds: Sequence[str]) -> list[dict[str, Any]]:
    """The list (module docstring). `kinds`: those the hub serves (`usage.polling.subscription_kinds`)."""
    found = []
    for row in connection.execute(OWN_QUOTAS, (owner, list(kinds))).fetchall():
        record, kind, windows, unreadable, since, fetched, device, at, until, readable = row
        found.append(
            {
                "subscription_id": str(record),
                "provider": BY_KIND[kind].family,
                "windows": [] if windows is None or unreadable else windows_of(windows, fetched, device),
                "unreadable": {"since": format_time(since)} if unreadable else None,
                "limited": None if at is None else limited_of(at, until, readable),
            }
        )
    return found
