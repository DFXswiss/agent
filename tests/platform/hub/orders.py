"""Check both orders of a list page that stands by a stored time (contracts/changes/LISTS-VIEWS-TIMES.md)."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from tests.platform.hub.walking import refused

LONGEST = 100
"""More pages than any list of these tests has: a walk beyond them never ends."""


def pages(client: Any, path: str, name: str, *, cursor: str, following: str, **params: str) -> tuple[list[Any], str]:
    """Every row of the list `name` in the order of its pages, and the cursor of the first page ("" for one page)."""
    rows: list[Any] = []
    cursors: list[str] = []
    for _ in range(LONGEST):
        given = {**params, cursor: cursors[-1]} if cursors else params
        response = client.get(path, params=given)
        assert response.status_code == 200, response.text
        body = response.json()
        rows += body[name]
        if body[following] is None:
            return rows, cursors[0] if cursors else ""
        cursors.append(body[following])
    raise AssertionError("the pages never end")


def both_orders(
    client: Any,
    path: str,
    name: str,
    *,
    cursor: str = "before",
    following: str = "next_before",
    turned: list[Any] | None = None,
    beside: Mapping[str, str] | None = None,
    **params: str,
) -> list[Any]:
    """`sort=oldest` walks the rows of the list the other way round (or as `turned`), `sort=newest` is the list as
    without `sort`, with the same cursor. A cursor of one order is refused in the other, one of `oldest` also under the
    other filters `beside`, and an unknown order at its name. The rows, newest first."""
    asked = {**params, "limit": "1"}
    named = {"cursor": cursor, "following": following}
    newest, own = pages(client, path, name, **named, **asked)
    assert own, "the list of the test needs more than one row"
    assert pages(client, path, name, **named, **asked, sort="newest") == (newest, own)
    oldest, other = pages(client, path, name, **named, **asked, sort="oldest")
    assert oldest == (newest[::-1] if turned is None else turned)
    assert pages(client, path, name, **named, **{**asked, "limit": "2"}, sort="oldest")[0] == oldest
    at = [f"/{cursor}"]
    assert refused(client, path, **asked, sort="oldest", **{cursor: own}) == at
    assert refused(client, path, **asked, **{cursor: other}) == at
    assert refused(client, path, **asked, sort="newest", **{cursor: other}) == at
    if beside is not None:
        assert refused(client, path, **{**asked, **beside}, sort="oldest", **{cursor: other}) == at
    for value in ("", "name", "OLDEST"):
        assert refused(client, path, **asked, sort=value) == ["/sort"], value
    return newest
