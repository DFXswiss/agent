"""Route declarations of the hub API (03-api.md sections 1 and 3, ADR-027 section 4).

Every route is declared through `HubRouter` with its authentication class (`auth`, the `auth` column of
`contracts/api/INDEX.json`), its right (`right`, 03-api.md section 3; the check of the right itself belongs to the
area's handler), the read-log resource of an authenticated `GET` (`read_resource`, written as `read.<resource>`;
required unless the response streams, allowed for a streaming one: ADR-063 section 3), the body limit and whether the
response streams. The request pipeline (`agent_hub.http.pipeline`) reads the declaration
before the route runs: it enforces the authentication class, the body limit, the rate limit and the read log, and it
signs every non-streaming response to a signed request. A route without a declaration cannot be registered with the
app (`agent_hub.app` refuses it).

Every `GET` route also answers `HEAD` (RFC 9110 section 9.3.2): the router registers both methods, and the pipeline
treats a `HEAD` like its `GET` (declaration, rights, rate limit, read log) and sends the same status and headers
without a body.

The app factory adds the routes of every discovered router to the app as they are (no `include_router`, which would
wrap them); the declaration is an attribute of the route object. The app never publishes an OpenAPI document.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from types import MappingProxyType
from typing import Any, Literal, cast, get_args

from fastapi import APIRouter
from fastapi.routing import APIRoute, APIWebSocketRoute
from starlette.routing import BaseRoute, Match
from starlette.types import Scope

from agent_hub.audit.actions import AUDIT_ACTIONS
from agent_hub.config import LIMITS
from agent_hub.features import FEATURES, Switches

Auth = Literal["anon", "browser", "anon_or_browser", "device", "device_enroll", "agent", "root"]
AUTH_CLASSES = frozenset(get_args(Auth))
# 03-api.md section 3 plus the endpoint-specific rights of contracts/api/INDEX.json.
RIGHTS = frozenset(
    {
        "anon",
        "user",
        "org:member",
        "org:admin",
        "wg:read",
        "wg:write",
        "task:read",
        "task:write",
        "platform:inviter",
        "platform:admin",
        "platform:operator",
        "community:moderator",
        "device:any",
        "device",
        "device:wg",
        "device:org",
        "device:session",
        "device_eligible",
        "device_addressed",
        "invite_proof",
        "owner",
        "per_entry_type",
        "per_event_kind",
        "root",
        "agent:confirmed",
        "agent",
    }
)
ANON_LIMITS = frozenset({"anonymous", "webhook", "guest"})
SPEC_ATTRIBUTE = "agent_hub_spec"
API_PREFIX = "/v1/"
REQUEST_BODY_BYTES = LIMITS["request_body_bytes"]
EVENT_BATCH_BYTES = LIMITS["event_batch_bytes"]
_RESOURCE_RE = re.compile(r"[a-z][a-z0-9_]*(?:\.[a-z][a-z0-9_]*)*")


@dataclass(frozen=True)
class RouteSpec:
    """The declaration of one route."""

    auth: Auth
    rights: tuple[str, ...]
    read_resource: str | None
    max_body: int
    streaming: bool
    anon_limit: str = "anonymous"
    """The rate-limit class an unsigned request of the route takes (`agent_hub.http.limits.PER_MINUTE`): `anonymous`,
    or `webhook` for GitHub's deliveries, which come in bursts from few addresses (ADR-798 A1), or `guest` for the
    signed reports of the guests of the work VMs, which leave through few egress addresses (ML-06)."""
    feature: str | None = None
    """The feature of `agent_hub.features.FEATURES` the route belongs to (ADR-906 section 11); None: always there.
    While the feature is off in the hub's environment the app is built without the route (`served_routes`), so its
    path is answered like any unknown one (`404 not_found`)."""
    read_cursor: tuple[str, ...] = ()
    """The query parameters of a polled feed that name the reader's position in it (`after`, `cursor`): the read log
    leaves them out of the read key (`agent_hub.http.readlog.query_key`, ADR-063 section 3, addendum of 2026-12-14), so
    the polls of one feed by one reader are one row and a count per window, not a row per position. Every other
    parameter (a filter, a page size, `before`, which pages back through history) stays part of the key. The
    reads of the GitHub mirror name `right_age` here, the age of the device's proof (addendum of 2026-12-27)."""
    query_features: Mapping[str, str] = MappingProxyType({})
    """Query parameters of the route that belong to a feature: parameter name -> feature. While the feature is off
    in the hub's environment the parameter is none of the route (`off_parameters`): the pipeline refuses it before the
    route runs, exactly like a name the route never had (`agent_hub.http.pipeline.check_query`)."""
    long_poll: bool = False
    """The route holds a request until something happens or a bound runs out (a long poll): it is timed like any
    route, to the last body message of its response, with the kind `long_poll`, so it is told apart from a route
    that answers at once (`agent_hub.http.timing`). It changes nothing else."""

    @property
    def signed(self) -> bool:
        """The route requires a verified signature (every class except `anon`, `anon_or_browser` and enrolment)."""
        return self.auth in ("browser", "device", "agent", "root")


def make_spec(
    method: str,
    path: str,
    *,
    auth: Auth,
    right: str | Sequence[str],
    read_resource: str | None,
    max_body: int,
    streaming: bool,
    anon_limit: str = "anonymous",
    feature: str | None = None,
    query_features: Mapping[str, str] | None = None,
    read_cursor: Sequence[str] = (),
    long_poll: bool = False,
) -> RouteSpec:
    """Check a declaration; a broken one stops the import of the area (fail closed)."""
    rights = (right,) if isinstance(right, str) else tuple(right)
    gated = dict(query_features or {})
    positions = (read_cursor,) if isinstance(read_cursor, str) else tuple(read_cursor)
    if positions and (
        read_resource is None
        or not all(isinstance(name, str) and name for name in positions)
        or len(set(positions)) != len(positions)
    ):
        raise ValueError(f"{method} {path}: read_cursor must name distinct query parameters of a read_resource route")
    if auth not in AUTH_CLASSES:
        raise ValueError(f"{method} {path}: unknown auth class")
    if feature is not None and feature not in FEATURES:
        raise ValueError(f"{method} {path}: feature must name a feature of agent_hub.features")
    if not all(isinstance(name, str) and name for name in gated) or not set(gated.values()) <= set(FEATURES):
        raise ValueError(f"{method} {path}: query_features must map parameter names to features of agent_hub.features")
    if anon_limit not in ANON_LIMITS or (anon_limit != "anonymous" and auth != "anon"):
        raise ValueError(f"{method} {path}: anon_limit must be anonymous, or webhook or guest for an anon route")
    if not rights or not set(rights) <= RIGHTS:
        raise ValueError(f"{method} {path}: right must name rights of 03-api.md section 3")
    if not 0 <= max_body <= EVENT_BATCH_BYTES:
        raise ValueError(f"{method} {path}: max_body must be between 0 and {EVENT_BATCH_BYTES}")
    authenticated_get = method == "GET" and path.startswith(API_PREFIX) and auth != "anon"
    if read_resource is None:
        if authenticated_get and not streaming:
            raise ValueError(f"{method} {path}: an authenticated GET must declare read_resource")
    elif not authenticated_get:
        raise ValueError(f"{method} {path}: only an authenticated GET has a read_resource")
    elif _RESOURCE_RE.fullmatch(read_resource) is None or f"read.{read_resource}" not in AUDIT_ACTIONS:
        raise ValueError(f"{method} {path}: read.{read_resource} is not an audit action")
    return RouteSpec(
        auth=auth,
        rights=rights,
        read_resource=read_resource,
        max_body=max_body,
        streaming=streaming,
        anon_limit=anon_limit,
        feature=feature,
        read_cursor=positions,
        query_features=MappingProxyType(gated),
        long_poll=long_poll,
    )


class HubRouter(APIRouter):
    """An `APIRouter` whose route decorators require the hub declaration.

    Usage in `agent_hub/<area>/routes.py`::

        router = HubRouter()

        @router.get("/v1/orgs/{org}", auth="browser", right="org:member", read_resource="org")
        async def get_org(org: str, principal: Principal = Depends(current_principal)) -> dict[str, Any]: ...
    """

    def hub_route(
        self,
        method: str,
        path: str,
        *,
        auth: Auth,
        right: str | Sequence[str],
        read_resource: str | None = None,
        max_body: int = REQUEST_BODY_BYTES,
        streaming: bool = False,
        anon_limit: str = "anonymous",
        feature: str | None = None,
        query_features: Mapping[str, str] | None = None,
        read_cursor: Sequence[str] = (),
        long_poll: bool = False,
        **kwargs: Any,
    ) -> Callable[[Callable[..., Any]], Callable[..., Any]]:
        spec = make_spec(
            method,
            path,
            auth=auth,
            right=right,
            read_resource=read_resource,
            max_body=max_body,
            streaming=streaming,
            anon_limit=anon_limit,
            feature=feature,
            query_features=query_features,
            read_cursor=read_cursor,
            long_poll=long_poll,
        )
        decorator = self.api_route(path, methods=[method, "HEAD"] if method == "GET" else [method], **kwargs)

        def register(endpoint: Callable[..., Any]) -> Callable[..., Any]:
            result = decorator(endpoint)
            route = cast(APIRoute, self.routes[-1])
            declared = {param.alias for param in route.dependant.query_params}
            if not set(spec.query_features) <= declared:
                # a name that is no parameter of the route would gate nothing: the declaration is wrong
                raise ValueError(f"{method} {path}: query_features names a parameter the route does not have")
            if not set(spec.read_cursor) <= declared:
                # a position that is no parameter of the route would strip nothing: the declaration is wrong
                raise ValueError(f"{method} {path}: read_cursor names a parameter the route does not have")
            setattr(route, SPEC_ATTRIBUTE, spec)
            return result

        return register

    def hub_websocket(
        self, path: str, *, auth: Auth, right: str | Sequence[str], feature: str | None = None
    ) -> Callable[[Callable[..., Any]], Callable[..., Any]]:
        """A WebSocket route; its upgrade request passes the same gate (never response-signed, 03-api.md section 1)."""
        spec = make_spec(
            "GET", path, auth=auth, right=right, read_resource=None, max_body=0, streaming=True, feature=feature
        )
        decorator = self.websocket(path)

        def register(endpoint: Callable[..., Any]) -> Callable[..., Any]:
            result = decorator(endpoint)
            setattr(self.routes[-1], SPEC_ATTRIBUTE, spec)
            return result

        return register

    def get(self, path: str, **kwargs: Any) -> Callable[[Callable[..., Any]], Callable[..., Any]]:  # type: ignore[override]
        return self.hub_route("GET", path, **kwargs)

    def post(self, path: str, **kwargs: Any) -> Callable[[Callable[..., Any]], Callable[..., Any]]:  # type: ignore[override]
        return self.hub_route("POST", path, **kwargs)

    def put(self, path: str, **kwargs: Any) -> Callable[[Callable[..., Any]], Callable[..., Any]]:  # type: ignore[override]
        return self.hub_route("PUT", path, **kwargs)

    def delete(self, path: str, **kwargs: Any) -> Callable[[Callable[..., Any]], Callable[..., Any]]:  # type: ignore[override]
        return self.hub_route("DELETE", path, **kwargs)


def route_spec(route: BaseRoute) -> RouteSpec | None:
    """The declaration of a registered route, None for a route that was not declared through `HubRouter`."""
    spec = getattr(route, SPEC_ATTRIBUTE, None)
    return spec if isinstance(spec, RouteSpec) else None


@dataclass(frozen=True)
class RouteMatch:
    """The outcome of matching a request against the registered routes."""

    route: BaseRoute | None
    spec: RouteSpec | None
    path_params: dict[str, Any]


def match_route(routes: Iterable[BaseRoute], scope: Scope) -> RouteMatch:
    """The first route that fully matches path and method (Starlette's order), else no route."""
    for route in routes:
        if not isinstance(route, APIRoute | APIWebSocketRoute):
            continue
        match, child = route.matches(scope)
        if match is Match.FULL:
            return RouteMatch(route=route, spec=route_spec(route), path_params=dict(child.get("path_params", {})))
    return RouteMatch(route=None, spec=None, path_params={})


def off_parameters(route: BaseRoute, switches: Switches) -> frozenset[str]:
    """The query parameters of a route that belong to a feature which is off in this hub's environment (ADR-906
    section 11; `RouteSpec.query_features`): for a request they are no parameters of the route."""
    spec = route_spec(route)
    if spec is None:
        return frozenset()
    return frozenset(name for name, feature in spec.query_features.items() if not switches.enabled(feature))


def served_routes(routes: Iterable[BaseRoute], switches: Switches) -> list[BaseRoute]:
    """`routes` without the routes of a feature that is off in this hub's environment (ADR-906 section 11), in their
    order. The app is built from the result, so off is exactly "the route does not exist": the pipeline and the app
    match a request against the remaining routes only, a path of such a route is `404 not_found` like any unknown
    one, and a later route that also matches the path answers it."""
    served: list[BaseRoute] = []
    for route in routes:
        spec = route_spec(route)
        if spec is None or spec.feature is None or switches.enabled(spec.feature):
            served.append(route)
    return served
