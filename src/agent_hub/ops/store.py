"""The stored items of the operations page (`hub.ops_item`, hub migration `20261231113500_ops_item`, ADR-4753).

**The row contract** (08-monitoring.md section 8). One row per item, found by its `key`:

- `kind`: what the item is (`device`, `hub`, `database`, ...); a writer owns its kinds, no two writers share one;
- `ref`: the ID of the item within its kind, None where the kind has exactly one item;
- `name`: the item's own name, None where the kind names it;
- `state`: a code the page puts into words; a code it does not know is shown as a neutral word;
- `colour`: `green` only for fresh good data, `yellow` and `red` for a bad state, `grey` for missing or old data;
- `value`: the few figures shown beside the state, stable while nothing changed (no duration, no time of the pass);
- `measured_at`, `stale_at`: when the state was measured and until when it holds. Both are required for every colour but
  grey (`Item` and the table refuse a row without them);
- `changed_at`: since when the item has this state and colour, kept by `write`.

**Writing.** Every writer calls `write` with all items of the kinds it owns, in its own transaction, and `announce` with
the result after the commit. `write` puts the rows, removes the owned rows that are not among the items any more, turns
every expired row of any writer grey - so a writer that stopped leaves no green behind -, and keeps the row `summary`
(the number of items per colour) in the same transaction: no request and no client counts (KONZEPT E-101). Writers
follow each other through one advisory lock. A row that says the same as before and would hold less than `RENEW_SECONDS`
longer stays as it is, so passes that follow each other quickly write and announce nothing new.

**Reading.** Every reader applies `stale_at`: the stored colour holds only until then. `read` serves a row whose time
has passed grey and orders it among the grey ones, and the summary not at all, because both speak about data that is old
by then. That compares a stored time with the clock, as the fleet does for its stored answer (`outdated`); it derives no
state. `stale_at` is part of the answer, so a page that stays open turns grey at the same moment without asking.

**The event.** `announce` sends the content-free frame `platform_operations` to every person with a live platform role
when the pass wrote anything: an item appeared, left or changed, or its measurement was renewed, which moves its end. So
an open page learns of both by the event and never asks at an interval (KONZEPT E-105). A pass sends each person at most
one frame, whatever it wrote; how many passes there are is bounded by the spacing of the jobs
(`agent_hub.ops.SPACING_SECONDS`), and what only renews a row by `RENEW_SECONDS`.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

import psycopg
from psycopg.types.json import Jsonb

from agent_hub.crypto.encoding import format_time
from agent_hub.stream.publish import Audience, publish

Connection = psycopg.Connection[Any]

GREEN, YELLOW, RED, GREY = "green", "yellow", "red", "grey"
COLOURS = (GREEN, YELLOW, RED, GREY)
SUMMARY = "summary"
"""The key and the kind of the row with the number of items per colour; no writer owns it."""
COUNTED = "counted"
FRAME = "platform_operations"
FRESH_SECONDS = 60
"""How long the summary and an item of a pass of `ops.collect` hold: four passes."""
RENEW_SECONDS = 10
"""The least time by which a renewed measurement moves the end of an unchanged row (module docstring): below the
interval of `ops.collect`, so its regular passes renew, and those an event woke in between add no frame of their own."""
WRITE_LOCK = 4753
"""The advisory lock of the writers of `hub.ops_item`, held to the end of their transaction."""
LISTED_MAX = 500
_RANK = "CASE WHEN stale_at <= %(now)s THEN 2 ELSE rank END"
"""The stored rank of the colour, that of grey (2) once the row has expired: it stands where it is shown."""
ORDERS: Mapping[str, str] = {
    "state": f"{_RANK}, kind, lower(name), key",
    "kind": f"kind, {_RANK}, lower(name), key",
}
"""The orders of the list: the worst first, or by kind."""


@dataclass(frozen=True)
class Item:
    """One item as its writer found it (module docstring)."""

    key: str
    kind: str
    state: str
    colour: str
    ref: str | None = None
    name: str | None = None
    value: Mapping[str, Any] = field(default_factory=dict)
    measured_at: datetime | None = None
    stale_at: datetime | None = None

    def __post_init__(self) -> None:
        if self.colour not in COLOURS:
            raise ValueError(f"unknown colour of an item: {self.colour}")
        measured = self.measured_at is not None and self.stale_at is not None and self.stale_at > self.measured_at
        if self.colour != GREY and not measured:
            raise ValueError("an item without a measurement and its end is grey")


LOCK_SQL = "SELECT pg_catalog.pg_advisory_xact_lock(%s)"
STORED_SQL = "SELECT key, kind, ref, name, state, colour, value, stale_at FROM hub.ops_item"
WRITE_SQL = (
    "INSERT INTO hub.ops_item AS i (key, kind, ref, name, state, colour, value, measured_at, stale_at, changed_at)"
    " SELECT n.key, n.kind, n.ref, n.name, n.state, n.colour, n.value, n.measured_at, n.stale_at, %s"
    " FROM unnest(%s::text[], %s::text[], %s::text[], %s::text[], %s::text[], %s::text[], %s::jsonb[],"
    " %s::timestamptz[], %s::timestamptz[])"
    " AS n (key, kind, ref, name, state, colour, value, measured_at, stale_at)"
    " ON CONFLICT (key) DO UPDATE SET kind = EXCLUDED.kind, ref = EXCLUDED.ref, name = EXCLUDED.name,"
    " state = EXCLUDED.state, colour = EXCLUDED.colour, value = EXCLUDED.value, measured_at = EXCLUDED.measured_at,"
    " stale_at = EXCLUDED.stale_at, changed_at = CASE WHEN i.state = EXCLUDED.state AND i.colour = EXCLUDED.colour"
    " THEN i.changed_at ELSE EXCLUDED.changed_at END"
)
GREY_SQL = "UPDATE hub.ops_item SET colour = 'grey', changed_at = %s WHERE key = ANY(%s)"
GONE_SQL = "DELETE FROM hub.ops_item WHERE key = ANY(%s)"
PEOPLE_SQL = "SELECT DISTINCT user_id FROM hub.platform_role WHERE revoked_seq IS NULL ORDER BY user_id"


@dataclass(frozen=True)
class Written:
    """What a `write` did: whom to tell when it wrote anything, and when the next row expires."""

    changed: bool
    people: tuple[UUID, ...] = ()
    expires_at: datetime | None = None


def _put(connection: Connection, items: Sequence[Item], now: datetime) -> None:
    connection.execute(
        WRITE_SQL,
        (
            now,
            [item.key for item in items],
            [item.kind for item in items],
            [item.ref for item in items],
            [item.name for item in items],
            [item.state for item in items],
            [item.colour for item in items],
            [Jsonb(dict(item.value)) for item in items],
            [item.measured_at for item in items],
            [item.stale_at for item in items],
        ),
    )


def _holds(row: tuple[Any, ...] | None, item: Item, now: datetime) -> bool:
    """Whether the stored `row` (`STORED_SQL` without its key) says what `item` says and holds nearly as long."""
    if row is None or row[:6] != (item.kind, item.ref, item.name, item.state, item.colour, dict(item.value)):
        return False
    end = row[6]
    if item.colour == GREY and end == item.stale_at:  # never measured, or a measurement that has ended for good
        return True
    if end is None or item.stale_at is None:
        return False
    return bool(end > now and timedelta(0) <= item.stale_at - end < timedelta(seconds=RENEW_SECONDS))


def summary_of(colours: Collection[str], ends: Collection[datetime], now: datetime) -> Item:
    """The row `summary` over the colours of all items; it holds no longer than the first coloured item (`ends`)."""
    counts = Counter(colours)
    return Item(
        key=SUMMARY,
        kind=SUMMARY,
        state=COUNTED,
        colour=GREY,
        value={"total": len(colours), **{colour: counts[colour] for colour in COLOURS}},
        measured_at=now,
        stale_at=min([*ends, now + timedelta(seconds=FRESH_SECONDS)]),
    )


def write(connection: Connection, items: Sequence[Item], now: datetime, *, owns: Collection[str]) -> Written:
    """Store the items of a writer that owns the kinds `owns` (module docstring), inside the caller's transaction."""
    if SUMMARY in owns or any(item.kind not in owns for item in items):
        raise ValueError("a writer stores only items of the kinds it owns")
    connection.execute(LOCK_SQL, (WRITE_LOCK,))
    stored = {row[0]: row[1:] for row in connection.execute(STORED_SQL).fetchall()}
    counted = stored.pop(SUMMARY, None)
    given = {item.key: item for item in items}
    gone = [key for key, row in stored.items() if row[0] in owns and key not in given]
    others = {key: row for key, row in stored.items() if key not in given and key not in gone}
    expired = [key for key, row in others.items() if row[4] != GREY and row[6] <= now]
    puts = [item for item in items if not _holds(stored.get(item.key), item, now)]
    renewed = {item.key for item in puts}
    lasting = [row for key, row in others.items() if row[4] != GREY and key not in expired]
    colours = [item.colour for item in items] + [row[4] for row in lasting]
    colours += [GREY] * (len(others) - len(lasting))
    ends = [
        item.stale_at if item.key in renewed else stored[item.key][6]
        for item in items
        if item.colour != GREY and item.stale_at is not None
    ]
    ends += [row[6] for row in lasting]
    if colours:
        summary = summary_of(colours, ends, now)
        if not _holds(counted, summary, now):
            puts.append(summary)
    elif counted is not None:  # no item, no summary: the page shows its empty state
        gone.append(SUMMARY)
    if gone:
        connection.execute(GONE_SQL, (gone,))
    if expired:
        connection.execute(GREY_SQL, (now, expired))
    if puts:
        _put(connection, puts, now)
    changed = bool(gone or expired or puts)
    people = [row[0] for row in connection.execute(PEOPLE_SQL).fetchall()] if changed else []
    return Written(changed, tuple(people), min(ends, default=None))


def state_of(connection: Connection, key: str) -> str | None:
    """The stored state of the item `key` for its writer, which replaces it in this transaction; None without a row. The
    lock of the writers is taken first, so nobody replaces it in between."""
    connection.execute(LOCK_SQL, (WRITE_LOCK,))
    row = connection.execute("SELECT state FROM hub.ops_item WHERE key = %s", (key,)).fetchone()
    return None if row is None else str(row[0])


def announce(written: Written) -> int:
    """Tell every person of `written` that the rows moved (module docstring), after the commit; how many."""
    for person in written.people:
        publish(Audience("user", person), FRAME, {})
    return len(written.people)


def read(connection: Connection, now: datetime, *, order: str, limit: int) -> dict[str, Any]:
    """The answer of `GET /v1/platform/operations` (module docstring): the summary and at most `limit` items."""
    found = connection.execute(
        "SELECT value, measured_at, stale_at FROM hub.ops_item WHERE key = %s AND stale_at > %s", (SUMMARY, now)
    ).fetchone()
    rows = connection.execute(
        "SELECT key, kind, ref, name, state, colour, value, measured_at, stale_at, changed_at FROM hub.ops_item"
        f" WHERE key <> %(summary)s ORDER BY {ORDERS[order]} LIMIT %(limit)s",
        {"summary": SUMMARY, "now": now, "limit": limit + 1},
    ).fetchall()
    summary = None
    if found is not None:
        summary = {**found[0], "measured_at": format_time(found[1]), "stale_at": format_time(found[2])}
    return {
        "as_of": format_time(now),
        "summary": summary,
        "items": [_item(row, now) for row in rows[:limit]],
        "truncated": len(rows) > limit,
    }


def _item(row: tuple[Any, ...], now: datetime) -> dict[str, Any]:
    key, kind, ref, name, state, colour, value, measured_at, stale_at, changed_at = row
    expired = stale_at is not None and stale_at <= now
    return {
        "key": key,
        "kind": kind,
        "ref": ref,
        "name": name,
        "state": state,
        "colour": GREY if expired else colour,
        "value": value,
        "measured_at": None if measured_at is None else format_time(measured_at),
        "stale_at": None if stale_at is None else format_time(stale_at),
        "changed_at": format_time(changed_at),
    }
