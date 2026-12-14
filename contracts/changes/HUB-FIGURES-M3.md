# HUB-FIGURES-M3 – usage, consumption, billing and prices served by the hub

Owner's decision of 2026-12-04: a business figure is computed once, by the hub; the web client and the agent tool show
it ([ADR-477](../../docs/platform/adr/477-what-every-task-has-consumed.md) and
[ADR-062](../../docs/platform/adr/062-prepaid-credit-and-usage-billing.md), "Change (2026-12-04)").

- `api/task-consumption.response.json`: `total.cache_tokens` (cache read + cache write) and `total.context_share`
  (number or null: the share of its context window the current main session's last request filled) - the figures of
  the chat's usage strip, which the web no longer sums from the per-session counters; `sizes` (cores, MiB and disk GiB
  of each work VM size, `$defs/size_capacity`), so no client keeps a table of sizes.
  The reserved capacity the clients
  showed is the `vcpu` and `memory` quantity of `total.equivalent.resources` (unchanged).
- `api/objects.json` `task_usage` (new): the task totals of the usage strip - `input_tokens`, `output_tokens`,
  `cache_tokens`, `value_micro_usd`, `value_bases`, `context_share` and `updated_at` (the task's newest counter, null
  before the first one) - computed once by the hub (`agent_hub.consumption.totals.usage_totals`, which also fills the
  consumption summary above).
  `api/task-get.response.json` carries it as `usage` (required), and `ws/sse/objects.json`
  `data_session` as `task_usage` after a `usage` outbox item and when a new main session is created (absent in frames
  of other state changes), so the strip shows
  live figures without reading the consumption answer.
- `api/org-billing.response.json`: `price_list.customer` (`objects.json#/$defs/customer_prices`: per model of the list
  USD per million input and output tokens after the factor `platform`, per VM size except `default` USD per hour),
  which the clients no longer derive from `price_list.body`; `total_micro_usd` on every row of `days` and `workgroups`.
- `api/objects.json` `charge_person`, `api/task-charges.response.json` `sessions[]`,
  `api/workgroup-charges.response.json` `tasks[]`: `total_micro_usd`, the row's token plus runtime charges.

All new fields are required: the hub and the web are released together, and the agent tool calls an answer without
them `response_invalid` (the web `unavailable`) or leaves the row out, as it does for every malformed row.
Fixtures
refuse the old forms (`invalid/day-without-total.json`, `invalid/person-without-total.json`,
`invalid/price-list-without-customer.json`, `invalid/session-without-total.json`, `invalid/task-without-total.json`,
`invalid/total-without-cache-tokens.json`, `invalid/total-without-context-share.json`, `invalid/without-sizes.json`,
`task-get.response/invalid/without-usage.json`).
`valid/shown.json` of `org-billing.response` and of `task-consumption.response` are the shared fixtures: the hub test
produces their figures, the web test renders them and the tool test prints them; `task-get.response/valid/usage.json`
carries the strip's figures of the same data as the task answer's `usage`, which the hub test produces and the web's
usage strip renders.
