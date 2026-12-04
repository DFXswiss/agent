# ADR-631: A task moves off a device that is short of room while another device has room

Status: Proposed (2026-12-04)

- [KONZEPT](../KONZEPT.md): [Idee 38](../KONZEPT.md#k-idee-38), [§7 Punkt 6](../KONZEPT.md#k-7-b6), [E-02](../KONZEPT.md#e-02), [E-35](../KONZEPT.md#e-35), [E-50](../KONZEPT.md#e-50)
- Deviates from DESIGN.md: no
- Summary: A task stays bound to one device with its sessions and work VMs, so a device that became short of room after the placement keeps all the load of its tasks while another device is idle. The hub moves a task to a device with room only when nothing of the task runs there - its main session is idle or suspended, or its only running turn is blocked in a tool call that waits for the device's queue to start a stopped work VM again - through a release request the device decides itself under the locks of prompt delivery and of the task's work VMs; the device ends the session and seals its final checkpoint first, then the next session starts on the device with room. Running turns, jobs, tool calls and operations are never ended for a move; what cannot move keeps waiting, and these exceptions are named - among them the case of the incident, a new work VM started implicitly while its turn goes on, which is put to the owner.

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
     device it was placed on, for as long as that session is not stopped; an idle main session is suspended after
     `SESSION_IDLE_SECONDS` (1800 s) and its next prompt resumes it on the same device. A follow-up after a stop
     creates a new main session that the scheduler places on any device and that restores the newest checkpoint,
     waiting for the final one of the ended session (`resume_from`, `agent_hub/sessions/device_state.py:55`).
   - A work VM runs on the device of the session that uses it (`/workspace` mirrors the session's workspace, every
     call goes through the session's journal; `agent_runner/workvm/manager.py`). A request waits in the device's queue
     up to `WORKVM_QUEUE_SECONDS` (900 s), then answers `timeout`; an implicit start answers `starting` to its call
     after `START_JOIN_SECONDS` (15 s) and goes on in the background; after `SLOW_QUEUE_SECONDS` (60 s) the runner
     raises `runner.alert workvm_start_wait` (`workvm/service.py`, `SlowStartAlarm`).
   - The hub already learns each device's VM start queue (VM-QUEUE: `agent_runner/admission.py:353` `report`, stored
     in `hub.device_vm_queue`, read by `agent_hub/monitoring/vm_queue.py:26` `queues`): per waiting start its kind,
     `task_id`, `memory_mib`, `since` and the admission's `reason`. And it learns each work VM with its session and
     size from the metric samples (`mem_limit_bytes`, `agent_runner/metrics/outbox.py:174`; migration
     `0012_workvm_metrics`).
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
  through the paths that exist (an end by the device, then a new main session that waits for the final checkpoint).
  Nothing running is lost.
- **C. Move the task in the middle of a turn** (as ADR-087 does for a failed device): ends running subagents, jobs
  and operations (`end_operations` cancels `test.run`s) and can repeat outward actions of the interrupted turn. Not
  taken; section 5 is the one case close to it, and only for a turn that is blocked in a call anyway.

## Decision (proposed)

This decision requires ADR-626 (#626) for its terms and is implemented after #626 is merged.

### 1. Short and room

Both are derived from the current inputs of the hub only (no history; every hub process judges alike):

- A device is **short** while it is over its bound in #626's terms (`cpu_over`, or the memory warning of
  `Capacity.low`) **and** its VM start queue (VM-QUEUE, `hub.device_vm_queue`, not stale) holds a work start (kind
  `work`) that waits longer than `SLOW_QUEUE_SECONDS`.
- A device **has room for a task** when `failover.sweep.target` chooses it for the task's main session **and** it is
  at least one headroom step of #626 below its bound **and** its `memory_free_mib` covers the task's work VMs at their
  sizes (the newest `mem_limit_bytes` samples of the task's work VMs) plus everything already booked on it.
- **Booked** is every open move whose target is that device: the hub stores the chosen target with the session's
  `release_requested` mark (section 3) and counts every open mark in every hub process until it is answered or timed
  out, and a session created by a move counts as a pending placement there (`scheduler/load` counts committed
  pending sessions). So no round and no process counts the same room twice.

### 2. What may move

A task moves only when all of this holds; otherwise it stays and its requests keep waiting as today:

- its device is short and another device has room for it (section 1);
- its main session is `idle` or `suspended` (section 4), or its only running turn is blocked in a tool call that
  waits for a stopped work VM to start again (section 5); no subagent of the task has a turn running - the hub
  sees a subagent's turn late, so the device checks this too when it decides (section 3);
- no operation of the task is `accepted` or `executing` (a `test.run`, a `subagent.request`, a `human.question`,
  ...); no work VM job or tool call of the task runs - only the device knows this and checks it when it decides
  (section 3);
- it is not pinned (ADR-075 section 6), holds no dedicated Mac (ADR-325), and its main session is not the main
  orchestrator's (the exclusions of `suspend_idle`, `agent_runner/prompts/deliver.py:761`);
- it has not moved in the last `MOVE_COOLDOWN` (30 minutes) and not more than `MOVES_PER_HOUR` (2) times in the last
  hour (no task swings between two devices).

### 3. The release request: the device decides, then ends, then the hub moves

Today's `control` `stop` is a decision of the hub alone (the session is listed `stopping`, the device has nothing to
refuse, the watchdog ends it `stopped`), and its audit row `session.control` `stop` makes carry-over start nothing.
A move therefore uses a request of its own:

1. The hub sets the mark `release_requested` on the session row (its time and the chosen target; not a state: the
   session keeps its state) and lists it to the device with
   `release: {reason: "device_short", only_if: "idle" | "blocked", within_s: RELEASE_TIMEOUT}`. While the mark is
   set, the hub holds back new prompts for the session (stored as today) and refuses new operations of the task's
   sessions with a retryable answer that the task is moving.
2. The device decides under the `Deliverer.lock` (`agent_runner/prompts/deliver.py:243`, which serialises the
   delivery of prompts and of a subagent's instructions) of every session of the task on the device, and the per-VM
   locks of the task's work VMs (`WorkVms._lock`), never under the device's admission lock `slot_lock`
   (`agent_runner/workvm/manager.py:543`). It answers `releasing` only when all of this holds at that moment, and
   `busy` otherwise:
   - the exclusions of `suspend_idle` (`deliver.py:761-789`): no terminal attached to the session - read without
     consuming the shared record of attaches (`agent_runner/terminal/attached.py:38` `touched()` empties it for
     `suspend_idle`; the decision keeps a record of its own) - since a person may type a turn there (E-52/E-56); no
     open delivery row (`agent_runner/prompts/queue.py:226` `sessions_with_open_rows`, a prompt typed but not yet
     accepted); not the main orchestrator's session;
   - no session of the task on the device - the main session or a subagent - is `working` or `resuming` or has
     accepted a prompt or an instruction since the device read the request, except for `blocked` the main session's
     one turn whose one tool call in progress waits in the device's queue for a stopped work VM of the task to start
     again (section 5);
   - no job and no other tool call runs in any work VM of the task (a job started with `wait_seconds` 0 runs on after
     its turn);
   - `within_s` has not passed since the device read the request.
   With `releasing` it marks the task's work VM scopes as leaving (new calls, jobs and starts of the task are refused
   with the message that the task moves) and lets go of the locks.
3. Then the device ends the session `stopped` with reason `device_short` (not a `session.control` stop), its
   subagents with it (a child ends with its parent's end, `agent_runner/subagents/controller.py:27`) and the task's
   work VMs as `session_ended`; it uploads the session's final checkpoint, and only after the `stopped` transition and
   the checkpoint are in its outbox it sends the item `session.release {session_id, outcome: "released"}` (or
   `busy` at once).
4. On `released` the hub creates exactly one next main session where section 4 or 5 says, after the session's
   `ended_at`, so `resume_from` names it and the restore waits for its final checkpoint
   (`agent_runner/contexts/restore.py`).
   Carry-over does not run for this end: its stop query (`agent_hub/sessions/prompts.py:283-290`) also leaves out the
   reason `device_short`, so there is never a second session. `failover.held` is not involved (it serves the
   successors of failed sessions).
5. On `busy`, or without an answer within `RELEASE_TIMEOUT` (60 s) plus the outbox's delivery window (longer when the
   hint is lost and the device reads the request at its 30 s reconcile), the mark is cleared, the held-back prompts
   are delivered to the session as today, the task's operations are accepted again, and the task stays (its cooldown
   starts). A `released` that still arrives later is completed like one in time: the move never loses a turn.

### 4. An idle or suspended main session

The hub job `capacity.rebalance` (every 15 s, like `failover.sweep`) takes the tasks of section 2 whose main session
is `idle` or `suspended`, longest unused first, at most `REBALANCE_PER_ROUND` (2) per short device and round, and
sends the release request with `only_if: "idle"`. A prompt that arrives for such a task sends it right away instead of
waiting for the round. On `released`:

- with undelivered prompts of the released session - held back during the request, or handed back after a timeout and
  not delivered before a late `released` - the hub creates the next main session at once; the scheduler places it
  (`load.decide`, which counts it as pending on the device with room), it takes all of them in event order, and it
  waits for the final checkpoint (`resume_from`);
- without undelivered prompts no session is created (`failover.successor` at `agent_hub/sessions/failover.py:95` is
  not used: it makes none for an idle session with nothing pending, and it is the move off a *failed* device). The task
  shows `idle` with a note that it moved off a busy device; its next follow-up creates the new main session through the
  path that exists after an end by the device (`resume_from`).

A suspended session costs the least to move: no VM of it runs.

### 5. A turn of the main session that is blocked in a tool call on a stopped work VM

The one call that blocks a turn for minutes is a `workvm_exec` or `workvm_browse` on a **stopped** work VM: the call
starts it again (`_call_vm` -> `_resume` -> `_queued`, `agent_runner/workvm/manager.py`) and waits inside the call in
the device's queue, up to `WORKVM_QUEUE_SECONDS`. An implicit start of a **new** VM answers its call `starting` after
`START_JOIN_SECONDS` (15 s) and a `workvm.request` answers `pending` after 20 s: their turns go on with other tools,
are active and are not moved (section 6).

The hub reads the VM start queue (section 1): a work start of the task that waits longer than `SLOW_QUEUE_SECONDS`.
It sends the release request with `only_if: "blocked"`, and the device answers `releasing` only while the main
session's one tool call in progress is the call that waits in the queue for that stopped VM, and section 2 holds
otherwise.

On `released` (the waiting start leaves the queue and its call answers that the task continues on another device) the
hub creates the next main session at once on the device with room (booked, section 1). It takes the prompt of the
interrupted turn again first - the session's last accepted prompt is stored as `redeliver_event_id`
(`agent_hub/sessions/failover.py:117`, for this reason too), without a `failovers` entry, so the restore still waits
for the final checkpoint (`resume_from`) - then the undelivered prompts, and it restores that checkpoint.

The turn is repeated from its checkpoint; outward actions it took before the wait (a comment, a push) may be repeated
(open question 1). Without a device with room nothing moves and the start waits as today.

### 6. Exceptions to the owner's rule

These still wait while another device has room, and the owner is asked about each (open questions):

- a task with any other running turn, job, tool call or operation (section 2): moving would end them;
- a turn whose work VM start waits while the turn goes on with other tools (section 5): it is active. This is the case
  of the incident of 2026-12-04 - implicit starts of new work VMs that timed out after 15 minutes - and it stays an
  exception of this decision (open question 2);
- a **subagent** whose work VM waits: its instruction is not a prompt event and has no `redeliver_event_id`, so a move
  would lose it; and a `subagent.request` the parent's device refuses with `capacity_exhausted` (the hub retries
  refused main sessions only, `sessions/retry.py`; such a subagent fails as today);
- a session with a terminal attached (a person works in it), and the main orchestrator's session;
- pinned tasks and tasks with a dedicated Mac;
- tasks on an organization's own device when no other device of that organization has room;
- `test.run` VMs, CI VMs and browser VMs: they wait in the same queue, but their owner (a run, a CI job, a browser
  session) is not a task's turn that can restart elsewhere; a test run could be started on another device by the
  platform instead (a separate decision).

## Consequences

- An idle or suspended task on a busy device continues on a device with room at its next prompt, without loss beyond
  its work VMs.
- Every prompt to a task that is being moved is held up to `RELEASE_TIMEOUT` plus the outbox's delivery window (and
  the device's 30 s reconcile when the hint is lost) before it is delivered, on the new or the old device.
- A move ends the task's work VMs on the old device: running ones and stopped ones whose disk would otherwise be kept
  for `WORKVM_KEEP_STOPPED_SECONDS` (24 h, 13-work-vm.md); the new device starts new ones. The repositories come back
  from the checkpoint as a fresh checkout with the session's own changes (as after a device failure).
- The subagents of a moved task end with the released main session, with their own work VMs: their conversations
  end, and a later `subagent.instruct` to one of them fails; the main agent asks for new ones.
- A main session whose turn is blocked in a call on a stopped work VM continues within a few minutes on another
  device (the session start and the checkpoint restore included) instead of failing after 15 minutes, at the cost of
  being repeated from its checkpoint.
- The case of the incident itself - an implicit start of a new work VM while the turn goes on - is not moved by this
  decision; its turn gets the start's `timeout` as today. The owner decides whether such a turn may be cut (open
  question 2).

## Implementation (follow-up pull requests, after #626)

1. Contracts and runner: the release request `release {reason, only_if, within_s}` in the device's desired state, the
   item `session.release {session_id, outcome}`, the transition reason `device_short`, the leaving mark of a task's
   work VM scopes; tests: `idle` answers `busy` with a terminal attached, with an open delivery row, for the
   orchestrator, when a prompt was accepted after the request, while a subagent of the task is `working` or accepted
   an instruction, while a job started with `wait_seconds` 0 or a tool call runs; the decision does not consume the
   record of attaches `suspend_idle` reads; `blocked` answers `releasing` only for a call that waits to start a
   stopped VM and `busy` once the start got its slot; no `releasing` after `within_s`; the decision never takes
   `slot_lock`; the `stopped` transition and the final checkpoint are in the outbox before `released`.
2. Hub: the mark `release_requested` with its target, `RELEASE_TIMEOUT`, held-back prompts and refused operations,
   carry-over's stop query leaving out `device_short`, `short` / `room` in #626's terms from VM-QUEUE and the work VM
   samples with every open mark booked, the job `capacity.rebalance`, the prompt path of section 4, the move of
   section 5 with `redeliver_event_id` and `resume_from`, cooldown and limit per task; tests: a three-device
   simulation (one short, one with room, one pinned) for sections 4 and 5; a working session, a job, an operation, a
   waiting subagent, an attached terminal and a dedicated Mac each keep the task; `busy` and a timeout deliver the
   held-back prompt to the old session; a prompt during the request starts the new main session on `released`, also
   for a session that never delivered a prompt; a late `released` still creates the next session with the prompts
   handed back meanwhile; exactly one next session per release; open marks spread moves over targets across rounds
   and processes; the next session waits for the final checkpoint; a task moves at most twice an hour.
3. Docs: 02-data-model.md (the mark, the reason), 03-api.md sections 4.6.2, 4.6.3 (held-back prompts, carry-over)
   and 4.6.5, 05-runner.md (delivery and the release), 06-web (the note on the task page), 13-work-vm.md, the runbook
   work-vms.md, and an addendum to ADR-087 (a task now also moves off a device that is short of room).

## Open questions for the owner

1. Is the restart of a blocked turn from its checkpoint (section 5) acceptable, given that outward actions before the
   wait may be repeated and the slots of its operations are freed? Or should such a turn rather wait for its device?
2. The exceptions of section 6: may they keep waiting? In particular the case of the incident - a turn that goes on
   while its new work VM waits: may the hub cut such a turn (end it and repeat it from its checkpoint on a device with
   room), or does it wait? And should, for example, a test run start on another device?
3. Should the person see a move on the task page beforehand ("Move to a device with room")?
