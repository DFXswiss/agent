"""The total beside the rows of a list (rule "a list on a page has at most 10 entries", ADR-1191).

A page with another purpose shows at most ten rows of a list and one link with the hub's total to the list's own page.
The hub counts, never the client, and never without a bound: `total` counts at most `TOTAL_MAX` + 1 rows, so
`TOTAL_MAX` + 1 says "more than `TOTAL_MAX`" (as `agent_hub.automation.store.RUNS_TOTAL_MAX`). The rows and the total
come from one statement, so a row written while the page is read is in both or in neither, and the total stands also
beside an empty page. Only a paged answer (`agent_hub.events.paging.Window.paged`) names it: a request without `before`
and `limit` runs the statement of the rows alone and answers as before.

The caller names what is counted (`count`) and what is listed (`rows`): both take the same conditions, but the count
takes no cursor: the total does not depend on the cursor, but may change between two requests. `count` must read one
range of an index that holds only rows it counts, or a range that is bounded by itself: a `LIMIT` bounds the rows
found, not the rows a filter throws away.

The caller writes both statements itself. A list of one table under one condition takes `agent_hub.events.totals`, which
builds them; this module is for the lists that cannot say so: rows found from several indexes (the account audit), an
answer without a page that stays as it was, or a count with a bound of its own.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

import psycopg

from agent_hub.errors import HubError
from agent_hub.events import paging

Connection = psycopg.Connection[Any]
TOTAL_MAX = paging.CAP_LARGE
"""The most rows a total counts exactly (module docstring); the contracts' `maximum` is one more."""


@dataclass(frozen=True)
class Page:
    """The rows of one answer, whether more follow, and `{"total": n}` of a paged one (else empty)."""

    rows: list[tuple[Any, ...]]
    more: bool
    fields: dict[str, int]


def bounded_limit(text: str | None) -> str | None:
    """The `limit` of a request with its length bounded first, for the routes of these lists: a text longer than the
    largest limit is `400 request_invalid` before `agent_hub.events.routes.parse_count` converts it, which fails on
    thousands of digits."""
    if text is not None and len(text) > len(str(paging.LIST_MAX)):
        raise HubError("request_invalid", detail={"pointers": ["/limit"]})
    return text


def joined(count: str, rows: str, columns: str, order: str) -> str:
    """One statement of the total of `count` (a `SELECT` with its own bound) and the rows of `rows` (a `SELECT` with
    its order and limit), read by `split`. `columns` names the columns of `rows` in the order the caller reads them,
    separated by commas. `order` orders the rows again by these columns, named `r.<column>`: a join keeps no order."""
    named = ", ".join(f"r.{name.strip()}" for name in columns.split(","))
    return (
        f"SELECT t.total, r.listed, {named} FROM (SELECT count(*) AS total FROM ({count}) AS c) AS t"
        f" LEFT JOIN (SELECT true AS listed, p.* FROM ({rows}) AS p) AS r ON true ORDER BY {order}"
    )


def split(records: Sequence[tuple[Any, ...]]) -> tuple[int, list[tuple[Any, ...]]]:
    """The total and the rows of an answer of `joined`: an empty page is the one record that lists nothing."""
    return int(records[0][0]), [tuple(record[2:]) for record in records if record[1]]


def read(
    connection: Connection,
    window: paging.Window,
    params: dict[str, Any],
    *,
    count: str,
    rows: str,
    columns: str,
    order: str,
) -> Page:
    """One answer of a list. `rows` takes `%(limit)s` and the cursor, `count` selects what is counted without a bound
    of its own; both are filled in here. `columns` and `order`: as `joined` takes them."""
    values = {**params, "limit": window.limit + 1, "bound": TOTAL_MAX + 1}
    if not window.paged:
        found, more = paging.cut(connection.execute(rows, values).fetchall(), window.limit)
        return Page(found, more, {})
    statement = joined(f"{count} LIMIT %(bound)s", rows, columns, order)
    total, listed = split(connection.execute(statement, values).fetchall())
    found, more = paging.cut(listed, window.limit)
    return Page(found, more, {"total": total})
