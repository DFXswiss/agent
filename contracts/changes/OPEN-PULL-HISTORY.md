# OPEN-PULL-HISTORY – the open pull requests over time

Owner order of 2026-12-19 for the Pull Requests page: a line chart of the open pull requests at each time, at the very top, for everyone or the chosen responsible person ([ADR-1516](../../docs/platform/adr/1516-open-pull-request-overview-from-an-organization-setting.md) section 8).

Additive contract change (ADR-027 section 3); the web client comes with the hub.
Since [PULLS-OVERVIEW-FIGURES](PULLS-OVERVIEW-FIGURES.md) the job stores what the chart shows, and a person is counted within one workgroup.

## API

- Contract: `api/pulls-open-history.request.json`, `api/pulls-open-history.response.json`
  - Added: `GET /v1/orgs/{org}/pulls/open-history?days=&person=` (read resource `org.pull_open_history`): `{slot_seconds, days, person, first_at, latest_at, points}`, each point `{at, open, state}` with `state` `complete`, `partial` or `missing` and `open` null unless complete.
- Contract: `audit/read.org.pull_open_history.json`, `enums/audit-actions.json`
  - Added: the audit action `read.org.pull_open_history`.

## Data

- Migration `20261219191842_core_pull_open_history`: the append-only tables `hub.core_pull_open_snapshot` and `hub.core_pull_open_person`, written by the job `pulls.open_history`.

## Fixtures

- `api/pulls-open-history.request/valid/empty.json`, `valid/person.json`, `valid/mine.json`, `invalid/days.json`, `invalid/extra-field.json`.
- `api/pulls-open-history.response/valid/basic.json`, `valid/empty.json`, `invalid/negative.json`, `invalid/unknown-state.json`.
- `audit/read.org.pull_open_history/valid/basic.json`, `invalid/extra-field.json`.

## Rollout

An older hub answers the route with `404`: the chart then shows its failed read with "Reload", and the table below it is unchanged.
The history starts with the first pass of the job after the deploy; there is no history from before.
