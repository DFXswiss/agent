"""Route of the consumption area (ADR-477, 03-api.md section 4.11).

`GET /v1/tasks/{task}/consumption` (`task:read`): what the task has consumed (`agent_hub.consumption.read`). Whoever
reads the task reads its consumption, in no other organization; an unknown, malformed or foreign task answers
`404 not_found` alike. The read is read-logged by the pipeline (`read.task.consumption`).
"""

from __future__ import annotations

import asyncio
from typing import Any, cast
from uuid import UUID

from agent_hub.consumption.read import task_consumption
from agent_hub.errors import HubError
from agent_hub.http.context import Context, CurrentPrincipal, HubContext
from agent_hub.http.routing import HubRouter
from agent_hub.orgs import rights
from agent_hub.workgroups.routes import path_id

router = HubRouter()


def _read(context: HubContext, user: UUID, task: UUID) -> dict[str, Any]:
    with context.pool.connection() as connection:
        found = connection.execute("SELECT wg_id FROM hub.task WHERE id = %s", (task,)).fetchone()
        if found is None:
            raise HubError("not_found")
        rights.require(connection, user, rights.TASK_READ, wg_id=found[0])
        return task_consumption(connection, task, context.clock())


@router.get("/v1/tasks/{task}/consumption", auth="browser", right="task:read", read_resource="task.consumption")
async def get_task_consumption(context: Context, principal: CurrentPrincipal, task: str) -> dict[str, Any]:
    user = cast(UUID, principal.principal_id)
    return await asyncio.to_thread(_read, context, user, path_id(task))
