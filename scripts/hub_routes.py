"""Print every route of the hub with its declaration, for the inventory of rule E-87 (ADR-1191 section 7).

    python scripts/hub_routes.py
        one Markdown table row per route and method, sorted by path and method:
        `| <method> | `<path>` | <auth> | <kind> |`

The routes are the ones the app is built from (`agent_hub.app.collect_routes` of every area's `routes.py` and the
web build, `agent_hub.static_routes`), every feature's routes included, whatever a hub's switches serve. `<method>`
is the HTTP method (`HEAD` of a `GET` left out) or `WEBSOCKET`; `<auth>` the route's auth class
(`agent_hub.http.routing.Auth`); `<kind>` the kind the hub's request timing gives its requests
(`agent_hub.http.timing.KINDS`: `plain`, `long_poll`, `stream` from `agent_hub.http.pipeline.route_kind`, and
`websocket`). `tests/platform/test_hub_call_inventory.py` compares these rows with the route files of the inventory,
one per route and method under `docs/platform/hub-call-inventory/routes/` (`tests/platform/hub_call_inventory.py`).
"""

from __future__ import annotations

import sys
from dataclasses import dataclass
from typing import cast

from fastapi.routing import APIWebSocketRoute


@dataclass(frozen=True, order=True)
class Route:
    """One method of one route of the hub."""

    path: str
    method: str
    auth: str
    kind: str

    def row(self) -> str:
        return f"| {self.method} | `{self.path}` | {self.auth} | {self.kind} |"


def routes() -> list[Route]:
    """Every method of every route the hub's app is built from, sorted by path and method."""
    from agent_hub.app import collect_routes, discovered_routers  # noqa: PLC0415 - the script runs without them too
    from agent_hub.http.pipeline import route_kind  # noqa: PLC0415
    from agent_hub.http.routing import RouteSpec, route_spec  # noqa: PLC0415

    found: list[Route] = []
    for route in collect_routes(discovered_routers()):
        # collect_routes refuses a route without a hub declaration (RegistryError), so every route here has one;
        # were it ever None, `spec.auth` below raises and the script prints no row, also under `python -O`
        spec = cast(RouteSpec, route_spec(route))
        path = str(getattr(route, "path", ""))
        if isinstance(route, APIWebSocketRoute):
            found.append(Route(path, "WEBSOCKET", spec.auth, "websocket"))
            continue
        methods = set(getattr(route, "methods", None) or ())
        # a GET route answers HEAD as well (`HubRouter.hub_route`): one row for the GET
        for method in sorted(methods - {"HEAD"}) or sorted(methods):
            found.append(Route(path, method, spec.auth, route_kind(spec)))
    return sorted(found)


def main() -> int:
    for route in routes():
        sys.stdout.write(route.row() + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
