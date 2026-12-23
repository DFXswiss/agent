"""The operator's view of the ledger of GitHub's deliveries (03-api.md section 4.17, ADR-2032 S1).

| Route | Right |
|---|---|
| `GET /v1/platform/github-mirror` | `platform:admin`, behind the switch `github_delivery_ledger` |

The answer (`view`, three keyed statements of `store` and two bounded ones of `askstore`, nothing read at GitHub):
`as_of`, the hub's time; the newest stored delivery's arrival (`newest_delivery_at`); per hook (`store.health`, at most
`store.MAX_HOOKS`) its kind, `healthy` and the `reasons` it is not, how far its list was compared (`compared_through`,
`compared_at`), whether a walk is in progress, its last answered list request, its last failure, an import it asked for
and its open gaps by reason, and since S1c its redelivery state (`redelivery`: `address`, `ours` or `foreign_address` as
GitHub last named the hook's address, and `held_until` while a rate limit, refusal or GitHub error holds its asks); the
newest open gaps of every hook (`gaps`, at most `store.MAX_GAPS`, `truncated` when older ones were left out), each with
GitHub's recorded answer of the route (`http_status`), the redeliveries asked for it (`asks`) and when the next one is
due (`ask_at`, absent when none will be asked); the redelivery budget of each identity (`budgets`: its hour and the asks
of this and the last hour) and each organization's read of its webhooks (`owner_hooks`: listed, posting here, followed,
`cut` when more pages existed than the cap, `error`). A hook is healthy when its list was compared within
`ledger.COMPARED_SECONDS` (signal 1 of the plan's section 5.1), no list request failed since, no gap is open, no import
was asked for within `ledger.IMPORT_SECONDS` and the last pass had a reading of the App's budget; the reasons are
`not_compared`, `list_failed`, `missing` (open `failed` gaps), `signature` (open `signature` gaps: the hook's secret is
wrong), `unstored` (open gaps of deliveries GitHub lists as answered `2XX` that the hub does not hold), `import` and
`budget_unknown`. The other signals of section 5.1 (the lag by event time, the echo of own writes) come with later
packages and are not part of it.

While the switch `github_mirror` is on as well, the answer carries the figures of the mirror's projector and comparison
as `mirror` (ADR-2032 S3a, `agent_hub.ghmirror.figures.Figures.as_dict`, two more statements: the projector's
position by key and the running totals of `hub.gh_total`, at most `ghmirror.totals.ROWS_MAX` rows - no row of the
counted tables is read, whatever they hold): its position, how many stored deliveries it is behind
and the age of the oldest of them, its outcomes by name (at most `figures.MAX_DELIVERIES`, `deliveries_truncated`),
its ties by table, the open reasons, the current differences and those counted so far by subject and cause, and the
state of a rebuild. While `github_mirror` is off the key is absent and no statement of the mirror runs, as the answer
leaves out every value it does not have (`newest_delivery_at`).

An open gap closes `stored` when its delivery arrives: through the hub's own redelivery while the switch
`github_delivery_redelivery` is on (S1c, `agent_hub.deliveryledger.redelivery`), or a person's redelivery from
GitHub's list (GitHub sends a failed delivery once and does not retry it); else `expired` after GitHub's three days.
A hook that lists more than one page a pass while the App's budget has no reading shows `budget_unknown`
and falls behind (`not_compared`).
"""

from __future__ import annotations

import asyncio
from datetime import datetime
from typing import Any, cast
from uuid import UUID

from agent_hub.crypto.encoding import format_time
from agent_hub.db.pool import transaction
from agent_hub.deliveryledger import askstore, ledger, store
from agent_hub.features import GITHUB_DELIVERY_LEDGER, GITHUB_MIRROR
from agent_hub.ghmirror import figures
from agent_hub.http.context import Context, CurrentPrincipal
from agent_hub.http.routing import HubRouter
from agent_hub.platform.fleet import require_admin

router = HubRouter()


def hook_item(item: store.Health, now: datetime) -> dict[str, Any]:
    """One hook of the answer (module docstring)."""
    reasons = ledger.reasons_of(item, now)
    found: dict[str, Any] = {
        "hook": item.hook,
        "kind": item.kind,
        "healthy": not reasons,
        "reasons": reasons,
        "walking": item.walking,
        "open": {"failed": item.open_failed, "signature": item.open_signature, "unstored": item.open_unstored},
    }
    for name, value in (
        ("compared_through", item.compared_through),
        ("compared_at", item.compared_at),
        ("listed_at", item.listed_at),
    ):
        if value is not None:
            found[name] = format_time(value)
    if item.error is not None and item.error_at is not None:
        found["error"] = {"code": item.error, "at": format_time(item.error_at)}
    if item.import_reason is not None and item.import_at is not None:
        found["import"] = {"reason": item.import_reason, "at": format_time(item.import_at)}
    redelivery: dict[str, Any] = {}
    if item.address_state is not None:
        redelivery["address"] = item.address_state
    if item.ask_hold_until is not None and item.ask_hold_until > now:
        redelivery["held_until"] = format_time(item.ask_hold_until)
    if redelivery:
        found["redelivery"] = redelivery
    return found


def gap_item(gap: dict[str, Any]) -> dict[str, Any]:
    found = {name: value for name, value in gap.items() if value is not None}
    found["delivered_at"] = format_time(gap["delivered_at"])
    found["listed_at"] = format_time(gap["listed_at"])
    if gap["ask_at"] is not None:
        found["ask_at"] = format_time(gap["ask_at"])
    return found


def owner_item(item: dict[str, Any]) -> dict[str, Any]:
    """One organization's read of its webhooks (module docstring)."""
    found = {name: value for name, value in item.items() if value is not None}
    found["read_at"] = format_time(item["read_at"])
    return found


def view(connection: Any, now: datetime, *, mirror: bool = False) -> dict[str, Any]:
    """The answer of the route (module docstring); `mirror`: the switch `github_mirror` is on."""
    hooks = store.health(connection)
    gaps, truncated = store.newest_gaps(connection)
    newest = store.newest_delivery(connection)
    found: dict[str, Any] = {
        "as_of": format_time(now),
        "hooks": [hook_item(item, now) for item in hooks],
        "gaps": [gap_item(gap) for gap in gaps],
        "truncated": truncated,
        "budgets": [{**item, "hour": format_time(item["hour"])} for item in askstore.budgets(connection)],
        "owner_hooks": [owner_item(item) for item in askstore.owner_hook_reads(connection)],
    }
    if newest is not None:
        found["newest_delivery_at"] = format_time(newest[1])
    if mirror:
        found["mirror"] = figures.measure(connection, now).as_dict()
    return found


@router.get(
    "/v1/platform/github-mirror",
    auth="browser",
    right="platform:admin",
    read_resource="platform.github_mirror",
    feature=GITHUB_DELIVERY_LEDGER,
)
async def get_mirror(context: Context, principal: CurrentPrincipal) -> dict[str, Any]:
    user, now = cast(UUID, principal.principal_id), context.clock()
    mirror = context.config.features.enabled(GITHUB_MIRROR)

    def work() -> dict[str, Any]:
        with transaction(context.pool) as connection:
            require_admin(connection, user)
            return view(connection, now, mirror=mirror)

    return await asyncio.to_thread(work)
