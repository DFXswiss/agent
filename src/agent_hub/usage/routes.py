"""`GET /v1/me/quotas` (03-api.md section 4.1): the subscription quota windows of the signed-in user.

Only the caller's own `quota_snapshot` rows (`owner_id` = the user), newest fetch first (then by window name). With
`before` or `limit` one page of them with `next_before` and `total`. The read log row `read.me.quotas` is written by the
pipeline (`read_resource`). The request also binds the hub configuration for the budget hook and the `quota` handler
(`agent_hub.usage.binding`).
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
from agent_hub.usage import binding

router = HubRouter()


def my_quotas_state(context: HubContext, user_id: UUID) -> tuple[list[dict[str, Any]], datetime | None]:
    """The quota windows of the user and since when its subscription refuses the read (KOR-40), None if it does not."""
    with context.pool.connection() as connection:
        found = connection.execute("SELECT since FROM hub.quota_unreadable WHERE owner_id = %s", (user_id,)).fetchone()
    return my_quotas(context, user_id), None if found is None else found[0]


def my_quotas(context: HubContext, user_id: UUID) -> list[dict[str, Any]]:
    """The quota windows of the user (module docstring)."""
    with context.pool.connection() as connection:
        return quota_rows(connection, user_id)


def quota_rows(connection: Any, user_id: UUID) -> list[dict[str, Any]]:
    """The quota windows of the user in the caller's connection (also `GET /v1/orgs/{org}/quotas`, KOR-50)."""
    rows = connection.execute(
        'SELECT "window", used_percent, resets_at, severity, fetched_at, device_id FROM hub.quota_snapshot'
        ' WHERE owner_id = %s ORDER BY fetched_at DESC, "window"',
        (user_id,),
    ).fetchall()
    return [
        {
            "window": window,
            "used_percent": used,
            "resets_at": None if resets is None else format_time(resets),
            "severity": severity,
            "fetched_at": format_time(fetched),
            "device_id": str(device),
        }
        for window, used, resets, severity, fetched, device in rows
    ]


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
    """The place of a window of `quota_rows` in its order: the newest fetch first, then by the window's name."""
    return -((parse_time(item["fetched_at"]) - paging.EPOCH) // timedelta(milliseconds=1)), item["window"]
