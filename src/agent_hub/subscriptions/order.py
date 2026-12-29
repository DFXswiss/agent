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

A reading that worked names windows, and not every one names them all (`complete`): the usage document a device polls is
the whole picture, the headers of an answer the central model relay passed on are a part of it - the 5 hours, the week
or both, never the week of a model. So each window counts by the time it was observed at:

- A complete reading ends every window observed before it that it does not name: the provider no longer names it.
- A partial one changes the windows it names and no other one: an exhausted window it leaves out stays.
- A late reading changes a window only where nothing newer is known of it, and brings none back that a newer complete
  one no longer named (`counts`). So the same reports leave the same windows in every order.
- A refusal counts as a complete reading without windows: it ends every window observed before it, also when it is late.

For that the time of the newest complete reading or refusal is kept beside the windows (`whole_at`; null: none is
known), and the time of each window: with the owner in its row, with the record in `windows_at` (null: every window is
of `fetched_at`).

`newer`, `interrupts` and `counts` are the rule as SQL; both ways of keeping a reading use these and no other
comparison, also when a record moves from one to the other. `merged` is the rule for the windows kept with a record.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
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


def counts(at: str, *, whole: str) -> str:
    """SQL: a window observed at `at` stands beside the newest complete reading, or refusal, of the
    time `whole` (null: none)."""
    return f"({whole} IS NULL OR {whole} <= {at})"


RELAYED = frozenset({"five_hour", "seven_day"})
"""The windows an answer of the provider names in its headers (`agent_runner.relay.wires.WINDOW_HEADERS`)."""


def complete(
    windows: Iterable[str], *, family: str | None, account_ref: str | None, platform: Callable[[], bool]
) -> bool:
    """Whether a reading that worked names every window the provider has for the subscription now, by what the item of
    any released runner tells: only a central executor, a `platform` device, sends the windows of answers, and no answer
    of the second program (`family`) names one; only the poll names the account behind the token or the week of a model.
    A poll that shows none of these counts as partial: what it leaves out then stays until its reset, or until a
    complete reading, and is never lost."""
    if family is not None or account_ref is not None or not RELAYED.issuperset(windows):
        return True
    return not platform()


def merged(table: str) -> str:
    """SQL: the windows `table` keeps with a record and those of the report `EXCLUDED`, each the newest one that counts,
    as the rows `(item, at)`; the report's own at the same time."""

    def of(source: str, turn: int) -> str:
        at = f"COALESCE(({source}.windows_at ->> (value ->> 'window'))::timestamptz, {source}.fetched_at)"
        return f"SELECT value AS item, {at} AS at, {turn} AS turn FROM jsonb_array_elements({source}.windows)"

    return (
        "SELECT DISTINCT ON (r.item ->> 'window') r.item, r.at"
        f" FROM ({of(table, 0)} UNION ALL {of('EXCLUDED', 1)}) r"
        f" WHERE {counts('r.at', whole=f'GREATEST({table}.whole_at, EXCLUDED.whole_at)')}"
        " ORDER BY r.item ->> 'window', r.at DESC, r.turn DESC"
    )


AT = "%(at)s::timestamptz"
NEWEST = "COALESCE(refused_at, since)"
"""The newest refusal of a row of `hub.quota_unreadable`; null in one of a hub before the column (migration
`20261229080600_quota_unreadable_refused_at`)."""
_DROP = "DELETE FROM hub.quota_snapshot WHERE owner_id = %(owner)s::uuid AND " + newer(
    AT, "true", than="fetched_at", than_refused="false"
)
"""The windows observed before a refusal."""
_REFUSE = (
    "INSERT INTO hub.quota_unreadable AS q (owner_id, since, refused_at, device_id)"
    f" SELECT %(owner)s::uuid, {AT}, {AT}, %(device)s"
    " WHERE NOT EXISTS (SELECT 1 FROM hub.quota_snapshot s WHERE s.owner_id = %(owner)s::uuid)"
    " ON CONFLICT (owner_id) DO UPDATE SET refused_at = EXCLUDED.refused_at, device_id = EXCLUDED.device_id WHERE "
    + newer("EXCLUDED.refused_at", "true", than="COALESCE(q.refused_at, q.since)", than_refused="true")
)
"""After `_DROP`: windows that are left are of a reading at the time of the refusal or later."""
_END = (
    "DELETE FROM hub.quota_unreadable WHERE owner_id = %(owner)s::uuid AND "
    + newer(AT, "false", than=NEWEST, than_refused="true")
    + f" RETURNING {NEWEST}"
)
"""The refusal a reading that worked ends; its time stays with the windows (`whole_at`)."""
_RESTART = f"UPDATE hub.quota_unreadable SET since = {NEWEST} WHERE owner_id = %(owner)s::uuid AND " + interrupts(
    AT, start="since", newest=NEWEST
)
_READABLE = "NOT EXISTS (SELECT 1 FROM hub.quota_unreadable u WHERE u.owner_id = %(owner)s::uuid)"
_LEFT_OUT = (
    f"DELETE FROM hub.quota_snapshot WHERE owner_id = %(owner)s::uuid AND fetched_at < {AT}"
    f' AND "window" <> ALL(%(named)s::text[]) AND {_READABLE}'
)
"""The windows a complete reading does not name, observed before it; the history keeps them."""
_KEEP = (
    'INSERT INTO hub.quota_snapshot (owner_id, "window", used_percent, resets_at, severity, fetched_at, device_id)'
    " SELECT %(owner)s::uuid, %(window)s::text, %(used)s::real, %(resets)s::timestamptz, %(severity)s::text,"
    f" {AT}, %(device)s"
    f" WHERE {_READABLE} AND NOT EXISTS (SELECT 1 FROM hub.quota_snapshot s WHERE s.owner_id = %(owner)s::uuid"
    f" AND NOT {counts(AT, whole='s.whole_at')})"
    ' ON CONFLICT (owner_id, "window") DO UPDATE SET'
    " used_percent = EXCLUDED.used_percent, resets_at = EXCLUDED.resets_at, severity = EXCLUDED.severity,"
    " fetched_at = EXCLUDED.fetched_at, device_id = EXCLUDED.device_id"
    " WHERE hub.quota_snapshot.fetched_at <= EXCLUDED.fetched_at"
)
"""After `_END`: a refusal that is left is newer than the reading, whose windows are then not shown."""
_WHOLE = (
    "UPDATE hub.quota_snapshot q SET whole_at = w.at"
    " FROM (SELECT GREATEST(max(whole_at), %(whole_at)s::timestamptz) AS at"
    " FROM hub.quota_snapshot WHERE owner_id = %(owner)s::uuid) w"
    " WHERE q.owner_id = %(owner)s::uuid AND q.whole_at IS DISTINCT FROM w.at"
)
"""After `_KEEP`: every window of the owner names the newest complete reading or refusal, also one a
partial reading added."""


def refused(connection: Connection, owner: UUID | str, at: datetime, device: UUID) -> None:
    """The provider refused the reading that is kept with `owner` at `at`: its older windows go, and the refusal is
    kept unless a reading worked then or later."""
    names = {"owner": owner, "at": at, "device": device, "whole_at": at}
    connection.execute(_DROP, names)
    connection.execute(_REFUSE, names)
    connection.execute(_WHOLE, names)


def worked(
    connection: Connection,
    owner: UUID | str,
    at: datetime,
    device: UUID,
    windows: list[tuple[str, float, datetime | None, str | None]],
    *,
    whole: bool,
) -> None:
    """A reading that is kept with `owner` worked at `at`, with its `windows` (name, use, reset, severity), each kept
    when it is the newest one of its name, no later refusal and no later complete reading ended it; `whole`: the
    reading is a `complete` one."""
    names: dict[str, Any] = {"owner": owner, "at": at, "device": device}
    ended = connection.execute(_END, names).fetchone()
    names["whole_at"] = at if whole else None if ended is None else ended[0]
    connection.execute(_RESTART, names)
    if whole:
        connection.execute(_LEFT_OUT, {**names, "named": [name for name, *_ in windows]})
    values = [
        {**names, "window": name, "used": used, "resets": resets, "severity": severity}
        for name, used, resets, severity in windows
    ]
    with connection.cursor() as cursor:
        cursor.executemany(_KEEP, values)
    connection.execute(_WHOLE, names)
