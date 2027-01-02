"""Routes of the working mode `coordinator`: whether the hub leads the pull requests of a workgroup (`hubleads`, the
owner's order of 2026-12-28).

- `GET /v1/workgroups/{wg}/hub-leads` (`wg:read`, an audited read `workgroup.hub_leads`): the setting.
- `PUT /v1/workgroups/{wg}/hub-leads` (`org:admin`): an admin of the organization sets it. An agent that acts as a
  session (`modes.choice.session_agent`) is refused with `403 mode_needs_instruction`: whether the hub takes a
  workgroup's pull requests into its hands is a person's decision, as a working mode is (ADR-098 section 3); the user's
  hosted orchestrator sets it for its user (ADR-1528). Off wakes the job that takes the workgroup's tasks out of the
  hub's hands again (`withdraw`) after the commit; the answer never waits for it.
- `POST /v1/workgroups/{wg}/coordinator-figures` (`wg:read`): the figures of the pull request process of named tasks in
  a period (`figurestore`, docs/platform/coordinator-figures.md). It shows what the job stored, or asks for it.
"""

from __future__ import annotations

import asyncio
from typing import Annotated, Any, cast
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from agent_hub.auth.fields import Uuid7
from agent_hub.auth.keys import Principal
from agent_hub.automerge.models import Time
from agent_hub.crypto.encoding import parse_time
from agent_hub.crypto.errors import CryptoError
from agent_hub.db.pool import transaction
from agent_hub.errors import HubError
from agent_hub.http.context import Context, CurrentPrincipal, HubContext
from agent_hub.http.routing import HubRouter
from agent_hub.jobs.runner import wake
from agent_hub.modes.choice import session_agent
from agent_hub.workgroups.routes import path_id

from . import figurestore, hubleads, withdraw

router = HubRouter()


class HubLeadsRequest(BaseModel):
    """Body of `PUT /v1/workgroups/{wg}/hub-leads` (`contracts/api/workgroup-hub-leads-put.request.json`), strict like
    its contract: an unknown field or a value that is no boolean is `400 request_invalid`."""

    model_config = ConfigDict(extra="forbid", strict=True)
    enabled: bool


class FiguresRequest(BaseModel):
    """Body of `POST /v1/workgroups/{wg}/coordinator-figures`
    (`contracts/api/workgroup-coordinator-figures.request.json`), strict like its contract."""

    model_config = ConfigDict(extra="forbid", strict=True)
    tasks: Annotated[list[Uuid7], Field(min_length=1, max_length=50)]
    since: Time
    until: Time


def _figures(context: HubContext, user: UUID, wg: UUID, body: FiguresRequest) -> dict[str, Any]:
    try:
        since, until = parse_time(body.since), parse_time(body.until)
    except CryptoError:  # a day no month has
        raise HubError("request_invalid") from None
    asked = {"tasks": [UUID(task) for task in body.tasks], "since": since, "until": until}
    with transaction(context.pool) as connection:
        answer, waits = figurestore.ask(connection, user, wg, asked, context.clock())
    if waits:
        wake(figurestore.JOB_NAME)
    return answer


def _get(context: HubContext, user: UUID, wg: UUID) -> dict[str, Any]:
    return hubleads.read(context.pool, user, wg)  # the right and the row from one snapshot


def _put(context: HubContext, principal: Principal, wg: UUID, enabled: bool) -> dict[str, Any]:
    user = cast(UUID, principal.principal_id)
    with context.pool.connection() as connection, connection.transaction():
        session = session_agent(connection, principal)
        answer = hubleads.put(connection, user, wg, enabled=enabled, now=context.clock(), session=session)
    if not enabled:
        withdraw.signal(wg)  # also for the same value again: whoever repeats the way back gets it at once
    return answer


@router.get("/v1/workgroups/{wg}/hub-leads", auth="browser", right="wg:read", read_resource="workgroup.hub_leads")
async def get_hub_leads(context: Context, principal: CurrentPrincipal, wg: str) -> dict[str, Any]:
    user = cast(UUID, principal.principal_id)
    return await asyncio.to_thread(_get, context, user, path_id(wg))


@router.put("/v1/workgroups/{wg}/hub-leads", auth="browser", right="org:admin")
async def put_hub_leads(
    context: Context, principal: CurrentPrincipal, wg: str, body: HubLeadsRequest
) -> dict[str, Any]:
    return await asyncio.to_thread(_put, context, principal, path_id(wg), body.enabled)


@router.post("/v1/workgroups/{wg}/coordinator-figures", auth="browser", right="wg:read")
async def post_coordinator_figures(
    context: Context, principal: CurrentPrincipal, wg: str, body: FiguresRequest
) -> dict[str, Any]:
    return await asyncio.to_thread(_figures, context, cast(UUID, principal.principal_id), path_id(wg), body)
