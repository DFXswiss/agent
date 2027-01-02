# 08 Monitoring: device → VM → session

> As built: where the implementation refines or deviates from this document, see the register
> [`spec-deviations.md`](../spec-deviations.md#08-monitoring) (DOC-01).

Status: binding.
Implements KONZEPT §7 (incl. the optional extensions, decided in ADR-018) and the resource part
of §6.
Components: RUN (`agent_runner/metrics/`), GST (`/v1/metrics`), HUB (`agent_hub/monitoring/`), WEB
(monitoring screen), MON (`agent`: `deploy/monitoring/`).
Conventions reused from the infrastructure repository
(file paths there: host Alloy agent `infrastructure/<host>/alloy-agent/config.alloy`, textfile scripts
`infrastructure/scripts/macos-memory-free.sh`, per-VM example `infrastructure/<vm-host>/bin/slot-vm-disk.sh`,
Grafana provisioning `infrastructure/<monitoring-hub>/monitoring-stack/grafana/provisioning/`, policies
`docs/policy/logging.md`, `docs/policy/host-baseline.md`).

## 1. Levels and metrics

Sampling interval 15 s (same as the existing scrape interval).
All values historised (§4, §5).

- Metric (logical): CPU
  - Device (physical Mac): the kernel's CPU tick counters (`host_statistics(HOST_CPU_LOAD_INFO)`, read in the runner's own process): busy ticks over all ticks since the round before, times `hw.ncpu` → used cores (`agent_runner.metrics.hostcpu`), and what used them (below)
  - VM (Lima): VZ process `%cpu` (`ps -o %cpu,rss,etime -p <pid>`) and guest `cpu_usage_usec` delta
  - Session (sandbox unit): cgroup `cpu.stat usage_usec` delta
- Metric (logical): RAM
  - Device (physical Mac): `vm_stat` + `sysctl hw.memsize` → used/free/reclaimable bytes
  - VM (Lima): physical footprint (`phys_footprint`, `top -l 1 -stats pid,mem -pid <pid>`, what `footprint` reports) of the VZ process + that of the hostagent, never the RSS (below); guest `mem_used/mem_total`
  - Session (sandbox unit): cgroup `memory.current`, `memory.max`, `memory.events oom_kill`
- Metric (logical): Disk
  - Device (physical Mac): `statvfs` of the volume holding `$LIMA_HOME` (or, before the first VM, of the nearest existing parent): used as its total less its available space, and the available space (`disk_avail_bytes`); a work VMs' volume with a limit of its own apart (`host_work_*`); `disk_host_probe` names the read (`agent_runner.metrics.device`, DISK-SERIES)
  - VM (Lima): allocated blocks of `<instance>/disk` (`stat`; a work VM's in its slot account's home is not read, status `no_permission`, until the launcher of ADR-2020 reads it with `fstatat`), status `disk_host_probe`;
    inside the guest one bounded `stat -f` of the root file system and of a work VM's task volume, printed by the call of the work VM's CPU read before its `/proc` files, so no further process starts on the host (E-96; `agent_runner.metrics.guestdisk`;
    a session VM's root from its `GET /v1/metrics`): total, used, available bytes and free inodes (`guest_root_*`, `guest_task_*`), status `disk_guest_probe`;
    a figure without a read is a gap with its reason, never a zero; the 5-minute rollups keep the peaks of used and the lowest available bytes and inodes and the bucket's coverage (`disk_probed`, `disk_missing`), and `GET /v1/monitoring/series` serves them
  - Session (sandbox unit): workspace bytes (scanner), cgroup `io.stat` read/write bytes
- Metric (logical): Network
  - Device (physical Mac): `netstat -ib` counters of active interfaces
  - VM (Lima): `nettop -P -L 1 -p <hostagent pid>` bytes (usernet runs in hostagent), guest `/proc/net/dev`
  - Session (sandbox unit): cgroup socket counters are not available: per-session model traffic bytes from the gateway (`usage` records: request/response bytes)
- Metric (logical): Runtime
  - Device (physical Mac): `sysctl kern.boottime`
  - VM (Lima): VZ process `etime`, guest `uptime`
  - Session (sandbox unit): session `created_at`/state durations
- Metric (logical): Reachability
  - Device (physical Mac): hub presence (heartbeat)
  - VM (Lima): `GET /v1/health` over the control socket (`probe_ok`)
  - Session (sandbox unit): unit active + last hook/journal activity
- Metric (logical): State
  - Device (physical Mac): runner state, sync state
  - VM (Lima): VM state (`02-data-model.md` §2.4)
  - Session (sandbox unit): session state (§2.4.1)
- Metric (logical): Free capacity
  - Device (physical Mac): memory really free for VMs, pool ready (no VM slots, ADR-364)
  - VM (Lima): –
  - Session (sandbox unit): –

**CPU of the device and what used it (HOST-CPU-SPLIT).**
`cpu_ratio` of a device sample is the mean over the whole time between two rounds, never a short sample: a short one fell into the sampler's own burst of probes and showed it for the whole interval.
Two more figures of the device sample, in cores over the same time, say who used it:

- `cpu_vm_ratio`: the processes that run the VMs of the host (Apple's Virtualization framework), of every account;
- `cpu_platform_ratio`: the runner's service with every process it waited for (`getrusage`), the host agents of the VMs, their ssh connection masters and the runner's own PostgreSQL.

The processes come from one `ps` of the whole host per round, which also gives the `%cpu` and the elapsed time of the workgroup VMs.
It reads the command of each process, never its arguments, and no byte of a process name fails the round.
A process that is the same as in the round before adds its difference, a new one its whole time, and one that ended nothing.
New is a PID that was not there in the round before, or one with less CPU time than then; the age of a process says nothing, because it changes when the wall clock is set.
A process whose CPU time `ps` did not give in one of the two rounds adds nothing.
No process counts twice: the runner never waits for those taken from `ps`, and a host agent or connection master counts once launchd is its parent.
A figure is null, never 0, in the first round of a runner, when its source gave nothing in one of the two rounds, when its counters went backwards and when no time passed; both parts are null on a host that is no Mac.
A part above what all cores can give between the two rounds, by the monotonic clock, is null as well.
When the processes cannot be read, only the two parts are null, and the rest of the device sample is taken.
The limits:

- what a process used after the last round before its end is missing, and so is one that began and ended between two rounds, unless the runner waited for it;
- a PID used again by a process with more CPU time than the one before adds only the difference;
- a helper of the runner that ran over several rounds counts in the round in which it ended;
- the sources are read one after the other, so the two parts can exceed `cpu_ratio` by a little.

The runner sends both parts only to a hub that announces `report_host_cpu` in the device state; the hub keeps them in the raw samples alone, without a rollup or a series.
The hub serves them as `cpu_split` of a device (§6.2), with the remainder, which is never below 0.
Stored samples and their rollups keep the former value, the second sample of `top -l 2 -n 0 -s 1`, so the CPU chart of a device steps at the update of its runner, as a rule down (contracts/changes/HOST-CPU-SPLIT.md).

**CPU health of every VM (CPU-HEALTH; decision of the client 2026-12-01: "das muss zwingend gemessen und
protokolliert werden").**
The host's `%cpu` of a VM says what the VM costs the device's cores, not whether the VM runs
at its own limit.
The runner therefore measures the CPU inside every VM it manages, every round (15 s): workgroup VMs
(`runner.vm`) through the guest's `GET /v1/metrics` (optional fields `cpu_total_usec`, `cpu_psi_some_avg10` and
`cpu_psi_some_total_usec` of `guest/objects.json#/$defs/vm_metrics`), work VMs (`runner.workvm`) with one `tail -n +1`
of `/proc/stat`, `/proc/pressure/cpu` and `/proc/loadavg` over their control channel (the shell of the job helper; no
agent in the VM, ADR-059 addendum 8), bounded by 2 s and concurrent for all VMs (`agent_runner/metrics/cpu.py`).
For a work VM that `tail` runs in one `sh -c` that first prints `stat -f` of `/` and `/workspace`, the guest's disk
(DISK-SERIES, ADR-059 addendum 9, `agent_runner/metrics/guestdisk.py`): one call, no further process on the host.
Each
VM sample carries `cpu_busy_ratio` (the busy share of the guest's vCPUs between this and the previous answer: the busy
time of `/proc/stat` - user, nice, system, irq, softirq, steal - over the time of all CPUs including idle and iowait, so
neither clock is trusted; null for the first answer of a VM and after its counters fell, never 0), for a work VM
`cpu_job_busy_ratio` (the busy share of what its jobs may use: the job slice keeps `WORKVM_RESERVED_VCPUS` = 1 vCPU for
the guest, #374, so busy × vCPUs / (vCPUs − 1), at most 1, with the vCPUs of the same `/proc/stat`; null when either is
unknown), `cpu_psi_some_avg10` (percent 0..100, as the kernel reports it) and `cpu_psi_some_total_usec` (counter) of
`/proc/pressure/cpu`, `load1`, and `cpu_probe`: `ok`, or `unavailable` when the VM did not answer in time - then every
CPU value is null, never 0 and never an older value.

VZ process lookup: `lsof -t <lima instance dir>/disk` (same user, no sudo), excluding the hostagent PID
(Spike A `vm-metrics.sh`).
Command parsing is stdlib `subprocess` with fixed argv, 5 s timeout; a failing probe
yields `probe_ok 0` for that target, never an exception that stops sampling.

VM memory is what the VM really costs the device: the physical footprint of the VZ process plus that of its hostagent.
The resident set size of a VZ process keeps every guest page it touched once, which macOS does not take back; measured
on one VM of 8 GiB: RSS 15.3 GiB, footprint 8.2 GiB, and the monitoring showed "16 GiB / 8.0 GiB (203.4 %)".
Without a
footprint of the VZ process the value is unknown (null), never the RSS.
The footprint includes the VZ process' own
overhead and may lie a little above the configured RAM: a share is given only between values that fit together
(`used ≤ limit`), else the two values are shown without a percentage.
The hub computes every such share with one rule
(`agent_hub.monitoring.read.share`, also the CPU share of the platform overview) and serves it with the sample.

### 1.1 Memory inside a VM and its light

The host value of a VM is full soon after the VM started and says nothing about pressure: the guest keeps freed pages
in its caches and the host never gets them back (three VMs that all showed "8.0 GB of 8 GB" on the host had 63 %,
65 % and 12 % available inside, 2026-12-01).
Whether a VM has room is therefore read inside it, for workgroup VMs and
work VMs alike (`agent_runner.metrics.memory`):

- Value: total / available
  - Source: `MemTotal` / `MemAvailable` of `/proc/meminfo` (what the kernel hands out without swapping)
  - Sample field (`02-data-model.md` §2.8): `guest_mem_total_bytes`, `guest_mem_available_bytes`
- Value: swap set up
  - Source: `SwapTotal` of `/proc/meminfo` (0: none; the images set up none)
  - Sample field (`02-data-model.md` §2.8): `swap_total_bytes`
- Value: pressure
  - Source: `/proc/pressure/memory` (PSI: percent of wall time in which `some` task / all tasks (`full`) waited for memory, over 10 and 60 s); absent on a kernel without PSI
  - Sample field (`02-data-model.md` §2.8): `mem_psi_{some,full}_avg{10,60}`
- Value: OOM kills
  - Source: `oom_kill` of `/proc/vmstat` (processes the kernel ended for lack of memory since boot)
  - Sample field (`02-data-model.md` §2.8): `oom_kills`
- Value: reserve
  - Source: `metrics.memory.reserve_mib` of `MemTotal` inside the VM (10 %, rounded up to whole MiB: 794 MiB for the 7936 MiB an 8 GiB VM reports): the RAM the placement always keeps free (`05-runner.md` §3.3.1, HOT-50)
  - Sample field (`02-data-model.md` §2.8): `mem_reserve_bytes`
- Value: light, alarms
  - Source: below
  - Sample field (`02-data-model.md` §2.8): `mem_state`, `mem_alarms`

A workgroup VM's guest reports the values in `GET /v1/metrics` (`03-api.md` §7.1, each only when its source exists); a
work VM has no guest control process, so the runner reads the three files with `limactl shell <vm> cat /proc/meminfo
/proc/pressure/memory /proc/vmstat` (2 s, ADR-059 addendum 7).
Values are clamped to the contract (percent ≤ 100,
counts ≤ 2^53 − 1): root inside a work VM may forge its `/proc` view, and the hub refuses an item with a value outside
the contract.

The light (`mem_state`), one rule for the monitoring (§6), the platform overview (§6.2) and the alert (§5):

- `full` ("am Anschlag"): available below the reserve, or `full` pressure over 60 s above 0, or an OOM kill within
  15 min;
- `tight` ("knapp"): available below twice the reserve, or `some` pressure over 60 s above 0;
- `ok` ("genug Reserve"): otherwise.

Alarms (`mem_alarms`): `reserve` (available below the reserve), `pressure` (`full` pressure over 60 s above 0: every
task waited for memory) and `oom` (an OOM kill within 15 min; the first reading of a VM is the baseline, a counter that
went back is a reboot) - exactly the reasons of `full`.
`tight` is no alarm: small `some` values are normal page-cache
reclaim on a busy, healthy VM.
Each time the set of alarms of a VM changes to a non-empty one (it enters an alarm or
gains or loses one of several) the runner logs `runner.alert vm_memory vm_id=… state=… alarms=… available_mib=…
reserve_mib=…` once; when no alarm is left it logs `runner.metrics vm_memory_ok` once (the light may still be `tight`).
The web shows the available memory as number and the hub's share of `MemTotal` (`guest_mem_available_share`; the RAM
the VM's kernel sees, a little below the allocated RAM) next to it, the light, pressure, OOM kills and swap; the host
value only as an extra.

Storage as series with retention, work VMs included (the client's requirement for the memory inside VMs): the hub
keeps `guest_mem_total_bytes`, `guest_mem_available_bytes`, `swap_total_bytes` and the four memory pressures as gauges
and `oom_kills` as a counter in the raw samples (7 h) and in the 5-minute rollups (90 days, §4; hub migration
`20261210090918_cpu_health`), selectable like every other series in `GET /v1/monitoring/series`, the device's
`GET /v1/device/workgroups/{wg}/metrics`, the sessions' `get_metrics` and `agent-platform monitoring --metric`.
The
reserve, the light and the alarms are judgements of one sample and stay in the raw samples.
The chart
"Memory in the VM" of a VM and a work VM (§6) shows `MemAvailable` against `MemTotal` over the chosen range.

Work VM start waits (owner, 2026-12-03): a work VM request that waited longer than 60 s in the device's capacity queue
logs `runner.alert workvm_start_wait workvm_id=… queue_s=… held_back=… outcome=…` (what held it back last: `turn`,
`cpu`, `memory`, `disk` or `slot`, or, for a start the hub admits, the reason the hub named last in `held_back` of its
answer `waiting` (`turn`, `busy`, `disk`; its `refused` keeps the reason of the device's own check; ML-16,
contracts/changes/ML-16-WORK-START-HELD-BACK.md), as in `runner.workvm start_phases` (13-work-vm.md);
`started`, or `timeout`, `cancelled`, `failed` when it ended without a VM) and writes the audit row `runner.alert` `{alert: "workvm_start_wait", value: <seconds>}`
with target the work VM; `agent-runner doctor` fails `workvm_queue` while a request has waited longer than 60 s, with
`granted_s`, the time since the queue's last grant: the runner release's preflight lets a queue that granted within
900 s pass as normal load (ADR-953).
The release's operational check reads both (13-work-vm.md §7, runbooks/work-vms.md §4).

### 1.2 Device monitoring judges the physical host only

This section is the canonical rule of the owner, given in the order of 2026-12-17, for where a signal counts.
Every other text of the specification that places a signal on a device or on a VM follows it; where one says more, this section wins.
It decides where a value counts and what it may set, not what is measured: every probe of §1 and §1.1 stays as it is.

**Device monitoring** is every view, figure, verdict and alert that speaks about a device.
It covers the device card on the page "Devices" (`06-web.md` §7.3), the device level of the monitoring overview (§6) and the platform overview "Platform > Devices and VMs" (`/platform/fleet`, its full list and the values of one device, `06-web.md` §7.6, §6.2).
It also covers the device's capacity warning and load score (`03-api.md` §4.6.2) and the device alerts of §5.
**VM and task monitoring** is every view, figure, verdict and alert that speaks about one VM, work VM, session, job or task: the VM rows and their charts (§6, §1.1), the VM groups of one device, the job timeline (§4.1), the session level and the VM and session alerts of §5.

**What belongs to the device.**
Only values of the physical host belong to device monitoring, each with its source and whether the runner reports it today:

- Host CPU: `cpu_ratio` of the device sample against the device's `cpus` (the busy share of the kernel's CPU ticks since the round before, times `hw.ncpu`, §1), with its parts `cpu_vm_ratio` and `cpu_platform_ratio`, which are measured on the host and never inside a guest; reported.
- Physical RAM in use: `mem_used_bytes` against `mem_limit_bytes` of the device sample (`vm_stat` and `hw.memsize`, counted as macOS counts it, ADR-953); reported.
- macOS memory pressure (the system's own pressure level of the host): not reported by the runner today (ADR-953 reads the page counts, not `memory_pressure`).
- Host swap in use: not reported by the runner today.
- Free storage: the volume that holds `$LIMA_HOME` (`statvfs`, `disk_used_bytes` against `disk_limit_bytes` of the device sample, and `disk_avail_bytes`); reported.
  `disk_used_bytes` of a device is the volume's total less its available space, never the total less the free blocks (df's column `Used`), which on APFS counts the one volume and not the other volumes of the shared container (`agent_runner.metrics.device.volume`).
  Stored samples and their rollups keep df's column `Used`, so the disk chart of a device steps up at the update of its runner.
  A runner not yet updated still reports the old formula, which overstates the free space of its device until it is updated (contracts/changes/FLEET-HARDWARE.md); there is no runner version raise for it.
- Host VM capacity: the RAM really free for VMs, the RAM promised to VMs and the VMs waiting in the device's queue, with the hub's verdicts `capacity_low`, `capacity_reasons`, `memory_use` and the load score `load` (`03-api.md` §4.6.2, ADR-819); reported, judged by the hub.
- The device's own state: presence, reachability, runner version, certification, pause and a stopped synchronisation; reported.

A device view names each value with its source in words ("measured on the host"), and names a value the runner does not report as not measured.

**What belongs only to VM and task monitoring.**
These signals are never values of a device:

- inside a Linux guest: `MemAvailable`, the reserve, the memory light and its alarms (§1.1), memory and CPU pressure (PSI), OOM kills, guest swap, the guest's free disk (ADR-539) and the CPU state of a VM (§6);
- of a task or session: the cgroup limits and their use (`memory.max`, `MemorySwapMax`, `CPUQuota`, `TasksMax`), the cgroup's OOM kills and the job timeline (§4.1);
- process events of a VM, session or job: a process ended for lack of memory, hook denies, sandbox denials and refused egress.

**What a guest signal may never do.**
A guest, task or process signal is never added up into, nor raised to, any of these:

- a device alert or its severity;
- a device badge, notice, banner or warning sentence, or a colour of a device's bars;
- a device's state, "needs attention", or its place in an order or filter of devices;
- the capacity warning, a capacity reason, `memory_use` or the load score of a device.

**The device list stays neutral about VMs.**
The landing view and the full list of devices of "Platform > Devices and VMs" (`/platform/fleet`, `/platform/fleet/all`) show no guest memory alarm and no VM attention anywhere: no banner or warning sentence, no figure such as "VMs that need attention", no red or warning tone for set-aside VMs in a row, also not when the text says it is about VMs.
This holds for VM lifecycle failures as well: a VM set aside after a failed restart is no warning of the device list.
The device list keeps neutral VM inventory, counts and navigation: the VMs in total, the active VMs and sessions, a row's number of VMs and its groups in words (for example "1 agent VM · 2 set aside") without a warning tone, and the way to the page of one device.
A guest alarm, a VM's attention and a set-aside VM are shown only in a context of VMs: the VM groups and VM lines on the page of one device after the drill-down, the VM rows and their charts, and VM monitoring (the VM warning of the organization's monitoring page, `06-web.md` §9.1).

**No inference across the boundary.**
The host's RAM never judges a guest: the host footprint of a VM says nothing about the memory inside it (§1.1).
A guest never judges the host: a VM at its limit says nothing about the RAM, pressure or swap of the Mac it runs on.
Neither value stands in for the other, also not while one of them is missing.

**VM inventory and drill-down stay.**
A device view may count the VMs it carries (`group_counts`, `summary.vms`, `active`) and lead to them.
On the page of one device the groups of its VMs, each VM with its own memory light, belong to VM monitoring: a group may open because a VM in it needs attention, and that changes nothing of the device's own values.

**VM lifecycle failures are no host health.**
A VM start that failed, a VM set aside after a failed restart (`broken`), a VM or work VM that does not answer and work VM steps that keep failing are events of the VM.
They show at the VM, in the group "set aside" of the page of one device, and in the VM alerts of §5, which may name the device only as the place where it happened; a device list counts them only as neutral inventory.
They are no device notice, set no device "needs attention" and change no device state or capacity.
Five alerts of §5 count them per device, each a VM lifecycle alert counted at the device:
- `agent-runner-vm-start-failed` (failed VM and work VM starts, `sum by (server)`);
- `agent-runner-workvm-steps-failing` (failed work VM steps, `sum by (server)`);
- `agent-runner-workvm-unresponsive` (running work VMs that do not answer, `max by (server)`);
- `agent-runner-vm-broken` (VMs set aside, `agent_runner_device_vms_broken` by `server`);
- `agent-hub-device-start-failing` (the hub's count of a device's failed starts of sessions and work VMs, `max by (server, device)`), with which the scheduler takes a device whose starts keep failing out of the candidates for new sessions, moves and children and asks it last for a placed test run or work VM (`03-api.md` §4.6.2 point 8).

The last is also a placement signal of the scheduler.
None of the five is a host value, a capacity reason, a device state, or a notice or attention of a device view; the device in their labels names only the place where the VMs failed.
A device that is itself unreachable or offline is a device state; the VMs it can no longer report are then unknown, not failed.

**Missing data.**
A host value the runner did not report is shown on the device as not measured (a dash or the words), never as 0, never as an older value shown as current (it greys at `stale_at`, §6), and never replaced by a guest value.
A single host value missing from a device sample that otherwise arrived raises no device warning of its own and clears none.
The capacity warning keeps its own rule for a device without its inputs (`03-api.md` §4.6.2).
Samples of the device that stop arriving altogether are a device matter of their own: the device alerts `agent-runner-textfile-absent` and `agent-runner-textfile-stale` (§5) fire for them, and no guest value fills the gap.
A guest value that is missing stays a matter of that VM ("Memory in the VM not measured", `06-web.md` §7.6), and the device does not change.

**Examples.**

- A work VM of 8 GiB falls below its reserve and its kernel ends a process: the VM's light reads "Memory at the limit" with its alarms, the VM alert `agent-runner-vm-memory` names the VM, and the device that runs it keeps its own values - for example 41 % of its RAM in use, no capacity warning, not "needs attention".
- A Mac's physical RAM is 92 % in use and the hub names the reason `memory`: the device shows the capacity warning in red, while every VM on it keeps the light its own guest reports, for example "Enough reserve".
- A session reaches its `MemoryMax` of 4 GiB and the cgroup's OOM killer ends a process: the session alert `agent-runner-session-oom` fires for the session; neither its VM's device nor the device's figures change.
- A VM start fails and a workgroup VM is set aside after a failed restart: the VM alerts fire and the page of one device shows the VM in its group "set aside", while the device list shows the device online with its host values, no notice, and the VM only in the neutral count of its VMs.
- The free storage of the volume that holds `$LIMA_HOME` falls low: that is the device's disk; the free disk inside a guest below `VM_DISK_FREE_MIN_MIB` is the VM's alone (ADR-539).
- The runner reports no macOS memory pressure: the device shows it as not measured, and the memory pressure inside its VMs is never shown in its place.

The guest diagnostics of §1.1, §4.1 and §6 (VM rows, charts, series, metrics and the VM alerts of §5) stay complete; this section only keeps them at the VM and the task.

## 2. Sampling pipeline (runner)

1. Every 15 s the `metrics` task collects device values, `limactl list --json`, VZ/hostagent process values per
   VM, and `GET /v1/metrics` from every running guest (timeout 2 s).
2. Builds one sample per entity (`02-data-model.md` §2.8 columns) and
3. writes **sink A** (textfile, §3) and **sink B** (hub outbox item `metrics`, §4).
   Sampling runs independently of the hub connection; outbox items queue during outages (bounded: samples older
   than 48 h are dropped before push, counted in `agent_runner_device_metrics_dropped_total`).
   Both sinks come from the same round, so a round that hangs stops both (2026-12-11: 79 minutes without a log line).
   Each round therefore runs under a watchdog (`agent_runner/metrics/tasks.py`): a round that has not ended after 60 s
   is logged `runner.alert metrics_stalled after_s=60 at=<frames where it waits>`, cancelled, and the next round starts
   at once (`runner.alert metrics_recovered stalled=<n>` once a round ends again); a round that does not end within 10 s
   of its cancellation logs `runner.alert metrics_stuck`, and three stalled rounds in a row log `runner.alert
   metrics_restart` (the worker threads of cancelled rounds may still run); both ask the daemon's check of itself for a
   restart (05-runner.md §1.1: `runner.alert self_restart`, stored, counted in `agent_runner_device_self_restarts_total`
   with the reasons `metrics_stuck` / `metrics_stalled`, at most three an hour, exit 75, launchd starts it).
   The task `vm-class` asks the same way when the hub names another class of the device (reason `vm_class`,
   `runner.vm_class changed`), and the reconcile step `decisions` when the hub's decisions change (reason
   `decisions`; `runner.decisions changed` names the leaves, and idle times alone ask for no restart); those restarts are planned and raise no alert until three of them came
   within an hour (§5, `agent-runner-self-check-failed`).
   While that
   bound holds the restart back the watchdog pauses (`runner.alert metrics_paused reason=<reason>`): no new round, so at
   most three cancelled rounds can leave a thread behind, and the restart is asked for again every 15 s; textfile and
   device report stay stale meanwhile and `agent-runner-textfile-stale` fires.

## 3. Sink A – Prometheus via the existing stack

- File `<TEXTFILE_DIR>/agent_runner.prom`, written atomically like the infrastructure scripts: temp file
  `.agent_runner.prom.XXXXXX` (not ending in `.prom`) in the same directory, one write of the complete body,
  `chmod 0644`, `rename`.
  `TEXTFILE_DIR` is the directory of the host's `node_exporter.args`
  (`--collector.textfile.directory=…`).
  The runner user needs write access to that directory (installation
  step documented in the prepared infrastructure patch).
- Scraped by the existing host node_exporter and pushed by the existing host Alloy agent, which adds
  `server="<host>"`.
  **No new ports, no exporter process, no Prometheus or Alloy inside VMs, no push password in
  any VM** (the VM boundary of `00-overview.md` B4 stays intact).
- Every metric has `# HELP` and `# TYPE`.
  Labels carry IDs only (`vm` = `vm-<8 hex>`, `session` = session UUID,
  `wg` = workgroup UUID, `state`) – no names, e-mails or other personal data (`docs/policy/logging.md` §2).
  Cardinality: session series exist only while the session is not `stopped` plus 15 min; at ≤ 56 VMs × a few
  sessions per VM and 15-day retention this stays in the low thousands of series per device.

- Metric: `agent_runner_textfile_timestamp_seconds`
  - Type: gauge
  - Labels: –
- Metric: `agent_runner_device_up` / `agent_runner_device_hub_connected` / `agent_runner_device_sync_fatal`
  - Type: gauge
  - Labels: –
- Metric: `agent_runner_device_outbox_backlog`
  - Type: gauge
  - Labels: –
- Metric: `agent_runner_device_outbox_held` / `agent_runner_device_outbox_held_scopes` (items and scopes waiting in the scope queues of the outbox, outside the backlog; KOR-08, KOR-10)
  - Type: gauge
  - Labels: –
- Metric: `agent_runner_device_vm_memory_budget_bytes` / `_used_bytes` / `agent_runner_device_pool_ready`
  - Type: gauge
  - Labels: –
- Metric: `agent_runner_device_capacity_low`
  - Type: gauge (1 when a new VM is short of room: under 10 % of the RAM above the reserve free for it - really free (without a reading of the host's memory: still to be promised, whichever is less; ADR-364 addendum of 2026-12-15); the CPU is no part of it any more, ADR-819 §8; ADR-364; which of them the hub names, CAPACITY-STATE)
  - Labels: –
- Metric: `agent_runner_store_connections` (the daemon's store connections: `in_use`, `idle`; HOT-40, 05-runner.md §1.3 `STORE_CONNECTIONS`) / `agent_runner_store_connections_max` / `agent_runner_store_connection_requests_waiting` (requests waiting for a connection; above 0 for long is the bottleneck, `runner doctor` check `store_connections`)
  - Type: gauge
  - Labels: `pool` (`agent-runner`, `agent-runner-read`: the read lane), `state`
- Metric: `agent_runner_store_connection_timeouts_total` (requests that got no store connection in time, `PoolTimeout`; alert `agent-runner-store-pool-timeouts`, HOT-42)
  - Type: counter
  - Labels: `pool`
- Metric: `agent_runner_store_connections_retired_total` (store connections closed and replaced on their return because they carried a message above 512 KiB (a statement's parameters, a row): libpq keeps a connection's buffers at its largest message, `agent_runner.store.pool`, 2026-12-04)
  - Type: counter
  - Labels: `pool`
- Metric: `agent_runner_hub_requests_in_flight` (hub requests of the daemon in flight) / `agent_runner_hub_connections_max` (the connection bound of the lane's pool) / `agent_runner_hub_failure_streak` (requests of the lane that failed `hub_unreachable` in a row since its last verified answer) / `agent_runner_hub_unreachable_seconds` (seconds since the first of them;
  0 after an answer or 2 minutes without a failure, never reset by a rebuild; alert `agent-runner-hub-unreachable`) - the lanes of the hub client, 05-runner.md §2.3, c92f3ca0
  - Type: gauge
  - Labels: `lane` (`control`: the requests that steer the device; `bulk`: large bodies and context chunks)
- Metric: `agent_runner_hub_pool_timeouts_total` (hub requests that got no connection of their lane's pool in time, `PoolTimeout`) / `agent_runner_hub_deadlines_total` (attempts ended by the lane's deadline, cause `DeadlineExceeded`) / `agent_runner_hub_client_rebuilds_total` (pools built anew after the lane failed while a probe on a fresh connection got an answer;
  log line `runner.alert hub_client_rebuilt`, audit `runner.alert`)
  - Type: counter
  - Labels: `lane`
- Metric: `agent_runner_device_session_starts` (session starts and resumes `running`, or `waiting` for their turn while a transitional brake holds them - by default none waits; HOT-42, 05-runner.md §6.1) / `agent_runner_device_session_start_wait_seconds_max` (how long the oldest start or resume that still waits has waited, 0 without one)
  - Type: gauge
  - Labels: `state` / –
- Metric: `agent_runner_github_requests_total` (GitHub requests by type of work - the operation type, `keeper`, `outcomes`, `auto_merge`, `other`, `central_build` (the central builds' reads, since ADR-2032 S0); `auto_merge_attempt` is gone since WP-29a, as no device carries out an attempt -, endpoint - method and path with names, numbers and SHAs replaced - and outcome:
  `counted`, `not_modified` (a `304` GitHub does not count), `cached` (no request), `fresh` (a kept answer within its fresh window, no request), `coalesced` (the answer of the same read on its way, no request), `batched` (a read of the watch's round answered from the round's GraphQL query - the keeper's too until ADR-1316 P9a -, endpoint `POST /graphql`, no request; ADR-809);
  HOT-52, ADR-370, ADR-798, ADR-809) / `agent_runner_github_session_requests_total` (counted requests per session; target of ADR-538, rule E-62: counted by the central executor that runs the GitHub operations and the keeper's reads, from step P4)
    Amended 2026-12-15 by rule E-88 ([ADR-1316](../adr/1316-hub-work-runs-only-on-the-hub.md) P8 and P9): the keeper's reads and the outcome reads (`keeper`, `outcomes`) run on the hub with its own budget, so the central executor counts only the GitHub operations it runs.
    The branch keeper left the runner with ADR-1316 P9a (#1965); the meter type `keeper` remains the name of the conflict watch's reads (P3); the moved-target check, which read under it too, left the runner with P9b.
  - Type: counter
  - Labels: `type`, `endpoint`, `outcome` / `session`
- Metric: `agent_runner_github_rate_limit` / `agent_runner_github_rate_remaining` / `agent_runner_github_rate_reset_timestamp_seconds` (a GitHub account's quota as its last answer named it; HOT-52, ADR-370; target of ADR-538, rule E-62: reported by the central executor, not by a runner device of the platform, from step P4)
  - Type: gauge
  - Labels: `account` (`account:<GitHub account ID>`), `resource` (`core`, `graphql`, ...)
- Metric: `agent_runner_github_fallback_reads_total` (reads that asked GitHub again only because a fresh window ran out while the webhooks of the repository's owner were live: the slow fallback polls, ADR-798 addendum 1) / `agent_runner_github_webhook_total` (`events` applied from the hub's feed, `woken_event` and `woken_poll`:
  waits for checks that read again after an event or after their fallback time)
  - Type: counter
  - Labels: `endpoint` / `what`
- Metric: `agent_runner_github_owner_requests_total` (the requests of a `GitHubClient` GitHub answered but a `304`, downloads and Git fetches included, by type of work and whether the hub's feed names the webhooks of the repository's owner live; not the anonymous Git fetch of an external build rule, the installer or `web.request`; ADR-2032 S0;
  not figure F11 of `github-request-inventory.md`, which counts by the anchor's scope a device does not hold: `yes` also holds reads for repositories of hooked owners outside the scope, and `no` also holds reads for listed repositories whose owner has no live hook; the split by the scope is measured on the hub with S11)
  - Type: counter
  - Labels: `type`, `hooked` (`yes`, `no`, `unknown`: the request names no repository)
- Metric: `agent_hub_github_requests_total` (every request of the hub to GitHub, by exit of `github-request-inventory/hub.md`, the job or other work it belongs to, the limit it is counted against, the endpoint with every name replaced, the outcome and the status of the answer;
  kept in the hub process, hub textfile, ADR-2032 S0) / `agent_hub_github_request_count_failures_total` (requests that counter could not count)
  - Identity: the credential the request spends, as its client names it on the request (`installation:<id>`, `app:<id>` for a request with the App's JWT, `none` where a client names none; ADR-1914 section 2a); the one count of the hub's requests, from which the job `github_budgets.hub_meter` takes the counted requests per credential for the capacity view (`counted_by_budget`)
  - Caller: a build of merge facts adds why it ran to its job, for example `job pulls.ready.changed` (ADR-2939 "What a build cost and why it ran"); `job pulls.ready` and `job pulls.read` are the requests of these jobs outside a build
  - Resource: `app` (a request with the App's own JWT or below `/app`: the token exchange, `GET /app`, `GET /app/installations...`, `GET /repos/{r}/installation`), `graphql` (`POST /graphql`), `core` (every other request)
  - Outcome: `counted` (every answer but a `304` and a rate-limit refusal, a `404` included; what the hub spent of a limit), `not_modified` (a `304`, not counted by GitHub),
    `refused` (an answer of GitHub's rate limit, status `rate_limited`, which GitHub does not deduct), `no_answer` (a timeout, a cancellation such as the caller's `asyncio.timeout`, a failed connection or another error before an answer; the exception goes on unchanged)
  - Status: `ok`, `not_modified`, `unauthorized`, `not_found`, `rate_limited`, `refused`, `server_error`, `timeout` (httpx's timeout or a cancellation), `unreachable`, `failed` (any other exception, a `KeyboardInterrupt` or `SystemExit` included)
  - Type: counter
  - Labels: `exit`, `identity`, `caller`, `resource`, `endpoint`, `outcome`, `status` / –
- Metric: `agent_hub_github_etag_answers` (answers the ETag cache of a GitHub client of the hub keeps now) / `agent_hub_github_etag_bytes` (their bytes) / `agent_hub_github_etag_dropped_total` (answers it dropped) / `agent_hub_github_etag_misses_total` (answered requests without an ETag because the answer of their address had been dropped; a lower bound);
  kept in the hub process since its start, hub textfile, ADR-2939 "What the ETag cache drops"; every client and reason is written from 0 on
  - Client: the job that owns the client, `pulls.read`, `pulls.read.outside` (its reads outside the core repositories), `pulls.ready`, `pulls.linked`, `glance.stages`, `release.overview`, `centralbuilds.loop`, `centralbuilds.loop.heads` (its head read installation) or `other` (a client no job named)
  - Reason: the limit that dropped the answer, `count` (addresses), `bytes` or `answer` (longer than one answer may be)
  - Type: gauge / gauge / counter / counter
  - Labels: `client` / `client` / `client`, `reason` / `client`, `reason`
- Metric: `agent_hub_github_delivery_bytes_total` (bytes of the stored GitHub deliveries' bodies since the hub process started, by event; the bytes per delivery are this over `agent_hub_github_deliveries_total`; hub textfile, ADR-2032 S0, W4 of ADR-1937; Grafana rule `agent-hub-github-deliveries-fill-disk`)
  - Type: counter
  - Labels: `event`
- Metric: `agent_hub_github_hook_unhealthy` (1 while a GitHub webhook whose list of deliveries the hub compares is not healthy for the reason, else 0; from the hooks' rows, `hub.gh_hook_health`; hub textfile, ADR-2032 S1; Grafana rule `agent-hub-github-hook-unhealthy`) / `agent_hub_github_hook_compared_age_seconds` (since its list was compared) / `agent_hub_github_hook_open_gaps` (its open gaps)
  - Reason: `not_compared` (not compared within 90 seconds), `list_failed` (a list request failed since the last answered one), `missing` (open `failed` gaps), `signature` (open `signature` gaps: the hook's secret is wrong),
    `unstored` (open `unstored` gaps: GitHub lists an answer `2XX` for a delivery the hub does not hold), `import` (a walk asked for an import within the last 600 seconds; it clears by itself)
    Amended on 2026-12-26 (#2887): `budget_unknown` (the pass's last reading of the App's budget was missing) is no reason any more, since a missing reading no longer slows the comparison or the redelivery (ADR-2032)
  - Hooks: those the job compares now (the switch on, a current source), and as `not_compared` alone an expected hook - an App the hub is configured for while the switch is on, whose provider is refused or unverified or whose installation's setting is incomplete - and a compared one without a row yet;
    a row of a former source or of a switch turned off shows no line, so no alarm stays raised for it
  - Type: gauge
  - Labels: `hook` (`app:<App ID>`), `reason` / `hook` / `hook`, `reason` (`failed`, `signature`, `unstored`)
- Metric: `agent_hub_github_delivery_gaps_total` (listed deliveries the hub did not hold, by reason: `failed`, `signature`, `unstored`, `request`, `owner`, `size`; the deliveries found missing per day are `increase(...{reason="failed"}[1d])`) /
  `agent_hub_github_delivery_gaps_closed_total` (closed gaps, by how: `stored`, `settled` - a refusal the route keeps, closed as it is listed or, since #4715, as a later attempt or the read of its content shows it -, `expired`, `import`; Grafana rule `agent-hub-github-deliveries-lost`);
  kept in the hub process since its start, like the counters of S0 (hub textfile, ADR-2032 S1); every value of each label of a hook the job compares now is written from 0 on, so a rule sees the first increase
  - Type: counter
  - Labels: `hook`, `reason` / `hook`, `closed_by`
- Metric: `agent_hub_github_delivery_lists_total` (list requests, `ok` or a failure code) / `agent_hub_github_delivery_gaps_beyond_margin_total` (gaps found below a sweep's floor on its last page: deliveries GitHub listed later than the late margin of 600 seconds, by reason - the measurement of that margin;
  a walk that is no sweep counts nothing, since its floor lies only 60 seconds back); kept in the hub process since its start (hub textfile, ADR-2032 S1a)
  - Type: counter
  - Labels: `hook`, `outcome` / `hook`, `reason`
- Metric: `agent_hub_github_redeliveries_total` (redeliveries the hub asked GitHub for, ADR-2032 S1c, by outcome: `asked`, `gone`, `refused`, the webhook's own `unauthorized`, `forbidden`, `rate_limited` and `server_error`, `no_answer`, `unrecorded`, and without a request `not_sent` and `error`; Grafana rules `agent-hub-github-redelivery-refused` and `agent-hub-github-redelivery-failing`);
  kept in the hub process since its start (hub textfile); every outcome of a hook the job compares now is written from 0 on
  - Type: counter
  - Labels: `hook`, `outcome`
- Metric: `agent_hub_github_delivery_contents_total` (reads of the content of a delivery its five redeliveries did not bring, ADR-2032 as amended by #4715, by outcome);
  the outcomes: `taken` (stored), `held` (stored meanwhile), `refused` (settled), `gone` (GitHub has it no more) and `mismatch` (the answer names another delivery or event; both expired, the repository read once more);
  further `no_hook` (no active hook verified accepted deliveries both before and after the lost one: nothing is read, looked at again and counted once an hour), the webhook's own `unauthorized`, `forbidden`, `rate_limited` and `server_error`, `no_answer` (none, or one that cannot be read: read again after an hour) and `not_sent`;
  kept in the hub process since its start (hub textfile); every outcome of a hook the job compares now is written from 0 on
  - Type: counter
  - Labels: `hook`, `outcome`
- Metric: `agent_hub_github_redelivery_seconds_sum` / `_count` (counters) / `_max` (gauge): the seconds from the hub's listing of a missing delivery it asked for to its stored redelivery, summed, counted and the longest - the measurement of the plan's section 8, S1 (ADR-2032 S1c); kept in the hub process since its start, from 0 on for a compared hook
  - Labels: `hook`
- Metric: `agent_hub_github_echo_writes_total` (the hub's own writes at GitHub by the outcome of the webhook delivery that echoes them: `echoed` within 60 s, `late` within 300 s, `missing`, `unhooked` when the owner sent no delivery in a day, `unseen` when another hub process relayed deliveries this one did not see, `none` for a write that expects no echo) /
  `agent_hub_github_echo_seconds` (seconds from a write to its echo) / `agent_hub_github_echo_overdue` (open writes whose echo is overdue by more than 60 s at the relay's last pass, signal 4 of ADR-2032) / `agent_hub_github_echo_open` /
  `agent_hub_github_echo_dropped_total` (writes not matched beyond 10 000 open ones) / `agent_hub_github_echo_failures_total` (failures of the echo, none of which reached a request or the relay);
  kept in the hub process while the switch `github_write_echo` is on, written by the hub textfile only then, every series from zero (each exit with each family and its outcomes, each family's histogram, each stage), in comparison only and without an alarm (ADR-2032 S1b, `agent_hub.github_echo`)
  - Matching: a write and a delivery match by what both name (a comment's ID from GitHub's answer, a label's name without its case, a status's or check run's ID, a dispatch's workflow and branch for a run of `workflow_dispatch`); a comment whose answer names no ID falls back to its issue's number
  - Sender: a delivery settles a write only when its `sender` is the exit's actor, learned from `GET /app` (the App's bot) and from a comment's `user` or a status's `creator` in a write's answer;
    not compared for an exit that answered none of these since the start (today the merge writer's merges and queue mutations), for a delivery without a `sender` and for a cancel of a run, whose echo may name the run's starter
  - Limits: the owners counted as hooked are those this process relayed a delivery of since its start, so a hooked owner silent since the start or for more than a day counts `unhooked`; with a second hub process on the database, the writes before a delivery this process did not relay, or before a relay position past its last one, count `unseen`
  - Type: counter / histogram / gauge / gauge / counter / counter
  - Labels: `exit`, `family`, `outcome` / `family`, `le` / `family` / – / – / `stage` (`sent`, `read`, `arrival`, `switch`, `arrived`, `judge`)
- Metric: `agent_hub_starts` (starts of the hub process in the window, this one included) / `agent_hub_unclean_starts` (starts of the window whose process before ended without its orderly stop) / `agent_hub_memory_events_total` (the container's cgroup v2 `memory.events` since its cgroup was created;
  counted from the memory of the hub process, no statement; hub textfile, `agent_hub.health.restarts`, §3.1; Grafana rule `agent-hub-restarts-unclean`)
  - Type: gauge / gauge / counter
  - Labels: `window` (`1h`, `24h`) / `window` (`24h`) / `event` (`max`, `oom`, `oom_kill`)
- Metric: `agent_hub_github_mirror_position` / `agent_hub_github_mirror_behind` / `agent_hub_github_mirror_lag_seconds` (the mirror of ADR-2032 S3a: the `seq` of the last stored delivery the projector applied, the stored deliveries it has not applied yet, and the age of the oldest of them, 0 without one - the projector's lag;
  hub textfile, `agent_hub.ghmirror.figures`, only while the switch `github_mirror` is on)
  - Type: gauge
  - Labels: –
- Metric: `agent_hub_github_mirror_deliveries_total` (the stored deliveries the projector took, by outcome - `projected`, `skipped` for an event or action this version does not project, `failed`, `unreadable` - and by the event or `<event>.<action>`; `hub.gh_count`;
  a failed or unreadable delivery whose object cannot be read is counted here only, its reason of kind `delivery` being a recorded event) / `agent_hub_github_mirror_ties_total` (ties of the order rule, by table, each tie of an object once while its reason is open)
  - Type: counter
  - Labels: `outcome`, `name` / `table`
- Metric: `agent_hub_github_mirror_reasons_open` (open reasons of the mirror's objects in `hub.gh_sync_reason`, by the kind of object and the cause - `tie`, `field_missing`, `failed`, `future`; reasons of kind `delivery` are recorded closed and are no part of it)
  / `agent_hub_github_mirror_differences` (the comparison's current differences to `hub.core_pull` and `hub.core_review`, by subject and cause, `tie` among them)
  - Type: gauge
  - Labels: `kind`, `cause` / `subject`, `cause`
  - Since ADR-2032 S3b the open reasons also take the cause `moved`: another owner's hook named the repository with a newer fact, or more owners hold the repository ID than one step decides.
- Metric: `agent_hub_github_mirror_differences_total` (the comparison's differences: each change of a row's cause to a difference, counted on the UTC day of the change in `hub.gh_count`, outcome `pull` or `review` - the measurement "differences per day by cause" of package S3)
  - Type: counter
  - Labels: `subject`, `cause`
- Metric: `agent_hub_github_mirror_rebuild` (the state of a rebuild of the mirror by its projector, `agent_hub.ghmirror.rebuild`: 1 for the state, 0 for the three others; `agent_hub.ghmirror.figures.REBUILD_STATES`)
  - Type: gauge
  - Labels: `state` (`none`, `requested`, `clearing`, `replaying`)
  - Reading during a rebuild: the position goes back to 0 when the clearing ends, so `agent_hub_github_mirror_behind` jumps to every stored delivery and falls again as the replay walks; the comparison pauses, so `agent_hub_github_mirror_differences` keeps its values from before the rebuild until the replay ended.
    `agent_hub_github_mirror_lag_seconds` (and the route's `lag_seconds`) jumps at the same moment to the age of the oldest stored delivery and falls as the replay walks, back to the age of the newest delivery not projected yet - 0 without one - when the replay ended.
    The alert rule `agent-hub-mirror-projector-late` reads the lag (ADR-4716); it is held while `agent_hub_github_mirror_rebuild` names a state other than `none`, as every rule on these gauges is, with its promtool case.
  - Source of the counters and gauges of the mirror (amended on 2026-12-23, #2110): the running totals of `hub.gh_total` (`agent_hub.ghmirror.totals`), moved in the same statement as the rows of `hub.gh_count`, `hub.gh_compare` and `hub.gh_sync_reason` they total, so the textfile and `GET /v1/platform/github-mirror` read at most `totals.ROWS_MAX` rows and count none of those rows.
    An outcome of `agent_hub_github_mirror_deliveries_total` names at most `totals.NAMES_MAX` events or actions; every further one is counted under the name `other`.
    `agent-hub ghmirror totals` checks the totals against their rows (runbook `hub-operation.md`).
    Since ADR-2032 S4 the ties also name S4's three tables and the open reasons its three kinds (`check_run`, `status`, `workflow_run`).
    Since the reviews of ADR-2032 S3b (#2258) the ties also name `gh_review` and the open reasons the kinds `pull_review` and `review_thread`.
- Metric: `agent_hub_github_reconciled_age_seconds` (seconds since the newest complete reconciliation of a coordinated repository began, for each one the pull reader reads now) /
  `agent_hub_github_budget_report_age_seconds` (the age of the oldest executor report no fold took, 0 without one) /
  `agent_hub_mirror_duty` (1 for the process that runs the jobs of the webhook mirror, 0 for the other)
  - Source: the database, so the figures stand whichever process runs the jobs and also while none does; hub textfile, `agent_hub.mirror.figures`, [ADR-4716](../adr/4716-the-mirror-runs-in-a-process-of-its-own.md) section 6
  - Not counted: a repository whose reader is not `ok` or whose reading GitHub refuses has no series; its failure is alarmed by `agent-hub-pulls-read-failing`
  - Type: gauge
  - Labels: `repository` / – / `holder` (`hub`, `mirror`)
- File `agent_hub_mirror.prom`: the mirror process writes it beside `agent_hub.prom`, each series with the label `process="mirror"`, so a sum over the server counts both processes
  - One writer: only the process that has the duty of `pulls.reconcile` writes it, so a second mirror process on standby, as during a release, never replaces the counters of the one that works
  - A takeover: the next holder writes its own counters within 60 seconds, which begin at its start, so `rate` and `increase` see an ordinary reset; what the last holder counted after its last write is not shown
  - No writer: while the hub runs the jobs the file stays as it was written last, and `agent_hub_mirror_textfile_timestamp_seconds` says when
  - The counters its own jobs keep in memory: the requests to GitHub, the reads of the pull reader and the ledger's counters
  - The durations of its database statements by job (§3.1): `agent_hub_statements_total`, `agent_hub_statement_seconds_total`, `agent_hub_statements_over_budget_total`, `agent_hub_statement_duration_seconds_max`, `agent_hub_statement_info` and `agent_hub_timing_failures_total`
  - No series of requests: it answers none of the Agent API
- Metric: `agent_ci_github_requests_total` (every GitHub request of the CI controller, by type of work, endpoint and the runner's outcome - `counted`, `not_modified`, `cached`, `fresh`, `coalesced`; one meter for all of the controller's clients and its whole life; the controller's textfile `agent_ci.prom`, ADR-2032 S0)
  - Type: counter
  - Labels: `type`, `endpoint`, `outcome`
- Metric: `agent_hub_github_deliveries_total` / `agent_hub_github_deliveries_refused_total` (GitHub webhook deliveries the hub stored, by event, or refused, by reason: `headers`, `signature`, `body`, `owner`, `owner_unread`, `installation`, `replay`; hub textfile) / `agent_hub_github_delivery_lag_seconds_max`, `_sum`, `_count` (from the time the payload names to the receipt, last hour)
  The counters of ADR-798 addendum 1; the reason `installation` since 2026-12-22 (ADR-2032 S2): an `app` hook's delivery without a bound installation; the reason `owner_unread` since 2026-12-27: a delivery whose owner cannot be read, refused `400`.
  - Type: counter / gauge
  - Labels: `event` / `reason` / –
- Metric: `agent_hub_github_handoff_failures_total` (stored GitHub webhook deliveries whose hand-off to the pull reader failed and was rolled back alone, by event; a line per event the hand-off takes, 0 without a failure;
  `hub.github_delivery_count` outcome `handoff_failed`, hub migration `20261214184152_handoff_failed_count`; hub textfile, ADR-1137 section 3; Grafana rule `agent-hub-github-handoff-failed`)
  - Type: counter
  - Labels: `event`
- Metric: `agent_hub_github_handoff_skipped_total` (relayed GitHub webhook deliveries the relay did not hand to the pull reader on purpose, by reason; since 2026-12-22 the one reason `app_hook`, a delivery that came through an `app` hook, until ADR-2032 S5 lifts `agent_hub.webhooks.relay.APP_HOOK_HANDOFF`;
  a line per reason of `agent_hub.webhooks.store.SKIP_REASONS`, a closed set, 0 without a skip; `hub.github_delivery_count` outcome `handoff_skipped`, hub migration `20261222181539_github_hook_kind`; hub textfile; no alert, it is the expected count of the stored `app` deliveries)
  - Type: counter
  - Labels: `reason`
- Metric: `agent_hub_git_mirror_signals_total` (signals to the Git mirror that a covered repository changed, since the start of the hub process that runs the relay; `failed` is no alert, the mirror compares itself with GitHub; hub textfile, ADR-4717, `agent_hub.gitmirror.signal`)
  - Type: counter
  - Labels: `outcome` (`sent`, `failed`)
- Metric: `agent_hub_pull_facts_waiting` (open heads whose facts of auto-merge are older than their newest change, or than 780 s without one, as the pull reader last measured them) / `agent_hub_pull_facts_wait_seconds` (how long the oldest of them waits) /
  `agent_hub_pull_facts_lag_seconds` (seconds from a change of an open head, or from when it became due, to its kept facts) / `agent_hub_pull_facts_late_total` (facts kept more than 120 s after the change); kept in the hub process, hub textfile, `agent_hub.pulls.metrics.Facts`
  - Type: gauge / gauge / histogram / counter
  - Labels: –
- Metric: `agent_hub_coordinator_standstill` (open pull requests the hub leads that stand still by a defect of the hub, [ADR-1417](../adr/1417-coordinator-mode-the-pull-request-process-on-the-hub.md): `silent` waits without a named reason for 2 minutes,
  `review_late` has no review job and `light_late` no light checks 15 minutes after nothing else was left to wait for;
  `step_failed` counts the decisions of the hub that failed three times in a row, one for each pull request or hand-back, and one for a failure of a whole task; a pull request counts once for each cause it has); counted from the coordinator's kept states by one statement per write; hub textfile, `agent_hub.coordinator.standstill`
  - Type: gauge
  - Labels: `cause` (a line for each, 0 without one)
- Metric: `agent_hub_coordinator_pass_seconds` (time of a pass of `coordinator.sweep` or `coordinator.step`) / `agent_hub_coordinator_pass_tasks_total` (decisions of a task these passes completed, not one that failed nor one of a task another transaction held) / `agent_hub_coordinator_pass_pulls_total` (pull requests whose facts they read);
  kept in the hub process since its start, no statement; hub textfile, `agent_hub.coordinator.passes`; every bucket and counter is written from 0 on
  - Not counted: a pass that tried no task
  - Buckets: 0.1, 0.5, 1, 5, 10, 20, 30, 60 and 120 seconds and `+Inf`; the hub writes `le="60.0"`, and a collector may store it as `le="60"`, so a query matches both with `le=~"60([.]0)?"`
  - Reading: the passes longer than a minute since the start of the hub process are `agent_hub_coordinator_pass_seconds_count - ignoring (le) agent_hub_coordinator_pass_seconds_bucket{le=~"60([.]0)?"}` of the same job
  - Reading over a period, also across a start of the hub: the log line of each pass, as in the [runbook of the trial](../runbooks/coordinator-trial.md), section 6.1
  - Type: histogram / counter / counter
  - Labels: `job` (`coordinator.sweep`, `coordinator.step`), the histogram also `le`
- Metric: `agent_hub_outbox_push_parts` (parts, one transaction each, a push of `POST /v1/device/outbox` stored) / `agent_hub_outbox_pushes_limited_total` (pushes that ended at the limit of their parts with items left, which the runner sends with its next push);
  kept in the hub process since its start, no statement; hub textfile, `agent_hub.outbox.parts`; every bucket and the counter are written from 0 on
  - The limit: at most 4 parts that hold an event or took the audit lock (`agent_hub.outbox.process.PARTS`) and beside them at most 4 quiet ones (`QUIET_PARTS`)
  - Buckets: one per number of parts a push may store, `le` 1 to 8 (1 to 4 while a push ran at most four parts) and `+Inf`
  - Counted: every push that stored an item, once, after its last commit, with the parts that stored one; a push of nothing but resends is one part
  - Not counted: a push that stored nothing, because its first part failed, was refused, or ended before its first new item (another push holds the item's work VM, or the event asks for a reseal)
  - A push that a later part ended, by a failure or without storing an item, counts with the parts before it and not as limited
  - Reading: the mean parts of a push are `increase(agent_hub_outbox_push_parts_sum[1d]) / increase(agent_hub_outbox_push_parts_count[1d])`, the share that ended at the limit is `increase(agent_hub_outbox_pushes_limited_total[1d]) / increase(agent_hub_outbox_push_parts_count[1d])`
  - No alert: the figures measure the limit, and items left behind a push are its intended behaviour
  - Type: histogram / counter
  - Labels: `le` / –
- Metric: `agent_hub_device_start_failures` (sessions whose start failed on a device in the last 30 minutes, each once: sessions that ended `failed` with a start cause before they ever worked (one the runner reports, `delivery_failed` in the start chain included, or `stalled` when the hub's watchdog ended a start that hung),
  and sessions with a `workvm.request` on the device that failed `upstream_error`, the runner's answer to a failed clone, boot or resume of a work VM and to anything else that went wrong unexpectedly in the request - an executor exception, or a code outside the closed list that its pipeline replaces by `upstream_error` (`workvm_unavailable` does not count:
  nothing started, or a resume that failed while the volume was away or its instance could not be confirmed gone, kept stopped with its disk, or a new VM that failed because the network boundary did not hold;
  `agent-runner-vm-start-failed` reports the failed starts),
  and sessions whose work VM or test VM the hub placed on the device, where it started, and whose source gave it up while a `workvm.request` or `test.run` of the session ran that failed `workvm_unavailable`, made at most two hours before the VM's start and ended at most 15 minutes before the VM was given up (counted for its target; `health.PLACED_SQL`),
  and sessions that ended `failed` with `model_access_unavailable` or `combination_unavailable` before they ever worked
  whose access decision on the device excluded a subscription as `runner_refused` for a reason of the device (`missing`, `unreadable`, `record_invalid`) and held none eligible
  (a start without a model access because of the device, task 01a29cae); a device without one has no line; unlike `agent_runner_vm_start_failures_total` it is the count the scheduler excludes a device on;
  hub textfile, `agent_hub.scheduler.health`, rule E-78 point 6, `03-api.md` §4.6.2 point 8)
  - Type: gauge
  - Labels: `device`
- Metric: `agent_hub_device_operations_waiting` (operations the hub accepted for the device more than 2 minutes ago whose start it has not reported) / `agent_hub_device_operation_wait_seconds` (how long the oldest of them waits);
  the device is the central executor an operation was routed to, else the session's; a device without such an operation has no line;
  the rows of the device lists carry the same figures (`operations_waiting`, hub textfile, `agent_hub.operations.waiting`, `03-api.md` §4.5)
  - Type: gauge / gauge
  - Labels: `device`
- Metric: `agent_hub_device_prompts_waiting` (prompts that wait longer than 10 seconds for their delivery to a session on the device that could take them now) / `agent_hub_device_prompt_wait_seconds` (how long the oldest of them waits);
  the hub measures both from its own rows every 15 seconds and the device reports nothing for them; the series name the worst of the last 4 minutes, so a delay between two writes of the textfile is not lost; a device without such a prompt has no line;
  both also count a prompt that was delivered later than that between two measurements;
  with three or more waiting at the newest measurement the scheduler places no new work there while another device can take it (hub textfile, `agent_hub.scheduler.delivery`, `03-api.md` §4.6.2 point 9)
  - Type: gauge / gauge
  - Labels: `device`
- Metric: `agent_hub_start_undecided_seconds` (the longest time a start of a session was without a decision of the hub, the worst of the last 4 minutes, measured every 5 seconds and once more when the start is decided: `order` for a child on a device without its access order, `placement` for a main session the scheduler has not judged yet, an automatic attempt among them from its time on;
  a session that waits for a named reason counts in neither;
  both lines, 0 without such a start, while the newest measurement is at most 4 minutes old, after that only the kinds that were decided late since; hub textfile, `agent_hub.sessions.start_figures`)
  - Type: gauge
  - Labels: `kind`
- Metric: `agent_hub_start_measured_age_seconds` (the age of the newest of these measurements; no line before the first one; hub textfile, `agent_hub.sessions.start_figures`)
  - Type: gauge
  - Labels: –
- Metric: `agent_hub_access_pending_due` (the rows of `hub.access_pending` a drain would take now) / `agent_hub_access_pending_oldest_seconds` (the time since the newest request of the oldest of them) / `agent_hub_access_pending_still_seconds` (how long rows have been due while the hub process closed none; hub textfile, `agent_hub.models.pending_figures`, ADR-818 section 6)
  - Type: gauge / gauge / gauge
  - Labels: none
- Metric: `agent_hub_wait_seconds` (the longest wait of the hub's own work in the database that its watch kept in the last 2 minutes: `lock` for a lock of which a wait or the holder's transaction took longer than 3 seconds, `queue` for the queue of the access decisions while it closed nothing for 30 seconds; both lines always, 0 without a wait; hub textfile, `agent_hub.db.lockwatch`);
  the watch looks every 2 seconds in a thread and on a connection of its own and keeps in `hub.hub_wait` which work held the lock, how long, in which state and at which place of the code, a ring of 2,000 rows
  - Type: gauge
  - Labels: `kind`
- Metric: `agent_hub_urgency_holds` (the open holds of live main sessions by the urgency rule, [ADR-1148](../adr/1148-pause-tasks-by-urgency-when-free-subscription-quota-is-low.md) §8; hub textfile, `agent_hub.urgency.store`) / `agent_hub_urgency_holds_total` (every hold so far: the rows of `hub.urgency_hold`, which are never deleted)
  - Type: gauge / counter
  - Labels: `urgency` (`low`, `normal`, `high`; a line for each, 0 without a hold)
  - Written only while the switch `urgency_quota_pause` (`src/agent_hub/features.json`) is on; switched off, the textfile has neither metric.
  - No alert: a hold is the intended behaviour.
- Metric: `agent_runner_device_vms_broken`
  - Type: gauge (workgroup VMs set aside after a failed restart, kept for the analysis; HOT-34, `05-runner.md` §3.3)
  - Labels: –
- Metric: `agent_runner_process_threads` (threads of the runner daemon process as the system counts them: `/proc/self/task` on Linux, `proc_pidinfo` on macOS, else the interpreter's threads; a steady daemon holds a few hundred, macOS refuses more than 16 384 per process; `agent_runner.threads`, alert `agent-runner-threads-high`)
  - Type: gauge
  - Labels: –
- Metric: `agent_runner_process_memory_bytes` (memory the runner daemon process costs now: its physical footprint on macOS, `ri_phys_footprint` of `proc_pid_rusage`, compressed memory included; its resident size on Linux, `/proc/self/statm`; left out when neither answers; a fresh daemon holds about 400 MiB;
  `agent_runner.procmem`, alert `agent-runner-memory-high`, restart above 4 GiB through the check of itself)
  - Type: gauge
  - Labels: –
- Metric: `agent_runner_workvm_slots` (work VM slots: `held` by a work VM that is not stopped or a pool entry, `free`; only on a device with work VMs; ADR-059 addendum 4, 05-runner.md §3.7)
  - Type: gauge
  - Labels: `state`
- Metric: `agent_runner_workvm_requests_waiting` (requests waiting for a work VM slot) / `agent_runner_workvm_stopped` (stopped work VMs: disk kept, no slot held)
  - Type: gauge
  - Labels: –
- Metric: `agent_runner_workvm_memory_free_bytes` (RAM a new work VM may use: above the host's base need - 4 GiB, or `MEMORY_RESERVE_MIB` -, less what workgroup VMs - also those starting - and work VMs hold, each with its host share of 208 MiB (05 §1.3.1); the device admission, 05 §3.8) / `agent_runner_workvm_cpu_load_ratio` (host 1-minute load per core, display only;
  the admission decides by the idle cores, `agent_runner_admission_cpu_idle_cores` - a work VM waiting in its queue only while another start boots, 05 §3.7, §3.8) / `agent_runner_workvm_disk_used_bytes` (the nominal disk of work VMs and their pool, shown only: no quota bounds it
  since #1855, the hub allocates by the measured disk)
  - Type: gauge
  - Labels: –
- Metric: `agent_runner_admission_active` / `agent_runner_admission_waiting` (the device's admission, 05-runner.md §3.8: active instances and waiting requests per kind - `session`, `work`, `ci`; the kind with the fewest active goes first; on a device with work VMs)
  - Type: gauge
  - Labels: `kind`
- Metric: `agent_runner_admission_wait_seconds` (the longest wait of a request of the kind in the device's admission, 0 when none waits; Release 44)
  - Type: gauge
  - Labels: `kind`
- Metric: `agent_runner_admission_cpu_idle_cores` (idle cores of the admission's last CPU measurement, `top`; it admits by them, not by the load average; Release 44)
  - Type: gauge
  - Labels: –
- Metric: `agent_runner_workvm_unresponsive` (running work VMs whose control channel has not answered for 2 minutes - the alarm of HOT-45, 13-work-vm.md §7; alert when above 0; on a device with work VMs)
  - Type: gauge
  - Labels: –
- Metric: `agent_runner_workvm_image_outdated` (1 while the `ready` work image does not carry the source tag of the runner's own `images/workvm` sources: the work image must be rebuilt, the root maintenance does it - HOT-60, 13-work-vm.md §4; on a device with work VMs)
  - Type: gauge
  - Labels: –
- Metric: `agent_runner_workvm_boundary_ok` (1 while the network boundary of the work VMs holds - the watcher runs with a fresh state and the loaded anchor matches -, 0 otherwise; HOT-57, 13-work-vm.md §6.4; alert `agent-runner-workvm-boundary` when 0; on a device with work VMs)
  - Type: gauge
  - Labels: –
- Metric: `agent_runner_workvm_volume_ok` (1 while the volume of the work VM slot homes hangs at its mount point, 0 otherwise; HOT-25, 13-work-vm.md §6; alert `agent-runner-workvm-volume` when 0; on a device with work VMs)
  - Type: gauge
  - Labels: –
- Metric: `agent_runner_device_verify_failures_total`, `agent_runner_device_metrics_dropped_total`, `agent_runner_vm_start_failures_total`
  - Type: counter
  - Labels: –
- Metric: `agent_runner_device_start_timeouts_total` (session starts that timed out, `agent_start_timeout`: no progress of the agent or too long; the runner sets a main session's start up again on another VM; HOT-42)
  - Type: counter
  - Labels: –
- Metric: `agent_runner_device_outbox_rejected_total` (outbox items the hub acknowledged as `rejected`; the log line `runner.sync item_rejected` names kind and code, for a session transition also the hub's and the reported state; HOT-44, `05-runner.md` §2.3)
  - Type: counter
  - Labels: –
- Metric: `agent_runner_vm_placements_total` (session placements on workgroup VMs, HOT-32, 05-runner.md §3.3: `preferred`, `room` - room measured on a running VM -, `restart`, `replaced`, `new_vm`, `moved` - a full or closed preferred VM left, HOT-48, ADR-075 addendum 10 -, `refused`)
  - Type: counter
  - Labels: `reason`
- Metric: `agent_runner_vm_room_checks_total` (room checks of a VM before a placement, 05-runner.md §3.3.1: `room`, `full` - measured -, `disk` - its guest's free disk is below `VM_DISK_FREE_MIN_MIB`, ADR-539 -, `unmeasured` - its guest did not answer in 2 s, no room -, `size` - an older size, takes no new session -, `golden` - an older golden while a newer one is ready, takes no new task;
  a running one still does when no VM of the newest golden can be made -, `cordoned` - closed for new sessions by an operator, `agent-runner vm cordon` or a requested `vm replace`, ADR-075 addendum 10 -, `program` - it holds a session of another agent program, ADR-3028 -,
  `withheld` - an older hub withheld it from new sessions in `session_vm_order`, 05-runner.md §3.3.3; a hub since ADR-3028 withholds none)
  - Type: counter
  - Labels: `result`
- Metric: `agent_runner_operator_github_connects_total`, `agent_runner_operator_github_connect_failures_total` (connects through the operator's GitHub token; KOR-27, ADR-053; target of ADR-538, rule E-62: the token file ends with the strip, P6, and the operator's GitHub identity record is used by the central executor)
  - Type: counter
  - Labels: –
- Metric: `agent_runner_github_identity_foreign_total` (GitHub steps of sessions refused because they chose another person's own GitHub account than the task owner's; log line `runner.alert github_identity_foreign` names the operation, task, session and the source of the choice; Grafana rule `agent-runner-github-identity-foreign`; ADR-628)
  - Type: counter
  - Labels: –
- Metric: `agent_runner_device_reads_slow_total` (platform calls of sessions - reads, work VM and browser calls, operation requests, relays - taken by the runner or answered more than 30 s after the session made them; log line `runner.alert read_slow`, audit `runner.alert` once per session in 10 min, Grafana rule `agent-runner-reads-slow`; HOT-46)
  - Type: counter
  - Labels: –
- Metric: `agent_runner_workvm_starts_total`, `agent_runner_workvm_cold_starts_total` (work VMs started, and of those cloned on demand instead of taken from the warm pool), `agent_runner_workvm_start_queue_seconds_total` / `_clone_seconds_total` / `_boot_seconds_total` / `_ready_seconds_total` (summed seconds of each phase of those starts: capacity queue, clone, boot, ready check;
  the `rate` of a phase over the `rate` of the starts is its mean; log line `runner.workvm start_phases` per start; `13-work-vm.md` §7), `agent_runner_workvm_start_failures_total` (work VM starts that failed in Lima or the ready check: new, stopped and pool VMs; HOT-42)
  - Type: counter
  - Labels: –
- Metric: `agent_runner_device_loop_stalls_total` (stalls of the runner's event loop above one second, one per `runner.alert loop_stalled` line of the task `loop-watch`; alert `agent-runner-loop-stalls`)
  - Type: counter
  - Labels: –
- Metric: `agent_runner_device_task_wipe_failures_total` (failed attempts to wipe a closed task from the device, one per `runner.alert task_wipe_failed` line of the reconcile step `task_wipe`; retried until one succeeds; alert `agent-runner-task-wipe-failed`; ADR-776)
  - Type: counter
  - Labels: –
- Metric: `agent_runner_workvm_step_failures_total` (steps of the work VM passes - health, idle, reconcile, ... - that failed unexpectedly, log line `runner.workvm step_failed`; alert `agent-runner-workvm-steps-failing`)
  - Type: counter
  - Labels: –
- Metric: `agent_runner_device_self_check_failures_total` (probes of the runner's check of itself the system refused: `threads`, `threads_in_system`, `open_files`, `open_files_in_system`, `processes`, and rounds whose process memory was above 4 GiB: `memory`; one minute of refusals of `threads`, `open_files` or `memory` ends the daemon for a restart, 05-runner.md §1.1;
  alert `agent-runner-self-check-failed`) / `agent_runner_device_self_restarts_total` (those restarts, and the ones the watchdog of the sampling round asked for, reasons `metrics_stalled`, `metrics_stuck` (§2),
  and the planned ones `vm_class` and `decisions`, over every daemon of the device: kept in `runner.sync_state` key `self_restarts`, so the next daemon reports a restart the exhausted one could no longer write)
  - Type: counter
  - Labels: `reason`
- Metric: `agent_runner_device_model_spend_usd` (platform key, daily; target of ADR-538, rule E-62: measured by the central executor from step P2, not by a runner device of the platform)
  - Type: gauge
  - Labels: `window`
- Metric: `agent_runner_subscription_unmeasurable_seconds` (since a subscription this device measures could last not be measured; only while it cannot, 05-runner.md section 10.6a; target of ADR-538, rule E-62: measured and reported by the central executor from step P2, not by a runner device of the platform)
  - Type: gauge
  - Labels: `subscription` (record ID), `cause`, `blocker` (`none` while the platform logs it in itself)
- Metric: `agent_runner_vm_probe_ok`
  - Type: gauge
  - Labels: `vm`, `wg`
- Metric: `agent_runner_vm_state`
  - Type: gauge (1 for the current state)
  - Labels: `vm`, `wg`, `state`
- Metric: `agent_runner_vm_cpu_ratio`, `agent_runner_vm_memory_bytes`, `agent_runner_vm_memory_limit_bytes`, `agent_runner_vm_disk_used_bytes`, `agent_runner_vm_disk_limit_bytes`, `agent_runner_vm_uptime_seconds`
  - Type: gauge
  - Labels: `vm`, `wg`
- Metric: `agent_runner_vm_guest_memory_available_bytes`, `agent_runner_vm_guest_memory_total_bytes`, `agent_runner_vm_guest_memory_reserve_bytes`, `agent_runner_vm_guest_swap_total_bytes`, `agent_runner_vm_memory_alarm` (1 while the VM has an alarm, §1.1)
  - Type: gauge
  - Labels: `vm`, `kind` (`agent`, `work`)
- Metric: `agent_runner_vm_guest_disk_free_bytes` (free bytes of the root file system inside a workgroup VM, from its guest), `agent_runner_vm_guest_disk_min_free_bytes` (`VM_DISK_FREE_MIN_MIB`), `agent_runner_vm_disk_low` (1 while the free disk is below it: the VM takes no session; ADR-539)
  - Type: gauge
  - Labels: `vm`, `wg`
- Metric: `agent_runner_vm_memory_pressure_percent` (PSI, §1.1)
  - Type: gauge
  - Labels: `vm`, `kind`, `level` (`some`, `full`), `window` (`10s`, `60s`)
- Metric: `agent_runner_vm_memory_state` (1 for the current light, §1.1)
  - Type: gauge
  - Labels: `vm`, `kind`, `state` (`ok`, `tight`, `full`)
- Metric: `agent_runner_vm_oom_kills_total` (OOM kills inside the VM since its boot)
  - Type: counter
  - Labels: `vm`, `kind`
- Metric: `agent_runner_vm_cordoned` (1 while the workgroup VM is closed for new sessions - `agent-runner vm cordon`, or a requested `vm replace` that waits -, else 0; it drains, its sessions stay; ADR-075 addendum 10, `05-runner.md` §3.3)
  - Type: gauge
  - Labels: `vm`, `wg`
- Metric: `agent_runner_vm_network_receive_bytes_total` / `_transmit_bytes_total`
  - Type: counter
  - Labels: `vm`, `wg`
- Metric: `agent_runner_vm_sessions`
  - Type: gauge
  - Labels: `vm`, `wg`, `state`
- Metric: `agent_runner_vm_guest_service_memory_bytes`, `agent_runner_vm_guest_service_threads` (resident memory and threads of `agent-guest-control` and `agent-guest-api` inside the VM, guest `GET /v1/metrics` `services`; HOT-55)
  - Type: gauge
  - Labels: `vm`, `wg`, `service` (`control`, `api`)
- Metric: `agent_runner_session_cpu_ratio`, `agent_runner_session_memory_bytes`, `agent_runner_session_memory_limit_bytes`, `agent_runner_session_workspace_bytes`, `agent_runner_session_runtime_seconds`
  - Type: gauge
  - Labels: `vm`, `session`
- Metric: `agent_runner_session_io_read_bytes_total` / `_write_bytes_total`, `agent_runner_session_oom_kills_total`, `agent_runner_session_hook_denies_total`, `agent_runner_session_hook_errors_total`, `agent_runner_session_sandbox_denials_total`, `agent_runner_session_egress_denied_total`, `agent_runner_session_model_tokens_total` (`direction`)
  - Type: counter
  - Labels: `vm`, `session`

Device-level host metrics (CPU, RAM, disk, network, boot time) are **not** duplicated: they come from the
existing node_exporter + `macos-memory-free.sh` series under the same `server` label.

### 3.1 Durations of hub requests and statements

Owner rule of 2026-12-30: every API call of the hub answers within the maximum of its endpoint, 500 ms by default, server-side, from the request received to the response sent, for every request ([ADR-4525](../adr/4525-every-endpoint-has-its-own-maximum-response-time.md)).
The hub knows the maximum of each route from `agent_hub.http.maximum`, whose table `scripts/response_times.py` generates from the list of the response times.
A statement is judged by the default or, when that is higher, by the maximum of its request; a statement of a job or a thread by the default.
The hub measures it itself (`agent_hub.http.timing`); how an operator reads it is in [hub-operation.md §7](../runbooks/hub-operation.md#7-durations-of-requests-and-statements-the-maximum-of-each-endpoint).

- **Request duration.**
  A `plain` request and a `long_poll` are timed to the last body message of their response, a `stream` to the response start, a `websocket` to its accept or close; a request that sends none of these is timed to its end.
  The figures of a `stream` and a `websocket` therefore end at the response start, accept or close: they are narrower than the measure of ADR-1191 section 2 (to the last byte of the answer) and say nothing about how long such a call stays open after it.
  The histogram `agent_hub_pulls_read_seconds` (ADR-1137 §7) is a different measure: it times only the read of a core pull request route, while `agent_hub_request_duration_seconds` times the whole request as above, so a call of such a route counts in both.
- **Log** on the logger `agent_hub.timing`: one INFO line per request and one WARNING line per statement over its maximum.
  - `hub.request method= route= kind= status= ms= max_ms= budget=ok|over statements= db_ms=`; `max_ms` is the maximum of the route, and `budget` is `over` when `ms` is above it
  - `hub.statement owner="<owner>" ms= statement=<hash> sql="<start of the statement's shape>"`
- **Slow requests** on the same logger: one WARNING line per request over `AGENT_HUB_SLOW_REQUEST_MS` (default 1000 ms; a long poll writes none), with where its time went.
  - `hub.slow method= route= kind= status= ms= db_ms= statements= pool_wait_ms= thread_wait_ms= turn_wait_ms= outbound_ms= outbound= in_flight=`
  - `pool_wait_ms` is the wait for a connection of the pool, the pool's check of the lent connection included; `thread_wait_ms` the wait of its work for a worker thread of the event loop.
    `turn_wait_ms` is the wait of a device call that takes the lock of the audit chain for its turn in the process (`agent_hub.audit.turns`), during which it holds no thread and no connection; of a request that ends, also cancelled, while its work still waits, it is the wait up to the request's end.
    `outbound_ms` and `outbound` are the time and number of its calls to the log store and to GitHub.
- **The watch of the served hub** (`agent_hub.http.loadwatch`), a thread of its own that writes on the same logger what no request line can show.
  - `hub.stall waited_ms= in_flight= oldest_ms= oldest="<method> <route>" stack="<module.function:line < ...>"` (WARNING): the event loop has not answered for longer than `AGENT_HUB_SLOW_REQUEST_MS`, repeated every 10 s while it lasts; `stack` names where the loop's thread is, code locations only.
  - `hub.stall_end ms=` (WARNING): the loop answered again after a stall.
  - `hub.load reason=<reasons> in_flight= oldest_ms= oldest= threads_busy= threads_queued= threads= device_threads_busy= device_threads_queued= report_threads_busy= report_threads_queued= start_threads_busy= start_threads_queued=` and, in the same line,
    `pool_size= pool_available= pool_waiting= pool_max= general_pool_size= general_pool_available= general_pool_waiting= general_pool_max=` and
    `http_connections= loop_lag_ms= db_active= db_idle_in_transaction= db_lock_waits= db_oldest_transaction_ms=` (WARNING): every 10 s while the load is high.
  - The worker threads have four lanes (`agent_hub.http.timing.TimedExecutor`): the work of the routes under `/v1/device/` runs on a device lane of its own, everything else on the general lane, so device calls never take the threads of a browser read; `threads_*` and `threads` count all lanes, `device_threads_*` the device lane alone.
  - Of the device calls, the work of the outbox push (`POST /v1/device/outbox`: the states of the sessions, events, usage) runs on a report lane of its own, `report_threads_*`, so a report never waits for a thread behind the polls of the other device calls; a queue there means that more devices push at once than the lane has threads, or that its pushes wait for connections or locks.
    The registrations of operations (`POST /v1/device/operations`) run on it as well: at most six at once have their turn (`agent_hub.audit.turns`), and none of them waits for a thread behind the polls.
  - The work starts (`POST /v1/device/work-start`), which every waiting start repeats every few seconds, run on a start lane of their own with half as many threads, `start_threads_*`, so a device reads and confirms the VMs placed on it without waiting behind them.
    A queue there means that many starts wait, not that a device call waits.
  - The admissions of the streams between two devices (`task live.ends`) and the audit rows of these streams (`task live.audit`) are work of the process on the general lane, at most one thread and one connection each at a time (`agent_hub.stream.backlog`).
    So a stream opens while every thread of the device calls is taken.
  - The connections follow the device lane and the general lane (`agent_hub.db.pool.HubPool`); the report lane and the start lane borrow from the device calls' pool: `pool_*` is the device calls' pool of 18, `general_pool_*` the general pool of at most 10 (`GENERAL_POOL_MAX`) for every other borrower; a borrower waiting for either is `pool_waiting`.
  - The reasons are `pool_waiting`, `threads_queued`, `slow_request` (a request has waited longer than the bound) and `loop_lag` (the loop answered later than the default maximum of 500 ms).
  - The `db_*` fields count the hub database's sessions from `pg_stat_activity`, never a query text; `db=pool_exhausted` says that no connection was free to read them.
  - `hub.load reason=heartbeat ...` (INFO) without the `db_*` fields: at the start and every 5 minutes while the load is not high, so a gap in the log means the process wrote nothing.
- **The release of freed memory** (`agent_hub.health.memory`, the job `health.memory_release` every 30 s): one INFO line per pass on the logger `agent_hub.memory`, not passed on to the root logger.
  - `hub.memory resident_mib= released_mib= malloc_in_use_mib= malloc_free_mib= ms= anon_mib= file_mib= threads= etag_answers= etag_mib= read_windows= read_ended=`
  - `resident_mib` is the process's resident memory after the pass (`/proc/self/statm`), `released_mib` what the pass gave back to the system with glibc's `malloc_trim(0)`, `malloc_in_use_mib` and `malloc_free_mib` what glibc then holds in use and free (`mallinfo2`), and `ms` the time of the trim; a figure the process cannot read is `-`.
  - `anon_mib` and `file_mib` split the resident memory (`/proc/self/smaps_rollup`: `Anonymous` and the rest of `Rss`): the anonymous part holds glibc's arenas, Python's own small-object arenas, the large allocations glibc maps by itself and the threads' stacks, the rest the mapped files (interpreter, libraries).
  - `threads` counts the threads of the process (`/proc/self/status`), also those Python did not start.
  - `etag_answers` and `etag_mib` are the addresses and the bytes (the JSON as GitHub sent it) the ETag caches of the hub's GitHub clients keep together (`agent_hub.pulls.github_app.KeptAnswers`; four clients: the pull reader, the glance and the central builds' two).
    Each client keeps at most `ETAGS_MAX` (4096) addresses and `ETAGS_MAX_BYTES` (32 MiB), no answer over `ETAGS_MAX_ANSWER_BYTES` (1 MiB) and no answer that carries code (`carries_code`: a comparison, a pull request's files, a commit with its files, a git blob).
    Kept as parsed JSON, they take about two to four times `etag_mib` of the resident memory (the more, the smaller the answers).
  - `read_windows` and `read_ended` are the read log's open windows (at most `MAX_KEYS`, 50,000) and its ended windows whose repeat rows wait to be written (no bound while the writes fail; a sweep that writes them empties it); one window takes about 2 KiB.
  - The line carries only these figures, read from the process's own files and counters; where the C library is no glibc the job writes none.
- **The connections prepared for the device state** (`agent_hub.device.rehearsal`): one line per start, before the hub listens, on the logger `agent_hub.device_connections`, not passed on to the root logger.
  - `hub.device_connections prepared= unprepared= failed= devices= ms= error=`
  - `prepared` and `unprepared` count the connections of the device lane (18 together) with and without the statements of `GET /v1/device/state` prepared, `failed` those of the unprepared that met an error, `devices` the devices whose state was read (at most one per kind), `ms` the time the preparation held the start up, `error` the class and the SQLSTATE of the first error or `-`.
  - WARNING when `error` is set, the limit of 5 s was reached, or a connection stayed unprepared although there was a device to read; else INFO.
  - A connection that replaces one that reached its age while the hub serves is prepared before it is lent, within a limit of its own (`RENEW_SECONDS`).
    It writes the same line for this one connection only when that is a WARNING (`prepared=0 unprepared=1`), so such a line names no start of the hub.
  - A connection that replaces a broken one, or that a request already waits for, is lent unprepared and not counted.
- **The hub's own starts** (`agent_hub.health.restarts`, the job `health.restarts`, first pass right after the start): one line per start on the logger `agent_hub.restarts`, not passed on to the root logger.
  - `hub.start oom_kill= starts_1h= starts_24h= unclean_24h= clean=yes|no|first`
  - WARNING when `oom_kill` is above 0, `clean` is `no` or `starts_1h` is 3 or more; else INFO.
  - `starts_1h` and `starts_24h` count the starts of the last hour and 24 hours with this one, `unclean_24h` those of the 24 hours whose process before ended without its orderly stop, from `hub.hub_start` (one row per start and per orderly stop, hub migration `20261222203500_hub_start`).
  - `clean=no`: the process before wrote no stop row, so it ended without its shutdown - killed for memory, killed after the stop timeout, or the host went down; `first` for the first row of the database.
  - The stop row is the first step of the orderly shutdown, before the jobs are stopped, so Docker's stop timeout of 10 s does not turn a deploy into `clean=no`.
  - The gap: the start is recorded by the job's first pass right after the start, so a process killed before that pass leaves no row, and the next start reads the stop before it as `clean=yes`.
  - `oom_kill` is the count of the container's cgroup v2 `memory.events` at the start, `-` where the file cannot be read.
    Docker starts a container whose main process ended in a new cgroup, whose counters start at 0 (checked with Docker on cgroup v2 and the systemd cgroup driver), so a kill of the hub process itself shows as `clean=no`, not in `oom_kill`; `oom_kill` above 0 names a kill of another process of the same container since it was created.
  - The same counts stand in `hub_starts` of `GET /v1/platform/fleet` and in `agent_hub.prom` (`agent_hub_starts`, `agent_hub_unclean_starts`, `agent_hub_memory_events_total`, §3), counted from the memory of the process without a statement; `memory.events` is read again every 60 s.
  - The alert rule `agent-hub-restarts-unclean` fires while more than one start of the last 24 hours followed a process that ended without its orderly stop.
- **Statements in pipeline mode.**
  psycopg gives no duration per statement in a pipeline: a statement queued there counts its send under its own shape, and the server's time counts under the fixed shape `PIPELINE WAIT` (each wait of the connection while a pipeline is on: its sync, the fetch of its results, its exit).

The fields, statuses, owners and what is and is not timed are defined in `agent_hub.http.timing` (module docstring) and pinned by `tests/platform/hub/core/test_timing.py`.

- Metric: `agent_hub_request_duration_seconds` (`_bucket`, `_sum`, `_count`; server-side duration of hub requests by route)
  - Type: histogram
  - Labels: `method`, `route`, `kind`
- Metric: `agent_hub_requests_over_budget_total` (hub requests by route over the maximum of their endpoint)
  - Type: counter
  - Labels: `method`, `route`, `kind`
- Metric: `agent_hub_request_limit_seconds` (the maximum of the endpoint those requests are judged by)
  - Type: gauge
  - Labels: `method`, `route`, `kind`
- Metric: `agent_hub_request_duration_seconds_max` (longest hub request by route since the copy of the file before)
  - Type: gauge
  - Labels: `method`, `route`, `kind`
- Metric: `agent_hub_statements_total` (database statements and transaction commands of the hub by owner and shape) / `agent_hub_statement_seconds_total` (time of those statements) / `agent_hub_statements_over_budget_total` (those statements over the default maximum or the higher one of their request)
  - Type: counter
  - Labels: `owner`, `statement`
- Metric: `agent_hub_statement_limit_seconds` (the maximum those statements are judged by)
  - Type: gauge
  - Labels: `owner`, `statement`
- Metric: `agent_hub_statement_duration_seconds_max` (longest such statement since the copy of the file before)
  - Type: gauge
  - Labels: `owner`, `statement`
- Metric: `agent_hub_statement_info` (the start of a statement shape's text)
  - Type: gauge
  - Labels: `statement`, `sql`
- Metric: `agent_hub_timing_failures_total` (failures of the hub's duration measurement; the work went on)
  - Type: counter
  - Labels: –

**Alarm and view** ([ADR-1191](../adr/1191-every-hub-api-call-answers-within-100-ms.md) section 7).
The figures live in the hub process and start anew at each hub start; Prometheus keeps them across starts, and `increase()` spans the reset of a counter.
There is one hub process per database ([hub-operation.md §1](../runbooks/hub-operation.md)), so nothing is merged across processes; the label `server` names the hub host.
The mirror process writes the statements of its own jobs with the label `process="mirror"` into a file of its own ([ADR-4716](../adr/4716-the-mirror-runs-in-a-process-of-its-own.md)); a query that joins `agent_hub_statement_info` aggregates it by `statement` first, since both processes may name one shape.

- `agent-hub-request-over-budget` (§5) fires per route (`server`, `method`, `route`, `kind`) while the longest request of the last 15 minutes is above the maximum of its endpoint.
  The condition reads `agent_hub_request_duration_seconds_max`, the longest request the hub kept per file, so one request is enough, also the first of a route after a hub start, which `increase()` of a new series does not count.
  It compares that figure with `agent_hub_request_limit_seconds`, so the rule holds no number of its own.
  It shows the worst duration and, as its second figure, the requests over the maximum of the window.
- A `stream` is measured to its response start and a `websocket` to its accept or close, so such a route fires only when its opening is slow.
  A `long_poll` is measured to the last body message of its answer; one that holds on purpose (up to 20 s, `POST /v1/me/host/poll` and `POST /v1/device/host/request`) has a higher maximum for that reason and fires only above it.
- `agent-hub-statement-over-budget` fires per statement shape and owner, with the start of the shape's text (`sql`), for the statements of requests (owners `GET /v1/x`, also `(late)` and `(open)`): a statement over its maximum breaks the rule also when its route answers in time (ADR-1191 section 3).
  The statements of jobs, signal workers, threads and tasks are no calls and are only shown.
- An alert stays firing while its route or statement stays over its maximum and clears 15 minutes after the last time: one alert per route or statement, never one per request.
  No switch, no threshold above the maximum and no silence: a known violation fires from the start.
- The view is the dashboard `agent-platform-hub` (§5), over the chosen time range: the calls over their maximum, the statements of requests and those of the other work.
  Each row has its count over the maximum, the worst duration and the last minute over it; a route also its requests, median and 95th percentile (from its histogram, an aid for reports, never the bound), a statement its runs and mean (the hub keeps no histogram per statement).

## 4. Sink B – hub (web display and user-owned devices)

- The runner cuts the samples it moves into the outbox into `metrics` items of at most 1,000 samples and at most 256
  distinct work VMs (WORKVM-CAP, `agent_runner.metrics.outbox.items_of`), the most the hub takes in one item and one
  push (`03-api.md` §6.1).
- Outbox item `metrics` (`03-api.md` §6.1) with samples of the device, its VMs and sessions → `metric_sample`
  (raw, 7 h since HOT-37) → 5-minute `metric_rollup` (avg/max, 90 days) built by a hub background task every 5 min.
  These spans bound what the charts load, not what is stored (rule [E-66](../KONZEPT.md#e-66),
  [ADR-111](../adr/111-bounded-hub-storage.md) §7): older raw samples move into `metric_sample_removed`, older rollups
  into `metric_rollup_removed` (`02-data-model.md` §2.10), which no API reads.
  Amended 2026-12-14 (the owner's decision B, migration `20261214164822_narrow_archives`): a raw sample its bucket's
  rollup took in (it counts and was received by `metric_rollup.received_through`) is deleted without a copy; only the
  others move into `metric_sample_removed`.
- The same pass sums the 5-minute rollups of devices, sessions and work VMs into two-hour buckets, `metric_rollup_2h`
  (`02-data-model.md` §2.8, migration `20261214200254_metric_rollup_2h`), which the long ranges of §6.3 read.
  In the transaction of the rollups it recomputes every two-hour bucket a sample received since its cursor touches (`rollup.COARSE_FILL`).
  It back-fills the history before the table in steps of two days of 5-minute rollups per pass, backwards from the bucket of its first run (`rollup.backfill_coarse`).
  The bound `metric_rollup_cursor.coarse_before` moves in the transaction of the rows it covers, so a pass that fails leaves it where it was and the next pass does the same step again.
  A reader uses the two-hour rows only from that bound on; no job deletes one.
- The same pass keeps, per device and step of 300, 1800, 7200 and 21600 s, the device's averaged CPU and memory over the step, `device_capacity_step` (`02-data-model.md` §2.8, migration `20261214230136_device_capacity_step`), which the free capacity of §6.3 reads.
  It computes a step by the chart's own expression over the device's 5-minute rollups of the step, recomputes every step a received sample touches (`rollup.STEP_FILL`) and back-fills the history the same way as the two-hour rollups, with its own bound `metric_rollup_cursor.steps_before` (`rollup.backfill_steps`).
  No job deletes such a row.
- The same pass folds the rollups of sessions and work VMs that became final into `metric_total` (CPU and memory per
  entity, kept after the rollups) and adds their network egress to `reservation_counter`; raw samples leave the live
  table only up to what was folded, none before the first fold (ADR-477 §2 and §7).
- A work VM that does not run (`stopping`, `stopped`, `deleting`) is sampled for its sizes (`13-work-vm.md` §10); its
  samples stay raw samples and never reach a rollup, so they add no runtime, CPU or memory to a task
  (`rollup.WORKVM_RAN`).
- Every statement of the pass stays within the default maximum of a statement ([ADR-4525](../adr/4525-every-endpoint-has-its-own-maximum-response-time.md), #2752).
  The pass reads the buckets of the received samples once (`rollup.read_touched`) and gives them to each recompute as keys, a chunk, an hour, a two-hour bucket or a day per statement; the fold, the back-fills and the prunes go in such steps as well.
  At the bound of 100 ms of that time this was not shown for the passes that fold a history not folded yet, where one statement took over 100 ms in three of five runs on a test VM ([F-PR2752](../hub-call-inventory/F-PR2752.md)); production has folded its history.
  Nor was it for the pass after hours of standstill, where `rollup.PRUNE_SAMPLES` took 136.4 ms once on a test VM with 2 cores.
  The pass stays one transaction; it folds about 25,000 rollups at most (`rollup.FOLD_BATCH`), and the next pass goes on from there.
- Works for user-owned devices that have no DFX monitoring stack.
- Usage, cost, context and quota values are not resource metrics; they arrive as `usage`/`quota` items
  (`usage_counter`, `usage_model_counter` per model, `quota_snapshot`).

### 4.1 Memory and CPU timeline of every job (JOB-TIMELINE)

Every job that runs in a work VM - a `test.run` (`runner.test_run`), a command of `workvm_exec`, a CI check - runs
through the job helper `workvm-job` in its own cgroup (the transient unit `workvm-job-<id>.service`).
Its supervisor
samples, from the start of the command to its end, every `MEMORY_INTERVAL` = 5 s: the job's own memory
(`memory.current` of that cgroup), the VM's `MemAvailable`, the memory pressure (PSI `some`/`full` avg10, percent
0..100 as the kernel reports it) and the job's CPU time so far (`cpu.stat usage_usec` of that cgroup: two points give
the cores the job used between them). 5 s
shows the steps of a test run (a worker that starts, a build step that links) while one sample - four small files -
costs the job nothing measurable; peaks between two samples are kept by the cgroup's `memory.peak`.
The supervisor runs in
the job's unit, so the job's bytes include its own few MiB (Python and the sampler thread).
A slot the sampler
could not take in time (the VM too busy to wake it) is written as missing, never filled in; at the exit it writes a
last point and the cgroup's `memory.peak` and `memory.events oom_kill` (a job the OOM killer hit shows a count above 0).
A timeline longer than 6 hours is folded to at most 4320 points (two neighbours into the larger job bytes, the smaller
available bytes, the larger pressure, and the offset and CPU time of the first of the two, so the cores between two
points stay right up to the exit point; a pair is missed only when both points were missed, and a pair with one missed
point keeps the measured values; the step doubles), so it still covers the whole runtime and keeps the high-water marks
of a busy VM.

Beside the timeline the helper reads `/proc/diskstats` ten times a second (JOB-DISK, helper version 11), from right before the command starts to its end, and keeps what the virtual disks of the VM did during the job (`disk`):

- `flushes` and `writes`: how many ended, the time they took together, and the slowest reading with its moment.
  A reading's value is the mean of what ended in it on one disk, rounded down, so the slowest single one took at least that long.
- `slow_seconds`: the seconds with a reading whose mean reached 100 ms.
- `stall_ms` and `stall_at_ms`: the longest time in which requests waited at one disk and none ended, and when it began.
  It is seen between readings, so a stall may be up to two readings (200 ms) longer, and one shorter than that may not show.

The disks of a work VM take no flush requests (ADR-059 addendum 6): `flushes` stays near 0 there, and `writes` and the stall are the figures to read.
The figures are of the disk the host serves, not of a volume above it.
The kernel counts a request from the moment the VM queues it, so many writes of the job itself also make the mean longer.
A stall is the stronger sign: the disk had work and finished nothing.
Neither proves the cause.
The record is whole or absent: a missing reading, a thread that could not start, a disk that came or went and a counter that fell leave none.
A failure of the record never ends or changes the job.
Nothing is written during the job, and nothing runs on the host for it.

The runner asks for the record on its own (`workvm-job disk <id>`), only while the device state carries `report_job_disk`; a job without one keeps its timeline.
A test run asks for it while its result files are collected, and only as long as the time before its VM goes allows (`no_time` else).

The runner reads the timeline once, after the job ended and before its VM goes (`workvm-job memory <id>`,
`agent_runner/workvm/jobmemory.py`) - or, for a job still running when its VM is torn down (`lost`), at that teardown,
up to that moment - and sends it as the outbox item `job_memory`; the hub keeps it in `job_memory` and deletes no
timeline (E-66).
A job of an older work image has no timeline (logged as `runner.workvm job_memory_missing`), and so
has a job whose work VM's alarm is raised or that did not answer for the job at its teardown (`reason=unresponsive`:
its teardown does not ask it again, HOT-45).
The job's start and end on the VM's clock anchor the timeline only as a
pair, when both lie within the runner's window of the job widened by one minute; otherwise that window.
Read it with
`GET /v1/monitoring/job?id=<tr-…|j-…>` (03-api.md §4.11), `agent-platform test show <tr-…|j-…>` (its `memory`, with the
hub's summary) and in the web on the card of an ended test run and of an ended work VM job (`workvm.run`) and on the
row of an ended CI check in the task tab "CI", with charts of the job's memory, the VM's memory pressure and the job's
CPU.
The hub orders the points by offset and computes what both show of them (E-58, `job_view` in
`agent_hub/monitoring/read.py`): the cores the job used since the point before (`cores`, per point, null where not
known, never 0) and the `summary` (points, missed points, the largest job bytes, the smallest available bytes, the
largest pressure, the most cores, the peak - the cgroup's, else the largest measured bytes - and the OOM kill); the web
and the agent tool only show them.
Since [ADR-3022](../adr/3022-what-the-hub-stops-keeping.md) a work VM job has no card of its own (no `workvm.run` is written); its timeline is read by its ID as before.
A CI check's job (`j-…`) is named by its `ci.check` event (`job_id`), whose row in the
task tab "CI" opens the same timeline (06-web.md §5.6a), and by its audit row `ci.job` (stage `ended`, detail
`job_id`); `agent-platform test show <j-…> --task <task>` gives it with `job` null (a CI job has no `workvm.run`
event).
The runner's window of a test run's or CI check's job is the job's own start (when the helper started it, not
when the run was requested) and its end, taken before the VM is deleted.
A timeline reaches the hub
a few seconds after the job's end: the web reads a missing one again ("Reload", or when it is opened again).

### 4.2 The VM start queue of a device (VM-QUEUE)

- Every device sample carries the device's VM start queue (`vm_queue`, `05-runner.md` §3.8): the waiting starts per
  kind (`session`, `work`, `ci`) and the oldest 100 with kind, task ID, requested RAM and vCPUs, since when and the
  reason of the last refusal by the admission (`cpu`, `memory`, `disk`, `macos`, `turn`, or none while nothing the
  admission judges holds it back), and whether it is a refused session's hold (the hub places its next attempt, here
  or on another device, unless the session was placed here meanwhile).
  No name, no title, no text.
- The hub keeps the newest queue of each device (`device_vm_queue`, `02-data-model.md` §2.8; an older sample never
  replaces it; a newer sample always moves its time and counts, but entries that differ from the stored ones only by
  less than 1 s in `since` are not replaced - the jitter of runners that derived `since` anew at every sample, task
  01a2699c; the runner now reports the wall time each request stored when it began to wait; a replaced queue is kept
  in `hub.row_history`, rule E-66) and reads it with its time and `stale` like every sample (`agent_hub.monitoring.vm_queue`).
  A device that
  never reported one has no queue: the display says "not available", never "nobody waiting".
- The display for platform admins: the numbers and reasons per kind on the page of a device of the platform overview (`06-web.md`, `/platform/fleet/:device`).
  The single starts with task, size, reason and since are named by `GET /v1/platform/fleet?part=queue` (`03-api.md` §4.11); no page of the web client lists them.
- The queue is display only: the scheduler no longer reads it (ADR-819 §4, `03-api.md` §4.6.2).
  A device whose work
  starts wait is not passed over; its load score is the only signal of the placement.
- Rollout: hub first (migration `0068_device_vm_queue`, then the code): an older hub refuses a `metrics` item whose
  device sample carries `vm_queue` (`request_invalid`).

### 4.3 The central work starts that wait for a device (WORK-DISK)

- The hub's central admission of work starts (`POST /v1/device/work-start`, `contracts/changes/WORK-DISK.md`) holds tickets without a grant; `GET /v1/platform/fleet` gives every device `work_starts`: how many wait, since when and how long the oldest waits by the hub's clock, and how many wait for each reason, or null when none waits.
  The reasons are `turn`, `busy`, `disk`, `moving`, `refused`, `ineligible` and `new`; `ineligible` is a placed test run that no device of its workgroup may take now (ADR-1776).
  Placed test runs exist only while the hub's switch `placed_test_runs` is on (`src/agent_hub/features.json`).
- Each start counts once, for the device that asked; it is never part of the device's own queue (`capacity.vms_queued`, §4.2), which the runner reports.
- These waits are scheduling, not device monitoring (§1.2): they never set a device's notice, badge, bar, state, "needs attention", order or filter, and never add to the device's capacity figures.
- The display (`06-web.md` §7.6, `web/src/ui/screens/platform-fleet/WorkStarts.tsx`): a section "Scheduling: central work starts waiting" of its own on the platform overview, after the devices, its sub-page `/platform/fleet/work-starts`, and a block of its own on the page of one device, after its host values.
- The section says on how many devices central work starts wait and, opened, shows at most ten devices with waits, the oldest first, with "Show all {n}" to the sub-page: per device the hub's central waits, oldest wait and reasons in words and, in a column of its own, the device's own queue, never added to them.
- Every figure is the hub's of one device: the page makes up no total or oldest wait over the devices or the reasons (CONTRIBUTING, "The frontend shows what the database holds"); a total of the platform needs a figure of the hub.
- No task, session or text is shown: the hub sends none.
- A hub that does not send `work_starts` (before WORK-DISK), or a malformed report, reads "not reported", never zero; a runner that reports no own queue reads as a dash.
- The figures are those of the newest read of the overview, so a wait that ended is gone with the next read.

## 5. Grafana assets (`agent`: `deploy/monitoring/`)

Delivered as a **prepared patch** for the infrastructure repository (created under `deploy/monitoring/patch/`,
never pushed there; `PROJECT.md`):

- Asset: `dashboards/agent-platform-devices.json`
  - Target path in the infrastructure repo: `grafana/provisioning/dashboards/json/Agent platform/`
  - Content: per `server`: free RAM (the VM memory budget less what the host uses), idle CPU cores and free disk (both from node_exporter), pool, VM memory budget, VMs by state, outbox backlog, hub connected, sync fatal; uid `agent-platform-devices`
- Asset: `dashboards/agent-platform-vms.json`
  - Target path in the infrastructure repo: same folder
  - Content: variable `vm` from `label_values(agent_runner_vm_state, vm)`; CPU, memory vs limit, disk, network, uptime, sessions by state, probe
- Asset: `dashboards/agent-platform-sessions.json`
  - Target path in the infrastructure repo: same folder
  - Content: variable `session`; CPU, memory vs limit, workspace, IO, OOM, hook denies, egress denies, model tokens
- Asset: `dashboards/agent-platform-hub.json`
  - Target path in the infrastructure repo: same folder
  - Content: variable `server` from `label_values(agent_hub_textfile_timestamp_seconds, server)`; the hub's requests and statements over their maximum (§3.1, ADR-1191 section 7); not checked for data by the test stack, which reads the runner's textfile only
- Asset: `alerting/agent-platform.yaml`
  - Target path in the infrastructure repo: `grafana/provisioning/alerting/`
  - Content: rules below; format `apiVersion: 1`, folder `Infrastructure`, interval 1m, `execErrState: OK`, `noDataState: OK`, header comment explaining each rule
- Asset: `textfile-dir.md` + install step
  - Target path in the infrastructure repo: host README / install script
  - Content: runner user write access to the textfile directory
- Asset: inventory tile
  - Target path in the infrastructure repo: `dashboard-inventory.toml`
  - Content: `[[servers]]` tile for the runner device (`prom_server`, `prom_instance = "localhost:9100"`) if not present
- Asset: absence alert
  - Target path in the infrastructure repo: `fleet-host-memory-absent` selector + own zero fallback
  - Content: for a new runner device

Grafana evaluates these rules and delivers their alerts; the hub evaluates and shows them as well and sends nothing (§6.5).

Alert rules (all `severity` + `component="agent-platform"`).
Where each rule counts under §1.2:
- Device alerts (the host and its runner's link to the hub): `agent-runner-textfile-absent`, `agent-runner-textfile-stale`, `agent-runner-capacity-low`, `agent-runner-sync-fatal`, `agent-runner-hub-disconnected`, `agent-runner-hub-unreachable`.
- Runner alerts at the device (the runner process, its store, queues, volumes and accounts; no host value and no device state of a device view):
  - the process: `agent-runner-self-check-failed`, `agent-runner-threads-high`, `agent-runner-memory-high`, `agent-runner-loop-stalls`, and by the hub's own measurement `agent-hub-device-prompts-late` and `agent-hub-device-operations-waiting`;
  - its store, queues and reads: `agent-runner-store-pool-timeouts`, `agent-runner-admission-wait`, `agent-runner-reads-slow`, `agent-runner-outbox-rejected`, `agent-runner-outbox-backlog`, `agent-runner-task-wipe-failed`;
  - its work VM boundary and volume: `agent-runner-workvm-boundary`, `agent-runner-workvm-volume`;
  - its accounts: `agent-runner-github-identity-foreign`, `agent-runner-github-quota-low`, `agent-runner-subscription-unmeasurable`.
- VM and session alerts (the device in their labels is only the place):
  - inside a VM or session: `agent-runner-vm-probe-failed`, `agent-runner-vm-memory`, `agent-runner-vm-disk-low`, `agent-runner-guest-memory-high`, `agent-runner-guest-memory-growing`, `agent-runner-session-oom`, `agent-runner-agent-start-timeout`;
  - the VM lifecycle alerts counted at the device of §1.2: `agent-runner-vm-start-failed`, `agent-runner-workvm-steps-failing`, `agent-runner-workvm-unresponsive`, `agent-runner-vm-broken`, `agent-hub-device-start-failing`.
- Hub alerts (no device): every other `agent-hub-*` rule.

The rules:

- Rule: `agent-runner-textfile-absent`
  - Expression (sketch): `count_over_time(agent_runner_textfile_timestamp_seconds{server=…}[10m]) < 20 or label_replace(vector(0),…)` (pushed metrics go stale, `up` is useless – existing guest-memory pattern)
  - For: 10m
- Rule: `agent-runner-textfile-stale`
  - Expression (sketch): `time() - agent_runner_textfile_timestamp_seconds > 120`
  - For: 5m
- Rule: `agent-runner-capacity-low` (bottleneck warning)
  - Expression (sketch): `agent_runner_device_capacity_low == 1`
  - For: 10m
- Rule: `agent-runner-vm-probe-failed`
  - Expression (sketch): `max by (server, vm)(agent_runner_vm_probe_ok) == 0`
  - For: 5m
- Rule: `agent-runner-session-oom`
  - Expression (sketch): `increase(agent_runner_session_oom_kills_total[15m]) > 0`
  - For: 0m
- Rule: `agent-runner-sync-fatal`
  - Expression (sketch): `agent_runner_device_sync_fatal == 1`
  - For: 0m
- Rule: `agent-runner-hub-disconnected`
  - Expression (sketch): `agent_runner_device_hub_connected == 0`
  - For: 10m
- Rule: `agent-runner-vm-memory` (warning)
  - Expression (sketch): `max by (server, vm, kind)(agent_runner_vm_memory_alarm) > 0` (§1.1; the log line `runner.alert vm_memory` names the VM, the light and the alarms)
  - For: 5m
- Rule: `agent-runner-vm-disk-low` (critical)
  - Expression (sketch): `max by (server, vm, wg)(agent_runner_vm_disk_low) > 0` (ADR-539: the free disk inside a workgroup VM is below `VM_DISK_FREE_MIN_MIB`, it takes no session that may go elsewhere; its guest frees ended sessions whose final state the host holds, under pressure 15 minutes after that, so what stays is live, just saved or not saved yet;
    the log line `runner.alert vm_disk_low` names the VM; runbook `vm-disk-full.md`)
  - For: 5m
- Rule: `agent-runner-vm-broken` (critical)
  - Expression (sketch): `agent_runner_device_vms_broken > 0` (log line `runner.alert vm_broken` names the VM)
  - For: 0m
- Rule: `agent-runner-admission-wait` (warning, Release 44: a request waits more than two minutes for the admission)
  - Expression (sketch): `max by (server, kind)(agent_runner_admission_wait_seconds) > 120`
  - For: 0m
- Rule: `agent-hub-database-per-task` (HOT-37, ADR-111 §4)
  - Expression (sketch): `max by (server) (agent_hub_database_bytes_per_active_task) > 50 MiB` - the hub's own textfile `agent_hub.prom` (`AGENT_HUB_TEXTFILE_DIR`, `agent_hub.storage.textfile`)
  - For: 30m
- Rule: `agent-hub-pulls-read-slow` (ADR-1137 §7)
  - Expression (sketch): `histogram_quantile(0.95, sum by (server, route, le) (rate(agent_hub_pulls_read_seconds_bucket[10m]))) > 0.5` - the reads of the core pull requests, in `agent_hub.prom`
    It watches a percentile of the read alone and is no maximum: `agent-hub-request-over-budget` watches every single request of these routes ([E-87](../KONZEPT.md#e-87), [ADR-4525](../adr/4525-every-endpoint-has-its-own-maximum-response-time.md)).
  - For: 10m
- Rule: `agent-hub-pulls-read-failing` (warning, ADR-1316 P5)
  - Expression (sketch): `sum by (server) (increase(agent_hub_pulls_read_failures_total[15m])) > 5` - the failed reads of the hub's pull reader by code, in `agent_hub.prom`; the repository's `hub.core_repo.read_failure*` names GitHub's words
  - For: 15m
- Rule: `agent-hub-pull-facts-late` (warning, the follow-up of #2576)
  - Expression (sketch): `max by (server) (agent_hub_pull_facts_wait_seconds) > 120` - how long the oldest change of an open head waits for its facts of auto-merge, as the pull reader measures it at the start of a pass, at most every 30 seconds (the gauge stands still while it runs no pass), in `agent_hub.prom`; the log line `pulls.facts late` names the heads.
    Facts nothing changed since count from an age of 780 s on, so the rule fires as well when those of an open pull request are older than 900 s (`hubfacts.BOUND_S`, ADR-2939).
    Those of one that became due with older facts count from then on, and those of every one from a start of the hub on
  - For: 0m
- Rule: `agent-hub-coordinator-standstill` (warning, ADR-1417)
  - Expression (sketch): `max by (server, cause) (agent_hub_coordinator_standstill) > 0` - a pull request the hub leads waits without a named reason, its review job or light checks start late, or the hub's decision of it keeps failing, in `agent_hub.prom`; the hub counted 2 or 15 minutes, or three failures in a row, before it names one, so one is an error
  - The hub's log names each one once, when it begins (runbook `hub-operation.md` section 6): `coordinator task=… pull=… step=… waits without a reason` for `silent`, `coordinator task=… pull=… review_late cause=…` or `… light_late cause=…` for a late start
  - For `step_failed` the log names every failure with its error: `coordinator task=… pull=… failed`, or for a whole task `coordinator.sweep task=… failed` and `coordinator.step task=… failed`
  - The attention list of the task shows only the late starts, not `silent` or `step_failed`
  - A task counts only while the hub leads its workgroup, so switching the leading off ends its counts with the next write of the file; only `step_failed` covers every task in the mode `coordinator`
  - For: 5m (a few passes of the coordinator, one a minute, may still repair it); the count of a cause stays above 0 for that time, not always for the same pull request
- Rule: `agent-hub-mirror-projector-late` (warning, ADR-4716)
  - Expression (sketch): `max by (server) (agent_hub_github_mirror_lag_seconds) > 30`, only while `agent_hub_github_mirror_rebuild{state="none"}` is 1 - the projector runs every second, so it stands still; builds of merge facts ask GitHub meanwhile
  - For: 2m
- Rule: `agent-hub-mirror-reconciliation-late` (warning, ADR-4716)
  - Expression (sketch): `max by (server, repository) (agent_hub_github_reconciled_age_seconds) > 120` - the bound up to which the mirror proves a build of the repository
  - For: 2m
- Rule: `agent-hub-github-reports-unfolded` (warning, ADR-4716)
  - Expression (sketch): `max by (server) (agent_hub_github_budget_report_age_seconds) > 60` - the views of the GitHub capacity miss what the devices used since then
  - For: 2m
- Rule: `agent-hub-mirror-process-gone` (warning, ADR-4716)
  - Expression (sketch): `max by (server) (max_over_time(agent_hub_mirror_duty{holder="mirror"}[1d])) - max by (server) (agent_hub_mirror_duty{holder="mirror"}) > 0` - a mirror process ran within the last day and none runs now; the hub runs its jobs itself meanwhile (runbook `hub-operation.md`)
  - For: 10m
- Rule: `agent-hub-database-growth` (warning, task 01a2699c)
  - Expression (sketch): `max by (server) (agent_hub_database_bytes - agent_hub_database_bytes offset 24h) > 2 GiB` - two samples of the hub's textfile 24 h apart; the expected rate and its basis: runbook `hub-storage.md` section 5
  - For: 60m
- Rule: `agent-hub-data-volume-warning` (ADR-111 addendum 2026-12-07)
  - Expression (sketch): `max by (server) (agent_hub_data_volume_used_ratio) > 0.8` - `statvfs` of `AGENT_HUB_DATA_VOLUME_DIR`, in `agent_hub.prom`
  - For: 10m
- Rule: `agent-hub-data-volume-critical` (critical, ADR-111 addendum 2026-12-07)
  - Expression (sketch): `max by (server) (agent_hub_data_volume_used_ratio) > 0.9`
  - For: 5m
- Rule: `agent-hub-github-deliveries-fill-disk` (warning, ADR-2032 S0, W4 of ADR-1937 section 4.8)
  - Expression (sketch): `max by (server) (agent_hub_data_volume_free_bytes) / clamp_min(sum by (server) (rate(agent_hub_github_delivery_bytes_total[6h])) * 86400, 1) < 30` - the free disk lasts fewer than 30 days at the stored deliveries' bytes per day of the last six hours (the hub deletes no delivery); the operator sizes the disk (ADR-1937 section 4.8)
  - For: 60m
- Rule: `agent-hub-github-hook-unhealthy` (warning, ADR-2032 S1)
  - Expression (sketch): `max by (server, hook, reason) (agent_hub_github_hook_unhealthy) > 0` - a compared GitHub webhook is not healthy for the reason in the labels; `GET /v1/platform/github-mirror` names the hook and its gaps (runbook `hub-operation.md`)
  - For: 5m
- Rule: `agent-hub-github-deliveries-lost` (warning, ADR-2032 S1)
  - Expression (sketch): `sum by (server, hook, closed_by) (increase(agent_hub_github_delivery_gaps_closed_total{closed_by=~"expired|import"}[1h])) > 0` - a listed delivery could not be had again, or an import of the owner's state was asked for instead
  - For: 0m
- Rule: `agent-hub-github-redelivery-refused` (warning, ADR-2032 S1c)
  - Expression (sketch): `sum by (server, hook, outcome) (increase(agent_hub_github_redeliveries_total{outcome=~"refused|unauthorized|forbidden|rate_limited|server_error"}[1h])) > 0` - GitHub refused a redelivery of the hub; a refused gap is asked again only after its wait and at most 5 times, the other four hold the webhook's asks (runbook `hub-operation.md` section 2.5)
  - For: 0m
- Rule: `agent-hub-github-redelivery-failing` (warning, ADR-2032 S1c)
  - Expression (sketch): `sum by (server, hook, outcome) (increase(agent_hub_github_redeliveries_total{outcome=~"no_answer|unrecorded|not_sent|error"}[1h])) > 0` - a redelivery of the hub got no answer of GitHub: none came, a pass ended before its record, nothing was sent, or the step failed in the hub (runbook `hub-operation.md` section 2.5)
  - Nothing is sent (`not_sent`) after the source's own hold, for a refused or unverified provider, while another thread holds the provider's lock - a verification or a token mint during its GitHub requests, or briefly any other use of the provider, such as a kept token's lookup -, after the pass's deadline and once the reading of the webhook's address ended.
  - For: 0m
- Rule: `agent-hub-device-start-failing` (warning, rule E-78 point 6)
  - Expression (sketch): `max by (server, device) (agent_hub_device_start_failures) > 2` - the device takes no new session while another device can, and a placed test run or work VM only when no other device has the room (`03-api.md` §4.6.2 point 8); the operator looks at it
  - For: 0m
- Rule: `agent-hub-device-operations-waiting` (warning)
  - Expression (sketch): `max by (server, device) (agent_hub_device_operations_waiting) > 0` - the hub accepted operations there more than 2 minutes ago and the device has not reported their start; the operator compares the lag of the device's outbox
  - For: 5m
- Rule: `agent-hub-device-prompts-late` (warning)
  - Expression (sketch): `max by (server, device) (agent_hub_device_prompt_wait_seconds) > 10` - a session that is ready got its prompt late or not yet; the operator looks at the runner process of the device, not at the load of the machine
  - For: 2m
- Rule: `agent-hub-start-undecided` (critical, ADR-818 section 6)
  - Expression (sketch): `max by (server, kind) (agent_hub_start_undecided_seconds) > 10` - the start of a session was without a decision of the hub for more than 10 seconds; the log lines `first_start.*` (`kind="order"`) and `reschedule.held` / `reschedule.failed` (`kind="placement"`) name the session and what stopped it
  - For: 0m
- Rule: `agent-hub-start-unmeasured` (warning, ADR-818 section 6)
  - Expression (sketch): `max by (server) (agent_hub_start_measured_age_seconds) > 120` - the job `sessions.first_start` measures every 5 seconds and has not for more than 2 minutes; the rule before it then knows of no start that still waits, so its silence says nothing
  - For: 0m
- Rule: `agent-hub-access-queue-still` (warning, ADR-818 section 6)
  - Expression (sketch): `max by (server) (agent_hub_access_pending_still_seconds) > 180` - access decisions have been due for more than 3 minutes while none was closed; the log line `access.pending_drained` names the rows, those left behind a held lock and the longest decision of each drain
  - For: 0m
- Rule: `agent-hub-restarts-unclean` (warning, task 01a29f27)
  - Expression (sketch): `max by (server) (agent_hub_unclean_starts{window="24h"}) > 1` - more than one start of the hub within 24 hours followed a process that ended without its orderly stop, a kill for memory among them (§3.1, log line `hub.start`); one unclean end such as a host reboot does not fire
  - For: 0m
- Rule: `agent-hub-github-budget-low` (warning, ADR-1051)
  - Expression (sketch): `min by (server, identity, resource) (agent_hub_github_budget_remaining / agent_hub_github_budget_limit and on (server, identity, resource) (agent_hub_github_budget_reset_timestamp_seconds - time()) > 900) < 0.3` - the hub's view across the central executors; background work already waits (`GET /v1/platform/github-budgets` names rates and floors)
  - For: 0m
- Rule: `agent-hub-github-app-events-missing` (critical, ADR-1051)
  - Expression (sketch): `max by (server, app) (agent_hub_github_app_events_missing) > 0` - a GitHub App does not send every webhook event the hub routes (its own `GET /app`, read at each executor's start and hourly; log line `runner.alert github_app_events` names them)
  - For: 0m
- Rule: `agent-hub-github-hook-silent` (warning, ADR-1051)
  - Expression (sketch): `max by (server, owner) (agent_hub_github_hook_silent_seconds) > 1800` - an owner's active hooks had no delivery for 30 minutes while it has open pull requests (log line `runner.alert github_webhook_silent`)
  - For: 0m
- Rule: `agent-hub-github-handoff-failed` (warning, ADR-1137)
  - Expression (sketch): `sum by (server, event) (increase(agent_hub_github_handoff_failures_total[15m])) > 0` - the hand-off of a stored webhook delivery to the pull reader failed and was rolled back alone; the reconciliation corrects the core pull requests within 60 seconds (hub log line `pulls.handoff event= seq= failed` names the delivery and the error's type)
  - For: 0m
- Rule: `agent-hub-request-over-budget` (warning, ADR-1191 section 7)
  - Expression (sketch): the longest request of a route in 15 minutes (`max by (server, method, route, kind) (max_over_time(agent_hub_request_duration_seconds_max[15m]))`) above `agent_hub_request_limit_seconds` of the same route - one alert per route.
    It also shows the requests over the maximum of the window (`increase` of `agent_hub_requests_over_budget_total`, a second figure the rule shows, §3.1)
  - For: 0m
- Rule: `agent-hub-statement-over-budget` (warning, ADR-1191 section 7)
  - Expression (sketch): the longest run of a statement shape in 15 minutes (`max by (server, owner, statement) (max_over_time(agent_hub_statement_duration_seconds_max{owner=~"(GET|HEAD|POST|PUT|DELETE|OTHER) .+"}[15m]))`, joined with `agent_hub_statement_info`) above `agent_hub_statement_limit_seconds` of the same statement and owner - one alert per statement shape and owner of a request.
    It also shows the runs over it of the window
  - For: 0m
- Rule: `agent-hub-github-quota-wait` (critical, ADR-1914)
  - Expression (sketch): `sum by (server, identity, resource, lane) (increase(agent_hub_github_quota_waits_total{lane=~"write|read|operation"}[15m])) > 0` - something waited for a GitHub quota, a defect by the owner's rule of 2026-12-21: a central executor's, a hub client's (`agent_hub.github_budgets.hub_meter`) or a session's wait
  - Where to look: the audit rows `github.quota_wait` name the credential or the session and the seconds; `GET /v1/platform/github-capacity` shows the consumption per hour against the limit
  - Replaces: `agent-hub-github-budget-person-held` (ADR-1051), retired by ADR-1914, so one hold raises one critical alert
  - For: 0m
- Rule: `agent-hub-github-quota-wait-background` (warning, ADR-1914)
  - Expression (sketch): `sum by (server, identity, resource, lane) (increase(agent_hub_github_quota_waits_total{lane="background"}[15m])) > 0` - background work (auto-merge, the outcomes) waited for a GitHub quota, a defect as well (ADR-1914 section 1)
  - For: 0m
- Rule: `agent-runner-reads-slow` (critical, HOT-46)
  - Expression (sketch): `sum by (server)(increase(agent_runner_device_reads_slow_total[5m])) > 0` (log line `runner.alert read_slow` names the session, the kind and the stage)
  - For: 0m
- Rule: `agent-runner-github-identity-foreign` (critical, ADR-628)
  - Expression (sketch): `sum by (server)(increase(agent_runner_github_identity_foreign_total[15m])) > 0` (log line `runner.alert github_identity_foreign` names the operation, task, session and source)
  - For: 0m
- Rule: `agent-runner-store-pool-timeouts` (HOT-42)
  - Expression (sketch): `sum by (server)(increase(agent_runner_store_connection_timeouts_total[10m])) > 0`
  - For: 0m
- Rule: `agent-runner-vm-start-failed` (HOT-42)
  - Expression (sketch): `sum by (server)(increase(agent_runner_vm_start_failures_total[15m])) + sum by (server)(increase(agent_runner_workvm_start_failures_total[15m])) > 0` (the runner log names the reason)
  - For: 0m
- Rule: `agent-runner-workvm-steps-failing` (critical)
  - Expression (sketch): `sum by (server)(increase(agent_runner_workvm_step_failures_total[10m])) > 100` (one VM whose every step fails makes about 50; log lines `runner.workvm step_failed` name step, VM, error type and place)
  - For: 0m
- Rule: `agent-runner-workvm-unresponsive` (critical, HOT-45)
  - Expression (sketch): `max by (server) (agent_runner_workvm_unresponsive) > 0` (running work VMs whose control channel has not answered for 2 minutes, 13-work-vm.md §7; the runner counts the two minutes itself)
  - For: 0m
- Rule: `agent-runner-self-check-failed` (critical)
  - Expression (sketch): `sum by (server)(increase(agent_runner_device_self_check_failures_total[15m])) + sum by (server)(increase(agent_runner_device_self_restarts_total{reason!~"vm_class|decisions"}[15m])) + <planned> > 0`,
    where `<planned>` is `clamp_min(sum by (server)(increase(agent_runner_device_self_restarts_total{reason=~"vm_class|decisions"}[1h])) - 2.5, 0)` (0 for a device without such series).
    The log lines `runner.alert pass_failing area=selfcheck` and `self_restart` name the reason.
    A restart for a new class of the device (reason `vm_class`) or for new decisions of the hub (reason `decisions`) is planned (`selfcheck.check.PLANNED_REASONS`) and left out until three planned restarts came within an hour, the bound of the self-restarts, so a flapping decision that restarts the runner in a loop still fires.
  - For: 0m
- Rule: `agent-runner-agent-start-timeout` (HOT-42)
  - Expression (sketch): `sum by (server)(increase(agent_runner_device_start_timeouts_total[15m])) > 0` (log line `runner.session agent_start_timeout` names the session)
  - For: 0m
- Rule: `agent-runner-outbox-rejected`
  - Expression (sketch): `increase(agent_runner_device_outbox_rejected_total[15m]) > 0` (log lines `runner.sync item_rejected` and `runner.alert session_transition_rejected` / `outbox_item_rejected` name kind, code and states; HOT-44)
  - For: 0m
- Rule: `agent-runner-outbox-backlog` (warning, ADR-062 section 3)
  - Expression (sketch): `max by (server) (agent_runner_device_outbox_backlog) > 50` (more than 50 items throughout the time, not necessarily the same ones, so it says nothing of the age of one; the hub stores them too slowly, or its answers about an item in conflict come too slowly to settle it, log lines `runner.sync runtime_asked` and `position_late`; `05-runner.md` §2.3)
  - For: 15m
- Rule: `agent-runner-subscription-unmeasurable`
  - Expression (sketch): `agent_runner_subscription_unmeasurable_seconds > 1800` (warning; the gauge is an age)
  - For: 0m
- Rule: `agent-runner-workvm-boundary` (critical, HOT-57)
  - Expression (sketch): `max by (server) (1 - agent_runner_workvm_boundary_ok) > 0` (the watcher of the work VMs' boundary does not run or the anchor does not match; log line `runner.alert workvm_boundary` names the problems)
  - For: 0m
- Rule: `agent-runner-workvm-volume` (critical, HOT-25)
  - Expression (sketch): `max by (server) (1 - agent_runner_workvm_volume_ok) > 0` (the volume of the work VM slot homes is not mounted and the runner could not mount it back; log line `runner.alert workvm_volume` names the problem)
  - For: 2m
- Rule: `agent-runner-guest-memory-high` (HOT-55)
  - Expression (sketch): `sum by (server, vm)(agent_runner_vm_guest_service_memory_bytes) > 300 MB` (a fresh VM: about 50 MB; restart: `runbooks/guest-services-restart.md`)
  - For: 15m
- Rule: `agent-runner-guest-memory-growing` (HOT-55)
  - Expression (sketch): `min_over_time(sum by (server, vm)(…)[1h:1m]) - min_over_time(sum by (server, vm)(…)[1h:1m] offset 2h) > 100 MB` (the floor of the last hour rose; short peaks do not count)
  - For: 30m
- Rule: `agent-runner-threads-high` (critical)
  - Expression (sketch): `max by (server) (agent_runner_process_threads) > 2048` (a steady daemon holds a few hundred; on 2026-12-02 a leak of about 140 threads per minute reached macOS's 16 384 after two hours and no subprocess could start; log line `runner.alert threads_high`)
  - For: 5m
- Rule: `agent-runner-memory-high` (critical)
  - Expression (sketch): `max by (server) (agent_runner_process_memory_bytes) > 2 GiB` (a fresh daemon holds about 400 MiB; on 2026-12-04 a daemon of 5.8 GiB stalled its event loop on every `fork` and full collection; above 4 GiB for a minute it restarts itself, reason `memory` of `agent-runner-self-check-failed`)
  - For: 15m
- Rule: `agent-runner-loop-stalls` (critical)
  - Expression (sketch): `sum by (server)(increase(agent_runner_device_loop_stalls_total[5m])) > 25` (more than five stalls above one second a minute; on 2026-12-04 329 within 25 minutes; log lines `runner.alert loop_stalled` name the frames)
  - For: 5m
- Rule: `agent-runner-hub-unreachable` (critical, c92f3ca0)
  - Expression (sketch): `max by (server, lane) (agent_runner_hub_unreachable_seconds) > 600` (a lane of the hub client has failed `hub_unreachable` for 10 minutes without an answer, with a failure at least every 2 minutes - an idle lane with one old failure counts 0;
    the runner probes and rebuilds the lane's pool itself once a minute, and only an answer resets the time, so this fires when the hub or the network does not answer or the rebuilds did not help; log lines `runner.alert hub_client_rebuilt` and `runner.sync hub_probe_failed`; on 2026-12-08 five tasks stood still for over an hour)
  - For: 0m
- Rule: `agent-runner-github-quota-low` (HOT-52, ADR-370)
  - Expression (sketch): `min by (server, account, resource) ((agent_runner_github_rate_remaining / agent_runner_github_rate_limit) and on (server, account, resource) (agent_runner_github_rate_reset_timestamp_seconds > time())) < 0.2` (warning; only while the window GitHub last named has not ended - the gauges change only with the next answer;
    the conflict watch and the other background readers already wait then, the devices dashboard's panel "GitHub quota" shows who used it)
  - For: 0m
- Rule: `agent-runner-task-wipe-failed` (critical, ADR-776)
  - Expression (sketch): `sum by (server)(increase(agent_runner_device_task_wipe_failures_total[2h])) > 0` (an attempt to wipe a closed task from the device failed within two hours; the runner retries at least hourly, so the alert stays while it keeps failing; log line `runner.alert task_wipe_failed` and the audit `runner.task_wiped` with result `failed` name the task and the reason)
  - For: 0m

Every line of the runner log (`runner.err.log`) starts with its time, `ts=<RFC 3339 UTC with milliseconds>`, as its
first `key=value` field (HOT-42, `agent_runner.logstamp`), so a fact line can be placed in time and parsed.
While the
event loop runs, the lines are written by a thread of their own (`logstamp.Background`); when more than 100 000 writes
wait for a slow stream, the excess is dropped and counted in `runner.log dropped count=<n>`.

Runner alerts outside the textfile: `runner.alert <name>` log lines - among them `vm_full_wait` (a resume tied to its
VM waits because that VM has no room, with the reason `stay=`; no session is placed on a VM without room any more,
05-runner.md §3.3.1, ADR-364 addendum 1; formerly `vm_placed_full`, HOT-48), `vm_memory` (a VM entered a memory alarm,
§1.1; also the alert `agent-runner-vm-memory` through its gauge), `vm_disk_low` (the free disk inside a workgroup VM
fell below `VM_DISK_FREE_MIN_MIB`, ADR-539; `runner.metrics vm_disk_ok` when it is above again; also the alert
`agent-runner-vm-disk-low` through its gauge), `metrics_stalled`, `metrics_stuck`, `metrics_restart`,
`metrics_paused` and `metrics_recovered` (the watchdog of the sampling round, §2; a restart it asks for also counts in
`agent_runner_device_self_restarts_total{reason="metrics_stalled"|"metrics_stuck"}` and so raises
`agent-runner-self-check-failed`) -, some also outbox audit rows
`runner.alert {alert,value}` at the hub: `origin_seq_conflict` (also `agent_runner_device_sync_fatal`),
`outbox_items_lost` (audit; items lost after a hub restore below the runner's 1 h outbox retention, `05-runner.md`
§2.3, KOR-10), `outbox_conflict_recovered` (audit; items the store lost in a power cut while the hub had them, the
runner took the hub's position, `05-runner.md` §2.3, HOT-25), `outbox_discarded` (audit; ADR-047),
`hub_client_rebuilt lane=<lane> failures=<n> seconds=<s> cause=<class>` (log line and audit with target
`hub_client`/`<lane>`; a lane of the hub client failed while a probe on a fresh connection got an answer, and its pool
was built anew; `05-runner.md` §2.3, c92f3ca0; counted in `agent_runner_hub_client_rebuilds_total`) and
`task_failing name=<task> restarts=<n>` / `task_recovered name=<task>` (log line only; a daemon task failed more than
10 times in 60 s of its run time and stays in its restart while the daemon goes on, `05-runner.md` §1.1, HOT-59),
`pass_failing area=<workvm|vm> pass=<name> error=<type> [errno=<name>] [reason=threads_exhausted] at=<place>` /
`pass_recovered` (log line only;
once per failing pass of the work VM and VM tasks, also for a failure of the whole device such as `errno=EMFILE`;
the pass catches it and goes on, so `task_failing` never sees it; HOT-59), `pass_failing area=selfcheck pass=probe
reason=<reason>` / `pass_recovered area=selfcheck pass=probe` (the daemon's check of itself was refused, task
`self-check`; counted in `agent_runner_device_self_check_failures_total`), `self_restart reason=<reason>
failed_s=<n>` (the daemon ends itself with exit 75 for a restart; counted in `agent_runner_device_self_restarts_total`),
`self_restart_held reason=<reason> restarts_1h=<n>` (a fourth restart within an hour held back; all three
`05-runner.md` §1.1, alert `agent-runner-self-check-failed`) and
`loop_stalled seconds=<s> at=<frames>` (the daemon's event loop did not run for more than one second, once per
stall, with the frames that blocked it; `05-runner.md` §1, task `loop-watch`, HOT-49; also counted in the metric
`agent_runner_device_loop_stalls_total` and its rule `agent-runner-loop-stalls`), `open_files_high
open=<n> limit=<n> percent=<p>` (log line only; the daemon's open descriptors passed 70 % of its limit, task
`files-watch`), `open_files_exhausted task=<name> errno=EMFILE|ENFILE reason=<text> open=<n|unknown> limit=<n>` (a
daemon task failed for want of descriptors), `open_files_limit_low limit=<n> need=<n>` (the start could not raise
the limit to the need; all three `05-runner.md` §1.1, HOT-61), `threads_high threads=<n> threshold=2048` (log line
only; the daemon process holds more than 2048 threads, task `threads-watch`, once until it fell below 1536 again,
`runner.threads settled`; also the metric `agent_runner_process_threads` and its rule `agent-runner-threads-high`),
`threads_exhausted task=<name> threads=<n>` (a daemon task failed because no thread could be started; every failure
line of a task, a pass or a step names it `reason=threads_exhausted`; both `05-runner.md` §1.1) and
`memory_growing rss_bytes=<peak>
grown_bytes=<growth> seconds=<s>` (log line only; the daemon's own peak resident memory grew by 256 MiB or more within
30 s, read by the thread of `loop-watch` with `getrusage`, without a `fork`, once per episode; `runner.memory settled`
ends it; the peak only rises, so growth below an earlier peak is not seen; a slower growth is watched through the
memory the process costs now, `agent_runner_process_memory_bytes` and its rule `agent-runner-memory-high`; HOT-63).
Lines whose metric or rule is named above are watched through the rule of that metric (in the table above);
no alert rule watches the others, which are read in the audit log and the runner log.

## 6. Display in agent.dfx.swiss

- Viewer: Org member
  - Device level: devices of the org and platform devices assigned to the org's workgroups, each once as its card on the page "Devices" (ADR-760): online, the hub's load score with its CPU and RAM bars (ADR-819), the memory bar of the VM budget, disk, network, uptime, prepared VMs, `capacity_low` badge naming what is short (`capacity_reasons`); the monitoring page counts the warnings
  - VM level: VMs of workgroups with `wg:read`
  - Session level: sessions of workgroups with `wg:read` incl. usage/cost/context
- Viewer: Org admin
  - Device level: same
  - VM level: same
  - Session level: same + audit links
- Viewer: Task reader
  - Device level: –
  - VM level: –
  - Session level: sessions of the task (task screen)
- Viewer: Quota owner
  - Device level: –
  - VM level: –
  - Session level: own subscription quotas (`GET /v1/me/quotas`)

A platform device is shared between orgs: other orgs' VMs and sessions are never shown, only device totals.
API: `GET /v1/monitoring/overview`, `GET /v1/monitoring/series` (`03-api.md` §4.11), SSE `metrics` frames while the
monitoring page, its subpage of the unassigned entries or the page "Devices" is open.
Ranges offered: 15 min, 1 h, 6 h (raw), 24 h, 7 d, 30 d, 90 d (rollups); the client asks
by range (`range=`) and the hub answers the window, its step and its source (`agent_hub.monitoring.read.RANGES`);
the further metric of a chart is read with that window, so both metrics have the same buckets.
Every figure the screen shows is the hub's: the capacity reasons and use of a device (`03-api.md` §4.6.2), the
network rates of a sample (`net_rx_rate`/`net_tx_rate`, bytes per second since the entity's sample before, null
without one or after a counter reset; computed when a sample is read, never stored, so samples stored before them get
them as well) and of a series (the rate metrics), the shares of a sample (`mem_share`, `disk_share`,
`guest_mem_available_share`: used over present by one rule, `agent_hub.monitoring.read.share`, null when the values do
not fit together, §1), the moment a sample turns stale (`stale_at`, 60 s after it), the share of the context window a
session's newest request used (`context_share`, `agent_hub.consumption.totals.context_share`), the VM of each session
(`vm_id`) and the counts of the warnings
(`summary`: devices with low capacity, VMs and work VMs with a fresh memory alarm, entries assigned to no listed device
or VM, counted before the session cap), and the CPU state of a VM and the cores and summary of a job's timeline
(below, §4.1).
The entries assigned to no listed device or VM are also answered page by page (`part=unassigned` of the overview, `agent_hub.monitoring.read.unassigned`), with the same number as `total`, so their list can be read without the whole overview.
The web client and the agent tool show them; neither computes them.
The count of VMs and work VMs with a memory alarm is a figure of VM monitoring, the count of devices with low capacity one of device monitoring, and neither stands for the other (§1.2).
Only presentation stays in the
client: units and locale (a byte count in GiB, a share in percent, the hub's `cost_micro_usd` in USD) and the age of a
value on its own clock, greyed once that clock is past the hub's `stale_at`.
Smartphone: one column, every chart drawn across the content width of its card with its value range and its time range (`06-web.md` §12.1, ADR-3670).
At every width every chart fills the full width of its content area and never stands beside another chart ([ADR-3757](../adr/3757-every-chart-fills-the-full-width.md)).

CPU state of a VM (CPU-HEALTH): the overview gives every VM and work VM `cpu_state` - `ok`, `tight` or `full`, the
light names of the memory state - from its newest fresh sample that measured the CPU, null without one (`cpu_state`,
constants in `agent_hub/monitoring/read.py`): `full` above 90 % busy (`CPU_FULL_BUSY`) or CPU pressure (PSI some avg10)
above 20 % (`CPU_FULL_PRESSURE`), `tight` above 70 % (`CPU_TIGHT_BUSY`) or 5 % (`CPU_TIGHT_PRESSURE`), `ok` below - but
`ok` only when the busy share was measured (it is null for a VM's first sample): "enough reserve" is never said of an
unmeasured value, while the pressure alone may still show `tight` or `full`.
A work VM is judged on the busy share of
its job limit (`cpu_job_busy_ratio`, §1) when its runner sent it, so a job that uses all it may is `full`.
The live
`metrics` frames carry the `cpu_state` of each VM's and work VM's sample, so a badge always belongs to the values shown
beside it; a row whose sample has turned stale since shows no badge (a judgement of then is no state of now).
The charts
of a VM and a work VM add the CPU pressure (`cpu_psi_some_avg10`) and the load (`load1`), and a work VM's also the busy
share with that of its job limit (`cpu_busy_ratio`, `cpu_job_busy_ratio`): a workgroup VM's `cpu` chart is already the
guest's busy time (`cpu_ratio`), a work VM's is the host's cost.
Where the runner cannot read a work VM's host process (slot accounts), its `cpu` chart shows the guest's busy share times its vCPUs instead (`agent_hub.monitoring.rollup.cores`, §6.3a).
`cpu_psi_some_total_usec` is stored and readable as a
series but has no chart of its own (one chart per CPU pressure).

Memory inside a VM (§1.1): the charts of a VM and a work VM add "Memory in the VM", `guest_mem_available_bytes`
against `guest_mem_total_bytes`, before the CPU charts.
No other chart shows it: the "Memory" chart is the host's
footprint, the row only the newest value.
The memory pressure, swap and OOM kills are series without a chart of their
own (readable through the APIs of §1.1); the row shows their newest values.

### 6.1 UI health of the web clients (early warning, ADR-086 §5, KOR-35)

The web client observes long tasks of its main thread (`PerformanceObserver('longtask')`, else event-loop gaps of a
1 s timer) and counts, per **view type** – a closed list of route patterns and tabs in
`contracts/enums/ui-views.json` (e.g. `task.chat`, `monitoring`), never an ID – the blocks over 200 ms (`count`),
their summed duration (`blocked_ms`) and the bucket of the longest one (`max_bucket`: 200, 500, 1 000, 2 000,
5 000, 10 000, 30 000 ms).
At most once an hour, and only when it counted something, it sends
`POST /v1/telemetry/ui {version, views}` **anonymously** (no signature, no cookie, `keepalive`).

The hub accepts at most 64 views and 8 KiB per report, clamps each view's values (`count` ≤ 100 000, `blocked_ms` ≤
3 600 000, `max_bucket` ≤ 6), counts a view type it does not know (a newer client) as `other`, and adds the values to
`hub.ui_health_slot` per UTC day, version, view type and one of 8 slots (`reports` counts the reports; up to 8 reports
at once take different slots and wait for no other report's commit, a report beyond them waits for the holders of the
slot of its process; the read sums the slots and the rows the previous hub code kept in `hub.ui_health_daily`; hub
migration `20261219013056_ui_health_slot`, ADR-1191).
Nothing about the sender is
stored (no user, org, device, address); only the version the hub serves (its own, the web client's `config.version`)
is kept by name, every other version (a tab of an older build, an invented one) counts as `other`; a report adds its
views with one atomic upsert, in the sorted order of the views, and waits for no lock of the day (ADR-1191); the rows
are kept (rule [E-66](../KONZEPT.md#e-66): no job deletes
them, and the triggers `ui_health_daily_kept` and `ui_health_slot_kept` turn a delete into nothing) and every org export
carries them complete (hub-wide);
the read below still covers at most 90 days; the anonymous rate limit (30/min per source: an IPv4 address or an IPv6 /64 network) applies.
In the split form of a backup the hub-wide file carries them once.
With very few users a day's counter may in practice belong to one
person; it still names no person, task or content.

Platform operators (`platform:inviter`) read the counters with `GET /v1/platform/ui-health?days=` (1–90, default 7;
newest day first, at most 10 000 rows) or on the hub host with `agent-hub ui-health [--days N]` (one JSON line).
A view
type whose `count` or `max_bucket` rises after a release is the early warning that a list of that view does not
withstand its amount of data.

### 6.2 Platform overview of devices and VMs (platform admins)

The monitoring of an org shows only its own VMs and sessions; a shared platform device thus shows a fraction of what
runs on it (one Mac Studio ran 21 VMs while an org's view showed 6: the rest were agent VMs of other members' private
orgs, the reserve VM and 13 work VMs).
Platform admins – the platform role `operator` or `inviter` of the platform log
(`platform:admin`, `03-api.md` §3) – read the whole platform with `GET /v1/platform/fleet` (`03-api.md` §4.11; every
read in the audit, `read.platform.fleet`):

- every device that is not removed, platform and org devices of every org: presence, version, capacity (`cpus`) with
  the hub's capacity figures, the newest device sample (CPU in cores against the CPUs and its share `cpu_share`,
  memory used / present and disk with their shares, network with its rates, uptime), `stale`, and its listed VMs per
  group (`group_counts`);
- per device what used its CPU (`cpu_split`: the cores of the VM processes, of the platform's own and the remainder, §1), and their sums over the listed devices in `hardware_total`;
- no figure from a stale sample: `cpu_share`, `cpu_split`, `disk_free_bytes` and `free_shares` of a device are null while `stale` is true, and `latest` keeps the old sample with its time;
- no central executor's host: a VM on the hub host whose runner announced `host.central_executor`, or that a central
  certificate names, is in no list and no total (the owner's words of 2026-12-21: "in der geräteliste hat eine vm
  nichts verloren");
- per device the work it carries now (`active`): the occupying sessions of its active agent VMs and its active VMs, where a VM is active only with a fresh sample, neither set aside nor stopping or stopped, and an occupying session (agent VM) or the state `running` (work or CI VM);
  a pool, stopped, set-aside or stale VM is inventory only, and the `summary` counts the same over the whole platform (`active_vms`, `active_sessions`) beside the paused devices (`paused`);
- per device every VM: workgroup VMs (`agent`) and reserve VMs (`pool`) from the `vm` rows the device reports, with
  their size; work VMs (`work`, KOR-29) from their samples within 15 min, which a runner sends for every work VM that
  is not deleted (a stopped one with its sizes only, so stopped work VMs are listed; an ended session is kept in an
  org's overview only by a starting or running work VM) and which carry the vCPUs (`cpus`); a work VM whose newest
  sample is the one `deleted` sample its runner sends once it confirmed the deletion is listed no more at once, while
  a work VM that only went silent stays until its 15 min end; VMs set aside after a
  failed restart (`runner.vm_broken`, HOT-34) are those whose newest sample has the state `broken`; CI VMs (`ci`,
  `16-ci-runners.md` section 17) are the work VMs the hub knows as CI VMs (`hub.ci_vm`, or a `runtime` item of
  `vm_kind` `ci` that arrived before the next rollup pass recorded it), never listed or counted as `work` as well.
  Each VM carries its newest sample, its org and workgroup, its occupying
  sessions or, for a work VM, its session, the share of its RAM its host footprint takes (`memory_share`, null above
  100 %, §1), and its `group` (`broken`, `stopped` for a stopping or stopped VM, else its kind);
- the orgs these name, with `private` and the founder of a private org;
- `summary`: the devices, those online, the VMs, the VMs per group (`groups`, adding up to the VMs) and the VMs with a
  fresh memory alarm of the whole platform, counted before any cap.
  The count of VMs with a memory alarm is a figure about VMs; it is no figure, state or warning of any device, and the device list does not show it (§1.2).

The values of a device in this overview are those of its physical host only (§1.2); a VM's guest values and lifecycle events stay with the VM.

Assignments (contracts/changes/FLEET-ASSIGNMENT.md): per work, CI and test VM the ID of its session's task and what it carries and does now (role, work image, `starting`, `executing`, `idle` or `unknown`, the check of a CI VM, the core cap where it holds).
Its runner reports that in its work VM samples while the device state carries `report_vm_assignment` (`hub.workvm_assignment`).
Per device the overview names the starts waiting on it for a VM with their reasons (its VM start queue, §4.2), and over the listed rows the queued, waiting and executing work, a test VM never counted as work.
A report, sample or queue older than 60 s is shown as not known, never as idle or zero.
The head and pull request of a CI check reach only a reader who is an active member of its organization (`ci_pulls`), from the hub's own record of that organization's pull requests (E-93); nothing is read from a device or GitHub within the request.

**One state, one figure of the free capacity, the charts** (ADR-3035, contracts/changes/FLEET-STATE.md, contracts/changes/FLEET-FREE-CAPACITY.md).
Every device has exactly one state (`status.state`): `offline` before `paused` before `restricted` before `online`; `restricted` names an online, open device the hub limits (capacity warning, runner below the minimum version, a device state other than `active`, a newest sample that says it is not reachable).
Failed starts are no reason of a state (§1.2, "VM lifecycle failures are no host health"): the hub's count of them (`start_failures`) is a detail of the scheduling, shown apart from the state, and changes neither `status` nor `summary.states`.
`status.reasons` names every reason that applies, also what a state of higher precedence hides, and `summary.states` counts the devices per state, adding up to `summary.devices`.
Every device has one load figure (`load_use.pct`): 100 less the free figure the hub stores with each load measurement, the smallest of the CPU, memory and disk shares (ADR-2020 D-2020-15), rounded up; null without a figure, never a fallback to the CPU and memory alone.
The pages show what is free, never the use: `load_use.free_pct` = 100 less that figure per device, and `free` for the whole platform.
`free` is the newest computed 300-s step of the platform's chart: per device the averaged figure of the resource it has least of left (CPU, memory or disk), weighted by its CPU cores, taken from 100.
The free percentages of the platform and of each device lie in the stored steps as the pages show them (KONZEPT E-101): the database writes them with every step the job stores (hub migration `20261228174450_fleet_step_free`), and the head figure and both charts read them.
The background build of the stored answer reads it (`agent_hub.platform.fleet_series.newest_free`); it is null while the newest step ended more than 15 minutes before, so a pass that stands still shows as no measurement, never as 0 % free or as an older value.
`summary.usable` counts the devices usable by their state alone: the `online` ones and those `restricted` by `capacity_low` alone (`agent_hub.platform.fleet_state.usable`).
A device whose starts keep failing still counts, since failed starts are no reason of a state.
The CPU, memory and disk figures of a device, its hardware sizes, the charts of what is free of it and of its CPU, memory and disk and its VMs in their groups belong to its own page.
The overview shows per device its state, its free capacity, its last contact, its active work and the count of its VMs per group, and above the devices the free capacity and the charts of the whole platform.
The charts read only stored steps: the job `monitoring.fleet_steps` (every 300 s, `agent_hub.platform.fleet_steps`) sums each runner device's load measurements per step of 300, 1800, 7200 and 21600 s (`hub.fleet_device_step`) and the platform's per step (`hub.fleet_platform_step`).
A platform step holds the load figure averaged per device and weighted by its CPU cores, how many devices were measured, and the CPU core-hours the sessions and work VMs measured (the runner usage's term, ADR-477).
Each measurement's load figure is rounded up to a whole percent before it is added, as the device table rounds it (`agent_hub.scheduler.load.use_pct`), and the step averages those exactly, so table and chart agree.
The averages of both charts show one decimal place, a half of the use rounded up (28.25 % in use reads 28.3, 71.7 % free), so use and free share add up to 100.
Each pass recomputes the last hour, catches up at most six hours after a standstill and back-fills one 21600-s step backwards, down to the oldest measurement or the start of the rollups' 90 days; a step it has not computed is served as such, never as zero.
Work a 5-minute rollup takes in later reaches its steps too.
The rollup pass marks every 21600-s step but the current one whose rollups of sessions and work VMs it wrote (`hub.fleet_work_mark`), last in the transaction in which it writes them and prunes their raw samples, so the mark lasts when the samples are gone.
It records up to which cursor it marked (`metric_rollup_cursor.fleet_marked_through`); a pass that finds it NULL or other than the cursor it locked follows a pass without marks (the release before) and marks every 21600-s step of the rollups' 90 days once more.
Each pass takes at most eight open marks: first those whose step reaches the retention edge within 24 hours, oldest first (at most five that still overlap it), then the others, newest first; a mark completely behind the edge is taken in by the pass that reads it.
It recomputes the platform steps of each marked step it computed before that ends after the rollups' retention; the rest stay open for the next passes.
It takes a mark in only up to the count of marks it read, right before it moves its cursor, so a mark set again while it computes stays open; no mark is deleted.
The pass recomputes the current step with the last hour anyway; `hub.fleet_step_cursor.received_through` is no longer used.
A step recomputed once more (`redo_before`, set by hub migration `20261227221157_fleet_step_late_and_redo` for the rounded figure) goes one 21600-s step per pass backwards and stays computed meanwhile.
Hub migration `20261228174450_fleet_step_free` fills the free percentages of every stored step a range can show, while the hub is stopped, and sets it once more for the older steps, so the charts have no gap after the release.
That redo recomputes the load alone, from the measurements, which are kept without a bound; a stored step keeps its work and, at every length, exactly the cores it was computed with, also none.
No pass replaces the work of a step that starts less than 300 s after the start of the rollups' 90 days: its rollups may be pruned completely or in part.
The central executors' hosts count for neither, also one removed since.
`GET /v1/platform/fleet/series` and `GET /v1/platform/fleet/{device}/series` (`03-api.md` §4.11) take the ranges of §6.3 and read at most 360 stored rows by their primary key.
Measured on an estate of 50 devices (`tests/platform/hub/monitoring/test_fleet_series_timing.py`): 1,619,200 device steps and 32,384 platform steps over 92 days, 156,000 load measurements and 576,000 rollups of 8 days.
There every request of every range took at most 5.7 ms, every statement of a request at most 3.9 ms and every statement of a pass with its back-fill step at most 21.9 ms; the figures hold for this estate only.

Operational data only: no name, no title, no text, and a task only by its ID.
Names of orgs, workgroups and members are end-to-end
encrypted; the web shows one only where the admin decrypts it itself (`06-web.md` §7.6).
The screen reads the
overview again every 15 s while it is visible (the sampling interval); ages count every second as in §6.
The hub builds the answer outside the request and stores it (`03-api.md` §4.11, `agent_hub.platform.fleet_store`): once when it starts, and for 20 s after each read again whenever the newest build is 3 s old.
So at a read every 15 s the answer is at most 3 s and one build old and never `outdated`.
The first read after a pause in reading gets the answer stored last, `outdated` with its `built_at`, and asks for a build at once.

### 6.3 Device capacity charts (feature `device_capacity_charts`)

The monitoring page of an organization shows two charts in the form of the page "My subscriptions": the free device capacity over time ("Netto frei im Verlauf") and who used how much runner capacity ("Wer hat wie viel genutzt").
Both belong to the hub switch `device_capacity_charts` of `src/agent_hub/features.json` (ADR-906 §11).
While it is off, the hub is built without their two routes, which then answer like any unknown path (`404 not_found`), and the web client, which reads the switch in `features` of `GET /v1/config`, shows neither chart.
The hub computes every figure; the web client only formats it (percent, core hours, times).
API: `GET /v1/monitoring/capacity` and `GET /v1/monitoring/runner-usage` (`03-api.md` §4.11).

**Ranges.**
Both routes take `range`, one of `1h`, `5h`, `24h`, `7d`, `30d`, `90d`, with the steps of the chart of "My subscriptions": 300 s for `1h`, `5h` and `24h`, 1800 s for `7d`, 7200 s for `30d` and 21600 s for `90d` (`agent_hub.monitoring.capacity.RANGES`).
The hub answers the window of the range that ends with the step holding its clock, `[to - length, to)`, as `GET /v1/monitoring/series` does with its ranges (`range_window`).
A window that starts within the raw retention (7 h: `1h`, `5h`) is read from the raw samples, every longer one from the rollups (`rollup` of the answer, `agent_hub.monitoring.read.rolled_up`).
A rollup bucket exists once the rollup job's pass after it ran (§4), so both routes read the part of a rolled-up window after the bucket the pass reached from the raw samples: the free capacity groups them into the 5-minute rollup rows that pass will write (`agent_hub.monitoring.rollup.raw_buckets`, the same expressions and types), so a step gives exactly the same figure before and after the pass.
Every step is a whole number of 5-minute buckets, and the steps of `30d` and `90d` are whole two-hour buckets.
The free capacity of `24h`, `7d`, `30d` and `90d` is read from the device steps `device_capacity_step` (§4) from where their back-fill reached on up to the step that holds the bucket the rollup pass reached, one stored row per device and step (`agent_hub.monitoring.capacity.device_plan`); that step is summed from the 5-minute rollups up to the bucket and from the raw samples after it.
Before that bound, and for `30d`, it is read from the two-hour rollups `metric_rollup_2h` (§4) where the steps are whole two-hour buckets and their back-fill reached, else from the 5-minute rollups.
A step read from the device steps, from the two-hour rollups or from the 5-minute rollups is the same figure, bit for bit: a device step is computed by the expression a step summed from the 5-minute rollups uses.
The runner usage reads the raw samples after the bucket the rollup pass reached, before it the two-hour rollups for the whole two-hour buckets from that back-fill bound on and the 5-minute rollups for the rest (`usage_plan`).
It reads the raw samples for at most the newest hour up to the end of the 5-minute bucket holding the hub's clock (`agent_hub.monitoring.capacity.RAW_SPAN`), not up to the window's end, which for `7d`, `30d` and `90d` lies up to one step after the clock.
While the rollup pass lags further (it has never run, or it stalled), the span between the bucket it reached and that hour is not read: it counts in no figure, and the answer names it as still being computed (`pending`).
It reads them per person and bucket, never per session (`agent_hub.monitoring.capacity.measured`, migration `20261215032233_runner_usage`).
The whole two-hour buckets come from `runner_usage_day` for the whole UTC days among them and from `runner_usage_2h` for the rest, the per-workgroup, per-person and per-kind sums of the two-hour rollups; the 5-minute edges from `metric_rollup` with each entity's person and workgroup from `runner_usage_entity`; the raw part from the raw samples of that part only.
How many sessions and work VMs of a person measured CPU in the window follows from the first and the last measured 5-minute bucket of each entity in `runner_usage_entity`, counted per day of the last bucket in `runner_usage_last` for the days after the window's start.
An entity measured in the rolled-up part when its first bucket lies before that part's end and its last at or after the window's start; one that measured both before the window and at or after the part's end is looked up in its rollups inside the part (it may have paused over the whole of it); an entity of the raw part counts once.
The rollup pass keeps the four tables for every bucket a received sample touches and back-fills them in bounded, restartable steps behind the two-hour rollups (`usage_before`); until the back-fill reached a window's start, that window is read per session as before (`measured_entities`).
Both reads give the same people with the same figures for samples within the lifetime of their session plus one bucket (`SESSION_GRACE`) and a work VM that keeps its session; the per-session read takes a session by its lifetime and grace also in the rolled-up parts, the per-person read only in the raw part.
A two-hour row holds sums, never averages, in `numeric`: per gauge the samples that measured it and the sum of each 5-minute average times its samples, so a step summed from either table gives exactly the same figure.
Both routes are held to the maximum of their endpoint for every single request at the hub (CONTRIBUTING.md, "Every hub call within its maximum"); a median is no bound, so a measurement of them names the slowest single request of each series.
Both were measured as ADR-1191 section 2 asks, up to the last byte: the hub app served by uvicorn on loopback, each request timed by an HTTP client from sending it to reading the last byte of the answer, with the client's signature check outside the timed part and no contract check.
The series ran one warm request and then 20 requests per range, on a work VM of 4 CPUs with PostgreSQL 16 after `VACUUM ANALYZE` and `CHECKPOINT`, on synthetic data of 90 days (follow-up of #1234).
The runner usage with 5 000, 24 000 and 150 000 sessions of 20 people (5 to 115 minutes each, a work VM for every third session, 300 running) took at most 20, 24 and 23 ms in its slowest single request of any range.
The free capacity with 50 and 200 devices (5-minute rollups of 90 days, raw samples of 7 hours) took at most 17 and 50 ms, the slowest of them `5h` with 200 devices, which averages some 240 000 raw samples.
There is no forecast part.

**Free device capacity (chart 1).**
The devices are those that were devices of the organization at that time (`agent_hub.monitoring.capacity.members`): every device member of the organization with a membership that meets the window and that was not retired before it, in the order of the device list, at most its cap (`devices_truncated`).
They are its own devices and the platform devices assigned to its workgroups, which the log makes members at their first assignment.
The central executor's host is no device of this chart, by the rule of the platform overview (§6.2, `agent_hub.device.features.central_host_sql`): a device whose runner announced `host.central_executor` or that any stored central certificate names.
Such a host is not in `devices`, not counted in `available` and not weighed in the total, in no step, past or present, and it takes no place under the cap of the device list.
Unlike the overview the rule takes no state here: a removed or retired host stays out of the past steps of a window too.
Such a host is a VM on the hub host that sends device samples but reports no cores, so it would make every step null.
Nothing stored needs a repair: `device_capacity_step`, `metric_rollup` and `metric_rollup_2h` hold one row per device and step or bucket, and the total is computed per request from the listed devices, so the past steps show the figure of the runner devices.
Each membership of a device runs from the receipt of the log entry that made it a member to the receipt of the entry that removed it: `hub.membership_entry.received_at` of `joined_seq` and `removed_seq` of its row in `hub.org_member_span`, one row per membership (02-data-model.md), so a device that left and joined again has a row for each.
A device counts only in the steps that lie wholly within one of its memberships and that start before it was retired (`device.retired_at`, ADR-1006; a retired device is refused and sends nothing after); a membership whose removal entry is not stored is left out, never taken as still running.
So a step already past never changes when a device leaves later, and the organization never sees what a device measured while it was not its device - also not in the step of its removal or of its joining, nor in the gap between two memberships (`Member.steps`).
Per device and step the hub reads the device's own samples (entity `device`): the CPU in use, `cpu_ratio` (1.0 = one core), and the memory in use, `mem_used_bytes` against `mem_limit_bytes` (the RAM of the whole device), each averaged over the step as `GET /v1/monitoring/series` averages a gauge (the rollups weighted by their sample count).
The CPU utilisation is the averaged `cpu_ratio` over the device's CPUs (`cpus` of its reported capacity, the CPU share of the platform overview, §6.2); the RAM utilisation is the averaged used memory over the averaged present memory.
Both are shares 0..1 by the one rule `agent_hub.monitoring.read.share` (null without both values, without a positive whole or when the used value exceeds it).
The owner's formula (2026-12-14, the total changed by the order of 2026-12-16 below), in one pure function each (`agent_hub.monitoring.capacity.device_free` and `total_free`), so it changes in one place:
- free CPU share = 1 - CPU utilisation, free RAM share = 1 - RAM utilisation;
- device free = free CPU share x free RAM share, so a device whose CPU or RAM is at 100 % is 0;
- total free = the average of the device-free values of every device available in the step, each weighted by its CPU cores (`cpus` of its reported capacity): sum(cpus x device free) / sum(cpus), shown in percent 0..100.
The order of 2026-12-16 replaced the product over the devices by this average: the product fell towards 0 % with every device added, also while every device had much headroom (eight devices of the owner's snapshot, each 38.9 % to 82.3 % free, gave 2.56 % as a product and give 62.93 % as the average).
So identical devices keep their own share however many there are, a saturated device lowers the total by its share of the cores only, all devices busy is 0 and all free is 100.
The sum runs in `math.fsum`, so the figure does not depend on the order of the devices.
The figure is measured headroom - the CPU and memory the devices did not use in the step -, not schedulable capacity: how many more VMs the scheduler can place also depends on their sizes and on what is already reserved, which this chart does not read; the web says so behind the i symbol of the chart.
A device is available in a step when it sent a device sample in that step: its runner was up and measuring then.
The hub keeps no history of the presence itself (`hub.device_presence` holds only the newest heartbeat), and a runner samples its device every 15 s while it runs, so the samples are the stored record of when a device was there.
A device without a sample in a step is not available in it and is left out of that step's average, with its cores.
Gaps: a step in which no device is available is null; a step in which an available device has no figure (its sample measured no CPU or no memory, its capacity names no `cpus`, or a share is null by the rule above) is null as a whole, never 0 and never 100, because the average without that device would claim the others for the whole.
A device without a positive number of cores has no figure (the share of its CPU is null), so no weight is ever missing or 0: the total never leaves a device out silently.
The answer says why a total is missing (`total_missing`, `agent_hub.monitoring.capacity.total_missing`): null when every step with an available device has a total.
Else it names the number of steps that have an available device but no total (`steps`), whether no step of the window has a total (`all`), and at most 10 devices without a figure in those steps, most steps first, then in the order of the device list (`devices_total` counts them before the cut).
Each such device names its reason, `no_cores` when its reported capacity names no positive number of cores and `no_measurement` when it has cores but its samples of the step gave no CPU or memory share, and the number of those steps in which it had no figure.
Both paths below give it alike: the database path hands over per step only the order numbers of the devices without a figure, never a row per device and step.
The weights are the cores of each device's reported capacity at the time of the read, as for its CPU share; the stored samples and rollups are not rewritten, so the whole history of every range reads by the new rule from the release on.
The path of at most 3 devices (`device_steps`, the loop in Python) and the path of more (`device_frees`, the device-free values computed in the database and handed over per step with the cores of each device, in the order of the devices) give the same pairs, and `total_free` takes the average of both in Python, so both give the same figure, bit for bit.
The answer also names, per device, its own device-free value per step (null where it was not available or had no figure), and per step how many devices were available.
The chart draws a line per device only for at most 3 devices (`DEVICE_LINES` of the web and of `agent_hub.monitoring.capacity`); with more devices listed the hub leaves every device's points out and says so (`device_points` false, each `points` empty), so the answer holds at most 3 devices times the window's steps of device points beside the total.
On the monitoring page and on the start page ([ADR-1291](../adr/1291-device-capacity-on-the-start-page.md)) alike, the chart's i symbol stands beside its heading (criterion C15 of [06-web.md §12.3c](06-web.md#123c-calm-pages)).

**Runner capacity per person (chart 2).**
The measured CPU of the sessions and work VMs (test runs included) of the organization in the window, per person: CPU core-seconds, the CPU in cores (`cpu_ratio`) integrated over the time its samples cover.
The integral is the rule of a task's consumption (ADR-477 §2, `agent_hub.monitoring.rollup.FIGURES`): each raw sample covers 15 s, each rollup bucket its samples' 15 s each, at most 300 s.
A session counts for its owner (`hub.session.owner_id`), a work VM for the owner of its session (`agent_hub.monitoring.rollup.owners`: the session of its newest raw sample, else the one its totals were folded for).
The samples of a work VM that did not run are left out (`RAN`, §4).
A session counts by its lifetime, as the window takes it, with one 5-minute bucket of grace after its end (`SESSION_GRACE`, a runner clock ahead of the hub's).
The per-session read (`measured_entities`) applies that lifetime in every part of the window: a part read from one table that starts more than the grace after the session ended is not read for it.
The per-person read (`measured`) applies it only in the raw part, so once the back-fill reached the window, samples stamped later than a session's end plus the grace count in the rolled-up parts.
A workgroup VM is no person's: the sessions in it are counted by their own measurement (the session's cgroup), the VM's host cost is not split.
Only sessions of workgroups the caller reads (`wg:read`) count, as in the overview's session list; their work VMs follow their session.
The per-person sums are one pure function (`agent_hub.monitoring.capacity.people_of`): the persons with any measured CPU in the window, each with its core-seconds, the seconds measured, the core-seconds of its sessions and of its work VMs, the number of its sessions and work VMs, its mean cores over the window and its share of everybody's core-seconds.
Nothing measured is null, never 0: a person without a measured CPU value is not listed, and the total's core-seconds are null when nobody has one.

### 6.3a Used device capacity per hour (feature `start_device_capacity`, ADR-1291)

Below the chart "Net free over time" of the devices, on the start page and on the monitoring page, two hourly bar charts show the used device capacity: per UTC hour the measured CPU in core hours, one stacked by person and one by kind - agent sessions (`session`), Ubuntu VMs (`workvm`) and CI runs (`ci`).
They belong to the hub switch `start_device_capacity` of `src/agent_hub/features.json`; while it is off, the hub is built without the route `GET /v1/monitoring/runner-hours` (`03-api.md` §4.11), and the web client shows neither chart.
The ranges are those of §6.3; the bars are the UTC hours the range's window touches, from the hour holding its start to the hour holding its end.

**Measurement.**
The figures are those of the runner capacity per person (§6.3): the core-seconds of the 5-minute rollups of the sessions and work VMs, each with the person and workgroup of `runner_usage_entity`, only of the workgroups the caller reads.
The rollup pass keeps them per workgroup, UTC hour, person and kind in `runner_usage_hour`, per workgroup, hour and kind in `runner_usage_hour_kind`,
per workgroup, hour and person in `runner_usage_person_hour` (migration `20261222135242_runner_usage_person_hour`) and per workgroup, UTC day and person in `runner_usage_person_day` (migration `20261215132200_runner_usage_hour`, `agent_hub.monitoring.rollup.HOURS_FILL`).
It recomputes every hour a received sample or a newly recorded CI VM touches (`rollup.read_touched`, `NAMED_HOURS`) and back-fills the history the same way in bounded, restartable steps behind `runner_usage_entity` (`hours_before`).
The hours of a two-hour bucket add up exactly to its row of `runner_usage_2h`, in `numeric`.
The cores of a raw sample are one expression for every reader (`agent_hub.monitoring.rollup.cores`): the runner's host value `cpu_ratio`, else the busy share measured inside the guest (`cpu_busy_ratio`) times the configured vCPUs (`cpus`).
A runner with slot accounts cannot read the host process of a work VM or CI VM (`agent_runner.metrics.workvm`), so such samples carry only the guest's busy share.
The 5-minute rollup keeps these cores as `cpu_ratio_avg` and `cpu_ratio_max`, so the runner usage per person (§6.3), these hours and a task's measured CPU count a work VM as they count a session; a sample with neither value has none, never 0.
Each chart names its unit on every label of the value axis, in core hours (`monitoring.runners.core-hours`), and its i symbol says what a core hour is (criterion C15 of [06-web.md §12.3c](06-web.md#123c-calm-pages)).
A key an hour no longer holds keeps its row with 0, in the pass and in the back-fill alike; no row is deleted (E-66), and nothing is counted twice.
An hour before the back-fill's bound has no figures (null, never 0), nor has an hour the hub clock has not reached (the window of `30d` and `90d` ends with a step of 2 or 6 hours that holds the clock); the hour holding the clock counts what the pass has written of it, up to one pass (5 minutes) behind.

**The kind CI.**
A CI VM is a work VM of the scope `ci` (16-ci-runners.md §17): the runner samples it as a work VM (entity `workvm`, with the session that created the pull request), so its CPU was measured all along, but counted as a work VM.
Its cores are those of a work VM, by the rule of **Measurement** above.
What names it a CI VM are its `runtime` items (`vm_kind` `ci`, about every 120 s and when the VM ends), which the hub counts in `reservation_counter` (ADR-477 §7).
Each rollup pass takes the CI VMs of that counter it does not know yet into `hub.ci_vm`, with the session that bore them and the time of the pass (`agent_hub.monitoring.rollup.CI_VMS_FILL`, by the partial index `reservation_counter_ci`), and counts a work VM `hub.ci_vm` names as `ci`; the handler of the `runtime` item is unchanged.
The items and the samples drain through separate queues of the runner, so the first item may arrive after the samples, by any delay: the pass that takes the VM in recomputes every hour of its rollups, which moves its core-seconds to CI.
The migration fills `hub.ci_vm` from every VM the counter holds with `vm_kind` `ci`, the counter the hub keeps since migration `0070_task_consumption` (its prices start on 2026-12-02).
So the CI runs count as CI from 2026-12-02 on, as far back as the hours reach (the 90 days of the rollups); a CI run before it counts as an Ubuntu VM.
Nothing is estimated, and the runner sends nothing new.

**The answer.**
Per hour everybody's core-seconds, one line per kind (always all three), and the people: a bar has at most four parts, one colour each, so the answer names every person with use while there are at most four, else the three who used most and the hub's sum of the others (`people_rest`, per hour everybody's hour less the three shown), with the number of people (`people_count`).
Who used most is read from the day sums `runner_usage_person_day` for the whole UTC days of the window and from `runner_usage_hour` for the hours of the days at its edges; the lines of the kinds and the hours from `runner_usage_hour_kind`, the lines of the people shown from `runner_usage_person_hour` (one row per hour and person, not per kind) by its index on the person.
So a request reads a bounded number of rows per hour, whatever the number of people.

**The maximum.**
`GET /v1/monitoring/runner-hours` is held to the maximum of its endpoint for every single request (CONTRIBUTING.md, "Every hub call within its maximum").
It was measured through the whole hub pipeline of the test suite (routing, rights, read log, the answer as JSON), each request timed from sending to reading the last byte with the client's signing included, so the figures are an upper bound of the hub's own time; one warm request, then 20 per range, on a work VM of 8 CPUs with PostgreSQL 16 after `VACUUM ANALYZE` and `CHECKPOINT`.
The data were 90 days of hours in which every person of the organization's two workgroups used a session, a work VM and a CI VM in every other hour (the worst case), beside as many rows of 200 or 400 further workgroups: 1.4 million rows with 20 people and 3.0 million with 60.
The slowest single request of any range took 44 ms with 20 people and 62 ms with 60 (`90d`, an answer of 0.37 MB); `24h`, the default range, at most 17 ms.

### 6.4 Operations sources (platform admins, ADR-4755)

The page `/platform/operations/sources` shows for each registered hub environment its hub, database, tunnel, backup, log access and host, and the last run of the live tests ([03-api.md](03-api.md) section 4.11c).

- Two ways bring the results into `hub.ops_report`: the job `ops.probe` reads the public health routes of each environment every 60 seconds, and a reporter on the host sends what cannot be seen from outside.
- The hub stores state, colour and `stale_at` with each result; the page shows them, turns a result grey at the moment `stale_at` passes and counts ages from the stored times.
- Every stored result, also an unchanged one, reaches the open pages by the frame `platform_ops_sources`; nothing reads on a period.
- A source whose read or store fails with an unexpected error is logged by its ID; the other sources and the expiry of old results go on.
- Probe and host count for 3 minutes, the log access for 15 minutes, the live tests for three of the intervals their source was registered with, at most 26 hours.
- An environment registered without a log store has no result of the log access at all.
- The probe sees an environment only through its public address: a dead tunnel and a dead hub are both "not reachable through its public address".
- The page is down when the hub that serves it is down, so the outside monitor of `GET /v1/health` stays necessary.

### 6.5 The alert rules as the hub evaluates them (platform admins)

[ADR-4754](../adr/4754-the-hub-evaluates-and-shows-the-alert-rules.md): the job `alerts.evaluate` judges every rule of `alerting/agent-platform.yaml` and `alerting/ci-queue.yaml` (§5) once a minute and stores the states in `hub.alert_state`; `GET /v1/platform/alerts` and the page `/platform/alerts` (`06-web.md` §7.6a) show them.
The delivery of the alerts stays with Grafana: the hub sends none.
The catalogue is `agent_hub.alerts.rules.RULES`; `tests/platform/hub/alerts/test_catalogue.py` fails when a rule, a threshold or a `for` differs from the two files, so a change of a rule changes both in one pull request.

**States.**

- `pending`: the condition holds, but not yet for the rule's `for`.
- `firing`: it has held that long.
- `no_data`: the hub does not hold the input of the rule, or not a current one; the row names the reason.
- `ok`: the input is current and the condition does not hold.
- From `stale_at` on, 150 s after the evaluation, a row counts as unknown whatever its state.
  A violation that was pending before such a gap starts anew, because nobody knows whether it lasted; that of `agent-runner-hub-disconnected` does not, because the hub holds since when a device is lost.
- A period in which a rule or one of its series fired is kept with its begin and end once it is over (`hub.row_history`, [E-66](../KONZEPT.md#e-66)); the one that runs is the row itself, `firing` since `since`.

**When a rule is evaluated.**

- Once a minute: every rule, because the figures they are written over are sampled once a minute.
- With its event: `agent-runner-hub-disconnected` ([E-105](../KONZEPT.md#e-105)).
  The signal that a device was certified, connected, lost its connection or left wakes the job `alerts.connections`, which judges this rule alone; the state is stored and told within a second.
  Two of its passes begin at least 0.2 seconds apart, so many devices that reconnect together are at most five passes and frames a second.
  A connection whose heartbeat stops ends when `stream.presence_expire` ends it, and that is its event.
  The job also wakes itself at the moment a pending row has lasted the rule's `for`.
  A device is lost since its connection ended or since its last heartbeat was older than 30 s, whichever was earlier, and never before its newest certification; every pass takes that from the stored times anew.
  It is pending for ten minutes from then on, and then firing.
  So a device that connects and is lost again between two passes waits for the whole `for` again, and the period in which it fired is kept until the pass that finds so.
  After a stop of the hub for ten minutes or longer a device that is not back at the first pass fires at once; after a crash, which stamps no end, up to 30 s later.
  The time of a pass is PostgreSQL's, one clock for all hub processes; the connections are stamped by the hub's, so the begin of a loss and the age of a heartbeat are off by the difference between the two.
  Where a row it judges has a later time stored, the pass judges the states at that one, so time never runs backwards for a stored alert; the age of a heartbeat or a figure it always takes from the clock.
  A firing period that takes the place of another begins at the very time that one ended, or with its pass when that is later.
  In the first pass of a new release over the rows of the one before, a period that goes on can be split once into two; no device and no alert is lost by it.
  A pass reads each connection once: what is committed after that read belongs to the next pass as a whole, whatever its stamp ([ADR-4754](../adr/4754-the-hub-evaluates-and-shows-the-alert-rules.md) has the table of the orders).
  A pass of this job that changes nothing in the list stores and tells nothing; the pass once a minute renews every row.
  On an empty or restored database the first event is judged too; until the first pass over every rule the others are `no_data` and ended, so the evaluation counts as unknown, while the state of the device itself is shown.
- The pass once a minute is the safety net for the connections: a device that was certified, left or changed its connection and that it finds 15 s or more later is logged as a defect, `metric agent_alert_connection_missed_total` with the ID of the device.
  The count is a lower bound: changes between two passes that cancel each other, a change a whole pass finds within those 15 s and, while more than 20 devices are lost, a loss and the return or leaving of a device outside the list are not logged (ADR-4754 has the table).

**Inputs.**

- The hub's own rules read the text of `agent_hub.prom` as the job `storage.textfile` measured it last, so both evaluations judge the same numbers and the longest durations are taken once; without `AGENT_HUB_TEXTFILE_DIR` the pass measures them itself.
  Figures older than 120 s count as none.
- What the mirror process (ADR-4716) counts of the failed reads, the closed gaps and the redeliveries, the pass reads from `agent_hub_mirror.prom` beside it.
  While that process runs the jobs and its file is missing or older than 120 s, the four rules about these counters are `no_data` (`figures_old`), for the hub's own part alone would show them in order.
- The values a rule compares over time are kept in `hub.alert_input` as long as the longest window that reads them.
  A counter that is lower than before restarted with its process, so its new value counts as growth, as in `increase()`.
- `agent-hub-request-over-budget` and `agent-hub-statement-over-budget` hold no number of their own: as the two rules do, the pass compares the longest duration of each series in 15 minutes with the largest maximum the hub wrote for the same series in that time (`agent_hub_request_limit_seconds`, `agent_hub_statement_limit_seconds`).
  Of each measurement it keeps only the durations over their maximum, each with that maximum.
  `agent-hub-pulls-read-slow` takes its threshold from the default maximum (`agent_hub.http.maximum`).
- The hub samples these figures once a minute, Grafana's source every 15 s: a condition shorter than a minute can be seen by one of them alone.

**The rules the hub evaluates (35).**

| Rules | Input in the hub |
|---|---|
| the 32 rules `agent-hub-*` | the metrics of `agent_hub.prom` the rule names |
| `agent-runner-hub-disconnected` | the connection of each active platform device |
| `agent-runner-vm-broken` | the VMs set aside in the newest samples of a device |
| `agent-runner-vm-memory` | the memory alarms of a VM's newest sample |

A sample counts for these rules while it is fresh; a device without one has no value.
`agent-hub-database-growth` is `no_data` until the hub has kept the size of the database for a day.
`agent-hub-mirror-process-gone` is `no_data` while no mirror process was seen and the hub has watched for less than a day.

**The rules that are `no_data` (35).**

| Reason | Rules |
|---|---|
| `device_only` | every other rule `agent-runner-*` (25) |
| `device_similar` | `agent-runner-capacity-low`, `agent-runner-vm-probe-failed` |
| `device_first_only` | `agent-runner-task-wipe-failed` |
| `device_sync_stopped` | `agent-runner-sync-fatal` |
| `ci_controller` | the six rules `ci-*` |

- `device_only`: the value stands only in the textfile of the runner; the hub is not told of it.
- `device_similar`: the hub holds a figure with another meaning.
  The capacity of a heartbeat counts the free memory with the warm VMs of the pool, the rule does not; the state of a VM's sample is no answer of its probe.
- `device_first_only`: the audit row `runner.task_wiped` names the first failure of a wipe only, and none says that it is over.
- `device_sync_stopped`: a runner whose sync stopped sends the hub nothing, also not that it stopped.
- `ci_controller`: only the textfile of the CI controller has the value.

None of these is judged by a similar figure under its name, because the page would then say something else than the alert.
An audit row `runner.alert` marks only the beginning of a condition and never its end, so no rule is judged by it.

## 7. Tests

- Unit: parsers for every probe command with recorded fixtures (incl. failure outputs), textfile renderer
  (escaping, HELP/TYPE, atomic write, permissions), rollup computation, rights filtering of monitoring APIs.
- Integration: guest `/v1/metrics` in a real VM with a running session unit (cgroup values move under a CPU/memory
  load generated by the probe from §4.5 of `05-runner.md`).
- E2E (`07-testing.md`): local monitoring stack in a Lima VM with Prometheus `v3.11.0`, node_exporter `v1.8.2`
  and Grafana `12.4.2` (versions of the existing stack): node_exporter reads the runner's textfile directory via
  a scrape of the runner device, Prometheus scrapes, `promtool check metrics` on the textfile and `promtool test
  rules` for the alert expressions, Grafana provisioning loads the dashboards and the alert file without
  errors (Grafana HTTP API), queries return series for device, VM and session of a running E2E task; the web
  shows the same values as the hub API (the device on its card on the page Devices with its VMs and sessions below it,
  ADR-760).

## 8. The operations page

The page `/platform/operations` shows a platform admin the state of every item the hub knows at a glance (ADR-4753).
It adds no measurement of its own: each state is the one this document or an existing rule defines already.

### 8.1 The row contract

Every item is one row of `hub.ops_item` ([02-data-model.md](02-data-model.md)), written only through `agent_hub.ops.store.write`.

- `key`: `<kind>` where the kind has exactly one item, otherwise `<kind>:<ref>`
- `kind`: what the item is; each writer owns its kinds and no two writers share one
- `ref`: the ID of the item within its kind; null where the kind has one item
- `name`: the item's own name; null where the kind names it
- `state`: a code of the kind
- `colour`: `green` only for fresh good data, `yellow` for a state that limits, `red` for a bad one, `grey` for missing or old data
- `value`: the few figures shown beside the state; they stay the same while nothing changed, so they hold no duration and no time of the measurement
- `measured_at` and `stale_at`: when the state was measured and until when it holds; both are required for every colour but grey
- `changed_at`: since when the item has this state and colour without a gap, as they are shown
  - A row that ended is grey since its `stale_at`, whenever a pass finds it, and keeps that begin while nothing new is measured, also as `unknown`.
  - A new measurement after that begins anew, also with the state and colour of before: nobody knows what was in between.

Every writer reads what its items say in its turn (`agent_hub.ops.store.turn`): it takes the one lock of the writers first, so a pass that waited stores nothing older than the row it replaces.
Figures found before the turn - the backup and the subscriptions in the memory of a hub process, the answer of the log store - never replace a newer stored measurement.
This also holds once that one has ended and a pass without any figure said `unknown`: the row keeps the time of its last measurement.

A writer hands over all items of its kinds in every pass: an owned row that is not among them is removed.
Which items exist lives only in the database.
A migration, a configuration file or a test of the repository never names a real one.

### 8.2 The kinds the hub writes itself

| Kind | State and colour | `value` | Holds |
|---|---|---|---|
| `device` | `online` green; `paused`, `restricted` yellow; `offline` red (§1.2) | `reasons`, `number` for one of several equal names, `last_seen_at` while offline | 60 s |
| `hub` | `ok` green | `version`, `commit` | 60 s |
| `database` | `ok` green | - | 60 s |
| `volume` | `ok` green; `warning` above 0.8 yellow; `critical` above 0.9 red; `unknown`, `not_measured` grey | `used_percent` | 60 s |
| `backup` | `ok` green; `degraded` yellow; `stale`, `failed` red; `unknown`, `not_measured` grey | `last_success_at` | 60 s after the end of the read of its status file |
| `subscriptions` | `ok` green; `waiting` yellow; `unknown`, `not_measured` grey | `waiting`, the number alone | 300 s after the count |
| `log_access` | `ok` green; `failed` red; `not_measured` grey | - | 660 s |
| `hub_env` | state and colour of the worst stored result of a registered hub environment (§6.4) | `result`, which one decided, unless all are green | as long as that result; all green: until the first of them ends |
| `live_tests` | state and colour of the stored result of registered live tests (§6.4) | - | as long as that result |
| `alert` | `firing`, one item per firing series of an alert rule (§6.5): critical red, warning yellow | `since`, `labels`, `device_name`, `more` where more series fire than the hub lists | 150 s after the evaluation |
| `alerts` | evaluation: `ok` green while every rule the hub measures was judged and nothing fires; `not_judged`, `unknown` grey | `elsewhere`; `not_judged` and `rules` in the state `not_judged` | 150 s after the evaluation |

`not_measured` is a source the hub is not configured for.
A database that does not answer stores nothing, so every item turns grey when its time ends.
The job `ops.collect` writes all of them but `log_access`, `hub_env`, `live_tests`, `alert` and `alerts` every 15 seconds; the job `ops.log_access` asks the log store every 300 seconds with one query that reads no log line.
The row `summary` holds the number of items, in total and per colour; `write` renews it in the same transaction.

The job `ops.sources` writes one item per live source of `hub.ops_source` from the stored rows of `hub.ops_report` (`agent_hub.ops.sources`); it asks no source.

- The worst result decides the line, in the order red, yellow, grey, green, and of equal ones the first in the order of the sources page.
  So a source with a missing or an old result is grey, or worse, and never green.
- The line is as old as the result that decided it; a green line is as old as the oldest of its results.
- A result a reporter dated ahead of the hub's clock counts from its arrival, here too.
  One whose arrival itself lies in the future, as after the hub's clock was set back, counts as grey (§8.3).
- A retired source loses its row with the next pass.
- The line leads to `/platform/operations/sources`, which shows every result of the source with its values.

The job `ops.alerts` writes the kinds `alert` and `alerts` from the stored rows of `hub.alert_state` (`agent_hub.ops.alerts`); it judges no rule.

- `ref` is the rule and `name` its title in the hub's catalogue; the page puts both into the reader's language.
- The row `more_series` of a rule (§6.5) is a note at the first of its items, no item of its own.
- `alerts` is green only while the evaluation of every rule the hub measures holds, each was judged and nothing fires.
  Each of these rules counts by its own row, and the line is as old as the oldest of them: a pass over one rule alone, as over the connections, never prolongs it.
  It is `unknown` when the hub never evaluated and when one of these rows has ended or is dated in the future (§8.3).
  An evaluation dated up to a second after the time of the pass counts as made now, for the line and for each alert.
  It is `not_judged` while they hold and a rule the hub measures has no row yet or a listed one that is `no_data`, whatever the reason (§6.5): its figures were too old, it has no series, or no history yet.
  Such a rule was not judged, so the line never says that no alert fires; `value` names how many of how many measured rules that are (`not_judged`, `rules`).
  A rule whose missing series means that all is well by its expression is stored as in order by the evaluation and is none of them.
  While an alert fires and every measured rule was judged, the row is absent: the alerts speak for themselves.
- A rule without a measure in the hub is measured by a device or by the monitoring of the CI and is `no_data` in the hub for good (§6.5).
  It decides nothing about the line, whatever its reason says; the catalogue decides which rules these are.
  The line does not hide them: `value.elsewhere` is their number in every state of the line, and the page shows it as a note, also at a green line.
- An alert whose evaluation has ended or is dated in the future stays in grey, as the last known one.
- Which rules were not judged, and the pending ones, stand only on `/platform/alerts`, to which both kinds lead.

A further writer adds its own kind and states.
The page shows a kind or a state it has no word for with a neutral word, never the code.

### 8.3 Old data is never green

- Every pass turns each expired row of any writer grey and counts it as grey, and a pass is due at the moment the next row expires.
- Every reader of the table applies `stale_at`.
  The route serves a row whose `stale_at` has passed grey, orders it among the grey ones, and leaves the summary out once it is old, so also a stopped job leaves no green behind.
- A measurement dated in the future is no current one: the clock was set back after it, and nobody knows how old it is.
  Writers and readers treat it like one that has ended, in the colour, the order and the summary, and the route gives its end as now.
  Up to one second counts as the difference of two clocks (`agent_hub.ops.store.AHEAD_SECONDS`).
- The page turns a row it shows grey at its `stale_at` on the hub's clock; the agent tool prints the answer of the moment.

Comparing a stored time with the clock is no computation of a state at request time (KONZEPT E-101): the state, its end, the order and the numbers are stored.

### 8.4 The event

A pass that wrote anything sends the frame `platform_operations` without content to every platform admin, the people who may read the page, after the commit, once per pass and person.
It wrote something when an item appeared, left or changed its name, state, colour or figures, and when it renewed a measurement, which moves its `stale_at`.
So new times reach an open page by the event as well, and the page never asks at an interval.
A row that says the same as before and would hold less than ten seconds longer stays as it is, so passes that follow each other quickly send nothing.
Of a later figure found before the turn (§8.1) such a row keeps the time of the measurement alone: its end stays the one the open pages know, and no frame is sent.

A change the hub learns of wakes the collection after its own commit, so it reaches an open page in under a second (KONZEPT E-105):

- a device that connects, closes its connection or reports another capacity (the signals `device.presence` and `device.capacity`)
- a device that connects anew while it is still online, perhaps with another runner version or name (the signal `device.renewed`)
  - it wakes the job of the alerts as well, as `device.presence` does: the line of an alert shows the name of its device
- a device whose newest sample says for the first time that it is not reachable, or that it is again (the signal `device.reachable`)
- an operator's change of a device and an enrolment
- a device that a production release closes or opens again: the command runs outside the hub's process and tells every hub process by a notification of its own transaction on the channel `hub_job_wake` (`agent_hub.stream.bus.wake_job`)
- another number of waiting subscriptions: each of these wakes the count `health.subscription_state` (`agent_hub.health.signals`), and a new number wakes the collection
  - a stored report of what the organization's subscription needs, of its reading or of a failed measurement, and the failure the hub names when no device reported in time
  - a block by the provider and its end
  - a written record or use, an entry of a log and a decision about the access of sessions

The job `ops.sources` has wakes of its own: every stored report, every pass of `ops.probe` that stored or ended a result, and a source that is registered or retired (`agent_hub.opssources.store.announce`).
It also runs at the moment the first of its items ends, and every 60 seconds as the safety net.
How fast a source itself is noticed is the matter of its probe and its reports ([ADR-4755](../adr/4755-operations-sources-are-registered-and-report-to-the-hub.md)).

Every pass of `alerts.evaluate` wakes the job `ops.alerts`, and so does one of `alerts.connections` that changed the list; it also runs at the moment the last evaluation ends, and every 60 seconds as the safety net.
How fast an alert itself is noticed is the matter of the evaluation: once a minute, and for the rule about the connections with its event (§6.5).

Wakes that follow each other closely are one pass: two passes of the count, two of the collection, two of the sources and two of the alerts begin at least 0.4 seconds apart.
So many devices that report at once start at most 2.5 passes a second, and a change that takes both jobs still arrives in under a second.

The timed pass of the three woken jobs is the safety net of these events.
§8.5 says what it stores and what it logs.

How many frames a person gets follows from that:

- while nothing changes, about five a minute: the pass every 15 seconds renews the measurements, and every evaluation of the alert rules, once a minute, renews its lines
- with wakes in between, renewals add up to six a minute for the collection, four for the read of the backup's status file and six for the count of the subscriptions, since each source renews its rows at most every ten seconds: at most sixteen a minute, beside the one of the alert rules
- one more for every pass that found a change, and one for every query at the log store (every 300 seconds)
- with registered sources, at most one more for every pass of the probe (every 60 seconds) and for every report, and one at the end of a result

The interval of 15 seconds only renews the measurements and samples the data volume.
Four things reach the page no faster than the hub can notice them:

- Silence of a device: a device that stops without closing its connection, such as one without power or network.
  - Delay: up to 35 seconds: a device counts as online for 30 seconds after its last heartbeat (`AGENT_HUB_DEVICE_ONLINE_SECONDS`), and the job `stream.presence_expire` looks every 5 seconds; what it finds is an event and arrives in under a second
  - Why no event: nothing happens at the hub; only its own clock says that a heartbeat is missing
  - Fastest way that remains: a shorter window or a shorter interval of that job; a shorter window would show a device as offline after one late heartbeat
- Log access: the log store outside the hub.
  - Delay: up to 300 seconds, plus at most 20 seconds of the query itself
  - Why no event: a store that is down, or refuses the login, sends nothing, and its interface answers queries only; the hub learns of the failure by asking
  - Fastest way that remains: a shorter interval, at the price of more queries at the store
  - Kept: each change is the audit row `ops.log_access` with the new and the replaced state
- Data volume: the file system of the hub's host.
  - Delay: up to 15 seconds
  - Why no event: a file system reports its fill level only when it is asked
  - Fastest way that remains: a shorter interval; the fill level moves slowly, so 15 seconds lose nothing
- Backup: the status file that the backup script writes on the host.
  - Delay: up to 15 seconds, the interval of `health.backup_state`; a new state then wakes the collection
  - Why no event: the script runs outside the hub without a connection to it, and the directory is a read-only mount, across which a change of a file is not reliably announced
  - Fastest way that remains: a shorter interval of that read, or a script that reports its end to the hub itself, which would need a way in and a credential on the host of the backup

### 8.5 What a lost event costs

The regular pass writes the right state whatever became of the event, so a lost one costs at most one interval: 15 seconds for the collection, 60 seconds for the sources and the alerts.
A pass stores nothing older than what stands there: each pass has the time of PostgreSQL's clock, taken once it holds the lock of the writers, and `agent_hub.ops.store.write` drops a reading from outside the turn that is older than the stored one.
The clock that dates a value also judges its age: the hub's for heartbeats, for the results of the sources and for the backup and the subscriptions a process holds.
Where that cannot be, as for the ends of the stored rows, a value dated up to a second after the judging clock counts as new, and one dated later does not count (§8.3).
In every environment the platform runs, the hub and PostgreSQL share one machine and read the one clock of its kernel, so the two do not differ and a step of that clock reaches both at once.

After a clock was set back, the stored rows are grey and the summary is missing until the next pass, and that pass stores what it finds now.
What follows from other stored times lasts until the clock has caught up, and then the next pass, read or probe puts it right by itself:

- The evaluation of the rules (§6.5, ADR-4754) stands still at its newest time, so the line of the evaluation is `unknown` and the alerts are grey.
  A violation that ends before the clock has caught up may never fire and is not kept; one that still lasts then fires once it has lasted the `for` of its rule by the time of the evaluation.
- A newer result of a source is refused for its earlier time, so its line stays grey and a failure shows late.
- A device counts as online by a heartbeat dated in the future, as on the platform overview (§1.2).
- The log may name a lost event although none was lost.
- A row no pass has touched since counts again for the rest of its time once the clock reaches its measurement.

These are accepted limits; none of them but the heartbeat leaves an item green.
Clocks that run more than a second apart are not provided for.

A change the timed pass finds is logged as a defect of the event path (KONZEPT E-105), with the job and the key of the item (`agent_hub.ops.watch`).
It is judged when the next pass begins, so an event that was still on its way counts.
The watch counts the wakes of its job and not the changes, so the line is a hint and no proof.
Of a source it remembers what was last reported of each result, since the line of the page shows only the one that decides:

| The timed pass finds | Logged |
|---|---|
| a change, and no event came before the next pass | yes |
| a change, and an event of any item came before the next pass | no |
| a known state again after a pass had stored `unknown` | yes |
| the same state in its colour again after its time had ended | no: nothing says something else |
| a renewed measurement, the data volume, the version of the hub | no: these have no event |
| `unknown` or `outdated` | no: time brings them, or a backup file that cannot be read; yes for the `unknown` the probe of a source reported |
| a device offline by the clock, or back by a late heartbeat, before its connection ended | yes, though no event was lost |
| another result of a source, also one that does not decide its line | yes, with the key of the source |
| a source whose next result decides after the first one ended, or that reports the same result again after its end | no: no other result was reported |

A change that a pass woken by the event of another item finds is not logged, and neither is one the first pass of a process finds or the one after a failed pass an event woke.
