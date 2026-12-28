# Pages and totals of the monitors, the community mutes, the support releases and the attention list

Additive change of four reads, so that a page shows at most ten entries with the hub's total and a list page reads on.
Without the new parameters each read answers as before, except the mutes, which are cut at 1000.

- `api/monitors-list.request.json`: optional `state`, `before` and `limit` (1-100).
- `api/monitors-list.response.json`: optional `next_before`, only in the answer to `before` or `limit`.
  `total` counts under the filter `state`, `by_state` always without it; both are exact, as before.
  `truncated` says that more monitors follow.
- `api/community-mutes-list.request.json`: optional `before` and `limit` (1-200).
- `api/community-mutes-list.response.json`: optional `total` (up to 1001) and `next_before`, only in the answer to `before` or `limit`.
  Without them the hub lists at most the newest 1000 mutes and says `truncated` when more bind.
  The web client reads every page; the agent tool says that its list is cut.
- `api/support-releases.request.json`: optional `before` and `limit` (1-200).
- `api/support-releases.response.json`: optional `total` (up to 10001) and `next_before`, only in the answer to `before` or `limit`.
- `api/orgs-attention.response.json`: optional `total`, only in the answer without `before`: the records the filters of the request leave together (`category`, `overview` or `situation`, with `mine` and `since`), counted up to 1001, which means more than 1000.
  The request is unchanged, and the counters of the summary do not know every combination of these filters.

A monitor that changes while a client reads on moves to the top: the client keeps one entry per `task_id`.
