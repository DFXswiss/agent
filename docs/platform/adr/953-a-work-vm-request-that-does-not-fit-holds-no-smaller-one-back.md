# ADR-953: A work VM request that does not fit holds no smaller one back, and the device counts free memory as macOS does

Status: Accepted (2026-12-11, the owner's finding of the same day); amends [ADR-364](364-vms-on-demand-the-real-host-is-the-only-limit.md)
section 3 (the host's measured use), [ADR-819](819-one-load-score-per-device.md) section 2 (the RAM use of the load
score on macOS), the FIFO of the work VM queue (05-runner.md §3.7, ADR-059 addendum 4) and
[ADR-631](631-a-task-moves-off-a-device-short-of-room.md) section 4 (a move of a task whose work VM start waited out
the queue time-out no longer needs the gate `AGENT_HUB_CAPACITY_MOVE`, decision 6)

- [KONZEPT](../KONZEPT.md): [E-71](../KONZEPT.md#e-71), [E-76](../KONZEPT.md#e-76), [E-62](../KONZEPT.md#e-62), [E-58](../KONZEPT.md#e-58)
- Deviates from DESIGN.md: no
- Summary: The runner reads the memory macOS really uses the way macOS counts it (app memory, wired and compressed; the file cache is free), a work VM request too large for the free RAM or disk lets smaller requests behind it look past it until its start is slow (60 s, the runner's alarm bound) and then holds them again, and the doctor tells a busy queue (work VMs still start) from a stuck one (none started within one request's time-out, `WORKVM_QUEUE_SECONDS`), so normal load no longer stops a release. No new threshold on the device: both reuse a bound it already has (E-76). The hub moves a task whose work VM start waited longer than the queue time-out (900 s) to a device with room, also without the gate of ADR-631, at most once per task in 30 minutes; without room the task keeps waiting and its audit row `task.queue_wait` says why.

(Numbered after its pull request, `adr/README.md`.)

## Context

The owner, 2026-12-11, on a 32 GiB platform device, runner log 15:07-15:08 UTC: the request of ticket
`e02a50251d54cc31` had waited 1792 s with `reason=memory free_mib=8267..8390 need_mib=8400`; seven more requests had
waited 574-1262 s with `reason=queue`; `runner.alert workvm_start_wait ... queue_s=900 outcome=timeout` and
`implicit_start_failed error=timeout` followed. `memory_pressure` reported 70 % free system-wide. `agent-runner doctor`
reported `workvm_queue fail waiting=8 oldest_s=1798`, which stopped the runner release's preflight
(`release.red reason=doctor_failed`).

What the code shows (proven):

1. **`free_mib`** is `WorkVms._fits` -> `Deps.free_memory_mib` (`workvm/service.py`) -> `vm.capacity.compute`:
   `min(real room, promise room) - workgroup VMs in flight`, real room = physical RAM - `measured_used_mib` - 4 GiB
   base need. `measured_used_mib` was `Pages active + Pages wired down + Pages occupied by compressor` of `vm_stat`
   (`metrics.parsers.parse_vm_stat`). `Pages active` holds the file cache the host touched recently (file-backed pages
   such as the VM disk images read through the host), which macOS gives back on demand, and leaves out app memory on
   the inactive list. macOS itself counts used memory as app memory (`Anonymous pages` less `Pages purgeable`) + wired
   + compressed (Activity Monitor's "Memory Used"), and `memory_pressure`'s free percentage counts free, speculative and
   file-backed pages as available.
2. **One request held all**: `WorkVms._turn` let a request look only when every request before it had its VM, was held
   by a cut decision, or was a stopped VM waiting for its own slot. A request that looked and did not fit held every
   request behind it (`reason=queue`) until it timed out after `WORKVM_QUEUE_SECONDS` (900 s), and its kept place
   (`_keep_place`) put it at the head again when its session asked again - strict FIFO without any skip.
3. **8400 MiB** is the standard size (8192 MiB, `SIZES`) plus the VM's host share of 208 MiB (`VM_HOST_MIB`, its Lima
   helper): the smallest size there is, so no smaller size could be offered; the reserve (4 GiB) is subtracted from
   the free memory, not added to the need.
4. **The hub** gets the queue in every heartbeat (`vms_queued`, `memory_queued_mib`) and every device sample
   (VM-QUEUE: each request's task, size, since and reason). Since ADR-910 a device with a queue takes no new session
   while another device is not strained; ADR-631 moves a task, hands a test run or places a child on another device
   when the device is short, but only with the hub's `AGENT_HUB_CAPACITY_MOVE=1`, which ADR-910 found off in
   production. A work VM itself starts only on its session's device (ADR-910, "Why a work VM stays with its session").
5. **The 900 s** is `WORKVM_QUEUE_SECONDS`: a request leaves the queue with `timeout` (retryable, `retry_after` 961 s)
   and keeps its place for 31 minutes; an implicit start ends `implicit_start_failed error=timeout`. The doctor's
   `workvm_queue` failed `stuck` as soon as the oldest request had waited more than 60 s (`SLOW_QUEUE_SECONDS`),
   whatever the queue did meanwhile.

Inferred, not proven (no device data beyond the log lines): with `free_mib` 8.3 GiB by the old reading, the host used
about 20 GiB by `Pages active` + wired + compressed, while 70 % free by `memory_pressure` means about 10 GiB used by
macOS's own count - the gap of about 10 GiB is the active file cache. The promise room was not the bound: it changes
only in steps of a VM, while `free_mib` moved by about 120 MiB within a minute.

## Decision

### 1. Free memory as macOS counts it

`parse_vm_stat` reads used memory as `Anonymous pages - Pages purgeable + Pages wired down + Pages occupied by
compressor`. The file cache, free, speculative and purgeable pages are room the OS gives back. A `vm_stat` without
`Anonymous pages` keeps the former reading. The same reading feeds the admission (`measured_used_mib`), the heartbeat's
`vm_memory_used_mib` and `memory_measured_free_mib`, and the RAM use of the load score (`vm.hostload`): the device
reports a physical fact, measured right (E-62); no field and no contract changes. The bounded promise
(`MEMORY_OVERCOMMIT`) and the pressure pass stay as they are and still protect the host.

### 2. A request that does not fit lets the smaller ones look past it, for a while

`WorkVms._blocked`: a request whose last look found too little RAM or disk for its size (`memory`, `disk`) holds no
smaller request behind it back while it has waited at most `SLOW_QUEUE_SECONDS` (60 s). The smaller request looks;
when it fits it starts, else it waits as before. Once the blocked request has waited longer - its start is slow, the
runner raises its alarm `workvm_start_wait` for it - it holds every request behind it again (measured from its place's
first age, so a kept place counts as old): the room the ending VMs give back goes to it, and a large request is not
starved by a stream of small ones. A request of the
same size or larger keeps the order (it would only race the blocked one for the same room), and so does every request
behind one that has not looked yet, waits for its turn (`turn`), a slot or the CPU - they hold every size alike.

In the incident every waiting request may have been standard (the log lines name no sizes): then this rule changes
nothing for it, and decision 1 is what lets the head request start.

### 3. A busy queue is no stuck queue

`check_workvm_queue`: when the oldest request has waited more than 60 s, the check is `warn busy` while the queue
granted a request its VM within `WORKVM_QUEUE_SECONDS` (the device's setting of a request's time-out, default 900 s)
and `fail stuck` only when it granted none. Every grant from the queue - a new VM, a pool entry or a stopped VM started
again (a resume creates no `runner.workvm` row, so the age of the newest row proves nothing; Review 1 of 7080a3e) - is
recorded by the daemon as `runner.sync_state` key `workvm_granted` (Unix seconds, `workvm.records.granted`), which the
doctor reads. The release's preflight stops on `fail` only, so normal load no longer stops a release; a queue that
granted nothing in a whole request's wait still does. The owner's operational check after a release still asks for
`ok`.

### 4. What the hub already had

The device already reports the queue with every request's task, size, age and reason (VM-QUEUE), and the hub already
decides with it: ADR-910 keeps new sessions off a strained device, ADR-631 moves tasks off a short device behind the
gate `AGENT_HUB_CAPACITY_MOVE`, which is off in production. No smaller size is offered: the standard size is the
smallest. On a device that is really full - every request standard, nothing ends - decisions 1 to 3 cannot start the
head request; decision 6 moves its task.

### 5. E-76: no new decision on the device

Decisions 2 and 3 refine two decisions the device already makes and the inventory already holds with the verdict
`moves` - the order of the VM start queue (WV-07, work package WP-03) and the doctor's queue verdict (RV-05, WP-16) -
and add no name, threshold or setting: the look past a blocked request ends at the runner's existing alarm bound
`SLOW_QUEUE_SECONDS`, the doctor's window is the existing setting `WORKVM_QUEUE_SECONDS`. Both still move to the hub
with their work packages; decision 1 only measures (ADR-820: measuring and reporting the device's own state). The
record of a grant (decision 3) is a measurement as well. Decision 6 is the hub's.

### 6. The hub moves a task whose work VM start waited out the queue time-out

The owner, 2026-12-11: work never sits in a queue for 30 minutes without the platform moving or starting it. The hub's
job `capacity.rebalance` runs a rule of its own in every round, with the gate of ADR-631 on or off
(`agent_hub.capacity.stuck`; the device reports nothing new, E-71):

1. **Stuck**: a work start (kind `work`, no hold) in a device's fresh VM start queue that had waited longer than
   `STUCK_QUEUE_SECONDS` (900 s, the runner's default `WORKVM_QUEUE_SECONDS`) when the device sampled it. The runner
   reports a request's age from its place's first age, so a request that timed out and came back through its kept
   place counts with it. The rule takes the task of each, when its newest main session runs on that device (`idle`,
   `suspended` or `working`) without an open mark.
2. **The bound against a ping-pong**: a task that moved within `MOVE_COOLDOWN` (30 minutes, `task.moved_at`, written
   by every move) stays; and a move goes only to a device that has room for the task (`room.plan`/`room.pick` of
   ADR-631: eligible, capacity warning off, free RAM covering the task's work VMs and its waiting starts - the stuck one
   included - plus everything booked there).
3. **The move** is the release of ADR-631 (`rebalance.consider`): a cut of the turn that waits for the start, or a
   release between turns, with the same locks, bookings, device decision and bound per device and round. The device
   state lists the request also with the gate off - only the requests of this rule (`marks.QUEUE_MARK_SQL`) - and every
   hub now sends `queue_move: {api: 1}` (contracts/changes/ADR-953.md): a runner answers release requests when the hub
   sends `queue_move` or `capacity_move`, and takes nothing else of ADR-631 from `queue_move`. With the gate off the
   hub holds no prompts and refuses no operations during the request (as ADR-631 with the gate off); the device's own
   check answers `busy` to a prompt or an operation that arrived meanwhile, and the rule asks again in a later round.
4. **A turn that cannot be cut** (the hub's pre-filter refuses the cut, for example after a non-read operation of the
   turn): `rebalance._cut` sets `move_after_turn`, and the rule writes its `held` row with the flag (whatever the
   dedupe), which marks the flag as the rule's (`marks.QUEUE_FLAG_SQL`: a `held` row of this session at exactly the
   flag's time - the same `now` as `_cut`'s `COALESCE`, so no later `held` row of another reason claims a flag of
   ADR-631). Only the end of the turn the flag was set in (the flag at or after the hub time of the session's newest
   `working`, `marks.QUEUE_FLAG_CURRENT_SQL`) asks for the release, whatever the gate says and whether the device is
   short (`rebalance.prepare_after_turn`/`after_turn` with `AfterTurn.queue`), records it as `moving` with the wait of
   that turn only (the marking row's wait plus the time to the turn's end) and clears the flag; without a target with
   room it only clears the flag. A flag left from an earlier turn (that turn ended without the after-turn path, or
   its end read the task before the rule committed the flag) is cleared at the next turn's end and moves nothing
   (Review 1 pass 2 of c594e630). Such a flag never lifts the job's cooldown of ADR-631 (`rebalance._locked`), also
   when the gate is switched on later.
5. **An unanswered request** (a runner released before the hub, which reads release requests only with
   `capacity_move`): the mark expires after `RELEASE_TIMEOUT` plus `DELIVERY_WINDOW`, and the rule asks for that
   session no more within `MOVE_COOLDOWN` (`marks.UNANSWERED_QUEUE_SQL`, outcome `held`): one request, one history row
   and one booking per task and 30 minutes.
6. **Visible**: the audit row `task.queue_wait {device, waited_s, outcome, need_mib, to_device}` of the task - `moving`
   with every request, else at most once per task and outcome within `MOVE_COOLDOWN` (except the `held` of item 4):
   `no_room` (no other device has room: the start keeps waiting), `moved_lately` (decision 6.2) or `held` (busy, bound
   to its device, a turn that cannot be cut, an unanswered request, or the job's bound). The move itself shows on the
   task page as every move does (`task.moved`, the move note of ADR-631 section 9).

A work VM stays on its session's device (ADR-910): the session moves. The general rule of ADR-631 (a short device, a
slow start of 60 s) stays behind the gate.

## Consequences

- A runner release changes the device's admission, its heartbeat's measured figures, its doctor, the record of each
  grant and the answers to `queue_move`; a hub release adds the rule of decision 6 and `queue_move`. Both must be
  released; a hub without the runner's release asks once per task and 30 minutes (decision 6.5), an older runner
  answers nothing, and the hub clears the mark after its timeout: no move, and per task one request row, one history
  row and a booking of at most two minutes on the target in 30 minutes.
- A device with much file cache reports more free memory and a lower RAM use in its load score; a device with much
  inactive app memory reports less. Both are what macOS reports.
- Behind a blocked request its smaller followers now look every 2 s; each look reads `vm_stat` once (a few
  milliseconds).

## Alternatives

- **Read `memory_pressure` or `kern.memorystatus_level`**: a percentage, coarser than the page counts the runner
  already reads, and a second probe.
- **Skip without aging**: starves a large request under a steady stream of small ones.
- **A longer aging of its own** (for example a third of the request's time-out): a new threshold on the device, which
  E-76 forbids; the alarm bound already marks the moment a start is slow.
- **Reserve the blocked request's RAM after aging instead of strict FIFO**: smaller requests could still start beside
  it, but a second bookkeeping beside the admission's `ahead_mib`; strict FIFO after the aging is the rule the queue
  had before.
- **A work VM on another device**: rejected in ADR-910.
- **Switching `AGENT_HUB_CAPACITY_MOVE` on**: moves tasks for every slow start of 60 s on a short device, hands test
  runs and CI checks and routes children across devices - the owner's switch per environment (ADR-910); decision 6
  takes only the case the owner named.
- **A new attention reason on the task card instead of the audit row**: needs the attention enum, the web's and the
  agent tool's texts; the audit row is visible today, and the move itself already shows on the task page.
