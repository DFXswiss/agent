"""Routes of the workflows area (03-api.md section 4.6.5; ADR-906 section 1, work package WM-02). Every route belongs
to the feature `work_management`: while it is off in the hub's environment the app is built without them
(`agent_hub.http.routing.served_routes`).

- `GET /v1/orgs/{org}/workflows` and `GET /v1/orgs/{org}/workflows/{workflow}` (`org:member`), `PUT
  /v1/orgs/{org}/workflows/{workflow}` and `POST …/archive`, `POST …/unarchive` (`org:admin`): the workflows of an
  organization with their statuses and transitions.
- `GET /v1/orgs/{org}/resolutions` (`org:member`), `PUT /v1/orgs/{org}/resolutions/{resolution}` and `POST
  …/archive`, `POST …/unarchive` (`org:admin`): its resolutions.
- `GET /v1/orgs/{org}/topics/work` and `GET /v1/orgs/{org}/topics/{topic}/work` (`org:member`), `PUT
  /v1/orgs/{org}/topics/{topic}/workflow` (`org:admin`): what the hub holds about a topic, the workflow it uses.
- `GET /v1/orgs/{org}/topics/{topic}/workflow/move` (`org:member`) and `POST …/workflow/move/retry` (`org:admin`): the
  move of a topic's tasks that a change of its workflow or an archive left to the job, and the retry of a failed one
  (`agent_hub.workflows.moves`).
- `GET /v1/tasks/{task}/transitions` (`task:read`): the moves a task may take now.

The writes and reads live in `agent_hub.workflows.store` and `agent_hub.workflows.status`; a write runs in one
transaction and its frames are sent after the commit. A status itself is changed by `PUT /v1/tasks/{task}/fields`
(`agent_hub.tasks.routes`), never here. Unknown, malformed and forbidden IDs of a read answer `404 not_found` alike.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from typing import Any, cast
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictInt

from agent_hub.errors import HubError
from agent_hub.events.routes import parse_count, parse_uuid
from agent_hub.features import WORK_MANAGEMENT
from agent_hub.http.context import Context, CurrentPrincipal, HubContext
from agent_hub.http.routing import HubRouter
from agent_hub.sessions.effects import Effects
from agent_hub.workflows import conditions, moves, status, store
from agent_hub.workgroups.routes import path_id

router = HubRouter()
VERSION_MAX = 2**31 - 1


class StatusBody(BaseModel):
    """One status of `PUT /v1/orgs/{org}/workflows/{workflow}`."""

    model_config = ConfigDict(extra="forbid", strict=True)
    status_id: str
    category: str
    category_default: StrictBool = False
    archived: StrictBool = False
    move_to: str | None = None


class TransitionBody(BaseModel):
    """One transition of `PUT /v1/orgs/{org}/workflows/{workflow}`."""

    model_config = ConfigDict(extra="forbid", strict=True)
    transition_id: str
    from_status_id: str | None = None
    to_status_id: str
    conditions: list[str] = Field(default_factory=list, max_length=conditions.MAX_CONDITIONS)
    archived: StrictBool = False


class WorkflowRequest(BaseModel):
    """Body of `PUT /v1/orgs/{org}/workflows/{workflow}`: the whole workflow (`agent_hub.workflows.store`)."""

    model_config = ConfigDict(extra="forbid", strict=True)
    expected_version: StrictInt = Field(ge=0, le=VERSION_MAX)
    statuses: list[StatusBody] = Field(min_length=3, max_length=store.STORED_STATUSES)
    transitions: list[TransitionBody] = Field(max_length=store.STORED_TRANSITIONS)


class ResolutionRequest(BaseModel):
    """Body of `PUT /v1/orgs/{org}/resolutions/{resolution}`."""

    model_config = ConfigDict(extra="forbid", strict=True)
    position: StrictInt = Field(ge=0, le=store.POSITION_MAX)


class TopicWorkflowRequest(BaseModel):
    """Body of `PUT /v1/orgs/{org}/topics/{topic}/workflow`."""

    model_config = ConfigDict(extra="forbid", strict=True)
    workflow_id: str | None
    mapping: dict[str, str] = Field(default_factory=dict, max_length=store.STORED_STATUSES)


class EmptyRequest(BaseModel):
    """The empty body of an archive or unarchive request."""

    model_config = ConfigDict(extra="forbid")


def _body_id(text: str, pointer: str) -> UUID:
    """A body ID in canonical UUID form (`400 request_invalid` with the pointer otherwise)."""
    try:
        return cast(UUID, parse_uuid(text))
    except ValueError:
        raise HubError("request_invalid", detail={"pointers": [pointer]}) from None


def _count(text: str | None, default: int, minimum: int, maximum: int) -> int:
    """A count of a query (`agent_hub.events.routes.parse_count`), with its length bounded first: a text longer than the
    largest number it may name is `400 request_invalid` like any other number out of bounds, before the conversion,
    which does not convert a text of thousands of digits."""
    if text is not None and len(text) > len(str(maximum)):
        raise HubError("request_invalid")
    return parse_count(text, default, minimum, maximum)


def _archived(text: str | None) -> bool:
    """The query parameter `archived`: absent or `true` (`400 request_invalid` otherwise)."""
    if text not in (None, "true"):
        raise HubError("request_invalid", detail={"pointers": ["/archived"]})
    return text is not None


def _every(text: str | None, workflow: str | None) -> bool:
    """The query parameter `all`: absent or `true`, and not beside `workflow` (`400 request_invalid` otherwise)."""
    if text not in (None, "true") or (text is not None and workflow is not None):
        raise HubError("request_invalid", detail={"pointers": ["/all"]})
    return text is not None


def _read(context: HubContext, work: Callable[..., dict[str, Any]], *args: Any, **options: Any) -> dict[str, Any]:
    with context.pool.connection() as connection:
        return work(connection, *args, **options)


def _write(context: HubContext, work: Callable[..., dict[str, Any]], *args: Any, **options: Any) -> dict[str, Any]:
    """One write in one transaction; its frames are sent after the commit."""
    effects = options.get("effects")
    with context.pool.connection() as connection, connection.transaction():
        body = work(connection, *args, now=context.clock(), **options)
    if isinstance(effects, Effects):
        effects.flush()
    return body


def _user(principal: Any) -> UUID:
    return cast(UUID, principal.principal_id)


@router.get(
    "/v1/orgs/{org}/workflows",
    auth="browser",
    right="org:member",
    read_resource="org.workflows",
    feature=WORK_MANAGEMENT,
)
async def list_workflows(
    context: Context, principal: CurrentPrincipal, org: str, *, archived: str | None = None
) -> dict[str, Any]:
    shown = _archived(archived)
    return await asyncio.to_thread(_read, context, store.list_workflows, _user(principal), path_id(org), archived=shown)


@router.get(
    "/v1/orgs/{org}/workflows/{workflow}",
    auth="browser",
    right="org:member",
    read_resource="org.workflow",
    feature=WORK_MANAGEMENT,
)
async def get_workflow(context: Context, principal: CurrentPrincipal, org: str, workflow: str) -> dict[str, Any]:
    return await asyncio.to_thread(
        _read, context, store.get_workflow, _user(principal), path_id(org), path_id(workflow)
    )


def _statuses(body: WorkflowRequest) -> list[store.StatusSpec]:
    return [
        store.StatusSpec(
            _body_id(item.status_id, f"/statuses/{index}/status_id"),
            item.category,
            item.category_default,
            item.archived,
            None if item.move_to is None else _body_id(item.move_to, f"/statuses/{index}/move_to"),
        )
        for index, item in enumerate(body.statuses)
    ]


def _transitions(body: WorkflowRequest) -> list[store.TransitionSpec]:
    return [
        store.TransitionSpec(
            _body_id(item.transition_id, f"/transitions/{index}/transition_id"),
            None
            if item.from_status_id is None
            else _body_id(item.from_status_id, f"/transitions/{index}/from_status_id"),
            _body_id(item.to_status_id, f"/transitions/{index}/to_status_id"),
            tuple(item.conditions),
            item.archived,
        )
        for index, item in enumerate(body.transitions)
    ]


@router.put("/v1/orgs/{org}/workflows/{workflow}", auth="browser", right="org:admin", feature=WORK_MANAGEMENT)
async def put_workflow(
    context: Context, principal: CurrentPrincipal, org: str, workflow: str, body: WorkflowRequest
) -> dict[str, Any]:
    options = {
        "expected_version": body.expected_version,
        "statuses": _statuses(body),
        "transitions": _transitions(body),
    }
    return await asyncio.to_thread(
        _write, context, store.put_workflow, _user(principal), path_id(org), path_id(workflow), **options
    )


@router.post("/v1/orgs/{org}/workflows/{workflow}/archive", auth="browser", right="org:admin", feature=WORK_MANAGEMENT)
async def archive_workflow(
    context: Context, principal: CurrentPrincipal, org: str, workflow: str, body: EmptyRequest
) -> dict[str, Any]:
    return await asyncio.to_thread(
        _write, context, store.archive_workflow, _user(principal), path_id(org), path_id(workflow), archived=True
    )


@router.post(
    "/v1/orgs/{org}/workflows/{workflow}/unarchive", auth="browser", right="org:admin", feature=WORK_MANAGEMENT
)
async def unarchive_workflow(
    context: Context, principal: CurrentPrincipal, org: str, workflow: str, body: EmptyRequest
) -> dict[str, Any]:
    return await asyncio.to_thread(
        _write, context, store.archive_workflow, _user(principal), path_id(org), path_id(workflow), archived=False
    )


@router.get(
    "/v1/orgs/{org}/resolutions",
    auth="browser",
    right="org:member",
    read_resource="org.resolutions",
    feature=WORK_MANAGEMENT,
)
async def list_resolutions(
    context: Context,
    principal: CurrentPrincipal,
    org: str,
    *,
    archived: str | None = None,
    after: str | None = None,
    limit: str | None = None,
) -> dict[str, Any]:
    options = {
        "archived": _archived(archived),
        "after": None if after is None else _body_id(after, "/after"),
        "limit": _count(limit, store.STORED_RESOLUTIONS, 1, store.STORED_RESOLUTIONS),
    }
    return await asyncio.to_thread(_read, context, store.list_resolutions, _user(principal), path_id(org), **options)


@router.put("/v1/orgs/{org}/resolutions/{resolution}", auth="browser", right="org:admin", feature=WORK_MANAGEMENT)
async def put_resolution(
    context: Context, principal: CurrentPrincipal, org: str, resolution: str, body: ResolutionRequest
) -> dict[str, Any]:
    return await asyncio.to_thread(
        _write,
        context,
        store.put_resolution,
        _user(principal),
        path_id(org),
        path_id(resolution),
        position=body.position,
    )


@router.post(
    "/v1/orgs/{org}/resolutions/{resolution}/archive", auth="browser", right="org:admin", feature=WORK_MANAGEMENT
)
async def archive_resolution(
    context: Context, principal: CurrentPrincipal, org: str, resolution: str, body: EmptyRequest
) -> dict[str, Any]:
    return await asyncio.to_thread(
        _write, context, store.archive_resolution, _user(principal), path_id(org), path_id(resolution), archived=True
    )


@router.post(
    "/v1/orgs/{org}/resolutions/{resolution}/unarchive", auth="browser", right="org:admin", feature=WORK_MANAGEMENT
)
async def unarchive_resolution(
    context: Context, principal: CurrentPrincipal, org: str, resolution: str, body: EmptyRequest
) -> dict[str, Any]:
    return await asyncio.to_thread(
        _write, context, store.archive_resolution, _user(principal), path_id(org), path_id(resolution), archived=False
    )


@router.get(
    "/v1/orgs/{org}/topics/work",
    auth="browser",
    right="org:member",
    read_resource="org.topics.work",
    feature=WORK_MANAGEMENT,
)
async def list_topics(
    context: Context,
    principal: CurrentPrincipal,
    org: str,
    *,
    workflow: str | None = None,
    before: str | None = None,
    limit: str | None = None,
    all: str | None = None,
) -> dict[str, Any]:
    options = {
        "every": _every(all, workflow),
        "workflow": None if workflow is None else _body_id(workflow, "/workflow"),
        "before": None if before is None else _body_id(before, "/before"),
        "limit": _count(limit, store.TOPICS_DEFAULT, 1, store.TOPICS_MAX),
    }
    return await asyncio.to_thread(_read, context, store.list_topics, _user(principal), path_id(org), **options)


@router.get(
    "/v1/orgs/{org}/topics/{topic}/work",
    auth="browser",
    right="org:member",
    read_resource="org.topic.work",
    feature=WORK_MANAGEMENT,
)
async def get_topic(context: Context, principal: CurrentPrincipal, org: str, topic: str) -> dict[str, Any]:
    return await asyncio.to_thread(_read, context, store.get_topic, _user(principal), path_id(org), path_id(topic))


@router.put("/v1/orgs/{org}/topics/{topic}/workflow", auth="browser", right="org:admin", feature=WORK_MANAGEMENT)
async def put_topic_workflow(
    context: Context, principal: CurrentPrincipal, org: str, topic: str, body: TopicWorkflowRequest
) -> dict[str, Any]:
    options = {
        "workflow": None if body.workflow_id is None else _body_id(body.workflow_id, "/workflow_id"),
        "mapping": {
            _body_id(source, "/mapping"): _body_id(target, "/mapping") for source, target in body.mapping.items()
        },
    }
    return await asyncio.to_thread(
        _write, context, store.put_topic_workflow, _user(principal), path_id(org), path_id(topic), **options
    )


@router.get(
    "/v1/orgs/{org}/topics/{topic}/workflow/move",
    auth="browser",
    right="org:member",
    read_resource="org.topic.move",
    feature=WORK_MANAGEMENT,
)
async def get_topic_move(context: Context, principal: CurrentPrincipal, org: str, topic: str) -> dict[str, Any]:
    return await asyncio.to_thread(_read, context, moves.read, _user(principal), path_id(org), path_id(topic))


@router.post(
    "/v1/orgs/{org}/topics/{topic}/workflow/move/retry", auth="browser", right="org:admin", feature=WORK_MANAGEMENT
)
async def retry_topic_move(
    context: Context, principal: CurrentPrincipal, org: str, topic: str, body: EmptyRequest
) -> dict[str, Any]:
    return await asyncio.to_thread(_write, context, moves.retry, _user(principal), path_id(org), path_id(topic))


@router.get(
    "/v1/tasks/{task}/transitions",
    auth="browser",
    right="task:read",
    read_resource="task.transitions",
    feature=WORK_MANAGEMENT,
)
async def get_transitions(context: Context, principal: CurrentPrincipal, task: str) -> dict[str, Any]:
    return await asyncio.to_thread(_read, context, status.transitions, _user(principal), path_id(task))
