# Runbook: a trial of the coordinator in production

Scope: trying the working mode `coordinator` ([ADR-1417](../adr/1417-coordinator-mode-the-pull-request-process-on-the-hub.md)) with real tasks: prepare, run in stages, judge, stop and take back.
In this mode the hub leads the pull requests of a task.
A trial needs three roles: an orchestrator who runs it, an admin of the organization for the setting of a workgroup, and a person with access to the monitoring.
A platform admin (`platform:admin`) reads one figure of the whole hub.

## 1. Check the preconditions

Each one is checked on the running version; where one fails, no stage starts.

1. `curl -fsS https://agent.dfx.swiss/v1/health` names the running `commit`; every check below holds for that commit.
2. `coordinator-investigation.md` of that commit names no gap under "To close before the mode is switched on".
3. The repository's trial of the coordinator in a test VM passed at that commit, at its full size and with every disturbance.
4. The command of section 5 answers `computed` for a finished set of tasks without the mode.
5. The way back works: one small task gets the mode, opens one pull request, loses the mode again (section 9), and its session leads on.
6. Every query of sections 6 and 7 returns values for the week before, and its samples are unbroken (section 6.1).
7. No other trial, no release and no known disturbance of GitHub or the platform runs.
8. The usual change from one week to the next is known: the comparisons of section 7 were made for two earlier pairs of weeks.
   Where a value compared there already differs by more than 10 per cent, no stage starts; section 7.4 has its own rule for single routes.

## 2. Stages

A stage ends when every pull request of its tasks is merged or closed, never by a date alone.
The next stage starts only after every criterion of section 4 held in the one before.
At the end of every stage, passed or not, the mode is switched off by the steps of section 9.

| Stage | Tasks with the mode | Comparison without the mode | Switched on by |
|---|---|---|---|
| 1 | 3 large tasks | 3 of the same kind | the mode, per task |
| 2 | 10 tasks, at least 4 of them large | 10 of the same kind | the mode, per task |
| 3 | every task of a workgroup made for it, at least 20 | 20 tasks of another workgroup | the setting of that workgroup |

- Three tasks show a fault of the way itself without putting much work at risk.
- Ten tasks at once are the first number at which the jobs of one pass and the limits per device meet.
- Twenty tasks are one full pass of the enrolment, so the setting itself is tried as well.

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
Disturbances that would harm others, such as GitHub out of reach or a restart of the hub, belong to the test VM alone.

## 3. The comparison group

- Its tasks start on the same day and run at the same time, so that load and disturbances hit both groups.
- In stages 1 and 2 tasks are paired by size and kind before the start, and a coin decides which one of a pair gets the mode.
- In stage 3 the tasks are paired in the same way, and the coin decides which workgroup each one goes to.
- Pairs are written down before the start and never changed; a task that is given up stays in the count as such.
- Both groups use the same models and the same review rules.

## 4. Pass criteria

They are fixed before the first stage and not changed while a stage runs.
They hold in every stage, with one exception: "Not slower" is judged from stage 2 on.
With the three pairs of stage 1 the median and the 90th percentile say little.
There a pair whose task with the mode takes more than twice as long is looked at by hand.

- **No unnamed wait**: no pull request rests for more than 10 minutes without a named reason.
- **No step lost, doubled or skipped**: no doubled job, review, start of a check or merge for the same head.
- **No merge without its reviews and checks**: every merged head had each review and check its rule asks for.
- **Not slower**: the median and the 90th percentile from publishing to the merge are not above those of the comparison group.
- **No endpoint over its maximum**: no endpoint and no database statement exceeds its own maximum.
- **Nobody else slower**: for tasks outside the trial, the start of a job and the time to a merge are at most 10 per cent above the same hours of the week before.
- **No pass over its minute**: no pass of `coordinator.sweep` takes longer than 60 seconds.
- **The budget of GitHub lasts**: no wait for it lasts longer than 10 minutes, and there are no more waits per task than in the comparison group.

The reasons for three numbers:

- 10 per cent is an assumption about the usual change from one week to the next; precondition 8 checks it.
- 60 seconds is the pause between two passes, so a longer pass means that the step falls behind its own rhythm.
- 10 minutes for a wait for GitHub is the same limit as for every other wait.

A trial passes only when every criterion held in every stage; a stage that was stopped and repeated counts with its last run.
A criterion that could not be measured counts as not met.

## 5. Run a stage and read its figures

Stages 1 and 2, for each task with the mode:

```sh
agent-platform task mode on --task <task_id> --mode coordinator
agent-platform task show --task <task_id>
```

Stage 3, by an admin of the organization, for the workgroup made for the trial:

```sh
agent-platform wg hub-leads --wg <trial_wg_id> --on
agent-platform wg hub-leads --wg <trial_wg_id>
```

The figures, at least every hour while a stage runs, and at its end:

```sh
agent-platform wg coordinator-figures --wg <wg_id> --task <task_id> [--task <task_id> ...] --since <time> [--until <time>] --compare [--json]
```

- `--compare` is mandatory here: only with it the answer holds `compare`, each figure with the mode (`mode`) beside the same one without it (`no_mode`).
- `--task` stands once per task of both groups, at most 50 in one question.
- `--since` lies before the first pull request of the stage; without `--until` the period ends now, and at most 62 days fit into one question.
- One question reads one workgroup.
  In stage 3 the command runs twice with the same `--since` and `--until`, once per workgroup.
  Then `compare.<figure>.mode` of the trial's workgroup stands against `compare.<figure>.no_mode` of the other one; the other side of each answer is null.
- The number of tasks of a group is counted from the answer: the entries of `tasks` whose `mode` is true, and those whose `mode` is false.
  Both numbers have to be the ones written down before the start.

### 5.1 Which value fails which criterion

| Criterion | Value that fails it |
|---|---|
| No unnamed wait | `compare.waits.mode.count` above 0 |
| No step lost, doubled or skipped | `compare.lost.mode.count` above 0 |
| the same | `compare.doubled.mode.count` above 0 |
| the same, and no merge without its reviews and checks | `compare.skipped.mode.count` above 0 |
| Not slower, from stage 2 on | `compare.merge.mode.median` above `compare.merge.no_mode.median` |
| the same | `compare.merge.mode.p90` above `compare.merge.no_mode.p90` |
| The budget of GitHub lasts: longest wait | `compare.github_waits.mode.max` above 600 |
| the same, read by a platform admin | `hub.github_waits.max` above 600 |
| The budget of GitHub lasts: number per task | `compare.github_waits.mode.count` per task above the one of `no_mode` |
| No endpoint over its maximum, no pass over its minute | not in this answer: section 6 |
| Nobody else slower | not in this answer: section 7 |

What the other values mean:

- `repeated` fails nothing: the hub did a step again on purpose.
  Each one in `items` is still looked at, because a review job ordered again 15 minutes after its delivery counts there also while its review still ran.
  Two reviews of one head that ran at the same time are a doubled step and fail the criterion.
- `permitted` fails nothing: the merge lacked only a review that a rule of the repository let follow or did not ask for.
  Each one in `items` is compared with that rule by hand.
- `items` names each lost, doubled and skipped step and each wait with its pull request and time; `items_left_out` above 0 means asking again for fewer tasks.
- The other figures belong to no criterion and are written down with the result.

### 5.2 A figure without a number

Its `count` is null and `not_measured` beside it names the reason, for example `compare.skipped.mode.not_measured`.
It never counts as 0 and never as passed.

| `not_measured` | What to do |
|---|---|
| `cut` | ask again for fewer tasks or a shorter period; if it stays, the criterion is not met |
| `withheld` | a platform admin asks the same question; until then the criterion is not met |
| `not_stored` in `github_waits`, `skipped` or `permitted` | the hub did not keep it; the criterion is not met |
| `not_stored` in `hub.sweep_passes`, `hub.requests_over_maximum` | always so: section 6 |
| `no_pull`, `no_review`, `no_merge` | the stage has not ended, or its tasks made nothing to judge; not met |
| `no_mode` in `compare.<figure>.no_mode` | expected for `lost`, `jobs_at_once` and `jobs_told_again` |

- With `not_stored` in `skipped`, a person looks at the checks of each merge on GitHub and writes down what they found; the figure itself stays unmeasured.
- `outside` of an entry of `tasks` above 0 means that pull requests older than the period were left out, so the period has to begin earlier.
- An answer with `state` `computing` or `failed` is no result.

## 6. The hub itself

The metrics are described in [08-monitoring.md](../spec/08-monitoring.md).
The queries run in Prometheus or in Grafana's view "Explore", as an instant query at the end of the stage.
`<range>` is the length of the stage, for example `24h`.
No query compares with a limit by itself, because an empty answer would then look the same for a healthy hub and for missing data.
An empty answer to any query is therefore "not measured", and the criterion is not met.

### 6.1 The samples are unbroken

The hub writes its metrics into a file every minute, and `agent_hub_textfile_timestamp_seconds` is the time of that file.

```text
count_over_time(max(agent_hub_textfile_timestamp_seconds)[<range>:1m])
max_over_time((time() - max(agent_hub_textfile_timestamp_seconds))[<range>:1m])
sum(increase(agent_hub_timing_failures_total[<range>]))
```

- The first value is at least the number of minutes in `<range>` less one.
- The second one, the greatest age of the file in seconds, is at most 180.
- The third one, the failures of the hub's own measurement, is 0.
- Where one of them does not hold, the values of this section and of section 7.4 are not measured for that period.
- For a comparison with the week before the three queries are asked for that week as well, at its own end.

### 6.2 No endpoint over its maximum

```text
sort_desc(max by (method, route, kind) (max_over_time(agent_hub_request_duration_seconds_max{kind!="long_poll"}[<range>])))
sort_desc(max by (owner, statement) (max_over_time(agent_hub_statement_duration_seconds_max{owner=~"(GET|HEAD|POST|PUT|DELETE|OTHER) .+"}[<range>])))
sort_desc(sum by (method, route, kind) (increase(agent_hub_request_duration_seconds_count{kind!="long_poll"}[<range>])) - sum by (method, route, kind) (increase(agent_hub_request_duration_seconds_bucket{kind!="long_poll", le="0.5"}[<range>])))
```

- The first query gives the longest request of each endpoint in seconds, the second one the longest run of each statement of a request; the longest stand first.
- An endpoint or a statement above 0.5 fails the criterion, except below a higher maximum with a written reason.
- A higher maximum stands in the list of response times, `docs/platform/measurements/response-times.csv`: `max_ms` in the line of the endpoint, its reason in `max_reason` beside it.
  Without these columns, without a value or without a reason 500 ms hold.
- The third query only explains: how many requests of the endpoint took longer than 500 ms.
- The first two queries for the week before show whether an endpoint was over its maximum already; that explains a failure and does not excuse it.

### 6.3 No pass over its minute

```text
sum(increase(agent_hub_coordinator_pass_seconds_count{job="coordinator.sweep"}[<range>]))
sum(increase(agent_hub_coordinator_pass_seconds_count{job="coordinator.sweep"}[<range>])) - sum(increase(agent_hub_coordinator_pass_seconds_bucket{job="coordinator.sweep", le="60.0"}[<range>]))
```

- The first value is the number of passes and has to be above 0, else nothing was measured.
- The second one is the number of passes over 60 seconds; rounded to a whole number it has to be 0.
- Where the collector sets a label `job` of its own, the hub's label is called `exported_job`, and the queries name that one.
- The comparison group has no such figure, because a pass without a task in the mode is not counted.

## 7. Nobody else slower

Each value of the stage's period is compared with the same hours exactly 7 days earlier.
It fails when it is more than 1.10 times the older one, or when one of the two could not be measured.

### 7.1 The time to a merge, by task

For up to 50 tasks outside the trial per question, in every workgroup the orchestrator may read:

```sh
agent-platform pr list --wg <wg_id> --all
agent-platform wg coordinator-figures --wg <wg_id> --task <outside_task_id> [--task <outside_task_id> ...] --since <start> --until <end>
agent-platform wg coordinator-figures --wg <wg_id> --task <task_id_of_that_week> [--task <task_id_of_that_week> ...] --since <start - 7 days> --until <end - 7 days>
```

- The first command names the pull requests with their tasks; every task outside the trial that worked in the period is asked for, and none is picked by hand.
- `all.figures.merge.median` and `all.figures.merge.p90` are compared.
- Both questions name their `--until`: what happened after it counts in neither, so both periods are cut in the same way.
- More than 50 tasks need several questions; medians cannot be added up, so each question is compared with one of the same size of the week before, and each has to hold.

### 7.2 The time to a merge, over all workgroups

From GitHub's public data and an export of the task links (`docs/pr-process-measurement.md`):

```sh
python3 scripts/measure_pr_process.py --since <start - 7 days> --until <end - 7 days> --repo DFXswiss/agent --platform platform-export.json --no-runs --cache <new directory> --out week-before.json
python3 scripts/measure_pr_process.py --since <start> --until <end> --repo DFXswiss/agent --platform platform-export.json --no-runs --cache <new directory> --out stage.json
```

- The script also counts merges after `--until`, so each period is read at the same delay after its own end, which is 7 days.
  The first command runs at the end of the stage, the second one 7 days later; each with a new cache directory.
- A value read at another delay is not compared; this criterion of a stage is judged only after the second read.
- For precondition 8 the three weeks are read in the same way, each 7 days after its end.
- The links of the trial's comparison tasks are taken out of the export first, so the group `no_mode` holds only tasks outside the trial.
- `lead_time` of the group `no_mode` is compared, the median from creation to merge.

### 7.3 The start of a job

It is read as the time from the creation of a session to its first work, for the tasks of section 7.1:

```sh
agent-platform session starts --org <org_id> --task <outside_task_id>
agent-platform session show --session <session_id>
```

- The first command names the sessions of a task, the second one shows `created_at` and `first_working_at` of a session.
- Every session created in the period counts, at least 20 in each of the two periods.
- A session without `first_working_at`, or with one after the end of its period, never worked in it.
- The median of the differences is compared over the sessions that worked.
- The share of the sessions that never worked is counted in both periods; the criterion fails when it is higher in the period of the stage, by whatever amount.

### 7.4 The response times

The samples of both periods have to be unbroken (section 6.1).
All requests together, as the mean duration of the stage's period over the one of the week before:

```text
(sum(increase(agent_hub_request_duration_seconds_sum{kind="plain"}[<range>])) / sum(increase(agent_hub_request_duration_seconds_count{kind="plain"}[<range>]))) / (sum(increase(agent_hub_request_duration_seconds_sum{kind="plain"}[<range>] offset 7d)) / sum(increase(agent_hub_request_duration_seconds_count{kind="plain"}[<range>] offset 7d)))
```

A value above 1.10 fails.
The same per method and route, with the number of requests in each of the two periods:

```text
sum by (method, route) (increase(agent_hub_request_duration_seconds_count{kind="plain"}[<range>]))
sum by (method, route) (increase(agent_hub_request_duration_seconds_count{kind="plain"}[<range>] offset 7d))
sort_desc(
  (sum by (method, route) (increase(agent_hub_request_duration_seconds_sum{kind="plain"}[<range>])) / sum by (method, route) (increase(agent_hub_request_duration_seconds_count{kind="plain"}[<range>])))
  /
  (sum by (method, route) (increase(agent_hub_request_duration_seconds_sum{kind="plain"}[<range>] offset 7d)) / sum by (method, route) (increase(agent_hub_request_duration_seconds_count{kind="plain"}[<range>] offset 7d)))
)
```

- The last query stands on several lines and is one query.
- A route is compared when it has at least 100 requests in each of the two periods; the others are listed as not compared, and section 6.2 still judges their longest request.
- A route above 1.10 fails, unless its value was at least as high in one of the two earlier pairs of weeks of precondition 8: then this change is usual for it.

## 8. Limits of these reads

- Only a person with access to the monitoring can run the queries: the agent tool has no command for them and the platform no operation.
- The log lines `hub.request` and `coordinator.sweep pass seconds=` hold the same numbers one by one.
  An agent reads them only where the production logs are open to its workgroup and task.
- This repository does not say how long the monitoring keeps its values, so the values of sections 6 and 7.4 are written down at the end of the stage, those of the week before included.
- The hub's figures live in its process: what it measured since the last file is lost when it restarts, and `increase()` misses the first value of a new counter.
  A long pass right around a start of the hub can be missed.
- A long poll holds its answer on purpose and is measured to that answer, so no query here judges it.
- No read shows how long a test run or a work VM outside the trial waited for its start.
  The start of a job is therefore judged by the sessions alone.
- The figures of single tasks reach only the workgroups the orchestrator may read; for all others the time to a merge comes from section 7.2, and the start of a session has no read.

## 9. Switch off: the end of a stage, a stop and the way back

The steps are the same at the end of every stage, passed or not, and at a stop.

1. Stage 3: `agent-platform wg hub-leads --wg <trial_wg_id> --off`, then the same command without `--off` shows that the setting is off.
2. Stages 1 and 2: `agent-platform task mode off --task <task_id> --mode coordinator` for every task of the stage.
3. `agent-platform task show --task <task_id>` for every task of the stage: the line of its modes does not name `coordinator`.
4. `agent-platform pr list --wg <wg_id>`: write down every open pull request of the stage.
5. `agent-platform pr list --wg <wg_id> --unknown`: write down every pull request of the stage whose state the hub does not know, with its `link_state_reason`.
   The hub keeps no state for a repository outside the core list, so step 4 misses these.
6. Open each pull request of step 5 on GitHub.
   One that is merged or closed is written down as ended; one that is open joins the list of step 4 with the note "not kept by the hub".
7. Each open pull request that the hub keeps has a session that works on it, or the hub's guard of open pull requests starts one after 10 quiet minutes.
8. The guard does not see a pull request the hub does not keep.
   For each of these `agent-platform task show --task <task_id>` shows whether a session works on it.
   Where none does, its task gets an instruction at once: `agent-platform task prompt --task <task_id> --text "Continue <address of the pull request>."`
9. After 30 minutes look again at every open pull request of the list, those of step 8 on GitHub; one that nobody works on gets an instruction in its task in the same way.
10. Read the figures of section 5 once more and keep them, at a stop together with its reason.

No pull request is closed, no branch deleted and no review repeated by these steps.
A stage that was stopped starts again from its beginning after the repair, with new tasks.

### 9.1 Stop at once

Whoever sees one of these stops the stage without asking first:

- A merge without a review or a check that its rule asks for: an entry `skipped` in `items`.
- A doubled merge, or a doubled job on two sessions that both push: an entry `doubled`.
- An endpoint over its maximum, or a platform that is slower for everybody (sections 6.2 and 7.4, asked with the time since the start of the stage as `<range>`).
- A pull request that rests for more than 30 minutes without a named reason: an entry `wait` with `seconds` above 1800.
- A pass of the sweep that takes longer than 60 seconds twice in a row.
  The query of section 6.3 does not show whether two long passes followed each other, so a rounded value of 2 or more with `10m` as `<range>` counts as two in a row.
