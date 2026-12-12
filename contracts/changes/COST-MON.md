# COST-MON – Cost monitoring of an organization

Additive contract changes (ADR-027 section 3) of [ADR-1010](../../docs/platform/adr/1010-cost-monitoring.md): two new
routes behind the new feature switch `cost_monitoring`, their read logs, and the new table `hub.cost_hour` (hub
migration `<UTC timestamp>_cost_hour`).

An older client ignores the new field of `GET /v1/config`. An older hub sends no `cost_monitoring`, which every client
reads as "cost monitoring is off": the switch is the hub's (ADR-906 section 11), no client holds one of its own.

## The switch

- `api/config.response.json`: optional `features.cost_monitoring` (boolean), from `src/agent_hub/features.json` (on
  in `dev` and `local`, off in `stg` and `prd`). Optional, unlike `work_management`: a hub from before this change
  sends `features` without it.
- Fixtures: `valid/features-cost-monitoring.json`, `invalid/features-cost-monitoring-not-boolean.json`.
- While it is off both routes answer like unknown paths (`404 not_found`).

## The routes (03-api.md section 4.11b)

- `GET /v1/orgs/{org}/costs` (`org:member`, read log `read.org.costs`): `api/org-costs.request.json` (query `period`,
  `from`, `to`, `bucket`, `tz`, `people=all`, `tasks=all`) and `api/org-costs.response.json`.
- `GET /v1/orgs/{org}/costs/people/{user}` (`org:member`, read log `read.org.costs.person`):
  `api/org-costs-person.request.json` (the same period parameters and `before`) and
  `api/org-costs-person.response.json`.
- Errors are existing codes: `400 request_invalid` with the pointer of the parameter, `404 not_found` for a caller who
  is no active member, an unknown or a malformed organization.
- Audit: `read.org.costs`, `read.org.costs.person` (empty detail, `audit/read.org.costs*.json`).
