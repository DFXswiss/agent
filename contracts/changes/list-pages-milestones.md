# Pages and totals of the parts of a milestone, and the state filter of the milestone list

Additive change, so that a page shows at most ten entries with the hub's total and a list page reads on.
Without the new parameters each read answers as before.

- `api/milestones.request.json`: optional `status` (`open`, `at_risk`, `overdue`): only the open milestones in that state now, whose number is `counts.<status>`; not with `state=ended`.
- `api/milestones.response.json`: `counts.ended` is counted up to 1001, which means more than 1000.
- `api/milestone.request.json`: optional `limit` (1-50).
- `api/milestone.response.json`: optional `totals` and `missing_items`, only in the answer to `limit`.
  Each part and each list of `missing` then holds its first `limit` rows.
- `api/INDEX.json`: `GET /v1/orgs/{org}/milestones/{milestone}/prs` (`milestone-prs`), `.../tasks` (`milestone-tasks`) and `.../items` (`milestone-items`), each with `limit` (1-50) and `cursor`, answering the rows, `total` and `next_cursor`.
- `enums/audit-actions.json`: `read.milestone.prs`, `read.milestone.tasks`, `read.milestone.items`, each with `audit/<action>.json`.

An older hub refuses the parameters with `400 request_invalid` and answers the new routes with `404 not_found`.
A client then reads the milestone once without `limit`, which holds every row.
