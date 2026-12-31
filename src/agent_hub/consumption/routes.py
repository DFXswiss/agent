"""Routes of the consumption area (ADR-477, 03-api.md sections 4.11 and 4.11a).

- `GET /v1/tasks/{task}/consumption` (`task:read`): what the task has consumed (`agent_hub.consumption.read`).
  Whoever reads the task reads its consumption, in no other organization; an unknown, malformed or foreign task
  answers `404 not_found` alike. Read-logged by the pipeline (`read.task.consumption`). With `limit` at most that many
  sessions and work VMs beside the number of each; `GET /v1/tasks/{task}/consumption/sessions` and `.../workvms` answer
  the two lists page by page with their total (contracts/changes/LISTS-HUB-PARTS.md; `read.task.consumption.sessions`,
  `read.task.consumption.workvms`).
- `GET /v1/orgs/{org}/market-prices` (`org:admin`): the market price list of the USD equivalent
  (`agent_hub.consumption.prices`): every entry with its source, newest valid-from first, and per resource the entry
  in force now; with `before`, `limit` or `sort` one page of the entries and their total, with `sort=oldest` from the
  oldest valid-from on. The list is the platform's, the same for every organization; an admin of any organization reads
  it.
  Read-logged (`read.org.market_prices`). The operator changes it with `agent-hub consumption price add`.
"""

from __future__ import annotations

import asyncio
import re
from collections.abc import Callable
from typing import Any, cast
from uuid import UUID

from agent_hub.consumption import prices
from agent_hub.consumption.read import session_page, task_consumption, workvm_page
from agent_hub.db import snapshot
from agent_hub.errors import HubError
from agent_hub.events import paging, views
from agent_hub.events.routes import parse_count
from agent_hub.http.context import Context, CurrentPrincipal, HubContext
from agent_hub.http.routing import HubRouter
from agent_hub.orgs import rights
from agent_hub.workgroups.routes import path_id

router = HubRouter()
CURSOR_MAX = 256
"""The most characters of a cursor (`q_before` of contracts/common.json)."""


def _read(context: HubContext, user: UUID, task: UUID, read: Callable[[Any], dict[str, Any]]) -> dict[str, Any]:
    """`read(connection)` of a task the user reads: the consumption of the task from one snapshot.

    Its statements (the sessions' counters, the split per model, the measurements, the reservations) see the same
    commits, so a `usage` item committed meanwhile is in all or none of them and the split per model always adds up to
    the total."""

    def work(connection: Any) -> dict[str, Any]:
        found = connection.execute("SELECT wg_id FROM hub.task WHERE id = %s", (task,)).fetchone()
        if found is None:
            raise HubError("not_found")
        rights.require(connection, user, rights.TASK_READ, wg_id=found[0])
        return read(connection)

    return snapshot.read(context.pool, work)


_WORKVM = re.compile(r"wvm-[0-9a-f]{8}")


def _workvm_key(text: str) -> str:
    if _WORKVM.fullmatch(text) is None:
        raise ValueError("not a work VM")
    return text


def market_prices(connection: Any, now: Any) -> dict[str, Any]:
    """The answer of `GET /v1/orgs/{org}/market-prices` (module docstring)."""
    in_force = prices.current(connection, now)
    return {"currency": "USD", "prices": prices.entries(connection), "in_force": in_force}


def _window(before: str | None, limit: str | None, asked: views.View = views.PLAIN) -> paging.Window | None:
    """The page a request with a parameter asks for in the view `asked`, None without one. A `limit` longer than the
    largest one is refused before its conversion, which does not convert a text of thousands of digits, and so is a
    cursor longer than the contract allows before it is decoded: a deeply nested text would end the decoder with a
    RecursionError. The cursor names a resource of the price list."""
    if before is None and limit is None and not asked.named:
        return None
    if limit is not None and len(limit) > len(str(paging.LIST_MAX)):
        raise HubError("request_invalid")
    if before is not None and len(before) > CURSOR_MAX:
        raise HubError("request_invalid", detail={"pointers": ["/before"]})
    count = parse_count(limit, paging.LIST_DEFAULT, 1, paging.LIST_MAX)
    place = None if before is None else prices.decode_cursor(before, asked)
    return paging.Window(paged=True, limit=count, before=place)


def _prices(
    context: HubContext, user: UUID, org: UUID, window: paging.Window | None, asked: views.View
) -> dict[str, Any]:
    with context.pool.connection() as connection:
        rights.require(connection, user, rights.ORG_ADMIN, org_id=org)
        if window is not None:
            return {"currency": "USD", **prices.page(connection, context.clock(), window, asked)}
        return market_prices(connection, context.clock())


@router.get("/v1/tasks/{task}/consumption", auth="browser", right="task:read", read_resource="task.consumption")
async def get_task_consumption(
    context: Context, principal: CurrentPrincipal, task: str, *, limit: str | None = None
) -> dict[str, Any]:
    user, task_id = cast(UUID, principal.principal_id), path_id(task)
    rows = None if limit is None else paging.page(None, limit).limit
    return await asyncio.to_thread(
        _read, context, user, task_id, lambda connection: task_consumption(connection, task_id, context.clock(), rows)
    )


@router.get(
    "/v1/tasks/{task}/consumption/sessions",
    auth="browser",
    right="task:read",
    read_resource="task.consumption.sessions",
)
async def get_task_consumption_sessions(
    context: Context, principal: CurrentPrincipal, task: str, *, before: str | None = None, limit: str | None = None
) -> dict[str, Any]:
    user, task_id = cast(UUID, principal.principal_id), path_id(task)
    window = paging.page(before, limit, UUID)
    return await asyncio.to_thread(
        _read, context, user, task_id, lambda connection: session_page(connection, task_id, context.clock(), window)
    )


@router.get(
    "/v1/tasks/{task}/consumption/workvms",
    auth="browser",
    right="task:read",
    read_resource="task.consumption.workvms",
)
async def get_task_consumption_workvms(
    context: Context, principal: CurrentPrincipal, task: str, *, before: str | None = None, limit: str | None = None
) -> dict[str, Any]:
    user, task_id = cast(UUID, principal.principal_id), path_id(task)
    window = paging.page(before, limit, _workvm_key)
    return await asyncio.to_thread(
        _read, context, user, task_id, lambda connection: workvm_page(connection, task_id, window)
    )


@router.get("/v1/orgs/{org}/market-prices", auth="browser", right="org:admin", read_resource="org.market_prices")
async def get_market_prices(
    context: Context,
    principal: CurrentPrincipal,
    org: str,
    *,
    before: str | None = None,
    limit: str | None = None,
    sort: str | None = None,
) -> dict[str, Any]:
    user, asked = cast(UUID, principal.principal_id), views.view(sort)
    org_id, window = path_id(org), _window(before, limit, asked)
    return await asyncio.to_thread(_prices, context, user, org_id, window, asked)
