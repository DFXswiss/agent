# The answer to an outbox push waits for no turn

Additive ([ADR-048](../../docs/platform/adr/048-outbox-push-pacing-start-to-start.md), amendment of 2027-01-02): every message that was valid stays valid.

- `api/device-state.response.json`: optional `outbox_answers_later: true`: this hub takes `later` with a push.
  A hub of this change always sends it.
- `api/device-outbox.request.json`: optional `later: true`, also together with `ahead` or `needs`.
- `api/device-outbox.response.json`: a second form `{queued: <id>}`, only for a push with `later` that is not stored within a short time.
  It acknowledges nothing.
- New endpoint `POST /v1/device/outbox/answer` with `{push: <id>}` (`api/device-outbox-answer.*.json`): the push's own answer in the form of `POST /v1/device/outbox`, a refusal or failure of the push included, or `{queued: <id>}` again.
  `404 not_found`: this hub does not hold that push any more.
  The device sends the items again, and those that were stored are `replayed`.

A hub before this change refuses a push with `later` as a whole (`400 request_invalid`) and stores nothing of it.
So a runner sends `later` only while the newest device state names `outbox_answers_later`; refused all the same, it sends the push at once without it.
An older runner ignores the field, never gets `queued`, and its request waits for its push as before.
Roll-out: hub first.
The runner version rises by the raise file `runner_raises/PR-5783.json` of both packages, kind `rule`; `MINIMUM` stays.

Fixtures: `device-outbox.request/valid/later.json`, `device-outbox.request/invalid/later-not-boolean.json`, `device-outbox.response/valid/queued.json`, `device-outbox.response/invalid/queued-with-results.json`, `device-outbox-answer.request/`, `device-outbox-answer.response/`, `device-state.response/valid/outbox-answers-later.json`, `device-state.response/invalid/outbox-answers-later-false.json`.
