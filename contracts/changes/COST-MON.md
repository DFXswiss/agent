# COST-MON – Cost monitoring of an organization

Additive contract changes (ADR-027 section 3) of [ADR-1010](../../docs/platform/adr/1010-cost-monitoring.md): two new
routes behind the new feature switch `cost_monitoring`, their read logs, and the new table `hub.cost_hour` (hub
migration `20261212093011_cost_hour`).

An older client ignores the new field of `GET /v1/config`.
An older hub sends no `cost_monitoring`, which every client
reads as "cost monitoring is off": the switch is the hub's (ADR-906 section 11), no client holds one of its own.

## The switch

- `api/config.response.json`: optional `features.cost_monitoring` (boolean), from `src/agent_hub/features.json` (its
  line per environment is the switch's only place).
  Optional, unlike `work_management`: a hub from before this change
  sends `features` without it.
- Fixtures: `valid/features-cost-monitoring.json`, `invalid/features-cost-monitoring-not-boolean.json`.
- While it is off both routes answer like unknown paths (`404 not_found`).

## The routes (03-api.md section 4.11b)

- `GET /v1/orgs/{org}/costs` (`org:member`, read log `read.org.costs`): `api/org-costs.request.json` (query `period`,
  `from`, `to`, `bucket`, `tz`, `people=all`, `tasks=all`, `people_sort`, `tasks_sort`, `models_sort`) and
  `api/org-costs.response.json`.
- `GET /v1/orgs/{org}/costs/people/{user}` (`org:member`, read log `read.org.costs.person`):
  `api/org-costs-person.request.json` (the same period parameters, `sort` and `before`, an opaque cursor) and
  `api/org-costs-person.response.json`.
- The orders are the hub's (`<key>_desc|asc`; fixtures `valid/sorted.json`, `invalid/people-sort-by-number.json`,
  `invalid/tasks-sort-by-name.json`, `invalid/sort-by-tasks.json`, `valid/models-sorted.json`,
  `invalid/models-sort-by-number.json`).
- Both answers name the caps they cut their lists at (`limits`: overview `{people, tasks, models}`, person `{tasks,
  models}`) and the number of models before the cut (`models_count`); the person route takes `models_sort` too
  (fixtures `org-costs-person.request/valid/models-sorted.json`, `invalid/models-sort-by-number.json`,
  `org-costs.response/invalid/limits-without-models.json`, `invalid/models-count-negative.json`,
  `org-costs-person.response/invalid/without-models-count.json`, `invalid/limits-with-people.json`).
- `models` holds at most 1000 models; both answers name a longer list with the optional `models_truncated: true`
  (fixtures `org-costs.response/valid/empty-truncated.json`, `org-costs-person.response/valid/models-truncated.json`,
  `invalid/models-truncated-false.json`).
  There is no search parameter: the hub reads no
  name and no title, so a client searches the rows it holds (`#q=`, D-796-4).
- `rates.market_prices` of the overview (the market price list with its sources) is optional: the hub sends it only to
  an `org:admin`, the rule of `GET /v1/orgs/{org}/market-prices` (ADR-477 section 7), and leaves it out for every other
  member (fixture `org-costs.response/valid/member-without-market-prices.json`).
  Absent, not empty: an empty list means
  that no market price was in force in the span.
- Errors are existing codes: `400 request_invalid` with the pointer of the parameter, `404 not_found` for a caller who
  is no active member, an unknown or a malformed organization.
- Audit: `read.org.costs`, `read.org.costs.person` (empty detail, `audit/read.org.costs*.json`).
