"""Routes of the images of the VMs (ADR-2020 D-2020-8, package ML-05; 03-api.md sections 6.1 and 4.16; the rules live
in `agent_hub.images.store`; feature `central_images`).

| Route | Right | Module |
|---|---|---|
| `GET /v1/device/images` | `device`, a platform device | `store.device_view` |
| `POST /v1/device/image-builds/{id}/report` | `device`: the build's device or executor, else `404` | `store.report` |
| `POST /v1/platform/image-builds` | `root` | `store.order` |
| `GET /v1/platform/images` | `root` | `store.listing` |

A device - today's runner during the transition; the launcher of ML-04 takes the address from its signed start order
instead - reads the images it may fetch with their address and SHA-256 (an address only while the image's executor
serves images, `store.serving`), the retired ones it deletes, the builds placed on it and the builds whose image it
keeps; it
fetches an image from the address with a request it signs and checks the SHA-256 before it uses it (D-2020-8). No route
carries an image: it passes between the build device, the executor and the fetching device over the executor's archive
channel (ADR-538 section 4b point 3), never through the hub, and the hub keeps no image content.

**Timing (ADR-1191).** Each request is one short transaction in a worker thread: a handful of index probes with fixed
bounds (`store.DEVICE_BUILDS`, `store.KEPT`, `store.RETIRED_LISTED`, `store.LIST_LIMIT`, `store.EXECUTORS_MAX`); the
executors that keep images come from the job's record (`hub.vm_image_executor`), so no request verifies a certificate
or reads the platform log (`store.serving`). A report locks only its own build's row; a `stored` report takes its
kind's and its digest's publication locks only when they are free and is answered `503 unavailable` with
`Retry-After` while another transaction holds one (`store.PUBLISH_LOCK`, `store.DIGEST_LOCK`); an order claims the
waiting builds it supersedes without waiting and is answered the same while a report or a pass holds one. No route
waits for a lock. Neither `POST` route
waits for the global audit lock: their write log's first row of a key is appended at once while the lock is free, else
stored to wait for its place (`agent_hub.audit.readwait.IMAGE_ROUTES`).

**Audit.** A build's order and every change of its state are kept in `hub.vm_image_build` and its history
(`hub.row_history`, the trigger `vm_image_build_history` of migration `20261223114500_vm_images`), a published image in
`hub.vm_image`; the two `POST` routes write the generic `request.write` (`agent_hub.audit.generic_routes`).

While the feature is off no route exists (`agent_hub.http.routing`).
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from typing import Annotated, Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, StrictInt, StrictStr, model_validator

from agent_hub.central.buildrule import MAX_BYTES_RANGE, TIMEOUT_RANGE
from agent_hub.centralbuilds.loop import MAX_PLACEMENTS
from agent_hub.db.pool import transaction
from agent_hub.device.keys import ActiveDevice, device_id
from agent_hub.errors import HubError
from agent_hub.features import CENTRAL_IMAGES
from agent_hub.http.context import Context, HubContext
from agent_hub.http.routing import HubRouter
from agent_hub.launcher.models import Sha256, Uuid7
from agent_hub.launcher.orders import platform_device
from agent_hub.workgroups.routes import path_id

from . import store

router = HubRouter()

COMMIT_PATTERN = r"^[0-9a-f]{40}$"
"""A commit of this repository: the hub's code has no shared type of it yet (the IDs and digests are the launcher's,
`Uuid7` and `Sha256` of `agent_hub.launcher.models`)."""


class Closed(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


EVENT_FIELDS: dict[str, frozenset[str]] = {
    "started": frozenset(),
    "built": frozenset({"sha256", "size_bytes"}),
    "stored": frozenset({"sha256", "size_bytes"}),
    "failed": frozenset({"reason"}),
    "refused": frozenset({"reason"}),
}
"""The fields of each event beside `event` and `placements` (`api/device-image-builds-report.request.json`, one closed
variant per event): exactly these, none null."""
EVENT_REASONS: dict[str, tuple[str, ...]] = {"failed": store.DEVICE_REASONS, "refused": store.EXECUTOR_REASONS}


class ReportRequest(Closed):
    """Body of `POST /v1/device/image-builds/{id}/report` (`api/device-image-builds-report.request.json`): the closed
    variant of its event (`EVENT_FIELDS`) - a field of another event, a missing field and an explicit null are
    refused - with the attempt it reports on (`placements`, `store.Report`)."""

    event: Literal["started", "built", "failed", "stored", "refused"]
    placements: Annotated[StrictInt, Field(ge=1, le=MAX_PLACEMENTS)]
    reason: Literal["exit", "timeout", "oversized", "refused", "image_mismatch", "image_incomplete"] | None = None
    sha256: Sha256 | None = None
    size_bytes: Annotated[StrictInt, Field(ge=1, le=MAX_BYTES_RANGE[1])] | None = None

    @model_validator(mode="after")
    def _closed_variant(self) -> ReportRequest:
        named = self.model_fields_set - {"event", "placements"}
        if named != EVENT_FIELDS[self.event] or any(getattr(self, name) is None for name in named):
            raise ValueError("a report carries exactly the fields of its event, none null")
        if self.event in EVENT_REASONS and self.reason not in EVENT_REASONS[self.event]:
            raise ValueError("the reason is one of its event's reasons")
        return self

    def found(self) -> store.Report:
        return store.Report(self.event, self.placements, self.reason, self.sha256, self.size_bytes)


class OrderRequest(Closed):
    """Body of `POST /v1/platform/image-builds` (`api/platform-image-builds.request.json`)."""

    kind: Literal["golden", "work"]
    source_commit: Annotated[StrictStr, Field(pattern=COMMIT_PATTERN)]
    task_id: Uuid7
    cpus: Annotated[StrictInt, Field(ge=1, le=64)] | None = None
    timeout_seconds: Annotated[StrictInt, Field(ge=TIMEOUT_RANGE[0], le=TIMEOUT_RANGE[1])] | None = None
    max_bytes: Annotated[StrictInt, Field(ge=MAX_BYTES_RANGE[0], le=MAX_BYTES_RANGE[1])] | None = None

    @model_validator(mode="after")
    def _absent_not_null(self) -> OrderRequest:
        """`cpus`, `timeout_seconds` and `max_bytes` are left out or integers (the contract): an explicit null is
        refused, as an absent one takes its default."""
        if any(getattr(self, name) is None for name in self.model_fields_set):
            raise ValueError("an optional field of an order is left out, never null")
        return self


async def _run[T](context: HubContext, work: Callable[[Any], T], *, device: UUID | None = None) -> T:
    """`work(connection)` in one transaction of a worker thread; with `device`, after the check that it is a platform
    device (`403 forbidden` for an organization's own device: the images serve the runner devices of the platform)."""

    def run() -> T:
        with transaction(context.pool) as connection:
            if device is not None and not platform_device(connection, device):
                raise HubError("forbidden")
            return work(connection)

    return await asyncio.to_thread(run)


@router.get("/v1/device/images", auth="device", right="device", read_resource="device.images", feature=CENTRAL_IMAGES)
async def get_device_images(context: Context, principal: ActiveDevice) -> dict[str, Any]:
    """The images a device may fetch, the retired ones it deletes and its part of the builds (`store.device_view`)."""
    device, now, config = device_id(principal), context.clock(), context.config
    return await _run(
        context,
        lambda connection: store.device_view(
            connection,
            device,
            now=now,
            online_seconds=config.device_online_seconds,
        ),
        device=device,
    )


@router.post("/v1/device/image-builds/{id}/report", auth="device", right="device", feature=CENTRAL_IMAGES)
async def post_report(context: Context, principal: ActiveDevice, id: str, body: ReportRequest) -> dict[str, Any]:
    """The report of a build's device or executor (`store.report`)."""
    build, device, now, config = path_id(id), device_id(principal), context.clock(), context.config
    return await _run(
        context,
        lambda connection: store.report(
            connection,
            device,
            build,
            body.found(),
            now=now,
            online_seconds=config.device_online_seconds,
            clock=context.clock,
        ),
        device=device,
    )


@router.post("/v1/platform/image-builds", auth="root", right="root", feature=CENTRAL_IMAGES)
async def post_image_build(context: Context, body: OrderRequest) -> dict[str, Any]:
    """The operator's order of the build of an image (`store.order`)."""
    now = context.clock()
    return await _run(
        context,
        lambda connection: store.order(
            connection,
            kind=body.kind,
            source_commit=body.source_commit,
            task_id=UUID(body.task_id),
            cpus=body.cpus,
            timeout_seconds=body.timeout_seconds,
            max_bytes=body.max_bytes,
            now=now,
        ),
    )


@router.get("/v1/platform/images", auth="root", right="root", read_resource="platform.images", feature=CENTRAL_IMAGES)
async def get_platform_images(context: Context) -> dict[str, Any]:
    """The newest builds and images for the operator (`store.listing`)."""
    now, config = context.clock(), context.config
    return await _run(
        context,
        lambda connection: store.listing(connection, now=now, online_seconds=config.device_online_seconds),
    )
