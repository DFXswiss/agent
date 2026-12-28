# The rows of the GitHub quota in the kept order - contract changes

ADR-027 section 3 (additive for the fields; a page of `lines` now follows the order by name, and `next_after` is a place in a kept order).
Follow-up of the free share of the GitHub quota (`github-quota-free.md`): the hub keeps and serves the order of the identities, and tells whether and until when the kept figures are the current ones.

## API

- Endpoint: `GET /v1/platform/github-quota` (`platform-github-quota`)
  - New field: `kept`, `{state, as_of, valid_until, then, read_at}`: `current`, `none` (no identity has a live window), `renewing` (a window the figures count has ended) or `behind` (the hub has not worked them out for a minute); `valid_until` is the kept end of that state and `then` the state that follows it, both null for `behind`, `read_at` the hub's clock
  - Changed: the window ends with the step holding the last pass of the job that finds its identities, no longer with the one holding the hub's clock; `to` is one of the windows the order of `after` was found for, otherwise `400 request_invalid`
  - New field: `overview`, `{identities, more}`: the first ten identities, the scarcest first
  - Changed: `free` and `scarcest` are null unless `kept.state` is `current`
  - Changed: the pages follow each other by name (installations, Apps, accounts, tokens), so the lines of all pages are in one order
  - Changed: `next_after` and `after` are `<generation>.<place>` in place of an identity, so all pages of a read are of one kept order; a client passes the text on as it came, as the web client and the agent tool did before
  - New error: `409 conflict` when that order is no longer kept (five minutes after a newer one); the client reads from the first page again
- New endpoint: `GET /v1/platform/github-quota/identities` (`platform-github-quota-identities`), right `platform:admin`: every identity of the period with its current figure, `sort=scarcest` or `sort=name`, 100 a page, with `kept`, `next_after` and `409 conflict` as above

## Audit

New action `read.platform.github_quota_identities` with an empty detail.

## Data

Migration `20261228173500_github_quota_rows`, four tables the job `github_budgets.quota` writes: `hub.github_quota_row` (one row per identity with its name and current share), `hub.github_quota_order` and `hub.github_quota_page` (the generations of the identities each period shows, in both orders) and `hub.github_quota_phase` (until when the kept figures are the current ones).
