"""The view a client asks of a paged list: its order, its search text and its filters (LISTS-VIEWS.md).

A list page searches, filters and orders its whole list, and only the hub can do that without the client reading every
page (KONZEPT E-101: the hub selects and sorts stored rows by a stored value; no total, count or state is made up).
Every list with such a view takes this one module, so its parameters, its cursor and its bounds are the same everywhere:

- **Order** (`sort`): `newest`, the list's own order, or `oldest`, the same order the other way round. Both read one
  range of the index that gives the list its order, forwards or backwards.
- **Search** (`q`) and **filters**: the stored text holds the search text, whatever its case, and the stored value is
  the one asked for. The route names the columns, and only ones its answer shows this reader; both apply to the rows
  the reader may read (`Source.where`), never before that condition, so neither the hits nor the order tell of others.
- **Window**: no index knows a part of a text, so a page with a search or a filter reads at most `SCAN` rows behind its
  cursor in the order asked for and answers those that fit, as the audit of a target does
  (`agent_hub.audit.query.TARGET_SCAN`, ADR-1191). When the window was full and the page is not, `next_before`
  names the last row of the window: such a page may hold fewer rows than `limit`, even none, and `next_before` null
  alone means the end.
- **Total**: without a search and a filter every page names that of the list, as before (`agent_hub.events.tally`). With
  one of them no page names any and the hub counts nothing: no stored number holds the hits of a search, and E-101
  lets no request make one up. The answer says only which rows fit and whether more may follow.
- **Cursor**: that of `agent_hub.events.paging`, with a mark of the view in front of the row's key for every view but
  the list's own order alone. A cursor of one view is `400 request_invalid` at `/before` with any other.

A request without one of these parameters is answered as before; one with any of them asks for a page.

A search text may name a person, and a hub from before #4460 writes the address of a request with its query into the
log of its process. So the `GET` of a list takes the order and the filters, and a search is a request of its own,
`POST <list>/search` with the text in its signed body (`Search`): it answers the page of the list and stores nothing,
and a hub that does not know it refuses it with `404 not_found` and logs its path alone.
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass, replace
from datetime import datetime
from typing import Any
from uuid import UUID

import psycopg
from pydantic import Field, field_validator

from agent_hub.auth.fields import Strict, not_null
from agent_hub.crypto.encoding import canonical
from agent_hub.errors import HubError
from agent_hub.events import paging, tally, totals

NEWEST = "newest"
OLDEST = "oldest"
SORTS = (NEWEST, OLDEST)
SCAN = 250
"""The most rows a page with a search or a filter reads (module docstring); more than the largest page, so a full page
fits in it. On a cold cache every row is a random read of the table: the reason and the figures are those of
`agent_hub.audit.query.TARGET_SCAN`."""
TEXT_MAX = 128
"""The longest search text, as in the contracts (`q`)."""
_SEARCHED = re.compile(r"[^\x00-\x1f\x7f-\x9f]*[^\x00-\x20\x7f-\x9f][^\x00-\x1f\x7f-\x9f]*")
"""A search text, as the pattern of `q` in the contracts: no control character, and not of spaces alone."""
_MARK = "|"
PINNED = f"{totals.PINNED}; SET LOCAL enable_incremental_sort = off"
RELEASED = f"{totals.RELEASED}; SET LOCAL enable_incremental_sort TO DEFAULT"
"""Around the statement of a page, as `agent_hub.audit.walk.PINNED`: it is read from the index that holds its whole
order. An index of the time alone would look as cheap, and its rows of one moment, however many, be sorted."""


class Search(Strict):
    """The body of a search, `POST <list>/search` (module docstring); a list with a filter adds its name.
    A field that may be left out is refused as `null`: read as left out, it would start the pages again or drop the
    filter without a word."""

    q: str
    sort: str = NEWEST
    before: str | None = None
    limit: int = Field(default=paging.LIST_DEFAULT, ge=1, le=paging.LIST_MAX)

    @field_validator("before", mode="before")
    @classmethod
    def _before_not_null(cls, value: object) -> object:
        return not_null(value)


@dataclass(frozen=True)
class View:
    """What a request asks of the list. `named`: it names a parameter of the view, so it asks for a page. `filters` are
    the names and the values asked for, `conditions` their SQL over the list's columns."""

    sort: str = NEWEST
    text: str = ""
    filters: tuple[tuple[str, str], ...] = ()
    conditions: tuple[str, ...] = ()
    named: bool = False

    @property
    def narrowed(self) -> bool:
        """Whether a search or a filter leaves rows out."""
        return bool(self.text or self.filters)

    @property
    def mark(self) -> str:
        """What a cursor of this view begins its key with: nothing for the list's own order alone."""
        if self.sort == NEWEST and not self.narrowed:
            return ""
        asked = canonical({"filters": dict(self.filters), "q": self.text, "sort": self.sort})
        return hashlib.sha256(asked).hexdigest()[:16] + _MARK

    def bound_to(self, **filters: str | None) -> View:
        """This view of a list whose filters are older than its orders and which the list applies itself: a cursor of
        another order than the list's own belongs to them as well. In the list's own order it stays the cursor of
        before, which names no filter (LISTS-VIEWS-ACCOUNT)."""
        if self.sort == NEWEST:
            return self
        return replace(self, filters=tuple((name, value) for name, value in filters.items() if value is not None))

    def key(self, parse_key: Callable[[str], Any]) -> Callable[[str], Any]:
        """`parse_key` for the cursors of this view alone (`ValueError` for one of another view)."""
        mark = self.mark

        def parse(text: str) -> Any:
            if not text.startswith(mark) or _MARK in text[len(mark) :]:
                raise ValueError("a cursor of another view")
            return parse_key(text[len(mark) :])

        return parse

    def after(self, before: str | None) -> tuple[datetime, UUID] | None:
        """The place a page of this view goes on behind in a list by a time and an ID, None on the first page; the
        cursor of another view is `400 request_invalid` at `/before`, as any other text."""
        return None if before is None else paging.decode_cursor(before, self.key(exact_id))

    def id_cursor(self, last: str | None) -> str | None:
        """`next_before` of a list that stands by its rows' IDs, whose cursor in its own order is the last ID itself:
        in any other view the cursor of this module without a time, which `after` reads."""
        return last if last is None or not self.mark else paging.encode_cursor(paging.EPOCH, f"{self.mark}{last}")


def id_after(asked: View, before: str | None, own: Callable[[str | None], UUID | None]) -> UUID | None:
    """The ID a page goes on behind of a cursor of `View.id_cursor`; `own` reads the one of the list's own order."""
    if not asked.mark:
        return own(before)
    place = asked.after(before)
    return None if place is None else place[1]


def exact_id(text: str) -> UUID:
    """The ID a cursor names, in the one form the hub writes it (`ValueError` for any other)."""
    found = UUID(text)
    if str(found) != text:
        raise ValueError("not an ID")
    return found


PLAIN = View()
"""The list's own order, without a search and a filter."""


def order(sort: str | None) -> str:
    """The order a request names, the list's own one without (`400 request_invalid` at `/sort` for any other text)."""
    if sort is not None and sort not in SORTS:
        raise HubError("request_invalid", detail={"pointers": ["/sort"]})
    return sort or NEWEST


def view(
    sort: str | None, text: str | None = None, filters: Mapping[str, tuple[str | None, Mapping[str, str]]] | None = None
) -> View:
    """The view of a request. `filters` names each filter of the route with the value sent and the SQL condition of
    every value it knows. Anything malformed is `400 request_invalid` at the parameter's name."""
    if text is not None and (len(text) > TEXT_MAX or _SEARCHED.fullmatch(text) is None):
        raise HubError("request_invalid", detail={"pointers": ["/q"]})
    chosen, conditions = list[tuple[str, str]](), list[str]()
    for name, (value, known) in (filters or {}).items():
        if value is None:
            continue
        if value not in known:
            raise HubError("request_invalid", detail={"pointers": [f"/{name}"]})
        chosen.append((name, value))
        conditions.append(known[value])
    return View(
        sort=order(sort),
        text=text or "",
        filters=tuple(chosen),
        conditions=tuple(conditions),
        named=sort is not None or text is not None or bool(chosen),
    )


def window(
    asked: View, before: str | None, limit: str | None, cap: int, parse_key: Callable[[str], Any] = str
) -> paging.Window:
    """The window of a request (`agent_hub.events.paging`): a page when it names a parameter of the view."""
    if asked.named:
        return paging.page(before, limit, asked.key(parse_key))
    return paging.bounded_window(before, limit, cap, asked.key(parse_key))


@dataclass(frozen=True)
class Source:
    """The rows of a list: the columns the caller reads, the condition of the rows this reader may read with named
    parameters, the time and the unique `keys` that order them, both descending, and the text columns a search looks
    through. `at` and `keys` are among the columns; `collate` orders the keys (` COLLATE "C"`)."""

    table: str
    columns: str
    where: str
    at: str
    keys: tuple[str, ...]
    searched: tuple[str, ...] = ()
    collate: str = ""

    def names(self) -> list[str]:
        return [name.strip() for name in self.columns.split(",")]

    def order(self, way: str, prefix: str = "") -> str:
        keys = (f"{prefix}{key}{self.collate}" for key in self.keys)
        return ", ".join(f"{column} {way}" for column in (f"{prefix}{self.at}", *keys))

    def keyset(self, way: str) -> str:
        """The condition of the rows behind the cursor (`%(cursor_at)s`, `%(cursor_0)s`, …) in the order `way`."""
        keys = ", ".join(f"{key}{self.collate}" for key in self.keys)
        values = ", ".join(f"%(cursor_{index})s" for index in range(len(self.keys)))
        return f" AND ({self.at}, {keys}) {'<' if way == 'DESC' else '>'} (%(cursor_at)s, {values})"


@dataclass(frozen=True)
class Page:
    """The rows of one answer as `Source.columns`, the sort key of the place the next one goes on behind (None at the
    end), and `{"total": n}` for a page without a search and a filter, else empty."""

    rows: list[tuple[Any, ...]]
    last: tuple[datetime, str] | None
    fields: dict[str, int]


def _condition(source: Source, asked: View) -> str:
    """What a row must meet to be answered; the search text is the parameter `searched_text`."""
    found = " OR ".join(f"strpos(lower({column}), lower(%(searched_text)s::text)) > 0" for column in source.searched)
    return " AND ".join([*([f"({found})"] if asked.text else []), *(f"({one})" for one in asked.conditions)])


def narrowed_statement(source: Source, asked: View, *, after: bool) -> str:
    """The statement of a page with a search or a filter (module docstring): each row behind the sort key of the last
    row of a full window, null for one that reached the end of the list; without a row that fits one record with the key
    alone. It counts nothing: a window is full when it has a row at its last place (`%(last)s`, `SCAN` - 1)."""
    way = "DESC" if asked.sort == NEWEST else "ASC"
    names, place = source.names(), (source.at, *source.keys)
    ends = ", ".join(f"e.{name}" for name in place)
    rows = ", ".join(f"r.{name}" for name in names)
    return (
        f"WITH scanned AS MATERIALIZED (SELECT {source.columns}, coalesce({_condition(source, asked)}, false) AS fits"
        f" FROM {source.table} WHERE {source.where}{source.keyset(way) if after else ''}"
        f" ORDER BY {source.order(way)} LIMIT %(scan)s)"
        f" SELECT {ends}, r.listed, {rows} FROM (SELECT true AS page) AS p"
        f" LEFT JOIN (SELECT {', '.join(place)} FROM scanned ORDER BY {source.order(way)}"
        " LIMIT 1 OFFSET %(last)s) AS e ON true"
        f" LEFT JOIN (SELECT true AS listed, {source.columns} FROM scanned WHERE fits"
        f" ORDER BY {source.order(way)} LIMIT %(limit)s) AS r ON true"
        f" ORDER BY {source.order(way, 'r.')}"
    )


def read(
    connection: psycopg.Connection[Any],
    source: Source,
    params: Mapping[str, Any],
    page: paging.Window,
    asked: View = PLAIN,
) -> Page:
    """One answer of the list (module docstring) for the `page` of `window` and the same view."""
    # in a transaction or savepoint of its own, so the settings end with the statement (`agent_hub.events.totals.read`)
    with connection.transaction():
        connection.execute(PINNED)
        found = _read(connection, source, params, page, asked)
        connection.execute(RELEASED)
    return found


def _read(
    connection: psycopg.Connection[Any], source: Source, params: Mapping[str, Any], page: paging.Window, asked: View
) -> Page:
    names = source.names()
    at, keys = names.index(source.at), [names.index(key) for key in source.keys]

    def key(moment: datetime, values: list[Any]) -> tuple[datetime, str]:
        return moment, asked.mark + "/".join(str(value) for value in values)

    values = dict(params)
    if page.before is not None:
        values["cursor_at"], named = page.before
        parts = named if isinstance(named, tuple) else (named,)
        values |= {f"cursor_{index}": part for index, part in enumerate(parts)}
    if not asked.narrowed:
        way = "DESC" if asked.sort == NEWEST else "ASC"
        found = tally.read(
            connection,
            page,
            values,
            count=f"SELECT 1 FROM {source.table} WHERE {source.where}",
            rows=f"SELECT {source.columns} FROM {source.table} WHERE {source.where}"
            f"{'' if page.before is None else source.keyset(way)} ORDER BY {source.order(way)} LIMIT %(limit)s",
            columns=source.columns,
            order=source.order(way, "r."),
        )
        last = found.rows[-1] if found.more else None
        return Page(found.rows, None if last is None else key(last[at], [last[one] for one in keys]), found.fields)
    values |= {"searched_text": asked.text, "scan": SCAN, "last": SCAN - 1, "limit": page.limit + 1}
    statement = narrowed_statement(source, asked, after=page.before is not None)
    # never prepared: the planner sees the values, as for `agent_hub.events.totals.read`
    records = connection.execute(statement, values, prepare=False).fetchall()
    width = 1 + len(keys)  # the time and the keys of the last row of a full window; then `listed`
    fits = [tuple(record[width + 1 :]) for record in records if record[width]]
    rows, more = paging.cut(fits, page.limit)
    behind: tuple[datetime, str] | None
    if more:
        behind = key(rows[-1][at], [rows[-1][one] for one in keys])
    else:
        end = records[0][:width]
        behind = None if end[0] is None else key(end[0], list(end[1:]))
    return Page(rows, behind, {})
