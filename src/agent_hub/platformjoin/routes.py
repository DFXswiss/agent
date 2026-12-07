"""`POST /v1/device/platform-join` (03-api.md section 6.1, ADR-471): a platform device appends its own
`device_assign_org` to an organization with platform access (`agent_hub.platformjoin.store.join`).

Body `{org_id, entry}`; answer `{head: {seq, hash}}`. After the commit the append is published like every other
(`agent_hub.orgs.routes.publish_append`): the `log` frames reach the organization's members and devices, whose
catch-up then wraps the keys for the new device, and the signal `log.appended` re-schedules the waiting tasks.
"""

from __future__ import annotations

import asyncio
from typing import Any
from uuid import UUID

from pydantic import BaseModel, ConfigDict

from agent_hub.contexts.routes import Uuid7
from agent_hub.device.keys import ActiveDevice, device_id
from agent_hub.http.context import Context, HubContext
from agent_hub.http.routing import HubRouter
from agent_hub.orgs.routes import publish_append
from agent_hub.platformjoin import store

router = HubRouter()


class JoinRequest(BaseModel):
    """Body of `POST /v1/device/platform-join`; the entry is checked by the store and the log rules."""

    model_config = ConfigDict(extra="forbid", strict=True)
    org_id: Uuid7
    entry: dict[str, Any]


def _join(context: HubContext, device: UUID, body: JoinRequest) -> dict[str, Any]:
    now, root = context.clock(), context.config.platform_root_key
    with context.pool.connection() as connection, connection.transaction():
        joined = store.join(connection, device, UUID(str(body.org_id)), body.entry, now=now, root_key=root)
    if joined.append is not None:
        publish_append(joined.append, context.pool)
    return {"head": joined.head.to_json()}


@router.post("/v1/device/platform-join", auth="device", right="device")
async def post_platform_join(context: Context, principal: ActiveDevice, body: JoinRequest) -> dict[str, Any]:
    return await asyncio.to_thread(_join, context, device_id(principal), body)
