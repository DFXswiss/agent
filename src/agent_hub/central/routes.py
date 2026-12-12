"""Routes of the central certificate (03-api.md section 4.16a, ADR-538 section 1; the rules live in
`agent_hub.central.store`).

- `GET /v1/platform/central` (`root`, read `platform.central`): every stored central certificate and the devices
  whose certificate is valid now;
- `POST /v1/platform/central` (`root`, audit `platform_central.put`): a root-signed central certificate of a platform
  device;
- `POST /v1/device/relay-grants` (`device:session`): the session grants a central executor issued for the central
  model relay (ADR-538 section 3a, `agent_hub.central.relay`);
- `POST|GET /v1/platform/central-secrets` (`root`) and `GET /v1/device/central-secrets` (a central executor): the
  operator's secrets sealed to the central executors (ADR-538 section 5, `agent_hub.central.secrets`).

After a stored certificate every active platform device gets the hint `reconcile`, so it reads the flag of its desired
state (`central`) without waiting for the next reconcile.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from typing import Annotated, Any
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, StrictInt, StrictStr

from agent_hub.central import relay, secrets, store
from agent_hub.db.pool import transaction
from agent_hub.device.keys import ActiveDevice, device_id
from agent_hub.http.context import Context, HubContext
from agent_hub.http.routing import HubRouter
from agent_hub.platformkey.store import platform_devices
from agent_hub.stream.publish import hint

router = HubRouter()

UUID_PATTERN = r"^[0-9a-f]{8}-[0-9a-f]{4}-7[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$"
SIG_PATTERN = r"^[A-Za-z0-9_-]{85}[AQgw]$"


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


KEY_PATTERN = r"^[A-Za-z0-9_-]{43}$"
SEALED_PATTERN = r"^[A-Za-z0-9_-]{64,4096}$"


class GrantItem(Closed):
    session_id: Annotated[StrictStr, Field(pattern=UUID_PATTERN)]
    grant_id: Annotated[StrictStr, Field(pattern=UUID_PATTERN)]
    boot_key: Annotated[StrictStr, Field(pattern=KEY_PATTERN)]
    sealed: Annotated[StrictStr, Field(pattern=SEALED_PATTERN)]


class GrantsRequest(Closed):
    items: Annotated[list[GrantItem], Field(min_length=1, max_length=500)]


@router.post("/v1/device/relay-grants", auth="device", right="device:session")
async def post_relay_grants(context: Context, principal: ActiveDevice, body: GrantsRequest) -> dict[str, Any]:
    """The grants a central executor issued (ADR-538 section 3a, `agent_hub.central.relay.store_grants`); each runner
    whose session got one is told to read its desired state (`reconcile`)."""
    now, root, executor = context.clock(), context.config.platform_root_key, device_id(principal)
    items = [item.model_dump() for item in body.items]

    def work(connection: Any) -> tuple[dict[str, Any], list[UUID]]:
        answer = relay.store_grants(connection, executor, root, items, now)
        stored = set(answer["stored"])
        sessions = [item["session_id"] for item in items if item["grant_id"] in stored]
        rows = connection.execute(
            "SELECT DISTINCT device_id FROM hub.session WHERE id = ANY(%s::uuid[]) AND device_id IS NOT NULL",
            (sessions,),
        ).fetchall()
        return answer, sorted(row[0] for row in rows)

    answer, devices = await _run(context, work)
    for device in devices:
        hint(device, "reconcile")
    return answer


SECRET_SIG_PATTERN = r"^[A-Za-z0-9_-]{85}[AQgw]$"
TIME_PATTERN = r"^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}\.[0-9]{3}Z$"


class SecretItem(Closed):
    id: Annotated[StrictStr, Field(pattern=UUID_PATTERN)]
    version: Annotated[StrictInt, Field(ge=1, le=2**31 - 1)]
    kind: Annotated[StrictStr, Field(pattern=r"^(platform_model_key|platform_management_key|operator_subscription)$")]
    name: Annotated[StrictStr, Field(pattern=r"^[A-Za-z0-9._-]{1,64}$")]
    created_at: Annotated[StrictStr, Field(pattern=TIME_PATTERN)]
    device: Annotated[StrictStr, Field(pattern=UUID_PATTERN)]
    sealed: Annotated[StrictStr, Field(pattern=r"^[A-Za-z0-9_-]{64,8192}$")]
    sig: Annotated[StrictStr, Field(pattern=SECRET_SIG_PATTERN)]


class SecretsRequest(Closed):
    items: Annotated[list[SecretItem], Field(min_length=1, max_length=100)]


@router.post("/v1/platform/central-secrets", auth="root", right="root")
async def post_secrets(context: Context, body: SecretsRequest) -> dict[str, Any]:
    """The operator's secrets sealed to the central executors (ADR-538 section 5, `agent_hub.central.secrets`); each
    central executor that got one is told to read them (`reconcile`)."""
    now, root = context.clock(), context.config.platform_root_key
    items = [item.model_dump() for item in body.items]
    answer = await _run(context, lambda connection: secrets.store_items(connection, root, items, now))
    for device in sorted({entry["device"] for entry in answer["results"] if entry["result"] == secrets.STORED}):
        hint(UUID(device), "reconcile")
    return answer


@router.get("/v1/platform/central-secrets", auth="root", right="root", read_resource="platform.central_secrets")
async def get_secrets(context: Context) -> dict[str, Any]:
    return await _run(context, secrets.listing)


@router.get("/v1/device/central-secrets", auth="device", right="device:session", read_resource="device.central_secrets")
async def get_device_secrets(context: Context, principal: ActiveDevice) -> dict[str, Any]:
    root, device = context.config.platform_root_key, device_id(principal)
    return await _run(context, lambda connection: secrets.for_device(connection, device, root))
