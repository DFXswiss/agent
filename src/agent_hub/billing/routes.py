"""Routes of the billing area (12-billing.md section 6, ADR-062 section 7).

- `GET /v1/orgs/{org}/billing` (`org:member`): balance, exhausted, the price list in force, the credit history (the
  newest `CREDITS` entries, `credits_truncated: true` when older ones exist) and the consumption per day, per workgroup
  and per person (`people`, `hub.charge_person_daily`) of the last 30 days (a share
  without workgroup - a per-device DFX key's spend no session reported, ADR-081 section 7 - counts in the days and as
  unattributed consumption, not in the workgroups); with `limit` at most that many rows of each list beside their
  totals, with `part` one page of one list (`agent_hub.billing.listing`);
- `GET /v1/workgroups/{wg}/charges` (`wg:read`): charges per task of the last 30 days;
- `GET /v1/tasks/{task}/charges` (`task:read`): charges per session and per person (`people`) of the task;
- `GET /v1/tasks/{task}/charges/people` (`task:read`): the people of these charges page by page
  (`agent_hub.billing.task_people`).

A credit entry of kind `referral` (ADR-1104) names the referred customers whose earnings it booked as
`referral.invite_ids`: the platform user invitations the receiving organization's user created and sees in the own
list of invitations - never the referred organizations, their members or their consumption.

`people` (KOR-46, ADR-083 section 2) is the consumption per person whose instruction caused it (the consumption item's
`triggered_by`), largest amount first; unattributed consumption is one entry with `user_id` null. Charges stay booked to
the organization: the breakdown changes neither the balance nor a booking.

The two charge lists are bounded (ADR-086 section 2, `agent_hub.events.paging`): without `before`/`limit` they answer
as before (the workgroup's tasks by total descending, the task's sessions by their first charge) cut at their cap
(`TASKS`, `SESSIONS`) with `truncated: true` when cut; with `before` and/or `limit` they answer one page (default 50,
max 200) newest first by the UUIDv7 ID of the task or session (its creation order, immutable while charges arrive,
so a page is stable) and `next_before`. The cursor is the opaque paging cursor with the ID as key and time 0. The
total is always that of the whole workgroup (30 days) or task. A page of a task's charges also names `total`, the number
of its sessions with charges, and `people_total`, the number of its people (contracts/changes/LISTS-HUB-PARTS.md); with
`people=<n>` its `people` are at most that many, the first ones of `GET /v1/tasks/{task}/charges/people`. The page, its
totals and the people come from one pass over the charges of the task.

Every consumption row (a day, a workgroup, a person, a task, a session) names `total_micro_usd`, its token plus its
runtime charges. The price list in force comes with `customer` (`prices.customer_prices`): the prices the
organization pays - per model USD per million input and output tokens times the factor of the platform access, and
USD per VM hour of each size without `default` - beside the operator's document `body`.

Amounts are micro-USD. Unknown, malformed and foreign IDs answer `404 not_found` alike; the reads are read-logged by
the pipeline (`read.org.billing`, `read.workgroup.charges`, `read.task.charges`). Nothing here changes credit: there
is no payment method and no top-up in the interface (the operator sets credit, `agent_hub.billing.cli`).
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from datetime import datetime
from typing import Any, cast
from uuid import UUID

from agent_hub.billing import binding, credit, listing, prices, task_people
from agent_hub.billing.listing import CHARGE_SUMS, CREDIT_COLUMNS, SUMS, credit_entry, people, since, sums
from agent_hub.billing.outbox import NO_WG
from agent_hub.crypto.encoding import format_time
from agent_hub.db import snapshot
from agent_hub.errors import HubError
from agent_hub.events import paging
from agent_hub.events.routes import parse_count
from agent_hub.events.totals import TOTAL_MAX
from agent_hub.http.context import Context, CurrentPrincipal, HubContext
from agent_hub.http.routing import HubRouter
from agent_hub.orgs import rights
from agent_hub.usage.budget import utc_day
from agent_hub.workgroups.routes import path_id

router = HubRouter()
CREDITS = 100
TASKS = 200
SESSIONS = paging.CAP_LARGE
_TASK_PAGE = (
    f"WITH g AS MATERIALIZED (SELECT GROUPING(session_id) AS per_person, session_id, triggered_by, {CHARGE_SUMS}"
    " FROM hub.charge WHERE task_id = %(task)s GROUP BY GROUPING SETS ((session_id), (triggered_by))),"
    " s AS (SELECT session_id AS id, tokens_usd, runtime_usd, tokens, runtime_ms FROM g WHERE per_person = 0)"
    " SELECT 0, p.id, p.tokens_usd, p.runtime_usd, p.tokens, p.runtime_ms"
    " FROM (SELECT * FROM s WHERE %(before)s::uuid IS NULL OR id < %(before)s::uuid"
    " ORDER BY id DESC LIMIT %(limit)s) p"
    " UNION ALL SELECT 1, NULL, count(*), coalesce(sum(tokens_usd + runtime_usd), 0), 0, 0 FROM s"
    " UNION ALL SELECT 2, triggered_by, tokens_usd, runtime_usd, tokens, runtime_ms FROM g WHERE per_person = 1"
)
"""The charges of a task per session and per person in one pass: the sessions of the page (0), the number of all of them
with their total (1) and every person (2)."""


def org_billing(connection: Any, org: UUID, now: datetime) -> dict[str, Any]:
    """The answer of `GET /v1/orgs/{org}/billing` (module docstring)."""
    version = prices.in_force(connection, now)
    first = utc_day(since(now))
    credits = connection.execute(
        f"SELECT {CREDIT_COLUMNS} FROM hub.credit_entry e WHERE e.org_id = %s ORDER BY e.n DESC LIMIT %s",
        (org, CREDITS + 1),
    ).fetchall()
    credits, cut = paging.cut(credits, CREDITS)
    days = connection.execute(
        f"SELECT day, {SUMS} FROM hub.charge_daily WHERE org_id = %s AND day >= %s GROUP BY day ORDER BY day",
        (org, first),
    ).fetchall()
    wgs = connection.execute(
        f"SELECT wg_id, {SUMS} FROM hub.charge_daily WHERE org_id = %s AND day >= %s AND wg_id <> %s GROUP BY wg_id"
        " ORDER BY wg_id",
        (org, first, NO_WG),
    ).fetchall()
    persons = connection.execute(
        f"SELECT user_id, {SUMS} FROM hub.charge_person_daily WHERE org_id = %s AND day >= %s GROUP BY user_id",
        (org, first),
    ).fetchall()
    balance = credit.balance(connection, org)
    return {
        "currency": prices.CURRENCY,
        "balance_micro_usd": balance,
        "exhausted": version is not None and balance <= 0,
        "billing_active": version is not None,
        "price_list": None
        if version is None
        else {
            "version": version.version,
            "valid_from": format_time(version.valid_from),
            "body": version.prices.document,
            "customer": prices.customer_prices(version.prices),
        },
        "credits": [credit_entry(row) for row in credits],
        "days": [{"day": day.isoformat(), **sums(row)} for day, *row in days],
        "workgroups": [{"wg_id": str(wg), **sums(row)} for wg, *row in wgs],
        "people": people(persons),
        **({"credits_truncated": True} if cut else {}),
    }


def _keyset(window: paging.Window, column: str, cap_order: str) -> tuple[str, str, dict[str, Any]]:
    """`(extra condition, order, parameters)` of a charge list read in `window` (module docstring)."""
    if not window.paged:
        return "", cap_order, {}
    if window.before is None:
        return "", f"{column} DESC", {}
    return f" AND {column} < %(before)s", f"{column} DESC", {"before": window.before[1]}


def _last(rows: list[Any], more: bool) -> tuple[datetime, str] | None:
    """The cursor key of the last row when more rows follow (its ID, time 0)."""
    return (paging.EPOCH, str(rows[-1][0])) if more else None


def wg_charges(connection: Any, wg: UUID, now: datetime, window: paging.Window) -> dict[str, Any]:
    """The answer of `GET /v1/workgroups/{wg}/charges` (module docstring)."""
    extra, order, params = _keyset(window, "task_id", "sum(amount_micro_usd) DESC, task_id")
    rows, more = paging.cut(
        connection.execute(
            f"SELECT task_id, {CHARGE_SUMS} FROM hub.charge WHERE wg_id = %(wg)s AND at >= %(since)s{extra}"
            f" GROUP BY task_id ORDER BY {order} LIMIT %(limit)s",
            {"wg": wg, "since": since(now), "limit": window.limit + 1, **params},
        ).fetchall(),
        window.limit,
    )
    total = connection.execute(
        "SELECT COALESCE(sum(amount_micro_usd), 0) FROM hub.charge_daily WHERE wg_id = %s AND day >= %s",
        (wg, utc_day(since(now))),
    ).fetchone()
    return {
        "tasks": [{"task_id": str(task), **sums(row)} for task, *row in rows],
        "total_micro_usd": int(cast(tuple[int], total)[0]),
        **window.extra(_last(rows, more)),
    }


def task_charges(connection: Any, task: UUID, window: paging.Window) -> dict[str, Any]:
    """The answer of `GET /v1/tasks/{task}/charges` (module docstring)."""
    extra, order, params = _keyset(window, "session_id", "min(at), session_id")
    rows, more = paging.cut(
        connection.execute(
            f"SELECT session_id, {CHARGE_SUMS} FROM hub.charge WHERE task_id = %(task)s{extra} GROUP BY session_id"
            f" ORDER BY {order} LIMIT %(limit)s",
            {"task": task, "limit": window.limit + 1, **params},
        ).fetchall(),
        window.limit,
    )
    total = connection.execute(
        "SELECT COALESCE(sum(amount_micro_usd), 0) FROM hub.charge WHERE task_id = %s", (task,)
    ).fetchone()
    persons = connection.execute(
        f"SELECT triggered_by, {CHARGE_SUMS} FROM hub.charge WHERE task_id = %s GROUP BY triggered_by", (task,)
    ).fetchall()
    return {
        "sessions": [{"session_id": str(session), **sums(row)} for session, *row in rows],
        "total_micro_usd": int(cast(tuple[int], total)[0]),
        "people": people(persons),
        **window.extra(_last(rows, more)),
    }


def task_page(connection: Any, task: UUID, window: paging.Window, shown: int | None) -> dict[str, Any]:
    """One page of the charges of a task with its totals, `shown` people at most (module docstring)."""
    values = {"task": task, "limit": window.limit + 1, "before": None if window.before is None else window.before[1]}
    found: tuple[list[Any], ...] = ([], [], [])
    for part, *row in connection.execute(_TASK_PAGE, values).fetchall():
        found[part].append(row)
    sessions, more = paging.cut(sorted(found[0], key=lambda row: row[0], reverse=True), window.limit)
    count, amount = found[1][0][1:3]
    return {
        "sessions": [{"session_id": str(session), **sums(tuple(row))} for session, *row in sessions],
        "total_micro_usd": int(amount),
        "people": people(found[2]) if shown is None else task_people.ordered(found[2])[:shown],
        **window.extra(_last(sessions, more)),
        "total": min(int(count), TOTAL_MAX + 1),
        "people_total": min(len(found[2]), TOTAL_MAX + 1),
    }


def _org(context: HubContext, user: UUID, org: UUID, asked: listing.Asked | None) -> dict[str, Any]:
    with context.pool.connection() as connection:
        rights.require(connection, user, rights.ORG_MEMBER, org_id=org)
        if asked is None:
            return org_billing(connection, org, context.clock())
        return listing.answer(connection, org, context.clock(), asked)


def _wg(context: HubContext, user: UUID, wg: UUID, window: paging.Window) -> dict[str, Any]:
    with context.pool.connection() as connection:
        rights.require(connection, user, rights.WG_READ, wg_id=wg)
        return wg_charges(connection, wg, context.clock(), window)


def _task(context: HubContext, user: UUID, task: UUID, read: Callable[[Any], dict[str, Any]]) -> dict[str, Any]:
    """`read(connection)` of a task the user reads, from one snapshot with its totals."""

    def work(connection: Any) -> dict[str, Any]:
        found = connection.execute("SELECT wg_id FROM hub.task WHERE id = %s", (task,)).fetchone()
        if found is None:
            raise HubError("not_found")
        rights.require(connection, user, rights.TASK_READ, wg_id=found[0])
        return read(connection)

    return snapshot.read(context.pool, work)


@router.get("/v1/orgs/{org}/billing", auth="browser", right="org:member", read_resource="org.billing")
async def get_org_billing(
    context: Context,
    principal: CurrentPrincipal,
    org: str,
    *,
    part: str | None = None,
    before: str | None = None,
    limit: str | None = None,
    sort: str | None = None,
) -> dict[str, Any]:
    binding.bind(context.config)
    user = cast(UUID, principal.principal_id)
    org_id, asked = path_id(org), listing.asked(part, before, limit, sort)
    return await asyncio.to_thread(_org, context, user, org_id, asked)


@router.get("/v1/workgroups/{wg}/charges", auth="browser", right="wg:read", read_resource="workgroup.charges")
async def get_wg_charges(
    context: Context, principal: CurrentPrincipal, wg: str, before: str | None = None, limit: str | None = None
) -> dict[str, Any]:
    user = cast(UUID, principal.principal_id)
    wg_id = path_id(wg)
    window = paging.window(before, limit, TASKS, UUID)
    return await asyncio.to_thread(_wg, context, user, wg_id, window)


@router.get("/v1/tasks/{task}/charges", auth="browser", right="task:read", read_resource="task.charges")
async def get_task_charges(
    context: Context,
    principal: CurrentPrincipal,
    task: str,
    before: str | None = None,
    limit: str | None = None,
    *,
    people: str | None = None,
) -> dict[str, Any]:
    user = cast(UUID, principal.principal_id)
    task_id = path_id(task)
    if people is None:
        shown, window = None, paging.window(before, limit, SESSIONS, UUID)
    else:  # a request that names it is paged
        if len(people) > len(str(paging.LIST_MAX)):
            raise HubError("request_invalid", detail={"pointers": ["/people"]})
        shown = parse_count(people, paging.LIST_DEFAULT, 1, paging.LIST_MAX)
        window = paging.page(before, limit, UUID)

    def read(connection: Any) -> dict[str, Any]:
        if window.paged:
            return task_page(connection, task_id, window, shown)
        return task_charges(connection, task_id, window)

    return await asyncio.to_thread(_task, context, user, task_id, read)


@router.get("/v1/tasks/{task}/charges/people", auth="browser", right="task:read", read_resource="task.charges.people")
async def get_task_charges_people(
    context: Context, principal: CurrentPrincipal, task: str, *, before: str | None = None, limit: str | None = None
) -> dict[str, Any]:
    user, task_id = cast(UUID, principal.principal_id), path_id(task)
    window = paging.page(before, limit, task_people.person_key)
    return await asyncio.to_thread(
        _task, context, user, task_id, lambda connection: task_people.page(connection, task_id, window)
    )
