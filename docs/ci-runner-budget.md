# CI runner budget

This file states what the automatic checks of this repository cost, per event and per job, in runner seconds.
The rule behind it is in the A38 method, [Start and budget of the checks](a38.md#start-and-budget-of-the-checks) and rule 7 of its [Pull request quality rules](a38.md#pull-request-quality-rules).
How the checks are chosen to stay within the budget says [Default CI budget](../CONTRIBUTING.md#default-ci-budget).

`tests/platform/test_ci_budget.py` holds the same figures and fails when a table below differs from them, lacks an automatic job or names one that does not run.
It also fails when the workflow files start another set of jobs than the figures name, so a change of a job or a figure changes the test and this file in the same pull request.

The [workflow table](ci-workflows.md) shows how long a run of each workflow takes from its start to its end, and holds the limits of 3 minutes per run and 10 minutes per column.
Its times are means of successful runs that include the wait for a runner and count parallel jobs once, so they are no budget evidence, and a change there leaves every figure below unchanged.

## Limits

| Limit | Seconds | What it means |
| --- | ---: | --- |
| Budget | 600 | All automatic jobs of one push or one pull request update together take at most 10 runner-minutes. |
| Warning of `check` | 540 | The job `check` warns when the whole event passes it, and never fails or cancels a job for it. |
| Warning of a part | 420 | A part of `platform-pr-check` that takes longer than 7 minutes warns in its run. |
| Safety net | 600 | `timeout-minutes: 10` of every light job stops a hung one; it is not the budget. |

The time a job waits for a runner counts toward none of them.

## Sum per event

| Event | Seconds |
| --- | ---: |
| Feature pull request update after Review 1 | 593 |
| Push to `develop` | 589 |
| Push to `staging` | 509 |
| Push to `main` | 330 |

The sum of a pull request update adds the longest measured run of each job, on cold caches where the job uses them, and the estimates of the jobs no run has measured yet.
It lies over the warning of `check`, so `check` warns of it.
Two setups more than before stand in every sum, because `platform tests` and the two jobs of the consistency tests share the work of one former job ([ADR-1998](platform/adr/1998-only-light-checks-run-automatically-on-a-push.md)).
The measured runs did not have the step for the two lists of the release gate yet ([ADR-2559](platform/adr/2559-releases-need-fresh-results-of-the-heavy-tests.md#amendment-of-2026-12-27-both-lists-are-judged-early)), nor the check of the subscription kinds ([ADR-3383](platform/adr/3383-one-registry-names-the-subscription-kinds.md)).
With the estimates of both in [Basis of the estimates](#basis-of-the-estimates) the sum passes the budget.
On a slow runner an update passes it in any case ([Slow runners](#slow-runners)).
The figure of `web checks and release build` in it comes from a run before that job used the cached environment, and it stays because a shorter measurement lowers a figure only when the job itself changed in kind.
The figure of `gate` comes from the second attempt of its run, which the gate's former time limit ended before a verdict, so a run that judges to the end can replace it.
The sum of a push is partly estimated, because its jobs changed after their last measured push run ([ADR-2775](platform/adr/2775-caches-of-the-light-checks-and-the-budget-of-the-event.md)).
The part `web checks and release build` of a push is measured: the longest of the eight newest successful push runs of each branch.

## Seconds per job

Every automatic job of every event stands here with its longest measured running time, or with an estimate until a run measures it.
A longer measurement replaces its figure, and a shorter one lowers it only when the job itself changed in kind.
A push to `develop` or `staging` also updates the open release pull request, so the jobs that run for that update count toward the push.
A push to `develop` counts the release gate in full, though it runs only when the automation then opens the release pull request into `main` and dispatches the gate for it.

| Event | Workflow | Job | Seconds | Run or basis |
| --- | --- | --- | ---: | --- |
| Feature pull request update after Review 1 | `ci-cancel.yml` | `cancel` | 0 | skipped, takes no runner |
| Feature pull request update after Review 1 | `ci-after-review-1.yml` | `dispatch` | 13 | [51537943037](https://github.com/DFXswiss/agent/actions/runs/51537943037) |
| Feature pull request update after Review 1 | `platform-pr-check.yml` | `earlier results` | 4 | estimate, [basis](#basis-of-the-estimates) |
| Feature pull request update after Review 1 | `platform-pr-check.yml` | `platform tests` | 129 | estimate, [basis](#basis-of-the-estimates) |
| Feature pull request update after Review 1 | `platform-pr-check.yml` | `platform consistency tests 1 of 2` | 121 | estimate, [basis](#basis-of-the-estimates) |
| Feature pull request update after Review 1 | `platform-pr-check.yml` | `platform consistency tests 2 of 2` | 121 | estimate, [basis](#basis-of-the-estimates) |
| Feature pull request update after Review 1 | `platform-pr-check.yml` | `web checks and release build` | 194 | [51677963302](https://github.com/DFXswiss/agent/actions/runs/51677963302) |
| Feature pull request update after Review 1 | `platform-pr-check.yml` | `check` | 9 | [51677963302](https://github.com/DFXswiss/agent/actions/runs/51677963302) |
| Feature pull request update after Review 1 | `platform-static.yml` | `static` | 2 | [51930693701](https://github.com/DFXswiss/agent/actions/runs/51930693701) |
| Push to `develop` | `platform-pr-check.yml` | `earlier results` | 4 | estimate, [basis](#basis-of-the-estimates) |
| Push to `develop` | `platform-pr-check.yml` | `platform tests` | 166 | estimate, [basis](#basis-of-the-estimates) |
| Push to `develop` | `platform-pr-check.yml` | `platform consistency tests 1 of 2` | 148 | estimate, [basis](#basis-of-the-estimates) |
| Push to `develop` | `platform-pr-check.yml` | `platform consistency tests 2 of 2` | 148 | estimate, [basis](#basis-of-the-estimates) |
| Push to `develop` | `platform-pr-check.yml` | `web checks and release build` | 6 | [53137646266](https://github.com/DFXswiss/agent/actions/runs/53137646266) |
| Push to `develop` | `platform-pr-check.yml` | `check` | 4 | [51629369440](https://github.com/DFXswiss/agent/actions/runs/51629369440) |
| Push to `develop` | `platform-static.yml` | `static` | 5 | estimate, [basis](#basis-of-the-estimates) |
| Push to `develop` | `auto-release-pr.yaml` | `create-release-pr` | 10 | [51635180184](https://github.com/DFXswiss/agent/actions/runs/51635180184) |
| Push to `develop` | `platform-release-source.yml` | `source` | 29 | [51637569614](https://github.com/DFXswiss/agent/actions/runs/51637569614) |
| Push to `develop` | `platform-release-gate.yml` | `gate` | 40 | [52480487882](https://github.com/DFXswiss/agent/actions/runs/52480487882) |
| Push to `staging` | `platform-pr-check.yml` | `earlier results` | 4 | estimate, [basis](#basis-of-the-estimates) |
| Push to `staging` | `platform-pr-check.yml` | `platform tests` | 129 | estimate, [basis](#basis-of-the-estimates) |
| Push to `staging` | `platform-pr-check.yml` | `platform consistency tests 1 of 2` | 141 | estimate, [basis](#basis-of-the-estimates) |
| Push to `staging` | `platform-pr-check.yml` | `platform consistency tests 2 of 2` | 141 | estimate, [basis](#basis-of-the-estimates) |
| Push to `staging` | `platform-pr-check.yml` | `web checks and release build` | 6 | [53133664333](https://github.com/DFXswiss/agent/actions/runs/53133664333) |
| Push to `staging` | `platform-pr-check.yml` | `check` | 4 | [51629369440](https://github.com/DFXswiss/agent/actions/runs/51629369440) |
| Push to `staging` | `platform-static.yml` | `static` | 5 | estimate, [basis](#basis-of-the-estimates) |
| Push to `staging` | `auto-release-pr.yaml` | `create-release-pr` | 10 | [51635180184](https://github.com/DFXswiss/agent/actions/runs/51635180184) |
| Push to `staging` | `platform-release-source.yml` | `source` | 29 | [51637569614](https://github.com/DFXswiss/agent/actions/runs/51637569614) |
| Push to `staging` | `platform-release-gate.yml` | `gate` | 40 | [52480487882](https://github.com/DFXswiss/agent/actions/runs/52480487882) |
| Push to `main` | `platform-pr-check.yml` | `earlier results` | 4 | estimate, [basis](#basis-of-the-estimates) |
| Push to `main` | `platform-pr-check.yml` | `platform tests` | 129 | estimate, [basis](#basis-of-the-estimates) |
| Push to `main` | `platform-pr-check.yml` | `platform consistency tests 1 of 2` | 91 | estimate, [basis](#basis-of-the-estimates) |
| Push to `main` | `platform-pr-check.yml` | `platform consistency tests 2 of 2` | 91 | estimate, [basis](#basis-of-the-estimates) |
| Push to `main` | `platform-pr-check.yml` | `web checks and release build` | 6 | [53136916783](https://github.com/DFXswiss/agent/actions/runs/53136916783) |
| Push to `main` | `platform-pr-check.yml` | `check` | 4 | [51629369440](https://github.com/DFXswiss/agent/actions/runs/51629369440) |
| Push to `main` | `platform-static.yml` | `static` | 5 | estimate, [basis](#basis-of-the-estimates) |

A push to `develop` that has the automation open both release pull requests runs the release source check for each of them.
The sum of that push counts the second run too; the warning of `check` counts one.

| Job that runs a second time | Event of both runs | Seconds more | Run of its figure |
| --- | --- | ---: | --- |
| `source` | Push to `develop` | 29 | [51637569614](https://github.com/DFXswiss/agent/actions/runs/51637569614) |

## Basis of the estimates

A run that measures one of these jobs replaces its estimate.

| Term of an estimate | Seconds | Basis |
| --- | ---: | --- |
| `static` on a push | 5 | One head check and one shell step, without checkout or setup. |
| `earlier results` on every event | 4 | Typical: the head check, one read of the statuses, at most two posts, no checkout. |
| Setup of a part | 31 | measured by run [51644832146](https://github.com/DFXswiss/agent/actions/runs/51644832146) |
| Static checks with their setup | 109 | measured by run [51639683775](https://github.com/DFXswiss/agent/actions/runs/51639683775) |
| The former one job `platform tests` of a pull request update | 308 | measured by run [51930691708](https://github.com/DFXswiss/agent/actions/runs/51930691708) |
| Saves of the two caches | 20 | an allowance for the Python environment and mypy's results |
| The two lists of the release gate on a push to `develop` | 10 | `scripts/list_checks.py` over the whole repository on one core, not measured by a run yet |
| The check of the subscription kinds on a push to `develop` | 27 | `scripts/subscription_kinds.py` on one core, measured by test run tr-20a195ed259c; no run of the job yet |

`earlier results` took its read and its posts over from `platform tests`, whose figures still hold them, so the sums err on the long side.
A dispatch on `develop` runs both of its steps: it reads the statuses twice and posts up to three contexts.
Each read and each post is tried up to three times, two seconds apart, so a run in which GitHub refuses them takes longer than the estimate.
`platform tests` runs the static checks since ADR-2775 and left the fast consistency tests to two jobs beside it.
Its estimate adds the static checks with their setup and the saves of the two caches.
On `develop` it also adds the step that judges the two lists of the release gate, which ends at once on `staging` and `main`, and the check of the subscription kinds, which these two branches get with the next release.
Each of the two jobs of the consistency tests counts half of what the one job took besides that work, and a setup of its own.
On a pull request update that is the former one job less the static checks with their setup and the saves; on a push it is the former job from before the static checks joined it, less its setup.
What the guards and the Markdown checks took stays in the halves, so they err on the long side.
The runs of `staging` and `main` are from before these branches held the step `scripts/due_tests.py check`, so their estimates leave its time out.

| Pushed branch | Platform tests before | Run of the platform tests | Estimate of `platform tests` | Estimate of each part of the consistency tests |
| --- | ---: | --- | ---: | ---: |
| `develop` | 265 | [51646842928](https://github.com/DFXswiss/agent/actions/runs/51646842928) | 166 | 148 |
| `staging` | 250 | [51611509571](https://github.com/DFXswiss/agent/actions/runs/51611509571) | 129 | 141 |
| `main` | 151 | [51613397607](https://github.com/DFXswiss/agent/actions/runs/51613397607) | 129 | 91 |

## Slow runners

The runners of GitHub differ by a factor of about two for the same work, and the checks have grown since the runs above.
On 2 January 2027 the former one job `platform tests` therefore came up to its safety net on a slow runner, and the net cancelled it with nothing red in it.
Three jobs share that work since then, so none of them comes near the net.
The split shortens the wait for the result; it does not lower the sum of the event, which passes the budget on such a runner before the split and after it.

| Work in the former one job | Seconds | Run |
| --- | ---: | --- |
| `The fast consistency tests of the platform` | 380 | [53222242515](https://github.com/DFXswiss/agent/actions/runs/53222242515) |
| `Static checks for this branch` | 134 | [53222242515](https://github.com/DFXswiss/agent/actions/runs/53222242515) |
| `The two lists of the release gate`, not finished | 56 | [53222242515](https://github.com/DFXswiss/agent/actions/runs/53222242515) |
| The whole job `platform tests`, cancelled by its safety net | 603 | [53222242515](https://github.com/DFXswiss/agent/actions/runs/53222242515) |

## Warm pull request update

The light jobs cache their Python environment and mypy's results, so an update that finds these caches takes less.
The budget counts cold figures; the warm run stands beside the cold ones of its time and changes none.
Both are from when `platform tests` still ran the consistency tests.

| Job of the update | Cold | Warm | Run of the warm figure |
| --- | ---: | ---: | --- |
| `platform tests` | 308 | 193 | [51945072520](https://github.com/DFXswiss/agent/actions/runs/51945072520) |
| `web checks and release build` | 194 | 150 | [51945072520](https://github.com/DFXswiss/agent/actions/runs/51945072520) |
| `check` | 9 | 6 | [51945072520](https://github.com/DFXswiss/agent/actions/runs/51945072520) |
| `static` | 2 | 2 | [51945074512](https://github.com/DFXswiss/agent/actions/runs/51945074512) |
| Sum of these jobs | 513 | 351 | |
| Sum with `dispatch` | 526 | 364 | |

## What does not count

- The heavy suites, which never run in the CI ([Heavy test suites](../CONTRIBUTING.md#heavy-test-suites-never-in-the-ci)).
- Every other run a person starts by hand, and every retry.
- The time a job waits for a runner.
- A job its condition skips, and a cancellation that takes no runner.

## Reproduce a total

1. Identify the event by its branch, commit, time and pull request, and list the automatic runs it started.
   A commit alone also shows runs of comments and of other branches.
2. Fetch all pages of jobs of the first attempt of each run and count each job ID once.
   Failed jobs and the time before a cancellation count; a skipped job and one without a runner count 0.
   List runs started by hand and later attempts separately.
3. Add `completed_at - started_at` of these jobs in seconds and compare the sum with the budget.

This example reads the two runs of the warm pull request update:

```bash
set -euo pipefail
for run in 51945072520 51945074512; do
  gh api --paginate "repos/DFXswiss/agent/actions/runs/$run/attempts/1/jobs?per_page=100" --jq '.jobs[]' || exit 1
done | jq -s '
  unique_by(.id)
  | if any(.status != "completed") then error("incomplete jobs") else . end
  | map(select(.conclusion != "skipped" and (.runner_id // 0) > 0))
  | map((.completed_at | fromdateiso8601) - (.started_at | fromdateiso8601))
  | add'
```

The result is 351 runner-seconds.
