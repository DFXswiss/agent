"""Routes of the reports (03-api.md section 4.6.16; ADR-906 section 7, work package WM-12). Every route belongs to the
feature `work_management`: while it is off in the hub's environment the app is built without them, so each answers
like an unknown path (`agent_hub.http.routing.served_routes`). Every route needs `org:member`.

- `GET /v1/orgs/{org}/sprints/{sprint}/reports/burndown?tz&from` -> `{report}`.
- `GET /v1/orgs/{org}/sprints/{sprint}/reports/burnup?tz&from` -> `{report}`.
- `GET /v1/orgs/{org}/boards/{board}/reports/velocity?before&limit` -> `{report}`.
- `GET /v1/orgs/{org}/topics/{topic}/reports/cumulative-flow?tz&from&to` -> `{report}`.
- `GET /v1/orgs/{org}/topics/{topic}/reports/created-resolved?tz&from&to` -> `{report}`.

Unknown, malformed and forbidden IDs answer `404 not_found` alike; a malformed parameter is `400 request_invalid` with
its pointer, judged by its length before it is converted. The rules are `agent_hub.reports.view`.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from typing import Any, cast
from uuid import UUID

from fastapi import Query

from agent_hub.errors import HubError
from agent_hub.events.routes import parse_count
from agent_hub.features import WORK_MANAGEMENT
from agent_hub.http.context import Context, CurrentPrincipal, HubContext
from agent_hub.http.routing import HubRouter
from agent_hub.reports import view
from agent_hub.tasks import days
from agent_hub.workgroups.routes import path_id
from agent_hub.workplan import store as sprints

router = HubRouter()


def _user(principal: Any) -> UUID:
    return cast(UUID, principal.principal_id)


def _read(context: HubContext, work: Callable[..., dict[str, Any]], *args: Any, **options: Any) -> dict[str, Any]:
    """A report from one snapshot, as the cost monitoring reads its overview (`agent_hub.costs.routes._overview`): the
    workgroups of the scope and the rows summed over them are read in one REPEATABLE READ transaction, so a step of
    the job that commits between the two statements is in neither or in both (invariant 2)."""
    with context.pool.connection() as connection, connection.transaction():
        connection.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
        return work(connection, *args, **options)


def _count(text: str | None, default: int, minimum: int, maximum: int, pointer: str) -> int:
    """A count of a query, its length judged first (`agent_hub.workplan.routes._count`); a malformed or out-of-range
    one is `400 request_invalid` at `pointer`, like every other parameter of the reports."""
    invalid = HubError("request_invalid", detail={"pointers": [pointer]})
    if text is not None and len(text) > len(str(maximum)):
        raise invalid
    try:
        return parse_count(text, default, minimum, maximum)
    except HubError as refused:
        raise invalid from refused


async def _sprint(
    context: HubContext, principal: Any, org: str, sprint: str, *, kind: str, tz: str | None, start: str | None
) -> dict[str, Any]:
    zone = days.zone_of(tz)
    return await asyncio.to_thread(
        _read,
        context,
        view.sprint_report,
        _user(principal),
        path_id(org),
        path_id(sprint),
        kind=kind,
        given_from=start,
        now=context.clock(),
        zone=zone,
    )


@router.get(
    "/v1/orgs/{org}/sprints/{sprint}/reports/burndown",
    auth="browser",
    right="org:member",
    read_resource="org.sprint.burndown",
    feature=WORK_MANAGEMENT,
)
async def burndown(
    context: Context,
    principal: CurrentPrincipal,
    org: str,
    sprint: str,
    *,
    tz: str | None = None,
    start: str | None = Query(default=None, alias="from"),
) -> dict[str, Any]:
    return await _sprint(context, principal, org, sprint, kind="burndown", tz=tz, start=start)


@router.get(
    "/v1/orgs/{org}/sprints/{sprint}/reports/burnup",
    auth="browser",
    right="org:member",
    read_resource="org.sprint.burnup",
    feature=WORK_MANAGEMENT,
)
async def burnup(
    context: Context,
    principal: CurrentPrincipal,
    org: str,
    sprint: str,
    *,
    tz: str | None = None,
    start: str | None = Query(default=None, alias="from"),
) -> dict[str, Any]:
    return await _sprint(context, principal, org, sprint, kind="burnup", tz=tz, start=start)


@router.get(
    "/v1/orgs/{org}/boards/{board}/reports/velocity",
    auth="browser",
    right="org:member",
    read_resource="org.board.velocity",
    feature=WORK_MANAGEMENT,
)
async def velocity(
    context: Context,
    principal: CurrentPrincipal,
    org: str,
    board: str,
    *,
    before: str | None = None,
    limit: str | None = None,
) -> dict[str, Any]:
    count = _count(limit, view.VELOCITY_DEFAULT, 1, view.VELOCITY_MAX, "/limit")
    number = None if before is None else _count(before, 1, 1, sprints.STORED_SPRINTS + 1, "/before")
    return await asyncio.to_thread(
        _read,
        context,
        view.velocity,
        _user(principal),
        path_id(org),
        view.board_id(board),
        before=number,
        limit=count,
        now=context.clock(),
    )


async def _topic(
    context: HubContext,
    principal: Any,
    org: str,
    topic: str,
    *,
    work: Callable[..., dict[str, Any]],
    tz: str | None,
    start: str | None,
    end: str | None,
) -> dict[str, Any]:
    zone = days.zone_of(tz)
    now = context.clock()
    window = view.topic_window(start, end, now.astimezone(zone).date())
    return await asyncio.to_thread(
        _read, context, work, _user(principal), path_id(org), path_id(topic), window=window, now=now, zone=zone
    )


@router.get(
    "/v1/orgs/{org}/topics/{topic}/reports/cumulative-flow",
    auth="browser",
    right="org:member",
    read_resource="org.topic.cumulative_flow",
    feature=WORK_MANAGEMENT,
)
async def cumulative_flow(
    context: Context,
    principal: CurrentPrincipal,
    org: str,
    topic: str,
    *,
    tz: str | None = None,
    start: str | None = Query(default=None, alias="from"),
    end: str | None = Query(default=None, alias="to"),
) -> dict[str, Any]:
    return await _topic(context, principal, org, topic, work=view.cumulative_flow, tz=tz, start=start, end=end)


@router.get(
    "/v1/orgs/{org}/topics/{topic}/reports/created-resolved",
    auth="browser",
    right="org:member",
    read_resource="org.topic.created_resolved",
    feature=WORK_MANAGEMENT,
)
async def created_resolved(
    context: Context,
    principal: CurrentPrincipal,
    org: str,
    topic: str,
    *,
    tz: str | None = None,
    start: str | None = Query(default=None, alias="from"),
    end: str | None = Query(default=None, alias="to"),
) -> dict[str, Any]:
    return await _topic(context, principal, org, topic, work=view.created_resolved, tz=tz, start=start, end=end)
