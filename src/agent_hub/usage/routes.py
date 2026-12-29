"""`GET /v1/me/quotas` (03-api.md section 4.1): the subscription quota windows of the signed-in user.

`providers` names the quotas of the caller's own subscription of every registered kind, each with its provider
(`agent_hub.models.own_quotas`); it is whole in every answer. `quotas` and `unreadable` are the entry of the one kind
whose reading is kept with its owner, for older clients: the caller's own `quota_snapshot` rows (`owner_id` = the user),
newest fetch first (then by window name). With `before` or `limit` `quotas` is one page with `next_before` and `total`.
The read log row `read.me.quotas` is written by the
pipeline (`read_resource`). The request also binds the hub configuration for the budget hook and the `quota` handler
(`agent_hub.usage.binding`).
"""

from __future__ import annotations

import asyncio
from datetime import timedelta
from typing import Any, cast
from uuid import UUID

from agent_hub.crypto.encoding import parse_time
from agent_hub.events import ordered, paging
from agent_hub.http.context import Context, CurrentPrincipal, HubContext
from agent_hub.http.routing import HubRouter
from agent_hub.models.own_quotas import kept_with_owner, own_quotas
from agent_hub.usage import binding

router = HubRouter()


def my_quotas_state(context: HubContext, user_id: UUID) -> dict[str, Any]:
    """The answer without a page (module docstring)."""
    with context.pool.connection() as connection:
        providers = own_quotas(connection, user_id, context.clock())
    older = kept_with_owner(providers)
    return {"quotas": older["windows"], "unreadable": older["unreadable"], "providers": providers}


@router.get("/v1/me/quotas", auth="browser", right="user", read_resource="me.quotas")
async def get_my_quotas(
    context: Context, principal: CurrentPrincipal, before: str | None = None, limit: str | None = None
) -> dict[str, Any]:
    binding.bind(context.config)
    user = cast(UUID, principal.principal_id)
    size = ordered.size(limit)
    if before is not None:
        ordered.parsed(before, _PLACE)
    answer = await asyncio.to_thread(my_quotas_state, context, user)
    if before is not None or limit is not None:
        page = ordered.page(answer["quotas"], _place, _PLACE, before=before, limit=size)
        answer = {**answer, "quotas": page.rows, **page.extra()}
    return answer


_PLACE = (int, str)


def _place(item: dict[str, Any]) -> tuple[int, str]:
    """The place of a window of `quota_rows` in its order: the newest fetch first, then by the window's name."""
    return -((parse_time(item["fetched_at"]) - paging.EPOCH) // timedelta(milliseconds=1)), item["window"]
