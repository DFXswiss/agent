"""Routes of the issue types area (03-api.md section 4.6.9; ADR-906 section 2, work package WM-03). Every route
belongs to the feature `work_management`: while it is off in the hub's environment the app is built without them
(`agent_hub.http.routing.served_routes`).

- `GET /v1/orgs/{org}/issue-types` (`org:member`), `PUT /v1/orgs/{org}/issue-types/{type}` and `POST …/archive`,
  `POST …/unarchive` (`org:admin`): the built-in and the own types of an organization.
- `GET /v1/orgs/{org}/topics/{topic}/types` (`org:member`), `PUT …` (`org:admin`): the types a topic offers, with the
  list's `version`, which a `PUT` may name (`expected_version`, `409 version_conflict` for another one).
- `POST /v1/orgs/{org}/topics/{topic}/keys/start` (`org:admin`): the start of a topic's keys, with the adoption of an
  existing number list.
- `GET /v1/orgs/{org}/topics/{topic}/keys/{number}` (`org:member`): the task a key names, for a caller who reads it.
- `GET /v1/tasks/{task}/follow` (`task:read`): the state of the sub-tasks that follow the task to another topic after
  the request (`agent_hub.workitems.follow`, inventory V39).
- `POST /v1/tasks/{task}/follow/retry` (`task:write`): a failed follow of the task taken up again for the job
  (`agent_hub.workitems.follow.retry`), answered as the read above.

A task's type, parent and colour are written by `PUT /v1/tasks/{task}/fields` (`agent_hub.workitems.task_fields`),
never here. The writes and reads live in `agent_hub.workitems.store`; a write runs in one transaction. Unknown,
malformed and forbidden IDs of a read answer `404 not_found` alike.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from typing import Any, cast
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictInt, field_validator

from agent_hub.auth.fields import not_null
from agent_hub.errors import HubError
from agent_hub.events.routes import parse_count, parse_uuid
from agent_hub.features import WORK_MANAGEMENT
from agent_hub.http.context import Context, CurrentPrincipal, HubContext
from agent_hub.http.routing import HubRouter
from agent_hub.workgroups.routes import path_id
from agent_hub.workitems import follow, store

router = HubRouter()
NUMBER_MAX = store.KEY_NUMBER_MAX
NUMBER_DIGITS = len(str(NUMBER_MAX))
"""The most digits of a key number of the path; a longer text is refused before it is converted."""
VERSION_MAX = store.LIST_VERSION_MAX
"""The highest `expected_version` a request names, as the workflows take it (`agent_hub.workflows.routes`): the highest
version a topic's list holds (`store.LIST_VERSION_MAX`)."""


class TypeRequest(BaseModel):
    """Body of `PUT /v1/orgs/{org}/issue-types/{type}`."""

    model_config = ConfigDict(extra="forbid", strict=True)
    level: str
    icon: str
    color: str | None = None


class OfferedBody(BaseModel):
    """One entry of `PUT /v1/orgs/{org}/topics/{topic}/types`."""

    model_config = ConfigDict(extra="forbid", strict=True)
    issue_type: str
    type_id: str | None = None
    hidden: StrictBool = False


class TopicTypesRequest(BaseModel):
    """Body of `PUT /v1/orgs/{org}/topics/{topic}/types`: the full list in its order."""

    model_config = ConfigDict(extra="forbid", strict=True)
    types: list[OfferedBody] = Field(min_length=1, max_length=store.TOPIC_TYPES_MAX)
    # the version of the list the caller read (0: none yet), as the workflows and boards take it; absent: no check; an
    # explicit null is no version (`agent_hub.auth.fields.not_null`)
    expected_version: StrictInt | None = Field(default=None, ge=0, le=VERSION_MAX)

    @field_validator("expected_version", mode="before")
    @classmethod
    def _given(cls, value: Any) -> Any:
        return not_null(value)


class StartItem(BaseModel):
    """One task of an adopted number list."""

    model_config = ConfigDict(extra="forbid", strict=True)
    task_id: str
    number: StrictInt = Field(ge=1, le=NUMBER_MAX)


class StartRequest(BaseModel):
    """Body of `POST /v1/orgs/{org}/topics/{topic}/keys/start`."""

    model_config = ConfigDict(extra="forbid", strict=True)
    items: list[StartItem] = Field(default_factory=list, max_length=store.START_ITEMS_MAX)


class EmptyRequest(BaseModel):
    """The empty body of an archive or unarchive request."""

    model_config = ConfigDict(extra="forbid")


def _body_id(text: str, pointer: str) -> UUID:
    try:
        return cast(UUID, parse_uuid(text))
    except ValueError:
        raise HubError("request_invalid", detail={"pointers": [pointer]}) from None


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


def _number(text: str) -> int:
    """A key number of the path: a decimal without sign or leading zeros, 1 to `NUMBER_MAX` (`404 not_found`
    otherwise, like a key that names nothing). Its length is judged first: no text of any length reaches `int`, whose
    limit of digits would answer a failure instead."""
    digits = len(text) <= NUMBER_DIGITS and text.isascii() and text.isdigit() and not text.startswith("0")
    if not digits or int(text) > NUMBER_MAX:
        raise HubError("not_found")
    return int(text)


def _read(context: HubContext, work: Callable[..., dict[str, Any]], *args: Any, **options: Any) -> dict[str, Any]:
    with context.pool.connection() as connection:
        return work(connection, *args, **options)


def _write(context: HubContext, work: Callable[..., dict[str, Any]], *args: Any, **options: Any) -> dict[str, Any]:
    with context.pool.connection() as connection, connection.transaction():
        return work(connection, *args, now=context.clock(), **options)


def _keys_write(context: HubContext, work: Callable[..., dict[str, Any]], *args: Any, **options: Any) -> dict[str, Any]:
    """A write that takes `KEY_LOCK` (`store.LOCK_ORDER`): a deadlock beside the previous hub code is `409 conflict`."""
    with store.concurrent():
        return _write(context, work, *args, **options)


def _user(principal: Any) -> UUID:
    return cast(UUID, principal.principal_id)


@router.get(
    "/v1/orgs/{org}/issue-types",
    auth="browser",
    right="org:member",
    read_resource="org.issue_types",
    feature=WORK_MANAGEMENT,
)
async def list_types(
    context: Context,
    principal: CurrentPrincipal,
    org: str,
    *,
    archived: str | None = None,
    before: str | None = None,
    limit: str | None = None,
) -> dict[str, Any]:
    try:
        place = parse_uuid(before)
    except ValueError:
        raise HubError("request_invalid", detail={"pointers": ["/before"]}) from None
    options = {
        "archived": _archived(archived),
        "before": place,
        "limit": _count(limit, store.STORED_TYPES, 1, store.STORED_TYPES),
    }
    return await asyncio.to_thread(_read, context, store.list_types, _user(principal), path_id(org), **options)


@router.put("/v1/orgs/{org}/issue-types/{type_id}", auth="browser", right="org:admin", feature=WORK_MANAGEMENT)
async def put_type(
    context: Context, principal: CurrentPrincipal, org: str, type_id: str, body: TypeRequest
) -> dict[str, Any]:
    return await asyncio.to_thread(
        _write,
        context,
        store.put_type,
        _user(principal),
        path_id(org),
        path_id(type_id),
        level=body.level,
        icon=body.icon,
        color=body.color,
    )


@router.post("/v1/orgs/{org}/issue-types/{type_id}/archive", auth="browser", right="org:admin", feature=WORK_MANAGEMENT)
async def archive_type(
    context: Context, principal: CurrentPrincipal, org: str, type_id: str, body: EmptyRequest
) -> dict[str, Any]:
    return await asyncio.to_thread(
        _write, context, store.archive_type, _user(principal), path_id(org), path_id(type_id), archived=True
    )


@router.post(
    "/v1/orgs/{org}/issue-types/{type_id}/unarchive", auth="browser", right="org:admin", feature=WORK_MANAGEMENT
)
async def unarchive_type(
    context: Context, principal: CurrentPrincipal, org: str, type_id: str, body: EmptyRequest
) -> dict[str, Any]:
    return await asyncio.to_thread(
        _write, context, store.archive_type, _user(principal), path_id(org), path_id(type_id), archived=False
    )


@router.get(
    "/v1/orgs/{org}/topics/{topic}/types",
    auth="browser",
    right="org:member",
    read_resource="org.topic.types",
    feature=WORK_MANAGEMENT,
)
async def get_topic_types(
    context: Context, principal: CurrentPrincipal, org: str, topic: str, *, limit: str | None = None
) -> dict[str, Any]:
    count = _count(limit, store.TOPIC_TYPES_MAX, 1, store.STORED_TYPES)
    return await asyncio.to_thread(
        _read, context, store.get_topic_types, _user(principal), path_id(org), path_id(topic), limit=count
    )


@router.put("/v1/orgs/{org}/topics/{topic}/types", auth="browser", right="org:admin", feature=WORK_MANAGEMENT)
async def put_topic_types(
    context: Context, principal: CurrentPrincipal, org: str, topic: str, body: TopicTypesRequest
) -> dict[str, Any]:
    items = [
        store.OfferedType(
            item.issue_type,
            None if item.type_id is None else _body_id(item.type_id, f"/types/{index}/type_id"),
            item.hidden,
        )
        for index, item in enumerate(body.types)
    ]
    return await asyncio.to_thread(
        _write,
        context,
        store.put_topic_types,
        _user(principal),
        path_id(org),
        path_id(topic),
        items=items,
        expected_version=body.expected_version,
    )


@router.post("/v1/orgs/{org}/topics/{topic}/keys/start", auth="browser", right="org:admin", feature=WORK_MANAGEMENT)
async def start_keys(
    context: Context, principal: CurrentPrincipal, org: str, topic: str, body: StartRequest
) -> dict[str, Any]:
    items = [(_body_id(item.task_id, f"/items/{index}/task_id"), item.number) for index, item in enumerate(body.items)]
    return await asyncio.to_thread(
        _keys_write, context, store.start_keys, _user(principal), path_id(org), path_id(topic), items=items
    )


@router.get(
    "/v1/orgs/{org}/topics/{topic}/keys/{number}",
    auth="browser",
    right="org:member",
    read_resource="org.topic.key",
    feature=WORK_MANAGEMENT,
)
async def resolve_key(
    context: Context, principal: CurrentPrincipal, org: str, topic: str, number: str
) -> dict[str, Any]:
    return await asyncio.to_thread(
        _read, context, store.resolve_key, _user(principal), path_id(org), path_id(topic), _number(number)
    )


@router.get(
    "/v1/tasks/{task}/follow",
    auth="browser",
    right="task:read",
    read_resource="task.follow",
    feature=WORK_MANAGEMENT,
)
async def get_follow(context: Context, principal: CurrentPrincipal, task: str) -> dict[str, Any]:
    return await asyncio.to_thread(_read, context, follow.read, _user(principal), path_id(task))


@router.post("/v1/tasks/{task}/follow/retry", auth="browser", right="task:write", feature=WORK_MANAGEMENT)
async def retry_follow(context: Context, principal: CurrentPrincipal, task: str, body: EmptyRequest) -> dict[str, Any]:
    # `TREE_LOCK` (`store.LOCK_ORDER`, step 1): a deadlock beside the previous hub code is `409 conflict`
    with store.concurrent():
        return await asyncio.to_thread(_write, context, follow.retry, _user(principal), path_id(task))
