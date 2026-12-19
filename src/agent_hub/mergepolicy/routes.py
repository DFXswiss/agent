"""Routes of the merge constraints the hub keeps of a workgroup (ADR-1316 D-7, `agent_hub.mergepolicy.constraints`):

- `GET /v1/workgroups/{wg}/merge-constraints` (`wg:read`): the kept constraints and the newest settings event;
- `PUT /v1/workgroups/{wg}/merge-constraints` (`wg:write`, never a session): a person's publication, sent by the web
  client and the agent tool after every save of the settings;
- `PUT /v1/device/workgroups/{wg}/merge-constraints` (`device:wg`): the publication of a device assigned to the
  workgroup, the runner's background step.

Every route reads and writes the hub's own tables only, by a key or an index (ADR-1191, hub-call inventory M59).
"""

from __future__ import annotations

import asyncio
from typing import Any, cast
from uuid import UUID

from agent_hub.auth.keys import Principal
from agent_hub.device.keys import ActiveDevice, device_id
from agent_hub.http.context import Context, CurrentPrincipal, HubContext
from agent_hub.http.routing import HubRouter
from agent_hub.mergepolicy import constraints
from agent_hub.mergepolicy.models import ConstraintsBody
from agent_hub.modes.choice import session_agent
from agent_hub.workgroups.routes import path_id

router = HubRouter()
CONSTRAINTS = "/v1/workgroups/{wg}/merge-constraints"
DEVICE_CONSTRAINTS = "/v1/device/workgroups/{wg}/merge-constraints"


def _read(context: HubContext, user: UUID, wg: UUID) -> dict[str, Any]:
    with context.pool.connection() as connection:
        return constraints.read(connection, user, wg)


@router.get(CONSTRAINTS, auth="browser", right="wg:read", read_resource="workgroup.merge_constraints")
async def get_merge_constraints(context: Context, principal: CurrentPrincipal, wg: str) -> dict[str, Any]:
    return await asyncio.to_thread(_read, context, cast(UUID, principal.principal_id), path_id(wg))


def _publish(context: HubContext, principal: Principal, wg: UUID, body: ConstraintsBody) -> dict[str, Any]:
    with context.pool.connection() as connection:
        with connection.transaction():
            kept = constraints.publish_user(
                connection,
                cast(UUID, principal.principal_id),
                wg,
                scope_seq=body.scope_seq,
                event_id=None if body.event_id is None else UUID(body.event_id),
                constraints=body.constraints(),
                now=context.clock(),
                session=session_agent(connection, principal),
            )
        # a dispute is committed first and answered as a conflict after (`constraints.answer`)
        return constraints.answer(kept)


@router.put(CONSTRAINTS, auth="browser", right="wg:write")
async def put_merge_constraints(
    context: Context, principal: CurrentPrincipal, wg: str, body: ConstraintsBody
) -> dict[str, Any]:
    return await asyncio.to_thread(_publish, context, principal, path_id(wg), body)


def _publish_device(context: HubContext, device: UUID, wg: UUID, body: ConstraintsBody) -> dict[str, Any]:
    with context.pool.connection() as connection:
        with connection.transaction():
            kept = constraints.publish_device(
                connection,
                device,
                wg,
                scope_seq=body.scope_seq,
                event_id=None if body.event_id is None else UUID(body.event_id),
                constraints=body.constraints(),
                now=context.clock(),
            )
        return constraints.answer(kept)


@router.put(DEVICE_CONSTRAINTS, auth="device", right="device:wg")
async def put_device_merge_constraints(
    context: Context, principal: ActiveDevice, wg: str, body: ConstraintsBody
) -> dict[str, Any]:
    return await asyncio.to_thread(_publish_device, context, device_id(principal), path_id(wg), body)
