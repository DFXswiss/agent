"""Routes of the sessions area (03-api.md section 4.6): `GET /v1/sessions/{session}` (`task:read`),
`POST /v1/sessions/{session}/control` (`task:write`, `{action: "interrupt" | "stop"}`; the hint `session.control`
reaches the device, the runner reports the resulting transitions), and who started whom (ADR-715,
`agent_hub.sessions.starts`): `GET /v1/orgs/{org}/session-starts` (`org:member`, `404 not_found` for an unknown org, a
malformed ID and a non-member alike; `task` outside the UUID form is `400 request_invalid` with the pointer `/task`;
`before` and `limit` page through it) and the caller's pin of a task, `PUT` / `DELETE /v1/tasks/{task}/pin`
(`task:read`). `GET /v1/tasks/{task}/sessions` (`task:read`, `agent_hub.sessions.of_task`) pages through every session
of a task. The read logs (`read.org.session_starts`, `read.task.sessions`) are written by the pipeline."""

from __future__ import annotations

import asyncio
from typing import Any, Literal, cast
from uuid import UUID

from pydantic import BaseModel, ConfigDict

from agent_hub.auth.fields import Empty
from agent_hub.errors import HubError
from agent_hub.events.routes import parse_count, parse_uuid
from agent_hub.features import ADMIN_PRIVATE_ACCESSES
from agent_hub.http.context import Context, CurrentPrincipal, HubContext
from agent_hub.http.routing import HubRouter
from agent_hub.orgs import rights
from agent_hub.orgs.logs import platform_state
from agent_hub.sessions import of_task, starts
from agent_hub.tasks import read, service
from agent_hub.tasks.links import readable_task
from agent_hub.tasks.routes import _run
from agent_hub.workgroups.routes import path_id

router = HubRouter()


class ControlRequest(BaseModel):
    """Body of `POST /v1/sessions/{session}/control`."""

    model_config = ConfigDict(extra="forbid")
    action: Literal["interrupt", "stop"]


def _session(context: HubContext, user: UUID, session: UUID) -> dict[str, Any]:
    with context.pool.connection() as connection:
        found = connection.execute("SELECT wg_id FROM hub.session WHERE id = %s", (session,)).fetchone()
        if found is None:
            raise HubError("not_found")
        rights.require(connection, user, rights.TASK_READ, wg_id=found[0])
        return read.get_session(
            connection,
            session,
            context.clock(),
            context.config.device_online_seconds,
            reader=user,
            platform=platform_state(connection, context.config.platform_root_key),
            admin_on=context.config.features.enabled(ADMIN_PRIVATE_ACCESSES),
        )


@router.get("/v1/sessions/{session}", auth="browser", right="task:read", read_resource="session")
async def get_session(context: Context, principal: CurrentPrincipal, session: str) -> dict[str, Any]:
    user = cast(UUID, principal.principal_id)
    return await asyncio.to_thread(_session, context, user, path_id(session))


@router.post("/v1/sessions/{session}/control", auth="browser", right="task:write")
async def control_session(
    context: Context, principal: CurrentPrincipal, session: str, body: ControlRequest
) -> dict[str, Any]:
    user = cast(UUID, principal.principal_id)
    return await asyncio.to_thread(_run, context, service.control, user, path_id(session), body.action)


def _limit(text: str | None, default: int, maximum: int) -> int:
    """The page size of a list, its length judged before the conversion (`agent_hub.reports.routes._count`): a
    malformed or out-of-range one, of any length, is `400 request_invalid` at `/limit`."""
    invalid = HubError("request_invalid", detail={"pointers": ["/limit"]})
    if text is not None and len(text) > len(str(maximum)):
        raise invalid
    try:
        return parse_count(text, default, 1, maximum)
    except HubError as refused:
        raise invalid from refused


def _of_task(
    context: HubContext, user: UUID, task: UUID, *, parent: UUID | None, before: str | None, limit: int
) -> dict[str, Any]:
    # one snapshot for the page and its total
    with context.pool.connection() as connection, connection.transaction():
        connection.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
        readable_task(connection, user, task)
        return of_task.list_sessions(connection, task, parent=parent, before=before, limit=limit)


@router.get("/v1/tasks/{task}/sessions", auth="browser", right="task:read", read_resource="task.sessions")
async def list_task_sessions(
    context: Context,
    principal: CurrentPrincipal,
    task: str,
    *,
    parent: str | None = None,
    before: str | None = None,
    limit: str | None = None,
) -> dict[str, Any]:
    try:
        started_by = parse_uuid(parent)
    except ValueError:
        raise HubError("request_invalid", detail={"pointers": ["/parent"]}) from None
    count = _limit(limit, of_task.LIST_DEFAULT, of_task.LIST_MAX)
    user = cast(UUID, principal.principal_id)
    return await asyncio.to_thread(
        _of_task, context, user, path_id(task), parent=started_by, before=before, limit=count
    )


def _starts(
    context: HubContext, user: UUID, org: UUID, *, task: UUID | None, before: str | None, limit: int
) -> dict[str, Any]:
    # one snapshot for every statement of the read: the list, its count (`more`), the creators and the sessions see
    # the same commits, so a task that leaves meanwhile never makes `more` negative
    with context.pool.connection() as connection, connection.transaction():
        connection.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
        rights.require(connection, user, rights.ORG_MEMBER, org_id=org)
        return starts.starts(connection, org, user, task=task, now=context.clock(), before=before, limit=limit)


@router.get("/v1/orgs/{org}/session-starts", auth="browser", right="org:member", read_resource="org.session_starts")
async def get_session_starts(
    context: Context,
    principal: CurrentPrincipal,
    org: str,
    *,
    task: str | None = None,
    before: str | None = None,
    limit: str | None = None,
) -> dict[str, Any]:
    try:
        focus = parse_uuid(task)
    except ValueError:
        raise HubError("request_invalid", detail={"pointers": ["/task"]}) from None
    count = _limit(limit, starts.TASKS_MAX, starts.TASKS_MAX)
    user = cast(UUID, principal.principal_id)
    return await asyncio.to_thread(_starts, context, user, path_id(org), task=focus, before=before, limit=count)


@router.put("/v1/tasks/{task}/pin", auth="browser", right="task:read")
async def put_pin(context: Context, principal: CurrentPrincipal, task: str, _body: Empty) -> dict[str, Any]:
    user = cast(UUID, principal.principal_id)
    return await asyncio.to_thread(starts.pin, context, user, path_id(task))


@router.delete("/v1/tasks/{task}/pin", auth="browser", right="task:read")
async def delete_pin(context: Context, principal: CurrentPrincipal, task: str) -> dict[str, Any]:
    user = cast(UUID, principal.principal_id)
    return await asyncio.to_thread(starts.unpin, context, user, path_id(task))
