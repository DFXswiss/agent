"""Routes of the consumption area (ADR-477, 03-api.md sections 4.11 and 4.11a).

- `GET /v1/tasks/{task}/consumption` (`task:read`): what the task has consumed (`agent_hub.consumption.read`).
  Whoever reads the task reads its consumption, in no other organization; an unknown, malformed or foreign task
  answers `404 not_found` alike. Read-logged by the pipeline (`read.task.consumption`).
- `GET /v1/orgs/{org}/market-prices` (`org:admin`): the market price list of the USD equivalent
  (`agent_hub.consumption.prices`): every entry with its source, newest valid-from first, and per resource the entry
  in force now; with `before` or `limit` one page of the entries and their total. The list is the platform's, the same
  for every organization; an admin of any organization reads it.
  Read-logged (`read.org.market_prices`). The operator changes it with `agent-hub consumption price add`.
"""

from __future__ import annotations

import asyncio
from typing import Any, cast
from uuid import UUID

from agent_hub.consumption import prices
from agent_hub.consumption.read import task_consumption
from agent_hub.crypto.encoding import format_time
from agent_hub.errors import HubError
from agent_hub.events import paging
from agent_hub.http.context import Context, CurrentPrincipal, HubContext
from agent_hub.http.routing import HubRouter
from agent_hub.orgs import rights
from agent_hub.workgroups.routes import path_id

router = HubRouter()
CURSOR_MAX = 256
"""The most characters of a cursor (`q_before` of contracts/common.json)."""


def _read(context: HubContext, user: UUID, task: UUID) -> dict[str, Any]:
    """The consumption of the task from one snapshot: its statements (the sessions' counters, the split per model, the
    measurements, the reservations) see the same commits, so a `usage` item committed meanwhile is in all or none of
    them and the split per model always adds up to the total."""
    with context.pool.connection() as connection, connection.transaction():
        connection.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
        found = connection.execute("SELECT wg_id FROM hub.task WHERE id = %s", (task,)).fetchone()
        if found is None:
            raise HubError("not_found")
        rights.require(connection, user, rights.TASK_READ, wg_id=found[0])
        return task_consumption(connection, task, context.clock())


def market_prices(connection: Any, now: Any) -> dict[str, Any]:
    """The answer of `GET /v1/orgs/{org}/market-prices` (module docstring)."""
    found = prices.entries(connection)
    in_force: dict[str, int | None] = dict.fromkeys(prices.UNITS)
    for entry in sorted(found, key=lambda entry: entry["valid_from"]):
        if entry["valid_from"] <= format_time(now):
            in_force[entry["resource"]] = entry["price_id"]
    return {"currency": "USD", "prices": found, "in_force": in_force}


def _window(before: str | None, limit: str | None) -> paging.Window | None:
    """The page a request with a parameter asks for, None without one. A `limit` longer than the largest one is
    refused before its conversion, which does not convert a text of thousands of digits, and so is a cursor longer than
    the contract allows before it is decoded: a deeply nested text would end the decoder with a RecursionError. The
    cursor names a resource of the price list."""
    if before is None and limit is None:
        return None
    if limit is not None and len(limit) > len(str(paging.LIST_MAX)):
        raise HubError("request_invalid")
    if before is not None and len(before) > CURSOR_MAX:
        raise HubError("request_invalid", detail={"pointers": ["/before"]})
    return paging.window(before, limit, paging.LIST_MAX, _resource)


def _resource(text: str) -> str:
    if text not in prices.UNITS:
        raise ValueError("not a resource")
    return text


def _prices(context: HubContext, user: UUID, org: UUID, window: paging.Window | None) -> dict[str, Any]:
    with context.pool.connection() as connection:
        rights.require(connection, user, rights.ORG_ADMIN, org_id=org)
        if window is not None:
            return {"currency": "USD", **prices.page(connection, context.clock(), window)}
        return market_prices(connection, context.clock())


@router.get("/v1/tasks/{task}/consumption", auth="browser", right="task:read", read_resource="task.consumption")
async def get_task_consumption(context: Context, principal: CurrentPrincipal, task: str) -> dict[str, Any]:
    user = cast(UUID, principal.principal_id)
    return await asyncio.to_thread(_read, context, user, path_id(task))


@router.get("/v1/orgs/{org}/market-prices", auth="browser", right="org:admin", read_resource="org.market_prices")
async def get_market_prices(
    context: Context, principal: CurrentPrincipal, org: str, before: str | None = None, limit: str | None = None
) -> dict[str, Any]:
    user = cast(UUID, principal.principal_id)
    org_id, window = path_id(org), _window(before, limit)
    return await asyncio.to_thread(_prices, context, user, org_id, window)
