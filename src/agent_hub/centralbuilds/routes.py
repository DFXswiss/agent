"""The reports of the central image builds (ADR-538 section 4c points 2, 3 and 5; 03-api.md section 6.1):

- `POST /v1/device/central-builds/steps` (the build's central executor): `{build_id, step, outcome, reason?}` - the end
  of a step it was ordered (`judge`: `build`, `unchanged`, `retagged`; `fetch`: `fetched`; `publish`: `received`,
  `published`, `failed`; every step: `head_moved`, `unreachable`, `error` with its reason).
- `POST /v1/device/central-builds/reports` (the runner device the build is placed on): `{build_id, outcome, reason?,
  size?, sha256?, placement?}` - `started`, `built` with the size and SHA-256 of the image archive, or `failed` with its
  reason (`exit`, `timeout`, `oversized`, `error`), or `failed` with `refused` and the placement (the device refused
  the VM before it existed: the hub places it on another device, ADR-1774 section 1.4).

Both answer `{state}`, the build's state after the report (`agent_hub.centralbuilds.store`), `404 not_found` for a
build that is not the caller's; the build's executor and device are told to read their desired state (`reconcile`) -
except after `unreachable`, whose step the job orders again at its next poll. The step `publish` of an external rule
reports `published` with `digest` and `tag`: the signed manifest digest and the immutable revision tag it wrote.

The newest image every external rule published, with its digest and revision tag, is listed with the build rules
(`GET /v1/platform/build-rules`, field `published`, `store.published`).

Both routes exist only while the switch `central_builds` is on (`agent_hub.features.CENTRAL_BUILDS`), else `404`: the
hub then orders nothing, so no report changes a build.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from typing import Annotated, Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, StrictInt, StrictStr, model_validator

from agent_hub.centralbuilds import loop, store
from agent_hub.db.pool import transaction
from agent_hub.device.keys import ActiveDevice, device_id
from agent_hub.features import CENTRAL_BUILDS
from agent_hub.http.context import Context, HubContext
from agent_hub.http.routing import HubRouter
from agent_hub.stream.publish import hint

router = HubRouter()

UUID_PATTERN = r"^[0-9a-f]{8}-[0-9a-f]{4}-7[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$"
REASON_PATTERN = r"^[a-z][a-z0-9_]{0,63}$"
MAX_BYTES = 64 * 1024**3
"""The largest image archive a rule allows (`max_bytes`, 04-crypto.md section 4.15i)."""


class Closed(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class StepReport(Closed):
    """`digest` and `tag` only with `published` of an external rule, both or neither (`loop.on_step`)."""

    build_id: Annotated[StrictStr, Field(pattern=UUID_PATTERN)]
    step: Literal["judge", "fetch", "publish"]
    digest: Annotated[StrictStr, Field(pattern=r"^sha256:[0-9a-f]{64}$")] | None = None
    tag: Annotated[StrictStr, Field(pattern=r"^[A-Za-z0-9_][A-Za-z0-9_.-]{0,127}$")] | None = None
    outcome: Literal[
        "build",
        "unchanged",
        "retagged",
        "fetched",
        "received",
        "published",
        "failed",
        "head_moved",
        "unreachable",
        "error",
    ]
    reason: Annotated[StrictStr, Field(pattern=REASON_PATTERN)] | None = None


class DeviceReport(Closed):
    """`placement` comes with `refused` and only with it: the placement the device was ordered when it refused the VM
    before it existed (`loop.on_refused`, ADR-1774 section 1.4)."""

    build_id: Annotated[StrictStr, Field(pattern=UUID_PATTERN)]
    outcome: Literal["started", "built", "failed"]
    reason: Literal["exit", "timeout", "oversized", "error", "refused"] | None = None
    size: Annotated[StrictInt, Field(ge=0, le=MAX_BYTES)] | None = None
    sha256: Annotated[StrictStr, Field(pattern=r"^[0-9a-f]{64}$")] | None = None
    placement: Annotated[StrictInt, Field(ge=1, le=loop.MAX_PLACEMENTS)] | None = None

    @model_validator(mode="after")
    def _fits(self) -> DeviceReport:
        built = self.size is not None and self.sha256 is not None
        if (self.outcome == "built") != built or (self.outcome == "failed") != (self.reason is not None):
            raise ValueError("outcome")
        if (self.reason == loop.REFUSED) != (self.placement is not None):
            raise ValueError("placement")
        return self


async def _run(
    context: HubContext, work: Callable[[Any, list[loop.Build]], dict[str, Any]], *, tell: bool = True
) -> dict[str, Any]:
    """One transaction per report with its one commit; the report hands back the build's newest row (`seen`), so no
    statement reads it again (E-87, V18 of the hub call inventory)."""

    def run() -> tuple[dict[str, Any], list[loop.Build]]:
        seen: list[loop.Build] = []
        with transaction(context.pool) as connection:
            return work(connection, seen), seen

    answer, seen = await asyncio.to_thread(run)
    for who in () if not seen or not tell else (seen[0].executor, seen[0].device):
        if who is not None:
            hint(UUID(who), "reconcile")
    return answer


@router.post("/v1/device/central-builds/steps", auth="device", right="device:session", feature=CENTRAL_BUILDS)
async def post_step(context: Context, principal: ActiveDevice, body: StepReport) -> dict[str, Any]:
    """The executor's report of a step (module docstring)."""
    now, executor = context.clock(), device_id(principal)
    return await _run(
        context,
        lambda connection, seen: store.step_report(
            connection,
            executor,
            body.build_id,
            step=body.step,
            outcome=body.outcome,
            reason=body.reason,
            now=now,
            digest=body.digest,
            tag=body.tag,
            seen=seen,
        ),
        tell=body.outcome != "unreachable",  # the step is ordered again at the job's next poll, not at once
    )


@router.post("/v1/device/central-builds/reports", auth="device", right="device:session", feature=CENTRAL_BUILDS)
async def post_report(context: Context, principal: ActiveDevice, body: DeviceReport) -> dict[str, Any]:
    """The device's report of a build (module docstring)."""
    now, device = context.clock(), device_id(principal)
    return await _run(
        context,
        lambda connection, seen: store.device_report(
            connection, device, body.build_id, body.model_dump(), now, seen=seen
        ),
    )
