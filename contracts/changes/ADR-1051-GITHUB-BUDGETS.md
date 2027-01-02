# ADR-1051 (GitHub budgets shared across the central executors) – contract changes

ADR-027 section 3 (additive).
The central executors report their GitHub budgets to the hub, which merges them into
one view per identity and resource and answers the floors of the lanes, so a write and a read a person waits for
never meet GitHub's own 0 (ADR-1051).

## API (`api/INDEX.json`, sections 4.17 and 6.1 of 03-api.md)
- Endpoint: `POST /v1/device/github-budgets` (`device-github-budgets`)
  - Right: `device`, platform devices only
  - Purpose: an executor's budgets per identity and resource (GitHub's limit, remaining, reset, when it was seen; counted, held and the longest hold per lane; the window's sessions) → the merged view of each with the floors of its lanes, `valid_for` and `next`
- Endpoint: `GET /v1/platform/github-budgets` (`platform-github-budgets`)
  - Right: `platform:admin`
  - Purpose: every budget reported within two minutes: limit, remaining, reset, sessions, executors, rates, floors, holds of the last 15 minutes and the alarms `low` and `person_held`

The device report also names the events of each App the executor acts through (`apps`) and the open pull requests
per GitHub owner (`owners`, the CI controller's); the answers name the missing events (`apps[].missing`) and the
silence of each hooked owner (`owners[].silent_s`, `silent`).

Addendum of 2026-12-22 (description only, the schema is unchanged): the window's sessions of the device report are
those that spent a read of their own in it; a session's writes count for its fair share no more than background work
done for it (ADR-1051 addendum "a session's writes are no part of its fair share").

Addendum of 2026-12-22 (description only, the schema is unchanged): the view's `limit` and `remaining` are those of
the executors' word of the window that shows the most used (limit less remaining), no longer the highest limit next to
the lowest remaining of another word (ADR-1051 addendum "limit and remaining of one word, and a report counted once").

Addendum of 2026-12-23 (additive, ADR-027 section 3): the floors of the device answer (`floors`, `following`) may name `fair`, the remaining below which the fair share holds a session over its even part of the window (ADR-1051 addendum "the fair share holds only while the reads' demand is not covered").
The key is optional: an executor older than it ignores it (it reads `read` and `background`), and an executor without it from an older hub holds as before.
The platform view (`GET /v1/platform/github-budgets`) is unchanged.

Addendum of 2027-01-02 (additive, ADR-027 section 3): the floors of the device answer may name `write`, the remaining below which a write waits, for the `core` and `graphql` budgets of an App installation (ADR-1051 addendum "a reserved share for what a merge or a Ready waits for").
The key is optional: an executor older than it ignores it, and without it a write never waits, as before.
The platform view is unchanged.

## Audit
Action `read.platform.github_budgets`.
The report is stored in its own tables (`hub.github_budget_word`,
`hub.github_budget_count`, `hub.github_budget_window`); its request's audit is the generic row `request.write`.
The
executor's alarms are the outbox audit `runner.alert` with target `github_budget`/`<identity>.<resource>` and the
alerts `github_person_held` and `github_budget_low`, and with targets `github_app`/`<slug>` and
`github_hook`/`<owner>` the alerts `github_app_events` and `github_webhook_silent`.
