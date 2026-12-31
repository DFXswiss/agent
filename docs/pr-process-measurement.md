# Measuring the pull request process

`scripts/measure_pr_process.py` measures the figures of the pull request process for a period.
It splits every figure before and after a cut date, and into pull requests of tasks with the working mode `coordinator` ([ADR-1417](platform/adr/1417-coordinator-mode-the-pull-request-process-on-the-hub.md)) and without it.
A person runs it by hand; no workflow, job or hook runs it.
It changes nothing: it only reads public GitHub data and a file a person exported from the platform.

## Run

```sh
GITHUB_TOKEN=<optional read token> python3 scripts/measure_pr_process.py \
  --since 2026-11-16 --until 2026-12-16 --cut 2026-12-01 \
  --repo DFXswiss/agent --repo DFXswiss/app \
  --platform platform-export.json --out figures.json
```

- `--since` and `--until` name the period (UTC, `--until` exclusive); `--cut` the cut date (default: the middle of the period).
- `--repo` is repeatable (default: DFXswiss/agent and DFXswiss/app); `--base` names the base branch of the push runs (default `develop`).
- `--light-workflow` limits the check runs to these workflow names (default: every workflow run of a pull request head).
- `--max-pulls` takes a sample of the newest pull requests per repository, and `--no-runs` skips the Actions runs.
- `--platform` names the platform export (section "Platform export"); without it there is no mode split and no platform figure.
- `--hook-action NAME=ACTION` counts the audit rows of `ACTION` under `NAME` (section "Hooks").
- The JSON goes to `--out` or standard output, the text table (one line per figure, one column per group) to standard error.

GitHub's answers are kept in `--cache` (default `~/.cache/measure-pr-process`, outside the repository), one file per URL.
A run that meets GitHub's rate limit waits up to 15 minutes; a longer limit stops it with exit code 2, and the same command started later resumes from the cache.
Without a token GitHub answers 60 requests an hour, enough for a sample; a period of a month needs a token.
A new cache directory reads everything again, for example when the pull requests of a period have changed since the last run.

## Groups

- `all`, `before`, `after`: every pull request, by its creation before or after the cut; check runs and platform rows by their own time.
- `mode`, `no_mode`, `after_mode`, `after_no_mode`: only with a platform export that links pull requests to tasks.
- A pull request is `mode` when its task has the mode `coordinator` (section "Platform export"); a pull request without a linked task is in no mode group.
- A check run belongs to the pull request of its head; the push runs of the base belong to no task, so `merge_queue` is left out of the mode groups.

## Figures

The rounds of a pull request are the heads its A38 review comments (`<!-- A38-REVIEW:v1 -->`) name, in the order of their first review, and its final head, which is always the last round.
A comment is a Review 2 when its lanes are exactly `conformity-b` and `logic-b`; every other comment is a Review 1.
Every round after the first is a later head.

- `lead_time`: the median hours from creation to merge of the merged pull requests, and `after_first_review_share`, the part of their summed lead time after the first A38 review comment.
- `light_failures`: every failed attempt of a check run on a pull request head, split into `stale`, `flake` and `real`.
- A run of `workflow_dispatch` or `pull_request` on the base branch, `develop`, `staging`, `main` or `master` checks no pull request head and is left out.
- A `stale` attempt failed in the first step after `Set up job` within 45 seconds: the head moved after the gate's check, and the light workflow fails on purpose.
- A `flake` attempt is followed by a green attempt or run of the same workflow on the same head, by the start of each attempt; every other failed attempt is `real`.
- GitHub lists at most 1000 runs of one query, so the script halves a window that holds more until each part fits; more than 1000 runs within one second stop the run with exit code 2.
- `unchanged_own_diff`: later heads with the same tree as the head before (`same_tree`), or another tree with the same patch-id of the own diff against the merge base (`same_patch_id`), and how many of them got a review comment with defects.
- The patch-id is computed from GitHub's comparison `base...head`: per file the changed lines without positions and white space, in the manner of `git patch-id`; a comparison of 300 files or more has none.
- `base_merges`: later heads whose commits since the head before hold a merge commit.
- `interdiff`: the median changed lines between the own diffs of two consecutive heads against the median own diff, and the blocking Review 2 defects of later heads with the files their text names in backticks, inside or outside the files of the interdiff.
- A named file is a path with a directory, a root file with a common extension (`CONTRIBUTING.md`, `pyproject.toml`), `Makefile` or `Dockerfile`, optionally followed by a line number.
- `red_after_review1`: failed attempts on a head that started at or after the first Review 1 comment without defects of that head.
- `merge_queue`: red push runs of the base branch, and the repairs (a green push run right after a red one of the same workflow) per merged pull request.
- A push run is red when it concluded `failure`, `timed_out` or `startup_failure`; a cancelled, skipped or other run is no result and is left out before red and green runs are paired.
- `guard_review2_final_head`: merged pull requests with a Review 2 comment on their final head, and the share of them whose Review 2 there reported defects.
- `merge_base_operations` (platform): the operations `github.merge_base` by state and error code.
- `coordinator_records` (platform): the steps of the audit action `task.mode_driver` of the mode, and the hooks.
  A row with a `reason` (the hub's reason of `start`, ADR-1417 section 2) counts under `mode_driver_reasons` by its reason, not as a step.
  So do the rows `undelivered` and `session_ended` of a job (ADR-1417, addendum of 2026-12-21); the row of a new job that keeps the step counts as that step once more.
  The reasons of a wait without a job count there as well (`checks_pending`, `checks_held`, `light_missing`, `fork_head`, `auto_fix`, `conflict_list`, `rerun_pending`, `turn_open`, and auto-merge's read reasons in `checks`; ADR-1417, addendum "Every silent wait names its reason").
  The reason `no_change_yet` of `observe` counts there as well (ADR-1417, addendum of 2026-12-22).
  The reason `merge_unknown`, a wait without a review job while GitHub's merge state of the head is not current, counts there as well (ADR-1417, addendum of 2026-12-23).
  So do `review_late` and `light_late`, a start the hub owes for more than 15 minutes (ADR-1417, addendum "A review needs no fresh read").
  So do `rounds_pause`, the wait before a Review 1 after ten rounds, and `many_rounds` and `job_again`, one row for each further round or repetition (ADR-4718).
  So do `review_waits_device`, `review_refused` and `session_asked`, and of a job `parked`, `turn_hung`, `session_busy`, `session_paused`, `session_updating`, `session_offline` and `no_device` (ADR-4700).
  Rows before ADR-4700 name `person_asked` for what is `session_asked` since then; add the two for a time that spans both.
  So does `step_failed`, a decision of the hub that failed three times in a row (ADR-1417, addendum "One failing pull request stops no other").
  The reason row of the step `handed_back` counts there as well: auto-merge's read reasons and `not_named` (ADR-1417, addendum "The hand-back").
  The row of a new step or job never carries a reason (the reason is a row of its own after it), so every entry into a step counts as that step.
  A row with a `number` (a pull request of the task besides its newest, also its last row `closed`; ADR-1417 addendum "Every open pull request") counts the same way.

The reads of A38 comments are lighter than the guard's: a comment counts when its block holds one JSON fence with a head, an integer `defects` and lanes.

## Platform export

`--platform` names one JSON object, which a person builds from platform reads; every key is optional.

```json
{
  "links": [{"repo": "DFXswiss/agent", "number": 1470, "task_id": "<task id>"}],
  "modes": {"<task id>": ["coordinator"]},
  "audit": [{"action": "task.mode_driver", "task_id": "<task id>", "at": "<time>", "details": {"mode": "coordinator", "step": "review_1"}}],
  "operations": [{"type": "github.merge_base", "state": "failed", "error_code": "<code>", "task_id": "<task id>", "at": "<time>"}]
}
```

- `links`: the answer of `agent-platform pr list --org <org> --all` (its object with `links` is taken as it is), the link of each pull request to its task.
- `modes`: the modes of each task as `agent-platform task show --task <task id>` lists them.
- `audit`: the audit rows of the action `task.mode_driver` and of the hooks, as the platform's audit read of the workgroup answers them (`at`, `created_at` or `created` is the time, `details` the details).
- `operations`: the operations of the type `github.merge_base` of the workgroup, with their state and error code (`error_code`, `error.code` or `code`).
- A task is in the mode when `modes` names `coordinator` for it, or when the audit holds a `task.mode_driver` row of the mode for it.
- The JSON names this source of the split in its field `split`.

## Hooks

The options of the mode that later changes add keep their own records.
Until such a record exists, its figure is a hook: `--hook-action NAME=ACTION` counts the audit rows of the action `ACTION` in the export under `NAME` in `coordinator_records.hooks`, in every group.
For example, a record of the hub's handling of stale and flaky checks, of the carry-over of reviews over an unchanged own diff or of a base merge the hub prepared is counted by naming its audit action.
