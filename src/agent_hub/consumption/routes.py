"""Routes of the consumption area (ADR-477, 03-api.md sections 4.11 and 4.11a).

- `GET /v1/tasks/{task}/consumption` (`task:read`): what the task has consumed (`agent_hub.consumption.read`).
  Whoever reads the task reads its consumption, in no other organization; an unknown, malformed or foreign task
  answers `404 not_found` alike. Read-logged by the pipeline (`read.task.consumption`).
- `GET /v1/orgs/{org}/market-prices` (`org:admin`): the market price list of the USD equivalent
  (`agent_hub.consumption.prices`): every entry with its source, newest valid-from first, and per resource the entry
  in force now. The list is the platform's, the same for every organization; an admin of any organization reads it.
  Read-logged (`read.org.market_prices`). The operator changes it with `agent-hub consumption price add`.
- `GET /v1/orgs/{org}/cost-warning` (`org:member`): the thresholds of the cost warning in force for the organization
  (`agent_hub.consumption.warning`), each with whether it is the platform's default. Read-logged
  (`read.org.cost_warning`).
- `PUT /v1/orgs/{org}/cost-warning` (`org:admin`): `{usd_micro, requests}`, each a positive integer or null (the
  default); answers the thresholds in force. A change is audited (`org.cost_warning {usd_micro, requests}`), a
  repetition without change is not.
"""

from __future__ import annotations

import asyncio
from typing import Any, cast
from uuid import UUID

from pydantic import Field

from agent_hub.audit.chain import AuditRow, append_audit
from agent_hub.audit.recorder import unchanged
from agent_hub.auth.fields import Strict
from agent_hub.consumption import prices, warning
from agent_hub.consumption.read import task_consumption
from agent_hub.crypto.encoding import format_time
from agent_hub.errors import HubError
from agent_hub.http.context import Context, CurrentPrincipal, HubContext
from agent_hub.http.routing import HubRouter
from agent_hub.orgs import rights
from agent_hub.workgroups.routes import path_id

router = HubRouter()
WARNING_ACTION = "org.cost_warning"


class CostWarningBody(Strict):
    """`PUT /v1/orgs/{org}/cost-warning` (`contracts/api/org-cost-warning-put.request.json`)."""

    usd_micro: int | None = Field(ge=1, le=1_000_000_000_000)
    requests: int | None = Field(ge=1, le=1_000_000_000)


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


def _prices(context: HubContext, user: UUID, org: UUID) -> dict[str, Any]:
    with context.pool.connection() as connection:
        rights.require(connection, user, rights.ORG_ADMIN, org_id=org)
        return market_prices(connection, context.clock())


@router.get("/v1/tasks/{task}/consumption", auth="browser", right="task:read", read_resource="task.consumption")
async def get_task_consumption(context: Context, principal: CurrentPrincipal, task: str) -> dict[str, Any]:
    user = cast(UUID, principal.principal_id)
    return await asyncio.to_thread(_read, context, user, path_id(task))


@router.get("/v1/orgs/{org}/market-prices", auth="browser", right="org:admin", read_resource="org.market_prices")
async def get_market_prices(context: Context, principal: CurrentPrincipal, org: str) -> dict[str, Any]:
    user = cast(UUID, principal.principal_id)
    return await asyncio.to_thread(_prices, context, user, path_id(org))


def _limits(context: HubContext, user: UUID, org: UUID) -> dict[str, Any]:
    with context.pool.connection() as connection:
        rights.require(connection, user, rights.ORG_MEMBER, org_id=org)
        return warning.limits(connection, org).json()


def _set_limits(context: HubContext, user: UUID, org: UUID, body: CostWarningBody) -> dict[str, Any]:
    now = context.clock()
    with context.pool.connection() as connection, connection.transaction():
        rights.require(connection, user, rights.ORG_ADMIN, org_id=org, write=True)
        if warning.set_limits(connection, org, usd_micro=body.usd_micro, requests=body.requests, user=user, now=now):
            append_audit(
                connection,
                AuditRow(
                    at=now,
                    actor_kind="user",
                    actor_id=user,
                    action=WARNING_ACTION,
                    result="ok",
                    org_id=org,
                    target_kind="org",
                    target_id=str(org),
                    detail={"usd_micro": body.usd_micro, "requests": body.requests},
                ),
            )
        else:
            unchanged()
        return warning.limits(connection, org).json()


@router.get("/v1/orgs/{org}/cost-warning", auth="browser", right="org:member", read_resource="org.cost_warning")
async def get_cost_warning(context: Context, principal: CurrentPrincipal, org: str) -> dict[str, Any]:
    user = cast(UUID, principal.principal_id)
    return await asyncio.to_thread(_limits, context, user, path_id(org))


@router.put("/v1/orgs/{org}/cost-warning", auth="browser", right="org:admin")
async def put_cost_warning(
    context: Context, principal: CurrentPrincipal, org: str, body: CostWarningBody
) -> dict[str, Any]:
    user = cast(UUID, principal.principal_id)
    return await asyncio.to_thread(_set_limits, context, user, path_id(org), body)
