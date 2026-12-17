"""Routes of the sprints area (03-api.md section 4.6.14; ADR-906 section 4, work package WM-07). Every route belongs to
the feature `work_management`: while it is off in the hub's environment the app is built without them
(`agent_hub.http.routing.served_routes`).

Every route needs `org:member`; a write needs write access as well (`agent_hub.workplan.store`).

- `GET /v1/orgs/{org}/boards/{board}/sprints?state&archived&before&limit` -> `{sprints, next_before, total}`, newest
  number first.
- `GET /v1/orgs/{org}/sprints/{sprint}` -> `{sprint}`.
- `PUT /v1/orgs/{org}/sprints/{sprint}` (write) `{board_id?, start_date?, end_date?}` -> `{sprint}`.
- `POST /v1/orgs/{org}/sprints/{sprint}/start` (write) `{start_date, end_date}` -> `{sprint}`.
- `POST /v1/orgs/{org}/sprints/{sprint}/complete` (write) `{to_sprint_id?}` -> `{sprint, moved, to_backlog}`.
- `POST /v1/orgs/{org}/sprints/{sprint}/archive` and `.../unarchive` (write) `{}` -> `{sprint, to_backlog}`.
- `GET /v1/orgs/{org}/sprints/{sprint}/health?tz` -> `{health}`.
- `GET /v1/orgs/{org}/boards/{board}/backlog?query&tz` -> `{board, sprints, backlog, sprints_planned, readers}`.
- `GET /v1/orgs/{org}/boards/{board}/backlog/tasks?sprint&query&tz&cursor&limit` -> `{tasks, readers, next_cursor,
  total, estimate}`.

Unknown, malformed and forbidden IDs of a read answer `404 not_found` alike; a write runs in one transaction, its
frames and notifications are sent after the commit, and a deadlock with another writer of the tasks it moves is `409
conflict` (`agent_hub.workitems.store.concurrent`), never a failure. Every number, text and list of a request is
bounded by the constants of `agent_hub.workplan.store` and `agent_hub.workplan.view` (`400 request_invalid` beyond
them). The rules are `agent_hub.workplan.store` and `agent_hub.workplan.view`.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from typing import Annotated, Any, cast
from uuid import UUID

from pydantic import Field

from agent_hub.auth.fields import Strict, Uuid7
from agent_hub.boards import routes as board_routes
from agent_hub.boards import store as boards
from agent_hub.boards.routes import EmptyRequest
from agent_hub.errors import HubError
from agent_hub.events.routes import parse_count
from agent_hub.features import WORK_MANAGEMENT
from agent_hub.http.context import Context, CurrentPrincipal, HubContext
from agent_hub.http.routing import HubRouter
from agent_hub.sessions.effects import Effects
from agent_hub.tasks import days, reader
from agent_hub.workgroups.routes import path_id
from agent_hub.workitems.store import concurrent
from agent_hub.workplan import store, view

router = HubRouter()
Day = Annotated[str, Field(max_length=10)]
NUMBER_MAX = store.STORED_SPRINTS


class SprintRequest(Strict):
    """Body of `PUT /v1/orgs/{org}/sprints/{sprint}`."""

    board_id: Annotated[str, Field(max_length=36)] | None = None
    start_date: Day | None = None
    end_date: Day | None = None


class StartRequest(Strict):
    """Body of `POST /v1/orgs/{org}/sprints/{sprint}/start`."""

    start_date: Day
    end_date: Day


class CompleteRequest(Strict):
    """Body of `POST /v1/orgs/{org}/sprints/{sprint}/complete`: the planned sprint the open tasks go to, none for the
    backlog."""

    to_sprint_id: Uuid7 | None = None


def _user(principal: Any) -> UUID:
    return cast(UUID, principal.principal_id)


def _read(context: HubContext, work: Callable[..., dict[str, Any]], *args: Any, **options: Any) -> dict[str, Any]:
    with context.pool.connection() as connection:
        return work(connection, *args, **options)


def _write(context: HubContext, work: Callable[..., dict[str, Any]], *args: Any, **options: Any) -> dict[str, Any]:
    effects = Effects()
    with concurrent(), context.pool.connection() as connection, connection.transaction():
        body = work(connection, *args, now=context.clock(), effects=effects, **options)
    effects.flush()
    return body


def _state(text: str | None) -> str | None:
    if text is not None and text not in store.STATES:
        raise HubError("request_invalid", detail={"pointers": ["/state"]})
    return text


def _archived(text: str | None) -> bool:
    if text not in (None, "true"):
        raise HubError("request_invalid", detail={"pointers": ["/archived"]})
    return text is not None


def _count(text: str | None, default: int, minimum: int, maximum: int) -> int:
    """A count of a query (`agent_hub.events.routes.parse_count`), with its length bounded first: a text longer than the
    largest number it may name is `400 request_invalid` like any other number out of bounds, before the conversion,
    which does not convert a text of thousands of digits."""
    if text is not None and len(text) > len(str(maximum)):
        raise HubError("request_invalid")
    return parse_count(text, default, minimum, maximum)


@router.get(
    "/v1/orgs/{org}/boards/{board}/sprints",
    auth="browser",
    right="org:member",
    read_resource="org.board.sprints",
    feature=WORK_MANAGEMENT,
)
async def list_sprints(
    context: Context,
    principal: CurrentPrincipal,
    org: str,
    board: str,
    *,
    state: str | None = None,
    archived: str | None = None,
    before: str | None = None,
    limit: str | None = None,
) -> dict[str, Any]:
    count = _count(limit, store.LIST_DEFAULT, 1, store.LIST_MAX)
    number = None if before is None else _count(before, 1, 1, NUMBER_MAX)
    return await asyncio.to_thread(
        _read,
        context,
        store.list_sprints,
        _user(principal),
        path_id(org),
        path_id(board),
        state=_state(state),
        archived=_archived(archived),
        before=number,
        limit=count,
    )


@router.get(
    "/v1/orgs/{org}/sprints/{sprint}",
    auth="browser",
    right="org:member",
    read_resource="org.sprint",
    feature=WORK_MANAGEMENT,
)
async def get_sprint(context: Context, principal: CurrentPrincipal, org: str, sprint: str) -> dict[str, Any]:
    return await asyncio.to_thread(_read, context, store.get_sprint, _user(principal), path_id(org), path_id(sprint))


def _put(
    connection: Any, user: UUID, org: UUID, sprint: UUID, body: SprintRequest, *, now: Any, effects: Effects
) -> dict[str, Any]:
    del effects
    return store.put_sprint(
        connection,
        user,
        org,
        sprint,
        board=None if body.board_id is None else board_routes._body_id(body.board_id, "/board_id"),
        start=store.parse_day(body.start_date, "/start_date"),
        end=store.parse_day(body.end_date, "/end_date"),
        now=now,
    )


@router.put("/v1/orgs/{org}/sprints/{sprint}", auth="browser", right="org:member", feature=WORK_MANAGEMENT)
async def put_sprint(
    context: Context, principal: CurrentPrincipal, org: str, sprint: str, body: SprintRequest
) -> dict[str, Any]:
    return await asyncio.to_thread(_write, context, _put, _user(principal), path_id(org), path_id(sprint), body)


@router.post("/v1/orgs/{org}/sprints/{sprint}/start", auth="browser", right="org:member", feature=WORK_MANAGEMENT)
async def start_sprint(
    context: Context, principal: CurrentPrincipal, org: str, sprint: str, body: StartRequest
) -> dict[str, Any]:
    start = cast(Any, store.parse_day(body.start_date, "/start_date"))
    end = cast(Any, store.parse_day(body.end_date, "/end_date"))
    return await asyncio.to_thread(
        _write,
        context,
        store.start_sprint,
        context.config.features,
        _user(principal),
        path_id(org),
        path_id(sprint),
        start=start,
        end=end,
    )


@router.post("/v1/orgs/{org}/sprints/{sprint}/complete", auth="browser", right="org:member", feature=WORK_MANAGEMENT)
async def complete_sprint(
    context: Context, principal: CurrentPrincipal, org: str, sprint: str, body: CompleteRequest
) -> dict[str, Any]:
    to = None if body.to_sprint_id is None else UUID(body.to_sprint_id)
    return await asyncio.to_thread(
        _write,
        context,
        store.complete_sprint,
        context.config.features,
        _user(principal),
        path_id(org),
        path_id(sprint),
        to=to,
    )


@router.post("/v1/orgs/{org}/sprints/{sprint}/archive", auth="browser", right="org:member", feature=WORK_MANAGEMENT)
async def archive_sprint(
    context: Context, principal: CurrentPrincipal, org: str, sprint: str, body: EmptyRequest
) -> dict[str, Any]:
    return await asyncio.to_thread(
        _write, context, store.archive_sprint, _user(principal), path_id(org), path_id(sprint), archived=True
    )


@router.post("/v1/orgs/{org}/sprints/{sprint}/unarchive", auth="browser", right="org:member", feature=WORK_MANAGEMENT)
async def unarchive_sprint(
    context: Context, principal: CurrentPrincipal, org: str, sprint: str, body: EmptyRequest
) -> dict[str, Any]:
    return await asyncio.to_thread(
        _write, context, store.archive_sprint, _user(principal), path_id(org), path_id(sprint), archived=False
    )


@router.get(
    "/v1/orgs/{org}/sprints/{sprint}/health",
    auth="browser",
    right="org:member",
    read_resource="org.sprint.health",
    feature=WORK_MANAGEMENT,
)
async def sprint_health(
    context: Context, principal: CurrentPrincipal, org: str, sprint: str, *, tz: str | None = None
) -> dict[str, Any]:
    zone = days.zone_of(tz)
    return await asyncio.to_thread(
        _read, context, view.health, _user(principal), path_id(org), path_id(sprint), now=context.clock(), zone=zone
    )


@router.get(
    "/v1/orgs/{org}/boards/{board}/backlog",
    auth="browser",
    right="org:member",
    read_resource="org.board.backlog",
    feature=WORK_MANAGEMENT,
)
async def backlog(
    context: Context,
    principal: CurrentPrincipal,
    org: str,
    board: str,
    *,
    query: str | None = None,
    tz: str | None = None,
) -> dict[str, Any]:
    user = _user(principal)
    now = context.clock()
    where = board_routes._filter(query, tz, user, now)
    return await asyncio.to_thread(
        _read,
        context,
        view.backlog,
        user,
        path_id(org),
        boards.parse_board(board),
        where=where,
        options=reader.reading(tz, now),
    )


@router.get(
    "/v1/orgs/{org}/boards/{board}/backlog/tasks",
    auth="browser",
    right="org:member",
    read_resource="org.board.backlog.tasks",
    feature=WORK_MANAGEMENT,
)
async def backlog_tasks(
    context: Context,
    principal: CurrentPrincipal,
    org: str,
    board: str,
    *,
    sprint: str | None = None,
    query: str | None = None,
    tz: str | None = None,
    cursor: str | None = None,
    limit: str | None = None,
) -> dict[str, Any]:
    user = _user(principal)
    now = context.clock()
    where = board_routes._filter(query, tz, user, now)
    count = _count(limit, view.PAGE_DEFAULT, 1, view.PAGE_MAX)
    return await asyncio.to_thread(
        _read,
        context,
        view.backlog_tasks,
        user,
        path_id(org),
        boards.parse_board(board),
        sprint=sprint,
        where=where,
        cursor=cursor,
        limit=count,
        options=reader.reading(tz, now),
    )
