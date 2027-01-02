# Runner logic inventory: VMs, Macs, screens and host

## Modules

`src/agent_runner/vm/__init__.py` | none - empty file
`src/agent_runner/vm/capacity.py` | VM-01, VM-02, VM-03, VM-06
`src/agent_runner/vm/claims.py` | none - in-process locks: who works on which VM now
`src/agent_runner/vm/demand.py` | VM-31
`src/agent_runner/vm/room.py` | VM-12, VM-13
`src/agent_runner/vm/pool.py` | VM-14, VM-17, VM-19, VM-20, VM-21, VM-22, VM-23
`src/agent_runner/vm/lifecycle.py` | VM-03, VM-04, VM-05, VM-06, VM-07, VM-08, VM-09, VM-10, VM-11, VM-13, VM-14, VM-15, VM-16, VM-18, VM-19, VM-24, VM-25, VM-26, VM-27, VM-28, VM-29, VM-35, VM-60
`src/agent_runner/vm/tasks.py` | VM-24, VM-25, VM-31, VM-37
`src/agent_runner/vm/reconcile.py` | VM-33
`src/agent_runner/vm/heartbeat.py` | none - reports capacity only
`src/agent_runner/vm/golden_switch.py` | VM-32, VM-33, VM-34, VM-35
`src/agent_runner/vm/golden_cleanup.py` | VM-36
`src/agent_runner/vm/guest_stand.py` | VM-38
`src/agent_runner/vm/guest_hub.py` | none - carries out the hub's states of the session VMs' own links: the hub's `live` and its `own_ask_max_s` spare a VM's own ask, and only the `Retry-After` the hub names holds new codes, for the VM or the device its refusal names; a refusal without one is `decision_missing` and the VM is asked itself (transport)
`src/agent_runner/vm/on_demand.py` | VM-31
`src/agent_runner/vm/extensions.py` | VM-39
`src/agent_runner/vm/golden.py` | VM-30, VM-40
`src/agent_runner/vm/lima.py` | VM-19, VM-20
`src/agent_runner/vm/records.py` | VM-05, VM-06, VM-09, VM-15, VM-16, VM-22, VM-24, VM-27, VM-30
`src/agent_runner/vm/cli.py` | VM-30
`src/agent_runner/vm/cli_replace.py` | VM-15
`src/agent_runner/vm/cli_cordon.py` | VM-15
`src/agent_runner/vm/cli_pool.py` | none - status display only
`src/agent_runner/vm/uninstall.py` | none - operator removes instances
`src/agent_runner/mac/__init__.py` | none - docstring only
`src/agent_runner/mac/manager.py` | RV-04, VM-41, VM-42, VM-43, VM-44, VM-45, VM-46, VM-47, VM-48, VM-49
`src/agent_runner/mac/capacity.py` | none - reports counters only
`src/agent_runner/mac/billing_vms.py` | VM-53
`src/agent_runner/mac/box.py` | none - SSH transport, parsing
`src/agent_runner/mac/erase.py` | none - protocol and dataclass
`src/agent_runner/mac/restore.py` | VM-48, VM-51
`src/agent_runner/mac/service.py` | VM-44, VM-48
`src/agent_runner/mac/tasks.py` | VM-45
`src/agent_runner/mac/executors.py` | none - carries out operation
`src/agent_runner/mac/session_state.py` | VM-46
`src/agent_runner/mac/mdm.py` | VM-50
`src/agent_runner/mac/records.py` | VM-41, VM-46, VM-49
`src/agent_runner/mac/requests.py` | VM-52
`src/agent_runner/mac/reconcile.py` | VM-44, VM-46
`src/agent_runner/mac/screen.py` | VM-54
`src/agent_runner/mac/cli.py` | VM-49, VM-55
`src/agent_runner/vnc/__init__.py` | none - docstring only
`src/agent_runner/vnc/messages.py` | none - message framing inside the tunnel
`src/agent_runner/vnc/requests.py` | VM-54, VM-56
`src/agent_runner/vnc/screens.py` | VM-54
`src/agent_runner/vnc/screen.py` | none - helper calls, password
`src/agent_runner/vnc/tunnel.py` | none - cryptography and transport
`src/agent_runner/guestlink/__init__.py` | none - docstring only
`src/agent_runner/guestlink/cursor.py` | none - cursor persistence only
`src/agent_runner/guestlink/client.py` | none - transport and parsing
`src/agent_runner/guestlink/errors.py` | none - error classes only
`src/agent_runner/guestlink/reader.py` | none - transport loop only
`src/agent_runner/hardware.py` | none - reports name proposal
`src/agent_runner/host.py` | none - host injection seams
`src/agent_runner/procmem.py` | none - measures only
`src/agent_runner/threads.py` | VM-57
`src/agent_runner/bulkio.py` | none - process thread mechanics

## Items

### VM-01  Memory admission formula of the device
- where: `src/agent_runner/vm/capacity.py` `compute` (158), constants (56-62, 289-304)
- names: `agent_runner.vm.capacity:compute`, `agent_runner.vm.capacity:MEMORY_OVERCOMMIT`, `agent_runner.vm.capacity:HOST_BASE_MIB`, `agent_runner.vm.capacity:VM_HOST_MIB`, `agent_runner.vm.capacity:LOW_FRACTION`, `agent_runner.vm.capacity:SLOT_STATES`, `agent_runner.vm.capacity:host_reserve_mib`, `agent_runner.vm.capacity:vm_footprint_mib`, `agent_runner.vm.capacity:Capacity.fits`,
  `agent_runner.vm.capacity:Capacity.capacity_low`, `agent_runner.vm.capacity:Capacity.measured_short`
- kind: threshold, measure-decide, admit, local-state
- decides: how much RAM a new VM may take now (overcommit x2, host reserve 4 GiB or `AGENT_RUNNER_MEMORY_RESERVE_MIB`, 208 MiB per VM, "low" below 10 %).
- inputs: physical RAM, `vm_stat`, `runner.vm` rows, VMs in flight, other areas' `Usage`, setting `MEMORY_RESERVE_MIB`, `VM_MEMORY_MIB`.
- hub knows today: the outcome and most inputs as heartbeat counters; it derives its own "low" verdict from them with its own divisor (`agent_hub/scheduler/core.py`, `LOW_DIVISOR`, `host_free_mib`).
  The overcommit factor and reserve are not sent by the hub.
- two devices differ: a device with another reserve setting or release admits more or fewer VMs for the same real load; the hub's warning and the device's refusal can disagree.
- verdict: moves
- why: the device keeps measuring and reporting raw figures (RAM, really used, promised, in flight); the hub sends overcommit, reserve and the low bound in the desired state and decides admission.
  The device keeps only the physical refusal "does not fit into really free RAM", reported loudly.
- adr538: none
- risk: high
- since WP-00 (2026-12-21, #1966): the hub sends `decisions.vm_size.memory_mib`; `VM_MEMORY_MIB` is not read.

### VM-02  Broken memory probe falls back to the promise
- where: `src/agent_runner/vm/capacity.py` `measured_used_mib` (236), `plausible_used_mib` (252)
- names: `agent_runner.vm.capacity:measured_used_mib`, `agent_runner.vm.capacity:plausible_used_mib`, `agent_runner.vm.capacity:HELD`, `agent_runner.vm.capacity:VM_STAT_HOLD_S`, `agent_runner.vm.capacity:VM_STAT_TIMEOUT_S`
- kind: fallback, local-state, threshold
- decides: that a failed or implausible `vm_stat` reading is replaced by the last reading for 120 s and then by the promised memory.
- inputs: `vm_stat` result (used = anonymous - purgeable + wired + compressor, what macOS counts as used; the file cache is free, ADR-953), in-memory last reading, clock.
- hub knows today: nothing (it receives `vm_memory_used_mib` without a mark that it is not measured).
- two devices differ: a device whose probe fails admits by promise only; the hub cannot tell it from a measured one.
- verdict: moves
- why: the device reports "measured / held / unmeasured" as a fact; the hub decides what an unmeasured device may take.
- adr538: none
- risk: medium

### VM-03  CPU bound and the shaping of the reported CPU figures
- where: `src/agent_runner/vm/capacity.py` `host_cpu_ratio` (313), `cpu_percents` (329); `src/agent_runner/vm/lifecycle.py` `VmManager.report` (379)
- names: `agent_runner.vm.capacity:host_cpu_ratio`, `agent_runner.vm.capacity:CPU_RESERVE_DIVISOR`, `agent_runner.vm.capacity:CPU_RESERVE_FLOOR`, `agent_runner.vm.capacity:CPU_RESERVE_CEILING`, `agent_runner.vm.capacity:CPU_RATIO_FLOOR`, `agent_runner.vm.capacity:cpu_percents`, `agent_runner.vm.lifecycle:VmManager.report`
- kind: threshold, fallback, measure-decide
- decides: the load per core up to which VMs start when `CPU_LOAD_MAX_PERCENT` is unset; and it clamps `cpu_load_pct` and zeroes `room` so that the hub arrives at the device's own verdict.
- inputs: core count, load average, idle-core sample of `admission` (outside this group), setting `CPU_LOAD_MAX_PERCENT`.
- hub knows today: the outcome (`cpu_load_pct`, `cpu_load_max_pct`); it compares them in `agent_hub/scheduler/core.py`.
  It does not know the raw load when the device clamped it.
- two devices differ: different bounds or releases (load-average rule vs idle-core rule) make equal hosts look differently full to the scheduler.
- verdict: moves
- why: the device reports raw load, idle cores and core count; the hub owns the bound and the verdict.
- adr538: none
- risk: high

### VM-04  No free RAM reported while a golden is awaited
- where: `src/agent_runner/vm/lifecycle.py` `VmManager.report` (397-399), `VmManager._golden_awaited` (425)
- names: `agent_runner.vm.lifecycle:VmManager.report`, `agent_runner.vm.lifecycle:VmManager._golden_awaited`
- kind: admit, measure-decide
- decides: that a device without ready golden reports no free RAM (`memory_free_mib: 0`, so nothing is placed), except an own device without demand, which reports its room to attract the placement.
- inputs: `runner.golden`, VM count, marker `golden-wanted`.
- hub knows today: the outcome only (no free RAM); not the reason.
- two devices differ: the hub cannot distinguish "full" from "no golden yet" and shows a wrong capacity reason.
- verdict: moves
- why: the device reports the golden state as a fact; the hub decides not to place there.
- adr538: none
- risk: medium

### VM-05  Admission of the room for a workgroup VM
- where: `src/agent_runner/vm/lifecycle.py` `VmManager._take_slot` (1411), `_free_slot` (1373), `_refuse` (1403), `_slot` (1323)
- names: `agent_runner.vm.lifecycle:VmManager._take_slot`, `agent_runner.vm.lifecycle:VmManager._free_slot`, `agent_runner.vm.lifecycle:VmManager._slot`, `agent_runner.vm.lifecycle:VmManager._refuse`, `agent_runner.vm.lifecycle:YIELDING`, `agent_runner.vm.lifecycle:SHORT`
- kind: admit, measure-decide, schedule
- decides: whether a clone or restart is refused `capacity_exhausted` for `cpu`, `disk` (free < `VM_DISK_GIB`), `turn` (requests of another kind go first) or `memory`.
- inputs: VM-01, VM-03, free disk of the Lima home, the admission queue (`agent_runner.admission`, outside this group), in-memory `reserved`.
- hub knows today: the outcome (session failure reason) and marks the device `refused` (`agent_hub/scheduler/core.py`, `Candidate.refused`); it places the next attempt.
- two devices differ: the same session is refused on one device and admitted on an equal one; the queue order "fewest active first" is local to each device.
- verdict: moves
- why: the hub admits against the reported figures and sends the order with the VM size; the device keeps only the physical refusal (no RAM, no disk) and reports it.
- adr538: none
- risk: high

### VM-06  Who gives room back, and which idle VM of another workgroup is stopped
- where: `src/agent_runner/vm/lifecycle.py` `VmManager._make_room` (1446), `_give_room` (1388); `src/agent_runner/vm/capacity.py` `lru_victim` (358); `src/agent_runner/vm/records.py` `usage` (248)
- names: `agent_runner.vm.lifecycle:VmManager._make_room`, `agent_runner.vm.lifecycle:VmManager._give_room`, `agent_runner.vm.capacity:lru_victim`, `agent_runner.vm.records:usage`, `agent_runner.vm.tasks:reclaim_of`
- kind: choose, rank, fallback
- decides: the order pool VM, then idle work VMs, then the least recently used idle VM of another workgroup, and which VM is that victim.
- inputs: local `last_used`, session states of the local store, `VM_IDLE_SECONDS`, area providers in registry order.
- hub knows today: the outcome (`vm_state stopped`).
- two devices differ: another idle time or clock stops another workgroup's VM; that workgroup pays a restart at its next prompt.
- verdict: moves
- why: the hub knows all workgroups and their priorities and orders "stop VM X" before it places.
- adr538: none
- risk: high
- since WP-00 (2026-12-21, #1966): the hub sends `decisions.idle.vm_s`; `VM_IDLE_SECONDS` is not read.

### VM-07  Waiting 60 s for a passing refusal
- where: `src/agent_runner/vm/lifecycle.py` `VmManager.ensure_vm` (512-540)
- names: `agent_runner.vm.lifecycle:PASSING`, `agent_runner.vm.lifecycle:SLOT_WAIT_S`, `agent_runner.vm.lifecycle:SLOT_WAIT_STEP_S`
- kind: retry-policy, threshold
- decides: that a refusal for `cpu`, `disk` or `turn` is retried every 2 s for 60 s before the session is refused.
- inputs: refusal reason, local clock.
- hub knows today: nothing while the device waits; it has its own retry and hold (`AGENT_HUB_REFUSAL_HOLD_SECONDS`, `agent_hub/scheduler/settings.py`).
- two devices differ: two retry policies stack; a session waits on a full device while another device is free.
- verdict: removed
- why: once the hub admits (VM-05) it decides whether to wait or place elsewhere.
- adr538: none
- risk: medium
- since #5920 (2027-01-02, rule E-110, ADR-5880): removed. A refusal ends the request at once; `PASSING`, `SLOT_WAIT_S` and `SLOT_WAIT_STEP_S` are gone.

### VM-08  Host check of a new main session and the inferred "last resort"
- where: `src/agent_runner/vm/lifecycle.py` `VmManager._host_gate` (573), `ensure_vm` (490-492); `src/agent_runner/vm/records.py` `refused_before` (312)
- names: `agent_runner.vm.lifecycle:VmManager._host_gate`, `agent_runner.vm.lifecycle:VmManager._gating`, `agent_runner.vm.lifecycle:VmManager._ungate`, `agent_runner.vm.records:refused_before`, `agent_runner.vm.capacity:Capacity.measured_short`
- kind: admit, measure-decide, local-state
- decides: that a new main session is refused while the host is over its CPU bound or has less than 10 % really free RAM, unless the local store shows this device refused the previous attempt, which it reads as the hub's last resort.
- inputs: CPU verdict, measured free RAM, local `runner.session` rows, the hub's `resume_from`.
- hub knows today: the outcome; it decides the same thing itself (device ranking and refusal hold in `agent_hub/scheduler/core.py`) and never states "this is the last resort".
- two devices differ: the device guesses the hub's intent from local history; a device with a lost or older store refuses again or lets a session through wrongly.
- verdict: moves
- why: the hub decides placement on the reported host state and sends an explicit mark when a placement must be taken regardless.
- adr538: none
- risk: high

### VM-09  Which VM of the workgroup a session gets
- where: `src/agent_runner/vm/lifecycle.py` `VmManager._choose_once` (749), `_preferred` (885), `_from_stopped_or_new` (836), `_room_on` (822), `_new_vm` (1134)
- names: `agent_runner.vm.lifecycle:VmManager.ensure_vm`, `agent_runner.vm.lifecycle:VmManager._choose`, `agent_runner.vm.lifecycle:VmManager._choose_once`, `agent_runner.vm.lifecycle:VmManager._preferred`, `agent_runner.vm.lifecycle:VmManager._from_stopped_or_new`, `agent_runner.vm.lifecycle:VmManager._from_stopped`, `agent_runner.vm.lifecycle:VmManager._open`,
  `agent_runner.vm.lifecycle:VmManager._room_on`, `agent_runner.vm.records:of_workgroup`
- kind: choose, rank, fallback
- decides: the order preferred VM, running VM with room (the hub's order, else smallest ID first), stopped VM (restart or replace), new VM, and which candidates are passed over (`full`, `disk`, `unmeasured`, `size`, `golden`, `cordoned`, `program`: it holds a session of another agent program, ADR-3028).
- inputs: the hub's `vm_id_pref`/parent/own VM, local VM rows, VM-12 room, VM-14 size, golden version, cordons, broken marks, `avoid`.
- hub knows today: it names the running VM a new session joins (`agent_hub/scheduler/sessionvms.py`), sends it as the preference (`agent_hub/sessions/device_state.py`, `vm_id_pref`, `vm_dedicated`) and learns the outcome with the session's VM; it does not know why a VM was passed over (log line `vm.placement` only).
- two devices differ: same workgroup state, different VM chosen; sessions of one task spread or pile up differently, with different cost and speed.
- verdict: moves
- why: the hub names the VM (or "new VM of size S from golden G") in the order; the device reports per-VM facts and carries it out.
- adr538: none
- risk: high
- since #5920 (2027-01-02, rule E-110, ADR-5880): closed. The hub names the VM (`sessions[].vm`, `child_vm`), and `VmManager.ensure_vm` takes this one or refuses; the choice and its order are removed.

### VM-10  Whether a resume stays on its VM, moves, or waits (`vm_full`)
- where: `src/agent_runner/vm/lifecycle.py` `Bond` (291), `VmManager._stays` (994), `_takes_running` (936), `_choose` (652); `src/agent_runner/vm/room.py` `Room.takes_resume` (136)
- names: `agent_runner.vm.lifecycle:Bond`, `agent_runner.vm.lifecycle:VmManager._stays`, `agent_runner.vm.lifecycle:VmManager._takes_running`, `agent_runner.vm.lifecycle:VmManager._leave`, `agent_runner.vm.lifecycle:VmManager._new_task_rule`, `agent_runner.vm.room:Room.takes_resume`, `agent_runner.vm.records:task_active_on`
- kind: admit, choose, policy-check
- decides: whether a resumed session is tied to its VM (subagent, incomplete checkpoint, task active), may leave with its checkpoint, or is refused `vm_full` and waits.
- inputs: session depth, checkpoint judgement of the retire hooks, sessions of the task on the VM, measured room.
- hub knows today: the outcome (failure `vm_full`, or the VM).
- two devices differ: a resume waits indefinitely on one device where another would move and restore it.
- verdict: moves
- why: the hub decides the resume target from reported checkpoint and room facts.
- adr538: none (P7 moves checkpoint content, not this decision)
- risk: high
- since #5920 (2027-01-02, rule E-110, ADR-5880): closed. A resume goes to the named VM or fails with the fact; `Bond`, `vm_full` and the wait are removed.

### VM-11  Last-resort fallbacks of the choice
- where: `src/agent_runner/vm/lifecycle.py` `VmManager._size_fallback` (696), `_closed_fallback` (708), `_stay` (733), `_choose_once` (796-809)
- names: `agent_runner.vm.lifecycle:VmManager._size_fallback`, `agent_runner.vm.lifecycle:VmManager._closed_fallback`, `agent_runner.vm.lifecycle:VmManager._stay`, `agent_runner.vm.lifecycle:Placement`
- kind: fallback
- decides: that after `capacity_exhausted` a VM of an older size, an older golden or a cordoned VM is taken after all.
- inputs: the placement's own notes (`sized`, `outdated`, `left`, `rooms`).
- hub knows today: the outcome.
- two devices differ: a task lands on an outdated guest (missing operation types) on one device and is refused on another.
- verdict: moves
- why: part of the choice of VM-09; the hub decides the fallback.
- adr538: none
- risk: medium
- since #5920 (2027-01-02, rule E-110, ADR-5880): closed. No fallback is left.

### VM-12  Room judgement of a running VM
- where: `src/agent_runner/vm/room.py` `judge` (221), `measure` (284), `checker` (298), constants (79-105)
- names: `agent_runner.vm.room:judge`, `agent_runner.vm.room:checker`, `agent_runner.vm.room:measure`, `agent_runner.vm.room:reserve_bytes`, `agent_runner.vm.room:stalls`, `agent_runner.vm.room:swapping`, `agent_runner.vm.room:pressured`, `agent_runner.vm.room:RESERVE_FRACTION`, `agent_runner.vm.room:RESERVE_MIB`, `agent_runner.vm.room:PRESSURE_SOME_THRESHOLD`,
  `agent_runner.vm.room:SWAP_USED_MIB`, `agent_runner.vm.room:PENDING_MIB`, `agent_runner.vm.room:PENDING_LOAD`, `agent_runner.vm.room:GUEST_TIMEOUT_S`, `agent_runner.vm.room:UNMEASURED`, `agent_runner.vm.pool:_room_unmeasured`
- kind: measure-decide, estimate, threshold, fallback
- decides: whether one more task fits on a VM: it estimates the new task as large as the largest one there, keeps a reserve (25 % or 2 GiB), bars on pressure, swap > 256 MiB, load > `VM_LOAD_MAX_PERCENT`, free disk < `VM_DISK_FREE_MIN_MIB`; an unanswered guest (2 s) has no room.
- inputs: the guest's `GET /v1/metrics`, the VM's vCPUs, local session-to-task rows, settings `VM_LOAD_MAX_PERCENT`, `VM_DISK_FREE_MIN_MIB`.
- hub knows today: nothing of the judgement or of the thresholds; monitoring receives VM samples separately.
- two devices differ: other settings or releases fill VMs to different levels; the same VM is "full" or "has room".
- verdict: moves
- why: the device measures (it alone reaches the guest socket) and reports the raw figures per VM; the hub holds the thresholds and the estimate and decides.
- adr538: none
- risk: high
- since #5920 (2027-01-02, rule E-110, ADR-5880): no path of the runner judges room any more: `judge` and its bounds are removed. `vm/room.py` keeps `measure` (`GUEST_TIMEOUT_S`) for the CPU time of a starting agent (SE-09). Step 4 of ADR-5880 reports the missing figures (swap, disk) to the hub.

### VM-13  Room held for placed sessions the guest does not report yet
- where: `src/agent_runner/vm/room.py` `held` (324), `judge` (246-260); `src/agent_runner/vm/lifecycle.py` `VmManager._release` (542), `ensure_vm` (527)
- names: `agent_runner.vm.pool:VmEnv.held`, `agent_runner.vm.room:held`, `agent_runner.vm.room:HOLD_S`, `agent_runner.vm.room:STARTING`, `agent_runner.vm.lifecycle:VmManager._release`
- kind: local-state, estimate, threshold
- decides: how much room each placement in flight reserves (512 MiB, 0.5 load, 300 s) so that a burst does not land on one VM.
- inputs: in-memory map of resumes, local session rows, guest report.
- hub knows today: nothing.
- two devices differ: the map is lost at a restart; a burst right after it overfills a VM.
- verdict: moves
- why: when the hub places (VM-09) it counts its own placements in flight; the device map is not needed.
- adr538: none
- risk: medium
- since #5920 (2027-01-02, rule E-110, ADR-5880): closed. The hub counts its placements in flight; `VmEnv.held` is removed. `VmEnv.arriving` only keeps the golden switch from stopping a VM a resume is on its way to.

### VM-14  The size of every new VM is a device setting
- where: `src/agent_runner/vm/pool.py` `VmSettings` (182), `VmSettings.current_size` (208), `Provisioner._provision` (577); `src/agent_runner/vm/lifecycle.py` `idle_pass` (1647), `_from_stopped_or_new` (869)
- names: `agent_runner.vm.pool:VmSettings`, `agent_runner.vm.pool:VmSettings.from_config`, `agent_runner.vm.pool:VmSettings.current_size`, `agent_runner.vm.pool:Pool.purge`
- kind: choose, local-state, threshold
- decides: CPUs, memory and disk of every new VM (`AGENT_RUNNER_VM_CPUS`, `VM_MEMORY_MIB`, `VM_DISK_GIB`), and that a VM of another size takes no new session, is replaced or is stopped once empty.
- inputs: device configuration.
- hub knows today: the outcome per VM (`cpus`, `memory_mib`, `disk_gib` in `vm_state`).
- two devices differ: the same workgroup gets VMs of different size and price on different devices; a changed setting drains running VMs.
- verdict: moves
- why: the hub sends the size with each VM order (it knows price list and demand); the device only reports what its hardware can hold.
- since ADR-1085 (2026-12-14, rule E-84): the hub sends the cores of a new session VM with each placement (`vm_cpus`, the workgroup's `session_vm_cpus`, 4 for every existing workgroup), and RAM and disk follow from the cores and the class of the device (`vm_class`, D15).
  The device keeps only `VM_POOL_CPUS` (default 4) for the session pool and the golden image; `VM_CPUS` and `VM_MEMORY_MIB` are translated into it when they form a size of a class table, otherwise the pool has 4 cores with the warning `runner.config_size_replaced`, and `VM_DISK_GIB` is retired and ignored.
  A VM of another size still takes no new session and is replaced or stopped once empty; a pool VM is taken only for a request of the same cores (D6).
- adr538: none
- risk: high
- since WP-00 (2026-12-21, #1966): the hub sends `decisions.vm_size` `{cpus, memory_mib, disk_gib}`; `VM_POOL_CPUS`, `VM_CPUS` and `VM_MEMORY_MIB` are not read.

### VM-15  Cordon and replace are operator state in the device store
- where: `src/agent_runner/vm/cli_cordon.py` `cmd_cordon` (45), `cmd_uncordon` (55); `src/agent_runner/vm/cli_replace.py` `cmd_replace` (107), `operator_vm` (77); `src/agent_runner/vm/records.py` `cordoned` (545); `src/agent_runner/vm/lifecycle.py` `replace_pass` (1518)
- names: `agent_runner.vm.cli_cordon:cmd_cordon`, `agent_runner.vm.cli_cordon:cmd_uncordon`, `agent_runner.vm.cli_replace:cmd_replace`, `agent_runner.vm.cli_replace:operator_vm`, `agent_runner.vm.records:CORDONED`, `agent_runner.vm.records:cordoned`, `agent_runner.vm.records:prune_cordons`, `agent_runner.vm.records:replace_requests`, `agent_runner.vm.lifecycle:VmManager.replace_pass`
- kind: local-state, admit, schedule
- decides: that a VM takes no new session and when it is replaced, from rows only this device holds (`runner.vm_cordon`, `runner.vm_replace_request`).
- inputs: operator command on the device.
- hub knows today: nothing (the placement log names `cordoned=`); the web shows the VM as usable.
- two devices differ: the hub prefers a VM (`vm_id_pref`) the device silently refuses.
- verdict: moves
- why: cordon and replace become orders in the hub's desired state (as `vm_switch` already is); the CLI asks the hub.
- adr538: none
- risk: medium
- since #5920 (2027-01-02, rule E-110, ADR-5880): a cordon keeps no session away any more, it is only shown; an order at the hub that closes one VM is still missing.

### VM-16  A VM whose restart failed is set aside locally
- where: `src/agent_runner/vm/lifecycle.py` `VmManager._restart_failed` (1249), `_set_aside` (1265), `_unless_aside` (1015), `_replacement_of_lost` (1025); `src/agent_runner/vm/records.py` `mark_broken` (497)
- names: `agent_runner.vm.lifecycle:VmManager._set_aside`, `agent_runner.vm.lifecycle:VmManager._restart_failed`, `agent_runner.vm.lifecycle:VmManager._unless_aside`, `agent_runner.vm.lifecycle:VmManager._replacement_of_lost`, `agent_runner.vm.lifecycle:VmManager._refuse_set_aside`, `agent_runner.vm.records:mark_broken`, `agent_runner.vm.records:broken`
- kind: local-state, fallback, admit
- decides: that such a VM never gets a session again, keeps its disk, and that the request goes on with another or a new VM.
- inputs: failure of `limactl start` or health; `runner.vm_broken`.
- hub knows today: nothing (the VM stays `stopped` in `vm_state`; a metric and an alert line exist on the device).
- two devices differ: the hub keeps naming the VM as preference; its sessions silently move at their next prompt.
- verdict: moves
- why: the device reports "restart failed, code"; the hub marks the VM unusable, shows it and orders the replacement.
- adr538: none
- risk: medium
- since #5920 (2027-01-02, rule E-110, ADR-5880): a request that names a VM set aside is refused (`vm_set_aside`) and goes on with no other VM; that the VM is set aside is still a fact the hub does not get on its own.

### VM-17  Operator root of the guest by a device setting
- where: `src/agent_runner/vm/pool.py` `VmEnv.guest_params` (317), `VmEnv.operator_root_stale` (342), `Pool.purge` (657), `Pool.take` (744)
- names: `agent_runner.vm.pool:VmSettings.operator_root`, `agent_runner.vm.pool:VmEnv.guest_params`, `agent_runner.vm.pool:VmEnv.operator_root_stale`, `agent_runner.vm.pool:operator_root_params`, `agent_runner.vm.pool:operator_root_booted`
- kind: local-state, policy-check
- decides: whether the runner account has root in every guest (`AGENT_RUNNER_GUEST_OPERATOR_ROOT`, default on for platform devices and off for own devices), and that a pool VM booted with the other value is deleted.
- inputs: device configuration, the instance's `lima.yaml`.
- hub knows today: nothing found in `src/agent_hub`.
- two devices differ: the same session runs in a VM with or without operator root depending on the device: a rights difference.
- verdict: moves
- why: the value comes from the hub per device; the fail-closed check of the booted value stays on the device as an interlock.
  Unsure: ADR-538 section 1 names `GUEST_OPERATOR_ROOT` as a setting that stays; listed because it is a device setting that changes rights across devices.
- adr538: none (ADR-538 section 1 keeps it)
- risk: high
- since WP-00 (2026-12-21, #1966): the hub sends `decisions.guest_operator_root` per device (true for platform devices, false for an organisation's, an override per device); `GUEST_OPERATOR_ROOT` is not read.

### VM-18  Tying a test task's VM to the task and deleting it after 300 s
- where: `src/agent_runner/vm/lifecycle.py` `VmManager._dedicated` (615), `dedicated_pass` (1616); `src/agent_runner/vm/records.py` `dedicated_done` (331)
- names: `agent_runner.vm.lifecycle:VmManager._dedicated`, `agent_runner.vm.lifecycle:VmManager.dedicated_pass`, `agent_runner.vm.lifecycle:DEDICATED_GRACE_S`, `agent_runner.vm.records:dedicated_done`
- kind: choose, schedule, threshold
- decides: which VM a session of a test workgroup gets, and that the VM is deleted once no session lives on it for 300 s.
- inputs: the hub's `vm_dedicated`, local session rows, clock.
- hub knows today: it sends the mark (`agent_hub/placement/service.py`, `agent_hub/sessions/device_state.py`) and sees the outcome.
- two devices differ: the device deletes on its local view of the task's sessions; a follow-up session arriving later finds its VM gone or kept.
- verdict: moves
- why: the hub knows when the task is closed and orders the deletion.
- adr538: none
- risk: low

### VM-19  Retry counts of clone and restart
- where: `src/agent_runner/vm/pool.py` `Provisioner.create` (538); `src/agent_runner/vm/lifecycle.py` `VmManager._start_assigned` (1288)
- names: `agent_runner.vm.pool:CLONE_ATTEMPTS`, `agent_runner.vm.pool:Provisioner.create`, `agent_runner.vm.lifecycle:VmManager._start_assigned`
- kind: retry-policy
- decides: one retry under a new name for a clone, one retry for a restart, then `vm_start_failed`.
- inputs: Lima errors.
- hub knows today: the final outcome; the count of failed starts is a device metric.
- two devices differ: little; a session waits twice as long on a device with a failing hypervisor.
- verdict: moves
- why: the hub decides whether to retry here or place elsewhere; the device reports each failure.
- adr538: none
- risk: low

### VM-20  Lima start gate and retry of host-agent failures
- where: `src/agent_runner/vm/lima.py` `Lima.start` (352), `starts_at_once` (114)
- names: `agent_runner.vm.lima:Lima.start`, `agent_runner.vm.lima:START_ATTEMPTS`, `agent_runner.vm.lima:START_PAUSE_S`, `agent_runner.vm.lima:START_REASONS`, `agent_runner.vm.lima:starts_at_once`, `agent_runner.vm.lima:_START_GATE`
- kind: retry-policy, threshold
- decides: at most one `limactl start` per CPU at once; three attempts when Lima's host agent came up late or exited.
- inputs: core count, Lima's stderr.
- hub knows today: nothing.
- two devices differ: only start latency.
- verdict: stays
- why: a mechanic of the device's own hypervisor (a known Lima race under load); unsure because it is a count of its own - it should be reported.
- adr538: none
- risk: low

### VM-21  Warm pool size and refill rule
- where: `src/agent_runner/vm/pool.py` `Pool.missing` (630), `Pool.refill` (666), `Pool.purge` (647); `src/agent_runner/vm/lifecycle.py` `VmManager.refill` (1604)
- names: `agent_runner.config:POOL_SIZE`, `agent_runner.vm.pool:MAX_PARALLEL_FILLS`, `agent_runner.vm.pool:Pool.missing`, `agent_runner.vm.pool:Pool.refill`, `agent_runner.vm.pool:Pool.purge`, `agent_runner.vm.lifecycle:VmManager.refill`
- kind: schedule, threshold, measure-decide
- decides: that every device keeps one warm VM (0 with `TEST_POOL_EMPTY`), fills at most two at once, only on idle CPU and into room nobody waits for, and deletes pool VMs of another golden or size.
- inputs: constant `POOL_SIZE`, CPU verdict, capacity, admission queue.
- hub knows today: the outcome (`pool_ready`).
- since ADR-1824 (2026-12-19): the hub decides whether the device keeps a warm VM at all; its `warm_pool` of the device state keeps none while the switch `warm_vm_pool` is off.
- two devices differ: a large and a small device hold the same one warm VM; demand known to the hub plays no part.
- verdict: moves
- why: the hub sends the wanted pool size per device; the device fills it.
- adr538: none
- risk: medium
- since WP-00 (2026-12-21, #1966): the hub sends `decisions.pool.session`; `POOL_SIZE` and `TEST_POOL_EMPTY` are gone from the device.

### VM-22  Which pool VM is taken, and pool before clone
- where: `src/agent_runner/vm/pool.py` `Pool.take` (730); `src/agent_runner/vm/records.py` `take_pool` (213); `src/agent_runner/vm/lifecycle.py` `_new_vm` (1134)
- names: `agent_runner.vm.pool:Pool.take`, `agent_runner.vm.pool:ASSIGN_TIMEOUT_S`, `agent_runner.vm.records:take_pool`, `agent_runner.vm.lifecycle:VmManager._new_vm`
- kind: choose, fallback
- decides: the oldest pool VM first; one that does not answer in 2 s is deleted and the next tried; without one, a clone.
- inputs: pool rows, guest answer.
- hub knows today: the outcome.
- two devices differ: nothing visible; pool VMs are neutral equal clones.
- verdict: stays
- why: how the device makes "a new VM from golden G" out of its own hypervisor; the order itself is the hub's (VM-09).
- adr538: none
- risk: low

### VM-23  Pool VM self-test
- where: `src/agent_runner/vm/pool.py` `Provisioner._selftest` (591)
- names: `agent_runner.vm.pool:Provisioner._selftest`, `agent_runner.vm.pool:SELFTEST_TIMEOUT_S`
- kind: policy-check
- decides: that a pool VM whose sandbox self-test fails or is missing after 300 s is deleted.
- inputs: the result file in the guest.
- hub knows today: nothing (a failed start counts in a device metric).
- two devices differ: nothing harmful.
- verdict: stays
- why: a safety interlock only the device can run on its own VM; it should report the failure.
- adr538: none
- risk: low

### VM-24  Idle stop of workgroup VMs
- where: `src/agent_runner/vm/lifecycle.py` `VmManager.idle_pass` (1642); `src/agent_runner/vm/tasks.py` `run_idle` (200)
- names: `agent_runner.vm.lifecycle:VmManager.idle_pass`, `agent_runner.vm.tasks:IDLE_INTERVAL_S`, `agent_runner.vm.pool:VmSettings.vm_idle_seconds`, `agent_runner.vm.records:usage`, `agent_runner.vm.records:ACTIVE_SESSION_STATES`
- kind: schedule, threshold
- decides: that a VM without active session is stopped after `AGENT_RUNNER_VM_IDLE_SECONDS` (default 1800), checked every 60 s; a VM of an older size as soon as it is empty.
- inputs: local session rows and timestamps, device setting, device clock.
- hub knows today: the outcome (`vm_state stopped`).
- two devices differ: VMs live for different times, with different cost and resume latency.
- verdict: moves
- why: the hub sends the idle time (or the stop order).
- adr538: none
- risk: medium
- since WP-00 (2026-12-21, #1966): the hub sends `decisions.idle.vm_s`; `VM_IDLE_SECONDS` is not read.

### VM-25  Health probe consequences
- where: `src/agent_runner/vm/lifecycle.py` `VmManager.health_pass` (2340), `_unhealthy` (2400), `handles_unhealthy` (2425), `_restart_unhealthy` (2431), `_left_stopped` (2452); `src/agent_runner/vm/tasks.py` (69)
- names: `agent_runner.vm.lifecycle:VmManager.health_pass`, `agent_runner.vm.lifecycle:VmManager._unhealthy`, `agent_runner.vm.lifecycle:VmManager.handles_unhealthy`, `agent_runner.vm.lifecycle:VmManager._restart_unhealthy`, `agent_runner.vm.lifecycle:VmManager._left_stopped`, `agent_runner.vm.lifecycle:UNHEALTHY_LIMIT`, `agent_runner.vm.tasks:HEALTH_INTERVAL_S`
- kind: measure-decide, retry-policy, local-state
- decides: after three failed probes (5 s apart) the VM's sessions are handed to the session area (SE-16: a suspended or resuming session is left as it is, every other one fails `guest_unreachable`) and the VM restarted once; a second time it is stopped; the sessions of a VM that does not run afterwards are handed over once more.
- inputs: guest health, in-memory counters `_failures`, `_recovered`, `_in_handling`.
- hub knows today: the outcomes (session failures, VM states).
- two devices differ: counters are lost at a restart; sessions are failed after 15 s here, later elsewhere.
- verdict: moves
- why: the probe and its report stay; the hub decides to fail sessions, restart or stop.
  Unsure: it may remain a rule on the device whose limits the hub sends, because of the 15 s reaction time.
- adr538: none
- risk: medium

### VM-26  A lost instance is rebuilt on the device's own initiative
- where: `src/agent_runner/vm/lifecycle.py` `VmManager._lost` (1503), `rebuild_pass` (1543), `_restart_failed` (1252)
- names: `agent_runner.vm.lifecycle:VmManager._lost`, `agent_runner.vm.lifecycle:VmManager.rebuild_pass`, `agent_runner.vm.lifecycle:InstanceLost`
- kind: fallback, schedule, local-state
- decides: that a fresh VM is made for the workgroup when its instance vanished, unless another VM exists; the list of VMs to rebuild is in memory.
  Since the ADR-093 addendum of 2026-12-22 no VM is made either when no session of the lost VM waits to continue (`vm.rebuild_unneeded`).
  A stopped VM whose instance is gone takes the same way within one `vm-pool` pass (`missing_pass`, ADR-093 addendum PR-4761).
- inputs: Lima's answer, in-memory `_rebuild`.
- hub knows today: the outcome (`deleted`, a new VM).
- two devices differ: after a restart the rebuild is forgotten.
  Until the ADR-093 addendum of 2026-12-22 a VM was also made when nobody needed it.
- verdict: moves
- why: the device reports the loss; the hub decides whether a successor is wanted.
- adr538: none
- risk: low

### VM-27  Hold of refused sessions kept in the device's queue
- where: `src/agent_runner/vm/lifecycle.py` `VmManager._refused` (1383), `ensure_vm` (494, 533)
- names: `agent_runner.vm.lifecycle:VmManager._refused`, `agent_runner.vm.lifecycle:VmManager.active`
- kind: schedule, local-state
- decides: that a refused session keeps its place and its RAM in the device's start queue while the hub places its next attempt.
- inputs: `agent_runner.admission` (outside this group).
- hub knows today: `memory_queued_mib`, `vms_queued` (it ranks a device with a queue after one without, `agent_hub/scheduler/core.py`).
- two devices differ: a device reserves room for a session the hub has meanwhile placed elsewhere.
- verdict: moves
- why: the queue of waiting starts belongs to the party that places; see Notes on `agent_runner.admission`.
- adr538: none
- risk: medium

### VM-28  Startup reconciliation with the hypervisor
- where: `src/agent_runner/vm/lifecycle.py` `VmManager.reconcile` (1739), `ensure_vm` (484)
- names: `agent_runner.vm.lifecycle:VmManager.reconcile`, `agent_runner.vm.lifecycle:RECONCILE_WAIT_S`
- kind: local-state, policy-check
- decides: rows without instance become `deleted`, half-made and non-running pool VMs and unknown `arp-` instances are deleted; a session start that waits 60 s for it fails.
- inputs: `limactl list`, `runner.vm`.
- hub knows today: the outcome (`vm_state`).
- two devices differ: nothing; it aligns records with facts.
- verdict: stays
- why: only the device can compare its records with its own hypervisor; it reports every change.
- adr538: none
- risk: low

### VM-29  The device's admission lock order and booking of a boot core
- where: `src/agent_runner/vm/lifecycle.py` `VmManager._slot` (1344-1355), `ensure_vm` (520-526)
- names: `agent_runner.vm.lifecycle:VmManager._slot`, `agent_runner.vm.lifecycle:_GATED`, `agent_runner.vm.lifecycle:VmManager.reserved`
- kind: estimate, local-state
- decides: that every start in flight counts as one busy core and one VM of RAM for the next admission.
- inputs: in-memory bookings.
- hub knows today: nothing directly.
- two devices differ: lost at restart only.
- verdict: removed
- why: needed only because the device admits (VM-05, VM-08); with hub admission the hub counts its own orders in flight.
  A device-side counter of running `limactl` calls stays as measurement.
- adr538: none
- risk: low

### VM-30  Which golden new VMs come from
- where: `src/agent_runner/vm/records.py` `ready_golden` (263); `src/agent_runner/vm/golden.py` `Builder.build` (515), `Builder.adopt` (768), `Builder.retire` (816), `load_source` (196); `src/agent_runner/vm/cli.py` `cmd_build` (140)
- names: `agent_runner.vm.records:ready_golden`, `agent_runner.vm.golden:ready_golden`, `agent_runner.vm.golden:Builder.build`, `agent_runner.vm.golden:Builder.adopt`, `agent_runner.vm.golden:Builder.retire`, `agent_runner.vm.golden:load_source`, `agent_runner.vm.golden:Builder._version`, `agent_runner.vm.cli:cmd_build`, `agent_runner.vm.cli:cmd_retire`, `agent_runner.vm.cli:cmd_adopt`
- kind: choose, local-state
- decides: the newest locally built `ready` golden is the one for all new VMs; its content (the pinned agent CLI version, guest version, image digest) comes from the release installed on the device or from `AGENT_RUNNER_GOLDEN_TEMPLATE`; an operator's local build or retire changes it.
- inputs: the installed tree (`images/versions.json`), `runner.golden`, operator commands.
- hub knows today: the outcome (`golden_version` per VM in `vm_state`, and `golden_built_at` in the upgrade status).
- two devices differ: devices on different releases give sessions different guests and agent CLI versions; an operation type exists on one device and is `unknown_type` on the other.
- verdict: moves
- why: the hub names the wanted golden (release) per device and orders build and switch; the device builds and reports.
- adr538: none (P3 and P6 depend on the guest stand of the golden)
- risk: high

### VM-31  Golden and pool of an own device only on demand
- where: `src/agent_runner/vm/on_demand.py` `OnDemand.want` (61), `OnDemand.clean_pass` (69); `src/agent_runner/vm/demand.py` `mark` (23); `src/agent_runner/vm/tasks.py` `build_manager` (132-135), `start_build` (139)
- names: `agent_runner.vm.on_demand:OnDemand.want`, `agent_runner.vm.on_demand:OnDemand.clean_pass`, `agent_runner.vm.on_demand:OnDemand.is_wanted`, `agent_runner.vm.demand:MARKER`, `agent_runner.vm.demand:wanted`, `agent_runner.vm.demand:mark`, `agent_runner.vm.tasks:start_build`, `agent_runner.vm.lifecycle:VmManager._want_golden`
- kind: schedule, local-state, measure-decide
- decides: by the device kind `org` and a marker file whether a golden is built at all, when the build starts, and that pool VMs and goldens nobody asked for are deleted.
- inputs: identity kind, file `<home>/golden-wanted`, counts of local sessions and VMs.
- hub knows today: nothing of the marker; it sees room reported or not (VM-04).
- two devices differ: only devices of an organization; a lost marker deletes a golden that is wanted.
- verdict: moves
- why: the hub knows whether it will place VM sessions there and orders the build or the clean-up.
- adr538: none
- risk: low

### VM-32  The switch of workgroup VMs to the newest golden
- where: `src/agent_runner/vm/golden_switch.py` `judge` (188), `GoldenSwitch.run_pass` (249), `GoldenSwitch._switch` (337), `_pause` (425), `_release` (431), `_replace` (474); `src/agent_runner/vm/lifecycle.py` `replacement` (1143)
- names: `agent_runner.vm.golden_switch:judge`, `agent_runner.vm.golden_switch:Verdict.blocking`, `agent_runner.vm.golden_switch:GoldenSwitch.run_pass`, `agent_runner.vm.golden_switch:GoldenSwitch._visit`, `agent_runner.vm.golden_switch:GoldenSwitch._switch`, `agent_runner.vm.golden_switch:GoldenSwitch._pause`, `agent_runner.vm.golden_switch:GoldenSwitch._release`,
  `agent_runner.vm.golden_switch:GoldenSwitch._replace`, `agent_runner.vm.golden_switch:GoldenSwitch.replace`, `agent_runner.vm.golden_switch:SESSION_HOLDS`, `agent_runner.vm.golden_switch:REFRESHABLE`, `agent_runner.vm.golden_switch:STAYING`, `agent_runner.vm.golden_switch:RESTING_PARENT`, `agent_runner.vm.lifecycle:VmManager.replacement`, `agent_runner.vm.lifecycle:VmManager._movable`
- kind: schedule, choose, admit, policy-check
- decides: which outdated VM moves when; that idle main sessions are paused for it, that resting subagents are ended, that a stopped VM is started for fresh checkpoints, and the order (requested VMs first, then by ID).
  Since the ADR-093 addendum of 2026-12-22 also that a VM without paused sessions gets no successor and that the successor is left stopped.
- inputs: local session states, the retire hooks' checkpoint judgement, the hub's `vm_switch` request list.
- hub knows today: it sends requests and receives the status with holds (`agent_hub/vmswitch/service.py`, `agent_hub/vmswitch/device_state.py`); the rules and the unrequested switches are the device's.
- two devices differ: sessions are paused and subagents ended at different moments; a hub that shows "waiting" cannot say why another device already switched.
- verdict: moves
- why: the hub knows the session states and decides per VM: switch now, pause these sessions, end these children; the device carries out the steps and reports checkpoint facts.
- adr538: none (P7 changes who holds the checkpoints)
- risk: high

### VM-33  Sessions moved without their state (`forced`, `outgrown`)
- where: `src/agent_runner/vm/golden_switch.py` `GoldenSwitch.forced` (302), `GoldenSwitch.outgrown` (316), `covered` (332); `src/agent_runner/vm/reconcile.py` `step` (25)
- names: `agent_runner.vm.golden_switch:GoldenSwitch.forced`, `agent_runner.vm.golden_switch:GoldenSwitch.outgrown`, `agent_runner.vm.golden_switch:GoldenSwitch.covered`, `agent_runner.vm.golden_switch:FORCEABLE`, `agent_runner.vm.reconcile:step`, `agent_runner.vm.reconcile:IMPOSSIBLE_VERSION`, `agent_runner.vm.records:hold_reported`, `agent_runner.vm.records:request_time`
- kind: policy-check, fallback, local-state
- decides: that a session continues without the state of its old VM - when a request by hand came after the hold was reported, or by itself when the guest is below the runner's minimum and an older checkpoint exists.
- inputs: `runner.golden_switch_hold.reported_at`, request times, the hub's `vm_upgrade_version`, VM-38.
- hub knows today: it shows the hold and `checkpoint_at`; the device decides which request covers which hold, and `outgrown` happens without any request.
- two devices differ: work since the last checkpoint is dropped on one device and kept waiting on another.
- verdict: moves
- why: the hub names exactly the sessions that may move without state.
- adr538: none
- risk: high

### VM-34  Retry schedule and attempt counters of the switch
- where: `src/agent_runner/vm/golden_switch.py` `retry_delay` (131), `_held` (438), `_refresh` (457), `_failed` (495), `_still_free` (406-411)
- names: `agent_runner.vm.golden_switch:retry_delay`, `agent_runner.vm.golden_switch:RETRY_BASE_S`, `agent_runner.vm.golden_switch:RETRY_CAP_S`, `agent_runner.vm.golden_switch:MAX_REFRESHES`, `agent_runner.vm.golden_switch:MAX_UNREAD`, `agent_runner.vm.golden_switch:GoldenSwitch._held`, `agent_runner.vm.golden_switch:GoldenSwitch._refresh`, `agent_runner.vm.golden_switch:GoldenSwitch._failed`,
  `agent_runner.vm.records:put_attempt`, `agent_runner.vm.records:take_requests`
- kind: retry-policy, threshold, local-state
- decides: 5 min doubling to 1 h between attempts, at most three starts for fresh checkpoints, and that after three unreadable passes the VM is stopped on the store's judgement alone.
- inputs: `runner.golden_switch_attempt`, device clock.
- hub knows today: a hold reason `capacity` or `switch_failed`; not the schedule.
- two devices differ: a VM stays outdated for different times.
- verdict: moves
- why: with VM-32 the hub schedules the attempts.
- adr538: none
- risk: medium

### VM-35  Last check before the stop: no agent of a live session runs
- where: `src/agent_runner/vm/golden_switch.py` `GoldenSwitch._still_free` (389); `src/agent_runner/vm/lifecycle.py` `VmManager.active_agents` (445)
- names: `agent_runner.vm.golden_switch:GoldenSwitch._still_free`, `agent_runner.vm.lifecycle:VmManager.active_agents`, `agent_runner.vm.lifecycle:AGENT_PROBE_TIMEOUT_S`
- kind: measure-decide
- decides: that a VM in which an agent unit of a live session runs is not stopped.
- inputs: `systemctl list-units` in the VM.
- hub knows today: the outcome (`waiting`, `session_active`).
- two devices differ: nothing harmful.
- verdict: stays
- why: a last-line interlock on the device's own VM that protects working sessions and reports; its override after `MAX_UNREAD` is in VM-34.
- adr538: none
- risk: low

### VM-36  Which golden images are kept on disk
- where: `src/agent_runner/vm/golden_cleanup.py` `GoldenCleanup.run_pass` (61), `GoldenCleanup.unused` (80)
- names: `agent_runner.vm.golden_cleanup:GoldenCleanup.run_pass`, `agent_runner.vm.golden_cleanup:GoldenCleanup.unused`, `agent_runner.vm.golden_cleanup:INTERVAL_S`, `agent_runner.vm.guest_stand:newest_first`
- kind: schedule, choose
- decides: every 10 min the retired goldens no VM uses are deleted, each once two passes found it so.
- inputs: `runner.golden`, `runner.vm`, the build lock.
- hub knows today: nothing.
- two devices differ: one device still holds a golden an idle VM uses and another does not.
- verdict: moves
- why: which goldens a device holds follows VM-30 (the hub names the wanted and the fallback golden); the deletion itself is carried out locally.
  Unsure: could stay as disk housekeeping.
- adr538: none
- risk: low

### VM-37  Intervals of the VM passes
- where: `src/agent_runner/vm/tasks.py` `run_pool` (181), constants (50-52)
- names: `agent_runner.vm.tasks:POOL_INTERVAL_S`, `agent_runner.vm.tasks:run_pool`, `agent_runner.vm.tasks:run_idle`
- kind: schedule
- decides: that refill, switch, clean-up, test-VM deletion, replace and rebuild run every 60 s and after each assignment, in this order.
- inputs: device clock.
- hub knows today: nothing.
- two devices differ: timing only.
- verdict: removed
- why: the passes exist because the device decides VM-18, VM-21, VM-26, VM-32, VM-36 itself; with hub orders only a loop that carries out and reports is left.
- adr538: none
- risk: low

### VM-38  Minimum guest version excludes VMs from placement
- where: `src/agent_runner/vm/guest_stand.py` `Stand.unsupported` (69), `Stand.enforced` (65), `below` (48); `src/agent_runner/vm/lifecycle.py` `VmManager._supported` (1038)
- names: `agent_runner.vm.guest_stand:MIN_GUEST`, `agent_runner.vm.guest_stand:below`, `agent_runner.vm.guest_stand:Stand.enforced`, `agent_runner.vm.guest_stand:Stand.unsupported`, `agent_runner.vm.lifecycle:VmManager._supported`
- kind: policy-check, admit
- decides: that no session starts or resumes on a VM whose guest is below the runner's built-in minimum, but only while this device's newest golden reaches the minimum.
- inputs: a constant of the runner release, `runner.golden.guest_version`.
- hub knows today: nothing of the rule (a log line `vm.guest_unsupported`).
- two devices differ: with different runner releases the same VM generation is usable on one device and excluded on the other.
- verdict: moves
- why: the hub knows runner and guest versions and decides which VMs are usable; ADR-538 P3 raises this minimum, so its rollout depends on this item.
- adr538: none (used by P3 and P6, not moved)
- risk: medium

### VM-39  A VM goes away although its final checkpoints did not finish
- where: `src/agent_runner/vm/extensions.py` `Retire.flush` (115), `Retire.checkpoints` (141), `Retire.pending` (132)
- names: `agent_runner.vm.extensions:FLUSH_WAIT_S`, `agent_runner.vm.extensions:Retire.flush`, `agent_runner.vm.extensions:Retire.checkpoints`, `agent_runner.vm.extensions:Retire.pending`, `agent_runner.vm.extensions:MISSING`
- kind: threshold, fallback, policy-check
- decides: that the retire hooks get 120 s together and the VM is stopped or deleted in either case; that a session no hook vouches for is held; that a failing hook counts as "nothing pending".
- inputs: the hooks of other areas (contexts, prompts, subagents).
- hub knows today: nothing (log lines `vm.retire_timeout`, `vm.retire_failed`).
- two devices differ: a slow device loses the last state of a session at an idle stop, a fast one does not.
- verdict: moves
- why: whether a VM may stop without a finished checkpoint is the hub's decision; the device reports "checkpoint not finished in time".
- adr538: none (P7 touches the checkpoints)
- risk: medium

### VM-40  Acceptance checks of a golden build
- where: `src/agent_runner/vm/golden.py` `Builder._provision_and_check` (606), `Builder._smoke` (684), `Builder._wait_healthy` (737); `src/agent_runner/vm/lima.py` `Lima.check_version` (327)
- names: `agent_runner.vm.golden:MIN_LANDLOCK_ABI`, `agent_runner.vm.golden:Builder._smoke`, `agent_runner.vm.golden:Builder._wait_healthy`, `agent_runner.vm.golden:BUILD_LOCK`, `agent_runner.vm.lima:MIN_VERSION`
- kind: policy-check
- decides: that a build is refused for Lima < 2.3.0, Landlock ABI < 4, an agent CLI version other than the pin, automatic updates on, or a failed self-test or TUI start.
- inputs: the build VM itself.
- hub knows today: nothing of a failed build.
- two devices differ: a device whose kernel fails has no golden; visible only as no capacity.
- verdict: stays
- why: only the device can test what its hypervisor and kernel produce; it refuses loudly.
  The result should be reported to the hub.
- adr538: none
- risk: low

### VM-41  Which box a `mac.request` gets
- where: `src/agent_runner/mac/records.py` `allocate` (170)
- names: `agent_runner.mac.records:allocate`
- kind: choose
- decides: the free box added first, whatever its model, chip or memory.
- inputs: `runner.mac_box`.
- hub knows today: the counters `macs_total/free/assigned/erasing` only; the result names the box.
- two devices differ: a task gets a small or a large Mac by the order in which an operator added boxes.
- verdict: moves
- why: the hub knows the stock (VM-55) and chooses the box for the request.
- adr538: none
- risk: medium

### VM-42  Waiting queue for a free Mac
- where: `src/agent_runner/mac/manager.py` `Macs._wait_for_box` (236), `_wait_reason` (266)
- names: `agent_runner.mac.manager:Macs._wait_for_box`, `agent_runner.mac.manager:Macs.queue`, `agent_runner.mac.manager:QUEUE_POLL`, `agent_runner.mac.manager:Settings.queue_seconds`, `agent_runner.mac.manager:Macs._wait_reason`
- kind: schedule, local-state, threshold
- decides: FIFO order of waiting requests in memory, a poll every 5 s and a time-out after `AGENT_RUNNER_MAC_QUEUE_SECONDS` (default 3600).
- inputs: in-memory list, device setting.
- hub knows today: `mac.state waiting` events with the position.
- two devices differ: the queue is lost at a restart; each device has its own queue, so a request waits here while a box is free elsewhere.
- verdict: moves
- why: the hub queues requests over all devices with a stock.
- adr538: none
- risk: medium
- since WP-00 (2026-12-21, #1966): the hub sends `decisions.queue.mac_s`; `MAC_QUEUE_SECONDS` is not read.

### VM-43  Defaults of scope and duration of a dedicated Mac
- where: `src/agent_runner/mac/manager.py` `Macs.request` (167-187), `Macs.release` (303)
- names: `agent_runner.mac.manager:DEFAULT_DURATION_MINUTES`, `agent_runner.mac.manager:Macs.request`, `agent_runner.mac.manager:Macs.release`
- kind: fallback, policy-check
- decides: 240 minutes when the operation names none; scope `task`, but always `session` for a subagent; a repeated request extends `until`.
- inputs: operation parameters, the session's parent.
- hub knows today: the parameters it accepted and the result; the defaults are also described in the operation contract (not checked in `src/agent_hub`).
- two devices differ: a different release bills another default duration.
- verdict: moves
- why: the hub fills the defaults and the scope rule and sends complete parameters.
- adr538: none
- risk: medium

### VM-44  Credit rule applied on the device
- where: `src/agent_runner/mac/service.py` `macs_for` (147-149); `src/agent_runner/mac/manager.py` `Macs.request` (188), `idle_pass` (591); `src/agent_runner/mac/reconcile.py` `step` (20-22)
- names: `agent_runner.mac.manager:Deps.exhausted`, `agent_runner.mac.manager:NO_CREDIT`, `agent_runner.mac.reconcile:step`
- kind: admit, policy-check
- decides: that a request is refused and an assigned Mac released (and its box erased) when the organization's credit is used up - only on a device of kind `platform`.
- inputs: the hub's desired state (`billing.state.exhausted`), the device kind.
- hub knows today: it computes the credit state (`agent_hub/billing/credit`, used by `agent_hub/scheduler/load.py`); the consequence for Macs is the device's.
- two devices differ: the rule "platform only" and its timing sit on each device; a stale desired state erases a box late or early.
- verdict: moves
- why: the hub refuses the operation and orders the release explicitly.
- adr538: none
- risk: high

### VM-45  Release of a Mac for expiry, idleness or a lost box
- where: `src/agent_runner/mac/manager.py` `Macs.idle_pass` (584); `src/agent_runner/mac/tasks.py` `run_mac` (18)
- names: `agent_runner.mac.manager:Macs.idle_pass`, `agent_runner.mac.manager:Settings.idle_seconds`, `agent_runner.mac.manager:Settings.lost_seconds`, `agent_runner.mac.manager:Macs.last_call`, `agent_runner.mac.manager:Macs.lost`, `agent_runner.mac.tasks:INTERVAL`
- kind: schedule, threshold, measure-decide, local-state
- decides: every 30 s: release at `until`, after `MAC_IDLE_SECONDS` (3600) without call and running job, or after `MAC_LOST_SECONDS` (300) unreachable; every release erases the box.
- inputs: device settings, device clock, in-memory `last_call` and `lost`, the box's job list.
- hub knows today: the outcome (`mac.state released` with the reason).
- two devices differ: other settings end and erase a task's Mac at different times; a restart forgets `last_call`.
- verdict: moves
- why: the device reports last use, running jobs and reachability; the hub decides the release (the work on the box is lost with it).
- adr538: none
- risk: high
- since WP-00 (2026-12-21, #1966): the hub sends `decisions.idle.mac_s` and `decisions.idle.mac_lost_s`; the two settings are not read.

### VM-46  Release when the session or task ended "on this device"
- where: `src/agent_runner/mac/manager.py` `Macs.session_ended` (615), `Macs.reconcile` (636), `_held` (647); `src/agent_runner/mac/session_state.py` `observe` (22); `src/agent_runner/mac/records.py` `task_active` (272)
- names: `agent_runner.mac.manager:Macs.session_ended`, `agent_runner.mac.manager:Macs.close_task`, `agent_runner.mac.manager:Macs.reconcile`, `agent_runner.mac.manager:Macs._held`, `agent_runner.mac.session_state:observe`, `agent_runner.mac.records:session_active`, `agent_runner.mac.records:task_active`
- kind: admit, schedule, measure-decide
- decides: that a task Mac is released and erased when no other session of the task is active in the local store, at a session's end and after a restart.
- inputs: `runner.session` of this device only, the hub's closed-task list.
- hub knows today: the outcome; it knows the task's sessions on all devices, the device does not.
- two devices differ: a task whose other session runs on another device loses its Mac and everything on it.
- verdict: moves
- why: the hub knows whether the task still lives and orders the release; `close_task` already carries out such an order.
- adr538: none
- risk: high

### VM-47  Which Mac a tool call with `target: "mac"` reaches
- where: `src/agent_runner/mac/manager.py` `Macs.mac_of` (794), `Macs.call` (763)
- names: `agent_runner.mac.manager:Macs.call`
- kind: choose, policy-check
- decides: that a tool call with `target: "mac"` is resolved from the session that carried it, never from its arguments.
- inputs: local session row, `runner.mac`.
- hub knows today: nothing of the resolution.
- two devices differ: only by release.
- verdict: stays
- why: resolving from the carrying session protects a box from a forged call (a check that protects the device).
  The rule which session may use which Mac was split off as RV-04 by Review 2.
- adr538: none (the content of `mac.*` is outside P7)
- risk: low

### VM-48  Erase method and the fall-back from MDM to DFU restore
- where: `src/agent_runner/mac/manager.py` `Macs._start_erase` (344), `_fall_back` (378), `_prepare` (274), `erase_pass` (397); `src/agent_runner/mac/service.py` `build_erasers` (51)
- names: `agent_runner.mac.manager:Macs._start_erase`, `agent_runner.mac.manager:Macs._fall_back`, `agent_runner.mac.manager:Macs._method`, `agent_runner.mac.manager:Macs.erase_pass`, `agent_runner.mac.manager:Macs._prepare`, `agent_runner.mac.service:build_erasers`
- kind: fallback, choose
- decides: the box's own method first; a failed MDM erase of a cabled box becomes a DFU restore; a box that cannot be prepared is erased at once.
- inputs: `box.erase_method`, `box.ecid`, the eraser's status.
- hub knows today: counters only.
- two devices differ: only devices with a stock.
- verdict: moves
- why: ADR-538 P4 moves every MDM call to the central executor, so the decision "MDM failed, now restore" must be taken there too; the DFU restore itself stays on the controller (cable).
- adr538: P4 (the MDM calls; the fall-back decision is not named there)
- risk: medium

### VM-49  Verification before a box is free again
- where: `src/agent_runner/mac/manager.py` `Macs.verify` (450), `Macs.ready` (524), `_await_confirmation` (502); `src/agent_runner/mac/records.py` `erased_since_use` (336)
- names: `agent_runner.mac.manager:Macs.verify`, `agent_runner.mac.manager:Macs.ready`, `agent_runner.mac.manager:Macs._ask_mdm`, `agent_runner.mac.manager:Macs._await_confirmation`, `agent_runner.mac.records:erased_since_use`, `agent_runner.mac.box:fingerprint`
- kind: policy-check
- decides: a box becomes `free` only with a new host key the operator confirmed, a new generation, no account but the controller's, no `/workspace`, the helper present, screen sharing on loopback, and an erase its source confirmed since the last task.
- inputs: SSH probe of the box, the operator's fingerprint, `runner.mac_erase`.
- hub knows today: counters only (`macs_erasing`).
- two devices differ: nothing harmful; a failing box stays out of the stock.
- verdict: stays
- why: a safety check for the next tenant that only the controller on the private link can make, and it refuses with the reason; the result should be reported per box.
- adr538: P4 for `_ask_mdm` (the MDM status comes from the central executor)
- risk: low

### VM-50  MDM erase follow-up and its limits
- where: `src/agent_runner/mac/mdm.py` `MdmEraser.start` (306), `MdmEraser.after_erase` (337), `_enrolling` (352), `_package` (360), `EnrollmentSettings` (64)
- names: `agent_runner.mac.mdm:MdmEraser`, `agent_runner.mac.mdm:CommandMdm`, `agent_runner.mac.mdm:ENROLL_TIMEOUT`, `agent_runner.mac.mdm:AGENT_PACKAGE`, `agent_runner.mac.mdm:EnrollmentSettings`, `agent_runner.mac.mdm:ANSWER_TIMEOUT`
- kind: threshold, policy-check, schedule
- decides: the steps and failures of an MDM erase (Activation Lock, `EraseDevice`, re-enrollment within 2 h, the agent package).
- inputs: the operator's MDM connector (`MAC_MDM_COMMAND`).
- hub knows today: nothing.
- two devices differ: only devices with a stock.
- verdict: moves
- why: already planned: the central executor makes every MDM call and runs this follow-up.
- adr538: P4
- risk: low

### VM-51  DFU restore from the controller
- where: `src/agent_runner/mac/restore.py` `DfuRestore.start` (99), `DfuRestore.status` (116), `_restoring` (129)
- names: `agent_runner.mac.restore:DfuRestore`, `agent_runner.mac.restore:DFU_WAIT`, `agent_runner.mac.restore:DFU_POLL`, `agent_runner.mac.restore:RESTORE_TIMEOUT`, `agent_runner.mac.restore:Handover`
- kind: retry-policy, threshold
- decides: waits 90 s for the ECID, ends a restore after 2 h, and starts a restore again that was lost in a restart.
- inputs: `macvdmtool`, `cfgutil`, in-memory process table.
- hub knows today: nothing.
- two devices differ: only devices with a stock.
- verdict: stays
- why: only the controller has the cable to the box's DFU port; the limits are those of this hardware step.
  Its MDM follow-up (`follow`) moves with VM-50.
- adr538: P4 keeps the restore on the controller
- risk: low

### VM-52  Who may request `mac.restore`
- where: `src/agent_runner/mac/requests.py` `restore` (34-38)
- names: `agent_runner.mac.requests:restore`, `agent_runner.config:Config.mac_operators`
- kind: policy-check, local-state
- decides: that only the users of `AGENT_RUNNER_MAC_OPERATORS` of this device may ask for a DFU restore.
- inputs: device setting, the request's verified user.
- hub knows today: the request kind (`agent_hub/requests/store.py`, migration `0056_mac_restore.sql`); the list of allowed users is not at the hub.
- two devices differ: a person is an operator on one device and refused on another; nobody sees the list centrally.
- verdict: moves
- why: the right belongs to the platform's roles; the hub refuses before it routes.
  The device may keep a check of a hub-signed grant as zero-trust protection.
- adr538: none
- risk: high

### VM-53  How a Mac's runtime is split among sessions
- where: `src/agent_runner/mac/billing_vms.py` `macs` (19)
- names: `agent_runner.mac.billing_vms:macs`, `agent_runner.mac.billing_vms:VM_KIND`, `agent_runner.mac.billing_vms:SIZE`
- kind: choose, estimate
- decides: that a task Mac is borne evenly by the task's sessions in a holding state on this device, else by the requesting session; the erase is not billed.
- inputs: local `runner.mac` and `runner.session`.
- hub knows today: the metered result (through `agent_runner.billing.meter`, outside this group).
- two devices differ: sessions of the task on another device bear nothing; the attribution of cost depends on where sessions run.
- verdict: moves
- why: the device reports "Mac X assigned from t1 to t2 for task T"; the hub attributes and prices.
- adr538: none
- risk: high

### VM-54  Who may open a screen (`vnc.open`)
- where: `src/agent_runner/vnc/requests.py` `vnc_open` (212), `session_offer` (108); `src/agent_runner/mac/screen.py` `mac_offer` (90); `src/agent_runner/vnc/screens.py` `Screens.find` (49); `src/agent_runner/workvm/requests.py` `session_of` (the same right for the steps of `browser.operate`, ADR-5285)
- names: `agent_runner.vnc.requests:vnc_open`, `agent_runner.vnc.requests:session_offer`, `agent_runner.mac.screen:mac_offer`, `agent_runner.vnc.screens:Screens.find`
- kind: policy-check
- decides: that only the owner of the session's task, or an active agent of that owner (ADR-106 section 3b), gets a screen.
- inputs: the request's verified requester and user, the local session row's owner.
- hub knows today: it decides the same thing for the agent's end of the tunnel (`agent_hub/vnc/routes.py`).
- two devices differ: nothing harmful; the device can only refuse more.
- verdict: stays
- why: a check that protects the sandbox from an untrusted hub (the hub relays the tunnel and must not be able to open a screen for someone else).
- adr538: P1/P2 route kind `login` to the central executor (login scope removed from runners with P6); P7 seals the tunnel key of kind `session` to the guest
- risk: low

### VM-55  The stock of dedicated Macs is operator state of the device
- where: `src/agent_runner/mac/cli.py` `cmd_add` (118), `cmd_erase` (156), `cmd_retire` (161), `cmd_restore` (166), `cmd_ready` (150); `src/agent_runner/mac/manager.py` `Macs.retire` (570), `Macs.erase` (558)
- names: `agent_runner.mac.cli:cmd_add`, `agent_runner.mac.cli:cmd_retire`, `agent_runner.mac.cli:cmd_erase`, `agent_runner.mac.cli:cmd_restore`, `agent_runner.mac.cli:cmd_ready`, `agent_runner.mac.manager:Macs.retire`, `agent_runner.mac.manager:Macs.erase`, `agent_runner.mac.manager:Macs.restore`
- kind: local-state
- decides: which boxes exist, with which model, chip, CPUs, memory and erase method (typed by the operator), and when one is erased or retired.
- inputs: operator commands on the controller.
- hub knows today: four counters; no box, no specification.
- two devices differ: the hub cannot choose a box (VM-41) or tell a user what Mac exists.
- verdict: moves
- why: the stock becomes a record of the platform; the controller reports what it measures (host key, generation, reachability) and carries out erase and retire on order.
  `mac ready --host-key` stays a local act of the operator at the box (VM-49).
- adr538: P4 (`mac devices` asks the central executor)
- risk: medium

### VM-56  Time limits of a screen connection
- where: `src/agent_runner/vnc/requests.py` `VncOptions` (61), `serve` (159), `_join` (188)
- names: `agent_runner.vnc.requests:IDLE_SECONDS`, `agent_runner.vnc.requests:PAIR_SECONDS`, `agent_runner.vnc.requests:CHECK_SECONDS`, `agent_runner.vnc.requests:VncOptions`
- kind: threshold
- decides: a connection ends after 900 s without input (the request's whole time), 120 s without a client, and the offer is rechecked every 5 s.
- inputs: constants.
- hub knows today: `idle_seconds` passes through it sealed to the client; the hub itself cannot read it.
- two devices differ: by release only.
- verdict: moves
- why: how long a person's screen stays open is a platform setting the hub sends with the request.
  Low priority.
- adr538: none
- risk: low

### VM-57  Thread alarm of the daemon
- where: `src/agent_runner/threads.py` `Watch.check` (125)
- names: `agent_runner.threads:ALERT_THREADS`, `agent_runner.threads:REARM_THREADS`, `agent_runner.threads:Watch`
- kind: threshold, measure-decide
- decides: that an alert line is written above 2048 threads and re-armed below 1536.
- inputs: the process's thread count.
- hub knows today: nothing; the metric `agent_runner_process_threads` goes to monitoring, where the alert `agent-runner-threads-high` exists.
- two devices differ: nothing; it only writes a log line.
- verdict: removed
- why: the central alert rule on the exported metric does the same; the measurement (`count`) and `exhausted` stay.
- adr538: none
- risk: low

### VM-59  Last physical check of the disk before a VM
- where: `src/agent_runner/vm/diskfit.py` `Figures.room_mib`, `reserve_mib`, `start_gib`; `src/agent_runner/vm/pool.py` `Pool.disk_room_mib`
- names: `agent_runner.vm.diskfit:RESERVE_DIVISOR`, `agent_runner.vm.diskfit:RESERVE_MIN_MIB`, `agent_runner.vm.diskfit:START_GIB`
- kind: threshold
- decides: that a VM whose start does not fit into the measured free space less the reserve is not made.
- inputs: the measured free space and size of the container, the VMs being made.
- hub knows today: all of it; it places by the same formula with the same constants (`agent_hub.scheduler.diskroom`), and a test keeps both equal.
- two devices differ: no, the constants are part of the release.
- verdict: stays
- why: the physical refusal of VM-05 (no disk): the figures may have changed since the heartbeat the hub placed by, and a full container ends every VM on it (ADR-539, ADR-2928).
- adr538: none
- risk: low

### VM-60  How long a start waits behind others on its device
- where: `src/agent_runner/vm/lifecycle.py` `VmManager._turn`, `VmManager._room_turn`, `VmManager._join`
- names: `agent_runner.vm.lifecycle:LOCK_WAIT_S`, `agent_runner.vm.lifecycle:JOIN_WAIT_S`
- kind: threshold
- decides: that a start the hub places again waits 30 s at most for its turn and is then refused visibly, and that a start waits 30 s at most for a VM another start of its workgroup is making before it makes its own.
- inputs: the order of the starts inside the daemon.
- hub knows today: the refusal (`capacity_exhausted`), after which it places the session elsewhere.
- two devices differ: no, the constants are part of the release.
- verdict: stays
- why: the order inside the process is seen only there; the bound ends the wait so that the hub decides again (ADR-2928).
- adr538: none
- risk: low
- since #5920 (2027-01-02, rule E-110, ADR-5880): `JOIN_WAIT_S` is removed: a start waits for the VM it is named and makes no own one instead.

## Notes

All 54 files of the group were read completely.
Hub files named above were located by search in `src/agent_hub`, not read in full.

**Remarks on modules without an item of their own.**

- `vm/pool.py`: health and self-test polls and their timeouts are execution mechanics of the device's own hypervisor.
- `vm/lifecycle.py`: `delete_workgroup` carries out a hub trigger and is no item.
- `vm/reconcile.py`: hands the hub's `vm_switch` to the switch and sets `hub_reads_status`/`hub_reads_impossible`, which feed `forced` (VM-33).
- `vm/heartbeat.py`: reports only; the shaping of the report is VM-03 and VM-04.
- `vm/guest_stand.py`: `golden_uses` and `allocated_bytes` are status figures.
- `vm/lima.py`: operation timeouts, prefix ownership and the removal of a partial clone are hypervisor mechanics.
- `vm/records.py`: its SQL carries the rules of the items listed for it; `TokenStore` holds no decision.
- `vm/cli_pool.py`: recomputes VM-01 without measurement for display only.
- `mac/box.py`: strict host-key checking and closed answers are zero-trust checks and stay.
- `guestlink/reader.py`: `JournalRewound` is an integrity refusal towards the guest and stays.
- `procmem.py`: measures only; its consumer `selfcheck.check.RESTART_MEMORY_BYTES` is outside this group.

**The centre of this group is placement.**
VM-01, VM-03, VM-05, VM-08, VM-09, VM-10, VM-12 and VM-14 are one decision cut into pieces: the hub chooses the device (`agent_hub/scheduler/core.py`) from heartbeat counters, then the device chooses or refuses the VM by rules the hub does not know.
They should be one work package with this order:

1. The device reports raw facts per host and per VM (measured RAM, load, per-VM room figures, golden, size, cordon, broken).
2. The hub decides and sends a complete order (VM id or "new VM of size S from golden G", with a mark when it must be taken).
3. The device-side rules are removed and only physical refusals remain.

**Dependency outside this group: `src/agent_runner/admission.py`.**
It holds the CPU verdict (`cpu_ok`, `cpu_within`, `cpu_load_max`, `START_S`), the start queue and its order ("fewest active first", `ahead_mib`, `refused`, `reserving`).
VM-03, VM-05, VM-07, VM-08, VM-21, VM-27 and VM-29 call it and cannot move without it.
The same holds for `agent_runner.workvm` (`RECLAIM`, the pressure pass) in VM-06.

**Per-VM room needs a fresh measurement (VM-12).**
Today it is measured right before each placement under the workgroup lock.
A hub decision needs either a measurement the hub requests at placement time or per-VM figures in the heartbeat that are fresh enough; VM-13 then falls away because the hub counts its own placements in flight.

**Decided on both sides today:**

- the capacity warning: `Capacity.capacity_low` on the device and `LOW_DIVISOR` in `agent_hub/scheduler/core.py`;
- the refusal and its retry: VM-07 and VM-08 on the device, `AGENT_HUB_REFUSAL_HOLD_SECONDS` in `agent_hub/scheduler/settings.py`;
- who gets a screen, the owner or an active agent of the owner: VM-54 and `agent_hub/vnc/routes.py`;
- the credit state: the hub computes it, the device applies the consequence (VM-44).

**Device settings that change behaviour across devices** (each listed once above): `MEMORY_RESERVE_MIB` (VM-01), `CPU_LOAD_MAX_PERCENT` (VM-03), `VM_CPUS`, `VM_MEMORY_MIB`, `VM_DISK_GIB` (VM-14; since ADR-1085 only `VM_POOL_CPUS`),
`VM_LOAD_MAX_PERCENT`, `VM_DISK_FREE_MIN_MIB` (VM-12), `VM_IDLE_SECONDS` (VM-06, VM-24), `GUEST_OPERATOR_ROOT` (VM-17), `GOLDEN_TEMPLATE` (VM-30), `TEST_POOL_EMPTY` (VM-21), `MAC_QUEUE_SECONDS` (VM-42),
`MAC_IDLE_SECONDS`, `MAC_LOST_SECONDS` (VM-45), `MAC_OPERATORS` (VM-52), `MAC_MDM_COMMAND` (VM-50, already refused after ADR-538 P4/P6).
`VM_PREFIX` only scopes the device's own instances and stays.

**State only the device holds that changes behaviour:**

- store tables: `runner.vm_cordon`, `runner.vm_replace_request` (VM-15), `runner.vm_broken` (VM-16), `runner.golden_switch_attempt`, `runner.golden_switch_request`, `runner.golden_switch_hold` (VM-33, VM-34), `runner.mac_box` (VM-55);
- the marker file `golden-wanted` (VM-31);
- memory lost at every restart: `VmEnv.held` (VM-13), `VmManager._failures`, `_recovered` (VM-25), `_rebuild` (VM-26), `GoldenSwitch._unread` (VM-34), `Macs.queue` (VM-42), `Macs.last_call`, `Macs.lost` (VM-45), `capacity.HELD` (VM-02).

**Golden items belong together:** VM-30 (which golden), VM-31 (build on demand), VM-32 to VM-34 (switch), VM-36 (clean-up), VM-38 (minimum guest).
ADR-538 P3 raises the minimum guest stand and P6 requires every VM on a P3 guest; both rely on VM-38 and VM-32 as they run on the device today, so moving them should be ordered against P3/P6.

**ADR-538 overlap in this group is small:** only VM-50 (and parts of VM-48, VM-49, VM-55) through P4, and VM-54 through P1/P6/P7.
ADR-538 section 1 explicitly keeps `GUEST_OPERATOR_ROOT` on the device, which VM-17 questions under the owner's rule of 2026-12-08; this needs a decision.

**Items with the verdict "stays" that should gain a report to the hub:** VM-23, VM-28, VM-35, VM-40, VM-49 refuse or delete locally and are visible only in the device log today.

**Lost-work risks to implement first within the Mac area:** VM-45 and VM-46 erase a box on a local view; VM-46 is wrong today whenever a task has sessions on more than one device.

**Test-mode branches** (`image adopt`, `--test-model-port`, `TEST_POOL_EMPTY`) are guarded by `TEST_MODE` and were not listed as items of their own.

Since WP-00 (2026-12-21, #1966) the settings of `config.MOVED_TO_HUB` named in this group are the hub's `decisions` (`hub.device_decision`, ADR-820); the device reads none of them.
