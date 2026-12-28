"""Whether the hub leads the pull requests of a workgroup (owner order of 2026-12-28), as the hub serves it:

- `GET /v1/workgroups/{wg}/hub-leads` (members of the workgroup, `404 not_found` otherwise): `{enabled, set_by,
  set_at}`, `{enabled: false, set_by: null, set_at: null}` while nobody ever set it;
- `PUT /v1/workgroups/{wg}/hub-leads {enabled}` (an admin of the organization, `403 forbidden` otherwise; another body
  `400 request_invalid`): the same form with the caller and the time.

The refusals for an archived workgroup (`forbidden`) and for an agent that acts as a session (`mode_needs_instruction`)
are set by a test with `HubFake.hooks`. The settings are kept in `settings(hub)` by workgroup ID.
"""

from __future__ import annotations

from typing import Any, cast

from ..hubfake import HubFake, Json, Request, now_ms_text

NEVER: Json = {"enabled": False, "set_by": None, "set_at": None}


def settings(hub: HubFake) -> dict[str, Json]:
    found = getattr(hub, "hub_leads_settings", None)
    if found is None:
        found = {}
        setattr(hub, "hub_leads_settings", found)  # noqa: B010
    return cast(dict[str, Json], found)


def install(hub: HubFake) -> None:
    stored = settings(hub)

    def member(request: Request, wg: str) -> Any:
        org = hub.org_of_wg(wg)
        found = None if org is None else hub._member(request, org)
        if found is None or found.log.state.wg_access(cast(str, request.user), wg) is None:
            return None
        return found

    def read(request: Request, body: Any, wg: str) -> tuple[int, Any]:
        if member(request, wg) is None:
            return 404, {"error": "not_found"}
        return 200, stored.get(wg, NEVER)

    def write(request: Request, body: Any, wg: str) -> tuple[int, Any]:
        found = member(request, wg)
        if found is None:
            return 404, {"error": "not_found"}
        if not found.log.state.is_admin(cast(str, request.user)):
            return 403, {"error": "forbidden"}
        if not isinstance(body, dict) or set(body) != {"enabled"} or not isinstance(body["enabled"], bool):
            return 400, {"error": "request_invalid"}
        stored[wg] = {"enabled": body["enabled"], "set_by": request.user, "set_at": now_ms_text()}
        return 200, stored[wg]

    hub.add_route("GET", r"/v1/workgroups/(?P<wg>[0-9a-f-]+)/hub-leads", read)
    hub.add_route("PUT", r"/v1/workgroups/(?P<wg>[0-9a-f-]+)/hub-leads", write)
