"""`GET /v1/me/quotas` (03-api.md section 4.1): the subscription quota windows of the signed-in user.

Only the caller's own reading: that of the one record a form without a record ID means, the primary record of the kind
`reported.kind_of(None)`, from `hub.subscription_quota` like every reading (ADR-1892 section 6g). Its windows are
ordered by their name; every one names the fetch and the device of the reading. With `before` or `limit` one page of
them with `next_before` and `total`. The read log row `read.me.quotas` is written by the pipeline (`read_resource`). The
request also binds the hub configuration for the budget hook and the `quota` handler (`agent_hub.usage.binding`).
"""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta
from typing import Any, cast
from uuid import UUID

from agent_hub.crypto.encoding import format_time, parse_time
from agent_hub.events import ordered, paging
from agent_hub.http.context import Context, CurrentPrincipal, HubContext
from agent_hub.http.routing import HubRouter
from agent_hub.subscriptions.reported import kind_of
from agent_hub.usage import binding

router = HubRouter()
OWN_READING = (
    "SELECT q.windows, q.unreadable, COALESCE(q.unreadable_since, q.fetched_at), q.fetched_at, q.device_id"
    " FROM hub.credential c JOIN hub.subscription_quota q ON q.credential_id = c.id"
    " WHERE c.owner_id = %s AND c.kind = %s AND c.is_primary"
)
"""By the index `credential_owner_primary`, then the primary key of the readings."""
WINDOW = ("window", "used_percent", "resets_at", "severity")


def my_quotas_state(context: HubContext, user_id: UUID) -> tuple[list[dict[str, Any]], datetime | None]:
    """The quota windows of the user and since when its subscription refuses the read (KOR-40), None if it does not."""
    with context.pool.connection() as connection:
        return quota_state(connection, user_id)


def quota_state(connection: Any, user_id: UUID) -> tuple[list[dict[str, Any]], datetime | None]:
    """`my_quotas_state` in the caller's connection (also `GET /v1/orgs/{org}/quotas`, KOR-50)."""
    row = connection.execute(OWN_READING, (user_id, kind_of(None))).fetchone()
    if row is None:
        return [], None
    windows, unreadable, since, fetched, device = row
    if unreadable:
        return [], since
    read = {"fetched_at": format_time(fetched), "device_id": str(device)}
    ordered_windows = sorted(windows, key=lambda item: str(item["window"]))
    return [{**{key: item.get(key) for key in WINDOW}, **read} for item in ordered_windows], None


@router.get("/v1/me/quotas", auth="browser", right="user", read_resource="me.quotas")
async def get_my_quotas(
    context: Context, principal: CurrentPrincipal, before: str | None = None, limit: str | None = None
) -> dict[str, Any]:
    binding.bind(context.config)
    user = cast(UUID, principal.principal_id)
    size = ordered.size(limit)
    if before is not None:
        ordered.parsed(before, _PLACE)
    quotas, since = await asyncio.to_thread(my_quotas_state, context, user)
    extra: dict[str, Any] = {}
    if before is not None or limit is not None:
        page = ordered.page(quotas, _place, _PLACE, before=before, limit=size)
        quotas, extra = page.rows, page.extra()
    return {"quotas": quotas, "unreadable": None if since is None else {"since": format_time(since)}, **extra}


_PLACE = (int, str)


def _place(item: dict[str, Any]) -> tuple[int, str]:
    """The place of a window of `quota_state` in its order: the newest fetch first, then by the window's name."""
    return -((parse_time(item["fetched_at"]) - paging.EPOCH) // timedelta(milliseconds=1)), item["window"]
