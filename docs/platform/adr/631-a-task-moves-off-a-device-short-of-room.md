# ADR-631: A task moves off a device that is short of room while another device has room

Status: Proposed (2026-12-04)

- [KONZEPT](../KONZEPT.md): [Idee 38](../KONZEPT.md#k-idee-38), [§7 Punkt 6](../KONZEPT.md#k-7-b6), [E-02](../KONZEPT.md#e-02), [E-35](../KONZEPT.md#e-35), [E-50](../KONZEPT.md#e-50)
- Deviates from DESIGN.md: no
- Summary: A task stays bound to one device with its sessions and work VMs, so a device that became short of room after the placement keeps all the load of its tasks while another device is idle. The hub moves a task to a device with room only when nothing of the task is running there - between turns, or while the main session's turn, the task's only running one, waits for a work VM - through a release request the device answers itself (`released` only while that condition still holds there); the next session starts on the new device from the newest checkpoint through the paths that exist. Running turns, jobs and operations are never ended for a move; what cannot move yet keeps waiting, and the exceptions are named.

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
- A move of section 5 starts the next session at once and is booked on its target like a placement
  (`scheduler/reschedule.booked`, plus the work VM RAM it brings), so several moves in one round and from several
  short devices never pile onto one target. A move of sections 3 and 4 starts nothing at once and books nothing:
  "room" is only its condition, and the later placement of the next session is protected by #626's counting of the
  starts in flight.
- This decision requires ADR-626 (#626) for its terms; it is implemented after #626 is merged.

### 2. What may move

A task moves only when all of this holds; otherwise it stays and its requests keep waiting as today:

- its device is short and another device has room for it (section 1);
- no session of the task has a turn running (`working`, `resuming`, a start state) - except the one case of section 5;
- no work VM job or tool call of the task runs - only the device knows this and checks it when it answers the release
  request (section 3) - and no operation of the task is `accepted` or `executing` (a `test.run`, a
  `subagent.request`, a `human.question`, ...);
- it is not pinned (ADR-075 section 6) and holds no dedicated Mac (ADR-325);
- it has not moved in the last `MOVE_COOLDOWN` (30 minutes) and not more than `MOVES_PER_HOUR` (2) times in the last
  hour (no task swings between two devices).

### 3. The release request: the device decides, the hub waits for its answer

Today's `control` `stop` is a decision of the hub alone (the session is listed `stopping`, the device has nothing to
refuse, the watchdog ends it `stopped`), and its audit row `session.control` `stop` makes carry-over start nothing.
A move therefore uses a request of its own:

- The hub marks the session `release_requested` (a new hub-side mark on the session row with its time, not a state:
  the session keeps its state and the device list shows it) and lists it to the device with
  `release: {reason: "device_short", only_if: "idle" | "waiting:<request id>", within_s: RELEASE_TIMEOUT}`.
- While the mark is set, the hub holds back new prompts for the session (they are stored as today and wait).
- The device is the only source of what runs there (the hub keeps no job rows): it answers with an outbox item
  `session.release {session_id, outcome}`, deciding under the lock that serialises the session's prompt delivery and
  typed turns (E-52) **and** the work VM manager's lock, both held until the session is ended, so no prompt is
  accepted and no turn starts between the check and the end:
  - `released` only while the condition holds at that moment: for `idle` the main session has no turn running, has
    accepted no prompt since it read the request, **and** no job and no tool call runs in any work VM of the task (a
    job started with `wait_seconds` 0 runs on after its turn); for `waiting:<id>` exactly that request is still queued
    and no job of the task runs. It then ends the
    session `stopped` with reason `device_short`; its work VMs go with it as `session_ended`, and its subagents end
    with it (a child ends with its parent's end, `agent_runner/subagents/controller.py:27`), with their own VMs;
  - `busy` otherwise, and always once `within_s` seconds have passed since the device read the request: the device
    never releases after its deadline, so a late `released` cannot cross the hub's timeout.
- `released`: the transaction that records it creates **exactly one** next main session (sections 4 and 5 say which);
  carry-over is not run for this end (`agent_hub/sessions/prompts.py:269` `carry_over`, and `failover.held` at
  `agent_hub/sessions/failover.py:50`, skip the reason `device_short`), so there is never a second one. The
  transition `stopped`/`device_short` is not a `session.control` stop.
- `busy`, or no answer within `RELEASE_TIMEOUT` (60 s) plus the outbox's delivery window: the mark is cleared, the
  held-back prompts are delivered to the session as today, and the task stays (its cooldown starts, section 2). A
  `released` that still arrives later (the device clock ran slow) is completed by the hub all the same, like an
  answer in time: the move never loses a turn.

### 4. Between turns (the common case)

The hub job `capacity.rebalance` (every 15 s, like `failover.sweep`) takes the tasks of section 2 whose main session
is `idle`, longest idle first, at most `REBALANCE_PER_ROUND` (2) per short device and round, and sends the release
request with `only_if: "idle"` (section 3). On `released`:

1. With undelivered prompts of the released session - held back during the request, or handed back to it after a
   timeout and not delivered before a late `released` - the transaction that records `released` creates the one next
   main session at once, placed by the scheduler (on a device with room), taking all of them in event order and
   restoring the newest checkpoint, whether or not the released session ever delivered a prompt (one started at the
   terminal, E-56, may not have).
2. Without undelivered prompts no session is created (`failover.successor` at `agent_hub/sessions/failover.py:95` is not
   used: it makes none for an idle session with nothing pending, and it is the move off a *failed* device). The task
   shows `idle` with a note that it moved off a busy device; its next follow-up creates the new main session through
   the path that exists after an end by the device (`resume_from`, `agent_hub/sessions/device_state.py:55`).

When a prompt arrives for an idle task that section 2 allows to move, the prompt's transaction sends the release
request right away instead of waiting for the next round; the prompt is held back until the answer and goes to the
new main session on `released`, or to the old one on `busy`.

The task's subagents end with the released main session (section 3); that is why section 2 requires them to hold no
turn.

### 5. A turn of the main session that waits for a work VM

The runner never answers a waiting request early. It keeps it in its queue and reports the item
`workvm.waiting {session_id, request_id, waited_s}` once the request waited `SLOW_QUEUE_SECONDS` (the moment it raises
`workvm_start_wait` today). The hub moves the task only when the waiting session is the **main session**, its turn is
the task's only running turn, no job and no other operation of the task runs (section 2 otherwise), and another device
has room. Then:

- the hub sends the release request with `only_if: "waiting:<request id>"` (section 3). The device answers `released`
  only while exactly that request is still queued and no job of the task runs - checked under the queue's lock at the
  moment of the answer - and ends the waiting request with the session (its `workvm_exec` / `workvm.request` answers
  that the task continues on another device); a request that got its slot meanwhile, or a job that started, makes the
  answer `busy`, and nothing is ended;
- on `released` the transaction that records it creates the one next main session on the device with room at once
  (booked, section 1), which takes the prompt of the interrupted turn again first (the rule `redeliver_event_id` of
  ADR-087 section 3, `agent_hub/sessions/failover.py:117`, stored for this reason too), then any held-back prompts,
  and restores the newest checkpoint.

The turn is repeated from its checkpoint; outward actions it took before the wait (a comment, a push) may be repeated
(open question 1). Without a device with room nothing moves and the request waits as today.

### 6. Exceptions to the owner's rule

These still wait while another device has room, and the owner is asked about each (open questions):

- a task with any other running turn, job or operation (section 2): moving would end them;
- a **subagent** whose work VM waits: its instruction is not a prompt event and has no `redeliver_event_id`, so a move
  would lose it; it waits, and so does a `subagent.request` the parent's device refuses with `capacity_exhausted`
  (the hub retries refused main sessions only, `sessions/retry.py`; such a subagent fails as today);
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
- A turn of the main session that waits for a work VM continues within a few minutes on another device (the session
  start and the checkpoint restore included) instead of failing after 15 minutes, at the cost of being repeated from
  its checkpoint.
- The idle subagents of a moved task end with the released main session, with their own work VMs: their
  conversations end, and a later `subagent.instruct` to one of them fails; the main agent asks for new ones.

## Implementation (follow-up pull requests, after #626)

1. Contracts and runner: heartbeat `workvm_waiting` and `workvm_tasks`, the item `workvm.waiting`, the release request
   `release {reason, only_if, within_s}` in the device's desired state and the item `session.release {session_id, outcome}`,
   the transition reason `device_short`; tests: a waiting request is reported once after `SLOW_QUEUE_SECONDS` and
   never answered early; `only_if: "idle"` answers `busy` when a prompt was delivered first, when a prompt or a typed
   turn arrives while the device decides (both serialised with the decision), and while a job started
   with `wait_seconds` 0 or a tool call runs in any work VM of the task; `only_if: "waiting:<id>"` answers `busy` when
   the request got its slot or a job started, checked under the manager's lock; no `released` after `within_s`.
2. Hub: the mark `release_requested` with `RELEASE_TIMEOUT`, held-back prompts, `device_short` treated by carry-over
   and `failover.held` as an end by the device, `short` / `room` in #626's terms with booking for section 5, the job
   `capacity.rebalance`, the prompt path of section 4, the move of section 5 with `redeliver_event_id`, cooldown and
   limit per task; tests: a three-device simulation (one short, one with room, one pinned) for sections 4 and 5; a
   working session, a job, an operation, a waiting subagent and a dedicated Mac each keep the task; `busy` and a
   timeout deliver the held-back prompt to the old session; a prompt that arrives during the request starts the new
   main session on `released`, also for a session that never delivered a prompt; a late `released` after the timeout
   still creates the next session and it takes the prompts handed back meanwhile (section 5 with the redelivery); exactly one next session per release (carry-over
   skipped); section-5 moves spread over targets by booking; a task moves at most twice an hour.
3. Docs: 03-api.md sections 4.6.2 and 4.6.5, 13-work-vm.md, the runbook work-vms.md.

## Open questions for the owner

1. Is the restart of a waiting turn from its checkpoint (section 5) acceptable, given that outward actions before the
   wait may be repeated and the slots of its operations are freed? Or should such a turn rather wait for its device?
2. The exceptions of section 6: may they keep waiting, or should, for example, a test run start on another device?
3. Should the person see a move on the task page beforehand ("Move to a device with room")?
