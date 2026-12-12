# CALM-PAGES – the sub-pages of the calm pages

Additive contract change (ADR-027 section 3).
A page of the web client opens with a compact overview; its full list
and the detail of one item are sub-pages with their own addresses (ADR-796, 06-web.md section 12.3c).
The pages
converted with that rule get these routes:

- Landing page: `/subscriptions`
  - Sub-pages: `/subscriptions/all` (every subscription in its category, on three levels)
- Landing page: `/subscriptions/usage`
  - Sub-pages: `/subscriptions/usage/all` (every subscription of the answer), `/subscriptions/usage/:subscription` (the people and sessions of one subscription)
- Landing page: `/subscriptions/manage`
  - Sub-pages: `/subscriptions/manage/all` (every subscription of the user with search, order and filters)
- Landing page: `/platform/fleet`
  - Sub-pages: `/platform/fleet/all` (every device), `/platform/fleet/:device` (one device with its VMs in groups)
- Landing page: `/settings/connections`
  - Sub-pages: `/settings/connections/vault` (every item of one collection of the agent vault, ADR-904 S1e; under the view type `settings`)

- `enums/ui-views.json`: the patterns of the sub-pages, each under the view type of its landing page (`settings` for
  the pages of "AI subscriptions", `platform-fleet` for the platform overview), so the UI health report names them instead of counting them as `other`.
  The list
  of view types does not change, so the hub's copy (`agent_hub.telemetry.views`) stays as it is.

No endpoint, field or event changes: a sub-page reads what its landing page read before.
The hub serves each new
route like every route of the web client (`agent_hub.static_routes.SPA_ROUTES`).
