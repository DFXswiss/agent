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
2. `coordinator-investigation.md` of that commit names no gap under "To close before the mode is switched on".
3. The repository's trial of the coordinator in a test VM passed at that commit, at its full size and with every disturbance.
4. The command of section 5 answers `computed` for a finished set of tasks without the mode.
5. The way back works: one small task gets the mode as in stage 1, opens one pull request, loses the mode again by the steps of section 9, and its session leads on.
6. Every metric query of section 6 and every query of section 7.4 returns values for the week before, and the recorded starts can be read.
   The log has lines of passes for the hours of precondition 5, because a pass writes none while no task has the mode.
   The week before or an earlier one is measured (section 6.1); where none is, no stage starts.
   How often the monitoring collects the hub's file is not known from this repository and is checked here, in three hours without a start of the hub:
   the collection interval in seconds is 3600 divided by the largest of the three answers of `count_over_time(agent_hub_textfile_timestamp_seconds[1h])`, so that a missing sample never raises it.
   Where the greatest age of the file stays above 90 seconds although the hub is healthy, the person with access to the monitoring raises that limit to the collection interval plus 60 seconds.
   They write the new limit down before `<start>`; it holds for the stage and for the earlier week, and it is never changed while a stage runs.
7. No other trial and no known disturbance of GitHub or the platform runs.
   Releases of the hub go on during a stage, because a coordinator that survives them is part of what the trial shows; section 6.1 judges each start.
   A release whose migration is expected to keep the hub stopped for longer than section 6.1 allows is made before `<start>` or after `<end>`.
8. The usual change from one week to the next is known.
   The three newest whole weeks that hold no hour of a trial (section 7) and are measured (section 6.1) form two pairs: the newest with the second, the second with the third.
   Where there are not three such weeks, no stage starts; an agent can read the log of at most the last 30 days (section 8).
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

The hub shows its requests, statements and passes twice: in its log and in its metrics.
Both are read, and the worse of the two decides: a good metric never clears a line of the log, and a good log never clears a metric, except for what ended before `<start>` (section 6.2).
The metrics are described in [08-monitoring.md](../spec/08-monitoring.md).
Their queries run in Prometheus or in Grafana's view "Explore", as an instant query with the time `<end>`, while a stage runs with the present.
None of them compares with a limit by itself, because an empty answer would then look the same for a healthy hub and for missing data.

### 6.1 The period is measured

Everything below holds for the period of a stage and in the same way for each earlier period of section 7.4 and of precondition 8, at its own start and end.

**The log lines to read.**

| Text of the line | What it proves |
|---|---|
| `Started server process [` | a process of the hub started; it is written before its jobs begin |
| `Finished server process [` | the process that started last before this line ended in order |
| `coordinator.sweep pass seconds=` | a pass with a task ended; `seconds` is how long it took |
| `hub.request` | the log runs; each request writes one line |
| `hub.request` with `budget=over` | a request took longer than the maximum of its own endpoint |
| `hub.statement` with a method at the start of `owner` | a statement of a request took longer than its maximum |
| `hub.timing failed` | from here to the next start requests or statements may be unmeasured; a process writes it only once |
| `job coordinator.sweep failed` | a pass ended by an error; it writes no `seconds` |

As queries, in the same order; the fourth one counts the requests of each minute, with a step of 60 seconds:

```text
{<hub stream>} |= "Started server process ["
{<hub stream>} |= "Finished server process ["
{<hub stream>} |= "coordinator.sweep pass seconds="
sum(count_over_time({<hub stream>} |= "hub.request " [1m]))
{<hub stream>} |= "hub.request " |= "budget=over"
{<hub stream>} |= "hub.statement owner=" |~ "owner=\"(GET|HEAD|POST|PUT|DELETE|OTHER) "
{<hub stream>} |= "hub.timing failed"
{<hub stream>} |= "job coordinator.sweep failed"
```

- `<hub stream>` are the labels of the hub's stream in the log store.
- All lines are read from the line `Started server process` of the last start before the period on, because that process can have written its one line `hub.timing failed` before the period began.
- One query covers at most 24 hours.
  An answer of `loki.query` that says `truncated` true, and any answer with as many lines as its limit, is asked for again in shorter parts; Grafana cuts the list at its line limit without that word.
- The time of a line is the one the log store or `docker logs --timestamps` gives it.
  A pass, a request and a long poll write their line at their end, a stream at the start of its response, a WebSocket when it is accepted or refused.
- Without a log store the same lines come from the container's log, which holds only a few minutes and ends with each release.
  It is therefore followed from the last start before the first period that is judged, and again after each start; a line that is there twice counts once, and each query is a search for the same text in the file:

  ```sh
  docker logs --timestamps --follow <hub container> 2>&1 | grep --line-buffered -E 'hub\.request |hub\.statement |hub\.timing failed|coordinator\.sweep (pass seconds=|failed)|(Started|Finished) server process' >> coordinator-trial.log
  ```

**The recorded starts.**
The hub also records its starts in its database, which shows a start whose line is missing.
A platform operator reads them over the hub's read-only owner connection, with the times in UTC; the first row is the last recorded start before the period, where there is one:

```sql
SELECT at, commit_sha FROM hub.hub_start WHERE kind = 'start' AND at <= '<end>'
  AND at >= coalesce((SELECT max(at) FROM hub.hub_start WHERE kind = 'start' AND at < '<start>'), '<start>') ORDER BY at;
```

**The log is complete** when all three hold.
The last five minutes before the present are not judged yet, because their lines may still be on the way or a start may be going on; the log up to `<end>` is therefore judged five minutes after it.

1. Every minute since the last start before the period has a line `hub.request`, except in the gap of a start.
2. Every recorded start has a line `Started server process` of its own: before it, and after the recorded start before it.
   A line without a recorded start is a start too: its process ended before it could record it.
3. While at least one task that is not closed has the mode, no pass can have run unseen for more than a minute; a pass without such a task writes no line.
   - From one pass to the next of the same process: the time between their lines, less the `seconds` of the later one, is at most 180 seconds.
     That is two pauses of 60 seconds and one pass between them that failed, or whose line was lost, and took at most 60 seconds.
   - To the first pass of a process, or after the first task got the mode: at most 120 seconds in the same way, counted from the line `Started server process` or from that moment.
   - From the last pass of a process to its end, to `<end>`, or to the moment no such task is left: at most 120 seconds; without a pass it is counted as for the first one.
     The end of a process is the line `Started server process` of the next one, because a pass can go on after `Finished server process`.
     Only where `Finished server process` comes at most 60 seconds after the last pass line is nothing left to judge: the next pass had not begun.
   - A line `job coordinator.sweep failed` ends a pass as well: each time up to it and from it is then at most 120 seconds, so several failed passes in a row are proved.
   - While the stage runs, a time that no such line has ended yet is judged at the next read.

**The starts.**
Each line `Started server process` is one start of the hub, written down with its time and its commit.

- The commit is the one of its recorded start; without one it is that of the release the start belongs to.
- Each start is compared with the releases of the hub to production, as the operator who made them recorded them.
  A release that turned red and took its way back can explain two starts.
- Where no line `Finished server process` stands between a start and the one before it, the process before was killed or crashed.
- A start without a release or another named cause is a finding: it is explained before the stage counts, and until then the stage has not passed.
  For an earlier period it means that the next earlier week is taken.

**The gap of each start.**
The hub writes its metrics into a file every minute, and `agent_hub_textfile_timestamp_seconds` is the time of that file.
At least four minutes after `<at>`, the time of the start in seconds since 1970, as an instant query with the time `<at>` plus four minutes:

```text
min_over_time((max(agent_hub_textfile_timestamp_seconds) > <at>)[5m:15s]) - max_over_time((max(agent_hub_textfile_timestamp_seconds) <= <at>)[5m:15s])
```

- The answer is the time in seconds from the last file before the start to the first one after it; all of it counts as missing in the metrics.
  Starts without a file between them share one gap, which counts once; a gap over the edge of the period counts whole.
- Each gap is at most 180 seconds.
  At a stop the last file is up to 60 seconds old, the hub takes up to about 10 seconds to end, and the new one writes its first file 30 to 40 seconds after its jobs began.
  That is just under two minutes, and the third one is left for the change of the version, a short migration and the start itself.
- All gaps together are at most 1 per cent of the seconds in `<range>`, judged at `<end>`.
  This is an assumption: in this time the log is the only witness, so it has to stay short.
  In a stage of one day it leaves room for four gaps of full length; a stage with one such gap has to last at least five hours.

**The samples of the metrics.**

```text
count_over_time(max(agent_hub_textfile_timestamp_seconds)[<range>:15s])
max_over_time((time() - max(agent_hub_textfile_timestamp_seconds))[<range>:15s])
```

- The first value is at least four times the number of minutes in `<range>`, less one.
  Fewer are allowed only where the missing samples lie in the gap of a start, as the graph of `max(agent_hub_textfile_timestamp_seconds)` shows; at most 12 per gap.
- The second one, the greatest age of the file in seconds, is at most 90, or the limit written down in precondition 6.
  Where it is higher, the graph of `time() - max(agent_hub_textfile_timestamp_seconds)`, in parts of at most one day with a step of 15 seconds, shows when: each time above the limit has to lie in the gap of a start.

**The counts of each process.**
The hub counts from 0 in each process, so the counts are judged for each process by itself and never added up over a start.
Each query runs at `<end>`, and once more with the time of each line `Started server process` after `<start>`, where it gives the last counts of the process before:

```text
sort_desc(max by (method, route, kind) (agent_hub_requests_over_budget_total))
sort_desc(sum by (owner) (max by (owner, statement) (agent_hub_statements_over_budget_total{owner=~"(GET|HEAD|POST|PUT|DELETE|OTHER) .+"})))
max(agent_hub_coordinator_pass_seconds_count{job="coordinator.sweep"} or agent_hub_coordinator_pass_seconds_count{exported_job="coordinator.sweep"}) - max(agent_hub_coordinator_pass_seconds_bucket{job="coordinator.sweep", le=~"60([.]0)?"} or agent_hub_coordinator_pass_seconds_bucket{exported_job="coordinator.sweep", le=~"60([.]0)?"})
max(agent_hub_timing_failures_total)
```

The third one names the label twice, because a collector can store the metric's own label `job` as `exported_job`.

- The first three are the requests over the maximum of their endpoint, the statements over theirs, and the passes over 60 seconds.
  Each number is compared with the number of such lines, read at least five minutes later, that the log holds since the start of the same process, also those before `<start>`: per endpoint and `kind`, per `owner`, and with `seconds` of 60 or more.
  A higher number means that the line of an overrun is lost: the criterion of section 6.2 or 6.3 is not met.
- The fourth one is 0 in every process.
- A process that wrote no file of its own, for example because its start shares a gap with the next one, answers with the counts of the one before; they are judged for that one alone.

**A period is not measured** when one of these holds:

- The log is not complete, or nobody can read it or the recorded starts.
- It has a line `hub.timing failed`, in the period or between the last start before it and its beginning, or a count of these failures above 0.
- A gap or the samples are outside their limits.
- The requests in the log and in the metrics differ by more than 1 per cent (section 7.4).
- A metric query of section 6 or a query of section 7.4 has an empty answer.

For a stage the criteria of sections 6.2, 6.3 and 7.4 are then not met.
An earlier week is then not used: the next earlier one that is measured and holds no hour of a trial takes its place.
A query for log lines that finds none proves that there was none only in a complete log.

### 6.2 No endpoint over its maximum

The log and the metrics decide, each alone.
The longest request of each endpoint and the longest run of each statement, as a share of the maximum that held at that moment:

```text
sort_desc(max_over_time((max by (method, route, kind) (agent_hub_request_duration_seconds_max) / max by (method, route, kind) (agent_hub_request_limit_seconds))[<range>:15s]))
sort_desc(max_over_time((max by (owner, statement) (agent_hub_statement_duration_seconds_max{owner=~"(GET|HEAD|POST|PUT|DELETE|OTHER) .+"}) / max by (owner, statement) (agent_hub_statement_limit_seconds))[<range>:15s]))
```

- Where the monitoring refuses a long `<range>`, the period is read in parts that leave no time out, and the largest share of all parts counts.
- One share above 1 fails the criterion, with or without a line in the log.
  The first file can still hold what ended up to two minutes before `<start>`; only the line of that very request or statement with such a time clears it.
- One count of section 6.1 above the number of its lines fails it too.
- From `<start>` to `<end>`, one line `hub.request` with `budget=over` fails the criterion, for every endpoint and every `kind`, long polls included.
  The hub compares the exact time with the endpoint's own maximum, so the rounded `ms` and `max_ms` of the line can look equal.
- One line `hub.statement` of a request fails it too.
- The maximum is 500 ms, or the higher `max_ms` of the endpoint in `docs/platform/measurements/response-times.csv` of the running commit, for example 60 seconds for the download of the runner.
  A higher one needs its reason in `max_reason` beside it; the checks of the repository refuse a row without one.
- The same reads for the week before show whether an endpoint was over its maximum already; that explains a failure and does not excuse it.

### 6.3 No pass over its minute

The lines `coordinator.sweep pass seconds=` with a time from `<start>` to `<end>` and the counts of section 6.1 decide, each alone:

- One line with `seconds` of 60 or more fails the criterion; the value is rounded, so `60.000` counts as over.
- A count of passes over 60 seconds above the number of these lines fails it too (section 6.1).
- Without any sweep line, whatever its duration, nothing was measured, and the criterion is not met.
- The comparison group has no such figure, because a pass without a task in the mode writes no line.

## 7. Nobody else slower

Each value of the stage is compared with the same hours of an earlier week, `<shift>` before.

- `<shift>` is a number of whole weeks, for example `7d` or `14d`: the smallest one for which the period from `<start - shift>` to `<end - shift>` holds no hour of a trial and ends before `<start>`.
  A stage longer than 7 days therefore has a `<shift>` of at least 14 days and never overlaps itself.
- Hours of a trial are those from `<start>` of a stage, passed or not, or from the start of the small task of precondition 5, until the last step of section 9 for it.
- For section 7.4 the earlier period has to be measured as well (section 6.1), with its own starts and gaps; where the week of `<shift>` is not, the next earlier one that meets both conditions is taken for that section.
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

The log and the metrics each give, for each method and route, the time of all requests with `kind=plain` and their number.
The log, whose sums no start of the hub resets:

```text
sum by (method, route) (sum_over_time({<hub stream>} |= "hub.request " |= "kind=plain" | regexp "method=(?P<method>[^ ]+) route=(?P<route>[^ ]+) kind=plain status=[0-9]+ ms=(?P<ms>[0-9.]+) " | unwrap ms [1h]))
sum by (method, route) (count_over_time({<hub stream>} |= "hub.request " |= "kind=plain" | regexp "method=(?P<method>[^ ]+) route=(?P<route>[^ ]+) kind=plain " [1h]))
```

- Each point holds the hour before it, so the queries run with a step of 3600 seconds and the first point one hour after the beginning of the period.
  The rest of the period, shorter than an hour, is read at its end with its own length in place of `1h`; the points of a period are added up.
- Where the store refuses the number of series, the queries are asked per group of routes, with a further filter such as `|= "route=/v1/orgs"`.
- Without a log store the same two sums are formed from the lines of the file (section 6.1).

The metrics, in seconds, at `<start>` and at every time the counts of section 6.1 are read:

```text
max(agent_hub_textfile_timestamp_seconds)
max by (method, route) (agent_hub_request_duration_seconds_sum{kind="plain"})
max by (method, route) (agent_hub_request_duration_seconds_count{kind="plain"})
```

- Each process that wrote a file is taken by itself: its last values, less those at `<start>` for the process that wrote the file read there; a route without a value at `<start>` counts from 0.
  The results of all processes are then added up.
- Lost lines show in the comparison of the two sources: for each process the lines are counted for the time the metrics cover, from its start line, or from the time of the file at `<start>`, to the time of its last file.
  The differences of all processes are added up without their sign, for the number and for the time.
  Where one of the two is more than 1 per cent of the metrics' value, for all requests together or for a route that is compared, the period is not measured.
- The mean of a period is its time over its number of requests, and the value is the mean of the stage over the mean of the earlier week.
  It is formed once from the log and once from the metrics, and the higher one decides.
- All requests together: the sums of all routes are added up first; a value above 1.10 fails.
- A route is compared when it has at least 100 requests in each of the two periods, by the larger number of the two sources; the others are listed as not compared, and section 6.2 still judges them.
- A route above 1.10 fails.
  The only excuse is that its value was at least as high in both pairs of weeks of precondition 8, with at least 100 requests in each week of both pairs: then this change is usual for it.
  For the excuse the lower value and the smaller number of the two sources count.

## 8. Limits of these reads

- Only a person with access to the monitoring can run the metric queries: the agent tool has no command for them and the platform no operation.
- An agent reads the log lines with the operation `loki.query`, only where the production logs are open to its workgroup and task, and at most 30 days back.
- A pass or a request that the end of its process cut off leaves no line; section 6.1 bounds how long such a pass can have run, and nothing here judges such a request.
- A process that ended before it recorded its start, and whose line `Started server process` was lost as well, is not seen as a start of its own.
- This repository does not say how long the monitoring and the log store keep their values, so those of sections 6 and 7.4 are written down at `<end>`, those of the earlier week included.
- A lost line is missed only when no file was collected between it and the end of its process: at most about a minute before a start, which the limits of the gaps bound (section 6.1).
- The result of a stage holds for the commits that ran in it, which the list of the starts names.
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
- One request or statement over its maximum, or a platform that is slower for everybody (sections 6.2 and 7.4).
- A pull request that rests for more than 30 minutes without a named reason: an entry `wait` with `seconds` above 1800.
  In stage 3 an entry with `at` before the enrolment of its task is left out; only what lasted more than 1800 seconds after the enrolment stops the stage (section 5.4).
- A task of stage 3 that the setting does not enrol within 10 minutes after its first push (section 5.2).
- Two passes of the sweep with `seconds` of 60 or more whose lines are at most 10 minutes apart, also across a start of the hub (section 6.3).
  A count of such passes above the number of their lines stops the stage too, because a lost line has no time to compare.
- A log of the hub that is not complete or that nobody can read (section 6.1), because it could hide one of these.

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
