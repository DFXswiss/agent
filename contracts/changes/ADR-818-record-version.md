# ADR-818 section 6, amendment 2026-12-14 – contract changes (a refusal names the record version the gateway held)

ADR-027 section 3 (additive).
Decision: `docs/platform/adr/818-the-hub-chooses-the-subscription-of-a-session.md`, section 6, "Amendment 2026-12-14".

## Outbox (`outbox/objects.json`)
- `body_access_observation`: the form of a `401`, `403` and `402` adds the optional `record_version` (integer, 1 to 2147483647): the version of the further subscription record the session's gateway held when the guest journaled the answer.
  A runner sends it only for a further subscription (a record of the organization, the pool entry `sub-<record ID>`), never for a token file, an own subscription or another access.
  A `429` and `model_not_in_plan` keep their forms without it.
  Fixtures: `fixtures/outbox/access_observation/valid/refused-record-version.json`, and `invalid/record-version-*.json` (with a `429`, zero, above the maximum, null).
  The hub keeps it (`hub.access_observation.record_version`, hub migration `20261214165218_observation_record_version`) and judges the refusal by it: another version than the record's current one blocks nothing; the current one blocks nothing within 180 s of the hub's write of the record and blocks that version later.
  A runner sends it only to a hub with `model_fallback.api` 5 or more; an older hub refuses the field.

## API
- `device-state.response.json`: `model_fallback.api` 5 - the hub accepts `record_version` of a `401`, `403` or `402` in `access_observation`.
  A runner before this change never reads the new version and sends no `record_version`; the hub judges such an observation by the time of its write of the record, as before, so hub and runners update in any order.
