# ADR-1284: When every device is strained, the least strained one takes the session

Status: Accepted (2026-12-15; order of the task owner).
Amends [ADR-910](910-a-strained-device-takes-no-new-session-while-another-has-room.md) and [ADR-819](819-one-load-score-per-device.md) section 4.

- [KONZEPT](../KONZEPT.md): [E-71](../KONZEPT.md#e-71)
- Deviates from DESIGN.md: no
- Summary: Among devices that are all strained, the hub places a new session on the device with a free VM slot before one without, with RAM that is not short before one whose RAM is, and with the shorter VM queue before the longer, and only then by the load score; a child of a subagent request leaves a strained parent device as well.

(Numbered after its pull request, `adr/README.md`.)

## Context

The owner's rule of 2026-12-15, in the owner's words: „agent hub muss immer dort einen platz zuweisen wo das gerät am wenigsten ausgelastet ist“.
The finding of the same day: a Mac mini M6 with its capacity warning on, 0 of 3 VM slots free and 10 VMs in its queue kept receiving new sessions and queued work VMs while a Mac Studio M5 Ultra had 36 of 59 slots and about 300 GiB free.

Point 7 of the scheduler (ADR-910, `agent_hub.scheduler.core`) keeps a strained device out while another device that passed the points before is not strained.
A device is strained by `queue` (any VM waits in its queue: `vms_queued` above 0), `slots` (no free slot after the new VMs of its pending sessions and no ready pool VM) or `memory` (the really free or the promisable RAM is short).
Each strain is a yes or a no: a single VM in the queue of the Mac Studio, waiting for a few seconds behind a clone, makes it as strained as the Mac mini with ten.
With every device strained, all stay eligible and the load score alone orders them, so the device with the lower CPU and RAM percentage wins, however full it is.
The hub's placement log of that day was not at hand for this change; the counters of the two devices fit this path.
The only other path by which a full device wins a new session over one with 36 free slots is point 8: three start failures of the other device within 30 minutes (`failing(<n>)` in the placement log), which this decision leaves as it is.

A second path ignores point 7 by design: the child of a `subagent.request` (ADR-631 section 7, `agent_hub.operations.placement`) stays on its parent's device while that device has room by its capacity warning and RAM, whatever its queue and slots.
With the hub switch `AGENT_HUB_CAPACITY_MOVE` off, every child starts on its parent's device without any judgment, so the subagents of a task on the Mac mini all started there.
A third path is no new session at all: the work VMs of a session start on its own device (ADR-059 decision 11) and wait in its queue there.

## Decision

1. `agent_hub.scheduler.core.room_key` says how strained a device is, smaller first: whether it lacks a free slot and a ready pool VM, whether its RAM is short, and how many VMs wait in its queue; it is `(0, 0, 0)` for a device that is not strained.
2. A new session (`judge` with `strain`) is ordered by `room_key`, then by the stored load score, then by the device ID.
   While any eligible device is not strained, only such devices stay eligible (ADR-910) and the key is the same for all of them, so the order of ADR-819 is unchanged.
   When every eligible device is strained, a device with a free slot comes before a full one, one with RAM before one without, the shorter queue before the longer, whatever the scores.
3. A child placed by the hub (behind `AGENT_HUB_CAPACITY_MOVE`) stays on its parent's device only while that device has room and is not strained; otherwise it goes to the first other candidate with room, the least strained first.
4. The targets of a move of ADR-631 (`agent_hub.capacity.room.eligible` without `strain`) keep the order of the scores: their own room test asks for the RAM the move needs.

The device class does not enter the key: the counters already say what a device of class M5 or M6 can hold (its slots and RAM follow from its own budget and, for M5, its overcommit), and `offered_sql` keeps a device whose class does not offer the session VM's size out before the judgment.

## Consequences

- The case of 2026-12-15 places on the Mac Studio, also while one VM waits in its queue (`tests/platform/hub/scheduler/test_strain.py`).
- A workgroup whose devices are all strained still never waits for the strain: nothing becomes ineligible.
- A queued work VM start on a full device is moved with its task as before by the rule of ADR-953 (`agent_hub.capacity.stuck`, after 600 s, onto a device with room); this decision changes only where new sessions and children go.

## What stays open

- With `AGENT_HUB_CAPACITY_MOVE` off, a child still starts on its parent's device, also a full one: the remote start of a child needs runners that take it (ADR-631 section 7), and switching the gate on is the operator's step.
- A session that already waits on a full device for its VM is placed again only after the device refuses it (`capacity_exhausted`, ADR-819 section 5 point 7); moving it earlier is not built.
