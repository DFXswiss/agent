"""Routes of the sessions area (03-api.md section 4.6): `GET /v1/sessions/{session}` (`task:read`),
`POST /v1/sessions/{session}/control` (`task:write`, `{action: "interrupt" | "stop"}`; the hint `session.control`
reaches the device, the runner reports the resulting transitions; a local session's starter's agent gets it with its
next heartbeat), `POST /v1/sessions/{session}/input` (`task:write`, `{event}`: a text message of the starter of a
local session, ADR-308) and `POST /v1/sessions/{session}/local` (`task:write`, `{state, reason?}`: the state and the
heartbeat of a local session from its starter's agent, answered with `{state, control}`;
`agent_hub.sessions.localinput`)."""

from __future__ import annotations

import asyncio
from typing import Any, Literal, cast
from uuid import UUID

from pydantic import BaseModel, ConfigDict

from agent_hub.agents.identity import actor
from agent_hub.errors import HubError
from agent_hub.events import notify
from agent_hub.http.context import Context, CurrentPrincipal, HubContext
from agent_hub.http.routing import HubRouter
from agent_hub.orgs import rights
from agent_hub.sessions import localinput
from agent_hub.sessions.effects import Effects
from agent_hub.tasks import read, service
from agent_hub.tasks.routes import _run
from agent_hub.workgroups.routes import path_id

router = HubRouter()


class ControlRequest(BaseModel):
    """Body of `POST /v1/sessions/{session}/control`."""

    model_config = ConfigDict(extra="forbid")
    action: Literal["interrupt", "stop"]


class InputRequest(BaseModel):
    """Body of `POST /v1/sessions/{session}/input`."""

    model_config = ConfigDict(extra="forbid")
    event: dict[str, Any]


def _session(context: HubContext, user: UUID, session: UUID) -> dict[str, Any]:
    with context.pool.connection() as connection:
        found = connection.execute("SELECT wg_id FROM hub.session WHERE id = %s", (session,)).fetchone()
        if found is None:
            raise HubError("not_found")
        rights.require(connection, user, rights.TASK_READ, wg_id=found[0])
        return read.get_session(connection, session, context.clock(), context.config.device_online_seconds)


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


def _input(context: HubContext, user: UUID, session: UUID, event: dict[str, Any], author: str) -> dict[str, Any]:
    stored = localinput.add_input(context, user, session, event, author=author)
    notify.announce(stored)
    return {"scope_seq": stored[0].scope_seq}


class LocalRequest(BaseModel):
    """Body of `POST /v1/sessions/{session}/local`: the state its starter's agent reports (the current one again is
    the heartbeat) and, for `failed`, the session failure reason."""

    model_config = ConfigDict(extra="forbid")
    state: Literal["working", "stopped", "failed"]
    reason: str | None = None


def _local(context: HubContext, user: UUID, session: UUID, body: LocalRequest, author: str) -> dict[str, Any]:
    effects = Effects()
    answer = localinput.report(context, user, session, body.state, body.reason, author=author, effects=effects)
    effects.flush()
    return answer


@router.post("/v1/sessions/{session}/local", auth="browser", right="task:write")
async def local_session(
    context: Context, principal: CurrentPrincipal, session: str, body: LocalRequest
) -> dict[str, Any]:
    """A local session's state from its starter's agent, and its heartbeat (ADR-308, second revision)."""
    user = cast(UUID, principal.principal_id)
    return await asyncio.to_thread(_local, context, user, path_id(session), body, actor(principal).id)


@router.post("/v1/sessions/{session}/input", auth="browser", right="task:write")
async def input_session(
    context: Context, principal: CurrentPrincipal, session: str, body: InputRequest
) -> dict[str, Any]:
    user = cast(UUID, principal.principal_id)
    return await asyncio.to_thread(_input, context, user, path_id(session), body.event, actor(principal).id)
