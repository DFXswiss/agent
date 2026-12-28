# ADR-910: A strained device takes no new session while another device has room for its work

Status: Accepted (2026-12-10, the owner's decision of the same day); amends [ADR-819](819-one-load-score-per-device.md)
§5 (the eligibility gets point 8) and with it rule [E-71](../KONZEPT.md#e-71) (the yes-or-no question before the order)
Amended by [ADR-1284](1284-the-least-strained-device-first.md) (2026-12-15): when every device is strained the least strained one comes first, and the gate `AGENT_HUB_CAPACITY_MOVE` this text names is removed (the moves of ADR-631 are always on).
Amended by [ADR-1452](1452-all-work-symmetric-across-eligible-runners.md) (2026-12-16, rule E-71 as changed): the order after this point is the occupancy once the device takes the work, then the score, then the devices in turn.
Corrected by the owner's sharpening of [E-78](../KONZEPT.md#e-78) point 6 of 2026-12-22 (ADR-2020 D-2020-14): "A work VM still starts on its session's device" below is today's state, an open deviation, never a rule; packages ML-18 to ML-20 of [runner-host-inventory.md](../runner-host-inventory.md) end it.
Amended by [ADR-2928](2928-a-device-takes-work-by-what-its-disk-really-holds.md) (2026-12-26): no free slot, pool VM or number of waiting VMs makes a device strained.
Amended by [ADR-3028](3028-a-new-session-joins-a-running-session-vm-of-its-program.md) (2026-12-26): the point applies to the devices left after a running session VM the session can join was looked for, so a strained device still takes a session that joins a VM there.

- [KONZEPT](../KONZEPT.md): [E-71](../KONZEPT.md#e-71), [E-58](../KONZEPT.md#e-58), [E-62](../KONZEPT.md#e-62)
- Deviates from DESIGN.md: no
- Summary: A device whose work VMs wait in its queue, that has no free VM slot, or whose free or promisable RAM is short is *strained*; it is no candidate for a new session while another device that passed every other point of the eligibility is not strained.
  When every such device is strained, or none is, the order of ADR-819 is unchanged.
  A work VM still starts on its session's device: the workspace mirror and its sealing bind it there, and the built way to another device (ADR-631, task move and handed test runs) stays behind its hub switch.

(Numbered after its pull request, `adr/README.md`.)

## Context

The owner, 2026-12-10, in the owner's words: "fix the placement in DFXswiss/agent so that work VMs (test runs, task
work VMs) don't queue for 45+ minutes on a full small device while other devices of the same workgroup have free
slots", "Session placement must weigh real capacity: free VM slots, memory headroom and the device's queued work-VM
demand, so a device with a long queue gets no new sessions while others have room", and "A queued work VM may start on
another device of the same workgroup/org when its own device has no slot (keep whatever isolation, credentials and
data-locality rules the code enforces; if a work VM truly must stay with its session, say why in the PR and instead
prevent the overload via 2 plus a cap on queued demand per device)".

Measured the same day (monitoring of the organization, about 16:30 UTC), three platform devices of one organization:

| Device | RAM | CPUs | VM slots | free | sessions | work VMs queued |
|---|---:|---:|---:|---:|---:|---:|
| small | 32 GiB | 12 | 3 | 0 | 52 | 26 (208 GiB queued; promised 33600 of 57344 MiB) |
| large 1 | 256 GiB | 36 | 28 | 10 | 63 | 0 |
| large 2 | 512 GiB | 36 | 59 | 43 | 70 | 0 |

Two tasks got "no work VM could start yet (waited 30/45 minutes)" three times in a row, and each `test.run` timed out.

### Why sessions kept landing on the small device

1. **The order sees no queue.**
   Since ADR-819 (2026-12-08) the scheduler orders the eligible devices by one load score,
   the larger of CPU use and RAM use, and nothing else.
   The key of ADR-626 that put a device whose work starts waited
   behind every other device went with that order.
   The VM start queue, the free slots and the promised RAM are in
   every heartbeat (`vms_queued`, `memory_queued_mib`, `vm_slots_free`, `memory_free_mib`) and drive only the capacity
   warning, which orders nothing.
2. **The room for a session is unbounded.**
   A workgroup with a running VM on a device has room there for any number of
   sessions (ADR-075 addendum 2: the runner measures the VM's room itself).
   So the small device stayed eligible with
   no free slot and 26 VMs in its queue, and its score - CPU and RAM of the host, not the demand waiting for it - was
   not reliably above the large devices' at every placement.
3. **What a task has stays where it is.**
   A task's subagents start on their parent's device and its work VMs and test
   runs on its session's device; only ADR-631 moves a running task, places a child or hands a test run elsewhere, and
   only while the hub runs with `AGENT_HUB_CAPACITY_MOVE=1`.
   Amended by
   [ADR-953](953-free-memory-as-macos-counts-it-and-the-hub-moves-a-stuck-work-start.md) decision 4: a task whose work
   VM start is stuck (waited 600 s in its device's queue) is moved by the hub's queue rule whatever the switch says; its
   work VMs stay on the session's device, the session moves.
   A follow-up's new main session (after a stop, a retry or
   a failover) is placed through `core.choose` like a new task.
   The platform's audit of 2026-12-05 to 2026-12-10 holds no release, move
   or handover of a test run or CI check, so the switch is off in production: no queued work VM ever moved.

### Why a work VM stays with its session

A work VM is not a free-standing job: the session's workspace is mirrored into its `/workspace` before every command
by the session's own runner (ADR-059 decision 11), and with the steps of P7 that mirror and the parameters and results
of `workvm.*` are sealed between the session's guest and the work VM's guest (ADR-538 §4a), which only the session's
device connects.
A work VM on another device would need the workspace mirror, the sealing and the command channel
across devices - a new transport between two runners that ADR-059 left out on purpose.
ADR-631 already solves the
case by moving what owns the VM - the whole task to a device with room, a test run with a sealed copy of its workspace
(`workspace_copy`, 13-work-vm.md §12.2a), a new child to a device with room - with the bookings, cuts and audits that
keep every guarantee.
This decision builds no second way beside it.

## Decision

### 1. Strain

`Capacity.strain` (`agent_hub/scheduler/core.py`) names why a new session's work would wait on a device, from the
counters the device reports (the hub computes, the device only reports, E-58, E-62):

- `queue` - VMs wait in its queue: `vms_queued` above 0, or the RAM they will take leaves less than a tenth of the
  RAM above the reserve (the warning's reason `queued`);
- `slots` - no free VM slot left after the new VMs of its pending sessions (`Fit.slots_free`, the starts in flight)
  and no ready pool VM (or an older runner's warning reason `slots`);
- `memory` - the really free or the promisable RAM is short (the warning's reasons `memory`, `promised`).

### 2. Point 8 of the eligibility

After points 1-7 of ADR-819 §5 (online, assigned, keys, paid, a fresh score, room for the session, not refused): when
at least one device that passed them is not strained, every strained device is no candidate for a new session
(`core.choose`, through `core.judge(..., strain=True)`).
The placement log names it
`not_eligible=<device>:strained(queue+slots)`.
When every device that passed points 1-7 is strained, all stay
eligible.
The order is untouched: the lowest stored score, then the smallest device ID (since [ADR-1452](1452-all-work-symmetric-across-eligible-runners.md), 2026-12-16: the smallest occupancy once the device takes the work, then the lowest stored score, then the devices in turn).

This is a yes or no, as E-71 requires for "Platz für die VM": a device on which the session's work VMs would wait
while another device would start them at once has no room for that session's work.
It keeps two properties of
ADR-819: no session waits that did not wait before (a single device, or devices that are all strained, are judged as
before), and devices that are alike keep their order (none strained, or all strained, decides nothing).

### 3. The cap on queued demand per device

The cap is point 8 itself: a single queued VM (`vms_queued` 1) already marks the device, so its queued demand gets no new
session on top while any device has room.
No figure of a "long" queue is introduced: the owner's rule E-71 forbids
thresholds in the order, and the smallest robust bound is the empty queue.
The large devices are not touched by a
short-lived entry for long: the queue counts only tickets still waiting (`agent_runner.admission.Admission.queue`), so
a VM whose start was granted leaves it, and when they are strained together the score orders them as before.

**What the cap does not reach.**
Point 8 caps the demand that *comes to* a device: no new task and no follow-up's new
main session lands on a device with a queue while another device has room.
It does not cap the demand of the tasks
that already run there: their work VMs and test runs start on their session's device and their new subagents on their
parent's device, so a device that was full before the roll-out (the small device of the finding, 52 sessions) keeps
its queue until those tasks end or ADR-631 moves them.
ADR-631 is that second half of the cap and is built: with
`AGENT_HUB_CAPACITY_MOVE=1` a device that is short (`agent_hub.capacity.room.is_short`: its capacity warning on and a
work start waiting longer than 60 s) releases its tasks to a device with room, a test run waiting there is handed to a
device with room with a copy of its workspace, and a new child starts on a device with room.
No hub-side cap beyond
those two is possible without a work VM on another device than its session (rejected above): a work VM request of a
running session is the runner's admission on that device, and the hub can only refuse it, which would fail the session's
work instead of letting it wait.
Whether the switch goes on in production is the owner's decision per environment
(Consequences).

### 4. What does not use it

The targets of ADR-631 - a moved task, a child placed elsewhere, a handed test run or CI check - are the scheduler's
eligible devices (`agent_hub.capacity.room.eligible`, which calls `judge` without `strain`), and point 8 does not apply
to them.
Their own room test (`agent_hub.capacity.room.has_room`: the capacity warning off, the free RAM less the queue
covers the start's need and the bookings) already asks what a start needs; applied before it, point 8 would let a
device that is not strained but lacks that RAM take away a strained device that has it, and a move or a handed run
that found a target before would find none.

## Consequences

- New tasks go to a device with room for their work.
  On the measured day the small device would have taken no new task
  while the large ones had free slots and empty queues.
- The next main session of a task already on a strained device (after a stop, a retry or a failover; every path through
  `core.choose`) leaves that device whenever another device has room; it continues from its checkpoint there as every
  follow-up on another device does, and its new work VMs start there.
- Sessions that already run on a strained device stay there, with their subagents and work VMs; its queue drains as they
  finish.
  Moving them is ADR-631's job and needs `AGENT_HUB_CAPACITY_MOVE=1` (the owner's switch of the hub's
  environment; no device changes).
  Until it is on, the existing demand of a full device is not capped (section 3).
  Amended by [ADR-953](953-free-memory-as-macos-counts-it-and-the-hub-moves-a-stuck-work-start.md) decision 4: a
  session whose work VM start is stuck (waited 600 s in the device's queue) is moved whatever the switch says.
- The roll-out changes no stored data, no contract, no runner and no migration.
  A hub process that starts with this
  code judges the next placement by point 8; a session already placed, a VM in a queue and a running turn are not
  touched.

## Alternatives

- **A key in the order** (strained devices last, then the score): equal in effect, but a second key of the order, which
  E-71 forbids in the owner's words ("keine Stufen, keine Schwellen").
  Point 8 is a yes or no before the order.
- **A strained device never eligible** (also when every device is strained): a workgroup with one device, or with every
  device busy, would wait although a device could take the session - a regression against ADR-819.
- **A work VM on another device than its session**: rejected above (the workspace mirror and its sealing).
- **Switching `AGENT_HUB_CAPACITY_MOVE` on in the code** (default on): it changes how running tasks behave - turns are
  cut and repeated, tasks move - which is the owner's switch per environment (the hub's environment, ADR-631 implementation note 1), not a
  side effect of a merge.
