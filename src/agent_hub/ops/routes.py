"""The route of the operations page (03-api.md section 4.17, 08-monitoring.md section 8, ADR-4753).

| Route | Right |
|---|---|
| `GET /v1/platform/operations` | `platform:admin` |

`order` is `state` (the worst first) or `kind`, `limit` at most `store.LISTED_MAX`. The answer comes from the stored
rows alone (`agent_hub.ops.store.read`): `as_of`, the number of items per colour as the writers kept it (`summary`, null
while none holds), the items in the asked order and whether more exist (`truncated`). Without the right it is
`403 forbidden` before anything of the items is read.
"""

from __future__ import annotations

import asyncio
from typing import Annotated, Any, Literal, cast
from uuid import UUID

from fastapi import Query

from agent_hub.db.pool import transaction
from agent_hub.http.context import Context, CurrentPrincipal
from agent_hub.http.routing import HubRouter
from agent_hub.ops import store
from agent_hub.platform.fleet import require_admin

router = HubRouter()


@router.get(
    "/v1/platform/operations", auth="browser", right="platform:admin", read_resource="platform.operations"
)
async def get_operations(
    context: Context,
    principal: CurrentPrincipal,
    order: Annotated[Literal["state", "kind"], Query()] = "state",
    limit: Annotated[int, Query(ge=1, le=store.LISTED_MAX)] = store.LISTED_MAX,
) -> dict[str, Any]:
    user, now = cast(UUID, principal.principal_id), context.clock()

    def work() -> dict[str, Any]:
        with transaction(context.pool) as connection:
            require_admin(connection, user)
            return store.read(connection, now, order=order, limit=limit)

    return await asyncio.to_thread(work)
