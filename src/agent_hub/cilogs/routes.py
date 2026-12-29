"""Routes of the pages of CI logs (package docstring; 03-api.md sections 4.5 and 6.1):

- `GET /v1/workgroups/{wg}/ci-logs/{job}?offset=<n>` (`wg:read`): one page of the log of a check's job (`j-<12 hex>`)
  from a byte offset, 0 without one. The first request answers `asked` at once and tells the devices; the reader asks
  again until `ready`, `not_kept` or `no_answer`. No request waits for a device (ADR-1191).
- `GET /v1/device/workgroups/{wg}/ci-logs/{job}?offset=<n>` (`device:wg`): the same for the device of a session.
- `POST /v1/device/ci-logs` (`device:wg`): a device's answer to a page it was asked for.
"""

from __future__ import annotations

import asyncio
import re
from typing import Annotated, Any, cast
from uuid import UUID

from fastapi import Query
from pydantic import BaseModel, ConfigDict, Field, StrictStr

from agent_hub.audit import recorder
from agent_hub.device.access import device_view_read
from agent_hub.device.keys import ActiveDevice, device_id
from agent_hub.errors import HubError
from agent_hub.http.context import Context, CurrentPrincipal, HubContext
from agent_hub.http.routing import HubRouter
from agent_hub.orgs import rights
from agent_hub.stream.publish import hint
from agent_hub.workgroups.routes import path_id

from . import store
from .relay import Key

router = HubRouter()
JOB_RE = re.compile(r"j-[0-9a-f]{12}")
OFFSET_RE = re.compile(r"0|[1-9][0-9]{0,12}")
UUID_PATTERN = r"^[0-9a-f]{8}-[0-9a-f]{4}-7[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$"
MAX_BODY = 360 * 1024
"""The 256 KiB of a sealed body (`crypto.event.MAX_CT_BYTES`) as base64url with the header."""


class Answer(BaseModel):
    """`sealed` null: this device keeps no log of the job."""

    model_config = ConfigDict(extra="forbid", strict=True)

    id: Annotated[StrictStr, Field(pattern=UUID_PATTERN)]
    sealed: dict[str, Any] | None


def _key(wg: str, job: str, offset: str | None) -> Key:
    if JOB_RE.fullmatch(job) is None:
        raise HubError("not_found")
    if offset is not None and (OFFSET_RE.fullmatch(offset) is None or int(offset) > store.OFFSET_MAX):
        raise HubError("request_invalid", detail={"pointers": ["/offset"]})
    return path_id(wg), job, int(offset or 0)


def _page(context: HubContext, org: UUID | None, key: Key, connection: Any) -> tuple[dict[str, Any], list[UUID]]:
    if org is None:
        raise HubError("not_found")
    online = context.config.device_online_seconds
    return store.page(connection, org, key, now=context.clock(), online_seconds=online)


def _told(found: tuple[dict[str, Any], list[UUID]]) -> dict[str, Any]:
    answer, devices = found
    for device in devices:
        hint(device, "reconcile")
    return answer


@router.get("/v1/workgroups/{wg}/ci-logs/{job}", auth="browser", right="wg:read", read_resource="workgroup.ci_log")
async def get_ci_log(
    context: Context, principal: CurrentPrincipal, wg: str, job: str, offset: Annotated[str | None, Query()] = None
) -> dict[str, Any]:
    key, user = _key(wg, job, offset), cast(UUID, principal.principal_id)

    def run() -> tuple[dict[str, Any], list[UUID]]:
        with context.pool.connection() as connection:
            rights.require(connection, user, rights.WG_READ, wg_id=key[0])
            return _page(context, rights.wg_org(connection, key[0]), key, connection)

    return _told(await asyncio.to_thread(run))


@router.get("/v1/device/workgroups/{wg}/ci-logs/{job}", auth="device", right="device:wg", read_resource="device.ci_log")
async def get_device_ci_log(
    context: Context, principal: ActiveDevice, wg: str, job: str, offset: Annotated[str | None, Query()] = None
) -> dict[str, Any]:
    key, device = _key(wg, job, offset), device_id(principal)

    def run() -> tuple[dict[str, Any], list[UUID]]:
        with context.pool.connection() as connection:
            if not device_view_read(connection, device, context.config.platform_root_key).reads_wg(key[0]):
                raise HubError("not_found")
            return _page(context, rights.wg_org(connection, key[0]), key, connection)

    return _told(await asyncio.to_thread(run))


@router.post("/v1/device/ci-logs", auth="device", right="device:wg", max_body=MAX_BODY)
async def post_device_ci_log(context: Context, principal: ActiveDevice, body: Answer) -> dict[str, Any]:
    device = device_id(principal)
    recorder.unchanged()  # the page passes through the hub's memory: nothing is stored, the reader's request is audited

    def run() -> dict[str, Any]:
        with context.pool.connection() as connection:
            view = device_view_read(connection, device, context.config.platform_root_key)
        return store.answer(view, device, UUID(body.id), body.sealed, context.clock())

    return await asyncio.to_thread(run)
