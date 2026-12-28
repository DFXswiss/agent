# The GitHub quota over time - contract changes

ADR-027 section 3 (additive).
The owner's order of 2026-12-27: the organization's page shows how much of the hourly GitHub quota is left, over the chosen period.

## API (`api/INDEX.json`, section 4.17 of 03-api.md)

- Endpoint: `GET /v1/platform/github-quota` (`platform-github-quota`)
  - Right: `platform:admin`
  - Query: `range`, one of `1h`, `5h`, `24h`, `7d`, `30d`, `90d`, default `24h`; `after` and `to`, the `next_after` and the `to` of the page before
  - Purpose: per GitHub identity, with its name, the lowest share of the hourly `core` quota left in each step, the current figure and the held requests; in pages of at most 16 identities, `next_after` null on the last one, `held` and `scarcest` of all identities on each

## Audit

Action `read.platform.github_quota`.

## Data

Migration `20261227093000_github_quota_names`: the index `gh_pull_author`, by which the hub finds the login of a GitHub account; no table and no column changes.

Migration `20261227150750_github_quota_shares`: `share_min` and `hub_share_min` of `hub.github_budget_hour`, `share_min` and `limit_live` of `hub.github_budget_count` (all may be NULL), and the table `hub.github_hub_word`, the hub's own newest word per identity and resource.
The same migration adds the kept figures of all identities: `hub.github_held_total` (the held requests per hour and minute), `hub.github_quota_identity` (each identity's newest hour), both by the trigger `github_budget_hour_kept`, and `hub.github_quota_scarcest` (the identity with the least left, by the job `github_budgets.quota`).
