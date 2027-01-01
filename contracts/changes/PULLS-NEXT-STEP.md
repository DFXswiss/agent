# PULLS-NEXT-STEP – the next step of every open pull request

The owner's order of 2026-12-27: the hub never lets an open pull request rest, and every one shows its next step, who has it, since when and until when.
The decision is recorded in [ADR-3368](../../docs/platform/adr/3368-every-open-pull-request-shows-its-next-step.md).

Additive contract change (ADR-027 section 3) without a feature switch.

## Changed

- Contract: `api/pulls-open-all.response.json`
  - Added: `pulls[].work`, always present: `{kind, step, unknown, by, since, until, overdue}`, or null.
    Since [PULLS-OVERVIEW-FIGURES](PULLS-OVERVIEW-FIGURES.md) a new pull request is in the list only from its first answer on, so null comes only from a hub before.
  - `kind`: `running`, `ordered`, `waiting`, `owner`, `idle` or `hidden`.
    `idle` says that none of the allowed states holds, so nothing works on the pull request; `hidden` that its task lies in a workgroup the caller does not read.
    A delivered job is `waiting` with `work_running` while other work of its task may be for it, and with `checks_pending` while a check run of the head runs.
    A job no session gets before the running turn of its session ends is `waiting` with `other_job`.
    `idle` with `person_wait` is a finished pull request that waits for a person the hub keeps, no label.
    `owner` with `person_merge` is a finished pull request only a person makes Ready or merges, never a superseded one: that is `idle` with `closing` where the hub leads it; `waiting` with `earlier_open` waits for the merge of an earlier one.
    `idle` with `person_merge` is the head of a fork of which at least one required light workflow still has no run after 15 minutes, also while another one runs: only a person goes on.
  - `step`: the next step, for `idle` what is missing, null only for `hidden`.
    A word of the hub this contract does not list is `unknown`, and `unknown` then holds that word.
    `heavy_queue` (another pull request of the task has the job for the rows of its heavy runs) and `base_red` (every red check of the head is red at the tip of its base as well) come the same way, `waiting` by the `hub` ([ADR-4700.md](ADR-4700.md)).
    `idle` with `step_failed` says that the hub's own decision failed three times in a row; `unknown` then holds the class of the error, and the hub tries again with every pass (ADR-1417, addendum "One failing pull request stops no other").
  - `place`: only with the word `heavy_queue`, the place in the queue for the heavy runs of the task, 1 for the next one; a client from before ignores it.
  - `by`: `{kind, id}` with `session`, `review`, `operation`, `test_run`, `hub`, `checks`, `github` or `owner`; `id` names the session or the operation and is null for the others.
  - `since` and `until`: null where the hub does not know them.
    `until` is the time by which the state must have ended, for `idle` the time the hub orders the job again when nobody works on it; `overdue` says that it passed.

No other field changes, and the request stays as it is.
Since [PULLS-OVERVIEW-FIGURES](PULLS-OVERVIEW-FIGURES.md) `next` is derived together with `work`, `person_wait` needs a finished head, and both are stored in `hub.core_pull_shown`; `hub.core_pull_next` below stays for a hub of the release before.

## Hub

- `agent_hub.coordinator.nextstep` decides nothing: it asks the functions of the coordinator for the work the hub counts for a pull request (`store.attributed`, `store.work_on`) and for the time a job is ordered again (`machine.again_at`, `machine.review_again_at`).
- It derives the field from the state the coordinator keeps, the running sessions and operations, the hub's stored decision and its live merge request.
- The job `coordinator.next_steps` (`agent_hub.coordinator.nextstore`) stores the answer every five seconds when it changed; the route reads the stored one (KONZEPT E-101).
- New table `hub.core_pull_next` (migration `20261228113748_core_pull_next`): `pull_id` uuid (primary key, `hub.core_pull`), `org_id` uuid, `wgs` uuid[], `work` jsonb, `outside` jsonb, `changed_at` timestamptz, none of them null.
- No other table, column or index changes, and nothing is asked of GitHub.
- `tests/platform/hub/coordinator/test_nextstep.py` checks each kind, and `tests/platform/hub/pulls/routes/test_pulls_open_all.py` the job and the route.
- `tests/platform/hub/pulls/routes/test_pulls_open_all_timing.py` holds every request and statement to 100 ms, also while the job runs.

## Clients

- The web client shows the field in the list of every open pull request (`EveryOpenPull.tsx`), in every language, and computes nothing of it; for null, of a hub from before, it says that the hub has not worked it out yet.

## Fixtures

- `api/pulls-open-all.response/valid/basic.json`, `valid/more.json`, `invalid/unlisted-step.json`.
