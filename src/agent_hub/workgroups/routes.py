"""Routes of the workgroups area (03-api.md section 4.5): `GET /v1/workgroups/{wg}` (`wg:read`),
`GET /v1/workgroups/{wg}/device-candidates` (`wg:write`) and `GET /v1/orgs/{org}/devices` (`org:member`); both device
lists take the optional `before`/`limit` of ADR-086 section 2 (`agent_hub.workgroups.read`), with their `total` on
every page; the candidates also take `search`, the devices of an organization `retired`. `GET /v1/workgroups/{wg}` takes
`outdated` (1 to `OUTDATED_MAX`): only the first outdated VMs with their number, and no member (LISTS-ADMIN).
Each of the three reads its rows and its stored total in one snapshot (`agent_hub.db.snapshot`), so they never
contradict each other.

While the feature `multi_agent` is on (ADR-1027) `GET /v1/workgroups/{wg}` also answers the workgroup's default
combination (`agent_default`) and the table of allowed combinations (`agent_combinations`), and
`PUT /v1/workgroups/{wg}/agent-default` (`org:admin`: an admin of the workgroup's organization) changes the default
(`agent_hub.agents.defaults`); while it is off the route does not exist and the answer names neither.

Reads never reveal foreign objects: an unknown, malformed or forbidden ID is `404 not_found` (03-api.md section 1).
"""

from __future__ import annotations

import asyncio
from typing import Any, cast
from uuid import UUID

from pydantic import BaseModel, ConfigDict

from agent_hub.agents import defaults
from agent_hub.auth.fields import ModelId
from agent_hub.db import snapshot
from agent_hub.errors import HubError
from agent_hub.events import paging
from agent_hub.events.routes import parse_uuid
from agent_hub.features import MULTI_AGENT
from agent_hub.http.context import Context, CurrentPrincipal, HubContext
from agent_hub.http.routing import HubRouter
from agent_hub.orgs import rights
from agent_hub.placement import service as placement
from agent_hub.workgroups import read

router = HubRouter()
OUTDATED_MAX = 50


class AgentDefaultRequest(BaseModel):
    """Body of `PUT /v1/workgroups/{wg}/agent-default` (ADR-1027): the combination and, optionally, its model (null or
    absent: the program's default); checked against the one table by `agent_hub.agents.defaults.checked`."""

    model_config = ConfigDict(extra="forbid")
    agent_program: Any = None
    provider_family: Any = None
    access_kind: Any = None
    model_id: ModelId | None = None


def path_id(text: str) -> UUID:
    """A path ID in canonical UUID form (`404 not_found` otherwise)."""
    try:
        return cast(UUID, parse_uuid(text))
    except ValueError:
        raise HubError("not_found") from None


def _workgroup(context: HubContext, user: UUID, wg: UUID, outdated: int | None) -> dict[str, Any]:
    def work(connection: Any) -> dict[str, Any]:
        rights.require(connection, user, rights.WG_READ, wg_id=wg)
        found = read.workgroup(connection, wg, context.clock(), context.config.device_online_seconds, outdated)
        agents = defaults.view(connection, wg) if context.config.features.enabled(MULTI_AGENT) else {}
        return {**found, **placement.view(connection, wg), **agents}

    return snapshot.read(context.pool, work)


def _agent_default(context: HubContext, user: UUID, wg: UUID, body: AgentDefaultRequest) -> dict[str, Any]:
    combination, model = defaults.checked(context.config.model_catalog, body.model_dump())
    with context.pool.connection() as connection, connection.transaction():
        return defaults.set_default(connection, user, wg, combination, model=model, now=context.clock())


def _candidates(context: HubContext, user: UUID, wg: UUID, window: paging.Window, search: str | None) -> dict[str, Any]:
    def work(connection: Any) -> dict[str, Any]:
        rights.require(connection, user, rights.WG_WRITE, wg_id=wg)
        return read.candidates(
            connection, wg, context.clock(), context.config.device_online_seconds, window, search=search
        )

    return snapshot.read(context.pool, work)


def _org_devices(
    context: HubContext,
    user: UUID,
    org: UUID,
    window: paging.Window,
    *,
    retired: str | None,
    kind: str | None,
    device: str | None,
) -> dict[str, Any]:
    def work(connection: Any) -> dict[str, Any]:
        rights.require(connection, user, rights.ORG_MEMBER, org_id=org)
        return read.org_devices(
            connection,
            org,
            context.clock(),
            context.config.device_online_seconds,
            user=user,
            window=window,
            retired=retired,
            kind=kind,
            device=device,
        )

    return snapshot.read(context.pool, work)


def _limit(text: str | None) -> str | None:
    """The `limit` of a page with its length bounded first: a text longer than the largest limit is `400
    request_invalid` before `agent_hub.events.routes.parse_count` converts it, which fails on thousands of digits."""
    if text is not None and len(text) > len(str(paging.LIST_MAX)):
        raise HubError("request_invalid", detail={"pointers": ["/limit"]})
    return text


@router.get("/v1/workgroups/{wg}", auth="browser", right="wg:read", read_resource="workgroup")
async def get_workgroup(
    context: Context, principal: CurrentPrincipal, wg: str, *, outdated: str | None = None
) -> dict[str, Any]:
    user = cast(UUID, principal.principal_id)
    if outdated is not None and outdated not in map(str, range(1, OUTDATED_MAX + 1)):
        raise HubError("request_invalid", detail={"pointers": ["/outdated"]})
    most = None if outdated is None else int(outdated)
    return await asyncio.to_thread(_workgroup, context, user, path_id(wg), most)


@router.put("/v1/workgroups/{wg}/agent-default", auth="browser", right="org:admin", feature=MULTI_AGENT)
async def put_agent_default(
    context: Context, principal: CurrentPrincipal, wg: str, body: AgentDefaultRequest
) -> dict[str, Any]:
    user = cast(UUID, principal.principal_id)
    return await asyncio.to_thread(_agent_default, context, user, path_id(wg), body)


@router.get(
    "/v1/workgroups/{wg}/device-candidates",
    auth="browser",
    right="wg:write",
    read_resource="workgroup.device_candidates",
)
async def get_device_candidates(
    context: Context,
    principal: CurrentPrincipal,
    wg: str,
    *,
    before: str | None = None,
    limit: str | None = None,
    search: str | None = None,
) -> dict[str, Any]:
    user = cast(UUID, principal.principal_id)
    wg_id = path_id(wg)
    window = read.device_window(before, _limit(limit))
    return await asyncio.to_thread(_candidates, context, user, wg_id, window, read.device_search(search))


@router.get("/v1/orgs/{org}/devices", auth="browser", right="org:member", read_resource="org.devices")
async def get_org_devices(
    context: Context,
    principal: CurrentPrincipal,
    org: str,
    *,
    before: str | None = None,
    limit: str | None = None,
    retired: str | None = None,
    kind: str | None = None,
    device: str | None = None,
) -> dict[str, Any]:
    user = cast(UUID, principal.principal_id)
    org_id = path_id(org)
    window = read.device_window(before, _limit(limit))
    return await asyncio.to_thread(
        _org_devices,
        context,
        user,
        org_id,
        window,
        retired=read.retired_filter(retired),
        kind=read.kind_filter(kind),
        device=read.device_filter(device),
    )
