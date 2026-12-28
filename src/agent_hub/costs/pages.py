"""The lists of the cost monitoring and of the AI value overview with `limit` or `part` (03-api.md section 4.11b,
contracts/changes/LISTS-COSTS.md).

- **With `limit` alone** a route answers as without it, but with at most `limit` rows of each list beside the numbers
  of the whole lists (`agent_hub.costs.read.overview`, `person`, `agent_hub.costs.value.overview`).
- **With `part`** it answers one page of that list alone (`limit`, default `paging.LIST_DEFAULT`): `read` below, for
  every list the hub orders in SQL. Its order is the list's order: the sort value, two further values (descending) and
  the ID; the tokens of no known model come last.

`before` is `<sort value>_<value>_<value>_<ID>` of the last row, as `next` of a person's tasks. A model ID may be longer
than a cursor and hold any character, so the cursor names its MD5 digest; the statement finds the ID among the rows. If
the cursor's model left the span meanwhile, the models with exactly its values come again and none is missing for that.

Every page sums the span anew. A row whose amounts or person changed between two pages moves: in front of the cursor it
is missing until the list is read again, behind the cursor it comes a second time.

The rows and the total come from one statement, under the same condition: `listed` is the whole list, grouped once,
which the order needs anyway. The total is cut at `TOTAL_MAX` + 1, which says "more than `TOTAL_MAX`".
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

import psycopg

from agent_hub.costs.periods import invalid
from agent_hub.errors import HubError
from agent_hub.events import paging
from agent_hub.events.routes import parse_count

TOTAL_MAX = 10_000
"""The most rows a total counts exactly; a total of `TOTAL_MAX` + 1 says "more than `TOTAL_MAX`"."""
PEOPLE, TASKS, MODELS, SUBSCRIPTIONS = "people", "tasks", "models", "subscriptions"
Cursor = tuple[int, int, int, str]
"""The sort value, the two further values and the ID (of a model: its digest) of a page's last row."""
DIGITS = 30
"""The most digits of a number of a cursor."""
_VALUES = rf"([0-9]{{1,{DIGITS}}})_" * 3
_UUID = re.compile(_VALUES + r"([0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12})")
_DIGEST = re.compile(_VALUES + r"([0-9a-f]{32})")
_AFTER_UUID = "%(after_id)s::uuid"
_AFTER_MODEL = "coalesce((SELECT m.id FROM listed m WHERE md5(m.id) = %(after_id)s LIMIT 1), '')"
FIXED = ("id", "ends", "k", "a", "b", "token")
"""The columns every statement of a list has: `id`, `ends` (the row of no known model), `k` (the sort
value), `a` and `b` (the further values) and `token` (the ID as the cursor names it)."""


@dataclass(frozen=True)
class Wanted:
    """What a request with `limit` or `part` asks for: the rows per list (`part` None), or one page of `part` after the
    cursor `after`."""

    part: str | None
    limit: int
    after: Cursor | None = None


def _count(limit: str | None) -> int:
    """The rows `limit` asks for; `400 request_invalid` (`/limit`) for any other text. The length is checked first:
    Python does not convert a text of thousands of digits."""
    if limit is not None and len(limit) > len(str(paging.LIST_MAX)):
        raise invalid("/limit")
    try:
        return parse_count(limit, paging.LIST_DEFAULT, 1, paging.LIST_MAX)
    except HubError:
        raise invalid("/limit") from None


def asked(parts: Sequence[str], *, part: str | None, before: str | None, limit: str | None) -> Wanted | None:
    """The request of the parameters, None without one; `400 request_invalid` for a value of another form and for a
    cursor without its list."""
    if part is None and before is None and limit is None:
        return None
    if part is not None and part not in parts:
        raise invalid("/part")
    count = _count(limit)
    if before is None:
        return Wanted(part, count)
    found = None if part is None else (_DIGEST if part == MODELS else _UUID).fullmatch(before)
    if found is None:
        raise invalid("/before")
    return Wanted(part, count, (int(found[1]), int(found[2]), int(found[3]), found[4]))


def cursor(value: int, first: int, second: int, ident: str) -> str:
    """The `before` of the page after a row."""
    return f"{value}_{first}_{second}_{ident}"


@dataclass(frozen=True)
class Page:
    """The rows of a page (each its ID and the columns after the `FIXED` ones), the total, the next cursor (null at
    the end) and the sums asked for beside them (`whole` of `read`)."""

    rows: list[tuple[Any, ...]]
    total: int
    next_before: str | None
    whole: tuple[int, ...]


def read(
    connection: psycopg.Connection[Any],
    base: str,
    rows: str,
    params: Mapping[str, Any],
    wanted: Wanted,
    *,
    columns: Sequence[str],
    descending: bool,
    whole: Sequence[str] = (),
) -> Page:
    """One page of the list `rows` (a SELECT over the relations of `base` with the columns `FIXED` and
    `columns`), beside the sums `whole` (SQL) of the same relations, which the shares of the rows are of."""
    direction, beyond = ("DESC", "<") if descending else ("ASC", ">")
    after = "true"
    values = {**params, "bound": TOTAL_MAX + 1, "limit": wanted.limit + 1}
    if wanted.after is not None:
        ident = _AFTER_MODEL if wanted.part == MODELS else _AFTER_UUID
        after = (
            f"(l.ends OR l.k {beyond} %(after_k)s::numeric OR (l.k = %(after_k)s::numeric"
            " AND (l.a < %(after_a)s::numeric OR (l.a = %(after_a)s::numeric"
            f" AND (l.b < %(after_b)s::numeric OR (l.b = %(after_b)s::numeric AND l.id > {ident}))))))"
        )
        values |= dict(zip(("after_k", "after_a", "after_b", "after_id"), wanted.after, strict=True))
    beside = ["(SELECT least(count(*), %(bound)s) FROM listed)", *whole]
    named = [*(f"t.w{place}" for place in range(len(beside))), *(f"r.{name}" for name in (*FIXED, *columns))]
    found = connection.execute(
        f"{base}, listed AS ({rows})"
        f" SELECT {', '.join(named)}"
        f" FROM (SELECT {', '.join(f'{value} AS w{place}' for place, value in enumerate(beside))}) AS t"
        f" LEFT JOIN LATERAL (SELECT l.* FROM listed l WHERE {after}"
        f" ORDER BY l.ends, l.k {direction}, l.a DESC, l.b DESC, l.id LIMIT %(limit)s) AS r ON true"
        f" ORDER BY r.ends, r.k {direction}, r.a DESC, r.b DESC, r.id",
        values,
        prepare=False,
    ).fetchall()
    width = len(beside)
    listed, more = paging.cut([row[width:] for row in found if row[width] is not None], wanted.limit)
    following = None
    if more:
        _ident, _ends, value, first, second, token = listed[-1][: len(FIXED)]
        following = cursor(int(value), int(first), int(second), token)
    total, *sums = (int(value) for value in found[0][:width])
    return Page([(row[0], *row[len(FIXED) :]) for row in listed], total, following, tuple(sums))
