"""Routes of the GitHub budgets shared across the central executors (03-api.md sections 4.17 and 6.1, ADR-1051).

| Route | Right |
|---|---|
| `POST /v1/device/github-budgets` | `device`: platform devices only (the central executors, ADR-538) |
| `GET /v1/platform/github-budgets` | `platform:admin`: the view of every budget with its rates, holds and alarms |
| `GET /v1/platform/github-capacity` | `platform:admin`: each budget's use per hour against its limit (ADR-1914) |
| `GET /v1/platform/github-capacity/breakdown` | `platform:admin`: one budget by endpoint, caller and task per hour |
| `GET /v1/platform/github-quota` | `platform:admin`: the share of the `core` quota left over time per identity |
| `GET /v1/platform/github-quota/identities` | `platform:admin`: every identity of it with its current share, in order |

**A report** (`POST /v1/device/github-budgets`, `contracts/api/device-github-budgets.request.json`): a central
executor's budgets - per identity and resource GitHub's last word to it and what it counted and held per lane since
its last report (`agent_runner.github.budgets`). An organization's device is refused `403 forbidden`: the view is the
platform's identities', and a device of an organization schedules on its own word (until D-538-1). The hub stores the
report (`store.record`, its own record, so the request's audit is the generic row) and answers the merged view of each
budget of the report with the floors of its lanes (`store.views`, `view.View.answer`) - the view of the window the
device's own scheduler goes by against it (`view.window_for`, from the report's own words) -, how long the device goes
by it (`valid_for`) and when it reports next (`next`). A budget the hub has no view of (only words of ended windows) is
left out of the answer. The report may name the events of the executor's Apps (`apps`) and the open pull requests per
GitHub owner (`owners`, the CI controller's); the hub keeps them (`store.record_apps`, `store.record_owners`) and
answers what each App lacks and how long each hooked owner's hooks have been silent (`view` module docstring, "Webhook
alarms").

**The platform's view** (`GET /v1/platform/github-budgets`): every budget a central executor reported within
`view.FRESH_S` - limit, remaining, reset, sessions, devices, the rates and floors of the lanes, the holds of the last
`view.HELD_S` and the two alarms (`low`, `person_held`). The same figures go to the operator's monitoring
(`agent_hub.storage.textfile`, rule `agent-hub-github-budget-low`; a hold is alarmed by the counter rules of ADR-1914,
`agent-hub-github-quota-wait` and `agent-hub-github-quota-wait-background`, `defects` module docstring).

**The capacity** (`GET /v1/platform/github-capacity?hours=<1-168>`, default 168; ADR-1914): per identity and resource
reported in the last `hours` hours, the summary (peak hour, 95th percentile hour, margin at the peak, hours with a hold
of a person lane, `over_target`) and every hour with its limit, use, margin and the counted and held requests and
longest hold per lane (`capacity` module docstring). The agent tool's `github capacity` prints it.

**The breakdown** (`GET /v1/platform/github-capacity/breakdown?identity=<id>&resource=<r>&hours=<1-24>&top=<1-25>`,
defaults `core`, 24 and 10; ADR-1914 addendum): one credential's requests per hour and over the window by outcome
(the savings of the response cache), the `top` endpoints, callers and tasks, the counted requests of no task and the
share of background work (`breakdown` module docstring). A report's `calls` and `session_calls` fill it (folded by
the job `github_budgets.fold`, `store.fold`); the answer to a report names `breakdown: true`, which tells the executor
to send them. The agent tool's `github capacity --identity <id>` prints it.

**The quota over time** (`GET /v1/platform/github-quota?range=<1h|5h|24h|7d|30d|90d>`, default `24h`): per identity with
its name the lowest share of the hourly `core` quota left in each step, the current figure and the held requests, and
for all identities the product of their free shares now, the ten scarcest identities (`overview`) and whether these
figures are the current ones (`kept`, `quota` module docstring). The section "GitHub quota" of the organization's page
and the agent tool's `github quota` show it.

**Its identities** (`GET /v1/platform/github-quota/identities?range=<as above>&sort=<scarcest|name>&after=<next_after>`,
defaults `24h` and `scarcest`): every identity of the period with its name and its current figure, in pages of
`quota.ROWS` in the order the job `github_budgets.quota` kept. The full list behind that section shows it. Every page of
one read is of one kept order, which `next_after` names; `409 conflict` once that order is no longer kept.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Annotated, Any, Literal, cast
from uuid import UUID

from fastapi import Query
from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

from agent_hub.crypto.encoding import format_time, parse_time
from agent_hub.crypto.errors import CryptoError
from agent_hub.db import snapshot
from agent_hub.db.pool import transaction
from agent_hub.device.keys import ActiveDevice, device_id
from agent_hub.errors import HubError
from agent_hub.github_budgets import breakdown, capacity, quota, store, view
from agent_hub.http.context import Context, CurrentPrincipal, HubContext
from agent_hub.http.routing import HubRouter
from agent_hub.models.dfx import PLATFORM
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


MAX_CALLS = 400
"""The breakdown items a report may carry in all its budgets together, and so in one (`agent_runner.github.budgets.
MAX_CALLS`): the fold writes them in one statement (`store.CALL_UPSERT`), which took less than 100 ms at this number
(ADR-1191; 3,200 took 126 ms on a work VM). Production reports about a dozen budgets with a few dozen labels each."""
MAX_SESSION_CALLS = 200
"""The session counts a report may carry in all its budgets together (`agent_runner.github.budgets.MAX_SESSION_CALLS`),
written in one statement as well (`store.TASK_UPSERT`)."""
Kind = Annotated[str, StringConstraints(pattern=r"^[a-z][a-z0-9_.]{0,63}$")]
Endpoint = Annotated[str, StringConstraints(pattern=r"^(GET|POST|PATCH|PUT|DELETE|HEAD) /[A-Za-z0-9_./{}*-]{0,200}$")]
Outcome = Literal["counted", "not_modified", "cached", "fresh", "coalesced", "batched"]


class CallItem(BaseModel):
    """The requests of one type of work, endpoint and outcome of a budget since the executor's last report."""

    model_config = ConfigDict(extra="forbid", strict=True)
    kind: Kind
    endpoint: Endpoint
    outcome: Outcome
    count: Annotated[int, Field(ge=1, le=COUNT_MAX)]


class SessionCall(BaseModel):
    """The counted requests of one session of a budget since the executor's last report."""

    model_config = ConfigDict(extra="forbid", strict=True)
    session: Session
    count: Annotated[int, Field(ge=1, le=COUNT_MAX)]


class BudgetItem(BaseModel):
    """One budget of a report; `calls` and `session_calls` only from an executor the hub told `breakdown` (ADR-1914)."""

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
    calls: Annotated[list[CallItem], Field(max_length=MAX_CALLS)] = []
    session_calls: Annotated[list[SessionCall], Field(max_length=MAX_SESSION_CALLS)] = []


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

    @model_validator(mode="after")
    def _breakdown_bounded(self) -> ReportRequest:
        """The breakdown of the whole report within `MAX_CALLS` labels and `MAX_SESSION_CALLS` session counts."""
        if sum(len(found.calls) for found in self.budgets) > MAX_CALLS:
            raise ValueError(f"a report carries at most {MAX_CALLS} calls in all its budgets")
        if sum(len(found.session_calls) for found in self.budgets) > MAX_SESSION_CALLS:
            raise ValueError(f"a report carries at most {MAX_SESSION_CALLS} session_calls in all its budgets")
        return self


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
        calls=tuple((call.kind, call.endpoint, call.outcome, call.count) for call in found.calls),
        session_calls=tuple((call.session, call.count) for call in found.session_calls),
    )


def _word(device: str, found: store.Item, now: datetime) -> view.Word:
    """A device's word of its report, received now (`view.window_for`)."""
    return view.Word(device, now.timestamp(), found.limit, found.remaining, float(found.reset), float(found.seen))


@router.post("/v1/device/github-budgets", auth="device", right="device")
async def post_report(context: Context, principal: ActiveDevice, body: ReportRequest) -> dict[str, Any]:
    device, now = device_id(principal), context.clock()
    items = [_item(found) for found in body.budgets]
    names = {(item.identity, item.resource) for item in items}
    # the device's own word of each budget, as its scheduler holds it: the last item of a name, as the device takes
    # the answer by name (`agent_runner.github.budgets.take`)
    own = {(item.identity, item.resource): _word(str(device), item, now) for item in items}
    apps = [(found.slug, tuple(found.events)) for found in body.apps]
    owners = [(found.owner, found.open) for found in body.owners]

    # only platform devices report: the kind read with the key, no further statement (`keys.resolve_device`)
    if principal.attributes.get("kind") != PLATFORM:
        raise HubError("forbidden")

    def work(connection: Any) -> dict[str, Any]:
        store.record(connection, device, items, now)
        store.record_apps(connection, device, apps, now)
        store.record_owners(connection, device, owners, now)
        return {
            "budgets": [item.answer() for item in store.views(connection, now, names, own)],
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
    return {**found, "valid_for": view.VALID_FOR_S, "next": view.NEXT_S, "breakdown": True}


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
        "floors": {lane: found.floors[lane] for lane in ("read", "background")},  # the lanes' floors, not `fair`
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
"""`hours` of `GET /v1/platform/github-capacity`: 1 to `capacity.MAX_HOURS` (168), without sign or leading zero; the
breakdown takes `DAY_PATTERN`."""
IDENTITY_PATTERN = r"^((account|installation|app):[0-9]{1,20}|key:[0-9a-f]{32})$"
RESOURCE_PATTERN = r"^[a-z_]{1,32}$"
DAY_PATTERN = r"^([1-9]|1[0-9]|2[0-4])$"
"""`hours` of the breakdown: 1 to `breakdown.MAX_HOURS` (24)."""
TOP_PATTERN = r"^([1-9]|1[0-9]|2[0-5])$"
"""`top` of the breakdown: 1 to `breakdown.MAX_TOP` (25)."""


def _part(found: breakdown.Part) -> dict[str, Any]:
    return {
        "outcomes": dict(found.outcomes),
        "saved": found.saved,
        "saved_share": found.saved_share,
        "background_share": found.background_share,
        "endpoints": [{"endpoint": r.name, "counted": r.counted, "total": r.total} for r in found.endpoints],
        "callers": [{"kind": r.name, "counted": r.counted, "total": r.total} for r in found.callers],
        "tasks": [{"task_id": task, "counted": calls} for task, calls in found.tasks],
        "untasked": found.untasked,
    }


@router.get(
    "/v1/platform/github-capacity/breakdown",
    auth="browser",
    right="platform:admin",
    read_resource="platform.github_capacity_breakdown",
)
async def get_capacity_breakdown(
    context: Context,
    principal: CurrentPrincipal,
    *,
    identity: Annotated[str, Query(pattern=IDENTITY_PATTERN)],
    resource: Annotated[str, Query(pattern=RESOURCE_PATTERN)] = "core",
    hours: Annotated[str | None, Query(pattern=DAY_PATTERN)] = None,
    top: Annotated[str | None, Query(pattern=TOP_PATTERN)] = None,
) -> dict[str, Any]:
    """The consumption of one GitHub credential by endpoint, caller and task per hour, its background share and its
    savings (ADR-1914 addendum, `breakdown` module docstring)."""
    user, now = cast(UUID, principal.principal_id), context.clock()
    count = breakdown.DEFAULT_HOURS if hours is None else int(hours)
    ranked = breakdown.DEFAULT_TOP if top is None else int(top)

    def work(connection: Any) -> dict[str, Any]:
        require_admin(connection, user)
        found = breakdown.read(connection, identity, resource, now=now, hours=count, top=ranked)
        return {
            "identity": identity,
            "resource": resource,
            "hours": count,
            "top": ranked,
            "total": _part(found.total),
            "by_hour": [{"hour": format_time(hour), **_part(part)} for hour, part in found.hours],
        }

    return await _in_transaction(context, work)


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


def row_shown(found: quota.Row) -> dict[str, Any]:
    """One identity with its name and its current figure (`contracts/api/platform-github-quota.response.json`)."""
    current = found.now
    return {
        "identity": found.identity,
        "kind": found.name.kind,
        "app": found.name.app,
        "account": found.name.account,
        "now": None
        if current is None
        else {
            "limit": current.limit,
            "remaining": current.remaining,
            "percent": current.percent,
            "reset_at": format_time(current.reset),
        },
    }


def line_shown(found: quota.Line) -> dict[str, Any]:
    """One identity of the quota over time (`contracts/api/platform-github-quota.response.json`)."""
    return {**row_shown(found.row), "held": found.held, "values": found.values}


def kept_shown(found: quota.Kept, now: datetime) -> dict[str, Any]:
    """Whether the kept figures are the current ones, when they were kept, until when that holds and what follows,
    beside the hub's clock `now`: a reader whose clock differs knows how long from the two."""
    return {
        "state": found.state,
        "as_of": None if found.as_of is None else format_time(found.as_of),
        "valid_until": None if found.until is None else format_time(found.until),
        "then": found.then,
        "read_at": format_time(now),
    }


def free_shown(found: quota.Free | None) -> dict[str, Any] | None:
    """The free share of all identities (`contracts/api/platform-github-quota.response.json`)."""
    if found is None:
        return None
    return {
        "limit": found.limit,
        "remaining": found.remaining,
        "percent": found.percent,
        "usable": found.usable,
        "live": found.live,
        "reset_at": format_time(found.reset),
    }


QuotaRange = Annotated[Literal["1h", "5h", "24h", "7d", "30d", "90d"], Query(alias="range")]
QuotaAfter = Annotated[str | None, Query(pattern=quota.CURSOR_PATTERN)]


async def _quota_read(context: HubContext, user: UUID, work: Callable[[Any], dict[str, Any]]) -> dict[str, Any]:
    """The answer of `work` for a platform admin, all of it from one snapshot; a page of an order that is no longer kept
    is `conflict`, and the client reads from the first page again, and a window that is none of its order's is
    `request_invalid`."""

    def checked(connection: Any) -> dict[str, Any]:
        require_admin(connection, user)
        return work(connection)

    try:
        return await asyncio.to_thread(snapshot.read, context.pool, checked)
    except quota.Gone:
        raise HubError("conflict") from None
    except quota.NoWindow:
        raise HubError("request_invalid", detail={"pointers": ["/to"]}) from None


@router.get("/v1/platform/github-quota", auth="browser", right="platform:admin", read_resource="platform.github_quota")
async def get_quota(
    context: Context,
    principal: CurrentPrincipal,
    range_id: QuotaRange = "24h",
    after: QuotaAfter = None,
    to: Annotated[str | None, Query(max_length=24)] = None,
) -> dict[str, Any]:
    """The share of the hourly `core` quota left over time, one line per GitHub identity, a page of them from `after`
    on in the window that ends at `to` (`quota` module docstring)."""
    user, now = cast(UUID, principal.principal_id), context.clock()
    try:
        end = None if to is None else parse_time(to)
    except CryptoError:
        raise HubError("request_invalid", detail={"pointers": ["/to"]}) from None

    def work(connection: Any) -> dict[str, Any]:
        found = quota.read(connection, range_id, now, None if after is None else quota.Cursor.of(after), end)
        return {
            "range": range_id,
            "from": format_time(found.start),
            "to": format_time(found.end),
            "step": found.step,
            "resource": quota.RESOURCE,
            "held": found.held,
            "scarcest": found.scarcest,
            "free": free_shown(found.free),
            "kept": kept_shown(found.overview.kept, now),
            "overview": {
                "identities": [row_shown(row) for row in found.overview.rows],
                "more": found.overview.following is not None,
            },
            "times": found.times,
            "lines": [line_shown(line) for line in found.lines],
            "next_after": None if found.following is None else str(found.following),
        }

    return await _quota_read(context, user, work)


@router.get(
    "/v1/platform/github-quota/identities",
    auth="browser",
    right="platform:admin",
    read_resource="platform.github_quota_identities",
)
async def get_quota_identities(
    context: Context,
    principal: CurrentPrincipal,
    range_id: QuotaRange = "24h",
    sort: Annotated[quota.Sort, Query()] = "scarcest",
    after: QuotaAfter = None,
) -> dict[str, Any]:
    """Every GitHub identity of the period with its current figure in the kept order, a page of them from `after` on
    (`quota` module docstring)."""
    user, now = cast(UUID, principal.principal_id), context.clock()

    def work(connection: Any) -> dict[str, Any]:
        found = quota.identities(connection, range_id, now, sort, None if after is None else quota.Cursor.of(after))
        return {
            "range": range_id,
            "sort": sort,
            "resource": quota.RESOURCE,
            "kept": kept_shown(found.kept, now),
            "identities": [row_shown(row) for row in found.rows],
            "next_after": None if found.following is None else str(found.following),
        }

    return await _quota_read(context, user, work)
