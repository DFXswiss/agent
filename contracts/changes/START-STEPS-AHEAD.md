# Every step of a start ahead of the device's outbox

Additive to [STARTS-AHEAD](STARTS-AHEAD.md): every message that was valid stays valid.

- `api/device-state.response.json`: optional `start_steps_ahead: true`: this hub takes the steps of a start after `vm_ready` ahead of the outbox as well.
  A hub of this change always sends it, beside `starts_ahead`.
- `api/device-outbox.request.json`: a push with `ahead` may also hold `sandbox_ready`, `agent_starting`, `prompt_delivering` and, as its last item, `working` or `failed`.
  The form of the body does not change, only which steps the hub takes.

A hub that sends only `starts_ahead` refuses such a push whole, so a runner sends these steps ahead only while the newest device state names `start_steps_ahead`.
An older runner ignores the field and sends them through the outbox.
Roll-out: hub first.

Fixtures: `device-state.response/valid/start-steps-ahead.json`, `device-state.response/invalid/start-steps-ahead-false.json`.
