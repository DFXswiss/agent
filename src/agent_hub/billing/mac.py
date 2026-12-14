"""The runtime charge of a booked dedicated Mac (ADR-1106 section 4; 12-billing.md section 4).

A booking is charged at least its minimum period, whoever of the workgroup holds the Mac and whether anyone holds it.
The charge of the minimum period is booked once, when the booking starts (`agent_hub.macbooking.outbox`). The runtime
items of the Mac (`vm_kind` `mac`, the runner's meter) inside the minimum period are covered by it: `uncovered_ms`
gives the part of an item after the minimum period, which `agent_hub.billing.outbox.book_runtime` charges as runtime at
the Mac hour (`prices.mac_charge`). The part inside is still recorded for the USD equivalent
(`agent_hub.consumption.outbox`), so the consumption shows the time the Mac was held.

So a booking ended after one hour costs the minimum period, and one held 30 hours the minimum period plus six hours.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

import psycopg

Connection = psycopg.Connection[Any]
MICROSECOND = timedelta(microseconds=1)


def uncovered_ms(
    connection: Connection, wg_id: UUID, device_id: UUID, *, start: datetime, end: datetime, runtime_ms: int
) -> tuple[int, UUID | None]:
    """The part of a Mac runtime item of `[start, end)` outside the minimum period of the workgroup's booking on the
    device (rounded in favour of the customer), and that booking; `(runtime_ms, None)` when no booking overlaps the
    item: then it is charged as before."""
    row = connection.execute(
        "SELECT id, created_at, minimum_until FROM hub.mac_booking WHERE wg_id = %s AND device_id = %s"
        " AND state IN ('pending', 'active', 'ended') AND created_at < %s AND ends_at > %s"
        " ORDER BY created_at DESC LIMIT 1",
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
