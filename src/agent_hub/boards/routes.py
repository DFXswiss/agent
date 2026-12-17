"""Routes of the boards area (03-api.md section 4.6.12; ADR-906 section 3, work package WM-05). Every route belongs to
the feature `work_management`: while it is off in the hub's environment the app is built without them
(`agent_hub.http.routing.served_routes`).

- `GET /v1/orgs/{org}/topics/{topic}/boards`, `GET /v1/orgs/{org}/boards/{board}` (`org:member`), `PUT
  /v1/orgs/{org}/boards/{board}` and `POST …/archive`, `POST …/unarchive` (`org:admin`): the boards of a topic and
  their configuration (`agent_hub.boards.store`).
- `GET /v1/orgs/{org}/boards/{board}/view`, `GET …/columns/{column}/cards`, `GET …/lanes` (`org:member`): the board
  the hub computes (`agent_hub.boards.view`).
- `POST /v1/tasks/rank` (`task:write` on each moved task): several tasks moved in the order of their organization
  (`agent_hub.boards.ranks`); one task is moved by `rank` of `PUT /v1/tasks/{task}/fields`.

`{board}` is a board's ID or `default-<topic ID>`, the computed default board of a topic without a live stored board.
Unknown, malformed and forbidden IDs of a read answer `404 not_found` alike; a write runs in one transaction and its
frames are sent after the commit.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from datetime import datetime
from typing import Any, cast
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictInt

from agent_hub.boards import ranks, store, view
from agent_hub.crypto.ids import is_uuid7
from agent_hub.errors import HubError
from agent_hub.events.routes import parse_count, parse_uuid
from agent_hub.features import WORK_MANAGEMENT
from agent_hub.http.context import Context, CurrentPrincipal, HubContext
from agent_hub.http.routing import HubRouter
from agent_hub.sessions.effects import Effects
from agent_hub.tasks import days, reader
from agent_hub.tasks import query as task_query
from agent_hub.tasks.routes import Asked
from agent_hub.workgroups.routes import path_id
from agent_hub.workitems.store import concurrent

router = HubRouter()
VERSION_MAX = 2**31 - 1


class ColumnBody(BaseModel):
    """One column of `PUT /v1/orgs/{org}/boards/{board}`."""

    model_config = ConfigDict(extra="forbid", strict=True)
    column_id: str
    statuses: list[str] = Field(default_factory=list, max_length=store.KEYS_MAX)
    wip_max: StrictInt | None = Field(default=None, ge=1, le=store.WIP_MAX)
    archived: StrictBool = False


class BoardRequest(BaseModel):
    """Body of `PUT /v1/orgs/{org}/boards/{board}`: the whole configuration (`agent_hub.boards.store`)."""

    model_config = ConfigDict(extra="forbid", strict=True)
    expected_version: StrictInt = Field(ge=0, le=VERSION_MAX)
    topic_id: str | None = None
    mode: str
    swimlane: str
    columns: list[ColumnBody] = Field(min_length=1, max_length=store.STORED_COLUMNS)
    estimate_unit: str | None = None


class RankRequest(BaseModel):
    """Body of `POST /v1/tasks/rank`: the tasks in their new order and the anchor (exactly one of the two)."""

    model_config = ConfigDict(extra="forbid", strict=True)
    task_ids: list[str] = Field(min_length=1, max_length=ranks.MOVE_MAX)
    before_task_id: str | None = None
    after_task_id: str | None = None


class EmptyRequest(BaseModel):
    """The empty body of an archive or unarchive request."""

    model_config = ConfigDict(extra="forbid")


def _body_id(text: str, pointer: str) -> UUID:
    """A body ID in canonical UUID form (`400 request_invalid` with the pointer otherwise)."""
    try:
        found = parse_uuid(text)
    except ValueError:
        found = None
    if found is None:
        raise HubError("request_invalid", detail={"pointers": [pointer]})
    return found


def _new_id(text: str, pointer: str) -> UUID:
    """A client-chosen ID: a UUIDv7 in canonical form (`400 request_invalid` with the pointer otherwise)."""
    found = _body_id(text, pointer)
    if not is_uuid7(str(found)):
        raise HubError("request_invalid", detail={"pointers": [pointer]})
    return found


def _code(value: str, allowed: tuple[str, ...], pointer: str) -> str:
    if value not in allowed:
        raise HubError("request_invalid", detail={"pointers": [pointer]})
    return value


def _archived(text: str | None) -> bool:
    """The query parameter `archived`: absent or `true` (`400 request_invalid` otherwise)."""
    if text not in (None, "true"):
        raise HubError("request_invalid", detail={"pointers": ["/archived"]})
    return text is not None


def _user(principal: Any) -> UUID:
    return cast(UUID, principal.principal_id)


def _read(context: HubContext, work: Callable[..., dict[str, Any]], *args: Any, **options: Any) -> dict[str, Any]:
    with context.pool.connection() as connection:
        return work(connection, *args, **options)


def _write(context: HubContext, work: Callable[..., dict[str, Any]], *args: Any, **options: Any) -> dict[str, Any]:
    """A board write in one transaction; the frames of the tasks it moved (the sprints of a board that is archived or
    changed to `kanban`, WM-07) are sent after the commit. A deadlock with a writer of those tasks is `409 conflict`
    (`agent_hub.workitems.store.concurrent`), never a failure."""
    effects = Effects()
    with concurrent(), context.pool.connection() as connection, connection.transaction():
        body = work(connection, *args, now=context.clock(), effects=effects, **options)
    effects.flush()
    return body


def _filter(query: str | None, tz: str | None, user: UUID, now: datetime) -> Callable[[list[UUID]], Any]:
    """The condition of the request's query for the workgroups the caller reads (`agent_hub.boards.view`): the hub
    part of a query as the task list takes it; its order is refused (`400 request_invalid` at `/query/order`)."""
    zone = days.zone_of(tz)
    parsed = None if query is None else task_query.parse(query)
    asked = Asked(parsed, zone)
    if asked.sort:
        raise HubError("request_invalid", detail={"pointers": ["/query/order"]})

    def where(readable: list[UUID]) -> Any:
        return asked.where(user, now, lambda: readable)

    return where


@router.get(
    "/v1/orgs/{org}/topics/{topic}/boards",
    auth="browser",
    right="org:member",
    read_resource="org.topic.boards",
    feature=WORK_MANAGEMENT,
)
async def list_boards(
    context: Context, principal: CurrentPrincipal, org: str, topic: str, *, archived: str | None = None
) -> dict[str, Any]:
    shown = _archived(archived)
    return await asyncio.to_thread(
        _read, context, store.list_boards, _user(principal), path_id(org), path_id(topic), archived=shown
    )


@router.get(
    "/v1/orgs/{org}/boards/{board}",
    auth="browser",
    right="org:member",
    read_resource="org.board",
    feature=WORK_MANAGEMENT,
)
async def get_board(context: Context, principal: CurrentPrincipal, org: str, board: str) -> dict[str, Any]:
    return await asyncio.to_thread(
        _read, context, store.get_board, _user(principal), path_id(org), store.parse_board(board)
    )


@router.put("/v1/orgs/{org}/boards/{board}", auth="browser", right="org:admin", feature=WORK_MANAGEMENT)
async def put_board(
    context: Context, principal: CurrentPrincipal, org: str, board: str, body: BoardRequest
) -> dict[str, Any]:
    columns = [
        store.ColumnSpec(
            _new_id(column.column_id, f"/columns/{index}/column_id"),
            tuple(column.statuses),
            column.wip_max,
            column.archived,
        )
        for index, column in enumerate(body.columns)
    ]
    return await asyncio.to_thread(
        _write,
        context,
        store.put_board,
        _user(principal),
        path_id(org),
        path_id(board),
        topic=None if body.topic_id is None else _body_id(body.topic_id, "/topic_id"),
        expected_version=body.expected_version,
        mode=_code(body.mode, store.MODES, "/mode"),
        swimlane=_code(body.swimlane, store.SWIMLANES, "/swimlane"),
        columns=columns,
        estimate_unit=None if body.estimate_unit is None else _code(body.estimate_unit, store.UNITS, "/estimate_unit"),
    )


@router.post("/v1/orgs/{org}/boards/{board}/archive", auth="browser", right="org:admin", feature=WORK_MANAGEMENT)
async def archive_board(
    context: Context, principal: CurrentPrincipal, org: str, board: str, body: EmptyRequest
) -> dict[str, Any]:
    return await asyncio.to_thread(
        _write, context, store.archive_board, _user(principal), path_id(org), path_id(board), archived=True
    )


@router.post("/v1/orgs/{org}/boards/{board}/unarchive", auth="browser", right="org:admin", feature=WORK_MANAGEMENT)
async def unarchive_board(
    context: Context, principal: CurrentPrincipal, org: str, board: str, body: EmptyRequest
) -> dict[str, Any]:
    return await asyncio.to_thread(
        _write, context, store.archive_board, _user(principal), path_id(org), path_id(board), archived=False
    )


@router.get(
    "/v1/orgs/{org}/boards/{board}/view",
    auth="browser",
    right="org:member",
    read_resource="org.board.view",
    feature=WORK_MANAGEMENT,
)
async def board_view(
    context: Context,
    principal: CurrentPrincipal,
    org: str,
    board: str,
    *,
    lane: str | None = None,
    query: str | None = None,
    tz: str | None = None,
    sprint: str | None = None,
) -> dict[str, Any]:
    user = _user(principal)
    now = context.clock()
    where = _filter(query, tz, user, now)
    return await asyncio.to_thread(
        _read,
        context,
        view.view,
        user,
        path_id(org),
        store.parse_board(board),
        lane=lane,
        where=where,
        options=reader.reading(tz, now),
        sprint=sprint,
    )


@router.get(
    "/v1/orgs/{org}/boards/{board}/columns/{column}/cards",
    auth="browser",
    right="org:member",
    read_resource="org.board.column.cards",
    feature=WORK_MANAGEMENT,
)
async def column_cards(
    context: Context,
    principal: CurrentPrincipal,
    org: str,
    board: str,
    column: str,
    *,
    lane: str | None = None,
    query: str | None = None,
    tz: str | None = None,
    cursor: str | None = None,
    limit: str | None = None,
    sprint: str | None = None,
) -> dict[str, Any]:
    user = _user(principal)
    now = context.clock()
    where = _filter(query, tz, user, now)
    count = parse_count(limit, view.PAGE_DEFAULT, 1, view.PAGE_MAX)
    return await asyncio.to_thread(
        _read,
        context,
        view.column_cards,
        user,
        path_id(org),
        store.parse_board(board),
        column,
        lane=lane,
        where=where,
        cursor=cursor,
        limit=count,
        options=reader.reading(tz, now),
        sprint=sprint,
    )


@router.get(
    "/v1/orgs/{org}/boards/{board}/lanes",
    auth="browser",
    right="org:member",
    read_resource="org.board.lanes",
    feature=WORK_MANAGEMENT,
)
async def board_lanes(
    context: Context,
    principal: CurrentPrincipal,
    org: str,
    board: str,
    *,
    query: str | None = None,
    tz: str | None = None,
    cursor: str | None = None,
    limit: str | None = None,
    sprint: str | None = None,
) -> dict[str, Any]:
    user = _user(principal)
    where = _filter(query, tz, user, context.clock())
    count = parse_count(limit, view.PAGE_DEFAULT, 1, view.PAGE_MAX)
    return await asyncio.to_thread(
        _read,
        context,
        view.lanes,
        user,
        path_id(org),
        store.parse_board(board),
        where=where,
        cursor=cursor,
        limit=count,
        sprint=sprint,
    )


def _rank(context: HubContext, user: UUID, tasks: list[UUID], anchor: ranks.Anchor) -> dict[str, Any]:
    effects = Effects()
    with ranks.concurrent(), context.pool.connection() as connection, connection.transaction():
        body = ranks.move_many(connection, user, tasks, anchor, now=context.clock(), effects=effects)
    effects.flush()
    return body


@router.post("/v1/tasks/rank", auth="browser", right="task:write", feature=WORK_MANAGEMENT)
async def rank_tasks(context: Context, principal: CurrentPrincipal, body: RankRequest) -> dict[str, Any]:
    tasks = [_body_id(task, f"/task_ids/{index}") for index, task in enumerate(body.task_ids)]
    if (body.before_task_id is None) == (body.after_task_id is None):
        raise HubError("request_invalid", detail={"pointers": [""]})
    after = body.after_task_id is not None
    pointer = "/after_task_id" if after else "/before_task_id"
    anchor = ranks.Anchor(_body_id(cast(str, body.after_task_id if after else body.before_task_id), pointer), after)
    return await asyncio.to_thread(_rank, context, _user(principal), tasks, anchor)
