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
- `latest_at`: the newest of the times the state was found from, None where `measured_at` is the only one. An item that
  follows from several times is as old as the oldest of them (`measured_at`); whether one of them lies in the future
  says the newest alone (`newest`);
- `changed_at`: since when the item has this state and colour as they are shown, without a gap (`_since`): a row that
  ended is grey since its `stale_at`, whatever colour it has and whenever a pass finds it (`begun`), and one measured
  again after that begins anew, for nobody knows what was in between.

**Writing.** Every writer takes its `turn` - a transaction that holds the one advisory lock of the writers from before
its first read -, reads what its items say, calls `write` with all items of the kinds it owns, and `announce` with the
result after the commit. So no writer stores what it read before another one wrote. An item whose figures were found
outside the turn (`Item.outside`: the memory of a process, a query at another system) never replaces a newer
measurement, also once that has ended (`_superseded`). `write` puts the rows, removes the owned rows that are not among
the items any more, turns every expired row of any writer grey - so a writer that stopped leaves no green behind -, and
keeps the row `summary` (the number of items per colour) in the same transaction: no request and no client counts
(KONZEPT E-101). A row that says the same as before and would hold less than `RENEW_SECONDS` longer stays as it is, so
passes that follow each other quickly announce nothing new; of a later measurement from outside the turn only its time
is stored, without an event.

**Reading.** A colour holds from `measured_at` until `stale_at`; every writer and reader compares both with the clock
(`holds`). A measurement dated more than `AHEAD_SECONDS` after now (`ahead`), also in a part of it (`latest_at`), is no
current one: the clock was set back since (08-monitoring.md section 8.5). It counts as ended now, and the first pass of
any writer stores that end, so it stays the same from then on. `read` serves a row that does not hold grey and orders it
among the grey ones, and the summary not at all. That compares stored times with the clock, as the fleet does for its
stored answer (`outdated`); it derives no state. `stale_at` is part of the answer, so a page that stays open turns grey
at the same moment without asking. A search (`Search`) selects among all stored rows before the limit cuts them, and the
cut takes what the text names exactly (`EXACT_SQL`) last. The summary and the items are two statements: the caller reads
both from one snapshot (`agent_hub.db.snapshot.read`).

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
AHEAD_SECONDS = 1
"""How far after now a measurement may be dated and still count: a writer has PostgreSQL's time and a reader that of its
hub process, which are less than a second apart."""
WRITE_LOCK = 4753
"""The advisory lock of the writers of `hub.ops_item`, held to the end of their transaction."""
LISTED_MAX = 500
QUIET = "quiet"
"""What a search calls the state `ok` of the evaluation of the alert rules: the page has a word of its own for it."""
_RANK = "CASE WHEN stale_at <= %(now)s OR greatest(measured_at, latest_at) > %(ahead)s THEN 2 ELSE rank END"
"""The stored rank of the colour, that of grey (2) where the row does not hold: it stands where it is shown."""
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
    latest_at: datetime | None = None
    """The newest of the times it was found from, where `measured_at` is not the only one."""

    def __post_init__(self) -> None:
        if self.colour not in COLOURS:
            raise ValueError(f"unknown colour of an item: {self.colour}")
        measured = self.measured_at is not None and self.stale_at is not None and self.stale_at > self.measured_at
        if self.colour != GREY and not measured:
            raise ValueError("an item without a measurement and its end is grey")

    @property
    def newest_at(self) -> datetime | None:
        """The time that says whether the item is dated in the future (`newest`)."""
        return newest(self.measured_at, self.latest_at)


@dataclass(frozen=True)
class Search:
    """What a search asks for: the items whose shown texts hold `text`, whatever its case - the name, and of an alert
    the device and the labels it names -, or whose kind, state or alert rule is among those the client found the text
    in: the words for them are the client's, in the reader's language. Of several items of one name the page shows the
    number too, so a text that ends with a number finds exactly that one, alone or behind the name (`name 501`). Where
    `text` reads like the page's label of such an item, `numbered` is that form of it, and a hit of either counts: an
    item may be named just like the label."""

    text: str
    kinds: Sequence[str] = ()
    states: Sequence[str] = ()
    rules: Sequence[str] = ()
    numbered: str = ""


LOCK_SQL = "SELECT pg_catalog.pg_advisory_xact_lock(%s)"
STORED_SQL = (
    "SELECT key, kind, ref, name, state, colour, value, stale_at, measured_at, changed_at, latest_at FROM hub.ops_item"
)
WRITE_SQL = (
    "INSERT INTO hub.ops_item"
    " (key, kind, ref, name, state, colour, value, measured_at, latest_at, stale_at, changed_at)"
    " SELECT * FROM unnest(%s::text[], %s::text[], %s::text[], %s::text[], %s::text[], %s::text[], %s::jsonb[],"
    " %s::timestamptz[], %s::timestamptz[], %s::timestamptz[], %s::timestamptz[])"
    " ON CONFLICT (key) DO UPDATE SET kind = EXCLUDED.kind, ref = EXCLUDED.ref, name = EXCLUDED.name,"
    " state = EXCLUDED.state, colour = EXCLUDED.colour, value = EXCLUDED.value, measured_at = EXCLUDED.measured_at,"
    " latest_at = EXCLUDED.latest_at, stale_at = EXCLUDED.stale_at, changed_at = EXCLUDED.changed_at"
)
GREY_SQL = (
    "UPDATE hub.ops_item i SET colour = 'grey', changed_at = e.since, stale_at = e.until"
    " FROM unnest(%s::text[], %s::timestamptz[], %s::timestamptz[]) AS e (key, since, until) WHERE i.key = e.key"
)
GONE_SQL = "DELETE FROM hub.ops_item WHERE key = ANY(%s)"
PEOPLE_SQL = (
    "SELECT DISTINCT user_id FROM hub.platform_role WHERE role = ANY(%s) AND revoked_seq IS NULL ORDER BY user_id"
)
NUMBERED_SQL = (
    " OR (value ->> 'number' = substring(%({0})s::text from '[0-9]+$')"
    " AND strpos(lower(concat_ws(' ', name, value ->> 'number')), lower(%({0})s::text)) > 0)"
)
SEARCH_SQL = (
    " AND (strpos(lower(name), lower(%(text)s::text)) > 0"
    f"{NUMBERED_SQL.format('text')}{NUMBERED_SQL.format('numbered')}"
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
EXACT_SQL = (
    "CASE WHEN lower(name) = lower(%(text)s::text) OR lower(concat_ws(' ', name, value ->> 'number'))"
    " IN (lower(%(text)s::text), NULLIF(lower(%(numbered)s::text), '')) THEN 2"
    " WHEN value ->> 'number' IN (%(text)s::text, %(numbered)s::text) THEN 1 ELSE 0 END"
)
"""How exactly the text of `Search` means a hit: 2 for its whole name or its name and number as the page shows them, 1
for its number alone. The limit leaves such hits first, however many others stand before them; they keep their place in
the order."""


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
    set_back: bool = False
    """An item or a row that this pass ended is dated in the future (`ahead`): the clock was set back."""


def clock(connection: Connection) -> datetime:
    """PostgreSQL's time at this moment, the one clock of the writers in every hub process."""
    now = connection.execute("SELECT pg_catalog.clock_timestamp()").fetchone()
    assert now is not None  # one row, always
    found: datetime = now[0]
    return found


@contextmanager
def turn(context: Any) -> Iterator[tuple[Connection, datetime]]:
    """The turn of a writer (module docstring): its transaction, which holds the lock of the writers, and the time
    of `clock`, taken once it holds it. Everything a writer stores it reads in here; what it cannot, it marks
    (`Item.outside`)."""
    with context.pool.connection() as connection, connection.transaction():
        connection.execute(LOCK_SQL, (WRITE_LOCK,))
        yield connection, clock(connection)


def _put(connection: Connection, items: Sequence[Item], since: Sequence[datetime]) -> None:
    connection.execute(
        WRITE_SQL,
        (
            [item.key for item in items],
            [item.kind for item in items],
            [item.ref for item in items],
            [item.name for item in items],
            [item.state for item in items],
            [item.colour for item in items],
            [Jsonb(dict(item.value)) for item in items],
            [item.measured_at for item in items],
            [item.latest_at for item in items],
            [item.stale_at for item in items],
            since,
        ),
    )


def ahead(measured_at: datetime | None, now: datetime) -> bool:
    """Whether a measurement is dated later than any clock of the hub may be (`AHEAD_SECONDS`): the clock was set back
    after it, so nobody knows how old it is."""
    return measured_at is not None and measured_at > now + timedelta(seconds=AHEAD_SECONDS)


def holds(measured_at: datetime | None, stale_at: datetime | None, now: datetime) -> bool:
    """Whether a measurement counts at `now`: it has not ended and does not lie in the future."""
    return stale_at is not None and now < stale_at and not ahead(measured_at, now)


def newest(measured_at: datetime | None, latest_at: datetime | None) -> datetime | None:
    """The newest of the times a state was found from (`latest_at`): `ahead` is asked of this one."""
    return max((at for at in (measured_at, latest_at) if at is not None), default=None)


def begun(changed_at: datetime, newest_at: datetime | None, stale_at: datetime | None, now: datetime) -> datetime:
    """Since when a stored row is what it is shown as at `now`, the same for a reader and for the writer that replaces
    it: since its change, and once it has ended since its end, for nothing is known of its item from then on. That holds
    for a grey row that was measured too. One dated in the future ends now."""
    since = min(changed_at, now)
    return since if stale_at is None or holds(newest_at, stale_at, now) else max(since, min(stale_at, now))


def _newest(row: tuple[Any, ...]) -> datetime | None:
    """`newest` of a stored `row` (`STORED_SQL` without its key)."""
    return newest(row[7], row[9])


def _current(row: tuple[Any, ...], now: datetime) -> bool:
    """`holds` of a stored `row`."""
    return holds(_newest(row), row[6], now)


def _begun(row: tuple[Any, ...], now: datetime) -> datetime:
    """`begun` of a stored `row`."""
    return begun(row[8], _newest(row), row[6], now)


def _since(row: tuple[Any, ...] | None, item: Item, now: datetime) -> datetime:
    """`changed_at` of an `item` that replaces `row`. The end of a row stays the begin of whatever grey state is stored
    without a new measurement (`begun`)."""
    if row is None:
        return now
    if row[6] is None or _current(row, now):
        return _begun(row, now) if (row[3], row[4]) == (item.state, item.colour) else now
    return now if holds(item.newest_at, item.stale_at, now) else _begun(row, now)


def _says(row: tuple[Any, ...], item: Item) -> bool:
    return bool(row[:6] == (item.kind, item.ref, item.name, item.state, item.colour, dict(item.value)))


def _lasts(row: tuple[Any, ...] | None, item: Item, now: datetime) -> bool:
    """Whether the stored `row` says what `item` says and holds nearly as long."""
    if row is None or not _says(row, item) or (ahead(_newest(row), now) and not ahead(item.newest_at, now)):
        return False
    end = row[6]
    if item.colour == GREY and end == item.stale_at:  # never measured, or a measurement that has ended for good
        return True
    if end is None or item.stale_at is None:
        return False
    return _current(row, now) and timedelta(0) <= item.stale_at - end < timedelta(seconds=RENEW_SECONDS)


def _superseded(row: tuple[Any, ...] | None, item: Item, now: datetime) -> bool:
    """Whether `item` was found outside the turn and before the stored measurement, the one place where an older one is
    dropped: also when the newer one has ended. One without a time that counts - never measured, or dated in the future
    (`ahead`) - waits while the stored one holds. A stored one dated in the future holds nothing back."""
    if not item.outside or row is None:
        return False
    if item.measured_at is None or ahead(item.measured_at, now):
        return _current(row, now)
    return row[7] is not None and not ahead(row[7], now) and item.measured_at < row[7]


def _dated(row: tuple[Any, ...] | None, item: Item, now: datetime) -> Item:
    """An item found outside the turn that was never measured, with the time of the last measurement in its `row`: what
    was measured before that one still counts no more (`_superseded`) when nothing is known in between. A time in the
    future says nothing of the kind."""
    if not item.outside or item.measured_at is not None or row is None or ahead(row[7], now):
        return item
    return replace(item, measured_at=row[7])


def _confirmed(row: tuple[Any, ...], item: Item) -> Item | None:
    """What is stored of an `item` whose `row` stays as it is (`_lasts`): for one found outside the turn the time of its
    later measurement, which an older one is compared with (`_superseded`). The row keeps its end, the one the open
    pages know, so this is no news for them."""
    if item.outside and item.measured_at is not None and row[7] is not None and item.measured_at > row[7]:
        return replace(item, stale_at=row[6])
    return None


def _shown(row: tuple[Any, ...] | None, item: Item, now: datetime) -> Item:
    """The item as it stands now: grey where its measurement does not hold. One dated in the future ends now; where its
    `row` has the same measurement and ended already, it keeps that end, so a later pass finds nothing new, also once
    the clock has caught up."""
    if holds(item.newest_at, item.stale_at, now):
        return item
    end = None if item.stale_at is None else min(item.stale_at, now)
    if end is not None and row is not None and row[6] is not None and row[6] <= now and _newest(row) == item.newest_at:
        end = row[6]
    return replace(item, colour=GREY, stale_at=end)


def summary_of(
    colours: Collection[str], dated: Collection[datetime], ends: Collection[datetime], now: datetime
) -> Item:
    """The row `summary` over the colours of all items. It holds no longer than the first coloured item (`ends`) and is
    as new as the newest time any of them was found from (`dated`), so after the clock was set back it never counts a
    colour that is not shown."""
    counts = Counter(colours)
    return Item(
        key=SUMMARY,
        kind=SUMMARY,
        state=COUNTED,
        colour=GREY,
        value={"total": len(colours), **{colour: counts[colour] for colour in COLOURS}},
        measured_at=max([now, *dated]),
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


def write(connection: Connection, items: Sequence[Item], now: datetime, *, owns: Collection[str]) -> Written:
    """Store the items of a writer that owns the kinds `owns` (module docstring), inside the caller's `turn`."""
    if SUMMARY in owns or any(item.kind not in owns for item in items):
        raise ValueError("a writer stores only items of the kinds it owns")
    connection.execute(LOCK_SQL, (WRITE_LOCK,))
    stored = {row[0]: row[1:] for row in connection.execute(STORED_SQL).fetchall()}
    counted = stored.pop(SUMMARY, None)
    kept = frozenset(item.key for item in items if _superseded(stored.get(item.key), item, now))
    found = ((stored.get(item.key), item) for item in items if item.key not in kept)
    items = [_shown(row, _dated(row, item, now), now) for row, item in found]
    given = {item.key: item for item in items}
    gone = [key for key, row in stored.items() if row[0] in owns and key not in given and key not in kept]
    moved = _moved(stored, items, gone, now)
    others = {key: row for key, row in stored.items() if key not in given and key not in gone}
    over = {key: row for key, row in others.items() if row[6] is not None and not _current(row, now)}
    expired = [key for key, row in over.items() if row[4] != GREY or row[6] > now]  # a grey one dated in the future too
    puts = [item for item in items if not _lasts(stored.get(item.key), item, now)]
    renewed = {item.key for item in puts}
    lasts = [item for item in items if item.key not in renewed]
    confirmed = [later for item in lasts if (later := _confirmed(stored[item.key], item)) is not None]
    lasting = [row for key, row in others.items() if row[4] != GREY and key not in expired]
    colours = [item.colour for item in items] + [row[4] for row in lasting]
    colours += [GREY] * (len(others) - len(lasting))
    ends = [
        item.stale_at if item.key in renewed else stored[item.key][6]
        for item in items
        if item.colour != GREY and item.stale_at is not None
    ]
    ends += [row[6] for row in lasting]
    fresh = {item.key: item.newest_at for item in [*puts, *confirmed]}
    times = [fresh.get(item.key) or _newest(stored[item.key]) for item in items if item.colour != GREY]
    dated = [at for at in [*times, *map(_newest, lasting)] if at is not None]  # a coloured item always has one
    if colours:
        summary = summary_of(colours, dated, ends, now)
        if counted is None or not _lasts(counted, summary, now):
            puts.append(summary)
        elif dated and counted[7] < max(dated):  # a later measurement alone is no news, as for an item (`_confirmed`)
            confirmed.append(replace(summary, stale_at=counted[6]))
    elif counted is not None:  # no item, no summary: the page shows its empty state
        gone.append(SUMMARY)
    if gone:
        connection.execute(GONE_SQL, (gone,))
    if expired:
        rows_over = [over[key] for key in expired]
        since, until = [_begun(row, now) for row in rows_over], [min(row[6], now) for row in rows_over]
        connection.execute(GREY_SQL, (expired, since, until))
    if given_now := [*puts, *confirmed]:
        rows = {**stored, SUMMARY: counted}
        _put(connection, given_now, [_since(rows.get(item.key), item, now) for item in given_now])
    changed = bool(gone or expired or puts)
    people = [row[0] for row in connection.execute(PEOPLE_SQL, (list(ADMIN_ROLES),)).fetchall()] if changed else []
    judged = [*(item.newest_at for item in items), *(_newest(over[key]) for key in expired)]
    set_back = any(ahead(at, now) for at in judged)
    return Written(changed, tuple(people), min(ends, default=None), moved, kept, set_back)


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
    latest = now + timedelta(seconds=AHEAD_SECONDS)
    found = connection.execute(
        "SELECT value, measured_at, stale_at FROM hub.ops_item"
        " WHERE key = %(key)s AND stale_at > %(now)s AND measured_at <= %(ahead)s",
        {"key": SUMMARY, "now": now, "ahead": latest},
    ).fetchone()
    values: dict[str, Any] = {"summary": SUMMARY, "now": now, "ahead": latest, "limit": limit + 1}
    if search is not None:
        named = {"kinds": list(search.kinds), "states": list(search.states), "rules": list(search.rules)}
        values |= {"text": search.text, "numbered": search.numbered, **named}
    rows = connection.execute(
        "SELECT key, kind, ref, name, state, colour, value, measured_at, stale_at, changed_at, latest_at,"
        f" row_number() OVER (ORDER BY {ORDERS[order]}) AS place FROM hub.ops_item"
        f" WHERE key <> %(summary)s{'' if search is None else SEARCH_SQL}"
        f" ORDER BY {'' if search is None else EXACT_SQL + ' DESC, '}place LIMIT %(limit)s",
        values,
    ).fetchall()
    summary = None
    if found is not None:
        summary = {**found[0], "measured_at": format_time(found[1]), "stale_at": format_time(found[2])}
    shown = sorted(rows[:limit], key=lambda row: row[-1])
    return {
        "as_of": format_time(now),
        "summary": summary,
        "items": [_item(row[:-1], now) for row in shown],
        "truncated": len(rows) > limit,
    }


def _item(row: tuple[Any, ...], now: datetime) -> dict[str, Any]:
    """A row as it is shown. One that does not hold is grey since its end (`begun`); one dated in the future (`ahead`)
    counts as ended now, so its reader shows it as the last known one."""
    key, kind, ref, name, state, colour, value, measured_at, stale_at, changed_at, latest_at = row
    newest_at = newest(measured_at, latest_at)
    if stale_at is not None and ahead(newest_at, now):
        stale_at = min(stale_at, now)
    if not holds(newest_at, stale_at, now):
        colour = GREY
    return {
        "key": key,
        "kind": kind,
        "ref": ref,
        "name": name,
        "state": state,
        "colour": colour,
        "value": value,
        "measured_at": None if measured_at is None else format_time(measured_at),
        "stale_at": None if stale_at is None else format_time(stale_at),
        "changed_at": format_time(begun(changed_at, newest_at, stale_at, now)),
    }
