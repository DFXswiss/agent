"""A dedicated Mac booked by a workgroup for at least 24 hours (ADR-1106, amending ADR-325; KONZEPT E-86).

The booking of a whole Mac mini belongs to the workgroup, never to one session or task. The hub decides it - which
workgroup holds the booking, for how long at least, which of its sessions holds the Mac now, when it ends - and the
runner of the device whose stock holds the box carries out the order (`mac_booking` of the registration answer of
`mac.request` and `mac.release`, the device-state section `mac_bookings`). Only behind the hub switch `mac_booking`
(`agent_hub.features.MAC_BOOKING`) and only towards a runner that announced `mac.booking`.

- `store`: the booking and its holders (migration `20261214091252_mac_booking`).
- `registration`: the decisions of the registration of `mac.request` and `mac.release`.
- `outbox`: the activation of a booking when its `mac.request` succeeded, with the charge of its minimum period.
- `device_state`: the section `mac_bookings` of `GET /v1/device/state`.
- `routes`: the booking of a workgroup for its members, and its end by a member once the minimum period passed.
"""
