# HOME-TOTALS – the counters over every organization, summed by the hub

Additive contract changes (ADR-027 section 3).
Rule E-58 of the owner (2026-12-04): a business figure is computed once,
by the hub, and its clients show it.
The start page's tiles, their sum "open" and the task dashboard's counters were
summed by the web client and by the agent tool from one answer per organization; the hub sums them now.

- `api/orgs-attention-summary.response.json`: the count `open_total` (required): every open task, the sum of the nine
  situations `open_answer` … `open_working`.
- `api/me-attention-summary.request.json` and `.response.json` (new, `GET /v1/me/attention/summary`, right `user`,
  read `read.me.attention.summary`): query `since` as for one org → `{total, orgs: [{org_id, summary}]}`.
  `orgs` holds
  the answer of `GET /v1/orgs/{org}/attention/summary` for every org the caller is an active member of, newest org
  first as in `GET /v1/me`; `total` holds every counter summed over them (the start page's tiles and "open").
- `api/me-tasks-counts.request.json` and `.response.json` (new, `GET /v1/me/tasks/counts`, right `user`, read
  `read.me.tasks.counts`): the filters of `GET /v1/orgs/{org}/tasks/counts` → its answer form, over the readable
  workgroups of every org of the caller except the ones `exclude_org` names (repeated, 1-100 IDs) – the task
  dashboard names the organizations it does not list (an unverified log, or one a saved view did not choose), so it
  never counts one it does not show, and names none while it lists all of them, so any number of organizations fits
  the address.
  With `wg` (repeated, 1-100 IDs, not together with `exclude_org`) it counts exactly these workgroups:
  the ones a saved view of the dashboard chose in one or several organizations (ADR-455 section 6), or, beyond 100
  organizations left out, the listed ones; one the caller cannot read is `404`.
  Clients ask one organization with at
  most one workgroup on that organization's route and everything else here.
- `audit/read.me.attention.summary.json`, `audit/read.me.tasks.counts.json` (new read actions,
  `enums/audit-actions.json`).

The web client and `agent task overview` read these values and no longer add counters of several organizations or the
situations of one; a hub of before this change answers `404` for the two routes, and its per-org summary without
`open_total` is refused by the clients of this change.
