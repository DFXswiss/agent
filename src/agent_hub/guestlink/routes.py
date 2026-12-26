"""Routes of the guest's own link to the hub (ML-06, first part; ADR-2020 D-2020-7 and D-2020-9; 03-api.md section
6.1; feature `guest_hub_link`).

| Route | Auth, right | Module |
|---|---|---|
| `POST /v1/device/guest-links` | device, `device` | `store.issue` |
| `GET /v1/device/guest-links` (query `kind`: `work`, `session`) | device, `device` | `store.states` |
| `POST /v1/device/guest-links/end` | device, `device` | `store.end` |
| `POST /v1/guest/enroll` | anon (rate class `guest`), the single-use code | `store.enroll` |
| `POST /v1/guest/health` | anon (rate class `guest`), the guest's own signature | `store.health` |

The three device routes are signed with the device key like every device route; only an active platform device may
call them (`403 forbidden` for an organization's own device, as the launcher's routes: open decision O-2020-4 of
ADR-2020). The two guest routes carry no signature of the gate: a guest has no key the hub's resolvers know before it
enrolls, and its key is no key of a device or a person (A25 point 2), so the route checks the code or the guest's own
signature over the body itself (`store`). They take the rate class `guest`, which the reports of the work VMs of many
devices behind few egress addresses need (`agent_hub.http.limits`).

Each request is one short transaction in a worker thread. No route waits for anything and none for the global audit
lock: they write no audit row of their own (`agent_hub.audit.generic_routes`), and the write log's first rows of the
four `POST` routes are appended at once while the lock is free, else stored in `hub.audit_read_wait`
(`agent_hub.audit.readwait.GUEST_LINK_ROUTES`); the read's first row of `GET` takes the read log's way.

While the feature is off no route exists (`agent_hub.http.routing`).
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from typing import Annotated, Any
from uuid import UUID

from fastapi import Query

from agent_hub.device.keys import ActiveDevice, device_id
from agent_hub.errors import HubError
from agent_hub.features import GUEST_HUB_LINK
from agent_hub.http.context import Context, HubContext
from agent_hub.http.routing import HubRouter
from agent_hub.launcher.orders import platform_device

from . import store
from .models import EndRequest, EnrollRequest, HealthRequest, LinkRequest, VmKind

router = HubRouter()


async def _work[T](context: HubContext, work: Callable[[Any], T], *, device: UUID | None = None) -> T:
    """`work(connection)` in one transaction of a worker thread; for a device route after the check that `device` is a
    platform device."""

    def run() -> T:
        with context.pool.connection() as connection, connection.transaction():
            if device is not None and not platform_device(connection, device):
                raise HubError("forbidden")
            return work(connection)

    return await asyncio.to_thread(run)


@router.post("/v1/device/guest-links", auth="device", right="device", feature=GUEST_HUB_LINK)
async def post_link(context: Context, principal: ActiveDevice, body: LinkRequest) -> dict[str, Any]:
    """A new link of a work VM the device started, with its single-use code (`store.issue`)."""
    device, clock, hub = device_id(principal), context.clock, context.config.public.origin
    return await _work(
        context, lambda connection: store.issue(connection, device, body, clock=clock, hub=hub), device=device
    )


@router.get(
    "/v1/device/guest-links",
    auth="device",
    right="device",
    read_resource="device.guest_links",
    feature=GUEST_HUB_LINK,
)
async def get_links(
    context: Context, principal: ActiveDevice, kind: Annotated[VmKind, Query()] = "work"
) -> dict[str, Any]:
    """The state of the device's recent links of `kind`, one per VM (`store.states`); `work` unless the device asks
    for its session VMs (ML-06, second part)."""
    device, now = device_id(principal), context.clock()
    return await _work(
        context, lambda connection: store.states(connection, device, now=now, kind=kind), device=device
    )


@router.post("/v1/device/guest-links/end", auth="device", right="device", feature=GUEST_HUB_LINK)
async def post_end(context: Context, principal: ActiveDevice, body: EndRequest) -> dict[str, Any]:
    """The device deleted a work VM: its live links end with it (`store.end`)."""
    device, clock = device_id(principal), context.clock
    return await _work(
        context, lambda connection: store.end(connection, device, body.vm_id, clock=clock), device=device
    )


@router.post("/v1/guest/enroll", auth="anon", right="anon", anon_limit="guest", feature=GUEST_HUB_LINK)
async def post_enroll(context: Context, body: EnrollRequest) -> dict[str, Any]:
    """The guest's one sign-in with its code and its own new key (`store.enroll`, which reads the hub's clock under the
    VM's link lock)."""
    return await _work(context, lambda connection: store.enroll(connection, body, clock=context.clock))


@router.post("/v1/guest/health", auth="anon", right="anon", anon_limit="guest", feature=GUEST_HUB_LINK)
async def post_health(context: Context, body: HealthRequest) -> dict[str, Any]:
    """The guest's signed health report (`store.health`)."""
    return await _work(context, lambda connection: store.health(connection, body, clock=context.clock))
