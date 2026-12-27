# PULLS-NEXT-STEP – the next step of every open pull request

The owner's order of 2026-12-27: the hub never lets an open pull request rest, and every one shows its next step, who has it, since when and until when.
The decision is recorded in [ADR-3368](../../docs/platform/adr/3368-every-open-pull-request-shows-its-next-step.md).

Additive contract change (ADR-027 section 3) without a feature switch.

## Changed

- Contract: `api/pulls-open-all.response.json`
  - Added: `pulls[].work`, always present: `{kind, step, unknown, by, since, until, overdue}`.
  - `kind`: `running`, `ordered`, `waiting`, `owner`, `idle` or `hidden`.
    `idle` says that none of the allowed states holds, so nothing works on the pull request; `hidden` that its task lies in a workgroup the caller does not read.
  - `step`: the next step, for `idle` what is missing, null only for `hidden`.
    A word of the hub this contract does not list is `unknown`, and `unknown` then holds that word.
  - `by`: `{kind, id}` with `session`, `review`, `operation`, `test_run`, `hub`, `checks`, `github` or `owner`; `id` names the session or the operation and is null for the others.
  - `since` and `until`: null where the hub does not know them.
    `until` is the time by which the state must have ended, for `idle` the latest time the hub acts again by itself; `overdue` says that it passed.

No other field changes, and the request stays as it is.

## Hub

- `agent_hub.coordinator.nextstep` derives the field from the state the coordinator keeps, the running sessions and operations, the hub's stored decision and its live merge request.
- No table, column, index or migration, and no call of GitHub.
- `tests/platform/hub/coordinator/test_nextstep.py` checks each kind, and `tests/platform/hub/pulls/routes/test_pulls_open_all.py` the route.
- `tests/platform/hub/pulls/routes/test_pulls_open_all_timing.py` holds every request and statement to 100 ms.

## Clients

- The web client shows the field in the list of every open pull request (`EveryOpenPull.tsx`), in every language, and computes nothing of it.

## Fixtures

- `api/pulls-open-all.response/valid/basic.json`, `valid/more.json`, `invalid/unlisted-step.json`.
