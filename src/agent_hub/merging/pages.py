"""Pages of the merge lists: the first rows with the hub's total for a section of a page, and the pages of the list's
own page behind its link (contracts/changes/LISTS-MERGES.md).

A request with one of the new parameters is **paged** (`agent_hub.events.paging`, ADR-086 section 2): newest first, at
most `limit` rows behind the cursor `before`, `next_before` while more follow, and on the first page `total`, the rows
of the filter. The hub counts at most `TOTAL_MAX` + 1 of them, which says "more than `TOTAL_MAX`". A request without
them is answered as before.

A page reads at most `limit` + 1 rows and a count at most `TOTAL_MAX` + 1, however many rows the list holds and however
they are split: all rows, the live ones and the ended ones each have an index in the order of the list
(`20261227134100_merge_list_ended`), the requests of one pull request have `merge_request_newest` and its live one
`merge_request_live` (`requests.ONE_PULL`), and `ORDERED` keeps the planner on that order on every page. Only the open
grants and the live managers have no index in this order (`Kind.few`): the hub allows at most 200 and 100 of them, so
they are read whole, inside a subquery with `OFFSET 0` - without it the planner may walk the list's order and pass
every ended row to find them.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any, LiteralString, cast
from uuid import UUID

import psycopg

from agent_hub.errors import HubError
from agent_hub.events import paging

Connection = psycopg.Connection[Any]
TOTAL_MAX = 10_000
"""The most rows a `total` counts exactly; one more says that there are more."""
ORDERED: LiteralString = "SET LOCAL enable_sort = off; SET LOCAL jit = off"
"""The first command of the transaction of a page after the first one: a page walks the order of its index and ends at
its limit, a count at its bound. Without `enable_sort = off` the planner, where it expects fewer rows than the limit or
the bound (a table without fresh statistics), reads and sorts every row of the scope first. A sort that has no other
way, that of the few live rows, still runs; its cost then counts as huge, so `jit` is off as well (as
`agent_hub.events.totals.PINNED`)."""
SNAPSHOT: LiteralString = "SET TRANSACTION ISOLATION LEVEL REPEATABLE READ; " + ORDERED
"""The first command of the transaction of a first page: the page and its total are of one moment as well."""


@dataclass(frozen=True)
class Kind:
    """One merge list: its table and columns (`id` first), the condition of its scope, the column of its order, and the
    conditions of its live and of its ended rows, each exactly that of a partial index of the table. `few`: the hub
    bounds the live rows, and their index has another order (module docstring)."""

    table: str
    columns: str
    scope: str
    at: str
    live: str
    ended: str
    few: bool = False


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
    window = paging.page(before, limit, UUID)
    live = None if state is None else state == states[0]
    return Asked(window, live) if only is None else Asked(window, live, *only)


def _where(kind: Kind, ask: Asked) -> str:
    """The rows of the filter: the scope, one pull request or one person, the live or the ended rows."""
    state = "" if ask.live is None else f" AND {kind.live if ask.live else kind.ended}"
    return f"{kind.scope}{ask.only}{state}"


def _page(kind: Kind, ask: Asked) -> str:
    """The statement of one page, one row more than its limit."""
    where = _where(kind, ask)
    after = "" if ask.window.before is None else f" AND ({kind.at}, id) < (%(at)s, %(id)s)"
    order = f" ORDER BY {kind.at} DESC, id DESC LIMIT %(rows)s"
    if kind.few and ask.live:
        found = f"(SELECT {kind.columns} FROM {kind.table} WHERE {where} OFFSET 0) found"
        return f"SELECT {kind.columns} FROM {found} WHERE true{after}{order}"
    return f"SELECT {kind.columns} FROM {kind.table} WHERE {where}{after}{order}"


def _count(kind: Kind, ask: Asked) -> str:
    """The statement of the total, at most `TOTAL_MAX` + 1 rows. It names the order of the list, so it reads the first
    entries of an index in that order: without the order the planner reads the table from its start until the next
    vacuum, past every row of others. The few live rows of `Kind.few` name none (module docstring)."""
    order = "" if kind.few and ask.live else f" ORDER BY {kind.at} DESC, id DESC"
    return f"SELECT count(*) FROM (SELECT 1 FROM {kind.table} WHERE {_where(kind, ask)}{order} LIMIT %(bound)s) counted"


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
