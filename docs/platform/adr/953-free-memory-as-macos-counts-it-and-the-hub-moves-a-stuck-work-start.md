# ADR-953: The device counts free memory as macOS does, and the hub moves a task whose work VM start is stuck

Status: Accepted (2026-12-11, the owner's finding of the same day); amends [ADR-364](364-vms-on-demand-the-real-host-is-the-only-limit.md)
section 3 (the host's measured use), [ADR-819](819-one-load-score-per-device.md) section 2 (the RAM use of the load
score on macOS), [ADR-760](760-one-presentation-of-a-device.md) (the RAM a device uses) and
[ADR-631](631-a-task-moves-off-a-device-short-of-room.md) sections 4 and 9 (a move of a task whose work VM start is
stuck no longer needs the gate `AGENT_HUB_CAPACITY_MOVE`, decision 4), and, by decision 4,
[ADR-910](910-a-strained-device-takes-no-new-session-while-another-has-room.md) and
[ADR-087](087-device-failure.md) where they say only ADR-631 moves a running task and only with the gate on
Amended by [ADR-1284](1284-the-least-strained-device-first.md) (2026-12-15): the gate `AGENT_HUB_CAPACITY_MOVE` is removed, so ADR-631 always runs beside this rule, and a start on a full device moves from 60 s on (decisions 5 and 6).
Amended by [ADR-820](820-a-device-decides-nothing.md) (2026-12-21, rule E-76, work package WP-00): the queue time of a work VM (`WORKVM_QUEUE_SECONDS`) is the hub's `queue.workvm_s`, sent in the device state's `decisions`.
Corrected by the owner's sharpening of [E-78](../KONZEPT.md#e-78) point 6 of 2026-12-22 (ADR-2020 D-2020-14): "A work VM stays on its session's device" below is today's state, an open deviation, never a rule; packages ML-18 to ML-20 of [runner-host-inventory.md](../runner-host-inventory.md) end it, and moving the task is no way to place its VM.

- [KONZEPT](../KONZEPT.md): [E-71](../KONZEPT.md#e-71), [E-76](../KONZEPT.md#e-76), [E-62](../KONZEPT.md#e-62), [E-58](../KONZEPT.md#e-58)
- Deviates from DESIGN.md: no
- Summary: The runner reads the memory macOS really uses the way macOS counts it (app memory, wired and compressed; the file cache is free).
  The hub moves a task whose work VM start has waited 600 s in its device's queue - before the runner's own time-out of 900 s - to a device with room, also without the gate of ADR-631, at most once per task in 30 minutes; without room the task keeps waiting and its audit row `task.queue_wait` says why.
  The device only reports facts: its doctor adds the time since the queue's last grant, and the runner release's preflight - not the device - judges whether a queue that waits beyond the alarm bound still moves, so normal load no longer stops a release.

(Numbered after its pull request, `adr/README.md`.)

## Context

The owner, 2026-12-11, on a 32 GiB platform device, runner log 15:07-15:08 UTC: the request of ticket
`e02a50251d54cc31` had waited 1792 s with `reason=memory free_mib=8267..8390 need_mib=8400`; seven more requests had
waited 574-1262 s with `reason=queue`; `runner.alert workvm_start_wait ... queue_s=900 outcome=timeout` and
`implicit_start_failed error=timeout` followed.
`memory_pressure` reported 70 % free system-wide.
`agent-runner doctor`
reported `workvm_queue fail waiting=8 oldest_s=1798`, which stopped the runner release's preflight
(`release.red reason=doctor_failed`).

What the code shows (proven):

1. **`free_mib`** is `WorkVms._fits` -> `Deps.free_memory_mib` (`workvm/service.py`) -> `vm.capacity.compute`:
   `min(real room, promise room) - workgroup VMs in flight`, real room = physical RAM - `measured_used_mib` - 4 GiB
   base need.
   `measured_used_mib` was `Pages active + Pages wired down + Pages occupied by compressor` of `vm_stat`
   (`metrics.parsers.parse_vm_stat`).
   `Pages active` holds the file cache the host touched recently (file-backed pages
   such as the VM disk images read through the host), which macOS gives back on demand, and leaves out app memory on
   the inactive list. macOS itself counts used memory as app memory (`Anonymous pages` less `Pages purgeable`) + wired
   + compressed (Activity Monitor's "Memory Used"), and `memory_pressure`'s free percentage counts free, speculative and
     file-backed pages as available.
2. **One request held all**: `WorkVms._turn` is strict FIFO.
   A request that looked and did not fit held every request
   behind it (`reason=queue`) until it timed out after `WORKVM_QUEUE_SECONDS` (900 s), and its kept place
   (`_keep_place`) put it at the head again when its session asked again.
3. **8400 MiB** is the standard size (8192 MiB, `SIZES`) plus the VM's host share of 208 MiB (`VM_HOST_MIB`): the
   smallest size there is, so no smaller size could be offered.
4. **The hub** gets the queue in every heartbeat (`vms_queued`, `memory_queued_mib`) and every device sample
   (VM-QUEUE: each request's task, size, since and reason).
   ADR-910 keeps new sessions off a strained device; ADR-631
   moved a running task only with `AGENT_HUB_CAPACITY_MOVE=1`, which was off in production when this was decided (the switch is removed since ADR-1284).
   A work VM starts only on its
   session's device (ADR-910).
5. **The 900 s** is `WORKVM_QUEUE_SECONDS`: a request leaves the reported queue with `timeout` (`retry_after` 961 s)
   and keeps its place for 31 minutes.
   The doctor's `workvm_queue` failed `stuck` as soon as the oldest request had
   waited more than 60 s (`SLOW_QUEUE_SECONDS`), whatever the queue did meanwhile.

Inferred, not proven (no device data beyond the log lines): with `free_mib` 8.3 GiB by the old reading, the host used
about 20 GiB by `Pages active` + wired + compressed, while 70 % free by `memory_pressure` means about 10 GiB used by
macOS's own count - the gap of about 10 GiB is the active file cache.
The promise room was not the bound: it changes
only in steps of a VM, while `free_mib` moved by about 120 MiB within a minute.

## Decision

### 1. Free memory as macOS counts it

`parse_vm_stat` reads used memory as `Anonymous pages - Pages purgeable + Pages wired down + Pages occupied by
compressor`.
The file cache, free, speculative and purgeable pages are room the OS gives back.
A `vm_stat` without
`Anonymous pages` keeps the former reading.
The same reading feeds the admission (`measured_used_mib`), the heartbeat's
`vm_memory_used_mib` and `memory_measured_free_mib`, the device sample's `mem_used_bytes` and the RAM use of the load
score (`vm.hostload`): the device reports a physical fact, measured right (E-62); no field and no contract changes.
The
bounded promise (`MEMORY_OVERCOMMIT`) and the pressure pass stay as they are and still protect the host.

**Values stored under the old formula** (REVIEW.md, "A new formula, old data"): none is converted, rewritten or
deleted, and no row is invented.

- `hub.device_load` (ADR-819 section 3) keeps every row as measured: the rows before a device's runner release hold the
  RAM use and score of the old formula, the rows after it those of the new one; there is no marker between them but
  the time of the device's runner release.
  The table is append-only (E-66).
- The device's current score (`hub.device.load_score`, the copy of its newest row) and its stored `device.capacity`
  (`vm_memory_used_mib`, `memory_measured_free_mib`, `memory_free_mib`) are replaced by the first heartbeat after the
  release; a score of the old formula alone stops being fresh two intervals (30 s) after its last heartbeat
  (ADR-819 section 6), so no placement uses an old-formula score once the new runner reports.
- `hub.metric_sample` (the device's `mem_used_bytes`) and its rollups keep their values: the monitoring series of a
  device with much file cache drops at the release, one with much inactive app memory rises.
- `tests/platform/hub/stream/test_memory_formula.py` pins it: an old-formula row stays as stored, the next heartbeat
  adds a new row and takes over the score and the stored capacity.

### 2. The doctor reports facts; the release's preflight judges

The device decides nothing new (E-76, E-78): the queue keeps its strict FIFO order (Review 2 of f55d826a withdrew an
earlier look past a blocked request), and `check_workvm_queue` keeps its verdict - ok `empty`, ok `moving` up to the
runner's alarm bound `SLOW_QUEUE_SECONDS` (60 s), fail `stuck` beyond it.
With `stuck` it reports one more fact:
`granted_s`, the seconds since the queue last granted a request its VM - a new VM, a pool entry or a stopped VM started
again (a resume creates no `runner.workvm` row; Review 1 of 7080a3e) - which the daemon records at every grant as
`runner.sync_state` key `workvm_granted` (Unix seconds, `workvm.records.granted`), a measurement.

The runner release's preflight (`scripts/release/runner_update.py` `queue_moves`), not the device, judges: a failed
`workvm_queue` with `granted_s` at most `QUEUE_MOVES_S` (900 s, the runner's default request time-out) is a queue that
moves - normal load: logged `release.preflight workvm_queue_busy`, counted as a warning, no red release.
A queue that
granted nothing within that time, or an older runner that reports no `granted_s`, stops the release as before.
The
owner's operational check after a release still asks for `ok`.

### 3. What the hub already had

The device already reports the queue with every request's task, size, age and reason (VM-QUEUE), and the hub already
decides with it: ADR-910 keeps new sessions off a strained device, ADR-631 moved tasks off a short device behind the
gate `AGENT_HUB_CAPACITY_MOVE`, which was off in production when this was decided (removed since ADR-1284: the moves
are always on).
No smaller size is offered: the standard size is the
smallest.
On a device that is really full - every request standard, nothing ends - decision 1 cannot start the head
request; decision 4 moves its task.

### 4. The hub moves a task whose work VM start is stuck

The owner, 2026-12-11: work never sits in a queue for 30 minutes without the platform moving or starting it.
The hub's
job `capacity.rebalance` runs a rule of its own in every round, with the gate of ADR-631 on or off
(`agent_hub.capacity.stuck`; the device reports nothing new, E-71):

1. **Stuck**: a work start (kind `work`, no hold) in a device's fresh VM start queue that had waited longer than
   `STUCK_QUEUE_SECONDS` when the device sampled it.
   The bound is 600 s, below the runner's time-out
   (`QUEUE_TIMEOUT_SECONDS`, 900 s), at which the request leaves the reported queue (Review 2 of f55d826a: a bound of
   900 s first saw a request about 31 minutes after it was made).
   It is derived from what a move needs while the start
   still waits - a cut needs the waiting start: two request windows (`RELEASE_TIMEOUT` plus `DELIVERY_WINDOW` each: the
   first request and its answer, and after a `busy` between turns a second request; a `busy` to a cut is not asked
   again in that turn - the task moves at its end instead, item 4) and four rounds of the job (`INTERVAL_SECONDS`, 15 s,
   which also cover the device's 15 s samples of its queue): 900 - 2 x 120 - 4 x 15 = 600.
   The runner reports a request's age from its
   place's first age, so a request that timed out and came back through its kept place counts with it.
   The rule takes
   the task of each, when its newest main session runs on that device (`idle`, `suspended` or `working`) without an
   open mark.
2. **The bound against a ping-pong**: a task that moved within `MOVE_COOLDOWN` (30 minutes, `task.moved_at`, written
   by every move) stays; and a move goes only to a device that has room for the task (`room.plan`/`room.pick` of
   ADR-631: eligible, capacity warning off, free RAM covering the task's work VMs and its waiting starts - the stuck one
   included - plus everything booked there).
3. **The move** is the release of ADR-631 (`rebalance.consider`): a cut of the turn that waits for the start, or a
   release between turns, with the same locks, bookings, device decision and bound per device and round.
   The device
   state lists the request also with the gate off - only the requests of this rule (`marks.QUEUE_MARK_SQL`) - and every
   hub now sends `queue_move: {api: 1}` (contracts/changes/ADR-953.md): a runner answers release requests when the hub
   sends `queue_move` or `capacity_move`, and takes nothing else of ADR-631 from `queue_move`.
   With the gate off the
   hub holds no prompts and refuses no operations during the request (as ADR-631 with the gate off); the device's own
   check answers `busy` to a prompt or an operation that arrived meanwhile: a `busy` between turns lets the rule ask
   again in a later round; a `busy` to a cut is not asked again in that turn (`rebalance.refused_cut`), the task moves
   right after it (item 4).
4. **A turn that cannot be cut** (the hub's pre-filter refuses the cut, for example after a non-read operation of the
   turn, or the device answered `busy` to the rule's cut): `rebalance._cut` - or, for the `busy`, `marks.settle` -
   sets `move_after_turn`, and the rule writes its `held` row with the flag (whatever the dedupe; for the `busy`
   `stuck.busy_cut`, when the closed mark was the rule's, `marks.QUEUE_MARK_SQL`), which marks the flag as the rule's (`marks.QUEUE_FLAG_SQL`: a `held` row of this session at exactly the
   flag's time - the same `now` as `_cut`'s `COALESCE`, so no later `held` row of another reason claims a flag of
   ADR-631).
   Only the end of the turn the flag was set in (the flag at or after the hub time of the session's newest
   `working`, `marks.QUEUE_FLAG_CURRENT_SQL`) asks for the release, whatever the gate says and whether the device is
   short (`rebalance.prepare_after_turn`/`after_turn` with `AfterTurn.queue`), records it as `moving` with the wait of
   that turn only (the marking row's wait plus the time to the turn's end) and clears the flag; without a target with
   room it only clears the flag.
   A flag left from an earlier turn is cleared at the next turn's end and moves nothing
   (Review 1 pass 2 of c594e630), and the rule clears it before it judges a later turn, so `_cut`'s `COALESCE` never
   keeps a stale flag from being marked as this turn's (Review 1 of 557e54e7).
   Such a flag never lifts the job's cooldown of ADR-631 (`rebalance._locked`), also
   when the gate is switched on later.
5. **An unanswered request** (a runner released before the hub, which reads release requests only with
   `capacity_move`): the mark expires after `RELEASE_TIMEOUT` plus `DELIVERY_WINDOW`, and the rule asks for that
   session no more within `MOVE_COOLDOWN` (`marks.UNANSWERED_QUEUE_SQL`, outcome `held`): one request, one history row
   and one booking per task and 30 minutes.
6. **Visible**: the audit row `task.queue_wait {device, waited_s, outcome, need_mib, to_device}` of the task - `moving`
   with every request, else at most once per task and outcome within `MOVE_COOLDOWN` (except the `held` of item 4):
   `no_room` (no other device has room: the start keeps waiting), `moved_lately` (item 2) or `held` (busy, bound to its
   device, a turn that cannot be cut, an unanswered request, or the job's bound).
   The move itself shows on the task
   page as every move does (`task.moved`, the move note of ADR-631 section 9).
7. **Limit: the hub sees a request only while it waits in the reported queue.**
   The rule judges the request in every
   round from 600 s until the runner's time-out at 900 s, when it leaves the queue (`timeout`, `retry_after` 961 s =
   `WORKVM_QUEUE_SECONDS` + `ASK_AGAIN_S`); it enters again, with its first age, only with the session's next request
   for its kept place: about 1861 s after the first when the session waits exactly the `retry_after`, and up to about
   2761 s while the kept place lasts (`WorkVms._kept_seconds`, 2 x 900 + 61 = 1861 s from the time-out).
   Two cases of
   an implicit start (a tool call without a VM, `WorkVms._implicit`) differ: one whose time-out a waiting call saw is
   begun again by the session's next call at once, without the `retry_after`, so it can come back right after 900 s;
   one whose time-out no call waited for answers the failure to the next call and keeps the place another 1861 s from
   that answer (`WorkVms._renew_place`), so it can come back up to about 4622 s (about 77 minutes) after the first.
   When the rule judged `no_room`, `held` or `moved_lately` between 600 s and 900 s and nothing changed before 900 s,
   its next look is therefore after about 31 minutes when the session waits the `retry_after`, right after the
   time-out at the earliest and up to about 77 minutes at the latest, also when room appeared meanwhile.
   **Open owner
   decision**: whether the
   hub looks a second time while the request is out of the queue (for example from the task's newest `timeout`, which
   the device does not report today); this ADR does not decide it.

A work VM stays on its session's device (ADR-910): the session moves.
The general rule of ADR-631 (a short device, a
slow start of 60 s) stays behind the gate.

### 5. E-76: no new decision on the device

Decision 1 and the record of a grant only measure (ADR-820: measuring and reporting the device's own state); the
answer to `queue_move` carries out a hub request with the device's existing interlock (SE-33).
The queue's order
(WV-07) and the doctor's verdict (RV-05) keep their scope; the judgement of decision 2 lives in the release script,
the move of decision 4 in the hub.

## Consequences

- A runner release changes the device's measured figures (decision 1), its doctor's `stuck` value (`granted_s`), the
  record of each grant and the answers to `queue_move`; a hub release adds the rule of decision 4 and `queue_move`; the
  release script judges a busy queue.
  Hub and runner must both be released; a hub without the runner's release asks
  once per task and 30 minutes (decision 4.5), an older runner answers nothing, and the hub clears the mark after its
  timeout: no move, and per task one request row, one history row and a booking of at most two minutes on the target
  in 30 minutes.
- A device with much file cache reports more free memory and a lower RAM use in its load score; a device with much
  inactive app memory reports less.
  Both are what macOS reports; stored values keep their formula (decision 1).

## Alternatives

- **Read `memory_pressure` or `kern.memorystatus_level`**: a percentage, coarser than the page counts the runner
  already reads, and a second probe.
- **Let a smaller request look past a blocked one in the queue** (an earlier version of this ADR): a new scheduling
  decision on the device (E-76); decision 1 and the hub's move meet the owner's requirement without it.
- **A busy-or-stuck verdict of the doctor itself**: a threshold on the device (E-76); the release script judges the
  reported facts instead.
- **A stuck bound of 900 s** (the runner's time-out): the request leaves the reported queue at exactly that age, so
  the rule would see it only after the next request about 31 minutes later.
- **A work VM on another device**: rejected in ADR-910.
- **Switching `AGENT_HUB_CAPACITY_MOVE` on**: moves tasks for every slow start of 60 s on a short device, hands test
  runs and CI checks and routes children across devices - the owner's switch per environment (ADR-910); decision 4
  took only the case the owner named.
  Overtaken by ADR-1284 (2026-12-15): the switch is removed and the moves of ADR-631 are always on (no test run or CI
  check is handed since the ADR-631 addendum of 2026-12-12).
- **A new attention reason on the task card instead of the audit row**: needs the attention enum, the web's and the
  agent tool's texts; the audit row is visible today, and the move itself already shows on the task page.
