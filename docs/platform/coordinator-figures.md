# Figures of the pull request process of named tasks

One read-only command shows how the pull requests of named tasks went, with the working mode `coordinator` ([ADR-1417](adr/1417-coordinator-mode-the-pull-request-process-on-the-hub.md)) or without it.
Everybody who may read the workgroup sees the figures, nobody else.
[coordinator-investigation.md](coordinator-investigation.md) describes the steps, jobs and waits they count.

```text
agent-platform wg coordinator-figures --wg <wg_id> --task <task_id> --task <task_id> --since <start> --until <end> --compare
```

- `--task` is given once per task, 1 to 50 tasks of the workgroup.
- `--since` and `--until` are ISO-8601 times with a time zone, at most 62 days apart; `--until` is the present without it.
- `--compare` puts the tasks with the mode beside those without it, in the same period.
- `--json` is accepted; the answer is always one JSON object.
- The command waits at most two minutes for the figures; an answer with `state` `computing` is asked for again with its own `until`.

## How it is computed

- `POST /v1/workgroups/{wg}/coordinator-figures` stores the question in `hub.coordinator_figures` or shows its newest answer with the time it was computed.
- The job `coordinator.figures` computes the answer, one task and one pull request per transaction, every read by an index and with a bound.
- An answer is shown again for five minutes; after that the same question is computed anew.
- The computing itself is `agent_hub.coordinator.figures.compute`, a pure function over stored rows, which a trial in a test VM uses as well.
- Only pull requests of the repositories the hub keeps count.

## Which pull requests and tasks count

- A pull request counts when a task created it or its title names the task, and when it was created in the period.
  `outside` of a task says how many of its pull requests are older; nothing counts them.
- What happened after the end of the period does not count.
- In a group a pull request of several tasks counts once.
- A task has the mode when the mode is on now or the audit holds a row of the coordinator for it in the period.
- `cut` names the reads of a task that reached their bound; a pull request such a read belongs to is left out of its figures.

## The figures

Every figure has `count`, `median`, `p90` (the nearest rank), `max`, `not_measured` and `left_out`; durations are seconds.
A figure nothing can be computed for has `count` null and a code in `not_measured`, never 0.

- `review_start`: from publishing to the start of the session that gave the first Review 1.
  Published is the arrival of the head this review names, which exists with and without the mode.
  A review by a comment names no session: it is left out.
- `merge`: from publishing to the merge.
- `fix_merge`: from the last fix to the merge.
  A head is no fix when the hub's comparison proved that its own change is the reviewed one or differs only in lists.
- `waits`: the times longer than 10 minutes between two events of a pull request, from publishing to its end.
  Events are heads, reviews and their starts, checks, starts of checks and the rows of the coordinator.
  With the mode a wait counts only while the coordinator names neither a job nor a reason; the reasons `silent`, `review_late` and `light_late` name none.
  Without the mode every such time counts, because nothing names a reason.
- `doubled`: more than one job, review, review session, start of checks or merge for the same head and kind.
  A job the coordinator orders a second time on purpose, after its limit, counts as well.
- `skipped`: merges of a head without a clean Review 1, a clean Review 2 or finished green checks; a review carried over to the head counts as its own.
  A release has rules of its own and is left out.
- `lost`: jobs no row of their pull request followed within 2 hours while it stayed open at that head.
  A row that only says that nobody took the job, that a session was started for it or that a start is late follows nothing.
- `jobs_at_once`: `count` is the number of jobs, `max` how many ran at the same time; a job runs until the next step or job of its pull request.
- `jobs_told_again`: jobs that became overdue without a delivery; the audit names each once, so it is the least number.
- `sessions_replaced`: main sessions created in the period after the first one of their task.
- `prompts`: `count` is the number of turns the main sessions began, and of jobs handed into a running turn; `median`, `p90` and `max` are per pull request, over the tasks.
- `github_waits`: waits of the tasks' sessions for the budget of GitHub; `max` is the longest.

`items` names each wait, doubled, skipped and lost step with its task, pull request and time, at most 200; `items_left_out` counts the rest.

## The load of the hub

`hub` holds figures of the whole hub in the period, not of the tasks.

- `github_waits`: the waits for the budget of GitHub by the hours that touch the period.
- `sweep_passes`: the duration of the passes of `coordinator.sweep`, `not_stored`: no table keeps it, only the metric `agent_hub_coordinator_pass_seconds` ([08-monitoring.md](spec/08-monitoring.md)).
- `requests_over_maximum`: the requests over the maximum of their endpoint, `not_stored`: the hub's process counts them only in memory.

## Codes of `not_measured`

- `no_pull`: no pull request was created in the period.
- `no_review`: no pull request has a Review 1.
- `no_merge`: no pull request was merged in the period.
- `no_mode`: no task has the mode, and only its rows tell the figure.
- `cut`: the reads of every pull request reached their bound.
- `not_stored`: the hub does not keep the value.
