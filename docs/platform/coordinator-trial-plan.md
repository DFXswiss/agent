# Plan of the coordinator's trial with real tasks

This plan says how the working mode `coordinator` is tried in production, how its result is judged, and how it is stopped.
The way of a pull request and the gaps are in [coordinator-investigation.md](coordinator-investigation.md).
Nothing here switches anything on: a person starts each stage, and the owner decides about any use after the trial.

## Before the first stage

All of these hold, else no stage starts:

- The repairs of the gaps G1 to G10 are released to production.
- The trial in the test VM passed at the released code with its full size and every disturbance.
- The way back was tried once in production with one small task: mode on, one pull request open, mode off, the session leads on.
- The orchestrator can read the figures of a finished set of tasks without the mode.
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

## Commands

The mode of one task, stages 1 and 2:

```sh
agent-platform task mode on --task <task_id> --mode coordinator
agent-platform task show <task_id>
```

The setting of the workgroup made for stage 3, only by an admin of the organization:

```sh
agent-platform wg hub-leads --wg <trial_wg_id> --on
agent-platform wg hub-leads --wg <trial_wg_id>
```

The figures of both groups, at least every hour while a stage runs, and at its end:

```sh
agent-platform wg coordinator-figures <wg_id> --task <task_id> --task <task_id> --since <start> --until <end> --compare --json
```

## Stop at once

Whoever sees one of these stops the stage without asking first:

- A merge without a review or a check that its rule asks for.
- A doubled merge, or a doubled job on two sessions that both push.
- An endpoint over its maximum, or a platform that is slower for everybody.
- A pull request that rests for more than 30 minutes without a named reason.
- A pass of the sweep that takes longer than 60 seconds twice in a row.

The steps, in this order:

1. Stage 3: `agent-platform wg hub-leads --wg <trial_wg_id> --off`.
2. Stages 1 and 2: `agent-platform task mode off --task <task_id> --mode coordinator` for every task of the stage.
3. `agent-platform task show <task_id>` for every task: the line of its modes no longer names `coordinator`.
4. `agent-platform pr list --wg <wg_id>`: write down every open pull request of the stage.
5. Each of them has a session that works on it, or the guard of open pull requests starts one after 10 quiet minutes.
6. After 30 minutes look again; a pull request that nobody works on gets an instruction in its task.
7. Read the figures once more and keep them, together with the reason of the stop.

No pull request is closed, no branch deleted and no review repeated by a stop.
A stage that was stopped starts again from its beginning after the repair, with new tasks.

## The result

The answer after stage 3 is yes only when every criterion held in every stage; a stage that was stopped and repeated counts with its last run.
A criterion that could not be measured counts as not met.
