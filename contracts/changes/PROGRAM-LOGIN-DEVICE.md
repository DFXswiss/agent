# PROGRAM-LOGIN-DEVICE – the second program's login only to a device that runs it

Additive: one new purpose; nothing is removed or renamed.
The device feature `login.program` and the room for it (`devices[].features` up to 48 tokens,
`agent_hub.device.features.MAX_FEATURES`) came with the runner's handler of `program.login`
(`second-program-direct-access.md`); this change is the hub's and the clients' use of it.

- `api/me-devices.request.json` (`purpose`) and `api/me-devices.response.json` (`devices[].can`): the new value
  `program_login`, the device choice of `program.login` (the second agent program's subscription login, the owner
  decision of 2026-12-14).
  A device serves it only when its runner announced the feature `login.program` on its live channel
  (`Agent-Features`): its login area handles `program.login` and the program's device-code login command (the pinned
  build at an absolute path fixed in the runner's code, `config.PROGRAM_LOGIN_ARGV`) resolves, announced only
  together with `subscriptions`.
  A central executor takes it in place of a platform device only with that announcement
  (`agent_hub.requests.purposes`).
- `POST /v1/device-requests` of kind `program.login` to a device without `login.program` is `409 peer_outdated` with
  `detail.devices` naming it (`agent_hub.requests.store`), as for `telegram.link` and the feature `telegram`.
