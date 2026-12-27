"""Pages of the merge lists: the first rows with the hub's total for a section of a page, and the pages of the list's
own page behind its link (contracts/changes/LISTS-MERGES.md).

A request with one of the new parameters is **paged** (`agent_hub.events.paging`, ADR-086 section 2): newest first, at
most `limit` rows behind the cursor `before`, `next_before` while more follow, and on the first page `total`, the rows
of the filter. The hub counts at most `TOTAL_MAX` + 1 of them, which says "more than `TOTAL_MAX`". A request without
them is answered as before.

A page and its total read the rows they need and no others: the live rows of a list (`Kind.live`, bounded by the hub)
and the rows of one pull request or one person come from an index of their own, read whole inside a subquery with
`OFFSET 0` - without it the planner may walk the list's order and pass every ended row to find them -, and every
other page walks the list's order. The ended rows are counted as all rows without the live ones, so the count reads
the order's index and not the state of each row.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any, cast
from uuid import UUID

import psycopg

from agent_hub.errors import HubError
from agent_hub.events import paging

Connection = psycopg.Connection[Any]
TOTAL_MAX = 10_000
"""The most rows a `total` counts exactly; one more says that there are more."""
CURSOR_MAX = 256
"""The longest cursor of the contract; a longer one is refused before anything of it is decoded."""


@dataclass(frozen=True)
class Kind:
    """One merge list: its table and columns (`id` first), the column of its scope and of its order, and the condition
    of its live rows, exactly that of the table's partial index."""

    table: str
    columns: str
    scope: str
    at: str
    live: str


@dataclass(frozen=True)
class Asked:
    """What a request asks of a list: its window, only the live (True) or only the ended rows (False), and a condition
    of one pull request (`requests.only_pull`) or one person (`grants.only_person`) with its parameters."""

    window: paging.Window
    live: bool | None = None
    only: str = ""
    params: Mapping[str, Any] = field(default_factory=dict)


def asked(
    before: str | None,
    limit: str | None,
    state: str | None,
    states: tuple[str, str],
    *,
    only: tuple[str, Mapping[str, Any]] | None = None,
) -> Asked | None:
    """The page a request asks for, None for a request without a new parameter; `states` names the live and the ended
    rows. `400 request_invalid` at the parameter for another value."""
    if state is not None and state not in states:
        raise HubError("request_invalid", detail={"pointers": ["/state"]})
    if before is None and limit is None and state is None and only is None:
        return None
    rows = str(paging.LIST_DEFAULT) if limit is None else limit  # an empty one is malformed
    if len(rows) > len(str(paging.LIST_MAX)):  # Python does not convert thousands of digits
        raise HubError("request_invalid")
    if before is not None and len(before) > CURSOR_MAX:
        raise HubError("request_invalid", detail={"pointers": ["/before"]})
    window = paging.window(before, rows, paging.LIST_DEFAULT, UUID)
    live = None if state is None else state == states[0]
    return Asked(window, live) if only is None else Asked(window, live, *only)


def _page(kind: Kind, ask: Asked) -> str:
    """The statement of one page, one row more than its limit."""
    where = f"{kind.scope} = %(scope)s{ask.only}"
    after = "" if ask.window.before is None else f" AND ({kind.at}, id) < (%(at)s, %(id)s)"
    order = f" ORDER BY {kind.at} DESC, id DESC LIMIT %(rows)s"
    if ask.live is not None:
        where += f" AND {kind.live}" if ask.live else f" AND NOT ({kind.live})"
    if ask.live or ask.only:
        found = f"(SELECT {kind.columns} FROM {kind.table} WHERE {where} OFFSET 0) found"
        return f"SELECT {kind.columns} FROM {found} WHERE true{after}{order}"
    return f"SELECT {kind.columns} FROM {kind.table} WHERE {where}{after}{order}"


def _count(kind: Kind, ask: Asked) -> str:
    """The statement of the total (module docstring). A count that can meet its bound names the order of the list, so it
    reads the first entries of the order's index: without the order the planner reads the table from its start until
    the next vacuum, past every row of others. The live rows and those of one pull request or one person are few and
    name none, else the planner may walk the order's index past every other row to find them."""
    where = f"{kind.scope} = %(scope)s{ask.only}"
    order = f" ORDER BY {kind.at} DESC, id DESC"
    if ask.live is False and not ask.only:
        return (
            f"WITH live AS MATERIALIZED (SELECT count(*) AS n FROM {kind.table} WHERE {where} AND {kind.live})"
            " SELECT count(*) - (SELECT n FROM live)"
            f" FROM (SELECT 1 FROM {kind.table} WHERE {where}{order} LIMIT %(bound)s + (SELECT n FROM live)) counted"
        )
    if ask.live is not None:
        where += f" AND {kind.live}" if ask.live else f" AND NOT ({kind.live})"
    if ask.live or ask.only:
        order = ""
    return f"SELECT count(*) FROM (SELECT 1 FROM {kind.table} WHERE {where}{order} LIMIT %(bound)s) counted"


def read(connection: Connection, kind: Kind, scope: UUID, ask: Asked) -> tuple[list[tuple[Any, ...]], dict[str, Any]]:
    """The rows of the page and the fields it adds to the answer: `next_before`, and `total` on the first page - counted
    only when the page does not hold every row already. `cut` is false: what a page leaves out, a next one answers.
    The caller reads a first page in one snapshot (`routes._listed`), so the page and its total are of one moment."""
    params: dict[str, Any] = {"scope": scope, "rows": ask.window.limit + 1, "bound": TOTAL_MAX + 1, **ask.params}
    if ask.window.before is not None:
        params["at"], params["id"] = ask.window.before
    rows, more = paging.cut(connection.execute(_page(kind, ask), params).fetchall(), ask.window.limit)
    last = (rows[-1][kind.columns.split(", ").index(kind.at)], str(rows[-1][0])) if more else None
    extra = {"cut": False, **ask.window.extra(last)}
    if ask.window.before is None:
        extra["total"] = len(rows)
        if more:
            [extra["total"]] = cast(tuple[int], connection.execute(_count(kind, ask), params).fetchone())
    return rows, extra
