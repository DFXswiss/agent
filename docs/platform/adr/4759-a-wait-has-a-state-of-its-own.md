# ADR-4759: A wait has a state of its own, and the hub calls work only what demonstrably runs

Status: Proposed (2026-12-31).
Amends [ADR-4581](4581-a-task-works-while-anything-of-it-works.md) (sections 1 and 2: what makes a task work, and the state of a task the platform is going to continue) and [ADR-076](076-situation-view-and-attention-categories.md) (the categories `pending` and `unknown`, the reasons that leave `working`, and `model_refused` as a wait for a person).

- [KONZEPT](../KONZEPT.md): [E-106](../KONZEPT.md#e-106) (a wait is never presented as work), [E-101](../KONZEPT.md#e-101) and [E-105](../KONZEPT.md#e-105) (the state is stored and pushed), [E-89](../KONZEPT.md#e-89) (the runner version)
- Deviates from DESIGN.md: no
- Summary: The hub derives in one place what of a task works, what waits and what it cannot know, and stores the result with the task.
  A task of which nothing works while the platform continues it by itself is `pending`, with the cause and the beginning of the wait; one whose device is silent is `unknown`.
  The attention record has a category for each of the two, and `working` counts only what demonstrably runs.

(Numbered after its pull request, `adr/README.md`.)

## Context

ADR-4581 stored a task as `working` while a subagent of it started or an operation of it was `accepted` or `executing`.
Neither proves work: the runner reports `executing` before it calls the executor, a `test.run` is `executing` while it queues for its VM, and a `subagent.request` stays open for as long as its subagent waits for a place.
A task that had been waiting for hours therefore looked exactly like one that made progress.

## Decision

### 1. Five meanings

Every state of a session and of an operation has exactly one meaning: **work**, a **wait** with its cause and beginning, **rest** after an ended turn, an **end**, or **unknown**.
`agent_hub.sessions.work` holds the classification of the session states, the operation states and the operation types.
A test fails when a state or an operation type is added without a meaning.

### 2. The sessions

| Session state | Meaning | Stored data that decides | Cause, beginning |
|---|---|---|---|
| `requested` without a device | wait | `session.state`, `device_id` | `queued`, since `created_at` |
| `requested` with a device, `vm_assigning`, `vm_ready`, `sandbox_ready`, `agent_starting`, `prompt_delivering` | wait | `session.state` | `starting`, since `created_at` |
| `resuming` | wait | `session.state` | `starting`, since the transition to `resuming` |
| `working` | work | `session.state`, the device is online, no quota wait is set | |
| `working` while the model requests of the session are held | wait | `session.wait_until`, `wait_at`; an open row of `hub.urgency_hold` | `quota_wait` or `urgency_hold`, since `wait_at` |
| `working` on a device that is offline | unknown | `device.offline_since` | `device_silent`, since `offline_since` |
| any live state, interrupted because the device failed | wait | `session.interrupted_at` | `device`, since `interrupted_at` |
| `idle` | rest | `session.state` | |
| `idle` whose refused turn the runner continues | wait | `retry_wait_until`, `retry_wait_at`; for 60 seconds after the stop the newest `idle` transition with its class | `model_retry`, since the stop; the task is `pending` with this cause while nothing else of it works or waits (section 5) |
| `idle` subagent whose turn ended with a refused login | wait | as the row above | `model_retry`, as the row above |
| `idle` whose refused turn nothing continues | rest, and a wait for a person | the `idle` transition with a class of `MODEL_STOPS` | record `needs_decision/model_refused`, since the stop |
| `idle` or `suspended` with an open question, approval or missing connection, device or credit | rest, and a wait for a person | the attention record | record `needs_decision`, its `since` |
| `suspended` | rest | `session.state` | |
| `suspended` for the model quota | wait | `wait_until`, or the access order that still waits (`session_access.wait`) | `quota_wait` or `urgency_hold`, since `wait_at` |
| any live state with an operation held for the GitHub quota | the state's own meaning, and a wait | `github_wait_until`, `github_wait_at` | `github_wait`, since `github_wait_at` |
| `stopping`, `stopped`, `failed` | end | `session.state` | |
| any state on a retired device | end | `device.retired_at` | |

The runner never continues the refused login of a main session ([ADR-4581](4581-a-task-works-while-anything-of-it-works.md)), so that one is a wait for a person at once.
A wait for the GitHub quota and one for a continued turn end when their time has passed, as before: a runner restarted during such a wait never reports its end.
The hold of a session's model requests stays a wait after `wait_until`, as before: that is the time of the next look, and only a report or an order of the hub ends the hold.

### 3. The operations

| Operation state | Meaning |
|---|---|
| `received` | wait: the hub decides it in the transaction that registers it, so it is never stored for a task |
| `accepted` | wait to be carried out; the cause is the one of its type |
| `executing` | the table of the types below decides |
| `succeeded`, `failed`, `rejected`, `denied`, `expired`, `duplicate` | end |

An operation of an ended or interrupted session, or of one on a retired device, counts as nothing.
One of a session on an offline device is unknown, except a test that runs on another device.

| Operation types while `executing` | Meaning | Stored data that decides | Cause |
|---|---|---|---|
| the types the runner carries out itself (listed below) | work: they have no queue | `operation.state` | |
| the `github.*` types of that list while their session waits for the GitHub quota | wait | `session.github_wait_until` | `github_wait` |
| `github.get_checks` | wait | `operation.type` | `checks` |
| `mail.find` | wait | `operation.type` | `mail` |
| `mail.send`, `telegram.send` held for a person's confirmation, also `accepted` | wait, also beside a working turn | `hub.vault_send`: `confirm_by` set, `decided_at` null, `until` ahead | `confirmation`, since `asked_at` |
| `host.*`, also while the owner is asked on the laptop | wait: nothing proves that the laptop answers | `operation.type` | `host` |
| `workvm.request`, `browser.open`, `mac.request` | wait: the machine is only on its way | `operation.type` | `work_vm` |
| `test.run` with an attempt the hub placed that runs | work; unknown while the device of the attempt is offline | `hub.run_placement` with `state` `running`, and its `target` | `device_silent`, since `offline_since` |
| `test.run` whose runner says that its command runs | work | `operation.test_vm` `running` | |
| `test.run` whose placed attempt started and ended | wait for the result | `hub.run_placement.started_at`, `state` | `operation`, since the request |
| `test.run` whose runner says that it waits | wait | `operation.test_vm` `waiting` | `test_vm`, since the request |
| `test.run` with a live attempt the hub placed that has not started | wait | `hub.run_placement` live, `started_at` null | `test_vm`, since the request |
| `test.run` that joined the run of another operation | as the run it joined | `operation.test_vm`, the word of its runner | `test_vm`, since the request |
| `test.run` without an attempt and without a word of its runner | unknown | `operation.test_vm` is null | `test_unreported`, since the request |
| `subagent.request` | none of its own: the subagent's session says whether it waits or works | the session with `origin_operation_id` | |
| `subagent.instruct` | wait behind the running turn of the subagent | `operation.type` | `subagent` |

The runner carries these types out itself:

- `github.*` except `github.get_checks`, `ci.rerun`, `cloudflare.*`, `dfx.debug`, `loki.query`, `web.request`
- `mail.draft`, `mail.label`, `mail.send`, `telegram.*`, `human.*`, `person.request`
- `milestone.*`, `monitor.*`, `pull.*`, `task.*`, `review.verdict`, `security.report`
- `subagent.stop`, `browser.close`, `mac.release`, `workvm.release`

Every operation type was checked for a wait for a person (a confirmation, an approval, a passkey, a release or an answer) while it is `accepted` or `executing`:

| Operation types | Does it wait for a person? | What the hub stores | Shown as |
|---|---|---|---|
| `mail.send` with the mailbox setting `confirm` | yes, at most 15 minutes | `hub.vault_send` | wait `confirmation` |
| `telegram.send` with an item that asks for a confirmation | yes, at most 15 minutes | `hub.vault_send` | wait `confirmation` |
| `host.*` | yes, the owner's question on the laptop, about 3 minutes | `hub.host_request` | wait `host` |
| `human.question`, `human.approval`, `person.request` | no: recorded or refused at once | the end of the operation | end |
| `task.capture`, `task.complete`, the other `task.*` | no: done at the registration | the end of the operation | end |
| `mail.draft`, `mail.label`, `telegram.find` | no: allowed or refused at once | no hold | work |
| `mail.find` | no: it waits for a mail | `operation.type` | wait `mail` |
| `web.request`, `test.run` and work VM jobs with a vault item | no: the release is checked at once | no hold | as without an item |
| `github.merge` | no: a missing condition, order or grant refuses it at once | no hold | work |
| the other `github.*`, `ci.rerun`, `review.verdict` | no, once registered (note below) | no hold | work, `checks` or `github_wait` |
| `cloudflare.*` | no: a missing approval refuses it at once | no hold | work |
| `mac.request`, `workvm.request`, `browser.open` | no: they wait for a machine | `operation.type` | wait `work_vm` |
| `subagent.request`, `subagent.instruct` | no: they wait for the subagent | the subagent's session | its session, wait `subagent` |
| `dfx.debug`, `loki.query`, `security.report` | no | no hold | work |
| `milestone.*`, `monitor.*`, `pull.*` | no | no hold | work |
| `subagent.stop`, `browser.close`, `mac.release`, `workvm.release` | no | no hold | work |

Notes:

- A step that needs the confirmation of a person with a passkey is refused (`confirmation_required`) and asked for again after it, so no operation stays open for it.
  Merge requests, deploy requests and the release of rules documents are rows of their own and no operation waits in them.
- A `github.*` operation that the device holds for the task owner's GitHub connection or access (at most 15 minutes, `agent_runner.operations.pipeline`) is not registered meanwhile.
  It is therefore never shown as work, but the hub knows nothing of this wait either and cannot name it; [KONZEPT part D](../KONZEPT.md#d-offen) lists that.
- A question to a person (`human.question`, `human.approval`) succeeds as soon as it is recorded; the wait for the answer is the `needs_decision` record with its `since`.
- The hub sees no attempt of a `test.run` that a runner carries out on the device of its session, so that runner reports it (`agent_runner.operations.test_vm`).
  It says `waiting` with the step to `executing` and `running` at the moment the command starts in the VM.
  A run it takes up again after a restart says `running` once more, and one that is started again says `waiting` first.
- An operation that joined the run of another one has no attempt of its own, so its runner gives it the word of that run, also of a run the hub placed: `running` while the command runs, `waiting` once it no longer does.
  While the hub does not answer that runner, the word stays the last one it heard.
  When the device of such an attempt goes silent, the word ends with the attempt's lease at the hub (90 seconds).
- An `accepted` `test.run` waits for the test VM; a refused attempt does not start that wait again.
- A runner of a version before this decision reports neither word.
  Its test is unknown with a cause of its own while the hub has no live attempt of it: it may run, and the hub can prove neither the run nor the wait.
  [KONZEPT part D](../KONZEPT.md#d-offen) lists this as an open deviation until every runner has the new version.
- An operation the runner carries out itself while its session is in a turn is part of that turn and is not listed beside it, so a turn with many short operations writes the task no more often than before.

### 4. The task

The hub reads the parts of a task in one statement, and `agent_hub.sessions.derive` decides in this order:

1. `closed` stays `closed`.
2. A part works: `working`.
   The parts that wait stay listed.
3. The main session has no device or is interrupted: `scheduling`; it starts or resumes: `starting`.
   Both are waits, for a place and for a start.
4. A part is unknown: `unknown`, with the cause of the oldest such part (`device_silent` or `test_unreported`) as `state_reason` and its beginning as `state_at`.
5. A part waits: `pending`, with the cause of the oldest wait as `state_reason` and its beginning as `state_at`.
   The wait `model_retry` is that reason only when nothing else waits (section 5).
6. The main session failed: `failed`.
7. Otherwise `idle`: rest.

The parts that do not work are stored as `hub.task.waits`, oldest first and at most 20: `{cause, since, until, session_id, operation_id}`.
The bound holds for the list alone, never for the decision: the state is derived from every open operation of the task, and the list always holds the oldest wait of every cause.
The task object serves them as `waits`.
The existing `waiting_action` names what a person can do about a missing place and is not the same thing, so it stays.

`idle` with the class of a model stop as its reason keeps its stored form, because a command line client of today returns from `task wait` on it, and nothing would ever end that wait.
What the task shows is the record: `blocked/model_retry` while the platform continues the turn by itself, and `needs_decision/model_refused`, a wait for a person since the stop, once nothing continues it.
The supervision of [ADR-1490](1490-the-hub-supervises-unfinished-pull-request-work.md) may still wake a task that has unfinished pull requests.

The names `pending` and `unknown` are chosen because installed command line clients treat a task state named `waiting` as settled.

### 5. The attention record

- The category `pending` holds the waits the platform or an outside system ends: `queued`, `starting`, `operation`, `test_vm`, `work_vm`, `github_wait`, `checks`, `mail`, `host`, `subagent`, `quota_wait`, `urgency_hold`, `device`.
  `device` is also the record of a resting task, which stays `idle`, whose computer has not handed a waiting prompt to the agent yet ([ADR-4783](4783-a-task-says-why-it-stands-still.md) section 2).
- The wait `model_retry` keeps the attention record of [ADR-4686](4686-a-refusal-of-the-model-provider-never-leaves-a-task-standing.md): `blocked/model_retry` with `wait_until` and `since`, state word `paused`.
  The task itself is `pending` with the reason `model_retry`, so no reader takes it for finished; once nothing continues the turn it is `idle` with the class of its stop as its reason.
  The continuation of ADR-4686 does not depend on that public state: it finds a task that stands still in both forms (`agent_hub.sessions.derive.stands_still`), by the partial indexes `task_model_stopped` and `task_active`, and reads the class of the stop from the transitions of the session.
  Another wait beside it is the reason of the task, whichever began first, so this reason always means that the task waits for nothing else.
  The record, its notifications and the tools that read it stay as that decision built them.
  The wait is listed in `hub.task.waits` and is the meaning of its session like every wait, so the task never shows work and names what it waits for and until when.
  The record reads the time at the moment it is derived, and the wait counts for 60 seconds past its time, while the turn starts, as there.
  When the time of such a wait has passed, the job `attention.waits` settles the state of the task and its record in one step, the task first (`agent_hub.attention.signals.settle`), and so does `attention.recheck` for a time that job lost.
  At the last time of a continuation the task is therefore `idle` with the class of its stop in the step that makes its record `needs_decision/model_refused`.
  The comparison of the operations' job also reads the tasks that stand still after such a stop, as the safety net for a listed wait whose time passed without that step.
- An instruction that waits behind a subagent that stands still, and a subagent whose access order names no access because none exists, are no wait that goes on by itself (ADR-4686 section 4): they are no part of the task, so it rests and its record names what holds it, `needs_decision/model_refused` or `blocked/model_access_missing`.
- `needs_decision/model_refused` has the state word `question`, as ADR-4686 decided.
- The cause `confirmation` is no reason of `pending`, because a person ends that wait: its record is `needs_decision/confirmation`.
  Its ref is the person who decides, who need not be the task's owner; its `since` is the beginning of the hold, and `wait_until` its end.
  It stays the record while another part of the task works or is unknown, and comes before an open question, a quota wait and a hold by urgency.
  It is an occasion: that person gets one `task.attention`, and the lists and counters of what waits for a person count it for them.
- The category `unknown` has the reasons `device_silent` and `test_unreported`.
- `working` keeps `working`, `operation` and `subagents`, each only for something that runs.
- `since` of a record of `pending` or `unknown` is the `state_at` of the task: the beginning of the wait its reason names, not the time of a write, and `wait_until` is the end of that same wait.
  The record of a resting task with a waiting prompt begins with that prompt instead (ADR-4783 section 2).
- `subagents_active` counts the subagents whose turn runs by their stored meaning, no longer every one that is not `stopped` or `failed`.
  One that waits, rests or is `stopping` does not count, so a closed task has none as soon as the close stopped its sessions.
  One whose device is offline or retired does not count either, whatever its stored meaning says: a meaning that could not be written because another transaction held the session never counts a subagent on a silent device as active.
- Neither `pending` nor `unknown` is an occasion: no notification is sent, and no orchestrator is woken, whatever the reason and the state word of the record.
- Each has an overview, a situation, a task state of the design DFX Work and a counter of its own (`open_pending`, `open_unknown`).
- The state words are `starting` and `paused` as before, `waits` for every other wait, and `unknown`.
- The records `blocked/quota_wait` and `blocked/urgency_hold` of a main session stay in their category with their own word (`paused`), situation and counter.
  They were never shown as work, people are notified of them, and the stored state of such a task is `pending` and no longer `idle`.
  While another part of the task works or is unknown, the record names that part, and the wait stands in `waits`.
- The records `blocked/wake_pending`, `blocked/wake_unknown` and `blocked/wake_undelivered` of [ADR-4685](4685-the-end-or-the-loss-of-a-step-wakes-its-task-once.md) agree with E-106 in their category: each is a state of its own with its reason and its time, and none is shown as working or finished.
- The record `blocked/pulls_unheard` of [ADR-1517](1517-no-open-pull-request-without-a-working-session.md) section 10 agrees with E-106 as well: its state word is `unknown`, it names the beginning of the device's silence, and it is shown neither as working nor as finished.
  The task itself rests, so its stored state stays `idle` and the record stays in `blocked`.

### 6. The event path

The state is derived at every write that can change it, and its frame is sent at that commit:

- a transition or a wait of a session, and a registration, a step or an expiry of an operation, as before;
- the word of a runner about the VM of its test (`operation.test_vm`), in the transaction that stores it;
- the beginning of a hold for a confirmation and the decision of the person, each in the transaction that stores it (`agent_hub.vault.hold.waits_changed`);
- the placement, the start, the end and the cancellation of a test attempt (`run.placement`), after the commit that stores it;
- the presence of a device (`device.presence`, `device.retired`), for every task with a working session or a running operation on it, or a test attempt that runs there, and after a retirement for every task with an open session on it.

The job of the operations compares the stored states every 30 seconds beside this path, repairs each difference and logs it as a lag it corrected, whose signal was still queued or lost by the path (ADR-4581 section 1).
It finds the differences without a lock and repairs them in parts, each at once in a transaction of its own.
The first part has one task, and each further one as many as fit into a hold of the audit lock of 50 ms by the time the part before took, at least one and at most ten (`HOLD_SECONDS`, `BATCH`).
The 50 ms are a target and no limit: a part whose tasks are slower than those of the part before holds the lock longer, and the next part is smaller then.
Between two parts the lock is free for 10 ms, so another writer waits for one part and not for the whole repair.
The pass goes on until no difference it found is left or its time to try for the audit lock runs out (`RETRY_SECONDS`, one second).
That time counts from the end of the search and begins anew after each part, and after each look at the next ten tasks that finds none left to correct.
While the lock is held, the pass tries again every 10 ms; once the time is over, the next try that finds the lock held ends the pass and leaves the rest to the next one.
It does not matter whether one writer held the lock all that time or several took it in turn and it was free between two tries.
Only the known end of a wait for GitHub, for a continued turn or for a confirmation nobody gave passes without an event, so the same job ends that wait without the log entry.
It leaves the entry out only when that passed end is the whole difference: the same rows, derived just before it, give exactly what is stored.
A lost change beside a passed end is logged.
A heartbeat that clears an offline time left on the row of its device announces the device through `device.presence` as a connect does (ADR-4581 section 1), so the tasks of that device follow by the event.
The return of a device alone makes no task work: its parts are derived again, so an operation the runner carries out right now works again, and one that is only `accepted` or waits for its VM is a wait as before.
An attempt whose lease ends before its start sends no signal; the comparison brings its task along, which matters only for a runner that does not say itself that its test waits.
The job that cancels the attempts after a switch-off of the placement of test runs sends `run.placement` for each of their tasks after its commit.
The comparison also finds a resting task by its sessions (the partial index `session_unsettled`): one whose session waits although no hub derived it yet, and one of which a meaning could not be written because another transaction held the session.
In both cases the row of the session itself keeps the task in the comparison until the derivation is stored.
A reader that counts the sessions that work asks the session's own columns beside the stored meaning: a session whose device failed, whose model requests are held or for which no access exists does not work, also while the meaning `work` a writer could not replace still stands on its row.
So a skipped write never shows work where nobody works, for no time at all.
A session at rest on a retired device has ended, but its own row does not show that the stored meaning is outdated.
So the retirement and the comparison also look for the open sessions of retired devices whose stored meaning is not `end`, from the devices by the partial index `session_device_open` (`agent_hub.sessions.work.RETIRED_SQL`).
A task whose time of a continuation passed is settled in the pass that finds it, also when its pull requests moved in the same pass: its record is then derived once, with its state and with what that pass knows of them, so it is stored and sent once.
The first passes after the release bring the stored tasks to the new states, and `attention.recheck` derives every record again whose category and reason only an earlier hub stored.

### 7. Compatibility

- The change of the Agent API is additive: new values of `state`, `category`, `reason`, `overview`, `situation`, `work_state` and `agent_state`, and the fields `waits`, `open_pending` and `open_unknown`.
- The device API answers every runner alike: `state` says `scheduling` without a reason for `pending` and `unknown`, a wait every runner knows, and the new field `task_state` carries the state itself.
  A runner of an earlier version drops a row whose state it does not know, so its agents would no longer see the task.
- The list of the device API filters by the state a runner is shown: `state=scheduling` also lists `pending` and `unknown`, and the two new values list only their own.
  A runner whose guest knows the new states takes the rows of another state out again, so such a page may be shorter than its limit.
- The start tree keeps its four groups for installed clients: `group` and `groups` count a task that waits or is unknown as `noagent`.
  Beside them `state_group` and `state_groups` name six groups, with `pending` and `unknown` of their own, and the web client and the command line of this release show those.
- The glance keeps its state word `waiting` for installed web clients, which refuse another one.
  Beside it `state_word` says `pending` and `unknown`, and `wait` names the cause and the beginning from the stored row of the task.
  Both words are `unknown` for a resting task with the record `blocked/pulls_unheard` (ADR-1517 section 10), and `wait` is null for it.
- **Break for an open web tab of the release before.**
  Its client refuses a record whose `category`, `overview`, `situation`, `work_state` or `agent_state` it does not know, and these fields have no old value that is true of a wait: `working` and `done` are false, and `needs_decision` and `blocked` would name a person or an obstacle.
  The web client sends no version the hub could read, and an open tab does not reload itself, so the hub cannot serve it other values.
  Such a tab shows the agents of a person on the start page as unavailable once one of them waits or is unknown.
  It drops the live frame of such a record, so the task keeps the state shown before, and a task list or a task page shows such a task without its new state.
  The lists of one category, overview or situation hold only values it knows and still load.
  A reload ends this, because the web client ships with the hub.
- The web client of this release takes a word it does not know as "Not known" and a next step it does not know as none, so a later value of these fields never makes a list unreadable again.
- `limits.api` 25 of the device state says that the hub takes `test_vm` in an `operation_transition`; the runner sends it to no older hub.
- An installed command line client keeps waiting on a task state it does not know, which is right for both.
- The runner version rises with a raise of the kind `rule`; the hub's minimum runner version does not rise.
- The migration `20261231131318_task_waits` only widens checks and adds a column with a default, so the previous hub version runs on the new schema.
- The migrations `20261231161500_session_meaning` and `20261231180000_operation_test_vm` each add a column without a value, so the previous hub version runs on them too.
- The migration `20270101161500_session_unsettled` adds the partial index of the live sessions that may be more than at rest; it changes no row.
- The migration `20261231131418_task_active` replaces the partial index `task_working` by `task_active`, which holds every task that works, waits or is unknown.

## Consumers

| Consumer | Result |
|---|---|
| `sessions/taskstate.py` | writes the state, the reason, the beginning, `waits` and the meaning of the sessions; `settle` compares them |
| `sessions/rows.py`, `monitoring/read.py`, `consumption/read.py` | serve the stored `meaning` with every row of a session |
| `analysis/reads.py` | serves the stored `meaning` with the sessions of the usage report |
| `contexts/involvement.py`, `contexts/took_part.py` | serve the stored `meaning` with every row of a session |
| `operations/jobs.py` | the comparison covers every open task with a live part, not only `idle` and `working` |
| `sessions/signals.py` | also follows working sessions and test attempts on the device |
| `attention/derive.py`, `attention/store.py`, `attention/read.py`, `attention/jobs.py` | categories, reasons and counters of section 5; when the end of a wait passed, the task is derived again |
| `attention/pulls.py` | read only for an `idle` task: a waiting task claims nothing about its pull requests |
| `tasks/completion.py`: `agent_done`, `pending_reports` | need `idle` |
| `tasks/completion.py`: `pulls_ended`, `complete_all` | need a record of `done` or `blocked`, and never close a task that is `pending` or `unknown` |
| `orchestration/events.py` | no record of `pending` or `unknown` is an event; the pass for watched tasks still going on counts both |
| `supervision/facts.py`, `supervision/rules.py` | an open operation still means wait; `needs_decision/model_refused` is supervised as `blocked/model_refused` was |
| `notifications/rules.py`, `notifications/signals.py` | `task.idle` needs `idle` and is not sent while something is pending |
| `notifications/steps.py` (ADR-4685) | wakes by the ended step and the main session's state: a `pending` task is woken as a working one |
| `vault/hold.py`, `vault/store.py`, `mailboxes/writing.py` | derive the task when a hold begins and when it is decided |
| `notifications/rules.py`, `attention/read.py` (`mine`) | `needs_decision/confirmation` belongs to the person it names |
| `contexts/watch.py` | derives the records of `idle` tasks; a waiting task is derived when its wait ends |
| `scheduler/waiting.py` | reads `scheduling` only: unchanged |
| `sessions/model_retry.py`, `autofix/store.py`, `subscriptions/orders.py`, `pulls/tasks.py` | read the sessions, or only whether the task is closed: unchanged |
| `sessions/starts.py` | `state_group` and `state_groups` of the start tree (section 7) |
| `outbox/handlers_operation.py` | stores the runner's word about a test and derives its task |
| `tasks/kept.py`, `watchers/signals.py`, `watchers/changes.py` | read the sessions, or only whether the task is closed: unchanged |
| `automerge`, `coordinator` | read only whether the task is closed: unchanged |
| `glance/read.py` | `state_word` and `wait` from the stored task row (section 7) |
| `mainagents/read.py`, `tasks/people.py`, `tasks/read.py`, `tasks/query_fields.py` | count and filter by the new categories, situations and task states |
| `device/tasks.py` | serves older runners a state they know (section 7) |
| CLI `task wait` | goes on for `pending` and `unknown` |
| CLI `provider_stop` | `continues` follows the wait, no longer the category `working` |
| CLI `diagnose` | a waiting task is not answered as one that runs; a start older than its limit is a finding, also of a subagent |
| CLI lists (`sessions.py`, `attention.py`, `queryplan.py`, `stalled.py`) | know the new values |
| Web client | maps words only; an unknown word reads "Not known", a counter an older hub does not send reads as 0 |
| Native menu bar app | counts running tasks from `open_working` and shows the waits beside them |

### The rows of the sessions

`hub.session.meaning` holds what each live session does by the table of section 2: `{kind, cause, since}` with `work`, `wait`, `rest`, `end` or `unknown`.
The derivation of the task writes it in the statement that stores the waits of the task, and only for a session whose meaning changed.
`state` stays the state the device reported last, because the start, the pause and the end of a session have words of their own.

- Every row of a session of the browser API serves the field: `session_row`, the monitoring overview, the consumption of a task and the sessions of a pull request; so does the task answer of the device API.
  Subagents are sessions, so their rows carry it as well.
- An end is read from the state itself, so the sessions of a closed task need no write.
- A row without a stored meaning, written by a hub of the version before, is served as resting in a state of rest and as `unknown` without a cause in every other state, never as working.
- An operation of a resting session does not change the meaning of that session: its turn has ended, and the operation stands in the `waits` of the task.
- The web client maps the field to a word (`web/src/core/sessions/shown.ts`) and derives nothing from the task.
  A resting session is called "Resting" ("Ruht").
- The command line shows the field with the main session of a task and with every session of the agent tree (`agents show`).
- The usage report of a workgroup in the device API serves it with every session.
- The runner hands the field and the two new task states on to the platform tools `get_context`, `get_task`, `list_tasks` and `get_usage` only for a guest with the contract change `ADR-4759`.
  An older guest refuses an answer its contracts do not allow, so it reads `scheduling` and the reported state alone.

## Bounds

- One statement reads the parts of a task: its main session, the live sessions that work, start or wait by the partial index `session_task_live`, and its running operations by `operation_task_running`.
  It replaces the two statements of `refresh_task`.
  The stored meanings of the live sessions are one more column of that statement, read by `session_task_live`.
- The write gains no statement: the meanings that changed are written in the statement that stores the waits, by the primary key of the session.
  A session another transaction holds is skipped, never waited for, and its outdated meaning keeps its task in the comparison of section 6.
- The running operations are read without a bound on their number, because one left out may be the one that decides; the lookups grow with the open operations of this one task alone, and each of them expires.
  A `subagent.request` is not read: it is no part.
- The inputs of the attention record are read without JIT compilation, switched off by the statement that locks the records, so no statement is added to a derivation.
  The estimate of a part only a rested task reads had passed the limits of the compilation, which took about two seconds for each task under the audit lock.
- The read of the tasks of a device reaches each session by its primary key in a lookup of its own, so the planner never joins them with a scan of every session.
- A transition has recorded the `session` frame already, and that frame takes the new meaning.
  Only a meaning that changes without a transition (a device that goes silent or returns, a wait that begins or ends) reads the frame of its session: the three statements of `rows.session_frames`, by the session's ID.
  They run in the background for a device, and in the device's own push for a reported wait.
- A hold is read by the primary key of `hub.vault_send`, only for a running `mail.send` or `telegram.send`, in the same statement.
  The request that begins a hold and the one that decides it derive the task once each; the device's repeated asks in between derive nothing.
- No read endpoint gets a statement; `waits` is a column of the task row and `meaning` one of the session row.
- A runner sends one more item per test it carries out itself: when the command starts.
  The hub stores it with one update by the primary key of the operation and derives the task as every step of an operation does.
- The subscribers of the device and test signals run on the notification worker, outside every request.
