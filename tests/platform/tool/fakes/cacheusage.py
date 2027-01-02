"""The prompt cache measurement as the hub serves it (`agent_hub.subscriptions.cache`, contract change
CACHE-LIFETIME):

- `GET /v1/sessions/{session}/cache`: the rows of `CacheUsage.sessions` for the session, none for a session without a
  measurement; a session in `CacheUsage.hidden` is `404 not_found`, as an unknown one or one the caller may not read;
- `GET /v1/orgs/{org}/usage/cache?since&until` (members of the organization, `404 not_found` otherwise): the rows of
  `CacheUsage.orgs` for the organization over the span asked for (`until` now without one), complete.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, cast

from ..hubfake import HubFake, Json, Request, now_ms_text


@dataclass
class CacheUsage:
    sessions: dict[str, list[Json]] = field(default_factory=dict)
    hidden: set[str] = field(default_factory=set)
    orgs: dict[str, list[Json]] = field(default_factory=dict)


def cache_usage(hub: HubFake) -> CacheUsage:
    found = getattr(hub, "cache_lifetime_usage", None)
    if found is None:
        found = CacheUsage()
        setattr(hub, "cache_lifetime_usage", found)  # noqa: B010
    return cast(CacheUsage, found)


def install(hub: HubFake) -> None:
    found = cache_usage(hub)

    def of_session(request: Request, body: Any, session: str) -> tuple[int, Any]:
        if session in found.hidden:
            return 404, {"error": "not_found"}
        return 200, {"session_id": session, "rows": found.sessions.get(session, [])}

    def of_org(request: Request, body: Any, org: str) -> tuple[int, Any]:
        if hub._member(request, org) is None:
            return 404, {"error": "not_found"}
        if "since" not in request.query:
            return 400, {"error": "request_invalid", "detail": {"pointers": ["/since"]}}
        return 200, {
            "org_id": org,
            "since": request.query["since"],
            "until": request.query.get("until", now_ms_text()),
            "complete": True,
            "rows": found.orgs.get(org, []),
        }

    hub.add_route("GET", r"/v1/sessions/(?P<session>[0-9a-f-]+)/cache", of_session)
    hub.add_route("GET", r"/v1/orgs/(?P<org>[0-9a-f-]+)/usage/cache", of_org)
