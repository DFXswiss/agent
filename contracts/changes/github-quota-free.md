# The free share of the GitHub quota - contract changes

ADR-027 section 3 (additive).
The owner's order of 2026-12-28: the GitHub quota shows as one large figure how much of it is still free.

## API

- Endpoint: `GET /v1/platform/github-quota` (`platform-github-quota.response`)
  - New field: `free`, `{limit, remaining, percent, usable, live, reset_at}` of all identities together on every page, or null while none has a live window
  - The fields before it are unchanged

## View types

`enums/ui-views.json`, reported as `home`: every GitHub identity with its free share (`/o/:org/github-quota`).

## Data

Migration `20261228161000_github_quota_free`: `rate_limit`, `remaining`, `free_percent`, `usable` and `live` of `hub.github_quota_scarcest`, all NULL until the first pass of the job `github_budgets.quota` and while no identity has a live window.
