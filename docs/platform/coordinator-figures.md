# Figures of the pull request process of named tasks

One read-only command shows how the pull requests of named tasks went, with the working mode `coordinator` ([ADR-1417](adr/1417-coordinator-mode-the-pull-request-process-on-the-hub.md)) or without it.
Everybody who may read the workgroup sees the figures of its tasks, nobody else; one figure of the whole hub is a platform admin's ("The load of the hub").
[coordinator-investigation.md](coordinator-investigation.md) describes the steps, jobs and waits they count.

```text
agent-platform wg coordinator-figures --wg <wg_id> --task <task_id> --task <task_id> --since <start> --until <end> --compare
```

- `--task` is given once per task, 1 to 50 tasks of the workgroup.
- `--since` and `--until` are ISO-8601 times with a time zone, at most 62 days apart; `--until` is the present without it.
- `--compare` puts the tasks with the mode beside those without it, in the same period.
- `--json` is accepted; the answer is always one JSON object.
- The command waits at most two minutes for the figures; an answer with `state` `computing` is asked for again with its own `until`.
  It asks every two seconds for the answer to its own question; why that is no event of the platform stands in the ADR's addendum "The figures of named tasks".

## How it is computed

- `POST /v1/workgroups/{wg}/coordinator-figures` stores the question in `hub.coordinator_figures` or shows its newest answer with the time it was computed.
- The job `coordinator.figures` computes the answer, one task and one pull request per transaction, every read by an index and with a bound.
- An answer is shown again for five minutes; after that the same question is computed anew.
- At most 10 questions of a workgroup wait at a time, and it stores one at a time: a request that comes while another one is being stored gets `429 rate_limited` at once and comes again, which the command does by itself.
- The computing itself is `agent_hub.coordinator.figures.compute`, a pure function over stored rows, which a trial in a test VM uses as well.
- Only pull requests of the repositories the hub keeps count.

## Which pull requests and tasks count

- A pull request counts when a task created it or its title names the task, and when it was created in the period.
  `outside` of a task says how many of its pull requests are older; nothing counts them.
- What happened at the end of the period or after it does not count: the period includes its start and not its end.
- In a group a pull request of several tasks counts once.
  When several of the named tasks with the mode share it, its figures come from the rows of the coordinator in all of them, for each of these tasks as in the groups, so a group never looks better than its tasks.
  A job is `lost` or came again on purpose by the rows of its own task alone; the same job for one head from two tasks is `doubled`, and `items` names the task whose job it was.
  A hand-over is the one exception: the hub leads an open pull request in one task at a time, so a task whose every row about it came after the last one of another task took it over from that one.
  The rows `start` and `closed` do not count for this, because a task writes them without leading the pull request: a task that stays open after the hand-over goes on with `start`.
  The same job ordered once more by the new task is then `repeated` when no session had got it, when its delivery was at least 15 minutes ago, or when it has another cause; before that it is `doubled`, as within one task.
  It is `doubled` as well when the newest review of that run and head until then was clean and counts; a clean one that a later one with defects superseded does not.
  That the hub started a session for the new task does not make it `repeated`, because another session had the job before.
  The first row of the new task follows a job the other task left behind.
  What the new task doubles or loses itself counts as everywhere, and rows of two tasks by turns are no hand-over.
  Only a question that names both tasks shows a hand-over; without the new task a job left behind stays `lost`, unless the other task wrote a further step within the 2 hours.
- A task has the mode when the mode is on now or the audit holds a row of the coordinator for it in the period.
- A row of the coordinator that names neither a pull request nor a head means the one with the highest number at that time, as the driver takes it.
  A delivery without them belongs to a job no session had got yet: to the last one the task ordered without a number, because that job names its head, else to the newest one ordered with its number.
  A job whose pull request is in the step the delivery names goes before every other one, and the end of a pull request ends its job.
  Where no job waits, such a delivery belongs to the last job ordered without a number.
  Where jobs of several pull requests wait in the same step, nothing in the row tells them apart, so it still counts for the one ordered without a number.
  Any other such row of a task that handed the pull request with its highest number over still counts for that one, because nothing in the row tells them apart.
- Two repositories may each have a pull request of the same number in one task: a row of the coordinator then belongs to the one that had the head the row names.
  A head none of the pull requests in the period had is of the one that is older than the period, if there is one.
  A row that still may mean several, such as one without a head or with a head that several of them had, also one older than the period, belongs to none: `waits`, `doubled`, `repeated`, `lost` and `jobs_at_once` are `not_stored`, `left_out` says how many pull requests that concerns, and `items` names none of these findings for them.
- `cut` names the reads of a task that reached their bound.
  Every figure such a read may make too small is not measured (`cut`), also in each group with that task: one cut pull request does it for all figures of the pull requests.
  `items` still names what was found in the pull requests that were read whole.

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
  Without a Review 1 a pull request has no publishing: its waits begin at its creation.
  Events are heads, reviews and their starts, checks, starts of checks and the rows of the coordinator.
  A check is an event also where it decides nothing of the merge, and so is its run from before the merge that a later one replaced.
  With the mode a wait counts only while the coordinator names neither a job nor a reason; the reasons `silent`, `review_late`, `light_late` and `step_failed` name none.
  `step_failed` says that the hub's own decision failed three times in a row; the class of the error stands in `error` of its audit row `task.mode_driver`.
  No row says when such a failure ended, so such times count until the next row of the coordinator that names a job or a reason.
  Without the mode every such time counts, because nothing names a reason.
  When the mode ends, whoever ends it, a row of each of its pull requests ends their job and reason, so a standstill afterwards counts too.
- `doubled`: more than one job, review, review session, start of checks or merge for the same head and kind, without a purpose the hub knows.
- `repeated`: the same done again on purpose, which is no error:
  - a job whose delivery was at least 15 minutes ago, or whose session ended so that the hub started another one for it, or that nobody had taken when another step replaced it;
  - a job `hand_back` nobody had taken, given once more after its decision failed (`step_failed`);
  - a job of a task that took the pull request over from the one that ordered it before, when no session had got it or its delivery was at least 15 minutes ago;
  - a job `fix_checks` or `write_back` for another cause than the one before;
  - a review of a head whose review of the same run before was not clean or did not count;
  - as many further review sessions of a head as its review jobs came again on purpose;
  - a start of checks the hub recorded as its recovery or as the start after a reopening, or ordered by itself after a reopening; one record explains one start.
  A job ordered again 15 minutes after its delivery counts here also while the review it ordered still runs: read its `items` when a review took that long.
  Rows of the coordinator written before the cause was kept name none, so a second `fix_checks` or `write_back` of such a head can count as `doubled` although it had another cause.
- `skipped`: merges whose head lacked a clean Review 1, a clean Review 2 or its checks when it was merged.
  Only reviews and carry-overs until the merge count, and the head's own review counts before one carried over to it.
  A kept carry-over without a readable time counts as none.
  Checked means: of the check runs and commit statuses begun until the merge at least one succeeded, none was red or unfinished, and each light check of the repository succeeded.
  A skipped run checks nothing, a newer run of the same name replaces an older one, and the hub's own statuses do not count.
  A run or an attempt begun after the merge changes nothing: the newest one known at the merge counts.
  The hub keeps no time a check run of an earlier attempt began: one that ended after the merge, with a newer run after it, may have been running at the merge, so it is unknown how that check stood.
  That holds also where the hub first kept the check only after the merge.
  Where every run before it was red too, the check was red or unfinished either way; a run of another App proves that only when it ended before the merge, because an App may end its run a second time.
  A run replaces only one of its own workflow: while the hub does not know the workflow of one of two runs of a name, and the verdict depends on it, it is unknown how that check stood.
  The same holds while each light workflow without a green run may be the one of a green run whose workflow the hub does not know; each such run stands for one workflow alone.
  Only a run of its workflow passes a light check, never a job of another workflow or a commit status that carries its name.
  The workflow is known by its file, because two workflows can have one name: where the hub knows only jobs of a workflow with that name and no run of the file, it is unknown whether the light check passed.
  A check run never replaces a commit status of the same name, and a commit status never replaces a check run.
  What a workflow, an App or a check is called never makes it another of these: a workflow named like the aggregate or like a light workflow passes for neither.
  A run GitHub links only to other pull requests is none of this one, neither as a light check nor as the run that judges the rows of the heavy runs.
  The checks the platform's CI controller reports, `agent/ci`, `agent/<check>` and, in every repository, `agent/migrations`, are judged by the same functions that judge a head now, over the entries as they stood at the merge.
  Where the entries the hub still has leave more than one answer to how one of them stood, each is judged: what all of them say counts, and where they differ it is unknown.
  Where the platform runs the light checks itself, only their aggregate `agent/ci` counts as a light check, and only from the CI controller.
  A commit status `agent/ci` of another account neither passes nor fails the head; a check run `agent/ci` of another App never passes for the aggregate, but is a check of the head like any other, so a red one fails it.
  The App of a check run is read by its ID and its name; where the two contradict each other, the run is no aggregate and stands as a check of its own.
  An account name no account of GitHub can have names nobody, so whose such a status is stays unknown.
  That a green aggregate was of the definition of the base stands only in the hub's facts of the head, so without facts that stood at the merge and say so it is not proven; a red or missing one needs no such proof.
  Of two entries of one check run the later one counts, and a commit status of the hub and of the mirror is the same one where time and state are equal, because their IDs may differ.
  Of the same second, a status of each may be the newer one, so both orders are judged.
  A run the hub knew as unfinished before the merge was unfinished at it.
  So was a run that had ended and was opened again under its ID before the merge; while nothing says when it was opened again, both ways are judged.
  Only a start after the end, or the time the hub itself gives such a run, proves that it was opened again.
  A later time of an unfinished run alone may be that of its check suite, whichever of the two the hub read last, so both ways are judged then too.
  One the hub learned of later, that began before the merge and ended after it, may not have been there yet, because the controller may create a run later than the start it names.
  When a run was read or its check suite last changed is no start of it: one without a known start may have begun at any time.
  A run of the controller that a clearly newer green status of its own left behind is no check of the head, as in the live decision.
  A commit status of a heavy check, and a check run of it by the controller, is no check of the head either: the facts of the merge name the heavy checks of the base, and without them a red one leaves the merge not judged.
  Where the setting of the repository asked for the verdict of a run on the rows of the heavy runs, the commit status `heavy test rows` decides nothing: the verdict in the facts of the merge does, and without one there it is unknown.
  A green one passes; a red one, or one that says that a run is still open, held the merge and is a failed check.
  Each counts only when it covers the newest run: after a later such status or a later run of the workflow that judges the rows, until the merge, it is unknown as well.
  A branch `develop`, `staging` or `main` of the repository itself owes no such verdict, so there the status decides; a head of a fork always owes it.
  The facts count as those of the merge by when they were replaced; the very first facts of a pull request leave no such time, so they count when their build began before the merge.
  A review the visual baseline carry kept for the merged head counts when the facts at the merge name it; a later visual review with another result changes nothing.
  Where the hub holds no such facts and an approved visual review may have carried a missing review, the merge is not judged.
  Where the hub keeps no longer how a check stood then, the merge is not judged: `skipped` and `permitted` are `not_stored` and `left_out` says how many merges that are.
  What is unknown hides nothing that is known: a merge with a red, unfinished or missing check counts as skipped when it failed however the unknown check stood.
  One merge that is not judged leaves the two counts of its group `not_stored`; `items` still names every merge known to be skipped or permitted.
  A merge that lacked a review without a rule's permission counts as skipped whatever its checks were.
  A clean Review 2 of another model than the hub counts lacks too, when the hub's own record at the merge showed no clean Review 2 of the head.
  Such a review hides an earlier clean one and a review carried over to the head, as in the hub's own count; only a Review 2 the visual baseline carry kept still counts beside it, and never beside one with defects.
  Without that record, or without a known model, the rule of that time is not known and the review counts; the model of a Review 1 is not judged.
  A release has rules of its own and is left out.
- `permitted`: merges that lacked only what a rule allows, which is no error:
  - Review 2, where the setting of the repository, or an admin's release of the pull request or of its task, let it follow the merge at that time; a Review 2 with defects before the merge is never permitted;
  - both reviews, where a measuring run wrote exactly the merged commit; a review of it with defects is never permitted;
  - both reviews, where the whole change is result rows and the check `heavy test rows` was green; a change that touches any other file needs both, and a review of it with defects is never permitted.
  No rule permits a merge without checks.
  A release taken back before the merge permits nothing, and one taken back after it changes nothing.
  The setting and a release permit a merge only when the repository was listed and coordinated at the merge; one the hub listed first, or again, only after it was not.
  They act only while the hub merges by itself (`hub_self_merge`), and no row keeps the course of that switch: while it is off, a merge they alone would permit is not judged; while it is on, the figures take it as on at the merge as well.
  A release or a link of a task that names no ID of GitHub does not prove which pull request it is of: a merge it alone would permit is not judged.
  In a repository with that rule for result rows, a merge that lacked a review is not judged when the hub holds no facts of exactly the merged head from before the merge.
  The same holds while those facts name result rows alone without a green check `heavy test rows`; where that check was red at the merge, it counts as skipped.
  The hub keeps that setting since 2026-12-27: an earlier merge without a Review 2 counts as skipped.
  A setting for the pull requests of admins alone (`pulls` is `admins`) is judged by today's roles: who became or ceased to be an admin after the merge is judged by the role of now.
- `lost`: jobs nothing followed within 2 hours while their pull request stayed open at that head: neither a delivery nor another step or job.
  A reason the coordinator names follows a job only after its delivery, so a job nobody took is lost whatever the hub names for it.
- `jobs_at_once`: `count` is the number of jobs, `max` how many ran at the same time; a job runs until the next step or job of its pull request in the same task, or until another task took that over.
- `jobs_told_again`: jobs that became overdue without a delivery; the audit names each once, so it is the least number.
- `sessions_replaced`: main sessions created in the period after the first one of their task.
- `prompts`: `count` is the number of turns the main sessions began, and of jobs handed into a running turn; `median`, `p90` and `max` are per pull request, over the tasks.
- `github_waits`: waits of the tasks' sessions for the budget of GitHub; `max` is the longest.
  The hub keeps these waits since its first hour of the budget: a period that begins earlier has `not_stored`, as has the figure of the whole hub below.

`jobs_told_again` and `prompts` count everything of a task in the period, so they include its pull requests created before it (`outside`).

`items` names each skipped, doubled and lost step, then the waits, the longest first, then each repeated step and permitted merge, with its task, pull request and time, at most 200; `items_left_out` counts the rest.

## The load of the hub

`hub` holds figures of the whole hub in the period, not of the tasks.

- `github_waits`: the waits for the budget of GitHub by the hours that touch the period.
  It counts every identity and organization, so only a platform admin (`platform:admin`) sees it, as in every other view of these numbers; everybody else gets `withheld`.
  They are never stored with the figures, which every reader of the workgroup gets and the export of its organization holds: each answer to an admin reads them anew.
- `sweep_passes`: the duration of the passes of `coordinator.sweep`, `not_stored`: no table keeps it, only the metric `agent_hub_coordinator_pass_seconds` ([08-monitoring.md](spec/08-monitoring.md)).
- `requests_over_maximum`: the requests over the maximum of their endpoint, `not_stored`: the hub's process counts them only in memory.

## Codes of `not_measured`

- `no_pull`: no pull request was created in the period.
- `no_review`: no pull request has a Review 1.
- `no_merge`: no pull request was merged in the period.
- `no_mode`: no task has the mode, and only its rows tell the figure.
- `cut`: a read the figure needs reached its bound, so its number could be too small; `left_out` says how many pull requests were cut.
- `not_stored`: the hub does not keep the value, or not for the whole period, or not how it stood at a merge, or not which of several pull requests of one number a row of the coordinator means.
- `withheld`: the reader lacks the right to see it.
