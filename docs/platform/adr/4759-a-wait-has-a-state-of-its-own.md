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
| `idle` whose refused turn the runner continues | wait | `retry_wait_until`, `retry_wait_at`; for 60 seconds after the stop the newest `idle` transition with its class | `model_retry`, since `retry_wait_at` or the stop |
| `idle` whose refused turn nothing continues | rest, and a wait for a person | the `idle` transition with a class of `MODEL_STOPS` | record `needs_decision/model_refused`, since the stop |
| `idle` or `suspended` with an open question, approval or missing connection, device or credit | rest, and a wait for a person | the attention record | record `needs_decision`, its `since` |
| `suspended` | rest | `session.state` | |
| `suspended` for the model quota | wait | `wait_until`, or the access order that still waits (`session_access.wait`) | `quota_wait` or `urgency_hold`, since `wait_at` |
| any live state with an operation held for the GitHub quota | the state's own meaning, and a wait | `github_wait_until`, `github_wait_at` | `github_wait`, since `github_wait_at` |
| `stopping`, `stopped`, `failed` | end | `session.state` | |
| any state on a retired device | end | `device.retired_at` | |

A wait time that has passed counts as no wait, as before.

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
| `github.*` except `github.get_checks`, `ci.rerun`, `cloudflare.*`, `dfx.debug`, `loki.query`, `mail.draft`, `mail.label`, `mail.send`, `telegram.*`, `web.request`, `milestone.*`, `monitor.*`, `pull.*`, `task.*`, `review.verdict`, `security.report`, `human.*`, `person.request`, `subagent.stop`, `browser.close`, `mac.release`, `workvm.release` | work: the runner carries them out itself, without a queue | `operation.state` | |
| the same `github.*` types while their session waits for the GitHub quota | wait | `session.github_wait_until` | `github_wait` |
| `github.get_checks` | wait | `operation.type` | `checks` |
| `mail.find` | wait | `operation.type` | `mail` |
| `host.*` | wait: nothing proves that the laptop answers | `operation.type` | `host` |
| `workvm.request`, `browser.open`, `mac.request` | wait: the machine is only on its way | `operation.type` | `work_vm` |
| `test.run` | work while an attempt of it runs on an online device; unknown while that device is offline; otherwise a wait | `hub.run_placement` with `state` `running`, and its `target` | `test_vm`, since the request: a refused attempt does not start the wait again |
| `test.run` whose attempt started and ended | wait for the result | `hub.run_placement.started_at`, `state` | `operation`, since the request |
| `subagent.request` | none of its own: the subagent's session says whether it waits or works | the session with `origin_operation_id` | |
| `subagent.instruct` | wait behind the running turn of the subagent | `operation.type` | `subagent` |

Notes:

- A question to a person (`human.question`, `human.approval`) succeeds as soon as it is recorded; the wait for the answer is the `needs_decision` record with its `since`.
- A `test.run` that a runner carries out on its own device without an attempt at the hub stays a wait for the test VM.
  The hub has no proof that its VM runs, and an unproven run is not presented as work.
- An operation the runner carries out itself while its session is in a turn is part of that turn and is not listed beside it, so a turn with many short operations writes the task no more often than before.

### 4. The task

The hub reads the parts of a task in one statement, and `agent_hub.sessions.derive` decides in this order:

1. `closed` stays `closed`.
2. A part works: `working`.
   The parts that wait stay listed.
3. The main session has no device or is interrupted: `scheduling`; it starts or resumes: `starting`.
   Both are waits, for a place and for a start.
4. A part is unknown: `unknown`, reason `device_silent`.
5. A part waits: `pending`, with the cause of the oldest wait as `state_reason` and its beginning as `state_at`.
6. The main session failed: `failed`.
7. Otherwise `idle`: rest.

The parts that do not work are stored as `hub.task.waits`, oldest first and at most 20: `{cause, since, until, session_id, operation_id}`.
The task object serves them as `waits`.
The existing `waiting_action` names what a person can do about a missing place and is not the same thing, so it stays.

`idle` with the class of a model stop as its reason keeps its stored form, because a command line client of today returns from `task wait` on it, and nothing would ever end that wait.
What the task shows is the record: `needs_decision/model_refused`, a wait for a person since the stop.
After such a stop nothing continues the turn by itself.
The supervision of [ADR-1490](1490-the-hub-supervises-unfinished-pull-request-work.md) may still wake a task that has unfinished pull requests.

The names `pending` and `unknown` are chosen because installed command line clients treat a task state named `waiting` as settled.

### 5. The attention record

- The category `pending` holds the waits the platform or an outside system ends: `queued`, `starting`, `operation`, `test_vm`, `work_vm`, `github_wait`, `checks`, `mail`, `host`, `subagent`, `model_retry`, `quota_wait`, `urgency_hold`, `device`.
- The category `unknown` has the reason `device_silent`.
- `working` keeps `working`, `operation` and `subagents`, each only for something that runs.
- `since` of a record of `pending` or `unknown` is the `state_at` of the task: the beginning of the wait, not the time of a write.
- Neither category is an occasion: no notification is sent, and no orchestrator is woken.
- Each has an overview, a situation, a task state of the design DFX Work and a counter of its own (`open_pending`, `open_unknown`).
- The state words are `starting` and `paused` as before, `waits` for every other wait, and `unknown`.
- The records `blocked/quota_wait` and `blocked/urgency_hold` of a main session stay in their category with their own word (`paused`), situation and counter.
  They were never shown as work, people are notified of them, and the stored state of such a task is `pending` and no longer `idle`.
  While another part of the task works or is unknown, the record names that part, and the wait stands in `waits`.

### 6. The event path

The state is derived at every write that can change it, and its frame is sent at that commit:

- a transition or a wait of a session, and a registration, a step or an expiry of an operation, as before;
- the start, the end and the cancellation of a test attempt (`run.placement`), after the commit of the device's report;
- the presence of a device (`device.presence`, `device.retired`), for every task with a working session or a running operation on it, or a test attempt that runs there.

The job of the operations compares the stored states every 30 seconds beside this path in batches, logs each difference as a defect of the path and repairs it.
Only the known end of a wait that passes without a report has no event, so the same job ends that wait, without the log entry.
A switch-off of the placement of test runs cancels attempts in a job that sends no signal; the comparison brings their tasks along.
The first passes after the release bring the stored tasks to the new states, and `attention.recheck` derives every record again whose category and reason only an earlier hub stored.

### 7. Compatibility

- The change of the Agent API is additive: new values of `state`, `category`, `reason`, `overview`, `situation`, `work_state` and `agent_state`, and the fields `waits`, `open_pending` and `open_unknown`.
- The device API answers every runner alike: `state` says `scheduling` without a reason for `pending` and `unknown`, a wait every runner knows, and the new field `task_state` carries the state itself.
  A runner of an earlier version drops a row whose state it does not know, so its agents would no longer see the task.
- The start tree counts a waiting task in the group `noagent`, because an installed command line client expects exactly its four groups.
- An installed command line client keeps waiting on a task state it does not know, which is right for both.
- The hub's minimum runner version does not rise.
- The migration `20261231131318_task_waits` only widens checks and adds a column with a default, so the previous hub version runs on the new schema.
- The migration `20261231131418_task_active` replaces the partial index `task_working` by `task_active`, which holds every task that works, waits or is unknown.

## Consumers

| Consumer | Result |
|---|---|
| `sessions/taskstate.py` | derives and writes the state, the reason, the beginning and `waits`; `settle` compares all four |
| `operations/jobs.py` | the comparison covers every open task with a live part, not only `idle` and `working` |
| `sessions/signals.py` | also follows working sessions and test attempts on the device |
| `attention/derive.py`, `attention/store.py`, `attention/read.py`, `attention/jobs.py` | categories, reasons and counters of section 5; the passed end of a wait is no matter of the record alone any more, the task is derived again |
| `attention/pulls.py` | read only for an `idle` task: a waiting task claims nothing about its pull requests |
| `tasks/completion.py` | `agent_done` and `pending_reports` need `idle`; `pulls_ended` and `complete_all` need a record of `done` or `blocked` and now also a task that is neither `pending` nor `unknown`: a waiting task is never closed |
| `orchestration/events.py` | a wait and an unknown state are no event; the pass that looks for watched tasks still going on counts both |
| `supervision/facts.py`, `supervision/rules.py` | an open operation still means wait; `needs_decision/model_refused` is supervised as `blocked/model_refused` was |
| `notifications/rules.py`, `notifications/signals.py` | `task.idle` needs `idle` and is not sent while something is pending |
| `contexts/watch.py` | derives the records of `idle` tasks; a waiting task is derived when its wait ends |
| `scheduler/waiting.py` | reads `scheduling` only: unchanged |
| `sessions/model_retry.py`, `autofix/store.py`, `subscriptions/orders.py`, `pulls/tasks.py`, `sessions/starts.py`, `tasks/kept.py`, `watchers/signals.py`, `watchers/changes.py` | read the sessions, or only whether the task is closed: unchanged |
| `automerge`, `coordinator` | read only whether the task is closed: unchanged |
| `glance/read.py`, `mainagents/read.py`, `tasks/people.py`, `tasks/read.py`, `tasks/query_fields.py` | count and filter by the new categories, situations and task states |
| `device/tasks.py` | serves older runners a state they know (section 7) |
| CLI `task wait` | goes on for `pending` and `unknown` |
| CLI `provider_stop` | `continues` follows the wait, no longer the category `working` |
| CLI `diagnose` | a waiting task is not answered as one that runs; a start older than its limit is a finding, also of a subagent |
| CLI lists (`sessions.py`, `attention.py`, `queryplan.py`, `stalled.py`) | know the new values |
| Web client | reads the stored values and maps words only; a counter an older hub does not send reads as 0 |
| Native menu bar app | counts running tasks from `open_working` and shows the waits beside them |

The row of a single session (`session_row`) serves the `state` its device reported last.
The web client shows it together with the entry of that session in the `waits` of its task (`web/src/core/sessions/shown.ts`): `unknown` on a silent device, `pending` while the session itself waits.

Not built: the row itself says nothing of it, so a program that reads only `session_row` still finds `working` there, and so does a page that does not hold the task of the session or shows a session beyond the 20 stored waits.
The gap stands in [KONZEPT part D](../KONZEPT.md#d-offen).

## Bounds

- One statement reads the parts of a task: its main session, the live sessions that work, start or wait by the partial index `session_task_live`, and its running operations by `operation_task_running`.
  It replaces the two statements of `refresh_task`.
- No read endpoint gets a statement; `waits` is a column of the task row.
- The subscribers of the device and test signals run on the notification worker, outside every request.
