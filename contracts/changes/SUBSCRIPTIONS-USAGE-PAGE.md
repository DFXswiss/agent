# SUBSCRIPTIONS-USAGE-PAGE – "Who used how much" on a sub-page of "My subscriptions"

Additive contract change (ADR-027 section 3).
The web client's page "My subscriptions" (`/subscriptions`, 06-web.md
section 4.0) no longer shows the overview "Who used how much" (ADR-103).
It has a sub-page of its own,
`/subscriptions/usage`, linked from the page; a link leads back.

- `enums/ui-views.json`: the pattern `/subscriptions/usage` of the view type `settings`, the type of `/subscriptions`,
  so the UI health report names the sub-page instead of counting it as `other`.
  The list of view types does not change,
  so the hub's copy (`agent_hub.telemetry.views`) stays as it is.

No endpoint, field or event changes: the sub-page reads the same `GET /v1/me/subscriptions` and
`GET /v1/me/subscriptions/usage` the page read before; `/subscriptions` no longer reads the usage.
