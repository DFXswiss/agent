"""`GET /v1/me/quotas` (03-api.md section 4.1): the subscription quota windows of the signed-in user.

`subscriptions` holds every own subscription of the caller by its record ID, of every provider in one form
(`agent_hub.subscriptions.ownquotas`, ADR-1892 section 6i): this is what a client reads.

`quotas` and `unreadable` stay for older clients: the reading of the one record a form without a record ID means, the
primary record of the kind `reported.kind_of(None)`, from `hub.subscription_quota` like every reading (ADR-1892 section
6g). Its windows are ordered by their name; every one names the fetch and the device of the reading. With `before` or
`limit` one page of them with `next_before` and `total`; `limit` alone also gives at most that many `subscriptions` with
`subscriptions_total`, and a later page (`before`) none. The read log row `read.me.quotas` is written by the pipeline
(`read_resource`). The request also binds the hub configuration for the budget hook and the `quota` handler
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
from agent_hub.subscriptions.ownquotas import own_quotas, windows_of
from agent_hub.subscriptions.reported import kind_of
from agent_hub.usage import binding
from agent_hub.usage.polling import subscription_kinds

router = HubRouter()
OWN_READING = (
    "SELECT q.windows, q.unreadable, COALESCE(q.unreadable_since, q.fetched_at), q.fetched_at, q.device_id"
    " FROM hub.credential c JOIN hub.subscription_quota q ON q.credential_id = c.id"
    " WHERE c.owner_id = %s AND c.kind = %s AND c.is_primary"
)
"""By the index `credential_owner_primary`, then the primary key of the readings."""


def my_quotas_state(
    context: HubContext, user_id: UUID, *, listed: bool = True
) -> tuple[list[dict[str, Any]], datetime | None, list[dict[str, Any]]]:
    """The quota windows of the form without an ID, since when that subscription refuses the read (KOR-40), None if it
    does not, and with `listed` the quotas of every own subscription."""
    with context.pool.connection() as connection:
        windows, since = quota_state(connection, user_id)
        kinds = subscription_kinds(context.config.features)
        return windows, since, own_quotas(connection, user_id, kinds) if listed else []


def quota_state(connection: Any, user_id: UUID) -> tuple[list[dict[str, Any]], datetime | None]:
    """The windows and the refusal of `my_quotas_state` in the caller's connection (also `GET /v1/orgs/{org}/quotas`,
    KOR-50)."""
    row = connection.execute(OWN_READING, (user_id, kind_of(None))).fetchone()
    if row is None:
        return [], None
    windows, unreadable, since, fetched, device = row
    if unreadable:
        return [], since
    return windows_of(windows, fetched, device), None


@router.get("/v1/me/quotas", auth="browser", right="user", read_resource="me.quotas")
async def get_my_quotas(
    context: Context, principal: CurrentPrincipal, before: str | None = None, limit: str | None = None
) -> dict[str, Any]:
    binding.bind(context.config)
    user = cast(UUID, principal.principal_id)
    size = ordered.size(limit)
    if before is not None:
        ordered.parsed(before, _PLACE)
    quotas, since, own = await asyncio.to_thread(my_quotas_state, context, user, listed=before is None)
    extra: dict[str, Any] = {}
    if before is None:
        extra = {"subscriptions": own}
        if limit is not None:
            extra = {"subscriptions": own[:size], "subscriptions_total": len(own)}
    if before is not None or limit is not None:
        page = ordered.page(quotas, _place, _PLACE, before=before, limit=size)
        quotas = page.rows
        extra |= page.extra()
    return {"quotas": quotas, "unreadable": None if since is None else {"since": format_time(since)}, **extra}


_PLACE = (int, str)


def _place(item: dict[str, Any]) -> tuple[int, str]:
    """The place of a window of `quota_state` in its order: the newest fetch first, then by the window's name."""
    return -((parse_time(item["fetched_at"]) - paging.EPOCH) // timedelta(milliseconds=1)), item["window"]
