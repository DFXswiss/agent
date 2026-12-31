# ADR-4685: The end or the loss of a step wakes its task exactly once

Status: Proposed (2026-12-31).
Amends [ADR-4581](4581-a-task-works-while-anything-of-it-works.md) (the wake after an operation, the bound of `executing`), [ADR-371](371-stuck-tasks-the-platform-repairs-itself.md) (a resting session with open work) and [ADR-076](076-situation-view-and-attention-categories.md) (rule 6 with the reason `blocked/wake_undelivered`).

- [KONZEPT](../KONZEPT.md): [E-76](../KONZEPT.md#e-76) and [E-88](../KONZEPT.md#e-88) (the hub coordinates, a device does not), [E-66](../KONZEPT.md#e-66) (the hub deletes nothing)
- Deviates from DESIGN.md: no
- Summary: The hub writes the durable ping of a step's end for the newest main session of the task, whoever ended the step and whatever became of the session that asked for it.
  A step that is lost ends within a bound, a wake has at most three attempts, and a wake that reached nobody is stored with its reason and shown on the task.
  No device needs a new version for it.

(Numbered after its pull request, `adr/README.md`.)

## Context

A main session ends its turn while a step of it runs - a test run, a review, a wait for checks, a turn of a subagent - and relies on being woken by its end.
On 2026-12-31 three tasks were found that stood still until somebody wrote to them.

Who woke a task before this change:

- The runner of the session that requested the operation decided the wake and kept it in its own database (`agent_runner.pings.wake`), only for that session, and for an hour.
- The hub knew every end (signal `operation.finished`) and told nobody.
- A session that ended while its step ran was the only one its runner would have told, so the wake was lost with it: when the watchdog ended it, when its agent exited, when its device failed or restarted, and when the task moved.
- The hub repeated the last instruction of a resting session with open work only for two causes (`stalled` in a resume, and `agent_exited`), and never for a resting session whose device failed.
- An operation in `executing` on an online device whose executor was gone never ended, so its task waited for it without a limit.

What the three tasks show:

- `01a2c6b7`: its main session rested for a test run that really ran for 42 minutes.
  No wake was due while it ran, and its end woke the session.
- `01a2c75a`: its main session rested for a test run when the hub ended it `stalled`; a row of attempts stalled after it.
  The run failed for want of a work VM in between, and the session that worked at last was never told.
- `01a2c659`: its main session rested for a subagent when the hub ended it `stalled`.
  The subagent was stopped with it, its test run failed for want of a work VM, and the row of attempts knew of neither.

## Decision

### 1. The hub writes the ping of an operation's end

- In the transaction that ends an operation the hub writes a row of `hub.session_ping` (kind `operation.finished`) for the newest main session of the open task, when a main session of the task requested the operation (`agent_hub.notifications.steps.operation_ended`).
- This is the mechanism of the whiteboard pings: the device finds the row in the section `pings` of its desired state, stores it, wakes the resting session and acknowledges with `ping.delivered`.
  Every runner in use does this already, so no runner changes.
- For the session that requested the operation the ping has the ID the runner gives its own ping, so a device that holds both holds one, and an end that arrives twice writes one.
- The requesting session gets no row of the hub while it works and its runner reported the end: the runner's own ping reaches it with its next tool call.
- When the hub ended the operation itself, no runner tells it, so the session is told also while it works.
- An operation that asks a person, or whose end gives nothing to do (`steps.QUIET`), wakes nobody, as at the runner.

### 2. A session that ended hands its pings on

- The ping for a session that has ended waits, and every new main session of the task takes over the pings no earlier one was told of (`steps.carry`), whoever creates it: the watchdog, a device failure, a prompt or a retry.
- A resting main session that waited for work and is lost for any cause the platform answers for gets an attempt with its last instruction again (`recovery.repeats_open`), no longer for two causes only.
  The successor after a device failure follows the same rule.
- A retired device without another one for the task leaves the task waiting as before ([ADR-1006](1006-retiring-a-device-that-will-not-return.md)); its pings reach the next main session.

### 3. The loss of a step is an end

- The job `operations.expire` ends an operation that has been `executing` for longer than any work of its type takes: 4 hours after the hub received `executing`, and 24 hours for the types that wait for a subagent, a person or an ordered machine (`jobs.LONG_TYPES`).
  It ends `expired` with `timeout`.
- The longest test run takes 88 minutes and a wait for quota at most two hours, so no running work is ended.
- An operation of a failed device ends `failed` with `device_failed`, as before, and now wakes its task.

### 4. A wake has a bounded number of attempts and an end

- The first attempt goes out with the commit.
  The job `notifications.wake_steps` asks again after 2 minutes and after 10 more, while the session neither acknowledged the ping nor began a turn.
- 10 minutes after the third attempt the hub gives up and stores `undelivered` on the ping.
- No attempt counts while the session starts, holds its prompts on purpose (credit, budget, model quota), or while its device is offline; after an hour offline the hub gives up with `device_offline`.
- A task whose wake the hub gave up shows `blocked/wake_undelivered` until its session begins a turn.
- Such a ping stays in the desired state, and the next main session takes it over, so a device that comes back still delivers it.
- Each attempt writes the audit row `session.wake` with its cause (`ended`, `carried`, `missed`, `again`), and giving up writes `session.wake_undelivered` with the reason.

### 5. The safety net for the turns of subagents

- The end of a subagent's turn is told by the runner at once, as before.
- The job looks for a turn that ended at least 3 minutes ago while the parent rested and of which the parent was not told, logs each as a defect of that path (`agent_step_wake_missed_total`) and writes the ping.
- It reads a subagent once after each of its transitions and never again in a later pass; the first pass of a hub process looks back an hour, so a restart loses none.
- A turn the runner still wants to continue after a stop by the model provider is no end when the job reads it; when the runner gives it up later, only the runner tells the parent.
- It leaves out turns a person typed, subagents the parent stopped itself, and those the hub starts again elsewhere.

### 6. No mode and no setting

- Everything above acts for a task without a working mode in a workgroup without a setting, and reads neither to decide a wake.
- A task a person put into the working mode that has a driver of its own is left exactly as it was: that driver wakes it, so no ping, no bound of `executing` and no further repeated instruction applies to it (`sessions.derive.moded_sql`).

## Consequences

- A restart of the hub or of the runner loses no wake: the row is in the database of the hub, and the device finds it again until it acknowledged it.
- Nothing is sent to a session whose step runs.
- There is no feature switch, no change of the contract with the device and no new runner version.
- The hub's supervision ([ADR-1490](1490-the-hub-supervises-unfinished-pull-request-work.md)) does not act on a task with `blocked/wake_undelivered`; its device does not answer.

## Bounds

- The end of an operation adds one read by primary keys and by the task's sessions, and at most one insert and one audit row.
- The job runs every 30 seconds with two statements: the due pings by the partial index `session_ping_due`, and the subagents with a transition since its last pass by `session_child_active`.
  Both run without a lock; it takes the audit lock only when it found one, for at most ten pings and ten subagents.
- A wake that nobody takes ends with its stored reason after 22 minutes on an online device, after an hour on one that is offline, and within 90 minutes on one that comes back in between, each plus one look of at most two minutes and one pass.
  While the session holds its prompts on purpose the wait has no bound of its own: the task shows that reason instead.
- A step that ended costs at most one model turn more: a repeated attempt carries the same ping, the ends that wait together go out with one prompt, and a working session gets no prompt.
- The search for lost operations reads the partial index `operation_executing`.
- A runner wakes a session for a ping for one hour after it stored it; after that the session sees the ping with its next prompt, and the task shows the reason of the hub meanwhile.

## Rollout

- The two migrations add columns and indexes only; the hub before this change neither reads nor writes them.
- Steps that ended before the deployment are not told afterwards, except the turns of subagents within the last hour.
