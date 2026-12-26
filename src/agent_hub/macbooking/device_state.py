"""The section `mac_bookings` of `GET /v1/device/state` (ADR-1106 section 3; `agent_hub.device.state`).

While the switch `mac_booking` is on, every device gets the live bookings whose box is in its stock, oldest first,
except a booking still pending on the `mac.request` that created it (`store.pending_request`: that request books the box
in the runner's queue, and if it fails or expires the booking is void):
`{booking_id, wg_id, minimum_hours, minimum_until, ends_at, holder_session_id, holder_seq}` (`holder_session_id` and
`holder_seq` null while no session of the workgroup holds the Mac). The runner books a box for a member's booking that
has none yet, gives the Mac to the holder a member assigned (a `holder_seq` above the one it carries out; never to a
session of another workgroup or of another device), ends the Mac of a booking at its `ends_at` (a member's early end
moves it to the end's time) and erases the box only then; it never keeps a booked Mac past it. The presence of the
section also tells the runner that the hub decides bookings, so it names the duration of a `mac.request` in its
registration
(`agent_runner.operations.register`). While the switch is off the field is left out.

After them come the bookings a member cancelled while they waited for their box (`store.cancelled_on_device`), within
their minimum period from the cancel, newest first, each with `cancelled: true`, `ends_at` the time of the cancel and no
holder: the runner may have booked a box for one before the cancel reached it, and it releases that box at once; the hub
charges its runtime nothing (`agent_hub.billing.mac.cancelled`, ADR-1106 section 2: a cancelled booking costs nothing).
A runner from before reads such an entry as a booking without a holder that ended at the cancel: it books no box for it
and ends one it has once its own minimum period passed, as when the section no longer named it.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from agent_hub.crypto.encoding import format_time
from agent_hub.device.state import OMIT, Section, StateRequest
from agent_hub.features import MAC_BOOKING
from agent_hub.macbooking import store

FIELD = "mac_bookings"


def provide(request: StateRequest) -> Mapping[str, Any]:
    if not request.config.features.enabled(MAC_BOOKING):
        return {FIELD: OMIT}
    found: list[dict[str, Any]] = []
    for booking, held in store.on_device(request.connection, request.device_id, request.now):
        if store.pending_request(booking):
            continue  # its own mac.request books the box (in the runner's queue); the runner books none for it here
        found.append(
            {
                "booking_id": str(booking.id),
                "wg_id": str(booking.wg_id),
                "minimum_hours": booking.minimum_hours,
                "minimum_until": format_time(booking.minimum_until),
                "ends_at": format_time(booking.ends_at),
                "holder_session_id": None if held is None else str(held.session_id),
                "holder_seq": None if held is None else held.seq,
            }
        )
    for booking in store.cancelled_on_device(request.connection, request.device_id, request.now):
        assert booking.ended_at is not None  # a void booking has ended (the table's check)
        found.append(
            {
                "booking_id": str(booking.id),
                "wg_id": str(booking.wg_id),
                "minimum_hours": booking.minimum_hours,
                "minimum_until": format_time(booking.minimum_until),
                "ends_at": format_time(booking.ended_at),
                "holder_session_id": None,
                "holder_seq": None,
                "cancelled": True,
            }
        )
    return {FIELD: found}


SECTION = Section((FIELD,), provide)
