# SUB-RELEASE-ORGS – contract changes

ADR-027 section 3. ADR-788: the shared subscriptions of the device state follow the one rule of the list
`GET /v1/me/subscriptions` and of the placement, and name the organizations each is released for.

## API
- `GET /v1/device/state` (`api/device-state.response.json`): `subscriptions.api` is 5; every row of
  `subscriptions.shared` carries the required `orgs` - the organizations the device serves whose sessions may use the
  subscription, sorted, at least one, each a UUID.
  A runner before this change ignores the field; for a runner of this
  change a row without it releases nothing (it never widens a release) and is no known end of a running session.
  Fixtures: `valid/subscriptions-shared.json` and
  `valid/subscriptions-duplicates.json` carry it; `invalid/subscriptions-shared-without-orgs.json`,
  `invalid/subscriptions-shared-orgs-empty.json` and `invalid/subscriptions-shared-orgs-not-uuid.json` are refused.
