# COST-WARNING – a warning to the task owner when a task gets expensive

Additive changes (ADR-027 section 3). `docs/platform/spec/03-api.md` section 4.11b, `02-data-model.md` sections 2.6
and 2.8, `04-crypto.md` section 7.

- `api/org-cost-warning.request.json`, `api/org-cost-warning.response.json`: `GET /v1/orgs/{org}/cost-warning`
  (`org:member`) answers the thresholds of the cost warning in force for the organization, `usd_micro` (the task's USD
  equivalent in micro-USD, ADR-477 section 7) and `requests` (its model requests), each with `usd_micro_default` /
  `requests_default` (true: the platform's default, 150 USD and 2,000 requests).
- `api/org-cost-warning-put.request.json`, `api/org-cost-warning-put.response.json`: `PUT /v1/orgs/{org}/cost-warning`
  (`org:admin`) `{usd_micro, requests}`, each a positive integer or null for the default; answers as `GET`.
- `api/objects.json`: the notification kind `task.cost` and its `ref` form in `notification_row.ref`
  (`^(usd|requests):[1-9][0-9]{0,12}$`: the measure and the threshold reached, micro-USD or a count); fixtures
  `fixtures/api/notifications-list.response/valid/task-cost.json`, `invalid/task-cost-ref-zero.json`.
- Audit actions (`enums/audit-actions.json`): `org.cost_warning` with the detail `{usd_micro, requests}`
  (`audit/org.cost_warning.json`) and the read log `read.org.cost_warning` (`audit/read.org.cost_warning.json`, empty
  detail).
- Fixtures: `fixtures/api/org-cost-warning*.{request,response}/`, `fixtures/audit/org.cost_warning/`,
  `fixtures/audit/read.org.cost_warning/`.
- Hub storage: migration `0075_task_cost_warning` (`hub.org_cost_warning`, exported with the organization; the
  notification kind `task.cost`; the index `usage_counter_updated`).

Rollout: hub first (migration, then the code). An older web client shows a `task.cost` row with its neutral text of an
unknown kind (`notifications.text.unknown`) until it is updated; nothing else reads the new endpoints.
