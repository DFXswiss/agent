# ADR-631: A task moves off a device that is short of room while another device has room

Status: Proposed (2026-12-04)

- [KONZEPT](../KONZEPT.md): [Idee 38](../KONZEPT.md#k-idee-38), [§7 Punkt 6](../KONZEPT.md#k-7-b6), [E-02](../KONZEPT.md#e-02), [E-35](../KONZEPT.md#e-35), [E-50](../KONZEPT.md#e-50)
- Deviates from DESIGN.md: no
- Summary: A task stays bound to one device with its sessions and work VMs, so a device that became short of room after the placement keeps all the load of its tasks while another device is idle. The hub moves a task to a device with room between its turns - its main session is idle or suspended and nothing of the task runs - through a release request the device decides itself under the locks of prompt delivery, of its subagents' instructions and of the task's work VMs (a held lock means busy), moving the session to `stopping` before it lets go; the session's end creates the next session on the device with room, which waits for the final checkpoint. Running turns, jobs, tool calls and operations are never ended for a move. A turn that waits for a work VM is not moved: that - the case of the incident - and the other cases that still wait are named exceptions put to the owner.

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
     up to `WORKVM_QUEUE_SECONDS` (900 s), then answers `timeout`. The guest waits at most `GUEST_MAX` (33 s) for a
     work VM call, so a turn never stays blocked on a start: an implicit start answers `starting` after
     `START_JOIN_SECONDS` (15 s), a `workvm.request` answers `pending` after 20 s, and a call that resumes a stopped VM
     answers the agent "did not answer in time" while the runner's start goes on. After `SLOW_QUEUE_SECONDS` (60 s)
     the runner raises `runner.alert workvm_start_wait` (`workvm/service.py`, `SlowStartAlarm`).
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
- **B. Move the task between its turns** (this decision): the next turn of the task starts on a device with room
  through the paths that exist (an end by the device, then a new main session that waits for the final checkpoint).
  Nothing running is lost.
- **C. Move the task in the middle of a turn** (as ADR-087 does for a failed device): ends the running turn - which by
  then works on with other tools, since the guest stops waiting after 33 s - with its subagents, jobs and operations
  (`end_operations` cancels `test.run`s), and can repeat outward actions of the interrupted turn. Not taken; whether
  a turn that waits for a work VM may be cut this way is open question 1.
- **D. Place a new subagent on another device:** the load of the incident came from subagents of tasks on the busy
  device. But a subagent's instructions, results and end are tied to its parent's device (`agent_runner/subagents/`
  `turns.py` and `controller.py` run there, and the parent's tools read its result there); placing it elsewhere is
  its own decision (open question 4), not taken here.

## Decision (proposed)

This decision requires ADR-626 (#626) for its terms and is implemented after #626 is merged.

### 1. Short and room

Both are derived from the current inputs of the hub only (no history; every hub process judges alike):

- A device is **short** while it is over its bound in #626's terms (`cpu_over`, or the memory warning of
  `Capacity.low`) **and** its VM start queue (VM-QUEUE, `hub.device_vm_queue`, not stale) holds a work start (kind
  `work`) that waits longer than `SLOW_QUEUE_SECONDS`.
- A device **has room for a task** when it is one of the candidates `failover.sweep.target`
  (`agent_hub/failover/sweep.py:203`) judges for the task's main session (the scheduler's candidates with pin, keys
  and credit; each candidate is tested, not only the best one) **and** it is at least one headroom step of #626 below
  its bound **and** its `memory_free_mib` covers the task's work VMs at their sizes (the newest `mem_limit_bytes`
  samples of the task's work VMs) plus everything already booked on it.
- **Booked** on a device is, across all workgroups, every open `release_requested` mark whose target it is (section
  3) and every main session a move created there that has no VM yet. Both writers compute the candidates and their
  room first, without a lock, and then, under the global audit lock (`AUDIT_LOCK`, `agent_hub/audit/chain.py:47`),
  only re-read the bookings and write their mark, so no round and no hub process counts the same room twice:
  - the job takes the audit lock first and the task and session rows `FOR UPDATE SKIP LOCKED`, as `failover.sweep`
    does (it never waits on a row);
  - the prompt path (`agent_hub/tasks/service.py` `add_prompt`) computes the candidates and their room at the start
    of its transaction, before `append_events` (`service.py:501`), which for a prompt already takes the audit lock
    (`agent_hub/events/store.py:344` -> `append_audit`, `agent_hub/audit/chain.py:276`, held until the transaction
    ends); after `lock_task` (`service.py:513`) it only re-reads the bookings and writes the mark under the lock it
    already holds. This is the order `add_prompt` has today, so it adds no new wait; the job never waits on a row.

### 2. What may move

A task moves only when all of this holds; otherwise it stays and its requests keep waiting as today:

- its device is short and another device has room for it (section 1);
- its main session is `idle` or `suspended` (section 4), and no subagent of the task has a turn running - the hub
  sees a subagent's turn late, so the device checks this too when it decides (section 3);
- no operation of the task is `accepted` or `executing` (a `test.run`, a `subagent.request`, a `human.question`,
  ...); no work VM job or tool call of the task runs - only the device knows this and checks it when it decides
  (section 3);
- it is not pinned (ADR-075 section 6), holds no dedicated Mac (ADR-325), and its main session is not the main
  orchestrator's (the exclusions of `suspend_idle`, `agent_runner/prompts/deliver.py:761`);
- the runner does not hold a continuation of the session: a credit or model pause, or a due turn retry, keeps a
  suspended main session to be continued by the runner (`kept_parents`, `agent_runner/subagents/turns.py:90`,
  ADR-093 addendum) - the device checks this when it decides (section 3);
- it has not moved in the last `MOVE_COOLDOWN` (30 minutes; no task swings between two devices).

### 3. The release request: the device decides, then ends, then the hub moves

Today's `control` `stop` is a decision of the hub alone (the session is listed `stopping`, the device has nothing to
refuse, the watchdog ends it `stopped`), and its audit row `session.control` `stop` makes carry-over start nothing.
A move therefore uses a request of its own:

1. The hub sets the mark `release_requested` on the session row (its time and the chosen target; not a state: the
   session keeps its state) and lists it to the device with
   `release: {reason: "device_short", within_s: RELEASE_TIMEOUT}`. While the mark is set, and while the session is
   `stopping` with reason `device_short`, the hub holds back new prompts for the session: `add_prompt` stores them as
   today but creates no session - its branch that creates a new main session at once for a main session in `ENDING`
   (`agent_hub/tasks/service.py:517`, `agent_hub/sessions/derive.py:38`) is switched off for this case, so only the
   end of the session (step 4) creates the next one. It also refuses new operations of the task's sessions with a
   retryable answer that the task is moving.
2. The device decides under, in this order, the `Deliverer.lock` of the main session
   (`agent_runner/prompts/deliver.py:243`, which serialises the delivery of its prompts), the `Turns.lock` of every
   live subagent of the task (`agent_runner/subagents/turns.py:131`, under which an instruction is handed to a child;
   the order of the existing nesting `Turns.lock` then the VM lock, `turns.py:266`) and the per-VM locks of the task's
   work VMs (`WorkVms._lock`, `agent_runner/workvm/manager.py:1648`), never under the device's admission lock
   `slot_lock` (`manager.py:543`). It never waits for one of them: a lock that is held means `busy` at once (the
   `.locked()` idiom of `turns.py:286` and `manager.py:1887`), and so does a start in flight of the task's work VMs
   (`_busy_here`, `manager.py:2133`). It answers `releasing` only when all of this holds at that moment, and `busy`
   otherwise:
   - the exclusions of `suspend_idle` (`deliver.py:761-789`): no terminal attached to the session - read without
     consuming the shared record of attaches (`agent_runner/terminal/attached.py:38` `touched()` empties it for
     `suspend_idle`; the decision keeps a record of its own) - since a person may type a turn there (E-52/E-56); no
     open delivery row (`agent_runner/prompts/queue.py:226` `sessions_with_open_rows`, a prompt typed but not yet
     accepted); not the main orchestrator's session;
   - no session of the task on the device - the main session or a subagent - is `working` or `resuming`, has accepted
     a prompt since the device read the request, or has an instruction waiting to be handed over;
   - no job and no tool call runs in any work VM of the task (a job started with `wait_seconds` 0 runs on after its
     turn);
   - the session is not in `kept_parents` (`turns.py:90`: the runner holds its continuation after a credit or model
     pause or a due turn retry);
   - `within_s` has not passed since the device read the request.
   With `releasing`, still under the locks, it moves the main session to `stopping` with reason `device_short` (the
   Deliverer refuses a session in that state, `ENDED`, `agent_runner/prompts/deliver.py:142`; `Turns` refuses its
   children, `ENDING`, `turns.py:67`; and a typed turn is not taken, `PANE_STATES` has no `stopping`,
   `agent_runner/terminal/requests.py:68` - so no prompt, no instruction and no typed turn starts after the
   decision), marks the task's work VM scopes as leaving (new calls, jobs and starts are
   refused with the message that the task moves), sends `session.release {session_id, outcome: "releasing"}` at once,
   and only then lets go of the locks. `busy` is sent at once as well.
3. Then the device ends the session `stopped` with reason `device_short` (not a `session.control` stop), its
   subagents with it (a child ends with its parent's end, `agent_runner/subagents/controller.py:27`) and the task's
   work VMs as `session_ended`, and uploads the session's final checkpoint as at every end.
4. Every end of a session that carries the mark or is `stopping` with reason `device_short` - the device's
   `stopped`/`device_short`, the watchdog's `stopped`/`stalled` after 600 s (`agent_hub/failover/watchdog.py:69`), or
   a device failure while it is `stopping` (where `failover.successor` makes none,
   `agent_hub/sessions/failover.py:109`), clears the mark and creates at most one next main session (section 4) -
   none for a task that was closed meanwhile or after a person's `session.control` stop of the session, the two
   guards of `carry_over` (`agent_hub/sessions/prompts.py:275` and `:284-291`); its prompts then wait for the next
   follow-up as today. It comes after the session's `ended_at`,
   so `resume_from` names it and the restore waits for its final checkpoint (`agent_runner/contexts/restore.py:451`
   `wait_final`, at most 180 s). Carry-over does not run for these ends: its stop query
   (`agent_hub/sessions/prompts.py:284-291`) also leaves out the reason `device_short`, so there is never a second
   session. `failover.held` is not involved (it serves the successors of failed sessions).
5. The mark stays from the request until such an end (after `releasing`) or until `busy`. Without any answer within
   `RELEASE_TIMEOUT` (60 s) plus the outbox's delivery window (longer when the hint is lost and the device reads the
   request at its 30 s reconcile) the hub clears it, and then, as on `busy`, the held-back prompts are delivered to the
   session as today, the task's operations are accepted again, and the task stays (its cooldown starts). A
   `releasing` or an end with `device_short` that still arrives later (the outbox's delivery has no upper bound) is
   handled like one in time: the end creates the next session with every undelivered prompt; without a stored target
   it goes to the next best device with room, else to the scheduler.

### 4. An idle or suspended main session

The hub job `capacity.rebalance` (every 15 s, like `failover.sweep`) takes the tasks of section 2, longest unused
first, at most `REBALANCE_PER_ROUND` (2) per short device and round, and sends the release request. A prompt that
arrives for such a task sends it right away instead of waiting for the round. At the end of the session (section 3
step 4):

- with undelivered prompts of the released session (held back during the request or while it was `stopping`, or
  handed back after a timeout and not delivered before a late end), the hub creates the next main
  session at once and places it on the stored target after checking its room again, as `sweep.move` places a
  successor on the device `target` chose (`agent_hub/failover/sweep.py:228`) - not through `load.decide`, which
  would not exclude the short device; when the target has no room any more, the next best device with room, and else
  the scheduler as today. It takes all of them in event order and waits for the final checkpoint (`resume_from`);
- without undelivered prompts no session is created (`failover.successor` at `agent_hub/sessions/failover.py:95` is
  not used: it makes none for an idle session with nothing pending, and it is the move off a *failed* device). The task
  shows `idle` with a note that it moved off a busy device; its next follow-up creates the new main session through the
  path that exists after an end by the device (`resume_from`).

A suspended session costs the least to move: no VM of it runs.

### 5. Exceptions to the owner's rule

These still wait while another device has room, and the owner is asked about each (open questions):

- **a turn that waits for a work VM** - the case of the incident of 2026-12-04: the turn goes on with other tools
  while its start waits (the guest stops waiting after 33 s), so it is active, and moving it would cut it (option C,
  open question 1). Its start gets `timeout` after `WORKVM_QUEUE_SECONDS` as today; the task moves at its next idle
  moment;
- a task with any other running turn, job, tool call or operation (section 2): moving would end them;
- a **subagent** whose work VM waits, and a `subagent.request` the parent's device refuses with `capacity_exhausted`
  (the hub retries refused main sessions only, `sessions/retry.py`; such a subagent fails as today);
- a session with a terminal attached (a person works in it), the main orchestrator's session, and a session whose
  continuation the runner holds (`kept_parents`);
- pinned tasks and tasks with a dedicated Mac;
- tasks on an organization's own device when no other device of that organization has room;
- `test.run` VMs, CI VMs and browser VMs: they wait in the same queue, but their owner (a run, a CI job, a browser
  session) is not a task's turn that can restart elsewhere; a test run could be started on another device by the
  platform instead (a separate decision, open question 2).

## Consequences

- An idle or suspended task on a busy device continues on a device with room at its next prompt, without loss beyond
  its work VMs; a busy device sheds its idle tasks while it is short.
- Every prompt to a task that is being moved is held up to `RELEASE_TIMEOUT` plus the outbox's delivery window (and
  the device's 30 s reconcile when the hint is lost) before it is delivered, on the new or the old device.
- A move ends the task's work VMs on the old device: running ones and stopped ones whose disk would otherwise be kept
  for `WORKVM_KEEP_STOPPED_SECONDS` (24 h, 13-work-vm.md); the new device starts new ones. The repositories come back
  from the checkpoint as a fresh checkout with the session's own changes (as after a device failure). The next session
  waits at most 180 s for the final checkpoint (`wait_final`); after that it restores the newest one it has.
- The subagents of a moved task end with the released main session, with their own work VMs: their conversations
  end, and a later `subagent.instruct` to one of them fails; the main agent asks for new ones.
- The case of the incident itself - a turn whose work VM start waits - is not moved by this decision; its start gets
  `timeout` as today. The owner decides whether such a turn may be cut (open question 1).

## Implementation (follow-up pull requests, after #626)

1. Contracts and runner: the release request `release {reason, within_s}` in the device's desired state, the item
   `session.release {session_id, outcome}`, the transition reason `device_short`, the leaving mark of a task's work VM
   scopes; tests: the device answers `busy` with a terminal attached, with an open delivery row, for the orchestrator,
   when a prompt was accepted after the request, while a subagent of the task is `working`, when an instruction
   waiting for a child is handed over during the decision (`Turns.lock`), while a job started with `wait_seconds` 0 or
   a tool call runs, while a lock is held or a start of the task is in flight (never waiting), for a session in
   `kept_parents`; the decision does not consume the record of attaches `suspend_idle` reads; no `releasing` after
   `within_s`; the decision never takes `slot_lock`; after `releasing` a prompt routed late and a terminal attached
   late start no turn (the session is `stopping` before the locks are let go).
2. Hub: the mark `release_requested` with its target, `RELEASE_TIMEOUT`, held-back prompts and refused operations,
   carry-over's stop query leaving out `device_short`, `short` / `room` in #626's terms from VM-QUEUE and the work VM
   samples with every open mark and every moved session without a VM booked under the audit lock, the job
   `capacity.rebalance`, the prompt path of section 4, the next session created by every end of section 3 step 4 on
   the stored target (none for a closed task or after a person's stop), the cooldown; tests: a task closed and a
   session stopped by a person during a release create no next session; a four-device simulation (one short, two
   with room, one pinned) for section 4 in which the second candidate takes a task when the best one is booked; a
   working session, a job, an operation, a waiting subagent, an attached terminal, a held continuation and a
   dedicated Mac each keep the task; `busy` and a timeout deliver the held-back prompt to the old session; a prompt
   during the request starts the new main session at the end, also for a session that never delivered a prompt; a
   follow-up between `releasing` and `stopped` yields exactly one next session, on the target, with `resume_from`;
   the watchdog's `stalled` end and a device failure while `stopping` each clear the mark and create the next
   session; a late `releasing` and a late end after the timeout still create it, with the prompts handed back
   meanwhile; at most one next session per release; two hub processes never book the same room; a prompt path and a
   concurrent transition of the same task do not deadlock; the room is computed before the audit lock is taken, on
   both paths; the next session is placed on the target and waits for the final checkpoint; a task moves at most
   once in 30 minutes.
3. Docs: 02-data-model.md (the mark, the reason), 03-api.md sections 4.6.2, 4.6.3 (held-back prompts, carry-over)
   and 4.6.5, 05-runner.md (delivery and the release), 06-web (the note on the task page), 13-work-vm.md, the runbook
   work-vms.md, and an addendum to ADR-087 (a task now also moves off a device that is short of room).

## Open questions for the owner

1. The case of the incident: may the hub cut a turn whose work VM start waits on a short device (end it and repeat it
   from its checkpoint on a device with room, option C), given that outward actions of the turn may be repeated and its
   subagents and operations end? Or does it wait as today until the task is idle?
2. The other exceptions of section 5: may they keep waiting, or should, for example, a test run start on another
   device?
3. Should the person see a move on the task page beforehand ("Move to a device with room")?
4. Should a new subagent be placed on another device when its parent's device is short (option D)?
