# E-58 (usable GitHub accounts and the device of a purpose) – contract changes

Rule E-58 of the owner (a business figure, state or rule is computed once, by the hub, and served on a route); change
notes in ADR-078 and ADR-035.

## API (`api/github-identities-list.response.json`, `api/me-devices.request.json`, `api/me-devices.response.json`,
`api/objects.json`)

- `GET /v1/me/github-identities` gains the required `choices[]` (new object `github_choice {wg_id, usable,
  automatic}`): per workgroup the caller has access to, the records a task there may choose and the one "Automatic"
  acts with.
  An answer without `choices` (the form before) is refused by the clients
  (`fixtures/api/github-identities-list.response/invalid/missing-choices.json`).
- `GET /v1/me/devices`: every row gains the required `can[]` (`github_sign_in`, `github_oauth_app`,
  `subscription_login`, `subscription_parallel`, `subscription_screen`); a row without it is refused
  (`fixtures/api/me-devices.response/invalid/missing-can.json`).
  The new query `purpose` (`request`, the five above,
  `pull_status`) with `org`, `wg` and `task` orders the rows for the purpose, adds `in_wg` to every row while `wg` is
  given and `preferred` (device ID or null) to the answer.

Shared fixtures that the hub's tests produce and the web client's and agent tool's tests read:
`fixtures/api/github-identities-list.response/valid/choices.json`, `fixtures/api/me-devices.response/valid/purpose.json`.

## Rules without a contract change
- `400 request_invalid` for an unknown `purpose`, a malformed `org`/`wg`/`task`, `org`/`wg`/`task` without `purpose`
  and `pull_status` without `wg`; `404 not_found` for a `task` the caller cannot read.
