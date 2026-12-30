"""The maximum response time of every route of the hub (owner's rule of 2026-12-30; ADR-1191).

Every endpoint has its own maximum in `docs/platform/measurements/response-times.csv` (`max_ms`), and one above the
default its reason there (`max_reason`). The default is `agent_hub.pulls.list_entries.DEFAULT_MAX_MS`, the one place of
that number; `agent_hub.http.maximum_table` holds the routes with another one, generated from the list. Both are part
of the build and loaded at the start, so a request reads its maximum from memory: no statement and no file.
`tests/platform/test_maximum.py` pins the table to the list and forbids a second copy of the default.

A test takes a maximum from here as well, never from a number of its own: `DEFAULT_MS` or `DEFAULT_SECONDS`, and
`of_ms("GET /v1/tasks/{task}")` or `of_seconds(...)` for an endpoint as the list names it.
"""

from __future__ import annotations

from agent_hub.http.maximum_table import MAXIMA
from agent_hub.pulls.list_entries import DEFAULT_MAX_MS

DEFAULT_MS: float = DEFAULT_MAX_MS
"""The maximum in ms of a route, a statement, a page or a piece of work without one of its own."""
DEFAULT_SECONDS: float = DEFAULT_MS / 1000
"""The same in seconds, as `time.perf_counter` counts."""
_SECONDS = {route: ms / 1000 for route, ms in MAXIMA.items()}


def route_seconds(method: str, route: str) -> float:
    """The maximum in seconds of the requests of a route, by its method and template (`agent_hub.http.timing.Owner`);
    the default for one the table does not name."""
    return _SECONDS.get((method, route), DEFAULT_SECONDS)


def statement_seconds(method: str, route: str) -> float:
    """The maximum in seconds of one statement of a request of this route: the default, or the maximum of the route when
    that is higher. The work of no request (a job, a thread) has an empty `method` and so the default."""
    return max(DEFAULT_SECONDS, route_seconds(method, route))


def of_seconds(endpoint: str) -> float:
    """The maximum in seconds of an endpoint as the list names it (`GET /v1/tasks/{task}`)."""
    method, _, route = endpoint.partition(" ")
    return route_seconds(method, route)


def of_ms(endpoint: str) -> float:
    """The maximum in ms of an endpoint as the list names it."""
    method, _, route = endpoint.partition(" ")
    return MAXIMA.get((method, route), DEFAULT_MS)
