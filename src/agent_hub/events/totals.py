"""One page of a list and the list's total in one statement (contracts/changes/LISTS-ACCOUNT.md).

A preview of a list shows at most 10 entries beside the total of the whole list, and the list's own page reads on with
the cursor of `agent_hub.events.paging`. `read` answers both from one statement, so the total and the rows count the
same state, as the runs of a rule do (`agent_hub.automation.store.rule_runs`):

- the **total** counts every row of the list at the time of the request, never only the page. It is bounded: the count
  reads at most the first `TOTAL_MAX` + 1 rows in the order of the pages, so `TOTAL_MAX` + 1 says "more than
  `TOTAL_MAX`" (`maximum` of the contracts) and the cost never follows the size of the table (ADR-1191). An `exact`
  list is counted whole: a client shows its figures as they are, and an index holds all the count reads;
- `figures` are counted beside the total over the same rows;
- the **page** is newest first (`at DESC, id DESC`, keyset paging), or for a list without a `rank` in the order a view
  asks for (`agent_hub.events.views`, the same index backwards), at most `limit` rows after the cursor, fewer where
  the rest of the answer holds no more (`fit`), and the next page goes on behind the last of them. A list with
  a `rank` has the rows of the highest rank first, each rank newest first; its cursor carries the rank beside the ID
  (`ranked_key`), so a page goes on behind the place the row had when the reader saw it.

A row whose time or rank changes between two pages moves, and the other rows stay where they are: one that moves in
front of the cursor is missing on the later pages until the list is read again, one that moves behind it comes a
second time. A list ordered by the time of creation without a rank has no such rows.

Both read with the same `where`, so a total never counts a row the caller could not page to. The statement is never
prepared: the planner sees the values (a generic plan of a rare value may read the whole table). `PINNED` holds it to
the range that gives its order without a sort; a list no index orders (several owners) is still sorted.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any
from uuid import UUID

import psycopg

from agent_hub.events import paging

TOTAL_MAX = 10_000
"""The most rows a total counts exactly; a total of `TOTAL_MAX` + 1 says "more than `TOTAL_MAX`"."""
RANK_DIGITS = 9
PINNED = "SET LOCAL enable_sort = off; SET LOCAL jit = off"
"""The reason is that of `agent_hub.automation.store.RUNS_PINNED`: the count's `LIMIT` of `TOTAL_MAX` + 1, priced as as
many reads of the table, makes a scan of the whole table with a sort of its matches look cheaper than the range. Without
JIT, because a list that is sorted all the same then carries the price of the switched off sort, for which PostgreSQL
compiles the statement: 40 ms for a list of 20 rows."""
RELEASED = "SET LOCAL enable_sort TO DEFAULT; SET LOCAL jit TO DEFAULT"


@dataclass(frozen=True)
class Listing:
    """A list of a table with a unique `id`: its columns (`id` and `at` among them), the condition of its rows with
    named parameters, the time it is ordered by, the conditions its further figures count, the whole number that
    comes before the time in the order (empty: none) and whether its rows are counted without a bound (`exact`, only
    where an index holds every column of the condition and the figures)."""

    table: str
    columns: str
    where: str
    at: str = "created_at"
    figures: tuple[str, ...] = ()
    rank: str = ""
    exact: bool = False


@dataclass(frozen=True)
class Page:
    """One page: the total, the figures beside it, the rows (as `Listing.columns`) and the next cursor."""

    total: int
    figures: tuple[int, ...]
    rows: list[tuple[Any, ...]]
    next_before: str | None

    def extra(self) -> dict[str, Any]:
        """The fields the paged answer adds to its rows."""
        return {"next_before": self.next_before, "total": self.total}


def ranked_key(text: str) -> tuple[int, UUID]:
    """The key of a cursor of a list with a `rank`: `<rank>:<id>`, the rank of at most `RANK_DIGITS` digits
    (`ValueError` for anything else)."""
    rank, _, key = text.partition(":")
    if len(rank) > RANK_DIGITS:
        raise ValueError("not a rank")
    found = int(rank), UUID(key)
    if f"{found[0]}:{found[1]}" != text:
        raise ValueError("not a ranked key")
    return found


def sql(listing: Listing, *, after: bool, oldest: bool = False) -> str:
    """The statement of `read` (module docstring), with `after` the page behind the cursor and with `oldest` in the
    other order: the count is a single row the page's rows are joined to laterally, so an empty page still answers its
    total."""
    side, way = (">", "ASC") if oldest else ("<", "DESC")
    named = "".join(f", ({condition}) AS f{index}" for index, condition in enumerate(listing.figures))
    counted = "".join(f", count(*) FILTER (WHERE f{index}) AS c{index}" for index in range(len(listing.figures)))
    rank = f"({listing.rank}), " if listing.rank else ""
    behind = f" AND ({rank}{listing.at}, id) {side} ({'%(before_rank)s, ' if rank else ''}%(before_at)s, %(before_id)s)"
    first = f"({listing.rank}) DESC, " if listing.rank else ""
    columns = f"{listing.columns}, ({listing.rank}) AS rank" if listing.rank else listing.columns
    read = [
        "t.total",
        *(f"t.c{index}" for index in range(len(listing.figures))),
        *(f"r.{name.strip()}" for name in listing.columns.split(",")),
        *(["r.rank"] if listing.rank else []),
    ]
    order = f" ORDER BY {first}{listing.at} {way}, id {way}"
    bound = "" if listing.exact else f"{order} LIMIT %(bound)s"
    return (
        f"SELECT {', '.join(read)}"
        f" FROM (SELECT count(*) AS total{counted} FROM (SELECT 1 AS one{named} FROM {listing.table}"
        f" WHERE {listing.where}{bound}) AS c) AS t"
        f" LEFT JOIN LATERAL (SELECT {columns} FROM {listing.table} WHERE {listing.where}{behind if after else ''}"
        f"{order} LIMIT %(limit)s) AS r ON true"
    )


def read(
    connection: psycopg.Connection[Any],
    listing: Listing,
    values: Mapping[str, Any],
    window: paging.Window,
    *,
    fit: Callable[[list[tuple[Any, ...]]], int] | None = None,
    oldest: bool = False,
    mark: str = "",
) -> Page:
    """The page of `window` and the total of the list (module docstring). `fit` names how many of the page's rows, from
    the first one on, the answer holds; at least one is kept, so every page goes on. `oldest` turns the order of a
    list without a rank round; `mark` stands in front of the ID in the cursor (`agent_hub.events.views.View.mark`)."""
    names = [name.strip() for name in listing.columns.split(",")]
    key, at = names.index("id"), names.index(listing.at)
    params: dict[str, Any] = {**values, "limit": window.limit + 1, "bound": TOTAL_MAX + 1}
    if window.before is not None:
        params["before_at"], params["before_id"] = window.before
        if listing.rank:
            params["before_rank"], params["before_id"] = window.before[1]
    # in a transaction or savepoint of its own, so the setting ends with the statement (`automation.store.rule_runs`)
    with connection.transaction():
        connection.execute(PINNED)
        statement = sql(listing, after=window.before is not None, oldest=oldest)
        found = connection.execute(statement, params, prepare=False).fetchall()
        connection.execute(RELEASED)
    width = 1 + len(listing.figures)
    total, *figures = (int(value) for value in found[0][:width])
    # the page's rows in their order, whatever order the join hands them on in
    listed = [row[width:] for row in found if row[width + key] is not None]
    ordered = sorted(listed, key=lambda row: (row[len(names) :], row[at], row[key]), reverse=not oldest)
    rows, more = paging.cut(ordered, window.limit)
    if fit is not None and rows:
        kept = max(1, fit([row[: len(names)] for row in rows]))
        rows, more = rows[:kept], more or kept < len(rows)
    after = None
    if more:
        last = rows[-1]
        after = paging.encode_cursor(last[at], f"{last[-1]}:{last[key]}" if listing.rank else f"{mark}{last[key]}")
    return Page(total=total, figures=tuple(figures), rows=[row[: len(names)] for row in rows], next_before=after)
