"""Bookings from the outbox (12-billing.md sections 4 and 7, ADR-062 sections 1, 3 and 4; ADR-027 section 4
`<area>/outbox.py:HANDLERS`, ADR-030, ADR-037).

- `usage` (an extension after the usage area's base handler): a request that used **DFX model access** is charged by
  the price list in force at the request time (`at`, clamped to the receive time and to the session's creation, so a
  backdated time cannot pick an older or no price list; the receive time without one). The
  origin is the item's `access_origin` (AUD-04 W10): `platform` (the platform key) and `operator` (an operator
  subscription, ADR-052) are charged with the factor of that name, `own` is free. An older runner omits it: then the
  session's `model_access = platform` (or an unknown access with the provider cost basis, as
  `agent_hub.usage.outbox.platform_work`) counts as `platform`, anything else as `own` - operator subscriptions are
  charged once the runner is updated. The model is the item's `model`, else the session's.
- Tokens are charged only for items of a **platform device** (ADR-062 section 1: the hub decides, an org device can
  neither cause nor avoid a charge).
- `runtime` (base handler claimed here): VM runtime attributed to a session of an org the pushing device serves (also
  a session that moved to another device since, so late items are not lost). Only a platform device is charged; the
  item of an org device (billing api 2, ADR-477 section 7) is validated and books no charge - its reserved capacity is
  recorded by the extension `agent_hub.consumption.outbox` for the USD equivalent. `runtime_ms` may not exceed the
  interval `to - from`, the interval may not be longer than one hour (`MAX_INTERVAL`), and `to` may not lie after the
  receive time by more than the clock skew allowance; an item that breaks one of them is refused (`request_invalid`)
  before the extension records anything. A dedicated Mac (`vm_kind` `mac`) costs the Mac hour of the list
  (`prices.mac_charge`, derived from the package price); of an item inside the minimum period of a workgroup's booking
  only the part after it is charged (`agent_hub.billing.mac.uncovered_ms`, ADR-1106 section 4), and nothing when none.

Each charge is one row of `hub.charge` (unique per device, `origin_seq` and `part`: an outbox replay runs no handler,
and the key refuses a second row should one ever run twice; an item that books several rows - the split of a
per-device DFX key, `agent_hub.models.dfx` - numbers them), added to `hub.charge_daily` (org, UTC day of the
measurement, workgroup, device, kind: amount and quantity; with its CHF equivalent at the rate of its day,
`agent_hub.billing.fx`) and to `hub.charge_person_daily` (org, UTC day, the person the item names as `triggered_by`
(the user of an agent) when that person or one of the person's agents is the author of a prompt event of the session's
task - else, and for a charge without a session,
the nil UUID `UNATTRIBUTED` -, kind; KOR-46, ADR-083 section 2: a breakdown only, the charge stays the org's; the
bookings of a per-device DFX key name nobody and count as unattributed), and left in `hub.charge_pending` for the
settle job, which takes it from the org's credit (`agent_hub.billing.credit`); the push never locks the org's account.
A charge without a session (the share of a per-device key no session reported, ADR-081 section 7) has no workgroup,
task or session and is summed per day under the nil workgroup ID `NO_WG`. Without a price list in force nothing is
booked.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime, timedelta
from typing import Any, cast
from uuid import UUID

from psycopg.types.json import Jsonb

from agent_hub.agents.store import acting_user
from agent_hub.billing import credit, fx, mac, prices
from agent_hub.crypto.encoding import parse_time
from agent_hub.crypto.ids import uuid7
from agent_hub.errors import HubError
from agent_hub.outbox.base import Handler, ItemContext, session_on_device
from agent_hub.outbox.bodies import RuntimeBody, UsageBody
from agent_hub.usage.budget import utc_day
from agent_hub.usage.outbox import platform_work

SKEW = timedelta(seconds=300)
"""How far a measured time may lie after the hub's receive time (device clock skew)."""
MAX_INTERVAL = timedelta(hours=1)
"""The longest interval `to - from` of one `runtime` item (`contracts/outbox/objects.json` `body_runtime`: at most one
hour per item; the runner sends a longer gap in pieces of `agent_runner.billing.meter.MAX_ITEM_MS`). A longer one is
refused: the hour rows of `hub.cost_hour` an item writes (`agent_hub.costs.record.reserved`) stay bounded by it."""
COUNTS = ("input_tokens", "output_tokens", "cache_read_tokens", "cache_write_tokens")
INSERT_CHARGE = (
    "INSERT INTO hub.charge (id, org_id, wg_id, task_id, session_id, device_id, origin_seq, part, kind, at,"
    " amount_micro_usd, price_version, quantity, fx_n, fx_day, chf_per_usd_e8, amount_micro_chf, triggered_by)"
    " VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)"
    " ON CONFLICT (device_id, origin_seq, part) DO NOTHING RETURNING id"
)
NO_WG = UUID(int=0)
"""The workgroup of `charge_daily` rows without a workgroup (module docstring)."""
UPSERT_DAILY = (
    "INSERT INTO hub.charge_daily (org_id, day, wg_id, device_id, kind, amount_micro_usd, quantity)"
    " VALUES (%s, %s, %s, %s, %s, %s, %s) ON CONFLICT (org_id, day, wg_id, device_id, kind) DO UPDATE"
    " SET amount_micro_usd = hub.charge_daily.amount_micro_usd + EXCLUDED.amount_micro_usd,"
    " quantity = hub.charge_daily.quantity + EXCLUDED.quantity"
)
UPSERT_PERSON = (
    "INSERT INTO hub.charge_person_daily (org_id, day, user_id, kind, amount_micro_usd, quantity)"
    " VALUES (%s, %s, %s, %s, %s, %s) ON CONFLICT (org_id, day, user_id, kind) DO UPDATE"
    " SET amount_micro_usd = hub.charge_person_daily.amount_micro_usd + EXCLUDED.amount_micro_usd,"
    " quantity = hub.charge_person_daily.quantity + EXCLUDED.quantity"
)
UNATTRIBUTED = UUID(int=0)
"""The `user_id` of unattributed consumption in `hub.charge_person_daily` (a primary key holds no NULL)."""


def served_session(item: ItemContext, session_id: str) -> tuple[UUID, UUID, UUID, UUID]:
    """`(org_id, wg_id, task_id, session_id)` of a session of an org the device serves (`404`/`403` otherwise)."""
    row = item.connection.execute(
        "SELECT org_id, wg_id, task_id, id FROM hub.session WHERE id = %s", (session_id,)
    ).fetchone()
    if row is None:
        raise HubError("not_found")
    if str(row[0]) not in {org for org, _wg in item.view().assigned()}:
        raise HubError("forbidden")
    return row[0], row[1], row[2], row[3]


def measured(item: ItemContext, text: str | None) -> datetime:
    """The measurement time: the reported one, never after the receive time; the receive time without one."""
    if text is None:
        return item.now
    return min(parse_time(text), item.now)


PROMPT_OF_PERSON = (
    "SELECT 1 FROM hub.event e JOIN hub.task t ON t.id = e.task_id AND t.wg_id = e.scope_id"
    " WHERE e.task_id = %s AND e.kind = 'prompt'"
    " AND (e.author_id = %s OR e.author_id IN (SELECT id FROM hub.agent WHERE user_id = %s)) LIMIT 1"
)
"""A prompt of the task written by the person or by one of the person's agents (ADR-082: an agent's prompt is its
user's)."""


def attributed(item: ItemContext, task: UUID | None, person: str | None) -> str | None:
    """The person of an item's `triggered_by` (the user of an agent, ADR-082) when that person or one of the person's
    agents is the author of a prompt event of the task, else None (a runner cannot attribute consumption to an arbitrary
    member; a charge without a task names nobody; module docstring). An agent is never less than its user: the
    consumption of a task only the user's agent wrote to belongs to the user (11-agent-access.md section 6)."""
    if person is None or task is None:
        return None
    user = acting_user(item.connection, UUID(person))
    found = item.connection.execute(PROMPT_OF_PERSON, (task, user, user)).fetchone()
    return None if found is None else str(user)


def book(
    item: ItemContext,
    ids: tuple[UUID, UUID | None, UUID | None, UUID | None],
    *,
    kind: str,
    at: datetime,
    amount: int,
    version: int,
    quantity: Mapping[str, Any],
    count: int,
    part: int = 0,
    daily_device: UUID | None = None,
    triggered_by: str | None = None,
) -> None:
    """Insert the charge, add it to the day and leave it pending for the credit (module docstring); `daily_device` is
    the device of the day's row when it is not the pushing one (a per-device key's org device)."""
    org, wg, task, session = ids
    triggered_by = attributed(item, task, triggered_by)
    inserted = item.connection.execute(
        INSERT_CHARGE,
        (
            uuid7(int(at.timestamp() * 1000)),
            org,
            wg,
            task,
            session,
            item.device,
            item.origin_seq,
            part,
            kind,
            at,
            amount,
            version,
            Jsonb(dict(quantity)),
            *fx.equivalent(item.connection, at, amount),
            triggered_by,
        ),
    ).fetchone()
    if inserted is None:
        return
    day_row = (org, utc_day(at), wg or NO_WG, daily_device or item.device, kind, amount, count)
    item.connection.execute(UPSERT_DAILY, day_row)
    person = UNATTRIBUTED if triggered_by is None else UUID(triggered_by)
    item.connection.execute(UPSERT_PERSON, (org, utc_day(at), person, kind, amount, count))
    credit.pend(item.connection, inserted[0], org, amount)


def platform_device(item: ItemContext) -> bool:
    row = item.connection.execute("SELECT kind FROM hub.device WHERE id = %s", (item.device,)).fetchone()
    return row is not None and row[0] == "platform"


def book_tokens(item: ItemContext, body: UsageBody) -> None:
    """The token charge of one `usage` item (module docstring)."""
    ids = session_on_device(item, body.session_id)
    if not platform_device(item):
        return
    row = cast(
        tuple[str | None, str | None, datetime],
        item.connection.execute(
            "SELECT model_access, model_id, created_at FROM hub.session WHERE id = %s", (ids[3],)
        ).fetchone(),
    )
    access, session_model, created = row
    origin = body.access_origin or ("platform" if platform_work(access, body.cost_basis) else "own")
    if origin == "own":
        return
    at = max(measured(item, body.at), created)  # a request is never older than its session
    version = prices.in_force(item.connection, at)
    if version is None:
        return
    kind = origin
    model = body.model or session_model
    counts = {name: getattr(body.delta, name) for name in COUNTS}
    amount = prices.token_charge(version.prices, kind, model, counts)
    quantity = {**counts, "model": model, "access": kind}
    book(
        item,
        ids,
        kind="tokens",
        at=at,
        amount=amount,
        version=version.version,
        quantity=quantity,
        count=sum(counts.values()),
        triggered_by=body.triggered_by,
    )


def book_runtime(item: ItemContext, body: RuntimeBody) -> None:
    """The runtime charge of one `runtime` item (module docstring)."""
    ids = served_session(item, body.session_id)
    start, end = parse_time(body.from_), parse_time(body.to)
    too_long = end - start > MAX_INTERVAL
    if body.runtime_ms > (end - start) / timedelta(milliseconds=1) or too_long or end > item.now + SKEW:
        raise HubError("request_invalid")
    if not platform_device(item):
        # the normal case of every org device since billing api 2 (one item per holder every 5 s): no log line
        return
    at = min(end, item.now)
    version = prices.in_force(item.connection, at)
    if version is None:
        return
    size = "session" if body.vm_kind == "session" else body.size
    runtime_ms, booking = body.runtime_ms, None
    if body.vm_kind == "mac":
        # ADR-1106 section 4: the minimum period of a booking is charged once, at its start (`agent_hub.billing.mac`)
        runtime_ms, booking = mac.uncovered_ms(
            item.connection, ids[1], item.device, start=start, end=end, runtime_ms=body.runtime_ms
        )
        if runtime_ms == 0:
            return
        amount = prices.mac_charge(version.prices, runtime_ms)
    else:
        amount = prices.runtime_charge(version.prices, size, runtime_ms)
    quantity: dict[str, Any] = {"runtime_ms": runtime_ms, "vm_kind": body.vm_kind, "size": size, "vm_id": body.vm_id}
    if booking is not None:
        quantity["booking_id"] = str(booking)
    book(
        item,
        ids,
        kind="runtime",
        at=at,
        amount=amount,
        version=version.version,
        quantity=quantity,
        count=runtime_ms,
        triggered_by=body.triggered_by,
    )


HANDLERS: Mapping[str, Handler] = {"usage": book_tokens, "runtime": book_runtime}
BASE_KINDS = frozenset({"runtime"})
"""This area's `runtime` handler is the base handler of the kind (`agent_hub.outbox.chains`, ADR-037)."""
