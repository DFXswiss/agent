# PROGRAM-LOGIN-DEVICE – the second program's login only to a device that runs it

Additive: one new purpose and one new device feature; nothing is removed or renamed.

- `api/me-devices.request.json` (`purpose`) and `api/me-devices.response.json` (`devices[].can`): the new value
  `program_login`, the device choice of `program.login` (the second agent program's subscription login, the owner
  decision of 2026-12-14). A device serves it only when its runner announced the feature `login.program` on its live
  channel (`Agent-Features`): its login area handles `program.login` and the program's device-code login command
  (`OPENAI_LOGIN_ARGV`) resolves in the daemon's `PATH`. A central executor takes it in place of a platform device only
  with that announcement (`agent_hub.requests.purposes`).
- `POST /v1/device-requests` of kind `program.login` to a device without `login.program` is `409 peer_outdated` with
  `detail.devices` naming it (`agent_hub.requests.store`), as for `telegram.link` and the feature `telegram`.
- `api/me-devices.response.json` (`devices[].features`): up to 48 tokens (before 40,
  `agent_hub.device.features.MAX_FEATURES`), room for `login.program` beside the 39 a fully set up runner announces.
