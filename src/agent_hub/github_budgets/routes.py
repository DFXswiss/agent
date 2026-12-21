"""Routes of the GitHub budgets shared across the central executors (03-api.md sections 4.17 and 6.1, ADR-1051).

| Route | Right |
|---|---|
| `POST /v1/device/github-budgets` | `device`: platform devices only (the central executors, ADR-538) |
| `GET /v1/platform/github-budgets` | `platform:admin`: the view of every budget with its rates, holds and alarms |
| `GET /v1/platform/github-capacity` | `platform:admin`: each budget's consumption per hour against its limit (ADR-1914) |

**A report** (`POST /v1/device/github-budgets`, `contracts/api/device-github-budgets.request.json`): a central
executor's budgets - per identity and resource GitHub's last word to it and what it counted and held per lane since
its last report (`agent_runner.github.budgets`). An organization's device is refused `403 forbidden`: the view is the
platform's identities', and a device of an organization schedules on its own word (until D-538-1). The hub stores the
report (`store.record`, its own record, so the request's audit is the generic row) and answers the merged view of each
budget of the report with the floors of its lanes (`store.views`, `view.View.answer`), how long the device goes by it
(`valid_for`) and when it reports next (`next`). A budget the hub has no view of (only words of ended windows) is left
out of the answer. The report may name the events of the executor's Apps (`apps`) and the open pull requests per
GitHub owner (`owners`, the CI controller's); the hub keeps them (`store.record_apps`, `store.record_owners`) and
answers what each App lacks and how long each hooked owner's hooks have been silent (`view` module docstring, "Webhook
alarms").

**The platform's view** (`GET /v1/platform/github-budgets`): every budget a central executor reported within
`view.FRESH_S` - limit, remaining, reset, sessions, devices, the rates and floors of the lanes, the holds of the last
`view.HELD_S` and the two alarms (`low`, `person_held`). The same figures go to the operator's monitoring
(`agent_hub.storage.textfile`, rules `agent-hub-github-budget-low` and `agent-hub-github-budget-person-held`).

**The capacity** (`GET /v1/platform/github-capacity?hours=<1-168>`, default 168; ADR-1914): per identity and resource
reported in the last `hours` hours, the summary (peak hour, 95th percentile hour, margin at the peak, hours with a hold
of a person lane, `over_target`) and every hour with its limit, use, margin and the counted and held requests and
longest hold per lane (`capacity` module docstring). The agent tool's `github capacity` prints it.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Annotated, Any, cast
from uuid import UUID

from fastapi import Query
from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from agent_hub.crypto.encoding import format_time
from agent_hub.db.pool import transaction
from agent_hub.device.keys import ActiveDevice, device_id
from agent_hub.errors import HubError
from agent_hub.github_budgets import capacity, store, view
from agent_hub.http.context import Context, CurrentPrincipal, HubContext
from agent_hub.http.routing import HubRouter
from agent_hub.models.dfx import platform_device
from agent_hub.platform.fleet import require_admin

router = HubRouter()
MAX_BUDGETS = 64
MAX_SESSIONS = 200
COUNT_MAX = 1_000_000_000
TIMESTAMP_MAX = 4_102_444_800
"""The latest `reset` and `seen` a report may name: 2100-01-01T00:00:00Z. GitHub's reset is at most an hour ahead; a
later time is no word of GitHub, and one beyond the dates Python and the database hold (year 9999) would fail the
store instead of the request."""
MAX_APPS = 20
MAX_EVENTS = 100
MAX_OWNERS = 100
Identity = Annotated[str, StringConstraints(pattern=r"^((account|installation|app):[0-9]{1,20}|key:[0-9a-f]{32})$")]
Resource = Annotated[str, StringConstraints(pattern=r"^[a-z_]{1,32}$")]
Session = Annotated[
    str, StringConstraints(pattern=r"^[0-9a-f]{8}-[0-9a-f]{4}-7[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$")
]
Count = Annotated[int, Field(ge=0, le=COUNT_MAX)]
Timestamp = Annotated[int, Field(ge=0, le=TIMESTAMP_MAX)]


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
    reset: Timestamp
    seen: Timestamp
    counted: Lanes
    held: Lanes
    longest: Lanes
    sessions: Annotated[list[Session], Field(max_length=MAX_SESSIONS)]


Event = Annotated[str, StringConstraints(pattern=r"^[a-z_]{1,64}$")]


class AppItem(BaseModel):
    """The events a GitHub App sends, as `GET /app` named them to the executor."""

    model_config = ConfigDict(extra="forbid", strict=True)
    slug: Annotated[str, StringConstraints(pattern=r"^[a-z0-9][a-z0-9-]{0,33}$")]
    events: Annotated[list[Event], Field(max_length=MAX_EVENTS)]


class OwnerItem(BaseModel):
    """The open pull requests of a GitHub owner the executor follows."""

    model_config = ConfigDict(extra="forbid", strict=True)
    owner: Annotated[str, StringConstraints(pattern=r"^[a-z0-9][a-z0-9-]{0,38}$")]
    open: Count


class ReportRequest(BaseModel):
    """Body of `POST /v1/device/github-budgets`."""

    model_config = ConfigDict(extra="forbid", strict=True)
    budgets: Annotated[list[BudgetItem], Field(max_length=MAX_BUDGETS)]
    apps: Annotated[list[AppItem], Field(max_length=MAX_APPS)] = []
    owners: Annotated[list[OwnerItem], Field(max_length=MAX_OWNERS)] = []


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
    apps = [(found.slug, tuple(found.events)) for found in body.apps]
    owners = [(found.owner, found.open) for found in body.owners]

    def work(connection: Any) -> dict[str, Any]:
        if not platform_device(connection, device):
            raise HubError("forbidden")
        store.record(connection, device, items, now)
        store.record_apps(connection, device, apps, now)
        store.record_owners(connection, device, owners, now)
        return {
            "budgets": [item.answer() for item in store.views(connection, now, names)],
            "apps": [
                {"slug": slug, "missing": missing}
                for slug, missing in store.apps(connection, now, [a[0] for a in apps])
            ],
            "owners": [
                {"owner": owner, "silent_s": seconds, "silent": view.silent(now.timestamp() - seconds, now.timestamp())}
                for owner, _count, seconds in store.owners(connection, now, [o[0] for o in owners])
            ],
        }

    found = await _in_transaction(context, work)
    return {**found, "valid_for": view.VALID_FOR_S, "next": view.NEXT_S}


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
        wall = now.timestamp()
        return {
            "budgets": [shown(found) for found in store.views(connection, now)],
            "apps": [{"slug": slug, "missing": missing} for slug, missing in store.apps(connection, now)],
            "owners": [
                {"owner": owner, "open": count, "silent_s": seconds, "silent": view.silent(wall - seconds, wall)}
                for owner, count, seconds in store.owners(connection, now)
            ],
        }

    return await _in_transaction(context, work)


HOURS_PATTERN = r"^([1-9]|[1-9][0-9]|1[0-5][0-9]|16[0-8])$"
"""`hours` of `GET /v1/platform/github-capacity`: 1 to `capacity.MAX_HOURS` (168), without sign or leading zero."""


def _lanes(values: dict[str, int]) -> dict[str, int]:
    return {lane: int(values.get(lane, 0)) for lane in view.LANES}


def hour_shown(found: capacity.Hour) -> dict[str, Any]:
    """One hour of a budget (`contracts/api/platform-github-capacity.response.json`)."""
    return {
        "hour": format_time(found.at),
        "limit": found.limit,
        "used": found.used,
        "share": found.share,
        "margin": found.margin,
        "margin_share": capacity.share(found.margin, found.limit),
        "counted": _lanes(found.counted),
        "held": _lanes(found.held),
        "longest": _lanes(found.longest),
    }


def capacity_shown(found: capacity.Budget) -> dict[str, Any]:
    """One budget of the capacity view with its summary and its hours."""
    summary = found.summary
    return {
        "identity": found.identity,
        "resource": found.resource,
        "limit": found.limit,
        "summary": {
            "hours": summary.hours,
            "peak_hour": format_time(summary.peak_hour),
            "peak_used": summary.peak_used,
            "peak_share": summary.peak_share,
            "p95_used": summary.p95_used,
            "p95_share": summary.p95_share,
            "margin_at_peak": summary.margin_at_peak,
            "margin_at_peak_share": summary.margin_at_peak_share,
            "person_held_hours": summary.person_held_hours,
            "held": _lanes(summary.held),
            "over_target": summary.over_target,
        },
        "hours": [hour_shown(item) for item in found.hours],
        "limits": [{"at": format_time(at), "limit": limit} for at, limit in found.limits],
    }


@router.get(
    "/v1/platform/github-capacity", auth="browser", right="platform:admin", read_resource="platform.github_capacity"
)
async def get_capacity(
    context: Context, principal: CurrentPrincipal, hours: Annotated[str | None, Query(pattern=HOURS_PATTERN)] = None
) -> dict[str, Any]:
    """The consumption of every GitHub credential per hour against its limit, and its margin (ADR-1914,
    `capacity` module docstring)."""
    user, now = cast(UUID, principal.principal_id), context.clock()
    count = capacity.DEFAULT_HOURS if hours is None else int(hours)

    def work(connection: Any) -> dict[str, Any]:
        require_admin(connection, user)
        return {
            "hours": count,
            "target_share": capacity.TARGET_SHARE,
            "budgets": [capacity_shown(found) for found in capacity.budgets(connection, now, count)],
        }

    return await _in_transaction(context, work)
