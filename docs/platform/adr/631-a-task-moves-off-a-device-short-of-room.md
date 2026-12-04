# ADR-631: A task moves off a device that is short of room while another device has room

Status: Proposed (2026-12-04)

- [KONZEPT](../KONZEPT.md): [Idee 38](../KONZEPT.md#k-idee-38), [§7 Punkt 6](../KONZEPT.md#k-7-b6), [E-02](../KONZEPT.md#e-02), [E-35](../KONZEPT.md#e-35)
- Deviates from DESIGN.md: no
- Summary: A task stays bound to one device with its session VMs, subagents and work VMs, so a device that became short of room after the placement keeps all the load of its tasks while another device is idle. The hub moves such a task to a device with room - at a turn boundary without loss, and during a turn only when the task's work VM or subagent would otherwise wait - with the successor machinery of ADR-087; the work VM itself stays on the device of its session.

The owner (2026-12-04, passed on by a person): no task may wait for a VM while another device has room. (Numbered after
its pull request, `adr/README.md`.)

## Context

Observed on 2026-12-04 at 16:30 UTC: one platform device had a load of 48.6 on 36 cores and, within the quarter of an
hour before, twelve work VM starts that ended with "No capacity for a work VM became free in time" after waiting in its
queue; another platform device at the same time had a load of 16 and 52 free slots.

What the code does today:

1. **New placements already follow the room.** The scheduler (`agent_hub/scheduler/core.py`, ADR-471 rule E-50) orders
   the devices by the capacity warning `Capacity.low` (CPU load over the admission's bound, or less than 10 % of the RAM
   above the reserve free, where `memory_free_mib` already subtracts the RAM of the work VMs waiting in the queue,
   `agent_runner/vm/capacity.py`) and then by the free RAM. Open pull request #626 adds the CPU load to that order for
   new and resumed main sessions. So a *new* task does not go to the busy device while another one has room.
2. **Everything else of a task stays where its main session is.**
   - A subagent is created on its parent's device (`agent_hub/operations/children.py`: `parent.device_id`).
   - A follow-up prompt goes to the task's current main session (`agent_hub/sessions/prompts.py`, routing), which lives
     on the device it was placed on, for as long as it is not stopped.
   - A work VM runs on the device of the session that uses it: its `/workspace` is a mirror of the session's workspace
     and every call goes through the session's journal (`agent_runner/workvm/manager.py`, module docstring); the queue
     of a busy device waits up to `WORKVM_QUEUE_SECONDS` (900 s) and then answers `timeout`.
3. **A task moves only when its device failed** (ADR-087, `agent_hub/failover/sweep.py`): the successor of the main
   session is created on another device from the newest checkpoint and takes the undelivered prompts and, when its turn
   was running, the interrupted prompt again (`agent_hub/sessions/failover.py`). A device that is online but full never
   gives a task away.

So a device that was the best choice at placement time keeps every later subagent, work VM and prompt of its tasks.
When several of those tasks start subagents and work VMs at once (A38 runs with review subagents), the device runs far
above its bound while another device is idle, and sessions wait 15 minutes for a work VM that never comes.

## Options

- **A. Remote work VM:** a session on one device gets its work VM on another. The mirror of `/workspace`, the journal of the
  calls and the SSH path of every tool call would cross devices; each device would have to trust and reach the others,
  and a work VM would outlive the failure of either device independently. Large and a new trust boundary; not now.
- **B. Move the task** (this decision): the hub moves the whole task - main session, subagents and the work VMs that go
  with them - to a device with room, with the successor machinery of ADR-087. The task keeps its checkpoint and its
  prompts; the work VMs are temporary by rule (13-work-vm.md: torn down after 30 minutes idle and when the session ends)
  and the new device starts new ones.
- **C. Wait longer or refuse sooner:** neither gives the waiting task room that exists elsewhere.

## Decision (proposed)

### 1. When a device counts as short

A device is **short** while its last capacity report has `Capacity.low` and at least one of: a work VM request waiting
in its queue (a new optional heartbeat counter `workvm_waiting`, the number of waiting requests), a subagent session it
refused with `capacity_exhausted`, or the CPU load over the bound for two heartbeats in a row. A device **has room** for
a task when the scheduler would place the task's main session there at level 1-3 without the capacity warning and its
`memory_free_mib` covers the task's work VMs at their current sizes (`hub.vm` rows of the task's work VMs, reported by
the runner).

### 2. At a turn boundary: move without loss

The hub job `capacity.rebalance` (every 15 s, like `failover.sweep`) looks at the tasks on short devices whose main
session is `idle` (no turn running) and that have no subagent in a turn and no work VM job running. For each, oldest
activity last, while the device stays short and another device has room:

- the main session ends `stopped` with the new reason `device_short` and its successor is created on the chosen device
  with the newest checkpoint (`sessions/failover.successor`, extended by that reason; an idle session takes no prompt,
  so the successor waits `requested` until the next prompt, like a session after a stop);
- its idle subagents end `stopped`/`device_short` (a main agent may ask for new ones);
- its work VMs go with the session (`session_ended`) on the old device;
- the audit row `task.moved {from, to, reason: device_short}` records it, and the task page shows it.

At most `REBALANCE_PER_ROUND` (2) tasks move per device and round, so a device that frees up is not emptied at once.

### 3. A follow-up prompt to an idle task on a short device

When a prompt arrives for an idle task whose device is short while another has room, the prompt starts the successor
on that device instead (same steps as section 2, in the transaction that stores the prompt). This is the common case
and loses nothing: no turn is running.

### 4. During a turn: only when something of the task would wait

A running turn is never ended because its device is busy. It is moved only when it would otherwise wait for room:

- **Work VM:** a work VM request (explicit or implicit) of a task on a short device that has waited
  `WORKVM_MOVE_AFTER` (60 s, the `SLOW_QUEUE_SECONDS` of the alarm) is answered by the runner with
  `workvm_unavailable` and the message that the task moves to a device with room, and the runner reports
  `workvm.waiting {session_id, waited_s}` to the hub. When another device has room, the hub moves the task as in
  section 2, with the interrupted prompt redelivered first (the successor rule of ADR-087 for a running turn) and a
  platform note in that prompt's context: "Your work VM could not start on the busy device; the task continues on
  another device. Request the work VM again." Without a device with room nothing moves and the request waits as today.
- **Subagent:** a `subagent.request` the parent's device refused with `capacity_exhausted` while another device has
  room moves the task the same way (the subagent request is part of the redelivered turn).

A job that is running is never ended by a move: the move waits until the task has no running work VM job (section 2)
or happens only for a turn that is already waiting (section 4), whose work VM has not started.

### 5. What does not change

- The work VM stays on the device of its session (option A is not taken).
- Pinned tasks (a chosen device or VM, ADR-075 section 6) never move.
- A task of an organization's own device moves only among the devices of that organization; a platform device only
  among platform devices the organization may use (the candidates of the scheduler).
- Dedicated Macs and workgroup VMs a person chose are not moved.

## Consequences

- No task waits 15 minutes for a work VM while another device has room; in the worst case it waits
  `WORKVM_MOVE_AFTER` and continues elsewhere from its checkpoint.
- A move restores from the checkpoint: repositories come back as a fresh checkout with the session's own changes
  (as after a device failure), and running work VM state is lost. Section 4 limits that to turns that are already
  stuck.
- The load of the operator's devices evens out over time, not only at placement.

## Implementation (follow-up pull requests)

1. Runner: heartbeat counter `workvm_waiting` (contracts change, `contracts/changes/`), `WORKVM_MOVE_AFTER` and the
   item `workvm.waiting`; tests: a request on a full device is answered after 60 s with the move message; a device with
   room is never left waiting.
2. Hub: `Capacity.short`, the job `capacity.rebalance`, the reason `device_short` in `sessions/failover`, the prompt
   path of section 3 and the move on `workvm.waiting` / a refused subagent; migration for the reason if the reason is
   a stored enum. Tests: a three-device simulation (one short, one with room, one pinned) for each of sections 2-4,
   the limit per round, pinned and own-device tasks never moving, and a running job never ended.
3. Docs: 03-api.md section 4.6.2 and 4.6.5, 13-work-vm.md, the runbook work-vms.md.

## Open questions for the owner

- Is the restart from the checkpoint during a turn (section 4) acceptable, or should a stuck turn rather wait for its
  device as today?
- Should a move also be offered to the person on the task page ("Move to a device with room") before the hub does it?
