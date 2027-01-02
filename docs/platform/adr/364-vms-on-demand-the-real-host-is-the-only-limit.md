# ADR-364: VMs on demand and sized by need; the real host is the only limit

Status: Accepted (2026-12-01)
Amended by [ADR-1085](1085-vm-sizes-are-cpu-packages.md) (2026-12-14, rule E-84): the free sizes of step F2 are replaced by the size tables of the device classes (M6: 1, 2, 4, 8 or 12 cores; M5: 1, 2, 4, 8 or 16), `standard`, `large` and `xlarge` stay no shorthand of an input;
the session VM takes the cores of its workgroup and the pools take `VM_POOL_CPUS`, which replace `VM_CPUS` and `VM_MEMORY_MIB`; every VM has 15 GiB disk per core in place of `VM_DISK_GIB` and the named disks; `WORKVM_MAX_SIZE` becomes `WORKVM_MAX_CPUS`; admission and capacity are unchanged.
Amended by the [addendum of 2026-12-15](#addendum-2026-12-15-while-the-memory-is-measured-the-measured-room-alone-decides): while the host's memory is measured, the bound of §3.3 holds back nothing.
Amended by [ADR-820](820-a-device-decides-nothing.md) (2026-12-21, rule E-76, work package WP-00): the settings below (`VM_POOL_CPUS`, `VM_CPUS`, `VM_MEMORY_MIB`, `POOL_SIZE`, `WORKVM_POOL_SIZE`, `WORKVM_IDLE_SECONDS`, `WORKVM_MAX_CPUS`, `WORKVM_MAX_SIZE`) are the hub's `vm_size`, `pool.session`, `pool.workvm`, `idle.workvm_s` and `workvm.max_size`, sent in the device state's `decisions`.
Amended by [ADR-2928](2928-a-device-takes-work-by-what-its-disk-really-holds.md) and DFXswiss/agent#3088 (2026-12-27, `contracts/changes/VM-SLOTS.md`): §5 and the addendum of 2026-12-04: `vm_slots_total`, `vm_slots_free`, `session_limit` and the reason `slots` are gone, which ends the last part of step F1; a runner that reports no free memory has the reason `unreported`.
Amended by [ADR-5806](5806-an-agent-ends-with-its-job-and-leaves-nothing-on-the-device.md) (2027-01-02, rule [E-109](../KONZEPT.md#e-109)): addendum 1, point 7: the refusal `vm_full` and the wait of a resume tied to its VM fall away with the last suspend (step 9 of ADR-5806), because no session is resumed on its own VM any more.
Amended by [ADR-5856](5856-no-warm-vm-pool.md) (2027-01-02): both warm pools are removed, so no VM is started ahead of demand, and only idle VMs give way to a start that needs room.

- [KONZEPT](../KONZEPT.md): [§3](../KONZEPT.md#k-3), [§5](../KONZEPT.md#k-5), [§8](../KONZEPT.md#k-8)
- Deviates from DESIGN.md: no
- Summary: A VM is created when it is needed, with the size it needs; there is no count of slots, accounts, work VMs, CI runners or workgroup VMs.
  Admission looks at the real host only: the memory it really has free beyond a reserve (measured with `vm_stat`), its CPU load, and a bounded promise of the memory given to VMs.
  Idle VMs give their room back before anyone is refused or waits; a refusal names the short resource.
  Heartbeat and web show true numbers.
  This pull request builds the admission, the reclaim of idle work VMs, the pressure watch and the true warning; free sizes, accounts on demand, the workgroup VM sized per task and CI follow as numbered steps

Implements HOT-50.
Supersedes the slot formula of ADR-075 addendum 2 and addendum 4 (the budget and the host share
stay, the slot count goes) and completes ADR-059 addendum 4 point 8 (idle task and session VMs yield; until now only
the pool did).
Builds on 05-runner.md §3.4 and §3.8 (one admission per device, fewest active first).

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
sessions of another organization refused with `capacity_exhausted`.
Really in use: 134 GiB of 512 GiB (26 %) and
4.6 cores.
The slots were held by 20 running work VMs (12 standard, 1 large, 7 xlarge = 42 slots); 18 of them had not
run a command for more than 10 minutes.
Earlier the same day, raising `VM_MEMORY_MIB` from 8 to 32 GiB cut the total
from 59 to 15 slots, all taken, at 21 % real use.

Causes in the code:

1. `vm/capacity.py` counted slots: `floor(budget / (VM_MEMORY_MIB + 208))`, every workgroup VM one slot whatever its
   size, every other VM `ceil(memory / VM_MEMORY_MIB)` slots.
   Every VM cost the memory it was given, never what it
   uses.
   A larger default size therefore cut the number of VMs although nothing more was used.
2. `workvm/capacity.py` reported only the warm pool as yielding.
   Idle task and session VMs, which `RECLAIM` would stop
   at once, counted as held; the hub saw no free slot and the runner never asked them to give way.
3. The warning "weniger als 10 % der VM-Plätze sind frei" described the slot count, not the host.

## Decision

### 1. Principle

A VM is created when a session, a test run, a browser or a CI job needs it, with the cores, memory and disk that one
needs.
Nothing fixes how many VMs of any kind run on a device, for a task, an organization or an owner.
Pre-warmed VMs
are a speed-up only: they never limit anything and give way first.
The real host is the only limit.

### 2. Every fixed number that goes away

- Fixed today: VM slots: `vm_slots_total = floor(budget / (VM_MEMORY_MIB + 208))`, one slot per workgroup VM
  - Where: `vm/capacity.py`, 05 §3.4
  - Goes: **this PR**: admission by bytes (§3); the two counters stay on the wire only as numbers derived from the bytes (step F1)
- Fixed today: A VM other than the default size counts `ceil(memory / VM_MEMORY_MIB)` slots
  - Where: `vm/capacity.py`
  - Goes: **this PR**: every VM counts its own memory
- Fixed today: Idle task and session work VMs hold their room
  - Where: `workvm/capacity.py`
  - Goes: **this PR**: they yield and give way before a refusal or a wait
- Fixed today: Warning "less than 10 % of the VM slots are free"
  - Where: runner, hub docs, web
  - Goes: **this PR**: warning when the host is really short
- Fixed today: "N von M VM-Plätzen" in the device list and on the monitoring page
  - Where: web
  - Goes: **this PR**: memory used of memory available, memory free
- Fixed today: One size for every workgroup VM: `VM_CPUS` 4, `VM_MEMORY_MIB` 8192, `VM_DISK_GIB` 20 ("a VM does not grow", ADR-075 addendum 3)
  - Where: `config.py`, `vm/pool.py`
  - Goes: F3
- Fixed today: Three work VM sizes `standard` 4/8/50, `large` 8/16/100, `xlarge` 16/32/200, `WORKVM_MAX_SIZE`
  - Where: `workvm/manager.py` `SIZES`, tool schema, guide
  - Goes: F2
- Fixed today: Slot accounts `wvmNN`: a fixed installed set (`accounts.slot_count`, at most `MAX_SLOTS` 100), each with a pf anchor and a pinned SSH port
  - Where: `workvm/accounts.py`, `workvm install`
  - Goes: F4
- Fixed today: Warm pools: workgroup `POOL_SIZE` 1 (fixed), `WORKVM_POOL_SIZE` 1 (0-16), standard size only
  - Where: `config.py`, `vm/pool.py`, `workvm/manager.py`
  - Goes: F5
- Fixed today: CI: sizes copied from the work VM (16-ci-runners.md §7.2), "slot accounts installed per workload kind and class" (§6.6), one warm clone per device
  - Where: 16-ci-runners.md (pull request #285 not merged, its code is not changed here)
  - Goes: F6
- Fixed today: Room of a running workgroup VM bounded by its fixed size (`vm/room.py`, `VM_LOAD_MAX_PERCENT`)
  - Where: `vm/room.py`
  - Goes: F3 (the rule stays; the VM it measures gets the size the task needs)

What stays, because it is no count of what may run: the host's measured base need (`HOST_BASE_MIB` 4096,
`MEMORY_RESERVE_MIB`), the host share per VM (`VM_HOST_MIB` 208, measured), the CPU reserve (about 1-2 cores,
`CPU_LOAD_MAX_PERCENT`), the disk quota setting, at most two macOS VMs per Mac (Apple's licence, external), at most two
pool clones in flight (rate protection of one process).

### 3. Admission rule

> **Amended by [ADR-819](819-one-load-score-per-device.md) (2026-12-08, rule E-71).**
> The VM of a session the hub placed is no longer refused for the
> CPU: the runner measures and reports its CPU use and the hub places by it.
> A session's VM is refused only for
> what is physically impossible (`memory`, `turn`, `disk`, `macos`, a VM that cannot be cloned or booted); the CPU
> check stays for work, browser, test and CI VMs and for the warm pool.

A new VM - workgroup VM or work, browser, test or later CI VM - of `need` = its memory plus its host share is admitted
when all of these hold, checked in the device's one admission transaction (05 §3.8):

1. **CPU**: the host's 1-minute load per core is within its bound (about 1-2 cores stay free).
   *Changed by Release 44
   (HOT-50, 05-runner.md §3.8): the admission judges by the cores really idle (`top`), less 1 core per VM that boots;
   a session needs 1 idle core, a work, browser, test or CI VM that core above the host's reserve and 1 more.*
   Amended 2026-12-03
   (DFXswiss/agent#523): a work VM waiting in its queue is held back by the CPU only while another start of that
   queue boots (`Demand.booting`), so on a busy host the starts go one after the other at the host's pace instead of
   all waiting until the 1-minute average has fallen; workgroup VMs, CI VMs and the pool refill keep the hard bound.
2. **Hard floor of really free memory**: `physical RAM - memory the host really uses now - host reserve - VMs admitted
   but not yet measured >= need`.
   The host's use is read with `vm_stat` (active + wired + compressor pages - amended by ADR-953 decision 1:
   anonymous less purgeable + wired + compressor, the file cache is free -, the same
   reading as the device sample of 08-monitoring.md).
   A new VM may touch all of its memory at once and the reserve is
   still free.
3. **Bounded promise**: `promised + need <= MEMORY_OVERCOMMIT x (physical RAM - host reserve)`, `MEMORY_OVERCOMMIT` = 2.
   `promised` is the memory plus host share of every VM that is not stopped, of every kind.
   Guests use far less than
   they are given (134 GiB used of about 440 GiB promised on 2026-12-01), but a guest's page cache grows towards its size over time
   and Apple's Virtualization framework gives nothing back by itself (ADR-075 addendum 3); the bound keeps the worst
   case finite.
4. Disk, the macOS licence and the turn (fewest active first) as before.

When the host's memory cannot be read (not macOS, the probe failed) the promise counts as the use: the room is never
larger than with the old rule, but never cut by a count of slots either.
A single failed probe (a timeout on a busy
host) does not switch that way at once: the last reading stands in for up to two minutes (`VM_STAT_HOLD_S`).
A reading
that cannot be true - below 0 or above the RAM - counts as no reading, so a broken probe never refuses every VM.

**Idle VMs give way first.**
When the RAM is short for a request, idle work VMs are stopped before it is refused or
made to wait - least recently used first, `limactl stop`, their disks stay and they start again on their next call
(`RECLAIM`, `WorkVms.give_way`).
Idle means no call and no job in progress and either unused for
`WORKVM_IDLE_SECONDS` or no working session that may use it (ADR-059 addendum 4, HOT-32).
In the capacity they count
as yielding (without asking the guest for its jobs on every heartbeat; the stop itself checks the jobs again under the
VM's lock).
A workgroup VM then still has the existing order: a pool VM, idle work VMs, the least recently used idle VM
of another workgroup.
Only when nothing idle is left is the request refused: `capacity_exhausted` with the reason of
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
its bound (ended by [ADR-819](819-one-load-score-per-device.md) §8: the free slots follow the RAM only).
The hub's warning `capacity_low` (`vm_slots_free < 10 % of vm_slots_total`) therefore says that the host is
really short.
The web shows "X of Y GiB memory in use" in the device list and "Z memory free" on the monitoring page;
the words "VM-Plätze" and the old warning are gone.
(Amended by [ADR-760](760-one-presentation-of-a-device.md),
2026-12-07: "memory free" is no longer shown; the device's one card on "Devices" carries the memory bar, and the
monitoring page shows no device.)
`agent-runner` keeps `promised_mib` and the room in its capacity
(`vm.capacity.Capacity`); the field for the promise on the wire is F1.

Addendum (owner, 2026-12-04: "Hier verstehe ich nicht, warum der sagt, dass die Kapazität knapp ist.
Berechnet er das
irgendwie falsch?"): a device showed "Kapazität knapp: Arbeitsspeicher" with 12.4 GB of its RAM measurably free,
because its one free figure was the room less its queue.
The warning now names what is short
(`contracts/changes/CAPACITY-STATE.md`): the really free RAM, the promise of §3.3 ("Alle VM-Plätze zugesagt" - "place"
here means the room the bounded promise leaves, not a counted slot), the device's queue, the CPU, or for a runner that
reports no free memory its VM slots ("Kapazität knapp: VM-Plätze", an older runner only).
The warning itself is the one
of this section.

### 6. Follow-ups (each its own pull request, in this order)

> **Amended by [ADR-819](819-one-load-score-per-device.md) (2026-12-08, rule E-71).**
> Of step F1 (DEVICE-CPU) the two heartbeat counters `cpu_load_pct`
> and `cpu_load_max_pct`, the reason `cpu` of the capacity warning and the CPU bar against the admission's bound
> are ended: the heartbeat carries the real CPU use and RAM use of the device (`cpu_use_pct`, `memory_use_pct`),
> and the device card shows the load score with a CPU and a RAM bar.
> The memory counters, `capacity_low` with its
> memory reasons and the admission by physically free RAM stay.

- **F1 - capacity contract in bytes.**
  Add `memory_promised_mib`, `memory_free_mib` (really free beyond the reserve),
  `cpu_load_pct` and `capacity_low` (the runner's own verdict) to `common.json#/$defs/capacity` (additive, contract
  note, vectors regenerated by `scripts`), let the hub's scheduler rank by `memory_free_mib` and judge a new VM by
  bytes (`scheduler/core.py` `Fit`, `load.py`), show used / available / promised memory and CPU in the web, then drop
  `vm_slots_total`/`vm_slots_free` from the runner once no hub reads them.
  `common.json` is bundled by the guest, so the
  guest version and the golden change with it; that is why it is not in this pull request.
  Done in part (DEVICE-CPU, 2026-12-02): `memory_free_mib`, `cpu_load_pct` and its bound `cpu_load_max_pct` are on
  the wire (the guest validates no part of `$defs/capacity`, so neither its version nor the golden changed), the hub's
  `capacity_low` follows the runner's rule on them, and the device card shows a memory and a CPU bar with the reason of
  the warning.
  The runner's own `capacity_low` verdict is not put on the wire: the hub applies the same rule to these
  three inputs, which also tells which input is short (one verdict would not).
  Open: `memory_promised_mib`, ranking and
  fitting by bytes in the scheduler, dropping the slot counters.
  Done further (CAPACITY-STATE, 2026-12-04): `memory_promised_mib` with its bound `memory_promise_max_mib`, the measured
  free memory and the device's queue are on the wire, `memory_free_mib` is the room before the queue again, and the hub
  names the reason of the warning (`capacity_reasons`: `cpu`, `memory`, `promised`, `queued`, `slots`) in every device
  list.
  Open: fitting by bytes in the scheduler, dropping the slot counters.
- **F2 - free sizes for work VMs.**
  `workvm.request` and the implicit start take `cpus`, `memory_mib` and `disk_gib`
  independently (each with a minimum, no maximum but the host); `standard`, `large`, `xlarge` stay as shorthands.
  Runner: `SIZES` becomes the shorthand table, rows already carry `cpus`/`memory_mib`/`disk_gib`; the pool serves a
  request whose size it matches.
  Contracts: the MCP tool schema of `workvm.request`, `workvm.state` bodies.
  Hub: the
  monitoring rows show the size.
  Tools and guide: the harness text and `13-work-vm.md` §2.
  `WORKVM_MAX_SIZE` goes.
- **F3 - the workgroup VM sized by the task.**
  A task (or its session start) names what it needs - cores, memory,
  disk - with the device's defaults when it names nothing; the VM choice (`vm/room.py`, ADR-075 addendum 3) places a
  session that needs more than a running VM has on a new VM of that size instead of squeezing it in; `VM_CPUS`,
  `VM_MEMORY_MIB` and `VM_DISK_GIB` become defaults only.
  Needs the size in the task and session contracts and in
  `ensure_vm` (clone with the size, `VmSettings.current_size` per row).
- **F4 - slot accounts on demand.**
  `workvm install` stops creating a fixed set of `wvmNN` accounts, pf anchors and
  pinned ports; the runner creates the isolation unit of a VM when the VM is created and removes it with the VM
  (privileged helper with a narrow sudoers rule, the same per-job accounts 16-ci-runners.md §9.3 asks for).
  Until then
  the set follows the RAM and never limits before the memory does (ADR-059 addendum 4 point 7).
- **F5 - pools follow demand.**
  The warm pools hold clones of the sizes asked for most often recently, never count
  against anyone (they already yield), and `WORKVM_POOL_SIZE`/`POOL_SIZE` become the number of warm clones that the
  measured start times justify.
- **F6 - CI on the same rule.**
  For the CI design of 16-ci-runners.md (pull request #285): §6.6 counts real free memory
  and the bounded promise instead of configured memory per VM, §7.2 takes the job's requested cores and memory (the
  sizes become shorthands), accounts per job (F4) instead of "installed per workload kind and class", and the warm
  clone follows F5.
- **F7 - the overcommit bound as a setting** (`MEMORY_OVERCOMMIT_PERCENT`, A5) once the guests' growth is measured on
  the platform host (memory per VM over a day, 08-monitoring.md samples).

> **Addendum 1 (2026-12-01): every VM keeps a reserve.**
> The owner, on the VM list showing "8,0 GB belegt von 8 GB"
> for three VMs, verbatim:
>
> > wie kann ich wissen ob es innerhalb der vm speicherdruck gibt oder nicht? das wäre wichtig zu wissen! vm dürfen
> > nicht am anschlag laufen sondern müssen immer reserve frei haben denke ich.
>
> Measured the same day at 21:22 local, on the runner device (512 GiB, 97 % free): two of the three VMs had 63 % and
> 65 % of their memory available and no pressure.
> The third, `vm-54eeaeb1` (12 vCPUs, 8 GiB), carried 22 sessions, 13
> of them working: 1.0 of 7.7 GiB available (12 %), 0.1 GiB free, no swap, memory pressure `some avg60=0.13`.
> Its
> placement log shows how: session after session with `reason=preferred fits=yes` at `available_mib` 2983, 2782, 2383,
> 2093, 1899, 1839 (largest task about 1 GiB, so 0.9-2.0 GiB were left each time - the room check kept only 10 %,
> 0.8 GiB), then `fits=no available_mib=1464 need_mib=986 … stay=subagent` and `fits=unknown … stay=subagent`:
> subagents were placed into the full VM.
> Only then it counted as full.
> The host value the web shows says nothing
> about this: the VZ process holds the whole VM after a while.
>
> 1. **Reserve rule.**
>    After a placement the VM keeps the larger of 25 % of its RAM and 2 GiB available
>    (`vm.room.RESERVE_FRACTION`, `RESERVE_MIB`; 2 GiB for the 8 GiB VMs of today, about 8 GiB for a VM of 32 GiB - a
>    quarter of the RAM its kernel reports, a little below the configured size).
>    A VM whose kernel reports memory
>    pressure (PSI `some avg60` above 0.1 % or any `full avg60`) or that uses more than 256 MiB of its swap
>    (`SWAP_USED_MIB`, point 4) takes no new session whatever its numbers say.
>    Why 2 GiB: with it the VM of 2026-12-01 would have taken none of its last six sessions (each left
>    less than 2 GiB), it showed pressure at 1.0 GiB, and 2 GiB is the room of two more tasks of the measured largest
>    size growing (subagents, a build) before the VM gets there.
>    Why 25 % on larger VMs: their tasks are larger, and a
>    fixed 2 GiB would be 6 % of 32 GiB.
>    Not enough room: the session gets another running VM with room, a stopped VM
>    or a new VM (05-runner.md §3.3).
> 2. **Subagents.**
>    A new subagent has its own empty workspace and reaches its parent only through the runner, so a
>    parent's VM below the reserve is left like any VM (`reason=moved`; formerly `stay=subagent`).
>    A resumed subagent
>    has its conversation only on its VM and no checkpoint: it waits there for room (point 7).
> 3. **Running VMs.**
>    The rule is measured at every placement, so a VM that falls below its reserve or shows pressure
>    while it runs takes no new session from that moment, and a resumed main session with a complete checkpoint wakes on
>    another VM (`reason=moved`, HOT-48).
>    A running VM cannot get more memory: Lima's `vz` fixes the RAM at the start and
>    does not expose the balloon (ADR-075 addendum 3), so growing means stopping it - which the move above already does
>    better, without stopping anyone.
>    New VMs keep the device's default size (`VM_MEMORY_MIB`) until step F3 sizes the
>    workgroup VM by the task; the reserve then scales with the VM through the 25 %.
> 4. **Swap as a safety net.**
>    Every session VM gets compressed swap in RAM (zram, a quarter of the RAM, at most
>    4 GiB, zstd; `images/files/etc/systemd/zram-generator.conf`).
>    Under a sudden peak the kernel then pages out
>    instead of ending a session's process; zstd packs such memory about 3:1, so 2 GiB of swap in an 8 GiB VM cost about
>    0.7 GiB of RAM when full.
>    No swap file on the VM disk: that is the host's disk, and paging there slows every VM of
>    the device.
>    Swap is a net, not capacity: a VM that uses more than 256 MiB of it takes no new task (point 1;
>    background reclaim moves cold pages to zram without stalls, so PSI alone would not show it).
>    Those pages stay until
>    their process ends, hours after a peak, so swap bars new tasks only: not a resume of a task on the VM and not the
>    light of the monitoring (the guest reports it as `swap_used_bytes`).
>    Each
>    session keeps a hard bound: `MemoryMax=4G` plus `MemorySwapMax=512M` (`agent_guest.sandbox.unit.SWAP_MAX`), so a
>    runaway session cannot take the whole zram from the others.
>    Whether the image really brings zram up shows in
>    `agent_runner_vm_guest_swap_total_bytes` per VM (0: no swap device); a check in the image build or the guest
>    health is a follow-up.
>    Work VMs are whole machines of their task with 8-32 GiB and are left as they are.
> 5. **Measurements, monitoring and alert.**
>    The guest reports the memory inside the VM in `GET /v1/metrics`: PSI
>    `some`/`full` `avg10`/`avg60`, `oom_kills` and the swap total came with the platform overview (#385,
>    `contracts/changes/FLEET.md`), the swap in use with this addendum (`swap_used_bytes`,
>    `contracts/changes/HOT-50-reserve.md`).
>    The placement reads them (`vm.room`).
>    Monitoring and alert are the ones of
>    #385 (08-monitoring.md §1.1): the light of each VM (`ok`, `tight`, `full`, `agent_runner_vm_memory_state`), its
>    series and the alert `agent-runner-vm-memory`, which fires on available memory below its reserve, `full`
>    pressure or an OOM kill.
>    That light keeps its own, lower reserve (10 % of the RAM): it shows a VM that ran short
>    after its tasks grew, while the placement above keeps the larger reserve so that no new task takes a VM there.
>    Whether both shall use one reserve is an open question to the owner (2026-12-03).
> 6. **The incident of the same evening, as evidence.**
>    The VM `vm-54eeaeb1` ran on: at 21:43 local its placement
>    logged `session_room … fits=no available_mib=0`.
>    At 21:40 six agents there ended at once; their tasks reported
>    `session.error hook_handler_failed` twice and then nothing, the VM had no `agent-session-*` unit left for them (6
>    active units for 11 sessions the hub listed as working), and the guest logged `agent-guest-api: Request timed out`
>    throughout.
>    The hub kept all six as working - no `agent_exited`, no `failed`, no alert - until a person looked
>    into the VM; among them an npm release the owner waited for.
>    The kernel counter `oom_kill` of the VM stayed 0: the
>    processes were not ended by the kernel but quit or were ended when no memory was left.
>    So `oom_kill` alone does
>    not show a VM at its limit: the alert `agent-runner-vm-memory` also hangs on the available memory and the
>    pressure, which showed this VM short well before 21:40; the OOM alarm is an addition (another VM counted
>    `oom_kill` 1 when a session there ended with `agent_exited` at 21:21).
>    The reserve
>    rule keeps a VM from getting there, and a session started again goes through the same placement, so it lands
>    only on a VM that keeps its reserve after it (test
>    `test_a_restart_after_an_agent_ended_on_a_full_vm_lands_in_a_vm_that_keeps_its_reserve`).
>    Detecting a session
>    whose agent or unit is gone within seconds and starting it again is HOT-51 (its own pull request), not this
>    addendum.
> 7. **No start in a VM without its reserve (2026-12-02).**
>    At 02:45 local a session VM of 8 GiB had 0.4 GiB free
>    and 16 session units, its two guest services held 2.1 GiB, and new subagents were still placed there
>    (`reason=preferred … fits=unknown passed_over=none stay=subagent`, the code before this addendum).
>    The instruction
>    of that night: a start in a VM without reserve must not happen any more, and when a subagent has to go to another
>    VM than its main session for that, it must work.
>    Five review rounds of this addendum found these ways the first
>    version still did it, all closed now (`vm.lifecycle`, `vm.room`, 05-runner.md §3.3.1):
>    - A session whose move off a full VM found no other VM stayed there (`stay=capacity_exhausted`).
>      A new session
>      is now refused with that code (the hub places the next attempt of a main session); a resume waits.
>    - Another session of the task working on the VM kept even a new main session there (`stay=task_active`).
>      Only a
>      resume on its own VM is tied now; a new session always leaves.
>    - A resume tied to its VM (a resumed subagent, `subagent_resume`; a main session without a complete checkpoint,
>      `task_active` or the checkpoint's hold) was started there whatever the VM had left.
>      A main session with a
>      complete checkpoint now moves, also away from working sessions of its task, unless its own VM has room for it.
>      Its task is on the VM already and counted in what is used, so it needs room for itself only:
>      512 MiB above the reserve and no memory pressure (`vm.room.Room.takes_resume`; judging it like a new task would
>      count its own task twice and keep a main session from its own subagents).
>      Without that it is refused with
>      `vm_full` and waits for room.
>      The resume places the session before any transition, so a waiting session stays
>      `suspended` - it does not count as working on the VM, nothing reaches the hub, and the hub's watchdog of
>      undelivered prompts bounds the wait as for any prompt (a `resuming`/`suspended` flip per attempt would reset
>      it): the prompt stays queued (`resume_deferred reason=vm_full`, not counted as an attempt; a child's instruction
>      fails retryable), alert line `runner.alert vm_full_wait`.
>      (Amended 2027-01-02 by [ADR-5806](5806-an-agent-ends-with-its-job-and-leaves-nothing-on-the-device.md), rule [E-109](../KONZEPT.md#e-109):) the passage from "A resume tied to its VM" to this alert line is replaced for the target design.
>      With the last suspend no resume is tied to a VM: a successor is a new session the hub places, and `vm_full` is removed with its deferral and its alert line.
>      Only a lack of room
>      (`capacity_exhausted`) is such a wait; a real failure of a resume that left its VM fails it.
>    - Concurrent placements all saw the same room: a resume keeps its row's VM until its guest took it, and the guest
>      reports a starting session before its agent uses memory.
>      A resume placed on a VM now holds room there
>      (`VmEnv.held`, at most 5 minutes), and a session the guest reports while it still starts below 512 MiB counts as
>      not started yet (`vm.room.judge`).
>      A guest that does not answer its metrics within 2 s (`fits=unknown`) counts as no room for all of these.
>      A subagent
>      on another VM than its parent works: placement, workspace, guest, credential, tools, instructions, pings and
>      resume all go by the child's own VM.
>      What failed at 01:28: the subagent area refused a child placed off its
>      parent's VM (the request named the parent's VM, `subagent_not_requested`, ending `agent_start_failed`) - that
>      check is gone -, and the start guard set up again only stalled main sessions.
>      A new child's stalled start is now
>      set up again on another VM the same way, with its request kept until its agent started
>      (`subagents.controller.forget_started`).
>      The one exception left is a test workgroup's task VM (ADR-112), which gets
>      no room check yet.

## Consequences

- The production state of 2026-12-01 admits: 54 of 59 "slots" at 26 % real use leaves about 374 GiB really free.
- Raising `VM_MEMORY_MIB` no longer cuts how many VMs run; only the derived counters of the heartbeat change.
- A device that cannot read its memory behaves as before minus the slot count.
- Work VM requests that were waiting for RAM held by idle work VMs start at once.

## Alternatives considered

- **No overcommit (promise <= RAM).**
  Safe without watching, but the 2026-12-01 host would still be "full" at 26 % use
  whenever the promise reaches the RAM; contradicts "es gibt keine knappheit".
- **Real use only, no bound.**
  Admits until the floor; a burst of guests growing to their size would take the host far
  below its reserve with nothing left to stop.
  The bound keeps the worst case finite.
- **Ballooning guests back.**
  Lima does not expose the balloon device (ADR-075 addendum 3).

## Deviation from DESIGN.md

None.

## Addendum (2026-12-04, M6): the hub serves the figures of the warning

> **Amended by [ADR-819](819-one-load-score-per-device.md) (2026-12-08, rule E-71).**
> Of the figures below `cpu_use` is removed; every device row
> carries `load` instead (`{score_pct, cpu_pct, memory_pct, measured_at, fresh}`, null for a device that never
> reported a measurement).

Owner's decision of 2026-12-04: "Kann nicht sein, dass irgendwas im Frontend berechnet wird, was ins Backend gehört."
The web client judged the reasons of `capacity_low` and the memory and CPU figures behind them a second time from the
reported counters.
Every device list now serves them from the scheduler's own rule (`Capacity.fields`,
`03-api.md` §4.6.2, `contracts/changes/M6-FIGURES.md`): `capacity_reasons`, `memory_use`, `cpu_use`,
`session_limit`.
A runner that does not report its free memory is judged by its VM slots as before; its reason is now
named (`slots`) where the web client used to name none (CAPACITY-STATE names it in the badge as well).

## Addendum (2026-12-15): while the memory is measured, the measured room alone decides

Owner's direction of 2026-12-15: the host is used up to its real limit, not below it, with a sane reserve.
On dfx26001 (32 GiB) work VMs waited more than an hour with `free_mib=5286 need_mib=8400` (86,886 such wait lines since 2026-12-07) while macOS reported 85 % of its memory free (`memory_pressure`; 13 GiB free pages, three workgroup VMs running, no work VM).
The bound of §3.3 counted the configured sizes of the VMs; guest memory is allocated lazily, so on a small device the promise used up twice the RAM above the reserve long before the host was short.

1. While the host's memory is measured (`vm.capacity.compute` with a plausible `vm_stat` reading), the room is the hard floor of §3.2: physical RAM less what the host really uses, the host reserve, the clones in flight and the VMs still settling.
   A VM settles while it boots, for the window a booting VM already holds its core in (`START_S`, 30 s, item SE-04; no window of its own, E-76): its guest has not touched its memory yet, so it counts with its whole memory and host share beside the reading, and admissions in a row do not all see the same room.
   The device's admission keeps the starts (`Admission.started`, `Admission.settle`, `Admission.settling_mib`): workgroup VMs cloned or restarted, a warm pool VM handed to a session (`Pool.take`) and a new warm pool VM (`Pool.fill_one`).
   It keeps those of work, browser, test and CI VMs as well, a new VM and a stopped one started again alike, and a work VM handed over from its warm pool.
   Each entry carries its VM's id and counts only while that VM holds its memory: a VM deleted or stopped within the window gives its entry up at once.
   The warm pool entries of the work VMs, which start without it, settle while they boot (`workvm.records.settling_mib`).
   Not covered: the macOS VMs of the Mac area, which do not start through the admission, and the VMs started before a restart of the daemon (the list lives in its memory); both count by the measurement alone.
   The bound of the configured sizes (§3.3) holds back nothing then; `promised_mib` and `promise_max_mib` stay in the heartbeat as figures, and the hub names the reason `promised` no more while the RAM is really free.
2. A measured host keeps a count ceiling: never more VMs than `vm.capacity.max_vms`, the bound of §3.3 counted in VMs of 2 GiB with their host share, for which the daemon's open files are sized (`files.need`, HOT-61).
   The work VM slot accounts (`workvm.accounts.slot_count`) stay as they are; they allow twice as many work VMs of 4 cores as the RAM holds at their full size.
3. What idle VMs give back (`RECLAIM`) counts on a measured host by their configured size, at most what the host really uses; stopping a VM frees only its real use, so after they gave way a workgroup VM's start reads the room again and is refused with `memory` when it is still short (`VmManager._room_given`).
4. Without a measurement the promise is the use, as before: the room never passes the bound of §3.3.
5. The protection while VMs run stays §4: the pressure pass lets idle work VMs give way while the really free memory is under the reserve, and nothing running is ended.
   The pass judges the memory really free without the VMs still settling (`Deps.real_free_memory_mib`): their memory is in the reading as far as their guests touched it, so they hold back new starts but never stop an idle VM.
   The worst case of §4 (VMs with running work that all grow at once) is capped by the count ceiling and the VMs' sizes, no longer by the bound of §3.3; macOS then compresses and swaps.
   The fleet alert `fleet-host-swap-in-use` of DFXServer/server pages on a swap level above 1 GiB only under a kernel memory shortage (DFXServer/server#4165), so such a case pages and the designed use of compressor and swap does not.
6. A refusal of the admission names `disk_free_gib` only when the caller measured the disk; a work VM's admission passes none (its disk quota is ADR-1085), and the wait log no longer reads `disk_free_gib=0` for it.

The alternative "Real use only, no bound" (Alternatives considered) is taken for a measured host in this form: the bound of the configured sizes refused real work on a host that had the memory free, which is the restriction the owner ruled out; the settling VMs and the count ceiling keep the worst case finite.
