"""Bookings from the outbox (12-billing.md sections 4 and 7, ADR-062 sections 1, 3 and 4; ADR-027 section 4
`<area>/outbox.py:HANDLERS`, ADR-030, ADR-037).

- `usage` (an extension after the usage area's base handler): a request that used **DFX model access** is charged by
  the price list in force at the request time (`at`, clamped to the receive time and to the session's creation, so a
  backdated time cannot pick an older or no price list; the receive time without one). The
  origin is the item's `access_origin` (AUD-04 W10): `platform` (the platform key) and `operator` (an operator
  subscription, ADR-052) are charged with the factor of that name, `own` is free. An older runner omits it: then the
  session's `model_access = platform` (or an unknown access with the provider cost basis, as
  `agent_hub.usage.outbox.platform_work`) counts as `platform`, anything else as `own` - operator subscriptions are
  charged once the runner is updated. The model is the item's `model`, else the session's. An item that names a
  record of the session's owner used for that person's own sessions (`subscriptions.shared.own_times`) is free whatever
  origin it reports: a runner holds such a record like an organization's, and only the record says whose it is. Its use
  at the request time counts, not the one it has when the item arrives, and for each request on its own when the item
  adds up several (`parts`): the free ones leave the charge, which has the time of its last request.
- Tokens are charged only for items of a **platform device** (ADR-062 section 1: the hub decides, an org device can
  neither cause nor avoid a charge).
- `run_usage` (ADR-2970, an extension after the usage area's base handler): what a placed test run used through its own
  grant of the central model relay, charged like a `usage` item with the item's `access_origin` and `model`, to the
  session of the run; it names no person, so the consumption counts as unattributed.
- `runtime` (base handler claimed here): VM runtime attributed to a session of an org the pushing device serves (also
  a session that moved to another device since, so late items are not lost). Only a platform device is charged; the
  item of an org device (billing api 2, ADR-477 section 7) is validated and books no charge - its reserved capacity is
  recorded by the extension `agent_hub.consumption.outbox` for the USD equivalent. A Lima VM of a platform device is
  charged unless the device's stored class is a class that is not sold (class M5; `agent_hub.vm_size.class_sql`,
  owner decision of 2026-12-14: the operator's own workspace devices are never sold) - a platform device without a
  class is charged like before the classes; the price per package and hour
  is the price of class M6, and a dedicated Mac is charged as before -
  under a list with `mac_minimum_hours` at least those hours per assignment (`mac_minimum`).
  An item combines the measurements of up to an hour, about 120 s as a rule, and is charged tick by tick
  (`agent_hub.billing.ticks`), so it costs exactly what an item per tick costs: when a price list comes into force
  within it, each part is charged by the list in force while it ran, and what ran before the first list is free
  (`prices.priced`); the amounts of a part's ticks are rounded one by one and added up. The parts are the charge parts
  0, 2, 4 and so on; the odd ones are the minimum charge of a Mac.
  An item whose bearer is no session (`bearer_kind` workgroup, device or mac: a VM no session held) is checked - the
  workgroup belongs to an org the device serves, the device is the pushing one - and books no charge: only a session
  bearer is charged; its consumption is computed all the same.
  `runtime_ms` may not exceed the interval `to - from`, the interval may not be longer than one hour
  (`MAX_INTERVAL`), and `to` may not lie after the receive time by more than the clock skew allowance; an item that
  breaks one of them or names a date that does not exist is refused (`request_invalid`) before the extension records
  anything.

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
The charges of tokens and the runtime charges of the Lima VMs are read for and written once per push, all of them
together (`agent_hub.billing.charges`, ADR-1191); every other charge is booked by its item (`book`), and only its
share of the person's sum, a row pushes of other devices write too, waits for the end of the push (`charges.Share`).
A charge without a session (the share of a per-device key no session reported, ADR-081 section 7) has no workgroup,
task or session and is summed per day under the nil workgroup ID `NO_WG`. Without a price list in force nothing is
booked.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import datetime, timedelta
from functools import partial
from typing import Any
from uuid import UUID

from psycopg.types.json import Jsonb

from agent_hub.agents.store import acting_user
from agent_hub.billing import charges, credit, fx, prices, ticks
from agent_hub.billing import mac as booked_mac
from agent_hub.central import runs
from agent_hub.crypto.encoding import MAX_SAFE_INTEGER
from agent_hub.crypto.ids import uuid7
from agent_hub.errors import HubError
from agent_hub.outbox import runtime
from agent_hub.outbox.base import Handler, ItemContext, moment, session_facts
from agent_hub.outbox.bodies import RuntimeBody, RunUsageBody, UsageBody, UsageDelta
from agent_hub.subscriptions.shared import own_times
from agent_hub.usage.budget import utc_day
from agent_hub.usage.outbox import platform_work

SKEW = timedelta(seconds=300)
"""How far a measured time may lie after the hub's receive time (device clock skew)."""
MAX_INTERVAL = timedelta(hours=1)
"""The longest interval `to - from` of one `runtime` item (`contracts/outbox/objects.json` `body_runtime`: at most one
hour per item; the runner sends a longer gap in pieces of `agent_runner.billing.meter.MAX_ITEM_MS`). A longer one is
refused: the hour rows of `hub.cost_hour` an item writes (`agent_hub.costs.record.hour_parts`) stay bounded by it."""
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
UNATTRIBUTED = UUID(int=0)
"""The `user_id` of unattributed consumption in `hub.charge_person_daily` (a primary key holds no NULL)."""


def served_session(item: ItemContext, session_id: str) -> tuple[UUID, UUID, UUID, UUID]:
    """`(org_id, wg_id, task_id, session_id)` of a session of an org the device serves (`404`/`403` otherwise), read
    once per push for all its `runtime` items (`agent_hub.outbox.runtime`, ADR-1191)."""
    ids = runtime.session_ids(item.push, session_id)
    if ids is None:
        raise HubError("not_found")
    if str(ids[0]) not in {org for org, _wg in item.view().assigned()}:
        raise HubError("forbidden")
    return ids


def measured(item: ItemContext, text: str | None) -> datetime:
    """The measurement time: the reported one, never after the receive time; the receive time without one. An
    impossible date refuses the item (`agent_hub.outbox.base.moment`)."""
    if text is None:
        return item.now
    return min(moment(text), item.now)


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
    key = (task, person)
    if key not in item.persons:  # once per item: the charge and the token use of a `usage` item ask the same
        user = acting_user(item.connection, UUID(person))
        found = item.connection.execute(PROMPT_OF_PERSON, (task, user, user)).fetchone()
        item.persons[key] = None if found is None else str(user)
    return item.persons[key]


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
    item.together(charges.write, [charges.Share(org, utc_day(at), person, kind, amount, count)])
    credit.pend(item.connection, inserted[0], org, amount)


def platform_device(item: ItemContext) -> bool:
    """The pushing device is a platform device, from its row read once per push (`PushContext.device_row`)."""
    return item.push.platform_device()


def book_tokens(item: ItemContext, body: UsageBody) -> None:
    """The token charge of one `usage` item (module docstring)."""
    facts = session_facts(item, body.session_id)  # read once for the item's handlers (`session_facts`)
    if not platform_device(item):
        return
    ids = (facts.org_id, facts.wg_id, facts.task_id, facts.id)
    origin = body.access_origin or ("platform" if platform_work(facts.model_access, body.cost_basis) else "own")
    if origin == "own":
        return
    at = max(measured(item, body.at), facts.created_at)  # a request is never older than its session
    delta = body.delta
    if body.subscription_id:
        ran = [(max(measured(item, part.at), facts.created_at), part.delta) for part in body.parts or ()]
        ran = ran or [(at, delta)]
        own = own_times(item.connection, body.subscription_id, facts.owner_id, [when for when, _ in ran])
        paid = [(when, used) for when, used in ran if when not in own]
        if not paid:
            return  # the owner's own subscription then: free, whatever else its use names (module docstring)
        if len(paid) < len(ran):
            at, delta = max(when for when, _ in paid), _summed([used for _, used in paid])
    model = body.model or facts.model_id
    _charge_tokens(item, ids, origin=origin, at=at, model=model, delta=delta, triggered_by=body.triggered_by)


def _summed(deltas: Sequence[UsageDelta]) -> UsageDelta:
    """The counters of `deltas` added up, capped as the runner caps them."""
    names = UsageDelta.model_fields
    return UsageDelta(**{name: min(sum(getattr(one, name) for one in deltas), MAX_SAFE_INTEGER) for name in names})


def _charge_tokens(
    item: ItemContext,
    ids: tuple[UUID, UUID, UUID, UUID],
    *,
    origin: str,
    at: datetime,
    model: str | None,
    delta: UsageDelta,
    triggered_by: str | None,
) -> None:
    """Leave the charge of the tokens of `delta`, by the price list in force at `at`, for the end of the push
    (`charges.write`); nothing without one."""
    reads = item.push.tokens = item.push.tokens or charges.TokenReads()
    version = reads.version(item.connection, at, item.now)
    if version is None:
        return
    task = ids[2]
    if (task, triggered_by) not in reads.persons:
        person = attributed(item, task, triggered_by)
        reads.persons[task, triggered_by] = None if person is None else UUID(person)
    counts = {name: getattr(delta, name) for name in COUNTS}
    charge = charges.Charge(
        ids,
        item.origin_seq,
        0,
        at,
        prices.token_charge(version.prices, origin, model, counts),
        version.version,
        {**counts, "model": model, "access": origin},
        rate=reads.rate(item.connection, at),
        person=reads.persons[task, triggered_by],
        kind="tokens",
    )
    item.together(charges.write, [charge])


def book_run_tokens(item: ItemContext, body: RunUsageBody) -> None:
    """The token charge of one `run_usage` item (ADR-2970, module docstring): the same price and origins as a `usage`
    item, booked to the session of the run and attributed to no person."""
    facts = runs.facts(item, body.placement_id)  # refused for every device but the grant's executor
    if body.access_origin == "own" or not platform_device(item):
        return
    ids = (facts.org_id, facts.wg_id, facts.task_id, facts.id)
    at = max(measured(item, body.at), facts.created_at)
    _charge_tokens(item, ids, origin=body.access_origin, at=at, model=body.model, delta=body.delta, triggered_by=None)


def served_bearer(item: ItemContext, body: RuntimeBody) -> tuple[UUID, UUID, UUID, UUID] | None:
    """The session of a session bearer (`served_session`), else None after the bearer is checked: a workgroup of an org
    the device serves (`403`), the pushing device itself, or a Mac the item names as its VM (the body checks that; the
    hub keeps no record of a device's Macs, so a Mac is the pushing device's)."""
    if body.bearer_kind == "session":
        return served_session(item, str(body.session_id))
    if body.bearer_kind == "workgroup" and str(body.wg_id) not in {wg for _org, wg in item.view().assigned()}:
        raise HubError("forbidden")
    if body.bearer_kind == "device" and str(body.device_id) != str(item.device):
        raise HubError("forbidden")
    return None


def _measured_ticks(item: ItemContext, body: RuntimeBody) -> list[ticks.Tick]:
    """The ticks of a `runtime` item, refused when its interval or its ticks cannot be."""
    start, end = moment(body.from_), moment(body.to)  # the handlers behind this one read them as checked
    too_long = end - start > MAX_INTERVAL
    if body.runtime_ms > (end - start) / timedelta(milliseconds=1) or too_long or end > item.now + SKEW:
        raise HubError("request_invalid")
    found = ticks.of(start, end, body.runtime_ms, body.ticks)
    if found is None:
        raise HubError("request_invalid")
    return found


def book_runtime(item: ItemContext, body: RuntimeBody) -> None:
    """The runtime charge of one `runtime` item (module docstring)."""
    ids = served_bearer(item, body)
    measured = _measured_ticks(item, body)
    if ids is None:
        # a VM no session held (a workgroup's idle VM, a VM of no workgroup, a Mac between tasks): no charge applies,
        # its consumption is computed all the same by the extension `agent_hub.consumption.outbox`
        return
    if not platform_device(item):
        # the normal case of every org device since billing api 2: no log line
        return
    used, minimum_part = 0, 1
    if body.vm_kind == prices.MAC:
        # a Mac of a workgroup's booking (ADR-1106); the minimum of a booking the item starts is its part 1
        others, used = booked_mac.charged_as_booking(item, ids, body, measured)
        if body.booking_id is not None or len(others) < len(measured):
            minimum_part = 3
        if not others:
            return
        measured = others
    elif not runtime.sells_vms(item.push):
        # a Lima VM of a device whose stored class is not sold (M5) is never charged (owner decision of 2026-12-14);
        # its reserved capacity is still recorded by the extension `agent_hub.consumption.outbox`
        return
    # an item that runs no statement finds the prices read with those of the push's other items (`charges.read`)
    known = item.push.charging if item.origin_seq in item.push.quiet else None
    if known is None:
        parts = prices.priced_alone(item.connection, measured, item.now)
    else:
        parts = prices.priced(known.versions, measured, item.now)
    if body.vm_kind == prices.MAC:
        charged = mac_minimum(item, ids, body, parts, part=minimum_part)
    else:
        charged = [[tick.runtime_ms for tick in priced.ticks] for priced in parts]
    for number, (priced, runtimes) in enumerate(zip(parts, charged, strict=True), used):
        if runtimes:
            _book_priced(item, ids, body, priced, runtimes, part=2 * number, known=known)


def _held(body: RuntimeBody) -> prices.Held:
    return prices.Held(vm_kind=body.vm_kind, size=body.size, cpus=body.cpus, memory_mib=body.memory_mib)


def _book_priced(
    item: ItemContext,
    ids: tuple[UUID, UUID, UUID, UUID],
    body: RuntimeBody,
    priced: prices.Priced,
    runtimes: Sequence[int],
    *,
    part: int,
    known: charges.Known | None,
) -> None:
    """The charge of one `priced` part of a `runtime` item as the item's charge part `part`: the milliseconds
    `runtimes` of its ticks, each priced and rounded by itself. With `known` it is left for the end of the push
    (`charges.write`)."""
    version, at, held = priced.version, min(priced.end, item.now), _held(body)
    charged_ms = sum(runtimes)
    amount = prices.ticks_charge(partial(prices.runtime_charge, version.prices, held), runtimes)
    quantity = _runtime_quantity(version, held, body.vm_id, charged_ms)
    if known is None:
        book(
            item,
            ids,
            kind="runtime",
            at=at,
            amount=amount,
            version=version.version,
            quantity=quantity,
            count=charged_ms,
            part=part,
            triggered_by=body.triggered_by,
        )
    else:
        person, rate = known.person(str(ids[3]), body.triggered_by), known.rate(at)
        charge = charges.Charge(
            ids, item.origin_seq, part, at, amount, version.version, quantity, rate=rate, person=person
        )
        item.together(charges.write, [charge])


def _runtime_quantity(version: prices.Version, held: prices.Held, vm_id: str, charged_ms: int) -> dict[str, Any]:
    """What a runtime charge names as charged: the time and the VM, with the size or the packages it was priced by."""
    quantity: dict[str, Any] = {"runtime_ms": charged_ms, "vm_kind": held.vm_kind, "vm_id": vm_id}
    if version.prices.per_package_hour is None:
        quantity["size"] = prices.size_of(held)  # the size form: the price key, as before
    elif held.vm_kind != prices.MAC:
        quantity["packages"] = prices.held_packages(held)
    return quantity


MAC_REQUEST = (
    "SELECT id, finished_at FROM hub.operation WHERE task_id = %s AND type = 'mac.request' AND state = 'succeeded'"
    " AND finished_at IS NOT NULL AND finished_at <= %s ORDER BY finished_at DESC, id DESC LIMIT 1"
)
"""The task's dedicated Mac assignment a tick falls into: its latest succeeded `mac.request` up to the tick's end."""
MINIMUM_BOOKED = (
    "SELECT (quantity->>'runtime_ms')::bigint FROM hub.charge"
    " WHERE task_id = %s AND kind = 'runtime' AND quantity->>'mac_request' = %s LIMIT 1"
)
"""The milliseconds the minimum charge of an assignment paid, whatever the price list in force says now."""


def _assignments(item: ItemContext, task: UUID, measured: Sequence[ticks.Tick]) -> list[tuple[str, datetime] | None]:
    """Per tick the assignment it falls into (`MAC_REQUEST`) and its time; read again only where one lies within the
    item."""
    found: list[tuple[str, datetime] | None] = []
    for tick in reversed(measured):
        if not found or ((last := found[-1]) is not None and last[1] > tick.end):
            row = item.connection.execute(MAC_REQUEST, (task, tick.end)).fetchone()
            found.append(None if row is None else (str(row[0]), row[1]))
        else:
            found.append(found[-1])
    return found[::-1]


def mac_minimum(
    item: ItemContext,
    ids: tuple[UUID, UUID, UUID, UUID],
    body: RuntimeBody,
    parts: Sequence[prices.Priced],
    *,
    part: int,
) -> list[list[int]]:
    """Per part of a Mac's item the milliseconds of its ticks the minimum of the Mac's assignment does not cover
    (12-billing.md section 2), without the ticks it covers wholly. The first tick of a succeeded `mac.request` of the
    task under a list with `mac_minimum_hours` books these hours of the Mac once (`mac_request` its operation; as charge
    part `part`, a further one of the item two parts later). What a minimum booked for the assignment paid covers the
    time after the assignment, whatever a later price list says of the minimum; only the time beyond it is charged. A
    Mac without a succeeded request (an older hub's assignment) has no minimum."""
    assigned = iter(_assignments(item, ids[2], [tick for priced in parts for tick in priced.ticks]))
    paid: dict[str, int] = {}
    found = []
    for priced in parts:
        charged = []
        for tick in priced.ticks:
            left, assignment = tick.runtime_ms, next(assigned)
            if assignment is not None:
                request, since = assignment
                if request not in paid:
                    row = item.connection.execute(MINIMUM_BOOKED, (ids[2], request)).fetchone()
                    paid[request] = 0 if row is None else int(row[0])
                if not paid[request] and (hours := priced.version.prices.mac_minimum_hours):
                    paid[request] = hours * 3_600_000
                    _book_minimum(item, ids, body, priced.version, request, at=min(tick.end, item.now), part=part)
                    part += 2
                until = since + paid[request] * ticks.MILLISECOND
                covered = min(tick.end, until) - max(tick.begin, since)
                if covered > timedelta(0):
                    left -= round(tick.runtime_ms * (covered / (tick.end - tick.begin)))
            if left > 0:
                charged.append(left)
        found.append(charged)
    return found


def _book_minimum(
    item: ItemContext,
    ids: tuple[UUID, UUID, UUID, UUID],
    body: RuntimeBody,
    version: prices.Version,
    request: str,
    *,
    at: datetime,
    part: int,
) -> None:
    """The minimum charge of the assignment `request` under `version`."""
    hours = version.prices.mac_minimum_hours
    minimum_ms = hours * 3_600_000
    quantity = {"runtime_ms": minimum_ms, "vm_kind": prices.MAC, "vm_id": body.vm_id}
    quantity |= {"mac_minimum_hours": hours, "mac_request": request}
    book(
        item,
        ids,
        kind="runtime",
        at=at,
        amount=prices.runtime_charge(version.prices, _held(body), minimum_ms),
        version=version.version,
        quantity=quantity,
        count=minimum_ms,
        part=part,
        triggered_by=body.triggered_by,
    )


HANDLERS: Mapping[str, Handler] = {"usage": book_tokens, "run_usage": book_run_tokens, "runtime": book_runtime}
BASE_KINDS = frozenset({"runtime"})
"""This area's `runtime` handler is the base handler of the kind (`agent_hub.outbox.chains`, ADR-037)."""
