"""Routes of the GitHub budgets shared across the central executors (03-api.md sections 4.17 and 6.1, ADR-1051).

| Route | Right |
|---|---|
| `POST /v1/device/github-budgets` | `device`: platform devices only (the central executors, ADR-538) |
| `GET /v1/platform/github-budgets` | `platform:admin`: the view of every budget with its rates, holds and alarms |

**A report** (`POST /v1/device/github-budgets`, `contracts/api/device-github-budgets.request.json`): a central
executor's budgets - per identity and resource GitHub's last word to it and what it counted and held per lane since
its last report (`agent_runner.github.budgets`). An organization's device is refused `403 forbidden`: the view is the
platform's identities', and a device of an organization schedules on its own word (until D-538-1). The hub stores the
report (`store.record`, its own record, so the request's audit is the generic row) and answers the merged view of each
budget of the report with the floors of its lanes (`store.views`, `view.View.answer`), how long the device goes by it
(`valid_for`) and when it reports next (`next`). A budget the hub has no view of (only words of ended windows) is left
out of the answer.

**The platform's view** (`GET /v1/platform/github-budgets`): every budget a central executor reported within
`view.FRESH_S` - limit, remaining, reset, sessions, devices, the rates and floors of the lanes, the holds of the last
`view.HELD_S` and the two alarms (`low`, `person_held`). The same figures go to the operator's monitoring
(`agent_hub.storage.textfile`, rules `agent-hub-github-budget-low` and `agent-hub-github-budget-person-held`).
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Annotated, Any, cast
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from agent_hub.crypto.encoding import format_time
from agent_hub.db.pool import transaction
from agent_hub.device.keys import ActiveDevice, device_id
from agent_hub.errors import HubError
from agent_hub.github_budgets import store, view
from agent_hub.http.context import Context, CurrentPrincipal, HubContext
from agent_hub.http.routing import HubRouter
from agent_hub.models.dfx import platform_device
from agent_hub.platform.fleet import require_admin

router = HubRouter()
MAX_BUDGETS = 64
MAX_SESSIONS = 200
COUNT_MAX = 1_000_000_000
SECONDS_MAX = 2**40
Identity = Annotated[str, StringConstraints(pattern=r"^((account|installation|app):[0-9]{1,20}|key:[0-9a-f]{32})$")]
Resource = Annotated[str, StringConstraints(pattern=r"^[a-z_]{1,32}$")]
Session = Annotated[
    str, StringConstraints(pattern=r"^[0-9a-f]{8}-[0-9a-f]{4}-7[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$")
]
Count = Annotated[int, Field(ge=0, le=COUNT_MAX)]
Seconds = Annotated[int, Field(ge=0, le=SECONDS_MAX)]


class Lanes(BaseModel):
    """A figure per lane."""

    model_config = ConfigDict(extra="forbid", strict=True)
    write: Count
    read: Count
    background: Count


class BudgetItem(BaseModel):
    """One budget of a report."""

    model_config = ConfigDict(extra="forbid", strict=True)
    identity: Identity
    resource: Resource
    limit: Annotated[int, Field(ge=1, le=COUNT_MAX)]
    remaining: Count
    reset: Seconds
    seen: Seconds
    counted: Lanes
    held: Lanes
    longest: Lanes
    sessions: Annotated[list[Session], Field(max_length=MAX_SESSIONS)]


class ReportRequest(BaseModel):
    """Body of `POST /v1/device/github-budgets`."""

    model_config = ConfigDict(extra="forbid", strict=True)
    budgets: Annotated[list[BudgetItem], Field(min_length=1, max_length=MAX_BUDGETS)]


async def _in_transaction[T](context: HubContext, work: Callable[[Any], T]) -> T:
    def run() -> T:
        with transaction(context.pool) as connection:
            return work(connection)

    return await asyncio.to_thread(run)


def _item(found: BudgetItem) -> store.Item:
    return store.Item(
        identity=found.identity,
        resource=found.resource,
        limit=found.limit,
        remaining=found.remaining,
        reset=found.reset,
        seen=found.seen,
        counted=found.counted.model_dump(),
        held=found.held.model_dump(),
        longest=found.longest.model_dump(),
        sessions=tuple(found.sessions),
    )


@router.post("/v1/device/github-budgets", auth="device", right="device")
async def post_report(context: Context, principal: ActiveDevice, body: ReportRequest) -> dict[str, Any]:
    device, now = device_id(principal), context.clock()
    items = [_item(found) for found in body.budgets]
    names = {(item.identity, item.resource) for item in items}

    def work(connection: Any) -> list[view.View]:
        if not platform_device(connection, device):
            raise HubError("forbidden")
        store.record(connection, device, items, now)
        return store.views(connection, now, names)

    found = await _in_transaction(context, work)
    return {
        "budgets": [item.answer() for item in found],
        "valid_for": view.VALID_FOR_S,
        "next": view.NEXT_S,
    }


def shown(found: view.View) -> dict[str, Any]:
    """One budget of the platform's view (`contracts/api/platform-github-budgets.response.json`)."""
    return {
        "identity": found.identity,
        "resource": found.resource,
        "limit": found.limit,
        "remaining": found.remaining,
        "reset_at": format_time(datetime.fromtimestamp(found.reset, UTC)),
        "sessions": found.sessions,
        "devices": found.devices,
        "rates": {lane: round(found.rates.get(lane, 0.0)) for lane in view.LANES},
        "floors": dict(found.floors),
        "held": {lane: found.held.get(lane, 0) for lane in view.LANES},
        "longest": {lane: round(found.longest.get(lane, 0.0)) for lane in view.LANES},
        "low": found.low,
        "person_held": found.person_held,
    }


@router.get(
    "/v1/platform/github-budgets", auth="browser", right="platform:admin", read_resource="platform.github_budgets"
)
async def get_budgets(context: Context, principal: CurrentPrincipal) -> dict[str, Any]:
    user, now = cast(UUID, principal.principal_id), context.clock()

    def work(connection: Any) -> dict[str, Any]:
        require_admin(connection, user)
        return {"budgets": [shown(found) for found in store.views(connection, now)]}

    return await _in_transaction(context, work)
