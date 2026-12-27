"""The rows a page shows, named by their IDs: one query parameter with a comma-separated list (as `names` of
`GET /v1/me/subscriptions/summary`), so a page asks the hub for the figures of exactly the rows it shows and counts
nothing itself. At most `CHOSEN_MAX` IDs, the rows one page of a list shows."""

from __future__ import annotations

from uuid import UUID

from agent_hub.errors import HubError
from agent_hub.events import paging

CHOSEN_MAX = paging.LIST_DEFAULT
"""The most IDs one request names: a page of a list."""
_ID = 36
"""The characters of an ID in canonical form."""


def ids(text: str | None, pointer: str) -> list[UUID] | None:
    """The IDs of `text` without repetitions in ascending order, None without the parameter. `400 request_invalid` at
    `pointer` for an empty list, more than `CHOSEN_MAX` IDs or one out of canonical form (the length is checked first).
    """
    if text is None:
        return None
    if len(text) <= CHOSEN_MAX * (_ID + 1) - 1:
        try:
            found = {item: UUID(item) for item in text.split(",")}
        except ValueError:
            found = {}
        if found and all(str(value) == item for item, value in found.items()):
            return sorted(found.values())
    raise HubError("request_invalid", detail={"pointers": [pointer]})
