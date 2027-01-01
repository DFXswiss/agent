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
- Landing page: `/o/:org`
  - Sub-pages: `/o/:org/situation` (every task of one situation of the start page, `?show=`; under the view type `home`), `/o/:org/people` (every person with open main agents, the view "By person" of the start page; under the view type `home`)
- Landing page: `/o/:org/tasks`
  - Sub-pages: `/o/:org/tasks/all` (every task of the readable workgroups with the table, the board, the saved views and every filter; under the view type `tasks.overview`)
- Landing page: `/o/:org/w/:wg`
  - Sub-pages: `/o/:org/w/:wg/all` (every task of one workgroup with its filters; under the view type `tasks`)
- Landing page: `/o/:org/pulls` and `/o/:org/w/:wg/pulls`
  - Sub-pages: `/o/:org/pulls/all` and `/o/:org/w/:wg/pulls/all` (every open pull request of the workgroup with search, order and filters; under the view type `pulls`)
  - Sub-pages: `/o/:org/pulls/people` and `/o/:org/w/:wg/pulls/people` (every responsible person of the open pull requests older than 24 hours, PR-STALE-BY-PERSON; under the view type `pulls`)
  - Sub-pages: `/o/:org/pulls/obligations` and `/o/:org/w/:wg/pulls/obligations` (the merged pull requests of the workgroup whose reviews or fixes are pending, `GET …/pr-links?state=obligation`, ADR-1153; under the view type `pulls`)
  - Sub-page: `/o/:org/w/:wg/pulls/release-keys` (every key the person can approve a production release with, `GET /v1/me/approval-passkeys`, ADR-1821 section 2; under the view type `pulls`)
- Landing page: `/o/:org/repos/:owner/:name`
  - Sub-page: `/o/:org/repos/:owner/:name/branches` (every red check, row and pull request behind its red branches with search and filters, ADR-4679; under the view type `other`)
- Landing page: `/o/:org/repos/measuring`
  - Sub-page: `/o/:org/repos/measuring/runs/all` (every measuring run of develop with search and filters, ADR-2852; under the view type `other`, as the repository overview)
  - Sub-page: `/o/:org/repos/measuring/nights/all` (every night without a measuring run with search and filters, ADR-2852; under the view type `other`)
  - Sub-page: `/o/:org/repos/measuring/given/all` (every row of develop that needs a person before it is too old, with search and filters, ADR-2852; under the view type `other`)

- `enums/ui-views.json`: the patterns of the sub-pages, each under the view type of its landing page (`settings` for
  the pages of "AI subscriptions", `platform-fleet` for the platform overview), so the UI health report names them instead of counting them as `other`.
  The list
  of view types does not change, so the hub's copy (`agent_hub.telemetry.views`) stays as it is.

No endpoint, field or event changes: a sub-page reads what its landing page read before.
The hub serves each new
route like every route of the web client (`agent_hub.static_routes.SPA_ROUTES`).
