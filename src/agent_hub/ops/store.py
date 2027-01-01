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
- `changed_at`: since when the item has this state and colour without a gap, kept by `write`: a row that ended before it
  was measured again begins anew, for nobody knows what was in between.

**Writing.** Every writer takes its `turn` - a transaction that holds the one advisory lock of the writers from before
its first read -, reads what its items say, calls `write` with all items of the kinds it owns, and `announce` with the
result after the commit. So no writer stores what it read before another one wrote. An item whose figures were found
outside the turn (`Item.outside`: the memory of a process, a query at another system) never replaces a newer
measurement. `write` puts the rows, removes the owned rows that are not among the items any more, turns
every expired row of any writer grey - so a writer that stopped leaves no green behind -, and keeps the row `summary`
(the number of items per colour) in the same transaction: no request and no client counts (KONZEPT E-101). A row that
says the same as before and would hold less than `RENEW_SECONDS` longer stays as it is, so passes that follow each other
quickly announce nothing new; of a later measurement from outside the turn only its time is stored, without an event.

**Reading.** A colour holds from `measured_at` until `stale_at`, and every writer and reader compares both with the
clock: a measurement of the future, as after a clock that was set back, says as little about now as an old one. `read`
serves a row outside that time grey and orders it among the grey ones, and the summary not at all. That compares a
stored time with the clock, as the fleet does for its stored answer (`outdated`); it derives no state. `stale_at` is
part of the answer, so a page that stays open turns grey at the same moment without asking. A search (`Search`) selects
among all stored rows before the limit cuts them. The summary and the items are two statements: the caller reads both
from one snapshot (`agent_hub.db.snapshot.read`).

**The event.** `announce` sends the content-free frame `platform_operations` to every platform admin, the people who may
read the page (`agent_hub.platform.fleet.ADMIN_ROLES`), when the pass wrote anything: an item appeared, left or changed,
or its measurement was renewed, which moves its end. So an open page learns of both by the event and never asks at an
interval (KONZEPT E-105). A pass sends each person at most one frame, whatever it wrote; how many passes there
are is bounded by the spacing of the jobs (`agent_hub.ops.SPACING_SECONDS`), and what only renews a row by
`RENEW_SECONDS`.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Collection, Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

import psycopg
from psycopg.types.json import Jsonb

from agent_hub.crypto.encoding import format_time
from agent_hub.platform.fleet import ADMIN_ROLES
from agent_hub.platform.fleet_state import OFFLINE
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
NUMBER = "number"
"""The field of `value` that tells items of one name apart (`agent_hub.platform.fleet.name_numbers`)."""
QUIET = "quiet"
"""What a search calls the state `ok` of the evaluation of the alert rules: the page has a word of its own for it."""
_RANK = "CASE WHEN measured_at > %(now)s OR stale_at <= %(now)s THEN 2 ELSE rank END"
"""The stored rank of the colour, that of grey (2) outside the time the row holds: it stands where it is shown."""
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
    outside: bool = False
    """Found outside the writer's turn: a newer stored measurement stays."""
    connected_at: datetime | None = None
    """Of a device: since when its connection runs that no event has ended yet, whatever its heartbeats say; None
    without one. It is not stored and only tells what the clock alone did (`Written.untold`)."""
    ended: frozenset[datetime] = frozenset()
    """Of a source: when those of its results ended that no longer count. It is not stored either and tells the same."""

    def __post_init__(self) -> None:
        if self.colour not in COLOURS:
            raise ValueError(f"unknown colour of an item: {self.colour}")
        measured = self.measured_at is not None and self.stale_at is not None and self.stale_at > self.measured_at
        if self.colour != GREY and not measured:
            raise ValueError("an item without a measurement and its end is grey")


@dataclass(frozen=True)
class Search:
    """What a search asks for: the items whose shown texts hold `text`, whatever its case - the name, and of an alert
    the device and the labels it names -, or whose kind, state or alert rule is among those the client found the text
    in: the words for them are the client's, in the reader's language. Of several items of one name the page shows the
    number too, so a text that ends with a number finds exactly that one, alone or behind the name (`name 501`)."""

    text: str
    kinds: Sequence[str] = ()
    states: Sequence[str] = ()
    rules: Sequence[str] = ()


LOCK_SQL = "SELECT pg_catalog.pg_advisory_xact_lock(%s)"
STORED_SQL = "SELECT key, kind, ref, name, state, colour, value, stale_at, measured_at FROM hub.ops_item"
WRITE_SQL = (
    "INSERT INTO hub.ops_item AS i (key, kind, ref, name, state, colour, value, measured_at, stale_at, changed_at)"
    " SELECT n.key, n.kind, n.ref, n.name, n.state, n.colour, n.value, n.measured_at, n.stale_at, %s"
    " FROM unnest(%s::text[], %s::text[], %s::text[], %s::text[], %s::text[], %s::text[], %s::jsonb[],"
    " %s::timestamptz[], %s::timestamptz[])"
    " AS n (key, kind, ref, name, state, colour, value, measured_at, stale_at)"
    " ON CONFLICT (key) DO UPDATE SET kind = EXCLUDED.kind, ref = EXCLUDED.ref, name = EXCLUDED.name,"
    " state = EXCLUDED.state, colour = EXCLUDED.colour, value = EXCLUDED.value, measured_at = EXCLUDED.measured_at,"
    " stale_at = EXCLUDED.stale_at, changed_at = CASE WHEN i.state = EXCLUDED.state AND i.colour = EXCLUDED.colour"
    " AND (i.colour = 'grey' OR (i.measured_at <= EXCLUDED.changed_at AND i.stale_at > EXCLUDED.changed_at))"
    " THEN i.changed_at ELSE EXCLUDED.changed_at END"
)
GREY_SQL = "UPDATE hub.ops_item SET colour = 'grey', changed_at = %s WHERE key = ANY(%s)"
GONE_SQL = "DELETE FROM hub.ops_item WHERE key = ANY(%s)"
PEOPLE_SQL = (
    "SELECT DISTINCT user_id FROM hub.platform_role WHERE role = ANY(%s) AND revoked_seq IS NULL ORDER BY user_id"
)
SEARCH_SQL = (
    " AND (strpos(lower(name), lower(%(text)s::text)) > 0"
    " OR (value ->> 'number' = substring(%(text)s::text from '[0-9]+$')"
    " AND strpos(lower(concat_ws(' ', name, value ->> 'number')), lower(%(text)s::text)) > 0)"
    " OR strpos(lower(value ->> 'device_name'), lower(%(text)s::text)) > 0"
    " OR (kind = 'alert' AND EXISTS (SELECT 1 FROM jsonb_each_text(value -> 'labels') l"
    " WHERE l.key NOT IN ('device', 'scope', 'statement') AND strpos(lower(l.value), lower(%(text)s::text)) > 0))"
    " OR kind = ANY(%(kinds)s::text[])"
    f" OR CASE WHEN kind = 'alerts' AND state = 'ok' THEN '{QUIET}' ELSE state END = ANY(%(states)s::text[])"
    " OR (kind = 'alert' AND ref = ANY(%(rules)s::text[])))"
)
"""The condition of `Search`. It leaves out the labels the page does not show (`SILENT` of
`web/src/ui/screens/platform-alerts/words.ts`): the ID of a device, whose name stands beside it, that of a statement,
and that a rule is about the platform as a whole."""


@dataclass(frozen=True)
class Written:
    """What a `write` did: whom to tell when it wrote anything, and when the next row expires."""

    changed: bool
    people: tuple[UUID, ...] = ()
    expires_at: datetime | None = None
    moved: tuple[Item, ...] = ()
    """The items of this writer that appeared, left (as they were) or say something else than their row; never a renewed
    measurement, and never an item that only has its colour again after its row had ended."""
    kept: frozenset[str] = frozenset()
    """The keys of the items that were left out because of a newer stored measurement (`Item.outside`)."""
    gone: frozenset[str] = frozenset()
    """The keys of `moved` whose item left: its row is removed."""
    untold: frozenset[str] = frozenset()
    """The keys of `moved` whose change no event of the item can tell: the clock alone made it, or another device of its
    name came or went (`_untold`)."""


@contextmanager
def turn(context: Any) -> Iterator[tuple[Connection, datetime]]:
    """The turn of a writer (module docstring): its transaction, which holds the lock of the writers, and the time,
    taken once it holds it. Everything a writer stores it reads in here; what it cannot, it marks (`Item.outside`)."""
    with context.pool.connection() as connection, connection.transaction():
        connection.execute(LOCK_SQL, (WRITE_LOCK,))
        yield connection, context.clock()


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


def holds(measured_at: datetime | None, stale_at: datetime | None, now: datetime) -> bool:
    """Whether a measurement says something about `now`: it was made, not in the future, and has not ended."""
    return measured_at is not None and stale_at is not None and measured_at <= now < stale_at


def _current(row: tuple[Any, ...], now: datetime) -> bool:
    """`holds` of a stored `row` (`STORED_SQL` without its key)."""
    return holds(row[7], row[6], now)


def _says(row: tuple[Any, ...], item: Item) -> bool:
    return bool(row[:6] == (item.kind, item.ref, item.name, item.state, item.colour, dict(item.value)))


def _confirmed(row: tuple[Any, ...], item: Item) -> Item | None:
    """What is stored of an `item` whose `row` stays as it is (`_lasts`): for one found outside the turn the time of its
    later measurement, which a delayed older one is compared with (`_superseded`). The row keeps its end, the one the
    open pages know, so this is no news for them and the next renewal still counts from it."""
    if item.outside and item.measured_at is not None and row[7] is not None and item.measured_at > row[7]:
        return replace(item, stale_at=row[6])
    return None


def _lasts(row: tuple[Any, ...] | None, item: Item, now: datetime) -> bool:
    """Whether the stored `row` says what `item` says and holds nearly as long."""
    if row is None or not _says(row, item):
        return False
    end = row[6]
    if item.colour == GREY and end == item.stale_at:  # never measured, or a measurement that has ended for good
        return True
    if end is None or item.stale_at is None:
        return False
    return _current(row, now) and timedelta(0) <= item.stale_at - end < timedelta(seconds=RENEW_SECONDS)


def _superseded(row: tuple[Any, ...] | None, item: Item, now: datetime) -> bool:
    """Whether `item` was found outside the turn and before the stored measurement: an older one never counts again,
    also when the newer one has ended, and one that was never measured not while the stored one holds."""
    if not item.outside or row is None:
        return False
    if item.measured_at is None:
        return _current(row, now)
    return row[7] is not None and item.measured_at < row[7] <= now


def _shown(item: Item, now: datetime) -> Item:
    """The item as it stands now: grey outside the time its measurement holds."""
    return item if item.colour == GREY or holds(item.measured_at, item.stale_at, now) else replace(item, colour=GREY)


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


def _moved(
    stored: Mapping[str, tuple[Any, ...]], items: Sequence[Item], gone: Collection[str], now: datetime
) -> tuple[Item, ...]:
    """`Written.moved`. A row that had ended is grey for that alone: the same item in its colour again is no change."""

    def changed(item: Item) -> bool:
        row = stored.get(item.key)
        if row is None or _says(row, item):
            return row is None
        same = (*row[:4], row[5]) == (item.kind, item.ref, item.name, item.state, dict(item.value))
        resumed = row[6] is not None and not _current(row, now) and same
        return not resumed

    left = [Item(key, row[0], row[3], GREY, row[1], row[2]) for key, row in stored.items() if key in gone]
    return (*(item for item in items if changed(item)), *left)


def _clocked(row: tuple[Any, ...], item: Item) -> bool:
    """Whether a device became offline, or is no longer, while one connection lasted: its heartbeats are late, and the
    clock says so before the connection ends with its event (`agent_hub.stream.presence.expire`). A late heartbeat then
    takes it back without one. The connection was there already when the stored `row` was measured offline."""
    if item.connected_at is None or (row[3] == OFFLINE) == (item.state == OFFLINE):
        return False
    return item.state == OFFLINE or (row[7] is not None and item.connected_at <= row[7])


def _told(
    kind: str, ref: str | None, name: str | None, state: str, value: Mapping[str, Any], *, clocked: bool
) -> object:
    """What events tell of an item: all of it but its number among those of its name, for which the other one has the
    event, and while the clock made it offline or took that back (`clocked`), but that alone."""
    said = {field: found for field, found in value.items() if field != NUMBER}
    if clocked:
        said.pop("last_seen_at", None)
        said["reasons"] = [reason for reason in said.get("reasons", ()) if reason != OFFLINE]
        return kind, ref, name, None, said  # the state follows from the reasons
    return kind, ref, name, state, said


def _untold(row: tuple[Any, ...] | None, item: Item) -> bool:
    """`Written.untold`: whether nothing an event tells differs between the stored `row` and the `item`. So a lost event
    shows also when the clock changed something at the same time. Where the result that decided the line of a source has
    ended, the next one decides it, which was there before."""
    if row is None:
        return False
    if row[6] in item.ended and row[:3] == (item.kind, item.ref, item.name):
        return True
    clocked = _clocked(row, item)
    after = _told(item.kind, item.ref, item.name, item.state, item.value, clocked=clocked)
    return _told(row[0], row[1], row[2], row[3], row[5], clocked=clocked) == after


def write(connection: Connection, items: Sequence[Item], now: datetime, *, owns: Collection[str]) -> Written:
    """Store the items of a writer that owns the kinds `owns` (module docstring), inside the caller's `turn`."""
    if SUMMARY in owns or any(item.kind not in owns for item in items):
        raise ValueError("a writer stores only items of the kinds it owns")
    connection.execute(LOCK_SQL, (WRITE_LOCK,))
    stored = {row[0]: row[1:] for row in connection.execute(STORED_SQL).fetchall()}
    counted = stored.pop(SUMMARY, None)
    kept = frozenset(item.key for item in items if _superseded(stored.get(item.key), item, now))
    items = [_shown(item, now) for item in items if item.key not in kept]
    given = {item.key: item for item in items}
    gone = [key for key, row in stored.items() if row[0] in owns and key not in given and key not in kept]
    moved = _moved(stored, items, gone, now)
    rows = ((item, stored.get(item.key)) for item in moved if item.key not in gone)
    untold = frozenset(item.key for item, row in rows if _untold(row, item))
    left = frozenset(gone)
    others = {key: row for key, row in stored.items() if key not in given and key not in gone}
    expired = [key for key, row in others.items() if row[4] != GREY and not _current(row, now)]
    puts = [item for item in items if not _lasts(stored.get(item.key), item, now)]
    lasts = [item for item in items if _lasts(stored.get(item.key), item, now)]
    confirmed = [found for item in lasts if (found := _confirmed(stored[item.key], item)) is not None]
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
        if not _lasts(counted, summary, now):
            puts.append(summary)
    elif counted is not None:  # no item, no summary: the page shows its empty state
        gone.append(SUMMARY)
    if gone:
        connection.execute(GONE_SQL, (gone,))
    if expired:
        connection.execute(GREY_SQL, (now, expired))
    if puts or confirmed:
        _put(connection, [*puts, *confirmed], now)
    changed = bool(gone or expired or puts)
    people = [row[0] for row in connection.execute(PEOPLE_SQL, (list(ADMIN_ROLES),)).fetchall()] if changed else []
    return Written(changed, tuple(people), min(ends, default=None), moved, kept, left, untold)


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


def read(
    connection: Connection, now: datetime, *, order: str, limit: int, search: Search | None = None
) -> dict[str, Any]:
    """The answer of `GET /v1/platform/operations` and of its search (module docstring), in the caller's one snapshot:
    the summary of all items, and at most `limit` of those asked for."""
    found = connection.execute(
        "SELECT value, measured_at, stale_at FROM hub.ops_item"
        " WHERE key = %(key)s AND measured_at <= %(now)s AND stale_at > %(now)s",
        {"key": SUMMARY, "now": now},
    ).fetchone()
    values: dict[str, Any] = {"summary": SUMMARY, "now": now, "limit": limit + 1}
    if search is not None:
        named = {"kinds": list(search.kinds), "states": list(search.states), "rules": list(search.rules)}
        values |= {"text": search.text, **named}
    rows = connection.execute(
        "SELECT key, kind, ref, name, state, colour, value, measured_at, stale_at, changed_at FROM hub.ops_item"
        f" WHERE key <> %(summary)s{'' if search is None else SEARCH_SQL}"
        f" ORDER BY {ORDERS[order]} LIMIT %(limit)s",
        values,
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
    return {
        "key": key,
        "kind": kind,
        "ref": ref,
        "name": name,
        "state": state,
        "colour": colour if holds(measured_at, stale_at, now) else GREY,
        "value": value,
        "measured_at": None if measured_at is None else format_time(measured_at),
        "stale_at": None if stale_at is None else format_time(stale_at),
        "changed_at": format_time(changed_at),
    }
