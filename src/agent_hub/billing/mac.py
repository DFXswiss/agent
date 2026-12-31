"""The price and the runtime charge of a booked dedicated Mac (ADR-1106 section 4; 12-billing.md section 4).

The Mac's price comes from the price list in force and is never a second number of it:

- `mac_hourly`: one hour of a dedicated Mac. A list of the package form of ADR-1085 names `per_package_hour` and
  `mac_packages` (`agent_hub.billing.prices.PriceList` of that change): the hour is their product, 12 x 0.072 = 0.864
  USD. A list without them (the size form, also every list stored before) prices it by its `per_hour.mac`, as ADR-325
  did. The fields are read by name, so this module needs no change when ADR-1085 adds them to the parser.
- `minimum_hours`: the hours a booking is charged at least - the list's `mac_minimum_hours`, never fewer than
  `LICENCE_MINIMUM_HOURS`, the leasing minimum of Apple's macOS licence (section 3A(ii): "each lease period must be for
  a minimum period of twenty-four (24) consecutive hours"), which holds also while a list names none.
- `mac_charge`: micro-USD of a runtime of the Mac, rounded once, half-even; of an item with ticks once per tick.

A booking is charged at least its minimum period, whoever of the workgroup holds the Mac and whether anyone holds it.
The charge of the minimum period is booked once, when the booking starts (`agent_hub.macbooking.outbox`). The runtime
items of the Mac (`vm_kind` `mac`, the runner's meter) inside the minimum period are covered by it: what each tick of an
item has after the minimum period (`_Booking.uncovered`) `charged_as_booking` charges at the Mac hour on the booking's
organization - for the runtime handler (`agent_hub.billing.outbox.book_runtime`), before its own pricing, so a Mac of a
booking is priced here and every other VM there, both by the list in force while it ran, also when one comes into force
within an item (`agent_hub.billing.prices.priced`), and both tick by tick (`agent_hub.billing.ticks`). The part inside
is still recorded for the USD equivalent (`agent_hub.consumption.outbox`), so the consumption shows the time the Mac was
held.

Which booking an item belongs to (`booking_of`), decided per item: an item the runner metered towards a hub of
`billing.api >= 4` says so (`names_booking`) and names the booking of a booked Mac (`booking_id`), so only the item of
that booking's Mac is covered, never another Mac of the workgroup on the device (a Mac of a task or a session, ADR-325),
which is charged as every Mac. An item metered before - by an older runner, or by an updated one before it read
`billing.api` 4, also when it is pushed later - names neither: it is matched by workgroup and device as before, so its
booking is neither charged twice nor left uncharged.

A booking a member cancelled while it waited for its box (`void` with `ended_by`) never started and costs nothing
(ADR-1106 section 2) as long as the device assigned no box to the booking: the runner books none for a booking the
device state no longer lists. A box the device had already assigned to the holder before the cancel reached it is an
actual allocation, metered from its assignment also before its account is prepared: the runner keeps it until its
minimum period passed (E-86), and its items, which name the `void` booking,
match no booking here and are charged at the Mac hour like every Mac of no booking - never free.

So a booking ended after one hour costs the minimum period, and one held 30 hours the minimum period plus six hours.
Nothing is charged on an organization's own device or while no price list is in force (the gating of every charge).
"""

from __future__ import annotations

from datetime import datetime, timedelta
from decimal import ROUND_HALF_EVEN, Decimal
from functools import partial
from typing import Any, NamedTuple
from uuid import UUID

import psycopg

from agent_hub.billing import prices
from agent_hub.billing.ticks import Tick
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
    booking = _booking(connection, wg_id, device_id, start=start, end=end, named=named)
    if booking is None:
        return runtime_ms, None
    return booking.uncovered(Tick(start, end, runtime_ms)), booking.id


class _Booking(NamedTuple):
    id: UUID
    created: datetime
    minimum_until: datetime
    ends: datetime

    def holds(self, tick: Tick) -> bool:
        """The tick overlaps the booking, as an item of its own would (`_OVERLAP`)."""
        return self.created < tick.end and self.ends > tick.begin

    def uncovered(self, tick: Tick) -> int:
        """The milliseconds of the tick outside the minimum period, rounded in favour of the customer."""
        whole = (tick.end - tick.begin) // MICROSECOND
        covered = max((min(tick.end, self.minimum_until) - max(tick.begin, self.created)) // MICROSECOND, 0)
        if whole <= 0:
            return 0  # an empty interval carries no runtime (`runtime_ms` <= its length)
        return tick.runtime_ms - (tick.runtime_ms * covered + whole - 1) // whole


def _booking(
    connection: Connection,
    wg_id: UUID,
    device_id: UUID,
    *,
    start: datetime,
    end: datetime,
    named: tuple[bool, UUID | None],
) -> _Booking | None:
    """The booking an item of `[start, end)` belongs to (`uncovered_ms`)."""
    strict, booking_id = named
    if strict and booking_id is None:
        return None
    if strict:
        row = connection.execute(
            "SELECT id, created_at, minimum_until, ends_at FROM hub.mac_booking WHERE id = %s AND wg_id = %s"
            " AND device_id = %s" + _OVERLAP,
            (booking_id, wg_id, device_id, end, start),
        ).fetchone()
    else:
        row = connection.execute(
            "SELECT id, created_at, minimum_until, ends_at FROM hub.mac_booking WHERE wg_id = %s AND device_id = %s"
            + _OVERLAP,
            (wg_id, device_id, end, start),
        ).fetchone()
    return None if row is None else _Booking(*row)


def charged_as_booking(
    item: ItemContext, ids: tuple[UUID, UUID, UUID, UUID], body: RuntimeBody, measured: list[Tick]
) -> tuple[list[Tick], int]:
    """Charge the ticks `measured` of a Mac's item on a platform device that a workgroup's booking holds (module
    docstring): those outside the minimum period, each rounded by itself. The ticks of no booking, which the runtime
    handler prices as before, and the number of price parts the charge took. `ids` are the item's checked organization,
    workgroup, task and session."""
    from agent_hub.billing import outbox as billing  # noqa: PLC0415 - the runtime handler imports this module

    booking = _booking(
        item.connection,
        ids[1],
        item.device,
        start=measured[0].begin,
        end=measured[-1].end,
        named=booking_of(body),
    )
    if booking is None:
        return measured, 0
    ours = [tick for tick in measured if booking.holds(tick)]
    others = [tick for tick in measured if not booking.holds(tick)]
    if not any(booking.uncovered(tick) for tick in ours):
        return others, 0
    parts = prices.priced_alone(item.connection, ours, item.now)
    for number, priced in enumerate(parts):
        runtimes = [left for tick in priced.ticks if (left := booking.uncovered(tick)) > 0]
        if not runtimes:
            continue
        billing.book(
            item,
            ids,
            kind="runtime",
            at=min(priced.end, item.now),
            amount=prices.ticks_charge(partial(mac_charge, priced.version.prices), runtimes),
            version=priced.version.version,
            quantity={
                "runtime_ms": sum(runtimes),
                "vm_kind": MAC,
                "size": MAC,
                "vm_id": body.vm_id,
                "booking_id": str(booking.id),
            },
            count=sum(runtimes),
            part=2 * number,  # part 1: the minimum of a booking the item starts (`agent_hub.macbooking.outbox`)
            triggered_by=body.triggered_by,
        )
    return others, len(parts)
