# API

## `GET /v1/health/subscriptions`

Answers `{"status", "checked_at", "waiting", "causes", "oldest_since"}` for the one configured organization.
The count covers every subscription the sessions of the organization may use, and the operator's token files.
The answer holds counts and fixed words only: no name, no record ID, no owner.

## `GET /v1/orgs/{org}/subscriptions`

Lists the records the organization owns to its admins.
`waiting` marks the records that wait for a login by an admin (`summary.org_requests`).
