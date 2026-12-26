# ADR-1284: When every device is strained, the least strained one takes the session

Status: Accepted (2026-12-15; order of the task owner).
Corrected by the owner's sharpening of [E-78](../KONZEPT.md#e-78) point 6 of 2026-12-22 (ADR-2020 D-2020-14): "A work VM still starts on its session's device" below is today's state, an open deviation, never a rule; packages ML-18 to ML-20 of [runner-host-inventory.md](../runner-host-inventory.md) end it.
Amended by [ADR-1452](1452-all-work-symmetric-across-eligible-runners.md) (2026-12-16): after the strain the order is the occupancy, then the score, then a turn of the devices (decision 2), and a child stays with its parent only while the parent's device is also as little occupied as the best other candidate (decision 3).
Amends [ADR-910](910-a-strained-device-takes-no-new-session-while-another-has-room.md), [ADR-819](819-one-load-score-per-device.md) section 4, [ADR-953](953-free-memory-as-macos-counts-it-and-the-hub-moves-a-stuck-work-start.md) and [ADR-631](631-a-task-moves-off-a-device-short-of-room.md) (its gate is removed).
Amended by [ADR-2928](2928-a-device-takes-work-by-what-its-disk-really-holds.md) (2026-12-26): the order of strained devices reads the free RAM, the disk and the RAM the queue waits for, never a slot or a number of VMs.

- [KONZEPT](../KONZEPT.md): [E-71](../KONZEPT.md#e-71)
- Deviates from DESIGN.md: no
- Summary: Among devices that are all strained, the hub places a new session on the device with a free VM slot before one without, with RAM that is not short before one whose RAM is, and with the shorter VM queue before the longer, and only then by the load score; a child of a subagent request leaves a strained parent device as well.
  A work VM start waiting on a full device moves its task after 60 s to a clearly less strained device with a free slot, not only after 600 s.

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
With the hub switch `AGENT_HUB_CAPACITY_MOVE` off (its default, `HubConfig.capacity_move` false), every child started on its parent's device without any judgment, no task was moved off a short device by ADR-631, and no prompt was held for a move, so the subagents of a task on the Mac mini all started there.
A third path is no new session at all: the work VMs of a session start on its own device (ADR-059 decision 11) and wait in its queue there.

## Decision

1. `agent_hub.scheduler.core.room_key` says how strained a device is, smaller first: whether it lacks a free slot and a ready pool VM, whether its RAM is short, and how many VMs wait in its queue; it is `(0, 0, 0)` for a device that is not strained.
2. A new session (`judge` with `strain`) is ordered by `room_key`, then by the stored load score, then by the device ID.
   While any eligible device is not strained, only such devices stay eligible (ADR-910) and the key is the same for all of them, so the order of ADR-819 is unchanged.
   When every eligible device is strained, a device with a free slot comes before a full one, one with RAM before one without, the shorter queue before the longer, whatever the scores.
3. A child placed by the hub stays on its parent's device only while that device has room and is not strained; otherwise it goes to the first other candidate with room, the least strained first.
4. The targets of a move of ADR-631 (`agent_hub.capacity.room.eligible` without `strain`) keep the order of the scores: their own room test asks for the RAM the move needs.
5. A work VM start waiting on a **full** device (no free VM slot and no ready pool VM) moves its task from 60 s on (`agent_hub.capacity.stuck.EARLY_QUEUE_SECONDS`, the runner's own alarm bound), not only from 600 s (ADR-953).
   Its targets are only the devices with room for the task (ADR-631) that have a free slot or a ready pool VM and are strictly less strained than the full device (`early_candidates`, `strain_key`).
   Against flapping: 60 s of waiting, a target that is clearly better by that order, the move cooldown of ADR-631 (`marks.MOVE_COOLDOWN`), and nothing recorded before 600 s when no such target exists, so the rule of ADR-953 keeps its rows and its outcomes from 600 s on.
6. **No switch** (the owner's rule of 2026-12-15 through the orchestrator, in its words: "a bug fix never sits behind a feature switch"; placing work on a full device while others have room is a bug).
   The hub switch `AGENT_HUB_CAPACITY_MOVE` (`HubConfig.capacity_move`) is removed from every code path.
   Always on, in every environment: the least loaded placement, a child leaving a strained parent device, the moves of ADR-631 off a short device (the job, the prompt path, the end of a turn), the held prompts and refused operations of a moving task.
   So are the release requests, `capacity_move: {api: 1}` in the device state and the early moves of decision 5.
   A hub whose environment still sets the variable starts, ignores it and names it once as retired (`agent_hub.config.RETIRED_VARIABLES`); no operator has to do anything for it.
   Protocol compatibility is no switch: the runner announces the feature `capacity.move` (`agent_hub.device.features.CAPACITY_MOVE`, `agent_runner.sync.ws.FEATURES`), and the hub uses these parts only with devices that announced it.
   An older runner's parser refuses the answer `child_elsewhere`, and an older runner does not claim a start outside the permitted access (contracts/changes/ADR-631.md, ADR-775 section 3).
   So a child goes elsewhere only when the parent's device and the child's both announced the feature (`agent_hub.operations.placement.device_for`).
   A move of ADR-631 and an early move of decision 5 go only from and to such devices (`agent_hub.capacity.room.for_moves`).
   `capacity_move` and `outside_claims` are sent only to such a device (`agent_hub.capacity.device_state`, `agent_hub.loki.device_state`).
   A device without the feature keeps the behaviour it had before: its children stay with it, no move of ADR-631 asks it to release a session, and the queue moves of ADR-953 after 600 s stay as they were.
   This amends ADR-631 (its gate), ADR-953 (its "whatever the gate says"), ADR-775 section 3 (`outside_claims` needs the log login and a runner of `capacity.move`) and every older text that names the switch.

The same day the owner decided the other half of the task through the orchestrator, in the owner's words: „wenn man nichts mitgibt bekommt man 1 Kern“ - default = 1 core when no size is given, for every guest.
It is recorded in [KONZEPT E-84](../KONZEPT.md#e-84) point 2 (also in `CONTRIBUTING.md` and `REVIEW.md`).
The [ADR-1085 addendum of 2026-12-15](1085-vm-sizes-are-cpu-packages.md#addendum-2026-12-15-sessions-of-an-older-guest) carries it out: the hub names the size (`default_cpus` of the device state), the runner only applies it.

The device class does not enter the key: the counters already say what a device of class M5 or M6 can hold (its slots and RAM follow from its own budget and, for M5, its overcommit), and `offered_sql` keeps a device whose class does not offer the session VM's size out before the judgment.

## Consequences

- The case of 2026-12-15 places on the Mac Studio, also while one VM waits in its queue (`tests/platform/hub/scheduler/test_strain.py`).
- A workgroup whose devices are all strained still never waits for the strain: nothing becomes ineligible.
- The ten queued starts of the Mac mini move to the Mac Studio after 60 s each, one task per release as ADR-631 books it (`tests/platform/hub/capacity/test_stuck.py`); on a device with a free slot a start keeps the bound of 600 s.
- A work VM still starts on its session's device (ADR-059 decision 11): the task moves, its next session runs on the target, and the start is made there.

## What stays open

- A runner older than the remote children of ADR-631 section 7 ignores `capacity_move` and cannot start a child whose parent is elsewhere; the runner of this tree carries that code (implementation step 4, `agent_runner.subagents.remote`), so this is no switch of the hub, only the protocol field a runner reads (`agent_runner.subagents.remote.moving`).
- A session that waits on a full device for its own session VM (placed, no VM yet) is placed again only after the device refuses it (`capacity_exhausted`, ADR-819 section 5 point 7); with decisions 1 and 2 no new session is placed on such a device while another has a free slot.

## Amendment of 2026-12-17 for a reported work queue

A work VM can be waiting for disk quota while the device still reports free agent VM slots.
When the heartbeat reports queued VMs and a fresh queue sample identifies a waiting work start, the hub considers its task for a move in the first rebalance round.
The 60 s bound in point 5 still applies to full devices without a positive queue count.
A hold, a future timestamp or a missing task ID cannot trigger an early move.
The existing release protocol, cooldown, checks for external effects and per-round limits still apply.
The workspace and the command channel stay with the session.
The hub can move a session only when it can safely release it.
