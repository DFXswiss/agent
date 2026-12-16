"""The open calls of rule E-87 (`agent_hub.http.open_calls`, ADR-1191 sections 5 and 6): the frozen list names routes
of the hub as `agent_hub.http.timing` labels their requests, and the textfile writes one line per open call, so the
alarm for a request over the budget leaves them out and the operator's view shows them apart (08-monitoring.md section
3.1)."""

from __future__ import annotations

from fastapi.routing import APIRoute, APIWebSocketRoute

from agent_hub.app import collect_routes, discovered_routers
from agent_hub.http import open_calls, timing

GONE = {("GET", "/o/{org}/repos/manage"), ("GET", "/o/{org}/repos/{watch}")}
"""The two pages of the snapshot's web build that no longer exist."""


def _labelled() -> set[tuple[str, str]]:
    """Every route of the hub as `(method, template)` the way the timing labels its requests (a WebSocket: `GET`)."""
    found: set[tuple[str, str]] = set()
    for route in collect_routes(discovered_routers()):
        if isinstance(route, APIWebSocketRoute):
            found.add(("GET", route.path))
        elif isinstance(route, APIRoute):
            found |= {(method, route.path) for method in route.methods or ()}
    return found


def test_the_open_calls_are_routes_of_the_hub_as_the_timing_labels_them() -> None:
    routes = _labelled()
    assert len(open_calls.OPEN_CALLS) == 124
    assert sorted(open_calls.OPEN_CALLS - routes) == sorted(GONE)
    assert {method for method, _ in open_calls.OPEN_CALLS} <= timing.METHODS
    websockets = {route.path for route in collect_routes(discovered_routers()) if isinstance(route, APIWebSocketRoute)}
    assert websockets >= open_calls.WEBSOCKETS
    assert {("GET", path) for path in open_calls.WEBSOCKETS} <= open_calls.OPEN_CALLS


def test_the_textfile_writes_one_line_per_open_call() -> None:
    lines = timing.prom_lines(timing.Timings().snapshot())
    found = [line for line in lines if line.startswith("agent_hub_request_open_call{")]
    assert len(found) == len(open_calls.OPEN_CALLS)
    assert found == sorted(found)
    assert 'agent_hub_request_open_call{method="POST",route="/v1/device/outbox"} 1' in found
    assert 'agent_hub_request_open_call{method="GET",route="/v1/device/ws"} 1' in found
    assert 'agent_hub_request_open_call{method="GET",route="/{rest:path}"} 1' in found
    assert "# TYPE agent_hub_request_open_call gauge" in lines
    # a route that entered after the snapshot has the full duty (ADR-1191 section 6): it is no open call
    assert not any('route="/offers"' in line for line in found)
