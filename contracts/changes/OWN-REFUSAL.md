# OWN-REFUSAL – contract changes (the gateway's own refusal is no observation of the provider's access)

ADR-027 section 3 (additive).

## Guest (`guest/journal/record.json`, guest change `OWN-REFUSAL`)
- `body_usage` adds the optional `gateway_refusal` (`const: true`): present only when the gateway answered the request itself, without an answer of the provider.
  These are a missing credential (`503`), the turn gate (`403`), a model outside the allow-list (`400`), the daily budget (`429`) and a provider it could not reach (`502`).
  The runner sends no `access_observation` for such a record and brings no quota read forward.
  A runner before this change never reads the field and reports such a record as before.
  The guest of a golden before this change never sends it.
  Fixtures: `fixtures/guest/journal/usage/valid/gateway-refusal.json`, `invalid/gateway-refusal-false.json`.
