# FIX-02, amendment 2026-12-11 – contract changes (the continuation after a model error is shown and follows the provider)

ADR-027 section 3 (additive).
Decision: `docs/platform/decisions/FIX-02.md`, section 5, "Later change (2026-12-11)".

## Guest (`guest/journal/record.json`, guest change `RETRY-AFTER`)
- `body_usage` adds the optional `retry_after` (integer seconds, 0 to 999999999): present only on an error answer
  (status 400 or more) whose provider sent a `Retry-After` of whole seconds.
  A runner before this change never reads
  it; the guest of a golden before it never sends it (the runner then waits its own first wait).

## Outbox (`outbox/objects.json`)
- `body_session_wait.cause` adds `model_retry`: the time the platform continues by itself the turn of the session that
  a model rate limit, an overload or a server error ended (null: no such continuation is due any more), kept apart from
  the model-quota wait and the GitHub wait; `dfx_choice` is then false.
  A runner sends it only to a hub with
  `model_fallback.api` 4 or more.
- `body_access_observation`: a `429` has a form of its own, `{session_id, seq, status: "429", retry_after?, at}`
  (`401`, `403` and `402` keep the form without it), with the optional `retry_after`: the provider's `Retry-After` of
  that `429` in whole seconds (review 2 of #903).
  Fixtures: `fixtures/outbox/access_observation/valid/
  limited-retry-after.json`, and `invalid/retry-after-*.json` (with a `401`, negative, text, null).
  The hub keeps it
  (`hub.access_observation.retry_after`) and marks the access used up until `at + retry_after` when that is longer
  than its streak window.
  A runner sends it only to a hub with `model_fallback.api` 4 or more; an older hub
  refuses the field.

## API
- `device-state.response.json`: `model_fallback.api` 4 - the hub accepts the cause `model_retry` in `session_wait`
  and `retry_after` of a `429` in `access_observation`.
- `enums/attention.json`: `working/model_retry` (appended; the category is `blocked` since [ADR-4686](ADR-4686.md)).
  `attention_row.wait_until` (unchanged form) is also on
  `model_retry` (`api/objects.json`, description).
  Clients show an unknown reason with the generic text of its category,
  so devices and clients update in any order.
  Fixture: `fixtures/api/orgs-attention.response/valid/model-retry.json`.
