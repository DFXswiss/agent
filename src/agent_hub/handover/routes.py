"""Routes of the handover of CI checks (`ci.handover`, ADR-631 section 8; rules in `agent_hub.handover.checks`).

| Route | Right |
|---|---|
| `POST /v1/device/ci-handovers` | `device:session` |
| `POST /v1/device/ci-handovers/room` | `device:session` |
| `POST /v1/device/ci-handovers/{handover}/report` | `device:session` |
| `POST /v1/device/ci-handovers/{handover}/cancel` | `device:session` |

Each runs in one transaction of a worker thread with the device's view of the verified logs. A malformed handover ID
names nothing (`404 not_found`).
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from typing import Any
from uuid import UUID

from agent_hub.device.access import DeviceView, device_view
from agent_hub.device.keys import ActiveDevice, device_id
from agent_hub.handover import checks, runs
from agent_hub.http.context import Context, HubContext
from agent_hub.http.routing import HubRouter
from agent_hub.workgroups.routes import path_id

router = HubRouter()


async def _work[T](context: HubContext, principal: Any, work: Callable[[Any, DeviceView, UUID], T]) -> T:
    device = device_id(principal)
    root = context.config.platform_root_key

    def run() -> T:
        with context.pool.connection() as connection, connection.transaction():
            return work(connection, device_view(connection, device, root), device)

    return await asyncio.to_thread(run)


@router.post("/v1/device/ci-handovers", auth="device", right="device:session")
async def post_handover(context: Context, principal: ActiveDevice, body: checks.HandRequest) -> dict[str, Any]:
    now, gate = context.clock(), runs.gate(context.config)
    return await _work(
        context,
        principal,
        lambda connection, view, device: checks.hand(connection, view, device, body, gate=gate, now=now),
    )


@router.post("/v1/device/ci-handovers/room", auth="device", right="device:session")
async def post_room(context: Context, principal: ActiveDevice, body: checks.RoomRequest) -> dict[str, Any]:
    now, gate = context.clock(), runs.gate(context.config)
    return await _work(
        context,
        principal,
        lambda connection, view, device: checks.room(connection, view, device, body, gate=gate, now=now),
    )


@router.post("/v1/device/ci-handovers/{handover}/report", auth="device", right="device:session")
async def post_report(
    context: Context, principal: ActiveDevice, handover: str, body: checks.ReportRequest
) -> dict[str, Any]:
    found, now = path_id(handover), context.clock()
    await _work(
        context, principal, lambda connection, _view, device: checks.report(connection, found, device, body, now)
    )
    return {}


@router.post("/v1/device/ci-handovers/{handover}/cancel", auth="device", right="device:session")
async def post_cancel(
    context: Context, principal: ActiveDevice, handover: str, body: checks.CancelRequest
) -> dict[str, Any]:
    found, now = path_id(handover), context.clock()
    await _work(
        context, principal, lambda connection, _view, device: checks.cancel(connection, found, device, body.reason, now)
    )
    return {}
