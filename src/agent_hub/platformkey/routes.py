"""Routes of the platform key (03-api.md section 4.16, ADR-470; the rules live in `agent_hub.platformkey.store`).

- `GET /v1/platform/key` (`root`, read `platform.key`): the certificates and which device holds which epoch;
- `POST /v1/platform/key` (`root`, audit `platform_key.put`): a new certificate and/or root-signed wraps for platform
  devices;
- `GET /v1/device/platform-key` (`device`, platform devices only, read `device.platform_key`): the certificates, the
  device's own wraps, the platform devices without the newest epoch and one page of the users' credential keys sealed
  for the platform key (`?after=<user>:<cred epoch>:<platform epoch>`);
- `POST /v1/device/platform-key/wraps` (`device`, platform devices only, audit `platform_key.wraps`): wraps of an epoch
  for other platform devices and users' credential keys sealed for the platform key.

After a commit that stored wraps the recipients get the hint `wraps` (a key wrap: its device; a credential key: every
other platform device), so they fetch them without waiting for the next reconcile.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from typing import Annotated, Any
from uuid import UUID

from fastapi import Query
from pydantic import BaseModel, ConfigDict, Field, StrictInt, StrictStr

from agent_hub.db.pool import transaction
from agent_hub.device.keys import ActiveDevice, device_id
from agent_hub.features import ORG_SUBSCRIPTIONS
from agent_hub.http.context import Context, HubContext
from agent_hub.http.routing import EVENT_BATCH_BYTES, HubRouter
from agent_hub.platformkey import store
from agent_hub.stream.publish import Audience, publish

router = HubRouter()

UUID_PATTERN = r"^[0-9a-f]{8}-[0-9a-f]{4}-7[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$"
WRAP_PATTERN = r"^[A-Za-z0-9_-]{64,128}$"
SIG_PATTERN = r"^[A-Za-z0-9_-]{85}[AQgw]$"
KEY_PATTERN = r"^[A-Za-z0-9_-]{42}[AEIMQUYcgkosw048]$"
AFTER_PATTERN = r"^[0-9a-f]{8}-[0-9a-f]{4}-7[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}:[1-9][0-9]{0,9}:[1-9][0-9]{0,9}$"
MAX_WRAPS = 1000
Epoch = Annotated[StrictInt, Field(ge=1, le=2**31 - 1)]
WrapText = Annotated[StrictStr, Field(pattern=WRAP_PATTERN)]
Sig = Annotated[StrictStr, Field(pattern=SIG_PATTERN)]
Id = Annotated[StrictStr, Field(pattern=UUID_PATTERN)]


class Closed(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class CertBody(Closed):
    epoch: Epoch
    kem: Annotated[StrictStr, Field(pattern=KEY_PATTERN)]
    seq: Annotated[StrictInt, Field(ge=0, le=2**53 - 1)]
    v: Annotated[StrictInt, Field(ge=1, le=1)]


class Certificate(Closed):
    cert: CertBody
    sig: Sig


class KeyWrap(Closed):
    epoch: Epoch
    device_id: Id
    wrap: WrapText
    sig: Sig


class CredWrap(Closed):
    user_id: Id
    cred_epoch: Epoch
    platform_epoch: Epoch
    wrap: WrapText
    sig: Sig


class RootRequest(Closed):
    certificate: Certificate | None = None
    wraps: list[KeyWrap] = Field(default_factory=list, max_length=MAX_WRAPS)


class DeviceRequest(Closed):
    key_wraps: list[KeyWrap] = Field(default_factory=list, max_length=MAX_WRAPS)
    cred_wraps: list[CredWrap] = Field(default_factory=list, max_length=MAX_WRAPS)


async def _run[T](context: HubContext, work: Callable[[Any], T]) -> T:
    def run() -> T:
        with transaction(context.pool) as connection:
            return work(connection)

    return await asyncio.to_thread(run)


def _hint(devices: set[str]) -> None:
    for device in sorted(devices):
        publish(Audience(kind="device", id=UUID(device)), "wraps", {})


@router.get("/v1/platform/key", auth="root", right="root", read_resource="platform.key")
async def get_root(context: Context) -> dict[str, Any]:
    return await _run(context, store.root_view)


@router.post("/v1/platform/key", auth="root", right="root", max_body=EVENT_BATCH_BYTES)
async def post_root(context: Context, body: RootRequest) -> dict[str, Any]:
    now, root = context.clock(), context.config.platform_root_key
    certificate = None if body.certificate is None else body.certificate.model_dump()
    wraps = [item.model_dump() for item in body.wraps]
    answer = await _run(
        context, lambda connection: store.put_root(connection, root=root, certificate=certificate, wraps=wraps, now=now)
    )
    if answer["stored"]:
        _hint({item["device_id"] for item in wraps})
    return answer


@router.get("/v1/device/platform-key", auth="device", right="device", read_resource="device.platform_key")
async def get_device(
    context: Context, principal: ActiveDevice, after: Annotated[str | None, Query(pattern=AFTER_PATTERN)] = None
) -> dict[str, Any]:
    device, root = device_id(principal), context.config.platform_root_key
    return await _run(context, lambda connection: store.device_view(connection, device, after, root))


@router.post("/v1/device/platform-key/wraps", auth="device", right="device", max_body=EVENT_BATCH_BYTES)
async def post_device(context: Context, principal: ActiveDevice, body: DeviceRequest) -> dict[str, Any]:
    device, now, root = device_id(principal), context.clock(), context.config.platform_root_key
    keys = [item.model_dump() for item in body.key_wraps]
    creds = [item.model_dump() for item in body.cred_wraps]
    orgs = context.config.features.enabled(ORG_SUBSCRIPTIONS)

    def work(connection: Any) -> tuple[dict[str, int], set[str]]:
        answer = store.put_device(
            connection, device=device, key_wraps=keys, cred_wraps=creds, now=now, root_key=root, orgs=orgs
        )
        others = {str(found) for found in store.platform_devices(connection) if found != device}
        return answer, others

    answer, others = await _run(context, work)
    if answer["stored"]:
        _hint({item["device_id"] for item in keys} | (others if creds else set()))
    return answer
