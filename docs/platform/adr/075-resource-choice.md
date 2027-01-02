# ADR-075: Resource choice – several VMs and devices per workgroup, own choice, waiting instead of refusing

Status: Accepted (2026-11-24)
Superseded in part by [ADR-538](538-a-runner-is-only-hardware.md) (2026-12-03, rule E-62): a runner device of the platform no longer receives organization and workgroup keys (§4a, P7); devices of an organization keep their own (§4a, D-538-1).
Amended by [ADR-1284](1284-the-least-strained-device-first.md) (2026-12-15): the hub switch `AGENT_HUB_CAPACITY_MOVE` named below is removed; a new subagent of a closed or strained parent device always goes to a device with room (ADR-631 §7).
Amended by [ADR-820](820-a-device-decides-nothing.md) (2026-12-21, rule E-76, work package WP-00): the size of a session VM the slots are counted from (`VM_CPUS`, `VM_MEMORY_MIB`) is the hub's `vm_size`, sent in the device state's `decisions`.
Amended by [ADR-2431](2431-multi-session-routes-place-after-the-answer.md) (2026-12-24, ADR-1191): §6: a change of a task's placement (`PUT /v1/tasks/{task}/placement`) stores the choice and answers; the scheduler's worker re-places the waiting sessions of the workgroup right after the answer, by the same rule, and the job `scheduler.reschedule` within 15 s when the worker did not.
Amended by [ADR-2928](2928-a-device-takes-work-by-what-its-disk-really-holds.md) and DFXswiss/agent#3088 (2026-12-27, `contracts/changes/VM-SLOTS.md`): `vm_slots_total`, `vm_slots_free`, `sessions_per_vm` and `vms_max` left the heartbeat; the hub drops those of an older runner and bounds no VM's room by them.
Amended by [ADR-5856](5856-no-warm-vm-pool.md) (2027-01-02): no device has a ready pool VM, so a new VM is always cloned for the workgroup, and `pool_ready` decides nothing.

- [KONZEPT](../KONZEPT.md): [§3](../KONZEPT.md#k-3), [§5](../KONZEPT.md#k-5), [§8](../KONZEPT.md#k-8)
- Deviates from DESIGN.md: no
- Summary: Resource choice: several VMs and devices per workgroup (sessions per VM as a setting), a device for the whole organization (`device_assign_org`, what it receives and when), choosing device and VM, "full" and "no device" are waiting states with a category, never refusals

## Context
- Concept idea 38 ([KONZEPT](../KONZEPT.md#k-idee-38)): at session start the platform chooses a suitable device and Lima VM by
  rights and free capacity, a workgroup can use several VMs on several devices, authorised users can choose device
  and VM themselves, and the choice is deterministic.
  Idea 35 ([KONZEPT](../KONZEPT.md#k-idee-35)): own hardware can be given
  exclusively to one workgroup or to the whole organization; the assignment steers computing capacity, not data
  access; workgroups keep separate VMs; resources are managed together and capacity-aware.
  Concept §3 point 5
  ([KONZEPT](../KONZEPT.md#k-3-b5)): several VMs per workgroup on several devices under high load.
- Rules: [E-02](../KONZEPT.md#e-02) (no numeric target, report reached capacity clearly instead of failing), [E-04](../KONZEPT.md#e-04) (the agent can do
  everything the user can), [E-05](../KONZEPT.md#e-05) (missing preconditions are triggered, not explained), [E-11](../KONZEPT.md#e-11) (no unnecessary
  restrictions), interpretation [A5](../KONZEPT.md#a-5) (fixed limits become settings with a generous default and a clear message) and
  [A7](../KONZEPT.md#a-7) (where a task runs its content is in plaintext).
- Built state before this ADR: the hub scheduler (03-api §4.6.2, ADR-013, ADR-049) chose a device deterministically,
  but the runner kept exactly one VM per workgroup and device (database rule `vm_wg_id_live`), and the scheduler kept a
  workgroup on the device with its running VM however many sessions ran there.
  Nobody could choose a device or VM.
  A
  device could only be assigned to single workgroups (`device_assign {device, wg}`).
  A workgroup without an active
  assigned device refused `POST /v1/tasks` with `409 no_device` and stored nothing.

## Decision

### 1. Limits are settings (A5)
| Setting | Where | Default | Meaning |
|---|---|---|---|
| `AGENT_RUNNER_SESSIONS_PER_VM` | runner | 16 | occupying sessions per VM (0 = no limit) |
| `AGENT_RUNNER_MAX_VMS` | runner | 0 | VMs of the device that occupy a slot (0 = only the memory budget decides) |
| `AGENT_HUB_VMS_PER_WG` | hub | 100 | live VMs of one workgroup over all devices (0 = no limit) |

"Occupying" sessions are those in a state of `requested` … `stopping` except `suspended` (the runner's
`ACTIVE_SESSION_STATES`; a suspended session keeps its sandbox but runs no agent). 16 follows from the VM size of
8 GiB and roughly 0.5 GiB per Claude Code session; operators raise it with larger VMs.
The runner reports both of its
settings in every capacity report, so the hub schedules with the device's own values; a runner that reports none
counts as "no limit" (the behaviour before this ADR).

> **Addendum (2026-11-26): no fixed number of sessions per VM.**
> Decision of the client (the same day as ADR-059
> addendum 4, "kein fester Deckel"; at the time 11 tasks of the DFX workgroup ran in one VM): `SESSIONS_PER_VM` is
> only an optional upper bound for special cases, **empty (0) by default**.
> A running VM takes one more session while
> its own free resources last, measured on the VM (`agent_runner.vm.room`: the guest's `GET /v1/metrics` - RAM
> available less the mean `memory.current` of its sessions, at least 512 MiB (since addendum 3: the largest measured
> session, no floor), must leave 10 % of the VM's RAM; the load
> per vCPU at most `VM_LOAD_MAX_PERCENT`, default 85).
> A VM that does not answer is judged by the bound alone (since
> addendum 5: it has no room for a new session).
> The same
> measurement decides whether a subagent fits on its parent's VM.
> When no running VM has room, the existing order of
> section 4 and of the scheduler applies unchanged - a stopped VM, then a new VM on a free slot of the device, else
> `capacity_exhausted` and the hub places the next attempt (section 7, ADR-013, ADR-049); no new rule.
> The device
> reports `sessions_per_vm` 0, which the hub's scheduler already reads as "no limit".
> Specification: 05-runner.md
> §1.3 and §3.3 step 2.

> **Addendum 2 (2026-11-26): every fixed number of what may run at once is removed.**
> Precision of the client, it
> replaces the "optional upper bound" of the addendum above: "diese anderen deckel alle restlos entfernen, der platz
> soll für das gebraucht werden was halt gebraucht wird".
> Only the physically free resources of a device decide -
> RAM above `MEMORY_RESERVE_MIB`, disk and quota, CPU load (`CPU_LOAD_MAX_PERCENT`, `VM_LOAD_MAX_PERCENT`); when they do
> not suffice, the request waits or the hub places it on another device.
> Between the kinds (sessions, work/browser/test
> VMs, later CI) there is no rank and no share: the waiting request of the kind with the fewest active instances on the
> device goes first, on a tie the older one (final rule of the client, 2026-11-26; 05-runner.md §3.8).
> Removed,
> setting, code and documentation:
>
> | Former limit | Where |
> |---|---|
> | `AGENT_RUNNER_SESSIONS_PER_VM` | runner config; `vm.lifecycle` choice; `subagents.limits` (sessions on the parent's VM) |
> | `AGENT_RUNNER_MAX_VMS` | runner config; `vm.capacity.compute` (`vm_slots_total`), `vm.pool`, enrollment and capacity report (`vms_max`) |
> | `AGENT_RUNNER_WORKVM_SLOTS` | runner config; `workvm.accounts`, `workvm.manager`/`service`/`cli` (ADR-059 addendum 4) |
> | `AGENT_RUNNER_WORKVM_MAX_PER_TASK`, `_OWNER`, `_ORG` | runner config; `workvm.manager` (work, browser and test VMs, 13-work-vm.md §2) |
> | `AGENT_HUB_VMS_PER_WG` | hub config; scheduler allowance (`wg_vm_limit`), device state `vm_new_allowed` |
> | `AGENT_HUB_SUBAGENT_MAX_RUNNING` | hub config, check H4 (ADR-088 §2); runner pre-check and harness line |
>
> An older `runner.env` or hub environment that still sets one of them starts: the value is ignored and the start
> names it once (`config.ignored name=<NAME> reason=fixed_limit_removed`), never `config_invalid`.
> For older peers the
> contracts keep their fields: the hub publishes `subagent_max_running` 0 (no limit) and no longer sends
> `vm_new_allowed`; the runner reads both past and no longer reports `sessions_per_vm`/`vms_max`; the hub still bounds
> a VM's room by a `sessions_per_vm` an older runner reports.
> `wg_vm_limit` stays a known waiting reason of stored
> tasks but is no longer given.
> Unchanged: the hub's rate limits, credit and budget, and the size and time limits of
> single requests (subagent depth and total per task stay settings, ADR-088).
> The only fixed number of the device
> admission is Apple's: at most 2 macOS VMs per Mac (16-ci-runners.md §8.4); CI has no share of its own either
> (16-ci-runners.md §6.6: `MIN_SHARE`, `MAX_SHARE`, `HEADROOM_INTERACTIVE`, `CI_ORG_SHARE`, `CI_CLASS_SHARE` dropped).

> **Addendum 3 (2026-11-26): a full workgroup VM gets a further VM, it does not grow.**
> Measurement in the DFX
> workgroup VM (26.11., 18:34): 4 vCPU, 8 GiB RAM, 20 GiB disk; 7 active Claude sessions of about 350-510 MB each at
> about 3 % of a CPU (they mostly wait for the model); 3.6 GB in use, 4.3 GB available, no swap, no OOM, memory
> pressure 0, load 1.4 on 4 vCPU.
> At that use the VM's memory runs short at about 13-15 sessions - because of the VM's
> fixed size, not of the device's free resources.
>
> - **What one more session needs is measured, no number:** the largest `memory.current` among the VM's sessions that
>   have not ended (`agent_runner.vm.room`; the former floor of 512 MiB per session and the mean are gone).
>   A session
>   costs little CPU, so in practice the VM's RAM decides; the load per vCPU (`VM_LOAD_MAX_PERCENT`) stays the second
>   check.
> - **Decision: a further VM of the workgroup, no growing.**
>   When no running VM of the workgroup has room, the existing
>   order of section 4 applies: a stopped VM of the workgroup, then a further VM on a free slot of the device, admitted
>   by the device admission (05-runner.md §3.8), else `capacity_exhausted` and the hub places the next attempt on a
>   device where it fits (ADR-013, ADR-049).
>   The VM is not grown: Lima with Apple's Virtualization framework fixes a
>   VM's RAM and CPUs when it starts - `limactl edit --memory/--cpus` works only on a stopped instance, and the
>   framework has no memory hot-plug (its balloon device can only give back memory below the size the VM started
>   with).
>   Growing would mean stopping the VM and with it every session running there, which the rule "running work is
>   never ended" forbids.
> - **Not chosen:** starting every VM larger and shrinking it with the balloon (Lima does not expose the balloon, and
>   the host would count the full size against its budget); restarting a VM with more RAM once it has no session
>   (possible later through `golden_switch`-like moves, but a second mechanism besides the existing order).
> - Specification: 05-runner.md §3.3 step 3.

> **Addendum 4 (2026-11-26): the host reserve is a measured base need plus a share per VM.**
> `MEMORY_RESERVE_MIB` was
> a fixed 32 GiB on platform devices; a Mac mini of 32 GB would have kept nothing for VMs.
> A first correction applied
> the own devices' quarter rule (ADR-074) to every device; the closer measurement on the platform device replaced it
> (processes without the VMs about 7.2 GB: `limactl` 1.96 GB for 9 VMs, the store's PostgreSQL 1.73 GB, the runner
> 0.23 GB, macOS services about 1 GB; wired 6.6 GB, growing with RAM and VMs): the reserve is a base need of 4 GiB
> (macOS, runner, store - measured, not estimated; `vm.capacity.HOST_BASE_MIB`) on every device, plus the host share of
> each VM, about 0.2 GiB for its Lima helper (`VM_HOST_MIB` = 208 MiB), which the admission counts when the VM is
> admitted (`vm_footprint_mib`).
> A set `MEMORY_RESERVE_MIB` replaces the base need; the installer of own devices no
> longer writes one.
> The store's PostgreSQL runs with its defaults (128 MB shared buffers); its 1.73 GB is resident
> size summed over its processes, the shared buffers counted per process - measured with the same defaults, 8 busy
> connections show 305 MiB resident but hold 50 MiB (proportional) - so a small device needs no smaller buffers
> (05-runner.md §1.3.1).
> The CPU has no
> fixed reserve either: the admission starts new VMs while about 1-2 cores stay free for macOS, the runner and the
> VMs' input and output (an eighth of the cores, at least 1, at most 2, `vm.capacity.host_cpu_ratio`);
> `CPU_LOAD_MAX_PERCENT`, empty by default, replaces that rule when set. 05-runner.md §1.3, §1.3.1, §3.4, §3.8.
> *Changed by Release 44, HOT-50 (05-runner.md §3.8): the admission goes by the cores really idle; a session needs 1
> idle core, a work, browser, test or CI VM that core above the host's reserve and 1 more.*

> **Addendum 5 (2026-11-27, HOT-32): look first, then place; small VMs, more of them.**
> Finding on the platform
> device at about 10:00: every session of a workgroup ran in one VM of 4 vCPU and 8 GiB - the device ran without the
> measured room of the addenda above, and `SESSIONS_PER_VM=0` meant unlimited room, so no second VM ever started -,
> 11 sessions at a load of 4.3 on 4 cores, tool calls timing out, while the device (36 cores, 512 GB) was 70 % free.
> Client: "die verteilung muss dynamisch sein nach bedarf, nicht auf eine spezifische zahl"; "du kanst doch nicht
> einfach laufende sessions beenden"; "du musst schon erst kucken hats noch platz und wenn nicht dann eine neue vm
> nehmen".
>
> - **Room check before every placement of a new task** (05-runner.md §3.3.1): the runner measures a running VM
>   before it places a new task there; the task fits while one more task as large as the largest one on the VM (its
>   main session and its subagents, measured) still fits - RAM left ≥ 10 % of the VM, load per vCPU of the VM's own
>   vCPUs ≤ `VM_LOAD_MAX_PERCENT` (85).
>   A VM whose guest does not answer in 2 s is **not** a VM with room any more (it
>   was in addendum 1): that is the overloaded VM of the finding.
>   No room: another VM with room, a stopped VM, else a
>   new VM from the pool or a clone through the device admission; else `capacity_exhausted`.
> - **Nothing running is refused**: subagents run in the VM of their task and are no longer refused when it is full
>   (`subagents.limits.vm_room_refusal` is gone, also for resuming a suspended child; ADR-088 §2 "Room of the VM"
>   replaced).
>   Their reserve is the "one more task as large as the largest" kept at the placement of new tasks.
>   Preferred VMs (the user's choice, the parent's VM, the VM of `resume_from`) are taken without refusal even when
>   full - the task's work lives there - and measured for the log (replaced by addendum 6: only where something live
>   ties the session there).
>   *Changed by addendum 9: subagents no longer run in the VM of their task by rule; a new
>   subagent is placed like a new task.*
>   Not chosen: a fixed number of subagents reserved per
>   task, a second lower threshold for new tasks, refusing subagents above a hard bound.
> - *(The point on the size of a VM is removed by order of the owner of 2026-12-11; rule [E-79](../KONZEPT.md#e-79)
>   applies.)*
> - **Never end a running session**: a size change applies to new VMs only.
>   A VM of an older size keeps its sessions,
>   takes no new one and stops when its last session ended; a stopped one is replaced when its sessions may move
>   (ADR-093 rule), pool VMs of an older size are replaced as soon as the refill runs.
>   A restart of the runner ends no
>   VM and no session (05-runner.md §1.1).
>   Not chosen: growing a VM (addendum 3) and moving running sessions.
> - **Visible**: every placement is logged with the chosen VM, the measured room and the reason
>   (`runner.vm.placement`) and counted (`agent_runner_vm_placements_total{reason}`,
>   `agent_runner_vm_room_checks_total{result}`, 08-monitoring.md).

> **Addendum 6 (2026-12-01, HOT-48): a full preferred VM is left when nothing live ties the session there.**
> Finding
> in the production log of 2026-12-01: six placements `reason=preferred fits=no` on one VM of 4 vCPU and 8 GiB with up
> to 14 sessions (for example `available_mib=466 need_mib=926 load_pct=86 after_pct=98`); the start step `sandbox`
> took 38 to 194 s instead of about 10 s, starts took 3 to 7 minutes or failed `agent_start_timeout`, while new VMs
> of 12 vCPU were almost empty and the device had 36 CPUs and 512 GiB.
> Owner: "warum sollte das system eine aufgabe
> in einem überlasteten vm starten? wenn das system nicht von alleine automatisch den neuen freien vm nimmt, dann ist
> das ein bug"; "wir haben genug speicher und rechenkapazität, es gibt keine knappheit, wenn es irgendwo zu
> überlastungen kommt dann ist es ein bug".
>
> - A preferred VM (the user's choice, the parent's VM, the VM of `resume_from`, a resumed session's own VM) gets the
>   room check of new tasks (05-runner.md §3.3.1).
>   Without room the session goes on with the next steps of §4 below -
>   another VM with room, a stopped VM, a new VM - when nothing live ties it there: it is a main session, no other
>   session of its task works on that VM, and a resumed session leaving its own VM has a complete checkpoint (the rule
>   of the golden switch, ADR-093).
>   It continues from its checkpoint (`prompts.resume`, `contexts.restore`), the path
>   of a session whose VM was set aside (HOT-34); no second mechanism.
> - A subagent, a task with another working session there and a resume without a complete checkpoint keep the VM, and
>   so does a session whose move found no VM (`capacity_exhausted` and the like): nothing running is refused.
>   The
>   placement names the reason (`stay=`) and the runner writes `runner.alert vm_placed_full`.
>   *Changed by addendum 9:
>   a new subagent leaves the VM like a new task; only a resumed child keeps its own VM.*
>   *Changed by ADR-364
>   addendum 1: only a resume tied to its own VM stays, with room for itself, else it waits (`vm_full`, `runner.alert
>   vm_full_wait`); a new session leaves, also while its task works there, and is refused when its move finds no VM.*
> - A move is logged `reason=moved from=<vm> via=<step>` and counted under `moved`.
> - Not chosen: moving a working session (it would end running work), a second move mechanism beside the checkpoint
>   restore, and a bound on sessions per VM (addendum 2).

> **Addendum 7 (2026-12-01, HOT-50): no VM slots; the real host is the only limit.**
> Owner: "was ist ein vm platz ???"
> and "es gibt keine anzahl Test-Computern, CI Runneer, Workspcaes oder so. es wird immer das angelegt was benötigt
> wird".
> The slot formula of addenda 2 and 4 (`floor(budget / (VM_MEMORY_MIB + 208))`, one slot per VM) is replaced:
> a VM is admitted while the memory the host really has free beyond its reserve covers it and the memory promised to
> all VMs stays within twice the RAM above the reserve; idle VMs give way first.
> The base need and the host share per VM
> of addendum 4 stay.
> Decision, the list of every fixed number that goes and the follow-ups: ADR-364.

> **Addendum 8 (2026-12-02): a VM of an older golden takes no new task.**
> Finding on 2026-12-02 in the DFX workgroup:
> `github.bundle` was refused with `unknown_type` for some tasks and executed for others on the same device, all day.
> The guest checks an operation type against the contracts of its own golden, so a VM cloned before the type existed
> refuses it.
> A busy workgroup VM of an older golden still took every new task with room (step 3 of §4 checked the
> size, not the golden), so its sessions were never all paused and the switch to the newest golden (ADR-093) never
> moved it; each task placed there kept it for its later sessions and subagents through its preference.
>
> - Steps 3 and 4 of §4 pass over a VM whose golden is not the newest ready one (`passed_over=<vm>:golden`, counted
>   as `agent_runner_vm_room_checks_total{result="golden"}`), like a VM of an older size: a running one keeps its
>   sessions and drains; a stopped one whose sessions may not move is left for them (their preference restarts it), one
>   whose sessions may move is replaced as before.
> - Only when no VM of the newest golden can be made (`capacity_exhausted`) does a running VM of an older golden with
>   room take the new task: nothing that was placed before is refused now.
> - Preferences (steps 1 and 2) are unchanged: the user's choice, a subagent's parent VM and a resume go to their VM.
>   (A new subagent's parent VM: changed by addendum 9.)
> - Not chosen: letting the runner overrule the guest's `unknown_type` (the guest has answered the session already and
>   its contracts would refuse the result), and raising the minimum guest of HOT-38 for every new operation type.

> **Addendum 9 (2026-12-02): a subagent follows the same placement rules as every other session.**
> Owner decision of
> 2026-12-02: that a subagent always lands in its parent's VM regardless of the placement checks is a bug; subagents
> follow the same rules as every other session.
> This replaces "a subagent lives in its parent's VM" of addendum 6.
> Finding on a production runner the same day: every new subagent stayed on its parent's VM (`_stays` answered
> `subagent` for every `depth > 0`), also when that VM was full or could not be measured; in one log window 114
> placements on four overloaded VMs of an older golden were `stay=subagent`, every room check there `unmeasured`.
> The
> golden switch counted each such child as the hold `subagent`, and the long tasks there kept starting subagents, so
> neither the switch to the newest golden nor `agent-runner vm replace` could run for hours.
>
> - **Nothing ties a new subagent to its parent's VM.**
>   Its sandbox is new and its own on any VM (own Unix user,
>   workspace and home on the guest; own work VM); its first instruction, follow-ups, results, pings and forwarded
>   reads go through the runner, and the hub's view follows the VM its start names.
>   The only check that compared the
>   child's VM with its parent's (the request amender, `subagents.controller.amend`) is gone.
> - **A new subagent is placed like a new task.**
>   Its parent's VM is its first preference (§4 step 2): taken when it
>   runs with room; passed over before any room is measured when it is of an older size or of an older golden than
>   the newest ready one (`passed_over=<vm>:size|golden`; addendum 8); left without room (`full`, `unmeasured`) also
>   while its parent works there (the hold `task_active` of addendum 6 does not apply to it).
>   It then gets a running VM
>   with room, a stopped VM or a new VM by steps 3-5 (`reason=moved from= via=`).
>   A stopped parent VM it passes over is
>   judged by those steps as for a new task.
> - **Never refused (HOT-48).**
>   When no other VM can be had (`capacity_exhausted`), the subagent stays on its parent's
>   VM with that code (`stay=capacity_exhausted`; the room is measured then for the log), logged, counted as
>   `preferred` and alerted (`vm_placed_full`) when the VM has no room.
>   A parent's VM of an older golden that has room
>   is taken in that case before any other VM of an older golden (the fallback of addendum 8).
>   The refused VM start
>   leaves no hold in the device's VM start queue (VM-QUEUE): every placement that ends with a VM ends the task's hold,
>   as no next attempt of the hub follows (also for a main session's stay of addendum 6 and the fallback of
>   addendum 8).
>   *Changed by ADR-364 addendum 1: a VM below its memory reserve gets no start at all, so a new subagent
>   that finds no other VM is refused with the code (`capacity_exhausted`, its parent learns the failed start; the hold
>   in the start queue stays for the next attempt) instead of staying on its full parent VM; a parent's VM of an older
>   golden or size is taken back only when it has room.*
> - **Limit kept: a stalled start of a subagent is not set up again on another VM** (HOT-42, `Starter.restart`): its
>   first instruction comes from the request that started it (`subagents.controller.amend`), which the runner keeps
>   only for that start, so the child ends `agent_start_failed` as before and its parent may request a new one.
>   The
>   placement of its start follows this addendum; giving the second start the request again is a separate change.
>   *Changed by ADR-364 addendum 1: the runner keeps the request until the child's agent started, so a stalled start
>   of a new subagent is set up again on another VM like a main session's.*
> - **A resumed child stays on its own VM** (`stay=subagent`): its conversation and workspace exist only there, as a
>   child has no context checkpoint (ADR-072).
>   This is the rule of every resume (it leaves its VM only with a complete
>   checkpoint), not an exception; giving children checkpoints is a separate decision.
>   *Changed by ADR-364 addendum
>   1: it resumes there only with room for itself, else it waits (`vm_full stay=subagent_resume`).*
> - **The golden switch and `vm replace`** keep the hold `subagent` for a child on the VM that has not ended (it cannot
>   move).
>   Such a VM now drains: no new subagent is placed on it while another VM can be had, its children end with
>   their turn, `subagent.stop`, their parent's end, the task's close or the runtime setting, and then the switch (or a
>   replace) moves it with its paused main sessions.
> - Not chosen: moving a running or suspended child (no checkpoint: it would lose its conversation), ending children
>   for a switch, and keeping the parent's VM for a subagent while its parent works there.

> **Addendum 10 (2026-12-02): an operator closes one workgroup VM for new sessions.**
> Finding on 2026-12-02 on a
> production runner: four workgroup VMs of an older golden had an overloaded guest control service, and the operator
> requested `agent-runner vm replace` for each of them.
> None ran: the replacement waits until no session on the VM
> works and no child lives there, and the placement kept putting sessions on exactly these VMs.
> The exclusions that
> existed (a VM set aside, a guest below the minimum, an older size, an older golden for new tasks) are automatic; an
> operator could not say "this VM gets nothing new".
>
> - `agent-runner vm cordon VM_ID` closes one live workgroup VM of the device for new sessions, `vm uncordon VM_ID`
>   opens it again (05-runner.md §1.2, `runner.vm_cordon`).
>   A requested `vm replace` closes its VM the same way from the
>   request until it is carried out or ends, so new placements can no longer starve it.
>   Refused like `vm replace`: an
>   invalid ID, an unknown or deleted VM, a pool VM, a VM made for one task (ADR-112).
> - A closed VM takes no new session through any step of §4: steps 3 and 4 pass it over (`passed_over=<vm>:cordoned`,
>   `agent_runner_vm_room_checks_total{result="cordoned"}`) - a running one even with room, a stopped one is neither
>   restarted nor replaced for a new session, and a closed VM of an older golden is no fallback for
>   `capacity_exhausted` (addendum 8).
>   In steps 1 and 2 it counts like a preferred VM without room (addendum 6), by the
>   same rule (`VmManager._stays`), so there is no second mechanism: a session leaves it when nothing live ties it
>   there.
> - (a) A resume whose own VM is closed leaves it only with a complete checkpoint to continue from (the rule of the
>   golden switch, ADR-093); without one it stays (`stay=checkpoint_due` …), because moving would lose work.
>   A new main
>   session stays while another session of its task works there (`stay=task_active`).
>   *Changed by ADR-364 addendum 1:
>   a new session has nothing on the VM and leaves it, also while its task works there; a resume tied to its closed VM
>   starts there only with room for itself (`Room.takes_resume`) or for a new task, else it waits (`vm_full`).*
> - (b) A subagent whose parent lives on the closed VM follows the same rule.
>   Since addendum 9 a new subagent may
>   leave its parent's VM, so it leaves a closed VM like any other session (`passed_over=<vm>:cordoned`); the closed
>   check comes before the new-task rule of addendum 9, so a closed parent VM of an older golden is never its
>   `capacity_exhausted` fallback.
>   A resumed child keeps its own VM (`stay=subagent`), closed or not.
>   The closed state
>   adds no rule of its own for subagents.
>   *Changed by ADR-364 addendum 1: the resumed child's stay is named
>   `subagent_resume` and needs room for itself like every resume.*
> - Nothing running is refused: a session that may leave but whose move finds no VM (`capacity_exhausted` and the like)
>   stays on the closed VM as the last resort - a stopped one is restarted for it - and the placement says so
>   (`stay=<code> cordoned=cordon|replace`).
>   New tasks are refused instead (`capacity_exhausted`) and the hub places the
>   next attempt.
>   *Changed by ADR-364 addendum 1: only a resume takes its own closed VM back as the last resort, with
>   room for itself or for a new task (a stopped one is restarted); without that room it waits (`vm_full`).
>   A new
>   session is refused with `capacity_exhausted` like a new task, and a closed stopped VM is not restarted for it.*
> - The command touches no session: nothing is stopped, interrupted or failed; the VM drains and its idle stop follows
>   as for every VM.
>   The answer names the sessions on it now (`working`, `resting`, `children`).
> - Kept in the runner store: the state survives a restart of the runner and ends with `vm uncordon` or by itself once
>   the VM is deleted or replaced (the pool task removes the row, `runner.vm.cordon_ended`).
>   Visible in `agent-runner
>   status` (`runner.status.vm … cordoned=`), as the gauge `agent_runner_vm_cordoned{vm,wg}` and in every placement on
>   the VM (`cordoned=`).
> - **Stored on the device, and why that keeps [E-50](../KONZEPT.md#e-50).**
>   E-50 requires that everything a
>   session needs - passwords, tokens, keys, connected accounts, subscriptions, settings - is stored on
>   agent.dfx.swiss and available on every device without a manual step per device.
>   The closed state is none of
>   that: it is an operator's instruction about one Lima instance that exists only on this device and goes with it,
>   like a VM set aside (HOT-34) or a requested replacement (HOT-38, migration 0045), which are kept in the same store
>   for the same reason.
>   No session needs it on another device, and another device has no such VM to close.
>   A
>   session that moves to another device takes nothing of it along and loses nothing by it.
> - Open point (not built here): the hub does not know the state.
>   Its device choice (§3) still counts a closed VM's
>   room, so it may choose this device for a session of the workgroup, which the runner then places on another VM of
>   the workgroup (or refuses with `capacity_exhausted` when none can be had); a user's VM choice (§6) may name a
>   closed VM, and the web shows it like any other.
>   Proposal: the runner reports the closed state with its VMs (a field
>   of the VM status the hub already projects into `hub.vm`), the hub's level 1 and 2 skip a closed VM and the web
>   shows it; an operator action on the hub that closes a VM would be a signed request to the runner like the switch
>   requests of HOT-24, never a second store of the state.
> - Not chosen: stopping or moving the sessions of the VM (it would end running work), a fixed list of closed VMs in the
>   runner's configuration (it would need a restart and outlive the VM), and a second placement rule for closed VMs
>   beside the rule of a full preferred VM.

> **Addendum 11 (2026-12-07): a platform operator closes a device for new sessions.**
> Gap: there was no gentle way to
> close one whole device for new sessions.
> `hub.device.state` knows only `pending_certification`, `active`,
> `decertified` and `removed`; `agent-runner vm cordon` (addendum 10) closes one VM and needs a login on the device;
> unassigning a device rotates the keys of every workgroup it served; decertifying ends its registration.
>
> - **State at the hub.**
>   `hub.device.placement_paused_at`, `placement_paused_by` (the operator, a user) and
>   `placement_pause_reason` (one line of 1-200 characters), all three set or all three NULL (migration
>   `0091_device_placement_pause`).
>   Unlike a closed VM (addendum 10) the switch belongs to the device's place in the
>   platform, not to a Lima instance on it, so it is stored at the hub, which every placement reads ([E-50](../KONZEPT.md#e-50));
>   the hub reads it from the database on every placement, so two hubs and a restarted hub agree.
> - **Who.**
>   Only a user with the platform role `operator` (right `platform:operator`; `inviter`, who may read the
>   platform overview, is not enough), with `PUT /v1/platform/devices/{device}/pause` (03-api.md §4.11) or
>   `agent-platform device pause --device <id> --reason <text>` / `device resume --device <id>`.
>   Idempotent; each
>   change writes the audit row `device.pause` or `device.resume {since}`; the reason is never part of an audit detail.
>   The platform overview (`GET /v1/platform/fleet`, `agent-platform platform fleet`) shows `pause {at, by, reason}`
>   per device.
> - **Effect: a closed device counts as offline for every new placement** (`agent_hub.scheduler.load`, the one query
>   every placement reads): a new task's main session, the next main session after a stop (KOR-11), the next attempt
>   after a refusal (ADR-049), the re-scheduling of waiting sessions, the move after a device failure (ADR-087 §3.1,
>   which takes the scheduler's candidates: a closed device is never a target).
>   Because it is the offline rule itself,
>   the reasons are exactly those of offline devices: when every candidate of a workgroup is closed the task waits
>   `device_offline`; *(changed by rule E-78 point 6, pull request #960: a task whose chosen device is closed goes to another device, and a workgroup default is never applied; the rest of this sentence describes the time before)* a task whose chosen device (§6: its own choice or the workgroup default) is closed waits
>   `placement_offline` with the action "Choose automatically" - an existing choice is kept, as a choice of an offline
>   device is.
>   A **new** choice of a closed device (`POST /v1/tasks` `placement`, `PUT /v1/tasks/{task}/placement`,
>   `PUT /v1/workgroups/{wg}/placement`) is refused `409 placement_invalid` with the pointer of `device_id`, so nobody
>   pins work to a device that is closed.
>   The workgroup default's stored device sent again with the same `PUT` (the
>   web dialog and `agent-platform wg placement --vm-per-task` do so when only `vm_per_task` changes) is no new choice
>   and is kept; so is that device as the `placement` of `POST /v1/tasks` (the person picks it again in the web
>   composer, or another client such as the agent tool sends it): the task is created and waits `placement_offline`.
>   The composer's untouched preselection sends no `placement`, and the hub applies its default itself (06-web.md
>   §4.1).
>   A task's own choice sent again is refused.
>   Opening the device re-runs the scheduler for its
>   workgroups (signal `device.pause`).
> - **Untouched:** sessions that run there, prompts to them, resumes on their own VM, work VMs, test runs and browsers
>   of running sessions.
>   A new subagent starts on its parent's device as before (`agent_hub.operations.children`
>   creates it there without the scheduler), also on a closed device: it belongs to work that already runs.
>   *Changed 2026-12-08 by ADR-631 §7 (implementation step 4, #675): this holds while the hub switch
>   `AGENT_HUB_CAPACITY_MOVE` is off.
>   With it on, `agent_hub.operations.children` asks
>   `agent_hub.operations.placement.device_for`, which takes the scheduler's candidates: a closed parent device counts as
>   offline there and so has no room, and a new subagent goes to another device with room; with none it still starts on
>   its parent's device, also a closed one.*
> - **The reason travels with the device row.**
>   The backup export of an organization takes whole `hub.device` rows,
>   so the operator's reason is part of every organization's export of that device; an operator writes no
>   confidential text into it (04-crypto.md §7 lists it as plaintext the hub sees).
> - **No drain.**
>   The switch stops and moves nothing.
>   To evacuate a device the operator stops its runner service; after
>   `AGENT_HUB_DEVICE_FAILOVER_SECONDS` the move of ADR-087 continues its tasks elsewhere (runbook
>   `device-certification.md` §5).
>   *Amended 2026-12-12 by [ADR-1006](1006-retiring-a-device-that-will-not-return.md): next to the pause the platform
>   operator has a second device control, the retirement of an offline device that will not return (`POST
>   /v1/platform/devices/{device}/retire`, `agent-platform device retire`): it sets the state `removed` for good, ends the
>   device's sessions through the move of ADR-087 at once, also when no other device can take them, and takes the device
>   out of every list.
>   The pause columns of a retired device stay as they are.*
> - Open follow-ups: an alert for a device closed longer than a limit; showing the pause in the web's platform overview
>   (06-web.md §7.6); the moves of ADR-631 (a device short of room) must take the same candidates when they are built.
> - Not chosen: a new `device.state` value (every reader of the state - log projection, keys, presence, the device's
>   own state - would have to learn it, and a closed device must keep everything an `active` one has); a fifth
>   scheduler rule beside the offline rule (it would need its own waiting reason, texts and tests and could diverge
>   from the offline behaviour the owner asked for); a store on the device like addendum 10 (the hub decides placement
>   and must know it without asking the device).

> **Addendum 12 (2026-12-24): a production rollout closes and reopens devices, and proves the release they run.**
> A rollout that runs without a person has to close each runner device before it changes it, open it again afterwards and know that the device really runs the new release.
> Addendum 11 has only a person's switch, and the hub knew only the version number of a runner, which many releases share.
>
> - **Who.**
>   The operator command `agent-hub release` on the hub's host, with the hub's environment and database, like every other operator command there: `pause <device> <commit> <request>`, `reopen <device> <commit> <request>`, `runs <device> <commit>` and `devices`.
>   There is no route for it, so no session, agent or browser can close a device in the platform's name.
> - **State at the hub.**
>   `hub.device.placement_paused_release` holds the ID of the release request the platform closed the device for.
>   A closed device names either an operator (`placement_paused_by`) or a release request, never both (migration `20261224111851_device_release_pause`); everything addendum 11 says about the effect of a closed device holds unchanged.
>   The device row is the only state, so a restart of the hub between closing and reopening changes nothing.
>   The history keeps every request and every release commit a change overwrites (rule E-66; the two history triggers of `hub.device`).
> - **Only the platform's own devices.**
>   A rollout of the platform never closes a device that belongs to an organization (kind `org`): such a device installs its releases by itself, and its owner decides about it.
>   `pause`, `reopen` and `runs` refuse it with exit code 1 and a sentence of its own, and `devices` does not list it.
>   The host of a central executor is no device of a rollout either.
> - **Only its own pause.**
>   `pause` leaves a device a person closed as it is and is done.
>   `reopen` opens a device only while its row names exactly this request; a device a person closed or another request holds stays closed, and the command is done as well.
>   An operator who closes a device during a rollout takes the pause over: the time stays, the operator and the reason replace the request, and the rollout does not open the device any more.
>   An operator may open a device a release closed, as every closed device.
> - **A newer request takes over an older one.**
>   `pause` of a newer release request takes the pause of an older one over, never that of a person: the time stays, the request and the reason become its own.
>   From then on the older request's `reopen` leaves the device closed and the newer one's opens it, so a rollout that ended early leaves no device closed behind the next one, and it cannot open a device in the middle of the next one.
>   Newer is the request whose text was issued later (`hub.release_request`).
>   Where the hub cannot prove the order, because it does not hold both requests or both were issued at the same time, `pause` refuses with exit code 1 and the device stays closed for the request it names.
>   The order of the calls is no proof: a late repeat of the older request would take the pause back, and its `reopen` would open the device in the middle of the newer rollout.
> - **Audit.**
>   Each change writes `device.pause {release, commit}` or `device.resume {since, release, commit}` with the actor `hub`, never a person.
>   An operator who takes the pause of a release over writes `device.pause {replaced}`, the ID of the release request the pause belonged to.
> - **The release a device runs.**
>   The runner names the commit of its release directory in the header `Agent-Runner-Commit` of every live-channel connection, read once when the daemon starts; the hub stores it in `hub.device.runner_commit`.
>   `runs` is done only for a device that is connected now and whose stored commit is exactly the one asked for; the platform overview shows `runner_commit` per device.
>   Connected means a heartbeat within the online window, so a runner that vanished counts until the window ends, and at an unchanged commit a runner before its restart looks like one after it.
>   `runs` and `devices` therefore name the time the newest connection began, and a caller that restarted the runner compares it with the time of the restart.
>   The commit is a statement of the runner about itself, like its version: the hub decides nothing by it, and it changes no placement.
> - **Waiting sessions.**
>   The command runs beside the hub's process and wakes no scheduler; the periodic rescheduling places the waiting sessions after a reopening.
> - **One task on a closed device.**
>   The canary task of the release request that closed the device is the only new work it takes, and only once the operator command `release canary` named the device ([ADR-1821 section 13](1821-one-step-production-release-of-dfxswiss-agent.md#13-the-canary-task-of-a-rollout)).
> - Not chosen: a route with a machine credential (a new right for something only the hub's host does); a list of closed devices kept by the rollout (it would not see a person who closes a device meanwhile); the runner's version number as the proof (it names no release).

### 2. Capacity report (runner → hub, additive)
The `capacity` object of the heartbeat gains optional counters: `cpus`, `memory_total_mib`, `disk_free_mib`,
`vms_running`, `sessions_active`, `work_vms_running` (the work VMs of the runner's other areas, reported through the
runner extension point `<area>/capacity.py:USAGE`, which also lets them claim slots and memory), `sessions_per_vm`,
`vms_max`.
`vm_slots_total` already honours `vms_max` (`min(budget / VM_MEMORY_MIB, vms_max)`).
The enrollment body
keeps the five original counters (it is signed and copied into `device_certify`).
The capabilities go with the
mechanism of ADR-060: the runner announces `log.org_assign` and `vm.choice` in the `Agent-Features` header of its live
channel (`device.features`).

### 3. Device choice (hub, deterministic)

> **Amended by [ADR-819](819-one-load-score-per-device.md) (2026-12-08, rule E-71).**
> The sentence "Order: (level, most free slots, most free VM
> memory, smallest device ID)" below and its two amendments no longer apply: the hub places a new session on the
> eligible device with the lowest stored load score, the smallest device ID among equal scores, and nothing else
> orders the devices.
> What stays of this section is the yes-or-no side, the eligibility: the candidates, the
> room of a VM, the pending sessions and the booking of a round.
> **Amended by [ADR-1452](1452-all-work-symmetric-across-eligible-runners.md) (2026-12-16, rule E-71 as changed):** the order of ADR-819 named above is now the smallest occupancy once the device takes the work, then the lowest stored load score, then the devices in turn - never the smallest device ID.
> The level only gives the countdown estimate.
> Candidates are the active devices assigned to the workgroup (directly or through the organization, §5) that are
> active members of the org (amended by [ADR-538](538-a-runner-is-only-hardware.md) §1, step P1: never a device a
> central certificate names, since a central executor runs no session VM).
> For each candidate the hub knows from `hub.vm` and `hub.session` the workgroup's live VMs
> on that device with their occupying sessions, and the sessions of the workgroup placed there that have no VM yet
> (*pending*).
> The *room* of a VM is `sessions_per_vm − occupying sessions` (unbounded without a limit); pending sessions
> use the room of the running VMs first.

- Level 1: a running VM of the workgroup with room left after the pending sessions.
- Level 2: a stopped VM of the workgroup with room (a free slot is needed only after a refusal, ADR-049).
- A VM of the workgroup in another state (being assigned, stopping) counts at level 3 with its room and needs no slot
  (the same refusal rule as a stopped VM); pending sessions use the room of running VMs first, then of VMs in another
  state, then of stopped ones.
- Level 3: a new VM: a ready pool VM (`pool_ready > 0`, it holds its slot already) or `vm_slots_free > 0`, the workgroup is below `AGENT_HUB_VMS_PER_WG` and, when the device reports
  `disk_free_mib`, at least `VM_DISK_GIB` of 20 GiB (20480 MiB) are free.
- A device assigned only through the organization (§5) also needs the wrap of the workgroup's current key for itself
  (`hub.wrap`); until a key holder has added it the device is skipped with the reason `keys_pending`.
  Explicit
  assignments carry that wrap in their own batch.
- Otherwise the device is skipped.
  Order: (level, most free slots, most free VM memory, smallest device ID), as
  before.
  Every placement within one re-scheduling round is booked on the chosen device (a pending session; at
  level 3 also a slot and a VM of the workgroup), so equal inputs give equal choices and one free slot does not attract
  every waiting session.
  *Since [ADR-471](471-platform-devices-serve-every-organization.md) §4 the free room of the
  device comes first: no capacity warning, then the free host RAM measured from the best device in whole session VMs,
  then this order.
  Since [ADR-626](626-placement-follows-cpu-load.md) the CPU load with the starts in flight comes
  before the RAM: after the last resort, a device whose work starts wait (`work_waits`, ADR-471 addendum of
  2026-12-07) and the catch-up, which stay first, not over the CPU bound, not short of memory, CPU headroom in steps
  of 20 points, then the RAM.*
- With `sessions_per_vm = 0` every running VM always has room: the order is exactly that of 03-api §4.6.2 before.
- The hub tells the runner per session whether it may create a VM for it (`vm_new_allowed`, false while the workgroup
  is at `AGENT_HUB_VMS_PER_WG`), so the runner's step 5 (§4) keeps the hub's limit.
- The projection `wg_device` holds the effective assignments (explicit and through the organization; a `wg_create`
  adds rows for the organization's devices), so presence and capacity signals of such a device and the log signal of
  every entry re-schedule the waiting sessions as before.

### 4. VM choice (runner, deterministic)
`ensure_vm` takes the session and an ordered preference and holds the workgroup lock until the session row names
its VM (so two concurrent starts never both take the last place of a VM):
1. the VM the hub names for the session (`vm_id_pref`, a user's choice, §6), if it is a live VM of **the session's
   workgroup** (the runner checks the workgroup of every preferred VM; the guest health check confirms it again) –
   without regard to the limit (the hub placed it only when the VM had room);
2. for a subagent the VM of its parent session, for a resumed main session (`resume_from`) the VM of that session –
   the same workgroup check, without regard to the limit (the work lives there; since addendum 6 a preferred VM
   without room is left when nothing live ties the session there; since addendum 9 a new subagent's parent VM is
   judged by the rules of a new task);
3. a running VM of the workgroup with room: most room first, then the smallest VM ID;
4. a stopped VM of the workgroup with room (restart; the golden replacement rule of ADR-009 stays), smallest ID;
5. a new VM (pool, then clone) when the hub allows it (`vm_new_allowed`) and a slot is free (`AGENT_RUNNER_MAX_VMS`,
   memory budget, LRU stop of another workgroup's idle VM as before);
6. otherwise the session fails `capacity_exhausted` and the hub places the next attempt (ADR-049).

The database rule "one live VM per workgroup" (`vm_wg_id_live`) is dropped; isolation between workgroups stays (a VM
belongs to exactly one workgroup for its life).
Unassigning or archiving a workgroup deletes all its VMs.

### 5. A device for the whole organization
- New membership-log entries `device_assign_org {device, platform_seq?}` and `device_unassign_org {device}` (admin;
  with `platform_seq` only if the org has platform access, as for `device_assign`).
  While a device is assigned to the
  organization it is assigned to **every** workgroup of the org, present and future (archived ones stay readable).
  `device_assign_org` is allowed while the device has explicit per-workgroup assignments; the state is their union,
  and the explicit assignments remain after `device_unassign_org`.
  A per-workgroup `device_assign` of an organization
  device is refused (it is assigned already), a `device_unassign` needs an explicit assignment.
  `remove` ends both.
  After a decertification the admin batch owed by the org (04-crypto §4.7) is `device_unassign_org` (when assigned to
  the organization) plus `device_unassign` for every explicit assignment, plus R. "Exclusive for one workgroup" stays
  the per-workgroup `device_assign`.
  Clients decide which devices may receive keys only from signed entries of the
  verified log, never from the hub's lists (`assigned_via`, `assigned_org` are display data).
  *Since
  [ADR-471](471-platform-devices-serve-every-organization.md) ([E-50](../KONZEPT.md#e-50)) a certified platform
  device needs no admin: it appends its own `device_assign_org` to every organization with platform access in which
  it never was a principal, or that it joined by itself and is no longer assigned to; an admin's `remove` keeps it
  out.*
- Rights and keys follow from "assigned": the device reads the org scope and every workgroup scope and is eligible for
  the credential key of every member (04-crypto §2, §6.3 W2).
  The rotation obligation R needs no new rule: after
  `device_unassign_org` it is every workgroup the device can no longer read and the org scope when nothing is left.
- What is distributed, and when:
  - **at the assignment** – the admin's batch carries the entry and wraps of the current `OK`, of every `WK` the admin
    holds (since ADR-058 an admin reads every workgroup, so normally all of them) and of the admin's own `CK`;
  - **right after** – every other key holder adds what it may (catch-up, 04-crypto §5.11): members' clients wrap the
    `WK` of their workgroups and their own `CK`, devices already assigned wrap the workgroup keys they hold.
    A
    workgroup whose keys reach the device only later waits for them like any device that lacks a wrap;
  - **for a new workgroup** – the `wg_create` batch wraps `WK_1` for the organization's devices (they are recipients);
  - **at every rotation** – new epochs are wrapped for them like for every other reader.
- Honest statement (A7, concept §5 point 4 [KONZEPT](../KONZEPT.md#k-5-b4)): "The assignment steers computing capacity, not
  data access" holds for people – nobody gains access to a workgroup through it.
  The device itself must decrypt
  what it runs: a device given to the whole organization holds the keys of every workgroup and can read their tasks,
  chats and whiteboards and the credentials of their members, not only while a task runs there.
  Specification and
  the assignment dialog say so; whoever wants to keep a workgroup off a device assigns the device per workgroup.
- Rotation: `device_unassign_org` makes R every workgroup of the org (archived ones included) and the org scope,
  unless explicit assignments remain; like every rotation today it is one atomic batch built by an admin, who reads
  every workgroup anyway (ADR-058) and wraps the new epochs for every remaining reader.
- Compatibility: older runners and agent tools do not know the new entries and would refuse the org log.
  The hub
  therefore refuses a batch (`409 peer_outdated` with `detail.devices`, as for `admit` in ADR-060) that adds an
  assignment to the organization, or that adds a device (other than by its own `accept`: an enrolling runner verifies
  the served log before it accepts) to an org that uses one, unless every active device member of the org after the
  batch has announced `log.org_assign`.
  Removals and owed rotations are never blocked.
  The agent tool
  of the same release knows the entries; installing it is a rollout step (users of an older tool get `log_type` on
  that org until they update).

### 6. Choosing device and VM
> **Changed by rules [E-78](../KONZEPT.md#e-78) and [E-79](../KONZEPT.md#e-79) (2026-12-11), built with pull request
> #960:** a customer and a customer's agent choose no device.
> Only a platform operator (platform role `operator`)
> names a device for a single task (`POST /v1/tasks`, `PUT /v1/tasks/{task}/placement`; anyone else `403
> placement_forbidden`; "automatic" stays open to every writer).
> A chosen device is a preference, never a bond: the
> scheduler takes it while it is eligible among all candidates (strain counts against it while another device is not strained) and otherwise chooses among all candidates
> (`placement_offline` and `placement_full` are no longer given), a failover or a move of ADR-631 takes the task off
> it like every other task, and a child of the task is placed without it.
> A workgroup has no default device: `PUT
> /v1/workgroups/{wg}/placement` with a device is `403 placement_forbidden` for everyone, a default stored before is
> never applied (`effective_placement` null, `default_stale` true while one is stored).
> A stored choice counts only while the actor of the task's newest `task.placement` audit row holds the role `operator` (a `POST /v1/tasks` with a device writes that row as well), so a device a member stored before rule E-78 counts as no choice.
> The
> text below is the decision of its day; where it says otherwise, this note holds.

- `POST /v1/tasks` takes an optional `placement {device_id, vm_id?}` or `placement: "automatic"` (the scheduler
  chooses and the workgroup default does not apply); without one the workgroup's default applies
  (`GET`/`PUT /v1/workgroups/{wg}/placement`, `wg:write`, audit `wg.placement`), otherwise the choice is automatic.
  Who may write the workgroup may choose (E-11): the user, and therefore the user's agent
  (`agent-platform task create … --device … [--vm …]`).
- The device must be a candidate of the workgroup (assigned directly or through the organization, active, member,
  named in no central certificate as in section 3): otherwise `403 placement_forbidden` – nobody chooses a device not
  assigned to the workgroup, and nobody a central executor (ADR-538 step P1).
  A device a platform
  operator closed for new sessions cannot be chosen anew (`409 placement_invalid`, addendum 11).
  A VM must be a live VM
  of that workgroup on that device (`409 placement_invalid`).
  A default whose device is no longer a candidate is
  ignored (automatic), never an error.
  The hub alone applies this rule and serves its result as `effective_placement`
  with `default_stale` next to the stored `placement` (addendum E-58); clients show it and never check a default.
- The choice is stored with the task (`hub.task.placement_device_id`, `placement_vm_id`) and holds for all of its main
  sessions: the scheduler only considers that device (and, with a VM, only that VM's room); a chosen device that is
  offline or full means waiting for it, with the reasons `placement_offline` / `placement_full` and the action
  "Choose automatically" (`PUT /v1/tasks/{task}/placement`, `task:write`, which also changes the choice of a waiting
  or later session).
  When the device stops being a candidate the task falls back to the automatic choice; when the
  chosen VM is no longer a live VM (deleted, replaced by a newer golden) only the device counts – for the task and for
  a workgroup default alike.
  The hub hands the chosen VM to the runner as `vm_id_pref` in `GET /v1/device/state`.
- Where a session runs is visible everywhere: task and session views show device and VM (existing `device_id`,
  `vm_id`), device lists show every VM with its workgroup and sessions, the agent tool prints them.

### 7. "Full" and "no device" are states, not errors
`POST /v1/tasks` always creates the task.
Without a placement the task stays `scheduling` with one of these reasons
and the hub places it by itself as soon as possible (signals of presence, capacity, log and placement; 15 s sweep):

- Reason: `capacity_exhausted`
  - Category (situation view): `waiting_for_capacity`
  - Meaning and follow-up: every candidate is full; starts by itself
- Reason: `wg_vm_limit`
  - Category (situation view): `waiting_for_capacity`
  - Meaning and follow-up: the workgroup reached `AGENT_HUB_VMS_PER_WG`; starts when one of its VMs has room or the operator raises the setting
- Reason: `device_offline`
  - Category (situation view): `waiting_for_device`
  - Meaning and follow-up: assigned devices are offline; starts when one connects
- Reason: `placement_full`
  - Category (situation view): `waiting_for_capacity`
  - Meaning and follow-up: the chosen device (or VM) is full; action "Choose automatically" (no longer given since rule E-78 point 6, pull request #960: the task goes to another device; kept for tasks stored with it)
- Reason: `no_device`
  - Category (situation view): `waiting_for_device`
  - Meaning and follow-up: no device is assigned; the task view offers "Assign a device" (admins) with the candidates, everyone else sees who can; the org's admins see it in their lists of waiting tasks
- Reason: `placement_offline`
  - Category (situation view): `waiting_for_device`
  - Meaning and follow-up: the chosen device is offline; action "Choose automatically" (no longer given since rule E-78 point 6, pull request #960: the task goes to another device; kept for tasks stored with it)
- Reason: `keys_pending`
  - Category (situation view): `waiting_for_device`
  - Meaning and follow-up: the only devices with room are assigned through the organization and lack the workgroup key; a key holder's client adds it (catch-up) and the task starts
- Reason: `credit_exhausted`
  - Category (situation view): `waiting_for_credit`
  - Meaning and follow-up: the organization's credit is used up (KOR-31); platform devices are skipped, own devices still run; starts once credit is added
- Reason: `platform_access_required`
  - Category (situation view): `waiting_for_device`
  - Meaning and follow-up: no own device and the organization has no access to the operator's devices; the operator sees it (`agent-hub platform waiting`)

Tasks waiting with `no_device` and no candidate, or with `platform_access_required`, are listed for the operator
(`GET /v1/platform/waiting`, root-signed; `agent-hub platform waiting`).
The code `no_device` stays in the error
enumeration for older clients but is no longer answered.

Refusals (ADR-049, amended): the number of refusals in a row is a setting (`AGENT_HUB_CAPACITY_REFUSALS`, default 3).
Reaching it no longer fails the task: the next attempt is created as before but waits (`capacity_exhausted`) and is
not placed before `AGENT_HUB_REFUSAL_HOLD_SECONDS` (default 60) have passed (`hub.session.not_before`), so a device
whose reports lag cannot make the hub loop faster than once a minute; the task starts by itself once there is room.

## Consequences
- With one execution device in operation the change is: a workgroup with more than `AGENT_RUNNER_SESSIONS_PER_VM`
  concurrent sessions gets a second VM on the same device instead of piling into one; tasks are never refused for
  want of a device; device and VM can be chosen; the device can be given to the whole organization.
  Spreading over
  devices starts with a second device.
- Limits can be exceeded by a race between the hub's view and the runner (a session placed on the last place of a
  VM while another starts there); the runner then takes the next VM, which is bounded by its slots.
- The org log of an organization that uses `device_assign_org` cannot be read by runners and agent tools of an older
  release (guarded by the feature check for devices, §5; agent tools by the rollout).
- Interpretation for the client (A7): idea 35 says the assignment steers capacity, "not data access".
  This ADR reads
  it as "no person gains access"; the device itself necessarily holds the keys of every workgroup it may run.
  The
  report of the package puts this reading before the client.

## Alternatives considered
- The hub chooses the VM too: it lacks the runner's live view (pool, golden versions, in-flight clones); the runner
  stays the authority for VMs and the hub for devices, each with a documented order.
- Organization assignment as a hub-side flag that clients expand into per-workgroup entries: the flag would not be
  signed, so a hub could make an admin's client assign a device to a new workgroup.
- Lazy key distribution (a device gets a workgroup key only when a task of that workgroup is placed there): needs a key
  holder online at placement time and still leaves the keys on the device afterwards; recorded as a possible
  hardening.

## Deviation from DESIGN.md
None beyond ADR-001.

## Addendum E-58 (2026-12-04): the hub serves the effective default and takes "automatic"

Owner's rule E-58 ([KONZEPT](../KONZEPT.md), 2026-12-04): "Kann nicht sein, dass irgendwas im Frontend berechnet
wird, was ins Backend gehört."
The web client checked a stored default against the devices and VMs it had loaded (the
rule of section 6), and "Automatic" over a workgroup default needed a second request
(`PUT /v1/tasks/{task}/placement` after `POST /v1/tasks`).

- `GET /v1/workgroups/{wg}` and `GET`/`PUT /v1/workgroups/{wg}/placement` serve, next to the stored `placement`,
  `effective_placement` (the default as new tasks get it, the same function the scheduler uses for a new task,
  `agent_hub.placement.service.effective_default`) and `default_stale` (the stored default no longer holds as stored).
  Nothing is stored for them; they follow the candidates and VMs at every read.
- `POST /v1/tasks` takes `placement: "automatic"`; a repetition compares it with "no stored choice".
  `PUT /v1/tasks/{task}/placement` stays for "Choose automatically" of a waiting task.
- The web client preselects and shows `effective_placement` and sends "Automatic" as `"automatic"`; the agent tool
  prints `effective_placement` and `default_stale` with `wg placement`.
  `task create --auto` of the agent tool names
  `"automatic"` like the composer.
  One visible change: "Automatic" picked in a workgroup's default device dialog now
  stands over a default that holds and clears it (before, the dialog fell back to the default).
