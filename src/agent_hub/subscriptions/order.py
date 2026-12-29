"""The one order of the readings of a subscription, wherever they are kept: with their owner (`hub.quota_snapshot`,
`hub.quota_unreadable`, written here) or with their record (`hub.subscription_quota`, `agent_hub.subscriptions.store`).

Reports arrive in any order: a device sends what waited in its outbox after another one took the measuring over. The
hub keeps two times of a refusal, its start and the newest refusal, and decides by the time of observation:

- The newest observation says whether the subscription is readable. A report older than it never changes that.
- At the same time a reading that worked goes before a refusal, whichever arrives first: it proves that the provider
  answered then. Of two alike the later report stays.
- A newer refusal keeps the start of the refusal before it and becomes the newest one; after a reading that worked it is
  the start.
- A reading that worked, not older than the newest refusal, ends the refusal.
- A late one between the start and the newest refusal (or at the start) moves the start to the newest refusal: the
  refusal was interrupted, and of the refusals after it the newest is the only one still known. So the start is never
  before a reading that worked, and it is always the time of a refusal. With a further refusal between the two, whose
  time is not kept, it is later than the true start, never earlier.
- A late refusal changes nothing, also one before the start: a reading that worked may lie between the two, and the time
  of one that came too late is not kept. A late reading that worked from before the start changes nothing either.

`newer` and `interrupts` are the rule as SQL; both ways of keeping a reading use these two and no other comparison.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any
from uuid import UUID

import psycopg

Connection = psycopg.Connection[Any]


def newer(at: str, refused: str, *, than: str, than_refused: str) -> str:
    """SQL: the report of the time `at` takes the place of the one of `than`; each `refused` or read."""
    return f"(({than}, NOT {than_refused}) <= ({at}, NOT {refused}))"


def interrupts(at: str, *, start: str, newest: str) -> str:
    """SQL: a reading that worked at `at` lies between the start of a refusal and its newest one."""
    return f"({start} <= {at} AND {at} < {newest})"


AT = "%(at)s::timestamptz"
NEWEST = "COALESCE(refused_at, since)"
"""The newest refusal of a row of `hub.quota_unreadable`; null in one of a hub before the column (migration
`20261229080600_quota_unreadable_refused_at`)."""
_DROP = "DELETE FROM hub.quota_snapshot WHERE owner_id = %(owner)s::uuid AND " + newer(
    AT, "true", than="fetched_at", than_refused="false"
)
_REFUSE = (
    "INSERT INTO hub.quota_unreadable AS q (owner_id, since, refused_at, device_id)"
    f" SELECT %(owner)s::uuid, {AT}, {AT}, %(device)s"
    " WHERE NOT EXISTS (SELECT 1 FROM hub.quota_snapshot s WHERE s.owner_id = %(owner)s::uuid)"
    " ON CONFLICT (owner_id) DO UPDATE SET refused_at = EXCLUDED.refused_at, device_id = EXCLUDED.device_id WHERE "
    + newer("EXCLUDED.refused_at", "true", than="COALESCE(q.refused_at, q.since)", than_refused="true")
)
"""After `_DROP`: a window that is left was read at the time of the refusal or later."""
_END = "DELETE FROM hub.quota_unreadable WHERE owner_id = %(owner)s::uuid AND " + newer(
    AT, "false", than=NEWEST, than_refused="true"
)
_RESTART = f"UPDATE hub.quota_unreadable SET since = {NEWEST} WHERE owner_id = %(owner)s::uuid AND " + interrupts(
    AT, start="since", newest=NEWEST
)
_KEEP = (
    'INSERT INTO hub.quota_snapshot (owner_id, "window", used_percent, resets_at, severity, fetched_at, device_id)'
    " SELECT %(owner)s::uuid, %(window)s::text, %(used)s::real, %(resets)s::timestamptz, %(severity)s::text,"
    f" {AT}, %(device)s"
    " WHERE NOT EXISTS (SELECT 1 FROM hub.quota_unreadable u WHERE u.owner_id = %(owner)s::uuid)"
    ' ON CONFLICT (owner_id, "window") DO UPDATE SET'
    " used_percent = EXCLUDED.used_percent, resets_at = EXCLUDED.resets_at, severity = EXCLUDED.severity,"
    " fetched_at = EXCLUDED.fetched_at, device_id = EXCLUDED.device_id"
    " WHERE hub.quota_snapshot.fetched_at <= EXCLUDED.fetched_at"
)
"""After `_END`: a refusal that is left is newer than the reading, whose windows are then not shown."""


def refused(connection: Connection, owner: UUID | str, at: datetime, device: UUID) -> None:
    """The provider refused the reading that is kept with `owner` at `at`: its older windows go, and the refusal is
    kept unless a reading worked then or later."""
    names = {"owner": owner, "at": at, "device": device}
    connection.execute(_DROP, names)
    connection.execute(_REFUSE, names)


def worked(
    connection: Connection,
    owner: UUID | str,
    at: datetime,
    device: UUID,
    windows: list[tuple[str, float, datetime | None, str | None]],
) -> None:
    """A reading that is kept with `owner` worked at `at`, with its `windows` (name, use, reset, severity), each kept
    when it is the newest one of its name and no later refusal holds."""
    names = {"owner": owner, "at": at, "device": device}
    connection.execute(_END, names)
    connection.execute(_RESTART, names)
    values = [
        {**names, "window": name, "used": used, "resets": resets, "severity": severity}
        for name, used, resets, severity in windows
    ]
    with connection.cursor() as cursor:
        cursor.executemany(_KEEP, values)
