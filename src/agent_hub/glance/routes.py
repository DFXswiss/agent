"""`GET /v1/tasks/{task}/glance` (`task:read`, feature `task_glance`; contracts/changes/TASK-GLANCE.md).

The task and its current state at a glance with its pull requests and their stages (`agent_hub.glance.read`), read
in one `REPEATABLE READ` transaction from the database, never from GitHub. `404 not_found` for an unknown task and for
one the caller may not read (`agent_hub.tasks.links.readable_task`), and for every task while the feature is off (the
route does not exist then).
"""

from __future__ import annotations

import asyncio
from typing import Any, cast
from uuid import UUID

from agent_hub.features import RECORDS_DECIDE, TASK_GLANCE
from agent_hub.glance import read
from agent_hub.http.context import Context, CurrentPrincipal, HubContext
from agent_hub.http.routing import HubRouter
from agent_hub.tasks.links import readable_task
from agent_hub.workgroups.routes import path_id

router = HubRouter()


def answer(context: HubContext, user: UUID, task_id: UUID) -> dict[str, Any]:
    """The answer for a user (module docstring)."""
    with context.pool.connection() as connection, connection.transaction():
        connection.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
        readable_task(connection, user, task_id)
        records = context.config.features.enabled(RECORDS_DECIDE)
        return {"glance": read.glance(connection, task_id, records=records)}


@router.get(
    "/v1/tasks/{task}/glance", auth="browser", right="task:read", read_resource="task.glance", feature=TASK_GLANCE
)
async def get_task_glance(context: Context, principal: CurrentPrincipal, task: str) -> dict[str, Any]:
    user = cast(UUID, principal.principal_id)
    return await asyncio.to_thread(answer, context, user, path_id(task))
