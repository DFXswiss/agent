# Runner logic inventory: work VMs

## Modules

- `src/agent_runner/workvm/__init__.py` | none - empty file
- `src/agent_runner/workvm/a38_command.py` | none - reads a shell line for an A38 run (WV-39 decides)
- `src/agent_runner/workvm/accounts.py` | WV-29
- `src/agent_runner/workvm/billing_vms.py` | WV-36
- `src/agent_runner/workvm/browser.py` | WV-01, WV-17, WV-30, WV-31, WV-32, WV-33, WV-34
- `src/agent_runner/workvm/browser_helper.py` | RV-12
- `src/agent_runner/workvm/browser_live.py` | RV-12, WV-32, WV-35
- `src/agent_runner/workvm/browser_records.py` | none - store rows only
- `src/agent_runner/workvm/browser_rules.py` | none - formal argument rules of the browser tools
- `src/agent_runner/workvm/capacity.py` | RV-02, WV-13, WV-14
- `src/agent_runner/workvm/cli.py` | WV-28, WV-29
- `src/agent_runner/workvm/executors.py` | none - forwards registered operations
- `src/agent_runner/workvm/firewall.py` | WV-20, WV-21
- `src/agent_runner/workvm/full_suite.py` | WV-39
- `src/agent_runner/workvm/hints.py` | none - carries out the hub's hint
- `src/agent_runner/workvm/image.py` | WV-28
- `src/agent_runner/workvm/jobs.py` | none - checks untrusted VM answers
- `src/agent_runner/workvm/journal.py` | WV-40, WV-41
- `src/agent_runner/workvm/manager.py` | RV-10, WV-01, WV-02, WV-03, WV-04, WV-05, WV-06, WV-07, WV-08, WV-09, WV-10, WV-11, WV-12, WV-13, WV-14, WV-15, WV-16, WV-17, WV-18, WV-19, WV-20, WV-22, WV-23, WV-24, WV-25, WV-26, WV-27, WV-28, WV-34, WV-37, WV-39, WV-42, WV-43, WV-44
- `src/agent_runner/workvm/op_prechecks.py` | WV-39
- `src/agent_runner/workvm/reconcile.py` | WV-17, WV-24
- `src/agent_runner/workvm/records.py` | WV-05, WV-28
- `src/agent_runner/workvm/requests.py` | VM-54
- `src/agent_runner/workvm/resources.py` | WV-03
- `src/agent_runner/workvm/runkeep.py` | none - keeps the sealed files of a test run while its operation is open (WV-23 decides)
- `src/agent_runner/workvm/service.py` | WV-02, WV-10, WV-17, WV-18, WV-20, WV-22, WV-27, WV-28, WV-29, WV-49
- `src/agent_runner/workvm/session_state.py` | WV-24
- `src/agent_runner/workvm/shell.py` | WV-22, WV-48, WV-49
- `src/agent_runner/workvm/shutdown.py` | none - ends own processes
- `src/agent_runner/workvm/sync.py` | WV-34, WV-42
- `src/agent_runner/workvm/tasks.py` | WV-45
- `src/agent_runner/workvm/testrun.py` | WV-01, WV-03, WV-17, WV-23, WV-27
- `src/agent_runner/workvm/unsaved.py` | WV-15
- `src/agent_runner/workvm/volume.py` | WV-22

## Items

### WV-01  Size catalogue and default size compiled into the device
- where: `src/agent_runner/workvm/manager.py` module constants (144-152), `WorkVms.request` (1075), `WorkVms._row` (1786), `WorkVms._sets` (1818); `testrun.py` `TestRuns.execute` (268); `browser.py` `Browsers._create` (580)
- names: `agent_runner.workvm.manager:SIZES`, `agent_runner.workvm.manager:SIZE_ORDER`, `agent_runner.workvm.manager:POOL_SIZE`, `agent_runner.workvm.manager:WorkVms._sets`, `agent_runner.workvm.manager:WorkVms.request`, `agent_runner.workvm.testrun:TestRuns.execute`, `agent_runner.workvm.browser:Browsers._create`
- kind: choose, fallback, threshold
- decides: what `standard`, `large` and `xlarge` mean in CPU, RAM and disk, and that a request without `size`, every browser VM, every login VM and every implicit VM is `standard`.
- inputs: constants of the runner release; `params.get("size", "standard")`.
- hub knows today: the size name through the billing meter and the reported cpus, memory and disk per VM; it sends no catalogue and no default.
- two devices differ: two runner versions give a different machine, at a different cost, for the same size name.
- verdict: moves
- why: the hub owns the catalogue and sends concrete cpus, memory and disk (and the default) with every VM order; the device only clones with those figures.
- since ADR-1085 (2026-12-14, rule E-84): there is no catalogue of names and no default; a size is N cores from the table of the device's class (M6: 1, 2, 4, 8, 12 with 2 GiB and 15 GiB disk per core, 12 cores with all the device's VM memory; M5: 1, 2, 4, 8, 16),
  every request names `cpus`, the browser VM and the login VM name 4 at their request site, and the old names are read only from history and old device files (`standard` 4, `large` 8, `xlarge` 12 cores).
  Since 2027-01-02 (ADR-538 section 2a) the login's VM names no size of its own: it takes the default the hub names for work VMs.
  What stays: the rule N -> memory and disk is still compiled into the device.
- adr538: none
- risk: medium

### WV-02  Per-device size cap `WORKVM_MAX_SIZE`
- where: `src/agent_runner/workvm/manager.py` `WorkVms.check_new` (1200), `WorkVms.size_for` (1126), `sizes_fit` (4389); `service.py` `workvms_for` (706)
- names: `agent_runner.workvm.manager:WorkVms.check_new`, `agent_runner.workvm.manager:WorkVms.size_for`, `agent_runner.workvm.manager:sizes_fit`, `agent_runner.workvm.manager:SIZE_LIMIT`, `agent_runner.workvm.manager:Settings.max_size`, `agent_runner.config:Config.workvm_max_size`
- kind: admit, threshold, local-state
- decides: refuses (`limit_exceeded` / `params_invalid`) every VM above the device's configured largest size.
- inputs: the device setting `WORKVM_MAX_SIZE` (default `large`), the requested or declared size.
- hub knows today: nothing; the capacity keys in `src/agent_hub/scheduler/core.py` (`CAPACITY_KEYS`, `OPTIONAL_KEYS`) carry no size cap, so placement ignores it.
- two devices differ: a task placed on a `large` device cannot get the `xlarge` its script declares, while another device could give it; the session just fails.
- verdict: moves
- why: the cap becomes a device attribute the hub holds and uses for placement and for accepting the size; the device keeps only the physical refusal when its RAM cannot hold the VM (WV-10).
- since ADR-1085 (2026-12-14, rule E-84): the setting is `WORKVM_MAX_CPUS`, a number of cores (default 8, the former `large`), in place of `WORKVM_MAX_SIZE`; a size that is not in the table of the device's class is refused with `vm_size_invalid`.
  The cap is still a device setting the hub does not know.
- adr538: none
- risk: high
- since WP-00 (2026-12-21, #1966): the hub sends `decisions.workvm.max_size`; `WORKVM_MAX_CPUS` and the former `WORKVM_MAX_SIZE` are not read.

### WV-03  VM size from the script's `agent-resources` declaration
- where: `src/agent_runner/workvm/resources.py` `declared` (916), `_Resolver` (616), `choose` (934), `smallest` (925); `manager.py` `WorkVms._declared` (1167), `WorkVms._call` (3385); `testrun.py` `TestRuns._choice` (320)
- names: `agent_runner.workvm.resources:declared`, `agent_runner.workvm.resources:choose`, `agent_runner.workvm.resources:smallest`, `agent_runner.workvm.resources:_Resolver.command`, `agent_runner.workvm.resources:parse`, `agent_runner.workvm.resources:HEADER_LINES`, `agent_runner.workvm.resources:MAX_DEPTH`, `agent_runner.workvm.manager:WorkVms._declared`,
  `agent_runner.workvm.manager:WorkVms.size_for`, `agent_runner.workvm.testrun:TestRuns._choice`
- kind: choose, policy-check
- decides: which script a command runs, what it declares and the smallest size that gives it; an invalid declaration refuses the call.
- inputs: the command text, `cwd`, workspace files read through the guest, the size catalogue, the device cap.
- hub knows today: nothing of the inputs (the parameters are sealed); the outcome is in the `workvm.run` / `test.run` events and the billed size.
- two devices differ: two runner versions resolve the same command differently (different shell-parsing rules), so the same job gets another size, another cost or a refusal.
- verdict: moves
- why: ADR-538 section 4a moves the check into the session's guest, which hands the declared need as metadata; the size is then chosen against the hub's catalogue (WV-01), not the device's.
- since ADR-1085 (2026-12-14, rule E-84): a declaration names `cpus=N` (memory, if named, exactly 2·N GiB); the larger of the declared and the requested cores counts and is recorded.
  A call with neither gets the default the hub names in the device state (`default_cpus`, 1 core: KONZEPT E-84 point 2, owner decision of 2026-12-15) - without it the call is refused with `vm_size_invalid`, never run on a size of the device's own.
- adr538: P7
- risk: medium

### WV-04  Replacing a VM that is too small
- where: `src/agent_runner/workvm/manager.py` `WorkVms.request` (1093-1100), `WorkVms._replace` (1138), `WorkVms._call` (3394-3410), `WorkVms._implicit` (3615-3622), `WorkVms._exec` (3806-3814)
- names: `agent_runner.workvm.manager:WorkVms._replace`, `agent_runner.workvm.manager:WorkVms._call`, `agent_runner.workvm.manager:WorkVms._implicit`, `agent_runner.workvm.manager:WorkVms._claim`, `agent_runner.workvm.manager:WorkVms.enlarged`, `agent_runner.workvm.manager:WorkVms.own_scope`, `agent_runner.workvm.manager:TooSmall`, `agent_runner.workvm.manager:InUse`
- kind: choose, local-state
- decides: deletes the existing VM of the scope and starts a larger one, never shrinks, backs off while a job runs, cancels a smaller start in flight, and forces a workspace mirror for the first job.
- inputs: the declared size, the VM's size and state, calls and jobs in progress, the in-memory marks `enlarged`, `claimed` and `own_scope`.
- hub knows today: only the outcome (a sealed `workvm.state` `deleted` with reason `resized`, and the billing meter).
- two devices differ: a restart forgets `own_scope` and `enlarged`, so the session falls back to the task VM or skips the forced mirror; versions differ on when a VM with installed state is destroyed.
- verdict: moves
- why: destroying a VM with the session's installed state and ordering a larger one is a hub order ("replace VM X by size Y"); the device reports "in use" and carries out.
- adr538: none
- risk: medium

### WV-05  Which VM a session works in (scope rules)
- where: `src/agent_runner/workvm/manager.py` `WorkVms.request` (1085-1091), `WorkVms.release` (2083), `WorkVms._vm_of` (3560), `WorkVms._own_scope` (3567), `WorkVms._scoped_vm` (3580), `_start_key` (4198), `_place_key` (4192); `records.py` `for_session` (93)
- names: `agent_runner.workvm.manager:WorkVms._vm_of`, `agent_runner.workvm.manager:WorkVms._own_scope`, `agent_runner.workvm.manager:WorkVms._scoped_vm`, `agent_runner.workvm.manager:_start_key`, `agent_runner.workvm.manager:WorkVms.request`, `agent_runner.workvm.manager:WorkVms.release`, `agent_runner.workvm.records:for_session`, `agent_runner.workvm.records:for_scope`
- kind: choose, policy-check
- decides: that a subagent always gets and releases only its own session VM whatever `scope` it names, that a main session uses its own VM before the task VM, and that a tool call never names its VM.
- inputs: `session.parent_id`, `params.scope`, local rows, in-memory `own_scope`.
- hub knows today: nothing; it registers `workvm.request` / `workvm.release` with sealed parameters.
- two devices differ: versions resolve the same call to different VMs (the earlier bug where a subagent's release deleted the task VM was such a rule).
- verdict: moves
- why: the hub (or the party that reads the order) names the target `workvm_id` or scope in each order, and the device acts on that VM only.
- adr538: none
- risk: medium

### WV-06  Implicit VM start by a tool call
- where: `src/agent_runner/workvm/manager.py` `WorkVms._call_vm` (3546), `WorkVms._implicit` (3594), `WorkVms._begin` (3654), `WorkVms._start` (3685), `WorkVms._start_done` (3665)
- names: `agent_runner.workvm.manager:IMPLICIT_TOOLS`, `agent_runner.workvm.manager:WorkVms._implicit`, `agent_runner.workvm.manager:WorkVms._begin`, `agent_runner.workvm.manager:WorkVms._start`, `agent_runner.workvm.manager:WorkVms.starting`, `agent_runner.workvm.manager:WorkVms.start_failed`, `agent_runner.workvm.manager:START_JOIN_SECONDS`
- kind: admit, choose, local-state
- decides: that `workvm_exec` or `workvm_browse` without a VM starts one on this device with no operation at the hub, joins a start in flight, and answers a kept failure once.
- inputs: the journal call, in-memory `starting` and `start_failed`, guest feature flags.
- hub knows today: nothing before the start; afterwards the meter, the metrics and a sealed event.
- two devices differ: a billable VM appears that the hub neither admitted nor placed; a restart forgets the start and its failure.
- verdict: moves
- why: the implicit start becomes a VM order registered at the hub, like `workvm.request`, so credit, rights, size and placement are decided once, centrally.
- adr538: none
- risk: high

### WV-07  Order of the VM start queue
- where: `src/agent_runner/workvm/manager.py` `WorkVms._queued` (1412), `WorkVms._turn` (1646), `WorkVms._obtain` (1281, 1311)
- names: `agent_runner.workvm.manager:WorkVms._queued`, `agent_runner.workvm.manager:WorkVms._turn`, `agent_runner.workvm.manager:WorkVms.queue`, `agent_runner.workvm.manager:Waiter`, `agent_runner.workvm.manager:WorkVms._held`, `agent_runner.workvm.manager:WorkVms._count_in_admission`
- kind: schedule, rank
- decides: who gets the next free room on this device: FIFO by the place's age, stopped VMs waiting for their own slot do not block, and the admission ranks kinds (`agent_runner.admission`, other group).
- inputs: the in-memory queue, the admission's tickets, local rows.
- hub knows today: the outcome as a sample (`hub.device_vm_queue`, `vms_queued`, `memory_queued_mib`); `src/agent_hub/scheduler/load.py` uses it only to pass a device over for new sessions (`Candidate.work_waits`).
- two devices differ: a request waits on a full device while another has room; the module's own comments record 34 requests waiting with the oldest at 26 minutes.
  A restart empties the queue.
- verdict: moves
- why: the hub holds the queue of VM orders across devices and gives each order to a device with room; the device answers "started" or "no room" and keeps no order of its own.
- adr538: none
- risk: high

### WV-08  Kept place after a queue time-out
- where: `src/agent_runner/workvm/manager.py` `Place` (397), `WorkVms._place` (1538), `WorkVms._keep_place` (1556), `WorkVms._kept_seconds` (1565), `WorkVms._renew_place` (1573), `WorkVms.forget_places` (1603)
- names: `agent_runner.workvm.manager:Place`, `agent_runner.workvm.manager:WorkVms.places`, `agent_runner.workvm.manager:WorkVms._place`, `agent_runner.workvm.manager:WorkVms._keep_place`, `agent_runner.workvm.manager:WorkVms._kept_seconds`, `agent_runner.workvm.manager:WorkVms._renew_place`
- kind: local-state, schedule, threshold
- decides: that a timed-out request keeps its age for `2 x WORKVM_QUEUE_SECONDS + 61 s` and that a parallel request of the same key gets a place of its own.
- inputs: the in-memory `places`, the admission clock, the device setting.
- hub knows today: nothing; `scheduler/load.py` documents the gap (a kept place has no queue entry, so a placement in that gap goes to the device).
- two devices differ: a restart or a move of the task loses the place; devices with other queue times keep it for other spans.
- verdict: removed
- why: an order queued at the hub (WV-07) never times out and re-asks, so no place needs keeping.
- adr538: none
- risk: medium
- since WP-00 (2026-12-21, #1966): the hub sends `decisions.queue.workvm_s`; `WORKVM_QUEUE_SECONDS` is not read.

### WV-09  Queue time-out, retry hint and wait estimate
- where: `src/agent_runner/workvm/manager.py` `WorkVms._queued` (1428, 1460-1474), `WorkVms._wait_text` (1608), `WorkVms._starting_answer` (3717), `ASK_AGAIN_S` (157)
- names: `agent_runner.workvm.manager:ASK_AGAIN_S`, `agent_runner.workvm.manager:WorkVms._wait_text`, `agent_runner.workvm.manager:WorkVms._starting_answer`, `agent_runner.workvm.manager:Settings.queue_seconds`, `agent_runner.config:Config.workvm_queue_seconds`
- kind: threshold, retry-policy, estimate
- decides: after how long a waiting request fails `timeout`, when the session should ask again, and the turn estimate told to the session (from the device's own start rate, `Admission.estimate_s`).
- inputs: `WORKVM_QUEUE_SECONDS` (default 900), the local queue, starts of the last half hour on this device.
- hub knows today: nothing of the time-out or the estimate.
- two devices differ: sessions get different waits and estimates that ignore the rest of the fleet.
- verdict: moves
- why: the hub owns the wait, the time-out and the estimate (it sees all devices); the device reports start durations.
- adr538: none
- risk: medium
- since WP-00 (2026-12-21, #1966): the hub sends `decisions.queue.workvm_s`; `WORKVM_QUEUE_SECONDS` is not read.

### WV-10  Local admission of a new or resumed VM
- where: `src/agent_runner/workvm/manager.py` `WorkVms._fits` (1726), `WorkVms._disk_fits` (2005), `WorkVms.can_start` (1714), `WorkVms._obtain.attempt` (1311), `WorkVms._resume_queued.attempt` (2573); `service.py` `workvms_for.free_memory_mib` (686)
- names: `agent_runner.workvm.manager:WorkVms._fits`, `agent_runner.workvm.manager:WorkVms._disk_fits`, `agent_runner.workvm.manager:WorkVms.can_start`, `agent_runner.workvm.service:workvms_for`
- kind: admit, measure-decide, threshold
- decides: whether a VM may start now: RAM above the reserve with overcommit, the CPU bound, the measured disk (no quota since #1855), a free slot account.
- inputs: measured host memory and CPU, local rows, `MEMORY_RESERVE_MIB`, the measured disk figures, the admission (other group).
- hub knows today: the inputs (the `device.capacity` heartbeat) and it decides the same thing for session placement in `src/agent_hub/scheduler/core.py` (`Capacity.host_free_mib`, `cpu_short`), but not for work, run, browser and CI VMs.
- two devices differ: other reserves or quotas admit or hold the same order, and the hub's view and the device's verdict can disagree.
- verdict: moves
- why: the hub decides the start from the reported figures; what stays on the device is the measuring and one physical interlock: refuse loudly, and report, a start its real free RAM or disk cannot hold.
- adr538: none
- risk: high

### WV-11  Choice of the slot account
- where: `src/agent_runner/workvm/manager.py` `WorkVms._free_slot` (1741)
- names: `agent_runner.workvm.manager:WorkVms._free_slot`
- kind: choose
- decides: which free slot account (Lima home) a new VM uses: the one with the fewest stopped VMs.
- inputs: local rows.
- hub knows today: nothing of the accounts; the device's RAM, CPU and disk only.
- two devices differ: no effect outside the device.
- verdict: stays
- why: slots are the device's own isolation accounts and ports; only the device can name them.
- adr538: none
- risk: low

### WV-12  Which idle VM or stopped disk gives way to a new request
- where: `src/agent_runner/workvm/manager.py` `WorkVms._free_a_slot` (1399), `WorkVms._make_room` (1686), `WorkVms._drop_one_stopped` (1705), `WorkVms._drop_one_pooled` (2012), `WorkVms._drop_pooled_in` (2668), `WorkVms.give_way` (2461), `WorkVms.idle` (2485), `WorkVms._unused` (2502)
- names: `agent_runner.workvm.manager:WorkVms._free_a_slot`, `agent_runner.workvm.manager:WorkVms._make_room`, `agent_runner.workvm.manager:WorkVms._drop_one_stopped`, `agent_runner.workvm.manager:WorkVms._drop_one_pooled`, `agent_runner.workvm.manager:WorkVms.give_way`, `agent_runner.workvm.manager:WorkVms.idle`, `agent_runner.workvm.manager:WorkVms._unused`
- kind: rank, choose, measure-decide
- decides: which other task's VM is stopped (least recently used idle one) and which stopped VM's disk is deleted (the oldest, when the measured disk room is short) so the current request fits.
- inputs: last use (partly in memory), local session states, job lists, the pool, RAM and the measured disk room.
- hub knows today: only aggregate `yielding` figures (WV-14) and the outcomes.
- two devices differ: a task loses the installed state of its stopped VM because an unrelated request arrived on that device; another device or version would have kept it.
- verdict: moves
- why: the hub picks the victim (it knows tasks, owners and priorities) from candidates the device reports; the device carries out the stop or delete and still refuses to end a running job.
- adr538: none
- risk: high

### WV-13  Pressure pass and reclaim for workgroup VMs
- where: `src/agent_runner/workvm/manager.py` `WorkVms.pressure_pass` (1692)
- names: `agent_runner.workvm.manager:WorkVms.pressure_pass`
- kind: measure-decide
- decides: that idle work VMs are stopped when the host's really free memory falls below the reserve.
- inputs: measured host memory, the idle ranking of WV-12.
- hub knows today: the outcome through later capacity reports.
- two devices differ: with other reserves, VMs are stopped at different loads.
- verdict: stays
- why: protecting the host from running out of memory is a physical interlock only the device can time; it reports every stop.
  Which VM gives way is WV-12 (`give_way`, moves): under pressure the device stops VMs in the order the hub sent.
  Giving room to a workgroup VM was split off as RV-02 by Review 2.
- adr538: none
- risk: medium

### WV-14  "Yielding" classification in the capacity report
- where: `src/agent_runner/workvm/capacity.py` `usage` (21); `manager.py` `WorkVms.idle` (2485)
- names: `agent_runner.workvm.capacity:usage`, `agent_runner.workvm.capacity:USAGE`, `agent_runner.workvm.manager:WorkVms.idle`
- kind: estimate, measure-decide
- decides: which VMs count as giving their room back at once (pool entries; VMs idle for `WORKVM_IDLE_SECONDS` or without a working session, jobs not asked).
- inputs: local rows, last use, the idle setting.
- hub knows today: only the summed result, which its scheduler uses for placement.
- two devices differ: a device with a short idle time looks roomier, so the hub places more on it and running VMs get stopped.
- verdict: moves
- why: the device reports the raw facts per VM (last use, job running, session state) and the hub classifies with one rule.
- adr538: none
- risk: medium
- since WP-00 (2026-12-21, #1966): the hub sends `decisions.idle.workvm_s`; `WORKVM_IDLE_SECONDS` is not read.

### WV-15  Idle stop and deletion of stopped VMs
- where: `src/agent_runner/workvm/manager.py` `WorkVms.idle_pass` (2723), `WorkVms._idle_one` (2745), `WorkVms._expired` (3958), `WorkVms.stop` (2509)
- names: `agent_runner.workvm.manager:WorkVms.idle_pass`, `agent_runner.workvm.manager:WorkVms._idle_one`, `agent_runner.workvm.manager:Settings.idle_seconds`, `agent_runner.workvm.manager:Settings.keep_stopped_seconds`, `agent_runner.config:Config.workvm_idle_seconds`, `agent_runner.config:Config.workvm_keep_stopped_seconds`, `agent_runner.workvm.manager:WorkVms.last_call`
- kind: threshold, schedule, local-state
- decides: stops a VM after `WORKVM_IDLE_SECONDS` (600) without a call or job and deletes a stopped VM with its disk after `WORKVM_KEEP_STOPPED_SECONDS` (86400).
- inputs: device settings, the device's wall clock, `last_used_at` and in-memory `last_call`.
- hub knows today: nothing of the thresholds; the outcome through the meter.
- two devices differ: the same task keeps its installed VM for a day on one device and loses it earlier on another; the billed runtime differs.
- verdict: moves
- why: the hub sends the idle and keep times (or the stop and delete orders); the device reports last use and carries out.
- adr538: none
- risk: high
- since WP-00 (2026-12-21, #1966): the hub sends `decisions.idle.workvm_s` and `decisions.idle.workvm_keep_stopped_s`; the two settings are not read.
- since #2959 (2026-12-26): `WorkVms.give_back_pass` deletes the stopped VM of a suspended session earlier when it held nothing unsaved (`agent_runner.workvm.unsaved`) and the session's checkpoint is complete; the device decides it, because only it sees the content of the VM, and it only shortens the hub's keep time.

### WV-16  Warm pool
- where: `src/agent_runner/workvm/manager.py` `WorkVms.pool_pass` (1939), `WorkVms._from_pool` (1859)
- names: `agent_runner.workvm.manager:WorkVms.pool_pass`, `agent_runner.workvm.manager:WorkVms._from_pool`, `agent_runner.workvm.manager:POOL_HEALTH_TIMEOUT`, `agent_runner.workvm.manager:Settings.pool_size`, `agent_runner.config:Config.workvm_pool_size`
- kind: schedule, estimate, threshold, fallback
- decides: how many speculative standard VMs are kept booted, that none is started while a request waits or into the RAM of the last free standard VM, and that an unhealthy entry falls back to a cold clone.
- since ADR-1085 (2026-12-14, rule E-84): a pool work VM has 4 cores (the former `standard`), and a request takes it only when it names 4 cores; any other request gets a fresh clone.
- inputs: `WORKVM_POOL_SIZE` (default 1), the local queue, RAM, disk.
- hub knows today: `pool_ready` in the capacity report.
- since ADR-1824 (2026-12-19): the hub decides whether the device keeps a warm work VM at all; its `warm_pool` of the device state keeps no entry while the switch `warm_vm_pool` is off.
- two devices differ: start times and free RAM differ per device setting.
- verdict: moves
- why: the pool target is a demand forecast and belongs to the hub (sent in the desired state); the health check before hand-over stays.
- adr538: none
- risk: low
- since WP-00 (2026-12-21, #1966): the hub sends `decisions.pool.workvm`; `WORKVM_POOL_SIZE` is not read.

### WV-17  Credit stop applied from the last desired state
- where: `src/agent_runner/workvm/manager.py` `WorkVms._check_credit` (1191), `WorkVms._call_vm` (3537); `reconcile.py` `credit_pass` (50); `testrun.py` `TestRuns._stop_reason` (482); `browser.py` `Browsers.credit_pass` (726); `service.py` `workvms_for` (763)
- names: `agent_runner.workvm.manager:WorkVms._check_credit`, `agent_runner.workvm.manager:NO_CREDIT`, `agent_runner.workvm.reconcile:credit_pass`, `agent_runner.workvm.testrun:TestRuns._stop_reason`, `agent_runner.workvm.browser:Browsers.credit_pass`, `agent_runner.workvm.manager:Deps.exhausted`
- kind: admit, policy-check
- decides: refuses new VMs and resumes, stops running VMs, cancels test runs and closes browsers of an organization without credit, and only when `device_kind == "platform"`.
- inputs: the last desired state the device received (`billing.state.exhausted`), its own device kind.
- hub knows today: it decides the credit state (`agent_hub.billing.credit.exhausted`, `Candidate.unpaid` in `scheduler/load.py`) and sends it; it has a budget check at registration only for `subagent.request` (`src/agent_hub/operations/limits.py`).
- two devices differ: a device with an older desired state keeps starting or keeps refusing; the exemption by device kind is judged locally.
- verdict: moves
- why: the hub refuses `workvm.request`, `test.run` and `browser.open` at registration and sends explicit stop orders per VM; the device stops deciding from a cached flag.
- adr538: none
- risk: high

### WV-18  Hub lease fence for tools with internet egress
- where: `src/agent_runner/workvm/manager.py` `WorkVms._check_lease` (3554); `service.py` `workvms_for` (767)
- names: `agent_runner.workvm.manager:WorkVms._check_lease`, `agent_runner.workvm.manager:NO_LEASE`, `agent_runner.workvm.manager:Deps.hub_lease`
- kind: admit, measure-decide
- decides: refuses `workvm_exec` and `workvm_browse` while the device has not reached the hub for longer than the failover time.
- inputs: `sync.lease.held` (other group) over the hub client and the last desired state.
- hub knows today: the failover time is its own; it cannot see the refusal.
- two devices differ: only the cut-off device refuses, as intended.
- verdict: stays
- why: only the device can know it lost the hub; this is the fencing interlock against a session running twice, and it refuses loudly.
- adr538: none
- risk: low

### WV-19  Availability gate of the device
- where: `src/agent_runner/workvm/manager.py` `WorkVms._availability` (850), `WorkVms._ready_image` (864), `WorkVms._volume_back` (881)
- names: `agent_runner.workvm.manager:WorkVms._availability`, `agent_runner.workvm.manager:WorkVms._ready_image`, `agent_runner.workvm.manager:WorkVms._volume_back`, `agent_runner.workvm.manager:VOLUME_WAIT`, `agent_runner.workvm.manager:VOLUME_POLL`
- kind: admit, measure-decide, threshold
- decides: refuses every start (`workvm_unavailable`) without slots, a ready image, the volume or the boundary, and waits up to 90 s for the volume.
- inputs: local checks.
- hub knows today: the audit rows `runner.alert` (`workvm_boundary`, `workvm_volume`); its scheduler does not use them, so it keeps placing sessions there.
- two devices differ: sessions land on a device that will refuse every work VM.
- verdict: stays
- why: the refusal is a physical interlock; missing is the report: the state must reach the hub as a capacity fact so the hub stops sending work.
- adr538: none
- risk: medium

### WV-20  Boundary check and guard
- where: `src/agent_runner/workvm/service.py` `Boundary` (347), `boundary_status` (323); `manager.py` `WorkVms.guard_pass` (2947); `firewall.py` `check` (601)
- names: `agent_runner.workvm.service:Boundary`, `agent_runner.workvm.service:BOUNDARY_TTL`, `agent_runner.workvm.service:WATCHER_GRACE`, `agent_runner.workvm.service:WATCHER_RECHECK`, `agent_runner.workvm.manager:WorkVms.guard_pass`, `agent_runner.workvm.manager:FLUSH_SECONDS`, `agent_runner.workvm.manager:HELD_SECONDS`, `agent_runner.workvm.manager:LOCK_SECONDS`,
  `agent_runner.workvm.manager:STORE_SECONDS`, `agent_runner.workvm.manager:END_AGAIN_SECONDS`, `agent_runner.workvm.firewall:check`, `agent_runner.workvm.firewall:LISTING_READS`, `agent_runner.workvm.firewall:STATE_FRESH_SECONDS`
- kind: measure-decide, threshold
- decides: ends every VM at once when the host filter does not hold - a session's VM stays stopped with its disk and starts again once it holds, every other VM and pool entry is deleted -, and bears a missing watcher alone for 180 s.
- inputs: `pfctl` reads, the watcher's state file.
- hub knows today: the audit alarm only.
- two devices differ: versions with another grace keep VMs for a different time behind a filter without a watcher.
- verdict: stays
- why: a last-line security interlock on the device's own packet filter, which the hub must not be able to switch off (zero trust); it reports through audit.
- adr538: none
- risk: low

### WV-21  Network rules of the work VMs compiled into the device
- where: `src/agent_runner/workvm/firewall.py` `BLOCKED_V4` (157), `BLOCKED_V6` (181), `resolvers` (197), `_render` (276), `watch_script` (343); `service.py` `BANDWIDTH_MBIT` (81)
- names: `agent_runner.workvm.firewall:BLOCKED_V4`, `agent_runner.workvm.firewall:BLOCKED_V6`, `agent_runner.workvm.firewall:resolvers`, `agent_runner.workvm.firewall:render`, `agent_runner.workvm.firewall:watch_script`, `agent_runner.workvm.service:BANDWIDTH_MBIT`
- kind: policy-check, threshold
- decides: what a work VM may reach: only the tunnel interface, never private or special ranges, never port 25, fixed public resolvers, fixed state limits; the watcher kills the slot accounts' processes without the hook.
- inputs: constants of the runner release, written at `workvm install`.
- hub knows today: nothing.
- two devices differ: devices installed from different releases enforce different egress rules for the same session.
- verdict: stays
- why: enforcing the filter is the device's own hardware boundary, and it protects the device and its network from the VMs; the device should report the rule set's version so the hub can stop placing on an outdated one.
- adr538: none
- risk: medium

### WV-22  Volume check, remount and deletion holds
- where: `src/agent_runner/workvm/service.py` `VolumeCheck` (561); `volume.py` `keep_in_place` (218); `manager.py` `WorkVms.volume_gone` (932), `WorkVms.instance_gone` (983); `shell.py` `_without_home` (129)
- names: `agent_runner.workvm.service:VolumeCheck`, `agent_runner.workvm.service:VOLUME_TTL`, `agent_runner.workvm.volume:keep_in_place`, `agent_runner.workvm.manager:WorkVms.volume_gone`, `agent_runner.workvm.manager:WorkVms.instance_gone`, `agent_runner.workvm.manager:WorkVms.volume_away`, `agent_runner.workvm.shell:_without_home`
- kind: measure-decide, fallback, retry-policy
- decides: mounts the slot-home volume back, and holds every deletion decided on "absent" evidence until a fresh look.
- inputs: `diskutil`, Lima listings.
- hub knows today: the audit alarm `workvm_volume`.
- two devices differ: no cross-device effect.
- verdict: stays
- why: its own disk and hypervisor; fail-closed protection against deleting VMs whose disk is only out of sight.
- adr538: none
- risk: low

### WV-23  Which VMs and test runs survive a daemon restart
- where: `src/agent_runner/workvm/manager.py` `WorkVms.reconcile` (3124), `WorkVms._take_up` (3189), `WorkVms._adoptable` (3225), `WorkVms._adopt` (3229); `testrun.py` `TestRuns.reconcile` (579), `TestRuns._salvage` (645)
- names: `agent_runner.workvm.manager:WorkVms.reconcile`, `agent_runner.workvm.manager:WorkVms._take_up`, `agent_runner.workvm.manager:WorkVms._adoptable`, `agent_runner.workvm.manager:WorkVms._adopt`, `agent_runner.workvm.manager:OWNED_SCOPES`, `agent_runner.workvm.testrun:TestRuns.reconcile`
- kind: policy-check, choose
- decides: after a restart, task and session VMs are taken up again; browser and login VMs are deleted, and so are CI VMs but those of a check whose job still runs (ADR-1929); a test run whose VM and job still run goes on, another one ends `error` (`restart`) and its operation runs it again within its attempts (ADR-3021); waiting requests are dropped.
- inputs: local rows, Lima listings.
- hub knows today: the outcome (the operation fails `timeout`, sealed events).
- two devices differ: a release restart kills running test runs on the restarted device only; versions differ on what is adopted.
- verdict: moves
- why: the device reports what it found (VM, state, job still running); the hub decides keep, delete or re-order the run; comparing rows with real instances stays.
- adr538: none
- risk: medium

### WV-24  VM teardown derived from local session states
- where: `src/agent_runner/workvm/manager.py` `WorkVms.session_ended` (2967), `WorkVms.pause` (2429), `WorkVms._release_unneeded` (2843), `WorkVms._needed` (2887), `WorkVms.slot_pass` (2780); `session_state.py` `observe` (34)
- names: `agent_runner.workvm.manager:WorkVms.session_ended`, `agent_runner.workvm.manager:WorkVms.pause`, `agent_runner.workvm.manager:WorkVms._needed`, `agent_runner.workvm.manager:WorkVms._release_unneeded`, `agent_runner.workvm.session_state:observe`, `agent_runner.workvm.records:active_sessions`, `agent_runner.workvm.records:staying`
- kind: policy-check, choose
- decides: on a final or suspended state the guest journals, deletes the session VM, deletes the task VM "when no other session of the task is active on this device", stops VMs of a paused session unless a job runs, cancels its test runs and closes its browser; the slot pass deletes VMs whose local sessions all ended.
  After an end for a move of the workgroup VM the task VM stays while a job runs in it (SE-66), until a session that neither ended nor is ending takes that hold away (`records.unmark`).
- inputs: the guest's `session.state` record, the local `runner.session` rows, the last desired state for the reason.
- hub knows today: the authoritative session and task states (`hub.session`) and it sends `task_closed`; it does not order these deletions.
- two devices differ: the device sees only its own sessions of a task, and a stale local row keeps or deletes a task VM the hub's view would not.
- verdict: moves
- why: the hub, which knows every session of the task on every device, orders the stop or delete per VM; `close_task` on the hub's `task_closed` already works that way.
- adr538: none
- risk: medium

### WV-25  Refusal of a release while another session holds the VM
- where: `src/agent_runner/workvm/manager.py` `WorkVms._held_by` (2104), `WorkVms.release` (2092-2100), `WorkVms._delete` (2196)
- names: `agent_runner.workvm.manager:WorkVms._held_by`, `agent_runner.workvm.manager:WorkVms._start_in_flight`, `agent_runner.workvm.manager:WorkVms._busy`
- kind: admit, measure-decide
- decides: answers `released: false, in_use` when a call, a start in flight or another live session's job uses the task VM.
- inputs: in-memory counters, the VM's job list, local session rows.
- hub knows today: the operation's result.
- two devices differ: none beyond timing.
- verdict: stays
- why: only the device sees the live calls and jobs inside its VM; an interlock that never ends running work and says so in the result.
- adr538: none
- risk: low

### WV-26  Failed start and resume: delete, keep or fall back
- where: `src/agent_runner/workvm/manager.py` `WorkVms._boot` (1838), `WorkVms._start_stopped` (2615), `WorkVms._keep_stopped` (2653), `WorkVms._wait_ready` (2022), `WorkVms.stop` (2531-2535), `WorkVms._settle_slot` (2850)
- names: `agent_runner.workvm.manager:WorkVms._boot`, `agent_runner.workvm.manager:WorkVms._start_stopped`, `agent_runner.workvm.manager:WorkVms._keep_stopped`, `agent_runner.workvm.manager:RESUME_KEEPS`, `agent_runner.workvm.manager:READY_TIMEOUT`, `agent_runner.workvm.manager:START_REASON_TEXT`, `agent_runner.workvm.manager:WorkVms.resume_failures`
- kind: fallback, retry-policy, threshold, local-state
- decides: a stopped VM that fails to start stays stopped with its disk and the caller learns why, unless it held nothing unsaved at its stop: then it is kept three times for a transient reason and deleted for any other failure (one the network guard ended during its start or stop is kept).
  A failed `limactl stop` ends the VM by force, and deletes only one with nothing unsaved; ready within 60 s or failed.
- inputs: Lima's failure reason, the in-memory failure counter.
- hub knows today: the outcome only.
- two devices differ: a restart resets the counter; a busy device refuses a session's stopped VM that an idle device would have started.
- verdict: moves
- why: the device reports the failed start with its closed reason; the hub decides retry here, retry elsewhere or delete.
- adr538: none
- risk: medium

### WV-27  Test run time limits, loss bound and log size
- where: `src/agent_runner/workvm/testrun.py` `DEFAULT_TIMEOUT` (87), `LOST_SECONDS` (91), `TestRuns._follow` (391), `TestRuns._unanswered` (440), `TestRuns._keep` (487); `service.py` `runs_of` (112), `Capturer.__call__` (195)
- names: `agent_runner.workvm.testrun:DEFAULT_TIMEOUT`, `agent_runner.workvm.testrun:LOST_SECONDS`, `agent_runner.workvm.testrun:CAPTURE_TIMEOUT`, `agent_runner.workvm.testrun:TestRuns._unanswered`, `agent_runner.workvm.testrun:TestRuns._follow`, `agent_runner.config:Config.log_max_mib`, `agent_runner.workvm.manager:RUN_OUTPUT_LIMIT`
- kind: threshold, fallback, local-state
- decides: a run without `timeout_seconds` gets 3600 s; a silent VM ends the run `vm_lost` after 900 s; at most `LOG_MAX_MIB` (256) of a log is kept.
- inputs: constants, the device setting, the host clock.
- hub knows today: nothing of the defaults.
- two devices differ: other defaults give other run lengths (cost) and other log tails for the same run.
- verdict: moves
- why: the order carries the timeout, loss bound and log limit from the hub; enforcing the limit on the host clock and the capture fallback from the host mirror stay.
- adr538: none
- risk: medium
- since WP-00 (2026-12-21, #1966): the hub sends `decisions.log_max_mib`; `LOG_MAX_MIB` is not read.

### WV-28  Which work image VMs are cloned from
- where: `src/agent_runner/workvm/records.py` `ready_image` (323); `manager.py` `WorkVms.image_check` (2033); `image.py` `freshness` (147), `own_tag` (154), `retire_superseded` (360), `Builder.build` (236); `service.py` `Bases` (440), `default_template` (538)
- names: `agent_runner.workvm.records:ready_image`, `agent_runner.workvm.manager:WorkVms.image_check`, `agent_runner.workvm.image:freshness`, `agent_runner.workvm.image:source_tag`, `agent_runner.workvm.image:retire_superseded`, `agent_runner.workvm.image:KEEP_READY`, `agent_runner.workvm.image:SMOKE_SCRIPT`, `agent_runner.config:Config.workvm_template`
- kind: choose, local-state, fallback
- decides: clones from the newest `ready` image of the device's own registry, uses an outdated image "all the same" with only an alarm, takes the content from the device's own `images/` tree or `WORKVM_TEMPLATE`, and keeps only the newest (since 2026-12-26; before that the two newest).
- inputs: the local registry, the runner's source tree, the device setting.
- hub knows today: nothing; the image is in no capacity key (unlike the workgroup VMs' `guest_stand`).
- two devices differ: the same job runs on other toolchains and another job helper depending on the device; the module's own docstring records an image from 2026-11-25 served for every later release.
- verdict: moves
- why: the hub names the required image tag and the device reports the tags it holds, so the hub can stop placing on a wrong one; building and cloning the image stay device work.
- adr538: none
- risk: medium

### WV-29  Number of slot accounts
- where: `src/agent_runner/workvm/accounts.py` `slot_count` (102); `service.py` `installed_slots` (485), `retired_slots` (512), `workvms_for` (666); `cli.py` `_retired` (546), `cmd_install` (518-523)
- names: `agent_runner.workvm.accounts:slot_count`, `agent_runner.workvm.accounts:SMALLEST_VM_MIB`, `agent_runner.workvm.firewall:MAX_SLOTS`, `agent_runner.workvm.service:installed_slots`, `agent_runner.workvm.service:retired_slots`, `agent_runner.workvm.cli:_retired`
- kind: estimate, threshold
- decides: how many isolation accounts exist (RAM above the reserve times the overcommit, at most 250) and which accounts are retired; install kills their processes.
- inputs: physical RAM, `MEMORY_RESERVE_MIB`, the overcommit constant (`vm.capacity`, other group).
- hub knows today: nothing of the accounts; the device's RAM, CPU and disk only.
- two devices differ: none; they are hardware-derived units, not a limit.
- verdict: stays
- why: accounts, UIDs and ports are the device's own hardware layout, created by root on the device; the reserve and overcommit that feed it are policy and belong to the `vm.capacity` group's item.
- adr538: none
- risk: low

### WV-30  Implicit browser and default idle time
- where: `src/agent_runner/workvm/browser.py` `Browsers.call` (327-333), `Browsers._open` (256), `Browsers.idle_pass` (733)
- names: `agent_runner.workvm.browser:Browsers.call`, `agent_runner.workvm.browser:Browsers._create`, `agent_runner.workvm.browser:Browsers.idle_pass`, `agent_runner.workvm.browser:BrowserSettings.idle_seconds`, `agent_runner.config:Config.browser_idle_seconds`
- kind: admit, fallback, threshold, schedule
- decides: a browser tool without an open browser opens one (a new VM) with no operation at the hub; a browser without its own `idle_seconds` gets the device's default (600) and is closed by the device's clock.
- inputs: the journal call, the device setting, `last_call_at`.
- hub knows today: `browser.open` operations only; implicit ones appear only in the meter and a sealed event.
- two devices differ: other idle defaults (cost; sign-ins lost earlier or later); billable VMs the hub did not admit.
- verdict: moves
- why: as for WV-06 and WV-15, the open is an order registered at the hub and the idle time comes with it.
- adr538: none
- risk: medium

### WV-31  Search switch `BROWSER_SEARCH_URL`
- where: `src/agent_runner/workvm/browser.py` `Browsers._search` (465)
- names: `agent_runner.workvm.browser:Browsers._search`, `agent_runner.workvm.browser:BrowserSettings.search_url`, `agent_runner.config:Config.browser_search_url`, `agent_runner.workvm.browser:SEARCH_OFF`
- kind: local-state, policy-check
- decides: whether `browser_navigate {query}` works and which search engine it opens.
- inputs: the device setting.
- hub knows today: nothing.
- two devices differ: the same tool call works on one device and answers "search is off" on another.
- verdict: moves
- why: a platform or organization setting, sent with the session's configuration.
- adr538: none
- risk: low
- since WP-00 (2026-12-21, #1966): the hub sends `decisions.browser.search_url`; `BROWSER_SEARCH_URL` is not read.

### WV-32  Browser VM loss and automatic restart
- where: `src/agent_runner/workvm/browser.py` `Browsers._run` (470), `Browsers._ensure` (653), `Browsers._start_vm` (617), `Browsers._lose` (674), `Browsers.sweep` (769); `browser_live.py` `LiveStreams._stream` (171)
- names: `agent_runner.workvm.browser:Browsers._run`, `agent_runner.workvm.browser:Browsers._ensure`, `agent_runner.workvm.browser:Browsers._start_vm`, `agent_runner.workvm.browser:Browsers._lose`, `agent_runner.workvm.browser:Browsers.sweep`, `agent_runner.workvm.browser:CALL_TIMEOUT`, `agent_runner.workvm.browser:PROBE_TIMEOUT`, `agent_runner.workvm.browser:START_PROBE_TIMEOUT`
- kind: fallback, retry-policy, threshold
- decides: a helper that fails its probe (10 s) or answers outside the schema loses its VM with all cookies and sign-ins, and so does a call the linger bound refused (WV-48) of a VM whose silence alarm is raised (`WorkVms.alerted`, WV-44); the next call starts a fresh VM by itself; a start is probed twice at 45 s.
- inputs: helper answers, the silence alarm of the health pass (`WorkVms.alerted`), constants.
- hub knows today: the outcome (a sealed `browser.state` `restarted`, the meter).
- two devices differ: a loaded device throws signed-in browsers away that a faster one keeps.
- verdict: moves
- why: the device reports "browser VM does not answer"; the hub orders delete and replacement (a new billable VM); rejecting an answer outside the schema stays as a zero-trust check.
- adr538: none
- risk: medium

### WV-33  What the browser record keeps
- where: `src/agent_runner/workvm/browser.py` `redact_url` (106), `Browsers._action_event` (527)
- names: `agent_runner.workvm.browser:redact_url`, `agent_runner.workvm.browser:SECRET_PARAMETERS`, `agent_runner.workvm.browser:MASK`, `agent_runner.workvm.browser:EVENT_TEXT_LIMIT`
- kind: policy-check, threshold
- decides: which URL parameters are redacted (`code`, `state`) and that typed text of a password field is masked.
  The picture after an action is gone with the ADR-085 amendment of 2026-12-12 (the hub stores no pictures; `picture`, `IMAGE_BYTES` and `IMAGE_WIDTH` are removed): no choice of the device about it remains.
- inputs: the helper's answer, constants of the release.
- hub knows today: nothing (the event is sealed).
- two devices differ: a version with another redaction list writes one-time secrets into the record.
- verdict: moves
- why: ADR-538 section 4a has the browser VM's guest build the record; the redaction rule then comes from one central place.
- adr538: P7
- risk: medium

### WV-34  Upload and transfer size limits
- where: `src/agent_runner/workvm/browser.py` `UPLOAD_BYTES` (101), `Browsers._upload` (528); `manager.py` `SYNC_LIMIT` (173); `sync.py` `MAX_BYTES` (83), `MAX_ENTRIES` (82)
- names: `agent_runner.workvm.browser:UPLOAD_BYTES`, `agent_runner.workvm.manager:SYNC_LIMIT`, `agent_runner.workvm.sync:MAX_BYTES`, `agent_runner.workvm.sync:MAX_ENTRIES`
- kind: threshold
- decides: 100 MiB per browser upload, 512 MiB and 100000 entries per workspace transfer.
- inputs: constants.
- hub knows today: nothing.
- two devices differ: only between runner versions.
- verdict: stays
- why: they bound the device's scratch disk and memory and equal the guest's own import limits (`agent_guest.files:MAX_IMPORT_BYTES`), so they are the ceiling of the transfer format, the same on every device.
  A lower product limit would be a field of the order; these stay as the device's ceiling.
  The page time limit was split off as RV-10 by Review 2.
- adr538: none
- risk: low

### WV-35  Live picture rate and give-up
- where: `src/agent_runner/workvm/browser_live.py` `LiveStreams._pace` (174), `LiveStreams._post` (225), `LiveStreams._stream` (154)
- names: `agent_runner.workvm.browser_live:LiveStreams._pace`, `agent_runner.workvm.browser_live:GIVE_UP_SECONDS`, `agent_runner.workvm.browser_live:KEEPALIVE_SECONDS`
- kind: threshold, local-state
- decides: the byte budget as `min(hub kbps, BROWSER_LIVE_MAX_KBPS)`, the keepalive post every 10 s, and giving up after 30 s without a successful post; the frame rate, quality, width and the starting rate are RV-12.
- inputs: the hub's `{until, kbps}` answer, the device setting.
- hub knows today: it decides the lease and the wished kbps (`src/agent_hub/stream/browser.py`); it does not know the device's cap.
- two devices differ: other picture quality for viewers.
- verdict: stays
- why: the hub already orders start, stop and rate; the device's cap protects its own uplink; the device should report the cap.
- adr538: P7
- risk: low
- since WP-00 (2026-12-21, #1966): the hub sends `decisions.browser.live_max_kbps`; `BROWSER_LIVE_MAX_KBPS` is not read.

### WV-36  Who bears a work VM's runtime
- where: `src/agent_runner/workvm/billing_vms.py` `work_vms` (35)
- names: `agent_runner.workvm.billing_vms:work_vms`, `agent_runner.workvm.billing_vms:VM_KIND`, `agent_runner.workvm.billing_vms:CI_KIND`
- kind: policy-check, choose
- decides: that a task VM's interval is split among the task's sessions in a holding state on this device, else borne by the requesting session; that a CI VM is billed as `ci` to the session of its row; that a login VM is not billed.
- inputs: local `runner.workvm` and `runner.session` rows.
- hub knows today: it books what the meter reports (`agent_hub.consumption`); it does not make the attribution.
- two devices differ: the same VM is charged to other sessions depending on the device's local session rows and runner version; this is a cost rule.
- verdict: moves
- why: the device reports the raw interval per VM (id, scope, task, size, capacity, seconds) and the hub attributes it with one rule.
- adr538: none
- risk: high

### WV-37  Person recorded as having triggered an implicit VM
- where: `src/agent_runner/workvm/manager.py` `WorkVms._start` (3691-3692)
- names: `agent_runner.workvm.manager:WorkVms._start`, `agent_runner.credentials.acting:stamp`
- kind: choose
- decides: which user an implicitly started VM is attributed to: the session's acting user at that moment, read on the device.
- inputs: the local session row.
- hub knows today: the acting user of each turn.
- two devices differ: only by timing at a turn boundary.
- verdict: removed
- why: once the implicit start is an order registered at the hub (WV-06) the hub stamps it.
- adr538: none
- risk: low

### WV-38  Refusal of test runs and A38 runs for public repositories
- where: removed on 2026-12-23 by #2265 (ADR-552, addendum) with the refusal of test runs for public repositories; was: `src/agent_runner/workvm/public_ci.py` `decide` (231), `visibility` (217), `is_a38_run` (183), `concerned` (168); `op_prechecks.py` `run_check` (19); `manager.py` `WorkVms._public_a38` (4182), `WorkVms._test_vm_only` (4201)
- names: none since #2265
- kind: policy-check, admit
- decides: refuses `test.run` (`repo_not_allowed`) and `workvm_exec` of `agent a38 run` for a public repository.
  Since ADR-1594 the same answer also lets a `workvm_exec` of a test program the hub's `test_rule` names run in the development VM for a public repository, which `test.run` refuses (one decision, two uses).
- inputs: the command text, `cwd`, and the device's own `runner.operation` rows of the task (the `public` flag of earlier fetch pre-checks).
- hub knows today: nothing of the inputs; the denial only as an operation state.
- two devices differ: visibility comes from this device's store, so after the task moved to another device the fetch rows are absent, the repository "counts as not public", and the run is allowed there.
- verdict: removed
- why: the rule it served is withdrawn (ADR-552, addendum of 2026-12-23).
- adr538: P7
- risk: high

### WV-39  Hold of the full suite before Review 1
- where: `src/agent_runner/workvm/full_suite.py` `refusal` (125), `reviewed` (85), `bundle_heads` (70), `targets` (110), `is_full_suite` (65); `op_prechecks.py` `run_check` (26); `manager.py` `WorkVms._full_suite_hold` (4182)
- names: `agent_runner.workvm.full_suite:refusal`, `agent_runner.workvm.full_suite:reviewed`, `agent_runner.workvm.full_suite:bundle_heads`, `agent_runner.workvm.full_suite:targets`, `agent_runner.workvm.full_suite:is_full_suite`, `agent_runner.workvm.full_suite:declared_head`
- kind: policy-check, admit
- decides: refuses `agent a38 run` / `agent a38 job` until a defect-free Review 1 comment of the bundle's head was posted "in any task of this runner".
- inputs: the command text; the device's own rows of `github.bundle` and `github.comment` operations.
- hub knows today: nothing of the inputs.
- two devices differ: a Review 1 comment posted through another device (review subagent elsewhere, or the task moved) is unknown here, so the suite stays held (`HELD` / `NO_HEAD`) on one device and runs on another.
- verdict: moves
- why: ADR-538 section 4a has the central executor, which runs `github.comment` from P4, answer `review`, and the guest checks the command; the device store is no longer the source.
- adr538: P7
- risk: high

### WV-40  Rights profile check of a tool call on the device
- where: `src/agent_runner/workvm/journal.py` `workvm_call` (444), `Calls._answer` (353)
- names: `agent_runner.workvm.journal:workvm_call`, `agent_runner.profiles.check:tool`, `agent_runner.workvm.journal:Calls._answer`
- kind: policy-check, admit
- decides: whether a session's rights profile allows a work VM or browser tool (`forbidden` otherwise).
- inputs: the session's profile as the device stores it.
- hub knows today: it checks profiles for registered operations (`src/agent_hub/profiles/model.py` names `workvm.request` and `browser.open`); tool calls never reach it.
- two devices differ: a device with an older profile table lets a `read_only` or `review` session execute, which is a rights difference.
- verdict: moves
- why: the hub decides and sends, with the session's start order, the signed list of tools the session may call; the device only compares against that list; the rule itself lives in `agent_runner.profiles` (other group).
- adr538: none
- risk: high

### WV-41  Limit of parallel calls per session
- where: `src/agent_runner/workvm/journal.py` `MAX_CALLS_PER_SESSION` (63), `Calls.spawn` (317-318)
- names: `agent_runner.workvm.journal:MAX_CALLS_PER_SESSION`, `agent_runner.workvm.journal:Calls.spawn`, `agent_runner.workvm.journal:Calls.running`
- kind: threshold, admit, local-state
- decides: refuses the 17th concurrent work VM or browser call of a session.
- inputs: an in-memory counter.
- hub knows today: nothing.
- two devices differ: only between versions.
- verdict: stays
- why: it bounds the daemon's own tasks and processes against a guest that floods it, and it refuses loudly.
  It counts calls in flight, with no time window, so it is no product limit; a product limit on calls would be a rate the hub holds.
  The refusal should be reported to the hub as an event.
  Reworded by Review 2.
- adr538: none
- risk: low

### WV-42  Workspace mirror and merge rules
- where: `src/agent_runner/workvm/sync.py` `plan_push` (402), `merge_from_vm` (663), `_scan_pack` (578); `manager.py` `WorkVms._exec` (3806), `WorkVms._push_within` (3841), `WorkVms._sync` (4119), `UNCLAIMED_SECONDS` (213)
- names: `agent_runner.workvm.sync:plan_push`, `agent_runner.workvm.sync:merge_from_vm`, `agent_runner.workvm.sync:_scan_pack`, `agent_runner.workvm.manager:WorkVms._push_within`, `agent_runner.workvm.manager:UNCLAIMED_SECONDS`, `agent_runner.workvm.manager:ExecMirrors.owed`, `agent_runner.github.tarsafe:protected`
- kind: policy-check, local-state, threshold
- decides: which files are deleted in the VM, which workspace files are dropped or kept when files come back, that the VM wins a collision, that protected names and `.git` never come back, and that a repeated command within 120 s runs on the earlier mirror.
- inputs: the mirror manifest in the device store, the export and the pack, in-memory mirror state.
- hub knows today: nothing.
- two devices differ: versions merge differently (the HOT-60 and HOT-62 changes were such rules), so the same `workvm_sync` drops or keeps other files; a restart loses the "owed" mirror.
- verdict: moves
- why: ADR-538 P7 seals the mirror between the session's guest and the work VM's guest, so the rule runs there, in one version per image, and the runner carries ciphertext; the archive safety checks stay while the runner reads archives.
- adr538: P7
- risk: medium

### WV-43  In-memory record of lost jobs and open runs
- where: `src/agent_runner/workvm/manager.py` `WorkVms.call` (3371-3378), `WorkVms._end` (2405), `WorkVms._settle_runs` (2388)
- names: `agent_runner.workvm.manager:WorkVms.lost_jobs`, `agent_runner.workvm.manager:WorkVms.runs`, `agent_runner.workvm.manager:ENDED_JOBS_KEPT`, `agent_runner.workvm.manager:WorkVms._settle_runs`
- kind: local-state
- decides: whether `workvm_output` of a job that died with its VM answers the reason or "no such job", and that a job the daemon does not know (after a restart) gets no final `workvm.run` event.
- inputs: in-memory maps.
- hub knows today: the sealed `workvm.run` `lost` event when it was written.
- two devices differ: after a restart the answer and the record are poorer.
- verdict: stays
- why: bookkeeping of the device's own processes with no choice between alternatives; it should be persisted so a restart does not change behaviour.
- adr538: none
- risk: low

### WV-44  Alarm thresholds for silent VMs and slow starts
- where: `src/agent_runner/workvm/manager.py` `WorkVms.unheard` (2904), `WorkVms.health_pass` (2922), `WorkVms._measured` (1376), `WorkVms._slow_start` (1379)
- names: `agent_runner.workvm.manager:UNRESPONSIVE_SECONDS`, `agent_runner.workvm.manager:HEALTH_TIMEOUT`, `agent_runner.workvm.manager:SLOW_QUEUE_SECONDS`, `agent_runner.workvm.manager:WorkVms.unheard`, `agent_runner.workvm.manager:WorkVms._slow_start`
- kind: threshold, measure-decide
- decides: when a silent VM (120 s) or a waiting start (60 s) becomes an alarm, and skips asking an alarmed VM at teardown; the browser loses an alarmed VM on a call the linger bound refused (`browser.py` `Browsers._run`, WV-32, WV-48).
- inputs: probes, queue times.
- hub knows today: the audit rows; it decides the same 60 s itself as `WORK_WAIT_SECONDS` in `src/agent_hub/scheduler/core.py` from the queue sample.
- two devices differ: other alarm points per version.
- verdict: moves
- why: the device reports silence and wait durations (it already samples the queue); the hub's monitoring rule decides what is an alarm, so the duplicate constant goes.
- adr538: none
- risk: low

### WV-45  Cadence and order of the housekeeping passes
- where: `src/agent_runner/workvm/tasks.py` `run_workvm` (65), `run_workvm_guard`, `run_workvm_health` (106), `INTERVAL` (34), `HEALTH_INTERVAL` (103), `run_workvm_disk` (123), `DISK_INTERVAL` (119), `run_workvm_placed` (136), `run_workvm_untaken`, `UNTAKEN_INTERVAL`, `run_workvm_proof`, `PROOF_INTERVAL`
- names: `agent_runner.workvm.tasks:run_workvm`, `agent_runner.workvm.tasks:run_workvm_guard`, `agent_runner.workvm.tasks:run_workvm_health`, `agent_runner.workvm.tasks:INTERVAL`, `agent_runner.workvm.tasks:HEALTH_INTERVAL`, `agent_runner.workvm.tasks:run_workvm_disk`, `agent_runner.workvm.tasks:DISK_INTERVAL`, `agent_runner.workvm.tasks:run_workvm_placed`,
  `agent_runner.workvm.tasks:run_workvm_untaken`, `agent_runner.workvm.tasks:UNTAKEN_INTERVAL`, `agent_runner.workvm.tasks:PROOF_INTERVAL`
- kind: schedule
- decides: that browser idle, idle, pressure, slot, sweep and pool passes run every 60 s in that order, the boundary guard every 60 s beside them (#3224), the pass of the placed work VMs (`workvm_placed`, ML-18) every 60 s beside them,
  the look for placed test runs nobody took up (`workvm_untaken`) every 5 s, health every 30 s, the slots' disk answers (`workvm_disk`, #1855) every 15 s, a look every 5 s for a proof an update asks for (`workvm/proof.py`).
- inputs: constants.
- hub knows today: nothing.
- two devices differ: none that matters.
- verdict: stays
- why: the rhythm at which the device looks at its own hypervisor; the passes that carry policy are their own items (WV-13, WV-15, WV-16, WV-24) and shrink to reporting once those move.
- adr538: none
- risk: low

### WV-48  Bound of the lingering shell calls of a VM
- where: `src/agent_runner/workvm/shell.py` `VmShell.__call__`, `LINGER_LIMIT`, `EXIT_REFUSED`, `lingering`
- names: `agent_runner.workvm.shell:LINGER_LIMIT`, `agent_runner.workvm.shell:EXIT_REFUSED`
- kind: admit
- decides: that a `limactl shell` call to a VM with `LINGER_LIMIT` calls still lingering (timed out, their descendant still holding stdout) starts no process, answers `EXIT_REFUSED` and logs `runner.workvm shell_refused slot=<n> vm=<name> lingering=<n>`.
- inputs: the device's own lingering processes per VM.
- hub knows today: nothing of the refusal itself; the callers read the code as no answer from the VM, as a time-out (the job helper's answers `workvm_answer_invalid`, the health pass a silent VM with its alarm, the browser `timeout`, or a lost VM once that alarm is raised).
- two devices differ: none that matters.
- verdict: stays
- why: a bound of the device's own processes and descriptors (ADR-820 section 3 item 2, like `MAX_PER_VM` of WV-47): without it a guest that answers nothing leaves a new orphan `ssh` and pipe per sampling round; a refusal code of its own in the answers and a metric for the hub (ADR-820 section 5) are still missing, so today only the runner's log line tells a refusal from a time-out.
- adr538: none
- risk: low

## Notes

- **The hub cannot read operation parameters or session events.**
  `workvm.state`, `workvm.run`, `test.run` and `browser.*` are sealed under the workgroup key.
  So "moves" has two targets:
  - Decisions on metadata go to the hub: admission, queue, placement, size cap, credit, idle times, billing attribution, image tag, profiles (WV-01, 02, 04-10, 12, 14-17, 23, 24, 26-28, 30, 32, 36, 40).
  - Decisions on content go, as ADR-538 section 4a / P7 already plans, into the session's guest with facts from the central executor: WV-03, 33, 39, 42.
    Those four should be one package with P7 rather than new hub code.
    For WV-39 the fact (the Review 1 comment) comes from P4.
- **One work package for the VM order.**
  WV-06, 07, 08, 09, 10, 30 and 37 depend on each other.
  Once every work, run and browser VM start is an order registered and queued at the hub, the kept place (WV-08) and the local stamp (WV-37) disappear, and the time-out (WV-09) and local admission (WV-10) shrink to "started / no room, with figures".
  The hub side to extend is `src/agent_hub/scheduler/core.py` and `load.py`, which already read `device.capacity`, `memory_queued_mib`, `vms_queued` and `hub.device_vm_queue`, but only for session placement.
- **The admission itself is outside this group.**
  `agent_runner.admission` (`Admission.judge`, `estimate_s`, kind order) and `agent_runner.vm.capacity` (`compute`, `MEMORY_OVERCOMMIT`, `host_reserve_mib`) carry the rule behind WV-07, 09, 10 and 29; the work VM code only calls them.
  `agent_runner.profiles.check` carries WV-40, `agent_runner.sync.lease` WV-18, `agent_runner.credentials.acting` WV-37.
- **Decisions that read the device's own operation history break when a task moves** (ADR-631) or when a subagent runs elsewhere: WV-39 reads `runner.operation`, WV-24 reads `runner.session`, WV-36 reads both.
  These are the most likely cases of two devices deciding differently today.
- **Device settings found in this group** (each listed once above): `WORKVM_MAX_SIZE`, since ADR-1085 `WORKVM_MAX_CPUS` (WV-02), `WORKVM_QUEUE_SECONDS` (WV-09),
   `WORKVM_DISK_QUOTA_GIB` (WV-10, retired since #1855), `WORKVM_IDLE_SECONDS` and `WORKVM_KEEP_STOPPED_SECONDS` (WV-15), `WORKVM_POOL_SIZE` (WV-16), `LOG_MAX_MIB` (WV-27), `WORKVM_TEMPLATE` (WV-28), `BROWSER_IDLE_SECONDS` (WV-30), `BROWSER_SEARCH_URL` (WV-31), `BROWSER_LIVE_MAX_KBPS` (WV-35).
  `WORKVM_SSH_PORT_BASE`, `VM_PREFIX` and `WORKVM_SLOTS_SELF` are hardware-local naming and test mode, with no item.
- **Stays, but needs a report to the hub that is missing today:** WV-19 (the scheduler does not use the device's "no work VM possible" state), WV-21 (version of the filter rules), WV-28 (image tag), WV-13 (stops made under memory pressure), WV-35 (the device's rate cap), WV-48 (shell calls refused by the linger bound).
- **The login scope** (`obtain_login`, `LOGIN_SCOPE`, `manager.py` 1204) starts an ordinary work VM with no credit check and no billing, which waits in the device's queue as long as its request leaves time; ADR-538 section 2a keeps it on the runner devices.
  No item of its own.
- **The move of a task** (`withdraw`, `_held`, `_withdrawn_meanwhile`, `in_flight`, `waiting`, `booting`, `calls_in`, `jobs_running`, `vm_lock`) supplies facts and carries out a cut.
  The decision is in `agent_runner.sessions.moving` and `agent_runner.prompts.release` (other groups) and should be inventoried there.
- **`test.run` duplicate join** (`TestRuns.execute`, `testrun.py` 286-308, in-memory `active`) is named by ADR-538 section 4a for P7 and has no item of its own.
  It is local state: a restart forgets the join target, and the key includes the device-chosen default timeout (WV-27).
- **Transport mechanics without an item:** in `manager.py` the guest budget constants `GUEST_MARGIN`, `GUEST_MAX`, `ANSWER_RESERVE`, `BROWSE_RESERVE`, `CALL_MARGIN`, the poll `QUEUE_POLL` and the fallbacks for older guests in `_export` (`OLD_GUEST_REFUSALS`) and `_for_guest`; in `journal.py` `ANSWER_ATTEMPTS` and `PENDING_MEMORY`; in `shell.py` the `limactl` transport and output bounds;
  in `browser_helper.py` the caps `ANSWER_LIMIT`, `FRAME_LIMIT` and `SNAPSHOT_LIMIT`, which only bound memory.
- **Not decisions, checked:** `jobs.py` and `browser_helper.py` (closed-schema checks of untrusted VM answers), `sync.py` archive validation, the formal argument rules of `journal.py` and `browser_rules.py` (`RULES`, `BROWSER_RULES`, `COMBINED`:
  a zero-trust check of guest input that ADR-538 P7 moves into the guest), `summarize` and `_final` in `testrun.py`, `hints.watch`, `reconcile.closed_tasks` with the `close_task` calls of `reconcile.step` (they carry out the hub's desired state), `executors.py`, `records.pool_assign` (the oldest entry among identical ones), and `firewall.install_plan` / `apply` / `verify`,
  `accounts.py` and `cli.py` (operator commands run as root on the device's own hardware, for which no hub order exists).

Since WP-00 (2026-12-21, #1966) the settings of `config.MOVED_TO_HUB` named in this group are the hub's `decisions` (`hub.device_decision`, ADR-820); the device reads none of them.
