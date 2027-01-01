# ADR-2431: Routes that place a number of sessions place them after the answer

Status: Proposed (2026-12-24).
It applies [ADR-1191](1191-every-hub-api-call-answers-within-100-ms.md) section 4 ("accept and return") to the routes that placed a number of new sessions inside one request.
It amends [ADR-079](079-no-approval-as-precondition.md) section 4 (the attempts after a stored model credential), [ADR-608](608-every-session-on-a-pull-request-learns-of-its-conflict.md) (the sessions a conflict report starts) and [ADR-075](075-resource-choice.md) section 6 (the re-scheduling after a task's placement change) in when the placement happens, and in two more points.
Of ADR-608 it changes how many tasks one report starts: at most one of the tasks a start is allowed for (five until #2638, two until #3005), the others with the device's next reports; a task a start is refused for takes no place (decision 7).
Of ADR-079 section 4 it changes the rule that every attempt is created in the transaction that stores the credential: that transaction creates at most two (five until #3004), the scheduler's worker creates the others right after the answer, and the job `scheduler.reschedule` creates within 15 s every one the worker did not, from the write's durable mark (decision 8).
Since its amendment of 2026-12-25 (#2763) `POST /v1/tasks` and a follow-up prompt that creates a main session place theirs after the answer as well (decision 9).
Since its amendment of 2026-12-27 (#3392) decision 8 holds for the credentials of both agent programs: a write continues only the tasks its kind serves, and the mark names the written kinds.
Amended by [ADR-2964](2964-a-placement-never-waits-for-the-audit-lock.md): the scheduler's worker is two threads, one for the placements and one for the attempts after a model credential, and a placement on it takes no audit lock.

- [KONZEPT](../KONZEPT.md): [E-87](../KONZEPT.md#e-87), [E-05](../KONZEPT.md#e-05)
- Deviates from DESIGN.md: no
- Summary: A request that would place a number of sessions creates them waiting, or leaves the waiting ones as they are, and the scheduler's worker places every waiting session of the workgroup right after the answer, by the rule of the re-scheduling; until then the task is `scheduling` without a reason.
  A conflict report starts at most one of the tasks a start is allowed for, and a credential write creates at most two attempts itself and leaves the others to the worker, and the job `scheduler.reschedule` creates every one the worker did not.

(Numbered after its pull request, `adr/README.md`.)

## Context

- Every placement is a whole decision of the scheduler (`load.decide` or `load.choose_reaching`: the candidates, the occupancy after the placement lock, the reach of the owner's subscriptions); #2397 measured about 14.7 ms per session placed ([V-PR2431](../hub-call-inventory/M-PR4525.md)).
- Three routes made one such decision per session inside the request, with no bound but the report's items:
  - `PUT /v1/tasks/{task}/placement` re-placed every waiting session of the task's workgroup after its commit (`scheduler.reschedule`).
  - `PUT /v1/me/credentials/{kind}` and `PUT /v1/device/credentials/{owner}/{kind}` with a model credential created and placed the attempt of every task of the owner that failed for want of model access (`sessions.model_retry.after_credential`, `retry.start`).
  - `POST /v1/device/pr-watch` created and placed a new main session for each conflict notice of a task whose session ended (`contexts.watch._wake`, `_start`), up to `ITEMS_MAX` (100).
- #2397 measured them over 100 ms from about four sessions per request on, on `develop` as well.
  20 waiting sessions per `PUT /v1/tasks/{task}/placement` took about 270 to 290 ms, 20 failed tasks per credential write about 250 ms, 100 items per report about 1.4 s.
  The inventory records them in [V17](../hub-call-inventory/V17.md), [V48](../hub-call-inventory/M-PR4525.md) and [V-PR2431](../hub-call-inventory/M-PR4525.md).
- The hub already has the parts of the repair: a waiting session (`requested` without a device) is what the platform's automatic attempt of HOT-51 creates and leaves to the scheduler (`sessions.recovery.start`, [ADR-371](371-stuck-tasks-the-platform-repairs-itself.md)).
  The scheduler's worker (`agent_hub.scheduler.signals`, one background thread) re-places the waiting sessions of a workgroup when a signal names it, and the job `scheduler.reschedule` does it every 15 s for every workgroup.

## Decision

1. No request places a number of sessions itself.
   The three routes above create their new sessions waiting with the decision `scheduler.core.AFTER_ANSWER`, or leave the waiting sessions as they are, and record the internal signal `sessions.waiting {wg_id}` of their workgroup once per request (`scheduler.core.after_answer`).
2. After the request's commit the signal goes out with its other effects; its subscriber (`scheduler.signals.on_waiting`) hands the workgroup to `scheduler.signals.on_workgroup`, which queues the re-scheduling of that workgroup on the scheduler's worker, which places the waiting sessions right after the answer.
   `on_workgroup` is the queue of rule E-92 ([KONZEPT](../KONZEPT.md#e-92), #2046): one pending entry per workgroup, shared with the presence, capacity and assignment signals, so many requests for one workgroup add no backlog; this decision uses it and adds no second queue.
   `PUT /v1/tasks/{task}/placement` takes this path whether the hub switch `child_anywhere` is on or off; with the switch on rule E-92 asked the same of it, with the switch off it no longer runs the pass inside the request.
   The routes bind the hub context of the worker, as the tasks routes do; when none is bound in a process the job `scheduler.reschedule` places them within 15 s.
3. The worker places them by the rule of every waiting session (`scheduler.reschedule.reschedule`): one short transaction per session under the lock order of the tasks area, the occupancy after the placement lock, the owner's devices, the task's program and model, the task's chosen device and the reach of the owner's subscriptions.
   The transaction is `reschedule._turn`, with the tried locks and the audit-lock rules of rule E-92 for a waiting child.
   Since this decision it also judges the key epochs of an active monitor (`load.with_monitor_keys`) for a main session in `reschedule._one`, before the task's pin (`load.pinned`), as `load.decide` judges a new main session.
   So a session ends up where the request would have placed it, and one that cannot be placed waits with the scheduler's reason, as before.
4. Between the answer and the worker's placement a new session waits without a device and without a reason: its task is `scheduling` with `state_reason` null (`lifecycle.place` stores the empty reason as null), which the situation view shows as `working/queued`; the worker then places it (task `starting`) or gives it the scheduler's reason.
   No new reason or state enters the contract.
5. The request writes what it wrote before: the session and its first transition, the audit row `session.requested` with its reason, the routing of the prompts and the answer's items (`wake: started` of a report).
   The worker writes what the placement wrote before: the device, `placed_at`, the hint `session.start`, the placement log line, the decision of the model access and the `session` and `task` frames.
   The task's history gains one transition, `scheduling` without a reason, before `starting`.
6. The answer of `PUT /v1/tasks/{task}/placement` is the task as the request committed it, read in its transaction; the placement follows as frames.
   The web client keeps the newer of a row and a frame (`staleTask`), and the agent tool reads nothing of the answer's sessions.
7. A report of `POST /v1/device/pr-watch` starts at most `contexts.watch.STARTS_PER_REPORT` (1) task, the first in the order of its items among the tasks a start is allowed for.
   With every placement after the answer, the creation of a start (the session, its first transition, its audit and the routing of its prompts) still runs in the request, so the report's cost grew with its starts up to `ITEMS_MAX` (100).
   The bound was five until #2638, which measured a start at about 40 statements and 9 ms in the request and a report of 100 notices with five starts at 238 to 241 statements and 87.5 to 97.5 ms at the hub, about half of its time in its starts, and with two at 114 to 115 statements and 59.9 to 73.1 ms ([V17](../hub-call-inventory/V17.md)).
   It was two until #3005, which measured the same report with two starts at 119 to 120 statements and 100.7 to 105.2 ms on a slower test VM.
   Before it takes any lock, the report decides for every item with a notice of an open task whose newest main session ended the conditions of a start that need no lock of the task (`contexts.watch._startable`).
   They are: the session is not `stopping`, no person stopped it, this watch, auto-fix or the guard of open pull requests did not start it, the closing of its task did not end it, and a failure is one HOT-51 answers and has not given up on (`_may_restart`).
   They also include the two conditions the report checks before it wakes a task (`_conflict`): no session of the task was told of the reported conflict (a told one is answered `told`), and no other transaction holds the task row against the lock of a writer (`_task_free`).
   The task row is probed with `SKIP LOCKED` in a savepoint that is rolled back, so the probe keeps no lock before the report's own locks.
   It reads them in one statement for every such item, with the facts of HOT-51's own decision (`sessions.recovery.applies_on`) and, for a failure HOT-51 may answer, HOT-51's count of attempts (`sessions.recovery.ATTEMPT_NUMBER_SQL`, the one expression of `recovery.attempt_number`), so a report reads the same few statements whatever its candidates and that read is bounded by the report's items.
   Only a task these conditions admit takes the place; a task they refuse takes none, so refused tasks ahead in the items never keep a later task from its start.
   The report takes the prompt locks of the chosen tasks in the order of their IDs, and decides every condition again under the task's lock (`_wake`); a task whose facts changed in between waits for the next report.
   The notice of a refused task is kept and answered `waits` for the task's next session; the notice of a further admitted task is kept and answered `waits` as well, as for a task whose session ended after the report's locks, and the device names the untold conflict again in its next report, which starts it.
   This follows the bound of the report's hand-overs (`automerge.store.HAND_OVERS_PER_REPORT`, two).
   The notices the report keeps for the items of its batch (tasks it may not start) are kept before its first item in two statements for all of them (`contexts.watch._kept_notices`: one key share of their task rows with `SKIP LOCKED`, one insert of the free ones by the same rule).
   Its live frames read the watch of their links once per workgroup after the last item, so neither grows by a statement per item; an item the batch leaves to `_one` probes and keeps its own.
   Creating the starts on the worker instead would answer `started` before the start's own decision under the task's lock; the start stays in the request, bounded.
8. A credential write locks and continues at most `sessions.model_retry.IN_REQUEST` (2) of the owner's tasks that failed for want of model access, oldest failure first; each attempt is created in the request (its session, first transition, audit and the routing of its prompts), so the write's cost grew with the owner's failed tasks.
   The bound was five until #3004, which measured such a write at about 210 statements and up to 102.6 ms at the hub, against 62 statements with one task ([V48](../hub-call-inventory/M-PR4525.md)); two follows decision 7.
   It reads at most 21 such tasks (`model_retry.RETRY_BATCH` and one more; three until #3648) through the partial index `task_access_failed` of `hub.task` (hub migration `20261227164633_task_access_failed`, both reasons of a missing access; `task_model_access_failed` until #3392, the first one only), so neither the owner's other tasks nor the number of its failed ones add to the request.
   When a further task its kind serves waits, or more tasks wait than it read, the write marks itself in its own transaction, under the owner's advisory lock: a row of `hub.model_retry_due` per owner (hub migration `20261224160512_model_retry_due`) with the write's time, open; a write that leaves no task marks an open row of its owner done.
   It records the internal signal `sessions.model_retry {owner_id}`, and the scheduler's worker creates the others right after the answer by the same rules (`model_retry.continue_later`: the marked owner's tasks whose newest main session failed before the marked write, one task per transaction under the owner's lock, then the task's), then places them.
   Amended (#3392): which credential kinds serve a task (`agent_hub.sessions.model_kinds`: the kind of its pin, else what the owner's preference walks) is a column of every such read and never a condition, so each read still stops at its limit; a task another kind serves counts to the limit and gets no attempt.
   The mark names each kind written since it opened with the time of its newest write (`kinds`, hub migration `20261227164632_model_retry_kinds`), and a task is continued only by a kind that serves it, written after its newest main session was created.
   So a write of one agent program's credential neither starts an attempt of a task of the other nor ends what the other's write left.
   A write that read every waiting task and serves none of them leaves no mark (#3648): a hub from before `kinds`, as after a rollback, reads only `written_at` and would try the tasks of the other program as well.
   While tasks of both programs wait beyond the two of the request, such a hub still tries each of them once: the mark has no other form it reads.
   A write that stores nothing, the repeat of the stored bytes, is no login and continues nothing (#3648); a login stored again on purpose is sealed again, a version of its own, and continues the tasks as any other.
   The newest write's kind carries the mark's `written_at`.
   So a `written_at` that is the time of no kind is the write of a hub from before `kinds` and stands for the first program's kinds at that time, also when a later write joins the open mark.
   A mark that is done names no kind.
   The common case, an owner with one or two such tasks, keeps ADR-079's attempt in the transaction that stores the credential; a failure the owner's lock orders after the write still gets its attempt in its own transaction (`model_retry.planned`).
   The worker continues each further task in a transaction of its own; a task whose transaction raises is logged and passed over, so one task never stops the others.
   The worker's queue lives in memory, so the attempts it holds are lost when the hub process ends before it ran (every release) or when its transaction raised; the mark keeps them.
   One pass of the worker for an owner continues at most `model_retry.RETRY_BATCH` (20) tasks, as `CATCH_UP_BATCH` and `sessions.jobs.BATCH`.
   It reads at most 21 of the owner's tasks waiting for model access after the mark's cursor (`model_retry.DUE_SQL`, from the same partial index, the cursor `after_at`, `after_id` a condition of its scan), so neither its read nor its statements grow with the owner's due tasks or with the tasks the rules refuse.
   While more remain, the pass moves the cursor past the last task it read and records `sessions.model_retry {owner_id}` again, so the worker runs the placements and other work queued meanwhile before the owner's next pass; a task whose newest main session was created after the marked write is passed over without a transaction of its own.
   The cursor only moves forward, so a pass of the job and one of the worker that overlap never move it back.
   A task whose attempt raised joins the mark's `raised_ids`, and the walk goes on past it; when no task remains after the cursor, or 20 tasks raised (`model_retry.RAISED_MAX`), the mark waits for its back-off (`due_at`, `model_retry.RETRY_BACKOFF` of 60 s) with its cursor where it is, and a pass that finds the back-off not over reads the mark only.
   After the back-off a pass retries only the tasks of `raised_ids`, read by their keys (`model_retry.RAISED_SQL`); those that raise again wait twice as long (`failures`), and after `model_retry.MAX_RETRIES` (3) such retries they are given up (logged `model_retry_gave_up`) until the owner's next write; then the walk goes on from the cursor.
   So a task whose attempt keeps raising costs at most four attempts per write and never a second walk over the owner's other tasks.
   The worker marks the row done only when no task remains after the cursor, `raised_ids` is empty and no write came during its pass (`writes` as read, under the owner's lock); a write that leaves tasks resets the cursor, `raised_ids`, `failures` and `due_at`, so a pass that read an older `writes` moves nothing.
   The signal's subscriber (`scheduler.signals.on_model_retry`) queues one entry per owner on the same worker queue as the placements.
   The job `scheduler.reschedule` runs it before its other steps (the leftovers of rule E-92, `reschedule.end_leftovers`, then the placements) and logs its failure, so those still run.
   It continues every open mark every 15 s (`model_retry.catch_up`) by the same rules and locks, at most `model_retry.CATCH_UP_BATCH` (20) marks per run from a cursor in the order of the owners, read through the partial index `model_retry_due_open`, so its read does not grow with the history and an owner whose task keeps failing never keeps the others waiting.
   For each mark it runs one pass of the worker's kind from the mark's cursor and, while more remain, queues the owner on the worker, which continues it.
   The mark is never deleted ([KONZEPT E-66](../KONZEPT.md#e-66)); a done row stays until the owner's next such write opens it again.
   Only a credential write that left tasks marks: a key rotation (`POST /v1/me/credentials/rotate`), a device's renewal of a stored login, an org-owned subscription moving to a user and the re-seal of an org's key move the credential's `updated_at` but write no mark, so none of them continues a task that already waits.
   One that lands while a start runs counts for that start like every newer record: when it fails for want of an access that record gives, `model_retry.planned` creates its attempt in the transaction that stores the failure.
   An attempt that failed again for the same reason was created after the marked write and waits for the next write, as before: each stored credential still leads to at most one attempt per task.
   A task whose login its owner removed since the write gets no attempt: each one asks for the stored credential again (`model_retry._arrived`).
   A hosted orchestrator among the tasks beyond the two of the request leaves a mark only for a login that serves it (`model_kinds.pooled`).
9. One rule for every request (amended 2026-12-25, #2763): `POST /v1/tasks` and a follow-up prompt that creates a main session place none either.
   They create their main session waiting with `scheduler.core.AFTER_ANSWER` and record `sessions.waiting {wg_id}` (`scheduler.core.after_answer`), and the scheduler's worker places it right after the answer by decisions 2 to 5; the answer names the session as waiting.
   The reason for the amendment: this decision relied on one placement holding the bound, and the measurements refute that.
   `POST /v1/tasks` took 135.2 ms and 115.0 ms and a follow-up prompt that creates a main session 202.7 ms at the hub (`tests/platform/hub/scheduler/test_placement_routes_timing.py` and `test_free_order_timing.py`).
   The placement was 59 to 68 % of the statements and 62 to 75 % of the time of both routes, with the global audit lock held from `append_events` through the whole placement to the commit (the placement lock was the audit lock until #2805).
   Every single answer must stay under 100 ms ([ADR-1191](1191-every-hub-api-call-answers-within-100-ms.md) section 1), so a placement inside these two requests has no place.
   The worker reads what the request stores: the chosen device (`load.task_pin`, still checked in the request, so its refusal stays the answer), the pinned program (`load.runtime_of`), the person's model (`load.task_model`) and the hold of a canary (`load.held`).
   Without a chosen device it prefers the device of the workgroup's booked Mac (`load.mac_preference`, ADR-1106) for every waiting main session, as `load.decide` does.
   A canary of a release keeps waiting `device_offline` from its request, as before.
   A follow-up within `MOVE_COOLDOWN` after the end of a session a move released keeps its placement on the stored target in the request ([ADR-631](631-a-task-moves-off-a-device-short-of-room.md) section 4, `prompts.moved_to`): only that placement knows the device the audit row `task.moved` names.
   When the hub chose the task's program again for it, the scheduler places it there, in the request as well.
   What the request reported before reaches the person from the worker.
   The reason a task waits (`no_device`, `platform_access_required`, `device_offline`, `capacity_exhausted`, a missing runtime or model) is set on the task with its `task` frame and its attention (`task.attention`), and the decision of the model access with its notices (`models.access.decide_placed`).
   A main session the worker leaves waiting for a device tells the author of every follow-up prompt it received since its creation once per prompt (`prompt.waiting_for_device`, `reschedule._told_waiting`), also when its task waited for that reason already.
   That is the prompt that created it (a follow-up after the end of a session, or the first prompt of a captured task, which has no main session before it) and every later prompt that reached it before the worker decided, whose request found no waiting reason yet.
   The prompt of a new task (`POST /v1/tasks`) notifies nobody, as before (follow-up of #2763 after its Review 2).
   When the hub process ends between the answer and the worker, the waiting session is the durable mark: the job `scheduler.reschedule` places it within 15 s.
   A device's report of one transition keeps placing the one session it creates in its request, unchanged.
   A route whose sessions are counted by its input or by the stored data places none.
   A job keeps its own placements (`autofix.wake`, `openpulls.start_main`, the coordinator's wake), since it answers no request.

## Consequences

- The routes answer within the bound: the request's cost per session is the creation of a waiting session, and the placements run on the worker, each statement in a short transaction of its own and within the bound.
- The figures of the timing tests are in the inventory entries [V-PR2431](../hub-call-inventory/M-PR4525.md), [V48](../hub-call-inventory/M-PR4525.md) and [V17](../hub-call-inventory/V17.md).
- A session waits a little longer before its device knows of it: the time of the worker's queue, usually a few milliseconds after the answer.
  Since decision 9 was amended this holds for the main session of every new task and follow-up; the figures before and after, with the hold of the audit lock and the time until the device knows the session, are in #2763.
- A report that names more than two conflicts of tasks a start is allowed for starts the rest with the device's next reports: a round of the watch every 120 s, or 15 s after a `push` or `pull_request` event of GitHub, so 100 such conflicts are started within 50 rounds instead of one.
- An owner with more than two tasks waiting for model access sees the third and later continued right after the answer, or within 15 s when the hub process ended before its worker ran; no task stays `failed` for a lost queue, as no task did before this decision (HOT-51, [ADR-371](371-stuck-tasks-the-platform-repairs-itself.md)).
- The job `scheduler.reschedule` runs one more read every 15 s, of the open marks through a partial index that holds only them; the figures are in [V48](../hub-call-inventory/M-PR4525.md).
- One new table (`model_retry_due`, one row per owner that ever left tasks) and one partial index of `hub.task` (`task_access_failed`, which took the place of `task_model_access_failed`; that one stays for a rollback); a write of a task's state that changes only its reason now updates the task's indexes.
- The re-scheduling also judges the monitor key epochs for every waiting main session, one more statement per session on the worker.
- A device's batch of transitions that ends several sessions at once (`POST /v1/device/outbox`, `sessions.prompts.carry_over`, `retry.start` after a refusal) still places each successor in its request; it is no route of this decision, since its sessions are bounded by the batch and each one is a transition of its own, and it is named as further work in #2431.
