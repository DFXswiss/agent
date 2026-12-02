# ADR-364: VMs on demand and sized by need; the real host is the only limit

Status: Accepted (2026-12-01)

- [KONZEPT](../KONZEPT.md): [§3](../KONZEPT.md#k-3), [§5](../KONZEPT.md#k-5), [§8](../KONZEPT.md#k-8)
- Deviates from DESIGN.md: no
- Summary: A VM is created when it is needed, with the size it needs; there is no count of slots, accounts, work VMs, CI runners or workgroup VMs. Admission looks at the real host only: the memory it really has free beyond a reserve (measured with `vm_stat`), its CPU load, and a bounded promise of the memory given to VMs. Idle VMs give their room back before anyone is refused or waits; a refusal names the short resource. Heartbeat and web show true numbers. This pull request builds the admission, the reclaim of idle work VMs, the pressure watch and the true warning; free sizes, accounts on demand, the workgroup VM sized per task and CI follow as numbered steps

Implements HOT-50. Supersedes the slot formula of ADR-075 addendum 2 and addendum 4 (the budget and the host share
stay, the slot count goes) and completes ADR-059 addendum 4 point 8 (idle task and session VMs yield; until now only
the pool did). Builds on 05-runner.md §3.4 and §3.8 (one admission per device, fewest active first).

## The owner's words (2026-12-01, verbatim)

> wir haben genug speicher und rechenkapazität, es gibt keine knappheit, wenn es irgendwo zu überlastungen kommt dann
> ist es ein bug

On the monitoring page showing "0 von 15 VM-Plätzen" and later "5 von 59 VM-Plätzen, Wenig Kapazität":

> was ist ein vm platz ???

> was ist jetzt los???

And then the principle:

> das ganze konzept ist vollständig falsch gebaut worden.
>
> wenn es eine vm braucht dann wird eine angelegt.
> eine vm wird mit der benötigten grösse angelegt.
> es gibt keine anzahl Test-Computern, CI Runneer, Workspcaes oder so. es wird immer das angelegt was benötigt wird,d.
> ganz flexibel muss das sein. einer braucht viel ram, ein anderer viel core. wir geben den agenten oder den
> testläufen die umgebung die sie brauchen, kein starres konzept mit fester anzahl.

## Context

Production, 2026-12-01 18:15 local, the platform host (36 CPUs, 512 GiB): 54 of 59 "VM slots" taken, "capacity low",
sessions of another organization refused with `capacity_exhausted`. Really in use: 134 GiB of 512 GiB (26 %) and
4.6 cores. The slots were held by 20 running work VMs (12 standard, 1 large, 7 xlarge = 42 slots); 18 of them had not
run a command for more than 10 minutes. Earlier the same day, raising `VM_MEMORY_MIB` from 8 to 32 GiB cut the total
from 59 to 15 slots, all taken, at 21 % real use.

Causes in the code:

1. `vm/capacity.py` counted slots: `floor(budget / (VM_MEMORY_MIB + 208))`, every workgroup VM one slot whatever its
   size, every other VM `ceil(memory / VM_MEMORY_MIB)` slots. Every VM cost the memory it was given, never what it
   uses. A larger default size therefore cut the number of VMs although nothing more was used.
2. `workvm/capacity.py` reported only the warm pool as yielding. Idle task and session VMs, which `RECLAIM` would stop
   at once, counted as held; the hub saw no free slot and the runner never asked them to give way.
3. The warning "weniger als 10 % der VM-Plätze sind frei" described the slot count, not the host.

## Decision

### 1. Principle

A VM is created when a session, a test run, a browser or a CI job needs it, with the cores, memory and disk that one
needs. Nothing fixes how many VMs of any kind run on a device, for a task, an organization or an owner. Pre-warmed VMs
are a speed-up only: they never limit anything and give way first. The real host is the only limit.

### 2. Every fixed number that goes away

| Fixed today | Where | Goes |
|---|---|---|
| VM slots: `vm_slots_total = floor(budget / (VM_MEMORY_MIB + 208))`, one slot per workgroup VM | `vm/capacity.py`, 05 §3.4 | **this PR**: admission by bytes (§3); the two counters stay on the wire only as numbers derived from the bytes (step F1) |
| A VM other than the default size counts `ceil(memory / VM_MEMORY_MIB)` slots | `vm/capacity.py` | **this PR**: every VM counts its own memory |
| Idle task and session work VMs hold their room | `workvm/capacity.py` | **this PR**: they yield and give way before a refusal or a wait |
| Warning "less than 10 % of the VM slots are free" | runner, hub docs, web | **this PR**: warning when the host is really short |
| "N von M VM-Plätzen" in the device list and on the monitoring page | web | **this PR**: memory used of memory available, memory free |
| One size for every workgroup VM: `VM_CPUS` 4, `VM_MEMORY_MIB` 8192, `VM_DISK_GIB` 20 ("a VM does not grow", ADR-075 addendum 3) | `config.py`, `vm/pool.py` | F3 |
| Three work VM sizes `standard` 4/8/50, `large` 8/16/100, `xlarge` 16/32/200, `WORKVM_MAX_SIZE` | `workvm/manager.py` `SIZES`, tool schema, guide | F2 |
| Slot accounts `wvmNN`: a fixed installed set (`accounts.slot_count`, at most `MAX_SLOTS` 100), each with a pf anchor and a pinned SSH port | `workvm/accounts.py`, `workvm install` | F4 |
| Warm pools: workgroup `POOL_SIZE` 1 (fixed), `WORKVM_POOL_SIZE` 1 (0-16), standard size only | `config.py`, `vm/pool.py`, `workvm/manager.py` | F5 |
| CI: sizes copied from the work VM (16-ci-runners.md §7.2), "slot accounts installed per workload kind and class" (§6.6), one warm clone per device | 16-ci-runners.md (pull request #285 not merged, its code is not changed here) | F6 |
| Room of a running workgroup VM bounded by its fixed size (`vm/room.py`, `VM_LOAD_MAX_PERCENT`) | `vm/room.py` | F3 (the rule stays; the VM it measures gets the size the task needs) |

What stays, because it is no count of what may run: the host's measured base need (`HOST_BASE_MIB` 4096,
`MEMORY_RESERVE_MIB`), the host share per VM (`VM_HOST_MIB` 208, measured), the CPU reserve (about 1-2 cores,
`CPU_LOAD_MAX_PERCENT`), the disk quota setting, at most two macOS VMs per Mac (Apple's licence, external), at most two
pool clones in flight (rate protection of one process).

### 3. Admission rule

A new VM - workgroup VM or work, browser, test or later CI VM - of `need` = its memory plus its host share is admitted
when all of these hold, checked in the device's one admission transaction (05 §3.8):

1. **CPU**: the host's 1-minute load per core is within its bound (about 1-2 cores stay free). *Replaced by addendum
   1 (2026-12-02): the VM's vCPUs fit beside the vCPUs of every other VM into the cores minus 2; the load is no input.*
2. **Hard floor of really free memory**: `physical RAM - memory the host really uses now - host reserve - VMs admitted
   but not yet measured >= need`. The host's use is read with `vm_stat` (active + wired + compressor pages, the same
   reading as the device sample of 08-monitoring.md). A new VM may touch all of its memory at once and the reserve is
   still free.
3. **Bounded promise**: `promised + need <= MEMORY_OVERCOMMIT x (physical RAM - host reserve)`, `MEMORY_OVERCOMMIT` = 2.
   `promised` is the memory plus host share of every VM that is not stopped, of every kind. Guests use far less than
   they are given (134 GiB used of about 440 GiB promised on 2026-12-01), but a guest's page cache grows towards its size over time
   and Apple's Virtualization framework gives nothing back by itself (ADR-075 addendum 3); the bound keeps the worst
   case finite.
4. Disk, the macOS licence and the turn (fewest active first) as before.

When the host's memory cannot be read (not macOS, the probe failed) the promise counts as the use: the room is never
larger than with the old rule, but never cut by a count of slots either. A single failed probe (a timeout on a busy
host) does not switch that way at once: the last reading stands in for up to two minutes (`VM_STAT_HOLD_S`). A reading
that cannot be true - below 0 or above the RAM - counts as no reading, so a broken probe never refuses every VM.

**Idle VMs give way first.** When the RAM is short for a request, idle work VMs are stopped before it is refused or
made to wait - least recently used first, `limactl stop`, their disks stay and they start again on their next call
(`RECLAIM`, `WorkVms.give_way`). Idle means no call and no job in progress and either unused for
`WORKVM_IDLE_SECONDS` or no working session that may use it (ADR-059 addendum 4, HOT-32). In the capacity they count
as yielding (without asking the guest for its jobs on every heartbeat; the stop itself checks the jobs again under the
VM's lock). A workgroup VM then still has the existing order: a pool VM, idle work VMs, the least recently used idle VM
of another workgroup. Only when nothing idle is left is the request refused: `capacity_exhausted` with the reason of
the short resource (`memory`, `cpu`, `disk`, `turn`); the hub places the next attempt on a device where it fits.
Running work is never ended.

### 4. How the host is protected from really running out

- At admission: the hard floor (§3.2) - a new VM is admitted only while the memory really free beyond the reserve
  covers all of it - and the bounded promise (§3.3).
- While VMs run: the work VM task runs a **pressure pass** every minute (`WorkVms.pressure_pass`): while the memory
  really free beyond the reserve is negative, or the promise over its bound, idle work VMs give way until it is back.
  Pool entries go first.
- New VMs stop being admitted the moment the floor is reached, and the device reports `capacity_low` and no free room,
  so the hub places elsewhere and the alert `agent-runner-capacity-low` fires.
- The remaining risk is stated plainly: VMs with running work that all grow towards their full size at once can take
  the host below its reserve; then macOS compresses and swaps (slower, nothing is ended), the warning is up and the
  next step is the operator's. The bound of §3.3 caps that worst case at twice the memory above the reserve; F7 makes
  the bound a setting once there are measurements of the guests' growth.

### 5. True numbers

The heartbeat keeps its contract (`common.json#/$defs/capacity`, no schema change), with true values:
`vm_memory_budget_mib` the RAM above the reserve, `vm_memory_used_mib` the memory the host really uses (the promise
when unmeasured), `vm_slots_total` and `vm_slots_free` how many VMs of the default size the RAM above the reserve holds
and how many fit into the really free room now - both derived from the bytes, `vm_slots_free` 0 while the CPU is over
its bound. The hub's warning `capacity_low` (`vm_slots_free < 10 % of vm_slots_total`) therefore says that the host is
really short. The web shows "X of Y GiB memory in use" in the device list and "Z memory free" on the monitoring page;
the words "VM-Plätze" and the old warning are gone. `agent-runner` keeps `promised_mib` and the room in its capacity
(`vm.capacity.Capacity`); the field for the promise on the wire is F1.

### 6. Follow-ups (each its own pull request, in this order)

- **F1 - capacity contract in bytes.** Add `memory_promised_mib`, `memory_free_mib` (really free beyond the reserve),
  `cpu_load_pct` and `capacity_low` (the runner's own verdict) to `common.json#/$defs/capacity` (additive, contract
  note, vectors regenerated by `scripts`), let the hub's scheduler rank by `memory_free_mib` and judge a new VM by
  bytes (`scheduler/core.py` `Fit`, `load.py`), show used / available / promised memory and CPU in the web, then drop
  `vm_slots_total`/`vm_slots_free` from the runner once no hub reads them. `common.json` is bundled by the guest, so the
  guest version and the golden change with it; that is why it is not in this pull request.
  Done in part (DEVICE-CPU, 2026-12-02): `memory_free_mib`, `cpu_load_pct` and its bound `cpu_load_max_pct` are on
  the wire (the guest validates no part of `$defs/capacity`, so neither its version nor the golden changed), the hub's
  `capacity_low` follows the runner's rule on them, and the device card shows a memory and a CPU bar with the reason of
  the warning. The runner's own `capacity_low` verdict is not put on the wire: the hub applies the same rule to these
  three inputs, which also tells which input is short (one verdict would not). Open: `memory_promised_mib`, ranking and
  fitting by bytes in the scheduler, dropping the slot counters.
- **F2 - free sizes for work VMs.** `workvm.request` and the implicit start take `cpus`, `memory_mib` and `disk_gib`
  independently (each with a minimum, no maximum but the host); `standard`, `large`, `xlarge` stay as shorthands.
  Runner: `SIZES` becomes the shorthand table, rows already carry `cpus`/`memory_mib`/`disk_gib`; the pool serves a
  request whose size it matches. Contracts: the MCP tool schema of `workvm.request`, `workvm.state` bodies. Hub: the
  monitoring rows show the size. Tools and guide: the harness text and `13-work-vm.md` §2. `WORKVM_MAX_SIZE` goes.
- **F3 - the workgroup VM sized by the task.** A task (or its session start) names what it needs - cores, memory,
  disk - with the device's defaults when it names nothing; the VM choice (`vm/room.py`, ADR-075 addendum 3) places a
  session that needs more than a running VM has on a new VM of that size instead of squeezing it in; `VM_CPUS`,
  `VM_MEMORY_MIB` and `VM_DISK_GIB` become defaults only. Needs the size in the task and session contracts and in
  `ensure_vm` (clone with the size, `VmSettings.current_size` per row).
- **F4 - slot accounts on demand.** `workvm install` stops creating a fixed set of `wvmNN` accounts, pf anchors and
  pinned ports; the runner creates the isolation unit of a VM when the VM is created and removes it with the VM
  (privileged helper with a narrow sudoers rule, the same per-job accounts 16-ci-runners.md §9.3 asks for). Until then
  the set follows the RAM and never limits before the memory does (ADR-059 addendum 4 point 7).
- **F5 - pools follow demand.** The warm pools hold clones of the sizes asked for most often recently, never count
  against anyone (they already yield), and `WORKVM_POOL_SIZE`/`POOL_SIZE` become the number of warm clones that the
  measured start times justify.
- **F6 - CI on the same rule.** For the CI design of 16-ci-runners.md (pull request #285): §6.6 counts real free memory
  and the bounded promise instead of configured memory per VM, §7.2 takes the job's requested cores and memory (the
  sizes become shorthands), accounts per job (F4) instead of "installed per workload kind and class", and the warm
  clone follows F5.
- **F7 - the overcommit bound as a setting** (`MEMORY_OVERCOMMIT_PERCENT`, A5) once the guests' growth is measured on
  the platform host (memory per VM over a day, 08-monitoring.md samples).

## Consequences

- The production state of 2026-12-01 admits: 54 of 59 "slots" at 26 % real use leaves about 374 GiB really free.
- Raising `VM_MEMORY_MIB` no longer cuts how many VMs run; only the derived counters of the heartbeat change.
- A device that cannot read its memory behaves as before minus the slot count.
- Work VM requests that were waiting for RAM held by idle work VMs start at once.

## Alternatives considered

- **No overcommit (promise <= RAM).** Safe without watching, but the 2026-12-01 host would still be "full" at 26 % use
  whenever the promise reaches the RAM; contradicts "es gibt keine knappheit".
- **Real use only, no bound.** Admits until the floor; a burst of guests growing to their size would take the host far
  below its reserve with nothing left to stop. The bound keeps the worst case finite.
- **Ballooning guests back.** Lima does not expose the balloon device (ADR-075 addendum 3).

## Deviation from DESIGN.md

None.

## Addendum 1 (2026-12-02): no CPU overcommit - VMs never slow each other down

### The owner's words (2026-12-02, verbatim)

> VMs müssen so gebaut sein, dass sie immer optimal laufen; sich gegenseitig ausbremsen darf nicht möglich sein und
> muss technisch unterbunden sein.

Status: Accepted (2026-12-02). Replaces the CPU part of §3.1 (the load bound); the memory rule of §3 stays as it is.

### Context

The platform device (36 cores) ran at a load of 40-46 for hours and showed "Kapazität knapp"; earlier the same day
the VMs that ran there had 152 vCPUs on 36 cores, about four times as many. The admission (§3.1) judged a new VM by the
host's 1-minute load. That stops new VMs only once the host is already overloaded and does nothing for the VMs already
running: they compete for the cores. One jest run measured 73 % of its time waiting for a CPU inside a 4-vCPU VM while
other VMs ran `pytest -n 12`. Memory had no such problem: it is admitted by the full size of every VM.

### Decision

1. **Admission by reserved vCPUs, not by load.** Every VM reserves its vCPUs while it is not stopped - workgroup VMs
   and their warm pool, VMs being started or cloned (a restart of a VM of an older size with its own size), work,
   login, browser and test run VMs, CI VMs, the warm work VM pool and the build VMs of the golden and work image builds
   (point 7). The sum over all of them never exceeds the device's cores minus `HOST_CPU_RESERVE`:

       vcpu budget = cores - HOST_CPU_RESERVE          (vm.capacity.vcpu_budget)
       a new VM of n vCPUs is admitted when  reserved + in flight + n <= vcpu budget

   `HOST_CPU_RESERVE` = 2 cores: outside every vCPU the host runs macOS, the runner with its PostgreSQL, and per VM its
   Lima host agent and the Virtualization framework's device threads (disk, network, console) - the work a guest waits
   for. §2 of this ADR already kept "about 1-2 cores" free for it; 2 is that bound, fixed (the host's own need does not
   grow with the cores). The 36-core device: **34 vCPUs** for VMs, e.g. 8 workgroup VMs of 4 vCPUs (32) and one
   `standard` work VM would not fit (36 > 34): it waits until 4 vCPUs are free; 6 workgroup VMs (24) leave room for two
   `standard` work VMs (8), or one `large` (8) - or one `xlarge` (16) not at all until two more VMs stop.
   The load is no input any more; the setting `CPU_LOAD_MAX_PERCENT` is retired (ignored when set) and the load is
   reported for the monitoring only (`cpu_load_pct`). The same one admission, the same one transaction (05-runner.md
   §3.8): the vCPUs of the workgroup VMs in flight count from their admission (`Admission.pending_cpus`), waiting
   requests keep the vCPUs they need from newer ones (`Admission.ahead`, reason `turn`).
2. **A VM that does not fit waits.** A work VM request waits in its queue (reason `cpu`, logged on each change and named
   when it times out: "waiting for CPU"); a workgroup VM is refused with `capacity_exhausted` `cpu` and the hub places
   the next attempt on a device with free vCPUs (point 4). Before it waits or is refused, idle work VMs give way with
   their vCPUs (`RECLAIM` and `WorkVms.give_way` take `need_cpus`), then a pool VM, then the least recently used idle
   workgroup VM of another workgroup - running work is never ended. After each step the vCPUs are read again from the
   rows: a VM that backed off (it became busy) still holds its vCPUs, and the start never overcommits.
3. **Every running VM keeps its vCPUs; nothing gives it more.** A VM is cloned with exactly its `cpus` (`limactl clone
   --set .cpus=N`, Lima's `vz` driver sets `VZVirtualMachineConfiguration.cpuCount`); a running VM never changes its
   size (ADR-075 addendum 3, 05-runner.md §3.3.2), so the vCPUs it reserved are all it can ever use. What Apple's
   Virtualization framework allows and does not allow:
   - **Allows**: a fixed vCPU count per VM (`cpuCount`, between `minimumAllowedCPUCount` and
     `maximumAllowedCPUCount`). Each vCPU runs as one host thread, so a VM never uses more cores than its vCPUs - that
     is the hard upper bound per VM this rule relies on.
   - **Does not allow**: a CPU quota or shares per VM, pinning vCPUs to cores (no affinity on Apple silicon), or a QoS
     class per VM - every vCPU runs like a high-QoS host thread whatever the guest does, and `maximumAllowedCPUCount`
     may exceed the physical cores. Nothing stops the framework itself from overcommitting; this admission is what
     does. `taskpolicy`/`renice` on the VM's process could lower its priority but bounds nothing, so it is not used.
   - **Remaining**: the cores of the device include its efficiency cores; a vCPU the scheduler puts there runs slower.
     The host reserve absorbs the host's own threads (macOS, the runner, its store, the Lima host agents); a host that
     needs more than 2 cores for itself can still take time from the VMs - the device sample (08-monitoring.md) shows
     it. Build VMs are no host load: they are admitted like every VM (point 7).
4. **Placement across devices.** A current runner's `vm_slots_free` counts only VMs of the default size whose memory
   **and** vCPUs fit, so a device whose cores are reserved offers no slot and the hub places elsewhere; among devices
   with the same level and free slots the one with more free vCPUs goes first, then more free memory
   (`scheduler.core.ranked`). The heartbeat reports `vcpus_total` and `vcpus_reserved` (contracts/changes/DEVICE-VCPU.md);
   the capacity warning is up when less than 10 % of the vCPU budget is free (the rule of the memory). The device card
   shows the reserved vCPUs of the budget and the free ones beside the memory bar (#430/#450); the monitoring page shows
   them per device; `agent-runner status` prints `vcpus_total`, `vcpus_reserved` and `vcpus_free`; the metrics are
   `agent_runner_device_vcpus`, `agent_runner_device_vcpus_reserved`, `agent_runner_workvm_vcpus_free` and
   `agent_runner_workvm_requests_waiting_cpu`.
5. **Jobs fit their VM.** Inside a VM every "auto" resolves to its vCPUs; the job helper already runs every job in a
   slice capped at vCPU - 1 and gives `pytest -n auto` vCPU - 1 workers (HOT-45). A worker count the call sets itself
   wins in the helper, so the runner now caps `PYTEST_XDIST_AUTO_NUM_WORKERS` of the call to vCPU - 1 before the job
   starts (`workvm.jobs.worker_env`), and 13-work-vm.md §2.1 states the rule for repository authors next to the
   resource declaration (ADR-390): workers follow the VM, never a fixed count above the declared `cpus`. A job that
   still oversubscribes its own VM (an explicit `-n 12`) slows only its own slice - the slice quota and the host bound
   of point 3 keep it from the control channel and from every other VM.
6. **Migration.** Deployed onto a device that already runs more vCPUs than its budget, nothing running is stopped or
   ended. `vcpus_reserved` shows the excess, the warning is up, and every new VM waits (`cpu`) until VMs stop or end and
   the sum is back under the budget; idle work VMs give way to a waiting request as usual. Roll-out: hub first, then
   runners (an older hub closes a heartbeat with the new counters).
7. **Builds.** The golden build (`agent-runner image build`) and the work image build (`agent-runner workvm image
   build`) run in their own process - an operator's command or the scheduled maintenance run - and start a real VM. They
   pass the same admission through a hold in the store (`runner.vcpu_hold`, migration `0057_vcpu_hold`, `vm.holds`),
   one per build process (`<kind>-<pid>`): the build asks with its vCPUs and memory and waits; the daemon grants holds
   under its admission lock when they fit now (`VmManager.hold_pass`, every 5 s), a waiting hold keeps a ticket so
   newer requests leave it the room, a granted hold counts like a running VM everywhere until the build deletes it,
   and the hold of a build whose process ended goes. Only the daemon knows the VMs it is starting, so a build never
   grants itself while a daemon runs. Without one (no store connection of `application_name` `agent-runner`) the build
   grants itself once its vCPUs fit beside every VM and every granted hold, looking and granting in one transaction
   under an advisory lock, so two builds never both take the last vCPUs; a daemon that starts passes that lock once
   before its first admission decision (`Admission.after_builds`) and so counts every grant a build made itself. A
   hold not granted within an hour ends the build with `capacity_exhausted` `cpu`. The work image build VM is started
   with the size its hold reserves (a standard work VM), not the template's.

### Consequences

- VMs never compete for cores: the sum of their vCPUs fits the cores the host leaves them.
- Fewer VMs run at once on a device whose guests are mostly idle; a busy device places sessions on other devices and
  work VM requests wait instead of running slowly. Small devices feel it most: a device of 8 cores (6 vCPUs) runs one
  workgroup VM of 4 vCPUs and no `standard` work VM beside it; such a device lowers `VM_CPUS`.
- The load bar of the device card becomes a vCPU bar; an older runner still shows its load bar.

### Alternatives considered

- **Keep the load bound, lower it.** Still judges after the fact and does nothing for running VMs.
- **Overcommit by a fixed factor (e.g. 1.5x).** VMs would still slow each other down whenever they are busy together -
  against the owner's rule.
- **Bound each VM's host CPU** (quota, shares, pinning): the Virtualization framework offers none of them (point 3).
