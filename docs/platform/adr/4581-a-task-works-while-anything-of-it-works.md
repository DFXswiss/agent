# ADR-4581: A task works while anything of it works, and a stop by the model provider has its own reason

Status: Proposed (2026-12-30).
Amends [ADR-076](076-situation-view-and-attention-categories.md) (rule 5 for a task that works for a subagent on its way or an operation of a resting session, rule 6 with the reason `blocked/model_refused`).
Amended by [ADR-4685](4685-the-end-or-the-loss-of-a-step-wakes-its-task-once.md) (2026-12-31): the hub writes the wake after an operation, also for one of an ended session, and ends an operation that stays `executing` for too long.
Amended by [ADR-4759](4759-a-wait-has-a-state-of-its-own.md) (2027-01-01): a task that waits for nothing but the continuation of a refused turn is `pending` with the reason `model_retry`, and `idle` with the class of the stop only once nothing continues it.
Changed 2026-12-31 by rule [E-106](../KONZEPT.md#e-106): a wait is not work, so parts of sections 1 and 2 no longer hold as a rule ([amendment below](#amendment-of-2026-12-31-a-wait-is-not-work-e-106)).

- [KONZEPT](../KONZEPT.md): [§6](../KONZEPT.md#k-6) (the state of a task is transparent), [E-89](../KONZEPT.md#e-89) (the runner version, section 4)
- Deviates from DESIGN.md: no
- Summary: The hub stores a task as `working` as long as a session of it works, a subagent of it starts or resumes, or an operation of a live session of it runs, and as `idle` only when nothing of it works and nothing pending wakes it.
  A turn the model provider refused leaves the task `idle` with the class of the refusal as `state_reason` and the time of the stop as `state_at`, and the attention record names it as `blocked/model_refused` once the platform continues nothing by itself.
  There is no feature switch and no migration, and the Agent API gets two optional fields of `GET /v1/tasks/{task}`, `retry_at` and `main_stop` (section 2).

(Numbered after its pull request, `adr/README.md`.)

## Context

A watcher that read `task.state` could not tell three cases apart on 2026-12-30.

- A main session that ended its turn while its subagent was still on its way: the task showed `idle`, although the platform would wake the main session.
- A main session that ended its turn while a test run, a review or a wait for checks of it ran: the same `idle`.
- A main session whose turn the model provider refused with a rate limit (HTTP 429) and that nothing continued: the same `idle`.

What the code did before this change:

- `agent_hub.sessions.derive.task_state` answered `working` only when a session of the task was `working`, and otherwise followed the newest main session: `idle` once it rested.
- `agent_hub.sessions.taskstate.refresh_task` read that with one `EXISTS` over the sessions of the task, so a subagent that was `working` already kept the task `working`.
- A subagent in a state before `working` (`requested` to `prompt_delivering`) or `resuming` did not, and neither did an operation in `accepted` or `executing`.
- The writers of an operation's state (`outbox/handlers_operation.py`, `operations/register.py`, `operations/jobs.py`) refreshed the attention record only, never the task state.
- The guest classifies the end of a refused turn (`agent_guest.hook_addons.idle`, `stop_error`), and the runner used the class for its own continuation (`agent_runner.model.retry`), but reported the `idle` transition without a reason, so the hub never learned why the turn ended.
- While a continuation of the runner was due, the attention record was `working/model_retry` (state word `paused`, with `wait_until`); once the runner gave up, the record fell back to `done/idle`, the record of a finished turn.

What the platform does after a refusal (unchanged by this decision):

- The runner continues a turn ended by a rate limit, an overload or a server error after 10 seconds, 3 minutes and 10 minutes.
- After a rate limit it then keeps probing for about eight days; after an overload or a server error it gives up after the third attempt, and nothing continues the turn.
- It never continues a turn ended by a billing refusal or another class, and one ended by a refused sign-in only in a subagent (since #4729; before, in no session).
- Apart from the runner, the hub's supervision (ADR-1490) wakes a task whose turn ended so once after 120 seconds, and at most twice under one input of a person, but only while a pull request the task changed lacks a clean review of its head.
- A session that got no model access at its start fails with `model_access_unavailable`; the hub continues its task only when the owner stores an access, never by time.

## Decision

### 1. One derivation of "the task works"

- A task works (`agent_hub.sessions.derive.works_sql`, the expression of this decision, which [ADR-4759](4759-a-wait-has-a-state-of-its-own.md) replaced by `agent_hub.sessions.work`) while a session of it is `working`, while a subagent of it is in a start-up state or `resuming`, or while an operation of it is `accepted` or `executing` and the session that requested it has not ended.
- An operation of an ended session does not count; its end is told to the task's next main session (ADR-4685).
- Neither does anything of a session whose device failed (`session.interrupted_at`, ADR-087): its operations stay `executing` because nothing reports their end, and the task shows the failure (`scheduling` with `device_failed`, record `blocked/device_failed`) as before.
- An operation counts neither while the device of its session is offline or retired, since a resting session there is never interrupted and the device cannot wake it, nor while a live main session of the task is interrupted.
- The hub derives the state at a write of a session or an operation of the task.
  A device that goes away, returns or is retired writes neither, so the subscriber of the signals `device.presence` and `device.retired` derives the tasks with a running operation of a session on that device at once (`agent_hub.sessions.signals.follow_device`); no reader waits for an interval.
  The subscriber reads the tasks of which a session on that device is being woken for the end of a step as well (ADR-4685, `agent_hub.sessions.signals.DEVICE_TASKS`): such a task may have no running operation, its state does not depend on the device, and only its attention record does (`blocked/wake_pending` or `blocked/wake_unknown`).
  A heartbeat that clears an offline time left on the row of a device whose connection lives announces the device again, through the same signal `device.presence` and the same subscriber as a connect (`agent_hub.stream.presence.Heartbeat.returned`, announced in `on_heartbeat` of `agent_hub.stream.service`).
  Only a connect through a hub process of an older release leaves such a time: the sweep that marks a device offline also ends the row of its connection, and a heartbeat of an ended connection returns before it clears anything.
  A heartbeat that clears nothing announces nothing, and neither does one of a device that may no longer be used, which clears nothing.
  That event path was built, taken out and put back, and the two second reviews that pulled in opposite directions are recorded here by what they found.
  The second review of the pull request that added the announcement (verdict `01a2ccf1-2b52-7e43-aa2e-ad076702ac4c`) found a breach of rule [E-106](../KONZEPT.md#e-106): after the announcement the derivation stores a resting task as `working` for nothing but the return of its device, also for an `accepted` operation that only waits for its VM.
  The follow-up therefore took the announcement out, and its second review (verdict `01a2cff3-8590-7ff0-8742-590ed5e7d631`) found a breach of rule [E-105](../KONZEPT.md#e-105): the removal replaced an event by the comparison of 30 seconds, and that comparison cannot find the tasks that are only being woken.
  Decision: the event path stands.
  The announcement is a trigger and stores nothing itself; what the subscriber stores is decided by the one derivation (`agent_hub.sessions.work`, which replaced `works_sql`) and by the one derivation of the attention record, which read the rows and not the signal.
  So the heartbeat stores no state that a connect of the same device would not store as well, and this path adds no second rule for waits.
  When the announcement was put back the derivation still counted an `accepted` or `executing` operation that only waits, the deviation the [amendment below](#amendment-of-2026-12-31-a-wait-is-not-work-e-106) names.
  [ADR-4759](4759-a-wait-has-a-state-of-its-own.md) settled it in that one derivation, for every trigger at once: a connect, a disconnect, a retirement, a step of an operation and this heartbeat.
  The task of a resting session whose `accepted` `test.run` only waits for its VM is stored and pushed as `pending` with the reason `test_vm` when the device returns, and as `working` only once the run runs (`tests/platform/hub/attention/test_task_works_device.py`).
  These are states and frames of the task: the session itself stays `idle` with the meaning `rest` (`agent_hub.sessions.work.parts`).
  Signals of one device that arrive while its work still waits in the queue are one work, and a batch that fails is logged (`sessions.follow_device_failed`) while the batches after it still run.
  Beside that path the job of the operations compares, every 30 seconds, the stored states with the derivation and derives the tasks that differ again (`agent_hub.operations.jobs.settle_lagging`).
  One pass corrects all it found unless its time to try for the audit lock runs out, in short transactions that leave that lock to other writers in between ([ADR-4759](4759-a-wait-has-a-state-of-its-own.md) section 6).
  It logs a task (`agent_task_state_lagging_total`) only when it really corrected it: once, after its transaction ended and the audit lock is free, and never a task that an event settled between the search and the lock.
  A change of a device's presence has its signal: a disconnect that ends the device's connection, the sweep that ends a connection whose heartbeat stopped (`agent_hub.stream.jobs.expire_presence`), a connect that finds no live connection of it, a retirement and a heartbeat that clears an offline time.
  A connect that takes the place of a live connection emits none, since it changes no presence, and neither does the disconnect of a socket the hub refuses while it shuts down, whose tasks the comparison of the following process finds.
  A task the comparison corrected is therefore a lag and not a proven loss: the signal of its change may still wait in the queue of the notification worker when the comparison wins the audit lock, or the event path lost it.
  Its log line says both, and a single line proves neither, with or without a restart of the hub: a healthy signal that was still queued gives one too.
  Only lines that repeat for the same task show a defect of that path.
  It compares the stored task state alone and starts from the running operations, so it does not find a task that is only being woken: the record of such a task follows by the signal alone.
- The stored `hub.task.state` is `working` then, whatever the main session's state; `idle` without a reason therefore means that nothing works and nothing pending wakes the task.
- The one exception carries its reason: an `idle` task with a stop by the model provider may still be continued by the runner, which the attention record and the CLI's `stop.continues` say (section 2).
- It stays `idle` and not `working`, because a continuation after a rate limit can be due for days while nothing runs.
- The states `scheduling`, `starting`, `failed` and `closed` stay the main session's, as before.
- The hub writes the state where it can change: at every session transition, as before, and now also where an operation is registered, changes its state or expires (`agent_hub.sessions.taskstate.settle`, `settle_all`).
- `settle` locks the task row and reads whether the task works in one statement, and derives the task again only when the stored state disagrees.
- Every reader takes the stored state: the Agent API, the CLI (`task show`, `task wait`, `task list`), the task page, the attention lists and the notifications.
- No client derives it again, and no read endpoint gets a new statement.

### 2. A stop by the model provider

- The runner reports the class of the refusal as the reason of the session's `idle` transition: `model_rate_limit`, `model_overloaded`, `model_server_error`, `model_authentication_failed` or `model_billing_error` (`agent_runner.sessions.journal.MODEL_STOPS`).
- The session row carries the reason while it is `idle`, and the transition keeps it with its time.
  The row keeps the reason through every state between the refused turn and the next one that is reported without a reason of its own: `idle`, `suspended` and `resuming` (`agent_hub.sessions.transitions._STOP_KEPT`).
  The hub reads the newest of the session's `working` transitions and its `idle` ones with a stop over the session's whole history when it writes the row, in the one statement that writes the rows of all transitions of a report, so the row answers whether the session's last turn was refused, and its reader does not depend on the transitions an answer serves.
  A transition to `working` ends the stop, and so does the end of the session: `stopping`, `stopped` and `failed` name the reason of the end, or none.
  A state reported with a reason of its own names that reason while it lasts: a pause for model quota, credit or the cost bound, whose readers at the hub need it on the row, and the wake of a resume; the stop is back on the row with the next state reported without one.
  The session row has no time of its own for the stop; the time stays the `state_at` of the task.
  What a reason on a suspended or resuming row means for its readers: the hub's readers of a session's reason compare it with the reasons they know (a quota, credit or budget pause, a failure), so a stop changes none of them, and the task and its attention record read the transitions.
  The status of a hosted orchestrator names the reason of a pause and therefore leaves a stop out (`agent_hub.agents.hosted`), and the web client shows a session's reason only for the reasons it knows.
- For the task the hub reads the transitions, not the session row: of each resting session the newest of a `working` transition and such an `idle` one decides, so a suspension keeps the stop and the next turn that works clears it (`model_stop_sql`).
- An `idle` task carries the newest such stop of its sessions as `state_reason`, and `state_at` is the time the hub received the stop, also when the task comes back to it after a pause and a resume without a turn.
  When the stop that gave the time no longer holds while an older one of the same class does (the session of the newer one ended), `state_at` follows the stop that holds, and so does the `since` of the record.
- The runner reports the `idle` transition before the wait of its continuation, maybe in a later push.
  For 60 seconds after a rate limit, an overload or a server error the hub therefore expects that report: the record is `working/model_retry` with the end of that time as `wait_until`, and the job of the timed records derives it again then.
  The hub expects it after a refused sign-in as well while a subagent of the task rests with that stop, since the runner continues a subagent's turn after one (#4729).
  A main session's refused sign-in and a billing refusal are never continued and are `blocked/model_refused` at once.
- The attention record is `working/model_retry` (state word `paused`, `wait_until`) while a continuation of the runner is due, as before, and `blocked/model_refused` (state word `failed`) once nothing continues the turn.
- `blocked/model_refused` is a notification occasion like every record of `blocked`, and the task page shows it with its time.
- The `since` of that record is the time of the stop (the task's `state_at`), not the time the wait for the runner's report ended or the task came back to the stop after a pause (`agent_hub.attention.store._next`).
- A session without model access stays as it was: the task is `failed` with `model_access_unavailable` and the record `blocked/model_access_missing`.
- The CLI names all of them in one field `stop` of `task show` and `task wait`: `{reason, at, retry_at, continues}`.
- `stop.continues` is true while the attention record of the refused task is of the category `working`: a continuation of the runner (`model_retry`, with `retry_at`) or a wait for GitHub the platform ends by itself in front of it (`github_wait`).
- It is also true while a continuation the runner scheduled is due behind a record that outranks `working/model_retry`, such as a quota wait or an operation that waits for a person: such a record carries no time of the continuation.
  The hub therefore serves that time apart from the record, as `retry_at` of `GET /v1/tasks/{task}`: the earliest future `retry_wait_until` of the task's live sessions by the hub's clock, read with one statement per request over all sessions of the task and with the expression the attention derivation uses (`agent_hub.sessions.derive.retry_until_sql`).
  `stop.retry_at` is the `wait_until` of a record `model_retry`, and else that field.
  A record of another category without such a time continues nothing by itself and gives false.
- `task wait` goes on while such a continuation is due and returns at once for a stop nothing continues.
  It skips the wait for the turn's final message only when the main session's own turn was refused, and the hub says that itself.
  `GET /v1/tasks/{task}` serves `main_stop`: the class of the refusal when the last turn of the task's main session was refused by the model provider, null otherwise (`agent_hub.sessions.derive.main_stop_sql`).
  The hub reads it with the rule of the session row and of `model_stop_sql`, over the whole history of the main session: the newest of its `working` transitions and its `idle` ones with a stop decides, while the session is `idle`, `suspended` or `resuming`.
  The field does not depend on the reason the row names, so it holds through a pause with a reason of its own (model quota, credit, the cost bound) and through a resume with a wake reason, and it does not depend on the 100 transitions the answer serves of a session.
  It adds no statement and no migration: it is one more value of the statement that reads `retry_at`, found from the task's main session (the index `session_task`, from the newest) to the newest deciding entry of that one session's transitions (the primary key, from the newest).
  `main_stop` says how a turn ended, which is rest after an ended turn in the meanings of [E-106](../KONZEPT.md#e-106); it names neither work nor a wait, and nothing of the task's state or of its attention record is derived from it.
  The CLI's `main_refused` takes an answer that carries the field by the field alone.
  The session row and the served transitions decide in one case only: the answer of a hub before this field.
  Against such a hub a stop older than the served transitions is not seen while the row does not name it.
  For a main session that rests `idle` with such a row, one written before the hub kept the stop on it, `task wait` then waits the 300 seconds of the grace for the turn's final message (`ANSWER_GRACE_S`) and answers `timed_out` true.
  A suspended main session never holds that wait, with or without the field, since no final message comes from it.

### 3. No automatic continuation is added

- The classes the runner gives up on are those where a blind repetition costs money or cannot help (a main session's refused sign-in, a billing refusal) or where three attempts already failed.
- A continuation by the hub would need a new wake of a resting session with its own bounds, which is a decision of its own and not part of this one.

### 4. Runner version

- The runner version rises with `runner_raises/ADR-4581.json` of the kind `rule`.
- The hub's minimum does not rise: an older runner reports no reason, and the hub then shows a plain `idle` as before.

## Consequences for existing consumers

- `agent_hub/sessions/taskstate.py` `refresh_task`: the booking of a task its agent reported done (`agent_done`) still runs when the task becomes `idle`; with an operation still running the task is not `idle` at the end of the turn, so the booking does not run there.
  The end of such an operation wakes the resting main session (ADR-4685): the task shows `blocked/wake_pending` or `blocked/wake_unknown` and is not booked during that wait, and the report of the woken turn books it, since a report of the turn before does not answer the turn after it.
  Only the end of an operation for which the hub writes no wake of the main session books the task at that end: one of the types that give a session nothing to do (`agent_hub.notifications.steps.QUIET`), one a subagent requested, or one of a task whose working mode has a driver of its own.
  An operation a subagent requested is not an end nobody is told of: the hub writes no wake for it, and the runner of the requesting subagent tells that subagent the end itself.
  Which operations hold that booking, and for how long, follows from what their executors do.
  The work of `task.capture`, of the to-do operations and of a refused `task.complete` is done by the hub at the registration, and the device reports the end of such an operation at once (`agent_runner.operations.executors`), as it did for the retired `human.question`, `human.approval` and `person.request`.
  An open question is therefore a `succeeded` operation and an open step a task of its own, and neither counts in the derivation.
  A `github.*` operation the device holds for the task owner's GitHub connection or access is not registered while it is held (`agent_runner.operations.pipeline`, `HOLD_S`), so the hub has no running operation for it.
  Three kinds of operation stay `executing` while they wait for a person, each for a bounded time: a `mail.send` and a `telegram.send` held for the confirmation of the mailbox's owner or of the item's confirming user, and a `host.*` operation of the laptop bridge (Bounds names the times).
  No operation waits for another task: `task.capture` captures its task at the registration and ends.
  An operation whose device never reports its start expires after 30 minutes, and the hub tells the task that expiry as it tells an end (`agent_hub.operations.jobs`, ADR-4685).
- `agent_hub/tasks/completion.py` `agent_done`: unchanged; it books only an `idle` task, and a stopped task is not done because its record is `blocked`.
- `agent_hub/contexts/watch.py` `_refresh_tasks`: unchanged; it derives the records of `idle` tasks again, and a task that works for an operation is derived when the operation ends.
- `agent_hub/attention/derive.py` rule 5: a task that works only for a subagent on its way is `working/subagents`, one that works for an operation of a resting session `working/operation`.
- `agent_hub/attention/derive.py` rule 6: the records of a resting task (`done/idle`, `done/pull_…`, `needs_decision/merge`) appear when the last operation ended, no longer while one runs.
- `agent_hub/supervision/facts.py` and `rules.py` (ADR-1490): the supervision takes an `idle` with a stop by the model provider for a turn end, as it took the same `idle` without a reason before, and supervises under `blocked/model_refused`; so a task with unfinished pull requests whose refused turn nothing continues is still woken after the grace, at most twice.
- `agent_hub/attention/jobs.py`: unchanged; a `working/model_retry` record whose time passed is derived again and then becomes `blocked/model_refused` when no new continuation was reported.
- The hub's own merge (`agent_hub/automerge`) reads of `task.state` only whether the task is closed, which this decision does not change, and no attention record.
- `agent_hub/earlystop/store.py` `_session_reason`: the check of a turn that ended early answers `paused` for a turn whose `idle` transition carries a reason; a stop by the model provider counts as no such reason there, so the check judges a refused turn as it did while that turn had no reason.
- `agent_hub/failover/sweep.py`: unchanged; a session it marks interrupted counts in nothing of the derivation, so its task still becomes `scheduling` with `device_failed` while an operation of it stays `executing`.
- The wake of a main session after a subagent's turn is the runner's, the one after an operation also the hub's (ADR-4685); neither reads whether the task works.
- `agent_platform/tasks.py` `task_wait`: it settles on the task state as before, so it now waits through subagents on their way and running operations without a change of its own.
- `web/src/ui/task-tabs/details/DetailsTab.tsx` and `consumption/ConsumptionTab.tsx` refresh the consumption while `row.state` is `working`: they now also refresh while only an operation or a starting subagent runs.

## Bounds

- `refresh_task` reads whether the task works and its stop in one statement, however many sessions the task has; before it read one `EXISTS`.
- A registration, a reported step and an expiry of an operation add one statement (`settle`), which replaces nothing but precedes the refresh of the attention record they made before.
- The statement reads the sessions of the task by the indexes of `hub.session` that lead with `task_id`, their transitions by the primary key from the newest, and the running operations by the partial index `operation_task_running`.
- The subscriber of the device signals runs on the notification worker, outside every request: one statement reads the tasks from the running operations (`operation_task_running`) to their sessions by the primary key, never from all sessions the device ever had, and they are settled ten per transaction under the audit lock.
- The job's search for lagging tasks is one statement per pass outside every request: it starts from the running operations (`operation_task_running`) and evaluates the derivation once per task that has one.
- Both statements and the time a batch of ten holds the audit lock are measured at volume, with their plans checked (`tests/platform/hub/operations/test_task_state_timing.py`; the works `taskstate.lagging`, `taskstate.device_tasks` and `taskstate.settle_batch` of the list of the response times).
- `GET /v1/tasks/{task}` gets one statement, the aggregate of `retry_at` over the sessions of the task by the index `session_task`, which also reads `main_stop` for the one main session of the task; a write of session transitions reads, per session that returns to `idle` without a reason, the newest deciding transition by the primary key from the newest.
- An operation that stays `executing` on a device that is online but never reports its end keeps the task `working` until the session ends or the hub ends the operation, 4 hours after its start, 10 hours for a test run and 24 hours for the types that wait for a subagent, a person or an ordered machine (ADR-4685, not for a task whose working mode has a driver of its own).
- Three kinds of operation stay `executing` while they wait for a person; each keeps its task open and so holds the booking of a task its agent reported done (`agent_done`) for at most the time of its hold.
  When such an operation ends, the hub wakes the resting main session for that end (ADR-4685), and the report of the woken turn books the task; a wake nobody takes shows as `blocked/wake_undelivered`.
  - `mail.send` with the mailbox setting `confirm`: the hub holds the send for the confirmation of the mailbox's owner for at most 900 seconds (`agent_hub.vault.hold.CONFIRM_SECONDS`, `agent_hub.mailboxes.writing`), and the device asks again every 5 seconds (`agent_runner.mail.executors._allowed`); declined or not decided in time, the operation fails.
  - `telegram.send` with an account item whose sends wait for a confirming user: the same hold of at most 900 seconds (`agent_hub.vault.telegram`, `agent_runner.vaultuse.executors._telegram_account`).
  - `host.*` (the laptop bridge of the task owner, `agent_hub.hostbridge.service`): at most 300 seconds for a bridge that is not connected, when the session asked to wait (`wait_seconds`, `MAX_WAIT_SECONDS`), 30 seconds for the bridge to take the request (`TAKE`), and at most 900 seconds for its answer (`ANSWER`).
    Of that answer time the owner's question on the laptop takes at most 185 seconds (`agent_platform.hostgate.CONFIRM_SECONDS` and its grace).
  - Such a held operation is a wait and not work in the meanings of rule [E-106](../KONZEPT.md#e-106), and [ADR-4759](4759-a-wait-has-a-state-of-its-own.md) section 3 shows it as one from the beginning of the hold.
    A held `mail.send` or `telegram.send` has the cause `confirmation` and the record `needs_decision/confirmation`, which names the person; a `host.*` operation has the cause `host`.
    Their task is `pending` while nothing else of it works.
- Other operations wait while `executing` for something that is no person, each bounded by the session's own `wait_seconds`: `github.get_checks` for checks (at most 1800 seconds) and `mail.find` for a mail (at most 300 seconds).

## Rollout

- The hub and the runner are released together or the hub first; the CLI names `stop` as soon as it is released.
- No migration and no backfill: a task stored `idle` with a running operation becomes `working` at the next step of that operation, the next transition of one of its sessions or the next pass of the job of the operations, each logged once.
- The first pass after the release therefore changes stored states: every task stored `idle` that has an operation in `accepted` or `executing` of a live session on an online device turns `working`, each named once in a line `agent_task_state_lagging_total`.
  A pass corrects them in parts of one to ten tasks and goes on until nothing it found is left or its time to try for the audit lock runs out.
  That time is one second, counted from the end of its search and anew after each part and after each look that finds none left to correct.
  A try that finds the lock held when less than one pause of 10 ms of that second is left ends the pass, also when the lock was free between two tries, and the rest is left to the next pass, 30 seconds later ([ADR-4759](4759-a-wait-has-a-state-of-its-own.md) section 6).
  That includes an operation that never ended and stays `executing` (Bounds): its task stays `working` until its session ends or the hub ends the operation, 4 hours after its start, 10 hours for a test run and 24 hours for the types that wait for a subagent, a person or an ordered machine (ADR-4685).
  As under Bounds, that expiry leaves out a task whose working mode has a driver of its own: the hub ends no `executing` operation of such a task by these bounds.
- How many tasks that are is not known: the pull requests of this decision were written without access to the production database of the hub, so nobody counted them.
  An operator counts them before the release with this statement, which reads the stored state and the same conditions as the derivation for an operation:

  ```sql
  SELECT count(DISTINCT t.id) AS tasks, count(*) AS operations, min(o.created_at) AS oldest
    FROM hub.operation o
    JOIN hub.task t ON t.id = o.task_id
    JOIN hub.session r ON r.id = o.session_id
   WHERE o.state IN ('accepted', 'executing')
     AND t.state = 'idle'
     AND r.state NOT IN ('stopped', 'failed')
     AND NOT (r.interrupted_at IS NOT NULL
              AND (r.interruption_ended_at IS NULL OR r.interruption_ended_at < r.interrupted_at))
     AND NOT EXISTS (SELECT 1 FROM hub.device d
                      WHERE d.id = r.device_id
                        AND (d.offline_since IS NOT NULL OR d.retired_at IS NOT NULL));
  ```

  One pass derives all of `tasks`, in parts of one to ten tasks, unless its time to try for the audit lock runs out (above), and `oldest` shows whether operations that never ended are among them.
  The statement counts an operation of a live session without a device as the derivation does: only a device that is offline or retired takes an operation out.
  The count is an upper bound by one condition the statement leaves out: a task whose live main session is interrupted does not turn.

## Amendment of 2026-12-31: a wait is not work ([E-106](../KONZEPT.md#e-106))

Under rule E-106 two facts make a task work: a running turn of one of its sessions, or a machine that is busy with one of its operations right now.
The text above stays as the record of the decision of that time; the following sentences no longer hold as a rule.

Of section 1:

- "A task works" while a subagent of it is in a start-up state or `resuming`: such a subagent waits for its start or its resume.
- "A task works" while an operation of it is `accepted`: such an operation waits to be carried out.
- "A task works" while an operation of it is `executing`: that holds only while the operation really runs on a machine.
  One that waits meanwhile, for example for its VM, for GitHub, for checks or for the start of a subagent, is a wait.
- An `idle` task may carry a stop by the model provider that the runner still continues: while a continuation is due the task waits and is not `idle`.

Of section 2:

- The record `working/model_retry`, also during the 60 seconds in which the hub expects the runner's report, is a wait for the model provider.
- The record `working/github_wait` is a wait for GitHub.
- Neither of the two belongs to the category `working`, and `stop.continues` must not depend on that category.
- After a stop by the model provider that nothing continues, only a person can get the task going again, so `idle` is wrong here as well and the task shows a wait for a person.
  ADR-4759 settles in its state table how the hub stores this wait.
- [ADR-4686](4686-a-refusal-of-the-model-provider-never-leaves-a-task-standing.md) section 4 carries out the part of the attention record: `blocked/model_retry` while a continuation is due, `needs_decision/model_refused` once nothing continues the turn, and `stop.continues` by the reason.

The records `working/subagents` for a subagent on its way and `working/operation` for an operation that only waits ("Consequences for existing consumers", rule 5) are waits for the same reason.

Of the bounds: an operation that stays `executing` keeps its task open until it ends, but `working` only while a machine is busy with it.

`agent_hub.sessions.work` holds the derivation now; the expression `works_sql` of section 1 no longer exists.

What stays:

- Nobody is led to believe that a task has ended when the platform is going to resume it.
  Under E-106 such a task shows its wait, with cause and beginning, instead of `working` or `idle`.
- For the consumers listed under "Consequences for existing consumers" such a task is still open: it is not booked as done, `task wait` goes on, and the records of a resting task do not appear for it.
- A stop by the model provider keeps the class of the refusal as its reason and the time of the stop.
- The hub computes the state in one place and stores it, and all surfaces read what is stored.

[ADR-4759](4759-a-wait-has-a-state-of-its-own.md) builds this amendment and replaces the sentences it names.
