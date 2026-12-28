"""`GET /v1/me/quotas` (03-api.md section 4.1): the subscription quota windows of the signed-in user.

The route names no record, so it answers the newest reading of the caller's first-program subscription a form without an
ID means (`agent_hub.subscriptions.ownuse.unnamed`), its windows by name; every record's reading stands in
`GET /v1/me/subscriptions`. With `before` or `limit` one page of the windows with `next_before` and `total`. The read
log row `read.me.quotas` is written by the pipeline (`read_resource`). The request also binds the hub configuration
for the budget hook and the `quota` handler (`agent_hub.usage.binding`).
"""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta
from typing import Any, cast
from uuid import UUID

from agent_hub.credentials.records import subscription_kind
from agent_hub.crypto.encoding import format_time, parse_time
from agent_hub.events import ordered, paging
from agent_hub.http.context import Context, CurrentPrincipal, HubContext
from agent_hub.http.routing import HubRouter
from agent_hub.subscriptions import ownuse
from agent_hub.usage import binding

router = HubRouter()
READING = "SELECT windows, unreadable, fetched_at, device_id FROM hub.subscription_quota WHERE credential_id = %s"


def my_quotas_state(context: HubContext, user_id: UUID) -> tuple[list[dict[str, Any]], datetime | None]:
    """The quota windows of the user and since when its subscription refuses the read (KOR-40), None if it does not."""
    with context.pool.connection() as connection:
        return quota_state(connection, ownuse.unnamed(connection, user_id, subscription_kind(None)))


def quota_state(connection: Any, record: UUID | None) -> tuple[list[dict[str, Any]], datetime | None]:
    """The quota windows of the newest reading of `record` and since when the read is refused, None if it is not (also
    `GET /v1/orgs/{org}/quotas`, KOR-50); nothing without a record or a reading."""
    row = None if record is None else connection.execute(READING, (record,)).fetchone()
    if row is None:
        return [], None
    windows, unreadable, fetched, device = row
    if unreadable:
        return [], fetched
    read = {"fetched_at": format_time(fetched), "device_id": str(device)}
    return [
        {**{key: item[key] for key in ("window", "used_percent", "resets_at", "severity")}, **read}
        for item in sorted(windows or [], key=lambda item: str(item["window"]))
    ], None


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
