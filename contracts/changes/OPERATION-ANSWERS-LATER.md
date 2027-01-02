# A registration of an operation is answered before its decision

Additive (ADR-5802): every message that was valid stays valid.

- `api/device-state.response.json`: optional `operation_answers_later: true`.
  A hub of this change always sends it.
- `api/device-operations.request.json`: optional `later: true`: the device takes `queued` as an answer.
- `api/device-operations.response.json`: a further form `{queued: <operation_id>}`, only as the answer of a registration with `later`.
  It decides nothing: the device carries nothing out before it has the decision.
- `POST /v1/device/operations/answer` (`device`, `api/device-operations-answer.{request,response}.json`): `{operation_id}` -> the decision as the registration answers it, or `queued` again.
  `404 not_found` when the hub does not hold the registration (any more); the device then sends the registration again.

An older hub refuses `later` with `400 request_invalid`, so a runner sends it only while the newest device state names `operation_answers_later`, and sends the registration without it when it is refused all the same.
An older runner sends no `later` and gets the decision as the answer, as before.
Roll-out: hub first.

Fixtures: `device-operations.response/valid/queued.json`, `device-operations.request/valid/later.json`, `device-operations.request/invalid/later-false.json`, `device-state.response/valid/operation-answers-later.json`, `device-state.response/invalid/operation-answers-later-false.json` and the directories of `device-operations-answer`.
