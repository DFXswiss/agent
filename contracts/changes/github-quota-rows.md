# The rows of the GitHub quota in the kept order - contract changes

ADR-027 section 3 (additive for the fields; a page of `lines` now follows the order by name).
Follow-up of the free share of the GitHub quota (`github-quota-free.md`): the hub keeps and serves the order of the identities, and tells whether the kept figures are the current ones.

## API

- Endpoint: `GET /v1/platform/github-quota` (`platform-github-quota.response`)
  - New field: `kept`, `{state, as_of}`: `current`, `none` (no identity has a live window), `renewing` (a window the figures count has ended) or `behind` (the hub has not worked them out for a minute)
  - New field: `overview`, `{identities, more}`: the first ten identities, the scarcest first
  - Changed: `free` and `scarcest` are null unless `kept.state` is `current`
  - Changed: the pages follow each other by name (installations, Apps, accounts, tokens), so the lines of all pages are in one order; an `after` the hub does not know is refused with `request_invalid`
- New endpoint: `GET /v1/platform/github-quota/identities` (`platform-github-quota-identities`), right `platform:admin`: every identity of the period with its current figure, `sort=scarcest` or `sort=name`, 100 a page

## Audit

New action `read.platform.github_quota_identities` with an empty detail.

## Data

Migration `20261228173500_github_quota_rows`: the table `hub.github_quota_row`, one row per identity with its name, current share and places in the order, and the column `first_reset_at` of `hub.github_quota_scarcest`.
