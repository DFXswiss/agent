"""`PUT /v1/orgs/{org}/repair-owner` (`org:admin`, never a session: `403 mode_needs_instruction`): who owns the tasks
the hub creates to repair a red branch of a repository (`settings`, ADR-4983). `GET /v1/orgs/{org}/pulls/summary` shows
it."""

from __future__ import annotations

import asyncio
from typing import Any, cast
from uuid import UUID

from pydantic import BaseModel, ConfigDict

from agent_hub import redrepair
from agent_hub.auth.fields import Uuid7
from agent_hub.auth.keys import Principal
from agent_hub.automerge.models import Repo
from agent_hub.errors import HubError
from agent_hub.http.context import Context, CurrentPrincipal, HubContext
from agent_hub.http.routing import HubRouter
from agent_hub.modes.choice import session_agent
from agent_hub.orgs import rights
from agent_hub.redrepair import settings
from agent_hub.workgroups.routes import path_id

router = HubRouter()


class RepairOwnerRequest(BaseModel):
    """Body of `PUT /v1/orgs/{org}/repair-owner`: the caller owns the tasks for `repo` in the workgroup `wg_id`; null
    takes the setting back."""

    model_config = ConfigDict(extra="forbid", strict=True)
    repo: Repo
    wg_id: Uuid7 | None


def _put(context: HubContext, principal: Principal, org: UUID, body: RepairOwnerRequest) -> dict[str, Any]:
    user = cast(UUID, principal.principal_id)
    with context.pool.connection() as connection, connection.transaction():
        rights.require(connection, user, rights.ORG_ADMIN, org_id=org, write=True)
        if session_agent(connection, principal):
            raise HubError("mode_needs_instruction")  # a session never decides on whose accounts work runs
        wg_id = None if body.wg_id is None else UUID(body.wg_id)
        return settings.put(connection, org, user, body.repo, wg_id, now=context.clock())


@router.put("/v1/orgs/{org}/repair-owner", auth="browser", right="org:admin")
async def put_repair_owner(
    context: Context, principal: CurrentPrincipal, org: str, body: RepairOwnerRequest
) -> dict[str, Any]:
    answer = await asyncio.to_thread(_put, context, principal, path_id(org), body)
    redrepair.announce()  # a cause may wait for an owner
    return answer
