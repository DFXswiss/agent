# The steps of a start ahead of the device's outbox

Additive: every message that was valid stays valid.

- `api/device-state.response.json`: optional `starts_ahead: true`: this hub takes the steps of a start before the older items of the device's outbox.
  A hub of this change always sends it.
- `api/device-outbox.request.json`: optional `ahead`: the items are the steps `vm_assigning` and `vm_ready` of one session, sent before older items of the device.
  The items are the ones of the outbox, with their own `origin_seq`, and they stay in the outbox as well.
  Absent or false means the next items of the stream, as before.

The answer keeps its shape.
The push changes neither the stream position nor a receipt, and `acked_through` names the position as it is.
A step the hub has already is `replayed`, also when it comes later with the outbox.

An older hub refuses the whole body with the field, so a runner sends it only while the newest device state names `starts_ahead`.
An older runner ignores the field of the device state and sends everything through the outbox.
Roll-out: hub first.

Fixtures: `device-outbox.request/valid/ahead.json`, `device-outbox.request/invalid/ahead-not-boolean.json`, `device-state.response/valid/starts-ahead.json`, `device-state.response/invalid/starts-ahead-false.json`.
