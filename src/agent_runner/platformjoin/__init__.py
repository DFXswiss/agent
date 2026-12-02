"""A certified platform device joins every organization with platform access by itself (ADR-XE50, rule E-50).

`reconcile`: the reconcile step `platformjoin` (order 85, after the catch-up) signs, for every organization of
`platform_join` in `GET /v1/device/state`, the device's own `device_assign_org` at the head the hub names and sends it
to `POST /v1/device/platform-join`. The keys of the organization reach the device afterwards by the catch-up of every
holder (04-crypto.md section 5.11); the next reconcile run fetches and verifies the organization's log like the log
of any other organization of the device.
"""
