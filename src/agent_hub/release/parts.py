"""The four lists of the release overview in short and page by page (contracts/changes/LISTS-RELEASE.md).

A request of `GET /v1/workgroups/{wg}/release-overview` with `limit` alone is answered with the overview whose lists
hold at most `limit` entries, each with its total. The short list of the checks (`exception.shown`) begins with those
that did not pass and names beside it how many there are. One with `part` is answered with a page of that one list
instead (`page`), in the order of the overview, at most `limit` entries behind the cursor `before`. Every page of the
checks (`overview._checks_page`) also says whole what a person confirms there: the open checks, the exception, the lock
and the person's own act (`overview._confirmed`). Neither parameter shortens the conditions of that act, which a client
sends with the approval: only `conditions`, a parameter of its own, does.

The cursor is made of the sort key of the last entry (`key`, `cursor`), not of its position: an entry that comes or goes
between two pages moves no other one out of the reader's sight. It holds a long name shortened, with the hash of the
whole one: the page finds the entry by it and goes on behind it, in the order of the whole names. When that entry is
gone, the page begins with the names that share its first `NAME_BYTES` bytes, so some of them may come twice and none
is left out. A check whose state changes between two pages changes its own key: it may
come twice or, once it stands before the cursor, on no later page. The cursor belongs to no pair of head and base; the
answer names its pair, so a reader sees when a page is of another one.
"""

from __future__ import annotations

import hashlib
from collections.abc import Iterable, Sequence
from dataclasses import dataclass

from agent_hub.crypto.encoding import b64u_decode, b64u_encode
from agent_hub.crypto.errors import CryptoError
from agent_hub.errors import HubError
from agent_hub.events.paging import LIST_DEFAULT, LIST_MAX
from agent_hub.events.routes import parse_count

PULLS, MIGRATIONS, SWITCHES, CHECKS = "pulls", "migrations", "switches", "checks"
PARTS = (PULLS, MIGRATIONS, SWITCHES, CHECKS)
NAME_BYTES = 150
"""How much of a name a cursor holds: it stays within `CURSOR_MAX`."""
HASH_BYTES = 8
CURSOR_MAX = 256
"""The longest cursor of the contract; a longer one is refused before anything of it is decoded."""


@dataclass(frozen=True)
class Asked:
    """What a request asks: the lists in short (`part` None), or a page of one list behind `before`."""

    limit: int
    part: str | None = None
    before: bytes | None = None


def _cursor(text: str) -> bytes:
    try:
        found = b64u_decode(text) if len(text) <= CURSOR_MAX else b""
    except CryptoError:
        found = b""
    # too long or malformed: without a rank, a separator and a hash it names no entry and would read some page or other
    if len(found) < HASH_BYTES + 2 or found[-HASH_BYTES - 1] != 0:
        raise HubError("request_invalid", detail={"pointers": ["/before"]})
    return found


def asked(part: str | None, before: str | None, limit: str | None) -> Asked | None:
    """What the parameters ask for, None without one of them; `400 request_invalid` for a malformed one and for a
    cursor without its list."""
    if part is not None and part not in PARTS:
        raise HubError("request_invalid", detail={"pointers": ["/part"]})
    if before is not None and part is None:
        raise HubError("request_invalid", detail={"pointers": ["/part"]})
    if part is None and limit is None:
        return None
    if limit is not None and len(limit) > len(str(LIST_MAX)):  # Python does not convert thousands of digits
        raise HubError("request_invalid")
    count = parse_count(limit, LIST_DEFAULT, 1, LIST_MAX)
    return Asked(count, part, None if before is None else _cursor(before))


def key(rank: int, name: str) -> bytes:
    """The sort key of an entry: its rank (the state of a check, the series of a migration), then its whole name."""
    return bytes([rank]) + name.encode("utf-8")


def cursor(found: bytes) -> bytes:
    """The cursor behind the entry of the key `found`: the key with its name shortened, and the hash of the name."""
    return found[: NAME_BYTES + 1] + b"\0" + hashlib.sha256(found[1:]).digest()[:HASH_BYTES]


def _behind(keys: Iterable[bytes], before: bytes) -> bytes:
    """The key the page of the cursor `before` begins behind: its entry's, else the shortened one it holds."""
    held = before[: -HASH_BYTES - 1]
    return next((found for found in keys if found.startswith(held) and cursor(found) == before), held)


def page[T](items: Iterable[tuple[bytes, T]], ask: Asked) -> tuple[list[T], str | None]:
    """The entries of the page and the cursor of the next one, None at the end."""
    left = sorted(items, key=lambda item: item[0])
    if ask.before is not None:
        after = _behind((found for found, _item in left), ask.before)
        left = [item for item in left if item[0] > after]
    found = left[: ask.limit]
    return [item for _key, item in found], b64u_encode(cursor(found[-1][0])) if len(left) > len(found) else None


def short(names: Sequence[Sequence[str]], limit: int) -> list[list[str]]:
    """The first `limit` names of several lists together, in their order."""
    found = []
    for listed in names:
        found.append(list(listed[:limit]))
        limit -= len(found[-1])
    return found
