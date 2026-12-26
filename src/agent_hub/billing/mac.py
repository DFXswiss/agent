"""The price and the runtime charge of a booked dedicated Mac (ADR-1106 section 4; 12-billing.md section 4).

The Mac's price comes from the price list in force and is never a second number of it:

- `mac_hourly`: one hour of a dedicated Mac. A list of the package form of ADR-1085 names `per_package_hour` and
  `mac_packages` (`agent_hub.billing.prices.PriceList` of that change): the hour is their product, 12 x 0.072 = 0.864
  USD. A list without them (the size form, also every list stored before) prices it by its `per_hour.mac`, as ADR-325
  did. The fields are read by name, so this module needs no change when ADR-1085 adds them to the parser.
- `minimum_hours`: the hours a booking is charged at least - the list's `mac_minimum_hours`, never fewer than
  `LICENCE_MINIMUM_HOURS`, the leasing minimum of Apple's macOS licence (section 3A(ii): "each lease period must be for
  a minimum period of twenty-four (24) consecutive hours"), which holds also while a list names none.
- `mac_charge`: micro-USD of a runtime of the Mac, rounded once, half-even.

A booking is charged at least its minimum period, whoever of the workgroup holds the Mac and whether anyone holds it.
The charge of the minimum period is booked once, when the booking starts (`agent_hub.macbooking.outbox`). The runtime
items of the Mac (`vm_kind` `mac`, the runner's meter) inside the minimum period are covered by it: `uncovered_ms`
gives the part of an item after the minimum period, which `charged_as_booking` charges at the Mac hour on the booking's
organization - for the runtime handler (`agent_hub.billing.outbox.book_runtime`), before its own pricing, so a Mac of a
booking is priced here and every other VM there. The part inside is still recorded for the USD equivalent
(`agent_hub.consumption.outbox`), so the consumption shows the time the Mac was held.

Which booking an item belongs to (`booking_of`), decided per item: an item the runner metered towards a hub of
`billing.api >= 4` says so (`names_booking`) and names the booking of a booked Mac (`booking_id`), so only the item of
that booking's Mac is covered, never another Mac of the workgroup on the device (a Mac of a task or a session, ADR-325),
which is charged as every Mac. An item metered before - by an older runner, or by an updated one before it read
`billing.api` 4, also when it is pushed later - names neither: it is matched by workgroup and device as before, so its
booking is neither charged twice nor left uncharged.

A booking a member cancelled while it waited for its box (`void` with `ended_by`, `cancelled`) never started and costs
nothing (ADR-1106 section 2): the runner may have booked the box meanwhile and metered it until the device state names
the booking cancelled (`agent_hub.macbooking.device_state`, the reconcile step `mac` of the runner releases it then),
and those items name the cancelled booking - they are charged nothing. Only a named item is matched so; an unmarked one
(an older runner) is matched by workgroup and device as before.

So a booking ended after one hour costs the minimum period, and one held 30 hours the minimum period plus six hours.
Nothing is charged on an organization's own device or while no price list is in force (the gating of every charge).
"""

from __future__ import annotations

from datetime import datetime, timedelta
from decimal import ROUND_HALF_EVEN, Decimal
from typing import Any
from uuid import UUID

import psycopg

from agent_hub.billing import prices
from agent_hub.crypto.encoding import parse_time
from agent_hub.outbox.base import ItemContext
from agent_hub.outbox.bodies import RuntimeBody

Connection = psycopg.Connection[Any]
MICROSECOND = timedelta(microseconds=1)
HOUR = 3_600_000
"""Milliseconds of one hour."""
LICENCE_MINIMUM_HOURS = 24
"""The leasing minimum of Apple's macOS licence (module docstring): no booking of a dedicated Mac is shorter."""
MAC = "mac"


def mac_hourly(price_list: Any) -> Decimal:
    """USD of one hour of a dedicated Mac under the price list (module docstring)."""
    per_package = getattr(price_list, "per_package_hour", None)
    packages = getattr(price_list, "mac_packages", None)
    if per_package is not None and packages is not None:
        return Decimal(per_package) * Decimal(packages)
    return Decimal(price_list.hourly(MAC))


def minimum_hours(price_list: Any) -> int:
    """The hours a booking is charged at least under the price list (module docstring)."""
    return max(LICENCE_MINIMUM_HOURS, int(getattr(price_list, "mac_minimum_hours", 0) or 0))


def mac_charge(price_list: Any, runtime_ms: int) -> int:
    """micro-USD of `runtime_ms` of a dedicated Mac."""
    exact = Decimal(runtime_ms) * mac_hourly(price_list) / (Decimal(HOUR) / Decimal(1_000_000))
    return int(exact.quantize(Decimal(1), rounding=ROUND_HALF_EVEN))


def booking_of(body: RuntimeBody) -> tuple[bool, UUID | None]:
    """Which booking a Mac runtime item may belong to (ADR-1106 section 4), decided by the item itself, never by what
    its device announces at the push: `(True, id)` for an item the runner metered towards a hub of `billing.api >= 4`
    (`names_booking`), which names its booking (`id`) or none (a Mac of no booking, `None`: it starts and is covered by
    no booking); `(False, None)` for an item metered before - by an older runner, or by this one before it read
    `billing.api` 4, also when it is pushed after the runner's update -, which is matched by workgroup and device as
    before."""
    if body.names_booking is None:
        return False, None
    return True, None if body.booking_id is None else UUID(body.booking_id)


def cancelled(connection: Connection, booking_id: UUID, wg_id: UUID, device_id: UUID) -> bool:
    """The booking is one a member cancelled while it waited for its box (`void` with `ended_by`,
    `agent_hub.macbooking.store.end`): it never started, so the runtime of its Mac is charged nothing (module
    docstring). One read by the primary key, only for a named item that matched no booking."""
    return (
        connection.execute(
            "SELECT 1 FROM hub.mac_booking WHERE id = %s AND wg_id = %s AND device_id = %s AND state = 'void'"
            " AND ended_by IS NOT NULL",
            (booking_id, wg_id, device_id),
        ).fetchone()
        is not None
    )


_OVERLAP = (
    " AND state IN ('pending', 'active', 'ended') AND created_at < %s AND ends_at > %s ORDER BY created_at DESC LIMIT 1"
)


def uncovered_ms(
    connection: Connection,
    wg_id: UUID,
    device_id: UUID,
    *,
    start: datetime,
    end: datetime,
    runtime_ms: int,
    named: tuple[bool, UUID | None] = (False, None),
) -> tuple[int, UUID | None]:
    """The part of a Mac runtime item of `[start, end)` outside the minimum period of the workgroup's booking on the
    device (rounded in favour of the customer), and that booking; `(runtime_ms, None)` when no booking overlaps the
    item: then it is charged as before. With `named` (`booking_of`) of an item the runner marked, only the named booking
    counts, and an item that names none is no booking's."""
    strict, booking_id = named
    if strict and booking_id is None:
        return runtime_ms, None
    if booking_id is not None:  # strict: the item names this booking
        row = connection.execute(
            "SELECT id, created_at, minimum_until FROM hub.mac_booking WHERE id = %s AND wg_id = %s AND device_id = %s"
            + _OVERLAP,
            (booking_id, wg_id, device_id, end, start),
        ).fetchone()
        if row is None and cancelled(connection, booking_id, wg_id, device_id):
            return 0, booking_id  # a member cancelled it before it started: nothing is charged (module docstring)
    else:
        row = connection.execute(
            "SELECT id, created_at, minimum_until FROM hub.mac_booking WHERE wg_id = %s AND device_id = %s" + _OVERLAP,
            (wg_id, device_id, end, start),
        ).fetchone()
    if row is None:
        return runtime_ms, None
    booking_id, created, minimum_until = row
    whole = (end - start) // MICROSECOND
    covered = max((min(end, minimum_until) - max(start, created)) // MICROSECOND, 0)
    if whole <= 0:
        return 0, booking_id  # an empty interval carries no runtime (`runtime_ms` <= its length)
    return runtime_ms - (runtime_ms * covered + whole - 1) // whole, booking_id


def charged_as_booking(item: ItemContext, ids: tuple[UUID, UUID, UUID, UUID], body: RuntimeBody) -> bool:
    """Charge a runtime item of a Mac of a workgroup's booking (module docstring); False for every other item, which
    the runtime handler prices as before. `ids` are the item's checked organization, workgroup, task and session."""
    if body.vm_kind != MAC:
        return False
    from agent_hub.billing import outbox as billing  # noqa: PLC0415 - the runtime handler imports this module

    start, end = parse_time(body.from_), parse_time(body.to)
    runtime_ms, booking = uncovered_ms(
        item.connection,
        ids[1],
        item.device,
        start=start,
        end=end,
        runtime_ms=body.runtime_ms,
        named=booking_of(body),
    )
    if booking is None:
        return False
    if runtime_ms == 0 or not billing.platform_device(item):
        return True
    at = min(end, item.now)
    version = prices.in_force(item.connection, at)
    if version is None:
        return True
    billing.book(
        item,
        ids,
        kind="runtime",
        at=at,
        amount=mac_charge(version.prices, runtime_ms),
        version=version.version,
        quantity={
            "runtime_ms": runtime_ms,
            "vm_kind": MAC,
            "size": MAC,
            "vm_id": body.vm_id,
            "booking_id": str(booking),
        },
        count=runtime_ms,
        triggered_by=body.triggered_by,
    )
    return True
