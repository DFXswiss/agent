"""Routes of the monitoring area (03-api.md section 4.11): `GET /v1/monitoring/overview?org=` (`org:member`; with
`part=unassigned` one page of the entries assigned to no listed device or VM, `before`, `limit` and `sort`),
`GET /v1/monitoring/series` (the rights of the overview for the entity; `range=` or `from`/`to`/`step`, the derived
rate metrics, and the window of the answer) and `GET /v1/monitoring/job?id=` (the memory timeline of a job or test run,
the rights of its session's workgroup; JOB-TIMELINE). Semantics in `agent_hub.monitoring.read`.

While the feature `device_capacity_charts` is on, also `GET /v1/monitoring/capacity?org=&range=` and
`GET /v1/monitoring/runner-usage?org=&range=` (`org:member`; the device capacity charts, 08-monitoring.md section 6.3,
semantics in `agent_hub.monitoring.capacity`; the runner usage page by page with `before` and `limit`): a missing or
malformed `org` or `range` is `400 request_invalid` with its pointer, checked before the membership; an org the caller
is no member of is `404 not_found`. While the feature
`start_device_capacity` is on, also `GET /v1/monitoring/runner-hours?org=&range=` (`org:member`, the same checks; the
used device capacity per hour, semantics in `agent_hub.monitoring.runner_hours`).

Reads never reveal foreign objects: an unknown, malformed or invisible org, entity or job is `404 not_found`; a
malformed query parameter of the series or the job is `400 request_invalid` with its pointer. The read log
(`read.monitoring.overview`, `read.monitoring.series`, `read.monitoring.job`, `read.monitoring.capacity`,
`read.monitoring.runner_usage`, `read.monitoring.runner_hours`) is written by the pipeline.
"""

from __future__ import annotations

import asyncio
import functools
from typing import Any, cast
from uuid import UUID

from fastapi import Query
from fastapi.responses import JSONResponse

from agent_hub import features
from agent_hub.errors import HubError
from agent_hub.events import paging
from agent_hub.http.context import Context, CurrentPrincipal, HubContext
from agent_hub.http.routing import HubRouter
from agent_hub.monitoring import capacity, read, runner_hours
from agent_hub.workgroups.routes import path_id

router = HubRouter()

CURSOR_MAX = 256
"""The most characters of a cursor, the bound of the contract (`q_before`)."""


def _capacity(context: HubContext, user: UUID, org: str | None, range_id: str | None) -> dict[str, Any]:
    now = context.clock()
    org_id = capacity.parse_org(org)
    window = capacity.parse_window(range_id, now)
    with context.pool.connection() as connection:
        return capacity.capacity(connection, org_id, user, window)


def _limit(text: str | None) -> str | None:
    """The `limit` of a page with its length bounded first: a text longer than the largest limit is `400
    request_invalid` before `agent_hub.events.routes.parse_count` converts it, which fails on thousands of digits."""
    if text is not None and len(text) > len(str(paging.LIST_MAX)):
        raise HubError("request_invalid", detail={"pointers": ["/limit"]})
    return text


def _before(text: str | None) -> str | None:
    """The `before` of a page with its length bounded first: a text longer than `CURSOR_MAX` is `400 request_invalid`
    before anything decodes it; JSON nested thousands deep would end the decoder with a `RecursionError`."""
    if text is not None and len(text) > CURSOR_MAX:
        raise HubError("request_invalid", detail={"pointers": ["/before"]})
    return text


def _runner_usage(
    context: HubContext, user: UUID, org: str | None, range_id: str | None, *, before: str | None, limit: str | None
) -> dict[str, Any]:
    now = context.clock()
    org_id = capacity.parse_org(org)
    window = capacity.parse_window(range_id, now)
    page = capacity.parse_page(before, limit)
    with context.pool.connection() as connection:
        return capacity.runner_usage(connection, org_id, user, window, now, page=page)


def _overview(context: HubContext, user: UUID, org: UUID, part: read.Part | None) -> dict[str, Any]:
    with context.pool.connection() as connection:
        if part is not None and part.name == read.UNASSIGNED:
            return read.unassigned(connection, org, user, context.clock(), part)
        if part is not None and part.name == read.VM_PART:
            return read.of_vm(connection, org, user, context.clock(), part)
        if part is not None and part.name == read.SESSION_PART:
            return read.of_session(connection, org, user, context.clock(), part)
        online = context.config.device_online_seconds
        if part is not None:
            return read.of_device(connection, org, user, context.clock(), part, online_seconds=online)
        return read.overview(connection, org, user, context.clock(), online)


def _job(context: HubContext, user: UUID, params: dict[str, str | None]) -> dict[str, Any]:
    ident = read.parse_job(params)
    with context.pool.connection() as connection:
        return read.job_memory(connection, user, ident)


def _series(context: HubContext, user: UUID, params: dict[str, str | None]) -> dict[str, Any]:
    now = context.clock()
    query = read.parse_series(params, now, rates=True)
    with context.pool.connection() as connection:
        if not read.entity_visible(connection, user, query.entity_kind, query.entity_id):
            raise HubError("not_found")
        return {**read.series(connection, query, now), **read.window_json(query, now)}


@router.get("/v1/monitoring/overview", auth="browser", right="org:member", read_resource="monitoring.overview")
async def get_overview(
    context: Context,
    principal: CurrentPrincipal,
    *,
    org: str | None = None,
    part: str | None = None,
    device: str | None = None,
    vm: str | None = None,
    session: str | None = None,
    before: str | None = None,
    limit: str | None = None,
    sort: str | None = None,
) -> dict[str, Any]:
    if org is None:
        raise HubError("request_invalid", detail={"pointers": ["/org"]})
    user = cast(UUID, principal.principal_id)
    wanted = read.parse_part(part, _before(before), _limit(limit), device=device, vm=vm, session=session, sort=sort)
    return await asyncio.to_thread(_overview, context, user, path_id(org), wanted)


@router.get(
    "/v1/monitoring/series",
    auth="browser",
    right=("org:member", "wg:read"),
    read_resource="monitoring.series",
)
async def get_series(
    context: Context,
    principal: CurrentPrincipal,
    *,
    entity_kind: str | None = None,
    entity_id: str | None = None,
    metric: str | None = None,
    start: str | None = Query(default=None, alias="from"),
    end: str | None = Query(default=None, alias="to"),
    step: str | None = None,
    range_id: str | None = Query(default=None, alias="range"),
) -> dict[str, Any]:
    params = {
        "entity_kind": entity_kind,
        "entity_id": entity_id,
        "metric": metric,
        "from": start,
        "to": end,
        "step": step,
        "range": range_id,
    }
    user = cast(UUID, principal.principal_id)
    return await asyncio.to_thread(_series, context, user, params)


@router.get(
    "/v1/monitoring/job",
    auth="browser",
    right=("org:member", "wg:read"),
    read_resource="monitoring.job",
)
async def get_job(context: Context, principal: CurrentPrincipal, id: str | None = None) -> dict[str, Any]:
    user = cast(UUID, principal.principal_id)
    return await asyncio.to_thread(_job, context, user, {"id": id})


@router.get(
    "/v1/monitoring/capacity",
    auth="browser",
    right="org:member",
    read_resource="monitoring.capacity",
    feature=features.DEVICE_CAPACITY_CHARTS,
)
async def get_capacity(
    context: Context,
    principal: CurrentPrincipal,
    org: str | None = None,
    range_id: str | None = Query(default=None, alias="range"),
) -> JSONResponse:
    user = cast(UUID, principal.principal_id)
    return await asyncio.to_thread(_capacity_response, context, user, org, range_id)


def _capacity_response(context: HubContext, user: UUID, org: str | None, range_id: str | None) -> JSONResponse:
    """The answer written as JSON at once: it holds only JSON values (strings, numbers, null, lists and objects), and
    the generic conversion of FastAPI took 17 ms of a 90-day answer of 50 devices (18 000 points), a sixth of the bound
    of 100 ms for every single request (CONTRIBUTING.md, "Every hub call within 100 ms")."""
    return JSONResponse(_capacity(context, user, org, range_id))


def _runner_hours(context: HubContext, user: UUID, org: str | None, range_id: str | None) -> JSONResponse:
    """The answer written as JSON at once, as `_capacity_response` (a 90-day answer holds some 2 200 hours per line)."""
    org_id = capacity.parse_org(org)
    now = context.clock()
    window = capacity.parse_window(range_id, now)
    with context.pool.connection() as connection:
        return JSONResponse(runner_hours.answer(connection, org_id, user, window, now))


@router.get(
    "/v1/monitoring/runner-hours",
    auth="browser",
    right="org:member",
    read_resource="monitoring.runner_hours",
    feature=features.START_DEVICE_CAPACITY,
)
async def get_runner_hours(
    context: Context,
    principal: CurrentPrincipal,
    org: str | None = None,
    range_id: str | None = Query(default=None, alias="range"),
) -> JSONResponse:
    user = cast(UUID, principal.principal_id)
    return await asyncio.to_thread(_runner_hours, context, user, org, range_id)


@router.get(
    "/v1/monitoring/runner-usage",
    auth="browser",
    right="org:member",
    read_resource="monitoring.runner_usage",
    feature=features.DEVICE_CAPACITY_CHARTS,
)
async def get_runner_usage(
    context: Context,
    principal: CurrentPrincipal,
    *,
    org: str | None = None,
    range_id: str | None = Query(default=None, alias="range"),
    before: str | None = None,
    limit: str | None = None,
) -> dict[str, Any]:
    user = cast(UUID, principal.principal_id)
    return await asyncio.to_thread(
        functools.partial(_runner_usage, context, user, org, range_id, before=_before(before), limit=_limit(limit))
    )
