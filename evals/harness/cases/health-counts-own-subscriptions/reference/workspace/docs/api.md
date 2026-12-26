# API

## `GET /v1/health/subscriptions`

Answers `{"status", "checked_at", "waiting", "causes", "oldest_since"}` for the one configured organization.
The count covers only the records the organization owns itself, by the rule of `waiting` below, so its admins can always clear it.
A member's record never counts, also not one released to the organization, and neither does a token file of the operator.
The answer holds counts and fixed words only: no name, no record ID, no owner.

## `GET /v1/orgs/{org}/subscriptions`

Lists the records the organization owns to its admins.
`waiting` marks the records that wait for a login by an admin (`summary.org_requests`).
