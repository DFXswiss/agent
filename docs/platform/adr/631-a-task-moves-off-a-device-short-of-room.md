# ADR-631: A task moves off a device that is short of room while another device has room

Status: Accepted (2026-12-04, decided by the orchestrator on the owner's rule)
Amended by [ADR-1452](1452-all-work-symmetric-across-eligible-runners.md) (2026-12-16, rule E-71 as changed): the targets of a move are tried in the occupancy order, and a child stays with its parent only while the parent's device is as little occupied as the best other candidate (section 7).
The job `capacity.rebalance` also moves idle main sessions for balance through this release protocol, with its locks and cooldown (ADR-1452 section 6).
Superseded in part by [ADR-538](538-a-runner-is-only-hardware.md) (2026-12-03, rule E-62): §7 with addendum item 5 and §8 - with the last steps of P7 the prompt of a remote child, each instruction and the child's answer are sealed between the parent's guest and the child's guest, so neither runner builds or reads them and the runners hand them over as ciphertext,
and the workspace copy of a handed-over test run and the head archive of a handed-over CI check are no longer sealed or opened by a runner with the workgroup key: the session's guest seals the copy to the guest of the run's VM, the log is sealed by the central executor, and where the head archive of a CI check is opened for the CI VM is placed with the inventory of P7 (§4a).
Which device runs the child, the run or the check stays as decided here.
Until then this decision holds as written.
The open point of the addendum of 2026-12-12 is decided by rule [E-92](../KONZEPT.md#e-92) (2026-12-19, [ADR-1774](1774-every-vm-is-self-contained-and-placed-independently.md)): the binding of a test run to its session's device is not accepted, a test run moves to a device with room without a copy at the hub, and moving a task is no way to place one of its VMs; the withdrawal of section 8 stays.
Corrected by the owner's sharpening of [E-78](../KONZEPT.md#e-78) point 6 of 2026-12-22 (ADR-2020 D-2020-14): where this text puts a work VM, a test run or a CI check on the device of its session or controller, it describes today's state, an open deviation, never a rule.
That holds for "A work VM runs on the device of the session that uses it", for a child that "always stays on the parent's device" and for the addendum of 2026-12-12; packages ML-17 to ML-20 of [runner-host-inventory.md](../runner-host-inventory.md) end it.
Amended by [ADR-3028](3028-a-new-session-joins-a-running-session-vm-of-its-program.md) (2026-12-26): sections 1 and 7, a child that joins a running session VM of its workgroup and program needs no room of the device and books nothing there; the others book the new VMs they need together.
Amended by [ADR-1284](1284-the-least-strained-device-first.md) decision 6 (2026-12-15, the owner's rule that a bug fix never sits behind a switch): the hub switch `AGENT_HUB_CAPACITY_MOVE` is removed, and everything this decision puts behind it is always on.
Amended by [ADR-820](820-a-device-decides-nothing.md) (2026-12-21, rule E-76, work package WP-00): the idle time of a session (`SESSION_IDLE_SECONDS`), the queue time of a work VM (`WORKVM_QUEUE_SECONDS`) and the time a stopped work VM is kept (`WORKVM_KEEP_STOPPED_SECONDS`) are the hub's `idle.session_s`, `queue.workvm_s` and `idle.workvm_keep_stopped_s`, sent in the device state's `decisions`.
Amended by [ADR-5898](5898-a-vm-leaves-nothing-and-a-session-lies-centrally.md) step 3 (2027-01-02): no stopped work VM is kept any more, so the keep time is gone and a move finds no stopped one.

- [KONZEPT](../KONZEPT.md): [Idee 38](../KONZEPT.md#k-idee-38), [§7 Punkt 6](../KONZEPT.md#k-7-b6), [E-02](../KONZEPT.md#e-02), [E-35](../KONZEPT.md#e-35), [E-50](../KONZEPT.md#e-50)
- Deviates from DESIGN.md: no
- Summary: A task stays bound to one device with its sessions and work VMs, so a device that became short of room after the placement keeps all the load of its tasks while another device is idle.
  The hub moves a task to a device with room: between its turns through a release request the device decides itself under the locks of prompt delivery, of its subagents' instructions and of the task's work VMs;
  and in the middle of a turn that waits for a work VM when that turn has had no effect outside the platform yet (no operation other than a read, no work VM command, no browser action), by cutting the turn and repeating it from the final checkpoint on the device with room (a final checkpoint above `AGENT_HUB_CONTEXT_MAX_OBJECT_BYTES`, 32 MiB by default since the ADR-111 addendum of 2026-12-08,
  stays on the old device; the session then continues from the newest checkpoint the hub holds, an earlier one, so the work after it is lost, or, without one, by the reported emergency path).
  A turn that had such an effect runs to its end and the task moves then, so nothing is ever done twice.
  A new subagent starts on a device with room when its parent's device has none, and a test run starts on a device with room.
  Only what is bound to its device technically still waits, each case with its reason.
  The task page shows a move afterwards.

The owner (2026-12-04, passed on by a person): no task may wait for a VM while another device has room.
The four
questions this decision left open were decided on 2026-12-04 by the orchestrator on that rule (section "Decisions of
2026-12-04").
(Numbered after its pull request, `adr/README.md`.)

## Context

Observed on 2026-12-04 at 16:30 UTC: one platform device had a load of 48.6 on 36 cores and, within the quarter of an
hour before, twelve work VM starts that ended with "No capacity for a work VM became free in time" after waiting in its
queue; another platform device at the same time had a load of 16 and 52 free slots.

What the code did on 2026-12-04 (since [ADR-819](819-one-load-score-per-device.md), 2026-12-08, new placements follow the device's load score and no
longer the capacity warning or the free RAM; see the note in section 1):

1. **New placements follow the room.**
   The scheduler (`agent_hub/scheduler/core.py`, ADR-471 rule E-50) orders the
   devices by the capacity warning `Capacity.low` (CPU load over the admission's bound, or less than 10 % of the RAM
   above the reserve free once the work VMs waiting in the queue have their RAM - `Capacity.host_free_mib`,
   `memory_free_mib` less `memory_queued_mib` since CAPACITY-STATE, `agent_runner/vm/capacity.py`) and then by that
   free RAM.
   Open pull request #626 (ADR-626) replaces that order with
   the CPU load relative to the bound plus a headroom step and counts the starts in flight.
   Either way a *new* task
   does not go to the busy device while another one has room.

   *Amended by [ADR-626](626-placement-follows-cpu-load.md): the last resort and a device catching up still go
   last (the first two keys, as before; since the note below a device whose work starts wait stands between them), then a device over its CPU bound with its starts in flight (`Candidate.cpu_over`), then a
   device short of memory (`Capacity.memory_short`, the memory reasons of `Capacity.reasons`), then the CPU headroom
   step and the RAM step.
   "Busy" in this ADR's terms (section 1) is `cpu_over` or `Capacity.memory_short`, and a new
   task avoids a busy device only among the devices that are not the last resort and not catching up: when the only
   other device with room is one of those, the busy device still takes it.
   The steps of ADR-626 are measured from the
   best device, not from the bound.*

   *Note of 2026-12-07: between the last resort and the catch-up the scheduler now also ranks a device whose VM start
   queue holds a work start that had waited longer than 60 s (`work_waits`) after every other device with room
   ([ADR-471](471-platform-devices-serve-every-organization.md) addendum of 2026-12-07), so a new task avoids a busy
   device only among the devices that are not the last resort, whose work starts do not wait and that are not
   catching up.
   It only reorders new placements until this decision moves tasks.*
2. **Everything else of a task stays where its main session is.**
   - A subagent is created on its parent's device (`agent_hub/operations/children.py`: `parent.device_id`).
   - A follow-up prompt goes to the task's current main session (`agent_hub/sessions/prompts.py`, routing), on the
     device it was placed on, for as long as that session is not stopped; an idle main session is suspended after
     `SESSION_IDLE_SECONDS` (1800 s) and its next prompt resumes it on the same device.
     A follow-up after a stop
     creates a new main session that the scheduler places on any device and that restores the newest checkpoint,
     waiting for the final one of the ended session (`resume_from`, `agent_hub/sessions/device_state.py:55`).
   - A work VM runs on the device of the session that uses it (`/workspace` mirrors the session's workspace, every
     call goes through the session's journal; `agent_runner/workvm/manager.py`).
     A request waits in the device's queue
     up to `WORKVM_QUEUE_SECONDS` (900 s), then answers `timeout`.
     The guest waits at most `GUEST_MAX` (33 s) for a
     work VM call, so a turn never stays blocked on a start: an implicit start answers `starting` after
     `START_JOIN_SECONDS` (15 s), a `workvm.request` answers `pending` after 20 s, and a call that resumes a stopped VM
     answers the agent "did not answer in time" while the runner's start goes on.
     After `SLOW_QUEUE_SECONDS` (60 s)
     the runner raises `runner.alert workvm_start_wait` (`workvm/service.py`, `SlowStartAlarm`).
   - The hub already learns each device's VM start queue (VM-QUEUE: `agent_runner/admission.py:353` `report`, stored
     in `hub.device_vm_queue`, read by `agent_hub/monitoring/vm_queue.py:26` `queues`): per waiting start its kind,
     `task_id`, `memory_mib`, `since` and the admission's `reason`.
     And it learns each work VM with its session and
     size from the metric samples (`mem_limit_bytes`, `agent_runner/metrics/outbox.py:174`; migration
     `0012_workvm_metrics`).
3. **A task moves only when its device failed** (ADR-087, `agent_hub/failover/sweep.py`), to the device
   `failover.sweep.target` chooses (the scheduler's candidates: an own device only within its organization, the pin,
   the keys including the owner's credential key, the credit).

So a device that was the best choice at placement time keeps every later subagent, work VM and prompt of its tasks.
When several of them start subagents and work VMs at once (A38 runs with review subagents), the device runs far above
its bound while another device is idle, and sessions wait 15 minutes for a work VM that never comes.

## Options

- **A. Remote work VM:** a session on one device gets its work VM on another.
  The mirror of `/workspace`, the journal
  of the calls and the SSH path of every tool call would cross devices; each device would have to reach and trust the
  others.
  Large and a new trust boundary; not now.
- **B. Move the task between its turns** (taken, sections 2 to 4): the next turn of the task starts on a device with
  room through the paths that exist (an end by the device, then a new main session that waits for the final
  checkpoint).
  Nothing running is lost when that final checkpoint is within the limit (a final checkpoint above
  `AGENT_HUB_CONTEXT_MAX_OBJECT_BYTES`, 32 MiB by default since the ADR-111 addendum of 2026-12-08, stays on the old
  device; the session then continues from the newest checkpoint the hub holds, an earlier one, so the work after it is
  lost, or, without one, by the reported emergency path).
- **C. Move the task in the middle of a turn** (as ADR-087 does for a failed device): ends the running turn - which by
  then works on with other tools, since the guest stops waiting after 33 s - with its subagents, jobs and operations
  (`end_operations` cancels `test.run`s), and can repeat outward actions of the interrupted turn.
  Taken with a bound
  (section 6): only a turn that waits for a work VM and has had no effect outside the platform yet is cut, so the
  repeated turn does nothing twice.
- **D. Place a new subagent on another device:** the load of the incident came from subagents of tasks on the busy
  device.
  Today a subagent's instructions, results and end are tied to its parent's device (`agent_runner/subagents/`
  `turns.py` and `controller.py` run there, and the parent's tools read its result there).
  Taken (section 7): a child
  on another device is reached through the hub and the synchronised events of its task.

## Decision

The terms short and room are those of ADR-626 (#626).
Until #626 is merged the implementation computes them behind one
function from today's terms, which #626's terms then replace (section "Implementation").

### 1. Short and room

> **Amended by [ADR-819](819-one-load-score-per-device.md) (2026-12-08, rule E-71).**
> "Short" and "room" no longer use the terms of the former order
> of the devices (the CPU over its bound, the headroom step, the free RAM of the host as a rank).
> The
> definition that holds is the existing one of `03-api.md` §4.6.2, unchanged: a device is **short** while its
> capacity warning is on and its VM start queue (VM-QUEUE, `hub.device_vm_queue`, not stale) holds a work start
> (kind `work`) that waits longer than `SLOW_QUEUE_SECONDS` (60 s).
> "Short" is this decision's term for moving what
> a task already has; it is not a key of the placement, which orders the devices by their load score alone.
> A
> device **has room for a task** as `03-api.md` §4.6.2 says (one of the scheduler's candidates for the task's main
> session, its capacity warning off, its `memory_free_mib` covering the task's work VMs plus everything booked
> there); since ADR-819 a candidate is a device that is eligible by its section 5 (a fresh load score among the
> points), and among several devices with room the one with the lowest load score is the target.
> The
> implementation uses these terms (`agent_hub.capacity.room`: `is_short`, `eligible`, `has_room`).

Both are derived from the current inputs of the hub only (no history; every hub process judges alike):

- A device is **short** while it is over its bound - in #626's terms `cpu_over` or the memory warning of
  `Capacity.low`; until #626 is merged `Capacity.low` alone, behind the one function of section "Implementation" -
  **and** its VM start queue (VM-QUEUE, `hub.device_vm_queue`, not stale) holds a work start (kind `work`) that waits
  longer than `SLOW_QUEUE_SECONDS`.
- A device **has room for a task** when it is one of the candidates `failover.sweep.target`
  (`agent_hub/failover/sweep.py:203`) judges for the task's main session (the scheduler's candidates with pin, keys
  and credit; each candidate is tested, not only the best one) **and** it is at least one headroom step of #626 below
  its bound (until #626 is merged: `Capacity.low` is not set) **and** its free RAM after its queue
  (`Capacity.host_free_mib`: `memory_free_mib` less `memory_queued_mib`, CAPACITY-STATE) covers the task's work VMs
  at their sizes (the newest `mem_limit_bytes`
  samples of the task's work VMs) plus everything already booked on it.
- **Booked** on a device is, across all workgroups, every open `release_requested` mark whose target it is (section
  3), every main session a move created there that has no VM yet, every child placed there (section 7) whose start
  its device has not reported yet, and every test run and CI check handed to it (section 8) that has not started
  yet.
  A child placement books under the `AUDIT_LOCK` that `register` already holds when `children.create_child`
  runs.
  The move writers compute the candidates and their
  room first, without a lock, and then, under the global audit lock (`AUDIT_LOCK`, `agent_hub/audit/chain.py:47`),
  only re-read the bookings and write their mark, so no round and no hub process counts the same room twice:
  - the job takes the audit lock first and the task and session rows `FOR UPDATE SKIP LOCKED`, as `failover.sweep`
    does (it never waits on a row);
  - the prompt path (`agent_hub/tasks/service.py` `add_prompt`) computes the candidates and their room at the start
    of its transaction, before `append_events` (`service.py:501`), which for a prompt already takes the audit lock
    (`agent_hub/events/store.py:344` -> `append_audit`, `agent_hub/audit/chain.py:276`, held until the transaction
    ends); after `lock_task` (`service.py:513`) it only re-reads the bookings and writes the mark under the lock it
    already holds.
    This is the order `add_prompt` has today, so it adds no new wait; the job never waits on a row.

### 2. What may move

Between its turns (option B) a task moves when all of this holds; a turn that waits for a work VM is section 6, and
what stays bound to its device is section 5:

- its device is short and another device has room for it (section 1);
- its main session is `idle` or `suspended` (section 4), and no subagent of the task has a turn running - the hub
  sees a subagent's turn late, so the device checks this too when it decides (section 3);
- no child of the task on another device (section 7) is listed at the hub in a state other than `idle`, `suspended`
  or final, and none has a routed instruction that its device has not accepted yet: the main device cannot see
  those, so the hub checks them (section 5);
- no operation of the task is `accepted` or `executing` (a `test.run`, a `subagent.request`, a `human.question`,
  ...); no work VM job or tool call of the task runs - only the device knows this and checks it when it decides
  (section 3);
- it holds no dedicated Mac (ADR-325) - a device chosen by hand no longer binds (changed by rule E-78 point 6, pull request #960: a chosen device is a preference, never a bond) -, and its main session is not the main
  orchestrator's (the exclusions of `suspend_idle`, `agent_runner/prompts/deliver.py:761`);
- the runner does not hold a continuation of the session: a credit or model pause, or a due turn retry, keeps a
  suspended main session to be continued by the runner (`kept_parents`, `agent_runner/subagents/turns.py:90`,
  ADR-093 addendum) - the device checks this when it decides (section 3);
- for the job `capacity.rebalance` only: it has not moved in the last `MOVE_COOLDOWN` (30 minutes; no task swings
  between two devices).
  A prompt to the task (section 4) and `move_after_turn` (section 6 step 5) do not wait for it.

### 3. The release request: the device decides, then ends, then the hub moves

Today's `control` `stop` is a decision of the hub alone (the session is listed `stopping`, the device has nothing to
refuse, the watchdog ends it `stopped`), and its audit row `session.control` `stop` makes carry-over start nothing.
A move therefore uses a request of its own:

1. The hub sets the mark `release_requested` on the session row (its time and the chosen target; not a state: the
   session keeps its state) and lists it to the device with
   `release: {reason: "device_short", within_s: RELEASE_TIMEOUT}`.
   While the mark is set, and while the session is
   `stopping` with reason `device_short`, the hub holds back new prompts for the session: `add_prompt` stores them as
   today but creates no session - its branch that creates a new main session at once for a main session in `ENDING`
   (`agent_hub/tasks/service.py:517`, `agent_hub/sessions/derive.py:38`) is switched off for this case, so only the
   end of the session (step 4) creates the next one.
   It also refuses new operations of the task's sessions: the
   registration call fails with a retryable error that the task is moving (no `rejected` operation is stored, the
   params event rolls back, and the device keeps its row held and sends it again later); such a refusal is never
   counted by the bound of section 6.
2. The device decides under, in this order, the `Deliverer.lock` of the main session
   (`agent_runner/prompts/deliver.py:243`, which serialises the delivery of its prompts), the `Turns.lock` of every
   live subagent of the task (`agent_runner/subagents/turns.py:131`, under which an instruction is handed to a child;
   the order of the existing nesting `Turns.lock` then the VM lock, `turns.py:266`) and the per-VM locks of the task's
   work VMs (`WorkVms._lock`, `agent_runner/workvm/manager.py:1648`), never under the device's admission lock
   `slot_lock` (`manager.py:543`).
   It never waits for one of them: a lock that is held means `busy` at once (the
   `.locked()` idiom of `turns.py:286` and `manager.py:1887`), and so does a start in flight of the task's work VMs
   (`_busy_here`, `manager.py:2133`).
   It answers `releasing` only when all of this holds at that moment, and `busy`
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
     and only then lets go of the locks.
     `busy` is sent at once as well.
3. Then the device ends the session `stopped` with reason `device_short` (not a `session.control` stop), its
   subagents with it (a child ends with its parent's end, `agent_runner/subagents/controller.py:27`) and the task's
   work VMs as `session_ended`, and uploads the session's final checkpoint as at every end.
4. Every end of a session that carries the mark or is `stopping` with reason `device_short` - the device's
   `stopped`/`device_short`, the watchdog's `stopped`/`stalled` after 600 s (`agent_hub/failover/watchdog.py:69`), or
   a device failure while it is `stopping` (where `failover.successor` makes none,
   `agent_hub/sessions/failover.py:109`) - clears the mark and calls `carry_over` (`agent_hub/sessions/prompts.py:269`),
   the existing job that creates the next main session after an end by the device.
   It is extended, not doubled:
   - for an end with reason `device_short` (also the watchdog's and the failure's end of such a session) it places
     the next session on the stored target after checking its room again, as `sweep.move` places a successor on the
     device `target` chose (`agent_hub/failover/sweep.py:228`), else on the next best device with room, else through
     the scheduler; today it leaves placement to the scheduler;
   - it also creates the next session when the released session never delivered a prompt but holds undelivered ones
     (held back during the request); today it needs a delivered one;
   - it creates the next session whenever the carried list - the prompt to deliver again (`redeliver_event_id`, a cut
     turn, section 6) and the pending prompts - is not empty; today it returns when nothing is pending
     (`prompts.py:295`), and the prompt of a cut turn is not pending but in the separate list `route` keeps for it
     (`prompts.py:172-173`).
     For an end with `cut`, `redeliver_event_id` is set to `prompt_event_id` before routing,
     so a plain cut with nothing else pending creates exactly one next session.
     The hub takes `cut` and
     `prompt_event_id` from the device's own answer, not from its mark: the device names both in the
     `stopping`/`device_short` transition of a cut session (the first thing the hub learns of the cut), in
     `session.release {outcome: "cutting"}` and in its `stopped`/`device_short` end, so a cut whose answer arrives
     after the timeout of step 5, and a cut whose device fails after the `stopping` transition reached the hub, are
     repeated as well.
     The session is created after the last carried
     prompt, and `triggered_by` is the author of the first carried one (today both are taken from the pending prompts,
     `prompts.py:298` and `:316`);
   - its two guards stay as they are: none for a task that was closed meanwhile (`prompts.py:275`) or after a
     person's `session.control` stop of the session (`:284-291`).
     At most one next session is created per release (`carry_over` runs once per end, under the task's lock).
     It comes
     after the session's `ended_at`, so `resume_from` names it and the restore waits for its final checkpoint
     (`agent_runner/contexts/restore.py:451` `wait_final`, at most 180 s).
     `failover.held` is not involved (it serves
     the successors of failed sessions).
5. The mark stays from the request until such an end (after `releasing`) or until `busy`.
   Without any answer within
   `RELEASE_TIMEOUT` (60 s) plus the outbox's delivery window (longer when the hint is lost and the device reads the
   request at its 30 s reconcile) the hub clears it, and then, as on `busy`, the held-back prompts are delivered to the
   session as today, the task's operations are accepted again, and the task stays; no cooldown starts, since nothing
   moved, and the next round may ask again.
   A `releasing` or `cutting`, or an end with `device_short`, that still
   arrives later (the outbox's delivery has no upper bound) is handled like one in time: the end creates the next
   session with every undelivered prompt and, after a cut, with `prompt_event_id` delivered again with `failover_of`
   and `cut` (step 4, taken from the device's answer); without a stored target it goes to the next best device with
   room, else to the scheduler.

### 4. An idle or suspended main session

The hub job `capacity.rebalance` (every 15 s, like `failover.sweep`) takes the tasks of section 2, longest unused
first, at most `REBALANCE_PER_ROUND` (2) per short device and round, and sends the release request.
A prompt that
arrives for such a task sends it right away instead of waiting for the round.
At the end of the session (section 3
step 4):

- with undelivered prompts of the released session (held back during the request or while it was `stopping`, or
  handed back after a timeout and not delivered before a late end), the extended `carry_over` (section 3 step 4)
  creates the next main session at once on the stored target - not through `load.decide`, which would not exclude
  the short device.
  It takes all of them in event order and waits for the final checkpoint (`resume_from`);
- without undelivered prompts no session is created (`failover.successor` at `agent_hub/sessions/failover.py:95` is
  not used: it makes none for an idle session with nothing pending, and it is the move off a *failed* device).
  The task
  shows `idle` with the note of section 9; its next follow-up creates the new main session through the
  path that exists after an end by the device (`resume_from`).

A suspended session costs the least to move: no VM of it runs.

### 5. What still waits, each with its reason

Only what is bound to its device technically, what a move would end or do twice, and the two pacing limits of the job
still wait while another device has room.
Each case names why; nothing else waits:

- **a task whose child on another device works** (section 2): the main device cannot see that child's turn, tool
  calls, jobs or operations not yet sent, and a move or cut would end it.
  The child's device reports with the child's
  state whether a job runs in one of its work VMs (added), so the hub keeps the task also while a remote child is
  idle with a running job; the task moves when the child is idle without one;
- **a child in a task's dedicated VM** (ADR-112, `agent_runner/subagents/controller.py:310-312`): it shares its
  parent's VM, so it starts on the parent's device (section 7);
- **a session with a terminal attached:** a person types in the pane of that device (E-52/E-56); ending the session
  would take the pane away from the person.
  The task moves at its first idle moment without a terminal;
- **the main orchestrator's session:** its keys live in its VM on that device, and an end or a suspend would end them
  (05-runner.md section 17.6; the reason `suspend_idle` leaves it out);
- **a session whose continuation the runner holds** (`kept_parents`, `turns.py:90`): the state of a credit or model
  pause or a due turn retry lives in that device's store until the runner continues the session; the task moves
  between turns after that;
- **a task with a dedicated Mac:** the box is in the stock of that device and is steered by its runner (ADR-325); the
  task moves after `mac.release`;
- *(a pinned task: removed (changed by rule E-78 point 6, pull request #960: a chosen device is a preference, never a bond))*
- **a task of an organization with its own devices** when none of them has room: its tasks run only on its own devices
  (the scheduler's candidates);
- **a turn that had an effect outside the platform** (section 6): cutting it could do that effect twice; it runs to its
  end and the task moves then, at once (section 6 step 5);
- **a waiting turn while another session of the task has a turn running** (section 6 step 2): the other turn may have
  effects the hub cannot see yet, and the cut would end that session; the task moves right after the turns end;
- **a waiting turn that no queue prompt started** - a prompt the runner wrote itself (`platform_prompt`, for example a
  continuation) or a turn typed in the terminal (`typed_prompt`): the hub has no prompt event to deliver again
  (`agent_runner/sessions/journal.py:194-199`), so a repeat would hand over an older instruction; it runs to its end
  and the task moves then;
- **a subagent's turn that waits for a work VM:** the parent addresses the child by its `session_id`
  (`get_subagent_result`, `subagent.instruct`), and no path makes a successor that keeps that ID, so a cut child would
  be lost to its parent; besides, the parent's own turn usually runs while the child works.
  A local child's
  instruction is also handed over on the parent's device without a prompt event (`agent_runner/subagents/`
  `instructions.py`, `turns.py:175`).
  The child goes on waiting.
  New subagents start on a device with room
  (section 7), so they rarely wait at all;
- **the cooldown `MOVE_COOLDOWN` of the job** (section 2): a task that moved is not moved again by the job for 30
  minutes, since every move ends its work VMs and a task would otherwise swing between two devices; it starts only
  after a move, never after `busy` or a timeout, and the prompt path, `move_after_turn` and the cut (section 6) do not
  wait for it;
- **`REBALANCE_PER_ROUND`** (section 4): at most two releases or cuts per short device and round of 15 s, so the
  targets get the checkpoints and starts one after the other; a third task of the same device moves 15 s later;
- **work that runs and cannot continue elsewhere** - a job or tool call in a work VM, an operation in progress, a
  test run already running: a move would end it.
  The task moves when it has ended (section 2); a test run that has
  not started yet starts on a device with room (section 8);
- **the work VMs and the browser of a session:** they run on the session's device, since `/workspace` mirrors its
  workspace and every call goes through its journal (option A is not taken).
  Their start waits only as long as the
  turn is not cut (section 6) or the task does not move (sections 2 to 4).

### 6. A turn that waits for a work VM (option C with a bound)

The case of the incident: a turn whose work VM start (a `workvm.request`, an implicit start of a `workvm_exec` or
`workvm_browse` call, or a browser start) waits in the queue of a short device.

1. **When.**
   The task's device is short (section 1), its VM start queue (VM-QUEUE) holds a work start of the task
   (kind `work`, its `task_id`) that waits longer than `SLOW_QUEUE_SECONDS`, another device has room for the task, and
   the hub sees none of the cases of section 5.
   VM-QUEUE names no session and reports only the oldest `REPORT_MAX`
   entries of a device (`agent_runner/admission.py:353-373`): the hub asks by task, the device decides whether the
   waiting start belongs to the main session's running turn, and a start beyond `REPORT_MAX` is seen once it moves up.
   The job `capacity.rebalance` checks this every round.
2. **The bound: no effect outside the platform since the turn began.**
   No clocks of two machines are compared:
   - **At the hub:** no operation of any session of the task was registered since the hub recorded the delivery of
     the prompt the hub delivered last to the main session (a hub time) whose class (`contracts/ops/classes.json`) is
     not `read`, except the `workvm.request` or `browser.open` whose start waits, in any state but `rejected` and
     `denied` (refused before any effect); so no GitHub write,
     merge, review, scan, question, subagent, test run or other run, whether it succeeded, failed, still runs or was
     only received.
     A work VM has no platform credential: a GitHub effect of a task goes only through its operations.
     An operation refused because of the mark (section 3 step 1) is not stored and not counted.
     This check is a
     pre-filter: an operation is registered by a direct call while the transition to `working` reaches the hub through
     the device's outbox, so an operation requested right after the turn began can be registered before the hub
     records the delivery.
     The device's check by its own journal order (below and step 3) is what guarantees the bound.
   - **On the device,** by its own journal order since the transition of the main session to `working` for that turn:
     no work VM call reached a VM (the calls `WorkVms._tool` ran; `workvm_status` and `workvm_sync` aside), and no
     action of the platform browser of a session of the task was taken (they reach the internet).
     The one
     `workvm_exec` or `workvm_browse` call, or browser action, whose implicit start is the waiting one and that was
     answered `starting` without running anything is set aside; so is a call that failed before it reached a VM.
   - No other session of the task has a turn running, on this device or another (sections 2 and 5).
     The hub checks the operations it has and the task's children on other devices; only the device knows the calls,
     the browser actions, the operations it has not handed to the hub yet and which prompt started the running turn, so
     it checks those when it decides (step 3).
3. **The cut request.**
   The hub sets the mark `release_requested` with `cut: true`, the target and `prompt_event_id`,
   the queue prompt it will deliver again (the one `redeliver_event_id` names, `agent_hub/sessions/failover.py:117`),
   and checks the operations of the bound in the same transaction under the task's lock (`lock_task`); while the mark
   is set, a new operation of the task's sessions is refused as in section 3 step 1, and the registration re-reads
   the mark under the same lock (`register` takes `AUDIT_LOCK` and then `lock_task`,
   `agent_hub/operations/register.py:456` and `:482`), so no operation slips between the check and the mark.
   The
   device decides under, in the order of section 3 step 2, the `Deliverer.lock` of the main session (no prompt is
   handed over meanwhile), the `Turns.lock` of every live subagent and the per-VM locks of the task's work VMs, never
   waiting:
   1. **The gate first.**
      Before it checks anything it closes the gate of the task: from that moment every new work
      VM and browser call of the task's sessions is refused where those calls are spawned
      (`Calls.spawn(..., refused=)`, `agent_runner/workvm/journal.py:285`) and every new operation of them in the
      operation pipeline, with the message that the task is moving.
      The gate is a flag set without an await, so no
      call can begin between the decision to check and the gate.
   2. **Then the checks.**
      It answers `cutting` only when all of this holds:
      - the main session's running turn was started by exactly the queue prompt `prompt_event_id` (not by a
        `platform_prompt` or a `typed_prompt`, and not a later turn the hub has not seen yet), and that turn waits for
        the work VM start;
      - no call of the task's sessions is in progress (`Calls.running`, `journal.py:282`, is 0 for each), and the
        journals hold none that step 2 counts;
      - no queue prompt other than `prompt_event_id` was handed to the session since the turn began and no delivery
        row of it is open (`agent_runner/prompts/queue.py:226` `sessions_with_open_rows`): a follow-up handed to a
        `working` session is typed by the guest itself after an interrupt (`agent_runner/prompts/deliver.py:36-43`)
        and would start a turn that is never repeated;
      - no terminal is attached to the session (read without consuming, as in section 3 step 2);
      - no job runs in a work VM of the task or of one of its subagents (a job started with `wait_seconds` 0 runs on
        after its turn, and the cut would end it);
      - `runner.operation` and the operation pipeline (`agent_runner/operations/pipeline.py`, also rows held before
        their registration) hold no operation of the task's sessions of a class other than `read` since the turn
        began, the waiting start's aside;
      - no other session of the task on the device is `working` or `resuming`;
      - `within_s` has not passed since the device read the request.
        The start in flight of the waiting start itself does not count as busy (`_busy_here`, section 3 step 2).
        Otherwise
        it answers `busy` and opens the gate again.
   3. **The cut.**
      With `cutting`, still under the locks, it only moves the session to `stopping` with reason
      `device_short` (the gate stays closed; nothing of the session starts from then on, section 3 step 2) and sends
      `session.release {outcome: "cutting"}`; then it lets go of the locks.
      Only after that, without any of them, it
      takes the waiting start out of its queue so its slot is free - a `workvm.request` or `browser.open` ends
      `failed` with reason `device_short` (as `end_operations` does for a session's operations), an implicit start is
      cancelled (`WorkVms._cancel_starts`, which waits for the start's end and may delete its VM under that VM's lock,
      `manager.py:1445`, so it must not run under the decision's locks) - interrupts the turn
      (`guest.control(session_id, "interrupt")`, the path of `control` `interrupt` in
      `agent_runner/prompts/deliver.py`), and ends the session `stopped` with reason `device_short` and uploads its
      final checkpoint, as in section 3 step 3.
4. **The repeat.**
   The end creates the next main session through the extended `carry_over` (section 3 step 4), on the
   target, and it repeats the cut turn:
   - the hub delivers `prompt_event_id` again (`redeliver_event_id`, carried forward for a stopped session,
     `agent_hub/sessions/prompts.py:172-173`) and gives the next session `failover_of` the cut session with the mark
     `cut`, so the device of the next session reopens the row that the cut session had accepted (the `failovers`
     entry, `agent_hub/failover/device_state.py` `provide`, and `queue.route` with `failover_from`, ADR-087 section
     3.4) - also when the next session lands on the short device after all;
   - the restore of a session whose `failover_of` carries `cut` still waits for the final checkpoint (added: today
     `restore.amend` skips `wait_final` for every failover, `agent_runner/contexts/restore.py:352-380`, because a
     failed device uploads none); then `prompt_event_id` is delivered, and the prompts that arrived meanwhile follow
     in event order;
   - `cut` travels with `failover_of` (added): on the session row (`agent_hub/sessions/rows.py:125`,
     `contracts/api/objects.json`) and on the `failovers` entry of the device state
     (`agent_hub/failover/device_state.py`
     `provide`, read by `agent_runner/sessions/failover.py` `failover_of`, where the restore reads it);
   - every other place that reads `failover_of` reads `cut` as well (added): the task view names the move, not a
     device failure (`agent_platform/tasks.py:304-320`, and the web's `deviceFailure` in
     `web/src/core/sessions/failover.ts`, the note of section 9); the restore line says that the turn was cut and is
     repeated on a device with room (`restore.py:395`, `restored_line(..., failover=)`); and the next attempts of a
     refused or failed start carry `cut` along with `failover_of` and `restore_object`
     (`agent_hub/sessions/retry.py:165`, `agent_hub/sessions/recovery.py:293`), so they still wait for the final
     checkpoint.
     `deliver.py:319` reads `failover_of` only to route the prompt to the new session, which a cut needs as
     it is.
5. **When the bound does not hold** (the hub's check fails, or the device answers `busy`): no cut.
   The turn goes on,
   its start waits as today (and gets `timeout` after `WORKVM_QUEUE_SECONDS`), and the hub sets the mark
   `move_after_turn` on the task.
   As soon as the main session is `idle` the release request of section 3 is sent at
   once (not at the next round, no cooldown), so the next turn starts on a device with room.

A subagent's turn that waits for a work VM is not cut (section 5); a new subagent starts where there is room
(section 7).

### 7. A new subagent on a device with room (option D)

Today a child lives entirely on its parent's device.
For a child on another device the following is **added**; only
what names a file is used as it is:

1. **Placement.**
   For a `subagent.request` the hub (`agent_hub/operations/children.py`, today `parent.device_id`)
   keeps the parent's device when it is not short and has room for the child; otherwise it takes a device with room
   for the child (section 1, with the parent task's candidates and the child's size); with none, the parent's device
   as today.
   A device without the key of the task's workgroup scope is no candidate (the scheduler's key check,
   `agent_hub/scheduler/load.py:139-144`).
   A child in a task's dedicated VM (ADR-112,
   `agent_runner/subagents/controller.py:310-312`) shares its parent's VM and always stays on the parent's device.
   The placement books the child on its device (section 1) until that device reports its start.
2. **Start.**
   The parent's device stays the executor of `subagent.request`.
   For a remote child it keeps a record of
   its own kind (added: `runner.remote_child`, with the instruction, the sender line of `speaker.for_child`,
   `turns.py:228`, and the limits), not a `runner.session` row: `Subagents.reconcile` (`controller.py:827-833`), `tick`,
   `Turns` and `view` work on local child sessions and would stop, suspend or read such a row as a local child and
   report its state to the hub.
   It asks the hub to list the child for the chosen device with the initial prompt.
   The
   chosen device starts it through the session start, with the parent as `parent_session_id` and
   `depth = parent.depth + 1` (`subagents/controller.py`, `start_child`); its amender takes a child the hub lists for
   it with a parent on another device (added; today it refuses a child it did not ask for itself).
   The operation's
   result is `{session_id}` as today.
   Model access comes from the child's entry in the desired state of its device, as
   for every child.
3. **Instructions.**
   `subagent.instruct` keeps its executor on the parent's device (`Turns.instruct`), which writes
   the instruction with its sender line as a prompt of the child's session to the hub (added: the hub routes a prompt
   to a session of depth > 0 on its device; today the routing of follow-up prompts addresses the main session only,
   `agent_hub/sessions/prompts.py:259-266`).
   The child's device hands it over one per turn (added: the hand-over of a
   routed child prompt, in the place of `Turns.instruct`'s local hand-over) and answers its acceptance as an event; on
   that event the parent's device completes the operation.
   `subagent.stop` goes the same way as the stop of the child
   session.
   A child prompt is an event of its own kind (`child_prompt`, added), not a `prompt` of the task, so
   `task_prompts` (`agent_hub/sessions/prompts.py:116-123`) never routes it to a main session.
   **Trust** (added):
   prompt events are verified today as written by a person (`agent_runner/prompts/queue.py` docstring, lines 5-7).
   A
   child prompt is a device event instead: the hub accepts it only from the device the
   parent session is currently placed on, for a session whose `parent_session_id` is the writing session, and lists
   it to the child's device with that check recorded; the child's device takes a child prompt only for a child the hub
   lists for it with that parent, and shows its sender line as written by the parent session for the instructing
   person (ADR-083 section 1), as a local child's line is today.
4. **Result and notice.**
   The parent's device reads a remote child's `session.output` and `session.hook` events from
   its inbox (they reach the hub like every device event, and device pulls return them to the devices of the
   workgroup, `agent_hub/device/pull.py:72`) instead of the local outbox drafts (`subagents/results.py`), and pings
   `subagent.finished` when the end of a turn arrived.
   `get_subagent_result` answers the same; it may answer a few
   seconds later than for a local child.
5. **End.**
   A remote child ends with its parent: the hub lists it `stopping` when the parent ends (added; today the
   parent's device ends its children itself, `parent_ended`, `turns.py:275`), and the reconcile of the child's device
   stops a child the hub marks `stopping` (`controller.py`, reconcile, lines 61-63).
   Its work VMs run on its own
   device (scope `session`).

### 8. A test run on a device with room

*Withdrawn by the addendum of 2026-12-12 (the hub stores no copy of code):*
*a test run and a CI check stay on the device that holds their code.*
*The text below records what was decided before.*

A `test.run` whose device is short starts on a device with room for its VM.
The session's device packs the copy of the
workspace it would give the run, encrypts it with the key of the task's workgroup scope and uploads it as an object,
as it uploads a checkpoint; the hub hands the operation to the target device, which fetches and decrypts the copy, runs
the command in a fresh VM and stores the log encrypted for the task as today.
The result, the state and the log reach
the session through the operation as today.

A CI check of a pull request is not a hub operation: the CI controller asks its own runner over a local socket, and
`pull` counts only a pull request a session of that device created (`agent_runner/ci/area.py`).
`capacity` stays a
probe; the following is added to `check`: when the device is short and its admission would not start the check's VM
now, the runner of the short device resolves the owner (`pull`) as today and hands the check through the hub to a
device with room (`ci.handover`, booked there, section 1) with the owner, the check and the head archive its controller
already wrote into the spool - encrypted with the key of the owner's workgroup scope and uploaded as an object, like
the copy of a test run, since only the controller holds a GitHub credential.
The target's runner runs it like a local
check and stores the log for the owner's task.
`result` and `cancel` (`superseded`, `closed`, `stopped`) of the
controller go through the short device's runner and the hub to the target; after a restart of either runner the check
is gone and `result` answers `not_found`, so the controller marks the status `error` as today (decision D-14 stays
open).
Changed 2026-12-30 by [ADR-1929](1929-heavy-checks-start-by-themselves-on-the-staging-to-main-release-pull-request.md): the next runner takes the check up on either side, and only one that did not outlive the restart is gone.
The controller sets the commit status as today.

### 9. What the person sees

No step before a move: the person is not asked.
The task page shows a move afterwards as a note, "moved to <device>
because <device> had no room" (the names of both devices as the page shows devices), with the reason
(`device_short`, or `device_short` with `cut` when a turn was repeated), and the audit row `task.moved` names the task,
the source and the target device.

## Consequences

- An idle or suspended task on a busy device continues on a device with room at its next prompt, without loss beyond its
  work VMs when its final checkpoint is within the limit (a final checkpoint above
  `AGENT_HUB_CONTEXT_MAX_OBJECT_BYTES`, 32 MiB by default since the ADR-111 addendum of 2026-12-08, stays on the old
  device; the session then continues from the newest checkpoint the hub holds, an earlier one, so the work after it is
  lost, or, without one, by the reported emergency path); a busy device sheds its idle tasks while it is short.
- Every prompt to a task that is being moved is held up to `RELEASE_TIMEOUT` plus the outbox's delivery window (and
  the device's 30 s reconcile when the hint is lost) before it is delivered, on the new or the old device.
- A move ends the task's work VMs on the old device: running ones and stopped ones whose disk would otherwise be kept
  for `WORKVM_KEEP_STOPPED_SECONDS` (24 h, 13-work-vm.md); the new device starts new ones.
  The repositories come back
  from the checkpoint as a fresh checkout with the session's own changes (as after a device failure).
  The next session
  waits at most 180 s for the final checkpoint (`wait_final`); after that it restores the newest one it has.
- The subagents of a moved task end with the released main session, with their own work VMs: their conversations
  end, and a later `subagent.instruct` to one of them fails; the main agent asks for new ones.
  Since 2026-12-26 a subagent that worked and has not ended keeps the task on its device instead (addendum of
  the review of #672, item 10), so this holds only for subagents that never took a prompt.
- The case of the incident - a turn whose work VM start waits - moves at once when the turn has had no effect outside
  the platform yet; the repeated turn starts from the final checkpoint, so its earlier reads are in its conversation,
  when that checkpoint is within the limit (a final checkpoint above `AGENT_HUB_CONTEXT_MAX_OBJECT_BYTES`, 32 MiB by
  default since the ADR-111 addendum of 2026-12-08, stays on the old device; the session then continues from the
  newest checkpoint the hub holds, an earlier one, so the work after it is lost, or, without one, by the reported
  emergency path).
  A turn that had such an effect still waits for its start (at most `WORKVM_QUEUE_SECONDS`) and moves
  right after its end.
  Nothing is ever done twice; the price is that a busy turn may still wait.
- A subagent on another device answers its parent a few seconds later than a local one (the events go through the
  hub), and a test run on another device first uploads and downloads the copy of the workspace.
- New load spreads over the devices: subagents and test runs go where there is room instead of queueing behind the
  parent's device.

## Implementation (follow-up pull requests)

Six pull requests, each with its tests, stacked on the contracts of 1. 3, 4 and 5 compute short and room behind one
function of today's terms (`Capacity.low` and the free RAM) that #626's terms replace once it is merged.
The hub's
switch `AGENT_HUB_CAPACITY_MOVE` stays off until 5 is merged (decided 2026-12-04), so no task moves before subagents
and test runs can go elsewhere as well.
Amended by [ADR-953](953-free-memory-as-macos-counts-it-and-the-hub-moves-a-stuck-work-start.md)
decision 4: a task whose work VM start is stuck for 600 s moves also with the switch off.

1. Contracts (hub first): the release request with `cut` and `prompt_event_id`, the item `session.release` with the
   outcomes `releasing`, `cutting` (with `prompt_event_id`) and `busy`, the transition reason `device_short` (the
   `stopping` transition and the end of a cut session name `cut` and `prompt_event_id`), `cut` on the session row and on
   the `failovers` entry of the
   device state, the listing of a child for another
   device and the routed child prompt with its acceptance, the handover of a test run with its workspace copy and of a
   CI check (`ci.handover`), the audit row `task.moved`.
2. Runner, between turns and the cut (sections 3 and 6): the release request
   `release {reason, within_s, cut, prompt_event_id}` in the device's desired state, the item
   `session.release {session_id, outcome}`, the gate of a task (`Calls.spawn(..., refused=)` and the operation
   pipeline), the leaving mark of a task's work VM scopes, the cut (the waiting start's operation failed or its
   implicit start cancelled, interrupt, end), the reopening of an accepted row for a `failover_of` with `cut` and the
   restore that still waits for the final checkpoint for it; tests: the device answers `busy` with a terminal
   attached, with an open delivery row, for the orchestrator, when a prompt was accepted after the request, while a
   subagent of the task is `working`, when an instruction waiting for a child is handed over during the decision
   (`Turns.lock`), while a job started with `wait_seconds` 0 or a tool call runs, while a lock is held or a start of
   the task is in flight (never waiting), for a session in `kept_parents`; the decision does not consume the record of
   attaches `suspend_idle` reads; no `releasing` after `within_s`; the decision never takes `slot_lock`; after
   `releasing` a prompt routed late and a terminal attached late start no turn (the session is `stopping` before the
   locks are let go); a cut is refused (`busy`) after a `workvm_exec`, a `workvm_browse` or a `workvm_kill` that
   reached a VM, after a browser action, with a call in progress (`Calls.running`), with an operation in
   `runner.operation` or the pipeline (also a held one) not handed to the hub, with a terminal attached, with an open
   delivery row or a second prompt handed over in the turn, with a job running in a work VM of the task or a
   subagent, while another session of the task works, for a turn started by a `platform_prompt` or a `typed_prompt`,
   and for a turn other than the one `prompt_event_id` started; a cut is answered `cutting` when the only call of the
   turn is the `workvm_exec` answered `starting` whose implicit start waits, and that start is cancelled with its
   slot freed; a tool call and an operation that begin during the decision are refused by the gate and the gate opens
   again on `busy`; after `cutting` every operation and tool call of the task's sessions is refused and a waiting
   `workvm.request` ends `failed` with `device_short`; a start cancelled after it left the queue (its VM row exists)
   is cancelled after the decision's locks are let go and never deadlocks; a next session with `failover_of` and
   `cut` gets the cut prompt again on the same device and on another, its restore waits for the final checkpoint and
   its restore line names the cut; the child's device reports a running job with a remote child's state.
3. Hub, between turns and the cut (sections 1 to 4 and 6; the terms of short and room behind one function that #626's
   terms replace): the mark `release_requested` with its target, `cut` and `prompt_event_id`, the mark
   `move_after_turn`, `RELEASE_TIMEOUT`, held-back prompts and the refusal of operations as a failed registration
   call, `carry_over` extended for the end with `device_short` (placement on the stored target, also without a
   delivered prompt, also after the watchdog's and a failure's end, also when only the cut prompt is to be delivered
   again), `cut` read wherever `failover_of` is read (the task view, the next attempts of `retry.py` and
   `recovery.py`), `short` / `room` from VM-QUEUE and the work VM
   samples with every open mark, every moved session without a VM, every child placed and not yet started and every
   handed run or check booked under the audit lock, the job `capacity.rebalance`, the prompt path of section 4, the
   repeat of a cut turn (`redeliver_event_id` = `prompt_event_id`, `failover_of` with `cut`), the cooldown of the job
   after a move only; tests: the bound of section 6 - a cut is never requested after an operation of any class but
   `read` in any state but `rejected` and `denied` registered since the delivery of the turn's prompt (one test per
   class), and an operation that arrives while the mark is set fails its registration and is not counted; a task
   with a child on another device that works, has a running job or has an instruction not yet accepted is neither
   released nor cut; a plain cut with no other prompt pending creates exactly one next session, on the target; a late
   `cutting` and its end after the timeout still repeat `prompt_event_id` exactly once, with `failover_of` and `cut`,
   and so does a device failure after only the `stopping` transition of a cut reached the hub; a
   next attempt of a refused start keeps `cut`; the hub's check is a pre-filter and a lagging outbox does not let an
   operation of the turn pass (the device refuses the cut); a
   turn that cannot be cut, also after `busy`, moves right after its end without cooldown; no cooldown after `busy`
   or a timeout; the repeated turn gets the prompt once and on the target; a task closed and a session stopped by a
   person during a release create no next session; a four-device simulation (one short, two with room, one pinned)
   for section 4 in which the second candidate takes a task when the best one is booked; many `subagent.request`s at
   once spread over the devices with room as their bookings fill them; a working session, a job, an operation, a
   waiting subagent, an attached terminal, a held continuation and a dedicated Mac each keep the task between turns;
   `busy` and a timeout deliver the held-back prompt to the old session; a prompt during the request starts the new
   main session at the end, also for a session that never delivered a prompt; a follow-up between `releasing` and
   `stopped` yields exactly one next session, on the target, with `resume_from`; the watchdog's `stalled` end and a
   device failure while `stopping` each clear the mark and create the next session through `carry_over`; a late
   `releasing` and a late end after the timeout still create it, with the prompts handed back meanwhile; at most one
   next session per release; two hub processes never book the same room; a prompt path and a concurrent transition
   of the same task do not deadlock; the room is computed before the audit lock is taken, on both paths; the next
   session is placed on the target and waits for the final checkpoint; the job moves a task at most once in 30
   minutes.
4. Subagents on another device (section 7): the placement in `operations/children.py` with its booking, the listing
   of a child for another device and its start there, the record `runner.remote_child` on the parent's device that
   reconcile, tick, `Turns` and `view` leave alone, the hub's routing of a child prompt with its trust check, the
   hand-over of a routed child prompt on the child's device and its acceptance event, the completion of
   `subagent.instruct` on the parent's device, results and `subagent.finished` from the inbox, the hub's `stopping` of
   the children of an ended parent; tests: a child goes to the parent's device while it has room and to a device with
   room otherwise; a child in a dedicated VM stays with its parent; a device without the workgroup scope key is never
   chosen; reconcile and tick on the parent's device never stop or suspend a remote child; the hub refuses a child
   prompt from another device than the parent's or for a session that is not the writer's child; an instruction to a
   remote child is handed over one per turn with the parent's sender line and completes the operation once; its
   result and its ping reach the parent; it ends with its parent and with `subagent.stop`; the waiting turn of a
   child is never cut.
5. Test runs and CI checks on another device (section 8): the encrypted workspace copy as an object, the handover of
   the operation with its booking, the run on the target, the result and log as today; `ci.handover` decided in
   `check`, with the owner resolved on the short device, the head archive of the controller's spool as an encrypted
   object, `result` and `cancel` forwarded through the hub; tests: a run of a short device runs on the target with
   the same files and modes; the copy is readable only with the workgroup scope key; a CI check that would not start
   runs on a device with room from the controller's archive, a `cancel` (`superseded`) ends it there, a restart of
   either runner answers `not_found`, and its commit status is set by the short device's controller.
6. Web and docs: the note of section 9 on the task page and the audit row `task.moved`; `deviceFailure`
   (`web/src/core/sessions/failover.ts`) reads `cut` and shows the move instead of a device failure, with its tests
   (`web/tests/core/sessions/failover.test.ts`, `web/tests/ui/tasks.test.tsx`); 02-data-model.md (the marks,
   the reason), 03-api.md sections 4.6.2, 4.6.3 (held-back prompts, carry-over) and 4.6.5, 05-runner.md (delivery,
   the release, the cut, remote children), 06-web (the note), 13-work-vm.md (test runs elsewhere), the runbook
   work-vms.md, and an addendum to ADR-087 (a task now also moves off a device that is short of room, and a cut turn
   is repeated as after a failed device).

## Decisions of 2026-12-04

Decided by the orchestrator on the owner's rule that no task waits for a VM while another device has room:

1. **Option C with a bound** (section 6): the hub may end a turn that waits for a work VM and repeat it from its
   checkpoint on a device with room, but only when the turn has had no effect outside the platform yet.
   A turn that
   had one waits to its end, and the task moves then.
   A comment, a push or a merge is never done twice.
2. **The other cases** (sections 5 and 8): a test run starts on another device with room.
   Waiting stays only where a
   move is technically impossible or would end running work, such as a terminal attached or a means bound to the
   device; section 5 names each with its reason.
3. **No step before a move** (section 9): the task page shows the move afterwards as a note.
4. **Option D** (section 7): a new subagent starts on a device with room when its parent's device has none.

## Addendum (2026-12-05): what the implementation settled

The implementation (#667 contracts, #671 runner, #672 hub, #675 subagents, #674 test runs and CI checks, #676 web and
docs) keeps every guarantee of this decision.
Where it differs from the text above, or settles what the text left
open, it is recorded here; the sections above stay as accepted.

1. **The switch.**
   Everything is behind the hub's `AGENT_HUB_CAPACITY_MOVE`, which stays off until step 5 (#674) is
   merged (decided 2026-12-04).
   Amended by ADR-953 decision 4: the move of a task whose work VM start is stuck is
   asked whatever the switch says, and every hub sends `queue_move`, for which a runner answers release requests.
   The hub sends `capacity_move` to devices only from then on, so a runner never meets a
   hub that accepts only part of what it sends.
   Without `capacity_move` no runner changes anything.
   With the switch
   off the hub asks for no release, holds no prompt back for an open mark and refuses no operation, but it still clears
   an open mark (the job's timeout, the session's end), still holds the prompts of a session `stopping` for the move
   that no person asked to stop, and completes the move of a session released before with them, a cut turn repeated
   first, so switching it off strands no mark and loses no cut turn.
   In step 4 (#675) the switch gates where a child is
   placed (`child_elsewhere`); the hub always takes the item `child_prompt` and always lists `child_prompts`,
   `remote_children` and `parent_elsewhere`, which list no child while none was placed elsewhere.
   Since the addendum PR-4761 of [ADR-093](093-workgroup-vms-follow-the-golden.md) the hub also lists `parent_rests`, with which the child's device ends a resting child before its VM moves.
   Since the addendum PR-5102 there a running job the child's device reports (section 5) keeps `parent_rests` away, and the device asks the child's work VMs again before the end.
   Since the addendum PR-5503 there the hub also lists `jobs_below` while a job runs for a session below a resting child on any device.
2. **Request identity (section 3).**
   The device item is named `session_release` (outbox item kinds use underscores)
   and carries the device time `at`, like the other session items.
   The release request carries `requested_at`, the
   hub's time of the request, and `session_release` echoes it, so the device answers every new request and the hub
   ignores an answer to an earlier one as an answer; a cut is still taken from the `stopping` transition the device
   sends before its answer.
   The `stopping` transition and the end of a cut session name `cut` and `prompt_event_id`,
   so a late cut and a device failure right after the cut repeat the prompt.
3. **The refusal of a moving session (sections 3 and 6).**
   The device refuses calls and operations of a session only
   while the hub sends `capacity_move` and only for a session it released or cut itself, through a durable mark
   written with the `stopping` transition, so a restart keeps it.
   A refused operation ends `upstream_error` with the
   message that the task is moving; a refused work VM call gets the tool error `unavailable`.
   Any other `stopping`
   session behaves as before.
   When the hub stops sending `capacity_move`, the device drops only the marks of sessions
   that are no longer `stopping`, so a cut session stays refused until it has ended, also after a restart.
   The end of
   a released or cut session names `device_short`, `cut` and `prompt_event_id` whoever stops it, read from the same
   mark.
   The withdrawn `workvm.request` or `browser.open` of a cut ends `device_short`; a guest whose image predates
   this change gets `upstream_error` with the same message.
4. **The follow-up after a move without a next session (section 4).**
   Within `MOVE_COOLDOWN` (30 minutes) of the
   released session's end, a follow-up still counts as part of the move: it goes to the stored target first, else the
   next device with room, else the scheduler.
   When the hub chose the task's program again for it ([ADR-1027](1027-agent-programs-provider-families-and-access-kinds.md), amendment of 2026-12-29), the scheduler places it.
   Later the scheduler places it as before.
   `task.moved` is written at the
   end of every released session: with the device of the next session when the end creates one, else with the stored
   target when one is stored; a follow-up within the cooldown writes it only for another device; never for the source
   device.
5. **Remote children (section 7).**
   - No event kind of its own for an instruction: its text travels in the parent's existing `operation.params` event,
     sealed for the workgroup as before.
     The outbox item `child_prompt` (steps `routed`, `accepted`, `refused`) carries
     only the routing and the answer.
     The guarantees of section 7 hold: `task_prompts` reads only `prompt` events, so
     an instruction never reaches a main session; the hub takes `routed` only from the device of the operation's
     session, only for that session's own child and only for a live operation, and `accepted`/`refused` only from the
     child's device; the child's device builds the sender line of the parent with `speaker.for_child`.
   - `runner.remote_child` on the parent's device holds no instruction, sender line or limits: the child's device
     rebuilds them from the hub's listing and the parent's `operation.params`.
   - A turn end is matched to its instruction by a `session.status` mark the child's device writes when it accepts
     the instruction, in the child's own event order; a remote child that ends pings its parent once, as a local child.
   - The turn ends with a second mark the child's device writes where it ends the turn itself: `session.status` with
     state `idle`, reason `instruction_ended` and the instruction's ID, with `turn_ceiling` when the child accepted
     another prompt during that turn.
     Only an end mark above the instruction's start mark in the child's event order
     ends that instruction's turn.
     The parent's device reads no `session.hook` event of a remote child (unlike
     section 7 item 4, "Result and notice"): a `Stop` or `StopFailure` ends no turn there, so a turn the platform
     continues after a retryable model error stays the instruction's turn.
   - A child whose instruction cannot be handed over answers `refused` with a code, which fails the parent's
     `subagent.instruct`.
     A placed child whose request does not arrive fails after 600 s from a drained inbox pull, at
     most 3600 s from first sight.
     A refused instruction, or one whose operation is no longer `accepted` or
     `executing`, keeps no task (section 2) and is not listed in `child_prompts`.
   - The child's device reports with the child's state whether a job runs in one of its work VMs (`jobs`); this is
     implemented with the subagents (step 4), not with the runner's release (step 2) as Implementation 2 says.
     Since the addendum PR-5503 of ADR-093 the report counts a job of a session below the child on that device as well.
     Since the addendum PR-5608 there it also counts a job from before a restart of the daemon.
   - Children of a task with a dedicated Mac also stay on the parent's device, as those of a dedicated VM.
   - The parent's device closes a remote turn before it pings it; a restarted parent's device pings the turns of live
     remote children that ended within the last hour again, with the same ping ID, and the guest drops a repeat.
6. **Test runs and CI checks (section 8).**
   - The source keeps waiting for a handed run after its own restart (decided 2026-12-05 by the person instructing
     the task); a run whose result never comes ends `failed`/`timeout` after its limit plus two hours.
     A target
     restart ends the run `failed` and never repeats it.
     A handed run is cancelled on the target when its task closes
     or its session ends.
     The target skips a run accepted 25 minutes or more ago, so the hub's 30-minute expiry ends
     it instead of a late start.
     The source takes only the result the hub attests, written by the target.
   - **The result before the hub attests it.**
     While `handed_runs_out` of the source's device state lists nothing for
     a handed run yet, the source also takes the first `operation.result` of the operation signed by the device it
     handed the run to (the target), as soon as it reaches the source's inbox; once the hub lists the run ended with a
     result, the source takes exactly that attested one.
   - A CI check uses the device-wide hint `handover_room` for the controller's `capacity` probe and asks
     `POST /v1/device/ci-handovers/room` before it uploads anything; a refused check backs off per size.
     A check that
     the target never started may run on the source after all; one that started is never repeated (D-14).
     For a CI
     check, short counts waiting `ci` starts as well as `work` starts, because both use one admission.
   - **Booked (section 1).**
     A handed test run or CI check stays booked on its target after it started until a
     heartbeat or connect of the target came 15 s (one heartbeat interval, `SAMPLE`) after its start; before, its VM
     is in no capacity sample the hub has, so the hub would count its room twice.
7. **The note on the task page (section 9).**
   The note shows while the session the newest `task.moved` row names (the
   released one) is the current main session, is the session the current one repeats a cut turn from, or is the main
   session right before the current one - then only while the current one runs on the row's target device.
   After a
   later session, or when the follow-up runs on another device, no note is shown.
8. **Migrations.**
   Until IDs replace numbers (ADR-504), the later merge of the stack renumbers a migration that
   collides (decided 2026-12-05 by the person instructing the task).
9. **The device's bound of a cut is wider (section 6 steps 2 and 3, added 2026-12-07).**
   Besides the operations
   recorded since the turn began, the device keeps the turn for every open operation of the task (`received`,
   `accepted`, `executing`) whose class is not `read`, whatever its age - for example a `browser.open` of an earlier
   turn whose start is granted during the decision -, and for every browser action of the task in flight from its
   leaving check to its end, whatever call or operation it belongs to.
   The executing `workvm.request` or
   `browser.open` whose own start waits in the queue and the operations the gate refused stay aside.
   The device then
   answers `busy`; a cut is never taken where the text above would have refused it.
10. **What counts as a move, the booked need and a refused cut (sections 1, 3, 4 and 6; review of #672).**
    - Only the release itself makes a session a released one: an open mark, the device's answer `releasing` or
      `cutting`, or its `stopping` or `stopped` with `device_short`.
      The `device_short` of the first transition of a
      next session a move created never does, so a failed start, a later end or a follow-up after a normal end of the
      moved session creates and places its next session as after any other end and writes no further `task.moved`.
    - The mark stores the task's need at the request (its work VMs and its waiting starts).
      It stays booked on the
      target while the mark is open and for the next session until that session has a VM, so the start that caused a
      cut stays booked after the device withdrew it (section 6 step 3).
    - After the device answered `busy` to a cut, the job does not ask for a cut of that turn again: the task moves
      right after the turn (section 6 step 5), and no further request holds its prompts, refuses its operations or
      uses one of the round's releases.
    - The job asks the sessions of a short device in turn (section 4): never asked first, then the one asked longest
      ago, and only then the longest unused.
      An answer `busy` between turns (or no answer) sets no cooldown, but the
      session goes to the end of that order, so two sessions that keep answering `busy` never take both releases of
      every round while another session of the device is never asked.
      Since 2026-12-26 the job also leaves a session that answered `busy` between its turns alone for 5 minutes
      from that answer (`marks.BUSY_WAIT`), since the device answers so for as long as a move would lose files git does not hold
      (05-runner.md section 6.7); a prompt, `move_after_turn` and the cut do not wait for it.
      Every `busy` counts, also one to a refused cut or one with a turn after it, so the relief of a short device
      may come 5 minutes later; the simple rule is kept, since what caused the answer seldom goes sooner.
      The time is its own and not `MOVE_COOLDOWN` (30 minutes), which the balancing step uses after the same answer:
      balancing only evens out the load and can wait, while a short device needs its room back soon.
      Those 30 minutes count from the answer as well, also for one that came while the job listed its sessions.
      A subagent that worked on the device and has not ended keeps its task there, idle or not (`subagent_files`): its
      files exist only in its own workspace (ADR-1452, 05-runner.md section 6.7).
      The same holds for one on another device than its parent: the hub counts it itself (`remote_child_busy`).
    - A person's stop ends the hold (section 3 step 1): while the session is `stopping` with `device_short`, the hub
      holds back its prompts (whatever the switch says) and, behind the switch, refuses its task's operations only as
      long as no person asked to stop it
      (`session.control` `stop`).
      After a person's stop the end creates no next session, so a prompt creates the next
      main session at once and operations are accepted, as for every ending session.
    - The hub judges a slow work start entry by entry (section 1): each entry of the device's queue by
      `SLOW_QUEUE_SECONDS` (60 s, the bound of the runner's alarm; `agent_hub.capacity.room.waited_long` - since
      ADR-819 the scheduler orders by the load score alone and judges no queue), aged at the time the device sampled
      the queue; an entry it cannot read proves no wait and never fails a round, a prompt or the device's push.

## Addendum (2026-12-12): no workspace copy at the hub - section 8 is withdrawn

Owner decision of 2026-12-12, binding, verbatim: "agent hub soll keine code kopieren speichern, das macht git".
The hub stores no copy of code or of repository or workspace files in any form, also not encrypted, without exception.
Section 8 handed a `test.run` and a CI check of a device short of room to a device with room by a sealed copy the hub stored - the session's exported workspace (`spec.json` with `workspace.tar`) or the controller's head archive (`head.tar.gz`), as an object of kind `workspace` of up to 8 GiB, kept after its release (E-66).
That is exactly such a copy.

**Decision.**
Section 8 is withdrawn.
A `test.run` runs on the device of its session, where its workspace is; a CI check runs on the device whose controller holds its head archive.
A device short of room keeps them in its own admission (the work VM queue, the controller's queue) as before section 8.
Sections 1 to 7 (a moved task, a child on another device) are unchanged.

**Options weighed.**

1. *The target fetches the code from git* (`{repo, sha}`).
   A `test.run` tests the session's workspace, including what is not committed or pushed (its digest is the run's duplicate key); a run of a pushed commit only would change what the operation tests.
   And `test.run` exists for private repositories, whose fetch needs a credential: a runner device holds none (E-62, ADR-538), and the controller's GitHub credential is the one exception being removed (E-78).
   Not reliable without a credential on the target; refused.
2. *The session pushes first and the run names the commit.*
   The same credential problem on the target, and a run then no longer tests the state the session asked for; a silent push of unfinished work is a side effect the instruction did not ask for.
   Refused.
3. *A relay device-to-device through the hub, never stored.*
   Fits the rule, but it is a new mechanism: both devices online for the whole transfer of up to gigabytes, a streaming route the hub does not have (every device route reads a bounded body), and a transfer that breaks halfway leaves a run that cannot get its code.
   Not built here; it is the way to restore the move of test runs and CI checks should the owner want it (open point below).
4. *No handover* (chosen): the code never leaves the device that has it; nothing fails silently, nothing can be lost on the way, and the run or check waits for room where its code is.
   The price is that a short device does not pass its test runs and CI checks on.

**What changed.**

- Runner: `agent_runner/handover` is gone (the copy, the upload, the take, the CI handover, the reconcile step `handover`); the pipeline sends no `workspace_copy`; the CI area's `capacity` answers the admission only and `check` never refuses `handover_deferred`.
  An operation an older runner of the device marked handed (`handed_to`) or taken (`handed_in`) ends `failed` (`upstream_error`, retryable) with the reason "The handover of test runs to another device was withdrawn ..." - never run, never waited for (`Pipeline._withdrawn`).
- Hub: `agent_hub/handover` is gone; the registration takes no `workspace_copy` (`400 request_invalid`, like any unknown field) and answers no `handed_to`; the device state lists no `handed_runs`, `handed_runs_out`, `ci_handovers`, `ci_handovers_out` or `handover_room`; `/v1/device/ci-handovers` (post, room, report, cancel) is gone (`404`);
  a chunk of kind `workspace` is refused (`400` at `/kind`), a chunk or commit of a workspace upload that began before is refused, and no device reads a stored workspace copy.
  Nothing stored is deleted (E-66): the rows of `hub.context_object` of kind `workspace`, `hub.ci_handover` and the columns `hub.operation.handed_*` stay as they are; no job writes them any more.
- A run or check booked as handed when the update arrives: the hub no longer lists it, the target never takes it, the source ends it as above (test run) or the controller finds it `not_found` and marks the status `error` (`runner_restarted`, CI check), as for a check lost in a restart.
  The gate `AGENT_HUB_CAPACITY_MOVE` is off by default and set in no deployment file of this repository, so few or no such runs are expected.

**Open point for the owner (E-78).**
E-78 says that tests and CI checks run on any device and that no work is tied to a device.
With section 8 withdrawn, a test run is bound to the device of its session (which may still move, sections 3 to 6) and a CI check to the device of its controller.
This change records that as a consequence of the decision of 2026-12-12 in the existing row of E-78 among the open deviations of [KONZEPT part D](../KONZEPT.md#d-offen) (and the handover as removed in [E-67](../KONZEPT.md#e-67)); the owner decides whether a relay (option 3) restores the move or whether the binding is accepted.
