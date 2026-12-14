"""The section `mac_bookings` of `GET /v1/device/state` (ADR-1106 section 3; `agent_hub.device.state`).

While the switch `mac_booking` is on, every device gets the live bookings whose box is in its stock, oldest first:
`{booking_id, wg_id, minimum_hours, minimum_until, ends_at, holder_session_id, holder_seq}` (`holder_session_id` and
`holder_seq` null while no session of the workgroup holds the Mac). The runner books a box for a member's booking that
has none yet, gives the Mac to the holder a member assigned (a `holder_seq` above the one it carries out; never to a
session of another workgroup or of another device), ends the Mac of a booking at its `ends_at` (a member's early end
moves it to the end's time) and erases the box only then; it never keeps a booked Mac past it. The presence of the
section also tells the runner that the hub decides bookings, so it names the duration of a `mac.request` in its
registration
(`agent_runner.operations.register`). While the switch is off the field is left out.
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
    found = []
    for booking in store.on_device(request.connection, request.device_id, request.now):
        held = store.holder(request.connection, booking.id)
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
    return {FIELD: found}


SECTION = Section((FIELD,), provide)
