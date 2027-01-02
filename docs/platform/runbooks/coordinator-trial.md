# Runbook: a trial of the coordinator in production

Scope: trying the working mode `coordinator` ([ADR-1417](../adr/1417-coordinator-mode-the-pull-request-process-on-the-hub.md)) with real tasks: prepare, run in stages, judge, stop, take back and repeat.
In this mode the hub leads the pull requests of a task.

Who is needed:

- An orchestrator, who runs the trial and may write in every workgroup of it.
- An admin of the organization, who switches the setting of a workgroup; no agent of a session may do that.
- A person with access to the monitoring, for the queries.
- A platform admin (`platform:admin`), who reads one figure of the whole hub.
- A person who can read the hub's log lines, for its starts, its passes and its response times (section 6.1); without them no stage starts.
- A platform operator with the hub's read-only owner connection, for the recorded starts (section 6.1).

Three values are written down for every stage and used by every command and query below:

- `<start>`: the time before the first task of the stage is created, at least ten minutes after the last start of the hub.
- `<end>`: at least two minutes after the stage ended (section 2) and at least ten minutes after the last start of the hub, so that the hub's last file holds everything; at a stop the time just before step 1 of section 9.
- `<range>`: the time from `<start>` to `<end>`, for example `26h`.

## 1. Check the preconditions

Preconditions 1 to 7 are checked before every stage and before every repetition, on the running version; where one fails, no stage starts.
Precondition 8 is made once, before the first stage and before the small task of precondition 5.

1. `curl -fsS https://agent.dfx.swiss/v1/health` names the running `commit`; every check below holds for that commit.
2. `coordinator-investigation.md` of that commit leaves no gap open under "To close before the mode is switched on".
   The section keeps the repaired gaps, so each gap it names is checked: it is marked there as repaired, or it stands in the table under "Closed since this investigation".
   A gap with neither is open, and no stage starts.
3. The repository's trial of the coordinator in a test VM passed at that commit, at its full size and with every disturbance.
4. The command of section 5 answers `computed` for a finished set of tasks without the mode.
5. The way back works: one small task gets the mode as in stage 1, opens one pull request, loses the mode again by the steps of section 9, and its session leads on.
6. Every metric query of sections 6.1, 6.2 and 7.4 returns values for the week before, and the recorded starts can be read.
   The log has lines of passes for the hours of precondition 5, because the hub counts no pass while no task has the mode.
   The limits of section 6.1 hold for the week before or an earlier one; where they never hold, nothing can be measured.
   How often the monitoring collects the hub's file is not known from this repository and is checked here, in an hour without a start of the hub:
   the collection interval in seconds is 3600 divided by the answer of `count_over_time(agent_hub_textfile_timestamp_seconds[1h])`.
   This is an estimate: a missing sample makes the interval look longer than it is.
   Where the greatest age of the file stays above 90 seconds although the hub is healthy, the person with access to the monitoring raises that limit to the collection interval plus 60 seconds.
   They write the new limit down before `<start>`; it holds for the stage and for the earlier week, and it is never changed while a stage runs.
   With an interval of 60 seconds or more a file can be replaced before it was collected, and its longest request with it: then section 6.2 cannot be measured.
7. No other trial and no known disturbance of GitHub or the platform runs.
   Releases of the hub go on during a stage, because a coordinator that survives them is part of what the trial shows; section 6.1 judges each start.
   A release whose migration is expected to keep the hub stopped for longer than section 6.1 allows is made before `<start>` or after `<end>`.
8. The usual change from one week to the next is known.
   The three newest whole weeks that hold no hour of a trial (section 7) and fulfil section 6.1 form two pairs: the newest with the second, the second with the third.
   Where a week does not fulfil section 6.1, the next earlier one that does takes its place, as the beginning of section 6.1 limits it; where there are not three such weeks, no stage starts.
   The comparisons of section 7 are made for both pairs, with a `<range>` of `7d`.
   Where a value of sections 7.1 to 7.3, or the one of all requests together in section 7.4, differs by more than 10 per cent within a pair, no stage starts.
   The values of the single routes are written down for section 7.4.

## 2. Stages

A stage ends when every task of both groups finished its work or was given up, and every pull request of these tasks is merged or closed, never by a date alone.
Steps 4 to 6 of section 9 show the pull requests that are still open, also those the hub does not keep.
The next stage starts only after every criterion of section 4 held in the one before; the last value for that is there only after the second read of section 7.2.
At the end of every stage, passed or not, the mode is switched off by the steps of section 9.

| Stage | Tasks with the mode | Comparison without the mode | Switched on by |
|---|---|---|---|
| 1 | 3 large tasks | 3 of the same kind | the mode, per task |
| 2 | 10 tasks, at least 4 of them large | 10 of the same kind | the mode, per task |
| 3 | every task of a workgroup made for it, 20 to 45 at the start | as many tasks of another workgroup | the setting of that workgroup |

- Three tasks show a fault of the way itself without putting much work at risk.
- Ten tasks at once are the first number at which the jobs of one pass and the limits per device meet.
- Twenty tasks are one full pass of the enrolment, so the setting itself is tried as well.
- Fifty tasks are the most one question for the figures takes, and medians of two questions cannot be added up.
  Stage 3 therefore starts with at most 45 tasks in each group, which leaves room for at least five pairs that join later.

Each stage holds every entry at least once, in the group with the mode and in the comparison group:

- A change over at least 30 files.
- A task with at least four pull requests open at the same time, in stage 2 and 3 one with ten.
- A task with pull requests in at least two core repositories.
- A migration of the database.
- Two pull requests of one task that change the same file, so that one conflicts.
- A Review 1 with a finding that has to be repaired.
- A heavy test run whose rows are due.
- A task that also changes a repository outside the core list, in stage 2 and 3.

Every task opens at least one pull request in a core repository, because the figures count only those and the setting of stage 3 enrols a task only through one.
Findings, conflicts and red checks are never made on purpose in production.
Where a group saw none by the end of the stage, one more pair of tasks joins it, and the stage goes on until that pair ended too.
In stage 3 pairs join only up to 50 tasks in each group; where an entry is still missing then, the stage has not passed and is repeated (section 10).
Disturbances that would harm others, such as GitHub out of reach or a restart of the hub, are never made for the trial: they belong to the test VM alone.
A release that is due anyway is made as usual; where a stage saw none, the result says so, because it then does not show that the coordinator survives a release.

## 3. The comparison group

- Its tasks start on the same day and run at the same time, so that load and disturbances hit both groups.
- In stages 1 and 2 tasks are paired by size and kind before the start, and a coin decides which one of a pair gets the mode.
- In stages 1 and 2 both groups are in one workgroup, because one question for the figures reads one workgroup.
- In stage 3 the tasks are paired in the same way, and the coin decides which workgroup each one goes to.
- Pairs are written down before the start and never changed; a pair that joins later is written down before its own start.
- A task that is given up stays in the count as such.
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
- **Nobody else slower**: for tasks outside the trial, the start of a job and the time to a merge are at most 10 per cent above the same hours of an earlier week (section 7).
- **No pass over its minute**: no pass of `coordinator.sweep` takes longer than 60 seconds.
- **The budget of GitHub lasts**: no wait for it lasts longer than 10 minutes, and there are no more waits per task than in the comparison group.

The reasons for three numbers:

- 10 per cent is an assumption about the usual change from one week to the next; precondition 8 checks it.
- 60 seconds is the pause between two passes, so a longer pass means that the step falls behind its own rhythm.
- 10 minutes for a wait for GitHub is the same limit as for every other wait.

A trial passes only when every criterion held in every stage; a stage that was repeated counts with its last run.
A criterion that could not be measured counts as not met.

## 5. Run a stage and read its figures

### 5.1 Start stage 1 or 2

1. `agent-platform wg hub-leads --wg <wg_id>` says that the setting is off; where it is on, the hub would enrol the comparison tasks too, so another workgroup is taken.
2. Write down `<start>`.
3. Create the tasks of both groups with `--no-coordinator`, else the default of the organization can give a comparison task the mode:

   ```sh
   agent-platform task create --wg <wg_id> --text - --no-coordinator < prompt.txt
   ```

4. Right after its creation, switch the mode on for each task the coin chose:

   ```sh
   agent-platform task mode on --task <task_id> --mode coordinator
   ```

5. `agent-platform task show --task <task_id>` for every task of both groups: `modes_line` names `coordinator` for those with the mode and for no other.
6. A pair that joins later goes through steps 3 to 5.

### 5.2 Start stage 3

1. The workgroup of the trial is new and holds no other task: `agent-platform task list --wg <trial_wg_id>` is empty.
   Its comparison tasks go to another workgroup, for which `agent-platform wg hub-leads --wg <comparison_wg_id>` says off.
2. An admin of the organization switches the setting on and reads it:

   ```sh
   agent-platform wg hub-leads --wg <trial_wg_id> --on
   agent-platform wg hub-leads --wg <trial_wg_id>
   ```

3. Write down `<start>`.
4. Create the tasks in both workgroups with `--no-coordinator`, as in section 5.1; nobody switches the mode on by hand, because here the setting is tried.
5. The hub enrols a task once it has an open pull request with a change in a core repository; until then the task has no mode.
   Within 10 minutes after that first push `modes_line` of `agent-platform task show --task <task_id>` names `coordinator (hub, …)`.
   Where it does not, the setting does not do its work: the stage is stopped (section 9).
   The time of the enrolment is `changed_at` of the entry `coordinator` in `modes` of the same answer.
   It is written down for each task at once, because the entry is gone when the mode is switched off.
   A task that was given up before that first push is never enrolled, which is no fault of the setting: it is written down as such and stops nothing.
6. No comparison task has the mode, checked in the same way.
7. A pair that joins later goes through steps 4 to 6.

### 5.3 Read the figures

At least every hour while a stage runs, and at `<end>`, before the mode is switched off:

```sh
agent-platform wg coordinator-figures --wg <wg_id> --task <task_id> [--task <task_id> ...] --since <start> [--until <end>] --compare [--json]
```

- `--compare` is mandatory here: only with it the answer holds `compare`, each figure with the mode (`mode`) beside the same one without it (`no_mode`).
- `--task` stands once per task, at most 50 in one question; in stages 1 and 2 it names the tasks of both groups.
- While the stage runs, `--until` is left out and the period ends now; the verdict names `--until <end>`.
  At most 62 days fit into one question.
- In stage 3 the command runs twice with the same `--since` and `--until`, once per workgroup with that workgroup's tasks.
  Then `compare.<figure>.mode` of the trial's workgroup stands against `compare.<figure>.no_mode` of the other one; the other side of each answer is not used.
  In the answer for the comparison workgroup that other side is null.
  In the answer for the trial's workgroup it is null only once every task there has the mode: until then `no_mode` holds the tasks that are not enrolled yet, and to the end those given up before their first push.
- The number of tasks of a group is counted from the answer: the entries of `tasks` whose `mode` is true, and those whose `mode` is false.
  At `<end>` both numbers have to be the ones written down, with every pair that joined.
  In stage 3 a task counts as one with the mode only after its enrolment, so the number is smaller before that.
  A task of stage 3 that was given up before its first push (section 5.2) keeps `mode` false to the end.
  At `<end>` the trial's workgroup may therefore have exactly as many entries with `mode` false as such tasks are written down; both together are the number of its tasks.
- With every read of the figures the queries of sections 6 and 7.4 and the list of section 9.1 are gone through as well, with the time since `<start>` as `<range>`.

### 5.4 Which value fails which criterion

| Criterion | Value that fails it |
|---|---|
| No unnamed wait, stages 1 and 2 | `compare.waits.mode.count` above 0 |
| the same, stage 3 | at least one entry `wait` that counts after the enrolment, as described below |
| No step lost, doubled or skipped | `compare.lost.mode.count` above 0 |
| the same, stages 1 and 2 | `compare.doubled.mode.count` above 0 |
| the same, stage 3 | at least one entry `doubled` that counts after the enrolment |
| the same, and no merge without its reviews and checks, stages 1 and 2 | `compare.skipped.mode.count` above 0 |
| the same, stage 3 | at least one entry `skipped` that counts after the enrolment |
| Not slower, from stage 2 on | `compare.merge.mode.median` above `compare.merge.no_mode.median` |
| the same | `compare.merge.mode.p90` above `compare.merge.no_mode.p90` |
| The budget of GitHub lasts: longest wait | `compare.github_waits.mode.max` above 600 |
| the same, read by a platform admin | `hub.github_waits.max` above 600 |
| The budget of GitHub lasts: number per task | `compare.github_waits.mode.count` per task above the one of `no_mode` |
| No endpoint over its maximum, no pass over its minute | not in this answer: section 6 |
| Nobody else slower | not in this answer: section 7 |

Stage 3: before its enrolment the hub does not lead a task, but the counts `mode` of `waits`, `doubled` and `skipped` hold what happened in that time too.
Where one of them is above 0, each entry `wait`, `doubled` or `skipped` in `items` whose task has `mode` true in `tasks` is compared with the time of the enrolment of its task (section 5.2).
An entry with `at` at or after the enrolment counts, and one with `at` before it is left out, with one exception for a wait:

- `wait`: `at` is the beginning of the wait.
  Where a wait from before the enrolment went on for more than 600 seconds after it (`at` plus `seconds`, less the time of the enrolment), that part counts as a wait of its own, because the hub led the task by then.
- `doubled`: `at` is the last time the step was done again, so an entry before the enrolment lies wholly before it.
- `skipped`: `at` is the time of the merge.
- `items_left_out` has to be 0 for this, else the question is asked again for fewer tasks; a task whose time of enrolment is not known has every entry counted.
- `lost` needs no such comparison, because only the hub gives the jobs it counts.

What the other values mean:

- `repeated` fails nothing: the hub did a step again on purpose.
  Each one in `items` is still looked at, because a review job ordered again 15 minutes after its delivery counts there also while its review still ran.
  The same 15 minutes hold when another task took the pull request over and orders the job again; earlier it is an entry `doubled`, unless no session had got the job.
  Two reviews of one head that ran at the same time are a doubled step and fail the criterion.
- `permitted` fails nothing: the merge lacked only a review that a rule of the repository let follow or did not ask for.
  Each one in `items` is compared with that rule by hand.
- `items` names each lost, doubled and skipped step and each wait with its pull request and time; `items_left_out` above 0 means asking again for fewer tasks to see the rest.
- The other figures belong to no criterion and are written down with the result.

### 5.5 A figure without a number

Its `count` is null and `not_measured` beside it names the reason, for example `compare.skipped.mode.not_measured`.
It never counts as 0 and never as passed.

| `not_measured` | What to do |
|---|---|
| `cut` | ask again in parts with fewer tasks; if it stays, the criterion is not met |
| `withheld` | a platform admin asks the same question; until then the criterion is not met |
| `not_stored` in `github_waits`, `skipped` or `permitted` | the hub did not keep it; the criterion is not met |
| `not_stored` in `waits`, `doubled` or `lost` | two pull requests of one task have the same number: see below; the criterion is not met |
| `not_stored` in `repeated` or `jobs_at_once` | the same cause: see below; it is written down and fails nothing |
| `not_stored` in `hub.sweep_passes`, `hub.requests_over_maximum` | always so: section 6 |
| `no_pull`, `no_review`, `no_merge` | normal while the stage runs; at `<end>` the criterion is not met |
| `no_mode` in `compare.<figure>.no_mode` | expected for `lost`, `jobs_at_once` and `jobs_told_again` |

- The counts of several parts are added up; a median and a 90th percentile cannot be, so "Not slower" is not met when only parts answer.
- `not_stored` in `waits`, `doubled`, `repeated`, `lost` and `jobs_at_once` comes from a task with pull requests of the same number in two repositories, one of which may be older than the period: a row of the coordinator without a head, or with one both had, does not say which of them it means.
  - One such task leaves these figures without a number for its whole group; `left_out` says how many pull requests it concerns, and `items` names none of these findings for them.
  - The task is the entry of `tasks` with the same `not_stored` in its own `figures`.
  - The question is asked once more without these tasks, so that the others are judged: a value of theirs that fails a criterion fails it as usual.
  - The events of those pull requests are looked at by hand on GitHub, and what was found is written down; the figures themselves stay unmeasured.
  - A later question does not repair it, because the rows stay as they are; the stage is repeated with new tasks (section 10).
- With `not_stored` in `skipped`, a person looks at the checks of each merge on GitHub and writes down what they found; the figure itself stays unmeasured.
- `outside` of an entry of `tasks` above 0 means that pull requests older than the period were left out, so `<start>` was written down too late and is corrected.
- An answer with `state` `computing` or `failed` is no result; the command is run again.

### 5.6 After each start of the hub

The figures of section 5.3 are read twice after each start of section 6.1, beside the hourly reads:

1. 10 to 30 minutes after it: `compare.doubled.mode.count` and `compare.skipped.mode.count` are 0.
2. 2 hours and 15 minutes after it: `compare.lost.mode.count` is 0 as well, and the other two still are.
   A job counts as lost only 2 hours after it was given, so the first look cannot show one that the start lost.
   When every pull request of the stage ended before that, the read at `<end>` takes its place, because a job is lost only while its pull request is open.

In stage 3 an entry `doubled` or `skipped` from before the enrolment of its task is left out here too (section 5.4).
A count above 0 fails its criterion as at any other time; the entry in `items` with its time is written down beside the start, so that its cause can be found.
A figure without a number goes by section 5.5.

## 6. The hub itself

The metrics are described in [08-monitoring.md](../spec/08-monitoring.md).
The metric queries run in Prometheus or in Grafana's view "Explore", as an instant query with the time `<end>`, while a stage runs with the present.
None of them compares with a limit by itself, because an empty answer would then look the same for a healthy hub and for missing data.
An empty answer to any of them is therefore "not measured", and the criterion is not met; a log query without a line counts as none found only when the log is complete (section 6.1).
Log and metrics are both read, and each alone can fail a criterion or leave it not measured.
At the end of a stage the log and the metric queries of this section are read up to one minute and one collection interval after `<end>`, with a `<range>` longer by that time, so that the last file of the stage is in them.
What ended in that time counts for the stage as well, but only as a reason to fail.
The gaps of section 6.1 are judged with the stage's own `<range>`, without that time.

### 6.1 The log and the samples are unbroken, and each start of the hub is known

Everything below holds for the period of a stage and in the same way for each earlier period of section 7.4 and of precondition 8, at its own end.
Where one point does not hold for the period of a stage, the values of this section and of sections 6.3 and 7.4 are not measured, and their criteria are not met.
Where one point does not hold for an earlier week, that week is not used: the next earlier one that fulfils this section and holds no hour of a trial takes its place.
What is replaced in this way, for precondition 8 and for section 7.4 alike, and what is not, so that the finer limits below and in section 7.4 never bring in another week:

- Two easings below do not count for an earlier week, which is replaced where it fails without them: the 120 seconds that end at `Finished server process`, and a time counted from when the first task got the mode instead of from the start line.
- A week is never replaced where it fails only the limit from a start line to the next one without a pass line between them, or where section 7.4 calls it not measured.
  It stays the week that counts and is not measured: as a comparison its criterion is not met, and in precondition 8 no stage starts until the three newest weeks are measured.

**The log lines.**
The log of the hub is the source for its starts and for the time of its passes:

```text
{<hub stream>} |= "Started server process ["
{<hub stream>} |= "coordinator.sweep pass seconds=" | regexp "seconds=(?P<seconds>[0-9.]+)" | seconds >= 60
{<hub stream>} |= "hub.request " != "kind=long_poll" | regexp " ms=(?P<ms>[0-9.]+)" | ms >= 500
sum(count_over_time({<hub stream>} |= "hub.request " [1m]))
```

Five more only add reasons to fail or to be not measured:

```text
{<hub stream>} |= "hub.request " |= "budget=over"
{<hub stream>} |= "hub.statement owner=" |~ "owner=\"(GET|HEAD|POST|PUT|DELETE|OTHER) "
{<hub stream>} |= "hub.timing failed"
{<hub stream>} |= "Finished server process ["
{<hub stream>} |~ "job (coordinator.sweep failed|loop agent-hub-job-coordinator.sweep did not stop in time)"
```

- In this order they prove: a request of any kind over the maximum of its own endpoint; a statement of a request over its maximum; that requests or statements may be unmeasured until the next start; that the process which started last ended in order; and that a pass ended by an error or went on after a stop.
  They are read from the last start before the period on, because a process writes `hub.timing failed` only once.
- The first query of the first list gives the starts, the second one the long passes, the third one the long requests, the fourth one the number of requests in each minute.
  Each process of the hub writes its line before its jobs begin; each pass and each request writes its line when it ends, a stream at the start of its response and a WebSocket when it is accepted or refused.
  The lines name no time themselves: their time is the one the log store or `docker logs --timestamps` gives them.
- The lines are rounded: a request of `ms=500.0` is over 500 ms when it says `budget=over`, and a pass of `seconds=60.000` counts as over 60 seconds.
- `<hub stream>` are the labels of the hub's stream in the log store.
  The queries run in parts of at most 24 hours, and an answer as long as its limit, or one of `loki.query` with `truncated` true, is asked for again in shorter parts.
- Without a log store the same lines come from the container's log, which holds only a few minutes and ends with each release.
  It is therefore followed from the last start before the first period that is judged, and again after each start; a line that is there twice counts once:

  ```sh
  docker logs --timestamps --follow <hub container> 2>&1 | grep --line-buffered -E 'hub\.request |hub\.statement |hub\.timing failed|coordinator\.sweep (pass seconds=|failed|did not stop)|(Started|Finished) server process' >> coordinator-trial.log
  ```

- The log is complete when all of these hold; the last five minutes before the present are not judged yet, because their lines may still be on the way or a start may be going on:
  - Every minute has a line `hub.request`, except in the gap of a listed start; the fourth query shows it as a graph with a step of one minute.
  - While a task that is not closed has the mode, a pass or a start has a line at least every three minutes, as the second query without its part from `| regexp` on shows with the first one; only a long pass may end a longer pause.
  - In the same time the first pass line of a process, less its own `seconds`, comes at most 120 seconds after the start line, or after the first task got the mode where that was later.
    Without any pass line from that moment on, the next start line comes at most 120 seconds after it.
  - In the same time the next start line, or `<end>`, comes at most 120 seconds after the last pass line of a process, unless `Finished server process` stands at most 60 seconds after that pass line: then the next pass had not begun.
    Where it stands later than that, but at most 70 seconds after the pass line, and no line `did not stop in time` does, the 120 seconds end at `Finished server process`.
    The next pass begins 60 seconds after the last one at the earliest and a stop waits 10 seconds for it, so one left behind shows a later `Finished server process`; then the next start line counts.
  - A line `job coordinator.sweep failed` names no duration, so the whole time since the line before it counts as its longest possible one: at most 60 seconds since a start line or since the first task got the mode, whichever was later, at most 120 since a pass line or another `failed` line, 60 of them the pause.
    Within these limits it counts as a line of a pass; beyond them the log is not complete.
    An accepted limit: the first pass can begin up to 60 seconds after the first task got the mode, so a healthy stage whose first pass fails can stop here; it never passes wrongly and is started again (section 10).
  - Every recorded start, as below, has a line `Started server process` of its own, before it and after the recorded start before it.
- A log that is incomplete or that nobody can read fails this section, and it stops a running stage (section 9.1).
- A line `hub.timing failed` fails this section as well.

**The starts.**
Each line `Started server process` is one start of the hub.
The hub also records its starts in its database, which shows one whose line is missing; a platform operator reads them, with the times in UTC:

```sql
SELECT at, commit_sha FROM hub.hub_start WHERE kind = 'start' AND at <= '<end>'
  AND at >= coalesce((SELECT max(at) FROM hub.hub_start WHERE kind = 'start' AND at < '<start>'), '<start>') ORDER BY at;
```

- The first row is the last recorded start before the period, where there is one.
  A start line without a row is a start as well: its process ended before it could record it, so its commit comes from the releases.
- Each start is written down with its time and the commit that `/v1/health` or its row names after it, and is compared with the releases of the hub to production, as the operator who made them recorded them.
  For an earlier period the commit comes from that record too.
  A release that turned red and took its way back can explain two starts.
- A start without a release or another named cause is a finding.
  It is explained before the stage counts; until then the stage has not passed.
  Where no line `Finished server process` stands between a start and the one before it, the process before was killed or crashed.
- For an earlier period a start that nobody can explain means that the next earlier week is taken.

**The gap around each start.**
The hub writes its metrics into a file every minute, and `agent_hub_textfile_timestamp_seconds` is the time of that file.
Four minutes after `<at>`, the time of the start in seconds since 1970, as an instant query:

```text
min_over_time((max(agent_hub_textfile_timestamp_seconds) > <at>)[5m:15s]) - max_over_time((max(agent_hub_textfile_timestamp_seconds) <= <at>)[5m:15s])
```

- The answer is the time in seconds from the last file before the start to the first complete one after it, and all of it counts as unmeasured.
  Starts without a file between them share one gap, which counts once; a gap over the edge of the period counts whole.
- Each gap is at most 180 seconds.
  At a stop the last file is up to 60 seconds old, the hub takes up to about 10 seconds to end, and the new one writes its first file 30 to 40 seconds after its jobs began.
  That is just under two minutes, and the third one is left for the change of the version, a short migration and the start itself.
  A longer gap is no usual release.
- All gaps together are at most 1 per cent of the seconds in `<range>`, judged at `<end>`.
  This is an assumption with a reason: were 1 per cent of the requests missing, they would have to be 11 times as slow as the others on average to hide a rise of 10 per cent in section 7.4.
  In a stage of one day it leaves room for four gaps of full length; a stage with one such gap has to last at least five hours.

**The rest of the time.**

```text
count_over_time(max(agent_hub_textfile_timestamp_seconds)[<range>:15s])
max_over_time((time() - max(agent_hub_textfile_timestamp_seconds))[<range>:15s])
sum(increase(agent_hub_timing_failures_total[<range>]))
```

- The first value is at least four times the number of minutes in `<range>`, less one.
  Fewer are allowed only where the missing samples lie in the gap of a listed start, as the graph of `max(agent_hub_textfile_timestamp_seconds)` shows; at most 12 per gap.
- The second one, the greatest age of the file in seconds, is at most 90, or the limit written down in precondition 6.
  Where it is higher, the graph of `time() - max(agent_hub_textfile_timestamp_seconds)`, in parts of at most one day with a step of 15 seconds, shows when: each time above the limit has to lie in the gap of a listed start.
  A gap without a start fails, however short it is.
- The third one, the failures of the hub's own measurement, is 0.

**What the counting queries miss at a start.**
The counters of the hub begin at 0 with each start.

- `increase` adds up the parts before and after a start, because it takes a smaller value for a new beginning; the queries therefore form `increase` first and the sum after it.
- What the old process counted after its last file is missing: at most the time from that file to its end, about a minute.
  Nothing is missing after the start, because the first file of the new process holds everything since its beginning.
- `increase` does not see a start when the first value after it is not smaller than the last one before it; then it counts too little.
  The number over a limit is the difference of two such counters, all less those within the limit, and `increase` can see the start in one and miss it in the other.
  That number can therefore be too small or too large after a start: a count above 0 is possible although nothing was over the limit.
  That can happen to an endpoint that is seldom called; the query of the longest request does not depend on it and judges such an endpoint too.
- In a period with a start the log lines `hub.request` therefore decide about a number over a limit.
- The lines `hub.request` of each gap show what the queries miss, and a request over its maximum in them fails the criterion too.

**A number over a limit is confirmed before it counts.**
`increase` extends each counter to the edges of the period, but never below 0, so a counter near 0 is extended less than a larger one.
The number over a limit is the difference of two counters, and without any start of the hub it can therefore be above 0 although nothing was over the limit.
It is never too small for this reason, so only a number above 0 is confirmed, in one of two ways:

- **Aligned raw counters**, in a period without a start of the hub: the raw query of section 6.2.
  Both counters come from the same file of the hub, so their difference at one moment is the exact number over the limit since the start of the hub.
  The difference between `<end>` and `<start>` is then a whole number: 0 clears the finding, and 1 or more confirms it.
  At `<start>` the newest file can be up to about two minutes old, so the raw number can hold what ended just before the stage; only a log line with its time clears that.
- **The log lines**, always in a period with a start of the hub: a line over the limit (section 6.2) with a time from `<start>` to `<end>` confirms the finding, and a complete log without one clears it, but only when no count of a process below is above its lines.

Where neither way is open, the number above 0 stands and the criterion is not met.

**The counts of each process show a lost line.**
These counters begin at 0 in each process too, so they are read without `increase`: at the last read of the stage, and with the time of each line `Started server process` after `<start>`, where they give the last counts of the process before:

```text
sort_desc(max by (method, route, kind) (agent_hub_requests_over_budget_total))
sort_desc(sum by (owner) (max by (owner, statement) (agent_hub_statements_over_budget_total{owner=~"(GET|HEAD|POST|PUT|DELETE|OTHER) .+"})))
max(agent_hub_coordinator_pass_seconds_count{job="coordinator.sweep"} or agent_hub_coordinator_pass_seconds_count{exported_job="coordinator.sweep"}) - max(agent_hub_coordinator_pass_seconds_bucket{job="coordinator.sweep", le=~"60([.]0)?"} or agent_hub_coordinator_pass_seconds_bucket{exported_job="coordinator.sweep", le=~"60([.]0)?"})
max(agent_hub_timing_failures_total)
```

- The first three are the requests and the statements over their own maximum and the long passes, the fourth one the failures of the measurement.
  The third one names the label twice, because a collector can store the metric's own label `job` as `exported_job`.
- Each of the first three is compared with its lines since the start of the same process, also those before `<start>`, read at least five minutes later.
  For the long passes a line `seconds=60.000` is not counted here: the counter holds only what was strictly over 60 seconds, and such a line can be a pass just below, which would hide a lost one.
  A number above that of the lines means that the line of an overrun was lost: the criterion of section 6.2 or 6.3 is not met.
  For the long passes it is no proof where the same process has lines `seconds=60.000` and the excess is not above their number: such a line can also be a pass just over 60 seconds.
  The criterion is not met then either, but the result is written down as inconclusive, not as a lost line.
- The fourth one is 0 in every process, else this section fails.
- A process that wrote no file, because its start shares a gap with the next one, answers with the counts of the one before; they count for that one alone.

### 6.2 No endpoint over its maximum

```text
sort_desc(max by (method, route, kind) (max_over_time(agent_hub_request_duration_seconds_max{kind!="long_poll"}[<range>])))
sort_desc(sum by (method, route, kind) (increase(agent_hub_request_duration_seconds_count{kind!="long_poll"}[<range>])) - sum by (method, route, kind) (increase(agent_hub_request_duration_seconds_bucket{kind!="long_poll", le="0.5"}[<range>])))
sort_desc(max by (owner, statement) (max_over_time(agent_hub_statement_duration_seconds_max{owner=~"(GET|HEAD|POST|PUT|DELETE|OTHER) .+"}[<range>])))
```

- The first query gives the longest request of each endpoint in seconds, the second one the number of its requests over 500 ms, the third one the longest run of each statement of a request.
- Both queries of the requests decide, each alone: an endpoint fails the criterion when its longest request is above 0.5, or when its number, rounded to a whole one, is above 0 and not cleared as section 6.1 says.
  In a period with a start of the hub the number can be too large or too small, so there the lines `hub.request` of the endpoint decide about it (section 6.1); the longest request always counts.
- A statement above 0.5 fails the criterion.
- A higher maximum counts only with a written reason.
  It stands in the list of response times, `docs/platform/measurements/response-times.csv`: `max_ms` in the line of the endpoint, its reason in `max_reason` beside it.
  Without these columns, without a value or without a reason 500 ms hold.
- An endpoint with a higher maximum is asked for alone in the second query, with the smallest limit of 1, 2.5, 5 and 10 seconds that is not below its maximum; its longest request is compared with the maximum itself.
  The limit takes the place of `le="0.5"` as `le=~"1([.]0)?"`, `le="2.5"`, `le=~"5([.]0)?"` or `le=~"10([.]0)?"`.
- A whole number in `le` is stored as `1` or as `1.0`, depending on the collector, so every query here with a whole limit matches both; `0.5` and `2.5` have one spelling.
- For a maximum above 10 seconds, such as the 60 seconds of the runner's download, the second query has no limit; the longest request and the reads of the next point judge it.
- Beside the three queries each of these fails the criterion too, for every endpoint and every `kind`, long polls included:
  - a line `hub.request` with `budget=over`, which compares the exact time with the endpoint's own maximum;
  - a line `hub.statement` of a request;
  - a count of a process above the number of its lines (section 6.1).
- The same queries for the week before show whether an endpoint was over its maximum already; that explains a failure and does not excuse it.

The raw query that confirms the number of the second one, in a period without a start of the hub; it stands on several lines and is one query:

```text
sort_desc(
  (sum by (method, route, kind) (agent_hub_request_duration_seconds_count{kind!="long_poll"}) - sum by (method, route, kind) (agent_hub_request_duration_seconds_bucket{kind!="long_poll", le="0.5"}))
  -
  (
    (sum by (method, route, kind) (agent_hub_request_duration_seconds_count{kind!="long_poll"} offset <range>) - sum by (method, route, kind) (agent_hub_request_duration_seconds_bucket{kind!="long_poll", le="0.5"} offset <range>))
    or
    0 * sum by (method, route, kind) (agent_hub_request_duration_seconds_count{kind!="long_poll"})
  )
)
```

- An endpoint without a value at `<start>` had no request since the start of the hub, so its counters began at 0; the part after `or` says so.
- For an endpoint with a higher maximum the limit is replaced in both places.

### 6.3 No pass over its minute

The lines `coordinator.sweep pass seconds=` of section 6.1 from `<start>` to `<end>` decide:

- One long pass fails the criterion.
- A count of long passes above the number of their lines fails it too (section 6.1).
- Without any line of a pass, whatever its duration, or with an incomplete log, nothing was measured and the criterion is not met.
  At least one line with `seconds=` has its time from `<start>` to `<end>` of the stage itself; neither a line `job coordinator.sweep failed` nor a pass that ended after `<end>` takes its place.
- The comparison group has no such figure, because a pass without a task in the mode is not counted.

## 7. Nobody else slower

Each value of the stage is compared with the same hours of an earlier week, `<shift>` before.

- `<shift>` is a number of whole weeks, for example `7d` or `14d`: the smallest one for which the period from `<start - shift>` to `<end - shift>` holds no hour of a trial and ends before `<start>`.
  A stage longer than 7 days therefore has a `<shift>` of at least 14 days and never overlaps itself.
- Hours of a trial are those from `<start>` of a stage, passed or not, or from the start of the small task of precondition 5, until the last step of section 9 for it.
- For section 7.4 the earlier period has to fulfil section 6.1 as well, with its own starts and gaps; where the week of `<shift>` does not, the next earlier one that fulfils both conditions is taken for that section, as the beginning of section 6.1 limits it.
- `<shift>` is written down before the first value is compared and not changed afterwards.
- A value fails when it is more than 1.10 times the older one, or when one of the two could not be measured.

### 7.1 The time to a merge, by task

For up to 50 tasks outside the trial per question, in every workgroup the orchestrator may read:

```sh
agent-platform pr list --wg <wg_id> --all
agent-platform wg coordinator-figures --wg <wg_id> --task <outside_task_id> [--task <outside_task_id> ...] --since <start> --until <end>
agent-platform wg coordinator-figures --wg <wg_id> --task <task_id_of_that_week> [--task <task_id_of_that_week> ...] --since <start - shift> --until <end - shift>
```

- The first command names the pull requests with their tasks; every task outside the trial that worked in the period is asked for, and none is picked by hand.
  The comparison tasks of the stage belong to the trial and are left out.
- `all.figures.merge.median` and `all.figures.merge.p90` are compared.
- Both questions name their `--until`: what happened after it counts in neither, so both periods are cut in the same way.
- More than 50 tasks need several questions; medians cannot be added up, so each question is compared with one of the same size of the earlier week, and each has to hold.

### 7.2 The time to a merge, over all workgroups

From GitHub's public data and an export of the task links (`docs/pr-process-measurement.md`):

```sh
python3 scripts/measure_pr_process.py --since <start - shift> --until <end - shift> --repo DFXswiss/agent --platform platform-export.json --no-runs --cache <new directory> --out earlier-week.json
python3 scripts/measure_pr_process.py --since <start> --until <end> --repo DFXswiss/agent --platform platform-export.json --no-runs --cache <new directory> --out stage.json
```

- The script also counts merges after `--until`, so each period is read at the same delay after its own end, which is `<shift>`.
  The first command runs at `<end>`, the second one `<shift>` later; each with a new cache directory.
- A value read at another delay is not compared; this criterion of a stage is judged only after the second read.
- For precondition 8 each of the three weeks is read 7 days after its own end.
- The links of all tasks of the trial, of both groups, are taken out of the export first, so the group `no_mode` holds only tasks outside the trial.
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

All requests together, as the mean duration of the stage's period over the one of the earlier week:

```text
(sum(increase(agent_hub_request_duration_seconds_sum{kind="plain"}[<range>])) / sum(increase(agent_hub_request_duration_seconds_count{kind="plain"}[<range>]))) / (sum(increase(agent_hub_request_duration_seconds_sum{kind="plain"}[<range>] offset <shift>)) / sum(increase(agent_hub_request_duration_seconds_count{kind="plain"}[<range>] offset <shift>)))
```

A value above 1.10 fails.
The same per method and route, with the number of requests in each of the two periods:

```text
sum by (method, route) (increase(agent_hub_request_duration_seconds_count{kind="plain"}[<range>]))
sum by (method, route) (increase(agent_hub_request_duration_seconds_count{kind="plain"}[<range>] offset <shift>))
sort_desc(
  (sum by (method, route) (increase(agent_hub_request_duration_seconds_sum{kind="plain"}[<range>])) / sum by (method, route) (increase(agent_hub_request_duration_seconds_count{kind="plain"}[<range>])))
  /
  (sum by (method, route) (increase(agent_hub_request_duration_seconds_sum{kind="plain"}[<range>] offset <shift>)) / sum by (method, route) (increase(agent_hub_request_duration_seconds_count{kind="plain"}[<range>] offset <shift>)))
)
```

- The last query stands on several lines and is one query.
- A route is compared when it has at least 100 requests in each of the two periods; the others are listed as not compared, and section 6.2 still judges them.
- A route above 1.10 fails.
  The only excuse is that its value was at least as high in both pairs of weeks of precondition 8, with at least 100 requests in each week of both pairs, each of which fulfils section 6.1: then this change is usual for it.

The same means are formed a second time for each process of the hub, without `increase`, because it can miss a start in the sum of the durations alone and so hide a slowdown:

```text
max by (method, route) (agent_hub_request_duration_seconds_sum{kind="plain"})
max by (method, route) (agent_hub_request_duration_seconds_count{kind="plain"})
max(agent_hub_textfile_timestamp_seconds)
```

- All three run together as instant queries at these times: `<start>`; each line `Started server process` after it, where they give the last file of the process before; and the last read.
  The last read is at the first moment from `<end>` on at which the third value is not below `<end>`, so its file holds the last requests of the stage.
- For each route the values of every read after `<start>` are added up, those of the first one less the values at `<start>`; a route without a value counts as 0.
  The durations divided by the number are its mean; for all requests together the routes are added up first.
- A read whose third value is the same as in the one before adds nothing, because no file was written between them.
- The earlier period and the weeks of precondition 8 are read in the same way, each at its own beginning, starts and end.
- A mean above 1.10 times the older one fails here too, for all requests together and for each route compared; neither of the two ways clears the other.
  Which routes are compared in both ways is decided by the larger of the two counts in each of the two periods, the one by `increase` or the one formed here, because `increase` can miss a start.
- Only a route has the excuse above, and only when it holds in both ways at once, each with its own values: in every week of both pairs both counts reach 100, so there the smaller one decides.
  A week that is not measured excuses nothing, and no other week takes its place for that (beginning of section 6.1).
- In precondition 8 the value of all requests together has to hold in both ways too.
- Apart from the gaps of section 6.1 these values hold exactly the requests from the third value at `<start>` to the one of the last read.
  Where the time by which that is longer than `<range>` is above 1 per cent of the seconds in `<range>`, the edges could hide a slowdown, and the period is not measured.
- A period is not measured either when the hub started between `<end>` and the last read, or when one of these reads gives no answer.
  The same holds when the third value at the beginning of a period is older than the last line `Started server process` before it: the values read there still belong to the process before.

One check beside these values compares the number of these requests in the metrics and in the log, for the period of the stage and for the earlier one:

```text
sum(increase(agent_hub_request_duration_seconds_count{kind="plain"}[<range>]))
sum(count_over_time({<hub stream>} |= "hub.request " |= "kind=plain" [1h]))
```

- Both cover the same time, from `<start>` to `<end>`; for the earlier period the first one has `offset <shift>`, and the second one runs over that period.
- The second one runs with a step of 3600 seconds and its first point one hour after the beginning; the rest at the end is read with its own length in place of `1h`, and all points are added up.
- Where the two numbers differ by more than 1 per cent of the larger one, the period is not measured.
  The check clears nothing, and the values above come from the metrics alone.
  It shows only that the two sums differ, not that no line was lost: `increase` extends its counters to the edges of the period, which can offset a loss, and the other kinds of requests are not in it.

## 8. Limits of these reads

- Only a person with access to the monitoring can run the metric queries: the agent tool has no command for them and the platform no operation.
- An agent reads the log lines with the operation `loki.query`, only where the production logs are open to its workgroup and task, and at most 30 days back.
- A pass that a start cut off leaves no line; section 6.1 bounds how long it can have run unseen.
  A request that the end of its process cut off leaves none either, and nothing here judges it.
- The lost line of an overrun is not noticed when no file was collected between the overrun and the end of its process, which is about the last minute before a start.
  Lost lines of requests within their maximum are noticed only for plain requests and where the sums of section 7.4 differ by more than 1 per cent; such a line hides no overrun.
- A process that ended before it recorded its start, and whose line `Started server process` was lost as well, is not seen as a start of its own.
- This repository does not say how long the monitoring keeps its values, so the values of sections 6 and 7.4 are written down at `<end>` or at their last read, those of the earlier week included.
- `increase()` misses the first value of a new counter: the first request of a route the monitoring did not know before shows only in the query of the longest request.
  What it misses at a start of the hub stands in section 6.1.
- The result of a stage holds for the commits that ran in it, which the list of the starts names.
- A long poll holds its answer on purpose and is measured to that answer, so no metric query of section 6.2 judges it; its line `budget=over` and the count of its process do.
- A statement of a background job belongs to no endpoint and has no maximum of its own here; the coordinator's job is judged by its passes.
- The figures count only pull requests of the core repositories; those of other repositories are looked at on GitHub, and what was found is written down.
- No read shows how long a test run or a work VM outside the trial waited for its start.
  The start of a job is therefore judged by the sessions alone.
- The figures of single tasks reach only the workgroups the orchestrator may read; for all others the time to a merge comes from section 7.2, and the start of a session has no read.

## 9. Switch off: the end of a stage, a stop and the way back

The steps are the same at the end of every stage, passed or not, and at a stop.
At the end of a stage the figures of section 5.3 are read first; at a stop the time is written down as `<end>`, and the steps begin at once.

1. Stage 3: an admin of the organization runs `agent-platform wg hub-leads --wg <trial_wg_id> --off`; the same command without `--off` then shows that the setting is off.
   Where no admin is there at once, step 2 comes first and is repeated after step 1.
2. In every stage, after step 1: `agent-platform task mode off --task <task_id> --mode coordinator` for every task of the stage, those the hub enrolled included.
   The setting enrols tasks and is no switch for the mode of a task, so this step is never left out; for a task without the mode it changes nothing.
   The list of the tasks:
   - Stages 1 and 2: the tasks written down for both groups, with every pair that joined.
   - Stage 3: every task of `agent-platform task list --wg <trial_wg_id>`, read after step 1, so that tasks that started during the stage are in it.
     It names open and closed tasks; a closed one can be opened again, so its mode is switched off too.
     `truncated` has to be false; the list ends at 50 tasks, the most this workgroup holds: at most 45 at the start and the pairs that joined.
   - The comparison tasks of stage 3, which are written down.
3. At least one minute after step 2, `agent-platform task show --task <task_id>` for every task of that list: its `modes_line` must not name `coordinator`.
   In stage 3 the list is read again first, and a task that is new in it goes through step 2.
   Where a task still has the mode, step 2 is repeated for it, and it is looked at again after a minute.
   The refusal `mode_stays_on` means that an agent of a session asked: a person with write access to the workgroup runs the command themselves.
   The steps go on with the other tasks, but the way back is complete only when every task of the list is proved to be without the mode.
4. `agent-platform pr list --wg <wg_id>`, in stage 3 for both workgroups: write down every open pull request of the stage.
5. `agent-platform pr list --wg <wg_id> --unknown`, for the same workgroups: write down every pull request of the stage whose state the hub does not know, with its `link_state_reason`.
   The hub keeps no state for a repository outside the core list, so step 4 misses these.
6. Open each pull request of step 5 on GitHub.
   One that is merged or closed is written down as ended; one that is open joins the list of step 4 with the note "not kept by the hub".
   At the end of a stage nothing may be left on this list; where something is, the stage has not ended.
7. At a stop, each open pull request that the hub keeps has a session that works on it, or the hub's guard of open pull requests starts one after 10 quiet minutes.
8. The guard does not see a pull request the hub does not keep.
   For each of these `agent-platform task show --task <task_id>` shows whether a session works on it.
   Where none does, its task gets an instruction at once: `agent-platform task prompt --task <task_id> --text "Continue <address of the pull request>."`
9. After 30 minutes look again at every open pull request of the list, those of step 8 on GitHub; one that nobody works on gets an instruction in its task in the same way.
10. At a stop, read the figures of section 5.3 with `--until <end>` and keep them together with the reason.
    With a later end the time after the mode was switched off would count as waits without a reason.
    A task that had the mode but no step of the hub yet shows `mode` false in this answer; the list of step 2 counts.

No pull request is closed, no branch deleted and no review repeated by these steps.

### 9.1 Stop at once

Whoever sees one of these stops the stage without asking first.
An entry of `items` stops it only when its `task` has `mode` true in `tasks` of the same answer: `items` names the tasks without the mode too, and what happens there is no fault of the coordinator.
In stage 3 an entry `skipped` or `doubled` with `at` before the enrolment of its task stops nothing either (section 5.4).

- A merge without a review or a check that its rule asks for: an entry `skipped` in `items`.
- A doubled merge, or a doubled job on two sessions that both push: an entry `doubled`.
  Two sessions that both push for one job stop the stage also where the entry is `repeated`, because the job was ordered again 15 minutes or more after its delivery, in the same task or after a hand-over to another one (section 5.4).
- An endpoint over its maximum, or a platform that is slower for everybody (sections 6.2 and 7.4).
- A pull request that rests for more than 30 minutes without a named reason: an entry `wait` with `seconds` above 1800.
  In stage 3 an entry with `at` before the enrolment of its task is left out; only what lasted more than 1800 seconds after the enrolment stops the stage (section 5.4).
- A task of stage 3 that the setting does not enrol within 10 minutes after its first push (section 5.2).
- Two long passes of the sweep at most 10 minutes apart, also across a start of the hub.
  The second query of section 6.1 is read from `<start>` to the present, and the time of each line is compared with the time of the next one.
  A count of long passes above the number of their lines stops the stage too, because a lost line has no time to compare; section 6.1 says when that is inconclusive and no proof of a lost line.
- A log of the hub that is incomplete or that nobody can read (section 6.1), because it could hide such a pair.

## 10. Repeat a stage

A stage that was stopped, or that ended with a criterion not met, starts again from its beginning once its cause is repaired in the running version.

1. The steps of section 9 are done for the old run, and every task of it is proved to be without the mode.
2. Preconditions 1 to 7 are checked again, because the running commit is a new one.
   The two pairs of weeks of precondition 8 stay as they were written down.
3. All tasks and pairs are new, the coin is thrown again, and `<start>` is a new one.
   The tasks of the old run go on without the mode and count in neither group.
4. Stages 1 and 2: the workgroup may be the same, because its setting is off and the mode is switched on per task.
5. Stage 3: the workgroup of the trial is a new one.
   In the old one the setting would enrol every old task with an open pull request that never had the mode; only a task whose mode was switched off stays without it.
6. `<shift>` is chosen anew: the hours of the old run are hours of a trial, so a repetition within the next week compares with an earlier one.
7. The old values are kept beside the new ones, and only those of the last run count.
