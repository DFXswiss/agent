# ADR-1452: All work is distributed symmetrically across the eligible runners

Status: Accepted (2026-12-16; the owner's change of the automatic placement objective, through the task owner's agent).
Amends [ADR-819](819-one-load-score-per-device.md) sections 4, 7 and 11 and its open decision 3, [ADR-1284](1284-the-least-strained-device-first.md) decision 2 and 3 (the order after the strain), [ADR-631](631-a-task-moves-off-a-device-short-of-room.md) section 7 (the child's device) and [ADR-538](538-a-runner-is-only-hardware.md) section 4c point 4 (the device of a central build).
Changes the rule [E-71](../KONZEPT.md#e-71) as recorded there on 2026-12-16.
Amended by [ADR-3028](3028-a-new-session-joins-a-running-session-vm-of-its-program.md) (2026-12-26): a new session joins a running session VM of its workgroup and program first; the order below decides among the devices that offer the same.
Since rule [E-92](../KONZEPT.md#e-92) (2026-12-19, [ADR-1774](1774-every-vm-is-self-contained-and-placed-independently.md)) the "required affinity" of a session's work VMs, browser VMs, test runs and CI VMs below and the binding of a child to its parent are implementation gaps (ADR-1774 section 5), not decisions; the text below records the built state.
The owner's sharpening of [E-78](../KONZEPT.md#e-78) point 6 of 2026-12-22 (ADR-2020 D-2020-14) makes every such binding an open deviation, never a rule, also the preference of a child for its parent's device; packages ML-17 to ML-20 of [runner-host-inventory.md](../runner-host-inventory.md) end them.

- [KONZEPT](../KONZEPT.md): [E-71](../KONZEPT.md#e-71), [E-78](../KONZEPT.md#e-78), [E-76](../KONZEPT.md#e-76), [E-89](../KONZEPT.md#e-89)
- Deviates from DESIGN.md: no
- Summary: Every automatic placement of the hub takes the eligible device with the fewest active and reserved work units once it takes the work, counted across every organization and weighted by the cores when every device reports them; the load score of ADR-819 orders only equal occupancies, and equal devices take turns instead of the smallest device ID winning.
  Placements count one after another under the placement lock, so a burst between two heartbeats spreads.
  A balancing step of the job `capacity.rebalance` moves idle main sessions through the release protocol of ADR-631 where that makes the distribution clearly more even, never a running turn, a live work VM or bound work.

(Numbered after its pull request, `adr/README.md`.)

## Context

The owner's instruction of 2026-12-16, in the words of the task: "all work running on Agent must be distributed symmetrically across all eligible runners", with "existing device imbalance is also important" as a clarification of the same day.

The order of ADR-819 section 4 placed a new session on the eligible device with the lowest stored load score and broke ties by the smallest device ID.
Two properties of it contradict the new objective:

- **Herding** (ADR-819 section 7, recorded there as open decision 3): every placement between two measurements sees the same stored scores, and a session raises its device's score only once it works, one to three minutes later.
  A burst therefore lands on one device; the test `test_balance.py` asserted 17 sessions of one interval on the device of 12 cores.
- **A fixed bias**: equal scores - two idle devices at 0 %, two full devices at 100 % - always went to the smallest device ID.

A third property follows from both: the order never looks at how much work a device already has, so an uneven start (a device that joined late, a device that came back from maintenance) stays uneven.

## Inventory of the automatic dispatch paths

Every path of the hub that gives a device work, and what this decision does with it:

- Path: a new task, a follow-up after a stop, the attempt after a refusal, a model or context change, a monitor's session (`agent_hub.scheduler.load.decide`, callers in `tasks.service`, `sessions.prompts`, `sessions.retry`, `sessions.transitions`, `contexts.watch`, `models.choice`, `monitorops.placement`)
  - Now: the occupancy order, after the placement lock (`load.refreshed`).
- Path: the re-scheduling of waiting sessions (`agent_hub.scheduler.reschedule`), the attempt after a failed start (`choose(avoid=...)`)
  - Now: each session's transaction counts again after the lock, so a round spreads; the avoided device stays avoided.
- Path: the successor after a device failure (`failover.sweep.target`) and after a runner below the minimum version (`failover.outdated.decision`)
  - Now: the occupancy order, after the lock.
- Path: the successor of a resting monitor session whose device lacks the key epochs of its check (`failover.keyless.handle`, through `failover.outdated.decision`, ADR-940 §5)
  - Now: the occupancy order, after the lock.
- Path: a child of a `subagent.request` (`operations.placement.device_for`) and its attempt after a refusal (`sessions.child_retry.device_for`)
  - Now: the parent's device keeps the child while it has room, is not strained and is as little occupied as the best other candidate with room; otherwise the least occupied candidate takes it.
    A child bound to its parent (a test workgroup's shared VM, a dedicated Mac) stays as before.
  - Amended by [ADR-1774](1774-every-vm-is-self-contained-and-placed-independently.md) (gap V5, rule E-92) while the hub switch `child_anywhere` is on (`src/agent_hub/features.json`; off, the line above holds): the first placement of a child takes the first usable candidate with room in the one order of every candidate (`placement.order`: the strain, then this order).
    The parent's device is judged like any other, with no tie-break and no check of its own; without a usable eligible device that has room no device is named and the child waits or is denied (`placement.Waits`).
    The attempt after a refusal takes the same order at its creation; the sweep places it and a child that waited among the candidates of the same filter and room test (`child_retry.fitting`) by the scheduler's judgment of a new session (`load.choose_reaching`, `core.choose`).
    That judgment is stricter than `placement.order`, which judges without the strain point and without the expected work VMs (`capacity.room.eligible`).
    `choose` leaves out a strained device while an unstrained one passed the points before it (point 7), counts in a device's room the work VMs a new session lets expect (ML-22: their disk and their RAM, `Candidate.fit` with `expect_work`), and prefers the devices that open a subscription the session may run on (point 2a).
    So an unstrained device that took a child's first placement may be full for the sweep; the sweep then takes another device it judges with room, or the child waits (`test_child_independent_placement.py`, the scene of the expected work VMs).
    Both judge the parent's device like any other once its runner announced `subagent.beside` ([ADR-2928](2928-a-device-takes-work-by-what-its-disk-really-holds.md)); an older one is left out, because it starts no child it did not request in that moment.
    The attempt leaves the device its start failed on out while another one has room.
- Path: a move of ADR-631 off a short device and the queue moves of ADR-953 and ADR-1284 (`capacity.room.plan`, `pick`)
  - Now: the targets in the occupancy order; the moves themselves and their rules are unchanged.
- Path: a central image build (`centralbuilds.store.device_for`)
  - Now: the occupancy order.
- Path: the work VMs, browser VMs, test runs and CI VMs of a session
  - Now: unchanged, a required affinity: they start on the session's device (ADR-059 decision 11) and count through their session.
- Path: the runs once handed to another device (`hub.ci_handover`)
  - Now: none is handed since the ADR-631 addendum of 2026-12-12; rows of before still count as occupancy.
- Path: the platform checks of `.agent/ci.json` (the CI controller `agent-ci` on a pool device)
  - Now: **not covered**: the controller runs them in CI VMs of its own device; the hub places nothing there.
    Moving that dispatch to the hub is coordination work of [ADR-1316](1316-hub-work-runs-only-on-the-hub.md), outside this decision.
- Path: the election of a central executor, of a model access issuer (`models.dfx.issuer`) and of the executor of a build (`centralbuilds.store.executor_for`)
  - Now: unchanged: each is one function of one device, not work spread over runners; they keep their own rules.

## Decision

### 1. Occupancy

A device's **work units** are counted from the database at the placement (`agent_hub.scheduler.occupancy.counts`), across every organization and workgroup:

- every session placed on it in a state that takes a place (`requested` with a device - the reserved work - up to `stopping`); a child is a session like any other;
- every central build placed on it that has not ended (its newest row `building` or `upload`);
- every handed run that has not ended (`hub.ci_handover`, `booked` or `running`).

A session that ended, was suspended or failed leaves the count at once; no counter is kept beside the rows, so completions and changes of eligibility need no bookkeeping.

### 2. The order

Among the devices that are eligible (ADR-819 section 5 with ADR-910, ADR-1284 and rule E-78 point 6, all unchanged), the order is:

1. with the strain of a new session, the least strained first (`room_key`, ADR-1284; equal for every device that is not strained);
2. the smallest **share once it takes the work**: `(units + 1) / weight` (`occupancy.after`);
3. the lowest stored load score (ADR-819);
4. the turn (`occupancy.turn`): the rank of the device ID among the decision's devices, moved back by the decision's round, modulo their number.
   The round is the next value of the sequence `hub.placement_turn` (`occupancy.next_turn`, migration `20261217120940_placement_turn`), read once per decision under the lock of section 3.

The **weight** is a device's CPU cores (`cpus` of its capacity) when every device of the decision reports them, else 1 for every device.
Equal devices weigh the same, so equal work differs by at most one unit between them; a device with twice the cores takes twice the work.

There is no fixed preference of a device ID: the round grows by one with every decision and never goes back, also when the fleet returns to an equal state after its work ended.
So the first place among devices that are equal in every other key passes from one device to the next with every decision, and the unit left over when the work does not divide evenly falls on another device each time.
The same inputs - the candidates and the round - still give the same device, so a test or a replay of the placement log, which names the round (`round=`, section 5), finds the same choice.
A hash of the work's key was considered and left: keyed on a random task ID it gives a different device for the same scene in every run, and the lock of section 3 already serializes the decisions it would have spread.

### 3. No herding

`load.refreshed` reads the units after the placement lock (`agent_hub.scheduler.occupancy.LOCK`), right before each decision.
A second placement waits for the first one's commit and counts it.
It is a lock of its own since #2805 (until then it was the global audit lock): every booking that appends audit rows takes the audit lock first and the placement lock after it.
The judgement of a work start (#2805) and the placement of a waiting session ([ADR-2964](2964-a-placement-never-waits-for-the-audit-lock.md)), which append none, take the placement lock alone.
Every booking takes this one lock, so no two of them take the same room, and the one order leaves no circle (`agent_hub.scheduler.occupancy`, "Lock order").
The one lock order of the hub puts the audit lock after the organization's rows and before the scope heads and the rows of tasks (`agent_hub.workitems.store.LOCK_ORDER`, amended by #3075; it stood last before), so a booking of such a writer decides only after the events of its transaction.
The creation of a task therefore appends its events first and places its main session after them (`agent_hub.tasks.service.create_task`, recorded by `tests/platform/hub/workitems/test_lock_order.py`), as a follow-up prompt already did.
The candidates themselves carry no occupancy (`load.candidates` counts nothing), so a placement runs the count once, under the lock (`load.refreshed`).
A plan made before its row locks (`capacity.room.plan`, for example in `capacity.rebalance.prepare`) reads the count without the lock (`load.refreshed(locked=False)`) and only orders its targets by it.
The count is one read per table for all candidates, over partial indexes of only the counted rows (`session_device_occupying`, `central_build_device`, migration `20261216220500_central_build_device`).

### 4. What stays

Health and strain (ADR-910, ADR-1284, point 8 of rule E-78), the room of a VM and the capacity warning, keys, credit and organization boundaries, the task's model and program, the minimum runner version, a chosen device of a platform operator (a preference while it is eligible), the avoided device after a failed start, the refusal rule, the failover and every running job.
No running work is stopped or moved by the order.

### 5. The placement log

`scheduler.placed` names the units and weight of every eligible device in the order of the decision, after `candidates=`: `occupied=<device>:<units>/<weight>,...`.
After `not_eligible=` it names the decision's round, `round=<n>` (the value of `hub.placement_turn` the decision took), so a tie between equal devices can be replayed from the log.

### 6. Existing imbalance: balancing moves of idle work

The job `capacity.rebalance` runs one more step after the moves of ADR-631 and ADR-953 (`agent_hub.capacity.balance`).
It asks a device to release an idle main session through the release protocol of ADR-631 (`marks.request`): the device ends it at a safe point between turns and the task's next session starts on the target from the newest checkpoint.
The device may answer `busy`; an unanswered request expires.
It answers `busy` for as long as a move would lose files git does not hold, the session's own or those of a subagent that worked there and has not ended (05-runner.md section 6.7).
An idle session without an undelivered prompt gets no next session at the end of its release (ADR-631): its task rests without a session and starts its next one at its next prompt, on the stored target within the cooldown and by the occupancy order after it.
So a balancing move frees the busy device at once and the target takes the work only when the task goes on; while the task rests it counts on no device.

A session may move only when all of these hold, checked again under the audit lock and the row locks (`SKIP LOCKED`, the job never waits):

1. it is the newest main session of an open task, `idle`, without an open mark (a `suspended` session takes no place, section 1, so releasing it would balance nothing), and its device did not answer `busy` within the cooldown of ADR-631 (30 minutes): asking it again every round would hold its prompts back and keep the others from being asked;
2. it has been idle for at least 600 s (`IDLE_SECONDS`);
3. its task did not move within the cooldown of ADR-631 (`marks.MOVE_COOLDOWN`, 30 minutes) and waits for no move after a turn;
4. it is not bound to its device (a dedicated Mac, an orchestrator), not chosen onto it by a platform operator, and not busy (a subagent's turn, a remote child, a running operation, an open mark);
5. its task has no live work VM;
6. both devices announced `capacity.move`, and the target is an eligible candidate of the scheduler for the task with room for its need beside everything booked there.

It moves only when the target's share once it takes the session is strictly smaller than the source's share now.
For equal devices that is a difference of at least two units; afterwards the reverse move does not hold, so nothing oscillates.
Each move lowers the sum of the squared shares, so the moves end once the devices are within one unit (convergence).
The shares count the moves in flight: an open mark counts on its target and, while its session takes a place, no longer on its source.
The targets are tried in the order of their share once they take the session, as the scheduler orders, so with devices of different cores no improving target is passed over.
Equal shares keep the scheduler's order of the candidates (load score, then turn), never a device ID.
At most one such request per source device and round, never in a round in which another release was asked on the device, and at most five sessions judged per device and round.

**What stays in place:** every running turn and every state but `idle`; a `suspended` session; a session with live work VMs; a subagent; a task bound to its device or chosen onto it by an operator; a task within the cooldown; every session on a device without `capacity.move`; every session for which no eligible target improves the distribution.

### 7. Roll-out limits

- No feature switch: the owner's objective is the order of every environment; placing work unevenly while an equal device is idle is the defect this decision fixes.
- The placement lock is held from the count to the commit of each placement, and by a booking that appends audit rows the audit lock as well; under a burst placements queue behind it.
  The hub's bound of 100 ms per call (ADR-1191) was measured with the volume test before and after (`docs/platform/hub-call-inventory.md`, V6 and V7, runs 12 to 15; run 15 on the final code: V6 0 of 20, V7 0 of 370 over).
- The balancing moves end idle sessions and start them again elsewhere from their checkpoint: a person who writes to such a task sees its next turn start on another device, as after every move of ADR-631.
- Devices of an older runner without `capacity.move` keep their sessions; they take new work by the order as every other device.

## Consequences

- A burst between two heartbeats spreads over the eligible devices instead of filling one.
- Equal devices never favour one device ID.
- A device that joins or comes back takes the new work first until it is level, and idle work moves to it within the bounds of section 6.
- The load score decides only between devices with equal occupancy; a device with many idle sessions counts as occupied although its CPU is low.

## Amendment of 2026-12-17 for reservations

An open release reserves a unit on its destination while the source still runs the session.
Automatic placements count that unit until the release closes or the session ends.
Idle balancing uses its own net change, counting the incoming unit once and subtracting an occupying source.
A move refreshes the order under the placement lock, then checks RAM bookings.
Two moves can therefore spread even when the first destination has enough RAM for both.
The hub's central admission of a work VM start (WORK-START, 13-work-vm.md §2) orders the devices like a placement: the smallest occupancy first, the load score only between equal devices.
The caller's own device takes the grant when no other device is better or no release is possible, and its runner frees the room at the start.
To keep the call within 100 ms (ADR-1191), one admission weighs the bookings of at most four targets of a move, the least occupied first among those with room by their reported RAM; when none of them has room after its bookings, the start stays on the caller's device and the rebalance job or the ticket's next judgement weighs again.
A session start of a task that a device refuses for capacity goes back to the hub at once instead of waiting on the device (05-runner.md §3.8), so the hub's order decides its next attempt as well.
