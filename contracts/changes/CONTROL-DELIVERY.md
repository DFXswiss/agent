# CONTROL-DELIVERY – contract changes

Additive. A stop or interrupt the hub accepted with `ok` was lost when its WebSocket hint `session.control` did not
reach the runner (2026-12-03: seven stops, one arrived). The hint stays; neither action depends on it any more.

## API `POST /v1/sessions/{session}/control`
No schema change: `stop` of a session with a device moves it to `stopping` at once (before, only the device reported
`stopping`). The device state lists it `stopping`, and every reconcile of the runner stops it.

## API `GET /v1/device/state`
- New optional `interrupt_at` of a desired session: the hub time of the newest interrupt of a `working` session that
  has not taken effect yet (no transition of the session reached the hub since). The runner carries it out once. Older
  runners read past it.

## API `GET /v1/sessions/{session}`
- New optional `undelivered_control {action, at, since, reason}` (null without one): a stop or interrupt that has not
  taken effect 60 s after the hub accepted it; `reason` is `device_offline` or `not_carried_out`. Older clients ignore
  it; `agent-platform session show` passes it on.
