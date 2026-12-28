"""Routes of task handling (ADR-1012; 03-api.md section 4.15a), all of the feature `task_handling`: while it is off in
the hub's environment the app is built without them and their paths answer `404 not_found`.

- `PUT /v1/tasks/{task}/handling` (`task:write`): `{handling}` → `{task}` (`agent_hub.handling.task.change`).
- `GET /v1/orgs/{org}/task-handling` (`org:member`, read resource `org.task_handling`): the organization's setting
  (`agent_hub.handling.settings.answer`).
- `PUT /v1/orgs/{org}/task-handling` (`org:admin`): the four values and, optionally, `default_modes` → the answer of
  `GET` (`agent_hub.handling.settings.put`).

Unknown, malformed and foreign IDs answer `404 not_found` alike (a write on a known task without the right: `403`).
"""

from __future__ import annotations

import asyncio
from typing import Any, Literal, cast
from uuid import UUID

from pydantic import Field, field_validator

from agent_hub.auth.fields import ModelId, Strict, not_null
from agent_hub.db.pool import transaction
from agent_hub.features import TASK_HANDLING
from agent_hub.handling import settings, task
from agent_hub.http.context import Context, CurrentPrincipal, HubContext
from agent_hub.http.routing import HubRouter
from agent_hub.orgs import rights
from agent_hub.sessions.effects import Effects
from agent_hub.sessions.taskstate import Actor
from agent_hub.tasks.service import task_for_write
from agent_hub.workgroups.routes import path_id

router = HubRouter()
Handling = Literal["todo", "session", "orchestrator"]


class HandlingBody(Strict):
    """Body of `PUT /v1/tasks/{task}/handling`."""

    handling: Handling


class SettingsBody(Strict):
    """Body of `PUT /v1/orgs/{org}/task-handling`: the role models and the preselected handling, and `default_modes`,
    which a client of before leaves out (the stored one stays); an explicit null is refused (`not_null`)."""

    orchestrator_model: ModelId
    executor_model: ModelId
    session_model: ModelId
    default_handling: Handling
    default_modes: list[Literal["coordinator"]] | None = Field(default=None, max_length=1)

    @field_validator("default_modes", mode="before")
    @classmethod
    def _modes_not_null(cls, value: object) -> object:
        return not_null(value)


def put_task_handling(context: HubContext, user: UUID, task_id: UUID, handling: str) -> tuple[dict[str, Any], Effects]:
    """`PUT /v1/tasks/{task}/handling` (module docstring) in one transaction; the answer and the effects."""
    effects = Effects()
    with transaction(context.pool) as connection:
        locked = task_for_write(connection, user, task_id)
        body = task.change(
            connection,
            locked,
            handling,
            actor=Actor("user", user),
            now=context.clock(),
            effects=effects,
            switches=context.config.features,
            catalog=context.config.model_catalog,
        )
    return body, effects


@router.put("/v1/tasks/{task}/handling", auth="browser", right="task:write", feature=TASK_HANDLING)
async def put_handling(context: Context, principal: CurrentPrincipal, task: str, body: HandlingBody) -> dict[str, Any]:
    user = cast(UUID, principal.principal_id)
    answer, effects = await asyncio.to_thread(put_task_handling, context, user, path_id(task), body.handling)
    effects.flush()
    return answer


def get_settings(context: HubContext, user: UUID, org: UUID) -> dict[str, Any]:
    """`GET /v1/orgs/{org}/task-handling` (module docstring)."""
    with context.pool.connection() as connection:
        rights.require(connection, user, rights.ORG_MEMBER, org_id=org)
        return settings.answer(connection, org)


@router.get(
    "/v1/orgs/{org}/task-handling",
    auth="browser",
    right="org:member",
    read_resource="org.task_handling",
    feature=TASK_HANDLING,
)
async def get_task_handling(context: Context, principal: CurrentPrincipal, org: str) -> dict[str, Any]:
    user = cast(UUID, principal.principal_id)
    return await asyncio.to_thread(get_settings, context, user, path_id(org))


def put_settings(context: HubContext, user: UUID, org: UUID, body: SettingsBody) -> dict[str, Any]:
    """`PUT /v1/orgs/{org}/task-handling` (module docstring) in one transaction."""
    with transaction(context.pool) as connection:
        rights.require(connection, user, rights.ORG_ADMIN, org_id=org, write=True)
        return settings.put(
            connection,
            org,
            user,
            body.model_dump(exclude={"default_modes"}),
            body.default_modes,
            now=context.clock(),
            catalog=context.config.model_catalog,
        )


@router.put("/v1/orgs/{org}/task-handling", auth="browser", right="org:admin", feature=TASK_HANDLING)
async def put_task_handling_settings(
    context: Context, principal: CurrentPrincipal, org: str, body: SettingsBody
) -> dict[str, Any]:
    user = cast(UUID, principal.principal_id)
    return await asyncio.to_thread(put_settings, context, user, path_id(org), body)
