# ADR-631: A task moves off a device that is short of room while another device has room

Status: Accepted (2026-12-04, decided by the orchestrator on the owner's rule)

- [KONZEPT](../KONZEPT.md): [Idee 38](../KONZEPT.md#k-idee-38), [§7 Punkt 6](../KONZEPT.md#k-7-b6), [E-02](../KONZEPT.md#e-02), [E-35](../KONZEPT.md#e-35), [E-50](../KONZEPT.md#e-50)
- Deviates from DESIGN.md: no
- Summary: A task stays bound to one device with its sessions and work VMs, so a device that became short of room after the placement keeps all the load of its tasks while another device is idle. The hub moves a task to a device with room: between its turns through a release request the device decides itself under the locks of prompt delivery, of its subagents' instructions and of the task's work VMs; and in the middle of a turn that waits for a work VM when that turn has had no effect outside the platform yet (no operation other than a read, no work VM command, no browser action), by cutting the turn and repeating it from the final checkpoint on the device with room. A turn that had such an effect runs to its end and the task moves then, so nothing is ever done twice. A new subagent starts on a device with room when its parent's device has none, and a test run starts on a device with room. Only what is bound to its device technically still waits, each case with its reason. The task page shows a move afterwards.

The owner (2026-12-04, passed on by a person): no task may wait for a VM while another device has room. The four
questions this decision left open were decided on 2026-12-04 by the orchestrator on that rule (section "Decisions of
2026-12-04"). (Numbered after its pull request, `adr/README.md`.)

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
- **B. Move the task between its turns** (taken, sections 2 to 4): the next turn of the task starts on a device with
  room through the paths that exist (an end by the device, then a new main session that waits for the final
  checkpoint). Nothing running is lost.
- **C. Move the task in the middle of a turn** (as ADR-087 does for a failed device): ends the running turn - which by
  then works on with other tools, since the guest stops waiting after 33 s - with its subagents, jobs and operations
  (`end_operations` cancels `test.run`s), and can repeat outward actions of the interrupted turn. Taken with a bound
  (section 6): only a turn that waits for a work VM and has had no effect outside the platform yet is cut, so the
  repeated turn does nothing twice.
- **D. Place a new subagent on another device:** the load of the incident came from subagents of tasks on the busy
  device. Today a subagent's instructions, results and end are tied to its parent's device (`agent_runner/subagents/`
  `turns.py` and `controller.py` run there, and the parent's tools read its result there). Taken (section 7): a child
  on another device is reached through the hub and the synchronised events of its task.

## Decision

The terms short and room are those of ADR-626 (#626); the parts that need them are implemented after #626 is merged,
the others before (section "Implementation").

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

Between its turns (option B) a task moves when all of this holds; a turn that waits for a work VM is section 6, and
what stays bound to its device is section 5:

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
- for the job `capacity.rebalance` only: it has not moved in the last `MOVE_COOLDOWN` (30 minutes; no task swings
  between two devices). A prompt to the task (section 4) and `move_after_turn` (section 6 step 5) do not wait for it.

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
  shows `idle` with the note of section 9; its next follow-up creates the new main session through the
  path that exists after an end by the device (`resume_from`).

A suspended session costs the least to move: no VM of it runs.

### 5. What still waits, each with its reason

Only what is bound to its device technically, or what a move would end or do twice, still waits while another device
has room. Each case names why; nothing else waits:

- **a session with a terminal attached:** a person types in the pane of that device (E-52/E-56); ending the session
  would take the pane away from the person. The task moves at its first idle moment without a terminal;
- **the main orchestrator's session:** its keys live in its VM on that device, and an end or a suspend would end them
  (05-runner.md section 17.6; the reason `suspend_idle` leaves it out);
- **a session whose continuation the runner holds** (`kept_parents`, `turns.py:90`): the state of a credit or model
  pause or a due turn retry lives in that device's store until the runner continues the session; the task moves
  between turns after that;
- **a task with a dedicated Mac:** the box is in the stock of that device and is steered by its runner (ADR-325); the
  task moves after `mac.release`;
- **a pinned task:** a person bound it to that device (ADR-075 section 6);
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
- **a subagent's turn that waits for a work VM:** its instruction is handed over on the parent's device
  (`agent_runner/subagents/instructions.py`, `turns.py:175`), there is no prompt event to deliver again, the parent
  addresses the child by its `session_id`, and the parent's own turn usually runs while the child works; the child
  goes on waiting. New subagents start on a device with room (section 7), so they rarely wait at all;
- **the cooldown `MOVE_COOLDOWN` of the job** (section 2): a task moved off a device is not moved again by the job for
  30 minutes, since every move ends its work VMs and a task would otherwise swing between two devices; the prompt path
  and `move_after_turn` (section 6 step 5) do not wait for it;
- **`REBALANCE_PER_ROUND`** (section 4): at most two releases per short device and round of 15 s, so the targets get
  the checkpoints and starts one after the other; a third task of the same device moves 15 s later;
- **work that runs and cannot continue elsewhere** - a job or tool call in a work VM, an operation in progress, a
  test run already running: a move would end it. The task moves when it has ended (section 2); a test run that has
  not started yet starts on a device with room (section 8);
- **the work VMs and the browser of a session:** they run on the session's device, since `/workspace` mirrors its
  workspace and every call goes through its journal (option A is not taken). Their start waits only as long as the
  turn is not cut (section 6) or the task does not move (sections 2 to 4).

### 6. A turn that waits for a work VM (option C with a bound)

The case of the incident: a turn whose work VM start (a `workvm.request`, an implicit start of a tool call, or a
browser start) waits in the queue of a short device.

1. **When.** The task's device is short (section 1), its VM start queue (VM-QUEUE) holds a work start of the task's
   main session (kind `work`, its `task_id`) that waits longer than `SLOW_QUEUE_SECONDS`, another device has room for
   the task, and section 5 names none of its cases, the waiting start itself and its operation aside. The job
   `capacity.rebalance` checks this every round.
2. **The bound: no effect outside the platform since the turn began.** The turn began when the device moved the main
   session to `working` for the queue prompt the hub delivered last (the device's time of that transition). Since then:
   - no operation of any session of the task was requested (the operation's `requested_at`, a device time as well)
     whose class (`contracts/ops/classes.json`) is not `read`, except the `workvm.request` or `browser.open` whose
     start waits, in any state but `rejected` and `denied` (refused before any effect); so no GitHub write, merge,
     review, scan, question, subagent, test run or other run, whether it succeeded, failed, still runs or was only
     received. A work VM has no platform credential: a GitHub effect of a task goes only through its operations;
   - no work VM tool call other than `workvm_status` and `workvm_sync` (so no `workvm_exec`, `workvm_browse` or
     `workvm_kill`) and no action of the platform browser of a session of the task was taken (they reach the
     internet);
   - no other session of the task has a turn running (section 5).
   The hub checks the operations it has; only the device knows the work VM tool calls, the browser actions, the
   operations it has not handed to the hub yet and which prompt started the running turn, so it checks those when it
   decides (step 3).
3. **The cut request.** The hub sets the mark `release_requested` with `cut: true`, the target and `prompt_event_id`,
   the queue prompt it will deliver again (the one `redeliver_event_id` names, `agent_hub/sessions/failover.py:117`),
   and checks the operations of the bound in the same transaction under the task's lock (`lock_task`); while the mark
   is set, a new operation of the task's sessions is refused with a retryable answer that the task is moving, and the
   acceptance of an operation re-reads the mark under the same lock (`register` takes `AUDIT_LOCK` and then
   `lock_task`, `agent_hub/operations/register.py:456` and `:482`), so no operation slips between the check and the
   mark. The device decides under, in the order of section 3 step 2, the `Deliverer.lock` of the main session, the
   `Turns.lock` of every live subagent and the per-VM locks of the task's work VMs, never waiting:
   1. **The gate first.** Before it checks anything it closes the gate of the task: from that moment the session
      journal refuses every new work VM tool call and browser action of the task's sessions, and the operation
      pipeline every new operation of them, with the message that the task is moving. The gate is a flag set without
      an await, so no call can begin between the decision to check and the gate.
   2. **Then the checks.** It answers `cutting` only when all of this holds: the main session's running turn was
      started by exactly the queue prompt `prompt_event_id` (not by a `platform_prompt` or a `typed_prompt`, and not a
      later turn the hub has not seen yet); that turn is the one that waits for the work VM start; no work VM tool call
      of the task runs (`WorkVms.calls`, `agent_runner/workvm/manager.py:541`) and the journals of the task's work VMs
      and browser hold none of step 2 since the turn began; `runner.operation` and the operation pipeline
      (`agent_runner/operations/pipeline.py`, also rows held before their registration) hold no operation of the
      task's sessions requested since then of a class other than `read`, the waiting start's aside; and no other
      session of the task is `working` or `resuming`. Otherwise it answers `busy` and opens the gate again.
   3. **The cut.** With `cutting`, still under the locks, it moves the session to `stopping` with reason
      `device_short`, ends the waiting start's operation `failed` with reason `device_short` and takes the start out
      of its queue, so its slot is free (as `end_operations` does for a session's operations), interrupts the turn
      (`guest.control(session_id, "interrupt")`, the path of `control` `interrupt` in
      `agent_runner/prompts/deliver.py`), sends `session.release {outcome: "cutting"}`, and then ends the session
      `stopped` with reason `device_short` and uploads its final checkpoint, as in section 3 step 3.
4. **The repeat.** The end creates the next main session on the target as in section 3 step 4, and it repeats the cut
   turn: the prompt `prompt_event_id` is delivered again (`redeliver_event_id`, as for a successor of a failed device,
   ADR-087; the hub carries it forward for a stopped session, `agent_hub/sessions/prompts.py:172-173`), after the
   session restored the final checkpoint (`resume_from`). The prompts that arrived meanwhile follow in event order.
5. **When the bound does not hold.** No cut: the turn goes on, its start waits as today (and gets `timeout` after
   `WORKVM_QUEUE_SECONDS`), and the hub keeps the mark `move_after_turn` on the task. As soon as the main session is
   `idle` the release request of section 3 is sent at once (not at the next round, no cooldown), so the next turn
   starts on a device with room.

A subagent's turn that waits for a work VM is not cut (section 5); a new subagent starts where there is room
(section 7).

### 7. A new subagent on a device with room (option D)

Today a child lives entirely on its parent's device. For a child on another device the following is **added**; only
what names a file is used as it is:

1. **Placement.** For a `subagent.request` the hub (`agent_hub/operations/children.py`, today `parent.device_id`)
   keeps the parent's device when it is not short and has room for the child; otherwise it takes a device with room
   for the child (section 1, with the parent task's candidates and the child's size); with none, the parent's device
   as today. A device without the key of the task's workgroup scope is no candidate (the scheduler's key check,
   `agent_hub/scheduler/load.py:139-144`).
2. **Start.** The parent's device stays the executor of `subagent.request`: it records the child as its own (the
   record `own_child` reads, `turns.py:105`) with the instruction, the sender line (`speaker.for_child`, `turns.py:228`)
   and the limits, as today, and asks the hub to list the child for the chosen device with the initial prompt. The
   chosen device starts it through the session start, with the parent as `parent_session_id` and
   `depth = parent.depth + 1` (`subagents/controller.py`, `start_child`); its amender takes a child the hub lists for
   it with a parent on another device (added; today it refuses a child it did not ask for itself). The operation's
   result is `{session_id}` as today. Model access comes from the child's entry in the desired state of its device, as
   for every child.
3. **Instructions.** `subagent.instruct` keeps its executor on the parent's device (`Turns.instruct`), which writes
   the instruction with its sender line as a prompt of the child's session to the hub (added: the hub routes a prompt
   to a session of depth > 0 on its device; today the routing of follow-up prompts addresses the main session only,
   `agent_hub/sessions/prompts.py:259-266`). The child's device hands it over one per turn (added: the hand-over of a
   routed child prompt, in the place of `Turns.instruct`'s local hand-over) and answers its acceptance as an event; on
   that event the parent's device completes the operation. `subagent.stop` goes the same way as the stop of the child
   session.
4. **Result and notice.** The parent's device reads a remote child's `session.output` and `session.hook` events from
   its inbox (they reach the hub like every device event, and device pulls return them to the devices of the
   workgroup, `agent_hub/device/pull.py:72`) instead of the local outbox drafts (`subagents/results.py`), and pings
   `subagent.finished` when the end of a turn arrived. `get_subagent_result` answers the same; it may answer a few
   seconds later than for a local child.
5. **End.** A remote child ends with its parent: the hub lists it `stopping` when the parent ends (added; today the
   parent's device ends its children itself, `parent_ended`, `turns.py:275`), and the reconcile of the child's device
   stops a child the hub marks `stopping` (`controller.py`, reconcile, lines 61-63). Its work VMs run on its own
   device (scope `session`).

### 8. A test run on a device with room

A `test.run` whose device is short starts on a device with room for its VM. The session's device packs the copy of the
workspace it would give the run, encrypts it with the key of the task's workgroup scope and uploads it as an object,
as it uploads a checkpoint; the hub hands the operation to the target device, which fetches and decrypts the copy, runs
the command in a fresh VM and stores the log encrypted for the task as today. The result, the state and the log reach
the session through the operation as today.

A CI check of a pull request is not a hub operation: the CI controller asks its own runner over a local socket, and
`pull` counts only a pull request a session of that device created (`agent_runner/ci/area.py`). When `capacity` does
not fit, the following is added: the runner of the short device resolves the owner (`pull`) as today and hands the
check through the hub to a device with room, with the owner and the head (`ci.handover`); the target's runner runs it
like a local check, takes the head archive from GitHub itself and stores the log for the owner's task; the result comes
back through the hub to the short device's runner, whose controller sets the commit status as today.

### 9. What the person sees

No step before a move: the person is not asked. The task page shows a move afterwards as a note, "moved to <device>
because <device> had no room" (the names of both devices as the page shows devices), with the reason
(`device_short`, or `device_short` with `cut` when a turn was repeated), and the audit row `task.moved` names the task,
the source and the target device.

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
- The case of the incident - a turn whose work VM start waits - moves at once when the turn has had no effect outside
  the platform yet; the repeated turn starts from the final checkpoint, so its earlier reads are in its conversation.
  A turn that had such an effect still waits for its start (at most `WORKVM_QUEUE_SECONDS`) and moves right after its
  end. Nothing is ever done twice; the price is that a busy turn may still wait.
- A subagent on another device answers its parent a few seconds later than a local one (the events go through the
  hub), and a test run on another device first uploads and downloads the copy of the workspace.
- New load spreads over the devices: subagents and test runs go where there is room instead of queueing behind the
  parent's device.

## Implementation (follow-up pull requests)

Six pull requests, each with its tests. 1 comes first; 4, 5 and 6 use the scheduler's order of today and take #626's
terms once it is merged; 2 and 3 need #626.

1. Contracts (hub first): the release request with `cut` and `prompt_event_id`, the item `session.release` with the
   outcomes `releasing`, `cutting` and `busy`, the transition reason `device_short`, the listing of a child for another
   device and the routed child prompt with its acceptance, the handover of a test run with its workspace copy and of a
   CI check (`ci.handover`), the audit row `task.moved`.
2. Runner, between turns and the cut (sections 3 and 6): the release request `release {reason, within_s, cut}` in the
   device's desired state, the item `session.release {session_id, outcome}`, the leaving mark of a task's work VM
   scopes, the cut (withdraw the waiting start, interrupt, end); tests: the device answers `busy` with a terminal
   attached, with an open delivery row, for the orchestrator, when a prompt was accepted after the request, while a
   subagent of the task is `working`, when an instruction waiting for a child is handed over during the decision
   (`Turns.lock`), while a job started with `wait_seconds` 0 or a tool call runs, while a lock is held or a start of
   the task is in flight (never waiting), for a session in `kept_parents`; the decision does not consume the record of
   attaches `suspend_idle` reads; no `releasing` after `within_s`; the decision never takes `slot_lock`; after
   `releasing` a prompt routed late and a terminal attached late start no turn (the session is `stopping` before the
   locks are let go); a cut is refused (`busy`) after a `workvm_exec`, a `workvm_browse` or a `workvm_kill`, after a
   browser action, with an operation in `runner.operation` or the pipeline (also a held one) not handed to the hub,
   while another session of the task works, for a turn started by a `platform_prompt` or a `typed_prompt`, and for a
   turn other than the one `prompt_event_id` started; a tool call and an operation that begin during the decision are
   refused by the gate and the gate opens again on `busy`; after `cutting` every operation and tool call of the
   task's sessions is refused, the waiting start's operation ends `failed` with `device_short` and its slot is free.
3. Hub, between turns and the cut (sections 1 to 4 and 6; needs #626): the mark `release_requested` with its target
   and `cut` and `prompt_event_id`, the mark `move_after_turn`, `RELEASE_TIMEOUT`, held-back prompts and refused
   operations, carry-over's stop query leaving out `device_short`, `short` / `room` in #626's terms from VM-QUEUE and
   the work VM samples with every open mark and every moved session without a VM booked under the audit lock, the job
   `capacity.rebalance`, the prompt path of section 4, the next session created by every end of section 3 step 4 on
   the stored target (none for a closed task or after a person's stop), the repeat of a cut turn
   (`redeliver_event_id` = `prompt_event_id`), the cooldown of the job; tests: the
   bound of section 6 - a cut is never requested after an operation of any class but `read` in any state but
   `rejected` and `denied` since the turn began (one test per class), and an operation that arrives while the mark is
   set is refused; a turn that cannot be cut moves right after its end without cooldown; the repeated turn gets the
   prompt once and on the target; a task closed and a session stopped by a person during a release create no next
   session; a four-device simulation (one short, two with room, one pinned) for section 4 in which the second
   candidate takes a task when the best one is booked; a working session, a job, an operation, a waiting subagent, an
   attached terminal, a held continuation and a dedicated Mac each keep the task between turns; `busy` and a timeout
   deliver the held-back prompt to the old session; a prompt during the request starts the new main session at the
   end, also for a session that never delivered a prompt; a follow-up between `releasing` and `stopped` yields exactly
   one next session, on the target, with `resume_from`; the watchdog's `stalled` end and a device failure while
   `stopping` each clear the mark and create the next session; a late `releasing` and a late end after the timeout
   still create it, with the prompts handed back meanwhile; at most one next session per release; two hub processes
   never book the same room; a prompt path and a concurrent transition of the same task do not deadlock; the room is
   computed before the audit lock is taken, on both paths; the next session is placed on the target and waits for the
   final checkpoint; a task moves at most once in 30 minutes between turns.
4. Subagents on another device (section 7): the placement in `operations/children.py`, the listing of a child for
   another device and its start there, the hub's routing of a prompt to a session of depth > 0, the hand-over of a
   routed child prompt on the child's device and its acceptance event, the completion of `subagent.instruct` on the
   parent's device, results and `subagent.finished` from the inbox, the hub's `stopping` of the children of an ended
   parent; tests: a child goes to the parent's device while it has room and to a device with room otherwise; a device
   without the workgroup scope key is never chosen; an instruction to a remote child is handed over one per turn with
   the parent's sender line and completes the operation once; its result and its ping reach the parent; it ends with
   its parent and with `subagent.stop`; the waiting turn of a child is never cut.
5. Test runs and CI checks on another device (section 8): the encrypted workspace copy as an object, the handover of
   the operation, the run on the target, the result and log as today; `ci.handover` with the owner resolved on the
   short device and the result back to its controller; tests: a run of a short device runs on the target with the same
   files and modes; the copy is readable only with the workgroup scope key; a CI check that does not fit runs on a
   device with room and its commit status is set by the short device's controller.
6. Web and docs: the note of section 9 on the task page and the audit row `task.moved`; 02-data-model.md (the marks,
   the reason), 03-api.md sections 4.6.2, 4.6.3 (held-back prompts, carry-over) and 4.6.5, 05-runner.md (delivery,
   the release, the cut, remote children), 06-web (the note), 13-work-vm.md (test runs elsewhere), the runbook
   work-vms.md, and an addendum to ADR-087 (a task now also moves off a device that is short of room, and a cut turn
   is repeated as after a failed device).

## Decisions of 2026-12-04

Decided by the orchestrator on the owner's rule that no task waits for a VM while another device has room:

1. **Option C with a bound** (section 6): the hub may end a turn that waits for a work VM and repeat it from its
   checkpoint on a device with room, but only when the turn has had no effect outside the platform yet. A turn that
   had one waits to its end, and the task moves then. A comment, a push or a merge is never done twice.
2. **The other cases** (sections 5 and 8): a test run starts on another device with room. Waiting stays only where a
   move is technically impossible or would end running work, such as a terminal attached or a means bound to the
   device; section 5 names each with its reason.
3. **No step before a move** (section 9): the task page shows the move afterwards as a note.
4. **Option D** (section 7): a new subagent starts on a device with room when its parent's device has none.
