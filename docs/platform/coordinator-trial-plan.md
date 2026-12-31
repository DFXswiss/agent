# Plan of the coordinator's trial with real tasks

This plan says how the working mode `coordinator` is tried in production, how its result is judged, and how it is stopped.
The way of a pull request and the gaps are in [coordinator-investigation.md](coordinator-investigation.md).
Nothing here switches anything on: the mode stays off everywhere until the owner decides, a person starts each stage, and the owner decides about any use after the trial.

## Before the first stage

All of these hold, else no stage starts:

- The repairs of the gaps G1 to G10 are released to production.
- The trial in the test VM passed at the released code with its full size and every disturbance.
- The way back was tried once in production with one small task: mode on, one pull request open, mode off, the session leads on.
- The command `coordinator-figures` is released with its repairs (pull requests #4694 and #4800).
- The orchestrator can read the figures of a finished set of tasks without the mode.
- A person can run each query of "Nobody else slower" and "The hub itself", and each one returns a value for the week before.
- No other trial, no release and no known disturbance of GitHub or the platform runs at the start.

## Stages

A stage ends when every pull request of its tasks is merged or closed, never by a date alone.
The next stage starts only after every criterion below held in the one before.

| Stage | Tasks with the mode | Comparison without the mode | Switched on by |
|---|---|---|---|
| 1 | 3 large tasks | 3 of the same kind | the mode, per task |
| 2 | 10 tasks, at least 4 of them large | 10 of the same kind | the mode, per task |
| 3 | every task of a workgroup made for it, at least 20 | 20 tasks of another workgroup | the setting of that workgroup |

- Three tasks show a fault of the way itself without putting much work at risk.
- Ten tasks at once are the first number at which the jobs of one pass and the limits per device meet.
- Twenty tasks are one full pass of the enrolment, so the setting itself is tried as well.

## What each stage contains

Each stage holds every entry at least once, in the group with the mode and in the comparison group:

- A change over at least 30 files.
- A task with at least four pull requests open at the same time, in stage 2 and 3 one with ten.
- A task with pull requests in at least two core repositories.
- A migration of the database.
- Two pull requests of one task that change the same file, so that one conflicts.
- A Review 1 with a finding that has to be repaired.
- A heavy test run whose rows are due.
- A task that also changes a repository outside the core list, in stage 2 and 3.

Findings, conflicts and red checks are never made on purpose in production; where a stage saw none by its end, one more task joins it.
The disturbances that would harm others, such as GitHub out of reach or a restart of the hub, belong to the test VM alone.

## The comparison group

- Its tasks start on the same day and run at the same time, so that load and disturbances hit both groups.
- In stages 1 and 2 tasks are paired by size and kind before the start, and a coin decides which one of a pair gets the mode.
- In stage 3 the tasks are paired in the same way, and the coin decides which workgroup each one goes to.
- Pairs are written down before the start and never changed; a task that is given up stays in the count as such.
- Both groups use the same models and the same review rules.

## Pass criteria

They are fixed before the first stage and not changed while it runs.

- **No unnamed wait**: no pull request rests for more than 10 minutes without a named reason.
- **No step lost, doubled or skipped**: no doubled job, review, start of a check or merge for the same head.
- **No merge without its reviews and checks**: every merged head had each review and check its rule asks for.
- **Not slower**: the median and the 90th percentile from publishing to the merge are not above those of the comparison group.
- **No endpoint over its maximum**: no endpoint and no database statement exceeds its own maximum.
- **Nobody else slower**: for tasks outside the trial, the start of a job and the time to a merge are at most 10 per cent above the same hours of the week before.
- **No pass over its minute**: no pass of `coordinator.sweep` takes longer than 60 seconds.
- **The budget of GitHub lasts**: no wait for it lasts longer than 10 minutes, and there are no more waits per task than in the comparison group.

The reasons for the numbers that the order did not set:

- 10 per cent is an assumption about the usual change from one week to the next; the orchestrator checks it against two earlier weeks before stage 1.
- 60 seconds is the pause between two passes, so a longer pass means that the step falls behind its own rhythm.
- 10 minutes for a wait for GitHub is the same limit as for every other wait.

With three pairs the median and the 90th percentile say little.
In stage 1 a pair whose task with the mode takes more than twice as long is therefore looked at by hand, and speed is judged from stage 2 on.

## Which value fails which criterion

The command `coordinator-figures` (section "Commands") answers with the groups `mode` and `no_mode`, each with its `figures`.
Every value below is one of the group `mode` unless the row says otherwise.

| Criterion | Value that fails it |
|---|---|
| No unnamed wait | `waits.count` above 0 |
| No step lost, doubled or skipped | `lost.count`, `doubled.count` or `skipped.count` above 0 |
| No merge without its reviews and checks | `skipped.count` above 0 |
| Not slower | `merge.median` or `merge.p90` above the same value of `no_mode` |
| The budget of GitHub lasts, longest wait | `github_waits.max` above 600, or `hub.github_waits.max` above 600 |
| The budget of GitHub lasts, number | `github_waits.count` divided by `tasks` above the same quotient of `no_mode` |
| No endpoint over its maximum | not in the command; section "The hub itself" |
| No pass over its minute | not in the command; section "The hub itself" |
| Nobody else slower | not in the figures of the trial's tasks; section "Nobody else slower" |

What the other values mean for the verdict:

- `repeated` fails nothing: the hub did a step again on purpose.
  Each one in `items` is still looked at, because a review job ordered again 15 minutes after its delivery counts there also while its review still ran.
  Two reviews of one head that ran at the same time are a doubled step and fail the criterion.
- `permitted` fails nothing: the merge lacked only a review that a rule of the repository let follow or did not ask for.
  Each one in `items` is compared with that rule by hand.
- `lost`, `doubled`, `skipped` and each wait stand in `items` with their pull request and time; `items_left_out` above 0 means that the same question is asked again for fewer tasks.
- `jobs_told_again`, `sessions_replaced`, `prompts`, `jobs_at_once`, `review_start` and `fix_merge` belong to no criterion; they are written down with the result.

A figure without a number has `count` null and its reason in `not_measured`; it never counts as 0 and never as passed:

| `not_measured` | What to do |
|---|---|
| `cut` | ask again for fewer tasks or a shorter period; if it stays, the criterion is not met |
| `withheld` | a platform admin asks the same question; until then the criterion is not met |
| `not_stored` in `github_waits`, `skipped` or `permitted` | the hub did not keep it; the criterion is not met |
| `not_stored` in `hub.sweep_passes`, `hub.requests_over_maximum` | always so; read "The hub itself" |
| `no_pull`, `no_review`, `no_merge` | the stage has not ended, or its tasks made nothing to judge; not met |
| `no_mode` in the group `no_mode` | expected for `lost`, `jobs_at_once` and `jobs_told_again` |

- With `not_stored` in `skipped`, a person looks at the checks of each merge on GitHub and writes down what they found; the figure itself stays unmeasured.
- `outside` of a task above 0 means that pull requests older than the period were left out, so the period begins before the first task of the stage.
- An answer with `state` `computing` or `failed` is no result.

## Nobody else slower

The figures of the trial's tasks say nothing about people outside the trial.
The three reads below only read.
Each one compares the period of the stage with the same hours exactly 7 days earlier, and fails when the newer value is more than 1.10 times the older one.
Before stage 1 the orchestrator makes the same comparison for two earlier pairs of weeks; when they already differ by more than 10 per cent, the stage does not start.

**The time to a merge**, for up to 50 tasks outside the trial per question, in every workgroup the orchestrator may read:

```sh
agent-platform pr list --wg <wg_id> --all
agent-platform wg coordinator-figures --wg <wg_id> --task <outside_task_id> [--task <outside_task_id> ...] --since <start> --until <end>
agent-platform wg coordinator-figures --wg <wg_id> --task <task_id_of_that_week> [--task <task_id_of_that_week> ...] --since <start - 7 days> --until <end - 7 days>
```

- The first command names the pull requests with their tasks; every task outside the trial that worked in the period is asked for, and none is picked by hand.
  The figures leave out the pull requests created before the period by themselves (`outside`).
- `all.figures.merge.median` and `all.figures.merge.p90` are compared.
- More than 50 tasks need several questions; medians cannot be added up, so each question is compared with one of the same size of the week before, and each has to hold.

For the pull requests of all workgroups together, from GitHub's public data and an export of the task links ([pr-process-measurement.md](../pr-process-measurement.md)):

```sh
python3 scripts/measure_pr_process.py --since <start> --until <end> --repo DFXswiss/agent --platform platform-export.json --no-runs --cache <new directory> --out stage.json
python3 scripts/measure_pr_process.py --since <start - 7 days> --until <end - 7 days> --repo DFXswiss/agent --platform platform-export.json --no-runs --cache <new directory> --out week-before.json
```

- The links of the trial's comparison tasks are taken out of the export first, so the group `no_mode` holds only tasks outside the trial.
- `lead_time` of the group `no_mode` is compared; it is a median from creation to merge, so it stands beside the figure above and does not replace it.

**The start of a job**, read as the time from the creation of a session to its first work, for the same tasks:

```sh
agent-platform session starts --org <org_id> --task <outside_task_id>
agent-platform session show --session <session_id>
```

- The first command names the sessions of a task, the second one shows `created_at` and `first_working_at` of a session.
- The median of the differences is compared, over at least 20 sessions in each of the two periods.

**The response times of the hub**, as a query in Prometheus or in Grafana's view "Explore", evaluated at the end of the stage; `<range>` is the length of the stage, for example `24h`:

```text
(sum(increase(agent_hub_request_duration_seconds_sum{kind="plain"}[<range>])) / sum(increase(agent_hub_request_duration_seconds_count{kind="plain"}[<range>]))) / (sum(increase(agent_hub_request_duration_seconds_sum{kind="plain"}[<range>] offset 7d)) / sum(increase(agent_hub_request_duration_seconds_count{kind="plain"}[<range>] offset 7d)))
```

- The answer is the mean duration of a request against the week before; above 1.10 it fails.
- The dashboard "Agent platform: hub calls over 100 ms" shows for the same range which routes became slower.

## The hub itself

Both criteria are read from the metrics the hub writes ([08-monitoring.md](spec/08-monitoring.md)), as queries like the one above; they have a fixed limit and need no comparison.

**No endpoint over its maximum**; the maximum is 500 ms where no reason for a higher one is written down:

```text
max by (method, route, kind) (max_over_time(agent_hub_request_duration_seconds_max{kind!="long_poll"}[<range>])) > 0.5
sum by (method, route, kind) (increase(agent_hub_request_duration_seconds_count{kind!="long_poll"}[<range>])) - sum by (method, route, kind) (increase(agent_hub_request_duration_seconds_bucket{kind!="long_poll", le="0.5"}[<range>])) > 0
max by (owner, statement) (max_over_time(agent_hub_statement_duration_seconds_max{owner=~"(GET|HEAD|POST|PUT|DELETE|OTHER) .+"}[<range>])) > 0.5
```

- The first query names each endpoint with its longest request, the second one how many requests of it were over the limit, the third one each statement of a request.
- Every line of an answer fails the criterion, except an endpoint whose longest request stays below a higher maximum with a written reason.
- The same queries with `offset 7d` behind `[<range>]` show whether an endpoint was over its maximum before the trial already; that explains a failure and does not excuse it.

**No pass over its minute**:

```text
sum(increase(agent_hub_coordinator_pass_seconds_count{job="coordinator.sweep"}[<range>])) - sum(increase(agent_hub_coordinator_pass_seconds_bucket{job="coordinator.sweep", le="60.0"}[<range>]))
```

- Any answer above 0 fails the criterion.
- An empty answer is no pass: where the collector sets a label `job` of its own, the hub's label is called `exported_job`, and the query names that one.
- The comparison group has no such figure, because a pass without a task in the mode is not counted.

## Limits of these reads

- Only a person with access to the monitoring can run the queries: the agent tool has no command for them and the platform no operation.
- The log lines `hub.request` and `coordinator.sweep pass seconds=` hold the same numbers one by one.
  An agent reads them only where the production logs are open to its workgroup and task, and this repository names no label of the hub's log stream, so the plan does not rely on them.
- This repository does not say how long the monitoring keeps its values, so every value is written down on the day of the stage, those of the week before included.
- A counter's first value after a start of the hub is missing in `increase()`, so for endpoints the query of the longest request decides and the count only explains.
  For the passes no such second query exists: a long pass right after a start of the hub can be missed.
- A long poll holds its answer on purpose and is measured to that answer, so no query here judges it.
- No read shows how long a test run or a work VM outside the trial waited for its start; the platform's list of operations names only when one was asked for and when it ended.
  The start of a job is therefore judged by the sessions alone.
- The figures of single tasks reach only the workgroups the orchestrator may read; for all others the time to a merge comes from GitHub, and the start of a session has no read.

## Commands

The mode of one task, stages 1 and 2:

```sh
agent-platform task mode on --task <task_id> --mode coordinator
agent-platform task show --task <task_id>
```

The setting of the workgroup made for stage 3, only by an admin of the organization:

```sh
agent-platform wg hub-leads --wg <trial_wg_id> --on
agent-platform wg hub-leads --wg <trial_wg_id>
```

The figures of both groups, at least every hour while a stage runs, and at its end:

```sh
agent-platform wg coordinator-figures --wg <wg_id> --task <task_id> [--task <task_id> ...] --since <time> [--until <time>] [--compare] [--json]
```

- `--task` stands once per task of both groups, at most 50 in one question, and `--compare` puts the groups `mode` and `no_mode` beside each other.
- `--since` is the start of the stage, before its first pull request; without `--until` the period ends now, and at most 62 days fit into one question.
- One question reads one workgroup: in stage 3 the command is run twice with the same `--since` and `--until`, once per workgroup, and `mode` of the first answer stands against `no_mode` of the second.
- `hub.github_waits` is only for a platform admin, so one of them asks at the end of each stage.

## Stop at once

Whoever sees one of these stops the stage without asking first:

- A merge without a review or a check that its rule asks for: an item `skipped`.
- A doubled merge, or a doubled job on two sessions that both push: an item `doubled`.
- An endpoint over its maximum, or a platform that is slower for everybody.
- A pull request that rests for more than 30 minutes without a named reason: an item `wait` with `seconds` above 1800.
- A pass of the sweep that takes longer than 60 seconds twice in a row.

The query of the passes does not show whether two long ones followed each other, so two long passes within 10 minutes count as two in a row.

The steps, in this order:

1. Stage 3: `agent-platform wg hub-leads --wg <trial_wg_id> --off`.
2. Stages 1 and 2: `agent-platform task mode off --task <task_id> --mode coordinator` for every task of the stage.
3. `agent-platform task show --task <task_id>` for every task: the line of its modes no longer names `coordinator`.
4. `agent-platform pr list --wg <wg_id>`: write down every open pull request of the stage.
5. Each of them has a session that works on it, or the guard of open pull requests starts one after 10 quiet minutes.
6. After 30 minutes look again; a pull request that nobody works on gets an instruction in its task.
7. Read the figures once more and keep them, together with the reason of the stop.

No pull request is closed, no branch deleted and no review repeated by a stop.
A stage that was stopped starts again from its beginning after the repair, with new tasks.

## The result

The answer after stage 3 is yes only when every criterion held in every stage; a stage that was stopped and repeated counts with its last run.
A criterion that could not be measured counts as not met.
