"""Routes of the minimal VM launcher (ADR-2020 section 4, package ML-03; 03-api.md section 6.1; feature `vm_launcher`).

| Route | Right | Module |
|---|---|---|
| `GET /v1/device/launcher/orders` | `device` | `orders.open_orders`, `orders.wire` |
| `POST /v1/device/launcher/orders/{id}/result` | `device` | `orders.record_result` |
| `POST /v1/device/launcher/report` | `device` | `reports.store` |

The launcher signs every request with its device key like every device (section 4, 05-runner.md section 2.1); only an
active platform device may call them (`403 forbidden` for an organization's own device, open decision O-2020-4).
Each request is one short transaction in a worker thread; the order read is one repeatable-read snapshot. No route
waits for anything: the launcher polls (its report answers the count of open orders, so it fetches at once when
there is work), never holds a request open, and opens no listener (L8). No route waits for the global audit lock
(ADR-1191): the read's first row, the rows `device.launcher_order` of a result (`orders._record`) and the write log's
first rows of the two `POST` routes (`agent_hub.audit.readwait.LAUNCHER_ROUTES`) are appended at once while the lock is
free, else stored in `hub.audit_read_wait` to wait for their place.

While the feature is off no route exists (`agent_hub.http.routing`).
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from typing import Any
from uuid import UUID

from agent_hub.device.keys import ActiveDevice, device_id
from agent_hub.errors import HubError
from agent_hub.features import VM_LAUNCHER
from agent_hub.http.context import Context, HubContext
from agent_hub.http.routing import HubRouter
from agent_hub.workgroups.routes import path_id

from . import orders, reports
from .models import ReportRequest, ResultRequest

router = HubRouter()


async def _work[T](context: HubContext, device: UUID, work: Callable[[Any], T], *, read: bool = False) -> T:
    """`work(connection)` in one transaction of a worker thread, after the check that `device` is a platform device."""

    def run() -> T:
        with context.pool.connection() as connection, connection.transaction():
            if read:
                connection.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
            if not orders.platform_device(connection, device):
                raise HubError("forbidden")
            return work(connection)

    return await asyncio.to_thread(run)


@router.get(
    "/v1/device/launcher/orders",
    auth="device",
    right="device",
    read_resource="device.launcher_orders",
    feature=VM_LAUNCHER,
)
async def get_orders(context: Context, principal: ActiveDevice) -> dict[str, Any]:
    """The device's queued orders, oldest first, each signed by the hub (`orders.wire`)."""
    device, now, signer = device_id(principal), context.clock(), context.signer
    found = await _work(context, device, lambda connection: orders.open_orders(connection, device, now), read=True)
    return {"orders": [orders.wire(order, signer) for order in found], "report_s": orders.REPORT_S}


@router.post("/v1/device/launcher/orders/{id}/result", auth="device", right="device", feature=VM_LAUNCHER)
async def post_result(context: Context, principal: ActiveDevice, id: str, body: ResultRequest) -> dict[str, Any]:
    """The result of one order of the device (`orders.record_result`)."""
    order_id, device, now = path_id(id), device_id(principal), context.clock()
    return await _work(
        context, device, lambda connection: orders.record_result(connection, device, order_id, body, now=now)
    )


@router.post("/v1/device/launcher/report", auth="device", right="device", feature=VM_LAUNCHER)
async def post_report(context: Context, principal: ActiveDevice, body: ReportRequest) -> dict[str, Any]:
    """The launcher's report (`reports.store`)."""
    device, now = device_id(principal), context.clock()
    return await _work(context, device, lambda connection: reports.store(connection, device, body, now=now))
