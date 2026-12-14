"""Routes of auto-fix (ADR-1088 sections 6 and 7; 03-api.md sections 4.6 and 6.1; feature `auto_fix_conflicts`):

- `PUT /v1/orgs/{org}/pulls/{pull_id}/auto-fix` (`wg:write` on the pull request's workgroup): a person switches auto-fix
  of one pull request of the central state on or off (`setting.set_setting`); an agent whose pairing belongs to a
  session (`modes.choice.session_of_agent`) is refused `403 forbidden`: a session neither switches it on nor off.
- `GET /v1/device/fix-orders` and `POST /v1/device/fix-orders/{id}` (`device:wg`): the hand-over of the hub's orders to
  the device of the responsible task's newest main session (`delivery`).

While the feature is off no route exists (`agent_hub.http.routing`).
"""

from __future__ import annotations

import asyncio
from typing import Any, cast
from uuid import UUID

from agent_hub.auth.keys import Principal
from agent_hub.device.keys import ActiveDevice
from agent_hub.features import AUTO_FIX_CONFLICTS
from agent_hub.http.context import Context, CurrentPrincipal, HubContext
from agent_hub.http.routing import HubRouter
from agent_hub.modes.choice import session_of_agent
from agent_hub.sessions.effects import Effects
from agent_hub.workgroups.routes import path_id

from . import delivery, setting, store
from .models import OutcomeRequest, SettingRequest

router = HubRouter()


def _set(context: HubContext, principal: Principal, org: UUID, pull_id: UUID, value: str) -> dict[str, Any]:
    user = cast(UUID, principal.principal_id)
    with context.pool.connection() as connection, connection.transaction():
        session = session_of_agent(connection, principal) is not None
        return setting.set_setting(
            connection,
            user,
            org,
            pull_id,
            setting=value,
            now=context.clock(),
            session=session,
            switches=context.config.features,
        )


@router.put("/v1/orgs/{org}/pulls/{pull_id}/auto-fix", auth="browser", right="wg:write", feature=AUTO_FIX_CONFLICTS)
async def put_pull_auto_fix(
    context: Context, principal: CurrentPrincipal, org: str, pull_id: str, *, body: SettingRequest
) -> dict[str, Any]:
    return await asyncio.to_thread(_set, context, principal, path_id(org), path_id(pull_id), body.setting)


@router.get(
    "/v1/device/fix-orders",
    auth="device",
    right="device:wg",
    read_resource="device.fix_orders",
    feature=AUTO_FIX_CONFLICTS,
)
async def get_fix_orders(context: Context, principal: ActiveDevice) -> dict[str, Any]:
    from agent_hub.contexts.routes import _device_work  # noqa: PLC0415 - the contexts routes import this package

    return await _device_work(context, principal, delivery.fix_orders, read=True)


@router.post("/v1/device/fix-orders/{id}", auth="device", right="device:wg", feature=AUTO_FIX_CONFLICTS)
async def post_fix_order(context: Context, principal: ActiveDevice, id: str, body: OutcomeRequest) -> dict[str, Any]:
    from agent_hub.contexts.routes import _device_work  # noqa: PLC0415 - the contexts routes import this package

    order_id, now, effects = path_id(id), context.clock(), Effects()
    switches, online = context.config.features, context.config.device_online_seconds
    answer, events = await _device_work(
        context,
        principal,
        lambda connection, view, device: delivery.outcome(
            connection,
            view,
            device,
            order_id,
            body,
            now=now,
            switches=switches,
            effects=effects,
            online_seconds=online,
        ),
    )
    effects.flush()
    for event in events:
        store.count(event)
    return answer
