"""Pages of a list the hub holds whole in memory (contracts/changes/LISTS-ADMIN.md).

Some lists are ordered by what the hub computes from many reads - the use of a person over every subscription, the
devices in the order of a purpose -, so no index gives their order. `page` answers one page of such a list from the
whole one: at most `limit` rows after the cursor, the cursor of the next page and `total`, the exact number of the
rows. The rows and the total are the same list, so they always agree.

A row's `key` gives its place: a tuple of whole numbers, fractions and texts, ascending, that no two rows share; what is
listed in descending order goes in negated (`newest`). The cursor names the key of the last row, never a position: a
page goes on behind that place whatever happened to the row itself. A row whose key changed between two pages moves: in
front of the cursor it is missing until the list is read again, behind the cursor it comes a second time.
"""

from __future__ import annotations

import json
import math
from bisect import bisect_left
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

from agent_hub.crypto.encoding import b64u_decode, b64u_encode
from agent_hub.crypto.errors import CryptoError
from agent_hub.errors import HubError
from agent_hub.events import paging
from agent_hub.events.routes import parse_count

Scalar = int | float | str
Key = tuple[Scalar, ...]


@dataclass(frozen=True)
class Wanted:
    """What a request with `limit`, `part` or `before` asks for: at most `limit` rows of each list (`part` None), or
    one page of the list `part` after the cursor `after`."""

    part: str | None
    limit: int
    before: str | None = None


@dataclass(frozen=True)
class Page[T]:
    """The rows of a page, the cursor of the next one (None at the end) and the number of all rows."""

    rows: list[T]
    next_before: str | None
    total: int

    def extra(self) -> dict[str, Any]:
        """The fields the paged answer adds to its rows."""
        return {"next_before": self.next_before, "total": self.total}


def _invalid(pointer: str) -> HubError:
    return HubError("request_invalid", detail={"pointers": [pointer]})


def size(limit: str | None, pointer: str = "/limit") -> int:
    """The rows a page holds (1 to `paging.LIST_MAX`, default `paging.LIST_DEFAULT`); `400 request_invalid` at `pointer`
    for any other text. The length is checked first: Python does not convert a text of thousands of digits."""
    if limit is not None and len(limit) > len(str(paging.LIST_MAX)):
        raise _invalid(pointer)
    try:
        return parse_count(limit, paging.LIST_DEFAULT, 1, paging.LIST_MAX)
    except HubError:
        raise _invalid(pointer) from None


def asked(parts: Sequence[str], *, part: str | None, before: str | None, limit: str | None) -> Wanted | None:
    """The request of the three parameters, None without one of them: the answer is the one of before then. A list that
    is no part of the answer and a cursor without its list are `400 request_invalid`."""
    if part is None and before is None and limit is None:
        return None
    if part is not None and part not in parts:
        raise _invalid("/part")
    if before is not None and part is None:
        raise _invalid("/before")
    return Wanted(part, size(limit), before)


def newest(at: datetime, key: UUID) -> tuple[int, int]:
    """The place of a row in the order newest first, then by the ID descending."""
    return -((at - paging.EPOCH) // timedelta(microseconds=1)), -key.int


def cursor(key: Key) -> str:
    """The cursor of the page after the row of `key`."""
    return b64u_encode(json.dumps(list(key), separators=(",", ":"), allow_nan=False).encode())


def parsed(text: str, forms: Sequence[type[Scalar]]) -> Key:
    """The key of a cursor whose values have the types `forms`; anything `cursor` does not write is `400
    request_invalid` at `/before`: longer than the contract allows before anything is decoded, and also JSON nested too
    deep to read."""
    try:
        if len(text) > paging.CURSOR_MAX:
            raise ValueError("cursor too long")
        found = json.loads(b64u_decode(text))
        if not isinstance(found, list) or [type(value) for value in found] != list(forms):
            raise ValueError("not a cursor")
        if any(isinstance(value, float) and not math.isfinite(value) for value in found):
            raise ValueError("not a number")
        key = tuple(found)
        if cursor(key) != text:
            raise ValueError("not a cursor")
        return key
    except (CryptoError, ValueError, TypeError, OverflowError, RecursionError):
        raise _invalid("/before") from None


def page[T](
    rows: Sequence[T],
    key: Callable[[T], Key],
    forms: Sequence[type[Scalar]],
    *,
    before: str | None,
    limit: int,
    descending: bool = False,
) -> Page[T]:
    """One page of `rows`, which may come in any order (module docstring); `forms` names the types of `key`. With
    `descending` the keys go down, for an order whose texts cannot be negated."""
    after = None if before is None else parsed(before, forms)
    placed = sorted(((key(row), place) for place, row in enumerate(rows)), key=lambda item: item[0], reverse=descending)
    if after is None:
        behind = placed
    elif descending:
        behind = [item for item in placed if item[0] < after]
    else:
        behind = [item for item in placed if item[0] > after]
    kept, more = paging.cut(behind, limit)
    return Page([rows[place] for _, place in kept], cursor(kept[-1][0]) if more else None, len(rows))


def page_of_sorted[T](
    rows: Sequence[T],
    key: Callable[[T], Key],
    forms: Sequence[type[Scalar]],
    *,
    before: str | None,
    limit: int,
    descending: bool = False,
) -> Page[T]:
    """`page` of `rows` that stand in the order of their keys already: only the keys on the way to the cursor's place
    and the one of the last row are worked out."""
    start = 0
    if before is not None:
        after = parsed(before, forms)
        behind = (lambda row: key(row) < after) if descending else (lambda row: key(row) > after)
        start = bisect_left(rows, True, key=behind)
    kept, more = paging.cut(list(rows[start : start + limit + 1]), limit)
    return Page(kept, cursor(key(kept[-1])) if more else None, len(rows))
