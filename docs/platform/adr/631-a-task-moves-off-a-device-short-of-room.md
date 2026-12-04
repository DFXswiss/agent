# ADR-631: A task moves off a device that is short of room while another device has room

Status: Proposed (2026-12-04)

- [KONZEPT](../KONZEPT.md): [Idee 38](../KONZEPT.md#k-idee-38), [§7 Punkt 6](../KONZEPT.md#k-7-b6), [E-02](../KONZEPT.md#e-02), [E-35](../KONZEPT.md#e-35), [E-50](../KONZEPT.md#e-50)
- Deviates from DESIGN.md: no
- Summary: A task stays bound to one device with its sessions and work VMs, so a device that became short of room after the placement keeps all the load of its tasks while another device is idle. The hub moves a task to a device with room only when nothing of the task is running there - between turns, or while the task's only running turn waits for a work VM - after the old device has confirmed the stop; the next session starts on the new device from the newest checkpoint through the paths that exist. Running turns, jobs and operations are never ended for a move; what cannot move yet keeps waiting, and the exceptions are named.

The owner (2026-12-04, passed on by a person): no task may wait for a VM while another device has room. (Numbered after
its pull request, `adr/README.md`.)

## Context

Observed on 2026-12-04 at 16:30 UTC: one platform device had a load of 48.6 on 36 cores and, within the quarter of an
hour before, twelve work VM starts that ended with "No capacity for a work VM became free in time" after waiting in its
queue; another platform device at the same time had a load of 16 and 52 free slots.

What the code does today:

1. **New placements follow the room.** The scheduler (`agent_hub/scheduler/core.py`, ADR-471 rule E-50) orders the
   devices by the capacity warning `Capacity.low` (CPU load over the admission's bound, or less than 10 % of the RAM
   above the reserve free, where `memory_free_mib` already subtracts the RAM of the work VMs waiting in the queue,
   `agent_runner/vm/capacity.py`) and then by the free RAM. Open pull request #626 (ADR-626) replaces that order with
   the CPU load relative to the bound plus a headroom step and counts the starts in flight. Either way a *new* task
   does not go to the busy device while another one has room.
2. **Everything else of a task stays where its main session is.**
   - A subagent is created on its parent's device (`agent_hub/operations/children.py`: `parent.device_id`).
   - A follow-up prompt goes to the task's current main session (`agent_hub/sessions/prompts.py`, routing), on the
     device it was placed on, for as long as that session is not stopped. A follow-up after a stop creates a new main
     session that the scheduler places on any device and that restores the newest checkpoint
     (`agent_hub/sessions/device_state.py`).
   - A work VM runs on the device of the session that uses it (`/workspace` mirrors the session's workspace, every
     call goes through the session's journal; `agent_runner/workvm/manager.py`). A request waits in the device's queue
     up to `WORKVM_QUEUE_SECONDS` (900 s), then answers `timeout`; after `SLOW_QUEUE_SECONDS` (60 s) the runner raises
     `runner.alert workvm_start_wait` (`workvm/service.py`, `SlowStartAlarm`).
3. **A task moves only when its device failed** (ADR-087, `agent_hub/failover/sweep.py`), to the device
   `failover.sweep.target` chooses (the scheduler's candidates: an own device only within its organization, the pin,
   the keys including the owner's credential key, the credit).

So a device that was the best choice at placement time keeps every later subagent, work VM and prompt of its tasks.
When several of them start subagents and work VMs at once (A38 runs with review subagents), the device runs far above
its bound while another device is idle, and sessions wait 15 minutes for a work VM that never comes.

## Options

- **A. Remote work VM:** a session on one device gets its work VM on another. The mirror of `/workspace`, the journal
  of the calls and the SSH path of every tool call would cross devices; each device would have to reach and trust the
  others. Large and a new trust boundary; not now.
- **B. Move the task when nothing of it runs** (this decision): the next turn of the task starts on a device with room
  through the paths that exist (stop, then a new main session from the newest checkpoint). Nothing running is lost.
- **C. Move the task in the middle of a turn** (as ADR-087 does for a failed device): ends running subagents, jobs
  and operations (`end_operations` cancels `test.run`s) and can repeat outward actions of the interrupted turn. Not
  taken; see section 5 for the one case close to it.

## Decision (proposed)

### 1. Short and room

Both are derived from the current inputs of the scheduler only (no history in the hub; two hubs judge alike):

- A device is **short** while its capacity report is over the bound in #626's terms (`cpu_over`, or the memory
  warning of `Capacity.low`) **and** something waits there: the new optional heartbeat counter `workvm_waiting` (the
  work VM requests in its queue, any scope) is above 0.
- A device **has room for a task** when `failover.sweep.target` chooses it for the task's main session **and** it is
  at least one headroom step of #626 below its bound **and** its `memory_free_mib`, less what the moves already booked
  on it this round, covers the task's work VMs at their sizes. The sizes come from the new optional heartbeat field
  `workvm_tasks` (`{task_id: memory_mib}` of the task's live work VMs on the device; the hub keeps no row per work VM,
  migration `0012_workvm_metrics`).
- Each move is booked on its target like a placement (`scheduler/reschedule.booked`, plus the work VM RAM it brings),
  so several moves in one round and from several short devices never pile onto one target.

### 2. What may move

A task moves only when all of this holds; otherwise it stays and its requests keep waiting as today:

- its device is short and another device has room for it (section 1);
- no session of the task has a turn running (`working`, `resuming`, a start state) - except the one case of section 5;
- no work VM job of the task runs and no operation of the task is `accepted` or `executing` (a `test.run`, a
  `subagent.request`, a `human.question`, ...);
- it is not pinned (ADR-075 section 6) and holds no dedicated Mac (ADR-325);
- it has not moved in the last `MOVE_COOLDOWN` (30 minutes) and not more than `MOVES_PER_HOUR` (2) times in the last
  hour (no task swings between two devices).

### 3. Between turns (the common case)

The hub job `capacity.rebalance` (every 15 s, like `failover.sweep`) takes the tasks of section 2 whose main session
is `idle`, longest idle first, at most `REBALANCE_PER_ROUND` (2) per short device and round:

1. The hub asks the device to stop the main session and the task's idle subagents (`control` `stop` with the new
   reason `device_short`; the device ends them `stopping` -> `stopped`, its work VMs go with them as `session_ended`).
2. No successor is created (`failover.successor` is not used: it makes none for an idle session with nothing pending,
   and it is the move off a *failed* device). The task shows `idle` with a note that it moved off a busy device.
3. The next follow-up creates a new main session through the path that exists after a stop: the scheduler places it
   (on a device with room) and it restores the newest checkpoint.

**Fence:** the device is online and its outbox may lag. If the device reports a delivered prompt (`working`) for the
session before it confirms the stop, the stop is not sent on (the device refuses a stop of a working session with
reason `device_short`) and the task stays; nothing is moved while the device has not confirmed `stopped`. A follow-up
that arrives between the hub's request and the device's confirmation is routed by the rule that exists for a session
that ends: it waits and goes to the next main session (carry-over, `sessions/prompts.py`), which the confirmation
creates at once - on the device with room.

### 4. A follow-up to an idle task on a short device

When a prompt arrives for an idle task that section 2 allows to move, the prompt's transaction starts section 3 for
it right away (instead of waiting for the next round of the job): the prompt waits until the device confirmed the
stop and then starts the new main session on the device with room. If the device reports `working` first, the prompt
is delivered there as today.

### 5. A turn that waits for a work VM

The runner never answers a waiting request early. It keeps it in its queue and reports the item
`workvm.waiting {session_id, waited_s}` once the request waited `SLOW_QUEUE_SECONDS` (the moment it raises
`workvm_start_wait` today). The hub moves the task only when that waiting turn is the task's only running turn, no job
and no other operation of the task runs (section 2 otherwise), and another device has room. Then:

- the hub asks the device to stop the main session with `device_short`; the waiting request ends with the session
  (its `workvm_exec` / `workvm.request` answers that the task continues on another device);
- after the confirmed stop the hub creates the next main session on the device with room, which takes the prompt of
  the interrupted turn again first (the rule `redeliver_event_id` of ADR-087 section 3, stored for this reason too)
  and restores the newest checkpoint.

The turn is repeated from its checkpoint; outward actions it took before the wait (a comment, a push) may be repeated
(open question 1). Without a device with room nothing moves and the request waits as today.

### 6. Exceptions to the owner's rule

These still wait while another device has room, and the owner is asked about each (open questions):

- a task with any other running turn, job or operation (section 2): moving would end them;
- pinned tasks and tasks with a dedicated Mac;
- tasks on an organization's own device when no other device of that organization has room;
- `test.run` VMs, CI VMs and browser VMs: they wait in the same queue, but their owner (a run, a CI job, a browser
  session) is not a task's turn that can restart elsewhere; a test run could be started on another device by the
  platform instead (a separate decision).

## Consequences

- An idle task on a busy device continues on a device with room at its next prompt, without loss beyond its work VMs.
- A move ends the task's work VMs on the old device: running ones and stopped ones whose disk would otherwise be kept
  for `WORKVM_KEEP_STOPPED_SECONDS` (24 h, 13-work-vm.md); the new device starts new ones. The repositories come back
  from the checkpoint as a fresh checkout with the session's own changes (as after a device failure).
- A turn that waits for a work VM continues within about a minute on another device instead of failing after 15
  minutes, at the cost of being repeated from its checkpoint.

## Implementation (follow-up pull requests)

1. Contracts and runner: heartbeat `workvm_waiting` and `workvm_tasks`, the item `workvm.waiting`, the stop reason
   `device_short` (refused for a working session except on the hub's section-5 request); tests: a waiting request is
   reported once after `SLOW_QUEUE_SECONDS` and never answered early; the stop is refused for a working session.
2. Hub: `short` / `room` in #626's terms with booking, the job `capacity.rebalance`, the prompt path of section 4, the
   move of section 5 with `redeliver_event_id`, cooldown and limit per task; tests: a three-device simulation (one
   short, one with room, one pinned) for sections 3-5; a working, a job, an operation and a dedicated Mac each keep
   the task; the fence (a `working` report before the stop's confirmation keeps the task); bookings spread moves over
   targets; a task moves at most twice an hour.
3. Docs: 03-api.md sections 4.6.2 and 4.6.5, 13-work-vm.md, the runbook work-vms.md.

## Open questions for the owner

1. Is the restart of a waiting turn from its checkpoint (section 5) acceptable, given that outward actions before the
   wait may be repeated and the slots of its operations are freed? Or should such a turn rather wait for its device?
2. The exceptions of section 6: may they keep waiting, or should, for example, a test run start on another device?
3. Should the person see a move on the task page beforehand ("Move to a device with room")?
