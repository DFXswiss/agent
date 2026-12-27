"""Read a list of the hub page by page in a test (contracts/changes/LISTS-ADMIN.md)."""

from __future__ import annotations

from typing import Any

INVALID = {"contract": False}
"""A deliberately invalid request is not validated against its schema by the test client."""


def walk(
    client: Any,
    path: str,
    name: str,
    *,
    limit: int,
    cursor: str = "before",
    following: str = "next_before",
    **params: str,
) -> tuple[list[Any], set[int]]:
    """Every row of the list `name` in the order of its pages of `limit` rows, and the totals the pages named. Each page
    but the last one is full, and its cursor `following` goes into the next request as `cursor`."""
    rows: list[Any] = []
    totals: set[int] = set()
    given = {**params, "limit": str(limit)}
    while True:
        response = client.get(path, params=given)
        assert response.status_code == 200, response.text
        body = response.json()
        rows += body[name]
        totals.add(body["total"])
        if body[following] is None:
            assert len(body[name]) <= limit
            return rows, totals
        assert len(body[name]) == limit
        assert len(rows) <= body["total"], "the pages do not end"
        given[cursor] = body[following]


def refused(client: Any, path: str, **params: str) -> list[str]:
    """The pointers of the `400 request_invalid` the request gets, none where the hub names none."""
    response = client.get(path, params=params, extensions=INVALID)
    assert (response.status_code, response.json()["error"]) == (400, "request_invalid"), response.text
    return list(response.json().get("detail", {}).get("pointers", []))
