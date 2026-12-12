"""Routes of the central certificate (03-api.md section 4.16a, ADR-538 section 1; the rules live in
`agent_hub.central.store`) and of the renewals handed to a central executor (03-api.md section 4.16a, ADR-538 section
6, step P2; `agent_hub.central.renewals`).

- `GET /v1/platform/central` (`root`, read `platform.central`): every stored central certificate and the devices
  whose certificate is valid now;
- `POST /v1/platform/central` (`root`, audit `platform_central.put`): a root-signed central certificate of a platform
  device.

After a stored certificate every active platform device gets the hint `reconcile`, so it reads the flag of its desired
state (`central`) without waiting for the next reconcile.

- `POST /v1/device/renewal-handovers` (`device`): a platform device hands a pending renewal of a further subscription
  to the central executors, sealed to each one's device key; the executors named get the hint `reconcile`;
- `POST /v1/device/renewal-handovers/confirm` (`device`): the central executor a hand-over is addressed to confirms it;
  the handing device gets the hint `reconcile`.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from typing import Annotated, Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, StrictInt, StrictStr

from agent_hub.central import renewals, store
from agent_hub.db.pool import transaction
from agent_hub.device.keys import ActiveDevice, device_id
from agent_hub.http.context import Context, HubContext
from agent_hub.http.routing import EVENT_BATCH_BYTES, HubRouter
from agent_hub.platformkey.store import platform_devices
from agent_hub.stream.publish import hint

router = HubRouter()

UUID_PATTERN = r"^[0-9a-f]{8}-[0-9a-f]{4}-7[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$"
SIG_PATTERN = r"^[A-Za-z0-9_-]{85}[AQgw]$"
SEALED_PATTERN = r"^[A-Za-z0-9_-]+$"
SEALED_MIN, SEALED_MAX = 64, 262144
Id = Annotated[StrictStr, Field(pattern=UUID_PATTERN)]


class Closed(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class CertBody(Closed):
    device: Annotated[StrictStr, Field(pattern=UUID_PATTERN)]
    seq: Annotated[StrictInt, Field(ge=0, le=2**53 - 1)]
    v: Annotated[StrictInt, Field(ge=1, le=1)]


class Certificate(Closed):
    cert: CertBody
    sig: Annotated[StrictStr, Field(pattern=SIG_PATTERN)]


class RootRequest(Closed):
    certificate: Certificate


class HandoverItem(Closed):
    """One central executor's copy of a handed-over renewal (04-crypto.md section 4.15b)."""

    device: Id
    seq: Annotated[StrictInt, Field(ge=0, le=2**53 - 1)]
    sealed: Annotated[StrictStr, Field(pattern=SEALED_PATTERN, min_length=SEALED_MIN, max_length=SEALED_MAX)]
    sig: Annotated[StrictStr, Field(pattern=SIG_PATTERN)]


class HandoverRequest(Closed):
    """Body of `POST /v1/device/renewal-handovers`."""

    subscription_id: Id
    owner_id: Id
    base_version: Annotated[StrictInt, Field(ge=0, le=2**53 - 1)]
    items: Annotated[list[HandoverItem], Field(min_length=1, max_length=renewals.MAX_ITEMS)]


class ConfirmRequest(Closed):
    """Body of `POST /v1/device/renewal-handovers/confirm`."""

    handover_id: Id
    outcome: Literal["written", "gone", "superseded", "refused"]


async def _run[T](context: HubContext, work: Callable[[Any], T]) -> T:
    def run() -> T:
        with transaction(context.pool) as connection:
            return work(connection)

    return await asyncio.to_thread(run)


@router.get("/v1/platform/central", auth="root", right="root", read_resource="platform.central")
async def get_root(context: Context) -> dict[str, Any]:
    root = context.config.platform_root_key
    return await _run(context, lambda connection: store.root_view(connection, root))


@router.post("/v1/platform/central", auth="root", right="root")
async def post_root(context: Context, body: RootRequest) -> dict[str, Any]:
    now, root = context.clock(), context.config.platform_root_key
    certificate = body.certificate.model_dump()

    def work(connection: Any) -> tuple[dict[str, bool], list[UUID]]:
        answer = store.put_certificate(connection, root=root, certificate=certificate, now=now)
        return answer, sorted(platform_devices(connection))

    answer, devices = await _run(context, work)
    if answer["stored"]:
        for device in devices:
            hint(device, "reconcile")
    return answer


@router.post("/v1/device/renewal-handovers", auth="device", right="device", max_body=EVENT_BATCH_BYTES)
async def post_handover(context: Context, principal: ActiveDevice, body: HandoverRequest) -> dict[str, Any]:
    device, now, root = device_id(principal), context.clock(), context.config.platform_root_key
    items = [item.model_dump() for item in body.items]
    answer = await _run(
        context,
        lambda connection: renewals.hand_over(
            connection,
            device=device,
            root_key=root,
            subscription=UUID(body.subscription_id),
            owner=UUID(body.owner_id),
            base_version=body.base_version,
            items=items,
            now=now,
        ),
    )
    if answer["handed"] and not answer["confirmed"]:
        for item in items:
            hint(UUID(item["device"]), "reconcile")
    return answer


@router.post("/v1/device/renewal-handovers/confirm", auth="device", right="device")
async def post_confirm(context: Context, principal: ActiveDevice, body: ConfirmRequest) -> dict[str, Any]:
    executor, now, root = device_id(principal), context.clock(), context.config.platform_root_key
    sender = await _run(
        context,
        lambda connection: renewals.confirm(
            connection,
            executor=executor,
            root_key=root,
            handover=UUID(body.handover_id),
            outcome=body.outcome,
            now=now,
        ),
    )
    hint(sender, "reconcile")
    return {}
